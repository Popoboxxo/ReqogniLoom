"""Writable-field adapters of the artifact update seam.

Pins the adapter contract that the seam relies on: an adapter forwards exactly
the fields the caller sent, never a placeholder for an omitted one (H-34).
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

from application.artifact_update_adapters import ARTIFACT_UPDATE_ADAPTERS


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())


def _fake_goal_service(monkeypatch, calls: list[dict]) -> None:
    class FakeGoalService:
        def get(self, goal_id, ctx):
            return SimpleNamespace(id=goal_id, version=3)

        def update(self, goal_id, ctx, **kwargs):
            calls.append(kwargs)
            return {"id": str(goal_id)}

    monkeypatch.setattr("application.goal_service.GoalService", FakeGoalService)


def test_goal_adapter_forwards_only_the_sent_field(monkeypatch):
    """A title-only update must not forward ``description=None`` (H-34)."""
    calls: list[dict] = []
    _fake_goal_service(monkeypatch, calls)

    goal_id = uuid.uuid4()
    entity_id, version = ARTIFACT_UPDATE_ADAPTERS["Goal"].update(
        _ctx(), goal_id, {"title": "New title"}, None, None
    )

    assert entity_id == goal_id
    assert version == 3
    assert calls == [{"title": "New title"}]


def test_goal_adapter_forwards_every_sent_field(monkeypatch):
    calls: list[dict] = []
    _fake_goal_service(monkeypatch, calls)

    ARTIFACT_UPDATE_ADAPTERS["Goal"].update(
        _ctx(),
        uuid.uuid4(),
        {"title": "New title", "description": "New description"},
        None,
        None,
    )

    assert calls == [{"title": "New title", "description": "New description"}]
