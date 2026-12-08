import unittest

from hydro_gate_rag.plant_acl_pruner import OperatorPrincipal, PlantAclPrunerService


SAMPLE_CORPUS = [
    {
        "directive_id": "DIR-U1-INTAKE",
        "edition_no": 1,
        "powerhouse_zone": "UPPER_INTAKE",
        "unit_id": "UNIT-1",
        "min_clearance": "L2_OPERATOR",
        "required_permit": "PTW-INTAKE-02",
        "risk_tags": [],
    },
    {
        "directive_id": "DIR-U4-CONFIDENTIAL",
        "edition_no": 1,
        "powerhouse_zone": "UNDERGROUND_PH_B",
        "unit_id": "UNIT-4",
        "min_clearance": "L4_CHIEF_ENG",
        "required_permit": "PTW-OVERRIDE-99",
        "risk_tags": ["EMERGENCY_DROP"],
    },
    {
        "directive_id": "DIR-U3-TAIL",
        "edition_no": 1,
        "powerhouse_zone": "LOWER_TAILRACE",
        "unit_id": "UNIT-3",
        "min_clearance": "L1_TRAINEE",
        "required_permit": "",
        "risk_tags": [],
    },
]


class TestPlantAclPruner(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = PlantAclPrunerService()
        self.shift_lead = OperatorPrincipal(
            operator_id="op_lead_a",
            display_name="Shift Lead A",
            clearance_level="L3_SHIFT_LEAD",
            allowed_zones=frozenset({"UPPER_INTAKE", "UNDERGROUND_PH_A"}),
            allowed_units=frozenset({"UNIT-1", "UNIT-2"}),
            active_permits=frozenset({"PTW-INTAKE-02"}),
            deny_tags=frozenset(),
        )

    def test_prunes_unauthorized_zone_unit_and_clearance_before_retrieval(self) -> None:
        res = self.svc.prune_corpus(self.shift_lead, SAMPLE_CORPUS, config_hash="cfg_v1")
        self.assertEqual(res.authorized_ids, frozenset({"DIR-U1-INTAKE"}))
        self.assertEqual(res.denied_ids, frozenset({"DIR-U4-CONFIDENTIAL", "DIR-U3-TAIL"}))
        reasons = {d.directive_id: d.reason_code for d in res.denied_records}
        self.assertEqual(reasons["DIR-U4-CONFIDENTIAL"], "DENY_ZONE_MISMATCH")
        self.assertEqual(reasons["DIR-U3-TAIL"], "DENY_ZONE_MISMATCH")

    def test_missing_work_permit_blocks_clause(self) -> None:
        no_permit = OperatorPrincipal(
            operator_id="op_no_ptw",
            display_name="No Permit",
            clearance_level="L3_SHIFT_LEAD",
            allowed_zones=frozenset({"UPPER_INTAKE"}),
            allowed_units=frozenset({"UNIT-1"}),
            active_permits=frozenset(),
        )
        res = self.svc.prune_corpus(no_permit, SAMPLE_CORPUS, config_hash="cfg_v1")
        self.assertNotIn("DIR-U1-INTAKE", res.authorized_ids)
        reasons = {d.directive_id: d.reason_code for d in res.denied_records}
        self.assertEqual(reasons["DIR-U1-INTAKE"], "DENY_PERMIT_MISSING")

    def test_insufficient_clearance_and_deny_tags(self) -> None:
        trainee = OperatorPrincipal(
            operator_id="op_trainee",
            display_name="Trainee",
            clearance_level="L1_TRAINEE",
            allowed_zones=frozenset({"UNDERGROUND_PH_B"}),
            allowed_units=frozenset({"UNIT-4"}),
            active_permits=frozenset({"PTW-OVERRIDE-99"}),
            deny_tags=frozenset({"EMERGENCY_DROP"}),
        )
        res = self.svc.prune_corpus(trainee, [SAMPLE_CORPUS[1]], config_hash="cfg_v1")
        self.assertEqual(res.authorized_count, 0)
        self.assertEqual(res.denied_records[0].reason_code, "DENY_CLEARANCE_INSUFFICIENT")

        high_clearance_with_tag = OperatorPrincipal(
            operator_id="op_tagged",
            display_name="Tagged",
            clearance_level="L4_CHIEF_ENG",
            allowed_zones=frozenset({"UNDERGROUND_PH_B"}),
            allowed_units=frozenset({"UNIT-4"}),
            active_permits=frozenset({"PTW-OVERRIDE-99"}),
            deny_tags=frozenset({"EMERGENCY_DROP"}),
        )
        res2 = self.svc.prune_corpus(high_clearance_with_tag, [SAMPLE_CORPUS[1]], config_hash="cfg_v1")
        self.assertEqual(res2.denied_records[0].reason_code, "DENY_SAFETY_TAG_LOCKED")

    def test_config_hash_cache_hit_and_invalidation(self) -> None:
        first = self.svc.prune_corpus(self.shift_lead, SAMPLE_CORPUS, config_hash="cfg_v1")
        second = self.svc.prune_corpus(self.shift_lead, SAMPLE_CORPUS, config_hash="cfg_v1")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        third = self.svc.prune_corpus(self.shift_lead, SAMPLE_CORPUS, config_hash="cfg_v2")
        self.assertFalse(third.cache_hit)
        self.assertGreaterEqual(self.svc.invalidation_count, 1)

    def test_verify_no_leak_catches_sneaked_ids(self) -> None:
        res = self.svc.prune_corpus(self.shift_lead, SAMPLE_CORPUS, config_hash="cfg_v1")
        leaks = self.svc.verify_no_leak(["DIR-U1-INTAKE", "DIR-U4-CONFIDENTIAL"], res)
        self.assertEqual(leaks, ["DIR-U4-CONFIDENTIAL"])

    def test_target_unit_filter_narrows_authorized_pool(self) -> None:
        chief = OperatorPrincipal(
            operator_id="op_chief",
            display_name="Chief",
            clearance_level="L4_CHIEF_ENG",
            allowed_zones=frozenset({"*"}),
            allowed_units=frozenset({"*"}),
            active_permits=frozenset({"PTW-INTAKE-02", "PTW-OVERRIDE-99"}),
        )
        res = self.svc.prune_corpus(chief, SAMPLE_CORPUS, config_hash="cfg_v1", target_unit_filter="UNIT-3")
        self.assertEqual(res.authorized_ids, frozenset({"DIR-U3-TAIL"}))


if __name__ == "__main__":
    unittest.main()
