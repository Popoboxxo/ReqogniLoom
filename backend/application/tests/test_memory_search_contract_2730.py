from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

from application import memory_entry_service as mes
from application.search_service import SearchResult
from memory.relevance import (
    ARTIFACT_DEFAULT_MIN_SCORE,
    MEMORY_DEFAULT_MIN_SCORE,
    SCORE_SCALE,
    relevance_metadata,
)


def _stub_memory_search(monkeypatch, *, refs, degraded=False):
    svc = mes.MemoryEntryService()
    ctx = SimpleNamespace(tenant_id=uuid4(), user_id=uuid4())
    monkeypatch.setattr(mes, "_tenant_context", lambda tenant_id: nullcontext())
    monkeypatch.setattr(mes.MemoryEntryService, "_assert_can_read_scope", lambda *a, **k: None)
    monkeypatch.setattr(
        mes,
        "get_memory_backend",
        lambda: SimpleNamespace(
            query_source_supported=lambda s: True,
            query=lambda *a, **k: refs,
        ),
    )
    monkeypatch.setattr(
        mes,
        "resolve_search_min_score",
        lambda ctx, workspace_id=None, min_score=None: 0.4 if min_score is None else min_score,
    )
    monkeypatch.setattr(mes, "is_degraded", lambda: degraded)
    monkeypatch.setattr(
        mes,
        "envelope",
        lambda: {"backend": "pgvector", "ok": not degraded, "degraded": degraded, "detail": ""},
    )
    monkeypatch.setattr(mes.MemoryEntryService, "_views_for_refs", lambda *a, **k: [])
    return svc, ctx


def test_memory_search_exposes_threshold_contract(monkeypatch):
    svc, ctx = _stub_memory_search(monkeypatch, refs=[])
    result = svc.search(ctx, query="zzzz", workspace_id=str(uuid4()), min_score=None)
    assert result["min_score"] == 0.4
    assert result["min_score_applied"] == 0.4
    assert result["no_reliable_match"] is True
    assert result["partial_index"] is False
    assert result["score_scale"] == SCORE_SCALE


def test_memory_search_marks_partial_index_when_degraded(monkeypatch):
    svc, ctx = _stub_memory_search(monkeypatch, refs=[], degraded=True)
    result = svc.search(ctx, query="zzzz", workspace_id=str(uuid4()), min_score=None)
    assert result["partial_index"] is True
    assert result["no_reliable_match"] is True


def test_shared_relevance_contract_shape_and_scale():
    meta = relevance_metadata(min_score=0.35, total_count=0, partial_index=True)
    assert meta == {
        "score_scale": "cosine_similarity",
        "min_score_applied": 0.35,
        "no_reliable_match": True,
        "partial_index": True,
    }
    assert relevance_metadata(min_score=0.35, total_count=2)["no_reliable_match"] is False
    # Both retrieval ports expose the same contract fields.
    result = SearchResult(
        results=[],
        total_count=0,
        page=1,
        limit=20,
        no_reliable_match=meta["no_reliable_match"],
        min_score_applied=meta["min_score_applied"],
        score_scale=meta["score_scale"],
        partial_index=meta["partial_index"],
    )
    assert result.score_scale == "cosine_similarity"
    assert result.partial_index is True
    assert result.no_reliable_match is True
    assert result.min_score_applied == 0.35


def test_artifact_default_floor_matches_shared_contract():
    from application.search_service import _DEFAULT_MIN_SCORE

    assert _DEFAULT_MIN_SCORE == ARTIFACT_DEFAULT_MIN_SCORE
    assert MEMORY_DEFAULT_MIN_SCORE == 0.25
