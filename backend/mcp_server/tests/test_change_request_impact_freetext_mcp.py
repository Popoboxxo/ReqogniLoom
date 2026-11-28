"""MCP parity for the S5.5 free-text addendum rule.

Spec 2026-11-28 §4.4/§4.5 + plan slice S5.5. ``change_request.update`` is a
generic CRUD tool: its schema is derived from
``ChangeRequestService.update_change_request``'s signature and every declared
parameter is forwarded, so ``impact_override_reason`` must appear in
``tools/list`` *and* round-trip through the response — otherwise REST and MCP
would drift on the one rule that decides whether the addendum is allowed.

The refusal itself comes from the service: the transport only maps the domain
``ValidationError`` / ``ChangeImpactPolicyUnavailableError`` to its codes.
"""
from __future__ import annotations

import uuid

import pytest

from auth_tenancy.context import AuthContext
from auth_tenancy.models import ROLE_ADMIN, UserRole
from mcp_server.tools.change_request import ChangeRequestToolGroup
from persistence.models import Tenant, User
from persistence.models import Workspace as PersistenceWorkspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db

_API_KEY = "reqlo_testkey_cr_freetext_s55"


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="cr-ft-mcp", slug=f"cr-ft-mcp-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"cr-ft-{uuid.uuid4().hex[:8]}",
        email=f"cr-ft-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )


@pytest.fixture
def workspace(tenant: Tenant) -> PersistenceWorkspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return PersistenceWorkspace.objects.create(
            tenant=tenant,
            name=f"cr-ft-ws-{uuid.uuid4().hex[:6]}",
            preset={"name": "extended"},
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def ctx(user: User, tenant: Tenant, workspace: PersistenceWorkspace) -> AuthContext:
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_ADMIN,),
        auth_method="test",
        api_key_id=None,
        workspace_id=workspace.id,
        scope="write",
        tenant_name="cr-ft-mcp",
    )


@pytest.fixture
def group() -> ChangeRequestToolGroup:
    return ChangeRequestToolGroup()


@pytest.fixture
def cr(ctx: AuthContext, workspace: PersistenceWorkspace):
    from application.change_request_service import ChangeRequestService

    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestService().create_change_request(
            workspace_id=workspace.id,
            title="Rework the interface",
            ctx=ctx,
            description="we need to change X",
        )
    finally:
        TenantContext.clear_tenant()


def _update(group, ctx: AuthContext, cr_id, **overrides):
    params = {"id": str(cr_id)}
    params.update(overrides)
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return group.execute_tool("change_request.update", params, ctx, _API_KEY)
    finally:
        TenantContext.clear_tenant()


def test_update_schema_advertises_the_override_reason(group) -> None:
    names = group.schema_param_names("change_request.update")
    assert "impact_override_reason" in names
    assert "impact_assessment" in names


def test_update_assessment_without_reason_is_refused(group, ctx, cr) -> None:
    result = _update(group, ctx, cr.id, impact_assessment="touches two subsystems")

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
    assert "impact_override_reason" in result.message


def test_update_assessment_with_reason_sets_hybrid(group, ctx, cr) -> None:
    result = _update(
        group,
        ctx,
        cr.id,
        impact_assessment="touches two subsystems",
        impact_override_reason="CCB agreed on the addendum",
    )

    assert result.success is True, result.message
    data = result.data["data"]
    assert data["impact_assessment"] == "touches two subsystems"
    assert data["impact_override_reason"] == "CCB agreed on the addendum"
    assert data["impact_source"] == "hybrid"


def test_update_reason_only_does_not_flip_the_source(group, ctx, cr) -> None:
    result = _update(group, ctx, cr.id, impact_override_reason="planned")

    assert result.success is True, result.message
    data = result.data["data"]
    assert data["impact_override_reason"] == "planned"
    assert data["impact_source"] == "none"
