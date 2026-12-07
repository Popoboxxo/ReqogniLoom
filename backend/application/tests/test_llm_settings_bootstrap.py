"""Issue #276 — the guarded first-run ``LlmSettings`` seed.

The original defect was a *migration* that wrote a ``provider=mock`` row for
every tenant, combined with a resolver that lets a row override the
environment: after ``migrate`` the deployment's ``LLM_PROVIDER`` was silently
ineffective. The fix moved the seed to the post-migrate bootstrap and made it
conditional. These tests pin the three cases the issue names:

* fresh database **without** operator configuration → the seeded ``mock`` row;
* fresh database **with** ``LLM_PROVIDER``/model in the environment → no
  competing row, the environment wins;
* existing row + environment → the row is never touched and a *visible* warning
  reports both values.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from application.llm_settings_bootstrap import (
    report_env_override,
    seed_default_llm_settings,
)
from persistence.models import LlmSettings, Tenant
from persistence.tenancy import TenantContext

_ALL_LLM_ENV = (
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "LLM_MODEL_NAME",
    "LLM_MODEL",
    "LLM_API_BASE_URL",
    "LLM_BASE_URL",
)


@pytest.fixture(autouse=True)
def _clean_llm_env(monkeypatch):
    """No LLM variable is set unless the test sets one.

    The test stack's compose file injects ``LLM_PROVIDER=mock``; without this
    fixture every seed test would silently take the "operator configured"
    branch.
    """
    for name in _ALL_LLM_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tenant(db) -> Tenant:
    return Tenant.objects.create(name="Seed Tenant", slug="seed-tenant")


@contextmanager
def _active(tenant: Tenant) -> Iterator[None]:
    """Activate *tenant* for the tenant-scoped manager, then restore."""
    had_tenant = TenantContext.is_set()
    previous = TenantContext.get_tenant() if had_tenant else None
    TenantContext.set_tenant(tenant.id)
    try:
        yield
    finally:
        if previous is None:
            TenantContext.clear_tenant()
        else:
            TenantContext.set_tenant(previous)


def _rows(tenant: Tenant) -> list[LlmSettings]:
    with _active(tenant):
        return list(LlmSettings.objects.filter(tenant_id=tenant.id))


# ---------------------------------------------------------------------------
# Fresh install without operator configuration → seeded mock row
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_creates_the_pristine_default_row(tenant: Tenant) -> None:
    """A really fresh install gets a usable, non-authoritative row."""
    assert seed_default_llm_settings(tenant.id) is True

    rows = _rows(tenant)
    assert len(rows) == 1
    row = rows[0]
    assert row.provider == "mock"
    assert row.is_operator_configured is False
    assert row.api_key == ""
    assert row.base_url == ""
    assert row.model_name == ""


@pytest.mark.django_db
def test_seed_treats_the_compose_default_provider_as_unconfigured(
    tenant: Tenant, monkeypatch
) -> None:
    """``LLM_PROVIDER=mock`` is what compose injects, not operator intent."""
    monkeypatch.setenv("LLM_PROVIDER", "mock")

    assert seed_default_llm_settings(tenant.id) is True
    assert len(_rows(tenant)) == 1


@pytest.mark.django_db
def test_seed_is_idempotent(tenant: Tenant) -> None:
    """Running it twice (two deploys) creates exactly one row and no rewrite."""
    assert seed_default_llm_settings(tenant.id) is True
    assert seed_default_llm_settings(tenant.id) is False

    rows = _rows(tenant)
    assert len(rows) == 1
    assert rows[0].is_operator_configured is False


# ---------------------------------------------------------------------------
# Fresh install WITH operator configuration → no row, the env wins
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_is_skipped_when_the_environment_configures_a_provider(
    tenant: Tenant, monkeypatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_API_KEY", "sk-from-env")

    assert seed_default_llm_settings(tenant.id) is False
    assert _rows(tenant) == []


@pytest.mark.django_db
def test_seed_is_skipped_when_only_the_model_is_configured(
    tenant: Tenant, monkeypatch
) -> None:
    """Even a model alone means the deployment is configured — no competition."""
    monkeypatch.setenv("LLM_MODEL", "llama3.1")

    assert seed_default_llm_settings(tenant.id) is False
    assert _rows(tenant) == []


@pytest.mark.django_db
def test_reported_symptom_env_wins_after_a_bootstrap_seed(
    tenant: Tenant, monkeypatch
) -> None:
    """The exact #276 symptom, asserted fixed.

    A fresh install seeded the mock row first (no environment at deploy time).
    Setting ``LLM_PROVIDER``/``LLM_MODEL`` afterwards and restarting must change
    the effective provider — with the original migration comment
    ("DB row wins unconditionally") the deployment stayed on mock.
    """
    from llm_adapter.providers import _read_config

    assert seed_default_llm_settings(tenant.id) is True

    monkeypatch.setenv("LLM_PROVIDER", "opencode_go")
    monkeypatch.setenv("LLM_MODEL", "deepseek-v4-flash")

    with _active(tenant):
        cfg = _read_config()

    assert cfg.provider_name == "opencode_go"
    assert cfg.model_name == "deepseek-v4-flash"


# ---------------------------------------------------------------------------
# Existing row + environment → row untouched, mismatch reported
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_seed_never_overwrites_an_existing_row(tenant: Tenant, monkeypatch) -> None:
    """An existing row is untouched — not even when the environment disagrees."""
    with _active(tenant):
        LlmSettings.objects.create(tenant=tenant, provider="anthropic", api_key="sk-db")

    monkeypatch.setenv("LLM_PROVIDER", "openai")

    assert seed_default_llm_settings(tenant.id) is False

    row = _rows(tenant)[0]
    assert row.provider == "anthropic"
    assert row.api_key == "sk-db"
    assert row.is_operator_configured is True


@pytest.mark.django_db
def test_existing_row_still_wins_but_the_override_is_reported(
    tenant: Tenant, monkeypatch, caplog
) -> None:
    """Precedence stays (row wins), silence does not (both values are logged)."""
    from llm_adapter.providers import _read_config

    with _active(tenant):
        LlmSettings.objects.create(
            tenant=tenant, provider="mock", model_name="old-model"
        )

    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "hy4-flash-free")

    with _active(tenant):
        cfg = _read_config()
    assert cfg.provider_name == "mock"
    assert cfg.model_name == "old-model"

    with caplog.at_level(logging.WARNING, logger="reqogniloom"):
        mismatches = report_env_override(tenant.id)

    fields = {entry["field"] for entry in mismatches}
    assert fields == {"provider", "model_name"}
    text = caplog.text
    assert "overrides the environment configuration" in text
    assert "anthropic" in text and "mock" in text
    assert "hy4-flash-free" in text and "old-model" in text


@pytest.mark.django_db
def test_report_is_silent_when_the_environment_agrees(
    tenant: Tenant, monkeypatch, caplog
) -> None:
    with _active(tenant):
        LlmSettings.objects.create(tenant=tenant, provider="anthropic")

    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    with caplog.at_level(logging.WARNING, logger="reqogniloom"):
        assert report_env_override(tenant.id) == []

    assert "overrides" not in caplog.text


@pytest.mark.django_db
def test_report_is_silent_for_the_seeded_row(tenant: Tenant, monkeypatch) -> None:
    """A non-authoritative row cannot override anything — nothing to report."""
    assert seed_default_llm_settings(tenant.id) is True
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    assert report_env_override(tenant.id) == []


@pytest.mark.django_db
def test_report_returns_empty_without_a_row(tenant: Tenant, monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    assert report_env_override(tenant.id) == []
