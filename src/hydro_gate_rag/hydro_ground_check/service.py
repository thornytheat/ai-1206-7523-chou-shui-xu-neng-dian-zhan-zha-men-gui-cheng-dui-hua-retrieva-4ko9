"""Sentence-level grounding verifier and numerically stable Helmholtz free-energy OOD gate."""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Sequence

from .contracts import (
    GroundedChecklistResult,
    GroundingPolicy,
    SentenceVerification,
    VerifiedStep,
)


SENTENCE_SPLIT_RE = re.compile(r"[。；;\n]+")
NUM_UNIT_RE = re.compile(r"\d+(?:\.\d+)?(?:mpa|kn|mm|s|秒|m/min|m/s|m|v|兆欧)?", re.IGNORECASE)
TERM_RE = re.compile(r"[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*|[\u4e00-\u9fff]{2,}")


def shifted_logsumexp(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute T * log(sum(exp(x / T))) stably across extreme logits (±500) without overflow/underflow."""
    if not logits:
        raise ValueError("logits must not be empty")
    if temperature <= 0.0:
        raise ValueError("temperature must be > 0")
    scaled = [float(x) / temperature for x in logits]
    max_val = max(scaled)
    if math.isinf(max_val):
        return max_val * temperature
    acc = sum(math.exp(v - max_val) for v in scaled)
    return temperature * (max_val + math.log(acc))


def temperature_softmax(logits: Sequence[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable temperature-scaled Softmax probabilities."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be > 0")
    scaled = [float(x) / temperature for x in logits]
    max_val = max(scaled)
    exps = [math.exp(v - max_val) for v in scaled]
    total = sum(exps)
    if total <= 0.0:
        return [1.0 / len(logits)] * len(logits)
    return [e / total for e in exps]


def _extract_terms_and_numbers(text: str) -> tuple[set[str], set[str]]:
    lowered = text.lower()
    terms: set[str] = set()
    for match in TERM_RE.finditer(lowered):
        tok = match.group(0)
        terms.add(tok)
        if len(tok) > 2 and any("\u4e00" <= ch <= "\u9fff" for ch in tok):
            for i in range(len(tok) - 1):
                terms.add(tok[i : i + 2])
    nums = {m.group(0).lower() for m in NUM_UNIT_RE.finditer(lowered)}
    return terms, nums


class HydroGroundCheckService:
    """Verifies candidate RAG evidence with Helmholtz OOD energy and sentence-level citation checks."""

    def __init__(self, policy: GroundingPolicy | None = None) -> None:
        self.policy = policy or GroundingPolicy()
        self.policy.validate()

    def build_candidate_logits(
        self,
        candidates: Sequence[dict[str, Any]],
        query_terms: Sequence[str],
    ) -> list[float]:
        """Convert hybrid retrieval signals into calibrated energy logits."""
        logits: list[float] = []
        q_set = set(query_terms)
        for cand in candidates:
            sparse_raw = float(cand.get("sparse_raw_score", 0.0))
            dense_raw = float(cand.get("dense_raw_score", 0.0))
            matched = set(cand.get("matched_terms", ()))
            overlap_ratio = len(matched & q_set) / max(1, len(q_set))
            # Bounded logit combining normalized BM25 saturation, dense cosine, and lexical overlap
            bm25_sat = math.tanh(sparse_raw / 6.0) * 3.0
            dense_term = max(-1.0, min(1.0, dense_raw)) * 2.5
            overlap_term = overlap_ratio * 2.0
            logits.append(bm25_sat + dense_term + overlap_term)
        return logits

    def synthesize_grounded_sentences(self, candidates: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
        """Assemble switching checklist steps paired with their source directive_id."""
        steps: list[tuple[str, str]] = []
        for cand in candidates[:3]:
            did = str(cand["directive_id"])
            title = str(cand.get("clause_title", "")).strip()
            body = str(cand.get("clause_body", "")).strip()
            clauses = [s.strip() for s in SENTENCE_SPLIT_RE.split(body) if s.strip()]
            lead = clauses[0] if clauses else title
            steps.append((f"[{did}] {title}：{lead}", did))
        return steps

    def verify_sentence_against_clause(
        self,
        *,
        sentence_text: str,
        source_record: dict[str, Any],
        sentence_index: int = 1,
    ) -> SentenceVerification:
        """Verify one draft checklist item sentence against a single authoritative clause record.

        Used by the drill checklist arbiter to adjudicate each 核对事项 independently:
        token coverage and numeric-parameter subset checks mirror the sentence-level gate in
        ``verify_and_assemble`` so a deliverable item must be grounded in its cited edition.
        """
        did = str(source_record.get("directive_id", "")).strip()
        src_full = f"{source_record.get('clause_title', '')} {source_record.get('clause_body', '')} {did}"
        src_terms, src_nums = _extract_terms_and_numbers(src_full)
        sent_terms, sent_nums = _extract_terms_and_numbers(sentence_text or "")

        coverage = len(sent_terms & src_terms) / max(1, len(sent_terms))
        numeric_ok = (not self.policy.require_numeric_consistency) or sent_nums.issubset(src_nums)
        supported = coverage >= self.policy.min_sentence_token_coverage and numeric_ok

        fail_reason = ""
        if not numeric_ok:
            fail_reason = "NUMERIC_PARAMETER_MISMATCH"
        elif coverage < self.policy.min_sentence_token_coverage:
            fail_reason = "INSUFFICIENT_SENTENCE_GROUNDING"

        return SentenceVerification(
            sentence_index=sentence_index,
            sentence_text=sentence_text,
            cited_directive_id=did or None,
            token_coverage=coverage,
            numeric_consistent=numeric_ok,
            obsolete_or_denied_cited=False,
            supported=supported,
            failure_reason=fail_reason,
        )

    def verify_and_assemble(
        self,
        *,
        query_text: str,
        query_terms: Sequence[str],
        candidates: Sequence[dict[str, Any]],
        blocked_or_denied_ids: Iterable[str] = (),
        draft_sentences: Sequence[tuple[str, str | None]] | None = None,
        explicit_logits: Sequence[float] | None = None,
    ) -> GroundedChecklistResult:
        """Verify Helmholtz OOD gate and sentence-level citation grounding; refuse if ungrounded."""
        blocked_set = set(blocked_or_denied_ids)
        cand_list = [dict(c) for c in candidates]

        if not cand_list:
            return GroundedChecklistResult(
                decision_status="REFUSE_UNGROUNDED",
                refusal_reason="NO_AUTHORIZED_ACTIVE_CLAUSE",
                helmholtz_free_energy=999.0,
                logsumexp_value=-999.0,
                calibrated_top_prob=0.0,
                ood_triggered=True,
                checklist_steps=(),
                cited_directive_ids=(),
                sentence_verifications=(),
            )

        logits = list(explicit_logits) if explicit_logits is not None else self.build_candidate_logits(cand_list, query_terms)
        lse_val = shifted_logsumexp(logits, temperature=self.policy.temperature)
        free_energy = -lse_val
        probs = temperature_softmax(logits, temperature=self.policy.temperature)
        top_prob = max(probs) if probs else 0.0

        max_overlap = max(
            (len(set(c.get("matched_terms", ()))) for c in cand_list),
            default=0,
        )

        # Evaluate OOD abstention: Helmholtz free energy OR zero/weak overlap OR flat low probability
        if explicit_logits is None and max_overlap < self.policy.min_query_clause_overlap:
            return GroundedChecklistResult(
                decision_status="REFUSE_UNGROUNDED",
                refusal_reason="OOD_INSUFFICIENT_LEXICAL_OVERLAP",
                helmholtz_free_energy=free_energy,
                logsumexp_value=lse_val,
                calibrated_top_prob=top_prob,
                ood_triggered=True,
                checklist_steps=(),
                cited_directive_ids=(),
                sentence_verifications=(),
            )

        if free_energy > self.policy.ood_max_free_energy or top_prob < self.policy.min_top_prob:
            return GroundedChecklistResult(
                decision_status="REFUSE_UNGROUNDED",
                refusal_reason="OOD_FREE_ENERGY_EXCEEDED",
                helmholtz_free_energy=free_energy,
                logsumexp_value=lse_val,
                calibrated_top_prob=top_prob,
                ood_triggered=True,
                checklist_steps=(),
                cited_directive_ids=(),
                sentence_verifications=(),
            )

        cand_by_id = {str(c["directive_id"]): c for c in cand_list}
        sentences_to_check: list[tuple[str, str | None]]
        if draft_sentences is not None:
            sentences_to_check = list(draft_sentences)
        else:
            sentences_to_check = [(txt, did) for txt, did in self.synthesize_grounded_sentences(cand_list)]

        if not sentences_to_check:
            return GroundedChecklistResult(
                decision_status="REFUSE_UNGROUNDED",
                refusal_reason="EMPTY_DRAFT_CHECKLIST",
                helmholtz_free_energy=free_energy,
                logsumexp_value=lse_val,
                calibrated_top_prob=top_prob,
                ood_triggered=False,
                checklist_steps=(),
                cited_directive_ids=(),
                sentence_verifications=(),
            )

        verifications: list[SentenceVerification] = []
        verified_steps: list[VerifiedStep] = []
        cited_ids: list[str] = []

        for idx, (sent_text, cited_id) in enumerate(sentences_to_check, start=1):
            if cited_id is None or cited_id in blocked_set or cited_id not in cand_by_id:
                reason = "OBSOLETE_OR_DENIED_DIRECTIVE_CITED" if (cited_id in blocked_set) else "UNBOUND_DIRECTIVE_CITATION"
                verifications.append(
                    SentenceVerification(
                        sentence_index=idx,
                        sentence_text=sent_text,
                        cited_directive_id=cited_id,
                        token_coverage=0.0,
                        numeric_consistent=False,
                        obsolete_or_denied_cited=cited_id in blocked_set,
                        supported=False,
                        failure_reason=reason,
                    )
                )
                continue

            src = cand_by_id[cited_id]
            src_full = f"{src.get('clause_title', '')} {src.get('clause_body', '')} {cited_id}"
            src_terms, src_nums = _extract_terms_and_numbers(src_full)
            sent_terms, sent_nums = _extract_terms_and_numbers(sent_text)

            coverage = len(sent_terms & src_terms) / max(1, len(sent_terms))
            numeric_ok = (not self.policy.require_numeric_consistency) or sent_nums.issubset(src_nums)
            is_supported = coverage >= self.policy.min_sentence_token_coverage and numeric_ok

            fail_reason = ""
            if not numeric_ok:
                fail_reason = "NUMERIC_PARAMETER_MISMATCH"
            elif coverage < self.policy.min_sentence_token_coverage:
                fail_reason = "INSUFFICIENT_SENTENCE_GROUNDING"

            verifications.append(
                SentenceVerification(
                    sentence_index=idx,
                    sentence_text=sent_text,
                    cited_directive_id=cited_id,
                    token_coverage=coverage,
                    numeric_consistent=numeric_ok,
                    obsolete_or_denied_cited=False,
                    supported=is_supported,
                    failure_reason=fail_reason,
                )
            )
            if is_supported:
                verified_steps.append(
                    VerifiedStep(
                        step_no=len(verified_steps) + 1,
                        directive_id=cited_id,
                        edition_no=int(src.get("edition_no", 1)),
                        powerhouse_zone=str(src.get("powerhouse_zone", "")),
                        unit_id=str(src.get("unit_id", "")),
                        instruction=sent_text,
                        support_score=coverage,
                    )
                )
                if cited_id not in cited_ids:
                    cited_ids.append(cited_id)

        any_failed = any(not v.supported for v in verifications)
        if any_failed or not verified_steps:
            first_fail = next((v.failure_reason for v in verifications if not v.supported), "UNGROUNDED_CLAIM")
            return GroundedChecklistResult(
                decision_status="REFUSE_UNGROUNDED",
                refusal_reason=first_fail,
                helmholtz_free_energy=free_energy,
                logsumexp_value=lse_val,
                calibrated_top_prob=top_prob,
                ood_triggered=False,
                checklist_steps=(),
                cited_directive_ids=(),
                sentence_verifications=tuple(verifications),
            )

        return GroundedChecklistResult(
            decision_status="GROUNDED",
            refusal_reason="",
            helmholtz_free_energy=free_energy,
            logsumexp_value=lse_val,
            calibrated_top_prob=top_prob,
            ood_triggered=False,
            checklist_steps=tuple(verified_steps),
            cited_directive_ids=tuple(cited_ids),
            sentence_verifications=tuple(verifications),
        )
