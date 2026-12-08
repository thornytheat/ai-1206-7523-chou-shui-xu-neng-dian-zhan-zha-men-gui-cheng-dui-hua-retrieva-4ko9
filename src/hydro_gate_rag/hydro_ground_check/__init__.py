"""Sentence-level citation grounding verifier and Helmholtz free-energy OOD abstention."""

from .contracts import (
    GroundedChecklistResult,
    GroundingPolicy,
    SentenceVerification,
    VerifiedStep,
)
from .service import HydroGroundCheckService, shifted_logsumexp, temperature_softmax

__all__ = [
    "GroundedChecklistResult",
    "GroundingPolicy",
    "SentenceVerification",
    "VerifiedStep",
    "HydroGroundCheckService",
    "shifted_logsumexp",
    "temperature_softmax",
]
