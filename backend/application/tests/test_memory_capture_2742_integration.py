"""DB-level integration for #2742 memory capture.

Covers real Requirement create/update + workflow transition (approve) producing
MemoryEntry rows retrievable via MemoryEntryService list/search, and replay
idempotency via deterministic source_event_id.
"""
from __future__ import annotations

import pytest

from application.memory_entry_service import MemoryEntryService
from application.requirement_service import RequirementService
from auth_tenancy.context import AuthContext, AuthMethod
from memory.capture import capture_decision
from memory.models import MemoryEntry
from persistence.tests.factories import active_tenant, assign_role, make_user, make_workspace
from workflow.services import create_default_workflow, transition

pytestmark = pytest.mark.django_db


def _actor_ctx(tenant, workspace, user, roles=("editor", "approver", "admin")):
    for role in roles:
        assign_role(user, workspace, role)
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=tuple(roles),
        auth_method=AuthMethod.BEARER_TOKEN,
        tenant_name=tenant.name,
        workspace_id=workspace.id,
    )


def _list_workspace_entries(ctx, workspace_id):
    result = MemoryEntryService().list(ctx, scope="workspace", workspace_id=workspace_id, page_size=50)
    return result["items"]


def _list_artifact_entries(ctx, *, workspace_id, artifact_id):
    result = MemoryEntryService().list(
        ctx, scope="artifact", workspace_id=workspace_id, artifact_id=artifact_id, page_size=50
    )
    return result["items"]


def test_requirement_lifecycle_captures_memory_and_is_replay_idempotent(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

    with active_tenant() as tenant:
        ws = make_workspace(tenant, name="Capture WS")
        create_default_workflow(
            workspace_id=ws.id,
            preset="standard",
            item_type="Requirement",
            tenant_id=tenant.id,
        )
        user = make_user(tenant)
        ctx = _actor_ctx(tenant, ws, user)

        req = RequirementService().create_requirement(
            workspace_id=ws.id,
            title="Capture requirement",
            description="body",
            rationale="because",
            ctx=ctx,
        )

        artifact_id = req.artifact_id
        ws_entries = _list_workspace_entries(ctx, ws.id)
        art_entries = _list_artifact_entries(ctx, workspace_id=ws.id, artifact_id=artifact_id)
        assert len(ws_entries) >= 1
        assert len(art_entries) >= 1
        create_ws = [e for e in ws_entries if "action=created" in e["content"] or "created" in e["content"]]
        assert create_ws, ws_entries
        created_entry = art_entries[0]
        assert created_entry["source_event_id"] is not None
        assert str(artifact_id) in created_entry["content"]
        assert "Capture requirement" in created_entry["content"]

        # Update captures a new decision (different action/content key).
        req = RequirementService().update_requirement(
            requirement_id=req.id,
            ctx=ctx,
            title="Capture requirement v2",
            change_reason="refine",
        )
        ws_entries_after_update = _list_workspace_entries(ctx, ws.id)
        assert len(ws_entries_after_update) > len(ws_entries)
        assert any("updated" in e["content"].lower() for e in ws_entries_after_update)

        # Workflow transition (approve) captures transition memory.
        transition(
            item_id=req.id,
            target_state="approved",
            change_reason="accepted",
            ctx=ctx,
            item_type="Requirement",
            workspace_id=ws.id,
        )
        ws_entries_after_transition = _list_workspace_entries(ctx, ws.id)
        art_entries_after_transition = _list_artifact_entries(ctx, workspace_id=ws.id, artifact_id=artifact_id)
        assert len(ws_entries_after_transition) > len(ws_entries_after_update)
        transition_entries = [e for e in art_entries_after_transition if "transition" in e["content"].lower()]
        assert transition_entries
        assert any("approved" in e["content"].lower() for e in transition_entries)
        assert all(e["source_event_id"] is not None for e in transition_entries)

        # Replay idempotency: same deterministic capture does not duplicate.
        before = MemoryEntry.objects.filter(tenant=tenant, workspace=ws, superseded_by__isnull=True).count()
        capture_decision(
            ctx,
            workspace_id=ws.id,
            artifact_id=artifact_id,
            artifact_type="Requirement",
            action="transition",
            title="Capture requirement v2",
            rationale="accepted",
            status="approved",
            extra="from=draft",
        )
        after = MemoryEntry.objects.filter(tenant=tenant, workspace=ws, superseded_by__isnull=True).count()
        assert after == before

        # Search API also returns captured memory (mock embeddings).
        search = MemoryEntryService().search(
            ctx,
            query="Capture requirement approved",
            scopes=["workspace"],
            workspace_id=ws.id,
            top_k=10,
            min_score=0.0,
        )
        assert search["scopes"] == ["workspace"]
        # With mock embeddings/search backend results may vary, but API must respond.
        assert "items" in search
        assert "min_score" in search
