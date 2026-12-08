"""Unit tests for alloy_alias_dag."""

from __future__ import annotations

import unittest

from sinter_filter_query.alloy_alias_dag import AliasCycleError, AlloyAliasDagService


class TestAlloyAliasDag(unittest.TestCase):
    def setUp(self) -> None:
        self.dag = AlloyAliasDagService()
        self.cyclic_edges = [
            {"source": "钛棒", "target": "TA2", "log_prob": -0.1, "safety_rank": 40},
            {"source": "TA2", "target": "Ti-GR2", "log_prob": -0.05, "safety_rank": 90},
            {"source": "Ti-GR2", "target": "钛棒", "log_prob": -0.4, "safety_rank": 40},
            {"source": "Ti-GR2", "target": "Grade2-Sinter", "log_prob": -0.12, "safety_rank": 95},
        ]

    def test_tarjan_scc_collapses_cycle_into_acyclic_dag(self) -> None:
        comp = self.dag.compile_dag(self.cyclic_edges, config_hash="hash-v1", strict_cycle_check=False)
        self.assertTrue(comp.had_cycles)
        self.assertEqual(len(comp.scc_components), 1)
        scc = comp.scc_components[0]
        self.assertEqual(scc.representative, "Ti-GR2")
        self.assertEqual(set(scc.members), {"钛棒", "TA2", "Ti-GR2"})
        self.assertEqual(len(comp.topological_order), len(comp.nodes))
        self.assertEqual(comp.topological_order, ("Ti-GR2", "Grade2-Sinter"))

    def test_strict_cycle_mode_raises_explicit_cycle_path(self) -> None:
        with self.assertRaises(AliasCycleError) as ctx:
            self.dag.compile_dag(self.cyclic_edges, config_hash="hash-strict", strict_cycle_check=True)
        path = ctx.exception.cycle_path
        self.assertGreaterEqual(len(path), 3)
        self.assertEqual(path[0], path[-1])

    def test_self_loop_detected_in_strict_mode_and_collapsed_otherwise(self) -> None:
        edges = [{"source": "C276", "target": "C276", "log_prob": -0.2, "safety_rank": 80}]
        with self.assertRaises(AliasCycleError) as ctx:
            self.dag.compile_dag(edges, config_hash="self-strict", strict_cycle_check=True)
        self.assertEqual(ctx.exception.cycle_path, ("C276", "C276"))

        comp = self.dag.compile_dag(edges, config_hash="self-condense", strict_cycle_check=False)
        self.assertTrue(comp.had_cycles)
        self.assertEqual(comp.condensed_edges, {})

    def test_order_invariance_under_edge_permutation(self) -> None:
        reversed_edges = list(reversed(self.cyclic_edges))
        c1 = AlloyAliasDagService().compile_dag(self.cyclic_edges, config_hash="h1")
        c2 = AlloyAliasDagService().compile_dag(reversed_edges, config_hash="h1")
        self.assertEqual(c1.topological_order, c2.topological_order)
        self.assertEqual(c1.scc_components, c2.scc_components)

    def test_length_normalized_beam_search_and_cache_hit(self) -> None:
        edges = [
            {"source": "哈氏合金", "target": "C-276", "log_prob": -0.05, "safety_rank": 70},
            {"source": "C-276", "target": "Hastelloy-C276", "log_prob": -0.04, "safety_rank": 95},
            {"source": "哈氏合金", "target": "Alloy-C", "log_prob": -0.35, "safety_rank": 60},
        ]
        r1 = self.dag.beam_rewrite("哈氏合金", edges, config_hash="cfg-1", beam_width=3)
        self.assertFalse(r1.cache_hit)
        self.assertEqual(r1.candidates[0].canonical_term, "Hastelloy-C276")
        r2 = self.dag.beam_rewrite("哈氏合金", edges, config_hash="cfg-1", beam_width=3)
        self.assertTrue(r2.cache_hit)
        self.assertEqual(r1.candidates, r2.candidates)

    def test_cache_invalidation_on_config_hash_change(self) -> None:
        edges = [{"source": "316L", "target": "SS316L", "log_prob": -0.05, "safety_rank": 30}]
        self.dag.beam_rewrite("316L", edges, config_hash="cfg-a")
        self.assertEqual(self.dag.cache_status()["rewrite_entries"], 1)
        evicted = self.dag.invalidate_cache("cfg-b")
        self.assertGreaterEqual(evicted, 2)
        self.assertEqual(self.dag.cache_status()["active_config_hash"], "cfg-b")
        r_new = self.dag.beam_rewrite("316L", edges, config_hash="cfg-b")
        self.assertFalse(r_new.cache_hit)


if __name__ == "__main__":
    unittest.main()
