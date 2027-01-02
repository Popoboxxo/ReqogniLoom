from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID, uuid4

from memory import capture as memory_capture


def _ctx():
    return SimpleNamespace(user_id=str(uuid4()), tenant_id=str(uuid4()), actor_type="user", agent_label=None)


def test_outdate_captures_rejection_reason_and_alternatives(monkeypatch):
    """#2743: review.reject uses workflow.services.outdate() escape hatch; the
    rejection reason and alternatives must be captured into artifact-scoped memory."""
    from workflow import services as wf
    from application.base import ServiceBase

    captured = []

    def fake_capture(ctx, **kw):
        captured.append(kw)

    monkeypatch.setattr(memory_capture, "capture_decision", fake_capture)

    ws_id = uuid4()
    item_id = uuid4()
    artifact_id = uuid4()
    ctx = _ctx()

    # Minimal state row
    state = SimpleNamespace(current_state="in_review")

    monkeypatch.setattr(wf, "_get_lifecycle", lambda: SimpleNamespace(
        get_item_state=lambda *a, **k: state,
    ))
    monkeypatch.setattr(wf, "_item_artifact_id", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_artifact_id_for", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_set_lifecycle_status", lambda *a, **k: None)
    monkeypatch.setattr(wf, "_run_transition_hook", lambda *a, **k: None)
    monkeypatch.setattr(wf, "assert_agent_may_not_remove_proposal", lambda *a, **k: None)
    monkeypatch.setattr(wf.transaction, "atomic", lambda: nullcontext())
    monkeypatch.setattr(ServiceBase, "_assert_item_write_permission", staticmethod(lambda *a, **k: None))

    # Artifact/entity lookups
    art = SimpleNamespace(custom_fields={"alternatives": "GraphQL rejected: overkill"})
    entity = SimpleNamespace(title="ADR: Use REST", alternatives=None)

    class FakeQS:
        def __init__(self, obj):
            self.obj = obj
        def filter(self, **kw):
            return self
        def only(self, *a):
            return self
        def first(self):
            return self.obj

    from persistence import models as pmodels
    monkeypatch.setattr(pmodels.Artifact, "objects", FakeQS(art))

    # model_for used inside outdate; patch the name in workflow.services
    monkeypatch.setattr(wf, "model_for", lambda t: SimpleNamespace(objects=FakeQS(entity)))

    result = wf.outdate(item_id, "Adr", ws_id, ctx, reason="Not feasible because of latency")

    assert result.new_state == wf.OUTDATED_STATUS
    assert len(captured) == 1
    c = captured[0]
    assert c["workspace_id"] == ws_id
    assert c["artifact_id"] == artifact_id
    assert c["artifact_type"] == "Adr"
    assert c["action"] == "outdated"
    assert c["rationale"] == "Not feasible because of latency"
    assert c["status"] == wf.OUTDATED_STATUS
    assert "GraphQL rejected: overkill" in c["alternatives"]
    assert c["title"] == "ADR: Use REST"
    assert c["extra"] == "from=in_review"


def test_outdate_capture_is_best_effort(monkeypatch):
    from workflow import services as wf
    from application.base import ServiceBase

    ws_id = uuid4()
    item_id = uuid4()
    artifact_id = uuid4()
    ctx = _ctx()
    state = SimpleNamespace(current_state="draft")

    monkeypatch.setattr(wf, "_get_lifecycle", lambda: SimpleNamespace(get_item_state=lambda *a, **k: state))
    monkeypatch.setattr(wf, "_item_artifact_id", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_artifact_id_for", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_set_lifecycle_status", lambda *a, **k: None)
    monkeypatch.setattr(wf, "_run_transition_hook", lambda *a, **k: None)
    monkeypatch.setattr(wf, "assert_agent_may_not_remove_proposal", lambda *a, **k: None)
    monkeypatch.setattr(wf.transaction, "atomic", lambda: nullcontext())
    monkeypatch.setattr(ServiceBase, "_assert_item_write_permission", staticmethod(lambda *a, **k: None))

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(memory_capture, "capture_decision", boom)

    # Should not raise even if capture fails
    result = wf.outdate(item_id, "Requirement", ws_id, ctx, reason="nope")
    assert result.new_state == wf.OUTDATED_STATUS


def test_outdate_replay_does_not_duplicate_memory(monkeypatch):
    """#2743: replay/idempotent outdate keeps memory capture deduped."""
    from workflow import services as wf
    from application.base import ServiceBase
    import application.memory_entry_service as mes

    writes = []
    seen = set()
    monkeypatch.setattr(mes, "MemoryEntryService", lambda: SimpleNamespace(write=lambda ctx, **kw: writes.append(kw)))
    monkeypatch.setattr(
        memory_capture,
        "_already_captured",
        lambda ctx, eid, **kw: (eid, kw.get("scope")) in seen or (seen.add((eid, kw.get("scope"))) and False),
    )

    ws_id = uuid4()
    item_id = uuid4()
    artifact_id = uuid4()
    ctx = _ctx()
    state = SimpleNamespace(current_state="in_review")
    art = SimpleNamespace(custom_fields={"alternatives": "Option B rejected"})
    entity = SimpleNamespace(title="X", alternatives=None)

    class FakeQS:
        def __init__(self, obj):
            self.obj = obj
        def filter(self, **kw):
            return self
        def only(self, *a):
            return self
        def first(self):
            return self.obj

    from persistence import models as pmodels
    monkeypatch.setattr(pmodels.Artifact, "objects", FakeQS(art))
    monkeypatch.setattr(wf, "model_for", lambda t: SimpleNamespace(objects=FakeQS(entity)))
    monkeypatch.setattr(wf, "_get_lifecycle", lambda: SimpleNamespace(get_item_state=lambda *a, **k: state))
    monkeypatch.setattr(wf, "_item_artifact_id", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_artifact_id_for", lambda *a, **k: artifact_id)
    monkeypatch.setattr(wf, "_set_lifecycle_status", lambda *a, **k: None)
    monkeypatch.setattr(wf, "_run_transition_hook", lambda *a, **k: None)
    monkeypatch.setattr(wf, "assert_agent_may_not_remove_proposal", lambda *a, **k: None)
    monkeypatch.setattr(wf.transaction, "atomic", lambda: nullcontext())
    monkeypatch.setattr(ServiceBase, "_assert_item_write_permission", staticmethod(lambda *a, **k: None))

    wf.outdate(item_id, "Adr", ws_id, ctx, reason="security risk")
    assert len(writes) == 2  # artifact + workspace
    assert "security risk" in writes[0]["content"]
    assert str(artifact_id) in writes[0]["content"]
    assert "Option B rejected" in writes[0]["content"]

    wf.outdate(item_id, "Adr", ws_id, ctx, reason="security risk")
    assert len(writes) == 2  # no duplicates on replay
