"""Unit tests for filter_eval_probe."""

from __future__ import annotations

import math
import unittest

from sinter_filter_query.filter_eval_probe import (
    EvalQueryCase,
    EvalStatusCode,
    FilterEvalProbeService,
)


class TestFilterEvalProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = FilterEvalProbeService(default_k_values=(1, 3, 5))

    def test_exact_mrr_ndcg_recall_math(self) -> None:
        case = EvalQueryCase(
            query_id="Q1",
            raw_query="300目钛棒",
            relevant_skus=("SKU-A", "SKU-B"),
            predicted_skus=("SKU-X", "SKU-A", "SKU-B"),
        )
        m = self.probe.evaluate_case(case, k_values=(1, 3))
        self.assertEqual(m.status_code, EvalStatusCode.OK)
        self.assertAlmostEqual(m.mrr or 0.0, 0.5, places=6)
        self.assertAlmostEqual(m.recall_at_k[1] or 0.0, 0.0, places=6)
        self.assertAlmostEqual(m.recall_at_k[3] or 0.0, 1.0, places=6)
        dcg3 = 1.0 / math.log2(3) + 1.0 / math.log2(4)
        idcg3 = 1.0 / math.log2(2) + 1.0 / math.log2(3)
        self.assertAlmostEqual(m.ndcg_at_k[3] or 0.0, dcg3 / idcg3, places=6)

    def test_empty_relevant_set_returns_explicit_status_without_zero_division(self) -> None:
        case = EvalQueryCase(
            query_id="Q-EMPTY-REL",
            raw_query="unknown ceramic tube",
            relevant_skus=(),
            predicted_skus=("SF-316L-020M",),
        )
        m = self.probe.evaluate_case(case)
        self.assertEqual(m.status_code, EvalStatusCode.EMPTY_RELEVANT_SET)
        self.assertEqual(m.ideal_dcg, 0.0)
        self.assertIsNone(m.mrr)
        self.assertIsNone(m.ndcg_at_k[3])

    def test_empty_predictions_vs_all_negative_bucket_distinction(self) -> None:
        empty_pred = EvalQueryCase("Q-EP", "5um 316L", ("SF-316L-005P",), ())
        all_neg = EvalQueryCase("Q-AN", "10um Monel", ("SF-M400-010U",), ("SF-304-050M",))

        m_ep = self.probe.evaluate_case(empty_pred)
        m_an = self.probe.evaluate_case(all_neg)
        self.assertEqual(m_ep.status_code, EvalStatusCode.EMPTY_PREDICTIONS)
        self.assertEqual(m_an.status_code, EvalStatusCode.ALL_NEGATIVE_BUCKET)
        self.assertEqual(m_ep.mrr, 0.0)
        self.assertEqual(m_an.mrr, 0.0)

    def test_duplicate_predictions_cannot_inflate_recall(self) -> None:
        case = EvalQueryCase(
            query_id="Q-DUP",
            raw_query="40um C276",
            relevant_skus=("SKU-1", "SKU-2"),
            predicted_skus=("SKU-1", "SKU-1", "SKU-1"),
        )
        m = self.probe.evaluate_case(case, k_values=(3,))
        self.assertAlmostEqual(m.recall_at_k[3] or 0.0, 0.5, places=6)
        self.assertEqual(m.hit_count, 1)

    def test_suite_all_empty_relevant_sets_returns_zero_means_safely(self) -> None:
        suite = self.probe.evaluate_suite(
            [
                {"query_id": "E1", "raw_query": "x", "relevant_skus": [], "predicted_skus": ["A"]},
                {"query_id": "E2", "raw_query": "y", "relevant_skus": [], "predicted_skus": []},
            ]
        )
        self.assertEqual(suite.total_queries, 2)
        self.assertEqual(suite.evaluable_queries, 0)
        self.assertEqual(suite.empty_relevant_count, 2)
        self.assertEqual(suite.mean_mrr, 0.0)
        self.assertEqual(suite.mean_ndcg_at_k[3], 0.0)

    def test_mixed_suite_bucket_counts_and_ood_accuracy(self) -> None:
        suite = self.probe.evaluate_suite(
            [
                {"query_id": "1", "relevant_skus": ["A"], "predicted_skus": ["A"], "is_ood_query": False, "predicted_ood_rejected": False},
                {"query_id": "2", "relevant_skus": [], "predicted_skus": ["B"], "is_ood_query": True, "predicted_ood_rejected": True},
                {"query_id": "3", "relevant_skus": ["C"], "predicted_skus": [], "is_ood_query": False, "predicted_ood_rejected": False},
                {"query_id": "4", "relevant_skus": ["D"], "predicted_skus": ["Z"], "is_ood_query": False, "predicted_ood_rejected": True},
            ]
        )
        self.assertEqual(suite.evaluable_queries, 3)
        self.assertEqual(suite.empty_relevant_count, 1)
        self.assertEqual(suite.empty_prediction_count, 1)
        self.assertEqual(suite.all_negative_count, 1)
        self.assertAlmostEqual(suite.mean_mrr, 1.0 / 3.0, places=6)
        self.assertAlmostEqual(suite.ood_rejection_accuracy or 0.0, 0.75, places=6)


if __name__ == "__main__":
    unittest.main()
