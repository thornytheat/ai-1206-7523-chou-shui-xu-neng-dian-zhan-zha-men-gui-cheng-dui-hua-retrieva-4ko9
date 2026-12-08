"""Drill-procedure cross-clearance checklist adjudication subsystem.

Re-judges every item of a 演练核对单 at dispatch time against the current edition
vault, ACL and half-open revision windows, ruling which items remain deliverable
and redacting higher-clearance successor editions from low-clearance delivery views.
"""

from .contracts import (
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
from .service import DrillChecklistArbiterService, scan_prose_for_protected

__all__ = [
    "DrillChecklistArbiterService",
    "scan_prose_for_protected",
    "DrillChecklist",
    "DrillChecklistItem",
    "AdjudicatedItem",
    "ChecklistAdjudicationResult",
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
