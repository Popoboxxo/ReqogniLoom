from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from application import memory_entry_service as mes


def test_memory_search_exposes_threshold_contract(monkeypatch):
    svc = mes.MemoryEntryService()
    ctx = SimpleNamespace(tenant_id=uuid4(), user_id=uuid4())
    monkeypatch.setattr(mes, "_tenant_context", lambda tenant_id: __import__("contextlib").nullcontext())
    monkeypatch.setattr(mes.MemoryEntryService, "_assert_can_read_scope", lambda *a, **k: None)
    monkeypatch.setattr(mes, "get_memory_backend", lambda: SimpleNamespace(query_source_supported=lambda s: True, query=lambda *a, **k: []))
    monkeypatch.setattr(mes, "resolve_search_min_score", lambda ctx, workspace_id=None, min_score=None: 0.4 if min_score is None else min_score)
    monkeypatch.setattr(mes, "is_degraded", lambda: False)
    monkeypatch.setattr(mes, "envelope", lambda: {"backend":"pgvector","ok":True,"degraded":False,"detail":""})

    result = svc.search(ctx, query="zzzz", workspace_id=str(uuid4()), min_score=None)
    assert result["min_score"] == 0.4
    assert result["min_score_applied"] == 0.4
    assert result["no_reliable_match"] is True
