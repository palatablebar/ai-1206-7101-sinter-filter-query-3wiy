"""Data contracts for filter_eval_probe."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class EvalStatusCode:
    """Explicit evaluation bucket states preventing zero-division on empty truth/predictions."""

    OK = "OK"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


@dataclass(frozen=True)
class EvalQueryCase:
    """Single offline query relevance test case."""

    query_id: str
    raw_query: str
    relevant_skus: tuple[str, ...]
    predicted_skus: tuple[str, ...]
    is_ood_query: bool = False
    predicted_ood_rejected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "raw_query": self.raw_query,
            "relevant_skus": list(self.relevant_skus),
            "predicted_skus": list(self.predicted_skus),
            "is_ood_query": self.is_ood_query,
            "predicted_ood_rejected": self.predicted_ood_rejected,
        }


@dataclass(frozen=True)
class QueryEvalMetrics:
    """Per-query MRR, NDCG@k, Recall@k, and explicit empty/negative bucket status."""

    query_id: str
    status_code: str
    mrr: float | None
    ndcg_at_k: dict[int, float | None]
    recall_at_k: dict[int, float | None]
    hit_count: int
    ideal_dcg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "status_code": self.status_code,
            "mrr": self.mrr,
            "ndcg_at_k": {str(k): v for k, v in self.ndcg_at_k.items()},
            "recall_at_k": {str(k): v for k, v in self.recall_at_k.items()},
            "hit_count": self.hit_count,
            "ideal_dcg": self.ideal_dcg,
        }


@dataclass(frozen=True)
class EvalSuiteSummary:
    """Aggregated offline evaluation metrics across evaluable and empty-set buckets."""

    total_queries: int
    evaluable_queries: int
    empty_relevant_count: int
    empty_prediction_count: int
    all_negative_count: int
    mean_mrr: float
    mean_ndcg_at_k: dict[int, float]
    mean_recall_at_k: dict[int, float]
    ood_rejection_accuracy: float | None
    per_query: tuple[QueryEvalMetrics, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_queries": self.total_queries,
            "evaluable_queries": self.evaluable_queries,
            "empty_relevant_count": self.empty_relevant_count,
            "empty_prediction_count": self.empty_prediction_count,
            "all_negative_count": self.all_negative_count,
            "mean_mrr": self.mean_mrr,
            "mean_ndcg_at_k": {str(k): v for k, v in self.mean_ndcg_at_k.items()},
            "mean_recall_at_k": {str(k): v for k, v in self.mean_recall_at_k.items()},
            "ood_rejection_accuracy": self.ood_rejection_accuracy,
            "per_query": [q.to_dict() for q in self.per_query],
        }
