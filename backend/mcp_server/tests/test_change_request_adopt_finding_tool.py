"""MCP parity of ``change_request.adopt_finding`` (S5.6 / AC-27, narrowed).

Spec 2026-11-28 §4.6 / AC-27: of the four human-facing change-impact writes,
only ``adopt_finding`` is agent-usable (Editor+ via ``_assert_write``; no
human-session gate). The other three (finding/chain disposition, truncation
waiver) demand an interactive bearer session and stay REST-only, so they are
deliberately *not* MCP tools.

This module drives the **real** :class:`~mcp_server.tool_registry.ToolRegistry`
via ``dispatch_request`` — the surface an agent actually gets — so the RBAC gate,
the ``_TOOL_TARGETS`` workspace resolution and the error-code mapping are all
exercised, not just the handler. It pins the durability contract:

* re-adopt is idempotent (``created=false``, no second row),
* a contradicting ``remove`` row is ``CONFLICT`` (never ``VALIDATION_ERROR``),
* a frozen change set is ``CHANGE_SET_FROZEN``,
* a foreign-workspace Change Request fails the role gate with
  ``PERMISSION_DENIED`` (proving the ``_TOOL_TARGETS`` entry).
"""
from __future__ import annotations

import uuid

import pytest
from django.utils import timezone

from mcp_server.management.commands.export_tool_manifest import build_manifest
from mcp_server.tool_registry import ToolRegistry, _READ_ONLY_TOOL_NAMES
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    Artifact,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Workspace,
)
from workflow.lifecycle_manager import StateLifecycleManager
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

_TOOL = "change_request.adopt_finding"


# ---------------------------------------------------------------------------
# Real-dispatch helper
# ---------------------------------------------------------------------------


def _dispatch(params: dict, api_key: str):
    """Run one call through a fully real (unmocked) ToolRegistry."""
    return ToolRegistry().dispatch_request(
        tool_name=_TOOL, params=params, api_key=api_key
    )


# ---------------------------------------------------------------------------
# Seed helpers (tenant-scoped rows need an active TenantContext)
# ---------------------------------------------------------------------------


def _cr_with_finding(tenant, workspace) -> tuple[ChangeRequest, ChangeImpactFinding]:
    """A draft CR, a completed run and one finding for an unattached artifact."""
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        cr = ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title="MCP adopt CR",
            change_reason="mcp adopt test",
        )
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
            gate_eligible=True,
        )
        finding = ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(artifact.id),
            entity_type="Requirement",
            hop_distance=1,
            weight="0.8000",
            severity="blocking",
            origin="deterministic",
            via_link_types=["verifies"],
        )
    finally:
        clear_request_tenant()
    return cr, finding


def _force_state(tenant, workspace, cr: ChangeRequest, state: str) -> None:
    """Advance a raw-created CR to *state* (mirrors the REST test helper)."""
    set_request_tenant(tenant.id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
        StateLifecycleManager().ensure_item_state(
            cr.id, "ChangeRequest", workspace.id, state
        )
        WorkflowItemState.objects.filter(
            item_id=cr.id, item_type="ChangeRequest"
        ).update(current_state=state)
    finally:
        clear_request_tenant()


def _affected_item_count(tenant, cr: ChangeRequest) -> int:
    set_request_tenant(tenant.id)
    try:
        return ChangeRequestAffectedItem.objects.filter(change_request_id=cr.id).count()
    finally:
        clear_request_tenant()


# ---------------------------------------------------------------------------
# Registration / classification
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_it_is_published_and_a_write_tool(self) -> None:
        names = {tool["name"] for tool in build_manifest()["tools"]}
        assert _TOOL in names
        assert _TOOL not in _READ_ONLY_TOOL_NAMES
        assert ToolRegistry()._is_write_tool(_TOOL) is True

    def test_schema_matches_the_rest_adopt_surface(self) -> None:
        schemas = {
            schema["name"]: schema for schema in ToolRegistry().all_tool_schemas()
        }
        schema = schemas[_TOOL]
        assert set(schema["inputSchema"]["properties"]) == {
            "change_request_id",
            "finding_id",
            "expected_version",
        }
        assert set(schema["inputSchema"]["required"]) == {
            "change_request_id",
            "finding_id",
        }


# ---------------------------------------------------------------------------
# Success + durability (REST parity)
# ---------------------------------------------------------------------------


class TestAdopt:
    def test_editor_adopts_and_re_adopt_is_idempotent(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        cr, finding = _cr_with_finding(e2e_tenant, e2e_workspace)
        params = {
            "change_request_id": str(cr.id),
            "finding_id": str(finding.id),
        }

        first = _dispatch(params, e2e_api_key_member)
        assert first.success is True, first.message
        assert first.data["created"] is True
        assert first.data["affected_item"]["origin"] == "analysis"
        assert first.data["affected_item"]["change_action"] == "modify"
        # The REST DTO field set, exactly (see _affected_item_dto).
        assert set(first.data["affected_item"]) == {
            "id",
            "item_id",
            "entity_type",
            "change_action",
            "origin",
            "version_before",
            "state_before",
            "rationale",
            "removed_reason",
            "version",
        }

        second = _dispatch(params, e2e_api_key_member)
        assert second.success is True, second.message
        assert second.data["created"] is False
        assert second.data["affected_item"]["id"] == first.data["affected_item"]["id"]
        # No second row: the upsert is keyed on (change_request, item_id).
        assert _affected_item_count(e2e_tenant, cr) == 1

    def test_viewer_is_denied(
        self, e2e_tenant, e2e_workspace, e2e_api_key_viewer, e2e_userrole_viewer
    ) -> None:
        cr, finding = _cr_with_finding(e2e_tenant, e2e_workspace)

        result = _dispatch(
            {"change_request_id": str(cr.id), "finding_id": str(finding.id)},
            e2e_api_key_viewer,
        )

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        assert _affected_item_count(e2e_tenant, cr) == 0

    def test_stale_expected_version_is_conflict(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        cr, finding = _cr_with_finding(e2e_tenant, e2e_workspace)

        result = _dispatch(
            {
                "change_request_id": str(cr.id),
                "finding_id": str(finding.id),
                "expected_version": cr.version + 99,
            },
            e2e_api_key_member,
        )

        assert result.success is False
        assert result.error_code == "CONFLICT"


# ---------------------------------------------------------------------------
# Refusals keep their dedicated codes (never VALIDATION_ERROR)
# ---------------------------------------------------------------------------


class TestRefusals:
    def test_contradicting_remove_row_is_conflict(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        cr, finding = _cr_with_finding(e2e_tenant, e2e_workspace)
        set_request_tenant(e2e_tenant.id)
        try:
            ChangeRequestAffectedItem.objects.create(
                tenant=e2e_tenant,
                change_request_id=cr.id,
                item_id=str(finding.artifact_id),
                change_action="remove",
                removed_reason="already gone",
            )
        finally:
            clear_request_tenant()

        result = _dispatch(
            {"change_request_id": str(cr.id), "finding_id": str(finding.id)},
            e2e_api_key_member,
        )

        assert result.success is False
        assert result.error_code == "CONFLICT"
        assert result.error_code != "VALIDATION_ERROR"
        # The structured details survive the mapping (REST parity).
        assert result.details["change_action"] == "remove"
        assert result.details["artifact_id"] == str(finding.artifact_id)

    def test_frozen_change_set_is_change_set_frozen(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        cr, finding = _cr_with_finding(e2e_tenant, e2e_workspace)
        _force_state(e2e_tenant, e2e_workspace, cr, "submitted")

        result = _dispatch(
            {"change_request_id": str(cr.id), "finding_id": str(finding.id)},
            e2e_api_key_member,
        )

        assert result.success is False
        assert result.error_code == "CHANGE_SET_FROZEN"

    def test_unknown_finding_is_not_found(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        cr, _finding = _cr_with_finding(e2e_tenant, e2e_workspace)

        result = _dispatch(
            {"change_request_id": str(cr.id), "finding_id": str(uuid.uuid4())},
            e2e_api_key_member,
        )

        assert result.success is False
        assert result.error_code == "NOT_FOUND"


# ---------------------------------------------------------------------------
# Workspace scoping — proves the _TOOL_TARGETS entry
# ---------------------------------------------------------------------------


class TestWorkspaceScope:
    def test_foreign_workspace_change_request_is_denied(
        self, e2e_tenant, e2e_workspace, e2e_api_key_member, e2e_userrole_member
    ) -> None:
        """Editor in A must not adopt into a CR living in B (same tenant).

        ``adopt_finding`` names no ``workspace_id``; the ``_TOOL_TARGETS``
        entry resolves the CR's workspace, so the gate runs against B (no role)
        and answers ``PERMISSION_DENIED`` instead of the tenant-wide role
        union.
        """
        set_request_tenant(e2e_tenant.id)
        try:
            foreign = Workspace.objects.create(
                tenant=e2e_tenant,
                name="Foreign adopt workspace",
                is_active=True,
                preset={"name": "extended"},
            )
        finally:
            clear_request_tenant()
        cr, finding = _cr_with_finding(e2e_tenant, foreign)

        result = _dispatch(
            {"change_request_id": str(cr.id), "finding_id": str(finding.id)},
            e2e_api_key_member,
        )

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"
        assert _affected_item_count(e2e_tenant, cr) == 0


# ---------------------------------------------------------------------------
# The human-only siblings stay off the MCP surface (AC-27, narrowed)
# ---------------------------------------------------------------------------


def test_human_only_change_impact_writes_are_not_tools() -> None:
    names = {tool["name"] for tool in build_manifest()["tools"]}
    assert names & {
        "change_request.impact_finding_disposition",
        "change_request.set_finding_disposition",
        "change_request.impact_chain_disposition",
        "change_request.set_chain_disposition",
        "change_request.waive_truncated_impact",
    } == set()
