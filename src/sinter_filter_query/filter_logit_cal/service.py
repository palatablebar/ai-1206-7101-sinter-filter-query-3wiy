"""Numerically stable LogSumExp, temperature-scaled Softmax, ECE, and OOD free-energy gating."""

from __future__ import annotations

import decimal
import math
from typing import Sequence

from sinter_filter_query.filter_logit_cal.contracts import (
    CalibratedCandidate,
    CalibrationResult,
    CalibratorConfig,
    SkuLogitInput,
)


class FilterLogitCalService:
    """Computes overflow-safe Softmax probabilities and Helmholtz free-energy OOD rejection."""

    def __init__(self, config: CalibratorConfig | None = None) -> None:
        self.config = config or CalibratorConfig()
        if self.config.temperature <= 0.0:
            raise ValueError("temperature must be strictly positive")

    @staticmethod
    def shifted_logsumexp(values: Sequence[float]) -> float:
        """Compute log(sum(exp(x_i))) via local extremum shift to prevent overflow/underflow."""
        if not values:
            raise ValueError("values must not be empty")
        for val in values:
            if not math.isfinite(val):
                raise ValueError(f"Non-finite logit encountered: {val}")
        m = max(values)
        acc = 0.0
        for val in values:
            acc += math.exp(val - m)
        return m + math.log(acc)

    @classmethod
    def stable_softmax(cls, logits: Sequence[float], temperature: float = 1.0) -> tuple[float, list[float]]:
        """Compute temperature-scaled Softmax via shifted LogSumExp."""
        if temperature <= 0.0 or not math.isfinite(temperature):
            raise ValueError("temperature must be finite and > 0")
        if not logits:
            return 0.0, []
        scaled = [float(x) / temperature for x in logits]
        lse = cls.shifted_logsumexp(scaled)
        probs = [math.exp(z - lse) for z in scaled]
        return lse, probs

    @staticmethod
    def decimal_reference_softmax(
        logits: Sequence[float], temperature: float = 1.0, precision: int = 60
    ) -> tuple[decimal.Decimal, list[decimal.Decimal]]:
        """High-precision Decimal reference oracle for verifying float Softmax accuracy."""
        if temperature <= 0.0:
            raise ValueError("temperature must be > 0")
        if not logits:
            return decimal.Decimal("0"), []
        with decimal.localcontext() as ctx:
            ctx.prec = precision
            t_dec = decimal.Decimal(str(temperature))
            scaled = [decimal.Decimal(str(x)) / t_dec for x in logits]
            m = max(scaled)
            shifted_exps = [(z - m).exp() for z in scaled]
            sum_exp = sum(shifted_exps)
            lse = m + sum_exp.ln()
            probs = [e / sum_exp for e in shifted_exps]
            return lse, probs

    @staticmethod
    def compute_helmholtz_free_energy(
        logits: Sequence[float], temperature: float, lse_scaled: float | None = None
    ) -> float:
        """Compute Helmholtz free energy E(x; T) = -T * LogSumExp(logits / T)."""
        if not logits:
            return 0.0
        if lse_scaled is None:
            scaled = [float(x) / temperature for x in logits]
            lse_scaled = FilterLogitCalService.shifted_logsumexp(scaled)
        return -temperature * lse_scaled

    @staticmethod
    def compute_ece(
        confidences: Sequence[float],
        correctness: Sequence[bool | int | float],
        num_bins: int = 10,
    ) -> float:
        """Compute Expected Calibration Error across equal-width [0, 1] confidence bins."""
        if len(confidences) != len(correctness):
            raise ValueError("confidences and correctness must have equal length")
        total = len(confidences)
        if total == 0:
            return 0.0
        if num_bins <= 0:
            raise ValueError("num_bins must be > 0")

        bin_counts = [0] * num_bins
        bin_conf_sum = [0.0] * num_bins
        bin_acc_sum = [0.0] * num_bins

        for conf, corr in zip(confidences, correctness):
            c = min(1.0, max(0.0, float(conf)))
            idx = min(num_bins - 1, int(c * num_bins))
            bin_counts[idx] += 1
            bin_conf_sum[idx] += c
            bin_acc_sum[idx] += float(corr)

        ece = 0.0
        for idx in range(num_bins):
            n_b = bin_counts[idx]
            if n_b == 0:
                continue
            avg_conf = bin_conf_sum[idx] / n_b
            avg_acc = bin_acc_sum[idx] / n_b
            ece += (n_b / total) * abs(avg_acc - avg_conf)
        return round(ece, 8)

    def calibrate(
        self,
        candidates: Sequence[SkuLogitInput],
        config_hash: str,
        temperature: float | None = None,
        ood_energy_threshold: float | None = None,
        min_confidence: float | None = None,
    ) -> CalibrationResult:
        """Calibrate SKU logits and reject OOD/noise queries using Helmholtz free energy."""
        temp = self.config.temperature if temperature is None else float(temperature)
        energy_thresh = (
            self.config.ood_energy_threshold
            if ood_energy_threshold is None
            else float(ood_energy_threshold)
        )
        conf_thresh = self.config.min_confidence if min_confidence is None else float(min_confidence)

        if not candidates:
            return CalibrationResult(
                config_hash=config_hash,
                log_sum_exp=0.0,
                helmholtz_free_energy=0.0,
                max_probability=0.0,
                entropy_nats=0.0,
                is_ood_rejected=True,
                rejection_reason="EMPTY_CANDIDATE_POOL",
                candidates=(),
            )

        raw_logits = [float(c.raw_logit) for c in candidates]
        lse, probs = self.stable_softmax(raw_logits, temperature=temp)
        free_energy = self.compute_helmholtz_free_energy(raw_logits, temperature=temp, lse_scaled=lse)

        calibrated_list: list[CalibratedCandidate] = []
        entropy = 0.0
        for cand, prob in zip(candidates, probs):
            if prob > 0.0:
                entropy -= prob * math.log(prob)
            calibrated_list.append(
                CalibratedCandidate(
                    sku_id=cand.sku_id,
                    alloy=cand.alloy,
                    micron_um=cand.micron_um,
                    raw_logit=cand.raw_logit,
                    scaled_logit=round(cand.raw_logit / temp, 8),
                    probability=prob,
                )
            )

        calibrated_list.sort(key=lambda item: (-item.probability, item.sku_id))
        max_prob = calibrated_list[0].probability

        is_ood = False
        reason: str | None = None
        if free_energy > energy_thresh:
            is_ood = True
            reason = "OOD_HIGH_FREE_ENERGY"
        elif max_prob < conf_thresh:
            is_ood = True
            reason = "LOW_CALIBRATED_CONFIDENCE"

        return CalibrationResult(
            config_hash=config_hash,
            log_sum_exp=round(lse, 8),
            helmholtz_free_energy=round(free_energy, 8),
            max_probability=round(max_prob, 8),
            entropy_nats=round(entropy, 8),
            is_ood_rejected=is_ood,
            rejection_reason=reason,
            candidates=tuple(calibrated_list),
        )
