"""REST-level coverage for WorkspaceViewSet (views.py).

leaf_id : COMP-RA-WS (WorkspaceViewSet)
req_id  : REQ-L2-RF-007, REQ-L2-RF-012, REQ-L1-042, REQ-176

The captcha hard-delete paths are already pinned by ``test_workspace_delete*``;
this module covers the remaining handler surface through the real middleware
stack (JWT, RBAC, service layer, test database):

  - ``list``/``retrieve`` happy paths plus the cross-tenant read fence;
  - ``create`` validation (serializer errors, unusable ``preset`` shapes);
  - ``partial_update`` field forwarding, the ``is_active`` lifecycle toggle
    (including every ``_coerce_bool`` acceptance/refusal branch) and the
    "no recognized field" pass-through;
  - ``set_preset``/``clone``/``close``/``reactivate`` action contracts.
"""
from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ROLE_APPROVER, ROLE_EDITOR, ROLE_VIEWER, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace
from presets.models import WorkspacePresetConfig

pytestmark = pytest.mark.django_db

_PASSWORD = "hunter2pass"


def _scenario() -> tuple[Tenant, User, Workspace]:
    """Create a tenant with one admin user and one Extended-preset workspace."""
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(name=f"T-{suffix}", slug=f"ws-{suffix}", is_active=True)
    user = User.objects.create(
        username=f"ws-{suffix}", email=f"ws-{suffix}@t.test", tenant=tenant
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])

    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="WS Roundtrip", preset={"name": "extended"}
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()
    return tenant, user, workspace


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


# ---------------------------------------------------------------------------
# Auth + read surface
# ---------------------------------------------------------------------------


def test_list_without_token_returns_401() -> None:
    assert APIClient().get("/api/v1/workspaces/").status_code == 401


def test_list_returns_only_the_callers_tenant_workspaces() -> None:
    _, user, workspace = _scenario()
    _, _, other_ws = _scenario()

    resp = _client(user).get("/api/v1/workspaces/")

    assert resp.status_code == 200, resp.content
    ids = [row["id"] for row in resp.json()["results"]]
    assert str(workspace.id) in ids
    assert str(other_ws.id) not in ids, "another tenant's workspace leaked"


def _list_query_count(client: APIClient) -> int:
    with CaptureQueriesContext(connection) as captured:
        resp = client.get("/api/v1/workspaces/")
    assert resp.status_code == 200, resp.content
    return len(captured)


def test_list_query_count_does_not_grow_with_the_row_count() -> None:
    """#2343: ``preset_config`` is joined, not fetched once per workspace.

    ``_workspace_to_dict`` reads the reverse OneToOne ``ws.preset_config`` for
    every row; without ``select_related`` the list page issued one extra query
    per serialized workspace. The count must be identical for 1 and 60 rows.
    """
    tenant, user, workspace = _scenario()
    client = _client(user)
    # One workspace carries a preset config, so the JOIN's non-null branch is
    # exercised too — not just the NULL side of the LEFT OUTER JOIN.
    set_request_tenant(tenant.id)
    try:
        WorkspacePresetConfig.objects.create(
            tenant=tenant,
            workspace=workspace,
            active_tier="standard",
            terminology_profile="se_mode",
        )
    finally:
        clear_request_tenant()
    # Warm the one-time caches (auth, translations) so both measurements are
    # taken on an equally warm process.
    client.get("/api/v1/workspaces/")
    one_row = _list_query_count(client)

    set_request_tenant(tenant.id)
    try:
        for index in range(59):
            Workspace.objects.create(tenant=tenant, name=f"WS bulk {index}")
    finally:
        clear_request_tenant()

    many_rows = _list_query_count(client)
    assert many_rows == one_row, (
        f"list query count grew from {one_row} to {many_rows} with 60 "
        "workspaces (N+1 on ws.preset_config?)"
    )


def test_retrieve_and_unknown_id_contract() -> None:
    _, user, workspace = _scenario()
    client = _client(user)

    ok = client.get(f"/api/v1/workspaces/{workspace.id}/")
    assert ok.status_code == 200, ok.content
    assert ok.json()["name"] == "WS Roundtrip"

    missing = client.get(f"/api/v1/workspaces/{uuid.uuid4()}/")
    assert missing.status_code == 404, missing.content
    assert missing.json()["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------
# #2341: GET /workspaces/ is exactly the readable set
# ---------------------------------------------------------------------------


def _second_workspace(tenant: Tenant) -> Workspace:
    set_request_tenant(tenant.id)
    try:
        return Workspace.objects.create(tenant=tenant, name="Second WS", preset={})
    finally:
        clear_request_tenant()


def _member_scenario() -> tuple[Tenant, User, Workspace, Workspace]:
    """Tenant + user holding a role in the first workspace only."""
    tenant, user, first = _scenario()
    return tenant, user, first, _second_workspace(tenant)


def _listed_ids(user: User) -> set[str]:
    resp = _client(user).get("/api/v1/workspaces/")
    assert resp.status_code == 200, resp.content
    return {row["id"] for row in resp.json()["results"]}


def test_list_only_returns_workspaces_with_a_role() -> None:
    """A member sees their workspace, not every workspace of the tenant."""
    _, user, first, second = _member_scenario()

    assert _listed_ids(user) == {str(first.id)}
    assert str(second.id) not in _listed_ids(user)


def test_list_includes_all_workspaces_for_a_tenant_admin_without_user_role() -> None:
    """Tenant-admin elevation: no workspace role is needed to see the tenant."""
    tenant, user, first, second = _member_scenario()
    set_request_tenant(tenant.id)
    try:
        from auth_tenancy.models import TenantRole

        TenantRole.objects.create(tenant=tenant, user=user, role=TenantRole.ROLE_ADMIN)
    finally:
        clear_request_tenant()

    assert _listed_ids(user) == {str(first.id), str(second.id)}


def _grant(tenant: Tenant, user: User, workspace: Workspace, role: str) -> None:
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        clear_request_tenant()


def test_list_excludes_a_suspended_role() -> None:
    """Suspension removes read authority for that workspace only.

    The caller keeps an active role in the second workspace (so the RBAC
    matrix admits the request); the suspended assignment must still drop the
    first workspace from the listed set.
    """
    from django.utils import timezone

    tenant, user, first, second = _member_scenario()
    _grant(tenant, user, second, ROLE_EDITOR)
    set_request_tenant(tenant.id)
    try:
        UserRole.objects.filter(user=user, workspace=first).update(
            suspended_at=timezone.now()
        )
    finally:
        clear_request_tenant()

    assert _listed_ids(user) == {str(second.id)}


def test_non_member_keeps_detail_read_but_workspace_scoped_endpoints_deny() -> None:
    """#2341: ``get_workspace`` stays a tenant-wide metadata read.

    Only the LIST is narrowed: a tenant member without a role in a workspace
    can still read its metadata by id, while workspace-scoped endpoints
    (here: the workspace banner) keep their own RBAC denial. A foreign
    tenant's workspace stays invisible (404).
    """
    tenant, user, _first, second = _member_scenario()
    other_tenant, _other_user, foreign = _scenario()
    assert other_tenant.id != tenant.id
    client = _client(user)

    detail = client.get(f"/api/v1/workspaces/{second.id}/")
    assert detail.status_code == 200, detail.content

    banner = client.get(f"/api/v1/workspaces/{second.id}/banner/")
    assert banner.status_code == 403, banner.content

    foreign_detail = client.get(f"/api/v1/workspaces/{foreign.id}/")
    assert foreign_detail.status_code == 404, foreign_detail.content


# ---------------------------------------------------------------------------
# create — serializer validation and preset-shape handling
# ---------------------------------------------------------------------------


def test_create_without_name_returns_400() -> None:
    _, user, _ = _scenario()
    resp = _client(user).post("/api/v1/workspaces/", {"preset": "standard"}, format="json")

    assert resp.status_code == 400, resp.content
    fields = {d["field"] for d in resp.json()["error"]["details"]}
    assert "name" in fields


def test_create_with_unusable_preset_object_returns_400() -> None:
    """GH-411 accepts a tier string or an object carrying one — nothing else."""
    _, user, _ = _scenario()
    resp = _client(user).post(
        "/api/v1/workspaces/", {"name": "WS X", "preset": {"-color": "blue"}}, format="json"
    )

    assert resp.status_code == 400, resp.content
    assert "preset must be" in resp.json()["error"]["message"]


def test_create_roundtrips_the_resolved_preset_object_shape() -> None:
    """A client may POST back the resolved ``{"tier": ...}`` shape it GETs."""
    _, user, _ = _scenario()
    resp = _client(user).post(
        "/api/v1/workspaces/",
        {"name": "WS Tier Object", "preset": {"tier": "standard", "name": "standard"}},
        format="json",
    )

    assert resp.status_code == 201, resp.content
    assert resp.json()["preset"]["tier"] == "standard"


# ---------------------------------------------------------------------------
# #2297 — Workspace.description is readable and writable over REST
#
# The column has existed since migration 0058_workspace_description, but it was
# absent from both ``WorkspaceSerializer`` and ``_workspace_to_dict``, so every
# write answered 400 "Unknown field." and every read silently omitted the key.
# ---------------------------------------------------------------------------


def test_2297_workspace_description_readable() -> None:
    """GET (list *and* retrieve) publishes ``description``."""
    _, user, workspace = _scenario()
    metadata = Workspace.unscoped.filter(id=workspace.id)
    metadata.update(description="Human-readable summary")
    client = _client(user)

    detail = client.get(f"/api/v1/workspaces/{workspace.id}/")
    assert detail.status_code == 200, detail.content
    assert detail.json()["description"] == "Human-readable summary"

    listing = client.get("/api/v1/workspaces/")
    assert listing.status_code == 200, listing.content
    row = next(
        r for r in listing.json()["results"] if r["id"] == str(workspace.id)
    )
    assert row["description"] == "Human-readable summary"


def test_2297_workspace_description_is_empty_string_by_default() -> None:
    """A workspace that never set it reports ``""``, not a missing key."""
    _, user, workspace = _scenario()
    resp = _client(user).get(f"/api/v1/workspaces/{workspace.id}/")

    assert resp.status_code == 200, resp.content
    assert resp.json()["description"] == ""


def test_2297_workspace_description_writable_on_create() -> None:
    """POST /workspaces/ no longer answers 400 "Unknown field." for it."""
    _, user, _ = _scenario()
    resp = _client(user).post(
        "/api/v1/workspaces/",
        {"name": "WS Described", "description": "Created with a description"},
        format="json",
    )

    assert resp.status_code == 201, resp.content
    assert resp.json()["description"] == "Created with a description"
    stored = Workspace.unscoped.get(name="WS Described")
    assert stored.description == "Created with a description"


def test_2297_workspace_description_writable_on_create_without_it() -> None:
    """Omitting it on create keeps the model default instead of a 400."""
    _, user, _ = _scenario()
    resp = _client(user).post(
        "/api/v1/workspaces/", {"name": "WS Undescribed"}, format="json"
    )

    assert resp.status_code == 201, resp.content
    assert resp.json()["description"] == ""


def test_2297_workspace_description_writable_on_patch() -> None:
    """PATCH accepts it, echoes it back and persists it."""
    _, user, workspace = _scenario()
    client = _client(user)

    resp = client.patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"description": "First description"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    assert resp.json()["description"] == "First description"
    workspace.refresh_from_db()
    assert workspace.description == "First description"

    # An empty string is a legal clear, not a validation error (blank=True).
    cleared = client.patch(
        f"/api/v1/workspaces/{workspace.id}/", {"description": ""}, format="json"
    )
    assert cleared.status_code == 200, cleared.content
    assert cleared.json()["description"] == ""


def test_2297_workspace_description_is_trimmed() -> None:
    """Surrounding whitespace is stripped, as for every free-text field."""
    _, user, workspace = _scenario()
    client = _client(user)

    created = client.post(
        "/api/v1/workspaces/",
        {"name": "WS Trimmed Create", "description": "  padded  "},
        format="json",
    )
    assert created.status_code == 201, created.content
    assert created.json()["description"] == "padded"

    patched = client.patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"description": "\n  also padded \t"},
        format="json",
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["description"] == "also padded"


def test_2297_workspace_description_omitted_on_patch_is_unchanged() -> None:
    """Partial-update semantics: an absent key must not clear the value."""
    _, user, workspace = _scenario()
    Workspace.unscoped.filter(id=workspace.id).update(description="keep me")
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/", {"name": "WS Renamed"}, format="json"
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["description"] == "keep me"
    workspace.refresh_from_db()
    assert workspace.description == "keep me"


def test_2297_workspace_description_rejects_markup() -> None:
    """The free-text policy (#269) applies: markup is rejected, not stripped."""
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"description": "<script>alert(1)</script>"},
        format="json",
    )

    assert resp.status_code == 400, resp.content
    assert "description" in {d["field"] for d in resp.json()["error"]["details"]}


# ---------------------------------------------------------------------------
# partial_update — metadata, lifecycle toggle and the pass-through branch
# ---------------------------------------------------------------------------


def test_patch_updates_name_and_serializes_the_result() -> None:
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"name": "WS Renamed", "language": "en"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["name"] == "WS Renamed"


def test_patch_with_only_unknown_fields_returns_current_state() -> None:
    """A body with no recognized field is not an error — it is a no-op read."""
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/", {"ai_prompts": {"x": 1}}, format="json"
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["id"] == str(workspace.id)


def test_patch_with_non_boolean_is_active_returns_400() -> None:
    """``_coerce_bool`` refuses: a non-boolean must not be silently truthy."""
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/", {"is_active": "maybe"}, format="json"
    )

    assert resp.status_code == 400, resp.content
    assert resp.json()["error"]["message"] == "is_active must be a boolean"


def test_patch_string_lifecycle_toggles_close_and_reactivate() -> None:
    """``"off"``/``"yes"`` strings ride the same close/reactivate service calls."""
    _, user, workspace = _scenario()
    client = _client(user)

    closed = client.patch(
        f"/api/v1/workspaces/{workspace.id}/", {"is_active": "off"}, format="json"
    )
    assert closed.status_code == 200, closed.content
    assert closed.json()["is_active"] is False
    assert closed.json()["closed_at"] is not None

    reopened = client.patch(
        f"/api/v1/workspaces/{workspace.id}/", {"is_active": "yes"}, format="json"
    )
    assert reopened.status_code == 200, reopened.content
    assert reopened.json()["is_active"] is True


def test_patch_integer_is_active_is_coerced() -> None:
    """DRF-BooleanField-compatible ``0``/``1`` integers are accepted."""
    _, user, workspace = _scenario()
    client = _client(user)

    closed = client.patch(
        f"/api/v1/workspaces/{workspace.id}/", {"is_active": 0}, format="json"
    )
    assert closed.status_code == 200, closed.content
    assert closed.json()["is_active"] is False

    reopened = client.patch(
        f"/api/v1/workspaces/{workspace.id}/", {"is_active": 1}, format="json"
    )
    assert reopened.status_code == 200, reopened.content
    assert reopened.json()["is_active"] is True


def test_patch_unknown_workspace_returns_404() -> None:
    _, user, _ = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{uuid.uuid4()}/", {"name": "x"}, format="json"
    )
    assert resp.status_code == 404, resp.content


@pytest.mark.parametrize("role", [ROLE_EDITOR, ROLE_APPROVER, ROLE_VIEWER])
def test_patch_workspace_requires_workspace_config(role: str) -> None:
    """#2601: metadata is workspace configuration, so only an admin may write.

    The QA matrix showed editor AND approver changing a workspace although the
    workspace permission definition reserves ``workspace_config`` for admins;
    a viewer must stay denied as before. The 403 comes from the service gate,
    so MCP ``workspace.update`` is covered by the same rule.
    """
    tenant, _admin, workspace = _scenario()
    suffix = uuid.uuid4().hex[:8]
    set_request_tenant(tenant.id)
    try:
        user = User.objects.create(
            username=f"cfg-{role}-{suffix}",
            email=f"cfg-{role}-{suffix}@t.test",
            tenant=tenant,
        )
        user.set_password(_PASSWORD)
        user.save(update_fields=["password"])
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=role
        )
    finally:
        clear_request_tenant()

    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"description": "QA-MATRIX-TEST"},
        format="json",
    )

    assert resp.status_code == 403, resp.content
    workspace.refresh_from_db()
    assert workspace.description != "QA-MATRIX-TEST"


def test_patch_workspace_allowed_for_admin() -> None:
    """The admin role keeps the write path (control for the 403 matrix above)."""
    _, user, workspace = _scenario()

    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/",
        {"description": "admin edit"},
        format="json",
    )

    assert resp.status_code == 200, resp.content
    assert resp.json()["description"] == "admin edit"


def test_patch_of_foreign_tenant_workspace_is_refused() -> None:
    """Cross-tenant write fence on the metadata route."""
    _, user, _ = _scenario()
    _, _, foreign = _scenario()

    resp = _client(user).patch(
        f"/api/v1/workspaces/{foreign.id}/", {"name": "hijacked"}, format="json"
    )
    assert resp.status_code in (403, 404), resp.content


# ---------------------------------------------------------------------------
# Action endpoints: preset / clone / close / reactivate
# ---------------------------------------------------------------------------


def test_set_preset_switches_the_active_tier() -> None:
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/preset/", {"preset": "minimal"}, format="json"
    )

    assert resp.status_code == 200, resp.content
    assert resp.json() == {"id": str(workspace.id), "preset": "minimal"}


def test_set_preset_with_unusable_shape_returns_400() -> None:
    _, user, workspace = _scenario()
    resp = _client(user).patch(
        f"/api/v1/workspaces/{workspace.id}/preset/", {"preset": 42}, format="json"
    )

    assert resp.status_code == 400, resp.content
    assert "preset must be" in resp.json()["error"]["message"]


def test_set_preset_of_foreign_tenant_workspace_returns_403() -> None:
    """SYSTEMAUDIT-2026-08-27 AP-6 M-1: the gate's CrossTenantWorkspaceError
    must surface as 403, not fall through to a masked 500."""
    _, user, _ = _scenario()
    _, _, foreign = _scenario()

    resp = _client(user).patch(
        f"/api/v1/workspaces/{foreign.id}/preset/", {"preset": "standard"}, format="json"
    )

    assert resp.status_code == 403, resp.content
    assert resp.json()["error"]["code"] == "PERMISSION_DENIED"


def test_clone_requires_target_name() -> None:
    _, user, workspace = _scenario()
    resp = _client(user).post(
        f"/api/v1/workspaces/{workspace.id}/clone/", {"target_name": "   "}, format="json"
    )

    assert resp.status_code == 400, resp.content
    assert resp.json()["error"]["message"] == "target_name is required"


def test_clone_creates_a_new_workspace_with_the_requested_name() -> None:
    _, user, workspace = _scenario()
    resp = _client(user).post(
        f"/api/v1/workspaces/{workspace.id}/clone/",
        {"target_name": "WS Clone"},
        format="json",
    )

    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["name"] == "WS Clone"
    assert body["id"] != str(workspace.id)


def test_close_and_reactivate_actions_manage_the_lifecycle() -> None:
    _, user, workspace = _scenario()
    client = _client(user)

    closed = client.post(f"/api/v1/workspaces/{workspace.id}/close/", {}, format="json")
    assert closed.status_code == 200, closed.content
    assert closed.json()["is_active"] is False

    revived = client.post(
        f"/api/v1/workspaces/{workspace.id}/reactivate/", {}, format="json"
    )
    assert revived.status_code == 200, revived.content
    assert revived.json()["is_active"] is True


def test_close_of_unknown_workspace_returns_404() -> None:
    _, user, _ = _scenario()
    resp = _client(user).post(
        f"/api/v1/workspaces/{uuid.uuid4()}/close/", {}, format="json"
    )
    assert resp.status_code == 404, resp.content
