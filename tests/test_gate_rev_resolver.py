import unittest

from hydro_gate_rag.gate_rev_resolver import GateRevResolverService, parse_utc_epoch_seconds


class TestGateRevResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = GateRevResolverService()

    def test_tarjan_cycle_detection_and_quarantine(self) -> None:
        cyclic_docs = [
            {
                "directive_id": "D-A",
                "clause_family": "FAM1",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": ["D-B"],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": "2027-01-01T00:00:00Z",
            },
            {
                "directive_id": "D-B",
                "clause_family": "FAM1",
                "edition_no": 2,
                "status": "ACTIVE",
                "supersedes_ids": ["D-C"],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": "2027-01-01T00:00:00Z",
            },
            {
                "directive_id": "D-C",
                "clause_family": "FAM1",
                "edition_no": 3,
                "status": "ACTIVE",
                "supersedes_ids": ["D-A"],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": "2027-01-01T00:00:00Z",
            },
        ]
        res = self.svc.resolve_revisions(cyclic_docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="h1")
        self.assertEqual(len(res.cycle_paths), 1)
        self.assertEqual(res.active_ids, frozenset())
        self.assertEqual(res.blocked_ids, frozenset({"D-A", "D-B", "D-C"}))
        self.assertGreaterEqual(len(res.broken_edges), 3)

    def test_self_loop_directive_is_detected_and_blocked(self) -> None:
        self_loop = [
            {
                "directive_id": "D-SELF",
                "clause_family": "FAM_SELF",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": ["D-SELF"],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": None,
            }
        ]
        res = self.svc.resolve_revisions(self_loop, as_of_utc="2026-06-01T00:00:00Z", config_hash="h1")
        self.assertEqual(res.cycle_paths, (("D-SELF", "D-SELF"),))
        self.assertEqual(res.blocked_directives[0].reason_code, "BLOCKED_REVISION_CYCLE")

    def test_half_open_utc_window_and_overlap_conflict(self) -> None:
        self.assertEqual(
            parse_utc_epoch_seconds("2026-06-15T08:00:00+08:00"),
            parse_utc_epoch_seconds("2026-06-15T00:00:00Z"),
        )
        docs = [
            {
                "directive_id": "D-BOUNDARY",
                "clause_family": "FAM_B",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": "2026-06-15T00:00:00Z",
            },
            {
                "directive_id": "D-OV-1",
                "clause_family": "FAM_OV",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UNDERGROUND_PH_A",
                "unit_id": "UNIT-2",
                "effective_from": "2026-05-01T00:00:00+08:00",
                "effective_until": "2026-08-01T00:00:00Z",
            },
            {
                "directive_id": "D-OV-2",
                "clause_family": "FAM_OV",
                "edition_no": 2,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UNDERGROUND_PH_A",
                "unit_id": "UNIT-2",
                "effective_from": "2026-06-01T00:00:00Z",
                "effective_until": "2026-09-01T00:00:00+08:00",
            },
        ]
        # Query exactly at D-BOUNDARY end_utc -> must be BLOCKED_EXPIRED_WINDOW
        res = self.svc.resolve_revisions(docs, as_of_utc="2026-06-15T08:00:00+08:00", config_hash="h1")
        self.assertEqual(res.active_ids, frozenset({"D-OV-2"}))
        reasons = {b.directive_id: b.reason_code for b in res.blocked_directives}
        self.assertEqual(reasons["D-BOUNDARY"], "BLOCKED_EXPIRED_WINDOW")
        self.assertEqual(reasons["D-OV-1"], "BLOCKED_OVERLAP_CONFLICT")
        self.assertEqual(len(res.overlap_conflicts), 1)
        self.assertEqual(res.overlap_conflicts[0].winner_id, "D-OV-2")

    def test_revoked_and_superseded_directives_blocked(self) -> None:
        docs = [
            {
                "directive_id": "D-OLD",
                "clause_family": "F1",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2025-01-01T00:00:00Z",
                "effective_until": None,
            },
            {
                "directive_id": "D-NEW",
                "clause_family": "F1",
                "edition_no": 2,
                "status": "ACTIVE",
                "supersedes_ids": ["D-OLD"],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": None,
            },
            {
                "directive_id": "D-REV",
                "clause_family": "F2",
                "edition_no": 1,
                "status": "REVOKED",
                "supersedes_ids": [],
                "powerhouse_zone": "LOWER_TAILRACE",
                "unit_id": "UNIT-3",
                "effective_from": "2025-01-01T00:00:00Z",
                "effective_until": None,
            },
        ]
        res = self.svc.resolve_revisions(docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="h1")
        self.assertEqual(res.active_ids, frozenset({"D-NEW"}))
        reasons = {b.directive_id: b.reason_code for b in res.blocked_directives}
        self.assertEqual(reasons["D-OLD"], "BLOCKED_SUPERSEDED")
        self.assertEqual(reasons["D-REV"], "BLOCKED_REVOKED")

    def test_not_yet_effective_blocked(self) -> None:
        docs = [
            {
                "directive_id": "D-FUTURE",
                "clause_family": "F_FUT",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2027-01-01T00:00:00Z",
                "effective_until": None,
            }
        ]
        res = self.svc.resolve_revisions(docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="h1")
        self.assertEqual(res.active_ids, frozenset())
        self.assertEqual(res.blocked_directives[0].reason_code, "BLOCKED_NOT_YET_EFFECTIVE")

    def test_cache_hit_and_invalidation_on_config_hash_change(self) -> None:
        docs = [
            {
                "directive_id": "D-1",
                "clause_family": "F1",
                "edition_no": 1,
                "status": "ACTIVE",
                "supersedes_ids": [],
                "powerhouse_zone": "UPPER_INTAKE",
                "unit_id": "UNIT-1",
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_until": None,
            }
        ]
        r1 = self.svc.resolve_revisions(docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="c1")
        r2 = self.svc.resolve_revisions(docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="c1")
        r3 = self.svc.resolve_revisions(docs, as_of_utc="2026-06-01T00:00:00Z", config_hash="c2")
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)
        self.assertFalse(r3.cache_hit)


if __name__ == "__main__":
    unittest.main()
