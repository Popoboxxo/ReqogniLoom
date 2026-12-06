"""Issue #2265 — pluggable prompt-template source (builtin | git-pinned | local).

Covers the five acceptance points of the delegated scope:

1. mode selection and normalisation,
2. a missing or branch-shaped pin is rejected (``PROMPT_SOURCE_REF_REQUIRED`` /
   ``PROMPT_SOURCE_REF_INVALID``),
3. every resolved template reports provenance (kind + ref/path, and the
   resolved SHA for a git pin — also through the REST slot endpoint),
4. the documented fallback order and fail-closed behaviour (no silent fallback
   to the factory text when the source is unreachable/invalid),
5. a no-network unit path: the git source is exercised against a local
   repository created in ``tmp_path``; the remote/error path is tested with a
   stubbed runner, never a real network call.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from application.prompt_resolver import (
    resolve_template_provenance,
    try_resolve_template,
)
from application.prompt_source import (
    MODE_BUILTIN,
    MODE_GIT_PINNED,
    MODE_LOCAL,
    PromptSourceConfig,
    PromptSourceConfigError,
    PromptSourceRefError,
    PromptSourceUnavailableError,
    clear_prompt_source_cache,
    get_prompt_source,
    normalize_mode,
    resolve_from_source,
    source_slot_names,
    validate_pinned_ref,
    validate_prompt_source_config,
    validate_slot_name,
)
from application.settings_service import SettingsService
from auth_tenancy.context import AuthContext

_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET="test-secret-not-a-real-key",
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
)

_SLOTS_URL = "/api/v1/prompt-templates/slots/"
_SLOT = "need_to_sysreq"
_FACTORY = "FACTORY-TEXT"

_git_available = shutil.which("git") is not None
requires_git = pytest.mark.skipif(not _git_available, reason="git binary not available")


@pytest.fixture(autouse=True)
def _clear_source_cache():
    """Source objects are process-cached; never let one test leak into another."""
    clear_prompt_source_cache()
    yield
    clear_prompt_source_cache()


# ---------------------------------------------------------------------------
# Pure unit tests — no database, no git, no network
# ---------------------------------------------------------------------------


def test_default_config_is_builtin_and_resolves_nothing():
    config = PromptSourceConfig()
    assert config.mode == MODE_BUILTIN
    assert validate_prompt_source_config(config).mode == MODE_BUILTIN
    assert get_prompt_source(config) is None
    assert resolve_from_source(_SLOT, config) is None
    assert source_slot_names(config) == set()


def test_git_alias_normalises_to_git_pinned():
    assert normalize_mode("git") == MODE_GIT_PINNED
    assert normalize_mode(" GIT-PINNED ") == MODE_GIT_PINNED
    assert normalize_mode("local") == MODE_LOCAL


def test_unknown_mode_is_rejected():
    with pytest.raises(PromptSourceConfigError):
        normalize_mode("filesystem")


def test_missing_pin_raises_ref_required():
    config = PromptSourceConfig(mode=MODE_GIT_PINNED, repo="/tmp/repo")
    with pytest.raises(PromptSourceRefError) as exc_info:
        validate_prompt_source_config(config)
    assert exc_info.value.code == "PROMPT_SOURCE_REF_REQUIRED"
    assert "PROMPT_SOURCE_REF_REQUIRED" in str(exc_info.value)


@pytest.mark.parametrize("ref", ["main", "master", "HEAD", "develop", "latest"])
def test_branch_shaped_pin_is_rejected(ref: str):
    with pytest.raises(PromptSourceRefError) as exc_info:
        validate_pinned_ref(ref)
    assert exc_info.value.code == "PROMPT_SOURCE_REF_INVALID"


def test_explicit_branch_reference_is_rejected():
    with pytest.raises(PromptSourceRefError):
        validate_pinned_ref("refs/heads/release-1.0")


@pytest.mark.parametrize(
    "ref",
    ["-c", "v1.4.2..v1.4.3", "v1.4.2 lock", "v1@ {0}", "refs/tags/"],
)
def test_malformed_pin_is_rejected(ref: str):
    with pytest.raises(PromptSourceRefError):
        validate_pinned_ref(ref)


def test_sha_pin_is_accepted():
    sha = "a" * 40
    assert validate_pinned_ref(sha) == ("sha", sha)


@pytest.mark.parametrize("ref", ["v1.4.2", "refs/tags/v1.4.2", "release-1.0"])
def test_tag_pin_is_accepted_and_resolved_as_tag_only(ref: str):
    kind, revspec = validate_pinned_ref(ref)
    assert kind == "tag"
    # A bare name is never handed to git as-is: it can only mean a tag, so a
    # branch that happens to share the name can never be picked up.
    assert revspec.startswith("refs/tags/")


def test_git_mode_requires_repo_and_ref():
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(
            PromptSourceConfig(mode=MODE_GIT_PINNED, ref="v1.0.0")
        )
    with pytest.raises(PromptSourceRefError) as exc_info:
        validate_prompt_source_config(
            PromptSourceConfig(mode=MODE_GIT_PINNED, repo="/tmp/repo")
        )
    assert exc_info.value.code == "PROMPT_SOURCE_REF_REQUIRED"


def test_remote_repo_requires_cache_dir():
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(
            PromptSourceConfig(
                mode=MODE_GIT_PINNED,
                repo="https://example.invalid/prompts.git",
                ref="v1.0.0",
            )
        )


@pytest.mark.parametrize(
    "extra_env",
    [
        # missing pin
        {"PROMPT_SOURCE_MODE": "git-pinned", "PROMPT_SOURCE_REPO": "/tmp/repo"},
        # branch-shaped pin
        {
            "PROMPT_SOURCE_MODE": "git-pinned",
            "PROMPT_SOURCE_REPO": "/tmp/repo",
            "PROMPT_SOURCE_REF": "main",
        },
        # unknown mode
        {"PROMPT_SOURCE_MODE": "filesystem"},
    ],
)
def test_invalid_source_configuration_aborts_settings_import(extra_env: dict):
    """The pin check runs at settings import, not only on the first render."""
    backend_root = Path(__file__).resolve().parents[2]
    env = {**os.environ, **extra_env}
    proc = subprocess.run(
        [sys.executable, "-c", "import reqogniloom.settings"],
        cwd=backend_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode != 0
    assert "prompt source configuration" in proc.stderr.lower()


def test_local_mode_requires_directory():
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(PromptSourceConfig(mode=MODE_LOCAL))


@pytest.mark.parametrize("path", ["../slots/", "/etc/slots/", "slots/../x/"])
def test_source_path_traversal_is_rejected(path: str):
    with pytest.raises(PromptSourceConfigError):
        validate_prompt_source_config(
            PromptSourceConfig(
                mode=MODE_GIT_PINNED,
                repo="/tmp/repo",
                ref="v1.0.0",
                path=path,
            )
        )


@pytest.mark.parametrize("name", ["../secret", "a/b", "a\\b", "/abs", ""])
def test_slot_name_cannot_escape_the_source(name: str):
    with pytest.raises(ValueError):
        validate_slot_name(name)


def test_slot_names_may_contain_dots():
    assert validate_slot_name("interview.protocol.Risk") == "interview.protocol.Risk"


# ---------------------------------------------------------------------------
# local source
# ---------------------------------------------------------------------------


def _local_config(tmp_path: Path) -> PromptSourceConfig:
    (tmp_path / f"{_SLOT}.md").write_text("LOCAL-BODY", encoding="utf-8")
    return PromptSourceConfig(mode=MODE_LOCAL, local_dir=str(tmp_path))


def test_local_source_reads_slot_with_provenance(tmp_path: Path):
    resolved = resolve_from_source(_SLOT, _local_config(tmp_path))
    assert resolved is not None
    assert resolved.content == "LOCAL-BODY"
    assert resolved.provenance.kind == MODE_LOCAL
    assert resolved.provenance.path == f"{tmp_path}/{_SLOT}.md"
    assert resolved.provenance.label().startswith("local:")
    assert source_slot_names(_local_config(tmp_path)) == {_SLOT}


def test_local_source_missing_slot_returns_none(tmp_path: Path):
    """A source may override only some slots — absence is not a failure."""
    (tmp_path / "other.md").write_text("x", encoding="utf-8")
    config = PromptSourceConfig(mode=MODE_LOCAL, local_dir=str(tmp_path))
    assert resolve_from_source(_SLOT, config) is None


def test_local_source_missing_directory_fails_closed(tmp_path: Path):
    config = PromptSourceConfig(
        mode=MODE_LOCAL, local_dir=str(tmp_path / "does-not-exist")
    )
    with pytest.raises(PromptSourceUnavailableError):
        resolve_from_source(_SLOT, config)


# ---------------------------------------------------------------------------
# git-pinned source (local repository, no network)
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


@pytest.fixture
def prompt_repo(tmp_path: Path) -> Path:
    """Create a git repository with ``slots/need_to_sysreq.md`` at tag v1.0.0."""
    repo = tmp_path / "prompts"
    repo.mkdir()
    _git("init", "--quiet", "--initial-branch=main", cwd=repo)
    slots = repo / "slots"
    slots.mkdir()
    (slots / f"{_SLOT}.md").write_text("GIT-BODY", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "--quiet", "-m", "templates", cwd=repo)
    _git("tag", "v1.0.0", cwd=repo)
    return repo


@requires_git
def test_git_pinned_reads_tag_with_ref_and_sha_provenance(
    prompt_repo: Path, tmp_path: Path
):
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(prompt_repo),
        ref="v1.0.0",
        cache_dir=str(tmp_path / "cache"),
    )
    resolved = resolve_from_source(_SLOT, config)
    assert resolved is not None
    assert resolved.content == "GIT-BODY"
    expected_sha = _git("rev-parse", "v1.0.0^{commit}", cwd=prompt_repo)
    assert resolved.provenance.kind == MODE_GIT_PINNED
    assert resolved.provenance.ref == "v1.0.0"
    assert resolved.provenance.sha == expected_sha
    assert resolved.provenance.path == f"slots/{_SLOT}.md"
    assert resolved.provenance.label() == "git@v1.0.0"


@requires_git
def test_git_pinned_sha_pin_is_accepted(prompt_repo: Path, tmp_path: Path):
    sha = _git("rev-parse", "v1.0.0^{commit}", cwd=prompt_repo)
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(prompt_repo),
        ref=sha,
        cache_dir=str(tmp_path / "cache"),
    )
    resolved = resolve_from_source(_SLOT, config)
    assert resolved is not None
    assert resolved.provenance.sha == sha


@requires_git
def test_git_pinned_missing_slot_returns_none(prompt_repo: Path, tmp_path: Path):
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(prompt_repo),
        ref="v1.0.0",
        cache_dir=str(tmp_path / "cache"),
    )
    assert resolve_from_source("no_such_slot", config) is None


@requires_git
def test_git_pinned_unknown_tag_fails_closed(prompt_repo: Path, tmp_path: Path):
    """A tag that does not exist is an error, never a quiet factory fallback."""
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(prompt_repo),
        ref="v9.9.9",
        cache_dir=str(tmp_path / "cache"),
    )
    with pytest.raises(PromptSourceUnavailableError):
        resolve_from_source(_SLOT, config)


@requires_git
def test_git_pinned_does_not_use_a_branch_of_the_same_name(
    prompt_repo: Path, tmp_path: Path
):
    """`release-x` is a branch here, not a tag: it must not be readable.

    The bare name passes the shape check (it is not a well-known mutable ref),
    which is safe only because non-SHA refs are resolved as ``refs/tags/<name>``
    exclusively.
    """
    _git("branch", "release-x", cwd=prompt_repo)
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(prompt_repo),
        ref="release-x",
        cache_dir=str(tmp_path / "cache"),
    )
    with pytest.raises(PromptSourceUnavailableError):
        resolve_from_source(_SLOT, config)


@requires_git
def test_git_pinned_missing_repository_fails_closed(tmp_path: Path):
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo=str(tmp_path / "nope"),
        ref="v1.0.0",
    )
    with pytest.raises(PromptSourceUnavailableError):
        resolve_from_source(_SLOT, config)


def test_unreachable_remote_fails_closed_without_network(monkeypatch, tmp_path: Path):
    """Remote path: a failing fetch is an error, not a factory fallback.

    ``_run_git`` is stubbed, so this test proves the error path without any
    network access at all.
    """

    class _Ok:
        returncode = 0
        stdout = ""
        stderr = ""

    class _Failing:
        returncode = 128
        stdout = ""
        stderr = "fatal: unable to access 'https://example.invalid/': timeout"

    calls: list[list[str]] = []

    def _fake_run(args, **kwargs):
        calls.append(list(args))
        return _Ok() if "init" in args else _Failing()

    monkeypatch.setattr("application.prompt_source._run_git", _fake_run)
    config = PromptSourceConfig(
        mode=MODE_GIT_PINNED,
        repo="https://example.invalid/prompts.git",
        ref="v1.0.0",
        cache_dir=str(tmp_path / "cache"),
    )
    with pytest.raises(PromptSourceUnavailableError):
        resolve_from_source(_SLOT, config)
    # The git call received an argument list (never a shell string).
    assert all(isinstance(call, list) for call in calls)


def test_git_runner_uses_argument_list_and_no_shell(monkeypatch):
    """Security: ``subprocess.run`` is called with a list and without a shell."""
    captured: dict[str, object] = {}

    class _Ok:
        returncode = 0
        stdout = "abc\n"
        stderr = ""

    def _fake_run(args, **kwargs):
        captured["args"] = args
        captured.update(kwargs)
        return _Ok()

    monkeypatch.setattr("application.prompt_source.subprocess.run", _fake_run)
    from application.prompt_source import _run_git

    proc = _run_git(["rev-parse", "HEAD"], timeout=5)
    assert proc.stdout == "abc\n"
    assert isinstance(captured["args"], list)
    assert captured["args"][:2] == ["git", "--no-pager"]
    assert "shell" not in captured or captured["shell"] is False
    # A deterministic, non-interactive environment.
    env = captured["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull


# ---------------------------------------------------------------------------
# Resolution order and fail-closed behaviour (resolver level)
# ---------------------------------------------------------------------------


@pytest.fixture
def ctx_workspace(db):
    from persistence.models import Tenant, User, Workspace
    from persistence.tenancy import TenantContext

    tenant = Tenant.objects.create(name="PS Tenant", slug="ps-tenant")
    user = User.objects.create(username="psuser", email="ps@t.test", tenant=tenant)
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="PS WS")
        ctx = AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method="test",
        )
        yield ctx, workspace
    finally:
        TenantContext.clear_tenant()


def _activate_local(settings, tmp_path: Path) -> None:
    (tmp_path / f"{_SLOT}.md").write_text("LOCAL-BODY", encoding="utf-8")
    settings.PROMPT_SOURCE_MODE = MODE_LOCAL
    settings.PROMPT_SOURCE_LOCAL_DIR = str(tmp_path)
    clear_prompt_source_cache()


@pytest.mark.django_db
def test_resolution_order_is_workspace_then_global_then_source_then_factory(
    ctx_workspace, settings, tmp_path
):
    from persistence.models import PromptTemplate

    ctx, workspace = ctx_workspace
    _activate_local(settings, tmp_path)

    # No rows -> local source wins.
    resolved = try_resolve_template(_SLOT, ctx, workspace.id)
    assert resolved is not None
    assert resolved.content == "LOCAL-BODY"
    assert resolved.provenance.kind == MODE_LOCAL

    # Tenant-global row wins over the source.
    PromptTemplate.objects.create(
        tenant_id=ctx.tenant_id,
        name=_SLOT,
        content="GLOBAL-BODY",
        version=1,
        is_active=True,
        workspace_id=None,
    )
    resolved = try_resolve_template(_SLOT, ctx, workspace.id)
    assert resolved is not None
    assert resolved.content == "GLOBAL-BODY"
    assert resolved.provenance.kind == "global"
    assert resolved.provenance.version == 1

    # Workspace row wins over the tenant row.
    PromptTemplate.objects.create(
        tenant_id=ctx.tenant_id,
        name=_SLOT,
        content="WORKSPACE-BODY",
        version=1,
        is_active=True,
        workspace_id=workspace.id,
    )
    resolved = try_resolve_template(_SLOT, ctx, workspace.id)
    assert resolved is not None
    assert resolved.content == "WORKSPACE-BODY"
    assert resolved.provenance.kind == "workspace"

    # A slot the source does not contain -> factory default.
    resolved = try_resolve_template("testcase_derive", ctx, workspace.id)
    assert resolved is not None
    assert resolved.provenance.kind == "factory"
    assert resolved.content


@pytest.mark.django_db
def test_builtin_mode_never_consults_the_source(ctx_workspace, settings, tmp_path):
    from persistence.models import PromptTemplate

    ctx, workspace = ctx_workspace
    _activate_local(settings, tmp_path)
    settings.PROMPT_SOURCE_MODE = MODE_BUILTIN  # explicitly the historical mode
    clear_prompt_source_cache()

    PromptTemplate.objects.all().delete()
    resolved = try_resolve_template(_SLOT, ctx, workspace.id)
    assert resolved is not None
    assert resolved.provenance.kind == "factory"
    assert resolved.content != "LOCAL-BODY"


@pytest.mark.django_db
@requires_git
def test_unreachable_git_source_never_falls_back_to_factory(
    ctx_workspace, settings, tmp_path
):
    repo = tmp_path / "empty-repo"
    repo.mkdir()
    _git("init", "--quiet", cwd=repo)
    _git("config", "user.email", "t@t", cwd=repo)
    _git("config", "user.name", "T", cwd=repo)
    _git("commit", "--quiet", "--allow-empty", "-m", "empty", cwd=repo)

    settings.PROMPT_SOURCE_MODE = MODE_GIT_PINNED
    settings.PROMPT_SOURCE_REPO = str(repo)
    settings.PROMPT_SOURCE_REF = "v0.0.1-does-not-exist"
    settings.PROMPT_SOURCE_CACHE_DIR = ""
    settings.PROMPT_SOURCE_PATH = "slots/"
    clear_prompt_source_cache()

    ctx, workspace = ctx_workspace
    from persistence.models import PromptTemplate

    PromptTemplate.objects.all().delete()
    with pytest.raises(PromptSourceUnavailableError):
        try_resolve_template(_SLOT, ctx, workspace.id)


@pytest.mark.django_db
def test_provenance_dict_is_the_reported_contract(ctx_workspace, settings, tmp_path):
    ctx, workspace = ctx_workspace
    _activate_local(settings, tmp_path)

    provenance = resolve_template_provenance(_SLOT, ctx, workspace.id)
    assert provenance is not None
    assert set(provenance) == {"kind", "ref", "sha", "path", "version", "label"}
    assert provenance["kind"] == MODE_LOCAL
    assert provenance["label"].startswith("local:")
    # An unknown slot reports no provenance at all.
    assert resolve_template_provenance("no_such_slot", ctx, workspace.id) is None


@pytest.mark.django_db
def test_settings_service_reports_source_provenance(ctx_workspace, settings, tmp_path):
    ctx, workspace = ctx_workspace
    _activate_local(settings, tmp_path)

    slots = SettingsService().list_prompt_slots(ctx, workspace_id=workspace.id)
    slot = next(entry for entry in slots if entry["name"] == _SLOT)
    assert slot["effective_scope"] == MODE_LOCAL
    assert slot["source_kind"] == MODE_LOCAL
    assert slot["source_path"].endswith(f"{_SLOT}.md")
    assert slot["source_sha"] is None
    assert slot["effective_content"] == "LOCAL-BODY"


# ---------------------------------------------------------------------------
# REST surface — the existing prompt endpoint reports the provenance
# ---------------------------------------------------------------------------


@pytest.fixture
def rest_admin(db):
    from auth_tenancy.models import ROLE_ADMIN, UserRole
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from persistence.models import Tenant, User, Workspace

    tenant = Tenant.objects.create(name="PSR T", slug="psr-t", is_active=True)
    admin = User.objects.create(username="psradmin", email="psr@t.test", tenant=tenant)
    admin.set_password("psrpass123")
    admin.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="PSR WS")
        UserRole.objects.create(
            tenant=tenant, user=admin, workspace=workspace, role=ROLE_ADMIN
        )
        yield tenant, workspace
    finally:
        clear_request_tenant()


def _admin_client() -> APIClient:
    client = APIClient()
    resp = client.post(
        "/api/v1/auth/login/",
        {"username": "psradmin", "password": "psrpass123"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.json()['token']}")
    return client


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_rest_slot_endpoint_exposes_local_source_provenance(
    rest_admin, settings, tmp_path
):
    """Requirement 2: the existing prompt endpoints show where a body came from."""
    (tmp_path / f"{_SLOT}.md").write_text("LOCAL-REST-BODY", encoding="utf-8")
    settings.PROMPT_SOURCE_MODE = MODE_LOCAL
    settings.PROMPT_SOURCE_LOCAL_DIR = str(tmp_path)
    clear_prompt_source_cache()

    resp = _admin_client().get(_SLOTS_URL)
    assert resp.status_code == 200, resp.content
    slot = next(s for s in resp.json()["slots"] if s["name"] == _SLOT)
    assert slot["effective_content"] == "LOCAL-REST-BODY"
    assert slot["effective_scope"] == MODE_LOCAL
    assert slot["source_kind"] == MODE_LOCAL
    assert slot["source_label"].startswith("local:")
    assert slot["source_ref"] is None
    assert slot["source_sha"] is None
