"""Health check endpoints for container readiness and liveness probes.

COMP-RA-006 HealthEndpoint — implements the split contract of ADR-010:

* ``GET /health/live``  — liveness: the process can serve HTTP. **Always 200**,
  never touches a dependency, so a dependency outage cannot restart-loop the
  container (restart-safety, REQ-L1-032).
* ``GET /health/ready`` — readiness: **fail-closed** (503) when any mandatory
  dependency is unhealthy. Mandatory: ``database``, ``memory_backend``,
  ``cache`` (Redis), ``celery_worker``, ``celery_beat``. The one exception is
  the OPTIONAL Qdrant memory backend (ADR-020 §4): when ``MEMORY_BACKEND=qdrant``
  is configured but unreachable, ``memory_backend`` is reported as ``degraded``
  and readiness stays 200 — pgvector remains the source of truth, so an
  opt-in backend outage must never turn the container unhealthy.
* ``GET /health/``      — deprecated alias for ``/health/ready`` (carries the
  ``Deprecation``/``Sunset`` headers) so the existing compose probe
  (``deploy/docker-compose.yml``) goes red on a mandatory dependency outage.

Advisory signals (``llm_provider_env``, ``embedding_dimensions``,
``embedding_model_consistency``, ``embedding_model_drift`` (``?verbose=1`` only;
per-table counts — corpus-wide when ``HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE``
is on and the definer helper is callable (issue #1959), otherwise ``unknown``
when the connecting role cannot see past RLS),
``qdrant_api_key`` / ``qdrant_api_key_missing`` (the two advisory KEYS are
``?verbose=1`` only, so an anonymous caller is not handed the store's security
posture; the matching ``memory.W003`` warning TEXT stays unconditional because
it is the operator signal a plain ``/health/`` poll must carry — that trade-off
is deliberate, see ``_collect_advisory``), ``qdrant_artifact_points`` /
``qdrant_sparse_ready`` / ``qdrant_artifact_index_complete`` (published only
while the artifact backend actually is Qdrant; a bounded, rotating probe window
reports ``complete=false`` plus ``qdrant_artifact_collections_inspected``
instead of degrading the status — #2587),
``csrf_cookie_secure_matches_auth``,
``outbox_unbound_publishes``,
``outbox_pending`` / ``outbox_dlq`` queue gauges, ``outbox_reclaims`` (issue
#2588: stale-claim reclaims — lost workers, not publish failures), workflow-
definition warnings) never affect the status code: they appear only
in ``warnings``/``advisory`` and escalate an otherwise-healthy response to
``status:"warning"`` (still HTTP 200). They are never a ``checks`` entry and
never produce ``degraded``/503.

The mandatory probes are reused from :mod:`admin_ops.health_rest`
(ADR-010 §7); the admin dashboard ``GET /api/v1/admin/health/`` stays the
detailed, admin-authenticated diagnostic view and is unchanged.
"""
from __future__ import annotations

import datetime as _dt
import email.utils as _email_utils
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from django.conf import settings as django_settings
from django.db import connection
from django.http import JsonResponse
from django.views import View

from reqogniloom.db_errors import is_db_saturation_error

logger = logging.getLogger(__name__)

#: Static failure marker exposed on the unauthenticated readiness endpoint.
#: Never a DSN/host/secret (CWE-209); the real cause only goes to the log.
_DEPENDENCY_DOWN_DETAIL = "dependency_down"

#: Static detail marker for an OPTIONAL dependency that is configured but
#: unreachable (ADR-020 §4, the Qdrant vector backend). Distinct from
#: ``dependency_down`` so an operator can tell a mandatory outage from a
#: degraded opt-in backend, and — like every other marker — never carries the
#: raw probe error (CWE-209).
_OPTIONAL_DEPENDENCY_DEGRADED_DETAIL = "optional_dependency_degraded"

#: ``ARTIFACT_VECTOR_BACKEND`` value that routes artifact search to Qdrant.
#: Mirrors the private ``application.vector_port._QDRANT_ARTIFACT_BACKEND``; it
#: is only ever compared against ``vector_backend_diagnostic()['active']`` to
#: decide whether the Qdrant-only advisories below apply. It never *selects* a
#: backend, so this copy cannot fork the selection logic.
QDRANT_ARTIFACT_BACKEND = "qdrant"

#: Mandatory readiness dependencies, in their public contract order. ``cache``
#: is the ADR-010 contract name for the Redis probe, whose reused admin row is
#: called ``redis`` (``admin_ops.health_rest._check_redis``).
_REQUIRED_CHECK_NAMES = (
    "database",
    "memory_backend",
    "cache",
    "celery_worker",
    "celery_beat",
)

#: Stable lowercase table keys for the ``embedding_model_drift`` advisory
#: (T-A0-6). Explicit instead of derived from the class name so
#: ``TraceLink``/``MemoryEntry`` cannot leak their casing into the payload.
_EMBEDDING_DRIFT_LABELS = {
    "Requirement": "requirement",
    "TraceLink": "tracelink",
    "Icd": "icd",
    "MemoryEntry": "memory",
}


def _embedding_dimension_mismatches() -> list:
    """Return the labels of embedding columns that do not match the provider.

    Mirrors ``application.management.commands.verify_embedding_dimensions``: the
    comparison is between the *physical* ``pg_attribute`` type and the
    *configured embedding provider's* output width — the actual silent-skip
    cause (#1018/#1019). Comparing against the width the *models* declare would
    miss exactly the drift this check exists for, because the models follow
    ``EMBEDDING_VECTOR_DIMENSIONS`` immediately while the physical columns only
    change when DDL runs.

    Read-only and bounded: one ``pg_attribute`` lookup per known embedding
    column. Only column labels are returned — never a type from an arbitrary
    source, never a DSN — so the result is safe to expose on the
    unauthenticated readiness endpoint (CWE-209).

    Returns:
        One label per mismatching (or missing) embedding column; empty when
        every column matches the configured provider's width.
    """
    from llm_adapter.embedding_service import (
        EMBEDDING_PROVIDER_REGISTRY,
        _read_config,
        get_embedding_provider,
    )
    from persistence.embedding_schema import column_type, embedding_columns

    cfg = _read_config()
    if cfg.provider_name not in EMBEDDING_PROVIDER_REGISTRY:
        # An unknown provider is already reported by the llm_adapter.W002
        # system check; there is no width to compare against here, so do not
        # raise a second, misleading alarm.
        return []

    expected = f"vector({get_embedding_provider(cfg).dimensions})"
    mismatches = []
    with connection.cursor() as cursor:
        for column in embedding_columns():
            if column_type(cursor, column.table, column.column) != expected:
                mismatches.append(column.label)
    return mismatches


def _embedding_count_scope() -> str:
    """Return the visibility class of an aggregate on this connection.

    Thin seam over :func:`persistence.rls_visibility.count_scope` so a test can
    drive the RLS verdict without creating database roles. See
    :func:`_embedding_model_drift` for what the three values mean here.
    """
    from persistence.rls_visibility import count_scope

    return count_scope()


#: One call, one row, four corpus-wide counts. The function is installed by
#: ``persistence/0156`` and owned by DEFINER_DB_ROLE; it is the only way this
#: unauthenticated endpoint can answer a whole-corpus question without lying.
_AUTHORITATIVE_DRIFT_SQL = """
SELECT requirement, tracelink, icd, memory
FROM public.embedding_model_drift_counts(%s)
"""

_AUTHORITATIVE_DRIFT_LABELS: tuple[str, ...] = (
    "requirement",
    "tracelink",
    "icd",
    "memory",
)


def _authoritative_embedding_drift(model_id: str) -> dict[str, int] | None:
    """Return corpus-wide per-table drift counts, or ``None`` if unusable.

    Opt-in via ``HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE`` (default off). ``None``
    means the authoritative path is not available — flag off, helper missing,
    ``EXECUTE`` revoked, an unexpected result shape, or any DB error — and the
    caller must fall back to the historical RLS-aware branch unchanged. It is
    deliberately a soft failure: an advisory must never take down the probe.
    """
    if not getattr(django_settings, "HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE", False):
        return None
    try:
        with connection.cursor() as cursor:
            cursor.execute(_AUTHORITATIVE_DRIFT_SQL, [model_id])
            row = cursor.fetchone()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning(
            "Health check: authoritative embedding-model drift counts unavailable - %s",
            exc,
        )
        return None
    if row is None or len(row) != len(_AUTHORITATIVE_DRIFT_LABELS):
        return None
    drift: dict[str, int] = {}
    for label, value in zip(_AUTHORITATIVE_DRIFT_LABELS, row, strict=True):
        # A bigint count is always an int; anything else is a broken helper and
        # must not replace an honest ``unknown`` with a plausible-looking lie.
        if not isinstance(value, int) or value < 0:
            return None
        drift[label] = value
    return drift


def _embedding_model_drift() -> dict[str, int | str]:
    """Return, per table, how many vectors were written by a *different* model.

    T-A0-6 (ADR-024 O3, #1317 point 3): ``embedding_model`` records the
    provenance of every vector. A model change that keeps the same width is
    invisible to a cosine query, so a mixed corpus is otherwise undetectable;
    ``EMBEDDING_MODEL_STRICT=strict`` filters those rows out, and this advisory
    is how an operator learns the corpus is mixed in the first place.

    Drift here means ``embedding_model`` is non-``NULL`` and differs from the id
    the configured provider would write NOW. Legacy ``NULL`` rows are *not*
    drift — they predate the column (T-A0-5) and stay visible in both modes;
    the ``--models`` report of ``verify_embedding_dimensions`` is where their
    count is published.

    WHAT THIS ENDPOINT CAN AND CANNOT SEE. ``/health*`` is unauthenticated and
    sets no tenant, while the embedding tables are ``ENABLE`` + ``FORCE ROW
    LEVEL SECURITY``. ``unscoped`` skips the ORM tenant filter but is *not* an
    RLS bypass. When ``HEALTH_EMBEDDING_DRIFT_AUTHORITATIVE`` is on (issue
    #1959), the corpus-wide ``SECURITY DEFINER`` helper is tried first
    (:func:`_authoritative_embedding_drift`); if it is unavailable for any
    reason the endpoint degrades to the historical branch below, which classifies
    what the connecting role can actually see (:func:`_embedding_count_scope`):

    * **privileged role** (superuser / ``BYPASSRLS``) -> the count is
      corpus-wide and numeric;
    * **RLS-bound role with a tenant context set** -> the count is that
      tenant's, numeric;
    * **RLS-bound role without a tenant context** -> every aggregate reads
      ``0`` no matter the data, so each table reports the literal ``"unknown"``
      instead of a false clean bill. ``manage.py verify_embedding_dimensions
      --models`` is the authoritative cross-corpus view (it runs under the
      migration/owner role).

    This is NOT a whole-corpus question on this endpoint, and the payload never
    pretends it is. One conditional-``COUNT`` aggregate per embedding table
    (never a row scan in Python, never a per-row query). Keys are lowercase
    table labels; a broken table contributes ``0`` instead of raising, so the
    advisory can never fail the readiness endpoint.

    Returns:
        ``{table_label: drifting_row_count}`` for Requirement, TraceLink, Icd
        and MemoryEntry — every value ``"unknown"`` when the aggregate is
        RLS-shadowed.
    """
    from django.db.models import Count, Q

    from llm_adapter.embedding_service import current_embedding_model_id
    from persistence.embedding_schema import embedding_columns
    from persistence.rls_visibility import COUNT_SCOPE_SHADOWED

    model_id = current_embedding_model_id()
    try:
        authoritative = _authoritative_embedding_drift(model_id)
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning(
            "Health check: authoritative embedding-model drift lookup failed - %s",
            exc,
        )
        authoritative = None
    if authoritative is not None:
        # Numeric corpus-wide counts: _collect_advisory sees no ``unknown`` and
        # emits no "restart the owner-only command" warning. Real drift still
        # raises the normal warning — this is not an acknowledge/silence flag.
        return authoritative

    shadowed = _embedding_count_scope() == COUNT_SCOPE_SHADOWED
    drift: dict[str, int | str] = {}
    for column in embedding_columns():
        label = _EMBEDDING_DRIFT_LABELS.get(
            column.model.__name__, column.model.__name__.lower()
        )
        if shadowed:
            # Not "0": under this role every COUNT would lie. See the docstring.
            drift[label] = "unknown"
            continue
        try:
            counted = column.model.unscoped.filter(
                embedding__isnull=False
            ).aggregate(
                drifting=Count(
                    "id",
                    filter=~Q(embedding_model=model_id)
                    & Q(embedding_model__isnull=False),
                )
            )
        except Exception as exc:  # noqa: BLE001 - health check must never crash
            logger.warning(
                "Health check: embedding-model drift count failed for %s - %s",
                column.label,
                exc,
            )
            drift[label] = 0
            continue
        drift[label] = int(counted.get("drifting") or 0)
    return drift


def _missing_llm_required_env() -> list[str]:
    """Return the names of provider-required environment variables that are unset.

    GitHub #1050, the public health half of
    :func:`llm_adapter.checks.check_opencode_session_required`
    (``llm_adapter.W003``).

    Same failure mode the system check exists for, and the same reason it needs a
    second surface: ``LLM_OPENCODE_SESSION`` is REQUIRED by the ``opencode_go``
    endpoint, which answers every chat completion without the
    ``x-opencode-session`` header with ``400 MissingSessionID``. The provider
    deliberately omits the header when the variable is unset, the resilience
    wrapper treats 4xx as permanent so nothing retries, and the only trace is a
    provider-side log line — the deployment looks healthy while every LLM call
    (decomposition, validation, consistency check) fails.

    ``manage.py check`` is pull-based and manual; this is where a deployment is
    actually watched.

    The variable NAME is safe to expose on the unauthenticated readiness
    endpoint (CWE-209) — it is a configuration name, not a value. The session id
    itself is treated as a credential and never read, logged or returned.

    Reuses ``llm_adapter``'s own constants so the check, the provider docstring
    and this function cannot drift apart on the spelling.

    Returns:
        The unset variable names; empty when the active provider needs nothing
        extra, or when a required variable is present (even blank-but-present is
        the provider's call, not this function's — an empty header must not be
        sent, and that decision belongs to the provider).
    """
    from llm_adapter.checks import OPENCODE_PROVIDER_NAME
    from llm_adapter.providers import resolve_provider_config

    cfg = resolve_provider_config()
    if cfg.provider_name != OPENCODE_PROVIDER_NAME:
        return []
    if (cfg.opencode_session or "").strip():
        return []
    return ["LLM_OPENCODE_SESSION"]


def _probe_status(probe: Callable[[], dict]) -> str:
    """Return an admin probe's status, degrading any unexpected error to "down".

    The reused probes already guard themselves, but readiness must never crash
    on its own dependency check, so this is a defensive backstop.
    """
    try:
        row = probe()
    except Exception as exc:  # noqa: BLE001 - a required probe must never crash readiness
        logger.warning("Health check: required dependency probe failed - %s", exc)
        return "down"
    return str(row.get("status", "down"))


def _is_optional_memory_backend(backend: object) -> bool:
    """Return True when *backend* is the optional Qdrant backend (ADR-020 §4).

    Qdrant is an opt-in second vector backend; pgvector stays the source of
    truth, so a reachability failure must be surfaced as ``degraded`` and must
    never turn ``/health/ready`` red. The import is guarded and a failure is
    treated as "not optional" (fail-closed): an unresolvable backend keeps the
    historical ``down`` behaviour rather than silently exempting a mandatory
    dependency from readiness.
    """
    try:
        from memory.qdrant_backend import QdrantMemoryBackend
    except Exception as exc:  # noqa: BLE001 - detection must never crash readiness
        logger.warning("Health check: optional-backend detection failed - %s", exc)
        return False
    return isinstance(backend, QdrantMemoryBackend)


def _probe_memory_backend() -> str:
    """Probe the active memory backend and classify it for readiness.

    Returns ``"ok"`` when the backend can serve, ``"degraded"`` when the
    configured backend is the OPTIONAL Qdrant backend (ADR-020 §4: visible,
    never fatal), and ``"down"`` for every required backend outage or an
    unresolvable backend (fail-closed). The raw probe detail is logged but
    never returned (CWE-209).

    Issue #1824: a backend that exposes the three-way ``health_state()``
    (Honcho) is classified by reachability, not by full functionality. A
    reachable Honcho API whose embedding endpoint is unavailable keeps every
    READ working, so it answers ``"ok"`` here (readiness stays green) while the
    memory response envelope still reports ``degraded=True`` with the
    ``embedding_unavailable`` detail. Only an unreachable API is ``"down"``.

    ``health_state`` is looked up on the CLASS, not the instance: the readiness
    tests (and any third-party backend) substitute doubles that only implement
    ``health_check()``, and an instance ``getattr`` on a ``MagicMock`` would
    invent a truthy method. Everything falls back to the historical
    ``health_check()`` boolean, so behaviour for every backend without the
    richer contract is byte-identical.
    """
    try:
        from memory.backends import get_memory_backend

        backend = get_memory_backend()
    except Exception as exc:  # noqa: BLE001 - unresolved backend is fail-closed
        logger.warning("Health check: memory backend probe failed - %s", exc)
        return "down"

    state_probe = getattr(type(backend), "health_state", None)
    # The optional backends are classified by their own rule first (ADR-020
    # §4): a future Qdrant ``health_state`` must not turn ``degraded`` into a
    # mandatory ``down``.
    if callable(state_probe) and not _is_optional_memory_backend(backend):
        try:
            memory_state, memory_detail = backend.health_state()
        except Exception as exc:  # noqa: BLE001 - health check must never crash readiness
            logger.warning("Health check: memory backend state probe failed - %s", exc)
            return "down"
        if memory_state == "ok":
            return "ok"
        if memory_state == "degraded":
            # Reachable but incomplete (e.g. embedding provider unavailable):
            # reads still work, so this must never turn readiness red. The
            # detail goes to the log only (CWE-209).
            logger.warning(
                "Health check: memory backend reachable but degraded - %s",
                memory_detail,
            )
            return "ok"
        logger.warning("Health check: memory backend degraded - %s", memory_detail)
        return "down"

    try:
        memory_ok, memory_detail = backend.health_check()
    except Exception as exc:  # noqa: BLE001 - health check must never crash readiness
        memory_ok, memory_detail = False, exc

    if memory_ok:
        return "ok"
    if _is_optional_memory_backend(backend):
        logger.warning("Health check: optional memory backend degraded - %s", memory_detail)
        return "degraded"
    logger.warning("Health check: memory backend degraded - %s", memory_detail)
    return "down"


def _required_check_state(value: str | None) -> str:
    """Map a required-check result to the public ``checks`` vocabulary.

    ``degraded`` is reserved for the optional Qdrant memory backend (ADR-020
    §4); every other non-``ok`` value is a mandatory failure (``error``).
    """
    if value == "ok":
        return "ok"
    if value == "degraded":
        return "degraded"
    return "error"


def _dependency_detail(value: str | None) -> str:
    """Return the static, CWE-209-safe ``dependencies`` detail marker for a value.

    #1166: connection-slot exhaustion gets its own marker so an operator can
    distinguish overload from a genuinely unreachable DB. ADR-020 §4: an
    optional degraded dependency gets its own marker so it is not mistaken for a
    mandatory outage. Everything else is the generic ``dependency_down``.
    """
    if value == "db_unavailable":
        return "db_unavailable"
    if value == "degraded":
        return _OPTIONAL_DEPENDENCY_DEGRADED_DETAIL
    return _DEPENDENCY_DOWN_DETAIL


def _run_required_checks() -> dict[str, str]:
    """Run the mandatory readiness probes and return ``{contract_name: status}``.

    Reuses the bounded probes from :mod:`admin_ops.health_rest` (ADR-010 §7)
    instead of duplicating them; the admin ``redis`` row is mapped to the
    contract name ``cache``. Every probe is independently guarded. Any value
    other than ``"ok"`` is a failed mandatory dependency (fail-closed) — with
    the single exception of ``"degraded"``, the optional Qdrant memory backend
    (ADR-020 §4), which is non-fatal by design.

    The database and memory-backend probes stay local (they read the ORM and
    the active memory backend), matching the previous ``HealthView`` behaviour.
    """
    from admin_ops.health_rest import (
        _check_celery_beat,
        _check_celery_worker,
        _check_redis,
    )

    results: dict[str, str] = {}

    db_ok = False
    try:
        connection.ensure_connection()
        results["database"] = "ok"
        db_ok = True
    except Exception as exc:  # noqa: BLE001 - readiness must never crash
        # #697 (CWE-209): readiness is reachable without authentication, and a
        # psycopg error's str() carries host, port, user and DSN fragments. Only
        # the status code reaches the client; the real cause goes to the log.
        # #1166: a connection-slot exhaustion is reported with its own static
        # status marker so the dependency detail can say ``db_unavailable``
        # instead of the generic ``dependency_down``.
        results["database"] = (
            "db_unavailable" if is_db_saturation_error(exc) else "down"
        )
        logger.warning("Health check: database degraded - %s", exc)

    if db_ok:
        results["memory_backend"] = _probe_memory_backend()
    else:
        # The pgvector backend lookup reads the catalog, so without the DB the
        # dependency cannot be verified — fail closed rather than silently
        # omitting it (ADR-010 §4: `dependencies` lists every non-ok required
        # dependency).
        results["memory_backend"] = "down"

    results["cache"] = _probe_status(_check_redis)
    results["celery_worker"] = _probe_status(_check_celery_worker)
    results["celery_beat"] = _probe_status(_check_celery_beat)
    return results


def _artifact_collection_suffix() -> str:
    """Suffix shared by the versioned artifact collections (``_artifacts_v2``).

    Derived from the two owning modules instead of spelled out here, so a
    collection-version bump moves this probe with the collections themselves and
    a rename can never leave the probe watching a family nobody writes to.
    """
    from application.artifact_vector_store import ARTIFACT_COLLECTION_VERSION
    from persistence.qdrant_config import ARTIFACT_COLLECTION_SUFFIX

    return f"_{ARTIFACT_COLLECTION_SUFFIX}_v{ARTIFACT_COLLECTION_VERSION}"


#: TTL (seconds) of the cached Qdrant artifact-index probe result. Matches the
#: compose healthcheck's ``interval: 30s``, so a probe loop costs at most one
#: bounded Qdrant fan-out per interval and worker instead of one per request.
#: That matters because ``/health/`` is unauthenticated and the backend port is
#: published: without a cache any anonymous caller can amplify one HTTP request
#: into a fan-out against the shared store (and into as many 5 s hangs as it can
#: open sockets for).
QDRANT_ARTIFACT_PROBE_TTL_SECONDS = 30.0

#: Hard wall-clock ceiling for ONE probe run, across every call. The per-call
#: ``DEFAULT_QDRANT_TIMEOUT`` (5 s) multiplied by ``1 + N`` collections outlives
#: Gunicorn's ``--timeout 30`` and takes the worker down with it, so each step
#: only gets what is left of this budget instead of its own 5 s. The client is
#: also built with this timeout, which bounds a call that starts just under the
#: deadline (``get_collections``/``get_collection`` reject a per-call timeout
#: kwarg in qdrant-client 1.19.1, so the client-level value is the only bound
#: there); worst case is therefore the deadline plus one client timeout.
QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS = 2.0

#: Upper bound on how many artifact collections ONE probe run inspects (#2587).
#: Before this cap each run issued ``count`` *and* ``get_collection`` for every
#: collection of the instance; on a store with hundreds of tenant/workspace
#: collections the 2 s deadline was therefore always exhausted, every run raised,
#: and ``/health/`` sat in a permanent ``warning`` state with no point count at
#: all. A bounded window keeps one run inside the deadline; the window rotates
#: (see ``_artifact_probe_offset``), so the whole instance is still covered over
#: consecutive TTL intervals.
QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN = 64

#: ``(monotonic_at, payload, error_text)``. ``payload`` and ``error_text`` are
#: mutually exclusive. Caching the *failure* too keeps a flapping or partitioned
#: store at one attempt per TTL rather than one per request.
_artifact_probe_cache: (
    tuple[float, dict[str, str] | None, str | None] | None
) = None

#: Single-flight guard: a burst of concurrent ``/health/`` calls runs the probe
#: once and every waiter reads the result the winner cached.
_artifact_probe_lock = threading.Lock()

#: Consecutive observations of a provisioned-but-empty artifact family. One zero
#: is not evidence: ``ensure_artifact_collection`` creates the collection before
#: the backfill upserts into it, and the approximate ``points_count`` can lag a
#: fresh write. The "holds no points" warning therefore waits for the second
#: consecutive zero ("two-strike") instead of firing per request. Only a
#: *complete* run counts as an observation; an incomplete (deadline-truncated)
#: run that saw no points is silence, not a zero.
_artifact_zero_streak = 0

#: Rotating start offset into the sorted artifact-collection name list (#2587).
#: Module state on purpose: it survives the TTL cache reset and is advanced by
#: every run, so ``QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN`` successive
#: runs walk the whole instance instead of re-inspecting the same first window.
#: It advances by the number of collections a run actually inspected, never by
#: the window size, so a deadline-truncated run skips nothing.
_artifact_probe_offset = 0


def _reset_artifact_probe_cache() -> None:
    """Drop the cached probe result, the zero streak and the rotation cursor."""
    global _artifact_probe_cache, _artifact_probe_offset, _artifact_zero_streak
    with _artifact_probe_lock:
        _artifact_probe_cache = None
        _artifact_probe_offset = 0
        _artifact_zero_streak = 0


def _artifact_probe_guard(deadline: float) -> None:
    """Refuse to start another Qdrant request once the deadline has expired.

    Call it before every Qdrant request. What an exhausted deadline *means* is
    the caller's decision, which is the whole point of #2587: the listing call
    raises (real unreachability), while a later step inside the inspection loop
    turns into a partial result instead.

    Nothing is returned: ``qdrant-client`` 1.19.1 rejects a per-call ``timeout``
    kwarg on ``get_collections``/``get_collection`` outright (they assert it is
    empty), so the client-level timeout built by :func:`_artifact_probe_client`
    is the only per-call bound.

    Raises:
        TimeoutError: The deadline is already exhausted.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(
            "the Qdrant artifact-index probe exceeded its "
            f"{QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS:g}s deadline"
        )


def _artifact_probe_client(config: Any) -> Any:
    """Build the Qdrant client the readiness probe uses (test seam).

    ``check_compatibility=False`` is deliberate: the default starts a background
    version request per construction, which would be one more call per probe
    burst. The client-level timeout is clamped to the probe deadline, never the
    5 s ``DEFAULT_QDRANT_TIMEOUT``.
    """
    from qdrant_client import QdrantClient  # qdrant-client; lazy (optional dependency)

    configured = float(getattr(config, "timeout", 0) or 0)
    return QdrantClient(
        url=config.base_url,
        api_key=config.api_key,
        timeout=min(
            configured or QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS,
            QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS,
        ),
        prefer_grpc=config.prefer_grpc,
        check_compatibility=False,
    )


def _probe_artifact_index_once() -> dict[str, str]:
    """Run the artifact-index probe exactly once (deadline- and size-bounded).

    Callers go through :func:`_qdrant_artifact_index_stats`, which adds the TTL
    cache and single-flight guard.

    One Qdrant request per inspected collection (#2587): ``get_collection``
    already carries both the point count and the sparse-vector config, so the
    former ``count`` + ``get_collection`` pair per collection is gone — the
    fan-out is ``1 + N`` instead of ``1 + 2N``. A run inspects at most
    :data:`QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN` collections, taken
    from a rotating window over the sorted name list (module state
    ``_artifact_probe_offset``), so the whole instance is covered over
    consecutive TTL intervals instead of never.

    An exhausted deadline *after* the listing succeeded is not an error: the run
    returns its partial result with ``complete="false"`` and
    ``sparse_ready="unknown"``. Raising there was the #2587 bug — on a store
    with many collections every run tripped the deadline, so ``/health/``
    reported a permanent ``warning`` and published no point count at all. Only a
    failure of the listing itself, or a deadline that expired before the first
    collection result, still raises: that is real unreachability and must warn.

    Returns:
        ``{"collections": "<inspected>", "total_collections": "<available>",
        "points": "<n>", "sparse_ready": "true"|"false"|"unknown",
        "complete": "true"|"false", "zero_streak": "<n>"}`` — all values are
        strings because this dict is a cached, JSON-bound payload. ``collections``
        is the number of collections this run inspected, which equals
        ``total_collections`` only on a complete run.

    Raises:
        Exception: Any Qdrant client/config error raised by the listing call, or
            by the first collection request.
    """
    global _artifact_probe_offset, _artifact_zero_streak

    from application.artifact_vector_store import (
        SPARSE_VECTOR_NAME,
        resolve_artifact_qdrant_config,
    )

    config = resolve_artifact_qdrant_config()
    if not str(getattr(config, "base_url", "") or "").strip():
        raise RuntimeError("QDRANT_BASE_URL is not configured")

    deadline = time.monotonic() + QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS
    client = _artifact_probe_client(config)
    try:
        suffix = _artifact_collection_suffix()
        # The listing is the one call whose failure stays fatal for the run: with
        # no name list there is nothing to report partially. It takes no timeout
        # kwarg, so the client-level timeout is what bounds this request.
        _artifact_probe_guard(deadline)
        collections = (
            getattr(client.get_collections(), "collections", None) or []
        )
        names = sorted(
            name
            for name in (getattr(collection, "name", None) for collection in collections)
            if isinstance(name, str) and name.endswith(suffix)
        )
        available = len(names)
        window_size = min(available, QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN)
        start = _artifact_probe_offset % available if available else 0
        window = [names[(start + index) % available] for index in range(window_size)]

        total_points = 0
        inspected = 0
        sparse_missing = False
        # A window that does not cover every collection is a deliberate partial
        # look, and the payload has to say so: the cap truncates it no less than
        # an expired deadline does. The loop below only ever downgrades this.
        complete = window_size >= available
        for name in window:
            try:
                _artifact_probe_guard(deadline)
            except TimeoutError:
                if inspected == 0:
                    # Nothing was read yet: an exhausted budget before the first
                    # result is unavailability, not a partial answer.
                    raise
                complete = False
                break
            try:
                info = client.get_collection(collection_name=name)
            except Exception as exc:  # noqa: BLE001 - a mid-run failure is partial
                if inspected == 0:
                    raise
                # One unreadable collection must not void the numbers already
                # collected, and must not turn the whole probe into a warning.
                logger.debug(
                    "Health check: Qdrant artifact probe stopped at %s - %s",
                    name,
                    exc,
                )
                complete = False
                break
            params = getattr(getattr(info, "config", None), "params", None)
            sparse_vectors = getattr(params, "sparse_vectors", None) or {}
            if SPARSE_VECTOR_NAME not in sparse_vectors:
                sparse_missing = True
            # ``points_count`` is the collection's approximate point count and is
            # ``None`` while Qdrant has none for it (fresh, or still indexing).
            # Treat it as 0 and read the value as "approximate/uncertain" — the
            # same contract the replaced ``count(exact=False)`` call had.
            total_points += int(getattr(info, "points_count", None) or 0)
            inspected += 1

        # Advance the rotation cursor by what was actually inspected, never by
        # the window size: a truncated run must not skip the rest of its window.
        if available:
            _artifact_probe_offset = (start + inspected) % available

        if total_points > 0:
            _artifact_zero_streak = 0
        elif complete:
            _artifact_zero_streak += 1
        # An incomplete run that saw zero points is not evidence either way, so
        # the streak is left untouched rather than reset or incremented.
        if complete and total_points == 0 and _artifact_zero_streak >= 2:
            # Logged here, inside the cached probe run, not in the per-request
            # payload builder: ``/health/`` is unauthenticated, so a log line
            # emitted per request would let an anonymous caller drive log volume.
            # The payload carries the same signal as a warning string (see
            # ``_collect_advisory``) on every request, without re-logging.
            logger.warning(
                "Health check: the Qdrant artifact store holds no points — "
                "semantic search will answer 'no results'"
            )

        if not complete:
            sparse_ready = "unknown"
        elif inspected and not sparse_missing:
            sparse_ready = "true"
        else:
            # ``false`` also covers "nothing provisioned yet", which under this
            # opt-in means the rollout order was ignored.
            sparse_ready = "false"
        return {
            "collections": str(inspected),
            "total_collections": str(available),
            "points": str(total_points),
            "sparse_ready": sparse_ready,
            "complete": "true" if complete else "false",
            # Internal: drives the two-strike rule for the "holds no points"
            # warning. Not published in the payload.
            "zero_streak": str(_artifact_zero_streak),
        }
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - closing must never mask the result
                logger.debug("Health check: closing the Qdrant probe client failed - %s", exc)


def _artifact_probe_from_cache(
    cached: tuple[float, dict[str, str] | None, str | None],
) -> dict[str, str]:
    """Replay a cached probe result (re-raising a cached failure)."""
    _at, payload, error_text = cached
    if error_text is not None:
        # A fresh exception per read: re-raising the cached instance would grow
        # its traceback on every request.
        raise RuntimeError(error_text)
    return dict(payload or {})


def _qdrant_artifact_index_stats() -> dict[str, str]:
    """Point/sparse summary of the ``..._artifacts_v2`` collections (T-A2-9).

    The Qdrant artifact store is the search corpus as soon as the artifact port
    runs there, and an empty (or half-backfilled) collection answers semantic
    search with "no results" rather than with an error — indistinguishable from
    a healthy corpus with nothing to match. This probe makes the documented
    rollout rule (backfill with ``failed: 0`` *before* switching) checkable from
    the same payload that publishes ``vector_backend_active``.

    The result is cached for :data:`QDRANT_ARTIFACT_PROBE_TTL_SECONDS` and the
    miss path is single-flighted, so this endpoint cannot be used to fan
    requests out against the store. Each run costs one ``get_collections`` plus
    one ``get_collection`` per inspected collection, inspects at most
    :data:`QDRANT_ARTIFACT_PROBE_MAX_COLLECTIONS_PER_RUN` of them from a rotating
    window (#2587), and is bounded by
    :data:`QDRANT_ARTIFACT_PROBE_DEADLINE_SECONDS`. A failure is cached too and
    surfaces as an advisory warning, never as a readiness failure; a run that
    merely ran out of budget returns a partial result instead.

    Returns:
        ``{"collections": "<inspected>", "total_collections": "<available>",
        "points": "<n>", "sparse_ready": "true"|"false"|"unknown",
        "complete": "true"|"false", "zero_streak": "<n>"}``.
        Deliberately aggregate: collection names embed tenant and workspace ids,
        so the unauthenticated endpoint gets counts only. ``points`` is an
        approximate count (read from the collection metadata, not by scanning the
        points) and is summed over the whole *instance* — all tenants and
        workspaces, not just one run's target. ``collections`` is how many were
        inspected in this run and equals ``total_collections`` only when
        ``complete`` is ``"true"``. ``sparse_ready`` is ``true`` only when at
        least one v2 collection was inspected *and* every inspected one declares
        the ``bm25`` sparse vector the hybrid RRF query needs; ``false`` also
        covers "nothing provisioned yet", which under this opt-in means the
        rollout order was ignored; ``unknown`` means the run did not finish, so
        the question is open — not a defect. ``zero_streak`` is internal.

    Raises:
        Exception: Any Qdrant client/config error that made the run unusable.
            The caller classifies it as an advisory warning — health must never
            crash on its own probe.
    """
    global _artifact_probe_cache

    cached = _artifact_probe_cache
    if (
        cached is not None
        and time.monotonic() - cached[0] < QDRANT_ARTIFACT_PROBE_TTL_SECONDS
    ):
        return _artifact_probe_from_cache(cached)

    with _artifact_probe_lock:
        # Double-checked: another thread may have refreshed the entry while this
        # one waited, and a burst must still cost exactly one round trip.
        cached = _artifact_probe_cache
        now = time.monotonic()
        if (
            cached is not None
            and now - cached[0] < QDRANT_ARTIFACT_PROBE_TTL_SECONDS
        ):
            return _artifact_probe_from_cache(cached)
        try:
            payload = _probe_artifact_index_once()
        except Exception as exc:  # noqa: BLE001 - cached, re-raised to the caller
            # Log once per probe run, next to the cache write: the cached failure
            # is re-raised on every request, and ``/health/`` is unauthenticated,
            # so a per-request log line would be log-volume amplification.
            logger.warning(
                "Health check: Qdrant artifact index probe failed - %s", exc
            )
            _artifact_probe_cache = (
                now,
                None,
                str(exc) or type(exc).__name__,
            )
            raise
        _artifact_probe_cache = (now, payload, None)
        return dict(payload)


def _advisory_django_env(advisory: dict[str, str]) -> None:
    """Publish the deployment identity (``DJANGO_ENV``) — never a warning."""
    # Deployment identity (Plan D / D3.4, #792 item 18): a non-production
    # DJANGO_ENV marks the dev overlay. Advisory only — never a warning, so
    # ``status`` and monitoring/E2E stay unchanged.
    advisory["django_env"] = django_settings.DJANGO_ENV


def _advisory_embedding_dimensions(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    db_ok: bool,
) -> None:
    """Advisory: physical embedding-column width vs. the configured provider."""
    # Embedding-column dimension check (#1018/#1019): the physical pgvector
    # column width is fixed by the last migration that ran, while the
    # configured embedding provider's width is fixed at container start.
    # When they disagree every embedding write and every semantic search
    # pass is skipped *silently* (the write guard is best-effort by
    # design), so the only symptom is an artifact.search that never returns
    # semantic hits. Deliberately advisory (HTTP 200): a width mismatch
    # disables semantic search but every read and write path still works.
    # Skipped when the DB is down (it needs the catalog) and never allowed
    # to raise. Only a static marker and column labels reach the client; the
    # detail goes to the log — same CWE-209 handling as the required checks.
    if db_ok:
        try:
            dimension_mismatches = _embedding_dimension_mismatches()
        except Exception as exc:  # noqa: BLE001 - health check must never crash
            logger.warning(
                "Health check: embedding-dimension check failed - %s", exc
            )
            warnings.append("embedding-dimension check failed")
        else:
            advisory["embedding_dimensions"] = (
                "mismatch" if dimension_mismatches else "ok"
            )
            if dimension_mismatches:
                logger.warning(
                    "Health check: embedding dimension mismatch - %s",
                    ", ".join(dimension_mismatches),
                )
                warnings.append(
                    "embedding columns do not match the configured embedding "
                    "provider's output width — embedding writes and semantic "
                    "search are silently skipped. Run `python manage.py "
                    "verify_embedding_dimensions` for the column list and the "
                    "provider's expected width. BEFORE resizing, set "
                    "EMBEDDING_VECTOR_DIMENSIONS to that provider width: "
                    "running `python manage.py align_embedding_dimensions` "
                    "(image deployment) or makemigrations/migrate (source "
                    "checkout) while EMBEDDING_VECTOR_DIMENSIONS still holds "
                    "a stale width would rewrite the columns at that wrong "
                    "width and discard the stored vectors — the mismatch "
                    "would remain."
                )


def _advisory_embedding_model_consistency(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    db_ok: bool,
) -> None:
    """Advisory: app vs. Honcho embedding configuration (``memory.W001/W002``)."""
    # App <-> Honcho embedding coupling (T-A0-4, #1317 finding 2): the app and
    # the Honcho memory backend embed through two independently configurable
    # sets of variables (``EMBEDDING_*`` vs ``HONCHO_EMBEDDING_*``). Both write
    # paths are best-effort, so a divergence raises nothing and logs nothing —
    # it only makes the memory vectors and the artifact vectors incomparable,
    # which silently degrades memory retrieval and semantic search. The same
    # comparison is reported by ``manage.py check`` as ``memory.W001`` (model)
    # and ``memory.W002`` (width); this is the watched half. Gated on ``db_ok``
    # like the dimension check above and for the same reason: the effective
    # backend and model can come from a ``SystemMemorySettings`` override, so
    # without the DB the comparison would fall back to env-only and could
    # contradict the stored override. Advisory (HTTP 200): everything still
    # works, just not in one vector space.
    if db_ok:
        try:
            from memory.checks import honcho_embedding_mismatches

            embedding_inconsistencies = honcho_embedding_mismatches()
        except Exception as exc:  # noqa: BLE001 - health check must never crash
            logger.warning(
                "Health check: embedding-consistency check failed - %s", exc
            )
            warnings.append("embedding-consistency check failed")
        else:
            detail = "; ".join(m.message for m in embedding_inconsistencies)
            if embedding_inconsistencies:
                advisory["embedding_model_consistency"] = f"mismatch: {detail}"
                logger.warning(
                    "Health check: app and Honcho embedding configuration "
                    "differ - %s",
                    detail,
                )
                warnings.append(
                    "The app and the Honcho memory backend are configured with "
                    f"different embedding settings ({detail}). Honcho embeds "
                    "memory entries while the app embeds artifacts, so the two "
                    "vector spaces are not comparable and memory retrieval and "
                    "semantic search silently degrade. Fix the deployment so "
                    "both resolve ONE model and width: leave "
                    "HONCHO_EMBEDDING_MODEL / HONCHO_EMBEDDING_VECTOR_DIMENSIONS "
                    "unset so they inherit EMBEDDING_MODEL_NAME / "
                    "EMBEDDING_VECTOR_DIMENSIONS (deploy/docker-compose.yml), or "
                    "set both sides to the same values. Reported by "
                    "`manage.py check` as memory.W001 (model) / memory.W002 "
                    "(width)."
                )
            else:
                advisory["embedding_model_consistency"] = "ok"


def _advisory_embedding_model_drift(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    db_ok: bool,
    verbose: bool,
) -> None:
    """Advisory: stored vectors written by a model other than the active one."""
    # Embedding-model drift (T-A0-6, ADR-024 O3, #1317 point 3): how many
    # stored vectors per table were written by a model other than the one the
    # active configuration produces today. A model change that keeps the same
    # vector width is invisible to a cosine query, so without this an operator
    # cannot tell a clean corpus from a mixed one; ``EMBEDDING_MODEL_STRICT=
    # strict`` filters the drifting rows, ``warn`` (default) keeps them and logs
    # one WARNING per process. Advisory (HTTP 200): the vectors are still
    # usable, they are merely not comparable — re-embed with
    # ``manage.py backfill_embeddings --force``. VERBOSE-ONLY because it runs a
    # conditional-COUNT aggregate over every embedding table; the default
    # readiness probe must stay cheap. Gated on ``db_ok`` (it reads the corpus)
    # and never allowed to raise.
    #
    # A per-table value of ``unknown`` (T-A0-6 review follow-up) means the
    # aggregate is RLS-shadowed: this endpoint sets no tenant and the app role
    # is not a superuser/BYPASSRLS role, so every COUNT would read 0. Reporting
    # that as "clean" was a structural false negative, so the numbers are
    # withheld and one warning points at the authoritative command instead. The
    # HTTP status is untouched: still an advisory, never degraded/503.
    if verbose and db_ok:
        try:
            drift = _embedding_model_drift()
        except Exception as exc:  # noqa: BLE001 - health check must never crash
            logger.warning("Health check: embedding-model drift check failed - %s", exc)
            warnings.append("embedding-model drift check failed")
        else:
            advisory["embedding_model_drift"] = ",".join(
                f"{label}={count}" for label, count in drift.items()
            )
            unknown_labels = [
                label for label, count in drift.items() if not isinstance(count, int)
            ]
            total_drift = sum(
                count for count in drift.values() if isinstance(count, int)
            )
            if unknown_labels:
                logger.warning(
                    "Health check: embedding-model drift count is RLS-shadowed "
                    "for %s — reporting 'unknown'",
                    ", ".join(unknown_labels),
                )
                warnings.append(
                    "the embedding-model drift count cannot be trusted from this "
                    "endpoint: /health* is unauthenticated and sets no tenant, "
                    "the embedding tables are FORCE ROW LEVEL SECURITY, and the "
                    "connecting role cannot bypass RLS — so the per-table "
                    "aggregates are RLS-shadowed and reported as 'unknown' "
                    f"({', '.join(unknown_labels)}) instead of a meaningless 0. "
                    "Run `python manage.py verify_embedding_dimensions --models` "
                    "with a role that can see the whole corpus for the "
                    "authoritative per-table counts."
                )
            if total_drift:
                logger.warning(
                    "Health check: %d embedding row(s) were written by a "
                    "different model (per table: %s)",
                    total_drift,
                    advisory["embedding_model_drift"],
                )
                warnings.append(
                    f"{total_drift} stored embedding(s) were produced by a "
                    "different model than the current configuration (per "
                    f"table: {advisory['embedding_model_drift']}). Semantic "
                    "search compares vectors across vector spaces, which makes "
                    "their rankings meaningless for those rows. Re-embed them "
                    "with `manage.py backfill_embeddings --force`, or set "
                    "EMBEDDING_MODEL_STRICT=strict to exclude them from "
                    "similarity search until then (legacy rows with a NULL "
                    "embedding_model stay visible either way)."
                )


def _advisory_llm_provider_env(
    advisory: dict[str, str],
    warnings: list[str],
) -> None:
    """Advisory: provider-required environment of the active LLM provider."""
    # Provider-required environment check (#1050): `opencode_go` is selected
    # but `LLM_OPENCODE_SESSION` is not set, so every LLM call fails with a
    # permanent 400 that nothing retries and nothing surfaces. Advisory
    # (HTTP 200) for the same reason as the dimension check above: one feature
    # is dead, the service is not. NOT gated on the database — the check reads
    # environment/tenant LLM settings, not the catalog. Never allowed to raise.
    try:
        missing_env = _missing_llm_required_env()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning("Health check: provider-env check failed - %s", exc)
        warnings.append("provider-environment check failed")
    else:
        advisory["llm_provider_env"] = "missing" if missing_env else "ok"
        if missing_env:
            logger.warning(
                "Health check: provider-required environment missing - %s",
                ", ".join(missing_env),
            )
            warnings.append(
                "The active LLM provider requires "
                f"{', '.join(missing_env)}, which is not set. The provider "
                "answers every LLM call with a permanent 4xx, so "
                "decomposition, validation and the consistency check all "
                "fail while the UI shows nothing. Set it in the environment "
                "and restart the process. The value is treated as a "
                "credential and is never echoed here. Reported by "
                "`manage.py check` as llm_adapter.W003."
            )


def _advisory_outbox_unbound_publishes(
    advisory: dict[str, str],
    warnings: list[str],
) -> None:
    """Advisory: domain events published outside a transaction (windowed)."""
    # Outbox transaction-binding counter (#1438): a domain event published
    # outside a transaction is autocommitted on its own, i.e. it is not bound
    # to the mutation that produced it (SA-02). The bus counts every such
    # publish as ``outbox_unbound_publish_count``; a non-zero value means
    # some producer is missing its transaction wrapper. Advisory (HTTP 200):
    # the events are still delivered — they are merely not atomic with their
    # mutation — so this escalates ``ok`` to ``warning`` and never causes
    # degraded/503. The count is always published, so an operator can read it
    # even while it is zero.
    #
    # The count is bounded by a DECAY WINDOW (the counter key expires after
    # ``OUTBOX_UNBOUND_COUNTER_TTL`` seconds), so a resolved defect clears
    # this signal by itself — a monotonic counter could never clear and would
    # turn one historic occurrence into a permanent "warning". The window is
    # published alongside the count so the number is never read out of
    # context; "0" means the decay is disabled and the count is monotonic.
    try:
        from application.event_bus_metrics import (
            counter_window_seconds,
            unbound_publish_count,
        )

        unbound_publishes = unbound_publish_count()
        unbound_window = counter_window_seconds()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning(
            "Health check: outbox-unbound-publish counter failed - %s", exc
        )
        warnings.append("outbox-unbound-publish counter unavailable")
    else:
        advisory["outbox_unbound_publishes"] = str(unbound_publishes)
        advisory["outbox_unbound_publish_window_seconds"] = str(unbound_window)
        if unbound_publishes:
            logger.warning(
                "Health check: %d domain event(s) were published outside a "
                "transaction within the last %d s — their outbox rows are "
                "not atomically bound to a mutation",
                unbound_publishes,
                unbound_window,
            )
            warnings.append(
                f"{unbound_publishes} domain event(s) were published outside a "
                "transaction within the last "
                f"{unbound_window} s (metric outbox_unbound_publish_count, "
                "window outbox_unbound_publish_window_seconds) — the outbox "
                "row of such an event is not atomically bound to the mutation "
                "that produced it, so a rollback of the mutation cannot take "
                "the event with it. The count is bounded by the window and "
                "therefore clears by itself once the defect is resolved and "
                "the window expires; it is NOT a running total that can only "
                "grow. The count is reported as `application.event_bus` "
                "warnings: the first unbound publish of a process is logged in "
                "full, every OUTBOX_UNBOUND_WARN_SUMMARY_INTERVAL-th one adds "
                "a compact summary, and the per-event-type breakdown is "
                "available from the counter. The producers to look at are the "
                "service methods that emit a domain event without an "
                "`@atomic_transaction` wrapper."
            )


def _advisory_outbox_queue_depths(
    advisory: dict[str, str],
    warnings: list[str],
) -> None:
    """Advisory: cache-backed outbox backlog/DLQ gauges (``?`` → ``unknown``)."""
    # Outbox queue depths (#1389): the poller reports backlog/DLQ in the log
    # only when the observation CHANGES, so a constant or stuck backlog would
    # be invisible after the first cycle. The poller therefore writes both
    # numbers to cache-backed gauges every cycle and this reads them — no
    # extra DB query per readiness call. The gauges carry a short TTL
    # (QUEUE_GAUGE_TTL_SECONDS), so a poller that stopped reports "unknown"
    # instead of a stale number. Advisory (HTTP 200): a non-zero backlog or
    # DLQ is an operator signal, never a mandatory-dependency failure — this
    # publishes the values without adding a warning, because a transient
    # backlog is normal operation. Never allowed to raise: a cache outage is
    # swallowed inside queue_depths(), which returns (None, None) — the gauges
    # then show "unknown" with NO warning; only an unexpected exception
    # (import/patch failure) here appends "outbox queue gauges unavailable".
    try:
        from application.event_bus_metrics import queue_depths

        outbox_backlog, outbox_dlq = queue_depths()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning("Health check: outbox queue gauges failed - %s", exc)
        warnings.append("outbox queue gauges unavailable")
    else:
        advisory["outbox_pending"] = (
            "unknown" if outbox_backlog is None else str(outbox_backlog)
        )
        advisory["outbox_dlq"] = (
            "unknown" if outbox_dlq is None else str(outbox_dlq)
        )


def _advisory_outbox_reclaims(
    advisory: dict[str, str],
    warnings: list[str],
) -> None:
    """Advisory: stale-claim reclaims — outbox workers that died mid-dispatch.

    Issue #2588. A reclaim happens when a worker commits its claim on an outbox
    row and then dies before writing the outcome back (Celery hard-limit kill,
    OOM, SIGKILL during a deploy). The event was **not** observed to fail: it is
    redelivered and charged to its own, much larger budget
    (``application.event_bus.MAX_RECLAIMS``), so a reclaim is not a publish
    failure and must never be read as one.

    It is still worth surfacing: a single reclaim is one WARNING line in the
    poller, but a *series* of them means the worker is being killed repeatedly
    and either the payloads or the deployment are to blame. Before #2588 these
    were indistinguishable from real publish failures and quietly consumed the
    DLQ budget, which is how 272 deliverable events ended up dead-lettered with
    a message that read like a poison-message verdict.

    The count is bounded by the same decay window as the unbound-publish counter
    (``OUTBOX_UNBOUND_COUNTER_TTL``), so a one-off deploy clears the signal by
    itself. Advisory (HTTP 200): delivery still happens, so a repeated series
    escalates ``ok`` to ``warning`` and never causes degraded/503. The number
    is published even while zero so an operator can read a clean value; the
    warning entry is reserved for ``RECLAIM_ADVISORY_THRESHOLD`` or more, i.e.
    the "repeated" case the poller's per-reclaim WARNING cannot summarise.
    """
    try:
        from application.event_bus_metrics import (
            RECLAIM_ADVISORY_THRESHOLD,
            counter_window_seconds,
            reclaim_count,
        )

        reclaims = reclaim_count()
        reclaim_window = counter_window_seconds()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning("Health check: outbox-reclaim counter failed - %s", exc)
        warnings.append("outbox-reclaim counter unavailable")
    else:
        advisory["outbox_reclaims"] = str(reclaims)
        advisory["outbox_reclaim_window_seconds"] = str(reclaim_window)
        if reclaims >= RECLAIM_ADVISORY_THRESHOLD:
            logger.warning(
                "Health check: %d outbox claim(s) expired without a written "
                "outcome within the last %d s — a worker died mid-dispatch "
                "that many times (restart storm, OOM or hard-limit kills); "
                "these events were redelivered, not failed",
                reclaims,
                reclaim_window,
            )
            warnings.append(
                f"{reclaims} outbox claim(s) expired without a written outcome "
                f"within the last {reclaim_window} s (metric outbox_reclaims, "
                "window outbox_reclaim_window_seconds), at or above the "
                f"repeated-reclaim threshold of {RECLAIM_ADVISORY_THRESHOLD}. A "
                "reclaim means the "
                "worker died between claiming an event and writing its result "
                "back — the event itself was never observed to fail, and it is "
                "retried on its own budget (application.event_bus.MAX_RECLAIMS) "
                "rather than the publish-failure budget. Repeated reclaims "
                "point at worker instability (crash loop, OOM, Celery hard time "
                "limit, deployments that SIGKILL in-flight tasks), not at a "
                "poison event. Only a row whose claim expires MAX_RECLAIMS "
                "times in a row is dead-lettered, with an error message that "
                "says so explicitly. The count is bounded by the window and "
                "clears by itself; it is NOT a running total."
            )


def _advisory_vector_backend(
    advisory: dict[str, str],
    warnings: list[str],
) -> str | None:
    """Advisory: requested vs. active artifact vector backend.

    Returns:
        The active backend, or ``None`` when the diagnostic itself
        failed — downstream blocks must then assume no backend.
    """
    # Artifact vector backend (#1437, T-A2-1): ``ARTIFACT_VECTOR_BACKEND=qdrant``
    # is an explicit opt-in, but Qdrant only serves when ALL gate conditions
    # hold (importable package, configured base URL).
    # Otherwise the port silently degrades to pgvector and an operator who set
    # the opt-in still reads "ok". Publish the requested/active backend and the
    # first failing gate so the documented silent fallback is visible — without
    # changing any selection behaviour. Advisory (HTTP 200): pgvector is a fully
    # functional fallback, so a mismatch escalates ``ok`` to ``warning`` and
    # never causes degraded/503. Not gated on ``db_ok``: the gate is
    # best-effort and falls back to the environment when the DB is unreachable.
    # Deliberately NOT coupled to ``MEMORY_BACKEND`` (T-A2-1): the memory knob
    # governs the AI-memory store only. ``artifact_backend_active`` is also what
    # the artifact-index advisories below key on: they must publish nothing on
    # the default (pgvector) deployment, and only a backend that really is
    # Qdrant has a Qdrant collection to count. ``None`` = the diagnostic itself
    # failed, so nothing downstream may assume a backend.
    artifact_backend_active: str | None = None
    try:
        from application.vector_port import vector_backend_diagnostic

        vector_backend = vector_backend_diagnostic()
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning(
            "Health check: vector-backend diagnostic failed - %s", exc
        )
        warnings.append("vector-backend diagnostic failed")
    else:
        artifact_backend_active = vector_backend["active"]
        advisory["effective_vector_backend"] = vector_backend["active"]
        advisory["vector_backend_requested"] = vector_backend["requested"]
        advisory["vector_backend_active"] = vector_backend["active"]
        if vector_backend["reason"]:
            advisory["vector_backend_fallback_reason"] = vector_backend["reason"]
            logger.warning(
                "Health check: artifact vector backend requested=%s active=%s "
                "reason=%s",
                vector_backend["requested"],
                vector_backend["active"],
                vector_backend["reason"],
            )
            warnings.append(
                f"ARTIFACT_VECTOR_BACKEND={vector_backend['requested']} is "
                f"requested but the artifact vector port runs on "
                f"{vector_backend['active']} (reason: "
                f"{vector_backend['reason']}). Artifact ANN search therefore "
                "queries pgvector, not Qdrant. The three gate conditions are: "
                "ARTIFACT_VECTOR_BACKEND=qdrant, an importable qdrant_client "
                "package, and a configured QDRANT_BASE_URL. See "
                "application/vector_port.py."
            )
    return artifact_backend_active


def _advisory_qdrant_api_key(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    verbose: bool,
) -> None:
    """Advisory: Qdrant artifact store configured without an API key."""
    # Qdrant API key (QR-S23, T-A2-1): once the artifact store is *configured*
    # for Qdrant it is a productive store of tenant content (the port may still
    # run pgvector while a gate is open — the selector is what makes a missing
    # key a finding). Only evaluated when that selector is set, so a default
    # pgvector deployment keeps a byte-identical payload.
    # VERBOSE-ONLY for the advisory keys (``?verbose=1``): this endpoint is
    # unauthenticated, and the two keys spell out "artifact backend = qdrant,
    # store without key" for anyone who reaches the port. The warning TEXT is
    # deliberately NOT gated — it is the operator signal a plain ``/health/``
    # poll carries, so it still names the store and the missing key. That is an
    # accepted trade-off (``/health*`` is not meant to be internet-reachable;
    # deploy/README.md), not an oversight: gating it would hide a keyless
    # production store from exactly the monitor that should report it.
    # Advisory (HTTP 200) and a WARNING-only system check (``memory.W003``):
    # the service still serves.
    try:
        from memory.checks import (
            qdrant_api_key_missing,
            qdrant_artifact_backend_selected,
        )

        qdrant_selected = qdrant_artifact_backend_selected()
        qdrant_key_missing = qdrant_api_key_missing() if qdrant_selected else False
    except Exception as exc:  # noqa: BLE001 - health check must never crash
        logger.warning("Health check: Qdrant API-key check failed - %s", exc)
        warnings.append("qdrant API-key check failed")
    else:
        if qdrant_selected and verbose:
            # ``qdrant_api_key`` keeps its historic shape; the planned
            # ``qdrant_api_key_missing`` predicate is published alongside it
            # (issue-tracked naming, PR-A21a), so both consumers stay served.
            advisory["qdrant_api_key"] = "missing" if qdrant_key_missing else "ok"
            advisory["qdrant_api_key_missing"] = "true" if qdrant_key_missing else "false"
        if qdrant_key_missing:
            logger.warning(
                "Health check: ARTIFACT_VECTOR_BACKEND=qdrant is configured in "
                "production and no Qdrant API key resolves"
            )
            warnings.append(
                "qdrant_api_key_missing: the artifact store is configured for "
                "Qdrant in a production deployment and no API key resolves — "
                "neither QDRANT_API_KEY nor "
                "SystemMemorySettings.backend_secrets['qdrant']['api_key'] is "
                "set. Unless the qdrant service itself "
                "enforces QDRANT__SERVICE__API_KEY, the store accepts "
                "unauthenticated callers, so every container on the network can "
                "read and delete tenant vectors. Set QDRANT_API_KEY (and the "
                "matching QDRANT__SERVICE__API_KEY) and recreate "
                "backend/celery. Reported by `manage.py check` as memory.W003."
            )


def _advisory_qdrant_artifact_index(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    artifact_backend_active: str | None,
) -> None:
    """Advisory: artifact-index point/sparse summary (Qdrant backend only)."""
    # Artifact index size (T-A2-9, ADR-020 V2): once the artifact port runs on
    # Qdrant, the ``..._artifacts_v2`` collections ARE the semantic-search
    # corpus. An empty one answers "no results" instead of erroring, which looks
    # like a healthy corpus with no match — so the documented rollout rule
    # (backfill with ``failed: 0`` BEFORE the switch) is unverifiable from the
    # outside without these numbers. Published ONLY while the artifact
    # backend actually is Qdrant, so a default (pgvector) deployment keeps a
    # byte-identical payload; NOT verbose-gated, unlike the key posture, because
    # the values are aggregate counts that name no tenant, workspace or
    # collection and are exactly what an operator must read from the probe.
    # Advisory (HTTP 200): an empty index degrades search quality, it does not
    # break the service — never degraded/503, never a ``checks`` entry.
    if artifact_backend_active == QDRANT_ARTIFACT_BACKEND:
        try:
            artifact_index = _qdrant_artifact_index_stats()
        except Exception:  # noqa: BLE001 - health check must never crash
            # No log line here: the failure was already logged once, inside the
            # cached probe run (``_qdrant_artifact_index_stats``). A cached
            # failure raises on every request, and ``/health/`` is
            # unauthenticated, so logging per request would be amplification.
            # The payload still carries the advisory on every response.
            warnings.append("qdrant artifact index probe failed")
        else:
            inspected = artifact_index.get("collections", "0")
            advisory["qdrant_artifact_points"] = (
                f"collections={inspected},"
                f"points={artifact_index.get('points', '0')}"
            )
            advisory["qdrant_sparse_ready"] = artifact_index.get(
                "sparse_ready", "unknown"
            )
            # #2587: a bounded/rotating probe window can end before every
            # collection was inspected. That is reported, never warned about:
            # the probe is deliberately partial on a large store, so a warning
            # here would pin ``/health/`` to ``status: "warning"`` forever — the
            # exact bug this flag replaces. A ``complete: "false"`` run says
            # "these numbers are a window, not the instance" and leaves the
            # status untouched; only a probe that could not run at all (the
            # ``except`` branch above) stays a warning, because that is real
            # unreachability.
            complete = artifact_index.get("complete", "true") != "false"
            advisory["qdrant_artifact_index_complete"] = (
                "true" if complete else "false"
            )
            if not complete:
                available = artifact_index.get("total_collections", inspected)
                advisory["qdrant_artifact_collections_inspected"] = (
                    f"{inspected}/{available}"
                )
            # Two-strike (see ``_probe_artifact_index_once``): a family that was
            # *just* provisioned is legitimately empty for one interval, so a
            # single zero is not evidence. The warning itself is NOT
            # verbose-gated — a plain `/health/` poll carries it in the
            # ``warnings`` list. It is appended, not logged: the log line is
            # emitted once per probe run inside the cached computation.
            zero_streak = int(artifact_index.get("zero_streak", "0") or 0)
            if (
                complete
                and artifact_index.get("points", "0") == "0"
                and zero_streak >= 2
            ):
                warnings.append(
                    "qdrant_artifact_points=0: the Qdrant artifact store holds "
                    "no points — semantic search will answer 'no results'"
                )


def _advisory_csrf_cookie(
    advisory: dict[str, str],
    warnings: list[str],
) -> None:
    """Advisory: ``CSRF_COOKIE_SECURE`` vs. ``AUTH_COOKIE_SECURE``."""
    # CSRF-cookie security check: AUTH_COOKIE_SECURE must match
    # CSRF_COOKIE_SECURE to avoid CSRF failures in deployments without a
    # TLS-terminating reverse proxy.
    csrf_matches = (
        django_settings.CSRF_COOKIE_SECURE == django_settings.AUTH_COOKIE_SECURE
    )
    advisory["csrf_cookie_secure_matches_auth"] = (
        "ok" if csrf_matches else "mismatch"
    )
    if not csrf_matches:
        warnings.append(
            "CSRF_COOKIE_SECURE "
            f"({django_settings.CSRF_COOKIE_SECURE}) does not match "
            f"AUTH_COOKIE_SECURE ({django_settings.AUTH_COOKIE_SECURE}) — "
            "expect CSRF failures in deployments without a "
            "TLS-terminating reverse proxy"
        )


def _advisory_workflow_definitions(
    warnings: list[str],
    *,
    db_ok: bool,
) -> None:
    """Advisory: workflow definitions that were never initialised (no states)."""
    # Workflow-definition sanity check (#40): a GlobalWorkflowDefinition or
    # WorkflowEngineDefinition row with no `states` (empty list or missing
    # key) means the workflow was never actually initialized — items of
    # that type/workspace cannot transition. Only run once DB connectivity
    # is confirmed above. Advisory: free-text warnings only.
    if db_ok:
        try:
            from django.db.models import Q

            from workflow.models import (
                GlobalWorkflowDefinition,
                WorkflowEngineDefinition,
            )

            empty_states = Q(workflow_json__states=[]) | ~Q(
                workflow_json__has_key="states"
            )
            empty_globals = GlobalWorkflowDefinition.unscoped.filter(
                empty_states
            ).count()
            empty_workspace = WorkflowEngineDefinition.unscoped.filter(
                empty_states
            ).count()
            if empty_globals:
                warnings.append(
                    f"{empty_globals} global workflow definition(s) have no states defined"
                )
            if empty_workspace:
                warnings.append(
                    f"{empty_workspace} workspace workflow definition(s) have no states defined"
                )
        except Exception as exc:  # noqa: BLE001 - health check must never crash
            logger.warning("Health check: workflow-definition check failed - %s", exc)
            warnings.append("workflow-definition check failed")


def _collect_advisory(
    advisory: dict[str, str],
    warnings: list[str],
    *,
    db_ok: bool,
    verbose: bool = False,
) -> None:
    """Run the advisory (non-status) probes into ``advisory``/``warnings``.

    Per ADR-010 §2/§4 these never become a ``checks`` entry and can never cause
    ``degraded``/503 — a non-empty warning list only escalates ``ok`` to
    ``warning`` (HTTP 200).

    ``verbose`` (``GET /health/?verbose=1``) enables the advisory probes that
    cost a real aggregate query over every embedding table
    (``embedding_model_drift``, T-A0-6), and the advisory *keys* that publish
    the deployment's security posture (``qdrant_api_key`` /
    ``qdrant_api_key_missing``), so the cheap default probe stays cheap and an
    anonymous caller does not get the store's posture handed to it.

    The ``qdrant_api_key_missing`` **warning text** is deliberately NOT gated:
    it is the operator signal, and a monitor polling plain ``/health/`` would
    otherwise never learn that a production store is keyless. It therefore does
    reveal that the artifact backend is Qdrant — an accepted, documented
    trade-off (``/health*`` is not meant to be internet-reachable, see
    ``deploy/README.md``), not a bug this docstring should claim away.
    """
    # Call order IS the published contract: the blocks run in exactly the
    # sequence the former monolithic body ran them in, so the ``advisory``
    # key order and the ``warnings`` order stay byte-identical. Each block
    # owns its own gate (``db_ok``/``verbose``/active backend); no block can
    # turn into a ``checks`` entry or a 503 — see the docstring above.
    # ``artifact_backend_active`` is the only value passed between blocks:
    # produced by the backend diagnostic, consumed by the Qdrant artifact-
    # index keys, which must publish nothing on a pgvector deployment.
    _advisory_django_env(advisory)
    _advisory_embedding_dimensions(advisory, warnings, db_ok=db_ok)
    _advisory_embedding_model_consistency(advisory, warnings, db_ok=db_ok)
    _advisory_embedding_model_drift(advisory, warnings, db_ok=db_ok, verbose=verbose)
    _advisory_llm_provider_env(advisory, warnings)
    _advisory_outbox_unbound_publishes(advisory, warnings)
    _advisory_outbox_queue_depths(advisory, warnings)
    _advisory_outbox_reclaims(advisory, warnings)
    artifact_backend_active = _advisory_vector_backend(advisory, warnings)
    _advisory_qdrant_api_key(advisory, warnings, verbose=verbose)
    _advisory_qdrant_artifact_index(
        advisory, warnings, artifact_backend_active=artifact_backend_active
    )
    _advisory_csrf_cookie(advisory, warnings)
    _advisory_workflow_definitions(warnings, db_ok=db_ok)


def _strict_readiness() -> bool:
    """Read the ADR-010 §6 feature flag (default: fail-closed strict).

    An unset/empty value is strict; only an explicit ``false`` yields the
    degraded-200 fallback mode.
    """
    return bool(getattr(django_settings, "HEALTH_STRICT_READINESS", True))


def _json_safe_memory(value: object) -> object:
    """Return a JSON-safe copy of a memory envelope.

    CWE-209: ``/health`` is reachable without authentication, so the raw
    backend probe ``detail`` is dropped (the admin health endpoint keeps the
    full envelope). Every other value is reduced to JSON primitives so a
    misbehaving or mocked backend can never turn the probe into a 500.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {
            str(key): _json_safe_memory(item)
            for key, item in value.items()
            if key != "detail"
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe_memory(item) for item in value]
    return None


def _readiness_payload(*, verbose: bool = False) -> tuple[dict, int]:
    """Build the ``/health/ready`` body and HTTP status (ADR-010 §2/§4/§6).

    ``dependencies`` lists every non-``ok`` check — including an optional
    ``degraded`` backend, so the state stays observable — but only a genuine
    mandatory failure (any value other than ``ok``/``degraded``) may drive the
    503. ADR-020 §4: a configured-but-unreachable Qdrant backend is
    ``degraded`` at HTTP 200 and never turns readiness red.

    ``verbose`` (``GET /health/ready?verbose=1``) additionally runs the
    aggregate-only advisories (``embedding_model_drift``, T-A0-6) and publishes
    the Qdrant key advisories. Without it those keys are absent and the probe
    costs exactly what it did before.
    """
    required = _run_required_checks()
    checks = {
        name: _required_check_state(required.get(name))
        for name in _REQUIRED_CHECK_NAMES
    }
    dependencies = [
        {
            "name": name,
            "status": required.get(name, "down"),
            "detail": _dependency_detail(required.get(name)),
        }
        for name in _REQUIRED_CHECK_NAMES
        if required.get(name) != "ok"
    ]
    # ADR-020 §4: only a genuine mandatory failure fails readiness. ``degraded``
    # is the optional Qdrant memory backend and stays a 200 signal.
    required_failed = any(
        required.get(name) not in ("ok", "degraded")
        for name in _REQUIRED_CHECK_NAMES
    )

    warnings: list[str] = []
    advisory: dict[str, str] = {}
    _collect_advisory(
        advisory, warnings, db_ok=required.get("database") == "ok", verbose=verbose
    )

    if dependencies:
        status_value = "degraded"
        http_status = 503 if (required_failed and _strict_readiness()) else 200
    elif warnings:
        status_value = "warning"
        http_status = 200
    else:
        status_value = "ok"
        http_status = 200

    # #2732: surface the backend-neutral memory SLO/capability snapshot as a
    # dedicated memory component. Scope-less (no tenant on /health) so the queue
    # counters stay null/unknown rather than invented; the tenant-scoped view is
    # the System-Admin derivation health endpoint. Cached, never raises.
    memory_component: dict[str, object] = {}
    try:
        from memory.health import envelope as memory_envelope

        memory_component = _json_safe_memory(memory_envelope())
    except Exception as exc:  # noqa: BLE001 - health endpoint must never crash
        logger.warning("Health check: memory envelope failed - %s", exc)
        memory_component = {"ok": False, "degraded": True}

    return {
        "status": status_value,
        "checks": checks,
        "warnings": warnings,
        "dependencies": dependencies,
        "advisory": advisory,
        "memory": memory_component,
    }, http_status


def _sunset_header_value(raw: str | None = None) -> str:
    """Return the ``Sunset`` HTTP-date for a deprecated endpoint (ADR-010 §3).

    ``raw`` is an ISO-8601 date, or an operator-supplied RFC 1123 date that is
    passed through unchanged. When omitted, the historical ``/health/`` alias
    sunset (``HEALTH_ALIAS_SUNSET``, ADR-010 §3) is used, preserving the
    original caller's behaviour. The ADR-014 §5 import contract passes its own
    ``IMPORT_CONTRACT_SUNSET`` (see :data:`sunset_header_value`).
    """
    if raw is None:
        raw = getattr(django_settings, "HEALTH_ALIAS_SUNSET", "2027-04-01")
    try:
        parsed = _dt.datetime.fromisoformat(str(raw))
    except ValueError:
        # An operator-supplied RFC 1123 date is passed through unchanged.
        return str(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.UTC)
    return _email_utils.format_datetime(parsed, usegmt=True)


#: Public alias for other deprecated endpoints that advertise a ``Sunset``
#: header (ADR-014 §5 import contract). Kept as an alias so the ADR-010
#: ``HealthAliasView`` call site and its tests are unchanged.
sunset_header_value = _sunset_header_value


class HealthLivenessView(View):
    """``GET /health/live`` — liveness: always 200, no dependency probe.

    Cheap and restart-safe: it never touches DB, cache, worker or beat, so a
    dependency outage cannot mark the container "dead" (ADR-010 §1).
    """

    def get(self, request):
        return JsonResponse({"status": "ok", "checks": {}}, status=200)


class HealthReadinessView(View):
    """``GET /health/ready`` — fail-closed readiness (ADR-010 §2/§4/§6)."""

    def get(self, request):
        # ``?verbose=1`` opts into the aggregate-only advisories (T-A0-6); the
        # probe stays cheap by default. Any other value (including a bare
        # ``?verbose``) means "not verbose".
        verbose = request.GET.get("verbose") == "1"
        payload, http_status = _readiness_payload(verbose=verbose)
        return JsonResponse(payload, status=http_status)


class HealthAliasView(HealthReadinessView):
    """``GET /health/`` — deprecated alias for ``/health/ready`` (ADR-010 §3).

    Inherits the readiness semantics so the existing compose probe goes red on a
    mandatory dependency outage, and advertises the deprecation via headers.
    """

    def get(self, request):
        response = super().get(request)
        response["Deprecation"] = "true"
        response["Sunset"] = _sunset_header_value()
        return response


#: Backward-compatible name for the public root view: the root URLconf imported
#: ``HealthView`` before the ADR-010 split into live/ready.
HealthView = HealthAliasView

__all__ = [
    "HealthAliasView",
    "HealthLivenessView",
    "HealthReadinessView",
    "HealthView",
    "sunset_header_value",
]
