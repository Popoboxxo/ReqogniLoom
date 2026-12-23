"""
ARCH-L1-013 DiagramService — Public service facade.

leaf_id: COMP-DS-001 (DiagramManager), COMP-DS-006 (CanvasEditor),
         COMP-DS-007 (MermaidLiveRenderer)
req_id: REQ-L1-027, REQ-L2-DS-001 through REQ-L2-DS-007,
        REQ-L1-056, REQ-L1-057

This module is the single public import surface for downstream consumers
(ApplicationService IF-L1-032, McpServer IF-L1-033).  All DiagramService
operations are accessed through these functions.

Public import paths:
    from diagram.services import (
        create_diagram,
        update_diagram,
        get_diagram,
        list_versions,
        list_diagrams,
        get_mcp_artifact,
        canvas_auto_save,
        get_canvas_diagram,
        update_mermaid_source,
        get_mermaid_preview,
    )

Architecture:
    docs/se/L1/Gesamtsystem/L2/DiagramServiceSystem/
    L2_DiagramServiceSystem_Architecture.md
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from application.event_bus import publish_entity_event
from application.models import DomainEventOutbox
from diagram.canvas_editor import CanvasEditor, CanvasExportResult  # noqa: F401
from diagram.manager import (  # noqa: F401
    DiagramManager,
    DiagramResult,
    DiagramRevisionNotFoundError,
    DiagramValidationError,
)
from diagram.mcp_artifact_provider import McpArtifactProvider
from diagram.mermaid_live_renderer import LivePreviewData, MermaidLiveRenderer  # noqa: F401
from diagram.models import Diagram, DiagramRevision  # noqa: F401
from diagram.traceability_connector import sync_node_links
from diagram.validator import ValidationResult  # noqa: F401  (H1: re-exported)
from persistence.transactions import atomic_transaction
from application.reaction_rules.writes import (
    before_delete,
)

if TYPE_CHECKING:
    from auth_tenancy.context import AuthContext
    from persistence.models import Tenant, User

# ---------------------------------------------------------------------------
# Module-level singletons (lazy-initialised, stateless)
# ---------------------------------------------------------------------------

_manager = DiagramManager()
_mcp_provider = McpArtifactProvider(diagram_manager=_manager)
_mermaid_renderer = MermaidLiveRenderer(manager=_manager)
_canvas_editor = CanvasEditor(manager=_manager)


# ---------------------------------------------------------------------------
# IF-L1-032: ApplicationService → DiagramManager CRUD
# ---------------------------------------------------------------------------

def create_diagram(
    *,
    ctx: AuthContext | None = None,
    name: str,
    diagram_type: str,
    payload_format: str,
    content: str,
    tenant: object,
    description: str = "",
    created_by: object | None = None,
    target_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID,
) -> Diagram:
    """Create a new Diagram with its content at revision 1.

    IF-L1-032 entry point for ApplicationService.

    Args:
        name:           Human-readable diagram name.
        diagram_type:   One of 'block' | 'flow' | 'context'.
        payload_format: One of 'mermaid' | 'plantuml' | 'json'.
        content:        Raw diagram payload string.
        tenant:         Active Tenant ORM object.
        description:    Optional description.
        created_by:     Optional User ORM object for audit.
        target_id:      Optional target Artifact UUID for a 'references' TraceLink.
        workspace_id:   Owning workspace UUID (REQ-173). Required since F1.2-T2
                        (#1374) — a workspace-less Diagram could never be
                        linked or baselined.

    Returns:
        The created Diagram ORM object.

    Raises:
        DiagramValidationError: If the payload fails type-specific validation.

    REQ-L2-DS-001, REQ-L3-DM-001, REQ-173
    """
    return _manager.create_diagram(
        ctx=ctx,
        name=name,
        diagram_type=diagram_type,
        payload_format=payload_format,
        content=content,
        tenant=tenant,
        description=description,
        created_by=created_by,
        target_id=target_id,
        workspace_id=workspace_id,
    )


def update_diagram(
    *,
    ctx: AuthContext | None = None,
    diagram_id: uuid.UUID,
    payload_format: str,
    content: str,
    modified_by: object | None = None,
    target_id: uuid.UUID | None = None,
) -> DiagramRevision:
    """Update a Diagram, recording content revision N+1.

    IF-L1-032 entry point for ApplicationService.

    Args:
        diagram_id:     UUID of the Diagram to update.
        payload_format: New payload format.
        content:        New diagram payload string.
        modified_by:    Optional User ORM object for audit.
        target_id:      Optional target Artifact UUID for additional TraceLink.

    Returns:
        The newly recorded DiagramRevision.

    Raises:
        Diagram.DoesNotExist:   If diagram_id not found (tenant-scoped).
        DiagramValidationError: If the new payload is invalid.

    REQ-L2-DS-001, REQ-L3-DM-002
    """
    return _manager.update_diagram(
        ctx=ctx,
        diagram_id=diagram_id,
        payload_format=payload_format,
        content=content,
        modified_by=modified_by,
        target_id=target_id,
    )


def get_diagram(
    diagram_id: uuid.UUID,
    version_number: int | None = None,
) -> DiagramResult:
    """Retrieve a Diagram enriched with render information.

    IF-L1-032 entry point for ApplicationService.

    Args:
        diagram_id:     UUID of the Diagram to retrieve.
        version_number: Optional specific version number. Defaults to current.

    Returns:
        DiagramResult(diagram, version, renderable).

    Raises:
        Diagram.DoesNotExist: If diagram_id not found.

    REQ-L2-DS-001, REQ-L2-DS-003, REQ-L3-DM-003
    """
    return _manager.get_diagram(
        diagram_id=diagram_id,
        version_number=version_number,
    )


def get_diagram_header(diagram_id: uuid.UUID, tenant_id: uuid.UUID) -> Diagram:
    """Return a single tenant-scoped Diagram header by id (REQ-066, REQ-173).

    Encapsulates the tenant-scoped ORM lookup so REST views stay ORM-free.
    Unlike ``get_diagram``, this returns the bare Diagram header (no version /
    render enrichment) — used by DiagramViewSet._resolve_workflow_target to
    read workspace_id without pulling in DiagramManager's render pipeline.

    Args:
        diagram_id: UUID of the target Diagram.
        tenant_id:  Active tenant primary key (isolation boundary).

    Returns:
        The matching :class:`Diagram` instance.

    Raises:
        Diagram.DoesNotExist: When no Diagram with the given id exists for
            the tenant.

    req_id: REQ-066, REQ-173, REQ-L2-DS-001
    """
    return Diagram.objects.get(id=diagram_id, tenant_id=tenant_id)


def _write_delete_audit(diagram: Diagram, ctx: AuthContext, change_reason: str) -> None:
    """Record the diagram soft-delete on the audit trail (REQ-L2-AS-019, P1.10).

    Mirrors ``application.base.ServiceBase._audit`` — the writer every domain
    ``delete_*`` service uses — because ``delete_diagram`` is a module-level
    function with no service base to inherit from: same actor-type
    normalisation (defensive against test doubles), same MCP ``client_name``
    enrichment for an agent caller, and the caller's ``change_reason`` on the
    entry's own column so an auditor sees the same value for the REST and MCP
    deletions.
    """
    from audit.services import log_write

    actor_type = ctx.actor_type if ctx.actor_type in ("user", "agent") else "user"
    details = None
    if actor_type == "agent" and ctx.agent_label:
        details = {"client_name": ctx.agent_label}
    log_write(
        actor=str(ctx.user_id),
        actor_type=actor_type,
        operation="delete",
        entity_type="Diagram",
        entity_id=diagram.id,
        change_reason=change_reason or None,
        details=details,
    )


@atomic_transaction
def delete_diagram(
    diagram_id: uuid.UUID,
    tenant_id: uuid.UUID,
    ctx: AuthContext,
    *,
    change_reason: str = "",
) -> None:
    """Soft-delete a tenant-scoped Diagram via the workflow engine's outdate()
    (REQ-066, REQ-006/Phase 0).

    Encapsulates the tenant-scoped ORM lookup so REST views stay ORM-free.
    Physical deletion intentionally avoided — the Diagram row and its
    versions remain for audit/history purposes; ``outdate()`` marks the item
    "outdated" in ``WorkflowItemState`` (Diagram is not registered in
    ``workflow.lifecycle_manager._STATUS_MIRROR_MODELS``, so no denormalized
    field on Diagram itself is written).

    I5 (Codeberg #353 final review): a soft-deleted diagram must not leave
    its ``DIAGRAM_REF`` TraceLinks dangling forever — nothing else prunes
    them, since the reconciler (``diagram.traceability_connector.
    sync_node_links``) otherwise only runs on create/update. After the
    ``outdate()`` transition, the reconciler is called with an empty
    node_graph so every existing ``DIAGRAM_REF`` link for this diagram's
    shadow Artifact is deleted (the reconciler's own guard makes this a
    no-op when the diagram never had a shadow Artifact / never carried any
    refs — see ``sync_node_links`` docstring). ``@atomic_transaction`` wraps
    the whole function so both steps commit or roll back together.

    P1.10: the resolved soft-delete reason is recorded on the ``AuditEntry``
    this function writes (REQ-L2-AS-019) — ``outdate()`` itself ignores its
    ``reason`` argument since Phase 4, so before this the MCP ``diagram.outdate``
    had no DOMAIN audit entry carrying the caller's reason. The keyword-only
    default keeps every existing caller (the REST ``destroy`` action passes
    positionally) unchanged.

    Args:
        diagram_id: UUID of the Diagram to delete.
        tenant_id:  Active tenant primary key (isolation boundary).
        ctx:        Resolved AuthContext of the caller (REQ-165/REQ-167: the
            WorkflowEngine is the sole authority for the transition).
        change_reason: Optional justification from the request; stored on the
            audit entry.

    Raises:
        Diagram.DoesNotExist: If no diagram with the given id exists for the
            tenant.

    req_id: REQ-066, REQ-L2-DS-001
    """
    from workflow.services import outdate

    diagram = Diagram.objects.get(id=diagram_id, tenant_id=tenant_id)
    before_delete(ctx, diagram.artifact_id)
    outdate(
        item_id=diagram.id,
        item_type="Diagram",
        workspace_id=diagram.workspace_id,
        ctx=ctx,
        reason=change_reason or "deleted via diagram delete",
    )
    _write_delete_audit(diagram, ctx, change_reason)
    sync_node_links(diagram, {"nodes": [], "edges": []}, created_by_id=ctx.user_id)

    # Plan A, T-A2-4: index hook. A soft delete leaves the row in place, so the
    # point is removed here rather than by the row disappearing.
    publish_entity_event(
        DomainEventOutbox.EventType.DIAGRAM_DELETED,
        entity_id=diagram.id,
        workspace_id=diagram.workspace_id,
        payload={"name": diagram.name},
    )


def list_diagrams(
    workspace_id: uuid.UUID,
    tenant_id: uuid.UUID,
    include_deleted: bool = False,
) -> list[Diagram]:
    """Return all Diagrams for a workspace, tenant-scoped (MCP diagram.query).

    Diagram has no denormalized status mirror field (see ``delete_diagram``
    docstring) — soft-deleted (outdated) rows are excluded via
    ``workflow.services.outdated_item_ids("Diagram", ...)`` instead of a
    ``lifecycle_status`` filter.

    Args:
        workspace_id:    UUID of the owning workspace.
        tenant_id:       Active tenant primary key (isolation boundary).
        include_deleted: If True, include outdated (soft-deleted) diagrams.
            Defaults to False.

    Returns:
        List of Diagram ORM objects, newest first. Deterministic: ``-id`` is the
        unique tiebreaker, so two diagrams created in the same timestamp tick
        cannot swap places between two requests (Listen-DoD, KA-ALL-10).

    req_id: REQ-066, REQ-173, REQ-L2-DS-001
    """
    qs = Diagram.objects.filter(workspace_id=workspace_id, tenant_id=tenant_id)
    if not include_deleted:
        from workflow.services import outdated_item_ids

        qs = qs.exclude(
            id__in=outdated_item_ids("Diagram", tenant_id=tenant_id)
        )
    return list(qs.order_by("-created_at", "-id"))


def list_versions(diagram_id: uuid.UUID) -> list[DiagramRevision]:
    """Return all recorded content revisions of a Diagram, oldest-first.

    IF-L1-032 entry point for ApplicationService.

    Args:
        diagram_id: UUID of the parent Diagram.

    Returns:
        List of DiagramRevision objects, version_number ascending.

    Raises:
        Diagram.DoesNotExist: If diagram_id not found.

    REQ-L2-DS-001, REQ-L3-DM-004
    """
    return _manager.list_versions(diagram_id=diagram_id)


# ---------------------------------------------------------------------------
# IF-L1-058 / IF-L1-060: CanvasEditor → Canvas Auto-Save + Export
# REQ-L1-056, REQ-L2-DS-006
# ---------------------------------------------------------------------------

def canvas_auto_save(
    *,
    stroke_data: dict,
    tenant: object,
    diagram_id: uuid.UUID | None = None,
    name: str = "Canvas Drawing",
    user: object | None = None,
    target_id: uuid.UUID | None = None,
    workspace_id: uuid.UUID | None = None,
    ctx: AuthContext | None = None,
) -> Diagram:
    """Auto-Save canvas stroke data (IF-L1-058 entry point).

    Validates stroke data via IF-DS-INT-004, then persists via IF-DS-INT-005.
    Creates a new canvas diagram or updates an existing one (new version).

    Args:
        stroke_data: Canvas stroke data dict with 'strokes' key.
        tenant:      Active Tenant ORM object.
        diagram_id:  Optional UUID of existing diagram (update). None = create.
        name:        Diagram name (used only on create).
        user:        Optional User ORM object for audit.
        target_id:   Optional target Artifact UUID for TraceLink creation.
        workspace_id: Owning workspace UUID, used only on create — without it
            the new Diagram gets no backing Artifact and no content history
            (see CanvasEditor.handle_stroke_update).

    Returns:
        The created or updated Diagram ORM object.

    Raises:
        DiagramValidationError: If stroke data fails validation.

    REQ-L2-DS-006, REQ-L1-056
    """
    return _canvas_editor.handle_stroke_update(
        diagram_id=diagram_id,
        stroke_data=stroke_data,
        tenant=tenant,
        user=user,
        name=name,
        target_id=target_id,
        workspace_id=workspace_id,
        ctx=ctx,
    )


def get_canvas_diagram(
    diagram_id: uuid.UUID,
    version_number: int | None = None,
) -> CanvasExportResult:
    """Retrieve a canvas diagram with stroke data and SVG export (IF-L1-060).

    Args:
        diagram_id:     UUID of the canvas diagram.
        version_number: Optional specific version. Defaults to current.

    Returns:
        CanvasExportResult with stroke_data, svg, and version info.

    Raises:
        Diagram.DoesNotExist: If diagram_id not found.

    REQ-L2-DS-006, REQ-L1-056
    """
    return _canvas_editor.get_canvas(
        diagram_id=diagram_id,
        version_number=version_number,
    )


# ---------------------------------------------------------------------------
# IF-L1-033: McpServer → McpArtifactProvider
# ---------------------------------------------------------------------------

def get_mcp_artifact(diagram_id: str) -> dict:
    """Handle MCP 'artifact.get' call for a diagram artefact.

    IF-L1-033 entry point for McpServer.

    Args:
        diagram_id: String UUID of the diagram.

    Returns:
        MCP response dict (see McpArtifactProvider.get_artifact).

    REQ-L2-DS-005, REQ-L3-MAP-001
    """
    return _mcp_provider.get_artifact(diagram_id=diagram_id)


# ---------------------------------------------------------------------------
# IF-L1-059, IF-L1-061: MermaidLiveRenderer — COMP-DS-007
# REQ-L1-057, REQ-L2-DS-007
# ---------------------------------------------------------------------------

def update_mermaid_source(
    *,
    diagram_id: uuid.UUID,
    source: str,
    tenant: object,
    user: object | None = None,
    ctx: AuthContext | None = None,
) -> DiagramRevision:
    """Update Mermaid source code for an existing diagram.

    IF-L1-059 entry point: PUT /api/v1/diagrams/{id}/mermaid-source

    Validates the Mermaid source and persists via DiagramManager.

    Args:
        diagram_id: UUID of the diagram to update.
        source:     New Mermaid source code.
        tenant:     Active Tenant ORM object.
        user:       Optional User ORM object for audit.

    Returns:
        The newly recorded DiagramRevision (NOT the Diagram row) — it
        carries no diagram id usable for a lookup; use the caller's own.

    Raises:
        DiagramValidationError: If source validation fails.
        Diagram.DoesNotExist:   If diagram_id not found.

    REQ-L2-DS-007, REQ-L1-057
    """
    return _mermaid_renderer.handle_source_update(
        diagram_id=diagram_id,
        source=source,
        tenant=tenant,
        user=user,
        ctx=ctx,
    )


def get_mermaid_preview(
    diagram_id: uuid.UUID,
) -> LivePreviewData:
    """Retrieve all data needed for Mermaid live preview.

    IF-L1-061 output: Source code + Render-Hints + Export data.

    Fallback behavior (REQ-L2-DS-007 AC5/AC9):
      If rendering fails, the source code is still returned in fallback_mode=True.

    Args:
        diagram_id: UUID of the diagram.

    Returns:
        LivePreviewData with source, render_hints, and fallback info.

    Raises:
        Diagram.DoesNotExist: If diagram_id not found (only in non-fallback cases).

    REQ-L2-DS-007, REQ-L1-057
    """
    return _mermaid_renderer.get_live_preview_data(diagram_id=diagram_id)


def validate_mermaid_source(
    source: str,
    diagram_type: str = "",
) -> ValidationResult:
    """Validate Mermaid source code for the 5 supported types.

    Convenience wrapper around MermaidLiveRenderer.validate_mermaid_source().

    Args:
        source:       Raw Mermaid source code string.
        diagram_type: Optional declared diagram type for cross-check.

    Returns:
        ValidationResult with is_valid, error_msg, line_number, diagram_type.

    REQ-L2-DS-007, REQ-L1-057
    """
    return _mermaid_renderer.validate_mermaid_source(source, diagram_type)


# ---------------------------------------------------------------------------
# Tenant/user resolution (ADR-01, issue #124)
# ---------------------------------------------------------------------------
#
# ``create_diagram``/``update_diagram`` take ORM ``Tenant``/``User`` objects
# rather than bare ids, because ``TenantScopedModel`` requires the instance.
# Callers therefore need a way to turn the ids on an ``AuthContext`` into those
# objects. That lookup used to live in ``mcp_server/tools/diagram.py``, which
# violated ADR-01's Single-Entry-Point rule; it now lives here, next to the
# contract that forces it. The queries are byte-for-byte the ones the MCP tool
# ran before, so the observable behaviour — including ``Tenant.DoesNotExist``
# propagating out of ``resolve_tenant`` and ``resolve_user`` returning ``None``
# for an unknown/absent user id — is unchanged.


def resolve_tenant(tenant_id: uuid.UUID) -> Tenant:
    """Return the ``Tenant`` ORM object for ``tenant_id``.

    Args:
        tenant_id: UUID of the tenant, typically ``AuthContext.tenant_id``.

    Returns:
        The Tenant ORM object required by ``create_diagram``/``update_diagram``.

    Raises:
        Tenant.DoesNotExist: If no tenant with that id exists.
    """
    from persistence.models import Tenant

    return Tenant.objects.get(id=tenant_id)


def resolve_user(user_id: uuid.UUID | None) -> User | None:
    """Return the ``User`` ORM object for ``user_id``, or ``None``.

    Args:
        user_id: UUID of the user, typically ``AuthContext.user_id``. May be
            ``None`` for machine/API-key contexts without a user.

    Returns:
        The User ORM object used for audit attribution, or ``None`` when the
        id is absent or matches no row.
    """
    from persistence.models import User

    return User.objects.filter(id=user_id).first()


# ---------------------------------------------------------------------------
# Re-exports for downstream consumers
# ---------------------------------------------------------------------------

__all__ = [
    # CRUD operations
    "create_diagram",
    "update_diagram",
    "get_diagram",
    "get_diagram_header",
    "delete_diagram",
    "list_diagrams",
    "list_versions",
    "get_mcp_artifact",
    # Canvas editor — COMP-DS-006
    "canvas_auto_save",
    "get_canvas_diagram",
    # Mermaid live renderer — COMP-DS-007
    "update_mermaid_source",
    "get_mermaid_preview",
    "validate_mermaid_source",
    # Tenant/user resolution — ADR-01 (#124)
    "resolve_tenant",
    "resolve_user",
    # DTOs
    "CanvasExportResult",
    "DiagramResult",
    "DiagramRevisionNotFoundError",
    "DiagramValidationError",
    "LivePreviewData",
    # ORM types
    "Diagram",
    "DiagramRevision",
]
