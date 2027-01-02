"""S2.4 — REST surface of the change-request impact context.

Spec 2026-11-28 §4.6/§4.7: three read-only routes on ``ChangeRequestViewSet``

  GET /api/v1/change-requests/{pk}/impact-context/
  GET /api/v1/change-requests/{pk}/impact-findings/
  GET /api/v1/change-requests/{pk}/impact-runs/{run_id}/

Viewers may read; an unknown change request / run answers 404 (never an
existence oracle across workspaces), and a caller without any role in the
tenant is refused by the RBAC gate with 403.
"""
from __future__ import annotations

import uuid

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_APPROVER, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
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

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass-impact"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name=f"impact-rest-{uuid.uuid4().hex[:8]}",
        slug=f"impact-rest-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Impact REST WS", preset={"name": "standard"}
        )
    finally:
        clear_request_tenant()


@pytest.fixture
def other_workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Other WS", preset={"name": "standard"}
        )
    finally:
        clear_request_tenant()


def _login_client(tenant: Tenant, workspace: Workspace, role: str) -> tuple[APIClient, User]:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"impact-{role}-{suffix}",
        email=f"impact-{role}-{suffix}@t.test",
        tenant=tenant,
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        clear_request_tenant()

    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client, user


@pytest.fixture
def viewer_client(tenant, workspace) -> APIClient:
    client, _user = _login_client(tenant, workspace, ROLE_VIEWER)
    return client


@pytest.fixture
def approver_client(tenant, workspace) -> APIClient:
    client, _user = _login_client(tenant, workspace, ROLE_APPROVER)
    return client


@pytest.fixture
def roleless_client(tenant, workspace) -> APIClient:
    """A logged-in user with no role assignment at all."""
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"impact-none-{suffix}",
        email=f"impact-none-{suffix}@t.test",
        tenant=tenant,
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _requirement(tenant: Tenant, workspace: Workspace, title: str, uid: str) -> Requirement:
    set_request_tenant(tenant.id)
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
        clear_request_tenant()


def _change_request(tenant: Tenant, workspace: Workspace, title: str) -> ChangeRequest:
    set_request_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title=title,
            change_reason="rest test",
        )
    finally:
        clear_request_tenant()


def _attach(tenant: Tenant, cr: ChangeRequest, requirement: Requirement) -> None:
    set_request_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(requirement.artifact_id),
        )
    finally:
        clear_request_tenant()


def _run(tenant: Tenant, cr: ChangeRequest, workspace: Workspace) -> ChangeImpactRun:
    set_request_tenant(tenant.id)
    try:
        return ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
        )
    finally:
        clear_request_tenant()


def _finding(tenant, run, requirement: Requirement, weight="0.8000", severity="warning"):
    set_request_tenant(tenant.id)
    try:
        finding = ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(requirement.artifact_id),
            entity_type="Requirement",
            hop_distance=1,
            weight=weight,
            severity=severity,
            origin="deterministic",
            via_link_types=["verifies"],
        )
        ChangeImpactChain.objects.create(
            tenant=tenant,
            finding=finding,
            root_artifact_id=str(requirement.artifact_id),
            path_hash=uuid.uuid4().hex,
            path=[
                {
                    "artifact_id": str(requirement.artifact_id),
                    "link_id": str(uuid.uuid4()),
                    "link_type": "verifies",
                    "direction": "incoming",
                    "suspect": False,
                    "weight": 1.0,
                }
            ],
            hop_distance=1,
            weight=weight,
            origin="deterministic",
            via_link_types=["verifies"],
        )
        return finding
    finally:
        clear_request_tenant()


@pytest.fixture
def cr_fixture(tenant, workspace):
    cr = _change_request(tenant, workspace, "REST impact CR")
    requirement = _requirement(tenant, workspace, "Affected REQ", "REQ-L1-900")
    _attach(tenant, cr, requirement)
    run = _run(tenant, cr, workspace)
    for index in range(7):
        target = _requirement(
            tenant, workspace, f"Target {index}", f"REQ-L1-91{index}"
        )
        _finding(tenant, run, target)
    return cr, run, requirement


# ---------------------------------------------------------------------------
# impact-context
# ---------------------------------------------------------------------------


class TestImpactContext:
    def test_viewer_gets_200_with_contract_version(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-context/"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["contract_version"] == 1
        assert body["change_request"]["id"] == str(cr.id)
        assert body["findings_count"] == 7
        assert isinstance(body["warnings"], list)

    def test_field_contract_is_complete(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        body = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-context/"
        ).json()

        assert set(body) == {
            "contract_version",
            "change_request",
            "affected_items",
            "policy",
            "latest_analysis",
            "findings",
            "findings_count",
            "findings_page",
            "findings_page_size",
            "findings_truncated",
            "graph_truncated",
            "impact_stats",
            "coverage",
            "test_evidence",
            "audit_findings",
            "baseline",
            "enrichment",
            "warnings",
        }
        item = body["affected_items"][0]
        assert {"artifact_id", "entity_id", "entity_type", "uid", "title"} <= set(item)
        assert {"lock_version", "revision"} <= set(item)

    def test_paging_query_parameters_are_honoured(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        body = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-context/"
            "?findings_page=2&findings_page_size=5"
        ).json()

        assert body["findings_page"] == 2
        assert body["findings_page_size"] == 5
        assert len(body["findings"]) == 2
        assert body["findings_truncated"] is False

    def test_malformed_page_is_400(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-context/?findings_page=x"
        )
        assert response.status_code == 400

    def test_unknown_change_request_is_404(self, viewer_client):
        response = viewer_client.get(
            f"/api/v1/change-requests/{uuid.uuid4()}/impact-context/"
        )
        assert response.status_code == 404

    def test_foreign_workspace_change_request_is_refused(
        self, viewer_client, tenant, other_workspace
    ):
        """A CR of a foreign workspace is never readable.

        The transport's RBAC gate resolves the target workspace from the object
        being addressed and refuses with 403 before the view body runs; the
        service-level fence answers ``NotFoundError`` (404) for every path that
        reaches it — see
        ``application/tests/test_change_request_impact_context_tenant.py``.
        Neither answer leaks the record.
        """
        foreign = _change_request(tenant, other_workspace, "Foreign CR")
        response = viewer_client.get(
            f"/api/v1/change-requests/{foreign.id}/impact-context/"
        )
        assert response.status_code in (403, 404)
        assert response.status_code != 200

    def test_caller_without_any_role_is_403(self, roleless_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = roleless_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-context/"
        )
        assert response.status_code == 403


# ---------------------------------------------------------------------------
# impact-findings
# ---------------------------------------------------------------------------


class TestImpactFindings:
    def test_envelope_and_default_page_size(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-findings/"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert set(body) == {
            "count",
            "next",
            "previous",
            "page",
            "page_size",
            "max_page_size",
            "results",
        }
        assert body["count"] == 7
        assert body["page"] == 1
        assert body["page_size"] == 25
        assert body["max_page_size"] == 100
        assert len(body["results"]) == 7
        assert body["next"] is None
        assert body["previous"] is None

    def test_page_size_is_clamped_and_next_is_a_page_number(
        self, viewer_client, cr_fixture
    ):
        cr, _run, _requirement_row = cr_fixture
        body = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-findings/?page=1&page_size=3"
        ).json()

        assert body["page_size"] == 3
        assert len(body["results"]) == 3
        assert body["next"] == 2
        assert body["count"] == 7

    def test_disposition_filter_narrows_the_total(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        body = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-findings/?disposition=waived"
        ).json()

        assert body["count"] == 0
        assert body["results"] == []

    def test_unknown_disposition_is_400(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-findings/?disposition=nope"
        )
        assert response.status_code == 400


# ---------------------------------------------------------------------------
# impact-runs/{run_id}
# ---------------------------------------------------------------------------


class TestImpactRun:
    def test_run_read_returns_counters_and_status(self, viewer_client, cr_fixture):
        cr, run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-runs/{run.id}/"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["id"] == str(run.id)
        assert body["change_request"] == str(cr.id)
        assert body["status"] == "completed"
        assert body["node_count"] == 0
        assert body["truncated"] is False
        assert body["policy_hash"] == ""
        # No fabricated typed policy: only the run's policy hash is stored.
        assert "policy" not in body

    def test_run_of_another_change_request_is_404(
        self, viewer_client, tenant, workspace, cr_fixture
    ):
        _cr, run, _requirement_row = cr_fixture
        other_cr = _change_request(tenant, workspace, "Other CR")
        response = viewer_client.get(
            f"/api/v1/change-requests/{other_cr.id}/impact-runs/{run.id}/"
        )
        assert response.status_code == 404

    def test_unknown_run_is_404(self, viewer_client, cr_fixture):
        cr, _run, _requirement_row = cr_fixture
        response = viewer_client.get(
            f"/api/v1/change-requests/{cr.id}/impact-runs/{uuid.uuid4()}/"
        )
        assert response.status_code == 404


def test_approver_reads_the_same_payload_shape(approver_client, cr_fixture):
    cr, _run, _requirement_row = cr_fixture
    response = approver_client.get(
        f"/api/v1/change-requests/{cr.id}/impact-context/"
    )
    assert response.status_code == 200
    assert response.json()["contract_version"] == 1
