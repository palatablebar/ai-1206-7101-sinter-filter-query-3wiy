"""Unit tests for filter_logit_cal."""

from __future__ import annotations

import math
import unittest

from sinter_filter_query.filter_logit_cal import (
    CalibratorConfig,
    FilterLogitCalService,
    SkuLogitInput,
)


class TestFilterLogitCal(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = FilterLogitCalService(
            CalibratorConfig(temperature=1.45, ood_energy_threshold=-2.25, min_confidence=0.42)
        )

    def test_extreme_positive_and_negative_logits_match_decimal_reference(self) -> None:
        logits = [500.0, 499.2, 495.0, -500.0]
        temp = 1.45
        lse_f, probs_f = self.cal.stable_softmax(logits, temperature=temp)
        lse_d, probs_d = self.cal.decimal_reference_softmax(logits, temperature=temp, precision=60)

        self.assertTrue(math.isfinite(lse_f))
        self.assertTrue(all(math.isfinite(p) for p in probs_f))
        self.assertAlmostEqual(sum(probs_f), 1.0, places=9)
        self.assertLess(abs(lse_f - float(lse_d)), 1e-6)
        for pf, pd in zip(probs_f, probs_d):
            self.assertLess(abs(pf - float(pd)), 1e-6)

    def test_all_negative_extreme_logits_do_not_underflow_to_nan(self) -> None:
        logits = [-500.0, -501.0, -503.0]
        lse, probs = self.cal.stable_softmax(logits, temperature=1.0)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertGreater(probs[1], probs[2])

    def test_helmholtz_free_energy_rejects_ood_flat_negative_logits(self) -> None:
        ood_candidates = [
            SkuLogitInput("SF-TI2-030U", "Ti-GR2", 30.0, -3.5),
            SkuLogitInput("SF-C276-040U", "Hastelloy-C276", 40.0, -3.7),
            SkuLogitInput("SF-M400-010U", "Monel-400", 10.0, -4.0),
        ]
        res = self.cal.calibrate(ood_candidates, config_hash="cfg-1")
        self.assertTrue(res.is_ood_rejected)
        self.assertEqual(res.rejection_reason, "OOD_HIGH_FREE_ENERGY")
        self.assertGreater(res.helmholtz_free_energy, -2.25)

    def test_in_distribution_confident_candidate_passes_gate(self) -> None:
        ind_candidates = [
            SkuLogitInput("SF-TI2-030U", "Ti-GR2", 30.0, 9.2),
            SkuLogitInput("SF-C276-040U", "Hastelloy-C276", 40.0, 4.1),
            SkuLogitInput("SF-M400-010U", "Monel-400", 10.0, 2.0),
        ]
        res = self.cal.calibrate(ind_candidates, config_hash="cfg-1")
        self.assertFalse(res.is_ood_rejected)
        self.assertIsNone(res.rejection_reason)
        self.assertEqual(res.candidates[0].sku_id, "SF-TI2-030U")
        self.assertGreater(res.max_probability, 0.90)

    def test_empty_candidate_pool_returns_explicit_ood_rejection(self) -> None:
        res = self.cal.calibrate([], config_hash="cfg-1")
        self.assertTrue(res.is_ood_rejected)
        self.assertEqual(res.rejection_reason, "EMPTY_CANDIDATE_POOL")

    def test_ece_computation_and_invalid_temperature_guard(self) -> None:
        ece_perfect = self.cal.compute_ece([1.0, 0.0, 1.0], [1, 0, 1], num_bins=5)
        self.assertEqual(ece_perfect, 0.0)
        ece_miscal = self.cal.compute_ece([0.95, 0.95, 0.95], [0, 0, 1], num_bins=10)
        self.assertGreater(ece_miscal, 0.5)
        with self.assertRaises(ValueError):
            FilterLogitCalService(CalibratorConfig(temperature=0.0))


if __name__ == "__main__":
    unittest.main()
