"""Embedding-dimension state for the admin health dashboard (GitHub #2210).

Why this exists
---------------
``admin_ops.health_rest._check_memory_embedding`` probes the *configured
provider* ("does it return 768 dims?") and never the *storage side* ("are the
``vector(N)`` columns 768 wide?"). In the QS deployment of 1.9.0-beta.10 the
provider answered 768 while every column was ``vector(384)``, so every
embedding write and every semantic query failed silently — and the admin
dashboard stayed green because it only ever checked the provider.

This module is the missing half: it reads the *actual* pgvector column widths
from the catalog (via :mod:`persistence.embedding_schema`), compares them with
both the configured width (``EMBEDDING_VECTOR_DIMENSIONS``) and the configured
provider's native output width, and counts the NULL-embedding backlog per
column. A healthy provider with a mismatched column therefore no longer reads
as healthy.

State vocabulary
----------------
``collect_embedding_status`` returns a dict with:

``status``
    One of the dashboard's existing ``ok`` / ``degraded`` / ``down`` /
    ``unknown`` values, so the row fits the health component contract without
    a new enum. Drift is ``down`` (the feature is broken), an unreachable
    provider is ``degraded`` (the deployment may still serve every non-AI
    request), and "cannot tell" is ``unknown``.
``state``
    A finer, machine-readable verdict: ``ok`` | ``dimension_mismatch`` |
    ``column_missing`` | ``provider_unavailable`` | ``config_mismatch`` |
    ``no_columns`` | ``unknown``.
``provider``
    ``{name, model, dimensions, available}`` — ``available`` is ``None`` when
    the provider was not probed (this module never performs a network call),
    ``True``/``False`` only when a caller passes a probe result in.
``configured_dimensions``
    ``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS`` — the
    width ``align_embedding_dimensions`` would resize the columns to.
``columns``
    One entry per discovered ``VectorField`` with ``label``, ``table``,
    ``column``, ``db_dimensions``, ``declared_dimensions``,
    ``matches_configured``, ``matches_provider``, ``rows_total``,
    ``rows_embedded``, ``rows_null``.

Layering (ADR-01): this lives in ``admin_ops`` (Ext, Layer 3) and may import
``persistence`` (Layer 0) and ``llm_adapter`` (Layer 1). It is deliberately
shared by :mod:`admin_ops.health_rest` and :mod:`admin_ops.embedding_rest` so
the dashboard row and the action endpoints can never disagree.
"""
from __future__ import annotations

import logging
from typing import Any

from django.db import connection
from django.db.models import Count, Q

from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.embedding_schema import column_type, embedding_columns

logger = logging.getLogger(__name__)

STATE_OK = "ok"
STATE_DIMENSION_MISMATCH = "dimension_mismatch"
STATE_CONFIG_MISMATCH = "config_mismatch"
STATE_COLUMN_MISSING = "column_missing"
STATE_PROVIDER_UNAVAILABLE = "provider_unavailable"
STATE_NO_COLUMNS = "no_columns"
STATE_UNKNOWN = "unknown"

#: Component status per state (the dashboard's existing four-value vocabulary).
_STATUS_BY_STATE = {
    STATE_OK: "ok",
    STATE_DIMENSION_MISMATCH: "down",
    STATE_CONFIG_MISMATCH: "down",
    STATE_COLUMN_MISSING: "down",
    STATE_PROVIDER_UNAVAILABLE: "degraded",
    STATE_NO_COLUMNS: "unknown",
    STATE_UNKNOWN: "unknown",
}


def resolve_provider() -> dict[str, Any]:
    """Return the configured embedding provider's identity and native width.

    Never raises and never performs a network call: an unresolvable
    configuration yields ``{"name": None, "model": None, "dimensions": None,
    "available": False, "error": "..."}`` so the caller can still report the
    column side honestly.
    """
    try:
        from llm_adapter.embedding_service import (  # noqa: PLC0415 - lazy, keeps imports cheap
            _read_config,
            get_embedding_provider,
        )

        cfg = _read_config()
        provider = get_embedding_provider(cfg)
        dimensions = int(getattr(provider, "dimensions", 0) or 0) or None
        model_name = (
            cfg.model_name
            or getattr(type(provider), "_DEFAULT_MODEL", None)
            or cfg.provider_name
        )
        return {
            "name": cfg.provider_name,
            "model": model_name,
            "dimensions": dimensions,
            "available": None,
        }
    except Exception as exc:  # noqa: BLE001 - a broken config must not 500 the dashboard
        logger.warning("Embedding status: provider resolution failed - %s", exc)
        return {
            "name": None,
            "model": None,
            "dimensions": None,
            "available": False,
            "error": str(exc),
        }


def _dimensions_from_type(column_type_value: str | None) -> int | None:
    """Extract ``N`` from ``vector(N)``; ``None`` for missing/opaque types."""
    if not column_type_value:
        return None
    text = column_type_value.strip()
    if not (text.startswith("vector(") and text.endswith(")")):
        return None
    try:
        return int(text[len("vector(") : -1])
    except ValueError:
        return None


def _column_rows(column: Any, *, scoped: bool) -> dict[str, int | None]:
    """Count total / embedded / NULL rows for one embedding column.

    ``scoped=True`` uses the default (tenant-isolated) manager, which is what a
    tenant admin may see. ``scoped=False`` uses the ``unscoped`` escape hatch:
    the align preview must count every vector a deployment-wide DDL statement
    would discard, otherwise its "N vectors will be lost" number is wrong.

    Never raises: an unavailable tenant context or a missing table degrades the
    counts to ``None`` rather than failing the whole status.
    """
    try:
        manager = column.model.objects if scoped else column.model.unscoped
        aggregates = manager.aggregate(
            rows_total=Count("id"),
            rows_null=Count("id", filter=Q(embedding__isnull=True)),
        )
        total = int(aggregates["rows_total"] or 0)
        nulls = int(aggregates["rows_null"] or 0)
        return {
            "rows_total": total,
            "rows_embedded": total - nulls,
            "rows_null": nulls,
        }
    except Exception as exc:  # noqa: BLE001 - counts are advisory, never fatal
        logger.debug(
            "Embedding status: row counts unavailable for %s - %s",
            column.label,
            exc,
        )
        return {"rows_total": None, "rows_embedded": None, "rows_null": None}


def db_column_dimensions() -> list[dict[str, Any]]:
    """Physical pgvector type per discovered embedding column (no row counts).

    Cheap enough to call from a hot health probe: one catalog query per column,
    no aggregates. Never raises — an unreadable catalog yields
    ``db_type: None`` so the caller can classify "column missing" honestly.
    """
    discovered = embedding_columns()
    columns: list[dict[str, Any]] = []
    cursor = None
    try:
        cursor = connection.cursor()
    except Exception as exc:  # noqa: BLE001 - report as "cannot tell"
        logger.warning("Embedding status: no database cursor - %s", exc)

    try:
        for column in discovered:
            actual = (
                column_type(cursor, column.table, column.column)
                if cursor is not None
                else None
            )
            columns.append(
                {
                    "label": column.label,
                    "table": column.table,
                    "column": column.column,
                    "db_type": actual,
                    "db_dimensions": _dimensions_from_type(actual),
                    "declared_dimensions": getattr(column.field, "dimensions", None),
                }
            )
    finally:
        if cursor is not None:
            cursor.close()
    return columns


def collect_embedding_status(
    *,
    scoped_counts: bool = True,
    provider_probe: tuple[bool | None, int | None, str | None] | None = None,
) -> dict[str, Any]:
    """Aggregate the embedding dimension/provider/backlog state.

    Args:
        scoped_counts: When ``True`` (default) row counts are tenant-scoped;
            ``False`` counts the whole deployment (align preview).
        provider_probe: Optional observed provider result as
            ``(available, produced_dimensions, error)``. Supplying it makes the
            status account for an unreachable provider; omitting it keeps this
            function free of any network call (the health dashboard already
            probes the provider in its own row).

    Returns:
        The status dict documented in the module docstring. The function never
        raises: every sub-read is guarded so a broken dependency degrades one
        field instead of the whole health snapshot.
    """
    provider = resolve_provider()
    if provider_probe is not None:
        available, produced, error = provider_probe
        provider["available"] = available
        if produced is not None:
            provider["probe_dimensions"] = produced
        if error:
            provider["error"] = error

    configured = int(EMBEDDING_VECTOR_DIMENSIONS)
    provider_dimensions = provider.get("dimensions")
    columns: list[dict[str, Any]] = []
    missing: list[str] = []
    mismatched: list[str] = []

    try:
        discovered = db_column_dimensions()
    except Exception as exc:  # noqa: BLE001 - app registry failure is "unknown"
        logger.warning("Embedding status: column discovery failed - %s", exc)
        return {
            "status": "unknown",
            "state": STATE_UNKNOWN,
            "detail": f"embedding column discovery failed: {exc}",
            "provider": provider,
            "configured_dimensions": configured,
            "provider_dimensions": provider_dimensions,
            "columns": [],
            "missing_columns": [],
            "mismatched_columns": [],
            "counts_scope": "tenant" if scoped_counts else "deployment",
            "rows_total": None,
            "rows_embedded": None,
            "rows_null": None,
        }

    by_label = {column.label: column for column in embedding_columns()}
    for physical in discovered:
        model_column = by_label[physical["label"]]
        db_dimensions = physical["db_dimensions"]
        matches_configured = db_dimensions == configured
        matches_provider = (
            provider_dimensions is not None
            and db_dimensions == int(provider_dimensions)
        )
        if physical["db_type"] is None:
            missing.append(physical["label"])
        elif not matches_configured:
            mismatched.append(physical["label"])

        counts = _column_rows(model_column, scoped=scoped_counts)
        columns.append(
            {
                **physical,
                "matches_configured": matches_configured,
                "matches_provider": matches_provider,
                **counts,
            }
        )

    if not columns:
        state = STATE_NO_COLUMNS
    elif provider.get("available") is False:
        state = STATE_PROVIDER_UNAVAILABLE
    elif missing:
        state = STATE_COLUMN_MISSING
    elif mismatched:
        state = STATE_DIMENSION_MISMATCH
    elif provider_dimensions is not None and int(provider_dimensions) != configured:
        # Provider and configured column width disagree even though every
        # column matches the configured width: aligning alone would not help.
        state = STATE_CONFIG_MISMATCH
    else:
        state = STATE_OK

    rows_total = None
    rows_embedded = None
    rows_null = None
    if columns and all(c["rows_total"] is not None for c in columns):
        rows_total = sum(int(c["rows_total"]) for c in columns)
        rows_embedded = sum(int(c["rows_embedded"]) for c in columns)
        rows_null = sum(int(c["rows_null"]) for c in columns)

    detail = _build_detail(
        state=state,
        provider=provider,
        configured=configured,
        provider_dimensions=provider_dimensions,
        missing=missing,
        mismatched=mismatched,
        rows_total=rows_total,
        rows_embedded=rows_embedded,
        rows_null=rows_null,
    )

    return {
        "status": _STATUS_BY_STATE[state],
        "state": state,
        "detail": detail,
        "provider": provider,
        "configured_dimensions": configured,
        "provider_dimensions": provider_dimensions,
        "columns": columns,
        "missing_columns": missing,
        "mismatched_columns": mismatched,
        "counts_scope": "tenant" if scoped_counts else "deployment",
        "rows_total": rows_total,
        "rows_embedded": rows_embedded,
        "rows_null": rows_null,
    }


def _build_detail(
    *,
    state: str,
    provider: dict[str, Any],
    configured: int,
    provider_dimensions: Any,
    missing: list[str],
    mismatched: list[str],
    rows_total: int | None,
    rows_embedded: int | None,
    rows_null: int | None,
) -> str:
    """One-line, operator-actionable summary for the dashboard row."""
    provider_label = provider.get("name") or "unknown"
    if provider.get("model"):
        provider_label = f"{provider_label}/{provider['model']}"
    inventory = ""
    if rows_total is not None:
        inventory = f"; {rows_embedded}/{rows_total} row(s) embedded ({rows_null} NULL)"

    if state == STATE_PROVIDER_UNAVAILABLE:
        reason = provider.get("error") or "provider not reachable"
        return (
            f"embedding provider {provider_label} unavailable ({reason}); "
            f"configured column width vector({configured}){inventory}"
        )
    if state == STATE_COLUMN_MISSING:
        return (
            f"embedding column(s) missing from the database: "
            f"{', '.join(missing)} — run `manage.py migrate`{inventory}"
        )
    if state == STATE_DIMENSION_MISMATCH:
        return (
            f"dimension mismatch: provider {provider_label} produces "
            f"{provider_dimensions or '?'}-dim vectors but the configured column "
            f"width is vector({configured}); affected: {', '.join(mismatched)}. "
            "Semantic search and memory/ICD writes fail silently until the "
            "columns are aligned (`align_embedding_dimensions`) and the "
            "vectors are regenerated (`backfill_embeddings`)"
            f"{inventory}"
        )
    if state == STATE_CONFIG_MISMATCH:
        return (
            f"configuration mismatch: provider {provider_label} produces "
            f"{provider_dimensions}-dim vectors but EMBEDDING_VECTOR_DIMENSIONS "
            f"is {configured}. Set EMBEDDING_VECTOR_DIMENSIONS to "
            f"{provider_dimensions} before aligning the columns{inventory}"
        )
    if state == STATE_NO_COLUMNS:
        return "no embedding column found in the app registry"
    if state == STATE_UNKNOWN:
        return "embedding state could not be determined"
    return (
        f"provider {provider_label} ({provider_dimensions}-dim) matches every "
        f"embedding column vector({configured}){inventory}"
    )


__all__ = [
    "STATE_COLUMN_MISSING",
    "STATE_CONFIG_MISMATCH",
    "STATE_DIMENSION_MISMATCH",
    "STATE_NO_COLUMNS",
    "STATE_OK",
    "STATE_PROVIDER_UNAVAILABLE",
    "STATE_UNKNOWN",
    "collect_embedding_status",
    "db_column_dimensions",
    "resolve_provider",
]
