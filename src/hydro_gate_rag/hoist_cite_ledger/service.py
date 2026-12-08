"""Hash-chained audit ledger with config_hash summary caching and atomic fsync+os.replace JSON export."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .contracts import (
    GENESIS_PREV_HASH,
    ChainVerificationReport,
    CitationLedgerEntry,
    LedgerExportManifest,
)


def compute_entry_hash(
    *,
    trace_id: str,
    operator_id: str,
    powerhouse_zone: str,
    query_text: str,
    decision_status: str,
    cited_directives: Iterable[str],
    blocked_directives: Iterable[str],
    config_hash: str,
    prev_hash: str,
    created_utc: str,
) -> str:
    cited_json = json.dumps(list(cited_directives), ensure_ascii=False, sort_keys=True)
    blocked_json = json.dumps(list(blocked_directives), ensure_ascii=False, sort_keys=True)
    material = {
        "trace_id": trace_id,
        "operator_id": operator_id,
        "powerhouse_zone": powerhouse_zone,
        "query_text": query_text,
        "decision_status": decision_status,
        "cited_directives_json": cited_json,
        "blocked_directives_json": blocked_json,
        "config_hash": config_hash,
        "prev_hash": prev_hash,
        "created_utc": created_utc,
    }
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class HoistCiteLedgerService:
    """Maintains SHA-256 chained audit records, cached summaries, and atomic exports."""

    def __init__(self, wal_db: Any = None) -> None:
        self._wal_db = wal_db
        self._in_memory_entries: list[CitationLedgerEntry] = []
        self._summary_cache: dict[str, dict[str, Any]] = {}
        self.active_config_hash: str = ""
        self.invalidation_count: int = 0

    def invalidate_cache(self, new_config_hash: str = "") -> int:
        cleared = len(self._summary_cache)
        self._summary_cache.clear()
        if new_config_hash:
            self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def record_decision(
        self,
        *,
        trace_id: str,
        operator_id: str,
        powerhouse_zone: str,
        query_text: str,
        decision_status: str,
        cited_directives: Iterable[str],
        blocked_directives: Iterable[str],
        config_hash: str,
        created_utc: str | None = None,
    ) -> CitationLedgerEntry:
        if self.active_config_hash and self.active_config_hash != config_hash:
            self.invalidate_cache(config_hash)
        else:
            self.active_config_hash = config_hash
        self._summary_cache.pop(config_hash, None)

        ts = created_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cited_list = list(cited_directives)
        blocked_list = list(blocked_directives)

        if self._wal_db is not None:
            saved = self._wal_db.append_citation_record(
                {
                    "trace_id": trace_id,
                    "operator_id": operator_id,
                    "powerhouse_zone": powerhouse_zone,
                    "query_text": query_text,
                    "decision_status": decision_status,
                    "cited_directives": cited_list,
                    "blocked_directives": blocked_list,
                    "config_hash": config_hash,
                    "created_utc": ts,
                }
            )
            return CitationLedgerEntry.from_dict(saved)

        prev_hash = self._in_memory_entries[-1].entry_hash if self._in_memory_entries else GENESIS_PREV_HASH
        seq_no = len(self._in_memory_entries) + 1
        entry_hash = compute_entry_hash(
            trace_id=trace_id,
            operator_id=operator_id,
            powerhouse_zone=powerhouse_zone,
            query_text=query_text,
            decision_status=decision_status,
            cited_directives=cited_list,
            blocked_directives=blocked_list,
            config_hash=config_hash,
            prev_hash=prev_hash,
            created_utc=ts,
        )
        entry = CitationLedgerEntry(
            seq_no=seq_no,
            trace_id=trace_id,
            operator_id=operator_id,
            powerhouse_zone=powerhouse_zone,
            query_text=query_text,
            decision_status=decision_status,
            cited_directives=tuple(cited_list),
            blocked_directives=tuple(blocked_list),
            config_hash=config_hash,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            created_utc=ts,
        )
        self._in_memory_entries.append(entry)
        return entry

    def list_entries(self) -> list[CitationLedgerEntry]:
        if self._wal_db is not None:
            return [CitationLedgerEntry.from_dict(r) for r in self._wal_db.list_citation_records()]
        return list(self._in_memory_entries)

    def verify_chain(self, entries: Iterable[CitationLedgerEntry] | None = None) -> ChainVerificationReport:
        records = list(entries) if entries is not None else self.list_entries()
        expected_prev = GENESIS_PREV_HASH
        for rec in records:
            if rec.prev_hash != expected_prev:
                return ChainVerificationReport(
                    valid=False,
                    entry_count=len(records),
                    tail_hash=expected_prev,
                    broken_seq_no=rec.seq_no,
                    failure_reason=f"prev_hash mismatch at seq_no={rec.seq_no}",
                )
            recomputed = compute_entry_hash(
                trace_id=rec.trace_id,
                operator_id=rec.operator_id,
                powerhouse_zone=rec.powerhouse_zone,
                query_text=rec.query_text,
                decision_status=rec.decision_status,
                cited_directives=rec.cited_directives,
                blocked_directives=rec.blocked_directives,
                config_hash=rec.config_hash,
                prev_hash=rec.prev_hash,
                created_utc=rec.created_utc,
            )
            if recomputed != rec.entry_hash:
                return ChainVerificationReport(
                    valid=False,
                    entry_count=len(records),
                    tail_hash=expected_prev,
                    broken_seq_no=rec.seq_no,
                    failure_reason=f"entry_hash tamper detected at seq_no={rec.seq_no}",
                )
            expected_prev = rec.entry_hash

        return ChainVerificationReport(
            valid=True,
            entry_count=len(records),
            tail_hash=expected_prev,
        )

    def summarize(self, config_hash: str) -> dict[str, Any]:
        if self.active_config_hash and self.active_config_hash != config_hash:
            self.invalidate_cache(config_hash)
        else:
            self.active_config_hash = config_hash

        cached = self._summary_cache.get(config_hash)
        if cached is not None:
            out = dict(cached)
            out["cache_hit"] = True
            return out

        entries = self.list_entries()
        grounded = sum(1 for e in entries if e.decision_status == "GROUNDED")
        refused = sum(1 for e in entries if e.decision_status == "REFUSE_UNGROUNDED")
        chain = self.verify_chain(entries)
        summary = {
            "config_hash": config_hash,
            "cache_hit": False,
            "total_entries": len(entries),
            "grounded_count": grounded,
            "refused_count": refused,
            "chain_valid": chain.valid,
            "tail_hash": chain.tail_hash,
        }
        self._summary_cache[config_hash] = dict(summary)
        return summary

    def export_atomic_json(self, output_path: str | Path, config_hash: str) -> LedgerExportManifest:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        entries = self.list_entries()
        chain_report = self.verify_chain(entries)
        payload = {
            "schema_version": "hydro_cite_ledger_v1",
            "config_hash": config_hash,
            "chain_verification": chain_report.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        raw_bytes = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(target.parent),
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                tmp_file.write(raw_bytes)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)

        file_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        return LedgerExportManifest(
            export_path=str(target),
            entry_count=len(entries),
            config_hash=config_hash,
            chain_valid=chain_report.valid,
            tail_hash=chain_report.tail_hash,
            file_sha256=file_sha,
            byte_size=len(raw_bytes),
        )
