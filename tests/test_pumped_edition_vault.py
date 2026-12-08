import tempfile
import unittest
from pathlib import Path

from hydro_gate_rag.gate_rev_resolver import GateRevResolverService
from hydro_gate_rag.hoist_cite_ledger import HoistCiteLedgerService
from hydro_gate_rag.plant_acl_pruner import OperatorPrincipal, PlantAclPrunerService
from hydro_gate_rag.pumped_edition_vault import PumpedEditionVaultService
from hydro_gate_rag.vault_wal_db import HydroWalDatabase, VaultStorageError, VersionConflictError


SEED_DIRECTIVES = [
    {
        "directive_id": "DIR-INT-101-V2",
        "clause_family": "INTAKE_PRESSURE_EQUALIZATION",
        "edition_no": 2,
        "status": "ACTIVE",
        "supersedes_ids": ["DIR-INT-101-V1"],
        "powerhouse_zone": "UPPER_INTAKE",
        "unit_id": "UNIT-1",
        "gate_id": "GATE-INTAKE-1",
        "hoist_type": "HOIST-HYD-2X1600KN",
        "min_clearance": "L2_OPERATOR",
        "required_permit": "PTW-INTAKE-02",
        "risk_tags": [],
        "effective_from": "2026-01-01T00:00:00Z",
        "effective_until": None,
        "clause_title": "1号机进水口闸门充水平压",
        "clause_body": "压差小于0.05MPa并保持180秒后解除锁定梁。",
    }
]


class TestPumpedEditionVault(unittest.TestCase):
    def test_stale_version_rejected_and_blocker_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            blocker = tmp_path / "blocker_file"
            blocker.write_text("blocks directory creation", encoding="utf-8")
            blocked_target = blocker / "nested.sqlite"

            wal_db = HydroWalDatabase(blocked_target, fallback_dir=tmp_path / "fallback")
            health = wal_db.get_health()
            self.assertTrue(health.degraded_fallback)
            self.assertTrue(Path(health.active_path).exists())

            vault = PumpedEditionVaultService(wal_db=wal_db)
            snap = vault.seed_initial_directives(SEED_DIRECTIVES, actor_id="test_boot")
            self.assertEqual(snap.epoch_seq, 1)

            with self.assertRaises(VersionConflictError) as ctx:
                vault.revoke_directive(
                    directive_id="DIR-INT-101-V2",
                    expected_version=0,
                    actor_id="op_lead",
                    reason="stale_attempt",
                )
            self.assertEqual(ctx.exception.actual_version, 1)

    def test_transition_updates_config_hash_and_invalidates_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "vault.sqlite3"
            wal_db = HydroWalDatabase(db_path)
            acl = PlantAclPrunerService()
            rev = GateRevResolverService()
            ledger = HoistCiteLedgerService(wal_db=wal_db)
            vault = PumpedEditionVaultService(wal_db, acl, rev, ledger)

            snap = vault.seed_initial_directives(SEED_DIRECTIVES)
            principal = OperatorPrincipal(
                operator_id="op1",
                display_name="Op 1",
                clearance_level="L3_SHIFT_LEAD",
                allowed_zones=frozenset({"UPPER_INTAKE"}),
                allowed_units=frozenset({"UNIT-1"}),
                active_permits=frozenset({"PTW-INTAKE-02"}),
            )

            # Warm all three downstream caches
            acl.prune_corpus(principal, snap.directives, config_hash=snap.config_hash)
            rev.resolve_revisions(snap.directives, as_of_utc="2026-06-01T00:00:00Z", config_hash=snap.config_hash)
            ledger.summarize(snap.config_hash)
            self.assertTrue(acl.prune_corpus(principal, snap.directives, config_hash=snap.config_hash).cache_hit)
            self.assertTrue(rev.resolve_revisions(snap.directives, as_of_utc="2026-06-01T00:00:00Z", config_hash=snap.config_hash).cache_hit)
            self.assertTrue(ledger.summarize(snap.config_hash)["cache_hit"])

            prev_acl_inv = acl.invalidation_count
            prev_rev_inv = rev.invalidation_count
            prev_led_inv = ledger.invalidation_count

            receipt = vault.publish_directive(
                directive_payload={
                    "directive_id": "DIR-INT-102-V1",
                    "clause_family": "INTAKE_SEAL_CHECK",
                    "edition_no": 1,
                    "status": "ACTIVE",
                    "powerhouse_zone": "UPPER_INTAKE",
                    "unit_id": "UNIT-1",
                    "effective_from": "2026-02-01T00:00:00Z",
                    "clause_title": "1号机进水口门槽充水密封检查",
                    "clause_body": "确认水封充气压力0.35MPa正常。",
                },
                expected_version=snap.epoch_seq,
                actor_id="op1",
            )
            self.assertNotEqual(receipt.new_config_hash, snap.config_hash)
            self.assertEqual(set(receipt.invalidated_modules), {"plant_acl_pruner", "gate_rev_resolver", "hoist_cite_ledger"})
            self.assertEqual(acl.invalidation_count, prev_acl_inv + 1)
            self.assertEqual(rev.invalidation_count, prev_rev_inv + 1)
            self.assertEqual(ledger.invalidation_count, prev_led_inv + 1)

            # Next calls with new_config_hash must recompute (cache_hit=False)
            snap2 = vault.get_snapshot()
            self.assertFalse(acl.prune_corpus(principal, snap2.directives, config_hash=snap2.config_hash).cache_hit)
            self.assertFalse(rev.resolve_revisions(snap2.directives, as_of_utc="2026-06-01T00:00:00Z", config_hash=snap2.config_hash).cache_hit)
            self.assertFalse(ledger.summarize(snap2.config_hash)["cache_hit"])

    def test_supersede_creates_replacement_and_marks_old_superseded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wal_db = HydroWalDatabase(Path(tmp) / "vault.sqlite3")
            vault = PumpedEditionVaultService(wal_db=wal_db)
            snap = vault.seed_initial_directives(SEED_DIRECTIVES)

            receipt = vault.supersede_directive(
                directive_id="DIR-INT-101-V2",
                replacement_payload={
                    "directive_id": "DIR-INT-101-V3",
                    "clause_family": "INTAKE_PRESSURE_EQUALIZATION",
                    "edition_no": 3,
                    "status": "ACTIVE",
                    "powerhouse_zone": "UPPER_INTAKE",
                    "unit_id": "UNIT-1",
                    "effective_from": "2026-06-01T00:00:00Z",
                    "clause_title": "1号机进水口闸门充水平压新版V3",
                    "clause_body": "压差小于0.03MPa并保持240秒。",
                },
                expected_version=snap.epoch_seq,
                actor_id="chief_eng",
            )
            self.assertEqual(receipt.new_epoch, 2)
            snap_after = vault.get_snapshot()
            by_id = {d["directive_id"]: d for d in snap_after.directives}
            self.assertEqual(by_id["DIR-INT-101-V2"]["status"], "SUPERSEDED")
            self.assertEqual(by_id["DIR-INT-101-V3"]["status"], "ACTIVE")
            self.assertIn("DIR-INT-101-V2", by_id["DIR-INT-101-V3"]["supersedes_ids"])

    def test_revoke_blocks_directive_and_records_transition_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wal_db = HydroWalDatabase(Path(tmp) / "vault.sqlite3")
            vault = PumpedEditionVaultService(wal_db=wal_db)
            snap = vault.seed_initial_directives(SEED_DIRECTIVES)
            vault.revoke_directive(
                directive_id="DIR-INT-101-V2",
                expected_version=snap.epoch_seq,
                actor_id="chief_eng",
                reason="sensor_calibration_update",
            )
            snap_after = vault.get_snapshot()
            self.assertEqual(snap_after.directives[0]["status"], "REVOKED")
            self.assertEqual(len(snap_after.transitions), 1)
            self.assertEqual(snap_after.transitions[0]["reason"], "sensor_calibration_update")

    def test_unknown_directive_revoke_raises_storage_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wal_db = HydroWalDatabase(Path(tmp) / "vault.sqlite3")
            vault = PumpedEditionVaultService(wal_db=wal_db)
            snap = vault.seed_initial_directives(SEED_DIRECTIVES)
            with self.assertRaises(VaultStorageError):
                vault.revoke_directive(
                    directive_id="DIR-NON-EXISTENT",
                    expected_version=snap.epoch_seq,
                    actor_id="op1",
                )

    def test_invalid_publish_payload_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wal_db = HydroWalDatabase(Path(tmp) / "vault.sqlite3")
            vault = PumpedEditionVaultService(wal_db=wal_db)
            snap = vault.seed_initial_directives(SEED_DIRECTIVES)
            with self.assertRaises(ValueError):
                vault.publish_directive(
                    directive_payload={"directive_id": "DIR-INCOMPLETE"},
                    expected_version=snap.epoch_seq,
                    actor_id="op1",
                )


if __name__ == "__main__":
    unittest.main()
