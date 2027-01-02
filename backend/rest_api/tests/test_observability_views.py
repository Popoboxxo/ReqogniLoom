"""Issue #2752 — observability REST endpoints (read-only)."""

from __future__ import annotations

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, UserRole
from context_graph.models import ContextEdge, WorkspaceContextSettings
from memory.models import MemoryEntry
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Tenant, TraceLink, User, Workspace

_JWT_KEY = "test-secret-not-a-real-key"
_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET=_JWT_KEY,
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def obs_env(db):
    tenant = Tenant.objects.create(name="Obs T", slug="obs-t", is_active=True)
    admin = User.objects.create(username="obsadmin", email="obsadmin@t.test", tenant=tenant)
    admin.set_password("obspass123")
    admin.save(update_fields=["password"])
    editor = User.objects.create(username="obseditor", email="obseditor@t.test", tenant=tenant)
    editor.set_password("obspass123")
    editor.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        ws = Workspace.objects.create(tenant=tenant, name="Obs WS")
        UserRole.objects.create(tenant=tenant, user=admin, workspace=ws, role=ROLE_ADMIN)
        UserRole.objects.create(tenant=tenant, user=editor, workspace=ws, role=ROLE_EDITOR)
        a1 = Artifact.objects.create(tenant=tenant, workspace=ws, artifact_type="Requirement")
        a2 = Artifact.objects.create(tenant=tenant, workspace=ws, artifact_type="TestCase")
        TraceLink.objects.create(
            tenant=tenant,
            source=a2,
            target=a1,
            link_type="verifies",
        )
        ContextEdge.objects.create(
            tenant=tenant,
            source=a1,
            target=a2,
            edge_kind="related",
            origin="derived-glossary",
            confidence=1.0,
            evidence={"term_name": "auth"},
            generator="glossary-v1",
        )
        WorkspaceContextSettings.objects.create(
            tenant=tenant,
            workspace=ws,
            enabled=True,
            enabled_generators=["glossary"],
            node_count=2,
            edge_count=1,
        )
        MemoryEntry.objects.create(
            tenant=tenant,
            workspace=ws,
            scope=MemoryEntry.SCOPE_WORKSPACE,
            content="Use token auth for API.",
            confidence=0.9,
        )
        yield {"tenant": tenant, "workspace": ws, "admin": admin, "editor": editor, "a1": a1, "a2": a2}
    finally:
        clear_request_tenant()


def _login(client: APIClient, username: str) -> str:
    resp = client.post("/api/v1/auth/login/", {"username": username, "password": "obspass123"}, format="json")
    assert resp.status_code == 200, resp.content
    return resp.json()["token"]


def _auth(client: APIClient, token: str) -> None:
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")


@override_settings(**_JWT_OVERRIDES)
def test_artifact_context_returns_hard_and_soft_edges(obs_env):
    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    a1 = obs_env["a1"]

    resp = client.get(f"/api/v1/artifacts/{a1.id}/context/")

    assert resp.status_code == 200
    body = resp.json()
    assert body["artifact"]["artifact_id"] == str(a1.id)
    assert isinstance(body["upstream"], list)
    assert isinstance(body["downstream"], list)
    assert len(body["semantic"]) == 1
    assert body["semantic"][0]["edge_kind"] == "related"
    assert "generated_at" in body


@override_settings(**_JWT_OVERRIDES)
def test_workspace_context_graph_edges_returns_edges(obs_env):
    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    ws = obs_env["workspace"]

    resp = client.get(f"/api/v1/workspaces/{ws.id}/context-graph/edges/")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["edges"][0]["origin"] == "derived-glossary"
    assert body["edges"][0]["source_title"] is not None


@override_settings(**_JWT_OVERRIDES)
def test_workspace_observability_summary_returns_aggregates(obs_env):
    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    ws = obs_env["workspace"]

    resp = client.get(f"/api/v1/workspaces/{ws.id}/observability/")

    assert resp.status_code == 200
    body = resp.json()
    assert body["workspace_id"] == str(ws.id)
    assert body["memory"]["total_entries"] == 1
    assert body["trace"]["total_links"] == 1
    assert "context_graph" in body
    assert "derivation" in body
    assert isinstance(body["warnings"], list)


@override_settings(**_JWT_OVERRIDES)
def test_artifact_context_404_for_unknown(obs_env):
    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    resp = client.get("/api/v1/artifacts/00000000-0000-0000-0000-000000000000/context/")
    assert resp.status_code == 404


# --- authorization / negative tests (#2752) ---------------------------------

def _make_other_workspace_user(obs_env, *, with_other_membership: bool):
    # Create a same-tenant user with no role in obs_env['workspace'].
    tenant = obs_env["tenant"]
    uname = "obsother" + ("ws" if with_other_membership else "none")
    other = User.objects.create(username=uname, email=f"{uname}@t.test", tenant=tenant)
    other.set_password("obspass123")
    other.save(update_fields=["password"])
    if with_other_membership:
        set_request_tenant(tenant.id)
        try:
            ws2 = Workspace.objects.create(tenant=tenant, name="Obs WS Other")
            UserRole.objects.create(tenant=tenant, user=other, workspace=ws2, role=ROLE_EDITOR)
        finally:
            clear_request_tenant()
    return uname


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize("path_kind", ["artifact", "edges", "summary"])
def test_observability_endpoints_require_authentication(obs_env, path_kind):
    client = APIClient()  # no auth
    ws = obs_env["workspace"]
    a1 = obs_env["a1"]
    paths = {
        "artifact": f"/api/v1/artifacts/{a1.id}/context/",
        "edges": f"/api/v1/workspaces/{ws.id}/context-graph/edges/",
        "summary": f"/api/v1/workspaces/{ws.id}/observability/",
    }
    resp = client.get(paths[path_kind])
    assert resp.status_code == 401, (path_kind, resp.content)


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize("path_kind", ["artifact", "edges", "summary"])
def test_observability_endpoints_deny_non_member_same_tenant(obs_env, path_kind):
    # Same-tenant user with no membership in the target workspace gets 403/404.
    uname = _make_other_workspace_user(obs_env, with_other_membership=False)
    client = APIClient()
    _auth(client, _login(client, uname))
    ws = obs_env["workspace"]
    a1 = obs_env["a1"]
    paths = {
        "artifact": f"/api/v1/artifacts/{a1.id}/context/",
        "edges": f"/api/v1/workspaces/{ws.id}/context-graph/edges/",
        "summary": f"/api/v1/workspaces/{ws.id}/observability/",
    }
    resp = client.get(paths[path_kind])
    assert resp.status_code in (403, 404), (path_kind, resp.status_code, resp.content)


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize("path_kind", ["artifact", "edges", "summary"])
def test_observability_endpoints_deny_cross_workspace_member(obs_env, path_kind):
    # User who is member of another workspace (not target) gets 403/404.
    uname = _make_other_workspace_user(obs_env, with_other_membership=True)
    client = APIClient()
    _auth(client, _login(client, uname))
    ws = obs_env["workspace"]
    a1 = obs_env["a1"]
    paths = {
        "artifact": f"/api/v1/artifacts/{a1.id}/context/",
        "edges": f"/api/v1/workspaces/{ws.id}/context-graph/edges/",
        "summary": f"/api/v1/workspaces/{ws.id}/observability/",
    }
    resp = client.get(paths[path_kind])
    assert resp.status_code in (403, 404), (path_kind, resp.status_code, resp.content)

@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize("path_kind", ["edges", "summary"])
def test_observability_workspace_endpoints_404_for_unknown_workspace(obs_env, path_kind):
    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    unknown = "00000000-0000-0000-0000-000000000000"
    paths = {
        "edges": f"/api/v1/workspaces/{unknown}/context-graph/edges/",
        "summary": f"/api/v1/workspaces/{unknown}/observability/",
    }
    resp = client.get(paths[path_kind])
    assert resp.status_code == 404, (path_kind, resp.status_code, resp.content)
    body = resp.json()
    assert body["error"]["code"] == "NOT_FOUND"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize("path_kind", ["edges", "summary"])
def test_observability_workspace_endpoints_404_for_cross_tenant_workspace(obs_env, path_kind):
    # Workspace belongs to a different tenant -> must not leak existence.
    other_tenant = Tenant.objects.create(name="Other T", slug="other-t-obs", is_active=True)
    set_request_tenant(other_tenant.id)
    try:
        other_ws = Workspace.objects.create(tenant=other_tenant, name="Other WS Obs")
    finally:
        clear_request_tenant()

    client = APIClient()
    _auth(client, _login(client, "obseditor"))
    paths = {
        "edges": f"/api/v1/workspaces/{other_ws.id}/context-graph/edges/",
        "summary": f"/api/v1/workspaces/{other_ws.id}/observability/",
    }
    resp = client.get(paths[path_kind])
    assert resp.status_code == 404, (path_kind, resp.status_code, resp.content)
    body = resp.json()
    assert body["error"]["code"] == "NOT_FOUND"
