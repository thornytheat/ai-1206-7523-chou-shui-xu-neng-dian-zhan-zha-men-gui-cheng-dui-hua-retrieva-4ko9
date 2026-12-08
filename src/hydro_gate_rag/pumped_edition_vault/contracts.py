"""Data contracts for directive edition publish, supersede, revoke, and cache invalidation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


VALID_VAULT_ACTIONS = frozenset({"publish", "supersede", "revoke"})


@dataclass(frozen=True)
class EditionTransitionCommand:
    action: str
    directive_id: str
    expected_version: int
    actor_id: str
    reason: str
    directive_payload: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.action not in VALID_VAULT_ACTIONS:
            raise ValueError(f"Unsupported vault action: {self.action}")
        if not self.directive_id.strip():
            raise ValueError("directive_id must be non-empty")
        if self.expected_version < 0:
            raise ValueError("expected_version must be >= 0")
        if not self.actor_id.strip():
            raise ValueError("actor_id must be non-empty")
        if self.action == "publish":
            for req in ("powerhouse_zone", "unit_id", "effective_from", "clause_title", "clause_body"):
                if not str(self.directive_payload.get(req, "")).strip():
                    raise ValueError(f"publish payload missing required field: {req}")


@dataclass(frozen=True)
class EditionTransitionReceipt:
    directive_id: str
    action: str
    from_edition: int
    to_edition: int
    prev_epoch: int
    new_epoch: int
    prev_config_hash: str
    new_config_hash: str
    invalidated_modules: tuple[str, ...]
    updated_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "directive_id": self.directive_id,
            "action": self.action,
            "from_edition": self.from_edition,
            "to_edition": self.to_edition,
            "prev_epoch": self.prev_epoch,
            "new_epoch": self.new_epoch,
            "prev_config_hash": self.prev_config_hash,
            "new_config_hash": self.new_config_hash,
            "invalidated_modules": list(self.invalidated_modules),
            "updated_utc": self.updated_utc,
        }


@dataclass(frozen=True)
class EditionSnapshot:
    epoch_seq: int
    config_hash: str
    degraded_fallback: bool
    active_db_path: str
    directives: tuple[dict[str, Any], ...]
    transitions: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "epoch_seq": self.epoch_seq,
            "config_hash": self.config_hash,
            "degraded_fallback": self.degraded_fallback,
            "active_db_path": self.active_db_path,
            "directive_count": len(self.directives),
            "directives": list(self.directives),
            "transitions": list(self.transitions),
        }
