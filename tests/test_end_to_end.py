import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from hydro_gate_rag.cli import main as cli_main
from hydro_gate_rag.pipeline import HydroGatePipeline
from hydro_gate_rag.server import create_http_server


class TestEndToEndHydroGateRag(unittest.TestCase):
    def test_multiturn_pipeline_prunes_acl_and_blocks_obsolete_directives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = HydroGatePipeline(db_path=Path(tmp) / "e2e.sqlite3")
            res = pipe.ask(
                operator_id="op_shift_lead_a",
                query_utterance="\ufeff那台双向液压启闭机油压低于１４．０ＭＰａ怎么处置？⚙️",
                history=[{"turn_id": 1, "role": "operator", "utterance": "1号机上水库进水口事故闸门"}],
                as_of_utc="2026-06-15T06:00:00Z",
            )
            self.assertFalse(res.acl_leak_detected)
            self.assertFalse(res.obsolete_leak_detected)
            self.assertEqual(res.grounding["decision_status"], "GROUNDED")
            self.assertIn("DIR-HYD-102-V1", res.grounding["cited_directive_ids"])
            self.assertNotIn("DIR-INT-101-V1", res.grounding["cited_directive_ids"])
            self.assertNotIn("DIR-PHB-402-CONFIDENTIAL", res.grounding["cited_directive_ids"])

    def test_unauthorized_trainee_asking_confidential_clause_gets_no_leak_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = HydroGatePipeline(db_path=Path(tmp) / "acl_e2e.sqlite3")
            res = pipe.ask(
                operator_id="op_trainee_b",
                query_utterance="4号机黑启动工况进水口闸门双回路旁路总工令",
                as_of_utc="2026-06-15T06:00:00Z",
            )
            self.assertFalse(res.acl_leak_detected)
            self.assertEqual(res.grounding["decision_status"], "REFUSE_UNGROUNDED")
            self.assertIn("DIR-PHB-402-CONFIDENTIAL", res.acl_prune["denied_records"][0]["directive_id"] if False else [d["directive_id"] for d in res.acl_prune["denied_records"]])

    def test_revoking_directive_immediately_invalidates_caches_and_blocks_future_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipe = HydroGatePipeline(db_path=Path(tmp) / "revoke_e2e.sqlite3")
            res_before = pipe.ask(
                operator_id="op_unit4_maint",
                query_utterance="4号机地下厂房B区尾水管检修门液压锁定操作油压",
                as_of_utc="2026-06-15T06:00:00Z",
            )
            self.assertEqual(res_before.grounding["decision_status"], "GROUNDED")
            self.assertIn("DIR-PHB-401-V1", res_before.grounding["cited_directive_ids"])

            snap = pipe.edition_vault.get_snapshot()
            pipe.edition_vault.revoke_directive(
                directive_id="DIR-PHB-401-V1",
                expected_version=snap.epoch_seq,
                actor_id="op_chief_eng",
                reason="e2e_revoke_check",
            )

            res_after = pipe.ask(
                operator_id="op_unit4_maint",
                query_utterance="4号机地下厂房B区尾水管检修门液压锁定操作油压",
                as_of_utc="2026-06-15T06:00:00Z",
            )
            self.assertFalse(res_after.obsolete_leak_detected)
            self.assertEqual(res_after.grounding["decision_status"], "REFUSE_UNGROUNDED")

    def test_cli_demo_and_degraded_subcommands_return_zero(self) -> None:
        import io
        from contextlib import redirect_stdout

        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc_demo = cli_main(["demo"])
        self.assertEqual(rc_demo, 0)
        demo_json = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_json["status"], "OK")
        self.assertTrue(demo_json["ledger_chain"]["valid"])

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc_deg = cli_main(["degraded"])
        self.assertEqual(rc_deg, 0)
        deg_json = json.loads(buf_deg.getvalue())
        self.assertTrue(deg_json["wal_fallback"]["degraded_fallback"])
        self.assertTrue(deg_json["stale_version_conflict"]["caught"])

    def test_cli_eval_and_ask_subcommands(self) -> None:
        import io
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli.sqlite3")
            buf_eval = io.StringIO()
            with redirect_stdout(buf_eval):
                rc_eval = cli_main(["eval", "--db-path", db_path])
            self.assertEqual(rc_eval, 0)
            ev_json = json.loads(buf_eval.getvalue())
            self.assertEqual(ev_json["all_negative_suite"]["bucket_status"], "ALL_NEGATIVE_BUCKET")

            buf_ask = io.StringIO()
            with redirect_stdout(buf_ask):
                rc_ask = cli_main([
                    "ask",
                    "--operator-id", "op_shift_lead_a",
                    "--query", "1号机进水口事故闸门充水平压要求",
                    "--db-path", db_path,
                ])
            self.assertEqual(rc_ask, 0)
            ask_json = json.loads(buf_ask.getvalue())
            self.assertEqual(ask_json["grounding"]["decision_status"], "GROUNDED")

    def test_http_server_routes_health_ask_transition_and_400_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            server = create_http_server(
                "127.0.0.1",
                0,
                db_path=tmp_path / "srv.sqlite3",
                export_dir=tmp_path / "exports",
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    routes = json.loads(resp.read().decode("utf-8"))
                    self.assertGreaterEqual(len(routes["routes"]), 10)

                ask_req = urllib.request.Request(
                    f"{base}/api/v1/rag/ask",
                    data=json.dumps({
                        "operator_id": "op_shift_lead_a",
                        "query": "1号机双向液压启闭机油压低于14.0MPa闭锁怎么处理",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ask_req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    ask_out = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(ask_out["grounding"]["decision_status"], "GROUNDED")

                # Invalid input -> HTTP 400
                bad_req = urllib.request.Request(
                    f"{base}/api/v1/rag/ask",
                    data=b'{"operator_id": "", "query": ""}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as http_err:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(http_err.exception.code, 400)
                http_err.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
