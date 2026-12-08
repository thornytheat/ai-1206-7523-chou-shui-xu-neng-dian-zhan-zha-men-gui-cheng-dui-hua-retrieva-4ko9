import unittest

from hydro_gate_rag.sluice_clause_fuser import RetrievalChannelConfig, SluiceClauseFuserService


CLAUSES = [
    {
        "directive_id": "DIR-INT-101-V2",
        "edition_no": 2,
        "powerhouse_zone": "UPPER_INTAKE",
        "unit_id": "UNIT-1",
        "hoist_type": "HOIST-HYD-2X1600KN",
        "clause_title": "1号机上水库进水口事故闸门充水平压与锁定梁操作规程",
        "clause_body": "旁通充水阀全开，平压压差小于0.05MPa并持续180秒，主泵油压16.5MPa解除锁定梁。",
        "legacy_exposure_rank": 1,
    },
    {
        "directive_id": "DIR-HYD-102-V1",
        "edition_no": 1,
        "powerhouse_zone": "UNDERGROUND_PH_A",
        "unit_id": "UNIT-1",
        "hoist_type": "HOIST-HYD-2X1600KN",
        "clause_title": "1号机双向液压启闭机油压低闭锁与紧急落门处置",
        "clause_body": "压油装置母管油压低于14.0MPa触发一级低油压闭锁，核对蓄能器氮气压力11.5MPa。",
        "legacy_exposure_rank": 3,
    },
    {
        "directive_id": "DIR-TAIL-301-V1",
        "edition_no": 1,
        "powerhouse_zone": "LOWER_TAILRACE",
        "unit_id": "UNIT-3",
        "hoist_type": "HOIST-WINCH-2X800KN",
        "clause_title": "3号机下水库尾水检修闸门卷扬启闭机启吊核对",
        "clause_body": "尾水调压室水位低于218.5m，解除钢丝绳松弛保护闭锁后匀速起吊并插入锁定销。",
        "legacy_exposure_rank": 2,
    },
]


class TestSluiceClauseFuser(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SluiceClauseFuserService()

    def test_hybrid_retrieval_ranks_relevant_hydraulic_clause_first(self) -> None:
        res = self.svc.retrieve("1号机双向液压启闭机油压低于14.0MPa闭锁蓄能器怎么处置", CLAUSES)
        self.assertGreater(len(res.candidates), 0)
        self.assertEqual(res.candidates[0].directive_id, "DIR-HYD-102-V1")

    def test_rrf_scale_invariance_across_extreme_channel_scaling(self) -> None:
        query = "1号机上水库进水口事故闸门充水平压与锁定梁油压"
        baseline = self.svc.retrieve(query, CLAUSES)
        sparse_boosted = self.svc.retrieve(
            query,
            CLAUSES,
            config_override=RetrievalChannelConfig(sparse_scale=10000.0, dense_scale=0.0001),
        )
        dense_boosted = self.svc.retrieve(
            query,
            CLAUSES,
            config_override=RetrievalChannelConfig(sparse_scale=0.0001, dense_scale=10000.0),
        )
        self.assertEqual(baseline.fused_ordering, sparse_boosted.fused_ordering)
        self.assertEqual(baseline.fused_ordering, dense_boosted.fused_ordering)
        self.assertEqual(
            [c.rrf_score for c in baseline.candidates],
            [c.rrf_score for c in sparse_boosted.candidates],
        )

    def test_dense_vector_normalization_and_zero_guard(self) -> None:
        vec = self.svc.encode_dense_vector("充水平压油压闭锁")
        norm = sum(x * x for x in vec) ** 0.5
        self.assertAlmostEqual(norm, 1.0, places=6)
        zero_vec = self.svc.encode_dense_vector("!!!")
        self.assertEqual(self.svc.cosine_similarity(vec, zero_vec), 0.0)

    def test_ips_propensity_weight_increases_for_deeper_ranks(self) -> None:
        res = self.svc.retrieve("1号机液压启闭机", CLAUSES)
        by_id = {c.directive_id: c for c in res.candidates}
        self.assertGreater(by_id["DIR-HYD-102-V1"].ips_weight, by_id["DIR-INT-101-V2"].ips_weight)

    def test_empty_corpus_or_empty_query_returns_empty_safely(self) -> None:
        res1 = self.svc.retrieve("1号机油压", [])
        res2 = self.svc.retrieve("   ", CLAUSES)
        self.assertEqual(res1.candidates, ())
        self.assertEqual(res2.candidates, ())

    def test_invalid_channel_config_rejected(self) -> None:
        with self.assertRaises(ValueError):
            RetrievalChannelConfig(sparse_scale=0.0).validate()
        with self.assertRaises(ValueError):
            RetrievalChannelConfig(top_k=0).validate()


if __name__ == "__main__":
    unittest.main()
