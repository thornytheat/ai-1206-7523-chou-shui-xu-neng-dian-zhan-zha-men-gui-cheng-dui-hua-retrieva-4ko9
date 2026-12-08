"""SQLite WAL storage layer for directive editions, optimistic locking, and hash-chained citation journals."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class VersionConflictError(RuntimeError):
    """Raised when an edition transition presents a stale expected_version."""

    def __init__(self, expected_version: int, actual_version: int, directive_id: str) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        self.directive_id = directive_id
        super().__init__(
            f"Stale expected_version={expected_version} for {directive_id}; current epoch={actual_version}"
        )


class VaultStorageError(RuntimeError):
    """Raised when database state is inconsistent or invalid."""


@dataclass(frozen=True)
class StorageHealth:
    requested_path: str
    active_path: str
    degraded_fallback: bool
    fallback_reason: str
    epoch_seq: int
    config_digest: str


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_canonical_digest(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class HydroWalDatabase:
    """Thread-safe SQLite WAL persistence with unwritable-path fallback and BEGIN IMMEDIATE locking."""

    def __init__(self, db_path: str | Path, fallback_dir: str | Path | None = None) -> None:
        self.requested_path = str(db_path)
        self.fallback_dir = Path(fallback_dir) if fallback_dir else Path(tempfile.gettempdir()) / "hydro_gate_rag_fallback"
        self.degraded_fallback = False
        self.fallback_reason = ""
        self.active_path = self._resolve_writable_path(Path(db_path))
        self._init_schema()

    def _resolve_writable_path(self, candidate: Path) -> str:
        if str(candidate) == ":memory:":
            return ":memory:"
        try:
            self._probe_sqlite_target(candidate)
            return str(candidate)
        except (OSError, sqlite3.Error) as exc:
            self.degraded_fallback = True
            self.fallback_reason = f"{type(exc).__name__}: {exc}"
            self.fallback_dir.mkdir(parents=True, exist_ok=True)
            slug = hashlib.sha256(str(candidate).encode("utf-8")).hexdigest()[:12]
            fallback_target = self.fallback_dir / f"hydro_fallback_{os.getpid()}_{slug}.sqlite3"
            self._probe_sqlite_target(fallback_target)
            return str(fallback_target)

    @staticmethod
    def _probe_sqlite_target(target: Path) -> None:
        parent = target.parent
        for ancestor in [parent, *parent.parents]:
            if ancestor.exists() and not ancestor.is_dir():
                raise NotADirectoryError(f"Path component is a regular file: {ancestor}")
        parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), timeout=5.0, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("SELECT 1;")
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.active_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS vault_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    epoch_seq INTEGER NOT NULL,
                    config_digest TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    actor_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gate_directive_editions (
                    directive_id TEXT NOT NULL,
                    edition_no INTEGER NOT NULL,
                    clause_family TEXT NOT NULL,
                    status TEXT NOT NULL,
                    supersedes_json TEXT NOT NULL,
                    powerhouse_zone TEXT NOT NULL,
                    unit_id TEXT NOT NULL,
                    gate_id TEXT NOT NULL,
                    hoist_type TEXT NOT NULL,
                    min_clearance TEXT NOT NULL,
                    required_permit TEXT NOT NULL,
                    risk_tags_json TEXT NOT NULL,
                    effective_from TEXT NOT NULL,
                    effective_until TEXT,
                    clause_title TEXT NOT NULL,
                    clause_body TEXT NOT NULL,
                    checksum_sha256 TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    PRIMARY KEY (directive_id, edition_no)
                );
                CREATE TABLE IF NOT EXISTS edition_transitions (
                    tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    directive_id TEXT NOT NULL,
                    from_edition INTEGER NOT NULL,
                    to_edition INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    prev_config_digest TEXT NOT NULL,
                    next_config_digest TEXT NOT NULL,
                    created_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS citation_journal (
                    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id TEXT NOT NULL UNIQUE,
                    operator_id TEXT NOT NULL,
                    powerhouse_zone TEXT NOT NULL,
                    query_text TEXT NOT NULL,
                    decision_status TEXT NOT NULL,
                    cited_directives_json TEXT NOT NULL,
                    blocked_directives_json TEXT NOT NULL,
                    config_digest TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    created_utc TEXT NOT NULL
                );
                """
            )
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute("SELECT epoch_seq, config_digest FROM vault_state WHERE id = 1").fetchone()
            if row is None:
                initial_digest = compute_canonical_digest({"epoch": 0, "directives": []})
                conn.execute(
                    "INSERT INTO vault_state (id, epoch_seq, config_digest, updated_utc, actor_id) VALUES (1, 0, ?, ?, ?)",
                    (initial_digest, utc_now_iso(), "system_boot"),
                )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def get_health(self) -> StorageHealth:
        conn = self._connect()
        try:
            row = conn.execute("SELECT epoch_seq, config_digest FROM vault_state WHERE id = 1").fetchone()
            return StorageHealth(
                requested_path=self.requested_path,
                active_path=self.active_path,
                degraded_fallback=self.degraded_fallback,
                fallback_reason=self.fallback_reason,
                epoch_seq=int(row["epoch_seq"]),
                config_digest=str(row["config_digest"]),
            )
        finally:
            conn.close()

    def seed_directives(self, directives: list[dict[str, Any]], actor_id: str = "seed_loader") -> StorageHealth:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            existing_count = conn.execute("SELECT COUNT(*) AS cnt FROM gate_directive_editions").fetchone()["cnt"]
            if existing_count == 0:
                now = utc_now_iso()
                for item in directives:
                    checksum = compute_canonical_digest(item)
                    conn.execute(
                        """
                        INSERT INTO gate_directive_editions (
                            directive_id, edition_no, clause_family, status, supersedes_json,
                            powerhouse_zone, unit_id, gate_id, hoist_type, min_clearance,
                            required_permit, risk_tags_json, effective_from, effective_until,
                            clause_title, clause_body, checksum_sha256, updated_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            item["directive_id"],
                            int(item.get("edition_no", 1)),
                            item.get("clause_family", item["directive_id"]),
                            item.get("status", "ACTIVE"),
                            json.dumps(item.get("supersedes_ids", []), ensure_ascii=False),
                            item["powerhouse_zone"],
                            item["unit_id"],
                            item.get("gate_id", "GATE-GENERIC"),
                            item.get("hoist_type", "HOIST-HYD"),
                            item.get("min_clearance", "L2_OPERATOR"),
                            item.get("required_permit", ""),
                            json.dumps(item.get("risk_tags", []), ensure_ascii=False),
                            item["effective_from"],
                            item.get("effective_until"),
                            item["clause_title"],
                            item["clause_body"],
                            checksum,
                            now,
                        ),
                    )
                new_digest = self._recompute_vault_digest(conn, next_epoch=1)
                conn.execute(
                    "UPDATE vault_state SET epoch_seq = 1, config_digest = ?, updated_utc = ?, actor_id = ? WHERE id = 1",
                    (new_digest, now, actor_id),
                )
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
        return self.get_health()

    def _recompute_vault_digest(self, conn: sqlite3.Connection, next_epoch: int) -> str:
        rows = conn.execute(
            """
            SELECT directive_id, edition_no, status, powerhouse_zone, unit_id,
                   min_clearance, effective_from, effective_until, checksum_sha256
            FROM gate_directive_editions
            ORDER BY directive_id ASC, edition_no ASC
            """
        ).fetchall()
        snapshot = [dict(r) for r in rows]
        return compute_canonical_digest({"epoch": next_epoch, "editions": snapshot})

    def list_directives(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM gate_directive_editions
                ORDER BY directive_id ASC, edition_no DESC
                """
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                result.append(
                    {
                        "directive_id": row["directive_id"],
                        "edition_no": int(row["edition_no"]),
                        "clause_family": row["clause_family"],
                        "status": row["status"],
                        "supersedes_ids": json.loads(row["supersedes_json"]),
                        "powerhouse_zone": row["powerhouse_zone"],
                        "unit_id": row["unit_id"],
                        "gate_id": row["gate_id"],
                        "hoist_type": row["hoist_type"],
                        "min_clearance": row["min_clearance"],
                        "required_permit": row["required_permit"],
                        "risk_tags": json.loads(row["risk_tags_json"]),
                        "effective_from": row["effective_from"],
                        "effective_until": row["effective_until"],
                        "clause_title": row["clause_title"],
                        "clause_body": row["clause_body"],
                        "checksum_sha256": row["checksum_sha256"],
                        "updated_utc": row["updated_utc"],
                    }
                )
            return result
        finally:
            conn.close()

    def apply_edition_transition(
        self,
        *,
        expected_version: int,
        action: str,
        directive_payload: dict[str, Any],
        actor_id: str,
        reason: str,
    ) -> dict[str, Any]:
        conn = self._connect()
        now = utc_now_iso()
        directive_id = str(directive_payload["directive_id"])
        try:
            conn.execute("BEGIN IMMEDIATE;")
            state = conn.execute("SELECT epoch_seq, config_digest FROM vault_state WHERE id = 1").fetchone()
            current_epoch = int(state["epoch_seq"])
            prev_digest = str(state["config_digest"])
            if expected_version != current_epoch:
                raise VersionConflictError(expected_version, current_epoch, directive_id)

            existing = conn.execute(
                "SELECT MAX(edition_no) AS max_ed FROM gate_directive_editions WHERE directive_id = ?",
                (directive_id,),
            ).fetchone()
            from_edition = int(existing["max_ed"]) if existing and existing["max_ed"] is not None else 0

            if action == "publish":
                to_edition = max(1, int(directive_payload.get("edition_no", from_edition + 1)))
                checksum = compute_canonical_digest(directive_payload)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO gate_directive_editions (
                        directive_id, edition_no, clause_family, status, supersedes_json,
                        powerhouse_zone, unit_id, gate_id, hoist_type, min_clearance,
                        required_permit, risk_tags_json, effective_from, effective_until,
                        clause_title, clause_body, checksum_sha256, updated_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        directive_id,
                        to_edition,
                        directive_payload.get("clause_family", directive_id),
                        directive_payload.get("status", "ACTIVE"),
                        json.dumps(directive_payload.get("supersedes_ids", []), ensure_ascii=False),
                        directive_payload["powerhouse_zone"],
                        directive_payload["unit_id"],
                        directive_payload.get("gate_id", "GATE-GENERIC"),
                        directive_payload.get("hoist_type", "HOIST-HYD"),
                        directive_payload.get("min_clearance", "L2_OPERATOR"),
                        directive_payload.get("required_permit", ""),
                        json.dumps(directive_payload.get("risk_tags", []), ensure_ascii=False),
                        directive_payload["effective_from"],
                        directive_payload.get("effective_until"),
                        directive_payload["clause_title"],
                        directive_payload["clause_body"],
                        checksum,
                        now,
                    ),
                )
            elif action in {"revoke", "supersede"}:
                if from_edition == 0:
                    raise VaultStorageError(f"Cannot {action} unknown directive_id={directive_id}")
                new_status = "REVOKED" if action == "revoke" else "SUPERSEDED"
                to_edition = from_edition
                conn.execute(
                    "UPDATE gate_directive_editions SET status = ?, updated_utc = ? WHERE directive_id = ? AND edition_no = ?",
                    (new_status, now, directive_id, from_edition),
                )
                if action == "supersede" and directive_payload.get("replacement"):
                    rep = directive_payload["replacement"]
                    rep_id = str(rep["directive_id"])
                    rep_ed = int(rep.get("edition_no", 1))
                    rep_checksum = compute_canonical_digest(rep)
                    supersedes = list(rep.get("supersedes_ids", []))
                    if directive_id not in supersedes:
                        supersedes.append(directive_id)
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO gate_directive_editions (
                            directive_id, edition_no, clause_family, status, supersedes_json,
                            powerhouse_zone, unit_id, gate_id, hoist_type, min_clearance,
                            required_permit, risk_tags_json, effective_from, effective_until,
                            clause_title, clause_body, checksum_sha256, updated_utc
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rep_id,
                            rep_ed,
                            rep.get("clause_family", rep_id),
                            rep.get("status", "ACTIVE"),
                            json.dumps(supersedes, ensure_ascii=False),
                            rep["powerhouse_zone"],
                            rep["unit_id"],
                            rep.get("gate_id", "GATE-GENERIC"),
                            rep.get("hoist_type", "HOIST-HYD"),
                            rep.get("min_clearance", "L2_OPERATOR"),
                            rep.get("required_permit", ""),
                            json.dumps(rep.get("risk_tags", []), ensure_ascii=False),
                            rep["effective_from"],
                            rep.get("effective_until"),
                            rep["clause_title"],
                            rep["clause_body"],
                            rep_checksum,
                            now,
                        ),
                    )
            else:
                raise VaultStorageError(f"Unsupported transition action: {action}")

            next_epoch = current_epoch + 1
            next_digest = self._recompute_vault_digest(conn, next_epoch=next_epoch)
            conn.execute(
                "UPDATE vault_state SET epoch_seq = ?, config_digest = ?, updated_utc = ?, actor_id = ? WHERE id = 1",
                (next_epoch, next_digest, now, actor_id),
            )
            conn.execute(
                """
                INSERT INTO edition_transitions (
                    directive_id, from_edition, to_edition, action, actor_id,
                    reason, prev_config_digest, next_config_digest, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (directive_id, from_edition, to_edition, action, actor_id, reason, prev_digest, next_digest, now),
            )
            conn.execute("COMMIT;")
            return {
                "directive_id": directive_id,
                "action": action,
                "from_edition": from_edition,
                "to_edition": to_edition,
                "prev_epoch": current_epoch,
                "new_epoch": next_epoch,
                "prev_config_digest": prev_digest,
                "new_config_digest": next_digest,
                "updated_utc": now,
            }
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_transitions(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM edition_transitions ORDER BY tx_id ASC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def append_citation_record(self, record: dict[str, Any]) -> dict[str, Any]:
        conn = self._connect()
        now = record.get("created_utc") or utc_now_iso()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            tail = conn.execute(
                "SELECT seq_no, entry_hash FROM citation_journal ORDER BY seq_no DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(tail["entry_hash"]) if tail else ("0" * 64)
            cited_json = json.dumps(record.get("cited_directives", []), ensure_ascii=False, sort_keys=True)
            blocked_json = json.dumps(record.get("blocked_directives", []), ensure_ascii=False, sort_keys=True)
            cfg_digest = str(record.get("config_digest") or record["config_hash"])
            hash_material = {
                "trace_id": record["trace_id"],
                "operator_id": record["operator_id"],
                "powerhouse_zone": record["powerhouse_zone"],
                "query_text": record["query_text"],
                "decision_status": record["decision_status"],
                "cited_directives_json": cited_json,
                "blocked_directives_json": blocked_json,
                "config_hash": cfg_digest,
                "prev_hash": prev_hash,
                "created_utc": now,
            }
            entry_hash = compute_canonical_digest(hash_material)
            cur = conn.execute(
                """
                INSERT INTO citation_journal (
                    trace_id, operator_id, powerhouse_zone, query_text, decision_status,
                    cited_directives_json, blocked_directives_json, config_digest,
                    prev_hash, entry_hash, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["trace_id"],
                    record["operator_id"],
                    record["powerhouse_zone"],
                    record["query_text"],
                    record["decision_status"],
                    cited_json,
                    blocked_json,
                    cfg_digest,
                    prev_hash,
                    entry_hash,
                    now,
                ),
            )
            seq_no = int(cur.lastrowid)
            conn.execute("COMMIT;")
            return {
                "seq_no": seq_no,
                "trace_id": record["trace_id"],
                "operator_id": record["operator_id"],
                "powerhouse_zone": record["powerhouse_zone"],
                "query_text": record["query_text"],
                "decision_status": record["decision_status"],
                "cited_directives": json.loads(cited_json),
                "blocked_directives": json.loads(blocked_json),
                "config_digest": cfg_digest,
                "config_hash": cfg_digest,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
                "created_utc": now,
            }
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    def list_citation_records(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM citation_journal ORDER BY seq_no ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "seq_no": int(r["seq_no"]),
                        "trace_id": r["trace_id"],
                        "operator_id": r["operator_id"],
                        "powerhouse_zone": r["powerhouse_zone"],
                        "query_text": r["query_text"],
                        "decision_status": r["decision_status"],
                        "cited_directives": json.loads(r["cited_directives_json"]),
                        "blocked_directives": json.loads(r["blocked_directives_json"]),
                        "config_digest": r["config_digest"],
                        "config_hash": r["config_digest"],
                        "prev_hash": r["prev_hash"],
                        "entry_hash": r["entry_hash"],
                        "created_utc": r["created_utc"],
                    }
                )
            return out
        finally:
            conn.close()
