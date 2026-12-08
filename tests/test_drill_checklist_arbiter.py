"""Tests for the drill-procedure cross-clearance checklist adjudication subsystem.

Covers the full requirement timeline:
* high-clearance successor not yet effective -> low-clearance old edition stays queryable;
* successor effective -> low-clearance search/forms can no longer hit the old edition;
* a concurrent release effective before checklist dispatch -> stale items rejected and the
  hash-chained ledger records them as blocked (never cited);
* mixed forms are adjudicated item by item -> sufficient items are delivered partially;
* low-clearance delivery payloads and refusal bases never disclose the successor id/title/body;
* L4 recipients receive the authorized successor identity;
* CLI and HTTP surfaces wire the same ruling.
"""

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from hydro_gate_rag.cli import main as cli_main
from hydro_gate_rag.cli import run_drill_scenario
from hydro_gate_rag.drill_checklist_arbiter import (
    OVERALL_NOT_DELIVERABLE,
    OVERALL_PARTIALLY_DELIVERED,
    ITEM_VERDICT_DELIVERABLE,
    ITEM_VERDICT_REJECTED,
    REASON_CITATION_ACL_DENIED,
    REASON_CITATION_MISSING,
    REASON_CITATION_NOT_EFFECTIVE,
    REASON_ITEM_NOT_GROUNDED,
    DrillChecklistArbiterService,
)
from hydro_gate_rag.gate_rev_resolver import GateRevResolverService
from hydro_gate_rag.hoist_cite_ledger import HoistCiteLedgerService
from hydro_gate_rag.pipeline import HydroGatePipeline, project_root_dir
from hydro_gate_rag.plant_acl_pruner import OperatorPrincipal
from hydro_gate_rag.server import create_http_server


ROOT = project_root_dir()
SCENARIO_PATH = ROOT / "sample_data" / "drill_cross_class_checklist.json"
SEED_PATH = ROOT / "configs" / "gate_directives_seed.json"

OLD_ID = "DIR-DRILL-INT-701-V1"
NEW_SECRET_ID = "DIR-DRILL-INT-701-V2"
SECRET_TITLE_MARKER = "总工限阅"
SECRET_BODY_MARKER = "高密级演练秘密正文"

LEAD_PRINCIPAL = OperatorPrincipal(
    operator_id="op_shift_lead_a",
    display_name="张值长（地下厂房A值）",
    clearance_level="L3_SHIFT_LEAD",
    allowed_zones=frozenset({"UPPER_INTAKE", "UNDERGROUND_PH_A", "LOWER_TAILRACE"}),
    allowed_units=frozenset({"UNIT-1", "UNIT-2"}),
    active_permits=frozenset({"PTW-HYD-101", "PTW-INTAKE-02"}),
    deny_tags=frozenset(),
)

CHIEF_PRINCIPAL = OperatorPrincipal(
    operator_id="op_chief_eng",
    display_name="王总工（全站）",
    clearance_level="L4_CHIEF_ENG",
    allowed_zones=frozenset({"*"}),
    allowed_units=frozenset({"*"}),
    active_permits=frozenset({"PTW-HYD-101", "PTW-INTAKE-02", "PTW-TAIL-09", "PTW-OVERRIDE-99"}),
    deny_tags=frozenset(),
)


def load_scenario() -> dict:
    return json.loads(SCENARIO_PATH.read_text(encoding="utf-8"))


def build_corpus() -> list[dict]:
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    scenario = load_scenario()
    return list(seed["directives"]) + list(scenario["editions"])


class TestTimeGatedCrossClassSupersession(unittest.TestCase):
    """The resolver must not let a future high-clearance edition supersede the old one early."""

    def setUp(self) -> None:
        self.svc = GateRevResolverService()
        scenario = load_scenario()
        self.old = next(e for e in scenario["editions"] if e["directive_id"] == OLD_ID)
        self.new = next(e for e in scenario["editions"] if e["directive_id"] == NEW_SECRET_ID)

    def test_old_edition_stays_active_before_new_effective(self) -> None:
        res = self.svc.resolve_revisions(
            [self.old, self.new],
            as_of_utc="2026-12-08T08:30:00+08:00",
            config_hash="drill-test",
        )
        self.assertIn(OLD_ID, res.active_ids)
        self.assertNotIn(NEW_SECRET_ID, res.active_ids)
        reasons = {b.directive_id: b.reason_code for b in res.blocked_directives}
        self.assertEqual(reasons[NEW_SECRET_ID], "BLOCKED_NOT_YET_EFFECTIVE")
        self.assertNotIn(OLD_ID, reasons)

    def test_old_blocked_after_new_effective_at_half_open_boundary(self) -> None:
        for moment in ("2026-12-08T09:00:00+08:00", "2026-12-08T09:10:00+08:00"):
            res = self.svc.resolve_revisions(
                [self.old, self.new],
                as_of_utc=moment,
                config_hash="drill-test",
            )
            self.assertIn(NEW_SECRET_ID, res.active_ids)
            self.assertNotIn(OLD_ID, res.active_ids)
            reasons = {b.directive_id: b.reason_code for b in res.blocked_directives}
            self.assertEqual(reasons[OLD_ID], "BLOCKED_SUPERSEDED")


class TestDrillChecklistArbiter(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = load_scenario()
        self.corpus = build_corpus()
        self.arbiter = DrillChecklistArbiterService()
        self.ledger = HoistCiteLedgerService()

    def _adjudicate(self, principal: OperatorPrincipal = LEAD_PRINCIPAL, *, ledger=None):
        return self.arbiter.adjudicate(
            checklist=self.scenario["checklist"],
            principal=principal,
            directives=self.corpus,
            config_hash="drill-test-config",
            epoch_seq=3,
            cite_ledger=ledger if ledger is not None else self.ledger,
        )

    def test_mixed_form_is_adjudicated_item_by_item_with_partial_delivery(self) -> None:
        result = self._adjudicate()
        safe = result.to_dict()

        self.assertEqual(result.overall_decision, OVERALL_PARTIALLY_DELIVERED)
        self.assertEqual(safe["overall_decision"], "PARTIALLY_DELIVERED")
        self.assertEqual(len(result.deliverable_items), 2)
        self.assertEqual(len(result.rejected_items), 2)

        by_id = {item.item_id: item for item in result.items}
        stale = by_id["ITM-01-OLD-CROSS-CLASS"]
        self.assertEqual(stale.verdict, ITEM_VERDICT_REJECTED)
        self.assertEqual(stale.reason_code, REASON_CITATION_NOT_EFFECTIVE)
        self.assertEqual(stale.upstream_reason_code, "BLOCKED_SUPERSEDED")

        wrong_param = by_id["ITM-04-WRONG-LOCK-PRESSURE"]
        self.assertEqual(wrong_param.verdict, ITEM_VERDICT_REJECTED)
        self.assertEqual(wrong_param.reason_code, REASON_ITEM_NOT_GROUNDED)
        self.assertEqual(wrong_param.upstream_reason_code, "NUMERIC_PARAMETER_MISMATCH")

        for good_id in ("ITM-02-CURRENT-INTAKE-V2", "ITM-03-HYD-LOW-PRESSURE"):
            item = by_id[good_id]
            self.assertEqual(item.verdict, ITEM_VERDICT_DELIVERABLE)
            self.assertGreaterEqual(item.support_score, 0.35)
            self.assertTrue(item.numeric_consistent)
            self.assertTrue(item.delivered_instruction)

        delivered_ids = {i["item_id"] for i in safe["delivery"]["deliverable_items"]}
        self.assertEqual(
            delivered_ids,
            {"ITM-02-CURRENT-INTAKE-V2", "ITM-03-HYD-LOW-PRESSURE"},
        )

    def test_low_clearance_delivery_redacts_successor_number_title_and_body(self) -> None:
        result = self._adjudicate()
        safe_blob = json.dumps(result.to_dict(), ensure_ascii=False)

        # The high-clearance successor number / title marker / body marker must never reach
        # the L3 recipient's delivery payload or the attached refusal basis.
        self.assertNotIn(NEW_SECRET_ID, safe_blob)
        self.assertNotIn(SECRET_TITLE_MARKER, safe_blob)
        self.assertNotIn(SECRET_BODY_MARKER, safe_blob)
        self.assertNotIn("0.02MPa", safe_blob)
        self.assertNotIn("18.0MPa", safe_blob)

        # The generic refusal basis names no successor identity.
        stale_basis = next(b for b in result.refusal_basis if b["item_id"] == "ITM-01-OLD-CROSS-CLASS")
        self.assertNotIn(NEW_SECRET_ID, stale_basis["reason_message"])
        self.assertNotIn("DIR-DRILL-INT-701-V2", stale_basis["reason_message"])

        self.assertTrue(result.redaction.leak_scan_clean)
        self.assertEqual(result.redaction.suppressed_successor_count, 1)
        self.assertGreaterEqual(result.redaction.protected_directive_count, 1)
        self.assertEqual(result.redaction.findings, ())

        # The internal audit view retains the chain for privileged audit.
        audit_blob = json.dumps(result.to_audit_dict(), ensure_ascii=False)
        self.assertIn(NEW_SECRET_ID, audit_blob)
        chain = result.successor_chain
        self.assertTrue(
            any(c["cited_directive_id"] == OLD_ID and c["successor_directive_id"] == NEW_SECRET_ID for c in chain)
        )
        chain_link = next(c for c in chain if c["successor_directive_id"] == NEW_SECRET_ID)
        self.assertFalse(chain_link["disclosed_to_recipient"])

    def test_l4_chief_recipient_may_receive_successor_identity(self) -> None:
        result = self._adjudicate(CHIEF_PRINCIPAL, ledger=HoistCiteLedgerService())
        safe = result.to_dict()
        stale = next(i for i in safe["items"] if i["item_id"] == "ITM-01-OLD-CROSS-CLASS")
        self.assertEqual(stale["verdict"], ITEM_VERDICT_REJECTED)
        self.assertEqual(stale["successor_directive_id"], NEW_SECRET_ID)
        self.assertIn(NEW_SECRET_ID, stale["reason_message"])
        self.assertTrue(safe["redaction"]["leak_scan_clean"])
        chain_link = next(c for c in result.successor_chain if c["successor_directive_id"] == NEW_SECRET_ID)
        self.assertTrue(chain_link["disclosed_to_recipient"])

    def test_ledger_records_delivered_citations_and_blocks_stale_edition(self) -> None:
        result = self._adjudicate()
        entry = result.ledger_entry
        self.assertIsNotNone(entry)
        self.assertEqual(entry["decision_status"], OVERALL_PARTIALLY_DELIVERED)
        self.assertIn("DIR-INT-101-V2", entry["cited_directives"])
        self.assertIn("DIR-HYD-102-V1", entry["cited_directives"])
        self.assertNotIn(OLD_ID, entry["cited_directives"])
        self.assertIn(OLD_ID, entry["blocked_directives"])
        self.assertNotIn(NEW_SECRET_ID, entry["blocked_directives"])
        report = self.ledger.verify_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.entry_count, 1)

    def test_missing_citation_item_rejected_and_all_rejected_form_not_deliverable(self) -> None:
        checklist = {
            "drill_id": "DRILL-EMPTY",
            "checklist_no": "CKD-MISSING",
            "title": "缺失引用核对单",
            "send_at_utc": "2026-12-08T09:10:00+08:00",
            "items": [
                {"item_no": 1, "item_id": "ITM-X", "title": "无据事项", "instruction": "按某规程核对压力值。",
                 "cited_directive_id": "DIR-DOES-NOT-EXIST"},
            ],
        }
        result = self.arbiter.adjudicate(
            checklist=checklist,
            principal=LEAD_PRINCIPAL,
            directives=self.corpus,
            config_hash="cfg-missing",
            record_ledger=False,
        )
        self.assertEqual(result.overall_decision, OVERALL_NOT_DELIVERABLE)
        item = result.items[0]
        self.assertEqual(item.verdict, ITEM_VERDICT_REJECTED)
        self.assertEqual(item.reason_code, REASON_CITATION_MISSING)
        self.assertTrue(result.redaction.leak_scan_clean)

    def test_direct_acl_denied_citation_uses_safe_basis_without_secret_text(self) -> None:
        secret_record = next(e for e in self.scenario["editions"] if e["directive_id"] == NEW_SECRET_ID)
        checklist = {
            "drill_id": "DRILL-ACL",
            "checklist_no": "CKD-ACL",
            "title": "越权引用核对单",
            "send_at_utc": "2026-12-08T09:10:00+08:00",
            "items": [
                {"item_no": 1, "item_id": "ITM-SECRET", "title": "直接引用高密级新版",
                 "instruction": secret_record["clause_body"], "cited_directive_id": NEW_SECRET_ID},
            ],
        }
        result = self.arbiter.adjudicate(
            checklist=checklist,
            principal=LEAD_PRINCIPAL,
            directives=[secret_record],
            config_hash="cfg-acl",
            record_ledger=False,
        )
        item = result.items[0]
        self.assertEqual(item.reason_code, REASON_CITATION_ACL_DENIED)
        self.assertEqual(item.upstream_reason_code, "DENY_CLEARANCE_INSUFFICIENT")
        self.assertNotIn(NEW_SECRET_ID, item.safe_reason_message)
        self.assertNotIn(SECRET_BODY_MARKER, item.safe_reason_message)

    def test_invalid_checklist_payload_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.arbiter.adjudicate(
                checklist={"drill_id": "D", "checklist_no": "C", "items": []},
                principal=LEAD_PRINCIPAL,
                directives=self.corpus,
            )
        with self.assertRaises(ValueError):
            self.arbiter.adjudicate(
                checklist={"drill_id": "D", "checklist_no": "C", "send_at_utc": "2026-12-08T09:10:00+08:00"},
                principal=LEAD_PRINCIPAL,
                directives=self.corpus,
            )

    def test_fully_delivered_form_when_all_items_grounded(self) -> None:
        checklist = {
            "drill_id": "DRILL-OK",
            "checklist_no": "CKD-OK",
            "title": "全部有效核对单",
            "send_at_utc": "2026-12-08T09:10:00+08:00",
            "items": [
                {"item_no": 1, "item_id": "ITM-OK-1", "title": "现行充水平压",
                 "cited_directive_id": "DIR-INT-101-V2",
                 "instruction": "上下游压差小于0.05MPa并持续稳定180秒，主泵油压达到16.5MPa以上方可解除机械锁定梁。"},
            ],
        }
        result = self.arbiter.adjudicate(
            checklist=checklist,
            principal=LEAD_PRINCIPAL,
            directives=self.corpus,
            config_hash="cfg-ok",
            record_ledger=False,
        )
        self.assertEqual(result.overall_decision, "FULLY_DELIVERED")
        self.assertEqual(len(result.deliverable_items), 1)


class TestDrillPipelineAndCli(unittest.TestCase):
    def test_pipeline_facade_uses_live_vault_and_wal_ledger(self) -> None:
        scenario = load_scenario()
        with tempfile.TemporaryDirectory() as tmp:
            pipe = HydroGatePipeline(db_path=Path(tmp) / "drill_pipeline.sqlite3")
            for edition in scenario["editions"]:
                snap = pipe.edition_vault.get_snapshot()
                pipe.edition_vault.publish_directive(
                    directive_payload=edition,
                    expected_version=snap.epoch_seq,
                    actor_id="test_drill",
                    reason="unit_test_release",
                )

            result = pipe.adjudicate_drill_checklist(
                checklist=scenario["checklist"],
                operator_id="op_shift_lead_a",
            )
            safe = result.to_dict()
            self.assertEqual(safe["overall_decision"], OVERALL_PARTIALLY_DELIVERED)
            blob = json.dumps(safe, ensure_ascii=False)
            self.assertNotIn(NEW_SECRET_ID, blob)
            self.assertNotIn(SECRET_BODY_MARKER, blob)
            self.assertTrue(safe["redaction"]["leak_scan_clean"])

            chain = pipe.cite_ledger.verify_chain()
            self.assertTrue(chain.valid)
            drill_entries = [e for e in pipe.cite_ledger.list_entries()
                             if e.decision_status == OVERALL_PARTIALLY_DELIVERED]
            self.assertEqual(len(drill_entries), 1)
            self.assertIn(OLD_ID, drill_entries[0].blocked_directives)
            self.assertNotIn(OLD_ID, drill_entries[0].cited_directives)

    def test_run_drill_scenario_report_all_checks_pass(self) -> None:
        report = run_drill_scenario()
        self.assertEqual(report["status"], "DRILL_VERIFIED")
        self.assertTrue(report["checks"]["all_passed"], msg=json.dumps(report["checks"], ensure_ascii=False, indent=2))
        self.assertFalse(report["leak_scan"]["disclosure_hits"])
        self.assertTrue(report["ledger_chain"]["valid"])

        # The CLI entry point prints the same safe report and exits 0.
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["drill"])
        self.assertEqual(rc, 0)
        cli_report = json.loads(buf.getvalue())
        self.assertTrue(cli_report["checks"]["all_passed"])
        cli_blob = json.dumps(cli_report["adjudication"], ensure_ascii=False)
        self.assertNotIn(NEW_SECRET_ID, cli_blob)


class TestDrillHttpRoute(unittest.TestCase):
    def test_http_adjudicate_route_partial_delivery_and_redaction(self) -> None:
        scenario = load_scenario()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            server = create_http_server(
                "127.0.0.1", 0,
                db_path=tmp_path / "drill_http.sqlite3",
                export_dir=tmp_path / "exports",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # Publish the cross-class pair through the optimistic-lock transition API.
                for edition in scenario["editions"]:
                    with urllib.request.urlopen(f"{base}/api/v1/vault/snapshot", timeout=5) as resp:
                        snap = json.loads(resp.read().decode("utf-8"))
                    transition_req = urllib.request.Request(
                        f"{base}/api/v1/vault/transition",
                        data=json.dumps({
                            "action": "publish",
                            "expected_version": snap["epoch_seq"],
                            "actor_id": "op_chief_eng",
                            "reason": "http_drill_release",
                            "directive": edition,
                        }).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(transition_req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)

                adj_req = urllib.request.Request(
                    f"{base}/api/v1/drill/adjudicate",
                    data=json.dumps({
                        "operator_id": "op_shift_lead_a",
                        "checklist": scenario["checklist"],
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(adj_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read().decode("utf-8")
                adj = json.loads(body)
                self.assertEqual(adj["overall_decision"], "PARTIALLY_DELIVERED")
                self.assertEqual(adj["deliverable_count"], 2)
                self.assertEqual(adj["rejected_count"], 2)
                self.assertNotIn(NEW_SECRET_ID, body)
                self.assertNotIn(SECRET_BODY_MARKER, body)
                self.assertTrue(adj["redaction"]["leak_scan_clean"])

                # Missing checklist -> 400.
                bad_req = urllib.request.Request(
                    f"{base}/api/v1/drill/adjudicate",
                    data=json.dumps({"operator_id": "op_shift_lead_a"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(http_err.exception.code, 400)
                http_err.exception.close()

                # Route manifest advertises the new endpoint.
                with urllib.request.urlopen(f"{base}/routes", timeout=5) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))["routes"]
                self.assertIn(
                    ("POST", "/api/v1/drill/adjudicate"),
                    {(r["method"], r["path"]) for r in routes},
                )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
