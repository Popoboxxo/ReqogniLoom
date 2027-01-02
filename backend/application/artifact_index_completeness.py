"""Backend-neutral artifact-index completeness SLO (issue #2738).

The Qdrant artifact index can be only partially populated -- a failed backfill
left e.g. 64 of 296 canonical entities indexed while every search request
still reported ``degraded=False``. This module is the single, backend-neutral
answer to "how complete is the artifact vector index?":

* :class:`IndexCompleteness` is the contract every surface (admin settings,
  search payload, management command, health wiring, reconcile task) reads.
  It reports ``indexed_count`` / ``total_count`` / ``missing_count`` /
  ``extra_count`` / ``drift_count`` / ``sparse_ready`` /
  ``last_reconcile_at`` / ``drift`` and a tri-state ``complete`` plus a stable
  ``partial_reason`` token.
* pgvector (the default) has no external index -- the Postgres ``embedding``
  columns ARE the index -- so it reports an explicit **not-applicable**
  contract with ``None`` counts instead of invented numbers.
* Qdrant specifics (collection names, scroll/count/get_collection) live behind
  the registered index inspector
  (:class:`application.artifact_vector_store.QdrantIndexInspector`); this
  module never imports ``qdrant_client`` and never branches on Qdrant request
  details beyond the plugin's declared ``indexing_required`` capability.

Two measurement depths share one contract:

* ``exact=False`` (counts probe): 18 cheap ``COUNT`` queries plus one
  collection metadata call per workspace. This is what the search path and the
  admin read surface use, cached for a short TTL. ``drift_count``/``extra_count``
  are then ``None`` and ``gap`` is empty -- the numbers are coverage counts,
  not an id-level audit.
* ``exact=True``: scrolls every point id/payload and renders every canonical
  row's ``content_sha256`` to compute the exact missing/drifted/orphan gap.
  Used by ``manage.py reconcile_artifact_index --check`` and the reconcile
  service before it backfills.

Status recording (issue #2738 "status recording"): every reconcile run stores
its final completeness report under a cache key (shared Redis cache in
deployed stacks, LocMem in tests) via :func:`store_status`; the admin service
reads that snapshot without touching Qdrant. Cache reads/writes are best
effort and never break a caller.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import UUID

from django.core.cache import cache
from django.utils import timezone

from application.artifact_indexer import SOURCES, tenant_scope
from application.vector_backends import (
    DEFAULT_ARTIFACT_VECTOR_BACKEND,
    QDRANT_ARTIFACT_BACKEND,
    get_vector_backend_plugin,
    resolve_artifact_vector_backend_name,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Stable wire tokens (shared with REST/MCP payloads and health advisory).
# ---------------------------------------------------------------------------

#: pgvector: no external index, the SLO does not apply.
REASON_NOT_APPLICABLE = "external_index_not_required"
#: Qdrant selected but unreachable/misconfigured during the probe.
REASON_BACKEND_UNAVAILABLE = "backend_unavailable"
#: No measurement/reconcile snapshot exists yet.
REASON_NEVER_MEASURED = "never_measured"
#: Canonical entities exist but their collection/points are missing.
REASON_INDEX_INCOMPLETE = "index_incomplete"
#: Points exist whose canonical entity no longer exists (orphans).
REASON_ORPHAN_POINTS = "orphan_points"
#: Stored point payload hash/model differs from the canonical row.
REASON_EMBEDDING_DRIFT = "embedding_drift"
#: The collection does not declare the bm25 sparse vector the hybrid leg uses.
REASON_SPARSE_MISSING = "sparse_vector_missing"
#: The requested backend name has no registered plugin.
REASON_UNKNOWN_BACKEND = "unknown_backend"
#: The workspace scope could not be resolved to a tenant.
REASON_SCOPE_UNRESOLVED = "scope_unresolved"

#: Stable ``degraded_reason`` token the search payload carries for a partial
#: index (distinct from ``qdrant_unavailable`` / ``cross_type_query_failed``).
SEARCH_PARTIAL_INDEX_REASON = "partial_index"

#: Cache key namespace; bump when the stored snapshot shape changes.
_STATUS_KEY_PREFIX = "reqlo:artifact-index:v1:status:"
_PROBE_KEY_PREFIX = "reqlo:artifact-index:v1:probe:"
_LOCK_KEY_PREFIX = "reqlo:artifact-index:v1:lock:"

#: Reconcile snapshots are operational state: survive a normal cache TTL but
#: do not pin Redis forever. Seven days.
STATUS_TTL_SECONDS = 7 * 24 * 3600
#: Search/admin coverage probes are short-lived: a backfill must become
#: visible within a minute without re-scanning on every search request.
PROBE_TTL_SECONDS = 60
#: Tenant-global probes (N collections) are a little more expensive.
GLOBAL_PROBE_TTL_SECONDS = 120

#: How many gap entries the public contract retains. Counters stay exact
#: regardless of this sample cap.
DEFAULT_GAP_LIMIT = 200
#: DB/scroll chunk size.
DEFAULT_BATCH_SIZE = 200


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


@dataclass
class IndexCompleteness:
    """Backend-neutral index completeness report.

    Tri-state ``complete``:

    * ``True`` -- the exact/count probe found full coverage (and, in exact
      mode, no drift or orphans);
    * ``False`` -- a concrete gap exists (``missing_count``/... explain it);
    * ``None`` -- unknown: backend unavailable, never measured, or a probe
      error. Callers must render "unknown", never "complete".

    All counts are ``None`` when the backend cannot be inspected or when the
    SLO does not apply -- the service never fabricates zeros for pgvector.
    """

    backend: str
    #: Whether an external index inspector exists for this backend.
    supported: bool
    #: Whether the completeness SLO applies at all (False for pgvector).
    applicable: bool
    complete: bool | None
    #: True for an id-level exact scan; False for the cheap count probe.
    exact: bool = True
    #: Canonical indexable entities that currently carry a matching point
    #: (exact mode), or the approximate collection point count (counts mode).
    indexed_count: int | None = None
    #: Denominator: indexable canonical entities (exact) / canonical rows
    #: counted (counts).
    total_count: int | None = None
    #: All canonical rows in scope, including intentionally unindexable ones
    #: (empty text, unresolved workspace). Exact mode only.
    canonical_count: int | None = None
    #: Canonical rows that can be indexed (non-empty text, workspace resolved).
    eligible_count: int | None = None
    #: Eligible entities without a matching fresh point.
    missing_count: int | None = None
    #: Canonical rows that can never be indexed (empty text, ...).
    unindexable_count: int | None = None
    #: Points with no surviving canonical entity. Exact mode only.
    extra_count: int | None = None
    #: Matching points whose content/embedding-model signature is stale.
    drift_count: int | None = None
    #: Convenience bool: True when drift was detected, False when exact/count
    #: probe saw none, None when unknown.
    drift: bool | None = None
    #: Whether the collection declares the bm25 sparse vector; None = unknown.
    sparse_ready: bool | None = None
    #: Timestamp of the last reconcile run (ISO-8601), if recorded.
    last_reconcile_at: str | None = None
    #: Terminal status of the last reconcile run (complete/partial/failed/...).
    last_reconcile_status: str | None = None
    #: Primary stable reason token; "" when complete/applicable-but-clean.
    partial_reason: str | None = None
    #: Every reason that applies, in detection order.
    reasons: list[str] = field(default_factory=list)
    #: ``{"tenant_id": ..., "workspace_id": ...}`` (None = whole instance).
    scope: dict[str, str | None] = field(default_factory=dict)
    #: Bounded sample of ``{entity_type, entity_id, reason}`` gap entries.
    gap: list[dict[str, str]] = field(default_factory=list)
    #: ISO timestamp of this measurement.
    checked_at: str = ""
    #: Non-secret error class/message when the probe itself failed.
    error: str | None = None
    #: Extra run metadata (processed/failed/remaining, ...) from reconcile.
    last_run: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (datetimes are already ISO strings)."""
        return asdict(self)


# ---------------------------------------------------------------------------
# Scope / cache status
# ---------------------------------------------------------------------------


def scope_key(
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
) -> str:
    """Stable cache-key suffix for a tenant/workspace scope."""
    if workspace_id is not None:
        return f"t:{tenant_id or 'none'}:w:{workspace_id}"
    if tenant_id is not None:
        return f"t:{tenant_id}:all"
    return "global"


def _cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception:  # noqa: BLE001 - cache outage must not break reads
        logger.debug("artifact index cache get failed for %s", key, exc_info=True)
        return None


def _cache_set(key: str, value: Any, timeout: int) -> None:
    try:
        cache.set(key, value, timeout)
    except Exception:  # noqa: BLE001 - status is best-effort operational state
        logger.debug("artifact index cache set failed for %s", key, exc_info=True)


def load_status(
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Return the last reconcile snapshot for a scope, or ``None``."""
    return _cache_get(_STATUS_KEY_PREFIX + scope_key(tenant_id, workspace_id))


def store_status(
    report: dict[str, Any],
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
) -> None:
    """Persist a reconcile report as the scope's latest status snapshot."""
    _cache_set(
        _STATUS_KEY_PREFIX + scope_key(tenant_id, workspace_id),
        report,
        STATUS_TTL_SECONDS,
    )


def load_probe(
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
) -> dict[str, Any] | None:
    """Return the cached short-lived coverage probe for a scope."""
    return _cache_get(_PROBE_KEY_PREFIX + scope_key(tenant_id, workspace_id))


def store_probe(
    payload: dict[str, Any],
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
    *,
    timeout: int = PROBE_TTL_SECONDS,
) -> None:
    """Cache a coverage probe (search/admin read path)."""
    _cache_set(
        _PROBE_KEY_PREFIX + scope_key(tenant_id, workspace_id), payload, timeout
    )


def acquire_lock(scope: str, token: str, ttl_seconds: int) -> bool:
    """Idempotent run lock via cache ``add`` (False when a run is active)."""
    try:
        return bool(cache.add(_LOCK_KEY_PREFIX + scope, token, ttl_seconds))
    except Exception:  # noqa: BLE001 - no cache: allow the run, do not dead-lock
        logger.warning("artifact index lock unavailable; proceeding without lock")
        return True


def release_lock(scope: str, token: str) -> None:
    """Release the scope lock only when this token still owns it."""
    key = _LOCK_KEY_PREFIX + scope
    try:
        if cache.get(key) == token:
            cache.delete(key)
    except Exception:  # noqa: BLE001 - a TTL-expired lock needs no cleanup
        logger.debug("artifact index lock release failed for %s", scope, exc_info=True)


def force_release_lock(scope: str) -> None:
    """Unconditionally clear a scope lock (operator ``--force`` path)."""
    key = _LOCK_KEY_PREFIX + scope
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001 - best-effort operator action
        logger.debug("artifact index force-unlock failed for %s", scope, exc_info=True)


# ---------------------------------------------------------------------------
# Backend resolution
# ---------------------------------------------------------------------------


def _active_backend() -> tuple[str, Any]:
    name = resolve_artifact_vector_backend_name()
    plugin = get_vector_backend_plugin(name)
    if plugin is None:
        # Unknown selector: the registry/diagnostic already reports this; the
        # completeness contract carries the same stable token.
        return name, None
    return name, plugin


def _not_applicable(
    backend: str,
    scope: dict[str, str | None],
    *,
    reason: str = REASON_NOT_APPLICABLE,
) -> IndexCompleteness:
    return IndexCompleteness(
        backend=backend or DEFAULT_ARTIFACT_VECTOR_BACKEND,
        supported=False,
        applicable=False,
        complete=None,
        exact=True,
        partial_reason=reason,
        reasons=[reason],
        scope=scope,
        checked_at=timezone.now().isoformat(),
    )


def _unknown_backend(
    backend: str, scope: dict[str, str | None]
) -> IndexCompleteness:
    return IndexCompleteness(
        backend=backend,
        supported=False,
        applicable=False,
        complete=None,
        partial_reason=REASON_UNKNOWN_BACKEND,
        reasons=[REASON_UNKNOWN_BACKEND],
        scope=scope,
        checked_at=timezone.now().isoformat(),
        error=f"no vector backend plugin registered for {backend!r}",
    )


def _error_completeness(
    backend: str,
    scope: dict[str, str | None],
    exc: Exception,
    *,
    exact: bool,
) -> IndexCompleteness:
    return IndexCompleteness(
        backend=backend,
        supported=True,
        applicable=True,
        complete=None,
        exact=exact,
        partial_reason=REASON_BACKEND_UNAVAILABLE,
        reasons=[REASON_BACKEND_UNAVAILABLE],
        scope=scope,
        checked_at=timezone.now().isoformat(),
        error=f"{type(exc).__name__}: {str(exc)[:300]}",
    )


def _scope_dict(
    tenant_id: UUID | str | None, workspace_id: UUID | str | None
) -> dict[str, str | None]:
    return {
        "tenant_id": str(tenant_id) if tenant_id is not None else None,
        "workspace_id": str(workspace_id) if workspace_id is not None else None,
    }


def _resolve_tenant_id(
    tenant_id: UUID | str | None, workspace_id: UUID | str | None
) -> UUID | str | None:
    """Resolve the owning tenant from a workspace when the caller omitted it."""
    if tenant_id is not None or workspace_id is None:
        return tenant_id
    from persistence.models import Workspace  # lazy: app registry ready at call time

    manager = getattr(Workspace, "unscoped", Workspace.objects)
    row = (
        manager.filter(id=workspace_id)
        .values("tenant_id")
        .first()
    )
    return row["tenant_id"] if row else None


def _workspace_ids(tenant_id: UUID | str) -> list[UUID]:
    """All workspace ids of a tenant, ordered for deterministic scans."""
    from persistence.models import Workspace

    with tenant_scope(tenant_id):
        return list(
            Workspace.objects.filter(tenant_id=tenant_id)
            .order_by("id")
            .values_list("id", flat=True)
        )


def _all_tenant_ids() -> list[UUID]:
    from persistence.models import Tenant

    return list(Tenant.objects.all().order_by("slug").values_list("id", flat=True))


def _entity_types(entity_types: list[str] | tuple[str, ...] | None) -> list[str]:
    types = list(entity_types) if entity_types else list(SOURCES)
    unknown = [name for name in types if name not in SOURCES]
    if unknown:
        raise ValueError(f"unknown indexed entity type(s): {', '.join(unknown)}")
    return types


# ---------------------------------------------------------------------------
# Canonical universe + exact workspace scan
# ---------------------------------------------------------------------------


def _render_canonical(
    entity_type: str, row: Any
) -> tuple[UUID | None, str] | None:
    """Return ``(workspace_id, content_sha256)`` for one row, or None if unindexable."""
    spec = SOURCES[entity_type]
    workspace_id = spec.workspace(row)
    if workspace_id is None:
        return None
    text = spec.render(row)
    if not text or not str(text).strip():
        return None
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return workspace_id, digest


def _canonical_queryset(entity_type: str, workspace_id: UUID | str) -> Any:
    """The same tenant/workspace universe the backfill command walks."""
    spec = SOURCES[entity_type]
    queryset = spec.model().objects.all()
    if spec.select_related:
        queryset = queryset.select_related(*spec.select_related)
    workspace_field = (
        "source__workspace_id" if entity_type == "TraceLink" else "workspace_id"
    )
    return queryset.filter(**{workspace_field: workspace_id})


@dataclass
class WorkspaceScan:
    """Internal exact-scan result for one workspace collection."""

    collection_exists: bool = False
    sparse_ready: bool | None = None
    canonical_count: int = 0
    eligible_count: int = 0
    unindexable_count: int = 0
    indexed_count: int = 0
    missing_count: int = 0
    drift_count: int = 0
    extra_count: int = 0
    points_seen: int = 0
    gap: list[dict[str, str]] = field(default_factory=list)
    #: Full missing/drift ref list for the reconcile planner.
    pending: list[dict[str, str]] = field(default_factory=list)

    def add_gap(self, limit: int, entry: dict[str, str]) -> None:
        if len(self.gap) < limit:
            self.gap.append(entry)


def _current_model_id() -> str:
    from llm_adapter.embedding_service import current_embedding_model_id

    return str(current_embedding_model_id() or "")


def scan_workspace_plan(
    tenant_id: UUID | str,
    workspace_id: UUID | str,
    *,
    inspector: Any,
    entity_types: list[str] | tuple[str, ...] | None = None,
    check_drift: bool = True,
    gap_limit: int = DEFAULT_GAP_LIMIT,
    batch_size: int = DEFAULT_BATCH_SIZE,
    keep_pending: bool = True,
) -> WorkspaceScan:
    """Compute the exact missing/drifted/orphan gap for one workspace.

    Runs inside :func:`tenant_scope`. The canonical side renders every row's
    indexed text (cheap SHA-256; no embedding call); the index side scrolls
    every point with its payload. The returned ``pending`` list is the full
    work plan for :func:`application.artifact_index_reconcile.reconcile_index`.
    """
    types = _entity_types(entity_types)
    model_id = _current_model_id()
    scan = WorkspaceScan()

    # --- Canonical universe -------------------------------------------------
    # key=(entity_type, entity_id) -> content hash
    canonical: dict[tuple[str, str], str] = {}
    with tenant_scope(tenant_id):
        for entity_type in types:
            queryset = _canonical_queryset(entity_type, workspace_id)
            for row in queryset.iterator(chunk_size=batch_size):
                scan.canonical_count += 1
                rendered = _render_canonical(entity_type, row)
                if rendered is None:
                    scan.unindexable_count += 1
                    scan.add_gap(
                        gap_limit,
                        {
                            "entity_type": entity_type,
                            "entity_id": str(getattr(row, "pk", "")),
                            "reason": "unindexable",
                        },
                    )
                    continue
                _row_workspace, digest = rendered
                scan.eligible_count += 1
                canonical[(entity_type, str(row.pk))] = digest

    # --- Indexed universe ---------------------------------------------------
    overview = _safe_overview(inspector, tenant_id, workspace_id)
    scan.collection_exists = bool(overview.get("exists"))
    scan.sparse_ready = overview.get("sparse_ready")

    indexed_keys: set[tuple[str, str]] = set()
    if scan.collection_exists:
        for point_id, payload in inspector.iter_points(
            tenant_id, workspace_id, batch_size=batch_size
        ):
            scan.points_seen += 1
            entity_type = str(payload.get("entity_type") or "")
            entity_id = str(payload.get("entity_id") or point_id or "")
            key = (entity_type, entity_id)
            if not entity_type or not entity_id:
                # A point outside the artifact payload contract: orphan-ish.
                scan.extra_count += 1
                scan.add_gap(
                    gap_limit,
                    {
                        "entity_type": entity_type or "_unknown",
                        "entity_id": entity_id,
                        "reason": "unclassified_point",
                    },
                )
                continue
            indexed_keys.add(key)
            expected_hash = canonical.get(key)
            if expected_hash is None:
                scan.extra_count += 1
                scan.add_gap(
                    gap_limit,
                    {
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "reason": REASON_ORPHAN_POINTS,
                    },
                )
                continue
            stored_hash = str(payload.get("content_sha256") or "")
            stored_model = str(payload.get("embedding_model") or "")
            drifted = check_drift and (
                stored_hash != expected_hash
                or (bool(model_id) and stored_model != model_id)
            )
            if drifted:
                scan.drift_count += 1
                scan.add_gap(
                    gap_limit,
                    {
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "reason": REASON_EMBEDDING_DRIFT,
                    },
                )
                if keep_pending:
                    scan.pending.append(
                        {
                            "entity_type": entity_type,
                            "entity_id": entity_id,
                            "reason": REASON_EMBEDDING_DRIFT,
                        }
                    )
            else:
                scan.indexed_count += 1

    # --- Missing canonical entities ----------------------------------------
    for (entity_type, entity_id), _digest in canonical.items():
        if (entity_type, entity_id) in indexed_keys:
            continue
        scan.missing_count += 1
        scan.add_gap(
            gap_limit,
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "reason": "missing_point",
            },
        )
        if keep_pending:
            scan.pending.append(
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "reason": "missing_point",
                }
            )

    return scan


def _safe_overview(
    inspector: Any, tenant_id: UUID | str, workspace_id: UUID | str
) -> dict[str, Any]:
    """Inspector overview with a safe fallback (older/fake inspectors)."""
    try:
        overview = inspector.collection_overview(tenant_id, workspace_id)
        if isinstance(overview, dict):
            return overview
    except Exception:  # noqa: BLE001 - probe must survive client differences
        logger.debug("collection_overview failed", exc_info=True)
    # Fallback for inspectors that predate collection_overview.
    try:
        exists = inspector.collection_exists(tenant_id, workspace_id)
    except Exception:  # noqa: BLE001
        exists = False
    sparse = None
    count = None
    if exists:
        try:
            sparse = inspector.sparse_ready(tenant_id, workspace_id)
        except Exception:  # noqa: BLE001
            sparse = None
        try:
            count = inspector.points_count_metadata(tenant_id, workspace_id)
        except Exception:  # noqa: BLE001
            count = None
    return {"exists": exists, "points_count": count, "sparse_ready": sparse}


def _completeness_from_scan(
    scan: WorkspaceScan,
    *,
    backend: str,
    tenant_id: UUID | str | None,
    workspace_id: UUID | str | None,
    last_status: dict[str, Any] | None = None,
) -> IndexCompleteness:
    reasons: list[str] = []
    if scan.missing_count:
        reasons.append(REASON_INDEX_INCOMPLETE)
    if scan.extra_count:
        reasons.append(REASON_ORPHAN_POINTS)
    if scan.drift_count:
        reasons.append(REASON_EMBEDDING_DRIFT)
    if scan.sparse_ready is False and scan.eligible_count:
        reasons.append(REASON_SPARSE_MISSING)
    complete = not (
        scan.missing_count or scan.extra_count or scan.drift_count
    )
    last_reconcile_at = None
    last_reconcile_status = None
    last_run = None
    if isinstance(last_status, dict):
        last_reconcile_at = last_status.get("finished_at") or last_status.get(
            "last_reconcile_at"
        )
        last_reconcile_status = last_status.get("status")
        last_run = last_status.get("run") or {
            key: last_status.get(key)
            for key in ("processed", "succeeded", "failed", "remaining")
            if key in last_status
        }
    return IndexCompleteness(
        backend=backend,
        supported=True,
        applicable=True,
        complete=complete,
        exact=True,
        indexed_count=scan.indexed_count,
        total_count=scan.eligible_count,
        canonical_count=scan.canonical_count,
        eligible_count=scan.eligible_count,
        missing_count=scan.missing_count,
        unindexable_count=scan.unindexable_count,
        extra_count=scan.extra_count,
        drift_count=scan.drift_count,
        drift=(scan.drift_count > 0),
        sparse_ready=scan.sparse_ready,
        last_reconcile_at=last_reconcile_at,
        last_reconcile_status=last_reconcile_status,
        partial_reason=reasons[0] if reasons else "",
        reasons=reasons,
        scope=_scope_dict(tenant_id, workspace_id),
        gap=scan.gap,
        checked_at=timezone.now().isoformat(),
        last_run=last_run or None,
    )


# ---------------------------------------------------------------------------
# Cheap count probes
# ---------------------------------------------------------------------------


def _count_canonical(
    tenant_id: UUID | str,
    workspace_id: UUID | str | None,
    entity_types: list[str],
) -> int:
    total = 0
    with tenant_scope(tenant_id):
        for entity_type in entity_types:
            queryset = SOURCES[entity_type].model().objects.all()
            workspace_field = (
                "source__workspace_id" if entity_type == "TraceLink" else "workspace_id"
            )
            if workspace_id is not None:
                queryset = queryset.filter(**{workspace_field: workspace_id})
            total += queryset.count()
    return total


def _counts_workspace(
    tenant_id: UUID | str,
    workspace_id: UUID | str,
    *,
    inspector: Any,
    backend: str,
    entity_types: list[str],
    last_status: dict[str, Any] | None,
) -> IndexCompleteness:
    total = _count_canonical(tenant_id, workspace_id, entity_types)
    overview = _safe_overview(inspector, tenant_id, workspace_id)
    exists = bool(overview.get("exists"))
    points = overview.get("points_count")
    sparse = overview.get("sparse_ready")
    indexed = int(points) if isinstance(points, int) else None
    missing = max(0, total - indexed) if indexed is not None else None
    reasons: list[str] = []
    complete: bool | None
    if total == 0 and not exists:
        # Empty workspace: nothing to index, no collection needed yet.
        complete = True
    elif not exists:
        complete = False
        reasons.append(REASON_INDEX_INCOMPLETE)
    elif indexed is None:
        complete = None
        reasons.append(REASON_BACKEND_UNAVAILABLE)
    else:
        complete = indexed >= total
        if not complete:
            reasons.append(REASON_INDEX_INCOMPLETE)
    if sparse is False and total:
        reasons.append(REASON_SPARSE_MISSING)
    return IndexCompleteness(
        backend=backend,
        supported=True,
        applicable=True,
        complete=complete,
        exact=False,
        indexed_count=indexed,
        total_count=total,
        canonical_count=total,
        eligible_count=None,
        missing_count=missing,
        sparse_ready=sparse,
        partial_reason=reasons[0] if reasons else "",
        reasons=reasons,
        scope=_scope_dict(tenant_id, workspace_id),
        checked_at=timezone.now().isoformat(),
        **_last_fields(last_status),
    )


def _last_fields(last_status: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(last_status, dict):
        return {}
    return {
        "last_reconcile_at": last_status.get("finished_at")
        or last_status.get("last_reconcile_at"),
        "last_reconcile_status": last_status.get("status"),
        "last_run": last_status.get("run"),
    }


def _counts_tenant(
    tenant_id: UUID | str,
    *,
    inspector: Any,
    backend: str,
    entity_types: list[str],
    last_status: dict[str, Any] | None,
) -> IndexCompleteness:
    """Tenant-wide cheap probe: 18 tenant counts + one overview per workspace."""
    total = _count_canonical(tenant_id, None, entity_types)
    workspaces = _workspace_ids(tenant_id)
    points_total = 0
    sparse_values: list[bool | None] = []
    any_collection = False
    overview_errors = 0
    for workspace_id in workspaces:
        overview = _safe_overview(inspector, tenant_id, workspace_id)
        if overview.get("exists"):
            any_collection = True
        count = overview.get("points_count")
        if isinstance(count, int):
            points_total += count
        elif overview.get("exists"):
            overview_errors += 1
        sparse_values.append(overview.get("sparse_ready"))

    # No artifact collection at all means zero indexed points (the rollout
    # order was ignored / nothing backfilled), not an unknown probe.
    indexed: int | None = points_total if any_collection else 0
    sparse_ready: bool | None
    if not sparse_values:
        sparse_ready = None
    elif all(value is True for value in sparse_values if value is not None) and any(
        value is not None for value in sparse_values
    ):
        sparse_ready = True
    elif any(value is False for value in sparse_values):
        sparse_ready = False
    else:
        sparse_ready = None

    reasons: list[str] = []
    missing = max(0, total - indexed)
    complete: bool | None = indexed >= total
    if not complete:
        reasons.append(REASON_INDEX_INCOMPLETE)
    if sparse_ready is False and total:
        reasons.append(REASON_SPARSE_MISSING)
    return IndexCompleteness(
        backend=backend,
        supported=True,
        applicable=True,
        complete=complete,
        exact=False,
        indexed_count=indexed,
        total_count=total,
        canonical_count=total,
        missing_count=missing,
        sparse_ready=sparse_ready,
        partial_reason=reasons[0] if reasons else "",
        reasons=reasons,
        scope=_scope_dict(tenant_id, None),
        checked_at=timezone.now().isoformat(),
        **_last_fields(last_status),
    )


# ---------------------------------------------------------------------------
# Public measurement entry point
# ---------------------------------------------------------------------------


def measure_completeness(
    *,
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
    entity_types: list[str] | tuple[str, ...] | None = None,
    exact: bool = True,
    check_drift: bool = True,
    gap_limit: int = DEFAULT_GAP_LIMIT,
    inspector: Any = None,
) -> IndexCompleteness:
    """Measure index completeness for a workspace, tenant or whole instance.

    Never raises for backend/connectivity problems: those become an
    :attr:`IndexCompleteness.error` report with ``complete=None``. Argument
    errors (unknown entity type) still raise ``ValueError``.
    """
    types = _entity_types(entity_types)
    backend, plugin = _active_backend()
    scope = _scope_dict(tenant_id, workspace_id)
    if plugin is None:
        return _unknown_backend(backend, scope)
    if not plugin.capabilities.indexing_required:
        return _not_applicable(backend, scope)

    resolved_tenant = _resolve_tenant_id(tenant_id, workspace_id)
    last_status = load_status(resolved_tenant, workspace_id)

    if inspector is None:
        try:
            inspector = plugin.create_index_inspector()
        except Exception as exc:  # noqa: BLE001 - construction failure = unavailable
            return _error_completeness(backend, scope, exc, exact=exact)
        if inspector is None:
            return _not_applicable(backend, scope)

    try:
        if workspace_id is not None and resolved_tenant is None:
            return IndexCompleteness(
                backend=backend,
                supported=True,
                applicable=True,
                complete=None,
                exact=exact,
                partial_reason=REASON_SCOPE_UNRESOLVED,
                reasons=[REASON_SCOPE_UNRESOLVED],
                scope=scope,
                checked_at=timezone.now().isoformat(),
                error=f"workspace {workspace_id} does not resolve to a tenant",
            )

        if workspace_id is not None and resolved_tenant is not None:
            if exact:
                scan = scan_workspace_plan(
                    resolved_tenant,
                    workspace_id,
                    inspector=inspector,
                    entity_types=types,
                    check_drift=check_drift,
                    gap_limit=gap_limit,
                )
                return _completeness_from_scan(
                    scan,
                    backend=backend,
                    tenant_id=resolved_tenant,
                    workspace_id=workspace_id,
                    last_status=last_status,
                )
            return _counts_workspace(
                resolved_tenant,
                workspace_id,
                inspector=inspector,
                backend=backend,
                entity_types=types,
                last_status=last_status,
            )

        if resolved_tenant is not None:
            if exact:
                return _measure_tenant_exact(
                    resolved_tenant,
                    inspector=inspector,
                    types=types,
                    check_drift=check_drift,
                    gap_limit=gap_limit,
                    last_status=last_status,
                )
            return _counts_tenant(
                resolved_tenant,
                inspector=inspector,
                backend=backend,
                entity_types=types,
                last_status=last_status,
            )

        # Whole instance (admin explicit measure / global reconcile).
        return _measure_instance(
            inspector=inspector,
            types=types,
            exact=exact,
            check_drift=check_drift,
            gap_limit=gap_limit,
        )
    except Exception as exc:  # noqa: BLE001 - measurement must be safe to display
        logger.warning("artifact index completeness measurement failed: %s", exc)
        return _error_completeness(backend, scope, exc, exact=exact)


def _aggregate_scans(
    scans: list[tuple[UUID, UUID, WorkspaceScan]],
    *,
    backend: str,
    scope: dict[str, str | None],
    last_status: dict[str, Any] | None,
    gap_limit: int,
) -> IndexCompleteness:
    aggregate = WorkspaceScan()
    gap: list[dict[str, str]] = []
    sparse_seen = False
    sparse_all_true = True
    for _tenant_id, _workspace_id, scan in scans:
        aggregate.canonical_count += scan.canonical_count
        aggregate.eligible_count += scan.eligible_count
        aggregate.unindexable_count += scan.unindexable_count
        aggregate.indexed_count += scan.indexed_count
        aggregate.missing_count += scan.missing_count
        aggregate.drift_count += scan.drift_count
        aggregate.extra_count += scan.extra_count
        aggregate.points_seen += scan.points_seen
        for entry in scan.gap:
            if len(gap) < gap_limit:
                gap.append(entry)
        if scan.sparse_ready is not None:
            sparse_seen = True
            if scan.sparse_ready is False:
                sparse_all_true = False
    aggregate.gap = gap
    comp = _completeness_from_scan(
        aggregate,
        backend=backend,
        tenant_id=scope.get("tenant_id"),
        workspace_id=scope.get("workspace_id"),
        last_status=last_status,
    )
    comp.scope = scope
    if sparse_seen:
        comp.sparse_ready = True if sparse_all_true else False
    comp.gap = gap
    return comp


def _measure_tenant_exact(
    tenant_id: UUID | str,
    *,
    inspector: Any,
    types: list[str],
    check_drift: bool,
    gap_limit: int,
    last_status: dict[str, Any] | None,
) -> IndexCompleteness:
    backend = QDRANT_ARTIFACT_BACKEND
    scans: list[tuple[UUID, UUID, WorkspaceScan]] = []
    for workspace_id in _workspace_ids(tenant_id):
        scan = scan_workspace_plan(
            tenant_id,
            workspace_id,
            inspector=inspector,
            entity_types=types,
            check_drift=check_drift,
            gap_limit=gap_limit,
        )
        scans.append((UUID(str(tenant_id)), workspace_id, scan))
    return _aggregate_scans(
        scans,
        backend=backend,
        scope=_scope_dict(tenant_id, None),
        last_status=last_status,
        gap_limit=gap_limit,
    )


def _measure_instance(
    *,
    inspector: Any,
    types: list[str],
    exact: bool,
    check_drift: bool,
    gap_limit: int,
) -> IndexCompleteness:
    backend = QDRANT_ARTIFACT_BACKEND
    tenant_ids = _all_tenant_ids()
    if not exact:
        # Instance-wide cheap probe: sum tenant probes. Tenant iteration is
        # explicit here so each tenant's RLS/context boundary is honoured.
        totals = IndexCompleteness(
            backend=backend,
            supported=True,
            applicable=True,
            complete=True,
            exact=False,
            indexed_count=0,
            total_count=0,
            canonical_count=0,
            missing_count=0,
            scope=_scope_dict(None, None),
            checked_at=timezone.now().isoformat(),
        )
        indexed_sum = 0
        total_sum = 0
        sparse_values: list[bool | None] = []
        for tenant_id in tenant_ids:
            tenant_comp = _counts_tenant(
                tenant_id,
                inspector=inspector,
                backend=backend,
                entity_types=types,
                last_status=None,
            )
            if isinstance(tenant_comp.total_count, int):
                total_sum += tenant_comp.total_count
            if isinstance(tenant_comp.indexed_count, int):
                indexed_sum += tenant_comp.indexed_count
            sparse_values.append(tenant_comp.sparse_ready)
            if tenant_comp.complete is False:
                totals.complete = False
            if tenant_comp.complete is None:
                totals.complete = None
        totals.total_count = total_sum
        totals.canonical_count = total_sum
        totals.indexed_count = indexed_sum or None
        totals.missing_count = (
            max(0, total_sum - indexed_sum) if indexed_sum else total_sum
        )
        if any(value is False for value in sparse_values):
            totals.sparse_ready = False
        elif all(value is True for value in sparse_values if value is not None) and any(
            value is not None for value in sparse_values
        ):
            totals.sparse_ready = True
        else:
            totals.sparse_ready = None
        if totals.complete is False:
            totals.partial_reason = REASON_INDEX_INCOMPLETE
            totals.reasons = [REASON_INDEX_INCOMPLETE]
        return totals

    scans: list[tuple[UUID, UUID, WorkspaceScan]] = []
    for tenant_id in tenant_ids:
        for workspace_id in _workspace_ids(tenant_id):
            scan = scan_workspace_plan(
                tenant_id,
                workspace_id,
                inspector=inspector,
                entity_types=types,
                check_drift=check_drift,
                gap_limit=gap_limit,
            )
            scans.append((tenant_id, workspace_id, scan))
    return _aggregate_scans(
        scans,
        backend=backend,
        scope=_scope_dict(None, None),
        last_status=load_status(),
        gap_limit=gap_limit,
    )


# ---------------------------------------------------------------------------
# Search payload signal (cheap, cached, never raises to the caller)
# ---------------------------------------------------------------------------


def _search_probe(
    tenant_id: UUID | str | None,
    workspace_id: UUID | str | None,
) -> dict[str, Any] | None:
    """Return a cached/fresh cheap coverage probe for the search path."""
    cached = load_probe(tenant_id, workspace_id)
    if isinstance(cached, dict):
        return cached
    try:
        if workspace_id is not None:
            comp = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                exact=False,
            )
        elif tenant_id is not None:
            comp = measure_completeness(
                tenant_id=tenant_id, exact=False
            )
        else:
            # No scope at all: prefer the last global reconcile snapshot.
            status = load_status()
            return status if isinstance(status, dict) else None
    except Exception:  # noqa: BLE001 - search must survive probe problems
        logger.debug("search index probe failed", exc_info=True)
        return None
    payload = comp.to_dict()
    store_probe(
        payload,
        tenant_id,
        workspace_id,
        timeout=(
            GLOBAL_PROBE_TTL_SECONDS
            if workspace_id is None
            else PROBE_TTL_SECONDS
        ),
    )
    return payload


def _sparse_wire(value: bool | None) -> str:
    """Map the typed sparse flag to the shipped string wire contract."""
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "unknown"


def unknown_search_index_signal(
    *,
    served_backend: str,
    request_degraded: bool = False,
    request_degraded_reason: str = "",
) -> dict[str, Any]:
    """Neutral fallback when the coverage probe/signal itself fails.

    Returns the complete additive search-payload contract with unknown
    coverage. Never raises. Keeps request-level degraded state consistent
    while marking index coverage as unknown (not silently complete).
    """
    backend = served_backend or DEFAULT_ARTIFACT_VECTOR_BACKEND
    coverage: dict[str, Any] = {
        "backend": backend,
        "applicable": backend == QDRANT_ARTIFACT_BACKEND,
        "complete": None,
    }
    if backend == QDRANT_ARTIFACT_BACKEND:
        coverage["partial_reason"] = REASON_BACKEND_UNAVAILABLE
    return {
        "partial_index": None,
        "index_complete": None,
        "sparse_ready": "unknown",
        "degraded": bool(request_degraded),
        "degraded_reason": request_degraded_reason or "",
        "index_coverage": coverage,
    }


def search_index_signal(
    *,
    served_backend: str,
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
    request_partial: bool = False,
    request_degraded: bool = False,
    request_degraded_reason: str = "",
) -> dict[str, Any]:
    """Build the additive partial-coverage fields for REST/MCP search payloads.

    The search path must stay fast: this reads a short-TTL cached count probe
    (or the last reconcile snapshot for an unscoped call), never an exact
    scroll. Every failure degrades to the historical ``None``/unknown fields
    instead of raising.

    Returns a dict with ``partial_index``, ``index_complete``,
    ``sparse_ready``, ``degraded``, ``degraded_reason`` and an
    ``index_coverage`` block. The caller merges these into its payload.
    """
    neutral_coverage = {
        "backend": served_backend or DEFAULT_ARTIFACT_VECTOR_BACKEND,
        "applicable": False,
        "complete": None,
    }
    if served_backend != QDRANT_ARTIFACT_BACKEND:
        # pgvector (or a pgvector fallback): no external-index SLO. Keep the
        # historical search booleans (not partial / complete) so existing
        # clients and tests see no change; sparse is explicitly unknown.
        return {
            "partial_index": bool(request_partial),
            "index_complete": True,
            "sparse_ready": None,
            "degraded": bool(request_degraded),
            "degraded_reason": request_degraded_reason or "",
            "index_coverage": neutral_coverage,
        }

    probe = None
    try:
        probe = _search_probe(tenant_id, workspace_id)
    except Exception:  # noqa: BLE001 - belt-and-braces around the cache
        logger.debug("search index signal failed", exc_info=True)

    if not isinstance(probe, dict):
        return {
            "partial_index": None,
            "index_complete": None,
            "sparse_ready": "unknown",
            "degraded": bool(request_degraded),
            "degraded_reason": request_degraded_reason or "",
            "index_coverage": {
                "backend": QDRANT_ARTIFACT_BACKEND,
                "applicable": True,
                "complete": None,
                "partial_reason": REASON_BACKEND_UNAVAILABLE,
            },
        }

    # A stored reconcile report wraps the completeness contract under
    # ``completeness``; a direct probe is already the contract.
    if isinstance(probe.get("completeness"), dict):
        probe = probe["completeness"]

    complete = probe.get("complete")
    sparse_ready = probe.get("sparse_ready")
    reasons = probe.get("reasons") or []
    partial_reason = probe.get("partial_reason") or (
        SEARCH_PARTIAL_INDEX_REASON if complete is False else ""
    )

    partial_index: bool | None
    if complete is True:
        partial_index = bool(request_partial)
    elif complete is False:
        partial_index = True
    else:
        # Unknown: preserve a request-level partial flag, otherwise unknown.
        partial_index = True if request_partial else None

    degraded = bool(request_degraded) or complete is False
    degraded_reason = request_degraded_reason or (
        SEARCH_PARTIAL_INDEX_REASON if complete is False else ""
    )
    coverage = {
        key: probe.get(key)
        for key in (
            "backend",
            "applicable",
            "complete",
            "exact",
            "indexed_count",
            "total_count",
            "missing_count",
            "extra_count",
            "drift_count",
            "sparse_ready",
            "partial_reason",
            "reasons",
            "last_reconcile_at",
            "last_reconcile_status",
            "checked_at",
        )
        if key in probe
    }
    return {
        "partial_index": partial_index,
        "index_complete": complete if isinstance(complete, bool) else None,
        "sparse_ready": _sparse_wire(
            sparse_ready if isinstance(sparse_ready, bool) else None
        ),
        "degraded": degraded,
        "degraded_reason": degraded_reason,
        "index_coverage": coverage,
    }


# ---------------------------------------------------------------------------
# Admin/settings surface
# ---------------------------------------------------------------------------


def admin_index_completeness(
    *,
    live: bool = False,
    tenant_id: UUID | str | None = None,
    workspace_id: UUID | str | None = None,
) -> dict[str, Any]:
    """Completeness block for the artifact-vector settings service.

    ``live=False`` (default, used by the admin GET) returns the last recorded
    reconcile/probe snapshot and NEVER talks to Qdrant -- an admin settings
    read must stay fast and must not depend on Qdrant reachability.
    ``live=True`` runs the cheap count probe (operator/root wiring).
    """
    backend, plugin = _active_backend()
    scope = _scope_dict(tenant_id, workspace_id)
    if plugin is None:
        return _unknown_backend(backend, scope).to_dict()
    if not plugin.capabilities.indexing_required:
        return _not_applicable(backend, scope).to_dict()

    if live:
        return measure_completeness(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            exact=False,
        ).to_dict()

    recorded = load_status(tenant_id, workspace_id)
    if isinstance(recorded, dict):
        # Status snapshots are the full reconcile report; their "completeness"
        # block is the contract. Fall back to the report itself.
        completeness = recorded.get("completeness")
        if isinstance(completeness, dict):
            return completeness
        return recorded

    probe = load_probe(tenant_id, workspace_id)
    if isinstance(probe, dict):
        return probe

    return IndexCompleteness(
        backend=backend,
        supported=True,
        applicable=True,
        complete=None,
        exact=False,
        partial_reason=REASON_NEVER_MEASURED,
        reasons=[REASON_NEVER_MEASURED],
        scope=scope,
        checked_at=timezone.now().isoformat(),
    ).to_dict()


__all__ = [
    "DEFAULT_GAP_LIMIT",
    "REASON_BACKEND_UNAVAILABLE",
    "REASON_EMBEDDING_DRIFT",
    "REASON_INDEX_INCOMPLETE",
    "REASON_NEVER_MEASURED",
    "REASON_NOT_APPLICABLE",
    "REASON_ORPHAN_POINTS",
    "REASON_SCOPE_UNRESOLVED",
    "REASON_SPARSE_MISSING",
    "REASON_UNKNOWN_BACKEND",
    "SEARCH_PARTIAL_INDEX_REASON",
    "IndexCompleteness",
    "acquire_lock",
    "admin_index_completeness",
    "force_release_lock",
    "load_probe",
    "load_status",
    "measure_completeness",
    "release_lock",
    "scan_workspace_plan",
    "scope_key",
    "search_index_signal",
    "unknown_search_index_signal",
    "store_probe",
    "store_status",
]
