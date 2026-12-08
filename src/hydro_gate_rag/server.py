"""Standard-library ThreadingHTTPServer JSON API for hydro_gate_rag."""

from __future__ import annotations

import argparse
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .hoist_dialog_lexer import DialogTurn
from .hydro_rag_eval import EvalQueryCase
from .pipeline import HydroGatePipeline
from .plant_acl_pruner import OperatorPrincipal
from .sluice_clause_fuser import RetrievalChannelConfig
from .vault_wal_db import VaultStorageError, VersionConflictError


ROUTE_MANIFEST: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness and WAL config_hash check"},
    {"method": "GET", "path": "/routes", "summary": "List all registered HTTP routes"},
    {"method": "POST", "path": "/api/v1/dialog/lex", "summary": "Clean multi-turn utterances and align UTF-8 spans"},
    {"method": "POST", "path": "/api/v1/acl/prune", "summary": "Pre-retrieval powerhouse, unit, and clearance ACL pruning"},
    {"method": "POST", "path": "/api/v1/revisions/resolve", "summary": "Tarjan cycle break and half-open UTC revision resolution"},
    {"method": "POST", "path": "/api/v1/clauses/retrieve", "summary": "BM25 + dense embedding RRF clause retrieval"},
    {"method": "POST", "path": "/api/v1/grounding/verify", "summary": "Helmholtz OOD gate and sentence-level citation grounding"},
    {"method": "POST", "path": "/api/v1/rag/ask", "summary": "End-to-end grounded switching checklist query"},
    {"method": "POST", "path": "/api/v1/drill/adjudicate", "summary": "Send-time per-item drill checklist ruling with clearance redaction"},
    {"method": "POST", "path": "/api/v1/drill/checklist", "summary": "Alias of /api/v1/drill/adjudicate"},
    {"method": "POST", "path": "/api/v1/checklist/adjudicate", "summary": "Alias of /api/v1/drill/adjudicate"},
    {"method": "GET", "path": "/api/v1/vault/snapshot", "summary": "Inspect directive editions and WAL epoch"},
    {"method": "POST", "path": "/api/v1/vault/transition", "summary": "Publish, supersede, or revoke directive with optimistic lock"},
    {"method": "GET", "path": "/api/v1/ledger/entries", "summary": "List SHA-256 hash-chained citation ledger entries"},
    {"method": "POST", "path": "/api/v1/ledger/export", "summary": "Atomically export citation ledger to JSON"},
    {"method": "POST", "path": "/api/v1/eval/run", "summary": "Run offline RAG evaluation metrics"},
]


class HydroHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], pipeline: HydroGatePipeline, export_dir: Path) -> None:
        self.pipeline = pipeline
        self.export_dir = export_dir
        self.lock = threading.RLock()
        super().__init__(server_address, HydroRequestHandler)


class HydroRequestHandler(BaseHTTPRequestHandler):
    server_version = "HydroGateRAG/0.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            raise ValueError("Missing Content-Length header")
        length = int(raw_len)
        if length <= 0 or length > 2_097_152:
            raise ValueError("Request body size out of bounds")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        srv: HydroHttpServer = self.server  # type: ignore[assignment]
        pipe = srv.pipeline

        if parsed.path == "/healthz":
            health = pipe.wal_db.get_health()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "hydro_gate_rag",
                    "epoch_seq": health.epoch_seq,
                    "config_hash": health.config_digest,
                    "degraded_fallback": health.degraded_fallback,
                },
            )
            return

        if parsed.path == "/routes":
            self._send_json(200, {"service": "hydro_gate_rag", "routes": ROUTE_MANIFEST})
            return

        if parsed.path == "/api/v1/vault/snapshot":
            with srv.lock:
                snap = pipe.edition_vault.get_snapshot()
            self._send_json(200, snap.to_dict())
            return

        if parsed.path == "/api/v1/ledger/entries":
            with srv.lock:
                snap = pipe.edition_vault.get_snapshot()
                entries = [e.to_dict() for e in pipe.cite_ledger.list_entries()]
                summary = pipe.cite_ledger.summarize(snap.config_hash)
            self._send_json(200, {"summary": summary, "entries": entries})
            return

        self._send_json(404, {"error": f"Unknown route: {parsed.path}", "code": "NOT_FOUND"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        srv: HydroHttpServer = self.server  # type: ignore[assignment]
        pipe = srv.pipeline

        try:
            body = self._read_json_body()
            with srv.lock:
                if parsed.path == "/api/v1/dialog/lex":
                    utt = body.get("utterance")
                    if not isinstance(utt, str) or not utt.strip():
                        raise ValueError("utterance must be a non-empty string")
                    turns = [
                        DialogTurn(
                            turn_id=int(t.get("turn_id", i)),
                            role=str(t.get("role", "operator")),
                            utterance=str(t.get("utterance", "")),
                        )
                        for i, t in enumerate(body.get("history", ()), start=1)
                    ]
                    self._send_json(200, pipe.lexer.lex_dialog(utt, history=turns).to_dict())
                    return

                if parsed.path == "/api/v1/acl/prune":
                    op_id = body.get("operator_id")
                    if isinstance(body.get("principal"), dict):
                        principal = OperatorPrincipal.from_dict(body["principal"])
                    elif isinstance(op_id, str) and op_id:
                        principal = pipe.get_principal(op_id)
                    else:
                        raise ValueError("operator_id or principal object is required")
                    directives = body.get("directives")
                    if directives is None:
                        directives = pipe.edition_vault.get_snapshot().directives
                    cfg_hash = str(body.get("config_hash") or pipe.edition_vault.get_snapshot().config_hash)
                    res = pipe.acl_pruner.prune_corpus(principal, directives, config_hash=cfg_hash)
                    self._send_json(200, res.to_dict())
                    return

                if parsed.path == "/api/v1/revisions/resolve":
                    as_of = body.get("as_of_utc", "2026-06-15T06:00:00Z")
                    directives = body.get("directives")
                    if directives is None:
                        directives = pipe.edition_vault.get_snapshot().directives
                    cfg_hash = str(body.get("config_hash") or pipe.edition_vault.get_snapshot().config_hash)
                    res = pipe.rev_resolver.resolve_revisions(directives, as_of_utc=as_of, config_hash=cfg_hash)
                    self._send_json(200, res.to_dict())
                    return

                if parsed.path == "/api/v1/clauses/retrieve":
                    q = body.get("query")
                    if not isinstance(q, str) or not q.strip():
                        raise ValueError("query must be a non-empty string")
                    clauses = body.get("clauses")
                    if not isinstance(clauses, list):
                        raise ValueError("clauses list is required")
                    cfg = RetrievalChannelConfig(
                        top_k=int(body.get("top_k", 5)),
                        sparse_scale=float(body.get("sparse_scale", 1.0)),
                        dense_scale=float(body.get("dense_scale", 1.0)),
                    )
                    res = pipe.fuser.retrieve(q, clauses, config_override=cfg)
                    self._send_json(200, res.to_dict())
                    return

                if parsed.path == "/api/v1/grounding/verify":
                    q = body.get("query", "")
                    if not isinstance(q, str):
                        raise ValueError("query must be a string")
                    cands = body.get("candidates")
                    if not isinstance(cands, list):
                        raise ValueError("candidates list is required")
                    draft = None
                    if isinstance(body.get("draft_sentences"), list):
                        draft = [(str(x["text"]), x.get("directive_id")) for x in body["draft_sentences"]]
                    res = pipe.ground_checker.verify_and_assemble(
                        query_text=q,
                        query_terms=list(body.get("query_terms", [])),
                        candidates=cands,
                        blocked_or_denied_ids=list(body.get("blocked_ids", [])),
                        draft_sentences=draft,
                    )
                    self._send_json(200, res.to_dict())
                    return

                if parsed.path == "/api/v1/rag/ask":
                    op_id = body.get("operator_id")
                    q = body.get("query")
                    if not isinstance(op_id, str) or not op_id.strip():
                        raise ValueError("operator_id must be a non-empty string")
                    if not isinstance(q, str) or not q.strip():
                        raise ValueError("query must be a non-empty string")
                    as_of = str(body.get("as_of_utc", "2026-06-15T06:00:00Z"))
                    history = body.get("history", [])
                    if not isinstance(history, list):
                        raise ValueError("history must be a list")
                    res = pipe.ask(
                        operator_id=op_id,
                        query_utterance=q,
                        history=history,
                        as_of_utc=as_of,
                        scope_to_anchors=bool(body.get("scope_to_anchors", False)),
                    )
                    self._send_json(200, res.to_dict())
                    return

                if parsed.path in {
                    "/api/v1/drill/adjudicate",
                    "/api/v1/drill/checklist",
                    "/api/v1/drill/verify",
                    "/api/v1/checklist/adjudicate",
                }:
                    checklist = body.get("checklist")
                    if not isinstance(checklist, dict):
                        raise ValueError("checklist object is required")
                    if isinstance(body.get("principal"), dict):
                        principal = OperatorPrincipal.from_dict(body["principal"])
                    elif isinstance(body.get("operator_id"), str) and body["operator_id"].strip():
                        principal = pipe.get_principal(body["operator_id"])
                    else:
                        raise ValueError("operator_id or principal object is required")
                    as_of = body.get("as_of_utc")
                    directives = body.get("directives")
                    if directives is not None and not isinstance(directives, list):
                        raise ValueError("directives must be a list when provided")
                    result = pipe.adjudicate_drill_checklist(
                        checklist=checklist,
                        principal=principal,
                        as_of_utc=as_of,
                        directives=directives,
                    )
                    self._send_json(200, result.to_dict())
                    return

                if parsed.path == "/api/v1/vault/transition":
                    action = str(body.get("action", ""))
                    expected_ver = int(body["expected_version"])
                    actor_id = str(body.get("actor_id", "api_operator"))
                    reason = str(body.get("reason", "api_transition"))
                    if action == "publish":
                        payload = body.get("directive")
                        if not isinstance(payload, dict):
                            raise ValueError("directive object is required for publish")
                        receipt = pipe.edition_vault.publish_directive(
                            directive_payload=payload,
                            expected_version=expected_ver,
                            actor_id=actor_id,
                            reason=reason,
                        )
                    elif action == "revoke":
                        did = str(body.get("directive_id", ""))
                        receipt = pipe.edition_vault.revoke_directive(
                            directive_id=did,
                            expected_version=expected_ver,
                            actor_id=actor_id,
                            reason=reason,
                        )
                    elif action == "supersede":
                        did = str(body.get("directive_id", ""))
                        rep = body.get("replacement")
                        receipt = pipe.edition_vault.supersede_directive(
                            directive_id=did,
                            replacement_payload=rep,
                            expected_version=expected_ver,
                            actor_id=actor_id,
                            reason=reason,
                        )
                    else:
                        raise ValueError(f"Invalid transition action: {action}")
                    self._send_json(200, receipt.to_dict())
                    return

                if parsed.path == "/api/v1/ledger/export":
                    filename = str(body.get("filename", "hydro_cite_ledger.json"))
                    safe_name = Path(filename).name
                    if not safe_name.endswith(".json"):
                        raise ValueError("Export filename must end with .json")
                    snap = pipe.edition_vault.get_snapshot()
                    manifest = pipe.cite_ledger.export_atomic_json(
                        srv.export_dir / safe_name,
                        snap.config_hash,
                    )
                    self._send_json(200, manifest.to_dict())
                    return

                if parsed.path == "/api/v1/eval/run":
                    cases_raw = body.get("cases")
                    if not isinstance(cases_raw, list):
                        raise ValueError("cases list is required")
                    k = int(body.get("k", 3))
                    cases = [EvalQueryCase.from_dict(c) for c in cases_raw]
                    report = pipe.eval_service.evaluate_suite(cases, k=k)
                    self._send_json(200, report.to_dict())
                    return

                self._send_json(404, {"error": f"Unknown route: {parsed.path}", "code": "NOT_FOUND"})

        except VersionConflictError as exc:
            self._send_json(
                409,
                {
                    "error": str(exc),
                    "code": "VERSION_CONFLICT",
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                },
            )
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, VaultStorageError) as exc:
            self._send_json(400, {"error": str(exc), "code": "INVALID_INPUT"})


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    db_path: str | Path | None = None,
    export_dir: str | Path | None = None,
) -> HydroHttpServer:
    pipe = HydroGatePipeline(db_path=db_path)
    resolved_export = Path(export_dir or os.environ.get("HYDRO_RAG_EXPORT_DIR") or "/tmp/hydro_gate_exports")
    resolved_export.mkdir(parents=True, exist_ok=True)
    return HydroHttpServer((host, port), pipe, resolved_export)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run hydro_gate_rag HTTP API server")
    parser.add_argument("--host", default=os.environ.get("HYDRO_RAG_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HYDRO_RAG_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("HYDRO_RAG_DB_PATH"))
    parser.add_argument("--export-dir", default=os.environ.get("HYDRO_RAG_EXPORT_DIR"))
    args = parser.parse_args(argv)

    server = create_http_server(
        args.host,
        args.port,
        db_path=args.db_path,
        export_dir=args.export_dir,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
