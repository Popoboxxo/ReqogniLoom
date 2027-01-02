from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from memory import capture as memory_capture


def test_capture_decision_is_deterministic_and_idempotent(monkeypatch):
    writes = []
    seen = set()

    class FakeService:
        def write(self, ctx, **kwargs):
            writes.append(kwargs)

    import application.memory_entry_service as mes

    monkeypatch.setattr(mes, "MemoryEntryService", lambda: FakeService())
    monkeypatch.setattr(
        memory_capture,
        "_already_captured",
        lambda ctx, eid, **kw: (eid, kw.get("scope")) in seen or (seen.add((eid, kw.get("scope"))) and False),
    )
    ctx = SimpleNamespace(user_id=str(uuid4()), tenant_id=str(uuid4()))
    kwargs = dict(
        workspace_id=uuid4(),
        artifact_id=uuid4(),
        artifact_type="Adr",
        action="transition",
        title="Use REST",
        rationale="simpler",
        status="rejected",
        alternatives="GraphQL rejected: overkill",
    )
    memory_capture.capture_decision(ctx, **kwargs)
    assert len(writes) == 2
    assert "alternatives=GraphQL rejected: overkill" in writes[0]["content"]
    assert writes[0]["source_event_id"] == writes[1]["source_event_id"]
    memory_capture.capture_decision(ctx, **kwargs)
    assert len(writes) == 2

    seen.clear()
    memory_capture.capture_decision(ctx, **kwargs)
    assert len(writes) == 4
