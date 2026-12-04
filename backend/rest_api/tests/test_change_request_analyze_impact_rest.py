"""REST surface of the manual change-impact analysis trigger (S4.9 / S5.8).

Spec 2026-11-28 §4.6 / plan S4.9 ("MCP/REST-Trigger ``change_request.
analyze_impact``") + S5.8 ("Policy als Ceiling") + AC-25:

  POST /api/v1/change-requests/{pk}/analyze-impact/

Drives the real stack (JWT login, RBAC, policy resolution, graph engine,
persistence, audit) — no mocked service, because the point is the contract the
transport publishes:

* Editor+ may start a run; a viewer gets 403 ``PERMISSION_DENIED``.
* A change request of a foreign workspace is 404 (never an existence oracle).
* Unknown body keys are 400 (a typo must not become a silent no-op).
* The policy is a ceiling: an over-large request is clamped, listed in
  ``policy.clamped`` and reported by the ``policy_clamped`` warning.
* ``force`` is approver/admin only and at most once per CR per hour.
* The scope's budget is charged per **workspace** (two callers share it).
* ``expected_change_set_version`` is the CR's optimistic-lock counter; a stale
  value answers 409 ``CONFLICT`` and starts no run.
* The write is audited as ``impact.analyze``.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from link_types.workspace_store import provision_workspace_link_types
from rest_framework.test import APIClient

from application.change_request_service import ChangeRequestService
from audit.models import AuditEntry
from auth_tenancy.models import (
    ROLE_ADMIN,
    ROLE_APPROVER,
    ROLE_EDITOR,
    ROLE_VIEWER,
    UserRole,
)
from persistence.middleware import clear_request_tenant, set_request_tenant
from workflow.services import create_default_workflow
from persistence.models import (
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tests.factories import (
    editor_ctx,
    make_requirement,
    make_workspace,
)

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass-impact-analyze"

_ANALYZE_SCOPE = "change_impact_analyze"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_cache():
    """Rate budgets and throttle buckets live in the cache; isolate tests."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name=f"analyze-rest-{uuid.uuid4().hex[:8]}",
        slug=f"analyze-rest-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return make_workspace(tenant, name="Analyze REST WS")
    finally:
        clear_request_tenant()


@pytest.fixture
def other_workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return make_workspace(tenant, name="Analyze other WS")
    finally:
        clear_request_tenant()


def _user_with_role(
    tenant: Tenant, workspace: Workspace, role: str
) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"analyze-{role}-{suffix}",
        email=f"analyze-{role}-{suffix}@t.test",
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


def _login(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _client(tenant: Tenant, workspace: Workspace, role: str) -> APIClient:
    return _login(_user_with_role(tenant, workspace, role))


@pytest.fixture
def editor_client(tenant, workspace) -> APIClient:
    return _client(tenant, workspace, ROLE_EDITOR)


@pytest.fixture
def viewer_client(tenant, workspace) -> APIClient:
    return _client(tenant, workspace, ROLE_VIEWER)


@pytest.fixture
def approver_client(tenant, workspace) -> APIClient:
    return _client(tenant, workspace, ROLE_APPROVER)


def _change_request(tenant: Tenant, workspace: Workspace, title: str) -> ChangeRequest:
    set_request_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title=title,
            change_reason="analyze test",
        )
    finally:
        clear_request_tenant()


@pytest.fixture
def cr_fixture(tenant: Tenant, workspace: Workspace):
    """A CR with one change-set root and one ``derives-from`` child.

    The child is a real Requirement so the engine's content capture and
    workflow-state resolution both succeed (the run must reach ``completed``,
    otherwise the assertions would be about a failed run).
    """
    set_request_tenant(tenant.id)
    try:
        root = make_requirement(workspace, title="Change-set root")
        child = make_requirement(workspace, title="Derived child")
        TraceLink.objects.create(
            tenant=tenant,
            source=child.artifact,
            target=root.artifact,
            link_type="derives-from",
        )
        cr = ChangeRequest.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            title="Analyze REST CR",
            change_reason="analyze test",
        )
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(root.artifact_id),
        )
    finally:
        clear_request_tenant()
    return cr, root, child


def _url(cr: ChangeRequest) -> str:
    return f"/api/v1/change-requests/{cr.id}/analyze-impact/"


def _error_code(response: Any) -> str:
    return response.json()["error"]["code"]


# ---------------------------------------------------------------------------
# Happy path + contract
# ---------------------------------------------------------------------------


class TestAnalyzeImpactSuccess:
    def test_editor_starts_a_run_and_gets_the_contract(
        self, editor_client, cr_fixture
    ):
        cr, root, child = cr_fixture

        response = editor_client.post(_url(cr), {}, format="json")

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["contract_version"] == 1

        run = body["run"]
        assert run["status"] == "completed"
        assert run["trigger"] == "manual"
        assert run["roots_source"] == "change_set"
        assert run["root_item_ids"] == [str(root.artifact_id)]
        assert run["forced"] is False
        assert run["truncated"] is False

        assert [f["artifact_id"] for f in body["findings"]] == [
            str(child.artifact_id)
        ]
        finding = body["findings"][0]
        assert finding["entity_type"] == "Requirement"
        assert finding["hop_distance"] == 1
        assert finding["severity"] in {"info", "warning", "blocking"}
        assert finding["origin"] == "deterministic"
        assert finding["via_link_types"] == ["derives-from"]
        assert finding["disposition"] == "open"
        assert finding["gate_open"] is True
        assert isinstance(finding["weight"], float)

        policy = body["policy"]
        assert policy["clamped"] == []
        assert policy["effective"]["change_impact.max_depth"] == 4
        assert policy["effective"]["change_impact.semantic_edges"] is False
        assert set(policy["source"]) == {
            "change_impact.trigger",
            "change_impact.impact_on_submit",
            "change_impact.schedule_interval_hours",
            "change_impact.semantic_edges",
            "change_impact.llm_annotation",
            "change_impact.max_depth",
            "change_impact.max_nodes",
            "change_impact.min_weight",
        }
        assert body["warnings"] == []

        # Spec §4.5 check 6 / AC-7: a completed manual run generates the
        # summary, so the change request is gate-ready afterwards.
        assert body["summary"]["present"] is True
        assert body["summary"]["summary_run_id"] == run["id"]
        set_request_tenant(cr.tenant_id)
        try:
            cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
        finally:
            clear_request_tenant()
        assert cr.impact_summary.strip()
        assert str(cr.summary_run_id) == run["id"]

    def test_second_call_reuses_the_run(self, editor_client, cr_fixture):
        cr, _root, _child = cr_fixture

        first = editor_client.post(_url(cr), {}, format="json")
        second = editor_client.post(_url(cr), {}, format="json")

        assert first.status_code == second.status_code == 200
        assert first.json()["run"]["id"] == second.json()["run"]["id"]
        assert ChangeImpactRun.unscoped.filter(change_request=cr).count() == 1


# ---------------------------------------------------------------------------
# Roles and fences
# ---------------------------------------------------------------------------


class TestAnalyzeImpactAuthorization:
    def test_viewer_is_forbidden(self, viewer_client, cr_fixture):
        cr, _root, _child = cr_fixture

        response = viewer_client.post(_url(cr), {}, format="json")

        assert response.status_code == 403, response.content
        assert _error_code(response) == "PERMISSION_DENIED"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_foreign_workspace_is_not_found(
        self, tenant, workspace, other_workspace, cr_fixture
    ):
        """An editor of ws A addressing a CR of ws B must not see it exists.

        The transport's RBAC gate resolves the target workspace from the
        addressed object and refuses with 403 before the view body runs; the
        service-level fence answers ``NotFoundError`` (404) for every path that
        reaches it (the MCP twin asserts the ``NOT_FOUND`` code). Neither
        answer leaks the record — mirrored from
        ``test_change_request_impact_context_rest.py``.
        """
        cr, _root, _child = cr_fixture
        # The CR lives in ``workspace``; log in an editor of ``other_workspace``.
        client = _client(tenant, other_workspace, ROLE_EDITOR)

        response = client.post(_url(cr), {}, format="json")

        assert response.status_code in (403, 404), response.content
        assert response.status_code != 200
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_unknown_key_is_rejected(self, editor_client, cr_fixture):
        cr, _root, _child = cr_fixture

        response = editor_client.post(
            _url(cr), {"root_item_id": [str(uuid.uuid4())]}, format="json"
        )

        assert response.status_code == 400, response.content
        assert _error_code(response) == "VALIDATION_ERROR"
        assert "root_item_id" in response.json()["error"]["message"]
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_wrongly_typed_parameter_is_rejected(self, editor_client, cr_fixture):
        cr, _root, _child = cr_fixture

        response = editor_client.post(
            _url(cr), {"max_depth": "3"}, format="json"
        )

        assert response.status_code == 400, response.content
        assert _error_code(response) == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Policy as a ceiling
# ---------------------------------------------------------------------------


def _set_workspace_policy(
    tenant: Tenant, workspace: Workspace, key: str, value: Any
) -> None:
    """Seed one workspace-level policy override."""
    from auth_tenancy.models import PREFERENCE_SCOPE_WORKSPACE, PreferenceValue

    set_request_tenant(tenant.id)
    try:
        PreferenceValue.objects.create(
            tenant_id=tenant.id,
            scope=PREFERENCE_SCOPE_WORKSPACE,
            key=key,
            value=value,
            workspace=workspace,
        )
    finally:
        clear_request_tenant()


class TestPolicyCeiling:
    def test_over_large_parameters_are_clamped_and_reported(
        self, tenant, workspace, editor_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture
        _set_workspace_policy(
            tenant, workspace, "change_impact.max_depth", "2"
        )
        _set_workspace_policy(
            tenant, workspace, "change_impact.max_nodes", "100"
        )

        response = editor_client.post(
            _url(cr),
            {
                "max_depth": 6,
                "max_nodes": 500,
                "include_semantic": True,
                "include_llm": True,
            },
            format="json",
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["policy"]["clamped"] == [
            "include_llm",
            "include_semantic",
            "max_depth",
            "max_nodes",
        ]
        assert body["policy"]["effective"]["change_impact.max_depth"] == 2
        assert body["policy"]["effective"]["change_impact.max_nodes"] == 100
        codes = [warning["code"] for warning in body["warnings"]]
        assert codes == ["policy_clamped"]
        assert "max_depth" in body["warnings"][0]["detail"]

    def test_more_restrictive_parameters_are_not_clamped(
        self, editor_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        response = editor_client.post(
            _url(cr), {"max_depth": 2, "include_semantic": False}, format="json"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["policy"]["clamped"] == []
        assert body["warnings"] == []
        assert body["run"]["status"] == "completed"


# ---------------------------------------------------------------------------
# force — role matrix and 1/CR/hour
# ---------------------------------------------------------------------------


class TestForce:
    def test_editor_may_not_force(self, editor_client, cr_fixture):
        cr, _root, _child = cr_fixture

        response = editor_client.post(_url(cr), {"force": True}, format="json")

        assert response.status_code == 403, response.content
        assert _error_code(response) == "PERMISSION_DENIED"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    @pytest.mark.parametrize("role", [ROLE_APPROVER, ROLE_ADMIN])
    def test_approver_and_admin_may_force(
        self, tenant, workspace, role, cr_fixture
    ):
        cr, _root, _child = cr_fixture
        client = _client(tenant, workspace, role)

        response = client.post(_url(cr), {"force": True}, format="json")

        assert response.status_code == 200, response.content
        assert response.json()["run"]["forced"] is True

    def test_force_is_limited_to_one_run_per_change_request_hour(
        self, approver_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        first = approver_client.post(_url(cr), {"force": True}, format="json")
        second = approver_client.post(_url(cr), {"force": True}, format="json")

        assert first.status_code == 200, first.content
        assert second.status_code == 429, second.content
        assert _error_code(second) == "CHANGE_IMPACT_RATE_LIMITED"
        details = second.json()["error"]["details"]
        assert details["dimension"] == "force"
        assert details["scope"] == _ANALYZE_SCOPE

    def test_force_budget_is_per_change_request_not_global(
        self, tenant, workspace, approver_client, cr_fixture
    ):
        """A second CR may still be forced while the first one is capped."""
        cr, _root, _child = cr_fixture
        other_cr = _change_request(tenant, workspace, "Second CR")
        set_request_tenant(tenant.id)
        try:
            row = ChangeRequestAffectedItem.objects.filter(
                change_request=cr
            ).first()
            ChangeRequestAffectedItem.objects.create(
                tenant=tenant,
                change_request=other_cr,
                item_id=row.item_id,
            )
        finally:
            clear_request_tenant()

        assert (
            approver_client.post(_url(cr), {"force": True}, format="json").status_code
            == 200
        )
        response = approver_client.post(
            _url(other_cr), {"force": True}, format="json"
        )
        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# Scope budget — workspace dimension (deterministic daily cap)
# ---------------------------------------------------------------------------


def _rate_limited_settings(rate: str) -> dict[str, Any]:
    rates = dict(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])
    rates[_ANALYZE_SCOPE] = rate
    framework = dict(settings.REST_FRAMEWORK)
    framework["DEFAULT_THROTTLE_RATES"] = rates
    return framework


class TestWorkspaceBudget:
    def test_workspace_budget_is_shared_between_callers(
        self, tenant, workspace, cr_fixture
    ):
        """Two editors share one workspace budget: the third run is refused.

        The per-caller DRF throttle is deliberately not the subject here (each
        caller stays under it); the refusal must come from the workspace
        dimension, which is what makes the cap independent of head-count.
        """
        with override_settings(REST_FRAMEWORK=_rate_limited_settings("2/day")):
            cr, _root, _child = cr_fixture
            first_editor = _client(tenant, workspace, ROLE_EDITOR)
            second_editor = _client(tenant, workspace, ROLE_EDITOR)

            assert first_editor.post(_url(cr), {}, format="json").status_code == 200
            assert second_editor.post(_url(cr), {}, format="json").status_code == 200

            response = first_editor.post(_url(cr), {}, format="json")

        assert response.status_code == 429, response.content
        assert _error_code(response) == "CHANGE_IMPACT_RATE_LIMITED"
        details = response.json()["error"]["details"]
        assert details["dimension"] == "workspace"
        assert details["limit"] == 2

    def test_the_budget_is_per_workspace(
        self, tenant, workspace, other_workspace, cr_fixture
    ):
        """A spent target-workspace budget does not block another workspace."""
        with override_settings(REST_FRAMEWORK=_rate_limited_settings("1/day")):
            cr, _root, _child = cr_fixture
            first_editor = _client(tenant, workspace, ROLE_EDITOR)
            # A second caller of the SAME workspace: its own per-caller DRF
            # bucket is empty, so a 429 can only come from the workspace one.
            second_editor = _client(tenant, workspace, ROLE_EDITOR)
            other_editor = _client(tenant, other_workspace, ROLE_EDITOR)
            set_request_tenant(tenant.id)
            try:
                other_cr = ChangeRequest.objects.create(
                    tenant=tenant,
                    workspace_id=other_workspace.id,
                    title="Other workspace CR",
                    change_reason="analyze test",
                )
            finally:
                clear_request_tenant()

            assert first_editor.post(_url(cr), {}, format="json").status_code == 200
            refused = second_editor.post(_url(cr), {}, format="json")
            assert refused.status_code == 429, refused.content
            assert _error_code(refused) == "CHANGE_IMPACT_RATE_LIMITED"
            # Different workspace: its own bucket, still open.
            response = other_editor.post(_url(other_cr), {}, format="json")

        assert response.status_code == 200, response.content


# ---------------------------------------------------------------------------
# expected_change_set_version
# ---------------------------------------------------------------------------


class TestExpectedChangeSetVersion:
    def test_stale_version_answers_conflict_and_starts_no_run(
        self, editor_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        response = editor_client.post(
            _url(cr),
            {"expected_change_set_version": cr.version + 1},
            format="json",
        )

        assert response.status_code == 409, response.content
        assert _error_code(response) == "CONFLICT"
        assert not ChangeImpactRun.unscoped.filter(change_request=cr).exists()

    def test_matching_version_starts_the_run(self, editor_client, cr_fixture):
        cr, _root, _child = cr_fixture

        response = editor_client.post(
            _url(cr),
            {"expected_change_set_version": cr.version},
            format="json",
        )

        assert response.status_code == 200, response.content
        assert response.json()["run"]["status"] == "completed"

    def test_a_changed_change_request_makes_the_old_version_stale(
        self, tenant, editor_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture
        seen = cr.version
        set_request_tenant(tenant.id)
        try:
            cr.title = "renamed"
            cr.version = seen + 1
            cr.save(update_fields=["title", "modified_at", "version"])
        finally:
            clear_request_tenant()

        response = editor_client.post(
            _url(cr), {"expected_change_set_version": seen}, format="json"
        )

        assert response.status_code == 409, response.content
        assert _error_code(response) == "CONFLICT"


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class TestAudit:
    def test_analysis_writes_the_impact_analyze_audit_entry(
        self, editor_client, cr_fixture
    ):
        cr, _root, _child = cr_fixture

        response = editor_client.post(_url(cr), {"max_depth": 2}, format="json")

        assert response.status_code == 200, response.content
        run_id = response.json()["run"]["id"]
        entry = (
            AuditEntry.unscoped.filter(entity_id=cr.id, op="impact.analyze")
            .latest("timestamp")
        )
        assert entry.entity_type == "ChangeRequest"
        assert entry.details["run_id"] == run_id
        assert entry.details["force"] is False
        assert entry.details["roots_source"] == "change_set"
        assert entry.details["policy"] == response.json()["policy"]["effective"]
        assert entry.details["clamped"] == []


# ---------------------------------------------------------------------------
# Summary generation and the extended gate (spec §4.5 check 6 / AC-7)
# ---------------------------------------------------------------------------


def _extended_scenario(tenant: Tenant):
    """An ``extended`` workspace with the real CCB workflow and a ``draft`` CR.

    The gate only engages on ``extended``; the CR must exist through the
    service (that is what initializes its ``WorkflowItemState``), and it needs
    a change-set member so the analysis has roots.
    """
    set_request_tenant(tenant.id)
    try:
        workspace = make_workspace(
            tenant, name="Gate WS", preset={"name": "extended"}
        )
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=tenant.id
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="ccb_approval",
            item_type="ChangeRequest",
            tenant_id=tenant.id,
        )
        ctx = editor_ctx(tenant, workspace)
        cr = ChangeRequestService().create_change_request(
            workspace_id=workspace.id,
            title="Gate CR",
            ctx=ctx,
            description="gate description",
            change_reason="gate reason",
        )
        root = make_requirement(workspace, title="Gate root")
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(root.artifact_id),
        )
    finally:
        clear_request_tenant()
    return workspace, cr


def _submit(client: APIClient, cr: ChangeRequest):
    return client.post(
        f"/api/v1/change-requests/{cr.id}/transitions/",
        {"target_state": "submitted", "change_reason": "ready for CCB"},
        format="json",
    )


class TestSummaryGeneration:
    def test_manual_analysis_makes_the_gate_summary_check_pass(
        self, tenant: Tenant
    ):
        """A manual run is enough: `draft -> submitted` succeeds afterwards.

        The control call proves the gate is actually engaged in this
        workspace/preset (no run yet ⇒ ``CHANGE_IMPACT_MISSING``), so the
        successful second call is not a standard-tier no-op.
        """
        workspace, cr = _extended_scenario(tenant)
        client = _client(tenant, workspace, ROLE_EDITOR)

        blocked = _submit(client, cr)
        assert blocked.status_code == 409, blocked.content
        assert _error_code(blocked) == "CHANGE_IMPACT_MISSING"

        analyzed = client.post(_url(cr), {}, format="json")
        assert analyzed.status_code == 200, analyzed.content
        run_id = analyzed.json()["run"]["id"]

        submitted = _submit(client, cr)
        assert submitted.status_code == 200, submitted.content
        assert submitted.json()["new_state"] == "submitted"

        set_request_tenant(tenant.id)
        try:
            cr.refresh_from_db(
                fields=["impact_summary", "summary_run_id", "version"]
            )
        finally:
            clear_request_tenant()
        assert cr.impact_summary.strip()
        assert str(cr.summary_run_id) == run_id

    def test_failed_run_does_not_write_a_summary(
        self, editor_client, cr_fixture, monkeypatch
    ):
        """A failed run must not satisfy (or poison) the gate's summary check."""
        cr, _root, _child = cr_fixture
        monkeypatch.setattr(
            "application.change_impact_engine.capture_states",
            lambda *_args, **_kwargs: {},
        )

        response = editor_client.post(_url(cr), {}, format="json")

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["run"]["status"] == "failed"
        assert body["run"]["error"] == "capture_incomplete"
        assert body["summary"] == {"present": False, "summary_run_id": None}
        set_request_tenant(cr.tenant_id)
        try:
            cr.refresh_from_db(fields=["impact_summary", "summary_run_id"])
        finally:
            clear_request_tenant()
        assert cr.impact_summary == ""
        assert cr.summary_run_id is None
