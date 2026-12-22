"""REST surface for admin-managed git prompt libraries (issue #2265 follow-up).

Drives ``/api/v1/system/prompt-sources/`` through the real URL routes:

* the admin gate on reads **and** writes (a repository URL plus its pin is
  deployment-sensitive, so even the listing is admin-only),
* the write-only access token (accepted, stored, never echoed),
* the refusals that make this surface safe: non-https URL, credentials in the
  URL, a branch pin,
* connection test / library listing / library import against a **local** git
  repository — no network in this file.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import PromptGitSource, PromptTemplate, Tenant, User, Workspace

_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET="test-secret-not-a-real-key",
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
    # The SSRF guard resolves the host otherwise; these tests must not do DNS.
    PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True,
    # Rows created directly point at a local repository so the library routes
    # can be exercised without a network; production default is False.
    PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO=True,
)

_URL = "/api/v1/system/prompt-sources/"
_SLOT = "need_to_sysreq"
_PASSWORD = "promptsrc123"

_git_available = shutil.which("git") is not None
requires_git = pytest.mark.skipif(not _git_available, reason="git binary not available")


@pytest.fixture
def ps_ctx(db):
    tenant = Tenant.objects.create(name="PS REST", slug="ps-rest", is_active=True)
    admin = User.objects.create(username="psadmin", email="psadmin@t.test", tenant=tenant)
    admin.set_password(_PASSWORD)
    admin.save(update_fields=["password"])
    editor = User.objects.create(
        username="pseditor", email="pseditor@t.test", tenant=tenant
    )
    editor.set_password(_PASSWORD)
    editor.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="PS WS", preset={"name": "extended"}
        )
        UserRole.objects.create(
            tenant=tenant, user=admin, workspace=workspace, role=ROLE_ADMIN
        )
        UserRole.objects.create(
            tenant=tenant, user=editor, workspace=workspace, role=ROLE_EDITOR
        )
        yield tenant, workspace
    finally:
        clear_request_tenant()


def _client(username: str = "psadmin") -> APIClient:
    client = APIClient()
    resp = client.post(
        "/api/v1/auth/login/",
        {"username": username, "password": _PASSWORD},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.json()['token']}")
    return client


def _git(*args: str, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    proc = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


@pytest.fixture
def local_library(tmp_path: Path) -> Path:
    repo = tmp_path / "prompts"
    repo.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=repo)
    slots = repo / "slots"
    slots.mkdir()
    (slots / f"{_SLOT}.md").write_text("LIB-BODY", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "--quiet", "-m", "templates", cwd=repo)
    _git("tag", "v1.0.0", cwd=repo)
    return repo


def _local_row(tenant: Tenant, repo: Path) -> PromptGitSource:
    """Create a row pointing at a local repository (bypasses the https rule).

    The REST write path refuses a local path on purpose; these fixtures exist so
    the git-plumbing endpoints can be tested without a network.
    """
    return PromptGitSource.objects.create(
        tenant=tenant,
        label="Local library",
        repo_url=str(repo),
        ref="v1.0.0",
        path="slots/",
    )


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_editor_is_denied_on_read_and_write(ps_ctx):
    client = _client("pseditor")
    assert client.get(_URL).status_code == 403
    resp = client.post(
        _URL,
        {"label": "x", "repo_url": "https://example.com/p.git", "ref": "v1.0.0"},
        format="json",
    )
    assert resp.status_code == 403
    assert not PromptGitSource.objects.exists()


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_list_is_empty_with_the_env_fallback_active(ps_ctx):
    body = _client().get(_URL).json()
    assert body["sources"] == []
    assert body["env_fallback"]["is_active"] is True


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_create_never_echoes_the_token(ps_ctx):
    resp = _client().post(
        _URL,
        {
            "label": "Team library",
            "repo_url": "https://example.com/prompts.git",
            "ref": "v1.4.2",
            "auth_token": "fake-token-not-a-secret",
            "priority": 10,
        },
        format="json",
    )
    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert "auth_token" not in body
    assert body["auth_token_is_set"] is True
    assert "fake-token-not-a-secret" not in resp.content.decode()


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
@pytest.mark.parametrize(
    "repo_url",
    [
        "http://example.com/prompts.git",
        "ssh://git@example.com/prompts.git",
        "/srv/prompts",
        "https://token@example.com/prompts.git",
    ],
)
def test_unsafe_repository_urls_are_refused(ps_ctx, repo_url: str):
    resp = _client().post(
        _URL,
        {"label": "Unsafe", "repo_url": repo_url, "ref": "v1.0.0"},
        format="json",
    )
    assert resp.status_code == 400, resp.content
    assert resp.json()["error"]["code"] == "PROMPT_SOURCE_REPO_INVALID"
    assert not PromptGitSource.objects.exists()


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_branch_pin_is_refused_with_a_stable_code(ps_ctx):
    resp = _client().post(
        _URL,
        {"label": "Moving", "repo_url": "https://example.com/p.git", "ref": "main"},
        format="json",
    )
    assert resp.status_code == 400, resp.content
    assert resp.json()["error"]["code"] == "PROMPT_SOURCE_REF_INVALID"


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_patch_and_delete(ps_ctx):
    client = _client()
    created = client.post(
        _URL,
        {"label": "Lib", "repo_url": "https://example.com/p.git", "ref": "v1.0.0"},
        format="json",
    ).json()

    patched = client.patch(
        f"{_URL}{created['id']}/", {"is_enabled": False}, format="json"
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["is_enabled"] is False

    assert client.delete(f"{_URL}{created['id']}/").status_code == 204
    assert client.get(f"{_URL}{created['id']}/").status_code == 404


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_unknown_field_is_rejected(ps_ctx):
    resp = _client().post(
        _URL,
        {
            "label": "Lib",
            "repo_url": "https://example.com/p.git",
            "ref": "v1.0.0",
            "mode": "local",
        },
        format="json",
    )
    assert resp.status_code == 400, resp.content


# ---------------------------------------------------------------------------
# Connection test / library
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@requires_git
@override_settings(**_JWT_OVERRIDES)
def test_connection_test_and_library_endpoints(ps_ctx, local_library):
    tenant, _workspace = ps_ctx
    row = _local_row(tenant, local_library)
    client = _client()

    tested = client.post(f"{_URL}{row.id}/test/", {}, format="json")
    assert tested.status_code == 200, tested.content
    assert tested.json()["ok"] is True
    assert tested.json()["slot_names"] == [_SLOT]

    listing = client.get(f"{_URL}{row.id}/prompts/")
    assert listing.status_code == 200, listing.content
    assert [p["name"] for p in listing.json()["prompts"]] == [_SLOT]

    body = client.get(f"{_URL}{row.id}/prompts/{_SLOT}/")
    assert body.status_code == 200, body.content
    assert body.json()["content"] == "LIB-BODY"
    assert body.json()["provenance"]["ref"] == "v1.0.0"

    missing = client.get(f"{_URL}{row.id}/prompts/no_such_slot/")
    assert missing.status_code == 404


@pytest.mark.django_db
@requires_git
@override_settings(**_JWT_OVERRIDES)
def test_import_publishes_an_editable_template(ps_ctx, local_library):
    tenant, _workspace = ps_ctx
    row = _local_row(tenant, local_library)

    resp = _client().post(f"{_URL}{row.id}/prompts/{_SLOT}/import/", {}, format="json")

    assert resp.status_code == 200, resp.content
    assert PromptTemplate.objects.filter(
        tenant=tenant, name=_SLOT, is_active=True, workspace_id=None
    ).exists()


@pytest.mark.django_db
@requires_git
@override_settings(**_JWT_OVERRIDES)
def test_import_reports_advisory_findings(ps_ctx, local_library):
    _tenant, _workspace = ps_ctx
    row = _local_row(_tenant, local_library)

    resp = _client().post(f"{_URL}{row.id}/prompts/{_SLOT}/import/", {}, format="json")

    assert resp.status_code == 200, resp.content
    payload = resp.json()
    # Advisory validation of the imported body (security review, finding 5).
    assert isinstance(payload["findings"], list)
    assert payload["imported_from"]["ref"] == "v1.0.0"


@pytest.mark.django_db
@override_settings(**_JWT_OVERRIDES)
def test_library_routes_do_not_leak_git_stderr(ps_ctx):
    """NEU-3: every route, not only the connection test, stays generic."""
    tenant, _workspace = ps_ctx
    row = PromptGitSource.objects.create(
        tenant=tenant,
        label="Broken library",
        repo_url="/nonexistent/repo-name-that-is-not-here.git",
        ref="v1.0.0",
        path="slots/",
    )

    resp = _client().get(f"{_URL}{row.id}/prompts/")

    assert resp.status_code == 400, resp.content
    message = resp.json()["error"]["message"]
    assert "repo-name-that-is-not-here" not in message
    assert "PROMPT_SOURCE_UNAVAILABLE" in message
