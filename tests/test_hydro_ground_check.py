import decimal
import math
import unittest

from hydro_gate_rag.hydro_ground_check import (
    GroundingPolicy,
    HydroGroundCheckService,
    shifted_logsumexp,
    temperature_softmax,
)


def decimal_logsumexp_oracle(logits: list[float], temperature: float) -> float:
    with decimal.localcontext() as ctx:
        ctx.prec = 50
        t = decimal.Decimal(str(temperature))
        scaled = [decimal.Decimal(str(x)) / t for x in logits]
        m = max(scaled)
        total = sum((v - m).exp() for v in scaled)
        return float(t * (m + total.ln()))


class TestHydroGroundCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = HydroGroundCheckService(GroundingPolicy())
        self.sample_candidates = [
            {
                "directive_id": "DIR-HYD-102-V1",
                "edition_no": 1,
                "powerhouse_zone": "UNDERGROUND_PH_A",
                "unit_id": "UNIT-1",
                "clause_title": "1号机双向液压启闭机油压低闭锁与紧急落门处置",
                "clause_body": "当压油装置主母管油压低于14.0MPa触发一级低油压闭锁时，值长须核对蓄能器氮气压力11.5MPa。",
                "sparse_raw_score": 11.5,
                "dense_raw_score": 0.88,
                "matched_terms": ["1", "号机", "液压", "启闭", "油压", "闭锁", "14.0mpa"],
            }
        ]

    def test_shifted_logsumexp_matches_50digit_decimal_oracle_at_extreme_500(self) -> None:
        for logits in ([500.0, 498.5, -500.0], [-500.0, -499.0, -501.0], [0.0, 500.0]):
            approx = shifted_logsumexp(logits, temperature=1.25)
            oracle = decimal_logsumexp_oracle(logits, temperature=1.25)
            self.assertFalse(math.isnan(approx))
            self.assertFalse(math.isinf(approx))
            self.assertLess(abs(approx - oracle), 1e-6)

        probs = temperature_softmax([500.0, 499.0, -500.0], temperature=1.0)
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])

    def test_helmholtz_ood_abstention_and_refusal(self) -> None:
        # Flat weak logits trigger Helmholtz free-energy OOD refusal
        res_energy = self.svc.verify_and_assemble(
            query_text="1号机油压闭锁",
            query_terms=["1", "油压"],
            candidates=self.sample_candidates,
            explicit_logits=[-3.2, -3.5, -3.6],
        )
        self.assertEqual(res_energy.decision_status, "REFUSE_UNGROUNDED")
        self.assertTrue(res_energy.ood_triggered)
        self.assertEqual(res_energy.refusal_reason, "OOD_FREE_ENERGY_EXCEEDED")

        # Unrelated domain query with insufficient overlap triggers refusal
        low_overlap = [dict(self.sample_candidates[0], matched_terms=["1"])]
        res_overlap = self.svc.verify_and_assemble(
            query_text="航天火箭推进剂燃料阀",
            query_terms=["航天", "火箭", "推进"],
            candidates=low_overlap,
        )
        self.assertEqual(res_overlap.decision_status, "REFUSE_UNGROUNDED")
        self.assertEqual(res_overlap.refusal_reason, "OOD_INSUFFICIENT_LEXICAL_OVERLAP")

    def test_grounded_checklist_accepted_with_exact_citation(self) -> None:
        res = self.svc.verify_and_assemble(
            query_text="1号机液压启闭机油压低于14.0MPa闭锁怎么处理",
            query_terms=["1", "号机", "液压", "启闭", "油压", "闭锁", "14.0mpa"],
            candidates=self.sample_candidates,
        )
        self.assertEqual(res.decision_status, "GROUNDED")
        self.assertFalse(res.ood_triggered)
        self.assertEqual(res.cited_directive_ids, ("DIR-HYD-102-V1",))
        self.assertEqual(len(res.checklist_steps), 1)

    def test_refuses_when_draft_cites_obsolete_or_denied_directive(self) -> None:
        res = self.svc.verify_and_assemble(
            query_text="1号机油压闭锁",
            query_terms=["1", "号机", "液压", "启闭", "油压", "闭锁"],
            candidates=self.sample_candidates,
            blocked_or_denied_ids={"DIR-INT-101-V1"},
            draft_sentences=[
                ("充水阀开启30%即可提门", "DIR-INT-101-V1"),
            ],
        )
        self.assertEqual(res.decision_status, "REFUSE_UNGROUNDED")
        self.assertEqual(res.refusal_reason, "OBSOLETE_OR_DENIED_DIRECTIVE_CITED")

    def test_refuses_numeric_parameter_hallucination(self) -> None:
        res = self.svc.verify_and_assemble(
            query_text="1号机油压闭锁",
            query_terms=["1", "号机", "液压", "启闭", "油压", "闭锁"],
            candidates=self.sample_candidates,
            draft_sentences=[
                ("压油装置主母管油压低于99.9MPa时触发低油压闭锁", "DIR-HYD-102-V1"),
            ],
        )
        self.assertEqual(res.decision_status, "REFUSE_UNGROUNDED")
        self.assertEqual(res.refusal_reason, "NUMERIC_PARAMETER_MISMATCH")

    def test_empty_candidate_pool_returns_refusal(self) -> None:
        res = self.svc.verify_and_assemble(
            query_text="1号机油压闭锁",
            query_terms=["油压"],
            candidates=[],
        )
        self.assertEqual(res.decision_status, "REFUSE_UNGROUNDED")
        self.assertEqual(res.refusal_reason, "NO_AUTHORIZED_ACTIVE_CLAUSE")


if __name__ == "__main__":
    unittest.main()
