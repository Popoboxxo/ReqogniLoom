"""S2.6 — the audit section of the impact context is role-gated.

Spec 2026-11-28 §4.7: ``audit.se_audit`` needs the AUTHOR tier, so a viewer
read of ``impact-context`` returns the audit section **empty** plus
``warnings:[{"code":"audit_section_hidden"}]``; an Approver/Admin gets the
report filtered to ``artifact_ids ∩ affected set`` — without waiver details.
The SE-Auditor itself is cached per workspace (TTL) and never re-run per read.
"""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from django.utils import timezone

from application.change_request_impact_context_service import (
    AUDIT_CACHE_TTL_SECONDS,
    ChangeRequestImpactContextService,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_APPROVER, ROLE_VIEWER, UserRole
from persistence.models import (
    Artifact,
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


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_tenant():
    yield
    TenantContext.clear_tenant()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="audit-gate", slug=f"audit-gate-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Audit WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()


def _ctx_for(tenant: Tenant, workspace: Workspace, role: str) -> AuthContext:
    user = User.objects.create(
        username=f"audit-{uuid.uuid4().hex[:8]}",
        email=f"audit-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(role,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
        scope="write",
    )


@pytest.fixture
def viewer_ctx(tenant, workspace) -> AuthContext:
    return _ctx_for(tenant, workspace, ROLE_VIEWER)


@pytest.fixture
def approver_ctx(tenant, workspace) -> AuthContext:
    return _ctx_for(tenant, workspace, ROLE_APPROVER)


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


@pytest.fixture
def cr_fixture(tenant, workspace):
    TenantContext.set_tenant(tenant.id)
    try:
        cr = ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title="Audit CR"
        )
    finally:
        TenantContext.clear_tenant()

    affected = _requirement(tenant, workspace, "Affected", "REQ-L1-970")
    unrelated = _requirement(tenant, workspace, "Unrelated", "REQ-L1-971")

    TenantContext.set_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant, change_request=cr, item_id=str(affected.artifact_id)
        )
    finally:
        TenantContext.clear_tenant()

    run = None
    TenantContext.set_tenant(tenant.id)
    try:
        run = ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
        )
        ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(affected.artifact_id),
            entity_type="Requirement",
            hop_distance=1,
            weight=Decimal("0.6000"),
            severity="warning",
            origin="deterministic",
            via_link_types=["verifies"],
        )
    finally:
        TenantContext.clear_tenant()
    return cr, run, affected, unrelated


def _report(affected: Requirement, unrelated: Requirement) -> list[dict[str, Any]]:
    """A canned SE-Auditor report: one finding on the change set, one elsewhere."""
    return [
        {
            "rule_id": "TRACE-P1",
            "severity": "blocker",
            "message": "No downstream trace from the affected requirement.",
            "artifact_ids": [str(affected.artifact_id)],
            "scope": "project",
            "scope_artifact_id": None,
        },
        {
            "rule_id": "TRACE-P2",
            "severity": "warning",
            "message": "An unrelated requirement has no parent.",
            "artifact_ids": [str(unrelated.artifact_id)],
            "scope": "project",
            "scope_artifact_id": None,
        },
        {
            "rule_id": "GRAPH-1",
            "severity": "warning",
            "message": "Workspace-level finding without a single artifact.",
            "artifact_ids": [],
            "scope": None,
            "scope_artifact_id": None,
        },
    ]


def _build(ctx: AuthContext, cr: ChangeRequest) -> dict:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestImpactContextService().build(cr.id, ctx)
    finally:
        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


def test_viewer_gets_an_empty_audit_section_and_a_warning(
    viewer_ctx, cr_fixture, tenant, workspace
):
    cr, _run, affected, unrelated = cr_fixture
    with patch.object(
        ChangeRequestImpactContextService,
        "_cached_audit_findings",
        return_value=_report(affected, unrelated),
    ) as cached:
        payload = _build(viewer_ctx, cr)

    assert payload["audit_findings"] == []
    assert "audit_section_hidden" in {w["code"] for w in payload["warnings"]}
    # The gated report was not even fetched for a viewer.
    assert cached.call_count == 0


def test_approver_sees_only_findings_on_the_affected_set(
    approver_ctx, cr_fixture, tenant, workspace
):
    from django.core.cache import cache

    cr, _run, affected, unrelated = cr_fixture
    cache.clear()
    with patch.object(
        ChangeRequestImpactContextService,
        "_cached_audit_findings",
        return_value=_report(affected, unrelated),
    ):
        payload = _build(approver_ctx, cr)

    assert "audit_section_hidden" not in {w["code"] for w in payload["warnings"]}
    assert [finding["rule_id"] for finding in payload["audit_findings"]] == ["TRACE-P1"]
    entry = payload["audit_findings"][0]
    assert set(entry) == {"rule_id", "severity", "message", "artifact_ids"}
    assert entry["artifact_ids"] == [str(affected.artifact_id)]


def test_audit_findings_are_cached_per_workspace(approver_ctx, cr_fixture):
    from django.core.cache import cache

    cr, _run, _affected, _unrelated = cr_fixture
    cache.clear()

    report_obj = _FakeAuditReport(_report(_affected, _unrelated))
    with patch(
        "application.audit_service.AuditService.run_audit", return_value=report_obj
    ) as run_audit:
        first = _build(approver_ctx, cr)
        second = _build(approver_ctx, cr)

    assert run_audit.call_count == 1
    assert first["audit_findings"] == second["audit_findings"]
    cache.clear()


def test_audit_service_failure_does_not_fail_the_read(approver_ctx, cr_fixture):
    from django.core.cache import cache

    cr, _run, _affected, _unrelated = cr_fixture
    cache.clear()
    with patch(
        "application.audit_service.AuditService.run_audit",
        side_effect=RuntimeError("auditor down"),
    ):
        payload = _build(approver_ctx, cr)

    assert payload["audit_findings"] == []
    assert "audit_section_hidden" in {w["code"] for w in payload["warnings"]}
    assert payload["contract_version"] == 1
    cache.clear()


class _FakeFinding:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def to_dict(self) -> dict[str, Any]:
        return dict(self._payload)


class _FakeView:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.finding = _FakeFinding(payload)


class _FakeAuditReport:
    def __init__(self, findings: list[dict[str, Any]]) -> None:
        self.findings = [_FakeView(finding) for finding in findings]


def test_cache_ttl_constant_is_short_and_bounded():
    assert 0 < AUDIT_CACHE_TTL_SECONDS <= 600
