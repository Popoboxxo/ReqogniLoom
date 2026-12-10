"""REST coverage for the tenant-wide workspace overview (Issue #2131).

``GET /api/v1/workspaces/overview/`` returns, per workspace of the caller's
tenant, four KPIs plus tenant totals — in a CONSTANT number of DB queries
(no per-workspace loop, no N+1). This module pins:

* the KPI semantics (open requirements/issue/CR-awaiting-approval, last
  activity) against a fixture with a known inventory;
* tenant isolation (a second tenant's workspaces never appear);
* the constant query count (N=5 vs N=50 workspaces → same query count);
* an empty tenant (all zero, no error);
* that a ``viewer`` may read the endpoint.

The metrics deliberately mirror the existing read semantics:

* ``open_requirements`` reuses ``workflow.services.terminal_positive_states``
  — "not in a terminal-positive state of the workspace's active Requirement
  workflow" — the same rule ``workspace.get_context`` reports as
  ``open_requirements_count`` (SYSTEMAUDIT SA-56).
* ``open_issues`` excludes the Issue workflow's terminal-positive state
  ("closed") AND its outdated-equivalent state ("wontfix").
* ``change_requests_awaiting_approval`` counts the states that are neither the
  initial state, nor terminal-positive, nor outdated-equivalent — derived from
  the workspace's actual ``ccb_approval`` graph ("submitted"/"under_review"),
  never hardcoded.
"""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    Artifact,
    ChangeRequest,
    Issue,
    Requirement,
    Tenant,
    User,
    Workspace,
)
from workflow.definition_store import PRESET_SCHEMAS
from workflow.models import WorkflowEngineDefinition, WorkflowItemState

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"
#: Preset cache/logic is per workspace; the standard Requirement preset has
#: {"draft", "approved", "released", "deprecated"} with approved/released as
#: the terminal-positive states.
_REQ_PRESET = "standard"


# ---------------------------------------------------------------------------
# Scaffolding
# ---------------------------------------------------------------------------


def _tenant(name: str) -> Tenant:
    suffix = uuid.uuid4().hex[:8]
    return Tenant.objects.create(
        name=f"{name}-{suffix}", slug=f"{name.lower()}-{suffix}", is_active=True
    )


def _user(tenant: Tenant, role_label: str) -> User:
    suffix = uuid.uuid4().hex[:8]
    user = User.objects.create(
        username=f"{role_label}-{suffix}",
        email=f"{role_label}-{suffix}@t.test",
        tenant=tenant,
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])
    return user


def _workspace(tenant: Tenant, name: str) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name=name, preset={"name": _REQ_PRESET}
        )
    finally:
        clear_request_tenant()


def _client(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _definition(tenant: Tenant, workspace: Workspace, item_type: str, preset: str):
    set_request_tenant(tenant.id)
    try:
        return WorkflowEngineDefinition.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            item_type=item_type,
            preset=preset,
            workflow_json=PRESET_SCHEMAS[preset],
            is_custom=False,
        )
    finally:
        clear_request_tenant()


def _ensure_definitions(tenant: Tenant, workspace: Workspace) -> None:
    _definition(tenant, workspace, "Requirement", _REQ_PRESET)
    _definition(tenant, workspace, "Issue", "issue_default")
    _definition(tenant, workspace, "ChangeRequest", "ccb_approval")


def _requirement(
    tenant: Tenant, workspace: Workspace, title: str, state: str
) -> Requirement:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
        )
        req = Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title=title,
        )
        definition = WorkflowEngineDefinition.objects.get(
            workspace_id=workspace.id, item_type="Requirement"
        )
        WorkflowItemState.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            item_id=req.id,
            item_type="Requirement",
            definition=definition,
            current_state=state,
        )
        return req
    finally:
        clear_request_tenant()


def _issue(tenant: Tenant, workspace: Workspace, title: str, state: str) -> Issue:
    set_request_tenant(tenant.id)
    try:
        issue = Issue.objects.create(
            tenant=tenant, workspace_id=workspace.id, title=title
        )
        definition = WorkflowEngineDefinition.objects.get(
            workspace_id=workspace.id, item_type="Issue"
        )
        WorkflowItemState.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            item_id=issue.id,
            item_type="Issue",
            definition=definition,
            current_state=state,
        )
        return issue
    finally:
        clear_request_tenant()


def _change_request(
    tenant: Tenant, workspace: Workspace, title: str, state: str
) -> ChangeRequest:
    set_request_tenant(tenant.id)
    try:
        cr = ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title=title
        )
        definition = WorkflowEngineDefinition.objects.get(
            workspace_id=workspace.id, item_type="ChangeRequest"
        )
        WorkflowItemState.objects.create(
            tenant=tenant,
            workspace_id=workspace.id,
            item_id=cr.id,
            item_type="ChangeRequest",
            definition=definition,
            current_state=state,
        )
        return cr
    finally:
        clear_request_tenant()


def _scenario(role: str = ROLE_VIEWER):
    """Tenant with one known-inventory workspace + one empty workspace."""
    tenant = _tenant("overview")
    user = _user(tenant, "ovw")
    populated = _workspace(tenant, "Populated")
    empty = _workspace(tenant, "Empty")
    _ensure_definitions(tenant, populated)
    _ensure_definitions(tenant, empty)

    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=populated, role=role
        )
        # #2341: the overview only counts readable workspaces, so the caller
        # needs a role in the empty one too for it to appear.
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=empty, role=role
        )
    finally:
        clear_request_tenant()

    # Requirements: 2 open (draft), 1 approved, 1 released, 1 deprecated.
    # "deprecated" is outdated-equivalent but NOT terminal-positive per
    # terminal_positive_states, so it still counts as open (mirrors
    # count_open_requirements). → open_requirements == 2 + 1 = 3.
    _requirement(tenant, populated, "R1", "draft")
    _requirement(tenant, populated, "R2", "draft")
    _requirement(tenant, populated, "R3", "approved")
    _requirement(tenant, populated, "R4", "released")
    _requirement(tenant, populated, "R5", "deprecated")

    # Issues: open, in_progress, resolved, closed, wontfix.
    # open/excludes only terminal-positive {closed} + outdated-equivalent
    # {wontfix}. → open_issues == open + in_progress + resolved = 3.
    _issue(tenant, populated, "I1", "open")
    _issue(tenant, populated, "I2", "in_progress")
    _issue(tenant, populated, "I3", "resolved")
    _issue(tenant, populated, "I4", "closed")
    _issue(tenant, populated, "I5", "wontfix")

    # CRs: draft, submitted, under_review, approved, rejected.
    # awaiting-approval == states - {initial draft} - terminal {approved,
    # implemented} - outdated {rejected} → {submitted, under_review} = 2.
    _change_request(tenant, populated, "C1", "draft")
    _change_request(tenant, populated, "C2", "submitted")
    _change_request(tenant, populated, "C3", "under_review")
    _change_request(tenant, populated, "C4", "approved")
    _change_request(tenant, populated, "C5", "rejected")

    return tenant, user, populated, empty


# ---------------------------------------------------------------------------
# KPI semantics
# ---------------------------------------------------------------------------


def test_overview_returns_per_workspace_kpis_and_totals() -> None:
    tenant, user, populated, empty = _scenario()

    resp = _client(user).get("/api/v1/workspaces/overview/")

    assert resp.status_code == 200, resp.content
    body = resp.json()
    rows = {row["workspace_id"]: row for row in body["workspaces"]}
    assert set(rows) == {str(populated.id), str(empty.id)}

    pop = rows[str(populated.id)]
    assert pop["open_requirements"] == 3
    assert pop["open_issues"] == 3
    assert pop["change_requests_awaiting_approval"] == 2
    assert pop["last_activity_at"] is not None

    zero = rows[str(empty.id)]
    assert zero["open_requirements"] == 0
    assert zero["open_issues"] == 0
    assert zero["change_requests_awaiting_approval"] == 0
    assert zero["last_activity_at"] is None

    totals = body["totals"]
    assert totals["workspaces"] == 2
    assert totals["open_requirements"] == 3
    assert totals["open_issues"] == 3
    assert totals["change_requests_awaiting_approval"] == 2
    assert totals["active_workspaces_30d"] == 1


def test_viewer_may_read_the_overview() -> None:
    _tenant_, user, _populated, _empty = _scenario(role=ROLE_VIEWER)

    resp = _client(user).get("/api/v1/workspaces/overview/")

    assert resp.status_code == 200, resp.content


def test_overview_without_token_returns_401() -> None:
    assert APIClient().get("/api/v1/workspaces/overview/").status_code == 401


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


def test_overview_only_counts_readable_workspaces() -> None:
    """#2341: a workspace the caller holds no role in is not in the overview."""
    tenant = _tenant("readable")
    user = _user(tenant, "member")
    readable = _workspace(tenant, "Readable")
    unreadable = _workspace(tenant, "Unreadable")
    _ensure_definitions(tenant, readable)
    _ensure_definitions(tenant, unreadable)
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=readable, role=ROLE_VIEWER
        )
    finally:
        clear_request_tenant()

    resp = _client(user).get("/api/v1/workspaces/overview/")

    assert resp.status_code == 200, resp.content
    ids = {row["workspace_id"] for row in resp.json()["workspaces"]}
    assert ids == {str(readable.id)}
    assert str(unreadable.id) not in ids


def test_overview_never_leaks_another_tenants_workspaces() -> None:
    _, user, workspace, _ = _scenario()

    other_tenant = _tenant("foreign")
    other_user = _user(other_tenant, "foreign")
    foreign_ws = _workspace(other_tenant, "Foreign WS")
    _ensure_definitions(other_tenant, foreign_ws)
    _requirement(other_tenant, foreign_ws, "F1", "draft")
    set_request_tenant(other_tenant.id)
    try:
        UserRole.objects.create(
            tenant=other_tenant, user=other_user, workspace=foreign_ws, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()

    resp = _client(user).get("/api/v1/workspaces/overview/")
    assert resp.status_code == 200, resp.content
    ids = {row["workspace_id"] for row in resp.json()["workspaces"]}
    assert str(workspace.id) in ids
    assert str(foreign_ws.id) not in ids, "another tenant's workspace leaked"


# ---------------------------------------------------------------------------
# Empty tenant
# ---------------------------------------------------------------------------


def test_empty_tenant_returns_zero_totals_without_error() -> None:
    """A tenant whose workspace has no artifacts reports 0, never an error.

    RBAC requires at least one role to read ``/workspaces/`` at all, so the
    tenant cannot be *entirely* role-less; "empty" here means "no artifacts",
    which is the state the KPI sums must survive without raising or yielding
    ``NaN``.
    """
    tenant = _tenant("empty-tenant")
    user = _user(tenant, "empty")
    workspace = _workspace(tenant, "Empty WS")
    _ensure_definitions(tenant, workspace)
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        clear_request_tenant()

    resp = _client(user).get("/api/v1/workspaces/overview/")

    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert len(body["workspaces"]) == 1
    assert body["workspaces"][0]["open_requirements"] == 0
    assert body["workspaces"][0]["open_issues"] == 0
    assert body["workspaces"][0]["change_requests_awaiting_approval"] == 0
    assert body["workspaces"][0]["last_activity_at"] is None
    assert body["totals"] == {
        "workspaces": 1,
        "open_requirements": 0,
        "open_issues": 0,
        "change_requests_awaiting_approval": 0,
        "active_workspaces_30d": 0,
    }


# ---------------------------------------------------------------------------
# Constant query count (no N+1)
# ---------------------------------------------------------------------------


def _fill(total_workspaces: int) -> tuple[Tenant, User]:
    tenant = _tenant(f"n{total_workspaces}")
    user = _user(tenant, f"n{total_workspaces}")
    first = None
    for i in range(total_workspaces):
        ws = _workspace(tenant, f"WS {i}")
        if first is None:
            first = ws
        _ensure_definitions(tenant, ws)
        _requirement(tenant, ws, "R", "draft")
    assert first is not None
    set_request_tenant(tenant.id)
    try:
        # #2341: every workspace must be readable by the caller, otherwise the
        # overview would collapse to one row and this test would no longer
        # measure the query count's independence from the workspace COUNT.
        for ws in Workspace.objects.filter(tenant=tenant):
            UserRole.objects.create(
                tenant=tenant, user=user, workspace=ws, role=ROLE_ADMIN
            )
    finally:
        clear_request_tenant()
    return tenant, user


def _count_overview_queries(user: User) -> int:
    client = _client(user)
    # Warm up caches that are constant per process (auth, preset registry).
    client.get("/api/v1/workspaces/overview/")
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get("/api/v1/workspaces/overview/")
    assert resp.status_code == 200, resp.content
    return len(ctx.captured_queries)


def test_query_count_is_constant_in_the_number_of_workspaces() -> None:
    _, user_5 = _fill(5)
    _, user_50 = _fill(50)

    few = _count_overview_queries(user_5)
    many = _count_overview_queries(user_50)

    print(f"\nworkspace-overview query count: 5 ws={few}, 50 ws={many}")

    assert few == many, (
        "workspace overview query count grew with the number of workspaces "
        f"(5 ws → {few} queries, 50 ws → {many} queries); this is an N+1"
    )
