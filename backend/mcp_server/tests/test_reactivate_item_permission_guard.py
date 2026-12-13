"""Item-level write rules must gate ``*.reactivate`` (MCP side).

Twin of ``rest_api/tests/test_reactivate_item_permission_guard.py``: the MCP
tool groups call ``workflow.services.reactivate`` **directly** (they never pass
through ``WorkflowFacade``), so the guard lives in the one function both
transports share — and this module proves the MCP surface inherits it.

Contract (identical to the delete path, which already checked in #1716):

* ``read`` grant on a write path → ``PERMISSION_DENIED``,
* ``none`` grant → ``NOT_FOUND`` (never an existence oracle),
* no rule at all → the restore still works.

The ADR namespace stands in for the generic group
(``GenericCrudToolGroup``), which serves Adr/Risk/Issue/GlossaryTerm/
ChangeRequest through the very same ``_handle_reactivate``; the requirements
group adds a second, service-backed handler so the two cannot drift.
"""
from __future__ import annotations

import pytest

from application.adr_service import AdrService
from auth_tenancy.models import (
    ITEM_PERMISSION_NONE,
    ITEM_PERMISSION_READ,
    ItemPermission,
)
from auth_tenancy.services.permission_cache import PermissionCache
from mcp_server.tools.generic import GenericCrudToolGroup
from persistence.models import Adr, Artifact, LifecycleStatus
from persistence.tenancy import TenantContext
from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_permission_cache():
    """The item-level decision is cached per thread for 60 s (SA-28)."""
    PermissionCache.clear_thread()
    yield
    PermissionCache.clear_thread()


def _outdated_adr(tenant, workspace, ctx) -> Adr:
    """Create a real ADR and soft-delete it (the state ``reactivate`` undoes)."""
    TenantContext.set_tenant(tenant.id)
    try:
        adr = AdrService().create_adr(
            workspace_id=workspace.id,
            title="Locked down ADR",
            description="description",
            ctx=ctx,
            context="context",
            consequences="consequences",
        )
        Artifact.objects.filter(id=adr.artifact_id).update(
            lifecycle_status=LifecycleStatus.OUTDATED
        )
        return adr
    finally:
        TenantContext.clear_tenant()


def _grant(tenant, workspace, ctx, artifact_id, level: str) -> None:
    ItemPermission.unscoped.create(
        tenant=tenant,
        user_id=ctx.user_id,
        workspace=workspace,
        artifact_id=artifact_id,
        permission_level=level,
    )
    PermissionCache.clear_thread()


def _reactivate(adr_id, ctx):
    return GenericCrudToolGroup("adr", AdrService).execute_tool(
        "adr.reactivate",
        {"id": str(adr_id)},
        ctx,
        "reqlo_test_key_placeholder",
    )


def test_reactivate_without_an_item_rule_still_works():
    """Regression guard: the RBAC-allowed restore must keep succeeding."""
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        ctx = editor_ctx(tenant, workspace)
        adr = _outdated_adr(tenant, workspace, ctx)

        TenantContext.set_tenant(tenant.id)
        try:
            result = _reactivate(adr.id, ctx)
        finally:
            TenantContext.clear_tenant()

    assert result.success is True, result.message


def test_reactivate_with_a_read_rule_is_denied():
    """A ``read`` grant is a read grant — restoring is a write."""
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        ctx = editor_ctx(tenant, workspace)
        adr = _outdated_adr(tenant, workspace, ctx)
        _grant(tenant, workspace, ctx, adr.artifact_id, ITEM_PERMISSION_READ)

        TenantContext.set_tenant(tenant.id)
        try:
            result = _reactivate(adr.id, ctx)
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

        # ...and the artifact is still soft-deleted.
        TenantContext.set_tenant(tenant.id)
        try:
            assert (
                Artifact.objects.filter(id=adr.artifact_id)
                .values_list("lifecycle_status", flat=True)
                .first()
                == LifecycleStatus.OUTDATED
            )
        finally:
            TenantContext.clear_tenant()


def test_reactivate_with_a_none_rule_is_not_found():
    """An explicit ``none`` rule must not confirm the artifact exists."""
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        ctx = editor_ctx(tenant, workspace)
        adr = _outdated_adr(tenant, workspace, ctx)
        _grant(tenant, workspace, ctx, adr.artifact_id, ITEM_PERMISSION_NONE)

        TenantContext.set_tenant(tenant.id)
        try:
            result = _reactivate(adr.id, ctx)
        finally:
            TenantContext.clear_tenant()

    assert result.success is False
    assert result.error_code == "NOT_FOUND"


def test_requirement_reactivate_read_rule_is_denied():
    """The requirements group answers the same code as the generic one.

    Its handler has a catch-all (``INTERNAL_ERROR``) under the redirect call,
    so it needs an explicit ``PermissionDeniedError`` branch — otherwise the
    shared guard's 403 would be masked. Asserted on a second, service-backed
    group so one handler cannot silently drift from the other.
    """
    from application.requirement_service import RequirementService
    from mcp_server.tools.requirements import RequirementsToolGroup
    from workflow.services import create_default_workflow

    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        ctx = editor_ctx(tenant, workspace)
        create_default_workflow(
            workspace_id=workspace.id,
            preset="standard",
            item_type="Requirement",
            tenant_id=tenant.id,
        )
        requirement = RequirementService().create_requirement(
            workspace_id=workspace.id, title="Locked down", ctx=ctx
        )
        Artifact.objects.filter(id=requirement.artifact_id).update(
            lifecycle_status=LifecycleStatus.OUTDATED
        )
        _grant(tenant, workspace, ctx, requirement.artifact_id, ITEM_PERMISSION_READ)

        TenantContext.set_tenant(tenant.id)
        try:
            result = RequirementsToolGroup().execute_tool(
                "requirement.reactivate",
                {"id": str(requirement.id)},
                ctx,
                "reqlo_test_key_placeholder",
            )
        finally:
            TenantContext.clear_tenant()

    assert result.success is False
    assert result.error_code == "PERMISSION_DENIED"
