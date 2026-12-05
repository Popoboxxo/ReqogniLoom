"""Guarded embedding maintenance actions for the admin surface (GitHub #2210).

Two operator actions that until now existed only as container commands:

``align``
    Resizes every pgvector embedding column (and its HNSW index) to
    ``EMBEDDING_VECTOR_DIMENSIONS``. Delegates to the *same* management command
    (``persistence.management.commands.align_embedding_dimensions``) that is the
    documented image-deployment path, so the DDL, the idempotency guarantee and
    the actionable ownership refusal cannot drift between the two entry points.

``reembed``
    Regenerates missing embeddings through the shared row-level helper
    (``application.embedding_backfill.embed_rows``). Without ``force`` only NULL
    vectors are written, which makes the action idempotent and resumable: after
    an align every vector is gone, and each call fills the next batch. With
    ``force`` every vector is recomputed.

Both actions have a ``dry_run`` preview that changes nothing and returns the
same counters an apply would produce. Neither is ever executed implicitly:
``apply`` requires an explicit confirmation token from the caller (the REST
adapter enforces it), and the destructive half of ``align`` reports how many
stored vectors it would discard *before* it runs.

Scoping
-------
``align`` inspects the whole deployment: the DDL is deployment-wide, so its
preview counts every vector it would discard (``unscoped``), regardless of the
caller's tenant. ``reembed`` runs inside the caller's tenant context and only
touches that tenant's rows; the REST layer runs it under the normal
request-scoped tenant, so tenant isolation is preserved.

Auditing
--------
An applied action writes one append-only ``AuditEntry`` (operation ``update``)
carrying the counters in ``details``. Previews write nothing.
"""
from __future__ import annotations

import logging
from io import StringIO
from typing import Any

from django.core.management import call_command
from django.core.management.base import CommandError
from pgvector.django import HnswIndex

from admin_ops.embedding_status import (
    STATE_COLUMN_MISSING,
    STATE_CONFIG_MISMATCH,
    STATE_DIMENSION_MISMATCH,
    STATE_PROVIDER_UNAVAILABLE,
    collect_embedding_status,
)
from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.embedding_schema import embedding_columns

logger = logging.getLogger(__name__)

#: Confirmation tokens the REST layer requires before running an apply. The
#: values are deliberately verb-like and echoed back in the error, so a client
#: cannot trigger DDL/data work by sending ``{}``.
ALIGN_CONFIRMATION_TEXT = "ALIGN"
REEMBED_CONFIRMATION_TEXT = "REEMBED"

#: Rows embedded per REST call when the caller sends no ``limit``. The action is
#: resumable, so a bounded default keeps an HTTP request short while the UI (or
#: an operator) can simply repeat it; a full corpus belongs in the command.
DEFAULT_REEMBED_LIMIT = 200

#: Hard ceiling per REST call. Anything larger is a job for
#: ``manage.py backfill_embeddings`` (≈35 min for 10k rows over Ollama).
MAX_REEMBED_LIMIT = 1000

#: Rows handed to the provider per batched inference call.
_REEMBED_CHUNK_SIZE = 50

#: Models the shared backfill helper can (re-)embed. ``MemoryEntry`` embeddings
#: are written by the memory backend, not by this path, so it is reported in the
#: status inventory but never re-embedded here.
REEMBED_MODELS: tuple[str, ...] = ("requirement", "tracelink", "icd")


class EmbeddingActionError(Exception):
    """A maintenance action refused to run; carries a stable error code.

    Attributes:
        code: One of ``MISMATCH``, ``PROVIDER_UNAVAILABLE``, ``ALIGN_REFUSED``,
            ``ALIGN_FAILED``.
        detail: Operator-actionable English message.
        payload: Optional structured context (e.g. the current status).
    """

    def __init__(self, code: str, detail: str, payload: dict[str, Any] | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.payload = payload or {}


# ---------------------------------------------------------------------------
# Align
# ---------------------------------------------------------------------------


def _hnsw_index_names(column: Any) -> list[str]:
    """Names of the HNSW indexes declared on ``column``'s model."""
    return [
        index.name
        for index in column.model._meta.indexes
        if isinstance(index, HnswIndex) and column.field.name in index.fields
    ]


def align_preview() -> dict[str, Any]:
    """Return what ``align`` would change, without touching the schema.

    Counts are deployment-wide (``unscoped``): the DDL runs once for the whole
    database, so reporting only the caller's tenant would understate the data
    loss. Each column reports ``rows_to_discard`` — the non-NULL vectors pgvector
    cannot cast between widths and the resize therefore clears.
    """
    target = int(EMBEDDING_VECTOR_DIMENSIONS)
    status = collect_embedding_status(scoped_counts=False)
    indexes_by_label = {
        column.label: _hnsw_index_names(column) for column in embedding_columns()
    }

    columns: list[dict[str, Any]] = []
    for column in status["columns"]:
        needs_resize = column["db_dimensions"] != target
        columns.append(
            {
                **column,
                "target_dimensions": target,
                "needs_resize": needs_resize,
                "rows_to_discard": (
                    int(column["rows_embedded"] or 0) if needs_resize else 0
                ),
                "hnsw_indexes": indexes_by_label.get(column["label"], []),
            }
        )

    pending = [c for c in columns if c["needs_resize"]]
    rows_to_discard = sum(c["rows_to_discard"] for c in pending)
    return {
        "action": "align",
        "dry_run": True,
        "target_dimensions": target,
        "target_type": f"vector({target})",
        "columns": columns,
        "pending_columns": [c["label"] for c in pending],
        "missing_columns": status["missing_columns"],
        "noop": not pending,
        "rows_to_discard": rows_to_discard,
        "requires_backup": rows_to_discard > 0,
        "counts_scope": "deployment",
        "status": status,
    }


def align_apply(*, actor_id: str, change_reason: str = "") -> dict[str, Any]:
    """Run the align DDL and return the before/after counters.

    Raises:
        EmbeddingActionError: ``ALIGN_REFUSED`` when the management command
            refuses (most commonly: the connected database role does not own
            the table or its HNSW index — the message names both supported
            ways to obtain an owner role); ``ALIGN_FAILED`` for any other
            database error, so a raw driver exception never surfaces as a 500.
    """
    before = align_preview()
    output = StringIO()
    try:
        call_command(
            "align_embedding_dimensions", stdout=output, stderr=output
        )
    except CommandError as exc:
        raise EmbeddingActionError(
            "ALIGN_REFUSED", str(exc), payload={"preview": before}
        ) from exc
    except Exception as exc:  # noqa: BLE001 - never leak a raw DB error as a 500
        logger.warning("Embedding align failed - %s", exc)
        raise EmbeddingActionError(
            "ALIGN_FAILED",
            f"the resize failed: {exc}",
            payload={"preview": before},
        ) from exc

    after = align_preview()
    result = {
        "action": "align",
        "dry_run": False,
        "resized_columns": before["pending_columns"],
        "target_dimensions": before["target_dimensions"],
        "target_type": before["target_type"],
        "rows_discarded": before["rows_to_discard"],
        "noop": before["noop"],
        "output": output.getvalue(),
        "status": after["status"],
        "preview": before,
    }
    _audit(
        actor_id=actor_id,
        entity_type="EmbeddingColumns",
        change_reason=change_reason or "align embedding dimensions",
        details={
            "action": "align",
            "resized_columns": result["resized_columns"],
            "target_type": result["target_type"],
            "rows_discarded": result["rows_discarded"],
        },
    )
    return result


# ---------------------------------------------------------------------------
# Re-embed
# ---------------------------------------------------------------------------


def _pending_queryset(model: Any, *, force: bool):
    queryset = model.objects.all().order_by("id")
    if not force:
        queryset = queryset.filter(embedding__isnull=True)
    return queryset


def reembed_preview(*, force: bool = False, limit: int | None = None) -> dict[str, Any]:
    """Count what ``reembed`` would process, per model, without writing.

    ``limit`` bounds the rows a single apply call would process (across all
    models); ``None`` means "the default", see :data:`DEFAULT_REEMBED_LIMIT`.
    """
    from application.embedding_backfill import resolve_embedding_model

    effective_limit = _normalise_limit(limit)
    rows: list[dict[str, Any]] = []
    remaining_budget = effective_limit
    total_pending = 0
    total_selected = 0

    for name in REEMBED_MODELS:
        model = resolve_embedding_model(name)
        pending = _pending_queryset(model, force=force).count()
        selected = min(pending, remaining_budget)
        remaining_budget -= selected
        total_pending += pending
        total_selected += selected
        rows.append(
            {
                "model": model.__name__,
                "key": name,
                "pending": pending,
                "selected": selected,
            }
        )

    return {
        "action": "reembed",
        "dry_run": True,
        "force": force,
        "limit": effective_limit,
        "models": rows,
        "rows_pending": total_pending,
        "rows_selected": total_selected,
        "rows_remaining_after": total_pending - total_selected,
        "counts_scope": "tenant",
        "status": collect_embedding_status(scoped_counts=True),
    }


def reembed_apply(
    *, actor_id: str, force: bool = False, limit: int | None = None,
    change_reason: str = "",
) -> dict[str, Any]:
    """Embed the next batch of pending rows and return the counters.

    Refuses when the storage side cannot accept the vectors (dimension drift or
    a missing column) or when the provider configuration cannot be resolved.
    An individual provider call that fails at runtime is counted in ``failed``
    (it never silently yields "0 written"): the row-level helper already
    isolates per-row failures and reports them.

    Raises:
        EmbeddingActionError: ``MISMATCH`` / ``PROVIDER_UNAVAILABLE``.
    """
    from application.embedding_backfill import embed_rows, resolve_embedding_model

    status = collect_embedding_status(scoped_counts=True)
    if status["state"] in (
        STATE_DIMENSION_MISMATCH,
        STATE_CONFIG_MISMATCH,
        STATE_COLUMN_MISSING,
        STATE_PROVIDER_UNAVAILABLE,
    ):
        raise EmbeddingActionError(
            "PROVIDER_UNAVAILABLE"
            if status["state"] == STATE_PROVIDER_UNAVAILABLE
            else "MISMATCH",
            f"re-embedding refused — {status['detail']}",
            payload={"status": status},
        )

    effective_limit = _normalise_limit(limit)
    totals: dict[str, int] = {
        "embedded": 0,
        "skipped_empty": 0,
        "failed": 0,
    }
    per_model: list[dict[str, Any]] = []
    remaining_budget = effective_limit

    for name in REEMBED_MODELS:
        if remaining_budget <= 0:
            break
        model = resolve_embedding_model(name)
        pending_ids = list(
            _pending_queryset(model, force=force).values_list("id", flat=True)[
                :remaining_budget
            ]
        )
        if not pending_ids:
            per_model.append(
                {"model": model.__name__, "key": name, "processed": 0, "written": 0}
            )
            continue
        written = 0
        for start in range(0, len(pending_ids), _REEMBED_CHUNK_SIZE):
            chunk = pending_ids[start : start + _REEMBED_CHUNK_SIZE]
            written += embed_rows(name, chunk, totals=totals)
        remaining_budget -= len(pending_ids)
        per_model.append(
            {
                "model": model.__name__,
                "key": name,
                "processed": len(pending_ids),
                "written": written,
            }
        )

    remaining = reembed_preview(force=force, limit=effective_limit)
    result = {
        "action": "reembed",
        "dry_run": False,
        "force": force,
        "limit": effective_limit,
        "models": per_model,
        "embedded": totals["embedded"],
        "skipped_empty": totals["skipped_empty"],
        "failed": totals["failed"],
        "rows_pending_after": remaining["rows_pending"],
        "has_more": remaining["rows_pending"] > 0,
        "status": remaining["status"],
    }
    _audit(
        actor_id=actor_id,
        entity_type="EmbeddingBackfill",
        change_reason=change_reason
        or ("re-embed all vectors" if force else "backfill missing embeddings"),
        details={
            "action": "reembed",
            "force": force,
            "limit": effective_limit,
            "embedded": result["embedded"],
            "skipped_empty": result["skipped_empty"],
            "failed": result["failed"],
            "rows_pending_after": result["rows_pending_after"],
        },
    )
    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _normalise_limit(limit: int | None) -> int:
    """Clamp a caller-supplied limit into ``[1, MAX_REEMBED_LIMIT]``."""
    if limit is None:
        return DEFAULT_REEMBED_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_REEMBED_LIMIT
    return max(1, min(value, MAX_REEMBED_LIMIT))


def _audit(
    *,
    actor_id: str,
    entity_type: str,
    change_reason: str,
    details: dict[str, Any],
) -> None:
    """Write the append-only audit entry for an applied action.

    Entity id is the active tenant id: both actions are deployment/tenant-wide
    operations with no single artifact to point at. A missing tenant context
    (only possible outside a request) must not turn a completed action into an
    error, so it is logged and skipped.
    """
    from audit.services import log_write
    from persistence.tenancy import TenantContext

    try:
        tenant_id = TenantContext.get_tenant()
    except Exception as exc:  # noqa: BLE001 - never fail a done action on audit
        logger.warning("Embedding action: no tenant context for audit - %s", exc)
        return
    try:
        log_write(
            actor=str(actor_id),
            actor_type="user",
            operation="update",
            entity_type=entity_type,
            entity_id=tenant_id,
            change_reason=change_reason,
            ctx={"source": "rest"},
            details=details,
        )
    except Exception as exc:  # noqa: BLE001 - audit is best-effort here
        logger.warning("Embedding action: audit write failed - %s", exc)


__all__ = [
    "ALIGN_CONFIRMATION_TEXT",
    "DEFAULT_REEMBED_LIMIT",
    "EmbeddingActionError",
    "MAX_REEMBED_LIMIT",
    "REEMBED_CONFIRMATION_TEXT",
    "REEMBED_MODELS",
    "align_apply",
    "align_preview",
    "reembed_apply",
    "reembed_preview",
]
