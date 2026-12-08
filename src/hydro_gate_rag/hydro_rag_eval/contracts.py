"""Data contracts and safe bucket status enums for offline hydropower RAG evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class BucketStatus:
    NORMAL = "NORMAL"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


@dataclass(frozen=True)
class EvalQueryCase:
    query_id: str
    relevant_ids: tuple[str, ...]
    predicted_ids: tuple[str, ...]
    cited_ids: tuple[str, ...] = ()
    supported_sentences: int = 0
    total_sentences: int = 0
    obsolete_cited: bool = False
    acl_leaked: bool = False
    abstained: bool = False

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "EvalQueryCase":
        return cls(
            query_id=str(payload["query_id"]),
            relevant_ids=tuple(str(x) for x in payload.get("relevant_ids", ())),
            predicted_ids=tuple(str(x) for x in payload.get("predicted_ids", ())),
            cited_ids=tuple(str(x) for x in payload.get("cited_ids", ())),
            supported_sentences=int(payload.get("supported_sentences", 0)),
            total_sentences=int(payload.get("total_sentences", 0)),
            obsolete_cited=bool(payload.get("obsolete_cited", False)),
            acl_leaked=bool(payload.get("acl_leaked", False)),
            abstained=bool(payload.get("abstained", False)),
        )


@dataclass(frozen=True)
class PerQueryEvalResult:
    query_id: str
    status_code: str
    recall_at_k: float
    ndcg_at_k: float
    mrr: float
    citation_faithfulness: float
    abstention_correct: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "status_code": self.status_code,
            "recall_at_k": round(self.recall_at_k, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "mrr": round(self.mrr, 6),
            "citation_faithfulness": round(self.citation_faithfulness, 6),
            "abstention_correct": self.abstention_correct,
        }


@dataclass(frozen=True)
class EvalSuiteReport:
    k: int
    total_queries: int
    positive_queries: int
    empty_relevant_count: int
    empty_predictions_count: int
    bucket_status: str
    recall_at_k: float
    ndcg_at_k: float
    mrr: float
    citation_faithfulness: float
    abstention_accuracy: float
    obsolete_leak_rate: float
    acl_leak_rate: float
    per_query_results: tuple[PerQueryEvalResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "total_queries": self.total_queries,
            "positive_queries": self.positive_queries,
            "empty_relevant_count": self.empty_relevant_count,
            "empty_predictions_count": self.empty_predictions_count,
            "bucket_status": self.bucket_status,
            "recall_at_k": round(self.recall_at_k, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "mrr": round(self.mrr, 6),
            "citation_faithfulness": round(self.citation_faithfulness, 6),
            "abstention_accuracy": round(self.abstention_accuracy, 6),
            "obsolete_leak_rate": round(self.obsolete_leak_rate, 6),
            "acl_leak_rate": round(self.acl_leak_rate, 6),
            "per_query_results": [r.to_dict() for r in self.per_query_results],
        }
