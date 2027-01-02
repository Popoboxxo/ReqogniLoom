"""
Health-check tests — workflow-definition sanity check (#40).

Verifies the ``/health/`` endpoint surfaces a warning when a workflow
definition (global or per-workspace) exists but carries no ``states``, which
otherwise silently breaks all lifecycle transitions for that item type until
someone notices manually (as happened after commit 9e7ae79, see #40).
"""
from __future__ import annotations

import uuid

import pytest
from django.test import Client, override_settings

from persistence.models import Tenant, Workspace
from workflow.models import GlobalWorkflowDefinition, WorkflowEngineDefinition


def _make_tenant() -> Tenant:
    return Tenant.objects.create(name="Health-Check Tenant", slug=f"health-{uuid.uuid4().hex[:12]}")


@pytest.mark.django_db
class TestHealthWorkflowWarning:
    def test_no_warning_when_all_definitions_have_states(self, monkeypatch) -> None:
        # Do not depend on the ambient EMBEDDING_PROVIDER: pin a known 384-dim
        # provider (matching the migrated vector(384) columns) so the only
        # source of a warning could be the workflow check under test.
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

        class _Provider:
            dimensions = 384

        monkeypatch.setattr(
            "llm_adapter.embedding_service.get_embedding_provider",
            lambda config=None: _Provider(),
        )

        client = Client()
        response = client.get("/health/")
        body = response.json()
        assert response.status_code == 200
        assert body["status"] == "ok"
        assert body["warnings"] == []

    def test_warning_when_global_definition_has_empty_states(self) -> None:
        tenant = _make_tenant()
        GlobalWorkflowDefinition.unscoped.create(
            tenant_id=tenant.id,
            item_type="Requirement",
            preset="standard",
            workflow_json={"states": [], "transitions": []},
        )

        client = Client()
        response = client.get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["status"] == "warning"
        assert any("global workflow definition" in w for w in body["warnings"])

    def test_warning_when_workspace_definition_has_empty_states(self) -> None:
        tenant = _make_tenant()
        # F1: ``WorkflowEngineDefinition.workspace`` is a validated FK to
        # ``pl_workspace`` (``workflow/0022``), so the definition needs a real
        # workspace row — a bare ``uuid4()`` now fails at COMMIT instead of
        # merely at ``ADD CONSTRAINT`` time.
        workspace_id = Workspace.unscoped.create(
            tenant_id=tenant.id, name=f"health-ws-{uuid.uuid4().hex[:8]}"
        ).id
        WorkflowEngineDefinition.unscoped.create(
            tenant_id=tenant.id,
            workspace_id=workspace_id,
            item_type="Requirement",
            preset="standard",
            workflow_json={"states": [], "transitions": []},
        )

        client = Client()
        response = client.get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["status"] == "warning"
        assert any("workspace workflow definition" in w for w in body["warnings"])

    def test_warning_when_states_key_missing_entirely(self) -> None:
        tenant = _make_tenant()
        GlobalWorkflowDefinition.unscoped.create(
            tenant_id=tenant.id,
            item_type="Requirement",
            preset="standard",
            workflow_json={},
        )

        client = Client()
        response = client.get("/health/")
        body = response.json()

        assert body["status"] == "warning"
        assert any("global workflow definition" in w for w in body["warnings"])

    def test_database_error_still_yields_503_and_no_workflow_check_crash(
        self, monkeypatch
    ) -> None:
        # A degraded DB check must short-circuit before the workflow check
        # even runs (it needs the DB) and must not itself raise.
        import reqogniloom.health as health_module

        def _boom():
            raise RuntimeError("db down")

        monkeypatch.setattr(health_module.connection, "ensure_connection", _boom)

        client = Client()
        response = client.get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "degraded"

    def test_database_error_detail_is_static_and_the_cause_is_logged(
        self, monkeypatch, caplog
    ) -> None:
        """#697 (CWE-209): ``/health/`` is reachable without authentication.

        A psycopg error's ``str()`` carries host, port, user and DSN fragments,
        so the probe's ``checks.database`` must be a static marker — the real
        cause belongs in the log. The probe decision (503 / degraded) is
        unchanged.
        """
        import reqogniloom.health as health_module

        sensitive = (
            "OperationalError: could not connect to server: "
            "host=db.internal user=reqogniloom_app password=***"
        )

        def _boom():
            raise RuntimeError(sensitive)

        monkeypatch.setattr(health_module.connection, "ensure_connection", _boom)

        client = Client()
        with caplog.at_level("WARNING"):
            response = client.get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "degraded"
        assert body["checks"]["database"] == "error"
        assert sensitive not in str(body)
        assert sensitive in caplog.text


@pytest.mark.django_db
class TestHealthMemoryProbe:
    """``/health/`` surfaces a broken memory/embedding backend (#911).

    The shipped defect: Honcho's embedding base URL pointed at an unreachable
    host, every memory write failed, and ``/health/`` still reported ``ok``.
    The public endpoint now runs the active backend's bounded ``health_check()``
    (the real embedding probe) and degrades on failure.
    """

    def _patch_backend(self, monkeypatch, backend) -> None:
        monkeypatch.setattr("memory.backends.get_memory_backend", lambda: backend)

    def test_healthy_memory_backend_reports_ok(self, monkeypatch) -> None:
        class _Backend:
            @staticmethod
            def health_check():
                return True, "reachable"

        self._patch_backend(monkeypatch, _Backend())

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["status"] == "ok"
        assert body["checks"]["memory_backend"] == "ok"

    def test_broken_memory_backend_degrades_without_leaking_detail(
        self, monkeypatch, caplog
    ) -> None:
        sensitive = (
            "HTTPConnectionPool(host=embed.invalid, port=11434): "
            "Max retries exceeded with url: /embeddings"
        )

        class _Backend:
            @staticmethod
            def health_check():
                return False, sensitive

        self._patch_backend(monkeypatch, _Backend())

        with caplog.at_level("WARNING"):
            response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "degraded"
        assert body["checks"]["memory_backend"] == "error"
        assert sensitive not in str(body)
        assert sensitive in caplog.text

    def test_memory_probe_exception_degrades_without_leaking_detail(
        self, monkeypatch, caplog
    ) -> None:
        sensitive = "OperationalError: host=embed.invalid user=mem"

        class _Backend:
            @staticmethod
            def health_check():
                raise RuntimeError(sensitive)

        self._patch_backend(monkeypatch, _Backend())

        with caplog.at_level("WARNING"):
            response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert body["status"] == "degraded"
        assert body["checks"]["memory_backend"] == "error"
        assert sensitive not in str(body)
        assert sensitive in caplog.text


@pytest.mark.django_db
def test_health_reports_csrf_cookie_configuration():
    client = Client()
    with override_settings(AUTH_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True):
        resp = client.get("/health/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["advisory"]["csrf_cookie_secure_matches_auth"] == "ok"
    # The "ok" case must not escalate the top-level status.
    assert body["status"] == "ok"
    assert not any("CSRF_COOKIE_SECURE" in w for w in body["warnings"])


@pytest.mark.django_db
def test_health_flags_csrf_cookie_mismatch():
    client = Client()
    with override_settings(AUTH_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=True):
        resp = client.get("/health/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["advisory"]["csrf_cookie_secure_matches_auth"] == "mismatch"
    # Final review: a mismatch must escalate via the same `warnings`
    # mechanism the workflow check uses, so monitoring that only watches the
    # top-level `status` sees it. http_status must stay 200 (warning, not
    # failure) so container/k8s probes are unaffected.
    assert body["status"] == "warning"
    assert any("CSRF_COOKIE_SECURE" in w for w in body["warnings"])


@pytest.mark.django_db
class TestHealthEmbeddingDimensions:
    """``/health/`` surfaces a pgvector/provider dimension mismatch (#1018/#1019).

    The physical ``vector(N)`` columns are fixed by the last migration that
    ran; the configured embedding provider's width is fixed at container start.
    When they disagree, embedding writes and semantic search are skipped
    *silently* (the write guard is best-effort by design) — the one symptom is
    an ``artifact.search`` that never returns semantic hits. The endpoint must
    surface that where a deployment is watched, without turning it into a
    ``503`` that would restart-loop an otherwise healthy stack.
    """

    @staticmethod
    def _healthy_memory_backend(monkeypatch) -> None:
        """Isolate this class from the independent ``memory_backend`` probe."""

        class _Backend:
            @staticmethod
            def health_check():
                return True, "reachable"

        monkeypatch.setattr("memory.backends.get_memory_backend", lambda: _Backend())

    def test_aligned_columns_report_ok_without_a_warning(self, monkeypatch) -> None:
        self._healthy_memory_backend(monkeypatch)
        # 384-dim mock, matching the migrated vector(384) columns.
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["advisory"]["embedding_dimensions"] == "ok"
        assert body["status"] != "degraded"
        assert not any("embedding" in w.lower() for w in body["warnings"])

    def test_provider_width_mismatch_is_a_warning_not_503(self, monkeypatch) -> None:
        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

        class _WideProvider:
            dimensions = 768

        monkeypatch.setattr(
            "llm_adapter.embedding_service.get_embedding_provider",
            lambda config=None: _WideProvider(),
        )

        response = Client().get("/health/")
        body = response.json()

        # Visible, but NOT degraded: a width mismatch disables semantic search
        # without making the service unhealthy, so probes must stay green.
        assert response.status_code == 200
        assert body["status"] == "warning"
        assert body["advisory"]["embedding_dimensions"] == "mismatch"
        assert any("embedding columns" in w for w in body["warnings"])
        # CWE-209: reachable without authentication — no DB detail leaks.
        assert "host=" not in str(body)

    def test_unknown_provider_skips_the_check_without_a_second_alarm(
        self, monkeypatch
    ) -> None:
        """An unknown provider has no width to compare against.

        ``llm_adapter.W002`` already reports the bad provider from
        ``manage.py check``; this endpoint must not raise a second, misleading
        embedding-dimension warning.
        """
        from llm_adapter.embedding_service import EmbeddingProviderConfig

        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setattr(
            "llm_adapter.embedding_service._read_config",
            lambda: EmbeddingProviderConfig(provider_name="not-a-real-provider"),
        )

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["advisory"]["embedding_dimensions"] == "ok"
        assert not any("embedding columns" in w for w in body["warnings"])
        assert body["status"] != "degraded"

    def test_check_is_skipped_when_the_database_is_down(self, monkeypatch) -> None:
        import reqogniloom.health as health_module

        def _boom():
            raise RuntimeError("db down")

        monkeypatch.setattr(health_module.connection, "ensure_connection", _boom)

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert "embedding_dimensions" not in body["advisory"]


@pytest.mark.django_db
class TestHealthLlmProviderEnv:
    """``/health/`` surfaces a provider-required env var that is unset (#1050).

    ``opencode_go`` is selected but ``LLM_OPENCODE_SESSION`` is not set. The
    endpoint answers every chat completion without the ``x-opencode-session``
    header with a permanent ``400 MissingSessionID``; the provider omits the
    header when the variable is unset, the resilience wrapper treats 4xx as
    permanent, and the only trace is a provider-side log line. The deployment
    looks healthy while every LLM call fails.

    ``llm_adapter.W003`` reports this from ``manage.py check`` — pull-based and
    manual. This is the watched surface. The precedent is the
    ``embedding_dimensions`` check above: a WARNING at HTTP 200, never
    ``degraded``/503, because a missing optional-provider variable does not make
    the container unable to serve.
    """

    @staticmethod
    def _healthy_memory_backend(monkeypatch) -> None:
        """Isolate this class from the independent ``memory_backend`` probe."""

        class _Backend:
            @staticmethod
            def health_check():
                return True, "reachable"

        monkeypatch.setattr("memory.backends.get_memory_backend", lambda: _Backend())

    @staticmethod
    def _opencode_go(monkeypatch, session: str | None) -> None:
        """Pin the active provider to ``opencode_go`` with/without a session."""
        from llm_adapter.providers import ProviderConfig

        monkeypatch.setattr(
            "llm_adapter.providers.resolve_provider_config",
            lambda: ProviderConfig(
                provider_name="opencode_go", opencode_session=session
            ),
        )
        # ``resolve_provider_config`` is imported lazily inside the health
        # helper, so the patch has to be visible as an attribute of the module
        # it is read from — which is what monkeypatch.setattr above does.

    def test_missing_session_is_reported_as_a_warning_not_503(self, monkeypatch) -> None:
        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        self._opencode_go(monkeypatch, session=None)

        response = Client().get("/health/")
        body = response.json()

        # Visible, but NOT degraded: one feature is dead, the service is not.
        assert response.status_code == 200
        assert body["status"] == "warning"
        assert body["advisory"]["llm_provider_env"] == "missing"
        assert any("LLM_OPENCODE_SESSION" in w for w in body["warnings"])
        # CWE-209: reachable without authentication. The variable NAME is safe to
        # expose; the session VALUE is a credential and must never appear.
        assert "LLM_OPENCODE_SESSION=" not in str(body)

    def test_present_session_reports_ok_without_a_warning(self, monkeypatch) -> None:
        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        self._opencode_go(monkeypatch, session="a-real-session-id")

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["advisory"]["llm_provider_env"] == "ok"
        assert not any("LLM_OPENCODE_SESSION" in w for w in body["warnings"])
        assert body["status"] != "degraded"

    def test_another_provider_never_reports_a_missing_session(self, monkeypatch) -> None:
        """``LLM_OPENCODE_SESSION`` is meaningless for every other provider, so
        its absence must not produce a warning on a default deployment."""
        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        monkeypatch.setenv("LLM_PROVIDER", "mock")
        monkeypatch.delenv("LLM_OPENCODE_SESSION", raising=False)

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert body["advisory"]["llm_provider_env"] == "ok"
        assert not any("LLM_OPENCODE_SESSION" in w for w in body["warnings"])

    def test_check_still_runs_when_the_database_is_down(self, monkeypatch) -> None:
        """Unlike the dimension check, this one reads no catalog — it must stay
        available when Postgres is unavailable, which is exactly when an
        operator is debugging."""
        import reqogniloom.health as health_module

        self._opencode_go(monkeypatch, session=None)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

        def _boom():
            raise RuntimeError("db down")

        monkeypatch.setattr(health_module.connection, "ensure_connection", _boom)

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 503
        assert body["advisory"]["llm_provider_env"] == "missing"
        assert any("LLM_OPENCODE_SESSION" in w for w in body["warnings"])

    def test_probe_exception_warns_without_crashing(self, monkeypatch) -> None:
        """A health endpoint must never 500 on its own check."""
        import reqogniloom.health as health_module

        self._healthy_memory_backend(monkeypatch)
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

        def _boom():
            raise RuntimeError("config service exploded")

        monkeypatch.setattr(health_module, "_missing_llm_required_env", _boom)

        response = Client().get("/health/")
        body = response.json()

        assert response.status_code == 200
        assert "provider-environment check failed" in body["warnings"]
        assert "exploded" not in str(body)


class TestProbeStatusFailClosed:
    """``_probe_status`` is the fail-closed backstop around the reused probes.

    It deliberately does not interpret the value: ``unknown``/``degraded`` pass
    through unchanged, and only an impossible return (a raising probe, or a row
    without ``status``) becomes ``down``. The public ``ok``/``degraded``/
    ``error`` vocabulary is applied later by ``_required_check_state``, so
    re-mapping here would erase the distinction the readiness payload reports.
    """

    @pytest.mark.parametrize("status", ["ok", "degraded", "unknown", "down"])
    def test_status_passes_through_unmapped(self, status: str) -> None:
        from reqogniloom.health import _probe_status

        assert _probe_status(lambda: {"name": "cache", "status": status}) == status

    def test_missing_status_key_is_fail_closed(self) -> None:
        from reqogniloom.health import _probe_status

        assert _probe_status(lambda: {"name": "cache"}) == "down"

    def test_probe_exception_is_down_and_never_crashes(self) -> None:
        from reqogniloom.health import _probe_status

        def _boom():
            raise RuntimeError("redis://svc:supersecret@cache.internal:6379/0")

        result = _probe_status(_boom)

        # Never raises (readiness must not crash on its own dependency probe)
        # and never returns the probe's message — the cause belongs to the log
        # (CWE-209), same contract as the required checks.
        assert result == "down"
        # The static marker is the whole answer: no fragment of the exception
        # may reach the (unauthenticated) readiness payload.
        assert "supersecret" not in result


@pytest.mark.django_db
def test_health_response_contains_memory_component(monkeypatch):
    """#2732: /health surfaces memory component with SLO + capabilities."""
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")

    class _Provider:
        dimensions = 384

    monkeypatch.setattr(
        "llm_adapter.embedding_service.get_embedding_provider",
        lambda config=None: _Provider(),
    )

    response = Client().get("/health/")
    body = response.json()

    assert "memory" in body
    assert isinstance(body["memory"], dict)
    assert "derivation_slo" in body["memory"]
    assert "capabilities" in body["memory"]
    slo = body["memory"]["derivation_slo"]
    assert "thresholds" in slo
    assert "breaches" in slo
