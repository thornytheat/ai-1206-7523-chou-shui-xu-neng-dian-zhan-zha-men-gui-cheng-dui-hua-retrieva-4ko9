"""Offline RAG evaluation engine for Recall@k, NDCG@k, MRR, citation faithfulness, and safe zero-denominator handling."""

from __future__ import annotations

import math
from typing import Iterable

from .contracts import BucketStatus, EvalQueryCase, EvalSuiteReport, PerQueryEvalResult


class HydroRagEvalService:
    """Computes retrieval and citation-grounding metrics with explicit edge-bucket guards."""

    @staticmethod
    def _dedup_preserve_order(items: Iterable[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    def score_query(self, case: EvalQueryCase, k: int) -> PerQueryEvalResult:
        if k < 1:
            raise ValueError("k must be >= 1")
        rel_set = set(case.relevant_ids)
        preds = self._dedup_preserve_order(case.predicted_ids)[:k]

        if not rel_set:
            # Empty relevant set: avoid 0/0 in Recall/NDCG; evaluate abstention correctness
            abst_ok = case.abstained and len(preds) == 0 and not case.obsolete_cited and not case.acl_leaked
            faith = 1.0 if abst_ok else 0.0
            return PerQueryEvalResult(
                query_id=case.query_id,
                status_code=BucketStatus.EMPTY_RELEVANT_SET,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr=0.0,
                citation_faithfulness=faith,
                abstention_correct=abst_ok,
            )

        if not preds:
            # Has relevant clauses but retrieval returned nothing
            faith = 1.0 if (case.total_sentences == 0 and case.abstained) else 0.0
            return PerQueryEvalResult(
                query_id=case.query_id,
                status_code=BucketStatus.EMPTY_PREDICTIONS,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr=0.0,
                citation_faithfulness=faith,
                abstention_correct=False,
            )

        hits = sum(1 for p in preds if p in rel_set)
        recall = hits / len(rel_set)

        dcg = 0.0
        first_rr = 0.0
        for rank, pid in enumerate(preds, start=1):
            if pid in rel_set:
                dcg += 1.0 / math.log2(rank + 1)
                if first_rr == 0.0:
                    first_rr = 1.0 / rank

        ideal_hits = min(len(rel_set), k)
        idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
        ndcg = (dcg / idcg) if idcg > 0.0 else 0.0

        if case.total_sentences > 0:
            faith = max(0.0, min(1.0, case.supported_sentences / case.total_sentences))
            if case.obsolete_cited or case.acl_leaked:
                faith = 0.0
        elif case.cited_ids:
            valid_cited = sum(1 for cid in case.cited_ids if cid in rel_set)
            faith = valid_cited / len(case.cited_ids)
        else:
            faith = 0.0

        abst_ok = (not case.abstained) and hits > 0 and not case.obsolete_cited and not case.acl_leaked
        return PerQueryEvalResult(
            query_id=case.query_id,
            status_code=BucketStatus.NORMAL,
            recall_at_k=recall,
            ndcg_at_k=ndcg,
            mrr=first_rr,
            citation_faithfulness=faith,
            abstention_correct=abst_ok,
        )

    def evaluate_suite(self, cases: Iterable[EvalQueryCase], k: int = 3) -> EvalSuiteReport:
        if k < 1:
            raise ValueError("k must be >= 1")
        case_list = list(cases)
        if not case_list:
            return EvalSuiteReport(
                k=k,
                total_queries=0,
                positive_queries=0,
                empty_relevant_count=0,
                empty_predictions_count=0,
                bucket_status=BucketStatus.ALL_NEGATIVE_BUCKET,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr=0.0,
                citation_faithfulness=0.0,
                abstention_accuracy=0.0,
                obsolete_leak_rate=0.0,
                acl_leak_rate=0.0,
                per_query_results=(),
            )

        per_query = [self.score_query(c, k=k) for c in case_list]
        empty_rel = sum(1 for r in per_query if r.status_code == BucketStatus.EMPTY_RELEVANT_SET)
        empty_pred = sum(1 for r in per_query if r.status_code == BucketStatus.EMPTY_PREDICTIONS)
        pos_results = [r for r in per_query if r.status_code != BucketStatus.EMPTY_RELEVANT_SET]

        total_n = len(case_list)
        abst_acc = sum(1 for r in per_query if r.abstention_correct) / total_n
        obsolete_rate = sum(1 for c in case_list if c.obsolete_cited) / total_n
        acl_rate = sum(1 for c in case_list if c.acl_leaked) / total_n
        faith_all = sum(r.citation_faithfulness for r in per_query) / total_n

        if not pos_results:
            return EvalSuiteReport(
                k=k,
                total_queries=total_n,
                positive_queries=0,
                empty_relevant_count=empty_rel,
                empty_predictions_count=empty_pred,
                bucket_status=BucketStatus.ALL_NEGATIVE_BUCKET,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mrr=0.0,
                citation_faithfulness=faith_all,
                abstention_accuracy=abst_acc,
                obsolete_leak_rate=obsolete_rate,
                acl_leak_rate=acl_rate,
                per_query_results=tuple(per_query),
            )

        pos_n = len(pos_results)
        mean_recall = sum(r.recall_at_k for r in pos_results) / pos_n
        mean_ndcg = sum(r.ndcg_at_k for r in pos_results) / pos_n
        mean_mrr = sum(r.mrr for r in pos_results) / pos_n

        if empty_pred == pos_n:
            overall_status = BucketStatus.EMPTY_PREDICTIONS
        elif empty_rel > 0:
            overall_status = f"{BucketStatus.NORMAL}_WITH_{BucketStatus.EMPTY_RELEVANT_SET}"
        else:
            overall_status = BucketStatus.NORMAL

        return EvalSuiteReport(
            k=k,
            total_queries=total_n,
            positive_queries=pos_n,
            empty_relevant_count=empty_rel,
            empty_predictions_count=empty_pred,
            bucket_status=overall_status,
            recall_at_k=mean_recall,
            ndcg_at_k=mean_ndcg,
            mrr=mean_mrr,
            citation_faithfulness=faith_all,
            abstention_accuracy=abst_acc,
            obsolete_leak_rate=obsolete_rate,
            acl_leak_rate=acl_rate,
            per_query_results=tuple(per_query),
        )
