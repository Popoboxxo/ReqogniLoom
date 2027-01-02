"""Surface and helper-contract tests for the ``memory.backend_contract`` split.

The contract vocabulary, value objects and ``MemoryBackend`` ABC live in
``memory.backend_contract``; ``memory.backends`` is the facade and re-exports
every moved name unchanged (object identity, not copies). These tests pin that
surface plus the helper contracts that previously had no direct coverage:
the ``_tenant_context`` nesting guard, ``sanitize_digest_text`` and
``MemoryBackend.effective_settings`` / ``_coerce_setting``.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import connection

import memory.backend_contract as backend_contract
import memory.backends as backends
from memory.backend_contract import BackendSettingField, MemoryBackend
from memory.backends import (
    _coerce_setting,
    _tenant_context,
    sanitize_digest_text,
)
from memory.models import SystemMemorySettings
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Workspace
from persistence.tenancy import TenantContext
from persistence.tests.factories import active_tenant

#: The complete public export surface of ``memory.backends`` (RUF022 order:
#: ALL_CAPS, CamelCase, snake_case).
EXPECTED_ALL = [
    "DEFAULT_SEARCH_MIN_SCORE",
    "DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD",
    "DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD",
    "MEMORY_BACKEND_REGISTRY",
    "SEARCH_MIN_SCORE_KEY",
    "VALID_CONSOLIDATION_STATUSES",
    "VALID_DERIVATION_STATUSES",
    "VALID_MEMORY_SCOPES",
    "VALID_QUEUE_SLO_STATUSES",
    "VALID_QUERY_SOURCES",
    "VALID_REASONING_LEVELS",
    "VALID_SESSION_SUMMARY_KINDS",
    "VALID_STATS_SOURCES",
    "BackendSettingField",
    "ConsolidationResult",
    "ConsolidationStatus",
    "MemoryAnswer",
    "MemoryBackend",
    "MemoryBackendUnavailableError",
    "MemoryCapabilities",
    "MemoryDerivationSLO",
    "MemoryDigest",
    "MemoryEntryId",
    "MemoryEntryRef",
    "MemoryHealth",
    "MemoryQuerySource",
    "MemoryScopeStats",
    "PgvectorMemoryBackend",
    "SessionSummary",
    "SessionSummaryKind",
    "WebhookRejected",
    "active_memory_backend_name",
    "active_memory_capabilities",
    "build_derivation_slo",
    "default_slo_thresholds",
    "evaluate_slo_breaches",
    "get_memory_backend",
    "orm_scope_owners",
    "orm_scope_stats",
    "register_memory_backend",
    "sanitize_digest_text",
    "unsupported_derivation_slo",
]

#: Names moved into ``memory.backend_contract`` and re-exported by the facade.
MOVED_NAMES = (
    "_ARTIFACT_LABEL_RELATIONS",
    "_DIGEST_EMPTY_SENTINEL",
    "_DIGEST_HEADER",
    "_DIGEST_MAX_FACTS",
    "_PEER_ID_PATTERN",
    "_UUID_PATTERN",
    "_coerce_setting",
    "_score_from_distance",
    "BackendSettingField",
    "ConsolidationResult",
    "ConsolidationStatus",
    "DEFAULT_SEARCH_MIN_SCORE",
    "MemoryAnswer",
    "MemoryBackend",
    "MemoryBackendUnavailableError",
    "MemoryCapabilities",
    "MemoryDigest",
    "MemoryEntryId",
    "MemoryEntryRef",
    "MemoryHealth",
    "MemoryQuerySource",
    "SEARCH_MIN_SCORE_KEY",
    "SessionSummary",
    "SessionSummaryKind",
    "VALID_CONSOLIDATION_STATUSES",
    "VALID_DERIVATION_STATUSES",
    "VALID_MEMORY_SCOPES",
    "VALID_QUEUE_SLO_STATUSES",
    "VALID_QUERY_SOURCES",
    "VALID_REASONING_LEVELS",
    "VALID_SESSION_SUMMARY_KINDS",
    "VALID_STATS_SOURCES",
    "DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD",
    "DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD",
    "MemoryDerivationSLO",
    "MemoryScopeStats",
    "build_derivation_slo",
    "default_slo_thresholds",
    "evaluate_slo_breaches",
    "unsupported_derivation_slo",
    "WebhookRejected",
)

#: Private names other modules import from ``memory.backends`` directly.
EXTERNALLY_USED_PRIVATE_NAMES = (
    "_DIGEST_MAX_FACTS",
    "_cosine_distance",
    "_digest_text",
    "_ref_from_entry",
    "_render_digest_facts",
    "_resolve_memory_backend_name",
    "_safe_generate_embedding_with_model",
    "_scope_filter",
    "_score_from_distance",
    "_tenant_context",
)

#: Every production module that imports from ``memory.backends``.
IMPORTING_PRODUCTION_MODULES = (
    "admin_ops.health_rest",
    "application.memory_admin_service",
    "application.memory_entry_service",
    "application.memory_settings_service",
    "application.prompt_resolver",
    "auth_tenancy.provisioning",
    "mcp_server.tools.base",
    "mcp_server.tools.memory",
    "memory.apps",
    "memory.checks",
    "memory.context_builder",
    "memory.health",
    "memory.honcho_backend",
    "memory.management.commands.honcho_migrate_scopes",
    "memory.management.commands.memory_reconcile",
    "memory.memory_rest",
    "memory.projector",
    "memory.qdrant_backend",
    "memory.schema_serializers",
    "memory.tasks",
    "memory.testing.conformance",
    "reqogniloom.health",
)


class TestBackendContractSurface:
    def test_all_matches_the_expected_public_surface(self):
        assert set(backends.__all__) == set(EXPECTED_ALL)
        assert len(backends.__all__) == len(set(backends.__all__))
        for name in backends.__all__:
            assert getattr(backends, name, None) is not None, name

    def test_all_is_sorted_according_to_ruff_ruf022(self):
        assert backends.__all__ == EXPECTED_ALL

    def test_private_names_needed_by_other_modules_remain_available(self):
        for name in EXTERNALLY_USED_PRIVATE_NAMES:
            assert getattr(backends, name, None) is not None, name

    def test_moved_names_are_the_same_objects_in_facade_and_contract(self):
        for name in MOVED_NAMES:
            assert hasattr(backend_contract, name), name
            assert getattr(backends, name) is getattr(backend_contract, name), name

    def test_backend_contract_does_not_import_the_backends_facade(self):
        source = Path(backend_contract.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "memory.backends":
                offenders.append(node)
            if isinstance(node, ast.Import) and any(
                alias.name == "memory.backends" for alias in node.names
            ):
                offenders.append(node)
        assert offenders == []

    def test_importing_production_modules_does_not_raise(self):
        for module_name in IMPORTING_PRODUCTION_MODULES:
            assert importlib.import_module(module_name) is not None, module_name


def _current_rls_tenant() -> str:
    with connection.cursor() as cursor:
        cursor.execute("SHOW app.current_tenant")
        row = cursor.fetchone()
    return row[0] if row else ""


class TestTenantContextNestingGuard:
    @pytest.mark.django_db
    def test_does_not_clear_a_context_it_did_not_open(self):
        outer = uuid4()
        inner = uuid4()
        try:
            set_request_tenant(outer)
            assert TenantContext.get_tenant() == outer

            with _tenant_context(inner):
                # The block always (re-)arms the RLS variable for its own tenant.
                assert TenantContext.get_tenant() == inner
                assert _current_rls_tenant() == str(inner)

            # The nesting guard: exit must not clear / RESET a context this
            # call did not open (that would disarm the caller's isolation).
            assert TenantContext.is_set()
            assert _current_rls_tenant() != ""
        finally:
            if TenantContext.is_set():
                clear_request_tenant()

    @pytest.mark.django_db
    def test_clears_both_layers_when_it_opened_the_context(self):
        tenant = uuid4()
        assert not TenantContext.is_set()
        try:
            with _tenant_context(tenant):
                assert TenantContext.get_tenant() == tenant
                assert _current_rls_tenant() == str(tenant)
            assert not TenantContext.is_set()
            assert _current_rls_tenant() == ""
        finally:
            if TenantContext.is_set():
                clear_request_tenant()


@pytest.mark.django_db
class TestSanitizeDigestText:
    def test_unresolvable_uuid_is_removed(self):
        raw = str(uuid4())

        assert sanitize_digest_text(f"known {raw} fact") == "known fact"

    def test_peer_pair_with_unresolvable_ids_becomes_a_readable_label(self):
        text = f"{uuid4()}_{uuid4()} authored a note"

        assert sanitize_digest_text(text) == "a memory scope authored a note"

    def test_whitespace_and_stray_underscores_are_collapsed_but_snake_case_survives(self):
        assert sanitize_digest_text("hello   \t world") == "hello world"
        assert sanitize_digest_text("hello _ world") == "hello world"
        assert sanitize_digest_text("  _   leading") == "leading"
        assert sanitize_digest_text("snake_case  stays") == "snake_case stays"

    def test_lookup_is_scoped_to_the_given_tenant(self):
        with active_tenant() as tenant_a:
            Workspace.objects.create(tenant=tenant_a, name="Alpha Workspace")
        with active_tenant() as tenant_b:
            workspace_b = Workspace.objects.create(tenant=tenant_b, name="Beta Workspace")

        assert (
            sanitize_digest_text(
                f"ref {workspace_b.id} owns it", tenant_id=tenant_b.id
            )
            == "ref Beta Workspace owns it"
        )
        assert (
            sanitize_digest_text(
                f"ref {workspace_b.id} owns it", tenant_id=tenant_a.id
            )
            == "ref owns it"
        )
        # Sanitizing with a tenant_id must not leave a context behind.
        assert not TenantContext.is_set()

    def test_lookup_exception_never_raises_and_still_removes_the_uuid(self, monkeypatch):
        raw = str(uuid4())

        def _boom(_uid):
            raise RuntimeError("lookup unavailable")

        monkeypatch.setattr(backends, "_readable_label_for_uuid", _boom)

        assert sanitize_digest_text(f"before {raw} after") == "before after"


class _SettingsTestBackend(MemoryBackend):
    """Declaration-only backend for exercising the settings contract."""

    settings_key = "contract_test_backend"
    settings_schema = (
        BackendSettingField(
            "base_url", "str", "CONTRACT_TEST_BASE_URL", default="http://default"
        ),
        BackendSettingField("timeout", "int", "CONTRACT_TEST_TIMEOUT", default=30),
        BackendSettingField("enabled", "bool", "CONTRACT_TEST_ENABLED", default=False),
        BackendSettingField("ratio", "float", "CONTRACT_TEST_RATIO", default=1.5),
        BackendSettingField("api_key", "secret", "CONTRACT_TEST_API_KEY"),
    )


@pytest.mark.django_db
class TestEffectiveSettingsAndCoercion:
    def test_db_override_wins_over_env_and_default_and_excludes_secrets(self, monkeypatch):
        monkeypatch.setenv("CONTRACT_TEST_BASE_URL", "http://env")
        monkeypatch.setenv("CONTRACT_TEST_TIMEOUT", "99")
        monkeypatch.setenv("CONTRACT_TEST_ENABLED", "false")
        monkeypatch.setenv("CONTRACT_TEST_RATIO", "2.5")
        monkeypatch.setenv("CONTRACT_TEST_API_KEY", "env-secret")
        SystemMemorySettings.objects.create(
            backend_options={
                "contract_test_backend": {
                    "base_url": "http://db",
                    "timeout": 7,
                    "enabled": True,
                    "ratio": 3.25,
                    "api_key": "must-not-leak",
                }
            }
        )

        values = _SettingsTestBackend.effective_settings()

        assert values == {
            "base_url": "http://db",
            "timeout": 7,
            "enabled": True,
            "ratio": 3.25,
        }
        assert "api_key" not in values
        assert _SettingsTestBackend.secret_names() == ("api_key",)

    def test_env_fallback_is_coerced_and_missing_values_use_defaults(self, monkeypatch):
        SystemMemorySettings.objects.all().delete()
        monkeypatch.setenv("CONTRACT_TEST_BASE_URL", "http://env")
        monkeypatch.setenv("CONTRACT_TEST_TIMEOUT", " 42 ")
        monkeypatch.setenv("CONTRACT_TEST_ENABLED", "YES")
        monkeypatch.setenv("CONTRACT_TEST_RATIO", "2.5")
        monkeypatch.delenv("CONTRACT_TEST_API_KEY", raising=False)

        values = _SettingsTestBackend.effective_settings()

        assert values == {
            "base_url": "http://env",
            "timeout": 42,
            "enabled": True,
            "ratio": 2.5,
        }

        monkeypatch.delenv("CONTRACT_TEST_TIMEOUT", raising=False)
        monkeypatch.delenv("CONTRACT_TEST_ENABLED", raising=False)
        monkeypatch.delenv("CONTRACT_TEST_RATIO", raising=False)
        monkeypatch.delenv("CONTRACT_TEST_BASE_URL", raising=False)
        assert _SettingsTestBackend.effective_settings() == {
            "base_url": "http://default",
            "timeout": 30,
            "enabled": False,
            "ratio": 1.5,
        }

    def test_db_read_failure_degrades_to_env_and_default(self, monkeypatch):
        class _BrokenSettings:
            class objects:
                @staticmethod
                def first():
                    raise RuntimeError("settings unreadable")

        monkeypatch.setattr("memory.models.SystemMemorySettings", _BrokenSettings)
        monkeypatch.setenv("CONTRACT_TEST_TIMEOUT", "12")
        for name in (
            "CONTRACT_TEST_BASE_URL",
            "CONTRACT_TEST_ENABLED",
            "CONTRACT_TEST_RATIO",
        ):
            monkeypatch.delenv(name, raising=False)

        values = _SettingsTestBackend.effective_settings()

        assert values == {
            "base_url": "http://default",
            "timeout": 12,
            "enabled": False,
            "ratio": 1.5,
        }

    def test_coerce_setting_handles_types_and_invalid_values(self):
        int_field = BackendSettingField("n", "int", "X")
        bool_field = BackendSettingField("b", "bool", "X")
        float_field = BackendSettingField("f", "float", "X")
        str_field = BackendSettingField("s", "str", "X")

        assert _coerce_setting(int_field, "42") == 42
        with pytest.raises(ValueError):
            _coerce_setting(int_field, "not-an-int")
        assert _coerce_setting(bool_field, "1") is True
        assert _coerce_setting(bool_field, "TRUE") is True
        assert _coerce_setting(bool_field, "yes") is True
        assert _coerce_setting(bool_field, "on") is True
        assert _coerce_setting(bool_field, "0") is False
        assert _coerce_setting(bool_field, "false") is False
        assert _coerce_setting(bool_field, "maybe") is False
        assert _coerce_setting(float_field, "2.5") == 2.5
        with pytest.raises(ValueError):
            _coerce_setting(float_field, "not-a-float")
        assert _coerce_setting(str_field, " raw ") == " raw "


@pytest.mark.django_db
def test_tenant_context_cleanup_after_sanitizer_does_not_touch_outer_context():
    """`sanitize_digest_text` opens its own tenant context only when given a
    tenant_id; with an outer context armed it must not clear it on exit."""
    outer = uuid4()
    try:
        set_request_tenant(outer)
        assert sanitize_digest_text(f"no match {uuid4()}", tenant_id=outer) == "no match"
        assert TenantContext.is_set()
        assert TenantContext.get_tenant() == outer
    finally:
        if TenantContext.is_set():
            clear_request_tenant()
