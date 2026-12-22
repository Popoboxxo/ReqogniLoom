"""Admin-managed git prompt libraries (issue #2265 follow-up).

Issue #2265 made the prompt-template authority replaceable but configurable only
through ``PROMPT_SOURCE_*`` environment variables. This suite covers the
database-backed half — :class:`persistence.models.PromptGitSource` plus
:class:`application.prompt_source_service.PromptSourceService`:

1. the stricter URL rule set for an **admin-supplied** repository (https only,
   no credentials in the URL, SSRF guard) and the unchanged pin rule (tag/SHA),
2. the precedence contract: enabled rows win, the environment is the fallback,
   and several rows resolve in ``priority`` order,
3. the admin gate and the write-only token (never serialized, never audited),
4. connection test / library listing / library import against a **local** git
   repository — no network anywhere in this file.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from django.test import override_settings

from application.prompt_source import (
    MODE_BUILTIN,
    MODE_GIT_PINNED,
    GitPinnedSource,
    PromptSourceConfig,
    PromptSourceConfigError,
    PromptSourceRefError,
    PromptSourceUnavailableError,
    _auth_env,
    _remote_env,
    _run_git,
    clear_prompt_source_cache,
    resolve_from_source,
    source_slot_names,
    validate_prompt_source_config,
    validate_remote_repo_url,
)
from application.prompt_source_service import (
    PromptSourceService,
    active_source_configs,
    config_for_row,
    redact_url_credentials,
    sanitize_failure_message,
)
from auth_tenancy.context import AuthContext
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from persistence.models import PromptGitSource, PromptTemplate, Tenant, User, Workspace
from persistence.tenancy import TenantContext

_SLOT = "need_to_sysreq"
_OTHER_SLOT = "testcase_derive"

_git_available = shutil.which("git") is not None
requires_git = pytest.mark.skipif(not _git_available, reason="git binary not available")


@pytest.fixture(autouse=True)
def _clear_source_cache():
    clear_prompt_source_cache()
    yield
    clear_prompt_source_cache()


@pytest.fixture(autouse=True)
def _allow_local_rows(settings):
    """Let stored rows point at a local repository — test-only.

    ``PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO`` is ``False`` everywhere by default
    (a stored source must be an https URL), but these tests exercise the real
    git plumbing against a repository created in ``tmp_path`` so that no test
    ever touches a network. Tests that assert the strict default switch it back
    off explicitly.
    """
    settings.PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO = True


# ---------------------------------------------------------------------------
# URL policy (pure; no database)
# ---------------------------------------------------------------------------


@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_https_url_is_accepted_and_trimmed():
    assert (
        validate_remote_repo_url("  https://example.com/prompts.git ")
        == "https://example.com/prompts.git"
    )


@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/prompts.git",
        "ssh://git@example.com/prompts.git",
        "git@example.com:prompts.git",
        "file:///srv/prompts",
        "/srv/prompts",
        "../prompts",
        "",
    ],
)
def test_non_https_sources_are_refused(url: str):
    """An admin may attach an https repository — nothing else.

    ssh would borrow the container's deploy key and a local path would expose
    any repository on the application filesystem; neither authority was granted
    by making the admin an admin.
    """
    with pytest.raises(PromptSourceConfigError) as exc_info:
        validate_remote_repo_url(url)
    assert exc_info.value.code == "PROMPT_SOURCE_REPO_INVALID"


@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
@pytest.mark.parametrize(
    "url",
    [
        "https://token@example.com/prompts.git",
        "https://user:pass@example.com/prompts.git",
    ],
)
def test_credentials_in_the_url_are_refused(url: str):
    """A token in the URL would land in git's argv, stderr and the logs."""
    with pytest.raises(PromptSourceConfigError) as exc_info:
        validate_remote_repo_url(url)
    assert "credential" in str(exc_info.value).lower()


@override_settings(
    PROMPT_SOURCE_ALLOW_PRIVATE_REPO=False, PROMPT_SOURCE_ALLOWED_HOSTS=""
)
def test_private_address_is_refused_when_not_allowed():
    """SSRF guard: the server must not be told to fetch from its own network."""
    with pytest.raises(PromptSourceConfigError) as exc_info:
        validate_remote_repo_url("https://localhost/prompts.git")
    assert exc_info.value.code == "PROMPT_SOURCE_REPO_INVALID"


def test_git_error_lines_never_keep_url_credentials():
    """Defence in depth for a row written outside the API (fixture, shell)."""
    message = (
        "PROMPT_SOURCE_UNAVAILABLE: cannot fetch from "
        "'https://fake-token-value@git.example.com/p.git': fatal: auth failed"
    )
    redacted = redact_url_credentials(message)
    assert "fake-token-value" not in redacted
    assert "***@git.example.com" in redacted
    assert redact_url_credentials("no url here") == "no url here"


@override_settings(
    PROMPT_SOURCE_ALLOW_PRIVATE_REPO=False, PROMPT_SOURCE_ALLOWED_HOSTS="localhost"
)
def test_private_address_is_allowed_for_an_allowlisted_host():
    """The narrow escape hatch (an internal mirror) stays available."""
    assert validate_remote_repo_url("https://localhost/prompts.git")


# ---------------------------------------------------------------------------
# Fixtures: tenant + a local prompt repository
# ---------------------------------------------------------------------------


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


def _make_repo(root: Path, name: str, slots: dict[str, str]) -> Path:
    repo = root / name
    repo.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=repo)
    slot_dir = repo / "slots"
    slot_dir.mkdir()
    for slot, body in slots.items():
        (slot_dir / f"{slot}.md").write_text(body, encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "--quiet", "-m", "templates", cwd=repo)
    _git("tag", "v1.0.0", cwd=repo)
    return repo


@pytest.fixture
def admin_ctx(db):
    """Admin AuthContext with an armed tenant context."""
    tenant = Tenant.objects.create(name="PGS Tenant", slug="pgs-tenant")
    user = User.objects.create(username="pgsadmin", email="pgs@t.test", tenant=tenant)
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="PGS WS")
        ctx = AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method="test",
        )
        yield ctx, workspace
    finally:
        TenantContext.clear_tenant()


def _row(ctx: AuthContext, repo: Path, **kwargs) -> PromptGitSource:
    """Create a row directly.

    Deliberately bypasses the service: the https-only rule would refuse a local
    repository path, which is exactly how these tests avoid touching a network.
    The git plumbing under test does not care whether the repository is local.
    """
    defaults = dict(
        label=kwargs.pop("label", "Library"),
        repo_url=str(repo),
        ref="v1.0.0",
        path="slots/",
        is_enabled=True,
        priority=100,
    )
    defaults.update(kwargs)
    return PromptGitSource.objects.create(tenant_id=ctx.tenant_id, **defaults)


# ---------------------------------------------------------------------------
# Precedence: database rows vs. the environment configuration
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_without_rows_the_environment_configuration_is_used(admin_ctx, settings):
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    configs = active_source_configs()
    assert [c.mode for c in configs] == [MODE_BUILTIN]


@pytest.mark.django_db
@requires_git
def test_enabled_row_replaces_the_environment_configuration(
    admin_ctx, settings, tmp_path
):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "ROW-BODY"})
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    _row(ctx, repo)

    configs = active_source_configs()
    assert [c.mode for c in configs] == [MODE_GIT_PINNED]
    assert configs[0].repo == str(repo)

    resolved = resolve_from_source(_SLOT)
    assert resolved is not None
    assert resolved.content == "ROW-BODY"
    assert resolved.provenance.ref == "v1.0.0"
    assert resolved.provenance.sha


@pytest.mark.django_db
@requires_git
def test_disabled_row_falls_back_to_the_environment(admin_ctx, settings, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "ROW-BODY"})
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    _row(ctx, repo, is_enabled=False)

    assert [c.mode for c in active_source_configs()] == [MODE_BUILTIN]
    assert resolve_from_source(_SLOT) is None


@pytest.mark.django_db
@requires_git
def test_sources_resolve_in_priority_order_and_union_their_slots(
    admin_ctx, settings, tmp_path
):
    """First source that *contains* the slot wins; absence falls through."""
    ctx, _ws = admin_ctx
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    first = _make_repo(tmp_path, "first", {_SLOT: "FIRST"})
    second = _make_repo(tmp_path, "second", {_SLOT: "SECOND", _OTHER_SLOT: "ONLY-2ND"})
    _row(ctx, first, label="First", priority=10)
    _row(ctx, second, label="Second", priority=20)

    assert resolve_from_source(_SLOT).content == "FIRST"
    assert resolve_from_source(_OTHER_SLOT).content == "ONLY-2ND"
    assert source_slot_names() == {_SLOT, _OTHER_SLOT}


@pytest.mark.django_db
def test_no_tenant_context_falls_back_to_the_environment(admin_ctx, settings):
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    TenantContext.clear_tenant()
    assert [c.mode for c in active_source_configs()] == [MODE_BUILTIN]


# ---------------------------------------------------------------------------
# Service: admin gate, validation, write-only token
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_non_admin_is_denied(admin_ctx):
    ctx, _ws = admin_ctx
    editor = AuthContext(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        active_roles=("editor",),
        auth_method="test",
    )
    svc = PromptSourceService()
    with pytest.raises(PermissionDeniedError):
        svc.list_sources(editor)
    with pytest.raises(PermissionDeniedError):
        svc.create_source(editor, {"label": "x", "repo_url": "https://e.test/p.git", "ref": "v1"})


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_create_stores_the_token_encrypted_and_never_returns_it(admin_ctx):
    ctx, _ws = admin_ctx
    created = PromptSourceService().create_source(
        ctx,
        {
            "label": "Team library",
            "repo_url": "https://example.com/prompts.git",
            "ref": "v1.4.2",
            "auth_token": "fake-token-not-a-secret",
        },
    )
    assert "auth_token" not in created
    assert created["auth_token_is_set"] is True

    row = PromptGitSource.objects.get(pk=created["id"])
    assert "fake-token-not-a-secret" not in row.auth_token_encrypted
    assert row.auth_token == "fake-token-not-a-secret"


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_create_refuses_a_branch_pin(admin_ctx):
    ctx, _ws = admin_ctx
    with pytest.raises(PromptSourceRefError) as exc_info:
        PromptSourceService().create_source(
            ctx,
            {
                "label": "Moving target",
                "repo_url": "https://example.com/prompts.git",
                "ref": "main",
            },
        )
    assert exc_info.value.code == "PROMPT_SOURCE_REF_INVALID"
    assert not PromptGitSource.objects.exists()


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_create_refuses_a_duplicate_label(admin_ctx):
    ctx, _ws = admin_ctx
    payload = {
        "label": "Same",
        "repo_url": "https://example.com/prompts.git",
        "ref": "v1.0.0",
    }
    PromptSourceService().create_source(ctx, payload)
    with pytest.raises(ValidationError):
        PromptSourceService().create_source(ctx, payload)


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_update_can_clear_the_token_and_toggle_enabled(admin_ctx):
    ctx, _ws = admin_ctx
    svc = PromptSourceService()
    created = svc.create_source(
        ctx,
        {
            "label": "Lib",
            "repo_url": "https://example.com/prompts.git",
            "ref": "v1.0.0",
            "auth_token": "secret",
        },
    )
    updated = svc.update_source(
        ctx, created["id"], {"auth_token": "", "is_enabled": False, "priority": 5}
    )
    assert updated["auth_token_is_set"] is False
    assert updated["is_enabled"] is False
    assert updated["priority"] == 5


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_delete_removes_the_source(admin_ctx):
    ctx, _ws = admin_ctx
    svc = PromptSourceService()
    created = svc.create_source(
        ctx,
        {"label": "Lib", "repo_url": "https://example.com/p.git", "ref": "v1.0.0"},
    )
    svc.delete_source(ctx, created["id"])
    assert not PromptGitSource.objects.exists()
    with pytest.raises(NotFoundError):
        svc.get_source(ctx, created["id"])


@pytest.mark.django_db
@override_settings(PROMPT_SOURCE_ALLOW_PRIVATE_REPO=True)
def test_list_reports_whether_the_environment_fallback_is_active(admin_ctx, settings):
    ctx, _ws = admin_ctx
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN
    svc = PromptSourceService()
    assert svc.list_sources(ctx)["env_fallback"]["is_active"] is True

    svc.create_source(
        ctx,
        {"label": "Lib", "repo_url": "https://example.com/p.git", "ref": "v1.0.0"},
    )
    listing = svc.list_sources(ctx)
    assert listing["env_fallback"]["is_active"] is False
    assert len(listing["sources"]) == 1


# ---------------------------------------------------------------------------
# Service: connection test, library listing, import
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@requires_git
def test_test_connection_reports_sha_and_slots(admin_ctx, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "BODY"})
    row = _row(ctx, repo)

    result = PromptSourceService().test_connection(ctx, row.id)

    assert result["ok"] is True
    assert result["slot_names"] == [_SLOT]
    assert result["sha"] == _git("rev-parse", "v1.0.0^{commit}", cwd=repo)
    row.refresh_from_db()
    assert row.last_check_ok is True
    assert row.last_checked_at is not None
    assert row.last_resolved_sha == result["sha"]


@pytest.mark.django_db
@requires_git
def test_test_connection_reports_failure_without_raising(admin_ctx, tmp_path):
    """An unreachable pin is the answer of this endpoint, not an exception."""
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "BODY"})
    row = _row(ctx, repo, ref="v9.9.9")

    result = PromptSourceService().test_connection(ctx, row.id)

    assert result["ok"] is False
    assert "PROMPT_SOURCE_UNAVAILABLE" in result["message"]
    row.refresh_from_db()
    assert row.last_check_ok is False


@pytest.mark.django_db
@requires_git
def test_library_listing_and_body_carry_provenance(admin_ctx, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "LIB-BODY"})
    row = _row(ctx, repo)
    svc = PromptSourceService()

    names = [entry["name"] for entry in svc.list_library_slots(ctx, row.id)]
    assert names == [_SLOT]

    body = svc.read_library_slot(ctx, row.id, _SLOT)
    assert body["content"] == "LIB-BODY"
    assert body["provenance"]["kind"] == MODE_GIT_PINNED
    assert body["provenance"]["ref"] == "v1.0.0"
    assert body["provenance"]["sha"]

    with pytest.raises(NotFoundError):
        svc.read_library_slot(ctx, row.id, "no_such_slot")


@pytest.mark.django_db
@requires_git
def test_import_publishes_the_library_body_as_a_template(admin_ctx, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "LIB-BODY"})
    row = _row(ctx, repo)

    result = PromptSourceService().import_library_slot(ctx, row.id, _SLOT)

    assert result["imported_from"]["ref"] == "v1.0.0"
    published = PromptTemplate.objects.get(
        tenant_id=ctx.tenant_id, name=_SLOT, is_active=True, workspace_id=None
    )
    assert published.content == "LIB-BODY"


@pytest.mark.django_db
@requires_git
def test_slot_name_cannot_escape_the_library(admin_ctx, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "prompts", {_SLOT: "BODY"})
    row = _row(ctx, repo)
    with pytest.raises(ValidationError):
        PromptSourceService().read_library_slot(ctx, row.id, "../../etc/passwd")


@pytest.mark.django_db
def test_config_for_row_carries_no_token_in_its_cache_key(admin_ctx):
    ctx, _ws = admin_ctx
    row = PromptGitSource(
        tenant_id=ctx.tenant_id,
        label="Lib",
        repo_url="https://example.com/p.git",
        ref="v1.0.0",
        path="slots/",
    )
    row.auth_token = "top-secret"
    config = config_for_row(row)
    assert config.auth_token == "top-secret"
    assert "top-secret" not in " ".join(config.cache_key())
    # The dataclass repr must not leak it either (field(repr=False)).
    assert "top-secret" not in repr(config)


# ---------------------------------------------------------------------------
# Security review follow-up (findings 1-7)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_cache_is_isolated_per_tenant_and_per_token(admin_ctx):
    """Finding 2: one clone per (repo, tenant, credential), never shared.

    Keyed by URL alone, tenant B would read the objects tenant A's credential
    fetched — and a rotated token would keep working off the old clone.
    """
    ctx, _ws = admin_ctx
    other_tenant = Tenant.objects.create(name="Other", slug="pgs-other")

    def _path(tenant_id, token: str) -> str:
        row = PromptGitSource(
            tenant_id=tenant_id,
            label="Lib",
            repo_url="https://example.com/p.git",
            ref="v1.0.0",
            path="slots/",
        )
        row.auth_token = token
        source = GitPinnedSource(config_for_row(row))
        return str(source._cache_path())

    mine = _path(ctx.tenant_id, "token-a")
    theirs = _path(other_tenant.id, "token-a")
    rotated = _path(ctx.tenant_id, "token-b")
    assert mine != theirs, "two tenants must not share one on-disk clone"
    assert mine != rotated, "a changed credential must not reuse the old clone"


@pytest.mark.django_db
def test_row_written_around_the_api_with_an_unsafe_url_fails_closed(
    admin_ctx, settings
):
    """Finding 3: the admin URL policy re-runs when the row is resolved."""
    settings.PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO = False
    ctx, _ws = admin_ctx
    row = _row(ctx, Path("/unused"), repo_url="http://example.com/p.git")
    with pytest.raises(PromptSourceConfigError):
        PromptSourceService().list_library_slots(ctx, row.id)


@pytest.mark.django_db
def test_strict_config_keeps_accepting_a_valid_https_url(admin_ctx, settings):
    """The strict re-validation must not reject a legitimately stored row."""
    settings.PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO = False
    ctx, _ws = admin_ctx
    row = _row(ctx, Path("/unused"), repo_url="https://example.com/p.git")
    config = validate_prompt_source_config(config_for_row(row))
    assert config.strict_remote is True
    assert config.cache_namespace == str(ctx.tenant_id)


@pytest.mark.django_db
@requires_git
def test_oversized_prompt_body_is_refused(admin_ctx, tmp_path, monkeypatch):
    """Finding 4: a foreign repository cannot make the process read a huge blob."""
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "big", {_SLOT: "x" * 4096})
    monkeypatch.setattr("application.prompt_source.MAX_SLOT_BYTES", 1024)
    row = _row(ctx, repo)
    with pytest.raises(PromptSourceUnavailableError) as exc:
        PromptSourceService().read_library_slot(ctx, row.id, _SLOT)
    assert "exceeds" in str(exc.value)


@pytest.mark.django_db
@requires_git
def test_body_within_the_limit_is_still_read(admin_ctx, tmp_path):
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "small", {_SLOT: "SMALL-BODY"})
    row = _row(ctx, repo)
    assert (
        PromptSourceService().read_library_slot(ctx, row.id, _SLOT)["content"].strip()
        == "SMALL-BODY"
    )


def test_git_never_follows_a_redirect(monkeypatch):
    """Finding 1: a redirect would bypass the SSRF check that already ran."""
    captured: dict[str, list[str]] = {}

    class _Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def _fake_run(args, **kwargs):
        captured["args"] = list(args)
        return _Proc()

    monkeypatch.setattr("application.prompt_source.subprocess.run", _fake_run)
    _run_git(["rev-parse", "HEAD"], timeout=5)
    assert "http.followRedirects=false" in captured["args"]


@pytest.mark.parametrize(
    ("repo", "expected_key"),
    [
        ("https://example.com/p.git", "http.https://example.com/p.git.extraHeader"),
        ("/srv/prompts.git", "http.extraHeader"),
    ],
)
def test_auth_header_is_scoped_to_the_configured_url(repo: str, expected_key: str):
    """Finding 1: the token must not be sent to every host git talks to."""
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED, repo=repo, ref="v1.0.0", auth_token="fake-token-value"
    )
    env = _auth_env(config)
    assert env["GIT_CONFIG_KEY_0"] == expected_key
    assert env["GIT_CONFIG_VALUE_0"].endswith("fake-token-value")


@pytest.mark.parametrize(
    ("repo", "expected"),
    [
        ("https://example.com/p.git", "https"),
        ("ssh://git@example.com/p.git", "ssh"),
        ("git@example.com:p.git", "ssh"),
        ("/srv/prompts.git", ""),
    ],
)
def test_protocol_allowlist_is_pinned_to_one_transport(repo: str, expected: str):
    """Finding 6: GIT_ALLOW_PROTOCOL closes every transport but the needed one."""
    config = PromptSourceConfig(mode=MODE_GIT_PINNED, repo=repo, ref="v1.0.0")
    env = _remote_env(config)
    assert env.get("GIT_ALLOW_PROTOCOL", "") == expected


def test_ext_transport_is_refused():
    """Finding 6: ``ext::`` executes an arbitrary command — never allowed."""
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(
            PromptSourceConfig(
                mode=MODE_GIT_PINNED, repo="ext::sh -c id", ref="v1.0.0"
            )
        )


def test_transport_failures_are_reported_generically():
    """Finding 1: git stderr must not turn the admin UI into a network oracle."""
    detailed = PromptSourceUnavailableError(
        "PROMPT_SOURCE_UNAVAILABLE: fatal: repository "
        "'https://internal.invalid/secret.git' not found"
    )
    message = sanitize_failure_message(detailed)
    assert message.startswith("PROMPT_SOURCE_UNAVAILABLE")
    assert "internal.invalid" not in message
    # A configuration error is the admin's own input and stays specific.
    config_error = PromptSourceConfigError("PROMPT_SOURCE_REF must be a tag or SHA.")
    assert "tag or SHA" in sanitize_failure_message(config_error)


@pytest.mark.django_db
@requires_git
def test_import_reports_advisory_validation_findings(admin_ctx, tmp_path):
    """Finding 5: an imported body arrives with its static findings named."""
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "advisory", {_SLOT: "Body with {{ unknown_var }}"})
    row = _row(ctx, repo)
    result = PromptSourceService().import_library_slot(ctx, row.id, _SLOT)
    assert "findings" in result
    assert isinstance(result["findings"], list)
    # Advisory: the import happened regardless of what the validator said.
    assert result["slot"]["name"] == _SLOT


@pytest.mark.django_db
def test_stored_row_with_a_local_path_fails_closed_by_default(admin_ctx, settings):
    """NEU-2: a stored source must be an https URL — a path is not 'harmless'.

    ``/tmp/x`` is not a URL, so the earlier check skipped it entirely; an
    admin-editable field would then read the container's filesystem.
    """
    settings.PROMPT_SOURCE_ALLOW_LOCAL_DB_REPO = False
    ctx, _ws = admin_ctx
    row = _row(ctx, Path("/unused"), repo_url="/tmp/x")
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(config_for_row(row))
    with pytest.raises(PromptSourceConfigError):
        PromptSourceService().list_library_slots(ctx, row.id)


@pytest.mark.django_db
@requires_git
def test_a_cache_directory_owned_by_another_user_is_refused(
    admin_ctx, tmp_path, monkeypatch
):
    """NEU-1: an existing clone is not trusted just because HEAD exists."""
    ctx, _ws = admin_ctx
    repo = _make_repo(tmp_path, "owned", {_SLOT: "BODY"})
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(
        "application.prompt_source_service.default_cache_dir", lambda: str(cache_root)
    )
    row = _row(ctx, repo, repo_url=f"https://example.invalid/{repo.name}.git")
    source = GitPinnedSource(config_for_row(row))
    planted = source._cache_path()
    planted.mkdir(parents=True)
    (planted / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    planted.chmod(0o755)  # group/other readable -> not ours to trust

    with pytest.raises(PromptSourceUnavailableError) as exc:
        source._repository()
    assert "cache" in str(exc.value)
