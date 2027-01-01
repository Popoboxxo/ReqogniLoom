"""
admin_ops — REST adapter for the system health dashboard (admin-only).

Drives ``GET /api/v1/admin/health/``: a single, fast, non-blocking snapshot
of the runtime infrastructure (database, redis, celery worker/beat, MCP
server, LLM provider config, memory embedding provider, memory backend,
optional qdrant vector backend) plus the most recent audit-log entries.

Design constraints:

* Admin-only — reuses the exact same RBAC pattern as
  :mod:`admin_ops.rest` (:class:`HasOperationPermission` with
  :attr:`Operation.WORKSPACE_CONFIG`, the only operation reserved to
  ``ROLE_ADMIN`` in the RBAC matrix).
* Every component check is wrapped so a single failing dependency never
  raises past the view — a broken Redis must not turn this into a 500,
  it must show up as one ``"down"`` row in the response.
* Every check uses short, explicit timeouts (socket/inspect timeouts of
  ~1s) for network-backed dependencies; the in-process embedding check
  avoids probing an unloaded model instead of blocking (see
  ``_check_memory_embedding``).
* ``celery_beat`` liveness is derived from a cache-backed heartbeat written
  by the beat scheduler process itself on every tick
  (``admin_ops.beat_scheduler.HeartbeatDatabaseScheduler``, see
  :mod:`admin_ops.celery_beat_heartbeat`). A fresh timestamp proves the beat
  scheduler loop is running; the web worker only *reads* it, so the check
  itself stays side-effect free. Since issue #2295 the heartbeat no longer
  travels through a worker queue, so queue depth cannot make a live beat look
  dead.
* The defensive 403 backstop answers with the one canonical error envelope
  (``rest_api.serializers.build_error_response``, GitHub #1081) — the same
  builder every other admin_ops adapter uses.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

from django.conf import settings
from django.db import connection
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from admin_ops.schema_serializers import SystemHealthResponseSerializer
from application.base import PermissionDeniedError
from audit.models import AuditEntry
from auth_tenancy.rest import AuthContextMixin, HasOperationPermission
from auth_tenancy.services import Operation
from rest_api.serializers import build_error_response, detect_lang

logger = logging.getLogger(__name__)

# Socket-level timeouts (seconds) for infra checks — this endpoint must
# stay fast even when a dependency is unreachable.
_CHECK_TIMEOUT_S = 1.0

# The LLM provider probe is the one check that makes a real, external
# model round-trip. ~1s is right for a local Redis PING but far too short
# for a completion call: a perfectly healthy provider would be reported as
# "down" on nearly every poll. It therefore gets its own, larger budget.
_LLM_PROBE_TIMEOUT_S = 8.0

# Issue #990: the network-backed memory/embedding probes get the configurable
# budget from settings (default 10s). The old hard 1s turned normal embedding
# latency into a red "AUSGEFALLEN" (e.g. `read timeout=1.0` against Ollama).
# `_CHECK_TIMEOUT_S` above stays 1s for the in-cluster Redis/Celery checks.
def _memory_probe_timeout_s() -> float:
    """The configurable timeout for external memory/embedding probes."""
    return float(getattr(settings, "HEALTH_PROBE_TIMEOUT_SECONDS", 10.0))

STATUS_OK = "ok"
STATUS_DEGRADED = "degraded"
STATUS_DOWN = "down"
STATUS_UNKNOWN = "unknown"

_RECENT_EVENTS_LIMIT = 20


# ---------------------------------------------------------------------------
# Component checks — each is independently try/except-guarded so one
# failing dependency cannot break the others or the response as a whole.
# ---------------------------------------------------------------------------


def _check_database() -> dict[str, str]:
    """Check PostgreSQL connectivity (mirrors reqogniloom.health.HealthView)."""
    try:
        connection.ensure_connection()
        return {"name": "database", "status": STATUS_OK, "detail": "connected"}
    except Exception as exc:  # noqa: BLE001 - any DB failure is a "down" row
        logger.warning("System health: database check failed - %s", exc)
        return {"name": "database", "status": STATUS_DOWN, "detail": str(exc)}


def _check_redis() -> dict[str, str]:
    """Check Redis (Celery broker) connectivity via a bounded PING."""
    try:
        import redis  # noqa: PLC0415 - lazy import, only needed here

        client = redis.Redis.from_url(
            settings.CELERY_BROKER_URL,
            socket_connect_timeout=_CHECK_TIMEOUT_S,
            socket_timeout=_CHECK_TIMEOUT_S,
        )
        client.ping()
        detail = "PING ok"
        status = STATUS_OK
        try:
            info = client.info("memory")
            used = int(info.get("used_memory", 0) or 0)
            maxmemory = int(info.get("maxmemory", 0) or 0)
            if maxmemory > 0:
                ratio = used / maxmemory
                detail = f"PING ok (memory {used}/{maxmemory}, {ratio:.0%})"
                if ratio >= 0.9:
                    status = STATUS_DEGRADED
                    detail += " — near maxmemory (OOM risk, see #2702)"
        except Exception:  # noqa: BLE001 - memory advisory must not fail health
            pass
        return {"name": "redis", "status": status, "detail": detail}
    except Exception as exc:  # noqa: BLE001 - unreachable/misconfigured redis
        logger.warning("System health: redis check failed - %s", exc)
        return {"name": "redis", "status": STATUS_DOWN, "detail": str(exc)}


def _check_celery_worker() -> dict[str, str]:
    """Check for at least one responding Celery worker via a bounded ping."""
    try:
        from reqogniloom.celery import app as celery_app  # noqa: PLC0415 - avoids circular import

        replies = celery_app.control.inspect(timeout=_CHECK_TIMEOUT_S).ping()
        if not replies:
            return {
                "name": "celery_worker",
                "status": STATUS_DOWN,
                "detail": "no worker responded",
            }
        return {
            "name": "celery_worker",
            "status": STATUS_OK,
            "detail": f"{len(replies)} worker(s) responding",
        }
    except Exception as exc:  # noqa: BLE001 - broker unreachable, etc.
        logger.warning("System health: celery worker check failed - %s", exc)
        return {"name": "celery_worker", "status": STATUS_DOWN, "detail": str(exc)}


def _check_celery_beat() -> dict[str, str]:
    """Check beat liveness via the cache-backed heartbeat.

    The beat scheduler process writes the current epoch timestamp into the
    shared cache on every tick (``admin_ops.beat_scheduler``, issue #2295).
    This function only reads that value back and classifies its age.

    Because the writer is the scheduler loop itself, a fresh heartbeat proves
    the beat process is running its loop — nothing else, and deliberately so:
    worker liveness is a separate check (:func:`_check_celery_worker`, over the
    non-queue-bound control channel), so an operator can still tell a dead
    worker apart from a dead beat. The previous writer was a scheduled task,
    which made this check depend on a worker draining a task queue — a bulk
    backlog then reported a healthy beat as ``unknown``.

    Status semantics:

    * ``ok``      — a heartbeat exists and its age is within
      :data:`admin_ops.celery_beat_heartbeat.HEARTBEAT_STALE_AFTER_SECONDS`.
    * ``down``    — a heartbeat exists but is older than that threshold.
    * ``unknown`` — no heartbeat has ever been recorded (beat has not started
      since deploy) or the cache could not be read.

    The check is read-only and never raises past this function.
    """
    try:
        # The import and constant reads live inside the guard too: an import
        # failure (e.g. a broken/partial deployment) must degrade to ``unknown``
        # like any other failure, not escape past this function's contract.
        from admin_ops import celery_beat_heartbeat as heartbeat

        interval = heartbeat.HEARTBEAT_INTERVAL_SECONDS
        timestamp = heartbeat.read_heartbeat_timestamp()
    except Exception as exc:  # noqa: BLE001 - import/cache unreachable/misconfigured
        logger.warning("System health: celery beat heartbeat check failed - %s", exc)
        return {
            "name": "celery_beat",
            "status": STATUS_UNKNOWN,
            "detail": f"heartbeat unreadable: {exc}",
        }

    if timestamp is None:
        return {
            "name": "celery_beat",
            "status": STATUS_UNKNOWN,
            "detail": (
                "no heartbeat recorded - beat has not started since deploy "
                f"(expected every {interval}s)"
            ),
        }

    age = time.time() - timestamp
    if age <= heartbeat.HEARTBEAT_STALE_AFTER_SECONDS:
        return {
            "name": "celery_beat",
            "status": STATUS_OK,
            "detail": f"heartbeat {age:.1f}s old (interval {interval}s)",
        }
    return {
        "name": "celery_beat",
        "status": STATUS_DOWN,
        "detail": (
            f"heartbeat stale: last seen {age:.1f}s ago, "
            f"threshold {heartbeat.HEARTBEAT_STALE_AFTER_SECONDS}s"
        ),
    }


def _check_mcp_server() -> dict[str, str]:
    """Check that the MCP tool registry loads and exposes tools.

    Uses the same group-loading path as the real dispatcher
    (:meth:`ToolRegistry._ensure_groups`) but only reads tool schemas —
    no API-key auth is required for this in-process introspection.
    """
    try:
        from mcp_server.tool_registry import ToolRegistry  # noqa: PLC0415

        registry = ToolRegistry()
        registry._ensure_groups()  # noqa: SLF001 - intentional internal use for health check
        seen_group_ids: set[int] = set()
        tool_count = 0
        for group in registry._groups.values():  # noqa: SLF001
            if id(group) in seen_group_ids:
                continue
            seen_group_ids.add(id(group))
            tool_count += len(group.get_tool_schemas())
        if tool_count == 0:
            return {
                "name": "mcp_server",
                "status": STATUS_DOWN,
                "detail": "no tools registered",
            }
        return {
            "name": "mcp_server",
            "status": STATUS_OK,
            "detail": f"{len(seen_group_ids)} tool group(s), {tool_count} tool(s) registered",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("System health: MCP server check failed - %s", exc)
        return {"name": "mcp_server", "status": STATUS_DOWN, "detail": str(exc)}


def _llm_db_override_detail() -> str:
    """Return a readable #276 note when the stored row overrides the environment.

    Issue #276: this check used to read ``settings.LLM_PROVIDER`` (i.e. the
    environment) only, so the dashboard reported ``provider=mock (no external
    calls)`` — green — while the tenant's stored row really used a real
    provider. Here the *effective* configuration is probed and, when it comes
    from the database and disagrees with the environment, both values are shown.

    Returns:
        ``"; database settings override provider: LLM_PROVIDER='a' is "
        "overridden by the stored value 'b'"`` or ``""`` when nothing is
        overridden. Never raises: a health check must not fail on its advisory
        half.
    """
    try:
        from persistence.tenancy import TenantContext  # noqa: PLC0415

        if not TenantContext.is_set():
            return ""

        from llm_adapter.config_precedence import (  # noqa: PLC0415
            describe_mismatches,
            env_override_mismatches,
            is_operator_configured,
        )
        from llm_adapter.providers import resolve_env_provider_config  # noqa: PLC0415
        from persistence.models import LlmSettings  # noqa: PLC0415

        row = LlmSettings.objects.first()
        if not is_operator_configured(row):
            return ""
        mismatches = env_override_mismatches(resolve_env_provider_config(), row)
        if not mismatches:
            return ""
        return "; database settings override " + describe_mismatches(mismatches)
    except Exception as exc:  # noqa: BLE001 - advisory only
        logger.debug("System health: LLM override detail unavailable - %s", exc)
        return ""


def _probe_provider_config() -> Any:
    """Return the *effective* provider configuration for the health probe.

    Combines the Django settings layer (``settings.LLM_*``), the environment
    spellings the adapter accepts (``LLM_MODEL_NAME``/``LLM_MODEL``,
    ``LLM_API_BASE_URL``/``LLM_BASE_URL``, issue #276) and the active tenant's
    stored row via the adapter's own ``_apply_db_settings`` — the probe must
    exercise what real traffic uses, not a second interpretation of it.
    """
    from llm_adapter.providers import (  # noqa: PLC0415
        ProviderConfig,
        _apply_db_settings,
        resolve_env_provider_config,
    )

    env_cfg = resolve_env_provider_config()
    cfg = ProviderConfig(
        provider_name=settings.LLM_PROVIDER or env_cfg.provider_name,
        timeout=_LLM_PROBE_TIMEOUT_S,
        api_key=settings.LLM_API_KEY or env_cfg.api_key,
        api_base_url=env_cfg.api_base_url or settings.LLM_BASE_URL or None,
        model_name=env_cfg.model_name or settings.LLM_MODEL,
        # #1050: without this the probe built a *different* config than the
        # request path and would report a healthy deployment as DOWN
        # whenever the variable WAS set — the mirror image of the bug this
        # check exists for.
        opencode_session=(os.environ.get("LLM_OPENCODE_SESSION") or "").strip()
        or None,
    )
    return _apply_db_settings(cfg)


def _check_llm_provider() -> dict[str, str]:
    """Check the LLM provider with a real, timeout-bounded probe call.

    Beyond confirming an API key string is non-empty, this sends the
    shortest possible prompt through ``LlmCapabilityInterface.complete()``
    (REQ-L2-AI-002) — the same free-form completion capability every real
    provider already exposes. A misconfigured or expired API key, or an
    unreachable provider, now shows up as STATUS_DOWN with the real error
    instead of a false STATUS_OK.

    Regression context (systemaudit 2026-09-02, R5/R7): a live audit found
    /health/ reported ``llm_provider: ok`` throughout an entire session
    while every real LLM call was actually failing with 401 — the old check
    only verified that ``LLM_API_KEY`` was a non-empty string.

    Two deliberate deviations from the normal call path (final review):

    * ``_LLM_PROBE_TIMEOUT_S`` instead of ``_CHECK_TIMEOUT_S`` — see the
      constant's comment; 1s would make this probe report false negatives.
    * The probe does **not** run through
      ``llm_adapter.resilient_transport.resilient_call``. That transport
      books failures against a circuit breaker keyed per provider *class*
      (``llm:<provider_name>``) — the very same breaker real traffic
      (decompose, validate, …) uses. A health probe that keeps failing
      would trip that shared breaker Open and start fast-failing production
      calls, i.e. the monitoring would cause the outage it reports. The
      probe therefore neutralises the provider instance's ``_resilient``
      hook for this one call: single attempt, no retries, no breaker
      bookkeeping. The timeout is still enforced — every provider's
      ``_chat`` passes its effective timeout straight to the SDK client.

    Issue #276 (2026-12-04 recurrence): the probe now uses the *effective*
    configuration (``_probe_provider_config`` — Django settings + the adapter's
    env aliases + the active tenant's stored row through the adapter's own
    ``_apply_db_settings``) instead of ``settings.LLM_PROVIDER`` alone. Before
    that, a tenant whose stored row named a real provider was reported as
    ``provider=mock (no external calls)``: green, and blind to the provider the
    product actually used. When the stored row overrides a different environment
    value, both are appended to the detail by ``_llm_db_override_detail``.
    """
    # H-178 (#2518): config resolution touches Django settings, the
    # environment and the tenant's stored row, so it can raise like any other
    # backend dependency. It lives inside its own guard because this module's
    # contract is that a failing check becomes one "down" row, never a 500
    # that blanks the whole snapshot.
    try:
        cfg = _probe_provider_config()
    except Exception as exc:  # noqa: BLE001 - any failure is a "down" row
        logger.warning(
            "System health: LLM provider config resolution failed - %s", exc
        )
        return {
            "name": "llm_provider",
            "status": STATUS_DOWN,
            "detail": f"provider configuration unavailable: {exc}",
        }
    provider = cfg.provider_name
    # Issue #276: when the stored row (or anything else) makes the effective
    # configuration differ from what the environment asked for, say so with
    # both values. The dashboard must not show a green "mock" row while the
    # tenant really talks to a real provider.
    override_note = _llm_db_override_detail()

    if provider == "mock":
        return {
            "name": "llm_provider",
            "status": STATUS_OK,
            "detail": "provider=mock (no external calls)" + override_note,
        }
    if not cfg.api_key:
        return {
            "name": "llm_provider",
            "status": STATUS_DEGRADED,
            "detail": (
                f"provider={provider}, but LLM_API_KEY is not set"
                + override_note
            ),
        }
    # GitHub #1050: ``opencode_go`` additionally REQUIRES
    # LLM_OPENCODE_SESSION — the Zen-Go endpoint answers every chat completion
    # without the ``x-opencode-session`` header with ``400 MissingSessionID``.
    # Checked before the probe for two reasons: the outcome is already certain,
    # so a probe would only burn _LLM_PROBE_TIMEOUT_S per poll to rediscover it,
    # and a "down" row carrying the raw driver text is far less actionable than
    # one naming the variable. DEGRADED, matching the LLM_API_KEY branch: the
    # deployment may still be serving every non-LLM request successfully.
    #
    # Read from ``os.environ``, not ``settings``, because that is where the
    # variable lives: it is deliberately not a Django setting
    # (``reqogniloom.settings`` never declared it), and
    # ``llm_adapter.providers._read_env_config`` reads it the same way.
    if provider == "opencode_go" and not (cfg.opencode_session or "").strip():
        return {
            "name": "llm_provider",
            "status": STATUS_DEGRADED,
            "detail": (
                "provider=opencode_go, but LLM_OPENCODE_SESSION is not set — "
                "every LLM call fails with 400 MissingSessionID (#1050)"
                + override_note
            ),
        }
    try:
        from llm_adapter.providers import get_provider  # noqa: PLC0415

        probe_provider = get_provider(cfg)
        # Bypass resilient_call/PolicyEngine for this instance only — see the
        # docstring: the shared per-provider-class breaker must not be moved
        # by health traffic.
        probe_provider._resilient = (  # noqa: SLF001 - deliberate, see docstring
            lambda call, timeout_seconds=None: call()
        )
        probe_provider.complete(
            "ping", purpose="health_check", timeout=_LLM_PROBE_TIMEOUT_S
        )
    except Exception as exc:  # noqa: BLE001 - any probe failure is a "down" row
        logger.warning("System health: LLM provider probe failed - %s", exc)
        return {
            "name": "llm_provider",
            "status": STATUS_DOWN,
            "detail": str(exc) + override_note,
        }
    detail = f"provider={provider}, probe call succeeded"
    if cfg.model_name:
        detail += f" (model={cfg.model_name})"
    return {
        "name": "llm_provider",
        "status": STATUS_OK,
        "detail": detail + override_note,
    }


def _check_memory_embedding() -> dict[str, Any]:
    """Check the configured EmbeddingProvider by embedding a short string.

    Uses the normal effective config — ``_read_config()``, i.e. the
    ``SystemMemorySettings`` DB override overlaid on the env vars, matching
    what ``get_embedding_provider()`` resolves at real call sites and what
    the sibling ``_check_memory_backend`` already does — but overrides
    ``timeout`` to the configurable ``HEALTH_PROBE_TIMEOUT`` (default 10s,
    issue #990). This bounds *network-backed* providers (``ollama``,
    ``openai``) to a realistic budget instead of the old hard 1s. The default
    in-process ``sentence-transformers``
    provider ignores ``config.timeout`` entirely -- its ``encode()`` call is
    local/CPU-bound, not network I/O, so there is nothing to time out; a cold
    model load or a slow CPU can still take longer than ~1s for that provider.

    Special case: the in-process sentence-transformers provider's model is a
    lazy class-level singleton (see SentenceTransformersEmbeddingProvider).
    If it has not been loaded yet by real usage, this check deliberately
    does NOT trigger a cold load — that can take 20-30s (dominated by the
    torch/sentence_transformers import + model construction), which would
    race this dashboard's own frontend request timeout and could blank out
    every OTHER row on the dashboard too. It reports "unknown" instead, in
    keeping with this dashboard's principle of preferring a truthful
    "unknown" over performing expensive, unwanted work.

    The model cache is keyed by model name (I-2 fix): ``_model`` can be
    non-``None`` while loaded under a DIFFERENT name than what the resolved
    config (env, possibly overlaid by a ``SystemMemorySettings.
    embedding_model_name`` override) would actually request. So the guard
    must also skip when the loaded name doesn't match the name this call
    would use — otherwise an override to a not-yet-loaded model name would
    still slip past the guard and trigger the exact cold load this check
    exists to avoid.
    """
    try:
        import dataclasses

        from llm_adapter.embedding_service import (  # noqa: PLC0415
            SentenceTransformersEmbeddingProvider,
            _read_config,
            get_embedding_provider,
        )

        cfg = dataclasses.replace(_read_config(), timeout=_memory_probe_timeout_s())
        provider = get_embedding_provider(cfg)

        if isinstance(provider, SentenceTransformersEmbeddingProvider):
            resolved_model_name = provider._model_name  # noqa: SLF001 - same class, health-check internal use
            if (
                SentenceTransformersEmbeddingProvider._model is None
                or SentenceTransformersEmbeddingProvider._loaded_model_name != resolved_model_name
            ):
                return {
                    "name": "memory_embedding",
                    "status": STATUS_UNKNOWN,
                    "provider_available": None,
                    "detail": (
                        "in-process sentence-transformers model not yet loaded "
                        "under the currently-configured model name in this "
                        "worker process; skipped to avoid a slow cold load "
                        "(will report ok/down once loaded by real usage)"
                    ),
                }

        vector = provider.embed("ping")
        if vector is None:
            return {
                "name": "memory_embedding",
                "status": STATUS_DOWN,
                "provider_available": False,
                "detail": "embed() returned no vector",
            }
        if len(vector) != provider.dimensions:
            return {
                "name": "memory_embedding",
                "status": STATUS_DEGRADED,
                "provider_available": True,
                "provider_dimensions": len(vector),
                "detail": f"expected {provider.dimensions} dims, got {len(vector)}",
            }
        # GitHub #2210: a working provider says nothing about the STORAGE. The
        # QS deployment had a healthy 768-dim provider next to vector(384)
        # columns, so every write and every semantic query failed while this
        # row stayed green. Compare the produced width with the actual
        # pgvector column widths before declaring the component healthy.
        drift = _embedding_column_drift(len(vector))
        if drift:
            return {
                "name": "memory_embedding",
                "status": STATUS_DOWN,
                "detail": (
                    f"{provider.dimensions}-dim vector returned, but the storage "
                    f"columns have a different width: {drift}. Every embedding "
                    "write and semantic query is rejected until the columns are "
                    "aligned (admin action or `manage.py "
                    "align_embedding_dimensions`) and the vectors regenerated "
                    "(`manage.py backfill_embeddings`) (#2210)"
                ),
                "provider_available": True,
                "provider_dimensions": len(vector),
                "drift": drift,
            }
        return {
            "name": "memory_embedding",
            "status": STATUS_OK,
            "detail": f"{provider.dimensions}-dim vector returned; matches every embedding column",
            "provider_available": True,
            "provider_dimensions": len(vector),
        }
    except Exception as exc:  # noqa: BLE001 - provider unreachable/misconfigured
        logger.warning("System health: memory embedding check failed - %s", exc)
        return {
            "name": "memory_embedding",
            "status": STATUS_DOWN,
            "provider_available": False,
            "detail": str(exc),
        }


def _embedding_column_drift(expected_dimensions: int) -> str:
    """Return a human-readable drift summary, or ``""`` when storage matches.

    Cheap, catalog-only and fully guarded: a failure to introspect must not turn
    the provider row into an exception, and "cannot tell" is deliberately NOT a
    drift (the dedicated ``embedding_state`` row reports ``unknown`` then).
    """
    try:
        from admin_ops.embedding_status import db_column_dimensions  # noqa: PLC0415

        mismatches = [
            f"{column['label']} is {column['db_type'] or 'absent'}"
            for column in db_column_dimensions()
            if column["db_dimensions"] != expected_dimensions
        ]
    except Exception as exc:  # noqa: BLE001 - advisory cross-check only
        logger.debug("System health: embedding column cross-check skipped - %s", exc)
        return ""
    return ", ".join(mismatches)


def _check_embedding_state(provider_row: dict[str, Any] | None = None) -> dict[str, Any]:
    """``embedding_state`` row — provider vs. configured width vs. real columns.

    GitHub #2210. ``_check_memory_embedding`` answers "does the provider
    work?"; this row answers "can the storage accept what it produces, and how
    much of the corpus is actually embedded?". Reports, per embedding model, the
    physical ``vector(N)`` width, the configured width
    (``EMBEDDING_VECTOR_DIMENSIONS``), the provider's native width and the
    NULL-embedding backlog.

    ``provider_row`` is the sibling ``_check_memory_embedding`` result. Passing
    it lets this row reuse that single probe instead of issuing a second
    network call, so an unreachable provider degrades *both* rows rather than
    leaving this one green next to a red provider probe.

    Status mapping (see ``admin_ops.embedding_status``): drift is ``down`` — the
    feature is broken even though the provider may be healthy; a missing column
    is ``down``; an unreachable provider is ``degraded``; no columns at all is
    ``unknown``. Row counts are tenant-scoped, matching every other admin view.
    """
    probe: tuple[bool | None, int | None, str | None] | None = None
    if provider_row is not None:
        available = provider_row.get("provider_available")
        if available is not None:
            probe = (
                bool(available),
                provider_row.get("provider_dimensions"),
                None if available else str(provider_row.get("detail", "")),
            )
    try:
        from admin_ops.embedding_status import collect_embedding_status  # noqa: PLC0415

        data = collect_embedding_status(scoped_counts=True, provider_probe=probe)
    except Exception as exc:  # noqa: BLE001 - never break the snapshot
        logger.warning("System health: embedding state check failed - %s", exc)
        return {
            "name": "embedding_state",
            "status": STATUS_UNKNOWN,
            "detail": f"embedding state unavailable: {exc}",
            "state": "unknown",
        }
    return {
        "name": "embedding_state",
        "status": data["status"],
        "detail": data["detail"],
        "state": data["state"],
        "provider": data["provider"],
        "provider_dimensions": data["provider_dimensions"],
        "configured_dimensions": data["configured_dimensions"],
        "columns": data["columns"],
        "missing_columns": data["missing_columns"],
        "mismatched_columns": data["mismatched_columns"],
        "counts_scope": data["counts_scope"],
        "rows_total": data["rows_total"],
        "rows_embedded": data["rows_embedded"],
        "rows_null": data["rows_null"],
    }


def _check_memory_backend() -> dict[str, str]:
    """Check the configured MemoryBackend via its own health probe.

    Status mapping (ADR-020 §4): the optional ``qdrant`` backend is NEVER
    reported as ``down``. A configured-but-unreachable Qdrant is ``degraded``
    -- visible in the snapshot, but never fatal, because it is not a mandatory
    dependency and pgvector remains the source of truth.

    Issue #1824: a backend that publishes the three-way ``health_state()``
    (Honcho) maps ``ok -> ok``, ``degraded -> degraded`` (reachable API, but
    e.g. no embedding endpoint: reads work, writes do not) and anything else
    to ``down``. Before this, such a deployment reported ``down`` here while
    its reads kept succeeding. The method is looked up on the CLASS so the
    existing ``MagicMock(spec=...)`` doubles below keep using ``health_check()``.
    Every other backend keeps the historical ``ok``/``down`` mapping unchanged.
    """
    try:
        from memory.backends import get_memory_backend  # noqa: PLC0415
        from memory.qdrant_backend import QdrantMemoryBackend  # noqa: PLC0415

        backend = get_memory_backend()
        if not isinstance(backend, QdrantMemoryBackend):
            state_probe = getattr(type(backend), "health_state", None)
            if callable(state_probe):
                memory_state, memory_detail = backend.health_state()
                return {
                    "name": "memory_backend",
                    "status": {
                        "ok": STATUS_OK,
                        "degraded": STATUS_DEGRADED,
                    }.get(memory_state, STATUS_DOWN),
                    "detail": memory_detail,
                }

        ok, detail = backend.health_check()
        if isinstance(backend, QdrantMemoryBackend):
            # ADR-020 §4: degraded, never down (see docstring). ``health()``
            # defines ``degraded = not ok`` for qdrant, so ``ok -> ok`` and
            # ``not ok -> degraded`` is exactly the required mapping and saves
            # a second, duplicate network probe.
            status_value = STATUS_OK if ok else STATUS_DEGRADED
        else:
            status_value = STATUS_OK if ok else STATUS_DOWN
        return {
            "name": "memory_backend",
            "status": status_value,
            "detail": detail,
        }
    except Exception as exc:  # noqa: BLE001 - backend unreachable/misconfigured
        logger.warning("System health: memory backend check failed - %s", exc)
        return {"name": "memory_backend", "status": STATUS_DOWN, "detail": str(exc)}


def _check_qdrant() -> dict[str, str]:
    """Check the optional Qdrant vector backend (ADR-020), never fatally.

    Qdrant is an OPTIONAL second vector backend: pgvector stays the source of
    truth and the system keeps working without Qdrant. The row therefore
    follows a deliberately asymmetric status contract:

    * **not configured** (the *effective* base URL resolves to empty) ->
      ``unknown`` with a ``not_configured`` detail. Nothing was probed, so
      ``ok`` would claim a capability that was never checked and ``down``
      would imply a mandatory dependency outage -- both are wrong.
    * **configured and reachable** -> ``ok``.
    * **configured but unreachable / timed out / errored** -> ``degraded``
      (ADR-020 §4). The outage stays visible -- never silently swallowed --
      but is NEVER ``down``: Qdrant is not a mandatory dependency and must not
      turn ``/health/ready`` red (``reqogniloom.health._REQUIRED_CHECK_NAMES``).

    The configured/not-configured gate is the EFFECTIVE configuration
    (:func:`memory.qdrant_backend.resolve_effective_qdrant_config`, i.e. the
    ``SystemMemorySettings`` ``backend_options["qdrant"]`` override overlaid on
    the env -- exactly what ``QdrantMemoryBackend`` itself talks to), NOT the
    env-only ``persistence.qdrant_config.is_qdrant_configured()``. A Qdrant
    configured solely via the admin ``backend_options["qdrant"]["base_url"]``
    override therefore gets probed
    instead of being reported ``not_configured`` while the backend is actually
    using Qdrant (B1, split-brain fix).

    Reuses the backend's raw-REST probe
    (:meth:`~memory.qdrant_backend.QdrantMemoryBackend._http_health_probe`) so
    this check and the backend agree on the ``/collections`` endpoint and the
    ``api-key`` header, and ``qdrant_client`` is never imported here (the
    backend imports it lazily). The probe budget is
    :func:`_memory_probe_timeout_s` (issue #990) -- the same configurable
    budget the other external memory probes use.
    """
    try:
        from memory.qdrant_backend import (  # noqa: PLC0415
            resolve_effective_qdrant_config,
        )

        config = resolve_effective_qdrant_config()
    except Exception as exc:  # noqa: BLE001 - config resolution must never raise
        logger.warning("System health: qdrant config resolution failed - %s", exc)
        return {
            "name": "qdrant",
            "status": STATUS_UNKNOWN,
            "detail": f"qdrant config unavailable: {type(exc).__name__}",
        }

    if not config.base_url:
        return {
            "name": "qdrant",
            "status": STATUS_UNKNOWN,
            "detail": "not_configured",
        }

    try:
        import dataclasses

        from memory.qdrant_backend import QdrantMemoryBackend  # noqa: PLC0415

        probe_config = dataclasses.replace(
            config, timeout=_memory_probe_timeout_s()
        )
        reachable, detail = QdrantMemoryBackend._http_health_probe(  # noqa: SLF001
            probe_config
        )
    except Exception as exc:  # noqa: BLE001 - any probe failure is DEGRADED, never down
        logger.warning("System health: qdrant probe failed - %s", exc)
        return {
            "name": "qdrant",
            "status": STATUS_DEGRADED,
            "detail": f"qdrant probe error: {type(exc).__name__}",
        }

    return {
        "name": "qdrant",
        "status": STATUS_OK if reachable else STATUS_DEGRADED,
        "detail": detail,
    }


def _derivation_status_field(data: dict[str, Any]) -> str:
    """Coerce the memory envelope's ``derivation_status`` into the shared enum.

    The sibling capability flags above are coerced with ``bool()`` for exactly
    this reason: the admin row must never forward a value outside the
    documented vocabulary. A rogue or future-version payload reads as
    ``unknown`` ("cannot tell") here rather than as an unverified capability
    claim, so the dashboard's derivation column stays machine-interpretable
    against ``memory.backends.VALID_DERIVATION_STATUSES``.
    """
    from memory.backends import VALID_DERIVATION_STATUSES  # noqa: PLC0415

    raw = data.get("derivation_status", "unknown")
    return raw if raw in VALID_DERIVATION_STATUSES else "unknown"


def _check_memory() -> dict[str, Any]:
    """RFC #1002 PR B/F6 ``memory`` component.

    Shape: ``{backend, ok, detail, degraded, digest_available, ask_available,
    derivation_status}``.

    Uses the same cached helper (``memory.health.health_view``) that every REST
    and MCP memory response uses, so this row and the per-response ``degraded``
    flag can never disagree. ``status`` is derived from ``ok``/``degraded`` so
    the component still fits the dashboard's ``ok/degraded/down`` vocabulary.
    ``digest_available`` and ``ask_available`` are optional capability flags and
    degrade to ``False`` when the probe payload omits them, so a partial/older
    payload can never 500 the health snapshot. ``derivation_status`` (AP-B5.1,
    #1155) is the scope-less capability answer (``unsupported``/``unknown``)
    and defaults to ``unknown`` when the payload omits it -- the per-scope
    derivation truth lives on the digest surface, not in this row.
    """
    try:
        from memory.health import health_view  # noqa: PLC0415

        data = health_view()
        if data["ok"] and not data["degraded"]:
            status_value = STATUS_OK
        elif data["ok"]:
            status_value = STATUS_DEGRADED
        else:
            status_value = STATUS_DOWN
        return {
            "name": "memory",
            "status": status_value,
            "detail": data["detail"],
            "backend": data["backend"],
            "ok": data["ok"],
            "degraded": data["degraded"],
            "digest_available": bool(data.get("digest_available", False)),
            "ask_available": bool(data.get("ask_available", False)),
            "derivation_status": _derivation_status_field(data),
        }
    except Exception as exc:  # noqa: BLE001 - never let the row break the snapshot
        logger.warning("System health: memory check failed - %s", exc)
        return {
            "name": "memory",
            "status": STATUS_DOWN,
            "detail": str(exc),
            "backend": "unknown",
            "ok": False,
            "degraded": True,
            "digest_available": False,
            "ask_available": False,
            "derivation_status": "unknown",
        }


def _recent_audit_events(limit: int = _RECENT_EVENTS_LIMIT) -> list[dict[str, Any]]:
    """Return the most recent audit-log entries, newest first.

    ``AuditEntry`` is a :class:`TenantScopedModel`; the default manager is
    already scoped to the current request's tenant via the standard
    tenant-context middleware, matching how every other admin view reads
    tenant-scoped data.
    """
    rows = AuditEntry.objects.order_by("-timestamp")[:limit]
    return [
        {
            "id": str(row.id),
            "actor": row.actor,
            "actor_type": row.actor_type,
            "op": row.op,
            "entity_type": row.entity_type,
            "entity_id": str(row.entity_id),
            "source": row.source,
            "change_reason": row.change_reason or "",
            "timestamp": row.timestamp.isoformat() if row.timestamp else None,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# SystemHealthView
# ---------------------------------------------------------------------------


class SystemHealthView(AuthContextMixin, APIView):
    """``GET /api/v1/admin/health/`` — admin-only system health snapshot.

    Permissions:
        :class:`HasOperationPermission` with ``Operation.WORKSPACE_CONFIG``
        — the same admin-only RBAC gate used by
        :class:`admin_ops.rest.BackupListCreateView`.

    Returns 200::

        {
          "components": [
            {"name": "database", "status": "ok", "detail": "..."},
            {"name": "redis", "status": "ok", "detail": "..."},
            {"name": "celery_worker", "status": "ok", "detail": "..."},
            {"name": "celery_beat", "status": "ok", "detail": "..."},
            {"name": "mcp_server", "status": "ok", "detail": "..."},
            {"name": "llm_provider", "status": "ok", "detail": "..."},
            {"name": "memory_embedding", "status": "ok", "detail": "..."},
            {"name": "embedding_state", "status": "ok", "detail": "...",
             "state": "ok", "provider_dimensions": 768,
             "configured_dimensions": 768, "columns": [...],
             "rows_total": 10, "rows_embedded": 8, "rows_null": 2},
            {"name": "memory_backend", "status": "ok", "detail": "..."},
            {"name": "memory", "status": "ok", "detail": "...",
             "backend": "pgvector", "ok": true, "degraded": false},
            {"name": "qdrant", "status": "unknown", "detail": "not_configured"}
          ],
          "recent_events": [ {...AuditEntry...}, ... ]
        }

    ``status`` is one of ``ok`` / ``degraded`` / ``down`` / ``unknown``.

    GitHub #2210: the ``memory_embedding`` row is no longer green when the
    provider works but the pgvector columns cannot hold its output, and
    ``embedding_state`` publishes the full provider-vs-storage contract per
    embedding model (including the NULL-embedding backlog).
    """

    permission_classes = [HasOperationPermission]
    required_operation = Operation.WORKSPACE_CONFIG

    @extend_schema(responses=SystemHealthResponseSerializer)
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Run all component checks and return the aggregated snapshot."""
        # DRF's HasOperationPermission already enforces the admin gate before
        # dispatch() reaches here; this call is a defensive backstop matching
        # the pattern used by the other admin_ops views.
        try:
            self._auth_context(request)
        except PermissionDeniedError as exc:
            # GitHub #1081: this was the last flat
            # ``{"error": "PERMISSION_DENIED", ...}`` body in admin_ops. The
            # health dashboard is polled by the very frontend that branches on
            # ``body.error.code``, so a string ``error`` here meant the 403 was
            # silently unreadable. Same builder, same shape as every other
            # admin_ops adapter (see ``admin_ops.theme_rest._err``).
            return Response(
                build_error_response(
                    "PERMISSION_DENIED", detect_lang(request), message=str(exc)
                ),
                status=status.HTTP_403_FORBIDDEN,
            )

        memory_embedding = _check_memory_embedding()
        components = [
            _check_database(),
            _check_redis(),
            _check_celery_worker(),
            _check_celery_beat(),
            _check_mcp_server(),
            _check_llm_provider(),
            memory_embedding,
            _check_embedding_state(memory_embedding),
            _check_memory_backend(),
            _check_memory(),
            _check_qdrant(),
        ]
        return Response(
            {
                "components": components,
                "recent_events": _recent_audit_events(),
            }
        )


__all__ = ["SystemHealthView"]
