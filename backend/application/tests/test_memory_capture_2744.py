from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from memory import capture as memory_capture


def _ctx(*, workspace_id=None):
    return SimpleNamespace(
        user_id=str(uuid4()),
        tenant_id=str(uuid4()),
        workspace_id=workspace_id,
    )


def test_capture_decision_idempotent_for_trace_link(monkeypatch):
    writes = []
    seen: set[tuple[UUID, str]] = set()
    import application.memory_entry_service as mes

    monkeypatch.setattr(
        mes,
        "MemoryEntryService",
        lambda: SimpleNamespace(write=lambda ctx, **kw: writes.append(kw)),
    )

    def _already_captured(ctx, eid, **kw):
        key = (eid, kw.get("scope"))
        if key in seen:
            return True
        seen.add(key)
        return False

    monkeypatch.setattr(memory_capture, "_already_captured", _already_captured)
    ctx = _ctx()
    kw = dict(
        workspace_id=uuid4(),
        artifact_id=uuid4(),
        artifact_type="TraceLink",
        action="link_created",
        title="satisfies",
        status="active",
        extra="target=x",
    )

    memory_capture.capture_decision(ctx, **kw)
    assert len(writes) == 2  # artifact + workspace scope
    assert {w["scope"] for w in writes} == {"artifact", "workspace"}
    assert all(w["source_event_id"] == writes[0]["source_event_id"] for w in writes)

    # replay: same inputs => same deterministic event id => no duplicate writes
    memory_capture.capture_decision(ctx, **kw)
    assert len(writes) == 2


def test_capture_decision_event_id_is_deterministic():
    key = "TraceLink:abc:link_deleted:deleted:actor::"
    assert memory_capture._event_id(key) == memory_capture._event_id(key)
    assert memory_capture._event_id(key) != memory_capture._event_id(key + "x")


@pytest.mark.django_db
def test_create_trace_link_capture_workspace_propagation(monkeypatch):
    from application.trace_link_service import TraceLinkService

    captured: list[dict] = []
    monkeypatch.setattr(
        memory_capture, "capture_decision", lambda ctx, **kw: captured.append(kw)
    )

    svc = TraceLinkService()
    ws_id = uuid4()
    source_artifact = SimpleNamespace(
        id=uuid4(),
        workspace_id=ws_id,
        artifact_type="Requirement",
        lifecycle_status="active",
    )
    target_artifact = SimpleNamespace(
        id=uuid4(),
        workspace_id=ws_id,
        artifact_type="ArchitectureElement",
        lifecycle_status="active",
    )
    result = SimpleNamespace(id=uuid4(), tenant_id=uuid4())
    ctx = _ctx(workspace_id=None)

    monkeypatch.setattr(svc, "_set_tenant_context", lambda _ctx: None)
    monkeypatch.setattr(
        svc,
        "_resolve_trace_link_endpoints",
        lambda s, t: (source_artifact.id, source_artifact, target_artifact.id, target_artifact),
    )
    monkeypatch.setattr(svc, "_validate_new_trace_link", lambda *a, **k: None)
    monkeypatch.setattr(svc, "_persist_trace_link", lambda *a, **k: result)
    monkeypatch.setattr(svc, "_stamp_proposed_trace_link", lambda *a, **k: None)
    monkeypatch.setattr(
        "application.trace_link_service.enqueue_rows_after_commit", lambda *a, **k: None
    )
    monkeypatch.setattr(svc, "_record_trace_link_created", lambda **k: None)

    out = svc.create_trace_link(source_artifact.id, target_artifact.id, "satisfies", ctx)

    assert out is result
    assert len(captured) == 1
    assert captured[0]["workspace_id"] == ws_id
    assert captured[0]["artifact_id"] == source_artifact.id
    assert captured[0]["action"] == "link_created"
    assert captured[0]["status"] == "active"
    assert captured[0]["artifact_type"] == "TraceLink"


@pytest.mark.django_db
def test_delete_trace_link_capture_workspace_propagation(monkeypatch):
    from application.trace_link_service import TraceLinkService

    captured: list[dict] = []
    monkeypatch.setattr(
        memory_capture, "capture_decision", lambda ctx, **kw: captured.append(kw)
    )

    svc = TraceLinkService()
    ws_id = uuid4()
    link_id = uuid4()
    row = {
        "source_id": uuid4(),
        "target_id": uuid4(),
        "link_type": "satisfies",
        "proposed_by_id": None,
        "proposed_at": None,
        "source__workspace_id": ws_id,
    }
    ctx = SimpleNamespace(
        user_id=str(uuid4()),
        tenant_id=str(uuid4()),
        workspace_id=None,
        actor_type="human",
    )

    class FakeQS:
        def filter(self, **kw):
            return self

        def values(self, *a):
            return self

        def first(self):
            return row

        def count(self):
            return 0

        def delete(self):
            return (0, {})

    monkeypatch.setattr(svc, "_set_tenant_context", lambda _ctx: None)
    monkeypatch.setattr(
        "traceability.trace_link_manager.TraceLinkManager",
        lambda: SimpleNamespace(delete=lambda lid: None),
    )
    monkeypatch.setattr("persistence.models.TraceLink", SimpleNamespace(objects=FakeQS()))
    monkeypatch.setattr("persistence.models.InlineAnchor", SimpleNamespace(objects=FakeQS()))
    monkeypatch.setattr("traceability.services._notify_link_hook", lambda *a, **k: None)

    svc.delete_trace_link(link_id, ctx)

    assert len(captured) == 1
    assert captured[0]["workspace_id"] == ws_id
    assert captured[0]["artifact_id"] == row["source_id"]
    assert captured[0]["action"] == "link_deleted"
    assert captured[0]["status"] == "deleted"
    assert captured[0]["title"] == "satisfies"


@pytest.mark.django_db
def test_discard_proposed_link_capture_workspace_propagation(monkeypatch):
    from application.trace_link_service import TraceLinkService

    captured: list[dict] = []
    monkeypatch.setattr(
        memory_capture, "capture_decision", lambda ctx, **kw: captured.append(kw)
    )

    svc = TraceLinkService()
    ws_id = uuid4()
    source_id = uuid4()
    target_id = uuid4()
    link_id = uuid4()
    link = SimpleNamespace(
        id=link_id,
        source_id=source_id,
        target_id=target_id,
        link_type="satisfies",
        is_proposal=True,
    )
    ctx = SimpleNamespace(
        user_id=str(uuid4()),
        tenant_id=str(uuid4()),
        workspace_id=None,
        actor_type="human",
    )

    class FakeLinkQS:
        def filter(self, **kw):
            return self

        def first(self):
            return link

    class FakeArtifactQS:
        def filter(self, **kw):
            return self

        def values_list(self, *a, **k):
            return self

        def first(self):
            return ws_id

    monkeypatch.setattr(svc, "_set_tenant_context", lambda _ctx: None)
    monkeypatch.setattr(svc, "_audit", lambda **k: None)
    monkeypatch.setattr(
        "traceability.trace_link_manager.TraceLinkManager",
        lambda: SimpleNamespace(delete=lambda lid: None),
    )
    monkeypatch.setattr("persistence.models.TraceLink", SimpleNamespace(objects=FakeLinkQS()))
    monkeypatch.setattr("persistence.models.Artifact", SimpleNamespace(objects=FakeArtifactQS()))
    monkeypatch.setattr("traceability.services._notify_link_hook", lambda *a, **k: None)

    svc.discard_proposed_link(link_id, ctx)

    assert len(captured) == 1
    assert captured[0]["workspace_id"] == ws_id
    assert captured[0]["artifact_id"] == source_id
    assert captured[0]["action"] == "link_deleted"
    assert captured[0]["status"] == "deleted"
