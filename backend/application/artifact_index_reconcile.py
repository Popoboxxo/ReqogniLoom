"""Idempotent artifact-index reconcile/backfill service (issue #2738).

The completeness contract in
:mod:`application.artifact_index_completeness` measures the gap; this module
closes it:

1. :func:`reconcile_index` scans the canonical DB universe against the active
   external vector store (exact id/payload comparison),
2. enqueues the missing/drifted entities into the EXISTING
   :class:`~application.artifact_indexer.ArtifactIndexer` write path (same
   embedding dispatch, signature skip, retries and metrics as
   ``manage.py index_artifact_vectors``), in bounded batches,
3. records the run as a status snapshot and (best-effort) audit entry, and
4. re-measures afterwards so the report carries the authoritative remaining
   gap -- "100% or exact gap".

Safety properties:

* **Idempotent:** a cache lock prevents overlapping runs for one scope; the
  indexer's ``content_sha256``/``embedding_model`` signature skip and Qdrant
  upsert-by-id make re-running safe. A run that hits the entity budget ends
  ``status="partial"`` with the exact ``remaining`` gap; the scheduled task
  (or another command invocation) continues.
* **Bounded:** ``max_entities`` caps embedding/upsert work per run; DB/scroll
  reads are chunked (``batch_size``).
* **Backend-neutral:** for pgvector (no external index) the run is an explicit
  no-op report (``status="unsupported"``), never a fabricated scan. Qdrant
  mechanics stay behind the inspector/write-store abstractions.
* **Tenant-safe:** every tenant is iterated explicitly and both isolation
  layers are armed per tenant (mirrors the backfill command).

The Celery task :data:`reconcile_artifact_index_task` wraps the service for
beat scheduling; the management command ``reconcile_artifact_index`` wraps it
for operators. Neither owns a URL.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from celery import shared_task
from django.utils import timezone

from application.artifact_index_completeness import (
    REASON_NOT_APPLICABLE,
    IndexCompleteness,
    acquire_lock,
    force_release_lock,
    measure_completeness,
    release_lock,
    scope_key,
    store_status,
)
from application.artifact_indexer import SOURCES, ArtifactIndexer, tenant_scope
from application.vector_backends import (
    get_vector_backend_plugin,
    resolve_artifact_vector_backend_name,
)

logger = logging.getLogger(__name__)

#: Default embedding/upsert budget per run. Scheduled runs stay bounded; an
#: operator command can raise/remove it.
DEFAULT_MAX_ENTITIES = 500
#: Default DB/scroll chunk.
DEFAULT_BATCH_SIZE = 200
#: Lock lifetime: a hard-killed run must not block reconcile forever. A run
#: that legitimately exceeds this should raise the budget rather than the TTL.
LOCK_TTL_SECONDS = 30 * 60

_STATUS_COMPLETE = "complete"
_STATUS_PARTIAL = "partial"
_STATUS_LOCKED = "locked"
_STATUS_FAILED = "failed"
_STATUS_UNSUPPORTED = "unsupported"
_STATUS_DRY_RUN = "dry_run"


@contextmanager
def _request_tenant_scope(tenant_id: Any):
    """Arm both isolation layers for a task/command tenant, restoring afterwards.

    The HTTP middleware already arms a request tenant; this context is only
    used by the reconcile run itself (Celery/management command). A previously
    active tenant is restored rather than unconditionally clearing the
    connection variable.
    """
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from persistence.tenancy import TenantContext

    previous = TenantContext.get_tenant() if TenantContext.is_set() else None
    set_request_tenant(tenant_id)
    try:
        yield
    finally:
        if previous is not None:
            set_request_tenant(previous)
        else:
            clear_request_tenant()


def _resolve_tenants(tenant_id: Any) -> list[Any]:
    from persistence.models import Tenant

    if tenant_id is not None:
        return list(Tenant.objects.filter(id=tenant_id).values_list("id", flat=True))
    return list(Tenant.objects.all().order_by("slug").values_list("id", flat=True))


def _resolve_workspaces(tenant_id: Any, workspace_id: Any) -> list[Any]:
    from persistence.models import Workspace

    with tenant_scope(tenant_id):
        queryset = Workspace.objects.filter(tenant_id=tenant_id).order_by("id")
        if workspace_id is not None:
            queryset = queryset.filter(id=workspace_id)
        return list(queryset.values_list("id", flat=True))


def _build_indexer(
    *,
    client: Any = None,
    dry_run: bool = False,
    embed_text: Callable[[str], list[float] | None] | None = None,
    max_retries: int = 3,
) -> ArtifactIndexer:
    """Default production indexer (same write path as the backfill command)."""
    return ArtifactIndexer(
        client=client,
        dry_run=dry_run,
        embed_text=embed_text,
        max_retries=max_retries,
    )


def _build_inspector() -> Any:
    name = resolve_artifact_vector_backend_name()
    plugin = get_vector_backend_plugin(name)
    if plugin is None:
        return None
    return plugin.create_index_inspector()


def _audit_run(tenant_id: Any, report: dict[str, Any]) -> None:
    """Best-effort audit entry for one tenant's reconcile run."""
    try:
        from audit.services import log_write
        from persistence.models import SYSTEM_ARTIFACT_VECTOR_SETTINGS_ID

        with tenant_scope(tenant_id):
            log_write(
                actor="artifact-index-reconcile",
                actor_type="agent",
                operation="reconcile",
                entity_type="SystemArtifactVectorSettings",
                entity_id=SYSTEM_ARTIFACT_VECTOR_SETTINGS_ID,
                change_reason=(
                    f"artifact index reconcile {report['status']} "
                    f"run={report['run_id']}"
                )[:2000],
                details={
                    "run_id": report["run_id"],
                    "status": report["status"],
                    "scope": report["scope"],
                    "totals": report["totals"],
                },
            )
    except Exception:  # noqa: BLE001 - audit must never fail the reconcile
        logger.debug("reconcile audit entry failed", exc_info=True)


def _empty_completeness(
    backend: str,
    scope: dict[str, Any],
    *,
    applicable: bool,
    reason: str,
) -> dict[str, Any]:
    # ``complete=None`` is the explicit "not measurable / not applicable"
    # state; pgvector additionally carries applicable=False.
    return IndexCompleteness(
        backend=backend,
        supported=applicable,
        applicable=applicable,
        complete=None,
        exact=True,
        partial_reason=reason,
        reasons=[reason],
        scope=scope,
        checked_at=timezone.now().isoformat(),
    ).to_dict()


def reconcile_index(
    *,
    tenant_id: Any = None,
    workspace_id: Any = None,
    entity_types: list[str] | tuple[str, ...] | None = None,
    max_entities: int | None = DEFAULT_MAX_ENTITIES,
    batch_size: int = DEFAULT_BATCH_SIZE,
    dry_run: bool = False,
    force: bool = False,
    actor: str = "artifact-index-reconcile",
    inspector: Any = None,
    indexer: ArtifactIndexer | None = None,
    client: Any = None,
    embed_text: Callable[[str], list[float] | None] | None = None,
) -> dict[str, Any]:
    """Detect and backfill missing/drifted artifact-index points.

    Args:
        tenant_id: Restrict to one tenant; ``None`` spans every tenant.
        workspace_id: Restrict to one workspace (requires/implies its tenant).
        entity_types: Restrict the scanned types (default: all ``SOURCES``).
        max_entities: Max index entities processed by THIS run. ``None``
            removes the cap (one-shot full reconcile).
        batch_size: DB/scroll chunk size.
        dry_run: Scan and report only; the indexer performs no writes.
        force: Ignore an existing run lock.
        actor: Audit actor label.
        inspector/indexer/client/embed_text: Test/seam injection.

    Returns:
        A JSON-serializable run report. ``status`` is one of
        complete/partial/locked/failed/unsupported/dry_run. The report always
        carries a ``completeness`` block (the neutral contract).
    """
    started = timezone.now()
    run_id = uuid.uuid4().hex
    if entity_types is not None:
        unknown = [name for name in entity_types if name not in SOURCES]
        if unknown:
            raise ValueError(f"unknown indexed entity type(s): {', '.join(unknown)}")
        types = list(entity_types)
    else:
        types = list(SOURCES)

    name = resolve_artifact_vector_backend_name()
    plugin = get_vector_backend_plugin(name)
    scope = {
        "tenant_id": str(tenant_id) if tenant_id is not None else None,
        "workspace_id": str(workspace_id) if workspace_id is not None else None,
    }
    report: dict[str, Any] = {
        "run_id": run_id,
        "backend": name,
        "scope": scope,
        "dry_run": bool(dry_run),
        "actor": actor,
        "started_at": started.isoformat(),
        "finished_at": None,
        "status": _STATUS_FAILED,
        "tenants": [],
        "totals": {
            "scanned": 0,
            "pending": 0,
            "processed": 0,
            "succeeded": 0,
            "failed": 0,
            "remaining": 0,
            "missing_before": 0,
            "drift_before": 0,
            "extra_before": 0,
        },
        "completeness": None,
        "error": None,
    }

    if plugin is None or not plugin.capabilities.indexing_required:
        reason = (
            "unknown_backend" if plugin is None else REASON_NOT_APPLICABLE
        )
        report["status"] = _STATUS_UNSUPPORTED
        report["error"] = None if plugin is not None else reason
        report["completeness"] = _empty_completeness(
            name, scope, applicable=False, reason=reason
        )
        report["finished_at"] = timezone.now().isoformat()
        # An unsupported default deployment must not leave a scary lock/status.
        return report

    # Workspace-only call: resolve its tenant so the scope/lock are specific.
    if tenant_id is None and workspace_id is not None:
        from persistence.models import Workspace

        ws = Workspace.unscoped.filter(id=workspace_id).values("tenant_id").first() if hasattr(
            Workspace, "unscoped"
        ) else Workspace.objects.filter(id=workspace_id).values("tenant_id").first()
        if ws is None:
            report["status"] = _STATUS_FAILED
            report["error"] = f"workspace {workspace_id} not found"
            report["finished_at"] = timezone.now().isoformat()
            report["completeness"] = _empty_completeness(
                name, scope, applicable=True, reason="scope_unresolved"
            )
            return report
        tenant_id = ws["tenant_id"]
        scope["tenant_id"] = str(tenant_id)
        report["scope"] = scope

    lock_scope = "reconcile:" + scope_key(tenant_id, workspace_id)
    lock_token = run_id
    locked = False
    if not dry_run:
        if force:
            force_release_lock(lock_scope)
        locked = acquire_lock(lock_scope, lock_token, LOCK_TTL_SECONDS)
        if not locked:
            report["status"] = _STATUS_LOCKED
            report["error"] = "another reconcile run is active for this scope (lock held)"
            report["finished_at"] = timezone.now().isoformat()
            report["completeness"] = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                exact=False,
                inspector=inspector,
            ).to_dict()
            return report

    try:
        if inspector is None:
            inspector = _build_inspector()
        if indexer is None:
            indexer = _build_indexer(
                client=client, dry_run=dry_run, embed_text=embed_text
            )

        budget = max_entities if max_entities is None else max(0, int(max_entities))
        processed = 0
        truncated = False
        tenants = _resolve_tenants(tenant_id)
        if tenant_id is not None and not tenants:
            report["status"] = _STATUS_FAILED
            report["error"] = f"tenant {tenant_id} not found"
            report["finished_at"] = timezone.now().isoformat()
            return report

        for current_tenant in tenants:
            tenant_report = {"tenant_id": str(current_tenant), "workspaces": []}
            try:
                with _request_tenant_scope(current_tenant):
                    workspace_ids = _resolve_workspaces(
                        current_tenant, workspace_id
                    )
                    for current_workspace in workspace_ids:
                        ws_report = _reconcile_workspace(
                            tenant_id=current_tenant,
                            workspace_id=current_workspace,
                            inspector=inspector,
                            indexer=indexer,
                            types=types,
                            batch_size=batch_size,
                            budget=budget,
                            processed=processed,
                            dry_run=dry_run,
                        )
                        processed = ws_report.pop("_processed")
                        if ws_report.pop("_truncated", False):
                            truncated = True
                        for key in (
                            "scanned",
                            "pending",
                            "succeeded",
                            "failed",
                            "missing_before",
                            "drift_before",
                            "extra_before",
                        ):
                            report["totals"][key] += ws_report[key]
                        tenant_report["workspaces"].append(ws_report)
            except Exception as exc:  # noqa: BLE001 - one tenant must not abort all
                logger.exception(
                    "artifact index reconcile failed for tenant %s", current_tenant
                )
                tenant_report["error"] = f"{type(exc).__name__}: {exc}"[:500]
                report["totals"]["failed"] += 0
            report["tenants"].append(tenant_report)

        report["totals"]["processed"] = (
            report["totals"]["succeeded"] + report["totals"]["failed"]
        )

        if dry_run:
            report["status"] = _STATUS_DRY_RUN
            final_comp = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                entity_types=types,
                exact=True,
                inspector=inspector,
            )
        else:
            # Authoritative post-run measurement: exact remaining gap. The
            # read-only scroll/render is deliberately not budget-capped -- the
            # expensive part (embedding/upsert) already was.
            final_comp = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                entity_types=types,
                exact=True,
                inspector=inspector,
            )
            remaining = (
                (final_comp.missing_count or 0)
                + (final_comp.drift_count or 0)
            )
            report["totals"]["remaining"] = remaining
            if truncated or remaining > 0 or report["totals"]["failed"] > 0:
                report["status"] = _STATUS_PARTIAL
            else:
                report["status"] = _STATUS_COMPLETE

        comp_dict = final_comp.to_dict()
        if not dry_run:
            comp_dict["last_reconcile_at"] = timezone.now().isoformat()
            comp_dict["last_reconcile_status"] = report["status"]
            comp_dict["last_run"] = {
                "run_id": run_id,
                "processed": report["totals"]["processed"],
                "succeeded": report["totals"]["succeeded"],
                "failed": report["totals"]["failed"],
                "remaining": report["totals"]["remaining"],
                "truncated": truncated,
                "dry_run": dry_run,
            }
        report["completeness"] = comp_dict
        report["finished_at"] = timezone.now().isoformat()

        # Record status at the exact requested scope AND (for global runs) the
        # global key the admin surface reads. Dry runs are strictly read-only:
        # no status snapshot, no audit side effects.
        if not dry_run:
            store_status(report, tenant_id, workspace_id)
            if tenant_id is None and workspace_id is None:
                store_status(report)

            for tenant_entry in report["tenants"]:
                if not tenant_entry.get("error"):
                    _audit_run(tenant_entry["tenant_id"], report)
        return report
    except Exception as exc:  # noqa: BLE001 - task must record, not hide, failure
        logger.exception("artifact index reconcile run failed")
        report["status"] = _STATUS_FAILED
        report["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        report["finished_at"] = timezone.now().isoformat()
        try:
            report["completeness"] = measure_completeness(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                exact=False,
                inspector=inspector,
            ).to_dict()
        except Exception:  # noqa: BLE001
            logger.debug("failure completeness measurement failed", exc_info=True)
        # A dry run must not persist status snapshots even on failure.
        if not dry_run:
            store_status(report, tenant_id, workspace_id)
            if tenant_id is None and workspace_id is None:
                store_status(report)
        return report
    finally:
        if locked:
            release_lock(lock_scope, lock_token)


def _reconcile_workspace(
    *,
    tenant_id: Any,
    workspace_id: Any,
    inspector: Any,
    indexer: ArtifactIndexer,
    types: list[str],
    batch_size: int,
    budget: int | None,
    processed: int,
    dry_run: bool,
) -> dict[str, Any]:
    """Scan one workspace and process its pending refs within the run budget."""
    from application.artifact_index_completeness import scan_workspace_plan

    scan = scan_workspace_plan(
        tenant_id,
        workspace_id,
        inspector=inspector,
        entity_types=types,
        gap_limit=0,
        batch_size=batch_size,
    )
    ws_report: dict[str, Any] = {
        "workspace_id": str(workspace_id),
        "scanned": scan.eligible_count,
        "pending": len(scan.pending),
        "succeeded": 0,
        "failed": 0,
        "missing_before": scan.missing_count,
        "drift_before": scan.drift_count,
        "extra_before": scan.extra_count,
        "processed_ids": [],
        "_processed": processed,
        "_truncated": False,
    }
    for ref in scan.pending:
        if budget is not None and processed >= budget:
            ws_report["_truncated"] = True
            break
        if dry_run:
            # A dry run predicts work without touching Qdrant/embeddings.
            outcome = "upserted"
        else:
            outcome = indexer.index_entity(
                tenant_id, ref["entity_type"], ref["entity_id"]
            )
        processed += 1
        if outcome == "failed":
            ws_report["failed"] += 1
        else:
            ws_report["succeeded"] += 1
            if len(ws_report["processed_ids"]) < 500:
                ws_report["processed_ids"].append(
                    f"{ref['entity_type']}:{ref['entity_id']}"
                )
    ws_report["_processed"] = processed
    return ws_report


@shared_task(name="application.reconcile_artifact_index")
def reconcile_artifact_index_task(
    tenant_id: str | None = None,
    workspace_id: str | None = None,
    max_entities: int = DEFAULT_MAX_ENTITIES,
) -> dict[str, Any]:
    """Celery beat entry: bounded, idempotent reconcile until complete.

    Scheduling is additive and env-gated (see
    ``ARTIFACT_INDEX_RECONCILE_ENABLED`` / ``..._INTERVAL_MINUTES`` in
    ``reqogniloom/settings.py``). A locked or partial run is a normal return,
    not a task failure; the next beat tick continues the remaining gap.
    """
    report = reconcile_index(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        max_entities=max_entities,
    )
    if report.get("status") == "failed":
        logger.warning("artifact index reconcile task failed: %s", report.get("error"))
    return report


__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_ENTITIES",
    "reconcile_artifact_index_task",
    "reconcile_index",
]
