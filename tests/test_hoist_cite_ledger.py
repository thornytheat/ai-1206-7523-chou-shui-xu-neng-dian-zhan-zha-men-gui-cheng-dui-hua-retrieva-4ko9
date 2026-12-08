import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from hydro_gate_rag.hoist_cite_ledger import HoistCiteLedgerService
from hydro_gate_rag.hoist_cite_ledger.contracts import GENESIS_PREV_HASH
from hydro_gate_rag.vault_wal_db import HydroWalDatabase


class TestHoistCiteLedger(unittest.TestCase):
    def test_sha256_hash_chain_linkage_and_verification(self) -> None:
        svc = HoistCiteLedgerService()
        e1 = svc.record_decision(
            trace_id="t1",
            operator_id="op_lead",
            powerhouse_zone="UPPER_INTAKE",
            query_text="1号机充水平压",
            decision_status="GROUNDED",
            cited_directives=["DIR-INT-101-V2"],
            blocked_directives=["DIR-INT-101-V1"],
            config_hash="cfg_a",
        )
        e2 = svc.record_decision(
            trace_id="t2",
            operator_id="op_trainee",
            powerhouse_zone="LOWER_TAILRACE",
            query_text="4号机黑启动",
            decision_status="REFUSE_UNGROUNDED",
            cited_directives=[],
            blocked_directives=["DIR-PHB-402-CONFIDENTIAL"],
            config_hash="cfg_a",
        )
        self.assertEqual(e1.prev_hash, GENESIS_PREV_HASH)
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        report = svc.verify_chain()
        self.assertTrue(report.valid)
        self.assertEqual(report.entry_count, 2)
        self.assertEqual(report.tail_hash, e2.entry_hash)

    def test_tamper_detection_catches_modified_citation(self) -> None:
        svc = HoistCiteLedgerService()
        e1 = svc.record_decision(
            trace_id="t1",
            operator_id="op_lead",
            powerhouse_zone="UPPER_INTAKE",
            query_text="1号机充水平压",
            decision_status="GROUNDED",
            cited_directives=["DIR-INT-101-V2"],
            blocked_directives=[],
            config_hash="cfg_a",
        )
        tampered = replace(e1, cited_directives=("DIR-INT-101-V1",))
        report = svc.verify_chain([tampered])
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq_no, 1)
        self.assertIn("tamper", report.failure_reason)

    def test_broken_prev_hash_link_detected(self) -> None:
        svc = HoistCiteLedgerService()
        e1 = svc.record_decision(
            trace_id="t1",
            operator_id="op_lead",
            powerhouse_zone="UPPER_INTAKE",
            query_text="q1",
            decision_status="GROUNDED",
            cited_directives=["D1"],
            blocked_directives=[],
            config_hash="c1",
        )
        e2 = svc.record_decision(
            trace_id="t2",
            operator_id="op_lead",
            powerhouse_zone="UPPER_INTAKE",
            query_text="q2",
            decision_status="GROUNDED",
            cited_directives=["D2"],
            blocked_directives=[],
            config_hash="c1",
        )
        broken_e2 = replace(e2, prev_hash="f" * 64)
        report = svc.verify_chain([e1, broken_e2])
        self.assertFalse(report.valid)
        self.assertEqual(report.broken_seq_no, 2)

    def test_config_hash_summary_cache_and_invalidation(self) -> None:
        svc = HoistCiteLedgerService()
        svc.record_decision(
            trace_id="t1",
            operator_id="op1",
            powerhouse_zone="UPPER_INTAKE",
            query_text="q1",
            decision_status="GROUNDED",
            cited_directives=["D1"],
            blocked_directives=[],
            config_hash="c1",
        )
        s1 = svc.summarize("c1")
        s2 = svc.summarize("c1")
        self.assertFalse(s1["cache_hit"])
        self.assertTrue(s2["cache_hit"])

        svc.invalidate_cache("c2")
        s3 = svc.summarize("c2")
        self.assertFalse(s3["cache_hit"])

    def test_atomic_fsync_replace_export_leaves_no_tmp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wal_db = HydroWalDatabase(tmp_dir / "ledger.sqlite3")
            svc = HoistCiteLedgerService(wal_db=wal_db)
            svc.record_decision(
                trace_id="t-wal-1",
                operator_id="op_shift_lead_a",
                powerhouse_zone="UPPER_INTAKE",
                query_text="1号机进水口闸门锁定梁",
                decision_status="GROUNDED",
                cited_directives=["DIR-INT-101-V2"],
                blocked_directives=["DIR-INT-101-V1"],
                config_hash="cfg_wal_1",
            )
            export_path = tmp_dir / "exports" / "ledger_out.json"
            manifest = svc.export_atomic_json(export_path, config_hash="cfg_wal_1")
            self.assertTrue(export_path.is_file())
            self.assertTrue(manifest.chain_valid)
            self.assertEqual(manifest.entry_count, 1)

            leftover_tmps = [p.name for p in export_path.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftover_tmps, [])

            loaded = json.loads(export_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["config_hash"], "cfg_wal_1")
            self.assertTrue(loaded["chain_verification"]["valid"])

    def test_wal_backed_ledger_persists_across_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "persist.sqlite3"
            svc1 = HoistCiteLedgerService(wal_db=HydroWalDatabase(db_path))
            svc1.record_decision(
                trace_id="tr-persist-1",
                operator_id="op1",
                powerhouse_zone="UPPER_INTAKE",
                query_text="q1",
                decision_status="GROUNDED",
                cited_directives=["D1"],
                blocked_directives=[],
                config_hash="h1",
            )
            svc2 = HoistCiteLedgerService(wal_db=HydroWalDatabase(db_path))
            entries = svc2.list_entries()
            self.assertEqual(len(entries), 1)
            self.assertTrue(svc2.verify_chain(entries).valid)


if __name__ == "__main__":
    unittest.main()
