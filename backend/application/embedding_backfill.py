"""Row-level embedding generation shared by the backfill command and tasks.

Extracted from ``management/commands/backfill_embeddings.py`` (Plan G G1.2) so
the ReqIF importer — and any future writer — can embed a known set of rows
without shelling out to a management command. The command keeps its tenant
iteration, ``--dry-run``/``--force``/``--limit`` semantics and per-model
reporting; this module owns exactly one thing: turn ids into vectors.

Kept free of any tenant arming on purpose. The caller decides the scope:

* the command arms ``app.current_tenant`` per tenant and passes the shared
  ``totals`` dict so its report stays byte-identical;
* ``application.tasks.embed_rows_task`` re-arms the tenant in the worker before
  calling here (a Celery worker has no request-scoped context).
"""

from __future__ import annotations

import logging
from uuid import UUID

logger = logging.getLogger(__name__)

#: Model keys accepted by :func:`embed_rows` (mirrors the command's choices).
#: ``memory`` was added by #2211: ``align_embedding_dimensions`` resizes the
#: ``MemoryEntry.embedding`` column, so the documented recovery path has to be
#: able to regenerate those vectors too.
EMBEDDABLE_MODELS: tuple[str, ...] = ("requirement", "tracelink", "icd", "memory")


def resolve_embedding_model(name: str):
    """Return the Django model for an ``EMBEDDABLE_MODELS`` key."""
    from icd.models import Icd
    from memory.models import MemoryEntry
    from persistence.models import Requirement, TraceLink

    return {
        "requirement": Requirement,
        "tracelink": TraceLink,
        "icd": Icd,
        "memory": MemoryEntry,
    }[name]


def model_key_for(model) -> str | None:
    """Return the ``EMBEDDABLE_MODELS`` key for *model*, or ``None``.

    Used by callers that hold a model class (e.g. the align command's
    ``EmbeddingColumn``) and need a key for :func:`embed_rows`. Comparison is by
    identity, so a proxy/subclass is deliberately not treated as embeddable.
    """
    for name in EMBEDDABLE_MODELS:
        if resolve_embedding_model(name) is model:
            return name
    return None


def _rows_and_builder(model, name: str, ids: list[UUID]):
    """Load the rows for *ids* and return ``(rows, text_builder)``.

    The eager-loading shape mirrors the command's pre-extraction
    ``_embed_batch`` exactly: TraceLink needs its endpoints for the text, and
    every variant defers the (large) vector column because it is only written.
    """
    from llm_adapter.embedding_service import (
        get_embedding_text,
        get_icd_embedding_text,
        get_memory_entry_embedding_text,
        get_tracelink_embedding_text,
    )

    if name == "memory":
        rows = model.objects.filter(id__in=ids).defer("embedding")
        return rows, get_memory_entry_embedding_text
    if name == "icd":
        rows = model.objects.filter(id__in=ids).defer("embedding")
        return rows, get_icd_embedding_text
    if name == "tracelink":
        rows = (
            model.objects.filter(id__in=ids)
            .select_related(
                "source__requirement",
                "source__architecture_element",
                "target__requirement",
                "target__architecture_element",
            )
            .defer(
                "embedding",
                "source__requirement__embedding",
                "target__requirement__embedding",
            )
        )
        return rows, get_tracelink_embedding_text
    rows = model.objects.filter(id__in=ids).defer("embedding")
    return rows, get_embedding_text


def embed_rows(
    model_name: str,
    ids: list[UUID],
    *,
    totals: dict[str, int] | None = None,
) -> int:
    """Generate and store embeddings for *ids*; return the number written.

    The texts of the whole batch are collected first and handed to the provider
    in ONE call (#2152). The previous per-row ``generate_embedding_with_model``
    forced sentence-transformers through a 1-item DataLoader per row — one
    ``Batches: 1/1`` per row, which is what saturated the backend container.
    ``ids`` is already the DB chunk the command chose with ``--batch-size``, so
    one call here == one batch there.

    A single bad row never aborts the batch: a ``None`` vector (empty text,
    provider failure) is counted as ``skipped_empty``/``failed`` and the rest of
    the chunk is still written. That matches the command's long-standing
    behaviour (one broken row must not strand the rest of a backfill), and
    :func:`generate_embeddings` retries individually when the provider fails for
    the whole batch, so isolation survives batching.

    Args:
        model_name: One of :data:`EMBEDDABLE_MODELS`.
        ids: Primary keys of the rows to (re-)embed. Empty input is a no-op.
        totals: Optional caller-owned counters. When given, ``embedded``,
            ``skipped_empty`` and ``failed`` are incremented in place so the
            management command's report does not change; the return value is
            still the count for *this* call.
    """
    if not ids:
        return 0

    from llm_adapter.embedding_service import (
        current_embedding_model_id,
        generate_embeddings,
        warn_dimension_mismatch,
    )

    model = resolve_embedding_model(model_name)
    rows, build_text = _rows_and_builder(model, model_name, ids)

    # #794: a vector whose width differs from the ``vector(N)`` column must
    # never reach the DB — Postgres rejects it with a ``DataError``, which in a
    # Celery worker fails the whole task and in the backfill command aborts the
    # run. #1401 made this the single write path for the create/update writers
    # too, so the guard those services used to hold lives here now; the
    # rationale (skip, warn once, keep going) is ``warn_dimension_mismatch``'s.
    field_dimensions = model._meta.get_field("embedding").dimensions

    pending: list[tuple[UUID, str]] = []
    for row in rows:
        text = build_text(row)
        if not text or not text.strip():
            if totals is not None:
                totals["skipped_empty"] = totals.get("skipped_empty", 0) + 1
            continue
        pending.append((row.id, text))

    if not pending:
        return 0

    # Provenance is resolved ONCE per chunk instead of once per row: every row
    # in a chunk is written by the same provider configuration, so the id cannot
    # vary within it — and reading it per row cost one settings SELECT per row.
    model_id = current_embedding_model_id()
    try:
        vectors = generate_embeddings([text for _, text in pending])
    except Exception:  # one bad batch must not abort the run
        logger.warning(
            "embed_rows: %s batch of %d failed", model_name, len(pending), exc_info=True
        )
        if totals is not None:
            totals["failed"] = totals.get("failed", 0) + len(pending)
        return 0

    vectors = list(vectors)
    if len(vectors) < len(pending):
        missing = len(pending) - len(vectors)
        logger.warning(
            "embed_rows: provider returned %d vectors for %d rows; %d rows uncounted",
            len(vectors),
            len(pending),
            missing,
        )
        if totals is not None:
            totals["failed"] = totals.get("failed", 0) + missing

    embedded = 0
    for (row_id, _text), vector in zip(pending, vectors):
        if vector is None:
            if totals is not None:
                totals["failed"] = totals.get("failed", 0) + 1
            continue
        if len(vector) != field_dimensions:
            warn_dimension_mismatch("embed_rows", len(vector), field_dimensions)
            if totals is not None:
                totals["failed"] = totals.get("failed", 0) + 1
            continue
        # Bare .update(): mirrors the service write path — no version bump, no
        # domain event, no updated_at churn for a derived value. T-A0-6: the
        # provenance id rides in the SAME UPDATE as the vector, so a
        # ``--force`` re-embed (the backfill command's existing flag) also
        # re-stamps the row with the model that produced the new vector.
        model.objects.filter(id=row_id).update(
            embedding=vector, embedding_model=model_id
        )
        embedded += 1
        if totals is not None:
            totals["embedded"] = totals.get("embedded", 0) + 1

    return embedded


__all__: list[str] = [
    "EMBEDDABLE_MODELS",
    "embed_rows",
    "model_key_for",
    "resolve_embedding_model",
]
