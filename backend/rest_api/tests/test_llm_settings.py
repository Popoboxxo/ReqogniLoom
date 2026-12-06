"""
REQ-L2-LLM-001 — LlmSettings model + REST endpoint tests.

Covers:
- GET/PUT/PATCH /api/v1/llm-settings/ (admin-only).
- ``api_key`` is never returned; ``api_key_is_set`` reflects its presence.
- Non-admin roles are rejected with 403.
- Singleton semantics (one row per tenant, lazily created).
- llm_adapter config resolution: DB settings override env, env fallback when
  no row exists.
- REQ-081: the persisted api_key is encrypted at rest (Fernet ciphertext),
  never plaintext.

Uses the same JWT + APIClient pattern as test_preference_views.py.
"""
from __future__ import annotations

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, UserRole
from persistence.encryption import ENCRYPTED_PREFIX
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import LlmSettings, Tenant, User, Workspace

_SECRET = "test-secret-not-a-real-key"

_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET=_SECRET,
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
)


@pytest.fixture
def llm_tenant(db):
    """A tenant with an admin and an editor user for LLM-settings tests."""
    tenant = Tenant.objects.create(name="LLM T", slug="llm-t", is_active=True)
    admin = User.objects.create(
        username="llmadmin", email="llmadmin@t.test", tenant=tenant
    )
    admin.set_password("llmpass123")
    admin.save(update_fields=["password"])
    editor = User.objects.create(
        username="llmeditor", email="llmeditor@t.test", tenant=tenant
    )
    editor.set_password("llmpass123")
    editor.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="LLM WS", preset={"name": "extended"}
        )
        UserRole.objects.create(
            tenant=tenant, user=admin, workspace=workspace, role=ROLE_ADMIN
        )
        UserRole.objects.create(
            tenant=tenant, user=editor, workspace=workspace, role=ROLE_EDITOR
        )
        yield tenant
    finally:
        clear_request_tenant()


def _login(client: APIClient, username: str) -> str:
    resp = client.post(
        "/api/v1/auth/login/",
        {"username": username, "password": "llmpass123"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    return resp.json()["token"]


def _auth(client: APIClient, token: str) -> None:
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")


# ---------------------------------------------------------------------------
# REST endpoint
# ---------------------------------------------------------------------------


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reports_mock_provider_without_env(llm_tenant, monkeypatch):
    """With no env provider configured the endpoint reports the safe default."""
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.get("/api/v1/llm-settings/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "mock"
    assert body["api_key_is_set"] is False
    # api_key must NEVER be serialized on read.
    assert "api_key" not in body


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reports_env_llm_provider(llm_tenant, monkeypatch):
    """GitHub #32: a fresh tenant's default row must reflect a configured
    ``LLM_PROVIDER`` env var, not silently stay 'mock'.

    Before the fix, ``get_or_create_llm_settings`` hard-coded
    ``provider=mock`` for the row created on first access, so
    ``GET /api/v1/llm-settings/`` reported 'mock' even when the deployment
    had a real provider configured via the environment (as documented in
    docker-compose.yml's ``LLM_PROVIDER`` passthrough).
    """
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.get("/api/v1/llm-settings/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "anthropic"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_ignores_invalid_env_provider(llm_tenant, monkeypatch):
    """An unrecognised ``LLM_PROVIDER`` value must not break the default;
    it falls back to the safe 'mock' default (GitHub #32)."""
    monkeypatch.setenv("LLM_PROVIDER", "not-a-real-provider")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.get("/api/v1/llm-settings/")
    assert resp.status_code == 200
    assert resp.json()["provider"] == "mock"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_does_not_persist_a_row(llm_tenant, monkeypatch):
    """[#276] Reading the settings must not materialise a row.

    ``_apply_db_settings`` gives an existing LlmSettings row unconditional
    precedence over the environment. As long as a plain GET created one, the
    deployment's ``LLM_PROVIDER`` was frozen into the database the first time
    an admin merely *opened* the settings page — every later ``.env`` change
    was then silently ignored. Row existence now means "an admin explicitly
    saved settings", which is what makes that precedence rule correct.
    """
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    assert client.get("/api/v1/llm-settings/").status_code == 200
    assert client.get("/api/v1/llm-settings/").status_code == 200

    set_request_tenant(llm_tenant.id)
    assert LlmSettings.objects.filter(tenant_id=llm_tenant.id).count() == 0


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reflects_env_model_and_base_url(llm_tenant, monkeypatch):
    """[#276] With no stored row the endpoint reports the effective env config.

    Otherwise the page shows an empty model/base_url while the adapter really
    uses the values from ``.env`` — the misleading state that hid finding 2.
    """
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    monkeypatch.setenv("LLM_API_KEY", "sk-from-env")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    body = client.get("/api/v1/llm-settings/").json()
    assert body["provider"] == "ollama"
    assert body["base_url"] == "http://localhost:11434"
    assert body["model_name"] == "llama3.1"
    assert body["api_key_is_set"] is True
    assert "api_key" not in body


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_env_provider_survives_a_settings_read(llm_tenant, monkeypatch):
    """[#276] End-to-end: reading the settings must not downgrade the adapter.

    Reproduces the reported symptom — AI features silently returning mock
    placeholders although ``.env`` configures a real provider.
    """
    from llm_adapter.providers import _read_config

    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "sk-from-env")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))
    assert client.get("/api/v1/llm-settings/").status_code == 200

    set_request_tenant(llm_tenant.id)
    cfg = _read_config()
    assert cfg.provider_name == "anthropic"
    assert cfg.api_key == "sk-from-env"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_explicit_write_still_wins_over_env(llm_tenant, monkeypatch):
    """An admin who deliberately selects ``mock`` must override the env.

    The counterpart to the test above: precedence is not dropped, it is tied
    to an explicit write. A stored row still beats ``.env``.
    """
    from llm_adapter.providers import _read_config

    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))
    resp = client.put(
        "/api/v1/llm-settings/", {"provider": "mock"}, format="json"
    )
    assert resp.status_code == 200

    set_request_tenant(llm_tenant.id)
    assert LlmSettings.objects.filter(tenant_id=llm_tenant.id).count() == 1
    assert _read_config().provider_name == "mock"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_put_updates_provider_and_stores_api_key_write_only(llm_tenant):
    """PUT stores the api_key but never echoes it back."""
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.put(
        "/api/v1/llm-settings/",
        {
            "provider": "anthropic",
            "api_key": "sk-secret-value",
            # AUD-2026-09-200 (DOC-03): this used to pin the retired model id
            # ``claude-3-opus-20240229`` as the expected value, which encoded a
            # dead Anthropic product in the test. The assertion below only
            # proves that an explicitly written model_name round-trips, so it
            # uses a neutral, provider-independent placeholder: no future model
            # deprecation can invalidate it. The provider's own current default
            # is asserted in tests/test_llm_int_02_03.py.
            "model_name": "test-model-roundtrip",
        },
        format="json",
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "anthropic"
    assert body["model_name"] == "test-model-roundtrip"
    assert body["api_key_is_set"] is True
    assert "api_key" not in body

    # The key is persisted but never leaked through the API.
    set_request_tenant(llm_tenant.id)
    row = LlmSettings.objects.get(tenant_id=llm_tenant.id)
    assert row.api_key == "sk-secret-value"
    # REQ-081: the DB column holds Fernet ciphertext, not the plaintext key.
    assert row.api_key_encrypted != "sk-secret-value"
    assert row.api_key_encrypted.startswith(ENCRYPTED_PREFIX)


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_ollama_without_base_url_is_rejected(llm_tenant):
    """[REQ-132] Selecting the Ollama provider without a base_url is a 400 —
    the backend must not silently fall back to localhost:11434."""
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.put(
        "/api/v1/llm-settings/",
        {"provider": "ollama", "base_url": ""},
        format="json",
    )
    assert resp.status_code == 400
    assert "base_url" in resp.content.decode().lower()


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_ollama_with_base_url_is_accepted(llm_tenant):
    """[REQ-132] Ollama with an explicit base_url saves successfully."""
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.put(
        "/api/v1/llm-settings/",
        {"provider": "ollama", "base_url": "http://localhost:11434"},
        format="json",
    )
    assert resp.status_code == 200
    assert resp.json()["provider"] == "ollama"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_patch_partial_update_keeps_existing_api_key(llm_tenant):
    """PATCH without api_key leaves the stored key intact."""
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    client.put(
        "/api/v1/llm-settings/",
        {"provider": "openai", "api_key": "sk-keepme"},
        format="json",
    )
    resp = client.patch(
        "/api/v1/llm-settings/", {"model_name": "gpt-4o"}, format="json"
    )
    assert resp.status_code == 200
    assert resp.json()["model_name"] == "gpt-4o"
    assert resp.json()["api_key_is_set"] is True

    set_request_tenant(llm_tenant.id)
    assert LlmSettings.objects.get(tenant_id=llm_tenant.id).api_key == "sk-keepme"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_opencode_go_provider_round_trips(llm_tenant):
    """``opencode_go`` is accepted on write and echoed back on read (#273/#274).

    The UI-side guard for unknown providers (issue #274) relies on a PATCH
    that omits ``provider`` leaving the stored one untouched, so both halves
    are asserted here.
    """
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    resp = client.patch(
        "/api/v1/llm-settings/", {"provider": "opencode_go"}, format="json"
    )
    assert resp.status_code == 200, resp.json()
    assert resp.json()["provider"] == "opencode_go"

    # A PATCH that leaves `provider` out must not reset it.
    resp = client.patch(
        "/api/v1/llm-settings/", {"model_name": "gpt-oss"}, format="json"
    )
    assert resp.status_code == 200, resp.json()
    assert resp.json()["provider"] == "opencode_go"

    resp = client.get("/api/v1/llm-settings/")
    assert resp.json()["provider"] == "opencode_go"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_non_admin_is_forbidden(llm_tenant):
    """A non-admin (editor) cannot read or write LLM settings."""
    client = APIClient()
    _auth(client, _login(client, "llmeditor"))

    assert client.get("/api/v1/llm-settings/").status_code == 403
    assert (
        client.put(
            "/api/v1/llm-settings/", {"provider": "mock"}, format="json"
        ).status_code
        == 403
    )


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_singleton_one_row_per_tenant(llm_tenant):
    """Repeated access never creates more than one row per tenant.

    The write uses a valid payload on purpose: ``{"provider": "ollama"}``
    without a ``base_url`` is rejected with 400 by the serializer, so before
    #276 this assertion was satisfied by the row the *GET* created rather than
    by the write under test.
    """
    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    client.get("/api/v1/llm-settings/")
    resp = client.put(
        "/api/v1/llm-settings/",
        {"provider": "ollama", "base_url": "http://localhost:11434"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    client.get("/api/v1/llm-settings/")

    set_request_tenant(llm_tenant.id)
    assert LlmSettings.objects.filter(tenant_id=llm_tenant.id).count() == 1


# ---------------------------------------------------------------------------
# llm_adapter integration (config resolution)
# ---------------------------------------------------------------------------


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_read_config_uses_db_settings_when_row_exists(llm_tenant, monkeypatch):
    """_read_config prefers the persisted LlmSettings row over env vars."""
    from llm_adapter.providers import _read_config

    monkeypatch.setenv("LLM_PROVIDER", "mock")
    set_request_tenant(llm_tenant.id)
    LlmSettings.objects.create(
        tenant_id=llm_tenant.id,
        provider="anthropic",
        api_key="sk-db",
        model_name="claude-x",
    )

    cfg = _read_config()
    assert cfg.provider_name == "anthropic"
    assert cfg.api_key == "sk-db"
    assert cfg.model_name == "claude-x"


@pytest.mark.django_db
def test_read_config_falls_back_to_env_without_tenant_context(monkeypatch):
    """Without an active tenant context, _read_config uses env vars only."""
    from llm_adapter.providers import _read_config

    clear_request_tenant()
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_API_KEY", "sk-env")

    cfg = _read_config()
    assert cfg.provider_name == "openai"
    assert cfg.api_key == "sk-env"


# ---------------------------------------------------------------------------
# #276 — visible provenance (config_source / env_override)
# ---------------------------------------------------------------------------


_ALL_ENV = (
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "LLM_MODEL_NAME",
    "LLM_MODEL",
    "LLM_API_BASE_URL",
    "LLM_BASE_URL",
)


def _clear_llm_env(monkeypatch) -> None:
    for name in _ALL_ENV:
        monkeypatch.delenv(name, raising=False)


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reports_environment_source_without_a_row(llm_tenant, monkeypatch):
    """No stored row: the response says so and reports no override."""
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "env-model")

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    body = client.get("/api/v1/llm-settings/").json()
    assert body["config_source"] == "environment"
    assert body["env_override"] == []


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reports_database_overrides_with_both_values(llm_tenant, monkeypatch):
    """A saved row that disagrees with .env is visible, with both values (#276)."""
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "env-model")

    set_request_tenant(llm_tenant.id)
    LlmSettings.objects.create(
        tenant_id=llm_tenant.id,
        provider="mock",
        model_name="db-model",
    )

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    body = client.get("/api/v1/llm-settings/").json()
    assert body["provider"] == "mock"  # the row wins, as documented
    assert body["config_source"] == "database"

    overrides = {entry["field"]: entry for entry in body["env_override"]}
    assert overrides["provider"]["env_value"] == "anthropic"
    assert overrides["provider"]["database_value"] == "mock"
    assert overrides["model_name"]["env_value"] == "env-model"
    assert overrides["model_name"]["database_value"] == "db-model"


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_get_reports_seed_default_source_and_the_effective_env(llm_tenant, monkeypatch):
    """A seeded row is not configuration: the response shows the effective env.

    Returning the raw ``mock`` row here would recreate the misleading state the
    issue reports — the page said mock while the adapter used the env provider.
    """
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "env-model")

    set_request_tenant(llm_tenant.id)
    LlmSettings.objects.create(
        tenant_id=llm_tenant.id,
        provider="mock",
        is_operator_configured=False,
    )

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))

    body = client.get("/api/v1/llm-settings/").json()
    assert body["provider"] == "anthropic"
    assert body["model_name"] == "env-model"
    assert body["config_source"] == "seed_default"
    assert body["env_override"] == []


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_put_promotes_a_seeded_row_to_authoritative(llm_tenant, monkeypatch):
    """The first save turns the seeded row into real configuration (#276)."""
    from llm_adapter.providers import _read_config

    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    set_request_tenant(llm_tenant.id)
    LlmSettings.objects.create(
        tenant_id=llm_tenant.id,
        provider="mock",
        is_operator_configured=False,
    )

    client = APIClient()
    _auth(client, _login(client, "llmadmin"))
    resp = client.put(
        "/api/v1/llm-settings/", {"provider": "mock"}, format="json"
    )
    assert resp.status_code == 200, resp.content
    assert resp.json()["config_source"] == "database"

    set_request_tenant(llm_tenant.id)
    row = LlmSettings.objects.get(tenant_id=llm_tenant.id)
    assert row.is_operator_configured is True
    # ...and from now on the deliberate choice wins over .env again.
    assert _read_config().provider_name == "mock"
