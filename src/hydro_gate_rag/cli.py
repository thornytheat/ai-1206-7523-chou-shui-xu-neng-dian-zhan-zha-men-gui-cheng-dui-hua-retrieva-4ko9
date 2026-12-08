"""Structured JSON CLI for the pumped-storage hydro gate procedure RAG engine."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .gate_rev_resolver import GateRevResolverService
from .hoist_dialog_lexer import DialogTurn, HoistDialogLexerService
from .pipeline import HydroGatePipeline, load_json_file, project_root_dir
from .vault_wal_db import VersionConflictError


def run_demo(db_path: str | None = None, export_path: str | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="hydro_demo_") as tmp_dir:
        tmp = Path(tmp_dir)
        active_db = db_path or str(tmp / "hydro_demo.sqlite3")
        active_export = export_path or str(tmp / "demo_ledger_export.json")
        pipe = HydroGatePipeline(db_path=active_db)

        ask_res = pipe.ask(
            operator_id="op_shift_lead_a",
            query_utterance="\ufeff那台双向液压启闭机油压低于１４．０ＭＰａ触发闭锁时怎么处置？",
            history=[
                {
                    "turn_id": 1,
                    "role": "operator",
                    "utterance": "1号机上水库进水口事故闸门充水平压要求是什么？",
                }
            ],
            as_of_utc="2026-06-15T06:00:00Z",
        )

        snap_before = pipe.edition_vault.get_snapshot()
        transition = pipe.edition_vault.publish_directive(
            directive_payload={
                "directive_id": "DIR-INT-103-V1",
                "clause_family": "INTAKE_GATE_LOCK_PIN",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "gate_id": "GATE-INTAKE-1",
                "hoist_type": "HOIST-HYD-2X1600KN",
                "min_clearance": "L3_SHIFT_LEAD",
                "required_permit": "PTW-INTAKE-02",
                "risk_tags": [],
                "effective_from": "2026-06-01T00:00:00Z",
                "effective_until": None,
                "clause_title": "1号机进水口闸门全行程锁定梁就位核对",
                "clause_body": "提门至全开位后确认机械锁定梁双行程开关绿灯常亮，油压卸荷至零后登记操作票。",
            },
            expected_version=snap_before.epoch_seq,
            actor_id="op_shift_lead_a",
            reason="demo_publish_new_clause",
        )

        eval_out = pipe.evaluate_dataset(project_root_dir() / "sample_data/rag_eval_queries.json")
        export_manifest = pipe.cite_ledger.export_atomic_json(active_export, transition.new_config_hash)
        chain_check = pipe.cite_ledger.verify_chain()

        return {
            "mode": "demo",
            "status": "OK",
            "ask_result": ask_res.to_dict(),
            "edition_transition": transition.to_dict(),
            "eval_summary": eval_out,
            "ledger_chain": chain_check.to_dict(),
            "export_manifest": export_manifest.to_dict(),
        }


def run_degraded() -> dict[str, Any]:
    root = project_root_dir()
    dialogs_data = load_json_file(root / "sample_data/dirty_operator_dialogs.json")
    revisions_data = load_json_file(root / "sample_data/dirty_gate_revisions.json")

    with tempfile.TemporaryDirectory(prefix="hydro_degraded_") as tmp_dir:
        tmp = Path(tmp_dir)
        blocker_file = tmp / "blocker_regular_file"
        blocker_file.write_text("blocks_mkdir", encoding="utf-8")
        blocked_db_path = blocker_file / "nested.sqlite"

        pipe = HydroGatePipeline(db_path=blocked_db_path, fallback_dir=tmp / "fallback_store")
        wal_health = pipe.wal_db.get_health()

        # 1. Dirty multi-turn dialogs (BOM/zero-width/emoji/full-width + unauthorized ACL + OOD)
        dialog_outcomes: list[dict[str, Any]] = []
        for sc in dialogs_data.get("scenarios", []):
            res = pipe.ask(
                operator_id=sc["operator_id"],
                query_utterance=sc["follow_up_utterance"],
                history=sc.get("history", []),
                as_of_utc=sc.get("as_of_utc", "2026-06-15T06:00:00Z"),
            )
            dialog_outcomes.append(
                {
                    "scenario_id": sc["scenario_id"],
                    "decision_status": res.grounding["decision_status"],
                    "refusal_reason": res.grounding["refusal_reason"],
                    "acl_leak_detected": res.acl_leak_detected,
                    "obsolete_leak_detected": res.obsolete_leak_detected,
                    "denied_count": res.acl_prune["denied_count"],
                    "cited_directives": res.grounding["cited_directive_ids"],
                }
            )

        # 2. Cyclic + overlapping + boundary-expired revision resolution
        rev_svc = GateRevResolverService()
        rev_res = rev_svc.resolve_revisions(
            revisions_data["directives"],
            as_of_utc=revisions_data["as_of_utc"],
            config_hash=wal_health.config_digest,
        )

        # 3. Stale optimistic lock version conflict
        stale_conflict_caught = False
        stale_error_msg = ""
        try:
            pipe.edition_vault.revoke_directive(
                directive_id="DIR-INT-101-V2",
                expected_version=0,
                actor_id="op_shift_lead_a",
                reason="stale_version_probe",
            )
        except VersionConflictError as exc:
            stale_conflict_caught = True
            stale_error_msg = str(exc)

        # 4. UTF-8 byte & char offset fidelity check on dirty string
        lexer = HoistDialogLexerService()
        lex_sample = lexer.lex_dialog(
            "\ufeff１号机\u200b液压启闭机⚙️",
            history=[DialogTurn(turn_id=1, role="operator", utterance="上水库进水口")],
        )

        return {
            "mode": "degraded",
            "status": "DEGRADED_VERIFIED",
            "wal_fallback": {
                "requested_path": wal_health.requested_path,
                "active_path": wal_health.active_path,
                "degraded_fallback": wal_health.degraded_fallback,
                "fallback_reason": wal_health.fallback_reason,
            },
            "dirty_dialog_outcomes": dialog_outcomes,
            "dirty_revision_resolution": rev_res.to_dict(),
            "stale_version_conflict": {
                "caught": stale_conflict_caught,
                "detail": stale_error_msg,
            },
            "offset_alignment_sample": lex_sample.to_dict(),
        }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hydro_gate_rag.cli",
        description="Pumped-storage hydropower gate procedure RAG CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_p = sub.add_parser("demo", help="Run full normal RAG + vault + ledger + eval demonstration")
    demo_p.add_argument("--db-path", default=None)
    demo_p.add_argument("--export-path", default=None)

    sub.add_parser("degraded", help="Run dirty-input, blocked-DB fallback, cycle, ACL, and OOD checks")

    ask_p = sub.add_parser("ask", help="Run multi-turn gate procedure RAG query")
    ask_p.add_argument("--operator-id", required=True)
    ask_p.add_argument("--query", required=True)
    ask_p.add_argument("--history-json", default="[]")
    ask_p.add_argument("--as-of-utc", default="2026-06-15T06:00:00Z")
    ask_p.add_argument("--db-path", default=None)

    ed_p = sub.add_parser("edition", help="Manage directive editions in SQLite WAL vault")
    ed_p.add_argument("--action", required=True, choices=["snapshot", "publish", "revoke", "supersede"])
    ed_p.add_argument("--directive-id", default="")
    ed_p.add_argument("--expected-version", type=int, default=1)
    ed_p.add_argument("--actor-id", default="op_shift_lead_a")
    ed_p.add_argument("--reason", default="cli_edition_transition")
    ed_p.add_argument("--payload-json", default="{}")
    ed_p.add_argument("--db-path", default=None)

    ev_p = sub.add_parser("eval", help="Run offline RAG evaluation suite")
    ev_p.add_argument("--dataset", default=str(project_root_dir() / "sample_data/rag_eval_queries.json"))
    ev_p.add_argument("--db-path", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "demo":
            output = run_demo(db_path=args.db_path, export_path=args.export_path)
        elif args.command == "degraded":
            output = run_degraded()
        elif args.command == "ask":
            history = json.loads(args.history_json)
            pipe = HydroGatePipeline(db_path=args.db_path)
            res = pipe.ask(
                operator_id=args.operator_id,
                query_utterance=args.query,
                history=history,
                as_of_utc=args.as_of_utc,
            )
            output = res.to_dict()
        elif args.command == "edition":
            pipe = HydroGatePipeline(db_path=args.db_path)
            if args.action == "snapshot":
                output = pipe.edition_vault.get_snapshot().to_dict()
            elif args.action == "publish":
                payload = json.loads(args.payload_json)
                if args.directive_id and not payload.get("directive_id"):
                    payload["directive_id"] = args.directive_id
                receipt = pipe.edition_vault.publish_directive(
                    directive_payload=payload,
                    expected_version=args.expected_version,
                    actor_id=args.actor_id,
                    reason=args.reason,
                )
                output = receipt.to_dict()
            elif args.action == "revoke":
                receipt = pipe.edition_vault.revoke_directive(
                    directive_id=args.directive_id,
                    expected_version=args.expected_version,
                    actor_id=args.actor_id,
                    reason=args.reason,
                )
                output = receipt.to_dict()
            else:
                payload = json.loads(args.payload_json)
                receipt = pipe.edition_vault.supersede_directive(
                    directive_id=args.directive_id,
                    replacement_payload=payload or None,
                    expected_version=args.expected_version,
                    actor_id=args.actor_id,
                    reason=args.reason,
                )
                output = receipt.to_dict()
        elif args.command == "eval":
            pipe = HydroGatePipeline(db_path=args.db_path)
            output = pipe.evaluate_dataset(args.dataset)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, json.JSONDecodeError, VersionConflictError) as exc:
        err_payload = {"status": "ERROR", "error_type": type(exc).__name__, "message": str(exc)}
        print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
