"""Data contracts and thresholds for sentence-level grounding and Helmholtz OOD abstention."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GroundingPolicy:
    temperature: float = 1.25
    ood_max_free_energy: float = -1.6
    min_top_prob: float = 0.28
    min_sentence_token_coverage: float = 0.35
    min_query_clause_overlap: int = 2
    require_numeric_consistency: bool = True

    def validate(self) -> None:
        if self.temperature <= 0.0:
            raise ValueError("temperature must be strictly positive")
        if not (0.0 <= self.min_top_prob <= 1.0):
            raise ValueError("min_top_prob must be in [0, 1]")
        if not (0.0 <= self.min_sentence_token_coverage <= 1.0):
            raise ValueError("min_sentence_token_coverage must be in [0, 1]")


@dataclass(frozen=True)
class SentenceVerification:
    sentence_index: int
    sentence_text: str
    cited_directive_id: str | None
    token_coverage: float
    numeric_consistent: bool
    obsolete_or_denied_cited: bool
    supported: bool
    failure_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "sentence_text": self.sentence_text,
            "cited_directive_id": self.cited_directive_id,
            "token_coverage": round(self.token_coverage, 4),
            "numeric_consistent": self.numeric_consistent,
            "obsolete_or_denied_cited": self.obsolete_or_denied_cited,
            "supported": self.supported,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class VerifiedStep:
    step_no: int
    directive_id: str
    edition_no: int
    powerhouse_zone: str
    unit_id: str
    instruction: str
    support_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_no": self.step_no,
            "directive_id": self.directive_id,
            "edition_no": self.edition_no,
            "powerhouse_zone": self.powerhouse_zone,
            "unit_id": self.unit_id,
            "instruction": self.instruction,
            "support_score": round(self.support_score, 4),
        }


@dataclass(frozen=True)
class GroundedChecklistResult:
    decision_status: str
    refusal_reason: str
    helmholtz_free_energy: float
    logsumexp_value: float
    calibrated_top_prob: float
    ood_triggered: bool
    checklist_steps: tuple[VerifiedStep, ...]
    cited_directive_ids: tuple[str, ...]
    sentence_verifications: tuple[SentenceVerification, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_status": self.decision_status,
            "refusal_reason": self.refusal_reason,
            "helmholtz_free_energy": round(self.helmholtz_free_energy, 6),
            "logsumexp_value": round(self.logsumexp_value, 6),
            "calibrated_top_prob": round(self.calibrated_top_prob, 6),
            "ood_triggered": self.ood_triggered,
            "cited_directive_ids": list(self.cited_directive_ids),
            "checklist_steps": [s.to_dict() for s in self.checklist_steps],
            "sentence_verifications": [v.to_dict() for v in self.sentence_verifications],
        }
