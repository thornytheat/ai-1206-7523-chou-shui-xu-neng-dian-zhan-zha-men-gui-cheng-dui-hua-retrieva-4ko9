"""Offline RAG evaluation suite with safe empty-relevant, empty-prediction, and all-negative handling."""

from .contracts import BucketStatus, EvalQueryCase, EvalSuiteReport, PerQueryEvalResult
from .service import HydroRagEvalService

__all__ = [
    "BucketStatus",
    "EvalQueryCase",
    "EvalSuiteReport",
    "PerQueryEvalResult",
    "HydroRagEvalService",
]
