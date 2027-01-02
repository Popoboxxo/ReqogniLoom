"""Default Postgres/Django-ORM adapter for the Context Graph port (Issue #2729).

This is the behaviour-preserving extraction of the storage logic that used
to live inline in:

- ``application/context_service.py`` (soft-edge reads, settings reads/writes),
- ``context_graph/projector.py`` (settings snapshot, edge upsert/stale
  cleanup, watermark updates, workspace→tenant resolution),
- ``context_graph/admin_ops.py`` (the full rebuild orchestration).

Every query, filter, ordering, cache-relevant mapping and tenant/RLS
escape hatch is intentionally unchanged. The adapter is the *default*
:class:`context_graph.port.ContextGraphPort`; an alternative backend can be
installed through :func:`context_graph.port.set_context_graph_port`.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from context_graph.port import (
    ContextGraphPort,
    ContextSettingsRecord,
    RebuildOutcome,
    SettingsSaveOutcome,
    SoftEdgeRecord,
)

logger = logging.getLogger(__name__)


def _to_settings_record(row: Any) -> ContextSettingsRecord:
    """Map a ``WorkspaceContextSettings`` model row to its port record."""
    return ContextSettingsRecord(
        pk=row.pk,
        workspace_id=row.workspace_id,
        tenant_id=row.tenant_id,
        enabled=bool(row.enabled),
        enabled_generators=list(row.enabled_generators or []),
        provider=row.provider,
        last_projected_at=row.last_projected_at,
        last_refresh_at=row.last_refresh_at,
        last_event_id=row.last_event_id,
        last_error=row.last_error or "",
        node_count=row.node_count,
        edge_count=row.edge_count,
    )


class PostgresContextGraphAdapter(ContextGraphPort):
    """Django-ORM / PostgreSQL implementation of the context-graph port."""

    # ------------------------------------------------------------------
    # Soft-edge reads (moved verbatim from context_service._soft_edges_*)
    # ------------------------------------------------------------------

    def list_soft_edges(
        self,
        artifact_id: UUID,
        tenant_id: UUID,
        *,
        edge_kinds: Sequence[str] | None = None,
        min_confidence: float = 0.0,
        limit: int = 50,
    ) -> list[SoftEdgeRecord]:
        from context_graph.models import ContextEdge

        artifact_uuid = (
            artifact_id if isinstance(artifact_id, UUID) else UUID(str(artifact_id))
        )
        qs = ContextEdge.objects.filter(
            Q(source_id=artifact_uuid) | Q(target_id=artifact_uuid),
            tenant_id=tenant_id,
        )
        if edge_kinds:
            qs = qs.filter(edge_kind__in=list(edge_kinds))
        if min_confidence:
            qs = qs.filter(confidence__gte=min_confidence)
        # APP-004: confidence is not unique (deterministic generators emit
        # 1.0 for many edges), so ``id`` is the unique tie-breaker that keeps
        # the top-N window stable across pages/repeated calls.
        qs = qs.order_by("-confidence", "id")[:limit]

        rows = list(
            qs.values(
                "source_id",
                "target_id",
                "edge_kind",
                "origin",
                "confidence",
                "evidence",
            )
        )
        return [
            SoftEdgeRecord(
                source_id=r["source_id"],
                target_id=r["target_id"],
                edge_kind=r["edge_kind"],
                origin=r["origin"],
                confidence=r["confidence"],
                evidence=r["evidence"] or {},
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Projector writes (moved verbatim from projector._reproject_artifact)
    # ------------------------------------------------------------------

    def apply_generator_projection(
        self,
        *,
        artifact_id: UUID,
        origin: str,
        candidates: Sequence[Any],
        tenant_id: UUID,
    ) -> None:
        from context_graph.models import ContextEdge

        fresh_keys: set[tuple[UUID, UUID, str]] = set()
        for candidate in candidates:
            ContextEdge.objects.update_or_create(
                source_id=candidate.source_id,
                target_id=candidate.target_id,
                edge_kind=candidate.edge_kind,
                origin=candidate.origin,
                defaults={
                    # TenantManager.create()'s auto-inject only fires on a
                    # bare Model.objects.create(); update_or_create goes
                    # through QuerySet.create, so tenant_id is explicit.
                    "tenant_id": tenant_id,
                    "confidence": candidate.confidence,
                    "evidence": candidate.evidence,
                    "generator": candidate.generator,
                },
            )
            fresh_keys.add(
                (candidate.source_id, candidate.target_id, candidate.edge_kind)
            )

        # Stale-edge cleanup: only rows from THIS generator's origin that
        # touch THIS artifact (as source OR target) and that the fresh run
        # did NOT return. Never touches another generator/origin's rows.
        stale = ContextEdge.objects.filter(origin=origin).filter(
            Q(source_id=artifact_id) | Q(target_id=artifact_id)
        )
        for row in stale:
            if (row.source_id, row.target_id, row.edge_kind) not in fresh_keys:
                row.delete()

    # ------------------------------------------------------------------
    # Settings reads
    # ------------------------------------------------------------------

    def get_settings(self, workspace_id: UUID) -> ContextSettingsRecord | None:
        from context_graph.models import WorkspaceContextSettings

        row = WorkspaceContextSettings.objects.filter(workspace_id=workspace_id).first()
        return _to_settings_record(row) if row is not None else None

    def load_projection_snapshot(self, workspace_id: UUID) -> dict[str, Any] | None:
        # unscoped: the projector calls this before tenant context is armed
        # (resolving settings decides whether to arm tenant at all). Mirrors
        # Workspace.unscoped tenant resolution. RLS still applies in the DB.
        from context_graph.models import WorkspaceContextSettings

        return (
            WorkspaceContextSettings.unscoped.filter(workspace_id=workspace_id)
            .values("pk", "enabled", "enabled_generators")
            .first()
        )

    # ------------------------------------------------------------------
    # Settings writes
    # ------------------------------------------------------------------

    def save_settings(
        self,
        *,
        workspace_id: UUID,
        tenant_id: UUID,
        enabled: bool,
        enabled_generators: Sequence[str],
    ) -> SettingsSaveOutcome:
        from context_graph.models import WorkspaceContextSettings

        generators = list(enabled_generators)
        row = WorkspaceContextSettings.objects.filter(workspace_id=workspace_id).first()
        if row is None:
            row = WorkspaceContextSettings.objects.create(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                enabled=enabled,
                enabled_generators=generators,
            )
            return SettingsSaveOutcome(
                record=_to_settings_record(row),
                created=True,
                previous_enabled=False,
            )

        previous_enabled = bool(row.enabled)
        row.enabled = enabled
        row.enabled_generators = generators
        row.save(update_fields=["enabled", "enabled_generators", "modified_at"])
        return SettingsSaveOutcome(
            record=_to_settings_record(row),
            created=False,
            previous_enabled=previous_enabled,
        )

    def ensure_settings_for_rebuild(
        self, *, workspace_id: UUID, tenant_id: UUID
    ) -> ContextSettingsRecord:
        from context_graph.models import WorkspaceContextSettings

        # #2725: a fresh workspace has no settings row yet. "Rebuild now"
        # creates the row on demand with safe defaults instead of
        # dead-ending on "enable it first", while the service layer still
        # refuses foreign/unknown workspaces before reaching this point.
        # ``workspace_id`` is the lookup kwarg and is reused for the create
        # params by get_or_create; only non-lookup fields go in defaults.
        row, _created = WorkspaceContextSettings.objects.get_or_create(
            workspace_id=workspace_id,
            defaults={
                "tenant_id": tenant_id,
                "enabled": True,
                "enabled_generators": ["glossary"],
            },
        )
        return _to_settings_record(row)

    # ------------------------------------------------------------------
    # Projection watermarks
    # ------------------------------------------------------------------

    def mark_projection_success(self, settings_pk: UUID, event_id: UUID) -> None:
        from context_graph.models import WorkspaceContextSettings

        WorkspaceContextSettings.objects.filter(pk=settings_pk).update(
            last_event_id=event_id,
            last_projected_at=timezone.now(),
            last_error="",
        )

    def mark_projection_error(self, settings_pk: UUID, message: str) -> None:
        from context_graph.models import WorkspaceContextSettings

        WorkspaceContextSettings.objects.filter(pk=settings_pk).update(
            last_error=(message or "")[:2000]
        )

    # ------------------------------------------------------------------
    # Tenant resolution
    # ------------------------------------------------------------------

    def resolve_workspace_tenant_id(self, workspace_id: UUID) -> UUID | None:
        from persistence.models import Workspace

        return (
            Workspace.unscoped.filter(id=workspace_id)
            .values_list("tenant_id", flat=True)
            .first()
        )

    # ------------------------------------------------------------------
    # Full rebuild (moved verbatim from admin_ops.rebuild_workspace_graph)
    # ------------------------------------------------------------------

    def rebuild_workspace(self, workspace_id: UUID) -> RebuildOutcome:
        from context_graph.models import ContextEdge, WorkspaceContextSettings
        from context_graph.projector import ContextGraphProjector
        from persistence.middleware import clear_request_tenant, set_request_tenant
        from persistence.models import Artifact

        tenant_id = self.resolve_workspace_tenant_id(workspace_id)
        if tenant_id is None:
            return RebuildOutcome(
                workspace_id=workspace_id,
                error=f"Workspace {workspace_id} not found",
            )

        set_request_tenant(tenant_id)
        try:
            settings_row = WorkspaceContextSettings.objects.filter(
                workspace_id=workspace_id
            ).first()
            if settings_row is None:
                # "missing row = feature off" for the scheduled/admin rebuild
                # path too — only the request-level manual-rebuild seam
                # (context_service.trigger_manual_rebuild via
                # ensure_settings_for_rebuild) creates the row beforehand.
                return RebuildOutcome(
                    workspace_id=workspace_id,
                    error=(
                        "No WorkspaceContextSettings row for this workspace — "
                        "enable the feature first (creates the row, Task 9)."
                    ),
                )

            enabled_generators: list[str] = settings_row.enabled_generators or []
            artifact_ids = list(
                Artifact.objects.filter(workspace_id=workspace_id).values_list(
                    "id", flat=True
                )
            )

            processed = 0
            errors = 0
            for artifact_id in artifact_ids:
                try:
                    ContextGraphProjector._reproject_artifact(
                        artifact_id, enabled_generators
                    )
                    processed += 1
                except Exception:
                    # One bad artifact must not abort the whole rebuild.
                    errors += 1
                    logger.exception(
                        "rebuild_workspace_graph: artifact %s failed for workspace %s",
                        artifact_id,
                        workspace_id,
                    )

            edge_count = ContextEdge.objects.filter(
                source__workspace_id=workspace_id
            ).count()

            settings_row.node_count = len(artifact_ids)
            settings_row.edge_count = edge_count
            settings_row.last_projected_at = timezone.now()
            settings_row.last_refresh_at = timezone.now()
            settings_row.last_error = (
                f"{errors} artifact(s) failed during rebuild" if errors else ""
            )
            settings_row.save(
                update_fields=[
                    "node_count",
                    "edge_count",
                    "last_projected_at",
                    "last_refresh_at",
                    "last_error",
                ]
            )

            return RebuildOutcome(
                workspace_id=workspace_id,
                node_count=len(artifact_ids),
                edge_count=edge_count,
                artifacts_processed=processed,
                artifact_errors=errors,
            )
        finally:
            clear_request_tenant()
