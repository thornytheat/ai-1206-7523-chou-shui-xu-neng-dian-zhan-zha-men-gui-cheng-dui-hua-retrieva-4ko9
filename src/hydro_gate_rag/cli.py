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
from .pipeline import HydroGatePipeline, PipelineResult, load_json_file, project_root_dir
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


def _drill_probe_projection(res: PipelineResult) -> dict[str, Any]:
    """Project a pipeline.ask result to the clearance-relevant drill probe fields."""
    return {
        "as_of_utc": res.as_of_utc,
        "decision_status": res.grounding["decision_status"],
        "refusal_reason": res.grounding["refusal_reason"],
        "cited_directive_ids": list(res.grounding["cited_directive_ids"]),
        "grounded_step_ids": [step["directive_id"] for step in res.grounding["checklist_steps"]],
        "retrieved_ids": [cand["directive_id"] for cand in res.retrieval["candidates"]],
        "acl_leak_detected": res.acl_leak_detected,
        "obsolete_leak_detected": res.obsolete_leak_detected,
    }


def run_drill_scenario(
    scenario_path: str | Path | None = None,
    *,
    db_path: str | None = None,
    include_audit: bool = False,
) -> dict[str, Any]:
    """Run the cross-clearance replacement drill and adjudicate the checklist item by item.

    The scenario fixture drives the full timeline: publish the low-clearance old edition
    and the not-yet-effective high-clearance successor, probe retrieval BEFORE and AFTER
    the effective instant, then adjudicate the prepared checklist at its send instant
    (after the concurrent release has taken effect).  The returned report's
    ``adjudication`` block is the recipient-safe delivery payload; ``checks`` is the
    executable drill verdict.
    """
    root = project_root_dir()
    active_scenario = Path(scenario_path or root / "sample_data/drill_cross_class_checklist.json")
    scenario = load_json_file(active_scenario)
    expectations = scenario.get("expectations", {})
    timeline = scenario["timeline"]
    recipient_id = scenario.get("recipient_operator_id", "op_shift_lead_a")
    old_id = expectations.get("old_edition_id", "DIR-DRILL-INT-701-V1")
    new_secret_id = expectations.get("new_secret_edition_id", "DIR-DRILL-INT-701-V2")
    stale_item_id = expectations.get("stale_item_id", "ITM-01-OLD-CROSS-CLASS")
    deliverable_item_ids = list(expectations.get("deliverable_item_ids", []))

    with tempfile.TemporaryDirectory(prefix="hydro_drill_") as tmp_dir:
        tmp = Path(tmp_dir)
        active_db = db_path or str(tmp / "drill.sqlite3")
        pipe = HydroGatePipeline(db_path=active_db)

        # 1) Publish the cross-classification edition pair as concurrent releases.  The new
        #    high-clearance edition carries a future effective_from relative to the pre probe.
        release_summary: list[dict[str, Any]] = []
        for edition in scenario.get("editions", []):
            snap = pipe.edition_vault.get_snapshot()
            receipt = pipe.edition_vault.publish_directive(
                directive_payload=edition,
                expected_version=snap.epoch_seq,
                actor_id=scenario.get("publisher_actor", "op_chief_eng"),
                reason="drill_cross_class_release",
            )
            release_summary.append(
                {
                    "directive_id": edition["directive_id"],
                    "edition_no": int(edition.get("edition_no", 1)),
                    "min_clearance": edition.get("min_clearance", ""),
                    "effective_from": edition.get("effective_from"),
                    "effective_until": edition.get("effective_until"),
                    "new_epoch": receipt.new_epoch,
                    "new_config_hash": receipt.new_config_hash,
                }
            )

        principal = pipe.get_principal(recipient_id)

        # 2) Retrieval probes on both sides of the high-clearance edition's effective instant.
        probe_before = _drill_probe_projection(
            pipe.ask(
                operator_id=recipient_id,
                query_utterance=scenario["probe_query"],
                as_of_utc=timeline["pre_effect_utc"],
            )
        )
        probe_after = _drill_probe_projection(
            pipe.ask(
                operator_id=recipient_id,
                query_utterance=scenario["probe_query"],
                as_of_utc=timeline["post_effect_utc"],
            )
        )

        # 3) Adjudicate the checklist AT SEND TIME (concurrent release already effective).
        #    A fresh trace id is generated per run so repeated runs against a persistent WAL
        #    database never collide with the citation journal's UNIQUE trace_id.
        adjudication = pipe.adjudicate_drill_checklist(
            checklist=scenario["checklist"],
            operator_id=recipient_id,
        )
        safe_dto = adjudication.to_dict()

        # 4) Whole-delivery-package leak scan against every record denied to the recipient.
        snap = pipe.edition_vault.get_snapshot()
        acl_result = pipe.acl_pruner.prune_corpus(
            principal,
            snap.directives,
            config_hash=snap.config_hash,
        )
        records_by_id = {str(d["directive_id"]): d for d in snap.directives}
        protected_strings: list[str] = []
        for deny in acl_result.denied_records:
            record = records_by_id.get(deny.directive_id, {})
            for key in ("directive_id", "clause_title", "clause_body"):
                value = str(record.get(key, "")).strip()
                if value:
                    protected_strings.append(value)
        protected_strings = sorted(set(protected_strings), key=len, reverse=True)

        safe_blob = json.dumps(
            {
                "probe_before_effect": probe_before,
                "probe_after_effect": probe_after,
                "adjudication": safe_dto,
            },
            ensure_ascii=False,
        )
        disclosure_hits = [
            {"protected": secret}
            for secret in protected_strings
            if secret and secret in safe_blob
        ]

        chain_report = pipe.cite_ledger.verify_chain()
        ledger_entry = safe_dto.get("ledger_entry") or {}
        adj_by_item = {item["item_id"]: item for item in safe_dto["items"]}
        delivered_ids = [item["item_id"] for item in safe_dto["items"] if item["verdict"] == "DELIVERABLE"]
        stale_ruling = adj_by_item.get(stale_item_id, {})

        all_before_ids = set(probe_before["cited_directive_ids"] + probe_before["grounded_step_ids"] + probe_before["retrieved_ids"])
        all_after_ids = set(probe_after["cited_directive_ids"] + probe_after["grounded_step_ids"] + probe_after["retrieved_ids"])

        checks = {
            "old_edition_queryable_before_new_effective": old_id in all_before_ids,
            "old_edition_not_hit_after_new_effective": old_id not in all_after_ids,
            "new_secret_edition_never_returned_to_recipient": new_secret_id not in all_before_ids | all_after_ids,
            "stale_checklist_item_rejected_at_send": (
                stale_ruling.get("verdict") == "REJECTED"
                and stale_ruling.get("reason_code") == "DRILL_CITATION_NOT_EFFECTIVE_AT_SEND"
            ),
            "sufficient_items_delivered_individually": all(iid in delivered_ids for iid in deliverable_item_ids),
            "form_ruling_is_partial_delivery": safe_dto["overall_decision"] == expectations.get(
                "overall_decision", "PARTIALLY_DELIVERED"
            ),
            "ledger_cites_only_deliverable_basis": old_id not in (ledger_entry.get("cited_directives") or []),
            "ledger_blocks_just_invalidated_edition": old_id in (ledger_entry.get("blocked_directives") or []),
            "ledger_hash_chain_valid": chain_report.valid,
            "safe_delivery_package_has_no_classified_disclosure": not disclosure_hits
            and bool(safe_dto["redaction"]["leak_scan_clean"]),
            "acl_leak_flags_clear": not probe_before["acl_leak_detected"] and not probe_after["acl_leak_detected"],
            "obsolete_leak_flags_clear": not probe_before["obsolete_leak_detected"] and not probe_after["obsolete_leak_detected"],
        }
        checks["all_passed"] = all(checks.values())

        report: dict[str, Any] = {
            "mode": "drill",
            "scenario_id": scenario["scenario_id"],
            "title": scenario.get("title"),
            "scenario_path": str(active_scenario),
            "status": "DRILL_VERIFIED" if checks["all_passed"] else "DRILL_CHECK_FAILED",
            "recipient_operator_id": recipient_id,
            "recipient_clearance": principal.clearance_level,
            "timeline": timeline,
            "release_summary": release_summary,
            "probe_before_effect": probe_before,
            "probe_after_effect": probe_after,
            "adjudication": safe_dto,
            "leak_scan": {
                "protected_string_count": len(protected_strings),
                "disclosure_hits": disclosure_hits,
            },
            "ledger_chain": chain_report.to_dict(),
            "checks": checks,
        }
        if include_audit:
            report["adjudication_audit"] = adjudication.to_audit_dict()["audit_view"]
        return report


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

    drill_p = sub.add_parser(
        "drill",
        aliases=["drill-check", "drill-verify", "checklist"],
        help="Run cross-classification replacement drill and adjudicate checklist items at send time",
    )
    drill_p.add_argument(
        "--scenario",
        default=str(project_root_dir() / "sample_data/drill_cross_class_checklist.json"),
        help="Drill scenario JSON (editions, timeline, checklist)",
    )
    drill_p.add_argument("--db-path", default=None)
    drill_p.add_argument(
        "--include-audit",
        action="store_true",
        help="Include privileged audit view with successor identifiers in the report",
    )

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
        elif args.command in {"drill", "drill-check", "drill-verify", "checklist"}:
            output = run_drill_scenario(
                args.scenario,
                db_path=args.db_path,
                include_audit=args.include_audit,
            )
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0 if output["checks"]["all_passed"] else 1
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
