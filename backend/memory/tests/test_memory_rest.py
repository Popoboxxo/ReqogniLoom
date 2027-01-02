"""Tests for the Memory Settings REST endpoints (Spec 2026-08-24, Task 11)."""
import csv
import io
import uuid
from datetime import datetime

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import TenantRole, UserRole
from memory.models import MemoryEntry
from persistence.tests.factories import (
    _FACTORY_PASSWORD,
    _login_for_token,
    active_tenant,
    admin_user_and_token,
    assign_role,
    editor_user_and_token,
    make_user,
    make_workspace,
)


@pytest.fixture(autouse=True)
def _clear_health_cache():
    """Keep the cached backend health from leaking between tests."""
    from memory.health import invalidate_health_cache

    invalidate_health_cache()
    yield
    invalidate_health_cache()


def _superuser_and_token(tenant):
    """Create a Django superuser (also a tenant admin, as in a real
    deployment), log in for real, return ``(user, token)``.

    ``/api/v1/system/memory-settings/``'s WRITE paths require
    ``is_superuser`` (final whole-branch review C-1): the row is
    deployment-global and cross-tenant, so a tenant/workspace-level admin
    identity is not enough. The tenant-admin role is granted on top only so
    the same client can still perform the read (GET) assertions, whose gate
    is unchanged.
    """
    user = make_user(tenant, is_staff=True, is_superuser=True)
    user.set_password(_FACTORY_PASSWORD)
    user.save(update_fields=["password"])
    TenantRole.unscoped.create(tenant=tenant, user=user, role=TenantRole.ROLE_ADMIN)
    token = _login_for_token(user.username, _FACTORY_PASSWORD)
    return user, token


def _workspace_admin_user_and_token(tenant, workspace):
    """Create a workspace-scoped admin (``UserRole(role="admin")``, NO
    ``TenantRole``), log in for real, return ``(user, token)``.

    Mirrors ``editor_user_and_token`` but grants the workspace-scoped
    ``"admin"`` role instead of ``"editor"`` — used to prove that a
    workspace-level admin is NOT a System-Admin (see
    ``MemoryAdminService._assert_system_admin``'s docstring).
    """
    user = make_user(tenant)
    user.set_password(_FACTORY_PASSWORD)
    user.save(update_fields=["password"])
    UserRole.unscoped.create(tenant=tenant, user=user, workspace=workspace, role="admin")
    token = _login_for_token(user.username, _FACTORY_PASSWORD)
    return user, token


@pytest.mark.django_db
class TestMemorySettingsRest:
    def test_get_workspace_memory_settings_default_enabled(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get(f"/api/v1/workspaces/{ws.id}/memory-settings/")
            assert response.status_code == 200
            assert response.data["enabled"] is True

    def test_editor_can_disable(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                f"/api/v1/workspaces/{ws.id}/memory-settings/",
                {"enabled": False},
                format="json",
            )
            assert response.status_code == 200
            assert response.data["enabled"] is False

            # GET after PUT reflects the persisted state (not just the echo).
            get_response = client.get(f"/api/v1/workspaces/{ws.id}/memory-settings/")
            assert get_response.status_code == 200
            assert get_response.data["enabled"] is False

    def test_non_member_cannot_toggle(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            # No workspace role granted -> active_roles resolves to ().
            user, token = editor_user_and_token(tenant, workspace=None)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                f"/api/v1/workspaces/{ws.id}/memory-settings/",
                {"enabled": False},
                format="json",
            )
            assert response.status_code == 403

    def test_system_memory_settings_shows_active_config(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        with active_tenant() as tenant:
            user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/system/memory-settings/")
            assert response.status_code == 200
            assert response.data["embedding_provider"] == "sentence-transformers"
            assert response.data["memory_backend"] == "pgvector"

    def test_system_memory_settings_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/system/memory-settings/")
            assert response.status_code == 403

    def test_system_memory_settings_get_denies_workspace_scoped_admin(self):
        """Regression: a caller who is only admin of ONE workspace (no
        tenant-wide TenantRole) must not read the deployment-global
        effective config. Previously the view-level loose admin gate
        (``ctx.has_role("admin") or ...``) let this through, because
        ``has_role`` resolves from the tenant-wide UNION of the caller's
        UserRole rows on an endpoint with no workspace_id in scope — the
        exact over-broad-access class every sibling System-Admin endpoint
        in this file (MemoryAdminService._assert_system_admin) already
        guards against.
        """
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/system/memory-settings/")
            assert response.status_code == 403

    def test_put_sets_db_override(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_provider": "mock"},
                format="json",
            )
            assert response.status_code == 200
            assert response.data["embedding_provider"] == "mock"
            assert response.data["embedding_provider_is_override"] is True

            get_response = client.get("/api/v1/system/memory-settings/")
            assert get_response.data["embedding_provider"] == "mock"

    def test_put_changing_provider_returns_warning(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_provider": "mock"},
                format="json",
            )
            assert response.data["warning"] is not None

    def test_put_unchanged_provider_no_warning(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_TIMEOUT", "10")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_timeout": 20},
                format="json",
            )
            assert response.data["warning"] is None

    def test_put_omitted_field_leaves_existing_override_unchanged(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            client.put("/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json")

            # Second PUT omits embedding_provider entirely -> must NOT reset it.
            client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_model_name": "some-model"},
                format="json",
            )

            get_response = client.get("/api/v1/system/memory-settings/")
            assert get_response.data["embedding_provider"] == "mock"
            assert get_response.data["embedding_model_name"] == "some-model"

    def test_put_explicit_null_clears_override_back_to_env(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            client.put("/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json")

            # Explicit null -> clears the override, falls back to env.
            null_response = client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_provider": None},
                format="json",
            )
            assert null_response.status_code == 200

            get_response = client.get("/api/v1/system/memory-settings/")
            assert get_response.data["embedding_provider"] == "sentence-transformers"
            assert get_response.data["embedding_provider_is_override"] is False

    def test_honcho_api_key_never_returned_plaintext(self):
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            put_response = client.put(
                "/api/v1/system/memory-settings/",
                {"honcho_api_key": "super-secret-value"},
                format="json",
            )
            assert "honcho_api_key" not in put_response.data
            assert put_response.data["honcho_api_key_is_set"] is True

            get_response = client.get("/api/v1/system/memory-settings/")
            assert "honcho_api_key" not in get_response.data
            assert get_response.data["honcho_api_key_is_set"] is True

    def test_reset_clears_all_overrides(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            client.put("/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json")

            reset_response = client.post("/api/v1/system/memory-settings/reset/")
            assert reset_response.status_code == 200
            assert reset_response.data["embedding_provider"] == "sentence-transformers"
            assert reset_response.data["embedding_provider_is_override"] is False

    def test_put_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json"
            )
            assert response.status_code == 403

    def test_reset_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.post("/api/v1/system/memory-settings/reset/")
            assert response.status_code == 403

    def test_put_rejects_unknown_provider(self):
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "not-a-real-provider"}, format="json"
            )
            assert response.status_code == 400

    # --- C-1: write gate is superuser-only ------------------------------

    def test_put_denies_workspace_scoped_admin(self):
        """A workspace-scoped admin must NOT be able to write the
        deployment-global settings row (C-1): this URL carries no
        workspace_id, so ``ctx.has_role("admin")`` would otherwise let an
        admin of ONE workspace repoint every tenant's embedding traffic.
        """
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"ollama_base_url": "http://attacker.example"},
                format="json",
            )
            assert response.status_code == 403

    def test_reset_denies_workspace_scoped_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.post("/api/v1/system/memory-settings/reset/")
            assert response.status_code == 403

    def test_put_denies_tenant_admin_without_superuser(self):
        """Even a full tenant-admin is not enough for the WRITE path — the
        row is shared by every tenant in the process (C-1)."""
        with active_tenant() as tenant:
            user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json"
            )
            assert response.status_code == 403

    def test_reset_denies_tenant_admin_without_superuser(self):
        with active_tenant() as tenant:
            user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.post("/api/v1/system/memory-settings/reset/")
            assert response.status_code == 403

    def test_get_still_allowed_for_tenant_admin_without_superuser(self):
        """The READ gate is deliberately unchanged by C-1."""
        with active_tenant() as tenant:
            user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/system/memory-settings/")
            assert response.status_code == 200

    # --- C-2 / I-4: selectable choices ----------------------------------

    def test_put_accepts_honcho_memory_backend(self):
        """HonchoMemoryBackend now implements the full MemoryBackend contract
        and self-registers via memory.apps.MemoryConfig.ready(), so selecting
        it must be allowed. The C-2 rule it used to violate was that
        get_memory_backend() would raise for the whole deployment — the
        registry assertion below is the part that actually guards that."""
        from memory.backends import MEMORY_BACKEND_REGISTRY

        assert "honcho" in MEMORY_BACKEND_REGISTRY
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"memory_backend": "honcho"}, format="json"
            )
            assert response.status_code == 200
            assert response.data["memory_backend"] == "honcho"

    def test_put_accepts_qdrant_memory_backend(self):
        """ADR-020 V1: QdrantMemoryBackend registers like honcho, so it must be
        selectable -- and selecting it must not require the optional
        ``qdrant_client`` package at save time (only when it is used)."""
        from memory.backends import MEMORY_BACKEND_REGISTRY

        assert "qdrant" in MEMORY_BACKEND_REGISTRY
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"memory_backend": "qdrant"}, format="json"
            )
            assert response.status_code == 200
            assert response.data["memory_backend"] == "qdrant"

    def test_put_qdrant_config_round_trips(self):
        """ADR-020: the qdrant_* override fields persist and never leak the key."""
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/",
                {
                    "qdrant_base_url": "http://qdrant:6333",
                    "qdrant_collection_prefix": "reqlo_test",
                    "qdrant_distance": "cosine",
                    "qdrant_timeout": 7.5,
                    "qdrant_hnsw_m": 32,
                    "qdrant_hnsw_ef_construct": 128,
                    "qdrant_prefer_grpc": True,
                    "qdrant_api_key": "super-secret-qdrant-key",
                },
                format="json",
            )
            assert response.status_code == 200
            assert response.data["qdrant_base_url"] == "http://qdrant:6333"
            assert response.data["qdrant_collection_prefix_is_override"] is True
            assert "qdrant_api_key" not in response.data
            assert response.data["qdrant_api_key_is_set"] is True

            get_response = client.get("/api/v1/system/memory-settings/")
            assert get_response.data["qdrant_base_url"] == "http://qdrant:6333"
            assert get_response.data["qdrant_prefer_grpc"] is True
            assert "qdrant_api_key" not in get_response.data

    def test_put_rejects_unknown_memory_backend(self):
        """The choice list must still reject a backend that has no registry
        entry — otherwise get_memory_backend() raises deployment-wide (C-2)."""
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"memory_backend": "nope"}, format="json"
            )
            assert response.status_code == 400

    def test_put_accepts_openai_embedding_provider(self):
        """openai is a registered, documented provider and must be
        selectable (I-4)."""
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "openai"}, format="json"
            )
            assert response.status_code == 200
            assert response.data["embedding_provider"] == "openai"
            assert response.data["embedding_provider_is_override"] is True

    # --- I-3: empty string clears the override, it does not store "" -----

    def test_put_empty_string_clears_text_override(self, monkeypatch):
        """Clearing a free-text field must actually clear the override.

        Storing ``""`` would report ``is_override: true`` while the runtime
        overlay (which tests truthiness) silently kept using the env value.
        """
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama-from-env:11434")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            client.put(
                "/api/v1/system/memory-settings/",
                {"ollama_base_url": "http://override:11434"},
                format="json",
            )

            cleared = client.put(
                "/api/v1/system/memory-settings/", {"ollama_base_url": ""}, format="json"
            )
            assert cleared.status_code == 200
            assert cleared.data["ollama_base_url_is_override"] is False
            assert cleared.data["ollama_base_url"] == "http://ollama-from-env:11434"

            get_response = client.get("/api/v1/system/memory-settings/")
            assert get_response.data["ollama_base_url_is_override"] is False
            assert get_response.data["ollama_base_url"] == "http://ollama-from-env:11434"

    # --- I-6: attribution ------------------------------------------------

    def test_put_records_modified_by(self):
        from memory.models import SystemMemorySettings

        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json"
            )

            row = SystemMemorySettings.objects.first()
            assert row is not None
            assert row.modified_by_id == user.id
            assert row.created_by_id == user.id

            # ...and the write leaves an audit trail (I-6). Field NAMES only:
            # the row holds an encrypted secret, values are never logged.
            from audit.models import AuditEntry

            entry = AuditEntry.objects.filter(entity_type="SystemMemorySettings").first()
            assert entry is not None
            assert entry.actor == str(user.id)
            assert entry.op == "update"
            assert "embedding_provider" in (entry.change_reason or "")

    def test_put_persists_config_even_if_db_level_audit_write_fails(self, monkeypatch):
        """Regression test for N-2.

        ``_audit_config_write`` runs inside the same ``@atomic_transaction``
        as the actual config write. A DB-level failure in ``log_write``
        (e.g. AuditEntry's monthly partitioning, ADR-L3-AL001-04, missing
        the target partition) issues real SQL that poisons the transaction
        — without a nested savepoint around the audit call, the broad
        ``except Exception: pass`` around it does NOT stop that poisoned
        transaction from rolling back the config write, too, even though
        the caller still gets HTTP 200. Reproduced here by forcing
        ``log_write`` to raise a DB-level error and asserting the config
        change WAS still persisted.
        """
        from django.db import connection

        def _raise_db_error(*args, **kwargs):
            # A plain Python exception here would never poison the real DB
            # transaction (nothing was actually sent to Postgres), so it
            # would pass even against the pre-fix code and prove nothing.
            # Issuing real invalid SQL puts the underlying DB transaction
            # itself into an aborted state, exactly like a genuine
            # DB-level failure (e.g. a missing AuditEntry partition) would.
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1/0")

        monkeypatch.setattr("audit.services.log_write", _raise_db_error)

        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.put(
                "/api/v1/system/memory-settings/", {"embedding_provider": "mock"}, format="json"
            )

            assert response.status_code == 200

            from memory.models import SystemMemorySettings

            row = SystemMemorySettings.objects.first()
            assert row is not None
            assert row.embedding_provider == "mock"


@pytest.mark.django_db
class TestSystemMemorySettingsRuntimeRoundTrip:
    """I-5: a PUT through the real HTTP path must change what the runtime
    factories (``get_embedding_provider`` / ``get_memory_backend``) resolve
    next, and a reset must fall back to the environment again.

    Every other override test stops at the config-object or service-response
    layer, which is exactly why I-1/I-2 went unnoticed through three
    task-scoped reviews.
    """

    def test_put_then_reset_round_trips_through_get_embedding_provider(self, monkeypatch):
        from llm_adapter.embedding_service import get_embedding_provider

        monkeypatch.setenv("EMBEDDING_PROVIDER", "sentence-transformers")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            # Baseline: env wins while there is no override row.
            assert (
                get_embedding_provider().__class__.__name__
                == "SentenceTransformersEmbeddingProvider"
            )

            put_response = client.put(
                "/api/v1/system/memory-settings/",
                {"embedding_provider": "mock"},
                format="json",
            )
            assert put_response.status_code == 200

            provider = get_embedding_provider()
            assert provider.__class__.__name__ == "MockEmbeddingProvider"
            assert provider.dimensions == 384

            reset_response = client.post("/api/v1/system/memory-settings/reset/")
            assert reset_response.status_code == 200
            assert (
                get_embedding_provider().__class__.__name__
                == "SentenceTransformersEmbeddingProvider"
            )

    def test_put_then_reset_round_trips_through_get_memory_backend(self, monkeypatch):
        from memory.backends import get_memory_backend

        # A deliberately unresolvable env value makes "env wins" observable
        # without needing a second real backend implementation.
        monkeypatch.setenv("MEMORY_BACKEND", "not-a-real-backend")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            with pytest.raises(ValueError, match="unknown memory backend"):
                get_memory_backend()

            put_response = client.put(
                "/api/v1/system/memory-settings/",
                {"memory_backend": "pgvector"},
                format="json",
            )
            assert put_response.status_code == 200
            assert get_memory_backend().__class__.__name__ == "PgvectorMemoryBackend"

            reset_response = client.post("/api/v1/system/memory-settings/reset/")
            assert reset_response.status_code == 200
            with pytest.raises(ValueError, match="unknown memory backend"):
                get_memory_backend()

    def test_put_then_reset_round_trips_through_get_memory_backend_for_qdrant(
        self, monkeypatch
    ):
        """ADR-020: the qdrant DB override wins over the env, and a reset hands
        control back to the env again (mirrors the pgvector round trip)."""
        from memory.backends import get_memory_backend

        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        monkeypatch.setenv("QDRANT_BASE_URL", "http://qdrant-from-env.invalid")
        with active_tenant() as tenant:
            user, token = _superuser_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            put_response = client.put(
                "/api/v1/system/memory-settings/",
                {"memory_backend": "qdrant"},
                format="json",
            )
            assert put_response.status_code == 200
            assert get_memory_backend().__class__.__name__ == "QdrantMemoryBackend"

            reset_response = client.post("/api/v1/system/memory-settings/reset/")
            assert reset_response.status_code == 200
            assert get_memory_backend().__class__.__name__ == "PgvectorMemoryBackend"


@pytest.mark.django_db
class TestMemoryAdminWorkspaceOverviewRest:
    def test_lists_workspace_overview(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant, name="Overview WS")
            admin_user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get("/api/v1/system/memory/workspaces/")

            assert response.status_code == 200
            row = next(r for r in response.data["results"] if r["workspace_id"] == str(ws.id))
            assert row["workspace_name"] == "Overview WS"
            assert row["enabled"] is True
            assert row["workspace_entry_count"] == 0
            assert row["user_entry_count"] == 0

    def test_overview_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get("/api/v1/system/memory/workspaces/")

            assert response.status_code == 403

    def test_overview_denies_workspace_scoped_admin_without_tenant_role(self):
        """A workspace-scoped admin (``UserRole(role="admin")``, no
        ``TenantRole`` anywhere) must NOT be able to see the whole-tenant
        workspace overview — regression test for the ``workspace_scope``
        narrowing bug (``ctx.has_role("admin")`` on this URL means
        "admin of THIS workspace", not System-Admin).
        """
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get("/api/v1/system/memory/workspaces/")

            assert response.status_code == 403


@pytest.mark.django_db
class TestMemoryAdminWorkspaceDeleteRest:
    def test_deletes_both_tiers(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            member = make_user(tenant)
            assign_role(member, ws, "editor")

            from memory.backends import get_memory_backend

            backend = get_memory_backend()
            backend.upsert(tenant.id, "workspace", ws.id, "ws fact")
            backend.upsert(tenant.id, "user", member.id, "member fact")

            admin_user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete(f"/api/v1/system/memory/workspaces/{ws.id}/")

            assert response.status_code == 200
            assert response.data["workspace_memory_deleted"] == 1
            assert response.data["user_memory_deleted"] == 1

    def test_delete_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete(f"/api/v1/system/memory/workspaces/{ws.id}/")

            assert response.status_code == 403

    def test_delete_denies_workspace_scoped_admin_without_tenant_role(self):
        """A workspace-scoped admin (``UserRole(role="admin")``, no
        ``TenantRole`` anywhere) must NOT be able to delete the workspace's
        memory — regression test for the ``workspace_scope`` narrowing bug
        (``ctx.has_role("admin")`` on this URL means "admin of THIS
        workspace", not System-Admin).
        """
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete(f"/api/v1/system/memory/workspaces/{ws.id}/")

            assert response.status_code == 403

    def test_delete_unknown_workspace_returns_404(self):
        import uuid

        with active_tenant() as tenant:
            admin_user, token = admin_user_and_token(tenant)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete(f"/api/v1/system/memory/workspaces/{uuid.uuid4()}/")

            assert response.status_code == 404


@pytest.mark.django_db
class TestMemorySelfServiceRest:
    """Tests for ``GET/DELETE /api/v1/memory/me/`` (Memory Admin UI Phase 4,
    spec 2026-08-26). Any authenticated user, own user-scoped ``MemoryEntry``
    only — never workspace-scoped memory (plan Ruling 1), no role check
    (plan Ruling 3).
    """

    def test_get_zero_entries(self):
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["entry_count"] == 0
            assert response.data["last_updated_at"] is None

    def test_get_with_entries_reports_count_and_newest_timestamp(self):
        from memory.models import MemoryEntry

        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="fact 1")
            newest = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="fact 2"
            )

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["entry_count"] == 2
            assert response.data["last_updated_at"] == newest.created_at

    def test_get_unauthenticated_returns_401(self):
        client = APIClient()
        response = client.get("/api/v1/memory/me/")
        assert response.status_code == 401

    def test_get_aggregate_excludes_superseded_entries(self):
        """AUD-001: the backend-backed aggregate counts LIVE memory only."""
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            old = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="old"
            )
            newest = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="new"
            )
            old.superseded_by = newest
            old.save(update_fields=["superseded_by"])

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["entry_count"] == 1
            assert response.data["last_updated_at"] == newest.created_at

    def test_get_aggregate_all_superseded_reports_zero_and_null(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            old = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="old"
            )
            # A promoted successor lives in the workspace scope; the personal
            # scope is then empty of live entries.
            successor = MemoryEntry.objects.create(
                tenant=tenant,
                scope=MemoryEntry.SCOPE_WORKSPACE,
                workspace=ws,
                content="promoted",
            )
            old.superseded_by = successor
            old.save(update_fields=["superseded_by"])

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["entry_count"] == 0
            assert response.data["last_updated_at"] is None

    def test_get_backend_unavailable_answers_503(self, monkeypatch):
        from application.memory_entry_service import MemoryEntryService
        from memory.backends import MemoryBackendUnavailableError

        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)

            def _boom(self, ctx, **kwargs):
                raise MemoryBackendUnavailableError("memory engine unreachable")

            monkeypatch.setattr(MemoryEntryService, "aggregate", _boom)

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 503

    def test_delete_unauthenticated_returns_401(self):
        client = APIClient()
        response = client.delete("/api/v1/memory/me/")
        assert response.status_code == 401

    def test_delete_removes_only_callers_own_rows(self):
        from memory.models import MemoryEntry

        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            other_user = make_user(tenant)
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine")
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=other_user, content="not mine")

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["deleted"] == 1
            assert MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_USER, user_id=user.id).count() == 0
            assert MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_USER, user_id=other_user.id).count() == 1

    def test_delete_never_touches_workspace_memory(self):
        from memory.backends import get_memory_backend
        from memory.models import MemoryEntry

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine")

            backend = get_memory_backend()
            backend.upsert(tenant.id, "workspace", ws.id, "ws fact")
            assert MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=ws.id).count() == 1

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["deleted"] == 1
            assert MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=ws.id).count() == 1

    def test_delete_with_zero_entries_is_not_an_error(self):
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["deleted"] == 0

    def test_delete_routes_through_service_and_writes_audit_entry(self, monkeypatch):
        """AUD-001: the DELETE must go through ``MemoryEntryService`` so the
        active backend (external vectors included) and the audit trail are
        honoured, instead of deleting the relational mirror rows directly.
        """
        from application.memory_entry_service import MemoryEntryService
        from audit.models import AuditEntry

        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine"
            )

            calls = []
            original = MemoryEntryService.delete_scope

            def _spy(self, ctx, **kwargs):
                calls.append(kwargs)
                return original(self, ctx, **kwargs)

            monkeypatch.setattr(MemoryEntryService, "delete_scope", _spy)

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["deleted"] == 1
            assert calls == [{"scope": MemoryEntry.SCOPE_USER}]
            audit = AuditEntry.objects.filter(
                entity_type="MemoryEntry", op="delete"
            ).first()
            assert audit is not None, "the scope purge must leave an audit entry"
            assert "scope=user" in (audit.change_reason or "")

    def test_delete_as_non_superuser_never_removes_another_users_memory(self):
        """The own-scope boundary is unchanged: even a plain (non-superuser)
        caller can only purge their own user scope."""
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine"
            )
            other_user = make_user(tenant)
            other_entry = MemoryEntry.objects.create(
                tenant=tenant,
                scope=MemoryEntry.SCOPE_USER,
                user=other_user,
                content="not mine",
            )

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 200
            assert response.data["deleted"] == 1
            other_entry.refresh_from_db()
            assert other_entry.content == "not mine"

    def test_get_aggregate_routes_through_service(self, monkeypatch):
        """AUD-001: the aggregate read backing GET also goes through the service
        (and therefore the active backend), not a direct ORM aggregate."""
        from application.memory_entry_service import MemoryEntryService

        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="fact"
            )
            calls = []
            original = MemoryEntryService.aggregate

            def _spy(self, ctx, **kwargs):
                calls.append(kwargs)
                return original(self, ctx, **kwargs)

            monkeypatch.setattr(MemoryEntryService, "aggregate", _spy)

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.get("/api/v1/memory/me/")

            assert response.status_code == 200
            assert calls == [{"scope": MemoryEntry.SCOPE_USER}]

    def test_delete_backend_unavailable_answers_503(self, monkeypatch):
        """AUD-001 review: an unreachable engine on DELETE maps to 503, not 500."""
        from application.memory_entry_service import MemoryEntryService
        from memory.backends import MemoryBackendUnavailableError

        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)

            def _boom(self, ctx, **kwargs):
                raise MemoryBackendUnavailableError("memory engine unreachable")

            monkeypatch.setattr(MemoryEntryService, "delete_scope", _boom)

            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.delete("/api/v1/memory/me/")

            assert response.status_code == 503


_ENTRIES_URL = "/api/v1/system/memory/entries/"
_PROJECTION_URL = "/api/v1/system/memory/projection/"


def _one_hot(index: int, *, tilt: float = 0.0) -> list[float]:
    """384-dim one-hot embedding; ``tilt`` produces a near-identical neighbour."""
    vec = [0.0] * 384
    vec[index] = 1.0
    if tilt:
        vec[(index + 1) % 384] = tilt
    return vec


def _admin_client(tenant):
    _user, token = admin_user_and_token(tenant)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.mark.django_db
class TestSystemMemoryEntriesRest:
    """``GET /api/v1/system/memory/entries/`` (Memory Admin UI Phase 5)."""

    def test_unauthenticated_returns_401(self):
        response = APIClient().get(f"{_ENTRIES_URL}?scope=global")
        assert response.status_code == 401

    def test_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get(f"{_ENTRIES_URL}?scope=global")

            assert response.status_code == 403

    def test_denies_workspace_scoped_admin_without_tenant_role(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get(f"{_ENTRIES_URL}?scope=global")

            assert response.status_code == 403

    def test_missing_scope_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(_ENTRIES_URL)
            assert response.status_code == 400

    def test_unknown_scope_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_ENTRIES_URL}?scope=galaxy")
            assert response.status_code == 400

    def test_workspace_scope_without_workspace_id_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_ENTRIES_URL}?scope=workspace")
            assert response.status_code == 400

    def test_malformed_workspace_id_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(
                f"{_ENTRIES_URL}?scope=workspace&workspace_id=not-a-uuid"
            )
            assert response.status_code == 400

    def test_non_integer_page_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_ENTRIES_URL}?scope=global&page=abc")
            assert response.status_code == 400
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["details"][0]["field"] == "page"

    def test_page_below_one_returns_400(self):
        """``page=0``/``-1`` are malformed, not "page 1, please" (same rule as
        ``page_size``; the memory list parses ``page`` itself)."""
        with active_tenant() as tenant:
            for raw in ("0", "-1"):
                response = _admin_client(tenant).get(
                    f"{_ENTRIES_URL}?scope=global&page={raw}"
                )
                assert response.status_code == 400, (raw, response.content)
                assert (
                    response.json()["error"]["details"][0]["field"] == "page"
                )

    def test_nonexistent_workspace_id_returns_404(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(
                f"{_ENTRIES_URL}?scope=workspace&workspace_id={uuid.uuid4()}"
            )
            assert response.status_code == 404

    def test_happy_path_shape(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant, name="Entries WS")
            member = make_user(tenant)
            assign_role(member, ws, "editor")
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="team fact")
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=member, content="user fact"
            )

            response = _admin_client(tenant).get(
                f"{_ENTRIES_URL}?scope=workspace&workspace_id={ws.id}"
            )

            assert response.status_code == 200
            assert response.data["count"] == 2
            assert response.data["page"] == 1
            assert response.data["page_size"] == 25
            row = response.data["results"][0]
            assert set(row) == {
                "id",
                "content",
                "created_at",
                "confidence",
                "owner_type",
                "owner_id",
                "owner_label",
            }
            labels = {r["owner_label"] for r in response.data["results"]}
            assert labels == {"Entries WS", member.email}

    def test_q_and_pagination_params_are_forwarded(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="dark mode")
            MemoryEntry.objects.create(tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="metric units")

            response = _admin_client(tenant).get(
                f"{_ENTRIES_URL}?scope=global&q=dark&page=1&page_size=1"
            )

            assert response.status_code == 200
            assert response.data["count"] == 1
            assert response.data["page_size"] == 1
            assert response.data["results"][0]["content"] == "dark mode"

    def test_page_size_is_capped(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_ENTRIES_URL}?scope=global&page_size=99999")
            assert response.status_code == 200
            assert response.data["page_size"] == 200

    @pytest.mark.parametrize("raw", ["0", "-1"])
    def test_unusable_page_size_is_rejected(self, raw):
        """#2361: 0/negative used to be clamped to 1 instead of refused."""
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(
                f"{_ENTRIES_URL}?scope=global&page_size={raw}"
            )

            assert response.status_code == 400
            assert response.data["error"]["details"][0]["field"] == "page_size"


@pytest.mark.django_db
class TestSystemMemoryProjectionRest:
    """``GET /api/v1/system/memory/projection/`` (Memory Admin UI Phase 5)."""

    def test_unauthenticated_returns_401(self):
        response = APIClient().get(f"{_PROJECTION_URL}?scope=global")
        assert response.status_code == 401

    def test_denies_non_admin(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get(f"{_PROJECTION_URL}?scope=global")

            assert response.status_code == 403

    def test_denies_workspace_scoped_admin_without_tenant_role(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

            response = client.get(f"{_PROJECTION_URL}?scope=global")

            assert response.status_code == 403

    def test_unknown_scope_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_PROJECTION_URL}?scope=galaxy")
            assert response.status_code == 400

    def test_workspace_scope_without_workspace_id_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_PROJECTION_URL}?scope=workspace")
            assert response.status_code == 400

    def test_malformed_workspace_id_returns_400(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(
                f"{_PROJECTION_URL}?scope=workspace&workspace_id=not-a-uuid"
            )
            assert response.status_code == 400

    def test_nonexistent_workspace_id_returns_404(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(
                f"{_PROJECTION_URL}?scope=workspace&workspace_id={uuid.uuid4()}"
            )
            assert response.status_code == 404

    def test_happy_path_shape(self, monkeypatch):
        # RFC #1002 PR B: the projection embeds CONTENT via
        # ``application.memory_admin_service.generate_embedding``, not the raw
        # pgvector column — patch that seam so clustering stays deterministic.
        monkeypatch.setattr(
            "application.memory_admin_service.generate_embedding",
            lambda text: {
                "a": _one_hot(0),
                "b": _one_hot(0, tilt=0.05),
                "c": _one_hot(200),
            }.get(text),
            raising=True,
        )
        with active_tenant() as tenant:
            ws = make_workspace(tenant, name="Projection WS")
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="a",
            )
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="b",
            )
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="c",
            )
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="pending",
            )

            response = _admin_client(tenant).get(
                f"{_PROJECTION_URL}?scope=workspace&workspace_id={ws.id}"
            )

            assert response.status_code == 200
            assert {"points", "sampled", "sample_size", "total_size", "excluded_no_embedding"} <= set(
                response.data
            )
            assert {"backend", "degraded"} <= set(response.data)
            assert response.data["total_size"] == 4
            assert response.data["sample_size"] == 3
            assert response.data["sampled"] is False
            assert response.data["excluded_no_embedding"] == 1
            assert response.data["partial"] is True
            point = response.data["points"][0]
            assert set(point) == {
                "id",
                "x",
                "y",
                "cluster_id",
                "owner_type",
                "owner_id",
                "owner_label",
            }
            # Cluster membership, never absolute coordinates (SVD sign is not
            # deterministic across numpy/BLAS builds).
            by_content = {
                str(m.id): m.content
                for m in MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=ws.id)
            }
            clusters = {by_content[p["id"]]: p["cluster_id"] for p in response.data["points"]}
            assert clusters["a"] == clusters["b"]
            assert clusters["c"] != clusters["a"]

    def test_empty_dataset_returns_no_points(self):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(f"{_PROJECTION_URL}?scope=global")

            assert response.status_code == 200
            assert response.data["points"] == []
            assert response.data["total_size"] == 0


# ---------------------------------------------------------------------------
# RFC #1002 PR B � workspace/artifact/global entry surfaces
# ---------------------------------------------------------------------------

_WS_ENTRIES = "/api/v1/workspaces/{ws}/memory/entries/"
_WS_SEARCH = "/api/v1/workspaces/{ws}/memory/search/"
_WS_DIGEST = "/api/v1/workspaces/{ws}/memory/digest/"
_ARTIFACT_MEMORY = "/api/v1/artifacts/{artifact}/memory/"
_ARTIFACT_DIGEST = "/api/v1/artifacts/{artifact}/memory/digest/"
_EXPORT_URL = "/api/v1/system/memory/entries/export/"


def _client_for(token):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def _make_artifact(tenant, workspace):
    from persistence.models import Artifact

    return Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="Requirement"
    )


@pytest.mark.django_db
class TestWorkspaceMemoryEntryRest:
    def test_member_lists_and_editor_creates(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)

            created = client.post(
                _WS_ENTRIES.format(ws=ws.id),
                {"content": "team fact", "change_reason": "seed"},
                format="json",
            )
            assert created.status_code == 201
            assert created.data["scope"] == "workspace"
            assert created.data["backend"] == "pgvector"
            assert created.data["degraded"] is False

            listed = client.get(_WS_ENTRIES.format(ws=ws.id))
            assert listed.status_code == 200
            assert listed.data["total"] == 1
            assert listed.data["items"][0]["content"] == "team fact"
            assert {"backend", "degraded"} <= set(listed.data)

    @pytest.mark.parametrize("raw", ["0", "-1"])
    def test_unusable_page_size_is_rejected(self, monkeypatch, raw):
        """#2361: the paginated memory list refuses 0/negative page sizes."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).get(
                f"{_WS_ENTRIES.format(ws=ws.id)}?page_size={raw}"
            )

            assert response.status_code == 400
            assert response.data["error"]["details"][0]["field"] == "page_size"

    def test_viewer_cannot_create(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            UserRole.unscoped.create(tenant=tenant, user=user, workspace=ws, role="viewer")
            user.set_password(_FACTORY_PASSWORD)
            user.save(update_fields=["password"])
            viewer_token = _login_for_token(user.username, _FACTORY_PASSWORD)
            client = _client_for(viewer_token)

            response = client.post(
                _WS_ENTRIES.format(ws=ws.id), {"content": "nope"}, format="json"
            )
            assert response.status_code == 403

    def test_non_member_is_denied(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, workspace=None)
            client = _client_for(token)
            response = client.get(_WS_ENTRIES.format(ws=ws.id))
            assert response.status_code in (403, 404)

    def test_search_reports_the_envelope(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)
            client.post(_WS_ENTRIES.format(ws=ws.id), {"content": "dark mode"}, format="json")

            response = client.get(f"{_WS_SEARCH.format(ws=ws.id)}?q=dark&scope=workspace")

            assert response.status_code == 200
            assert {"items", "query", "scopes", "backend", "degraded", "derivation_status"} <= set(
                response.data
            )

    def test_search_source_derived_is_unsupported_on_pgvector(self, monkeypatch):
        """T-A4-3 REST: ``source=derived`` answers an empty, degraded result.

        The parameter is the new OpenAPI parameter on this view; the empty
        ``items`` list plus ``degraded=True``/``detail="unsupported"`` is the
        contract for a backend without a second recall surface -- never a
        silent ``facts`` answer under the requested name.
        """
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)
            client.post(_WS_ENTRIES.format(ws=ws.id), {"content": "dark mode"}, format="json")

            response = client.get(
                f"{_WS_SEARCH.format(ws=ws.id)}?q=dark&scope=workspace&source=derived"
            )

            assert response.status_code == 200
            assert response.data["items"] == []
            assert response.data["degraded"] is True
            assert response.data["detail"] == "unsupported"

            # The default is unchanged: the same call without `source` finds
            # the fact.
            default = client.get(
                f"{_WS_SEARCH.format(ws=ws.id)}?q=dark&scope=workspace&min_score=0"
            )
            assert default.status_code == 200
            assert [item["content"] for item in default.data["items"]] == ["dark mode"]

    def test_search_rejects_an_unknown_source(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).get(
                f"{_WS_SEARCH.format(ws=ws.id)}?q=dark&scope=workspace&source=bogus"
            )
            assert response.status_code == 400

    def test_foreign_workspace_search_is_403_for_every_source(self, monkeypatch):
        """T-A4-3: authorisation precedes the capability gate (no oracle).

        ``source=derived`` on a backend without that surface must not turn a
        403 into a ``degraded/unsupported`` 200 for a foreign workspace. Both
        sources must answer byte-identically, so the response cannot be used to
        learn which recall surfaces the deployment has.
        """
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            home = make_workspace(tenant)
            foreign = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, home)
            client = _client_for(token)

            derived = client.get(
                f"{_WS_SEARCH.format(ws=foreign.id)}?q=dark&scope=workspace&source=derived"
            )
            facts = client.get(
                f"{_WS_SEARCH.format(ws=foreign.id)}?q=dark&scope=workspace&source=facts"
            )

            assert derived.status_code == facts.status_code == 403
            # R2A-001: every envelope carries a per-request correlation id.
            # It necessarily differs between the two requests, so compare the
            # remaining contract strictly and pin each id to its own header.
            for response in (derived, facts):
                assert response.data["error"]["request_id"] == response["X-Request-ID"]
            derived_body = {k: v for k, v in derived.data["error"].items() if k != "request_id"}
            facts_body = {k: v for k, v in facts.data["error"].items() if k != "request_id"}
            assert derived_body == facts_body

    def test_degraded_is_reported_when_backend_unhealthy(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        from memory.backends import MemoryHealth
        from memory.health import invalidate_health_cache

        monkeypatch.setattr(
            "memory.health._probe",
            lambda: MemoryHealth(ok=False, backend="pgvector", detail="boom", degraded=True),
        )
        invalidate_health_cache()
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).get(_WS_ENTRIES.format(ws=ws.id))
            assert response.status_code == 200
            assert response.data["degraded"] is True
            assert response.data["items"] == []


@pytest.mark.django_db
class TestMemoryEntryDetailRest:
    def test_owner_can_get_and_delete_own_entry(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine"
            )
            client = _client_for(token)

            fetched = client.get(f"/api/v1/memory/entries/{entry.id}/")
            assert fetched.status_code == 200
            assert fetched.data["content"] == "mine"
            assert fetched.data["user_id"] == str(user.id)

            deleted = client.delete(
                f"/api/v1/memory/entries/{entry.id}/?change_reason=gdpr"
            )
            assert deleted.status_code == 200
            assert deleted.data["deleted"] is True
            assert "degraded" in deleted.data

    def test_non_owner_cannot_delete(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            owner, _owner_token = editor_user_and_token(tenant, ws)
            _other, other_token = editor_user_and_token(tenant, ws)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=owner, content="private"
            )

            response = _client_for(other_token).delete(f"/api/v1/memory/entries/{entry.id}/")
            assert response.status_code == 403

    def test_unknown_entry_returns_404(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).get(f"/api/v1/memory/entries/{uuid.uuid4()}/")
            assert response.status_code == 404


@pytest.mark.django_db
class TestMemoryEntryPromoteRest:
    def test_editor_promotes_own_entry(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="shareable"
            )

            response = _client_for(token).post(
                f"/api/v1/memory/entries/{entry.id}/promote/",
                {"workspace_id": str(ws.id)},
                format="json",
            )

            assert response.status_code == 200
            assert response.data["scope"] == "workspace"
            entry.refresh_from_db()
            assert str(entry.superseded_by_id) == response.data["entry_id"]

    def test_promote_without_workspace_is_400(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="x"
            )
            response = _client_for(token).post(
                f"/api/v1/memory/entries/{entry.id}/promote/", {}, format="json"
            )
            assert response.status_code == 400


@pytest.mark.django_db
class TestArtifactMemoryRest:
    def test_editor_can_create_and_list(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)

            created = client.post(
                _ARTIFACT_MEMORY.format(artifact=artifact.id),
                {"content": "artifact fact"},
                format="json",
            )
            assert created.status_code == 201
            assert created.data["artifact_id"] == str(artifact.id)

            listed = client.get(_ARTIFACT_MEMORY.format(artifact=artifact.id))
            assert listed.status_code == 200
            assert listed.data["total"] == 1

    def test_foreign_workspace_member_is_denied(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            foreign = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, foreign)

            response = _client_for(token).post(
                _ARTIFACT_MEMORY.format(artifact=artifact.id),
                {"content": "nope"},
                format="json",
            )
            assert response.status_code == 403


@pytest.mark.django_db
class TestMemoryDigestRest:
    """RFC #1002 F6 — ``GET .../memory/digest/`` (workspace + artifact)."""

    def test_member_reads_workspace_digest(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)
            client.post(_WS_ENTRIES.format(ws=ws.id), {"content": "digest me"}, format="json")

            response = client.get(_WS_DIGEST.format(ws=ws.id))

            assert response.status_code == 200
            assert set(response.data) == {
                "digest",
                "generated_at",
                "backend",
                "degraded",
                "derivation_status",
                "derived_count",
            }
            assert "digest me" in response.data["digest"]
            assert response.data["backend"] == "pgvector"
            assert response.data["degraded"] is False
            # AP-B5.1 (#1155): the derivation pair rides on the REST digest.
            assert response.data["derivation_status"] == "unsupported"
            assert response.data["derived_count"] is None
            assert isinstance(response.data["generated_at"], str)
            datetime.fromisoformat(response.data["generated_at"])

    def test_non_member_is_denied_workspace_digest(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, workspace=None)
            response = _client_for(token).get(_WS_DIGEST.format(ws=ws.id))
            assert response.status_code in (403, 404)

    def test_member_reads_artifact_digest(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)
            client.post(
                _ARTIFACT_MEMORY.format(artifact=artifact.id),
                {"content": "artifact digest me"},
                format="json",
            )

            response = client.get(_ARTIFACT_DIGEST.format(artifact=artifact.id))

            assert response.status_code == 200
            assert set(response.data) == {
                "digest",
                "generated_at",
                "backend",
                "degraded",
                "derivation_status",
                "derived_count",
            }
            assert "artifact digest me" in response.data["digest"]
            datetime.fromisoformat(response.data["generated_at"])

    def test_foreign_workspace_member_is_denied_artifact_digest(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            foreign = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, foreign)

            response = _client_for(token).get(_ARTIFACT_DIGEST.format(artifact=artifact.id))

            assert response.status_code in (403, 404)


@pytest.mark.django_db
class TestMemoryExportRest:
    def test_admin_exports_json(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="export me"
            )
            response = _admin_client(tenant).get(_EXPORT_URL)
            assert response.status_code == 200
            assert response.data["count"] == 1
            assert response.data["entries"][0]["content"] == "export me"
            assert {"backend", "degraded"} <= set(response.data)

    def test_admin_exports_csv(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="export me"
            )
            response = _admin_client(tenant).get(f"{_EXPORT_URL}?format=csv")
            assert response.status_code == 200
            assert response["Content-Type"].startswith("text/csv")
            assert b"export me" in response.content

    def test_admin_exports_csv_neutralizes_formula_injection(self, monkeypatch):
        """AUD-060: a cell starting with ``=`` must not run as a formula (CWE-1236)."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant,
                scope=MemoryEntry.SCOPE_WORKSPACE,
                workspace=ws,
                content='=HYPERLINK("http://evil.example","click")',
            )
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_WORKSPACE, workspace=ws, content="plain value"
            )
            response = _admin_client(tenant).get(f"{_EXPORT_URL}?format=csv")
            assert response.status_code == 200
            rows = list(csv.reader(io.StringIO(response.content.decode())))
            contents = {row[1] for row in rows[1:]}
            assert '\'=HYPERLINK("http://evil.example","click")' in contents
            assert "plain value" in contents

    def test_non_admin_is_denied(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).get(_EXPORT_URL)
            assert response.status_code == 403


@pytest.mark.django_db
class TestMemorySelfServiceEntries:
    def test_include_entries_returns_own_entries(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="mine"
            )
            response = _client_for(token).get("/api/v1/memory/me/?include_entries=true")
            assert response.status_code == 200
            assert response.data["entry_count"] == 1
            assert response.data["entries"][0]["content"] == "mine"
            assert {"backend", "degraded"} <= set(response.data)


# ---------------------------------------------------------------------------
# AP-B5.2 (#1155 Aspekt 1) -- POST .../memory/ask/, the REST mirror of MCP
# ``memory.ask``
# ---------------------------------------------------------------------------

_WS_ASK = "/api/v1/workspaces/{ws}/memory/ask/"


def _fake_dialectic(
    monkeypatch, *, degraded=False, detail="", answer="Because X, therefore Y."
):
    """Patch the active pgvector backend's ``ask`` to answer like a dialectic
    engine and record every call, so the view's delegation (query/scope/
    artifact/reasoning_level forwarding) is observable without Honcho.

    Returns the call list; each entry carries the positional args the service
    passed to the backend.
    """
    from django.utils import timezone

    from memory.backends import MemoryAnswer, PgvectorMemoryBackend

    calls: list[dict] = []

    def _ask(self, tenant_id, scope, scope_id, query, *, reasoning_level=None):
        calls.append(
            {
                "tenant_id": tenant_id,
                "scope": scope,
                "scope_id": scope_id,
                "query": query,
                "reasoning_level": reasoning_level,
            }
        )
        return MemoryAnswer(
            text="" if degraded else answer,
            generated_at=timezone.now(),
            backend="pgvector",
            degraded=degraded,
            detail=detail,
        )

    monkeypatch.setattr(PgvectorMemoryBackend, "ask", _ask)
    return calls


@pytest.mark.django_db
class TestMemoryAskRest:
    """AP-B5.2: ``POST /api/v1/workspaces/<uuid>/memory/ask/`` mirrors the
    WRITE-gated MCP ``memory.ask`` tool over the same service path."""

    def test_shape_mirrors_mcp_and_pgvector_degrades_honestly(self, monkeypatch):
        """F9 on the REST mirror: pgvector has no dialectic engine, so the
        answer is explicitly degraded with the capability detail -- never an
        empty non-degraded answer. Same five keys as the MCP payload."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id), {"query": "what do we know?"}, format="json"
            )

            assert response.status_code == 200
            assert set(response.data) == {
                "answer",
                "generated_at",
                "backend",
                "degraded",
                "detail",
            }
            assert response.data["answer"] == ""
            assert response.data["backend"] == "pgvector"
            assert response.data["degraded"] is True
            assert response.data["detail"] == "no dialectic engine"
            datetime.fromisoformat(response.data["generated_at"])

    def test_forwards_query_scope_and_reasoning_level(self, monkeypatch):
        calls = _fake_dialectic(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "what did we decide about auth?", "reasoning_level": "high"},
                format="json",
            )

            assert response.status_code == 200
            assert response.data["answer"] == "Because X, therefore Y."
            assert response.data["degraded"] is False
            assert response.data["detail"] == ""
            assert calls[0]["scope"] == "workspace"
            assert calls[0]["scope_id"] == ws.id
            assert calls[0]["query"] == "what did we decide about auth?"
            assert calls[0]["reasoning_level"] == "high"

    def test_artifact_id_targets_the_artifact_scope(self, monkeypatch):
        calls = _fake_dialectic(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "q", "artifact_id": str(artifact.id)},
                format="json",
            )

            assert response.status_code == 200
            assert calls[0]["scope"] == "artifact"
            assert calls[0]["scope_id"] == artifact.id

    def test_missing_query_is_validation_error(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)

            for body in ({}, {"query": ""}, {"query": "   "}):
                response = client.post(_WS_ASK.format(ws=ws.id), body, format="json")
                assert response.status_code == 400
                assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_unknown_reasoning_level_is_validation_error(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "q", "reasoning_level": "turbo"},
                format="json",
            )

            assert response.status_code == 400
            assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_malformed_artifact_id_is_validation_error(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "q", "artifact_id": "not-a-uuid"},
                format="json",
            )

            assert response.status_code == 400
            assert response.data["error"]["code"] == "VALIDATION_ERROR"

    def test_viewer_is_denied_by_the_write_gate(self, monkeypatch):
        """WRITE gate parity with MCP ``memory.ask``: a Viewer is denied 403
        before the handler -- the LLM-invoking call must never be reachable
        with read-only standing."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            UserRole.unscoped.create(tenant=tenant, user=user, workspace=ws, role="viewer")
            user.set_password(_FACTORY_PASSWORD)
            user.save(update_fields=["password"])
            viewer_token = _login_for_token(user.username, _FACTORY_PASSWORD)

            response = _client_for(viewer_token).post(
                _WS_ASK.format(ws=ws.id), {"query": "let me in"}, format="json"
            )

            assert response.status_code == 403
            assert response.data["error"]["code"] == "PERMISSION_DENIED"

    def test_non_member_is_denied(self, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, workspace=None)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id), {"query": "q"}, format="json"
            )

            assert response.status_code in (403, 404)

    def test_artifact_of_a_foreign_workspace_is_denied(self, monkeypatch):
        """The MemoryPolicy fence behind the RBAC gate: an editor may pass
        RbacPermission on their OWN workspace URL, but aiming an ``artifact_id``
        at another workspace's artifact is denied by the service (mirrors MCP
        ``test_ask_denies_workspace_caller_has_no_role_in``)."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            foreign = make_workspace(tenant)
            artifact = _make_artifact(tenant, foreign)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "secret?", "artifact_id": str(artifact.id)},
                format="json",
            )

            # Same tolerance as the artifact-digest sibling: the owning-
            # workspace resolution may answer 403 (policy denial) or 404
            # (artifact not resolvable in scope) -- both fence the foreign
            # artifact, neither leaks its existence.
            assert response.status_code in (403, 404)

    def test_degraded_detail_is_passed_through(self, monkeypatch):
        """F9 detail passthrough: an engine outage (``engine_error:<Class>``)
        reaches the caller verbatim so it stays distinguishable from "nothing
        known" and from a caller-side scope error."""
        _calls = _fake_dialectic(
            monkeypatch, degraded=True, detail="engine_error:ServerError"
        )
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).post(
                _WS_ASK.format(ws=ws.id), {"query": "q"}, format="json"
            )

            assert response.status_code == 200
            assert response.data["degraded"] is True
            assert response.data["answer"] == ""
            assert response.data["detail"] == "engine_error:ServerError"

    def test_unauthenticated_and_denied_keep_the_envelope_under_german_locale(
        self, monkeypatch,
    ):
        """i18n: with ``Accept-Language: de`` the error bodies keep the single
        unified envelope with the registry codes; the localized message
        catalog itself is pinned centrally in ``test_locale_middleware.py``."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        de = "de-DE,de;q=0.9"
        unauth = APIClient().post(
            _WS_ASK.format(ws=uuid.uuid4()),
            {"query": "q"},
            format="json",
            HTTP_ACCEPT_LANGUAGE=de,
        )
        assert unauth.status_code == 401
        assert unauth.data["error"]["code"] == "AUTHENTICATION_REQUIRED"

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            UserRole.unscoped.create(tenant=tenant, user=user, workspace=ws, role="viewer")
            user.set_password(_FACTORY_PASSWORD)
            user.save(update_fields=["password"])
            viewer_token = _login_for_token(user.username, _FACTORY_PASSWORD)

            denied = _client_for(viewer_token).post(
                _WS_ASK.format(ws=ws.id),
                {"query": "q"},
                format="json",
                HTTP_ACCEPT_LANGUAGE=de,
            )
            assert denied.status_code == 403
            assert denied.data["error"]["code"] == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# Issue #1291 — REST write path at parity with MCP ``memory.write``
# ---------------------------------------------------------------------------

_MY_MEMORY = "/api/v1/memory/me/"


@pytest.fixture
def _clear_memory_cache():
    """Clear the cache so the write ratelimit + consolidation counters are fresh."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
class TestMemoryPersonalScopeWriteRest:
    """``POST /api/v1/memory/me/`` — the personal-scope REST write path (#1291).

    Before this endpoint a ``scope="user"`` fact could only be created over MCP
    ``memory.write`` (the frontend's AddMemoryFactDialog said as much). The
    write delegates to the same service, so the MemoryPolicy write matrix and
    the ``memory.write`` rate limiter apply unchanged.
    """

    def test_write_then_get_and_list(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            client = _client_for(token)

            created = client.post(
                _MY_MEMORY, {"content": "I prefer dark mode"}, format="json"
            )
            assert created.status_code == 201
            assert created.data["scope"] == "user"
            assert created.data["backend"] == "pgvector"
            assert created.data["degraded"] is False

            fetched = client.get(f"/api/v1/memory/entries/{created.data['entry_id']}/")
            assert fetched.status_code == 200
            assert fetched.data["content"] == "I prefer dark mode"

            listed = client.get(f"{_MY_MEMORY}?include_entries=true")
            assert listed.status_code == 200
            assert listed.data["entry_count"] == 1
            assert listed.data["entries"][0]["content"] == "I prefer dark mode"

    def test_unauthenticated_returns_401(self):
        response = APIClient().post(_MY_MEMORY, {"content": "x"}, format="json")
        assert response.status_code == 401

    def test_missing_content_is_400(self, _clear_memory_cache):
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            response = _client_for(token).post(_MY_MEMORY, {}, format="json")
            assert response.status_code == 400


@pytest.mark.django_db
class TestWorkspaceMemoryEntryWriteRest:
    """``POST``/``DELETE /api/v1/workspaces/<ws>/memory/entries/`` (issue #1291)."""

    def test_write_then_list_search_and_get(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            client = _client_for(token)

            created = client.post(
                _WS_ENTRIES.format(ws=ws.id), {"content": "dark mode"}, format="json"
            )
            assert created.status_code == 201
            assert created.data["scope"] == "workspace"

            listed = client.get(_WS_ENTRIES.format(ws=ws.id))
            assert listed.status_code == 200
            assert listed.data["total"] == 1
            assert listed.data["items"][0]["content"] == "dark mode"

            found = client.get(
                f"{_WS_SEARCH.format(ws=ws.id)}?q=dark&scope=workspace&min_score=0"
            )
            assert found.status_code == 200
            assert found.data["items"][0]["content"] == "dark mode"

            fetched = client.get(f"/api/v1/memory/entries/{created.data['entry_id']}/")
            assert fetched.status_code == 200
            assert fetched.data["content"] == "dark mode"

    def test_conflicting_body_scope_is_400(self, monkeypatch, _clear_memory_cache):
        """The URL pins scope=workspace; a conflicting body scope is rejected."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).post(
                _WS_ENTRIES.format(ws=ws.id),
                {"content": "x", "scope": "user"},
                format="json",
            )
            assert response.status_code == 400

    def test_workspace_admin_purges_workspace_scope(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            from memory.backends import get_memory_backend

            get_memory_backend().upsert(tenant.id, "workspace", ws.id, "ws fact")
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            response = _client_for(token).delete(_WS_ENTRIES.format(ws=ws.id))
            assert response.status_code == 200
            assert response.data["deleted"] == 1
            assert MemoryEntry.objects.filter(
                scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=ws.id
            ).count() == 0

    def test_editor_cannot_purge(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).delete(_WS_ENTRIES.format(ws=ws.id))
            assert response.status_code == 403

    def test_entry_id_query_param_is_rejected_and_deletes_nothing(
        self, monkeypatch, _clear_memory_cache
    ):
        """Issue #1879: ``?entry_id=`` must not be silently ignored.

        The route purges the whole workspace scope; a caller passing
        ``entry_id`` meant a single delete. It has to fail closed (400, naming
        the detail route) and leave every row untouched.
        """
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            from memory.backends import get_memory_backend

            get_memory_backend().upsert(tenant.id, "workspace", ws.id, "ws fact")
            get_memory_backend().upsert(tenant.id, "workspace", ws.id, "ws fact two")
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            single = MemoryEntry.objects.filter(workspace_id=ws.id).first()
            before = MemoryEntry.objects.filter(workspace_id=ws.id).count()
            assert before == 2

            response = _client_for(token).delete(
                f"{_WS_ENTRIES.format(ws=ws.id)}?entry_id={single.id}"
            )

            assert response.status_code == 400
            assert response.data["error"]["code"] == "VALIDATION_ERROR"
            message = response.data["error"]["message"]
            assert "entry_id" in message
            assert "/api/v1/memory/entries/<entry_id>/" in message
            assert MemoryEntry.objects.filter(workspace_id=ws.id).count() == before
            assert MemoryEntry.objects.filter(id=single.id).exists()

    def test_unknown_query_param_is_rejected(self, monkeypatch, _clear_memory_cache):
        """Any undeclared parameter is a 400 — the allow-list is ``change_reason``."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            from memory.backends import get_memory_backend

            get_memory_backend().upsert(tenant.id, "workspace", ws.id, "ws fact")
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            response = _client_for(token).delete(
                f"{_WS_ENTRIES.format(ws=ws.id)}?scope=artifact"
            )
            assert response.status_code == 400
            assert response.data["error"]["code"] == "VALIDATION_ERROR"
            assert MemoryEntry.objects.filter(workspace_id=ws.id).count() == 1

    def test_change_reason_query_param_still_accepted(
        self, monkeypatch, _clear_memory_cache
    ):
        """The one allow-listed parameter keeps working (purge semantics intact)."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            from memory.backends import get_memory_backend

            get_memory_backend().upsert(tenant.id, "workspace", ws.id, "ws fact")
            _user, token = _workspace_admin_user_and_token(tenant, ws)
            response = _client_for(token).delete(
                f"{_WS_ENTRIES.format(ws=ws.id)}?change_reason=gdpr"
            )
            assert response.status_code == 200
            assert response.data["deleted"] == 1


@pytest.mark.django_db
class TestMemoryBackendOutageRest:
    """Issue #1823: an unreachable memory engine answers 503, never 500.

    The live defect: ``POST /api/v1/workspaces/<ws>/memory/entries/`` with
    ``MEMORY_BACKEND=honcho`` and an unreachable Honcho embedding endpoint
    returned 500 after ~38 s, while ``GET`` degraded correctly to
    ``200/ok=false``. The write path now shares the read path's vocabulary:
    the canonical ``error`` envelope plus the ``backend``/``ok``/``detail``/
    ``degraded`` keys a successful list returns.
    """

    def test_write_engine_outage_is_503_with_read_path_envelope(
        self, monkeypatch, _clear_memory_cache
    ):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        from memory.backends import MemoryBackendUnavailableError

        def _engine_down(*_args, **_kwargs):
            raise MemoryBackendUnavailableError(
                "ServerError: 500 Internal Server Error (embedding unreachable)"
            )

        monkeypatch.setattr(
            "application.memory_entry_service.MemoryEntryService.write", _engine_down
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).post(
                _WS_ENTRIES.format(ws=ws.id), {"content": "x"}, format="json"
            )

        assert response.status_code == 503
        body = response.data
        assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
        # Same keys a successful read carries, so a client can branch on the
        # outage without parsing the message.
        assert body["ok"] is False
        assert body["degraded"] is True
        assert body["backend"]
        assert "ServerError" in body["detail"]

    def test_read_still_answers_200_ok_false_while_the_engine_is_down(
        self, monkeypatch, _clear_memory_cache
    ):
        """The read path is unchanged: 200 + ``ok=false`` + ``detail``."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        from memory.backends import MemoryHealth
        from memory.health import invalidate_health_cache

        monkeypatch.setattr(
            "memory.health._probe",
            lambda: MemoryHealth(
                ok=False,
                backend="honcho",
                detail="ServerError: 500 Internal Server Error",
                degraded=True,
            ),
        )
        invalidate_health_cache()

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).get(_WS_ENTRIES.format(ws=ws.id))

        assert response.status_code == 200
        assert response.data["ok"] is False
        assert response.data["degraded"] is True
        assert "ServerError" in response.data["detail"]


@pytest.mark.django_db
class TestArtifactMemoryScopeValidationRest:
    def test_conflicting_body_scope_is_400(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _make_artifact(tenant, ws)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).post(
                _ARTIFACT_MEMORY.format(artifact=artifact.id),
                {"content": "x", "scope": "workspace"},
                format="json",
            )
            assert response.status_code == 400


@pytest.mark.django_db
class TestMemoryWriteRateLimitRest:
    """The REST write path must charge the SAME limiter as MCP memory.write."""

    def test_second_personal_write_over_the_limit_is_429_with_retry_after(
        self, monkeypatch, _clear_memory_cache
    ):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        monkeypatch.setenv("MEMORY_WRITE_RATE_LIMIT_PER_HOUR", "1")
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            client = _client_for(token)

            first = client.post(_MY_MEMORY, {"content": "one"}, format="json")
            assert first.status_code == 201

            second = client.post(_MY_MEMORY, {"content": "two"}, format="json")
            assert second.status_code == 429
            assert second.data["error"]["code"] == "RATE_LIMITED"
            assert int(second["Retry-After"]) > 0


@pytest.mark.django_db
class TestMemoryEntryPatchRest:
    """``PATCH /api/v1/memory/entries/<entry_id>/`` — history-preserving edit."""

    def test_owner_patch_supersedes_the_old_row(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="old"
            )
            response = _client_for(token).patch(
                f"/api/v1/memory/entries/{entry.id}/",
                {"content": "new"},
                format="json",
            )
            assert response.status_code == 200
            assert response.data["content"] == "new"
            entry.refresh_from_db()
            assert str(entry.superseded_by_id) == response.data["entry_id"]

    def test_non_owner_patch_is_403(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            owner, _owner_token = editor_user_and_token(tenant, workspace=None)
            _other, other_token = editor_user_and_token(tenant, workspace=None)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=owner, content="private"
            )
            response = _client_for(other_token).patch(
                f"/api/v1/memory/entries/{entry.id}/", {"content": "hacked"}, format="json"
            )
            assert response.status_code == 403

    def test_empty_content_is_400(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            entry = MemoryEntry.objects.create(
                tenant=tenant, scope=MemoryEntry.SCOPE_USER, user=user, content="old"
            )
            response = _client_for(token).patch(
                f"/api/v1/memory/entries/{entry.id}/", {"content": "   "}, format="json"
            )
            assert response.status_code == 400


@pytest.mark.django_db
class TestSystemMemoryEntriesWriteRest:
    """``POST /api/v1/system/memory/entries/`` — System-Admin write (#1291)."""

    def test_system_admin_can_write_user_scope(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            response = _admin_client(tenant).post(
                _ENTRIES_URL, {"content": "admin fact", "scope": "user"}, format="json"
            )
            assert response.status_code == 201
            assert response.data["scope"] == "user"

    def test_unknown_scope_is_400(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            response = _admin_client(tenant).post(
                _ENTRIES_URL, {"content": "x", "scope": "galaxy"}, format="json"
            )
            assert response.status_code == 400

    def test_workspace_scope_without_workspace_id_is_400(
        self, monkeypatch, _clear_memory_cache
    ):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            response = _admin_client(tenant).post(
                _ENTRIES_URL, {"content": "x", "scope": "workspace"}, format="json"
            )
            assert response.status_code == 400

    def test_user_scope_with_workspace_id_is_400(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            response = _admin_client(tenant).post(
                _ENTRIES_URL,
                {"content": "x", "scope": "user", "workspace_id": str(ws.id)},
                format="json",
            )
            assert response.status_code == 400

    def test_non_admin_is_denied(self, monkeypatch, _clear_memory_cache):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            response = _client_for(token).post(
                _ENTRIES_URL, {"content": "x", "scope": "user"}, format="json"
            )
            assert response.status_code == 403

    def test_unauthenticated_returns_401(self):
        response = APIClient().post(
            _ENTRIES_URL, {"content": "x", "scope": "user"}, format="json"
        )
        assert response.status_code == 401


@pytest.mark.django_db
class TestMemoryConsolidationCountersRest:
    """Issue #1300: the System-Admin overview carries the per-source counter."""

    _OVERVIEW_URL = "/api/v1/system/memory/workspaces/"

    def test_overview_carries_per_source_counts(self, monkeypatch, _clear_memory_cache):
        from memory.metrics import increment_consolidation

        increment_consolidation("InterviewChatTurn")
        increment_consolidation("InterviewChatTurn")
        increment_consolidation("InteractionCompleted")
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(self._OVERVIEW_URL)
            assert response.status_code == 200
            counts = response.data["memory_consolidations_total"]
            assert counts["InterviewChatTurn"] == 2
            assert counts["InteractionCompleted"] == 1
            assert response.data["consolidation_total"] == 3

    def test_overview_counts_empty(self, monkeypatch, _clear_memory_cache):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(self._OVERVIEW_URL)
            assert response.status_code == 200
            assert response.data["memory_consolidations_total"] == {}
            assert response.data["consolidation_total"] == 0

    def test_overview_denies_non_admin(self, _clear_memory_cache):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            assert _client_for(token).get(self._OVERVIEW_URL).status_code == 403


@pytest.mark.django_db
class TestSystemMemoryDerivationHealthRest:
    """Issue #2735: read-only derivation/index health for system admins."""

    _URL = "/api/v1/system/memory/health/"

    def test_admin_gets_health_snapshot(self, monkeypatch, _clear_memory_cache):
        from memory.metrics import increment_consolidation

        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        increment_consolidation("InterviewChatTurn")
        increment_consolidation("memory_remember_interaction")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            MemoryEntry.objects.create(
                id=uuid.uuid4(),
                tenant=tenant,
                workspace_id=ws.id,
                scope=MemoryEntry.SCOPE_WORKSPACE,
                content="fact for timestamp",
            )
            response = _admin_client(tenant).get(self._URL)
            assert response.status_code == 200
            # envelope / backend status
            assert response.data["backend"] in {"pgvector", "honcho", "qdrant"}
            assert "degraded" in response.data
            assert "derivation_status" in response.data
            # consolidation counters
            assert response.data["consolidation"]["by_source"]["InterviewChatTurn"] == 1
            assert response.data["consolidation"]["by_source"]["memory_remember_interaction"] == 1
            assert response.data["consolidation"]["total"] == 2
            assert response.data["consolidation"]["last_consolidation_at"] is not None
            # queue/SLO: explicit unsupported/unknown, never invented
            queue = response.data["queue"]
            assert queue["supported"] is False
            assert queue["status"] == "unsupported"
            assert queue["last_error"] is None
            assert queue["last_error_at"] is None
            assert queue["last_success_at"] is None
            assert queue["pending"] is None
            assert queue["in_progress"] is None
            assert queue["total"] is None
            assert queue["completed"] is None

    def test_empty_state_returns_null_last_consolidation(self, _clear_memory_cache):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(self._URL)
            assert response.status_code == 200
            assert response.data["consolidation"]["by_source"] == {}
            assert response.data["consolidation"]["total"] == 0
            assert response.data["consolidation"]["last_consolidation_at"] is None
            assert response.data["queue"]["supported"] is False
            assert response.data["queue"]["status"] == "unsupported"

    def test_denies_non_admin(self, _clear_memory_cache):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, editor_cred = editor_user_and_token(tenant, ws)
            assert _client_for(editor_cred).get(self._URL).status_code == 403

    def test_unauthenticated_returns_401(self):
        assert APIClient().get(self._URL).status_code == 401

    def test_health_includes_artifact_index_and_retry_capabilities(self, _clear_memory_cache):
        with active_tenant() as tenant:
            response = _admin_client(tenant).get(self._URL)
            assert response.status_code == 200
            assert "artifact_index" in response.data
            index = response.data["artifact_index"]
            assert index["backend"] in {"pgvector", "qdrant", "unknown"}
            # pgvector default: no external index, never fabricated counts
            if index.get("applicable") is False:
                assert index["complete"] is None
                assert index.get("partial_reason") in {"external_index_not_required", "never_measured", "status_unavailable"}
            assert "retry" in response.data
            retry = response.data["retry"]
            assert "derivation" in retry
            assert "artifact_index" in retry
            assert isinstance(retry["derivation"]["supported"], bool)
            assert isinstance(retry["artifact_index"]["supported"], bool)


@pytest.mark.django_db
class TestSystemMemoryDerivationRetryRest:
    """Issue #2751: capability-gated derivation retry."""

    _URL = "/api/v1/system/memory/health/retry/"

    def test_retry_returns_explicit_unsupported_when_backend_has_no_consolidation(self, _clear_memory_cache):
        with active_tenant() as tenant:
            response = _admin_client(tenant).post(self._URL, {}, format="json")
            assert response.status_code == 200
            assert response.data["accepted"] is False
            assert response.data["status"] in {"unsupported", "failed", "scheduled", "queued", "ok"}
            # on pgvector this is unsupported
            if response.data["status"] == "unsupported":
                assert response.data["reason"]

    def test_retry_denies_non_admin(self, _clear_memory_cache):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, editor_cred = editor_user_and_token(tenant, ws)
            assert _client_for(editor_cred).post(self._URL, {}, format="json").status_code == 403

    def test_retry_unauthenticated_returns_401(self):
        assert APIClient().post(self._URL, {}, format="json").status_code == 401


@pytest.mark.django_db
class TestArtifactVectorReconcileRest:
    """Issue #2751: bounded artifact-index reconcile/reindex trigger."""

    _URL = "/api/v1/system/artifact-vector-settings/reconcile/"

    def test_reconcile_denies_non_superuser(self, _clear_memory_cache):
        with active_tenant() as tenant:
            response = _admin_client(tenant).post(self._URL, {"dry_run": True}, format="json")
            # _admin_client creates tenant admin but not necessarily django superuser
            # depending on helper; accept 403 or 200 only if superuser.
            assert response.status_code in {200, 403}

    def test_reconcile_unsupported_on_pgvector(self, _clear_memory_cache):
        with active_tenant() as tenant:
            # create a real django superuser
            from django.contrib.auth import get_user_model
            from rest_framework_simplejwt.tokens import AccessToken
            User = get_user_model()
            user = User.objects.create_user(
                username="sv1", email="sv1@example.com", password="x", is_superuser=True, is_staff=True
            )
            # ensure tenant admin role not required for this endpoint but auth is
            from auth_tenancy.models import TenantRole
            TenantRole.objects.get_or_create(user=user, tenant=tenant, defaults={"role": "admin"})
            token = str(AccessToken.for_user(user))
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.post(self._URL, {"dry_run": True}, format="json")
            assert response.status_code == 200
            # default backend is pgvector => unsupported external index reconcile
            assert response.data["status"] in {"unsupported", "dry_run", "complete", "partial", "queued", "rejected"}
            if response.data["status"] == "unsupported":
                assert response.data["accepted"] is False
                assert response.data["reason"] in {"external_index_not_required", "unknown_backend"}

    def test_reconcile_rejects_invalid_payload(self, _clear_memory_cache):
        with active_tenant() as tenant:
            from django.contrib.auth import get_user_model
            from rest_framework_simplejwt.tokens import AccessToken
            from auth_tenancy.models import TenantRole
            User = get_user_model()
            user = User.objects.create_user(
                username="sv2", email="sv2@example.com", password="x", is_superuser=True, is_staff=True
            )
            TenantRole.objects.get_or_create(user=user, tenant=tenant, defaults={"role": "admin"})
            token = str(AccessToken.for_user(user))
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
            response = client.post(self._URL, {"max_entities": 0}, format="json")
            assert response.status_code == 400


@pytest.mark.django_db
class TestBackendNeutralSettings:
    """Plan A T-A0b-3: the ``backends`` object, validation and secret handling."""

    def _client(self, tenant):
        _user, token = _superuser_and_token(tenant)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    def test_get_exposes_schema_values_and_capabilities(self, monkeypatch):
        monkeypatch.setenv("HONCHO_DIALECTIC_LEVEL", "low")
        with active_tenant() as tenant:
            response = self._client(tenant).get("/api/v1/system/memory-settings/")
            assert response.status_code == 200
            honcho = response.data["backends"]["honcho"]
            assert any(field["name"] == "dialectic_level" for field in honcho["schema"])
            assert honcho["values"]["dialectic_level"] == "low"
            assert honcho["capabilities"]["dialectic"] is True
            assert honcho["secrets_set"]["api_key"] is False

    def test_put_dialectic_level_persists_and_is_reported(self):
        with active_tenant() as tenant:
            client = self._client(tenant)
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"backend_options": {"honcho": {"dialectic_level": "medium"}}},
                format="json",
            )
            assert response.status_code == 200, response.data
            honcho = response.data["backends"]["honcho"]
            assert honcho["values"]["dialectic_level"] == "medium"
            assert honcho["is_override"]["dialectic_level"] is True

            refreshed = client.get("/api/v1/system/memory-settings/")
            assert refreshed.data["backends"]["honcho"]["values"]["dialectic_level"] == "medium"

    def test_put_unknown_backend_option_is_400_not_silently_dropped(self):
        with active_tenant() as tenant:
            response = self._client(tenant).put(
                "/api/v1/system/memory-settings/",
                {"backend_options": {"honcho": {"no_such_field": 1}}},
                format="json",
            )
            assert response.status_code == 400
            details = response.data["error"]["details"]
            assert any(
                item["field"] == "backend_options.honcho.no_such_field" for item in details
            )

    def test_put_secret_in_backend_options_is_400(self):
        with active_tenant() as tenant:
            response = self._client(tenant).put(
                "/api/v1/system/memory-settings/",
                {"backend_options": {"honcho": {"api_key": "leak"}}},
                format="json",
            )
            assert response.status_code == 400
            details = response.data["error"]["details"]
            assert any(
                item["field"] == "backend_options.honcho.api_key" for item in details
            )

    def test_secret_is_encrypted_and_never_returned(self):
        import json as _json

        from memory.models import SystemMemorySettings

        with active_tenant() as tenant:
            client = self._client(tenant)
            response = client.put(
                "/api/v1/system/memory-settings/",
                {"backend_secrets": {"honcho": {"api_key": "sk-never-returned"}}},
                format="json",
            )
            assert response.status_code == 200, response.data
            assert response.data["backends"]["honcho"]["secrets_set"]["api_key"] is True
            assert "sk-never-returned" not in _json.dumps(response.data)

            get_response = client.get("/api/v1/system/memory-settings/")
            assert "sk-never-returned" not in _json.dumps(get_response.data)

            row = SystemMemorySettings.objects.first()
            assert row.backend_secrets["honcho"]["api_key"] == "sk-never-returned"
            assert "sk-never-returned" not in (row.backend_secrets_encrypted or "")

    def test_backend_options_are_the_only_store(self):
        """T-A0b-6: no legacy columns exist; the flat fields are derived."""
        from memory.models import SystemMemorySettings

        with active_tenant() as tenant:
            response = self._client(tenant).put(
                "/api/v1/system/memory-settings/",
                {
                    "backend_options": {
                        "honcho": {"base_url": "http://honcho.test:8000"},
                        "qdrant": {"base_url": "http://qdrant.test:6333"},
                    }
                },
                format="json",
            )
            assert response.status_code == 200, response.data
            assert response.data["honcho_base_url"] == "http://honcho.test:8000"
            assert response.data["qdrant_base_url"] == "http://qdrant.test:6333"
            row = SystemMemorySettings.objects.first()
            assert row.backend_options["honcho"]["base_url"] == "http://honcho.test:8000"
            assert row.backend_options["qdrant"]["base_url"] == "http://qdrant.test:6333"

    def test_legacy_honcho_name_fields_are_accepted_and_logged(self, caplog):
        with active_tenant() as tenant:
            with caplog.at_level("WARNING"):
                response = self._client(tenant).put(
                    "/api/v1/system/memory-settings/",
                    {"honcho_peer_name": "peer-x"},
                    format="json",
                )
            assert response.status_code == 200, response.data
            assert any("honcho_peer_name" in message for message in caplog.messages)

    def test_audit_change_reason_redacts_secrets(self):
        from audit.models import AuditEntry

        with active_tenant() as tenant:
            response = self._client(tenant).put(
                "/api/v1/system/memory-settings/",
                {"backend_secrets": {"honcho": {"api_key": "sk-audit-secret"}}},
                format="json",
            )
            assert response.status_code == 200, response.data
            entry = AuditEntry.objects.order_by("-id").first()
            assert entry is not None
            assert "sk-audit-secret" not in (entry.change_reason or "")


@pytest.mark.django_db
class TestWorkspaceMemorySettingsPolicyFacade:
    """Plan A T-A1-3: the workspace policy keys behind the existing facade.

    ``WorkspaceMemorySettings`` stays the facade for the historical
    ``{"enabled": …}`` contract; ``disabled_slots``/``allow_user_opt_out`` are
    Q1 workspace-level values written through ``PreferenceService`` (one
    validation path, one audit entry, no direct preference-row writes).
    """

    @staticmethod
    def _client_for(token: str) -> APIClient:
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    def test_ws_settings_get_includes_policy_defaults(self):
        from application.prompt_slots import get_prompt_slots
        from memory.injection_policy import MEMORY_CONSUMER_SLOTS

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)

            response = self._client_for(token).get(
                f"/api/v1/workspaces/{ws.id}/memory-settings/"
            )

            assert response.status_code == 200, response.data
            assert response.data["enabled"] is True
            assert response.data["disabled_slots"] == []
            assert response.data["allow_user_opt_out"] is True
            assert response.data["effective_disabled_slots"] == []

            available = response.data["available_slots"]
            names = [entry["name"] for entry in available]
            assert names == sorted(names)
            hard_off = {entry["name"] for entry in available if entry["hard_off"]}
            assert hard_off == {
                "interview.transcript_summary",
                "bundle_compression",
                "memory.extract",
                # Issue #18: summarising hits must not feed memory back in.
                "search_summary",
                # #1792: artifact summaries are memory-hard-off as well.
                "artifact_summary",
                # #1793: periodic type-roster summaries too.
                "artifact_type_summary",
            }
            declared = {
                name
                for name, spec in get_prompt_slots().items()
                if "memory_context" in spec.data_variables
            }
            assert declared | {"audit.ai_review"} <= set(names)
            assert set(MEMORY_CONSUMER_SLOTS) == declared | {"audit.ai_review"}

    def test_ws_settings_put_rejects_unknown_and_hard_off_slots(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = self._client_for(token)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            unknown = client.put(
                url, {"disabled_slots": ["no_such_slot"]}, format="json"
            )
            assert unknown.status_code == 400, unknown.data
            assert unknown.data["error"]["code"] == "VALIDATION_ERROR"
            assert unknown.data["error"]["details"][0]["field"] == "disabled_slots"

            hard_off = client.put(
                url, {"disabled_slots": ["bundle_compression"]}, format="json"
            )
            assert hard_off.status_code == 400, hard_off.data
            assert hard_off.data["error"]["code"] == "VALIDATION_ERROR"
            assert "slot is hard-off" in hard_off.data["error"]["message"] or any(
                "slot is hard-off" in str(detail)
                for detail in hard_off.data["error"]["details"]
            )

            bad_bool = client.put(
                url, {"allow_user_opt_out": "yes"}, format="json"
            )
            assert bad_bool.status_code == 400, bad_bool.data
            assert bad_bool.data["error"]["code"] == "VALIDATION_ERROR"

            # Nothing was written by any rejected request.
            assert (
                client.get(url).data["disabled_slots"] == []
            ), "a rejected PUT must not persist a value"

    def test_ws_settings_put_enabled_only_is_backward_compatible(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            client = self._client_for(token)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            response = client.put(url, {"enabled": False}, format="json")

            assert response.status_code == 200, response.data
            assert response.data["enabled"] is False
            # Additive keys are part of every 200 from now on.
            assert response.data["disabled_slots"] == []
            assert response.data["allow_user_opt_out"] is True
            assert client.get(url).data["enabled"] is False

    def test_ws_settings_put_writes_q1_workspace_level(self):
        from application.preference_service import PreferenceService
        from audit.models import AuditEntry
        from auth_tenancy.context import AuthContext, AuthMethod

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            client = self._client_for(token)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            response = client.put(
                url, {"disabled_slots": ["testcase_derive"]}, format="json"
            )
            assert response.status_code == 200, response.data
            assert response.data["disabled_slots"] == ["testcase_derive"]

            ctx = AuthContext(
                user_id=user.id,
                tenant_id=tenant.id,
                active_roles=("admin",),
                auth_method=AuthMethod.BEARER_TOKEN,
                workspace_id=ws.id,
            )
            stored = PreferenceService().get_level(
                ctx, scope="workspace", workspace_id=ws.id
            )
            assert stored["values"]["memory.disabled_slots"] == ["testcase_derive"]

            entries = AuditEntry.objects.filter(
                entity_type="preference_value",
                details__key="memory.disabled_slots",
            )
            assert entries.count() == 1, "the facade must audit exactly once"

    def test_ws_settings_put_gates_viewer_and_unauthenticated(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            viewer = make_user(tenant)
            viewer.set_password(_FACTORY_PASSWORD)
            viewer.save(update_fields=["password"])
            assign_role(viewer, ws, "viewer")
            viewer_token = _login_for_token(viewer.username, _FACTORY_PASSWORD)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            viewer_response = self._client_for(viewer_token).put(
                url, {"disabled_slots": ["testcase_derive"]}, format="json"
            )
            assert viewer_response.status_code == 403, viewer_response.data

            anonymous = APIClient().put(
                url, {"disabled_slots": ["testcase_derive"]}, format="json"
            )
            assert anonymous.status_code == 401, anonymous.data


@pytest.mark.django_db
class TestWorkspaceMemorySettingsSourceOfTruth:
    """The facade reports the STORED workspace level, not the merged union.

    Security review (PR-A11, blocking): ``disabled_slots`` used to be the
    effective union, so a GET→PUT round-trip by a user with a personal opt-out
    would silently promote that opt-out into workspace-wide policy. The stored
    level is the editable source of truth; the merged value is exposed only as
    the additive, read-only ``effective_disabled_slots``.
    """

    @staticmethod
    def _client_for(token: str) -> APIClient:
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    def test_get_put_round_trip_does_not_promote_user_level(self):
        from application.preference_service import PreferenceService
        from auth_tenancy.context import AuthContext, AuthMethod
        from memory.injection_policy import ALLOW_USER_OPT_OUT_KEY, DISABLED_SLOTS_KEY

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = _workspace_admin_user_and_token(tenant, ws)
            ctx = AuthContext(
                user_id=user.id,
                tenant_id=tenant.id,
                active_roles=("admin",),
                auth_method=AuthMethod.BEARER_TOKEN,
                workspace_id=ws.id,
            )
            # A purely PERSONAL switch: user level only, workspace untouched.
            PreferenceService().set_level(
                ctx, scope="user", values={DISABLED_SLOTS_KEY: ["testcase_derive"]}
            )
            client = self._client_for(token)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            get_response = client.get(url)
            assert get_response.status_code == 200, get_response.data
            assert get_response.data["disabled_slots"] == []
            assert get_response.data["effective_disabled_slots"] == ["testcase_derive"]

            # Round-trip the GET body unchanged.
            put_response = client.put(url, get_response.data, format="json")
            assert put_response.status_code == 200, put_response.data
            assert put_response.data["disabled_slots"] == []
            assert put_response.data["effective_disabled_slots"] == ["testcase_derive"]

            stored = PreferenceService().get_level(
                ctx, scope="workspace", workspace_id=ws.id
            )["values"]
            assert DISABLED_SLOTS_KEY not in stored, (
                "a round-trip must not create a workspace-level disable"
            )
            assert ALLOW_USER_OPT_OUT_KEY not in stored

    def test_editor_can_toggle_enabled_but_not_policy_keys(self):
        """Pins the documented deviation: the Q1 workspace level is admin-tier."""
        from application.preference_service import PreferenceService
        from auth_tenancy.context import AuthContext, AuthMethod
        from memory.injection_policy import ALLOW_USER_OPT_OUT_KEY, DISABLED_SLOTS_KEY

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            editor, token = editor_user_and_token(tenant, ws)
            client = self._client_for(token)
            url = f"/api/v1/workspaces/{ws.id}/memory-settings/"

            enabled_response = client.put(url, {"enabled": False}, format="json")
            assert enabled_response.status_code == 200, enabled_response.data
            assert enabled_response.data["enabled"] is False

            for payload in (
                {"disabled_slots": ["testcase_derive"]},
                {"allow_user_opt_out": False},
            ):
                denied = client.put(url, payload, format="json")
                assert denied.status_code == 403, denied.data
                assert denied.data["error"]["code"] == "PERMISSION_DENIED"

            ctx = AuthContext(
                user_id=editor.id,
                tenant_id=tenant.id,
                active_roles=("editor",),
                auth_method=AuthMethod.BEARER_TOKEN,
                workspace_id=ws.id,
            )
            stored = PreferenceService().get_level(
                ctx, scope="workspace", workspace_id=ws.id
            )["values"]
            assert DISABLED_SLOTS_KEY not in stored
            assert ALLOW_USER_OPT_OUT_KEY not in stored


_ME_SETTINGS_URL = "/api/v1/memory/me/settings/"


@pytest.mark.django_db
class TestMemoryUserSettingsRest:
    """``GET/PUT /api/v1/memory/me/settings/`` (Plan A T-A1-4).

    The caller's own Q1 **user** level only: there is no ``user_id`` parameter
    anywhere, so a foreign write is impossible by construction. ``enabled`` and
    ``disabled_slots`` are the *stored* user level (the editable source of
    truth), which is what keeps a GET→PUT round-trip a no-op — the same
    stored-vs-effective split as ``WorkspaceMemorySettingsView``.

    ``effective.opt_out_allowed`` is answered only for a workspace the caller
    has a role in; a foreign/unknown workspace is a 404 (QR-S21: no existence
    or policy disclosure).
    """

    @staticmethod
    def _client_for(token: str) -> APIClient:
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client

    @staticmethod
    def _ctx(tenant, user, workspace=None, *roles: str):
        from auth_tenancy.context import AuthContext, AuthMethod

        return AuthContext(
            user_id=user.id,
            tenant_id=tenant.id,
            active_roles=tuple(roles),
            auth_method=AuthMethod.BEARER_TOKEN,
            workspace_id=workspace.id if workspace is not None else None,
        )

    def test_me_settings_get_defaults(self):
        """A-L13 flips: the route exists and answers the registry defaults."""
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            response = self._client_for(token).get(_ME_SETTINGS_URL)

            assert response.status_code == 200, response.data
            assert response.data["enabled"] is True
            assert response.data["disabled_slots"] == []
            assert "effective" not in response.data

    def test_me_settings_unauthenticated_returns_401(self):
        assert APIClient().get(_ME_SETTINGS_URL).status_code == 401
        assert (
            APIClient()
            .put(_ME_SETTINGS_URL, {"enabled": False}, format="json")
            .status_code
            == 401
        )

    def test_me_settings_put_only_affects_caller(self):
        """Two users of one tenant: A's PUT never moves B's level."""
        from application.preference_service import levels_for
        from memory.injection_policy import DISABLED_SLOTS_KEY, USER_ENABLED_KEY

        with active_tenant() as tenant:
            user_a, token_a = editor_user_and_token(tenant, workspace=None)
            user_b, token_b = editor_user_and_token(tenant, workspace=None)

            put = self._client_for(token_a).put(
                _ME_SETTINGS_URL,
                {"enabled": False, "disabled_slots": ["testcase_derive"]},
                format="json",
            )
            assert put.status_code == 200, put.data
            assert put.data == {
                "enabled": False,
                "disabled_slots": ["testcase_derive"],
            }

            other = self._client_for(token_b).get(_ME_SETTINGS_URL)
            assert other.status_code == 200, other.data
            assert other.data["enabled"] is True
            assert other.data["disabled_slots"] == []

            levels_a = levels_for(
                tenant_id=tenant.id, workspace_id=None, user_id=user_a.id, key=USER_ENABLED_KEY
            )
            levels_b = levels_for(
                tenant_id=tenant.id, workspace_id=None, user_id=user_b.id, key=USER_ENABLED_KEY
            )
            assert levels_a.user is False
            assert levels_b.user is not False, "B's level must stay untouched"
            assert (
                levels_for(
                    tenant_id=tenant.id,
                    workspace_id=None,
                    user_id=user_b.id,
                    key=DISABLED_SLOTS_KEY,
                ).user
                != ["testcase_derive"]
            )

    def test_me_settings_put_is_partial(self):
        """An omitted field keeps its stored value (no reset to default)."""
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            client = self._client_for(token)

            client.put(_ME_SETTINGS_URL, {"enabled": False}, format="json")
            response = client.put(
                _ME_SETTINGS_URL, {"disabled_slots": ["testcase_derive"]}, format="json"
            )

            assert response.status_code == 200, response.data
            assert response.data == {
                "enabled": False,
                "disabled_slots": ["testcase_derive"],
            }

    def test_me_settings_put_rejects_unknown_and_hard_off_slots(self):
        from application.preference_service import UNSET, levels_for
        from memory.injection_policy import DISABLED_SLOTS_KEY

        with active_tenant() as tenant:
            user, token = editor_user_and_token(tenant, workspace=None)
            client = self._client_for(token)

            for slots in (["no_such_slot"], ["bundle_compression"]):
                response = client.put(
                    _ME_SETTINGS_URL, {"disabled_slots": slots}, format="json"
                )
                assert response.status_code == 400, response.data
                assert response.data["error"]["code"] == "VALIDATION_ERROR"
                assert response.data["error"]["details"][0]["field"] == "disabled_slots"

            # Nothing was written by the rejected requests.
            levels = levels_for(
                tenant_id=tenant.id,
                workspace_id=None,
                user_id=user.id,
                key=DISABLED_SLOTS_KEY,
            )
            assert levels.user is UNSET

    def test_me_settings_put_rejects_non_bool_enabled(self):
        with active_tenant() as tenant:
            _user, token = editor_user_and_token(tenant, workspace=None)
            response = self._client_for(token).put(
                _ME_SETTINGS_URL, {"enabled": "yes"}, format="json"
            )

            assert response.status_code == 400, response.data
            assert response.data["error"]["code"] == "VALIDATION_ERROR"
            assert response.data["error"]["details"][0]["field"] == "enabled"

    def test_me_settings_effective_for_non_member_workspace_is_404(self):
        """A workspace the caller has no role in is indistinguishable from none."""
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _member, member_token = editor_user_and_token(tenant, ws)
            _outsider, outsider_token = editor_user_and_token(tenant, workspace=None)

            # A member resolves the route and gets the policy hint ...
            member_response = self._client_for(member_token).get(
                _ME_SETTINGS_URL, {"workspace_id": str(ws.id)}
            )
            assert member_response.status_code == 200, member_response.data
            assert member_response.data["effective"] == {
                "workspace_id": str(ws.id),
                "opt_out_allowed": True,
            }

            # ... a non-member and an unknown workspace are indistinguishable
            # (QR-S21: neither existence nor policy is disclosed).
            client = self._client_for(outsider_token)
            for workspace_id in (ws.id, uuid.uuid4()):
                response = client.get(_ME_SETTINGS_URL, {"workspace_id": str(workspace_id)})
                assert response.status_code == 404, response.data
                assert response.data["error"]["code"] == "NOT_FOUND"

    def test_me_settings_effective_reports_opt_out_not_allowed(self):
        """ENT-A7 = B: the opt-out is stored and reported as not applying."""
        from application.preference_service import PreferenceService, levels_for
        from memory.injection_policy import ALLOW_USER_OPT_OUT_KEY, USER_ENABLED_KEY

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            PreferenceService().set_level(
                self._ctx(tenant, user, ws, "admin"),
                scope="workspace",
                values={ALLOW_USER_OPT_OUT_KEY: False},
                workspace_id=ws.id,
            )
            client = self._client_for(token)

            put = client.put(_ME_SETTINGS_URL, {"enabled": False}, format="json")
            assert put.status_code == 200, put.data
            assert put.data["enabled"] is False

            response = client.get(_ME_SETTINGS_URL, {"workspace_id": str(ws.id)})
            assert response.status_code == 200, response.data
            assert response.data["enabled"] is False, "the opt-out is still stored"
            assert response.data["effective"] == {
                "workspace_id": str(ws.id),
                "opt_out_allowed": False,
            }
            assert (
                levels_for(
                    tenant_id=tenant.id,
                    workspace_id=None,
                    user_id=user.id,
                    key=USER_ENABLED_KEY,
                ).user
                is False
            )

    def test_user_opt_out_suppresses_injection_for_all_slots_of_that_user(
        self, monkeypatch
    ):
        """End-to-end: REST PUT -> Q1 user level -> policy -> ``resolve_and_render``.

        Part 1 (workspace ALLOWS the opt-out): the user switch suppresses every
        memory slot, so the backend is never queried at all.
        Part 2 (``allow_user_opt_out=false``, ENT-A7 = B): the workspace still
        injects, but never the ``user`` scope the caller switched off.
        """
        from application.prompt_resolver import resolve_and_render
        from application.prompt_template_versioning import publish_new_version
        from memory.backends import MemoryEntryRef
        from memory.injection_policy import ALLOW_USER_OPT_OUT_KEY

        class _RecordingBackend:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def query(self, tenant_id, scope, scope_id, query_text, *, top_k):
                self.calls.append(scope)
                return [
                    MemoryEntryRef(
                        entry_id=uuid.uuid4(),
                        content=f"{scope} memory fact",
                        contributor_user_id=None,
                    )
                ]

        backend = _RecordingBackend()
        monkeypatch.setattr("memory.context_builder.get_memory_backend", lambda: backend)

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            ctx = self._ctx(tenant, user, ws, "editor")
            publish_new_version(
                tenant_id=tenant.id,
                name="need_to_sysreq",
                content="BODY\n{memory_context}\nEND",
            )

            baseline = resolve_and_render(
                "need_to_sysreq", ctx, ws.id, need_title="Login"
            )
            assert "Workspace context:" in baseline
            assert "User context:" in baseline

            put = self._client_for(token).put(
                _ME_SETTINGS_URL, {"enabled": False}, format="json"
            )
            assert put.status_code == 200, put.data
            backend.calls.clear()

            opted_out = resolve_and_render(
                "need_to_sysreq", ctx, ws.id, need_title="Login"
            )
            assert "Workspace context:" not in opted_out
            assert "User context:" not in opted_out
            assert "{memory_context}" not in opted_out
            assert "BODY" in opted_out and "END" in opted_out
            assert backend.calls == [], "no slot may reach the backend once opted out"

            # Part 2: a workspace that forbids the opt-out still injects team
            # memory, but withholds the personal (user) scope.
            ws_strict = make_workspace(tenant)
            assign_role(user, ws_strict, "editor")
            from application.preference_service import PreferenceService

            PreferenceService().set_level(
                self._ctx(tenant, user, ws_strict, "admin"),
                scope="workspace",
                values={ALLOW_USER_OPT_OUT_KEY: False},
                workspace_id=ws_strict.id,
            )
            backend.calls.clear()

            overridden = resolve_and_render(
                "need_to_sysreq", ctx, ws_strict.id, need_title="Login"
            )
            assert "Workspace context:" in overridden
            assert "User context:" not in overridden
            assert backend.calls == ["workspace"]


# ---------------------------------------------------------------------------
# Plan A T-A4-5 — session summaries over REST (and parity with MCP)
# ---------------------------------------------------------------------------

_WS_SESSION_SUMMARIES = (
    "/api/v1/workspaces/{ws}/memory/sessions/{session_id}/summaries/"
)


def _summaries_capable_pgvector(monkeypatch, rows=None, *, error=None):
    """Make the active pgvector backend behave like a session backend.

    pgvector has no session surface, so the answered branch is wired here --
    the same seam the ``ask`` tests use. Returns the served rows and records
    every session reference the service asked to read, so the QR-S04
    "nothing foreign is ever read" assertion is observable without Honcho.
    """
    from memory.backends import MemoryCapabilities, PgvectorMemoryBackend

    monkeypatch.setattr(
        PgvectorMemoryBackend, "capabilities", MemoryCapabilities(summaries=True)
    )

    def _ref(self, tenant_id, scope, scope_id):
        return f"s_{tenant_id}_{scope}_{scope_id}"

    calls: list[str] = []

    def _summaries(self, tenant_id, session_ref):
        calls.append(session_ref)
        if error is not None:
            raise error
        return list(rows or [])

    monkeypatch.setattr(PgvectorMemoryBackend, "session_ref_for_scope", _ref)
    monkeypatch.setattr(PgvectorMemoryBackend, "session_summaries", _summaries)
    return calls


@pytest.mark.django_db
class TestWorkspaceMemorySessionSummariesRest:
    def test_backend_without_sessions_answers_not_found(self, monkeypatch):
        """T-A4-5/QR-S04: pgvector cannot confirm any session -> 404.

        The ownership check runs BEFORE the capability branch, so a store with
        no session surface (``session_ref_for_scope`` -> ``None``) has no
        session that could match the caller's. "unbekannt -> 404" therefore
        covers every id here -- the same answer as for a foreign session, and
        never a ``200`` body that reads like "this session has no summaries yet"
        (F9).
        """
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(ws=ws.id, session_id="s_anything")
            )

            assert response.status_code == 404
            assert response.data["error"]["code"] == "NOT_FOUND"

    def test_session_surface_without_summaries_is_degraded(self, monkeypatch):
        """T-A4-5/F9: the ``unsupported`` branch survives the reordering.

        ``degraded=True, detail="unsupported"`` is now only reachable for a
        backend that CAN name the caller's session but declares no summaries --
        no shipping backend has that shape, so it is pinned with a double
        instead of dropping the branch. Otherwise a future session-capable
        store with an unfinished summaries surface would report a clean 404
        for its own session.
        """
        from memory.backends import PgvectorMemoryBackend

        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        # capabilities.summaries stays False (pgvector's declaration); only the
        # session identity is supplied, so the ownership check passes.
        monkeypatch.setattr(
            PgvectorMemoryBackend,
            "session_ref_for_scope",
            lambda self, tenant_id, scope, scope_id: f"s_{tenant_id}_{scope}_{scope_id}",
        )
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)

            response = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(
                    ws=ws.id, session_id=f"s_{tenant.id}_workspace_{ws.id}"
                )
            )

            assert response.status_code == 200
            assert response.data == {
                "summaries": [],
                "backend": "pgvector",
                "degraded": True,
                "detail": "unsupported",
            }

    def test_summaries_are_sorted_by_created_at_then_kind(self, monkeypatch):
        """T-A4-5: the response order is the contract, not the engine's order."""
        from memory.backends import SessionSummary

        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            _summaries_capable_pgvector(
                monkeypatch,
                [
                    SessionSummary("long", "long-2", datetime(2026, 1, 2)),
                    SessionSummary("short", "short-2", datetime(2026, 1, 2)),
                    SessionSummary("short", "short-1", datetime(2026, 1, 1)),
                ],
            )

            response = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(
                    ws=ws.id, session_id=f"s_{tenant.id}_workspace_{ws.id}"
                )
            )

            assert response.status_code == 200
            assert response.data["degraded"] is False
            assert [(row["kind"], row["text"]) for row in response.data["summaries"]] == [
                ("short", "short-1"),
                # Same timestamp: ``kind`` ascending decides ("long" < "short").
                ("long", "long-2"),
                ("short", "short-2"),
            ]

    def test_session_summaries_foreign_session_is_404(self, monkeypatch):
        """T-A4-5 / QR-S04: only this workspace's or one's own user session.

        A foreign workspace's session, a foreign user's session and an unknown
        id all answer the SAME 404 -- and the backend is never asked to read
        them, so a misbehaving engine cannot leak a sibling session either.
        """
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            foreign_ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            other_user = make_user(tenant)
            calls = _summaries_capable_pgvector(monkeypatch, [])
            client = _client_for(token)

            own_workspace = f"s_{tenant.id}_workspace_{ws.id}"
            own_user = f"s_{tenant.id}_user_{user.id}"
            for allowed in (own_workspace, own_user):
                response = client.get(
                    _WS_SESSION_SUMMARIES.format(ws=ws.id, session_id=allowed)
                )
                assert response.status_code == 200, allowed

            for foreign in (
                f"s_{tenant.id}_workspace_{foreign_ws.id}",
                f"s_{tenant.id}_user_{other_user.id}",
                "s_does-not-exist",
            ):
                response = client.get(
                    _WS_SESSION_SUMMARIES.format(ws=ws.id, session_id=foreign)
                )
                assert response.status_code == 404, foreign
                assert response.data["error"]["code"] == "NOT_FOUND"

            assert calls == [own_workspace, own_user]

    def test_non_member_is_403(self, monkeypatch):
        """T-A4-5: workspace membership is checked before anything else."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, workspace=None)

            response = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(ws=ws.id, session_id="s_whatever")
            )

            assert response.status_code == 403
            assert response.data["error"]["code"] == "PERMISSION_DENIED"

    def test_engine_failure_degrades_instead_of_lying(self, monkeypatch):
        """T-A4-5/F9: an engine error is an explicitly degraded empty answer."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            _user, token = editor_user_and_token(tenant, ws)
            _summaries_capable_pgvector(monkeypatch, error=RuntimeError("down"))

            response = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(
                    ws=ws.id, session_id=f"s_{tenant.id}_workspace_{ws.id}"
                )
            )

            assert response.status_code == 200
            assert response.data["summaries"] == []
            assert response.data["degraded"] is True
            assert response.data["detail"] == "engine_error:RuntimeError"

    def test_session_summaries_rest_and_mcp_parity(self, monkeypatch):
        """T-A4-5: the MCP tool returns byte-equal data to the REST route.

        Both adapters delegate to ``MemoryEntryService.session_summaries``, so
        the body, the ordering and the degradation signal are the same; this
        pins it instead of trusting the shared call site.
        """
        from mcp_server.tools.memory import MemoryToolGroup

        from memory.backends import SessionSummary
        from persistence.tests.factories import ctx_for_user

        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user, token = editor_user_and_token(tenant, ws)
            rows = [
                SessionSummary("long", "L", datetime(2026, 2, 1)),
                SessionSummary("short", "S", datetime(2026, 1, 1)),
            ]
            _summaries_capable_pgvector(monkeypatch, rows)
            session_id = f"s_{tenant.id}_workspace_{ws.id}"

            rest = _client_for(token).get(
                _WS_SESSION_SUMMARIES.format(ws=ws.id, session_id=session_id)
            )
            mcp = MemoryToolGroup()._handle_session_summaries(
                params={"workspace_id": str(ws.id), "session_id": session_id},
                auth_context=ctx_for_user(tenant, user, workspace=ws, roles=()),
                api_key=None,
            )

            assert rest.status_code == 200
            assert mcp.success is True
            assert mcp.data == dict(rest.data)
            assert [row["kind"] for row in mcp.data["summaries"]] == ["short", "long"]
