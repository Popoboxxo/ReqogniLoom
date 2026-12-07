"""Issue #276 — the configuration precedence contract, in one place.

Companion of ``test_env_config_names.py`` (which pins the adapter's own
``_read_env_config``). This file pins the rules everything else consumes:

* which environment spellings count as operator configuration, and in what order
  (``LLM_MODEL_NAME`` before ``LLM_MODEL``, ``LLM_API_BASE_URL`` before
  ``LLM_BASE_URL`` — both directions, so a deployment that only sets the compose
  name is never ignored again);
* that the shipped ``LLM_PROVIDER=mock`` default is *not* operator intent (it is
  what docker-compose injects; treating it as intent would make the bootstrap
  seed dead code in every container deployment);
* when a stored row overrides a different environment value — the signal whose
  absence was the actual defect (``config_source``/``env_override``).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from llm_adapter.config_precedence import (
    CONFIG_SOURCE_DATABASE,
    CONFIG_SOURCE_ENVIRONMENT,
    CONFIG_SOURCE_SEED_DEFAULT,
    config_source,
    describe_mismatches,
    env_override_mismatches,
    env_values,
    has_operator_env_config,
    is_operator_configured,
    operator_env_values,
)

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
    """Start every test with no LLM variable set (the test stack sets one)."""
    for name in _ALL_LLM_ENV:
        monkeypatch.delenv(name, raising=False)


def _cfg(**overrides) -> SimpleNamespace:
    """Minimal stand-in for ``ProviderConfig`` (attributes only)."""
    values = {
        "provider_name": "",
        "api_key": "",
        "api_base_url": None,
        "model_name": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _row(**overrides) -> SimpleNamespace:
    """Minimal stand-in for an ``LlmSettings`` row (attributes only)."""
    values = {
        "provider": "mock",
        "api_key": "",
        "base_url": "",
        "model_name": "",
        "is_operator_configured": True,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


# ---------------------------------------------------------------------------
# Environment spellings (both directions)
# ---------------------------------------------------------------------------


def test_env_values_reads_the_short_compose_spellings(monkeypatch):
    """``LLM_MODEL`` / ``LLM_BASE_URL`` alone are operator configuration."""
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434")

    values = env_values()

    assert values["model_name"] == {"env_var": "LLM_MODEL", "value": "llama3.1"}
    assert values["base_url"] == {
        "env_var": "LLM_BASE_URL",
        "value": "http://localhost:11434",
    }


def test_env_values_prefers_the_historical_long_spelling(monkeypatch):
    """When both spellings are set the historical name wins (documented)."""
    monkeypatch.setenv("LLM_MODEL_NAME", "gpt-4o")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    monkeypatch.setenv("LLM_API_BASE_URL", "http://explicit:11434")
    monkeypatch.setenv("LLM_BASE_URL", "http://fallback:11434")

    values = env_values()

    assert values["model_name"]["env_var"] == "LLM_MODEL_NAME"
    assert values["model_name"]["value"] == "gpt-4o"
    assert values["base_url"]["env_var"] == "LLM_API_BASE_URL"
    assert values["base_url"]["value"] == "http://explicit:11434"


def test_env_values_treats_blank_as_unset(monkeypatch):
    """``.env.example`` ships ``LLM_MODEL=`` — blank must not shadow anything."""
    monkeypatch.setenv("LLM_MODEL_NAME", "")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")

    assert env_values()["model_name"] == {
        "env_var": "LLM_MODEL",
        "value": "llama3.1",
    }


def test_bare_mock_provider_is_not_operator_configuration(monkeypatch):
    """The compose-injected ``LLM_PROVIDER=mock`` default expresses nothing.

    ``deploy/docker-compose.yml`` passes ``LLM_PROVIDER: ${LLM_PROVIDER:-mock}``,
    so the variable exists in every container. Counting it as intent would mean
    the bootstrap seed never runs on a shipped deployment.
    """
    monkeypatch.setenv("LLM_PROVIDER", "mock")

    assert env_values() == {"provider": {"env_var": "LLM_PROVIDER", "value": "mock"}}
    assert operator_env_values() == {}
    assert has_operator_env_config() is False


def test_mock_provider_plus_a_model_is_operator_configuration(monkeypatch):
    """One more variable turns the default into a real configuration."""
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")

    assert has_operator_env_config() is True


def test_real_provider_is_operator_configuration(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")

    assert has_operator_env_config() is True


# ---------------------------------------------------------------------------
# Row provenance
# ---------------------------------------------------------------------------


def test_is_operator_configured_defaults_to_true_for_unknown_rows():
    """A row without the flag (historical/proxy) must stay authoritative."""
    assert is_operator_configured(SimpleNamespace(provider="anthropic")) is True


def test_is_operator_configured_false_for_the_seed():
    assert is_operator_configured(_row(is_operator_configured=False)) is False


def test_is_operator_configured_none_row():
    assert is_operator_configured(None) is False


def test_config_source_environment_without_a_row():
    assert config_source(None) == CONFIG_SOURCE_ENVIRONMENT
    assert config_source(_row_instance(pk=None)) == CONFIG_SOURCE_ENVIRONMENT


def test_config_source_database_for_a_saved_row():
    assert config_source(_row_instance(pk=1)) == CONFIG_SOURCE_DATABASE


def test_config_source_seed_default_for_the_pristine_row():
    row = _row_instance(pk=1)
    row.is_operator_configured = False
    assert config_source(row) == CONFIG_SOURCE_SEED_DEFAULT


def test_config_source_honours_an_explicit_label():
    """An unsaved environment view of a seeded row keeps its provenance."""
    instance = _row_instance(pk=None)
    instance.config_source_label = CONFIG_SOURCE_SEED_DEFAULT

    assert config_source(instance) == CONFIG_SOURCE_SEED_DEFAULT


def _row_instance(**overrides):
    """A stand-in row that carries a ``pk`` like a model instance."""
    values = {"pk": 1, "is_operator_configured": True}
    values.update(overrides)
    return SimpleNamespace(**values)


# ---------------------------------------------------------------------------
# Override detection
# ---------------------------------------------------------------------------


def test_no_mismatch_when_nothing_is_stored():
    env = _cfg(provider_name="anthropic", model_name="claude")
    assert env_override_mismatches(env, None) == []


def test_seeded_row_is_not_an_override(monkeypatch):
    """The seed never overrides the environment — it only fills gaps."""
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    env = _cfg(provider_name="anthropic")

    assert env_override_mismatches(env, _row(is_operator_configured=False)) == []


def test_provider_mismatch_reports_both_values(monkeypatch):
    """The exact #276 recurrence: DB provider silently replaced the env one."""
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    env = _cfg(provider_name="anthropic")

    mismatches = env_override_mismatches(env, _row(provider="opencode_go"))

    assert mismatches == [
        {
            "field": "provider",
            "env_var": "LLM_PROVIDER",
            "env_value": "anthropic",
            "database_value": "opencode_go",
        }
    ]


def test_model_mismatch_reports_both_values(monkeypatch):
    """The model name is the value that surfaced as a provider-side HTTP 400."""
    monkeypatch.setenv("LLM_MODEL", "hy4-flash-free")
    env = _cfg(model_name="hy4-flash-free")

    mismatches = env_override_mismatches(env, _row(model_name="old-model"))

    assert len(mismatches) == 1
    assert mismatches[0]["field"] == "model_name"
    assert mismatches[0]["env_var"] == "LLM_MODEL"
    assert mismatches[0]["env_value"] == "hy4-flash-free"
    assert mismatches[0]["database_value"] == "old-model"


def test_agreement_is_not_a_mismatch(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_MODEL", "claude")
    env = _cfg(provider_name="anthropic", model_name="claude")

    assert env_override_mismatches(env, _row(provider="anthropic", model_name="claude")) == []


def test_empty_stored_value_does_not_override(monkeypatch):
    """An empty row field keeps the env value — nothing is overridden."""
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    env = _cfg(model_name="llama3.1")

    assert env_override_mismatches(env, _row(model_name="")) == []


def test_api_key_mismatch_is_reported_by_presence_only(monkeypatch):
    """A secret must never be echoed — only that two different keys exist."""
    monkeypatch.setenv("LLM_API_KEY", "sk-from-env")
    env = _cfg(api_key="sk-from-env")

    mismatches = env_override_mismatches(env, _row(api_key="sk-from-db"))

    assert mismatches == [
        {
            "field": "api_key",
            "env_var": "LLM_API_KEY",
            "env_value": "set",
            "database_value": "set",
        }
    ]
    assert "sk-from" not in repr(mismatches)


def test_trailing_slash_on_base_url_is_not_a_mismatch(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://opencode.ai/zen/go/v1")
    env = _cfg(api_base_url="https://opencode.ai/zen/go/v1")

    row = _row(base_url="https://opencode.ai/zen/go/v1/")

    assert env_override_mismatches(env, row) == []


def test_describe_mismatches_names_both_values():
    text = describe_mismatches(
        [
            {
                "field": "provider",
                "env_var": "LLM_PROVIDER",
                "env_value": "anthropic",
                "database_value": "mock",
            }
        ]
    )

    assert "LLM_PROVIDER" in text
    assert "anthropic" in text
    assert "mock" in text
