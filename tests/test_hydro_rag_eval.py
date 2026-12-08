import unittest

from hydro_gate_rag.hydro_rag_eval import BucketStatus, EvalQueryCase, HydroRagEvalService


class TestHydroRagEval(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = HydroRagEvalService()

    def test_normal_ranking_metrics_exact_calculation(self) -> None:
        cases = [
            EvalQueryCase(
                query_id="Q1",
                relevant_ids=("D2",),
                predicted_ids=("D1", "D2", "D3"),
                cited_ids=("D2",),
                supported_sentences=2,
                total_sentences=2,
            ),
            EvalQueryCase(
                query_id="Q2",
                relevant_ids=("D1", "D3"),
                predicted_ids=("D1", "D2", "D3"),
                cited_ids=("D1", "D3"),
                supported_sentences=2,
                total_sentences=2,
            ),
        ]
        report = self.svc.evaluate_suite(cases, k=3)
        self.assertEqual(report.bucket_status, BucketStatus.NORMAL)
        self.assertAlmostEqual(report.recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(report.mrr, (0.5 + 1.0) / 2.0, places=6)
        self.assertAlmostEqual(report.citation_faithfulness, 1.0, places=6)

    def test_empty_relevant_empty_pred_and_all_negative_buckets(self) -> None:
        # 1. Empty relevant set with proper abstention
        empty_rel_case = EvalQueryCase(
            query_id="Q_EMPTY_REL",
            relevant_ids=(),
            predicted_ids=(),
            abstained=True,
        )
        r_rel = self.svc.score_query(empty_rel_case, k=3)
        self.assertEqual(r_rel.status_code, BucketStatus.EMPTY_RELEVANT_SET)
        self.assertTrue(r_rel.abstention_correct)
        self.assertEqual(r_rel.recall_at_k, 0.0)

        # 2. Empty predictions when relevant exists
        empty_pred_case = EvalQueryCase(
            query_id="Q_EMPTY_PRED",
            relevant_ids=("D1",),
            predicted_ids=(),
            abstained=True,
        )
        r_pred = self.svc.score_query(empty_pred_case, k=3)
        self.assertEqual(r_pred.status_code, BucketStatus.EMPTY_PREDICTIONS)
        self.assertEqual(r_pred.ndcg_at_k, 0.0)
        self.assertFalse(r_pred.abstention_correct)

        # 3. All-negative bucket across entire suite
        all_neg = self.svc.evaluate_suite([empty_rel_case], k=3)
        self.assertEqual(all_neg.bucket_status, BucketStatus.ALL_NEGATIVE_BUCKET)
        self.assertEqual(all_neg.positive_queries, 0)
        self.assertEqual(all_neg.abstention_accuracy, 1.0)

    def test_empty_case_list_returns_all_negative_bucket_safely(self) -> None:
        report = self.svc.evaluate_suite([], k=3)
        self.assertEqual(report.bucket_status, BucketStatus.ALL_NEGATIVE_BUCKET)
        self.assertEqual(report.total_queries, 0)
        self.assertEqual(report.recall_at_k, 0.0)

    def test_obsolete_or_acl_leak_zeroes_citation_faithfulness(self) -> None:
        leaked = EvalQueryCase(
            query_id="Q_LEAK",
            relevant_ids=("D1",),
            predicted_ids=("D1",),
            cited_ids=("D1", "D_OLD"),
            supported_sentences=2,
            total_sentences=2,
            obsolete_cited=True,
            acl_leaked=True,
        )
        report = self.svc.evaluate_suite([leaked], k=3)
        self.assertEqual(report.citation_faithfulness, 0.0)
        self.assertEqual(report.obsolete_leak_rate, 1.0)
        self.assertEqual(report.acl_leak_rate, 1.0)

    def test_duplicate_predictions_deduplicated_before_scoring(self) -> None:
        case = EvalQueryCase(
            query_id="Q_DUP",
            relevant_ids=("D1", "D2"),
            predicted_ids=("D1", "D1", "D2"),
            cited_ids=("D1", "D2"),
            supported_sentences=2,
            total_sentences=2,
        )
        res = self.svc.score_query(case, k=3)
        self.assertAlmostEqual(res.recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(res.ndcg_at_k, 1.0, places=6)

    def test_invalid_k_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.evaluate_suite([], k=0)


if __name__ == "__main__":
    unittest.main()
