"""Data contracts for SHA-256 hash-chained citation ledger and atomic exports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


GENESIS_PREV_HASH = "0" * 64


@dataclass(frozen=True)
class CitationLedgerEntry:
    seq_no: int
    trace_id: str
    operator_id: str
    powerhouse_zone: str
    query_text: str
    decision_status: str
    cited_directives: tuple[str, ...]
    blocked_directives: tuple[str, ...]
    config_hash: str
    prev_hash: str
    entry_hash: str
    created_utc: str

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CitationLedgerEntry":
        return cls(
            seq_no=int(payload["seq_no"]),
            trace_id=str(payload["trace_id"]),
            operator_id=str(payload["operator_id"]),
            powerhouse_zone=str(payload.get("powerhouse_zone", "")),
            query_text=str(payload["query_text"]),
            decision_status=str(payload["decision_status"]),
            cited_directives=tuple(str(x) for x in payload.get("cited_directives", ())),
            blocked_directives=tuple(str(x) for x in payload.get("blocked_directives", ())),
            config_hash=str(payload.get("config_hash") or payload["config_digest"]),
            prev_hash=str(payload["prev_hash"]),
            entry_hash=str(payload["entry_hash"]),
            created_utc=str(payload["created_utc"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq_no": self.seq_no,
            "trace_id": self.trace_id,
            "operator_id": self.operator_id,
            "powerhouse_zone": self.powerhouse_zone,
            "query_text": self.query_text,
            "decision_status": self.decision_status,
            "cited_directives": list(self.cited_directives),
            "blocked_directives": list(self.blocked_directives),
            "config_hash": self.config_hash,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "created_utc": self.created_utc,
        }


@dataclass(frozen=True)
class ChainVerificationReport:
    valid: bool
    entry_count: int
    tail_hash: str
    broken_seq_no: int | None = None
    failure_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "entry_count": self.entry_count,
            "tail_hash": self.tail_hash,
            "broken_seq_no": self.broken_seq_no,
            "failure_reason": self.failure_reason,
        }


@dataclass(frozen=True)
class LedgerExportManifest:
    export_path: str
    entry_count: int
    config_hash: str
    chain_valid: bool
    tail_hash: str
    file_sha256: str
    byte_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "export_path": self.export_path,
            "entry_count": self.entry_count,
            "config_hash": self.config_hash,
            "chain_valid": self.chain_valid,
            "tail_hash": self.tail_hash,
            "file_sha256": self.file_sha256,
            "byte_size": self.byte_size,
        }
