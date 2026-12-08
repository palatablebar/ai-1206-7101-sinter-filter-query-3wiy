"""Offline retrieval evaluator with explicit empty-relevant and all-negative safeguards."""

from __future__ import annotations

import math
from typing import Any, Sequence

from sinter_filter_query.filter_eval_probe.contracts import (
    EvalQueryCase,
    EvalStatusCode,
    EvalSuiteSummary,
    QueryEvalMetrics,
)


class FilterEvalProbeService:
    """Computes MRR, NDCG@k, Recall@k, and empty/all-negative bucket diagnostics."""

    def __init__(self, default_k_values: tuple[int, ...] = (1, 3, 5)) -> None:
        self.default_k_values = tuple(sorted({int(k) for k in default_k_values if int(k) > 0}))
        if not self.default_k_values:
            raise ValueError("default_k_values must contain at least one positive integer")

    @staticmethod
    def _dedup_preserve_order(items: Sequence[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    @staticmethod
    def _dcg_at_k(ranked_preds: Sequence[str], rel_set: set[str], k: int) -> float:
        dcg = 0.0
        for rank_idx, sku in enumerate(ranked_preds[:k], start=1):
            if sku in rel_set:
                dcg += 1.0 / math.log2(rank_idx + 1)
        return dcg

    @staticmethod
    def _ideal_dcg(num_relevant: int, k: int) -> float:
        ideal_len = min(num_relevant, k)
        idcg = 0.0
        for rank_idx in range(1, ideal_len + 1):
            idcg += 1.0 / math.log2(rank_idx + 1)
        return idcg

    def evaluate_case(
        self,
        case: EvalQueryCase,
        k_values: Sequence[int] | None = None,
    ) -> QueryEvalMetrics:
        """Evaluate a single query case with zero-division protection on empty sets."""
        ks = tuple(sorted({int(k) for k in (k_values or self.default_k_values) if int(k) > 0}))
        rel_list = self._dedup_preserve_order(case.relevant_skus)
        rel_set = set(rel_list)
        preds = self._dedup_preserve_order(case.predicted_skus)

        if not rel_set:
            return QueryEvalMetrics(
                query_id=case.query_id,
                status_code=EvalStatusCode.EMPTY_RELEVANT_SET,
                mrr=None,
                ndcg_at_k={k: None for k in ks},
                recall_at_k={k: None for k in ks},
                hit_count=0,
                ideal_dcg=0.0,
            )

        max_k = max(ks)
        max_idcg = self._ideal_dcg(len(rel_set), max_k)

        if not preds:
            return QueryEvalMetrics(
                query_id=case.query_id,
                status_code=EvalStatusCode.EMPTY_PREDICTIONS,
                mrr=0.0,
                ndcg_at_k={k: 0.0 for k in ks},
                recall_at_k={k: 0.0 for k in ks},
                hit_count=0,
                ideal_dcg=round(max_idcg, 8),
            )

        first_hit_rank: int | None = None
        for rank_idx, sku in enumerate(preds, start=1):
            if sku in rel_set:
                first_hit_rank = rank_idx
                break

        total_hits = sum(1 for sku in preds if sku in rel_set)
        if total_hits == 0:
            return QueryEvalMetrics(
                query_id=case.query_id,
                status_code=EvalStatusCode.ALL_NEGATIVE_BUCKET,
                mrr=0.0,
                ndcg_at_k={k: 0.0 for k in ks},
                recall_at_k={k: 0.0 for k in ks},
                hit_count=0,
                ideal_dcg=round(max_idcg, 8),
            )

        mrr = 1.0 / first_hit_rank if first_hit_rank is not None else 0.0
        ndcg_map: dict[int, float | None] = {}
        recall_map: dict[int, float | None] = {}
        for k in ks:
            idcg_k = self._ideal_dcg(len(rel_set), k)
            dcg_k = self._dcg_at_k(preds, rel_set, k)
            ndcg_map[k] = round(dcg_k / idcg_k, 8) if idcg_k > 0.0 else 0.0
            hits_k = sum(1 for sku in preds[:k] if sku in rel_set)
            recall_map[k] = round(hits_k / len(rel_set), 8)

        return QueryEvalMetrics(
            query_id=case.query_id,
            status_code=EvalStatusCode.OK,
            mrr=round(mrr, 8),
            ndcg_at_k=ndcg_map,
            recall_at_k=recall_map,
            hit_count=total_hits,
            ideal_dcg=round(max_idcg, 8),
        )

    @staticmethod
    def parse_cases(raw_cases: Sequence[EvalQueryCase | dict[str, Any]]) -> list[EvalQueryCase]:
        parsed: list[EvalQueryCase] = []
        for idx, item in enumerate(raw_cases):
            if isinstance(item, EvalQueryCase):
                parsed.append(item)
            else:
                parsed.append(
                    EvalQueryCase(
                        query_id=str(item.get("query_id") or f"Q-{idx + 1:03d}"),
                        raw_query=str(item.get("raw_query", "")),
                        relevant_skus=tuple(str(s) for s in item.get("relevant_skus", ())),
                        predicted_skus=tuple(str(s) for s in item.get("predicted_skus", ())),
                        is_ood_query=bool(item.get("is_ood_query", False)),
                        predicted_ood_rejected=bool(item.get("predicted_ood_rejected", False)),
                    )
                )
        return parsed

    def evaluate_suite(
        self,
        raw_cases: Sequence[EvalQueryCase | dict[str, Any]],
        k_values: Sequence[int] | None = None,
    ) -> EvalSuiteSummary:
        """Evaluate a full query suite and bucketize empty truth / empty prediction / all-negative."""
        ks = tuple(sorted({int(k) for k in (k_values or self.default_k_values) if int(k) > 0}))
        if not ks:
            raise ValueError("k_values must contain positive integers")

        cases = self.parse_cases(raw_cases)
        per_query: list[QueryEvalMetrics] = []
        empty_rel = 0
        empty_pred = 0
        all_neg = 0
        evaluable: list[QueryEvalMetrics] = []
        ood_correct = 0

        for case in cases:
            qm = self.evaluate_case(case, k_values=ks)
            per_query.append(qm)
            if qm.status_code == EvalStatusCode.EMPTY_RELEVANT_SET:
                empty_rel += 1
            else:
                evaluable.append(qm)
                if qm.status_code == EvalStatusCode.EMPTY_PREDICTIONS:
                    empty_pred += 1
                elif qm.status_code == EvalStatusCode.ALL_NEGATIVE_BUCKET:
                    all_neg += 1
            if bool(case.is_ood_query) == bool(case.predicted_ood_rejected):
                ood_correct += 1

        n_eval = len(evaluable)
        if n_eval == 0:
            mean_mrr = 0.0
            mean_ndcg = {k: 0.0 for k in ks}
            mean_recall = {k: 0.0 for k in ks}
        else:
            mean_mrr = round(sum(float(q.mrr or 0.0) for q in evaluable) / n_eval, 8)
            mean_ndcg = {
                k: round(sum(float(q.ndcg_at_k[k] or 0.0) for q in evaluable) / n_eval, 8)
                for k in ks
            }
            mean_recall = {
                k: round(sum(float(q.recall_at_k[k] or 0.0) for q in evaluable) / n_eval, 8)
                for k in ks
            }

        ood_acc = round(ood_correct / len(cases), 8) if cases else None
        return EvalSuiteSummary(
            total_queries=len(cases),
            evaluable_queries=n_eval,
            empty_relevant_count=empty_rel,
            empty_prediction_count=empty_pred,
            all_negative_count=all_neg,
            mean_mrr=mean_mrr,
            mean_ndcg_at_k=mean_ndcg,
            mean_recall_at_k=mean_recall,
            ood_rejection_accuracy=ood_acc,
            per_query=tuple(per_query),
        )
