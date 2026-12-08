"""Data contracts for filter_logit_cal."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CalibratorConfig:
    """Parameters governing temperature scaling and Helmholtz free energy OOD rejection."""

    temperature: float = 1.45
    ood_energy_threshold: float = -2.25
    min_confidence: float = 0.42
    max_abs_logit: float = 500.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "temperature": self.temperature,
            "ood_energy_threshold": self.ood_energy_threshold,
            "min_confidence": self.min_confidence,
            "max_abs_logit": self.max_abs_logit,
        }


@dataclass(frozen=True)
class SkuLogitInput:
    """Unnormalized logit score for a single sintered filter SKU candidate."""

    sku_id: str
    alloy: str
    micron_um: float
    raw_logit: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "alloy": self.alloy,
            "micron_um": self.micron_um,
            "raw_logit": self.raw_logit,
        }


@dataclass(frozen=True)
class CalibratedCandidate:
    """Temperature-scaled probability entry for a single SKU candidate."""

    sku_id: str
    alloy: str
    micron_um: float
    raw_logit: float
    scaled_logit: float
    probability: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "alloy": self.alloy,
            "micron_um": self.micron_um,
            "raw_logit": self.raw_logit,
            "scaled_logit": self.scaled_logit,
            "probability": self.probability,
        }


@dataclass(frozen=True)
class CalibrationResult:
    """Calibrated probability distribution, free-energy score, and OOD rejection flag."""

    config_hash: str
    log_sum_exp: float
    helmholtz_free_energy: float
    max_probability: float
    entropy_nats: float
    is_ood_rejected: bool
    rejection_reason: str | None
    candidates: tuple[CalibratedCandidate, ...]
    ece_estimate: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "log_sum_exp": self.log_sum_exp,
            "helmholtz_free_energy": self.helmholtz_free_energy,
            "max_probability": self.max_probability,
            "entropy_nats": self.entropy_nats,
            "is_ood_rejected": self.is_ood_rejected,
            "rejection_reason": self.rejection_reason,
            "candidates": [c.to_dict() for c in self.candidates],
            "ece_estimate": self.ece_estimate,
        }
