"""Data contracts for directive revision DAGs, Tarjan SCC cycle breaking, and UTC validity windows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


OBSOLETE_STATUSES = frozenset({"SUPERSEDED", "REVOKED", "OBSOLETE", "DRAFT", "WITHDRAWN"})


@dataclass(frozen=True)
class DirectiveRevisionNode:
    directive_id: str
    clause_family: str
    edition_no: int
    status: str
    supersedes_ids: tuple[str, ...]
    powerhouse_zone: str
    unit_id: str
    effective_from: str
    effective_until: str | None
    raw_record: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DirectiveRevisionNode":
        return cls(
            directive_id=str(payload["directive_id"]),
            clause_family=str(payload.get("clause_family", payload["directive_id"])),
            edition_no=int(payload.get("edition_no", 1)),
            status=str(payload.get("status", "ACTIVE")).upper(),
            supersedes_ids=tuple(str(s) for s in payload.get("supersedes_ids", ())),
            powerhouse_zone=str(payload.get("powerhouse_zone", "")),
            unit_id=str(payload.get("unit_id", "")),
            effective_from=str(payload["effective_from"]),
            effective_until=str(payload["effective_until"]) if payload.get("effective_until") else None,
            raw_record=dict(payload),
        )


@dataclass(frozen=True)
class BlockedDirective:
    directive_id: str
    edition_no: int
    reason_code: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "directive_id": self.directive_id,
            "edition_no": self.edition_no,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class OverlapConflict:
    clause_family: str
    powerhouse_zone: str
    unit_id: str
    winner_id: str
    quarantined_id: str
    overlap_start_utc: int
    overlap_end_utc: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_family": self.clause_family,
            "powerhouse_zone": self.powerhouse_zone,
            "unit_id": self.unit_id,
            "winner_id": self.winner_id,
            "quarantined_id": self.quarantined_id,
            "overlap_start_utc": self.overlap_start_utc,
            "overlap_end_utc": self.overlap_end_utc,
        }


@dataclass(frozen=True)
class RevisionResolutionResult:
    as_of_utc: int
    config_hash: str
    cache_hit: bool
    active_records: tuple[dict[str, Any], ...]
    active_ids: frozenset[str]
    blocked_directives: tuple[BlockedDirective, ...]
    blocked_ids: frozenset[str]
    cycle_paths: tuple[tuple[str, ...], ...]
    broken_edges: tuple[tuple[str, str], ...]
    overlap_conflicts: tuple[OverlapConflict, ...]
    topological_order: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_utc": self.as_of_utc,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "active_ids": sorted(self.active_ids),
            "blocked_ids": sorted(self.blocked_ids),
            "blocked_directives": [b.to_dict() for b in self.blocked_directives],
            "cycle_paths": [list(c) for c in self.cycle_paths],
            "broken_edges": [list(e) for e in self.broken_edges],
            "overlap_conflicts": [o.to_dict() for o in self.overlap_conflicts],
            "topological_order": list(self.topological_order),
        }
