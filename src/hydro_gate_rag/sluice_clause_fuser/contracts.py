"""Data contracts for scale-invariant BM25 + dense embedding RRF clause retrieval."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RetrievalChannelConfig:
    top_k: int = 5
    rrf_k: int = 60
    sparse_weight: float = 1.0
    dense_weight: float = 1.0
    sparse_scale: float = 1.0
    dense_scale: float = 1.0
    embedding_dim: int = 64
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    ips_debias_enabled: bool = True

    def validate(self) -> None:
        if self.top_k < 1:
            raise ValueError("top_k must be >= 1")
        if self.rrf_k < 1:
            raise ValueError("rrf_k must be >= 1")
        if self.sparse_scale <= 0.0 or self.dense_scale <= 0.0:
            raise ValueError("channel scale multipliers must be strictly positive")
        if self.embedding_dim < 8:
            raise ValueError("embedding_dim must be >= 8")


@dataclass(frozen=True)
class FusedClauseCandidate:
    directive_id: str
    edition_no: int
    powerhouse_zone: str
    unit_id: str
    clause_title: str
    clause_body: str
    sparse_raw_score: float
    dense_raw_score: float
    sparse_rank: int
    dense_rank: int
    rrf_score: float
    ips_weight: float
    matched_terms: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "directive_id": self.directive_id,
            "edition_no": self.edition_no,
            "powerhouse_zone": self.powerhouse_zone,
            "unit_id": self.unit_id,
            "clause_title": self.clause_title,
            "clause_body": self.clause_body,
            "sparse_raw_score": round(self.sparse_raw_score, 6),
            "dense_raw_score": round(self.dense_raw_score, 6),
            "sparse_rank": self.sparse_rank,
            "dense_rank": self.dense_rank,
            "rrf_score": round(self.rrf_score, 8),
            "ips_weight": round(self.ips_weight, 6),
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class HybridRetrievalResult:
    query_text: str
    corpus_size: int
    query_terms: tuple[str, ...]
    candidates: tuple[FusedClauseCandidate, ...]
    sparse_ordering: tuple[str, ...]
    dense_ordering: tuple[str, ...]
    fused_ordering: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_text": self.query_text,
            "corpus_size": self.corpus_size,
            "query_terms": list(self.query_terms),
            "sparse_ordering": list(self.sparse_ordering),
            "dense_ordering": list(self.dense_ordering),
            "fused_ordering": list(self.fused_ordering),
            "candidates": [c.to_dict() for c in self.candidates],
        }
