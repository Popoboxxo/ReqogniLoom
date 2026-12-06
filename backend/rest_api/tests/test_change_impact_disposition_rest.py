"""S5.6 — REST contract of the four change-impact write operations.

Spec 2026-11-28 §4.6 (REST-only table) and §4.6's conditional-request rule:

  PATCH  .../impact-findings/{finding_id}/     Approver/Admin, human-only
  PATCH  .../impact-chains/{chain_id}/         Approver/Admin, human-only
  POST   .../impact-findings/{finding_id}/adopt/   Editor+
  POST   .../waive-truncated-impact/           Approver/Admin, human-only + OTP

``If-Match`` mismatch answers 412, a stale body ``expected_version`` 409, an
unknown body key 400. The legacy ``/changerequests/`` alias reaches the same
actions. Of the four, only ``adopt`` is exposed over MCP (Editor+, no
human-session gate); the three disposition/waiver writes are API-key-hostile and
stay REST-only (AC-27).
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_APPROVER, ROLE_EDITOR, ROLE_VIEWER, UserRole
from auth_tenancy.services import AuthenticationService, PasswordAuthenticationService
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Tenant,
    User,
    Workspace,
)
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass-s56"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name=f"s56-{uuid.uuid4().hex[:8]}",
        slug=f"s56-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="S56 WS", preset={"name": "extended"}
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
        return workspace
    finally:
        clear_request_tenant()


def _user(tenant: Tenant, workspace: Workspace, role: str) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"s56-{role}-{suffix}",
        email=f"s56-{role}-{suffix}@t.test",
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
    return user


def _bearer(user: User, *, amr: tuple[str, ...] = ("pwd",)) -> APIClient:
    token = PasswordAuthenticationService().issue_token(user, amr=amr)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.fixture
def approver(tenant, workspace) -> User:
    return _user(tenant, workspace, ROLE_APPROVER)


@pytest.fixture
def editor(tenant, workspace) -> User:
    return _user(tenant, workspace, ROLE_EDITOR)


@pytest.fixture
def approver_client(approver) -> APIClient:
    return _bearer(approver)


@pytest.fixture
def otp_client(approver) -> APIClient:
    return _bearer(approver, amr=("pwd", "otp"))


@pytest.fixture
def editor_client(editor) -> APIClient:
    return _bearer(editor)


def _api_key_client(tenant: Tenant, user: User, scope: str = "admin") -> APIClient:
    result = AuthenticationService().create_api_key(
        user_id=user.id,
        tenant_id=tenant.id,
        name=f"s56-key-{uuid.uuid4().hex[:6]}",
        scope=scope,
    )
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=result.plaintext)
    return client


def _change_request(tenant: Tenant, workspace: Workspace) -> ChangeRequest:
    set_request_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title="S56 CR",
            change_reason="rest disposition test",
        )
    finally:
        clear_request_tenant()


def _artifact_id(tenant: Tenant, workspace: Workspace) -> uuid.UUID:
    from persistence.models import Artifact

    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return artifact.id
    finally:
        clear_request_tenant()


def _completed_run(
    tenant: Tenant,
    workspace: Workspace,
    cr: ChangeRequest,
    *,
    truncated: bool = False,
) -> ChangeImpactRun:
    set_request_tenant(tenant.id)
    try:
        return ChangeImpactRun.objects.create(
            tenant=tenant,
            change_request=cr,
            workspace_id=workspace.id,
            status="completed",
            finished_at=timezone.now(),
            truncated=truncated,
            truncated_reason="depth" if truncated else "",
            gate_eligible=True,
        )
    finally:
        clear_request_tenant()


def _finding_with_chain(
    tenant: Tenant, run: ChangeImpactRun, artifact_id: uuid.UUID
) -> tuple[ChangeImpactFinding, ChangeImpactChain]:
    set_request_tenant(tenant.id)
    try:
        finding = ChangeImpactFinding.objects.create(
            tenant=tenant,
            run=run,
            artifact_id=str(artifact_id),
            entity_type="Requirement",
            hop_distance=1,
            weight="0.8000",
            severity="blocking",
            origin="deterministic",
            via_link_types=["verifies"],
        )
        chain = ChangeImpactChain.objects.create(
            tenant=tenant,
            finding=finding,
            root_artifact_id=str(artifact_id),
            path_hash=uuid.uuid4().hex,
            path=[
                {
                    "artifact_id": str(artifact_id),
                    "link_id": str(uuid.uuid4()),
                    "link_type": "verifies",
                    "direction": "incoming",
                    "suspect": False,
                    "weight": 1.0,
                }
            ],
            hop_distance=1,
            weight="0.8000",
            origin="deterministic",
            via_link_types=["verifies"],
        )
        return finding, chain
    finally:
        clear_request_tenant()


def _force_state(tenant: Tenant, workspace: Workspace, cr: ChangeRequest, state: str) -> None:
    """Create/advance the workflow state row for a raw-created CR."""
    from workflow.lifecycle_manager import StateLifecycleManager

    set_request_tenant(tenant.id)
    try:
        manager = StateLifecycleManager()
        manager.ensure_item_state(cr.id, "ChangeRequest", workspace.id, state)
        WorkflowItemState.objects.filter(
            item_id=cr.id, item_type="ChangeRequest"
        ).update(current_state=state)
    finally:
        clear_request_tenant()


@pytest.fixture
def impact(tenant, workspace):
    """A CR with one attached artifact and a finding for a *different* one.

    The finding's artifact is deliberately not in the change set, so the adopt
    path has a clean target (a pre-existing row is the conflict case, not the
    happy path).
    """
    cr = _change_request(tenant, workspace)
    attached_artifact = _artifact_id(tenant, workspace)
    finding_artifact = _artifact_id(tenant, workspace)
    set_request_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant, change_request=cr, item_id=str(attached_artifact)
        )
    finally:
        clear_request_tenant()
    run = _completed_run(tenant, workspace, cr)
    finding, chain = _finding_with_chain(tenant, run, finding_artifact)
    return cr, run, finding, chain


def _url(cr_id, suffix: str, *, legacy: bool = False) -> str:
    prefix = "changerequests" if legacy else "change-requests"
    return f"/api/v1/{prefix}/{cr_id}/{suffix}"


def _error_code(response) -> str:
    return response.json()["error"]["code"]


# ---------------------------------------------------------------------------
# Finding disposition
# ---------------------------------------------------------------------------


class TestFindingDisposition:
    def test_approver_sets_the_disposition_and_gets_an_etag(
        self, approver_client, impact
    ):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted", "note": ""},
            format="json",
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["finding"]["id"] == str(finding.id)
        assert body["finding"]["disposition"] == "accepted"
        assert body["finding"]["effective_disposition"] == "accepted"
        assert body["finding"]["gate_open"] is False
        assert body["finding"]["version"] == finding.version + 1
        assert response["ETag"] == f'"{finding.version + 1}"'

    def test_editor_is_forbidden(self, editor_client, impact):
        cr, _run, finding, _chain = impact
        response = editor_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted"},
            format="json",
        )
        assert response.status_code == 403
        assert _error_code(response) == "PERMISSION_DENIED"

    def test_api_key_is_refused_even_with_an_approver_owner(
        self, tenant, approver, impact
    ):
        cr, _run, finding, _chain = impact
        response = _api_key_client(tenant, approver).patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted"},
            format="json",
        )
        assert response.status_code == 403
        assert _error_code(response) == "PERMISSION_DENIED"

    def test_note_is_required_for_rejected(self, approver_client, impact):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "rejected"},
            format="json",
        )
        assert response.status_code == 400
        assert _error_code(response) == "VALIDATION_ERROR"

    def test_unknown_body_key_is_400(self, approver_client, impact):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"dispsoition": "accepted"},
            format="json",
        )
        assert response.status_code == 400

    def test_stale_if_match_is_412(self, approver_client, impact):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted"},
            format="json",
            HTTP_IF_MATCH=f'"{finding.version + 10}"',
        )
        assert response.status_code == 412

    def test_stale_body_expected_version_is_409(self, approver_client, impact):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted", "expected_version": finding.version + 10},
            format="json",
        )
        assert response.status_code == 409
        assert _error_code(response) == "CONFLICT"

    def test_legacy_alias_works(self, approver_client, impact):
        cr, _run, finding, _chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/", legacy=True),
            {"disposition": "accepted"},
            format="json",
        )
        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# Chain disposition
# ---------------------------------------------------------------------------


class TestChainDisposition:
    def test_override_and_clear(self, approver_client, impact):
        cr, _run, finding, chain = impact
        approver_client.patch(
            _url(cr.id, f"impact-findings/{finding.id}/"),
            {"disposition": "accepted"},
            format="json",
        )

        response = approver_client.patch(
            _url(cr.id, f"impact-chains/{chain.id}/"),
            {"disposition": "waived", "note": "chain-only waiver"},
            format="json",
        )
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["chain"]["disposition"] == "waived"
        assert body["chain"]["effective_disposition"] == "waived"
        assert response["ETag"] == f'"{chain.version + 1}"'

        cleared = approver_client.patch(
            _url(cr.id, f"impact-chains/{chain.id}/"),
            {"disposition": None},
            format="json",
        )
        assert cleared.status_code == 200, cleared.content
        assert cleared.json()["chain"]["disposition"] is None
        assert cleared.json()["chain"]["effective_disposition"] == "accepted"

    def test_unknown_body_key_is_400(self, approver_client, impact):
        cr, _run, _finding, chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-chains/{chain.id}/"),
            {"disposition": "accepted", "reason": "nope"},
            format="json",
        )
        assert response.status_code == 400

    def test_legacy_alias_works(self, approver_client, impact):
        cr, _run, _finding, chain = impact
        response = approver_client.patch(
            _url(cr.id, f"impact-chains/{chain.id}/", legacy=True),
            {"disposition": "accepted"},
            format="json",
        )
        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# Adopt
# ---------------------------------------------------------------------------


class TestAdopt:
    def test_editor_adopts_and_re_adopt_is_200(self, editor_client, impact):
        cr, _run, finding, _chain = impact
        first = editor_client.post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/"), {}, format="json"
        )
        assert first.status_code == 201, first.content
        assert first.json()["created"] is True
        assert first.json()["affected_item"]["origin"] == "analysis"
        assert first.json()["affected_item"]["change_action"] == "modify"

        second = editor_client.post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/"), {}, format="json"
        )
        assert second.status_code == 200, second.content
        assert second.json()["created"] is False
        assert second.json()["affected_item"]["id"] == first.json()["affected_item"]["id"]

    def test_viewer_is_forbidden(self, tenant, workspace, impact):
        cr, _run, finding, _chain = impact
        viewer = _user(tenant, workspace, ROLE_VIEWER)
        response = _bearer(viewer).post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/"), {}, format="json"
        )
        assert response.status_code == 403

    def test_frozen_change_set_is_409(self, editor_client, impact, tenant, workspace):
        cr, _run, finding, _chain = impact
        _force_state(tenant, workspace, cr, "submitted")

        response = editor_client.post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/"), {}, format="json"
        )
        assert response.status_code == 409
        assert _error_code(response) == "CHANGE_SET_FROZEN"

    def test_conflict_is_409(self, editor_client, impact, tenant):
        cr, _run, finding, _chain = impact
        set_request_tenant(tenant.id)
        try:
            ChangeRequestAffectedItem.objects.create(
                tenant=tenant,
                change_request_id=cr.id,
                item_id=str(finding.artifact_id),
                change_action="remove",
                removed_reason="already gone",
            )
        finally:
            clear_request_tenant()

        response = editor_client.post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/"), {}, format="json"
        )
        assert response.status_code == 409
        assert _error_code(response) == "CONFLICT"

    def test_legacy_alias_works(self, editor_client, impact):
        cr, _run, finding, _chain = impact
        response = editor_client.post(
            _url(cr.id, f"impact-findings/{finding.id}/adopt/", legacy=True),
            {},
            format="json",
        )
        assert response.status_code == 201, response.content


# ---------------------------------------------------------------------------
# Truncation waiver
# ---------------------------------------------------------------------------


class TestTruncationWaiver:
    def test_without_otp_is_403(self, approver_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = approver_client.post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "wide follow-up",
                "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
            },
            format="json",
        )
        assert response.status_code == 403
        assert _error_code(response) == "PERMISSION_DENIED"

    def test_otp_session_records_the_waiver(self, otp_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        expires = timezone.now() + timedelta(days=3)
        response = otp_client.post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "accepted with a wider follow-up",
                "expires_at": expires.isoformat(),
            },
            format="json",
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["run_id"] == str(run.id)
        assert body["reason"] == "accepted with a wider follow-up"
        assert response["ETag"] == f'"{body["version"]}"'

    def test_more_than_30_days_is_400(self, otp_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = otp_client.post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "too long",
                "expires_at": (timezone.now() + timedelta(days=31)).isoformat(),
            },
            format="json",
        )
        assert response.status_code == 400

    def test_past_expiry_is_400(self, otp_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = otp_client.post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "too late",
                "expires_at": (timezone.now() - timedelta(minutes=1)).isoformat(),
            },
            format="json",
        )
        assert response.status_code == 400

    def test_api_key_is_refused(self, tenant, approver, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = _api_key_client(tenant, approver).post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "api key cannot waive",
                "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
            },
            format="json",
        )
        assert response.status_code == 403

    def test_unknown_key_is_400(self, otp_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = otp_client.post(
            _url(cr.id, "waive-truncated-impact/"),
            {
                "run_id": str(run.id),
                "reason": "x",
                "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
                "otp": "123456",
            },
            format="json",
        )
        assert response.status_code == 400

    def test_legacy_alias_works(self, otp_client, tenant, workspace):
        cr = _change_request(tenant, workspace)
        run = _completed_run(tenant, workspace, cr, truncated=True)
        response = otp_client.post(
            _url(cr.id, "waive-truncated-impact/", legacy=True),
            {
                "run_id": str(run.id),
                "reason": "legacy alias",
                "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
            },
            format="json",
        )
        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# MCP surface split (AC-27)
# ---------------------------------------------------------------------------


def test_the_human_only_operations_are_not_mcp_tools_but_adopt_is() -> None:
    from mcp_server.management.commands.export_tool_manifest import build_manifest

    names = {tool["name"] for tool in build_manifest()["tools"]}
    # The MCP transport is API-key-only and can therefore never be a human
    # session (``api_key_id is None``). These five writes demand one:
    # ``set_finding_disposition``/``set_chain_disposition`` call
    # ``_assert_human_session``, and ``waive_truncated_impact`` additionally
    # needs an OTP-bearing session. An MCP tool for them would be a dead tool
    # that can never succeed, so they stay REST-only.
    forbidden = {
        "change_request.impact_finding_disposition",
        "change_request.set_finding_disposition",
        "change_request.impact_chain_disposition",
        "change_request.set_chain_disposition",
        "change_request.waive_truncated_impact",
    }
    assert forbidden & names == set(), sorted(forbidden & names)
    # ``adopt_finding`` is the exception: it only requires Editor+
    # (``_assert_write``, no human-session gate), so it is genuinely
    # agent-usable and IS exposed over MCP (AC-27 narrowed).
    assert "change_request.adopt_finding" in names
    # The read tools stay available (they are the MCP half of the surface).
    assert {
        "change_request.impact_context",
        "change_request.impact_findings",
        "change_request.impact_run",
    } <= names
