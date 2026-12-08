"""Drill checklist arbiter: send-time re-validation and per-item delivery ruling.

Timeline invariant enforced here
-------------------------------
A 演练核对单 is prepared against one edition snapshot but is only DISPATCHED later.
If a concurrent cross-clearance release becomes effective before dispatch, every item is
re-judged at ``send_at_utc`` against the current vault:

* the cited edition must still exist, pass the recipient ACL and sit inside its
  half-open effective window (with time-gated supersession);
* the item wording must be grounded in the cited clause (numeric parameters subset,
  token coverage);
* items that fail are rejected individually with a clearance-safe reason; items that
  pass are delivered even when sibling items on the same form fail — the form is
  adjudicated item by item instead of being returned wholesale.

Redaction invariant
-------------------
When the replacement edition is classified above the recipient's clearance, its id,
title and body are treated as protected strings.  The safe DTO never interpolates them
into refusal text and never embeds the successor record; the full chain is available
only through ``to_audit_dict()`` / the internal audit view.
"""

from __future__ import annotations

import uuid
from typing import Any, Sequence

from ..gate_rev_resolver.service import GateRevResolverService, parse_utc_epoch_seconds
from ..hydro_ground_check.contracts import GroundingPolicy
from ..hydro_ground_check.service import HydroGroundCheckService
from ..plant_acl_pruner.contracts import DEFAULT_CLEARANCE_RANKS, OperatorPrincipal
from ..plant_acl_pruner.service import PlantAclPrunerService
from .contracts import (
    ITEM_VERDICT_DELIVERABLE,
    ITEM_VERDICT_REJECTED,
    OVERALL_FULLY_DELIVERED,
    OVERALL_NOT_DELIVERABLE,
    OVERALL_PARTIALLY_DELIVERED,
    REASON_CITATION_ACL_DENIED,
    REASON_CITATION_MISSING,
    REASON_CITATION_NOT_EFFECTIVE,
    REASON_DELIVERABLE,
    REASON_EMPTY_INSTRUCTION,
    REASON_ITEM_NOT_GROUNDED,
    SAFE_REASON_MESSAGES,
    AdjudicatedItem,
    ChecklistAdjudicationResult,
    DrillChecklist,
    RedactionReport,
)


def scan_prose_for_protected(
    prose_fields: Sequence[tuple[str, str]],
    protected_strings: Sequence[str],
) -> tuple[dict[str, str], ...]:
    """Return ``{path, matched}`` findings for any protected string appearing in prose."""
    findings: list[dict[str, str]] = []
    for path, text in prose_fields:
        if not text:
            continue
        for secret in protected_strings:
            if secret and secret in text:
                findings.append({"path": path, "matched": secret})
    return tuple(findings)


class DrillChecklistArbiterService:
    """Adjudicates a drill checklist at dispatch time and assembles the safe delivery package."""

    def __init__(
        self,
        *,
        acl_pruner: PlantAclPrunerService | None = None,
        rev_resolver: GateRevResolverService | None = None,
        ground_checker: HydroGroundCheckService | None = None,
        clearance_ranks: dict[str, int] | None = None,
    ) -> None:
        self.clearance_ranks = dict(clearance_ranks or DEFAULT_CLEARANCE_RANKS)
        self.acl_pruner = acl_pruner or PlantAclPrunerService(clearance_ranks=self.clearance_ranks)
        self.rev_resolver = rev_resolver or GateRevResolverService()
        self.ground_checker = ground_checker or HydroGroundCheckService(GroundingPolicy())

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _index_records(directives: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Index edition records by directive_id, keeping the highest edition on collision."""
        indexed: dict[str, dict[str, Any]] = {}
        for raw in directives:
            record = dict(raw)
            did = str(record.get("directive_id", ""))
            if not did:
                continue
            existing = indexed.get(did)
            if existing is None or int(record.get("edition_no", 1)) >= int(existing.get("edition_no", 1)):
                indexed[did] = record
        return indexed

    def _protected_strings(
        self,
        record_by_id: dict[str, dict[str, Any]],
        denied_ids: frozenset[str],
    ) -> list[str]:
        """Collect id/title/body strings of every record the recipient may not access."""
        protected: list[str] = []
        for did in sorted(denied_ids):
            record = record_by_id.get(did)
            if record is None:
                protected.append(did)
                continue
            for key in ("directive_id", "clause_title", "clause_body"):
                value = str(record.get(key, "")).strip()
                if value:
                    protected.append(value)
        # Longest first so scans are deterministic and prefer full-text matches.
        protected.sort(key=len, reverse=True)
        return protected

    # ------------------------------------------------------------------ main API
    def adjudicate(
        self,
        *,
        checklist: DrillChecklist | dict[str, Any],
        principal: OperatorPrincipal,
        directives: Sequence[dict[str, Any]],
        as_of_utc: str | int | None = None,
        config_hash: str = "",
        epoch_seq: int = 0,
        trace_id: str | None = None,
        cite_ledger: Any | None = None,
        record_ledger: bool = True,
        powerhouse_zone: str = "",
        recorded_utc: str | None = None,
    ) -> ChecklistAdjudicationResult:
        chk = checklist if isinstance(checklist, DrillChecklist) else DrillChecklist.from_dict(checklist)

        send_raw = as_of_utc if as_of_utc is not None else chk.send_at_utc
        if isinstance(send_raw, str):
            send_epoch = parse_utc_epoch_seconds(send_raw)
            send_iso = send_raw
        else:
            send_epoch = int(send_raw)
            send_iso = recorded_utc or str(send_epoch)

        cfg_hash = config_hash or "drill-checklist-adjudication"
        record_list = [dict(d) for d in directives]
        record_by_id = self._index_records(record_list)

        # 1) Pre-retrieval-style ACL pruning for the RECIPIENT principal over the full vault.
        acl_result = self.acl_pruner.prune_corpus(
            principal,
            record_list,
            config_hash=cfg_hash,
        )
        authorized_ids = acl_result.authorized_ids
        deny_by_id = {d.directive_id: d for d in acl_result.denied_records}

        # 2) Full-chain revision arbitration AT THE SEND INSTANT (sees concurrent releases).
        rev_result = self.rev_resolver.resolve_revisions(
            record_list,
            as_of_utc=send_epoch,
            config_hash=cfg_hash,
        )
        active_ids = rev_result.active_ids
        blocked_by_id = {b.directive_id: b for b in rev_result.blocked_directives}

        # 3) Build the successor relation (new edition -> old ids it supersedes).
        successors_of: dict[str, list[str]] = {}
        for record in record_list:
            successor_id = str(record.get("directive_id", ""))
            for old_id in record.get("supersedes_ids", ()) or ():
                successors_of.setdefault(str(old_id), []).append(successor_id)

        protected_strings = self._protected_strings(record_by_id, acl_result.denied_ids)

        adjudicated: list[AdjudicatedItem] = []
        successor_chain: list[dict[str, Any]] = []
        suppressed_successors = 0
        prose_fields: list[tuple[str, str]] = []

        for item in chk.items:
            cited = item.cited_directive_id
            base_kwargs: dict[str, Any] = {
                "item_no": item.item_no,
                "item_id": item.item_id,
                "title": item.title,
                "cited_directive_id": cited,
                "cited_edition_no": int(record_by_id[cited]["edition_no"]) if cited and cited in record_by_id else None,
            }

            def reject(
                code: str,
                *,
                upstream: str = "",
                detail: str = "",
                successor_id: str | None = None,
                successor_edition: int | None = None,
            ) -> AdjudicatedItem:
                message = SAFE_REASON_MESSAGES[code]
                return AdjudicatedItem(
                    **base_kwargs,
                    verdict=ITEM_VERDICT_REJECTED,
                    reason_code=code,
                    safe_reason_message=message,
                    upstream_reason_code=upstream,
                    successor_directive_id=successor_id,
                    successor_edition_no=successor_edition,
                    internal_detail=detail,
                )

            if not item.instruction.strip():
                adjudicated.append(reject(REASON_EMPTY_INSTRUCTION))
                continue

            if not cited or cited not in record_by_id:
                adjudicated.append(
                    reject(
                        REASON_CITATION_MISSING,
                        detail=f"Cited directive {cited!r} absent from vault snapshot config_hash={cfg_hash}",
                    )
                )
                continue

            # Determine effective successors for this citation and disclosure eligibility.
            effective_successors = [
                sid for sid in successors_of.get(cited, ()) if sid in active_ids and sid in record_by_id
            ]
            disclosed_successor: str | None = None
            disclosed_successor_edition: int | None = None
            for sid in effective_successors:
                succ_record = record_by_id[sid]
                authorized_for_successor = sid in authorized_ids
                successor_chain.append(
                    {
                        "cited_directive_id": cited,
                        "successor_directive_id": sid,
                        "successor_edition_no": int(succ_record.get("edition_no", 1)),
                        "successor_min_clearance": str(succ_record.get("min_clearance", "")),
                        "effective_at_send": True,
                        "disclosed_to_recipient": authorized_for_successor,
                    }
                )
                if authorized_for_successor and disclosed_successor is None:
                    disclosed_successor = sid
                    disclosed_successor_edition = int(succ_record.get("edition_no", 1))
                elif not authorized_for_successor:
                    suppressed_successors += 1

            if cited in deny_by_id:
                deny = deny_by_id[cited]
                adjudicated.append(
                    reject(
                        REASON_CITATION_ACL_DENIED,
                        upstream=deny.reason_code,
                        detail=deny.detail,
                    )
                )
                continue

            if cited in blocked_by_id:
                blocked = blocked_by_id[cited]
                if disclosed_successor:
                    # Authorized recipient (e.g. L4 chief): the chain identity may be disclosed.
                    message = (
                        f"该事项引用的 {cited} 在送出时刻已被生效新版 {disclosed_successor} "
                        f"替代/失效（仲裁码 {blocked.reason_code}），不得按旧版交付；"
                        f"请改按 {disclosed_successor} 核对后重新提交。"
                    )
                    adjudicated.append(
                        AdjudicatedItem(
                            **base_kwargs,
                            verdict=ITEM_VERDICT_REJECTED,
                            reason_code=REASON_CITATION_NOT_EFFECTIVE,
                            safe_reason_message=message,
                            upstream_reason_code=blocked.reason_code,
                            successor_directive_id=disclosed_successor,
                            successor_edition_no=disclosed_successor_edition,
                            internal_detail=blocked.detail,
                        )
                    )
                else:
                    # Low-clearance recipient: generic basis refusal, NO successor id/title/body.
                    adjudicated.append(
                        reject(
                            REASON_CITATION_NOT_EFFECTIVE,
                            upstream=blocked.reason_code,
                            detail=blocked.detail,
                        )
                    )
                continue

            if cited not in active_ids or cited not in authorized_ids:
                adjudicated.append(
                    reject(
                        REASON_CITATION_NOT_EFFECTIVE,
                        upstream="NOT_ACTIVE_OR_NOT_AUTHORIZED",
                        detail=(
                            f"cited in active={cited in active_ids}, "
                            f"authorized={cited in authorized_ids}"
                        ),
                    )
                )
                continue

            # Citation is valid at send time and authorized -> item-level grounding check.
            verification = self.ground_checker.verify_sentence_against_clause(
                sentence_text=item.instruction,
                source_record=record_by_id[cited],
                sentence_index=item.item_no,
            )
            if not verification.supported:
                adjudicated.append(
                    reject(
                        REASON_ITEM_NOT_GROUNDED,
                        upstream=verification.failure_reason or "INSUFFICIENT_SENTENCE_GROUNDING",
                        detail=(
                            f"coverage={verification.token_coverage:.4f}, "
                            f"numeric_consistent={verification.numeric_consistent}"
                        ),
                    )
                )
                continue

            adjudicated.append(
                AdjudicatedItem(
                    **base_kwargs,
                    verdict=ITEM_VERDICT_DELIVERABLE,
                    reason_code=REASON_DELIVERABLE,
                    safe_reason_message=SAFE_REASON_MESSAGES[REASON_DELIVERABLE],
                    delivered_instruction=item.instruction,
                    support_score=verification.token_coverage,
                    numeric_consistent=verification.numeric_consistent,
                )
            )

        items_tuple = tuple(adjudicated)
        deliverable = tuple(i for i in items_tuple if i.verdict == ITEM_VERDICT_DELIVERABLE)
        rejected = tuple(i for i in items_tuple if i.verdict == ITEM_VERDICT_REJECTED)

        if not rejected:
            overall = OVERALL_FULLY_DELIVERED
        elif not deliverable:
            overall = OVERALL_NOT_DELIVERABLE
        else:
            overall = OVERALL_PARTIALLY_DELIVERED

        # Safe handover summary (fixed templates; only counts/times/form ids interpolated).
        if overall == OVERALL_FULLY_DELIVERED:
            summary = (
                f"核对单 {chk.checklist_no} 共 {len(items_tuple)} 项核对事项，经送出时刻"
                f"（{send_iso}）的密级权限、半开生效窗口与逐句溯源裁定，全部依据充分，"
                f"准予整单交付。"
            )
        elif overall == OVERALL_PARTIALLY_DELIVERED:
            summary = (
                f"核对单 {chk.checklist_no} 共 {len(items_tuple)} 项：{len(deliverable)} 项依据"
                f"有效、权限匹配且参数可溯源，准予分项先行交付以保障交接；{len(rejected)} 项因"
                f"所引条文在送出时刻已失效、超出接收人密级或核对内容依据不足而不予交付。"
                f"本裁定按事项独立生效，不整单退回；随单拒答依据不含接收人无权知悉的新版编号"
                f"或正文。"
            )
        else:
            summary = (
                f"核对单 {chk.checklist_no} 共 {len(items_tuple)} 项，在送出时刻（{send_iso}）"
                f"均未通过权限/生效/溯源裁定，本单无可交付事项；请依据随单拒答依据补正后重新"
                f"提交，系统未越权披露任何高密级替代版本信息。"
            )

        refusal_basis = tuple(
            {
                "item_no": item.item_no,
                "item_id": item.item_id,
                "cited_directive_id": item.cited_directive_id,
                "reason_code": item.reason_code,
                "upstream_reason_code": item.upstream_reason_code,
                "reason_message": item.safe_reason_message,
            }
            for item in rejected
        )

        # Prose-level defense-in-depth scan against every protected vault string.
        prose_fields: list[tuple[str, str]] = [("handover_summary", summary)]
        for item in items_tuple:
            prose_fields.append((f"item[{item.item_id}].reason_message", item.safe_reason_message))
            if item.verdict == ITEM_VERDICT_DELIVERABLE:
                prose_fields.append((f"item[{item.item_id}].delivered_instruction", item.delivered_instruction))
        findings = scan_prose_for_protected(prose_fields, protected_strings)
        redaction = RedactionReport(
            applied=bool(acl_result.denied_ids),
            recipient_clearance=principal.clearance_level,
            protected_directive_count=len(acl_result.denied_records),
            suppressed_successor_count=suppressed_successors,
            leak_scan_clean=not findings,
            scanned_prose_fields=len(prose_fields),
            findings=findings,
        )

        resolved_trace = trace_id or f"drill-{uuid.uuid4().hex[:12]}"
        ledger_entry_dict: dict[str, Any] | None = None
        if cite_ledger is not None and record_ledger:
            cited_ids = sorted(
                {
                    item.cited_directive_id
                    for item in deliverable
                    if item.cited_directive_id
                }
            )
            cited_set = set(cited_ids)
            blocked_ids = sorted(
                {
                    item.cited_directive_id
                    for item in rejected
                    if item.cited_directive_id and item.cited_directive_id not in cited_set
                }
            )
            zone = powerhouse_zone or (
                sorted(principal.allowed_zones)[0] if principal.allowed_zones else "UNSPECIFIED"
            )
            entry = cite_ledger.record_decision(
                trace_id=resolved_trace,
                operator_id=principal.operator_id,
                powerhouse_zone=zone,
                query_text=f"[演练核对单]{chk.checklist_no} {chk.title}",
                decision_status=overall,
                cited_directives=cited_ids,
                blocked_directives=blocked_ids,
                config_hash=cfg_hash,
                created_utc=recorded_utc,
            )
            ledger_entry_dict = entry.to_dict()

        return ChecklistAdjudicationResult(
            trace_id=resolved_trace,
            drill_id=chk.drill_id,
            checklist_no=chk.checklist_no,
            title=chk.title,
            recipient_operator_id=principal.operator_id,
            clearance_level=principal.clearance_level,
            adjudicated_at_utc=send_iso,
            adjudicated_epoch=send_epoch,
            config_hash=cfg_hash,
            epoch_seq=int(epoch_seq),
            overall_decision=overall,
            items=items_tuple,
            handover_summary=summary,
            refusal_basis=refusal_basis,
            redaction=redaction,
            ledger_entry=ledger_entry_dict,
            successor_chain=tuple(successor_chain),
        )

    # Short-verb alias for callers that name the operation "adjudicate a checklist".
    adjudicate_checklist = adjudicate
