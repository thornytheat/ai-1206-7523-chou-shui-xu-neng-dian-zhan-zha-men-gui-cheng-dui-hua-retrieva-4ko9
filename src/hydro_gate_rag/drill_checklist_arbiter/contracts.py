"""Contracts for drill-procedure cross-clearance checklist adjudication.

The 演练核对单 (drill verification checklist) is prepared against one snapshot of the
edition vault and dispatched later.  A concurrent cross-classification release may become
effective between preparation and dispatch; the arbiter therefore re-judges EVERY item at
the send instant against the current vault, ACL and half-open revision windows, and returns
a per-item delivery ruling instead of rejecting the whole form.

The default ``to_dict()`` view is the clearance-safe delivery payload: it never names the
high-clearance successor edition (number/title/body) when the recipient principal is not
authorized for it.  ``to_audit_dict()`` is the internal ledger/audit view.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


# ---------------------------------------------------------------------------
# Overall form rulings
# ---------------------------------------------------------------------------
OVERALL_FULLY_DELIVERED = "FULLY_DELIVERED"
OVERALL_PARTIALLY_DELIVERED = "PARTIALLY_DELIVERED"
OVERALL_NOT_DELIVERABLE = "NOT_DELIVERABLE"

OVERALL_STATUSES = frozenset(
    {OVERALL_FULLY_DELIVERED, OVERALL_PARTIALLY_DELIVERED, OVERALL_NOT_DELIVERABLE}
)

# ---------------------------------------------------------------------------
# Per-item verdicts and stable reason codes (the codes themselves carry no
# classified identifiers, so they are safe to attach to a low-clearance form).
# ---------------------------------------------------------------------------
ITEM_VERDICT_DELIVERABLE = "DELIVERABLE"
ITEM_VERDICT_REJECTED = "REJECTED"

REASON_DELIVERABLE = "ITEM_BASIS_VERIFIED_DELIVERABLE"
REASON_EMPTY_INSTRUCTION = "DRILL_ITEM_EMPTY_INSTRUCTION"
REASON_CITATION_MISSING = "DRILL_CITATION_NOT_FOUND_IN_VAULT"
REASON_CITATION_ACL_DENIED = "DRILL_CITATION_NOT_AUTHORIZED_FOR_RECIPIENT"
REASON_CITATION_NOT_EFFECTIVE = "DRILL_CITATION_NOT_EFFECTIVE_AT_SEND"
REASON_ITEM_NOT_GROUNDED = "DRILL_ITEM_BASIS_NOT_GROUNDED"

# Clearance-safe Chinese refusal basis templates.  They MUST NOT interpolate any
# successor directive id / title / body; the identity of a higher-clearance
# replacement is disclosed only through the audit view (or to an authorized L4
# recipient via an explicit successor field).
SAFE_REASON_MESSAGES: dict[str, str] = {
    REASON_DELIVERABLE: "核对事项所引规程在送出时刻有效、权限匹配且参数逐句可溯源，准予交付。",
    REASON_EMPTY_INSTRUCTION: "核对事项缺少可核验的操作内容，无法裁定交付。",
    REASON_CITATION_MISSING: "该事项引用的规程编号在当前版本库中不存在，依据无法核验，不予交付。",
    REASON_CITATION_ACL_DENIED: "该事项引用的规程超出接收人密级或授权范围，按前置权限裁剪规则不予交付；系统不提供越权条文的编号或正文。",
    REASON_CITATION_NOT_EFFECTIVE: (
        "该事项引用的规程版本在核对单送出时刻已不在有效生效窗口内（被替代、撤销、到期或"
        "踩半开区间右边界），按演练规程与修订仲裁规则不得采信；当前没有接收人权限范围内"
        "可替代的有效依据，该事项不予交付，需由有权限的发布渠道换发后重新核对。"
    ),
    REASON_ITEM_NOT_GROUNDED: (
        "该事项的操作参数或表述与所引现行规程原文不一致（数值参数不符或逐句覆盖不足），"
        "依据不充分，不予交付，请按规程原文修正后重新提交核对。"
    ),
}


@dataclass(frozen=True)
class DrillChecklistItem:
    """One verification item (核对事项) on a drill checklist."""

    item_no: int
    item_id: str
    title: str
    instruction: str
    cited_directive_id: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any], *, index: int = 0) -> "DrillChecklistItem":
        item_id = str(payload.get("item_id") or payload.get("id") or f"ITEM-{index + 1:02d}")
        try:
            item_no = int(payload.get("item_no", payload.get("no", index + 1)))
        except (TypeError, ValueError):
            item_no = index + 1
        cited = payload.get("cited_directive_id") or payload.get("directive_id") or payload.get("citation")
        parameters = payload.get("parameters")
        return cls(
            item_no=item_no,
            item_id=item_id,
            title=str(payload.get("title") or payload.get("name") or item_id),
            instruction=str(payload.get("instruction") or payload.get("text") or payload.get("content") or ""),
            cited_directive_id=str(cited) if cited else None,
            parameters=dict(parameters) if isinstance(parameters, dict) else {},
            raw=dict(payload),
        )


@dataclass(frozen=True)
class DrillChecklist:
    """A drill procedure checklist (演练规程核对单) to be adjudicated at dispatch time."""

    drill_id: str
    checklist_no: str
    title: str
    send_at_utc: str
    items: tuple[DrillChecklistItem, ...]
    prepared_utc: str | None = None
    recipient_operator_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "DrillChecklist":
        if not isinstance(payload, dict):
            raise ValueError("checklist payload must be an object")
        items_raw = payload.get("items")
        if not isinstance(items_raw, list) or not items_raw:
            raise ValueError("checklist.items must be a non-empty list of verification items")
        send_at = (
            payload.get("send_at_utc")
            or payload.get("sent_at_utc")
            or payload.get("adjudicated_at_utc")
            or payload.get("dispatch_at_utc")
        )
        if not isinstance(send_at, str) or not send_at.strip():
            raise ValueError("checklist.send_at_utc is required (the dispatch/adjudication clock)")
        items = tuple(
            DrillChecklistItem.from_dict(item, index=idx)
            for idx, item in enumerate(items_raw)
            if isinstance(item, dict)
        )
        if not items:
            raise ValueError("checklist.items contains no valid item objects")
        return cls(
            drill_id=str(payload.get("drill_id") or payload.get("procedure_id") or "DRILL-UNKNOWN"),
            checklist_no=str(payload.get("checklist_no") or payload.get("form_no") or payload.get("id") or "CKD-UNKNOWN"),
            title=str(payload.get("title") or payload.get("name") or "演练核对单"),
            send_at_utc=str(send_at),
            items=items,
            prepared_utc=str(payload["prepared_utc"]) if payload.get("prepared_utc") else None,
            recipient_operator_id=(
                str(payload["recipient_operator_id"]) if payload.get("recipient_operator_id") else None
            ),
            raw=dict(payload),
        )


@dataclass(frozen=True)
class AdjudicatedItem:
    """Per-item ruling.  ``to_dict()`` is the recipient-safe delivery view."""

    item_no: int
    item_id: str
    title: str
    verdict: str
    reason_code: str
    safe_reason_message: str
    cited_directive_id: str | None = None
    cited_edition_no: int | None = None
    delivered_instruction: str = ""
    support_score: float = 0.0
    numeric_consistent: bool = True
    upstream_reason_code: str = ""
    # Populated ONLY when the recipient principal is authorized for the successor edition.
    successor_directive_id: str | None = None
    successor_edition_no: int | None = None
    # Internal audit detail (may contain classified successor identifiers).
    internal_detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "item_no": self.item_no,
            "item_id": self.item_id,
            "title": self.title,
            "verdict": self.verdict,
            "decision_code": self.reason_code,
            "reason_code": self.reason_code,
            "reason_message": self.safe_reason_message,
            "cited_directive_id": self.cited_directive_id,
            "cited_edition_no": self.cited_edition_no,
            "support_score": round(self.support_score, 4),
            "numeric_consistent": self.numeric_consistent,
            "upstream_reason_code": self.upstream_reason_code,
        }
        if self.verdict == ITEM_VERDICT_DELIVERABLE:
            payload["delivered_instruction"] = self.delivered_instruction
        if self.successor_directive_id:
            # Authorized disclosure only; the arbiter leaves this None for low-clearance recipients.
            payload["successor_directive_id"] = self.successor_directive_id
            payload["successor_edition_no"] = self.successor_edition_no
        return payload

    def to_audit_dict(self) -> dict[str, Any]:
        out = self.to_dict()
        out["internal_detail"] = self.internal_detail
        return out


@dataclass(frozen=True)
class RedactionReport:
    """Clearance-aware redaction accounting for the delivered checklist package."""

    applied: bool
    recipient_clearance: str
    protected_directive_count: int
    suppressed_successor_count: int
    leak_scan_clean: bool
    scanned_prose_fields: int
    findings: tuple[dict[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "policy": "clearance_aware_successor_redaction",
            "recipient_clearance": self.recipient_clearance,
            "protected_directive_count": self.protected_directive_count,
            "suppressed_successor_count": self.suppressed_successor_count,
            "leak_scan_clean": self.leak_scan_clean,
            "scanned_prose_fields": self.scanned_prose_fields,
            "findings": [dict(f) for f in self.findings],
        }


@dataclass(frozen=True)
class ChecklistAdjudicationResult:
    """The system's item-by-item ruling on one drill checklist at its send instant."""

    trace_id: str
    drill_id: str
    checklist_no: str
    title: str
    recipient_operator_id: str
    clearance_level: str
    adjudicated_at_utc: str
    adjudicated_epoch: int
    config_hash: str
    epoch_seq: int
    overall_decision: str
    items: tuple[AdjudicatedItem, ...]
    handover_summary: str
    refusal_basis: tuple[dict[str, Any], ...]
    redaction: RedactionReport
    ledger_entry: dict[str, Any] | None = None
    successor_chain: tuple[dict[str, Any], ...] = ()

    @property
    def deliverable_items(self) -> tuple[AdjudicatedItem, ...]:
        return tuple(i for i in self.items if i.verdict == ITEM_VERDICT_DELIVERABLE)

    @property
    def rejected_items(self) -> tuple[AdjudicatedItem, ...]:
        return tuple(i for i in self.items if i.verdict == ITEM_VERDICT_REJECTED)

    def to_dict(self) -> dict[str, Any]:
        """Recipient-safe delivery payload (low-clearance answer + attached refusal basis)."""
        return {
            "schema_version": "hydro_drill_checklist_adjudication_v1",
            "trace_id": self.trace_id,
            "drill_id": self.drill_id,
            "checklist_no": self.checklist_no,
            "title": self.title,
            "recipient_operator_id": self.recipient_operator_id,
            "clearance_level": self.clearance_level,
            "adjudicated_at_utc": self.adjudicated_at_utc,
            "config_hash": self.config_hash,
            "epoch_seq": self.epoch_seq,
            "overall_decision": self.overall_decision,
            "total_items": len(self.items),
            "deliverable_count": len(self.deliverable_items),
            "rejected_count": len(self.rejected_items),
            "delivery": {
                "status": self.overall_decision,
                "deliverable_items": [i.to_dict() for i in self.deliverable_items],
                "handover_summary": self.handover_summary,
            },
            "items": [i.to_dict() for i in self.items],
            "refusal_basis": [dict(b) for b in self.refusal_basis],
            "redaction": self.redaction.to_dict(),
            "ledger_entry": self.ledger_entry,
        }

    def to_audit_dict(self) -> dict[str, Any]:
        """Internal audit view: full per-item reasons and successor chain (privileged)."""
        safe = self.to_dict()
        safe["audit_view"] = {
            "items": [i.to_audit_dict() for i in self.items],
            "successor_chain": [dict(s) for s in self.successor_chain],
        }
        return safe
