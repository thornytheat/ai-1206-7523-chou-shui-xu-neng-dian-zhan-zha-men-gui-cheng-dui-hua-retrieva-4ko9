"""BM25 sparse + dense clause-embedding hybrid retrieval with RRF rank fusion."""

from .contracts import FusedClauseCandidate, HybridRetrievalResult, RetrievalChannelConfig
from .service import SluiceClauseFuserService

__all__ = [
    "FusedClauseCandidate",
    "HybridRetrievalResult",
    "RetrievalChannelConfig",
    "SluiceClauseFuserService",
]
