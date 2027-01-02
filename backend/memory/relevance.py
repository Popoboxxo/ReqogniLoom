"""Shared retrieval relevance contract for memory and artifact search (#2730).

Both retrieval ports (``MemoryEntryService.search`` and
``SearchService.search``) expose the same relevance vocabulary so callers can
depend on one contract regardless of the backend (pgvector, Qdrant, Honcho):

* ``relevance_score`` / ``score`` is an absolute cosine similarity clamped to
  ``[0, 1]`` where higher means closer;
* ``min_score_applied`` is the effective floor this answer used (``0`` means
  no floor);
* ``no_reliable_match`` is true when the filtered result set is empty;
* ``partial_index`` is true when the answer was computed from an incomplete
  or degraded index/backend and may therefore miss hits.
"""
from __future__ import annotations

from typing import Any

SCORE_SCALE = "cosine_similarity"
SCORE_MIN = 0.0
SCORE_MAX = 1.0

#: Default floor used by the artifact search path (SEARCH_DEFAULT_MIN_SCORE).
ARTIFACT_DEFAULT_MIN_SCORE = 0.35
#: Default floor used by the preference-aware memory search path (#2261).
MEMORY_DEFAULT_MIN_SCORE = 0.25


def relevance_metadata(
    *,
    min_score: float,
    total_count: int,
    partial_index: bool = False,
) -> dict[str, Any]:
    """Return the shared relevance-reliability fields for a search response."""
    floor = float(min_score)
    return {
        "score_scale": SCORE_SCALE,
        "min_score_applied": floor,
        "no_reliable_match": int(total_count) == 0,
        "partial_index": bool(partial_index),
    }


__all__ = [
    "ARTIFACT_DEFAULT_MIN_SCORE",
    "MEMORY_DEFAULT_MIN_SCORE",
    "SCORE_MAX",
    "SCORE_MIN",
    "SCORE_SCALE",
    "relevance_metadata",
]
