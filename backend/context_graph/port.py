"""Pluggable storage/query/rebuild/settings port for the Workspace Context Graph.

Issue #2729 — the context graph originally reached directly into the
Postgres-specific ``ContextEdge`` / ``WorkspaceContextSettings`` models from
the application service, the event projector and the rebuild admin path.
That made the whole soft-edge layer implicitly Postgres-bound and prevented
an alternative graph/semantic-neighbour backend (for example a vector store
or a dedicated graph database) from being plugged in.

This module defines:

- :class:`ContextGraphPort` — the explicit capability boundary
  (soft-edge queries/writes, settings, projection watermarks, tenant
  resolution and the full rebuild use case);
- lightweight, Django-free record types the boundary exchanges (so callers
  never depend on an ORM row);
- a tiny composition root (:func:`get_context_graph_port`,
  :func:`set_context_graph_port`, :func:`override_context_graph_port`).

The default composition root lazily resolves
:class:`context_graph.postgres_adapter.PostgresContextGraphAdapter`, which
wraps the existing models and preserves every prior query, ordering, cache
and RLS/tenant behaviour. Tests or alternative deployments can inject any
object satisfying :class:`ContextGraphPort`.

The module intentionally imports only the Python standard library — it must
stay importable without Django configured (and without an import cycle);
the Django adapter is imported lazily by the resolver.
"""
from __future__ import annotations

import abc
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:  # pragma: no cover — typing only, no runtime cycle
    from context_graph.types import ContextEdgeCandidate

__all__ = [
    "ContextGraphPort",
    "ContextSettingsRecord",
    "RebuildOutcome",
    "SettingsSaveOutcome",
    "SoftEdgeRecord",
    "get_context_graph_port",
    "override_context_graph_port",
    "reset_context_graph_port",
    "set_context_graph_port",
]


# ---------------------------------------------------------------------------
# Boundary record types (no ORM leakage across the port)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SoftEdgeRecord:
    """One stored soft edge, in the orientation the storage row carries it.

    The application service is responsible for turning this into the
    caller-facing ``SoftEdgeDTO`` (including picking the *other* endpoint and
    enriching it); storage only reports what is persisted.
    """

    source_id: UUID
    target_id: UUID
    edge_kind: str
    origin: str
    confidence: float
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextSettingsRecord:
    """Port-level mirror of a workspace's context-graph settings row.

    ``pk`` is required by the projector's watermark updates; ``last_event_id``
    feeds the application service's response-cache key.
    """

    pk: UUID
    workspace_id: UUID
    enabled: bool
    enabled_generators: list[str] = field(default_factory=list)
    tenant_id: UUID | None = None
    provider: str = "embedded"
    last_projected_at: datetime | None = None
    last_refresh_at: datetime | None = None
    last_event_id: UUID | None = None
    last_error: str = ""
    node_count: int = 0
    edge_count: int = 0


@dataclass(frozen=True)
class SettingsSaveOutcome:
    """Result of an upsert-style settings write.

    ``previous_enabled`` lets the application service decide whether the
    False -> True transition must enqueue a rebuild without a second read.
    """

    record: ContextSettingsRecord
    created: bool
    previous_enabled: bool


@dataclass(frozen=True)
class RebuildOutcome:
    """Result of a full workspace rebuild — mirrors ``admin_ops.RebuildResult``."""

    workspace_id: UUID
    node_count: int = 0
    edge_count: int = 0
    artifacts_processed: int = 0
    artifact_errors: int = 0
    error: str = ""


# ---------------------------------------------------------------------------
# Port definition
# ---------------------------------------------------------------------------


class ContextGraphPort(abc.ABC):
    """Capability boundary for the derived soft-edge graph.

    Implementations must preserve the multi-tenancy rules of the default
    Postgres adapter: every workspace/artifact lookup is tenant-scoped
    unless the method's documentation explicitly says it runs *before* a
    tenant context exists (the projector's snapshot/tenant-resolution pair).
    """

    # -- Soft-edge reads ----------------------------------------------------

    @abc.abstractmethod
    def list_soft_edges(
        self,
        artifact_id: UUID,
        tenant_id: UUID,
        *,
        edge_kinds: Sequence[str] | None = None,
        min_confidence: float = 0.0,
        limit: int = 50,
    ) -> list[SoftEdgeRecord]:
        """Return up to ``limit`` soft edges touching ``artifact_id``.

        Ordering is deterministic: descending confidence, then the storage
        row id as the unique tie-breaker (APP-004). ``tenant_id`` is an
        explicit scope guard in addition to any ORM tenant manager.
        """

    # -- Soft-edge writes (event projector) --------------------------------

    @abc.abstractmethod
    def apply_generator_projection(
        self,
        *,
        artifact_id: UUID,
        origin: str,
        candidates: Sequence[ContextEdgeCandidate],
        tenant_id: UUID,
    ) -> None:
        """Upsert one generator's fresh candidates and prune its stale rows.

        Stale cleanup is scoped to ``(origin, artifact)`` only: rows from
        other generators/origins must never be touched.
        """

    # -- Settings reads -----------------------------------------------------

    @abc.abstractmethod
    def get_settings(self, workspace_id: UUID) -> ContextSettingsRecord | None:
        """Return the tenant-scoped settings row, or ``None``.

        Read path: a missing row means "feature off, defaults apply" and
        must never be created as a side effect.
        """

    @abc.abstractmethod
    def load_projection_snapshot(self, workspace_id: UUID) -> dict[str, Any] | None:
        """Return the minimal projector snapshot without a tenant context.

        The projector calls this *before* arming tenant context, so the
        default implementation uses the ``unscoped`` manager (RLS still
        applies at the database layer). The returned mapping must carry at
        least ``pk``, ``enabled`` and ``enabled_generators`` — the shape the
        projector's Redis cache stores verbatim.
        """

    # -- Settings writes ----------------------------------------------------

    @abc.abstractmethod
    def save_settings(
        self,
        *,
        workspace_id: UUID,
        tenant_id: UUID,
        enabled: bool,
        enabled_generators: Sequence[str],
    ) -> SettingsSaveOutcome:
        """Create or update the workspace's settings row (full replacement
        of ``enabled``/``enabled_generators``, matching the PUT contract)."""

    @abc.abstractmethod
    def ensure_settings_for_rebuild(
        self, *, workspace_id: UUID, tenant_id: UUID
    ) -> ContextSettingsRecord:
        """Return settings, creating safe enabled/default-generator defaults
        when the row is missing (the manual "Rebuild now" path, #2725)."""

    # -- Projection watermarks ---------------------------------------------

    @abc.abstractmethod
    def mark_projection_success(self, settings_pk: UUID, event_id: UUID) -> None:
        """Record the last processed event id, timestamp and clear error."""

    @abc.abstractmethod
    def mark_projection_error(self, settings_pk: UUID, message: str) -> None:
        """Persist the projector's last error message (truncated)."""

    # -- Workspace/tenant resolution ---------------------------------------

    @abc.abstractmethod
    def resolve_workspace_tenant_id(self, workspace_id: UUID) -> UUID | None:
        """Map a workspace id to its tenant id without ambient tenant state.

        Returns ``None`` when the workspace no longer exists.
        """

    # -- Full rebuild use case ---------------------------------------------

    @abc.abstractmethod
    def rebuild_workspace(self, workspace_id: UUID) -> RebuildOutcome:
        """Rebuild the whole graph for one workspace from current state.

        The implementation owns tenant arming and per-artifact error
        isolation. A missing settings row is an error outcome (the scheduled
        task/admin command path), not an implicit create — the request path
        calls :meth:`ensure_settings_for_rebuild` first.
        """


# ---------------------------------------------------------------------------
# Composition root / override seam
# ---------------------------------------------------------------------------

_port_override: ContextGraphPort | None = None
_default_port: ContextGraphPort | None = None


def get_context_graph_port() -> ContextGraphPort:
    """Resolve the active :class:`ContextGraphPort`.

    An explicit override (tests / alternate backend composition) wins;
    otherwise the default Postgres adapter is lazily created and cached.
    """
    global _default_port
    if _port_override is not None:
        return _port_override
    if _default_port is None:
        # Lazy import keeps this module Django-free at import time and avoids
        # a package import cycle (the adapter imports the models).
        from context_graph.postgres_adapter import PostgresContextGraphAdapter

        _default_port = PostgresContextGraphAdapter()
    return _default_port


def set_context_graph_port(port: ContextGraphPort | None) -> None:
    """Install (or clear, with ``None``) the process-wide port override.

    Prefer :func:`override_context_graph_port` in tests so the previous state
    is restored automatically.
    """
    global _port_override
    _port_override = port


def reset_context_graph_port() -> None:
    """Clear the override and drop the cached default adapter.

    Used by test teardown and by composition roots that reconfigure the
    backend at runtime.
    """
    global _port_override, _default_port
    _port_override = None
    _default_port = None


@contextmanager
def override_context_graph_port(port: ContextGraphPort) -> Iterator[ContextGraphPort]:
    """Temporarily inject *port* and restore the previous resolver state."""
    global _port_override, _default_port
    previous_override = _port_override
    previous_default = _default_port
    _port_override = port
    try:
        yield port
    finally:
        _port_override = previous_override
        _default_port = previous_default
