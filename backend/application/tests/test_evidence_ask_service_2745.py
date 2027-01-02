from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from application import evidence_ask_service
from application.search_service import SearchHit, SearchResult
from memory.backends import MemoryAnswer


def _hit():
    return SearchHit(
        id=str(uuid4()), artifact_type="Requirement", title="Login",
        description="", relevance_score=0.9, workspace_id=str(uuid4()), status="draft",
    )


def test_compose_evidence_keeps_memory_search_context_and_links(monkeypatch):
    hit = _hit()
    answer = MemoryAnswer(
        text="answer", backend="mock", degraded=False, detail="",
        generated_at=datetime.now(timezone.utc),
    )

    class FakeMemory:
        def ask(self, *args, **kwargs):
            return answer

        def search(self, *args, **kwargs):
            return {"items": [{"entry_id": "m1", "content": "decision"}]}

    class FakeSearch:
        def search(self, *args, **kwargs):
            return SearchResult(
                results=[hit], total_count=1, page=1, limit=5, query="q",
                mode_used="hybrid", no_reliable_match=False, min_score_applied=0.4,
            )

    def fake_context(artifact_id, ctx, depth=2, max_nodes=25):
        return SimpleNamespace(
            upstream=[SimpleNamespace(artifact_id="up1", title="Upstream", link_type="derives-from")],
            downstream=[],
            semantic=[], open_risks=[{"id": "r1"}], open_issues=[],
            stale=False, generated_at="2027-01-01T00:00:00Z", truncated=False,
        )

    import application.memory_entry_service as mes
    import application.search_service as ss
    import application.context_service as cs

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeMemory())
    monkeypatch.setattr(ss, "SearchService", lambda: FakeSearch())
    monkeypatch.setattr(cs, "get_context", fake_context)

    result = evidence_ask_service.compose_evidence_answer(
        SimpleNamespace(), query="q", workspace_id=str(uuid4())
    )
    assert result["answer"] == "answer"
    assert result["artifact_ids"] == [hit.id]
    assert result["memory_entries"]
    assert result["context"][0]["open_risks"] == [{"id": "r1"}]
    assert result["link_paths"][0]["link_type"] == "derives-from"
    assert result["no_evidence"] is False
    # #2737: strong artifact evidence => reliable confidence.
    assert result["confidence"] == 0.9
    assert result["no_reliable_evidence"] is False


def test_compose_evidence_explicit_no_evidence(monkeypatch):
    answer = MemoryAnswer(
        text="", backend="pgvector", degraded=True, detail="no dialectic engine",
        generated_at=datetime.now(timezone.utc),
    )

    class FakeMemory:
        def ask(self, *args, **kwargs):
            return answer

        def search(self, *args, **kwargs):
            return {"items": []}

    class FakeSearch:
        def search(self, *args, **kwargs):
            return SearchResult(
                results=[], total_count=0, page=1, limit=5, query="q",
                mode_used="keyword", no_reliable_match=True, min_score_applied=0.4,
            )

    import application.memory_entry_service as mes
    import application.search_service as ss

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeMemory())
    monkeypatch.setattr(ss, "SearchService", lambda: FakeSearch())

    result = evidence_ask_service.compose_evidence_answer(
        SimpleNamespace(), query="zzzz", workspace_id=str(uuid4())
    )
    assert result["no_evidence"] is True
    assert result["artifact_ids"] == []
    assert result["degraded"] is True
    # #2737: no evidence => zero confidence and explicitly not reliable.
    assert result["confidence"] == 0.0
    assert result["no_reliable_evidence"] is True


def test_compose_evidence_weak_artifact_below_threshold_is_not_reliable(monkeypatch):
    """#2737: evidence exists but below threshold => no_reliable_evidence True."""
    hit = _hit()
    hit = SearchHit(
        id=hit.id, artifact_type=hit.artifact_type, title=hit.title,
        description="", relevance_score=0.2, workspace_id=str(uuid4()), status="draft",
    )
    answer = MemoryAnswer(
        text="maybe", backend="mock", degraded=False, detail="",
        generated_at=datetime.now(timezone.utc),
    )

    class FakeMemory:
        def ask(self, *args, **kwargs):
            return answer

        def search(self, *args, **kwargs):
            return {"items": []}

    class FakeSearch:
        def search(self, *args, **kwargs):
            return SearchResult(
                results=[hit], total_count=1, page=1, limit=5, query="q",
                mode_used="hybrid", no_reliable_match=False, min_score_applied=0.4,
            )

    def fake_context(artifact_id, ctx, depth=2, max_nodes=25):
        return SimpleNamespace(
            upstream=[], downstream=[], semantic=[], open_risks=[], open_issues=[],
            stale=False, generated_at="2027-01-01T00:00:00Z", truncated=False,
        )

    import application.memory_entry_service as mes
    import application.search_service as ss
    import application.context_service as cs

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeMemory())
    monkeypatch.setattr(ss, "SearchService", lambda: FakeSearch())
    monkeypatch.setattr(cs, "get_context", fake_context)

    result = evidence_ask_service.compose_evidence_answer(
        SimpleNamespace(), query="q", workspace_id=str(uuid4())
    )
    assert result["no_evidence"] is False
    assert result["confidence"] == 0.2
    assert result["no_reliable_evidence"] is True
    assert result["confidence"] < evidence_ask_service.EVIDENCE_CONFIDENCE_THRESHOLD


def test_compose_evidence_unscored_memory_uses_presence_baseline(monkeypatch):
    """#2737: memory hit with no numeric score uses conservative baseline (weak)."""
    answer = MemoryAnswer(
        text="answer", backend="mock", degraded=False, detail="",
        generated_at=datetime.now(timezone.utc),
    )

    class FakeMemory:
        def ask(self, *args, **kwargs):
            return answer

        def search(self, *args, **kwargs):
            return {"items": [{"entry_id": "m1", "content": "decision"}]}

    class FakeSearch:
        def search(self, *args, **kwargs):
            return SearchResult(
                results=[], total_count=0, page=1, limit=5, query="q",
                mode_used="keyword", no_reliable_match=True, min_score_applied=0.4,
            )

    import application.memory_entry_service as mes
    import application.search_service as ss

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeMemory())
    monkeypatch.setattr(ss, "SearchService", lambda: FakeSearch())

    result = evidence_ask_service.compose_evidence_answer(
        SimpleNamespace(), query="q", workspace_id=str(uuid4())
    )
    assert result["no_evidence"] is False
    assert result["confidence"] == 0.35
    assert result["no_reliable_evidence"] is True


def test_compose_evidence_scored_memory_can_be_reliable(monkeypatch):
    """#2737: explicit memory score is used deterministically."""
    answer = MemoryAnswer(
        text="answer", backend="mock", degraded=False, detail="",
        generated_at=datetime.now(timezone.utc),
    )

    class FakeMemory:
        def ask(self, *args, **kwargs):
            return answer

        def search(self, *args, **kwargs):
            return {"items": [{"entry_id": "m1", "content": "decision", "score": 0.82}]}

    class FakeSearch:
        def search(self, *args, **kwargs):
            return SearchResult(
                results=[], total_count=0, page=1, limit=5, query="q",
                mode_used="keyword", no_reliable_match=True, min_score_applied=0.4,
            )

    import application.memory_entry_service as mes
    import application.search_service as ss

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeMemory())
    monkeypatch.setattr(ss, "SearchService", lambda: FakeSearch())

    result = evidence_ask_service.compose_evidence_answer(
        SimpleNamespace(), query="q", workspace_id=str(uuid4())
    )
    assert result["no_evidence"] is False
    assert result["confidence"] == 0.82
    assert result["no_reliable_evidence"] is False
