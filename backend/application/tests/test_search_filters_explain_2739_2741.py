from __future__ import annotations

from application.search_service import (
    SearchHit,
    _apply_search_filters,
    _compute_facets,
    _finalize_hits,
    _merge_hits,
    _rrf_fuse,
)


def _hit(**kw):
    defaults = dict(
        id="1",
        artifact_type="Requirement",
        title="t",
        description="d",
        relevance_score=0.8,
        workspace_id="ws",
        status="draft",
        outdated=False,
    )
    defaults.update(kw)
    return SearchHit(**defaults)


def test_merge_hits_merges_explain_and_keeps_best_score():
    a = _hit(id="a", relevance_score=0.4, explain={"fulltext": {"score": 0.4, "ts_rank_raw": 0.1}})
    b = _hit(id="a", relevance_score=0.7, explain={"lexical": {"score": 0.7, "raw_score": 2.0, "match": "title_substring"}})
    merged = _merge_hits([a], [b])
    assert len(merged) == 1
    m = merged[0]
    assert m.relevance_score == 0.7
    assert m.explain["fulltext"]["ts_rank_raw"] == 0.1
    assert m.explain["lexical"]["match"] == "title_substring"


def test_rrf_fuse_exposes_rrf_and_component_explain():
    lexical = [_hit(id="a", relevance_score=1.0, explain={"lexical": {"score": 1.0, "raw_score": 3.0, "match": "title_exact"}})]
    fulltext = [_hit(id="a", relevance_score=0.2, explain={"fulltext": {"score": 0.2, "ts_rank_raw": 0.2}})]
    semantic = [_hit(id="a", relevance_score=0.9, similarity_raw=0.9, explain={"semantic": {"score": 0.9, "cosine_similarity_raw": 0.9, "distance": 0.1}})]
    fused = _rrf_fuse(lexical, fulltext, semantic)
    assert len(fused) == 1
    hit = fused[0]
    assert hit.explain is not None
    assert hit.explain["rrf"]["k"] == 60
    assert hit.explain["rrf"]["score"] > 0
    assert hit.explain["semantic"]["cosine_similarity_raw"] == 0.9
    assert hit.explain["lexical"]["match"] == "title_exact"
    assert hit.explain["fulltext"]["ts_rank_raw"] == 0.2


def test_apply_search_filters_status_owner_time_links():
    hits = [
        _hit(id="1", status="draft", meta={"owner_id": "u1", "created_at": "2026-01-01T00:00:00+00:00", "modified_at": "2026-01-02T00:00:00+00:00", "has_links": True}),
        _hit(id="2", status="approved", meta={"owner_id": "u2", "created_at": "2026-02-01T00:00:00+00:00", "modified_at": "2026-02-02T00:00:00+00:00", "has_links": False}),
    ]
    out = _apply_search_filters(hits, status_filter=["approved"], owner_id="u2", created_after="2026-01-15T00:00:00+00:00", has_links=False)
    assert [h.id for h in out] == ["2"]


def test_apply_search_filters_has_links_unknown_never_matches():
    # Unknown link presence must not be treated as False/True.
    hits = [
        _hit(id="known-true", meta={"has_links": True}),
        _hit(id="known-false", meta={"has_links": False}),
        _hit(id="unknown-none", meta={"has_links": None}),
        _hit(id="unknown-missing", meta={}),
    ]
    assert [h.id for h in _apply_search_filters(hits, has_links=False)] == ["known-false"]
    assert [h.id for h in _apply_search_filters(hits, has_links=True)] == ["known-true"]


def test_compute_facets_matches_filtered_set():
    hits = [
        _hit(id="1", artifact_type="Requirement", status="draft", meta={"owner_id": "u1", "has_links": True, "modified_at": "2026-05-01T00:00:00+00:00"}),
        _hit(id="2", artifact_type="TestCase", status="approved", meta={"owner_id": "u2", "has_links": False, "modified_at": "2026-05-02T00:00:00+00:00"}),
        _hit(id="3", artifact_type="Requirement", status="draft", meta={"owner_id": "u1", "has_links": True, "modified_at": "2026-06-01T00:00:00+00:00"}),
    ]
    facets = _compute_facets(hits)
    assert facets["total"] == 3
    assert {"value": "Requirement", "count": 2} in facets["artifact_type"]
    assert {"value": "draft", "count": 2} in facets["status"]
    assert facets["has_links"]["with_links"] == 2
    assert facets["has_links"]["without_links"] == 1


def test_finalize_hits_returns_facets_and_respects_floor(monkeypatch):
    # Avoid DB lookups in metadata/status enrichment.
    monkeypatch.setattr("application.search_service._enrich_hit_metadata", lambda hits, *, tenant_id: None)
    monkeypatch.setattr("application.search_service._annotate_hit_status", lambda hits, *, tenant_id: hits)
    monkeypatch.setattr("application.search_service._filter_outdated_hits", lambda hits, **kw: hits)
    hits = [
        _hit(id="1", relevance_score=0.9, status="draft", meta={"owner_id": "u1", "has_links": True}),
        _hit(id="2", relevance_score=0.1, status="draft", meta={"owner_id": "u1", "has_links": True}),
    ]
    page, total, facets = _finalize_hits(
        hits,
        page=1,
        limit=10,
        min_score=0.35,
        explicit_floor=True,
        include_outdated=False,
        tenant_id="t1",
        status_filter=["draft"],
    )
    assert [h.id for h in page] == ["1"]
    assert total == 1
    assert facets["total"] == 1
    assert facets["status"][0]["value"] == "draft"
