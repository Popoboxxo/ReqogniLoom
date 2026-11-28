"""S2.6 / AC-22 — workspace and item-level fences of the impact context.

The approver read is a confidentiality boundary, not only a tenant boundary:

* a change request of a *foreign workspace in the same tenant* answers
  ``NotFoundError`` (workspace membership, not just tenant scoping);
* a change request of another tenant is indistinguishable from a missing one;
* an item-level ``none`` rule hides the row and is counted once in
  ``item_hidden`` — and the aggregate sections (``findings_count``,
  ``impact_stats``) are computed from the visible projection only, so a hidden
  item cannot be inferred from a counter.
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from django.utils import timezone

from application.base import NotFoundError
from application.change_request_impact_context_service import (
    ChangeRequestImpactContextService,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN, ROLE_VIEWER, ItemPermission, UserRole
from persistence.models import (
    Artifact,
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Requirement,
    Tenant,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_tenant():
    yield
    TenantContext.clear_tenant()


def _tenant(name: str) -> Tenant:
    return Tenant.objects.create(name=name, slug=f"{name}-{uuid.uuid4().hex[:8]}")


@pytest.fixture
def tenant() -> Tenant:
    return _tenant("fence-tenant")


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Fence WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def foreign_workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Foreign WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"fence-{uuid.uuid4().hex[:8]}",
        email=f"fence-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )


@pytest.fixture
def ctx(user: User, tenant: Tenant, workspace: Workspace) -> AuthContext:
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_VIEWER,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
        scope="write",
    )


def _requirement(tenant: Tenant, workspace: Workspace, title: str, uid: str) -> Requirement:
    TenantContext.set_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title=title,
            uid=uid,
        )
    finally:
        TenantContext.clear_tenant()


def _cr(tenant: Tenant, workspace: Workspace, title: str) -> ChangeRequest:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title=title
        )
    finally:
        TenantContext.clear_tenant()


def _attach(tenant: Tenant, cr: ChangeRequest, requirement: Requirement) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant, change_request=cr, item_id=str(requirement.artifact_id)
        )
    finally:
        TenantContext.clear_tenant()


def _finding(tenant, run, requirement: Requirement, *, severity="warning"):
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(requirement.artifact_id),
            entity_type="Requirement",
            hop_distance=1,
            weight=Decimal("0.5000"),
            severity=severity,
            origin="deterministic",
            via_link_types=["verifies"],
        )
    finally:
        TenantContext.clear_tenant()


def _build(ctx: AuthContext, cr: ChangeRequest) -> dict:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestImpactContextService().build(cr.id, ctx)
    finally:
        TenantContext.clear_tenant()


def _list_findings(ctx: AuthContext, cr: ChangeRequest) -> dict:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestImpactContextService().list_findings(cr.id, ctx)
    finally:
        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Tenant / workspace fences
# ---------------------------------------------------------------------------


def test_foreign_tenant_change_request_is_not_found(ctx):
    other_tenant = _tenant("other-tenant")
    TenantContext.set_tenant(other_tenant.id)
    try:
        other_workspace = Workspace.objects.create(
            tenant=other_tenant, name="Other tenant WS", preset={"name": "standard"}
        )
        cr = ChangeRequest.objects.create(
            tenant=other_tenant, workspace_id=other_workspace.id, title="Alien CR"
        )
    finally:
        TenantContext.clear_tenant()

    with pytest.raises(NotFoundError):
        TenantContext.set_tenant(ctx.tenant_id)
        try:
            ChangeRequestImpactContextService().build(cr.id, ctx)
        finally:
            TenantContext.clear_tenant()


def test_foreign_workspace_in_same_tenant_is_not_found(
    ctx, tenant, foreign_workspace
):
    """Tenant scoping would allow this read — workspace membership must not."""
    cr = _cr(tenant, foreign_workspace, "Foreign workspace CR")

    with pytest.raises(NotFoundError):
        _build(ctx, cr)


def test_unknown_workspace_run_of_a_foreign_cr_is_not_found(
    ctx, tenant, foreign_workspace
):
    cr = _cr(tenant, foreign_workspace, "Foreign workspace CR 2")
    TenantContext.set_tenant(tenant.id)
    try:
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=foreign_workspace.id,
            status="completed",
            finished_at=timezone.now(),
        )
    finally:
        TenantContext.clear_tenant()

    with pytest.raises(NotFoundError):
        TenantContext.set_tenant(ctx.tenant_id)
        try:
            ChangeRequestImpactContextService().get_run(cr.id, run.id, ctx)
        finally:
            TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Item-level read rules
# ---------------------------------------------------------------------------


@pytest.fixture
def cr_with_two_items(tenant, workspace):
    cr = _cr(tenant, workspace, "Item-level CR")
    visible = _requirement(tenant, workspace, "Visible", "REQ-L1-950")
    hidden = _requirement(tenant, workspace, "Hidden", "REQ-L1-951")
    _attach(tenant, cr, visible)
    _attach(tenant, cr, hidden)

    TenantContext.set_tenant(tenant.id)
    try:
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
        )
    finally:
        TenantContext.clear_tenant()

    visible_finding = _finding(tenant, run, visible, severity="warning")
    hidden_finding = _finding(tenant, run, hidden, severity="blocking")
    return cr, run, visible, hidden, visible_finding, hidden_finding


def test_item_level_none_hides_the_row_and_counts_once(
    tenant, workspace, user, ctx, cr_with_two_items
):
    cr, _run, _visible, hidden, _vf, _hf = cr_with_two_items
    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact_id=hidden.artifact_id,
            permission_level="none",
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)

    artifact_ids = {item["artifact_id"] for item in payload["affected_items"]}
    assert str(hidden.artifact_id) not in artifact_ids
    assert len(payload["affected_items"]) == 1

    hidden_warnings = [
        warning for warning in payload["warnings"] if warning["code"] == "item_hidden"
    ]
    assert len(hidden_warnings) == 1
    assert "1" in hidden_warnings[0]["detail"]


def test_hidden_item_is_not_countable_through_the_statistics(
    tenant, workspace, user, ctx, cr_with_two_items
):
    cr, _run, _visible, hidden, _vf, _hf = cr_with_two_items
    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact_id=hidden.artifact_id,
            permission_level="none",
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)

    # The hidden artifact carried the only blocking finding.
    assert payload["findings_count"] == 1
    assert payload["impact_stats"]["blocking_count"] == 0
    assert payload["impact_stats"]["count_by_type"] == {"Requirement": 1}
    assert str(hidden.artifact_id) not in {
        finding["artifact_id"] for finding in payload["findings"]
    }


def test_findings_listing_applies_the_same_fence(
    tenant, workspace, user, ctx, cr_with_two_items
):
    cr, _run, _visible, hidden, _vf, _hf = cr_with_two_items
    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact_id=hidden.artifact_id,
            permission_level="none",
        )
    finally:
        TenantContext.clear_tenant()

    envelope = _list_findings(ctx, cr)

    assert envelope["count"] == 1
    assert str(hidden.artifact_id) not in {
        row["artifact_id"] for row in envelope["results"]
    }


def test_item_level_read_rule_keeps_the_row_visible(
    tenant, workspace, user, ctx, cr_with_two_items
):
    cr, _run, visible, _hidden, _vf, _hf = cr_with_two_items
    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact_id=visible.artifact_id,
            permission_level="read",
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    assert str(visible.artifact_id) in {
        item["artifact_id"] for item in payload["affected_items"]
    }
    assert "item_hidden" not in {w["code"] for w in payload["warnings"]}


def test_workspace_wide_none_rule_hides_everything(
    tenant, workspace, user, ctx, cr_with_two_items
):
    cr, _run, _visible, _hidden, _vf, _hf = cr_with_two_items
    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact=None,
            permission_level="none",
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    assert payload["affected_items"] == []
    assert payload["findings"] == []
    assert payload["findings_count"] == 0
    assert "item_hidden" in {w["code"] for w in payload["warnings"]}


def test_admin_of_the_workspace_still_reads(ctx_with_admin, tenant, workspace):
    cr = _cr(tenant, workspace, "Admin read")
    requirement = _requirement(tenant, workspace, "R", "REQ-L1-960")
    _attach(tenant, cr, requirement)

    payload = _build(ctx_with_admin, cr)
    assert len(payload["affected_items"]) == 1


@pytest.fixture
def ctx_with_admin(tenant, workspace) -> AuthContext:
    user = User.objects.create(
        username=f"admin-{uuid.uuid4().hex[:8]}",
        email=f"admin-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )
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
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
        scope="write",
    )
