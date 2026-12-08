"""Contracts and clearance hierarchy definitions for pre-retrieval powerhouse ACL pruning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_CLEARANCE_RANKS: dict[str, int] = {
    "L1_TRAINEE": 1,
    "L2_OPERATOR": 2,
    "L3_SHIFT_LEAD": 3,
    "L4_CHIEF_ENG": 4,
}


@dataclass(frozen=True)
class OperatorPrincipal:
    operator_id: str
    display_name: str
    clearance_level: str
    allowed_zones: frozenset[str]
    allowed_units: frozenset[str]
    active_permits: frozenset[str] = field(default_factory=frozenset)
    deny_tags: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "OperatorPrincipal":
        return cls(
            operator_id=str(payload["operator_id"]),
            display_name=str(payload.get("display_name", payload["operator_id"])),
            clearance_level=str(payload.get("clearance_level", "L1_TRAINEE")),
            allowed_zones=frozenset(str(z) for z in payload.get("allowed_zones", ())),
            allowed_units=frozenset(str(u) for u in payload.get("allowed_units", ())),
            active_permits=frozenset(str(p) for p in payload.get("active_permits", ())),
            deny_tags=frozenset(str(t) for t in payload.get("deny_tags", ())),
        )

    def to_cache_key(self) -> tuple[Any, ...]:
        return (
            self.operator_id,
            self.clearance_level,
            tuple(sorted(self.allowed_zones)),
            tuple(sorted(self.allowed_units)),
            tuple(sorted(self.active_permits)),
            tuple(sorted(self.deny_tags)),
        )


@dataclass(frozen=True)
class ClauseAccessSpec:
    directive_id: str
    edition_no: int
    powerhouse_zone: str
    unit_id: str
    min_clearance: str
    required_permit: str = ""
    risk_tags: frozenset[str] = field(default_factory=frozenset)
    raw_record: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ClauseAccessSpec":
        return cls(
            directive_id=str(payload["directive_id"]),
            edition_no=int(payload.get("edition_no", 1)),
            powerhouse_zone=str(payload["powerhouse_zone"]),
            unit_id=str(payload["unit_id"]),
            min_clearance=str(payload.get("min_clearance", "L2_OPERATOR")),
            required_permit=str(payload.get("required_permit", "") or ""),
            risk_tags=frozenset(str(t) for t in payload.get("risk_tags", ())),
            raw_record=dict(payload),
        )


@dataclass(frozen=True)
class AclDenyRecord:
    directive_id: str
    edition_no: int
    powerhouse_zone: str
    unit_id: str
    reason_code: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "directive_id": self.directive_id,
            "edition_no": self.edition_no,
            "powerhouse_zone": self.powerhouse_zone,
            "unit_id": self.unit_id,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AclPruneResult:
    operator_id: str
    config_hash: str
    cache_hit: bool
    authorized_records: tuple[dict[str, Any], ...]
    authorized_ids: frozenset[str]
    denied_records: tuple[AclDenyRecord, ...]
    denied_ids: frozenset[str]
    total_input_count: int
    authorized_count: int
    denied_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "operator_id": self.operator_id,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "total_input_count": self.total_input_count,
            "authorized_count": self.authorized_count,
            "denied_count": self.denied_count,
            "authorized_ids": sorted(self.authorized_ids),
            "denied_records": [d.to_dict() for d in self.denied_records],
        }
