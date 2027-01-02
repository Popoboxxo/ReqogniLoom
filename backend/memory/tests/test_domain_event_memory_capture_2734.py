"""Issue #2734: event-driven domain capture into memory entries.

Covers the projector's synchronous capture path and the ``source_event_id``
idempotency key added to ``memory.capture.capture_decision``. All tests use
doubles only (fake ``MemoryEntryService.write``, in-memory ``_already_captured``
and a no-op ``_tenant_context``), so no database is required.
"""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from application.event_bus import DomainEvent
from memory import capture as memory_capture
import memory.projector as projector_module
from memory.projector import MemoryProjector


@pytest.fixture
def writes(monkeypatch):
    """Record memory writes and emulate the ``_already_captured`` check."""
    recorded: list[dict] = []
    seen: set[tuple[UUID, str, object]] = set()

    import application.memory_entry_service as mes

    monkeypatch.setattr(
        mes,
        "MemoryEntryService",
        lambda: SimpleNamespace(write=lambda ctx, **kw: recorded.append({"ctx": ctx, **kw})),
    )

    def _already_captured(ctx, event_id, *, scope, workspace_id, artifact_id):
        owner = artifact_id if scope == "artifact" else workspace_id
        key = (event_id, scope, owner)
        if key in seen:
            return True
        seen.add(key)
        return False

    monkeypatch.setattr(memory_capture, "_already_captured", _already_captured)
    return recorded


@pytest.fixture
def projector_env(monkeypatch):
    """Neutralise tenant context, settings lookup and outbox dedup cache."""
    monkeypatch.setattr(
        projector_module, "_tenant_context", lambda tenant_id: nullcontext()
    )
    monkeypatch.setattr(
        projector_module, "subscriber_already_processed", lambda ns, eid: False
    )
    monkeypatch.setattr(
        projector_module, "mark_subscriber_processed", lambda ns, eid: True
    )
    monkeypatch.setattr(
        MemoryProjector,
        "_is_workspace_memory_enabled",
        staticmethod(lambda workspace_id: True),
    )
    # No DB in this suite: treat every parsed candidate id as a real Artifact.
    monkeypatch.setattr(
        MemoryProjector,
        "_artifact_exists",
        staticmethod(lambda artifact_id: True),
    )
    return MemoryProjector()


def _requirement_event(*, event_id=None, tenant_id=None, workspace_id=None, user_id=None, artifact_id=None, title="Login works"):
    return DomainEvent(
        event_type="RequirementCreated",
        entity_id=uuid4(),
        workspace_id=workspace_id or uuid4(),
        event_id=event_id or uuid4(),
        payload={
            "title": title,
            "artifact_id": str(artifact_id or uuid4()),
            "user_id": str(user_id or uuid4()),
            "tenant_id": str(tenant_id or uuid4()),
        },
    )


def test_key_event_creates_artifact_and_workspace_entries_with_event_id(projector_env, writes):
    event = _requirement_event()
    projector_env.handle_event(event)

    assert len(writes) == 2
    scopes = {w["scope"] for w in writes}
    assert scopes == {"artifact", "workspace"}
    artifact_write = next(w for w in writes if w["scope"] == "artifact")
    workspace_write = next(w for w in writes if w["scope"] == "workspace")
    assert artifact_write["source_event_id"] == event.event_id
    assert workspace_write["source_event_id"] == event.event_id
    assert artifact_write["artifact_id"] == UUID(event.payload["artifact_id"])
    assert workspace_write["artifact_id"] is None
    assert artifact_write["workspace_id"] == event.workspace_id
    assert "Requirement created: Login works" in artifact_write["content"]
    assert f"entity_id={event.entity_id}" in artifact_write["content"]
    assert str(artifact_write["ctx"].user_id) == event.payload["user_id"]


def test_replay_of_same_event_id_does_not_duplicate(projector_env, writes):
    event = _requirement_event()
    projector_env.handle_event(event)
    projector_env.handle_event(event)  # replay of the same outbox event

    assert len(writes) == 2  # artifact + workspace, once


def test_distinct_event_ids_with_identical_content_both_capture(projector_env, writes):
    workspace_id, user_id, tenant_id, artifact_id = (uuid4() for _ in range(4))
    first = _requirement_event(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        user_id=user_id,
        artifact_id=artifact_id,
    )
    second = _requirement_event(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        user_id=user_id,
        artifact_id=artifact_id,
    )
    assert first.event_id != second.event_id

    projector_env.handle_event(first)
    projector_env.handle_event(second)

    assert len(writes) == 4
    event_ids = {w["source_event_id"] for w in writes}
    assert event_ids == {first.event_id, second.event_id}


def test_trace_link_event_captures_source_artifact(projector_env, writes):
    source_id, target_id = uuid4(), uuid4()
    event = DomainEvent(
        event_type="TraceLinkCreated",
        entity_id=uuid4(),
        workspace_id=uuid4(),
        payload={
            "source_artifact_id": str(source_id),
            "target_artifact_id": str(target_id),
            "user_id": str(uuid4()),
            "tenant_id": str(uuid4()),
        },
    )
    projector_env.handle_event(event)

    assert len(writes) == 2
    artifact_write = next(w for w in writes if w["scope"] == "artifact")
    assert artifact_write["artifact_id"] == source_id
    assert "TraceLink created" in artifact_write["content"]
    assert f"target_artifact_id={target_id}" in artifact_write["content"]


def test_disabled_workspace_skips_capture(monkeypatch, projector_env, writes):
    monkeypatch.setattr(
        MemoryProjector,
        "_is_workspace_memory_enabled",
        staticmethod(lambda workspace_id: False),
    )
    projector_env.handle_event(_requirement_event())

    assert writes == []


def test_workspace_transitioned_event_captured(projector_env, writes):
    event = DomainEvent(
        event_type="WorkflowTransitioned",
        entity_id=uuid4(),
        workspace_id=uuid4(),
        payload={
            "item_type": "Requirement",
            "previous_state": "draft",
            "new_state": "approved",
            "artifact_id": str(uuid4()),
            "user_id": str(uuid4()),
            "tenant_id": str(uuid4()),
        },
    )
    projector_env.handle_event(event)

    assert len(writes) == 2
    artifact_write = next(w for w in writes if w["scope"] == "artifact")
    assert "Requirement transitioned" in artifact_write["content"]
    assert "status=approved" in artifact_write["content"]
    assert "previous_state=draft" in artifact_write["content"]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        ["not", "a", "dict"],
        {"artifact_id": object(), "user_id": "not-a-uuid", "tenant_id": str(uuid4())},
        {"artifact_id": "bad-uuid", "user_id": str(uuid4())},  # missing tenant
        {"title": 123, "user_id": None, "tenant_id": object()},
    ],
)
def test_malformed_payload_never_raises(monkeypatch, projector_env, writes, payload):
    # Keep the actor fallback off the database for this no-DB test.
    monkeypatch.setattr(
        MemoryProjector, "_resolve_capture_actor", staticmethod(lambda workspace_id: None)
    )
    event = DomainEvent(
        event_type="RequirementCreated",
        entity_id=uuid4(),
        workspace_id=uuid4(),
        payload=payload,
    )
    projector_env.handle_event(event)  # must not raise
    assert writes == []


def test_capture_decision_source_event_id_backward_compatible():
    """Explicit ``source_event_id`` overrides the content-hash key; omitting it
    keeps the previous deterministic content key."""
    ctx = SimpleNamespace(user_id=str(uuid4()), tenant_id=str(uuid4()))
    event_id = uuid4()
    assert memory_capture._normalize_source_event_id(event_id) == event_id
    assert memory_capture._normalize_source_event_id(str(event_id)) == event_id
    assert memory_capture._normalize_source_event_id("custom-id") == (
        memory_capture._event_id("custom-id")
    )
    assert memory_capture._normalize_source_event_id(None) is None
