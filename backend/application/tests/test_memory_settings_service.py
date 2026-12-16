"""Regression tests for ``MemorySettingsService`` serialization (F8).

Plan A T-A0b-6 moved every per-backend value into
``backend_options``/``backend_secrets_encrypted``; the flat REST fields are
derived from those maps. ``_serialize`` therefore decrypts the secret blob to
answer ``*_api_key_is_set``, and must degrade to ``{}`` instead of raising when
``FIELD_ENCRYPTION_KEY`` was rotated (``decrypt_secret`` raises ``InvalidToken``
over ciphertext the current key cannot read). An admin ``GET`` must never 500
over that (the original F8 report).
"""
from __future__ import annotations

import json

import pytest

from application.memory_settings_service import (
    MemorySettingsService,
    effective_settings_with_env_fallback,
)
from memory.models import SystemMemorySettings
from persistence.encryption import encrypt_secret
from persistence.qdrant_config import (
    DEFAULT_QDRANT_COLLECTION_PREFIX,
    DEFAULT_QDRANT_DISTANCE,
    DEFAULT_QDRANT_HNSW_EF_CONSTRUCT,
    DEFAULT_QDRANT_HNSW_M,
    DEFAULT_QDRANT_TIMEOUT,
)

#: A Fernet-shaped token (the ``gAAAA`` prefix is exactly what
#: ``decrypt_secret`` keys on) that is NOT decryptable with the test key.
_UNDECRYPTABLE_CIPHERTEXT = "gAAAA" + "not-a-valid-fernet-token"


def _secrets_blob(**secrets: str) -> str:
    return encrypt_secret(json.dumps({"honcho": secrets, "qdrant": secrets}))


def test_serialize_reports_api_key_set_from_backend_secrets() -> None:
    """``_is_set`` reflects the decrypted map, never the plaintext."""
    row = SystemMemorySettings(
        backend_secrets_encrypted=_secrets_blob(api_key="sk-stored"),
    )

    data = MemorySettingsService._serialize(row)

    assert data["qdrant_api_key_is_set"] is True
    assert data["honcho_api_key_is_set"] is True
    # ...and the secret itself is never part of the envelope.
    assert "qdrant_api_key" not in data
    assert "honcho_api_key" not in data


def test_serialize_derives_flat_option_fields_from_the_map() -> None:
    """The flat compatibility fields survive as derived values (T-A0b-6)."""
    row = SystemMemorySettings(
        backend_options={
            "honcho": {"base_url": "http://honcho.test:8000"},
            "qdrant": {"base_url": "http://qdrant.test:6333", "prefer_grpc": True},
        }
    )

    data = MemorySettingsService._serialize(row)

    assert data["honcho_base_url"] == "http://honcho.test:8000"
    assert data["honcho_base_url_is_override"] is True
    assert data["qdrant_base_url"] == "http://qdrant.test:6333"
    assert data["qdrant_prefer_grpc"] is True
    assert data["qdrant_timeout"] is None
    assert data["qdrant_timeout_is_override"] is False


def test_serialize_survives_undecryptable_blob() -> None:
    """A rotated key degrades the flags instead of raising."""
    row = SystemMemorySettings(backend_secrets_encrypted=_UNDECRYPTABLE_CIPHERTEXT)

    data = MemorySettingsService._serialize(row)

    assert data["qdrant_api_key_is_set"] is False
    assert data["honcho_api_key_is_set"] is False


def test_serialize_empty_or_missing_row_is_not_set() -> None:
    """No ciphertext -> ``False``; a missing row must not raise either."""
    empty = MemorySettingsService._serialize(SystemMemorySettings())
    assert empty["qdrant_api_key_is_set"] is False
    assert empty["honcho_api_key_is_set"] is False

    assert MemorySettingsService._serialize(None)["qdrant_api_key_is_set"] is False
    assert MemorySettingsService._serialize(None)["honcho_api_key_is_set"] is False


def test_effective_settings_with_env_fallback_precedence_and_types(monkeypatch) -> None:
    """Override > env > default, with int/float/bool env conversion."""
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("EMBEDDING_MODEL_NAME", "env-model")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.test:11434")
    monkeypatch.setenv("EMBEDDING_TIMEOUT", "42")
    monkeypatch.setenv("MEMORY_BACKEND", "honcho")
    monkeypatch.setenv("HONCHO_BASE_URL", "http://honcho.test:8000")
    monkeypatch.setenv("HONCHO_DIALECTIC_LEVEL", "high")
    monkeypatch.setenv("HONCHO_PEER_NAME", "peer-from-env")
    monkeypatch.setenv("HONCHO_WORKSPACE_ID", "ws-from-env")
    monkeypatch.setenv("HONCHO_APP_ID", "app-from-env")
    monkeypatch.setenv("HONCHO_SESSION_TTL", "3600")
    monkeypatch.setenv("HONCHO_VERSION", "v1.2.3")
    monkeypatch.setenv("QDRANT_BASE_URL", "http://qdrant.test:6333")
    monkeypatch.setenv("QDRANT_COLLECTION_PREFIX", "env-prefix")
    monkeypatch.setenv("QDRANT_DISTANCE", "Cosine")
    monkeypatch.setenv("QDRANT_TIMEOUT", "2.5")
    monkeypatch.setenv("QDRANT_HNSW_M", "17")
    monkeypatch.setenv("QDRANT_HNSW_EF_CONSTRUCT", "33")
    monkeypatch.setenv("QDRANT_PREFER_GRPC", "YES")
    monkeypatch.setenv("MEMORY_WRITE_RATE_LIMIT_PER_HOUR", "120")

    effective = {
        "embedding_provider": "openai",
        "embedding_timeout": 99,
        "honcho_version": "override-version",
        "qdrant_prefer_grpc": False,
        "memory_write_rate_limit_per_hour": 0,
        "qdrant_timeout": 7.25,
    }

    result = effective_settings_with_env_fallback(effective)

    # Override wins, including falsy non-None values.
    assert result["embedding_provider"] == "openai"
    assert result["embedding_timeout"] == 99
    assert result["honcho_version"] == "override-version"
    assert result["qdrant_prefer_grpc"] is False
    assert result["memory_write_rate_limit_per_hour"] == 0
    assert result["qdrant_timeout"] == 7.25
    # None fields fall back to env with the right types.
    assert result["embedding_model_name"] == "env-model"
    assert result["memory_backend"] == "honcho"
    assert result["honcho_session_ttl"] == 3600
    assert result["qdrant_hnsw_m"] == 17
    assert result["qdrant_hnsw_ef_construct"] == 33
    # The input dict is not mutated.
    assert effective["embedding_provider"] == "openai"
    assert "memory_backend" not in effective

    # With no override the env values win and are converted to their types.
    env_only = effective_settings_with_env_fallback({})
    assert env_only["embedding_provider"] == "ollama"
    assert env_only["embedding_timeout"] == 42
    assert env_only["qdrant_timeout"] == 2.5
    assert env_only["qdrant_prefer_grpc"] is True
    assert env_only["memory_write_rate_limit_per_hour"] == 120
    assert isinstance(env_only["qdrant_timeout"], float)
    assert isinstance(env_only["embedding_timeout"], int)
    assert isinstance(env_only["qdrant_prefer_grpc"], bool)

    # Defaults when neither override nor env is set.
    for var in (
        "EMBEDDING_PROVIDER",
        "EMBEDDING_MODEL_NAME",
        "OLLAMA_BASE_URL",
        "EMBEDDING_TIMEOUT",
        "MEMORY_BACKEND",
        "HONCHO_BASE_URL",
        "HONCHO_DIALECTIC_LEVEL",
        "HONCHO_PEER_NAME",
        "HONCHO_WORKSPACE_ID",
        "HONCHO_APP_ID",
        "HONCHO_SESSION_TTL",
        "HONCHO_VERSION",
        "QDRANT_BASE_URL",
        "QDRANT_COLLECTION_PREFIX",
        "QDRANT_DISTANCE",
        "QDRANT_TIMEOUT",
        "QDRANT_HNSW_M",
        "QDRANT_HNSW_EF_CONSTRUCT",
        "QDRANT_PREFER_GRPC",
        "MEMORY_WRITE_RATE_LIMIT_PER_HOUR",
    ):
        monkeypatch.delenv(var, raising=False)

    defaults = effective_settings_with_env_fallback({})
    assert defaults["embedding_provider"] == "sentence-transformers"
    assert defaults["embedding_model_name"] is None
    assert defaults["embedding_timeout"] == 10
    assert defaults["memory_backend"] == "pgvector"
    assert defaults["honcho_session_ttl"] is None
    assert defaults["honcho_version"] is None
    assert defaults["qdrant_collection_prefix"] == DEFAULT_QDRANT_COLLECTION_PREFIX
    assert defaults["qdrant_distance"] == DEFAULT_QDRANT_DISTANCE
    assert defaults["qdrant_timeout"] == float(DEFAULT_QDRANT_TIMEOUT)
    assert defaults["qdrant_hnsw_m"] == DEFAULT_QDRANT_HNSW_M
    assert defaults["qdrant_hnsw_ef_construct"] == DEFAULT_QDRANT_HNSW_EF_CONSTRUCT
    assert defaults["qdrant_prefer_grpc"] is False
    assert defaults["memory_write_rate_limit_per_hour"] == 60


def test_rest_reexports_the_effective_settings_helper() -> None:
    """REST keeps the old private name as an alias to the service function."""
    from memory import memory_rest

    assert memory_rest._with_env_fallback is effective_settings_with_env_fallback


@pytest.mark.django_db
def test_get_effective_settings_survives_undecryptable_stored_key() -> None:
    """End-to-end F8: the admin read must not 500 on undecryptable ciphertext."""
    SystemMemorySettings.objects.create(
        backend_secrets_encrypted=_UNDECRYPTABLE_CIPHERTEXT,
    )

    data = MemorySettingsService().get_effective_settings()

    assert data["qdrant_api_key_is_set"] is False
    assert "qdrant_api_key" not in data
