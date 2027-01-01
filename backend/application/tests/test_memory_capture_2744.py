from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from memory import capture as memory_capture


def test_capture_decision_idempotent_for_trace_link(monkeypatch):
    writes = []
    seen = set()
    import application.memory_entry_service as mes

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: SimpleNamespace(write=lambda ctx, **kw: writes.append(kw)))
    monkeypatch.setattr(memory_capture, "_already_captured", lambda ctx, eid, **kw: (eid, kw.get("scope")) in seen or (seen.add((eid, kw.get("scope"))) and False))
    ctx = SimpleNamespace(user_id=str(uuid4()), tenant_id=str(uuid4()))
    kw = dict(workspace_id=uuid4(), artifact_id=uuid4(), artifact_type="TraceLink", action="link_created", title="satisfies", status="active", extra="target=x")
    memory_capture.capture_decision(ctx, **kw)
    assert len(writes) == 2
    memory_capture.capture_decision(ctx, **kw)
    assert len(writes) == 2
