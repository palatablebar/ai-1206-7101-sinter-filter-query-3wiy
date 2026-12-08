"""Unit tests for chloride_gate."""

from __future__ import annotations

import unittest

from sinter_filter_query.chloride_gate import (
    ChlorideGateService,
    InvalidPolicyWindowError,
    PolicyWindowConflictError,
)


class TestChlorideGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = ChlorideGateService()
        self.base_rules = [
            {
                "rule_id": "CL-HIGH-HOT",
                "domain": "high_chloride_hot",
                "blocked_alloys": ["SS304", "SS316L"],
                "required_alloys": ["Ti-GR2", "Hastelloy-C276", "Monel-400"],
                "min_chloride_ppm": 200.0,
                "min_temp_c": 55.0,
                "max_ph": 14.0,
                "effective_start_utc": "2026-06-01T08:00:00+08:00",
                "effective_end_utc": "2026-07-01T00:00:00Z",
                "priority": 100,
                "reason_code": "BLOCK_CHLORIDE_STRESS_CORROSION",
            }
        ]

    def test_blocks_316l_and_304_under_high_chloride_hot_condition(self) -> None:
        dec = self.gate.evaluate(
            candidate_alloys=["SS316L", "SS304"],
            chloride_ppm=2000.0,
            temp_c=120.0,
            ph=6.5,
            raw_rules=self.base_rules,
            config_hash="cfg-1",
            eval_time_utc="2026-06-15T12:00:00Z",
        )
        self.assertFalse(dec.allowed)
        self.assertEqual(set(dec.blocked_candidates), {"SS316L", "SS304"})
        self.assertEqual(dec.corrosion_severity, "CRITICAL_SCC")
        self.assertIn("Ti-GR2", dec.recommended_alloys)
        self.assertIn("Hastelloy-C276", dec.recommended_alloys)

    def test_allows_ti_gr2_and_hastelloy_under_same_condition(self) -> None:
        dec = self.gate.evaluate(
            candidate_alloys=["Ti-GR2", "Hastelloy-C276"],
            chloride_ppm=2000.0,
            temp_c=120.0,
            ph=6.5,
            raw_rules=self.base_rules,
            config_hash="cfg-1",
            eval_time_utc="2026-06-15T12:00:00Z",
        )
        self.assertTrue(dec.allowed)
        self.assertEqual(dec.blocked_candidates, ())

    def test_utc_half_open_boundary_start_inclusive_end_exclusive(self) -> None:
        at_start = self.gate.evaluate(
            candidate_alloys=["SS316L"],
            chloride_ppm=1000.0,
            temp_c=80.0,
            ph=7.0,
            raw_rules=self.base_rules,
            config_hash="cfg-1",
            eval_time_utc="2026-06-01T00:00:00Z",
        )
        self.assertFalse(at_start.allowed)
        at_end = self.gate.evaluate(
            candidate_alloys=["SS316L"],
            chloride_ppm=1000.0,
            temp_c=80.0,
            ph=7.0,
            raw_rules=self.base_rules,
            config_hash="cfg-1",
            eval_time_utc="2026-07-01T00:00:00Z",
        )
        self.assertTrue(at_end.allowed)
        self.assertEqual(at_end.matched_rule_ids, ())

    def test_adjacent_half_open_windows_do_not_conflict(self) -> None:
        adjacent_rules = [
            dict(self.base_rules[0], rule_id="WIN-1", effective_end_utc="2026-07-01T00:00:00Z"),
            dict(
                self.base_rules[0],
                rule_id="WIN-2",
                effective_start_utc="2026-07-01T00:00:00Z",
                effective_end_utc="2026-08-01T00:00:00Z",
            ),
        ]
        _, conflicts, _ = self.gate.compile_rules(adjacent_rules, config_hash="adj", strict_overlap=True)
        self.assertEqual(conflicts, ())

    def test_same_domain_overlapping_windows_detected_and_strict_rejected(self) -> None:
        overlapping = [
            dict(self.base_rules[0], rule_id="OV-A", priority=100),
            dict(
                self.base_rules[0],
                rule_id="OV-B",
                priority=80,
                effective_start_utc="2026-06-15T00:00:00Z",
                effective_end_utc="2026-07-15T00:00:00Z",
            ),
        ]
        with self.assertRaises(PolicyWindowConflictError) as ctx:
            self.gate.compile_rules(overlapping, config_hash="ov-strict", strict_overlap=True)
        self.assertEqual(len(ctx.exception.conflicts), 1)
        self.assertEqual(ctx.exception.conflicts[0].overlap_start_utc, "2026-06-15T00:00:00Z")
        self.assertEqual(ctx.exception.conflicts[0].overlap_end_utc, "2026-07-01T00:00:00Z")

        dec = self.gate.evaluate(
            candidate_alloys=["SS316L"],
            chloride_ppm=500.0,
            temp_c=80.0,
            ph=7.0,
            raw_rules=overlapping,
            config_hash="ov-warn",
            eval_time_utc="2026-06-20T00:00:00Z",
        )
        self.assertIn("OVERLAP_CONFLICT_DETECTED", dec.reason_codes)

    def test_invalid_window_and_cache_invalidation(self) -> None:
        bad_rule = [dict(self.base_rules[0], effective_end_utc="2026-05-01T00:00:00Z")]
        with self.assertRaises(InvalidPolicyWindowError):
            self.gate.compile_rules(bad_rule, config_hash="bad")

        self.gate.evaluate(
            candidate_alloys=["Ti-GR2"],
            chloride_ppm=50.0,
            temp_c=30.0,
            ph=7.0,
            raw_rules=self.base_rules,
            config_hash="cfg-a",
            eval_time_utc="2026-06-15T00:00:00Z",
        )
        self.assertEqual(self.gate.cache_status()["compiled_rule_sets"], 1)
        evicted = self.gate.invalidate_cache("cfg-b")
        self.assertEqual(evicted, 1)
        self.assertEqual(self.gate.cache_status()["active_config_hash"], "cfg-b")


if __name__ == "__main__":
    unittest.main()
