"""Compatibility entry point for the drill checklist adjudication capability.

The canonical implementation lives in :mod:`hydro_gate_rag.drill_checklist_arbiter`
(one subpackage per subsystem, matching the repository layout).  This module re-exports
the same contracts and service under the shorter ``drill_checklist`` naming used by the
drill-procedure checklist workflow, so callers can import either path.
"""

from __future__ import annotations

from .drill_checklist_arbiter.contracts import (
    OVERALL_FULLY_DELIVERED,
    OVERALL_NOT_DELIVERABLE,
    OVERALL_PARTIALLY_DELIVERED,
    ITEM_VERDICT_DELIVERABLE,
    ITEM_VERDICT_REJECTED,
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
    DrillChecklistItem,
    RedactionReport,
)
from .drill_checklist_arbiter.service import DrillChecklistArbiterService, scan_prose_for_protected

# Descriptive aliases for the service/result used by drill-checklist callers.
DrillChecklistService = DrillChecklistArbiterService
DrillChecklistArbiter = DrillChecklistArbiterService
ChecklistArbiterService = DrillChecklistArbiterService
DrillChecklistAdjudicator = DrillChecklistArbiterService
AdjudicationResult = ChecklistAdjudicationResult
DrillChecklistRuling = ChecklistAdjudicationResult

__all__ = [
    "DrillChecklistArbiterService",
    "DrillChecklistService",
    "DrillChecklistArbiter",
    "ChecklistArbiterService",
    "DrillChecklistAdjudicator",
    "scan_prose_for_protected",
    "DrillChecklist",
    "DrillChecklistItem",
    "AdjudicatedItem",
    "ChecklistAdjudicationResult",
    "AdjudicationResult",
    "DrillChecklistRuling",
    "RedactionReport",
    "OVERALL_FULLY_DELIVERED",
    "OVERALL_PARTIALLY_DELIVERED",
    "OVERALL_NOT_DELIVERABLE",
    "ITEM_VERDICT_DELIVERABLE",
    "ITEM_VERDICT_REJECTED",
    "REASON_DELIVERABLE",
    "REASON_EMPTY_INSTRUCTION",
    "REASON_CITATION_MISSING",
    "REASON_CITATION_ACL_DENIED",
    "REASON_CITATION_NOT_EFFECTIVE",
    "REASON_ITEM_NOT_GROUNDED",
    "SAFE_REASON_MESSAGES",
]
