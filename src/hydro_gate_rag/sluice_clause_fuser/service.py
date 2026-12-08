"""Hybrid BM25 sparse + subword-hash dense embedding retriever fused via scale-invariant RRF."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any, Iterable

from .contracts import FusedClauseCandidate, HybridRetrievalResult, RetrievalChannelConfig


ALNUM_RE = re.compile(r"[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*")
CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]+")

DOMAIN_CONCEPT_CLUSTERS: dict[str, tuple[str, ...]] = {
    "CONCEPT_PRESSURE_EQ": ("充水", "平压", "压差", "旁通", "充水阀", "压力均衡"),
    "CONCEPT_HYDRAULIC_OIL": ("油压", "压油", "蓄能器", "液压", "母管", "油泵", "氮气", "闭锁"),
    "CONCEPT_LOCKING_BEAM": ("锁定梁", "锁定销", "行程开关", "安全锁定", "机械锁定"),
    "CONCEPT_INTAKE_GATE": ("进水口", "事故闸门", "事故门", "提门", "落门", "启闭"),
    "CONCEPT_TAILRACE_GATE": ("尾水", "检修闸门", "尾水管", "调压室", "卷扬", "钢丝绳"),
    "CONCEPT_BLACKSTART": ("黑启动", "旁路", "孤网", "总工", "联锁"),
}


def extract_hybrid_terms(text: str) -> list[str]:
    """Extract alphanumeric codes plus CJK unigrams and bigrams for mixed Chinese technical clauses."""
    lowered = text.lower()
    terms: list[str] = []
    for m in ALNUM_RE.finditer(lowered):
        terms.append(m.group(0))
    for m in CJK_SEQ_RE.finditer(lowered):
        seq = m.group(0)
        for ch in seq:
            terms.append(ch)
        for idx in range(len(seq) - 1):
            terms.append(seq[idx : idx + 2])
    return terms


def compute_ips_propensity_weight(exposure_rank: int) -> float:
    """Inverse propensity weighting clamped to [1.0, 2.5] to counter top-slot exposure bias."""
    pos = max(1, exposure_rank)
    propensity = 1.0 / (1.0 + 0.35 * math.log2(pos))
    inv = 1.0 / max(propensity, 0.4)
    return min(2.5, max(1.0, inv))


class SluiceClauseFuserService:
    """Executes sparse BM25 + dense cosine retrieval and fuses ranks with RRF."""

    def __init__(self, config: RetrievalChannelConfig | None = None) -> None:
        self.config = config or RetrievalChannelConfig()
        self.config.validate()

    def encode_dense_vector(self, text: str, dim: int | None = None) -> list[float]:
        """Project text terms and hydropower semantic concepts into an L2-normalized dense vector."""
        d = dim or self.config.embedding_dim
        vec = [0.0] * d
        terms = extract_hybrid_terms(text)
        for tok in terms:
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % d
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            weight = 1.5 if len(tok) >= 2 else 0.7
            vec[bucket] += sign * weight

        lowered = text.lower()
        for concept, keywords in DOMAIN_CONCEPT_CLUSTERS.items():
            hits = sum(1 for kw in keywords if kw in lowered)
            if hits > 0:
                cdigest = hashlib.sha256(concept.encode("utf-8")).digest()
                bucket = int.from_bytes(cdigest[:4], "big") % d
                sign = 1.0 if (cdigest[4] & 1) == 0 else -1.0
                vec[bucket] += sign * (1.8 * math.sqrt(float(hits)))

        norm_sq = sum(v * v for v in vec)
        if norm_sq <= 1e-12:
            return vec
        inv_norm = 1.0 / math.sqrt(norm_sq)
        return [v * inv_norm for v in vec]

    @staticmethod
    def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
        if len(vec_a) != len(vec_b) or not vec_a:
            return 0.0
        dot = sum(a * b for a, b in zip(vec_a, vec_b))
        na = math.sqrt(sum(a * a for a in vec_a))
        nb = math.sqrt(sum(b * b for b in vec_b))
        if na <= 1e-12 or nb <= 1e-12:
            return 0.0
        return dot / (na * nb)

    def retrieve(
        self,
        query_text: str,
        corpus_records: Iterable[dict[str, Any]],
        *,
        config_override: RetrievalChannelConfig | None = None,
    ) -> HybridRetrievalResult:
        cfg = config_override or self.config
        cfg.validate()

        docs = [dict(r) for r in corpus_records]
        query_terms = extract_hybrid_terms(query_text)
        unique_q_terms = tuple(dict.fromkeys(query_terms))
        if not docs or not query_terms:
            return HybridRetrievalResult(
                query_text=query_text,
                corpus_size=len(docs),
                query_terms=unique_q_terms,
                candidates=(),
                sparse_ordering=(),
                dense_ordering=(),
                fused_ordering=(),
            )

        doc_tokens: list[list[str]] = []
        doc_tfs: list[Counter[str]] = []
        df_counts: Counter[str] = Counter()
        for doc in docs:
            full_text = f"{doc.get('clause_title', '')} {doc.get('clause_body', '')} {doc.get('unit_id', '')} {doc.get('powerhouse_zone', '')} {doc.get('hoist_type', '')}"
            tokens = extract_hybrid_terms(full_text)
            doc_tokens.append(tokens)
            tf = Counter(tokens)
            doc_tfs.append(tf)
            for term in tf:
                df_counts[term] += 1

        n_docs = len(docs)
        avg_dl = sum(len(t) for t in doc_tokens) / max(1, n_docs)
        q_vec = self.encode_dense_vector(query_text, dim=cfg.embedding_dim)

        sparse_scores: dict[str, float] = {}
        dense_scores: dict[str, float] = {}
        matched_map: dict[str, tuple[str, ...]] = {}
        ips_map: dict[str, float] = {}

        for idx, doc in enumerate(docs):
            did = str(doc["directive_id"])
            tf = doc_tfs[idx]
            dl = max(1, len(doc_tokens[idx]))
            bm25 = 0.0
            hits: list[str] = []
            for qt in unique_q_terms:
                f = tf.get(qt, 0)
                if f <= 0:
                    continue
                hits.append(qt)
                df = df_counts.get(qt, 0)
                idf = math.log(((n_docs - df + 0.5) / (df + 0.5)) + 1.0)
                denom = f + cfg.bm25_k1 * (1.0 - cfg.bm25_b + cfg.bm25_b * (dl / max(1e-9, avg_dl)))
                bm25 += idf * ((f * (cfg.bm25_k1 + 1.0)) / max(1e-9, denom))

            hist_pos = int(doc.get("legacy_exposure_rank", idx + 1))
            ips_w = compute_ips_propensity_weight(hist_pos) if cfg.ips_debias_enabled else 1.0
            ips_map[did] = ips_w

            sparse_scores[did] = bm25 * cfg.sparse_scale
            doc_text = f"{doc.get('clause_title', '')} {doc.get('clause_body', '')}"
            d_vec = self.encode_dense_vector(doc_text, dim=cfg.embedding_dim)
            dense_scores[did] = self.cosine_similarity(q_vec, d_vec) * cfg.dense_scale
            matched_map[did] = tuple(hits)

        # Rank strictly by channel scores (invariant to positive constant channel scaling)
        sparse_ranked = sorted(
            docs,
            key=lambda d: (-sparse_scores[str(d["directive_id"])], str(d["directive_id"])),
        )
        dense_ranked = sorted(
            docs,
            key=lambda d: (-dense_scores[str(d["directive_id"])], str(d["directive_id"])),
        )

        sparse_rank_map = {str(d["directive_id"]): rank for rank, d in enumerate(sparse_ranked, start=1)}
        dense_rank_map = {str(d["directive_id"]): rank for rank, d in enumerate(dense_ranked, start=1)}

        fused_items: list[FusedClauseCandidate] = []
        for doc in docs:
            did = str(doc["directive_id"])
            sr = sparse_rank_map[did]
            dr = dense_rank_map[did]
            rrf = (cfg.sparse_weight / (cfg.rrf_k + sr)) + (cfg.dense_weight / (cfg.rrf_k + dr))
            fused_items.append(
                FusedClauseCandidate(
                    directive_id=did,
                    edition_no=int(doc.get("edition_no", 1)),
                    powerhouse_zone=str(doc.get("powerhouse_zone", "")),
                    unit_id=str(doc.get("unit_id", "")),
                    clause_title=str(doc.get("clause_title", "")),
                    clause_body=str(doc.get("clause_body", "")),
                    sparse_raw_score=sparse_scores[did],
                    dense_raw_score=dense_scores[did],
                    sparse_rank=sr,
                    dense_rank=dr,
                    rrf_score=rrf,
                    ips_weight=ips_map[did],
                    matched_terms=matched_map[did],
                )
            )

        fused_items.sort(key=lambda c: (-c.rrf_score, c.sparse_rank + c.dense_rank, c.directive_id))
        top_candidates = tuple(fused_items[: cfg.top_k])

        return HybridRetrievalResult(
            query_text=query_text,
            corpus_size=len(docs),
            query_terms=unique_q_terms,
            candidates=top_candidates,
            sparse_ordering=tuple(str(d["directive_id"]) for d in sparse_ranked),
            dense_ordering=tuple(str(d["directive_id"]) for d in dense_ranked),
            fused_ordering=tuple(c.directive_id for c in top_candidates),
        )
