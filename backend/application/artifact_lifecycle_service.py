"""COMP-AS-049 ArtifactLifecycleService — generic artifact lifecycle surface.

leaf_id : COMP-AS-049
req_id  : REQ-L2-AS-001 (single entry point),
          REQ-L2-WE-001 (workflow engine authority),
          REQ-L1-090 / REQ-L1-091 (artifact history / diff)

Issue #2233 (UI <-> REST <-> MCP parity) found four gaps where the UI and the
per-entity REST routes could do something no MCP tool could: read the allowed
workflow transitions of an artifact, perform a single transition, read its
history, and diff/version it. The per-entity REST actions already existed
(``WorkflowTransitionsMixin`` for transitions/workflow-history,
``ArtifactDiffService`` for versions/diff) but were only reachable through a
type-specific route or a dedicated tool group (``document.*``).

This service is the transport-neutral seam those generic MCP tools need. It
adds **no** second state machine, **no** second differ and **no** second
history store:

* transitions go through :class:`application.workflow_facade.WorkflowFacade`
  (or :class:`application.document_service.DocumentService` for Documents, whose
  transition carries the freeze/revision side effects — issue #1981);
* versions/diff go through :class:`application.artifact_diff_service.ArtifactDiffService`;
* history reads the same two append-only stores the REST routes read:
  ``WorkflowHistoryEntry`` (via the facade) for ``source="workflow"`` and
  ``audit.AuditEntry`` (via ``AuditLogQuery``) for ``source="audit"``.

Everything is keyed by the **backing Artifact id** (what every transport
publishes as ``artifact_id``), never by the typed row id. The typed row id the
workflow engine needs is derived here, once, through the Layer-0 registry
``persistence.artifact_backing`` (ADR-01: no adapter layer performs this ORM
translation itself).

``BulkUpdateService`` reuses :meth:`ArtifactLifecycleService.resolve` and
:meth:`ArtifactLifecycleService.apply_transition` for its batch transition, so
the single-item and batch write paths cannot drift on the Document special
case or on the artifact -> typed-row translation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from application.base import NotFoundError, ServiceBase, ValidationError
from application.preset_policy_service import get_preset_policy_service
from auth_tenancy.context import AuthContext
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for
from persistence.models import Artifact
from workflow import state_reader
from workflow.models import WorkflowItemState

logger = logging.getLogger(__name__)

__all__ = ["ArtifactLifecycleService", "ArtifactTarget"]

#: Page size bounds for the audit-history view (mirrors the REST requirement
#: history route: default 50, capped at 100).
_AUDIT_DEFAULT_PAGE_SIZE = 50
_AUDIT_MAX_PAGE_SIZE = 100


@dataclass(frozen=True)
class ArtifactTarget:
    """Everything the lifecycle operations need to know about one artifact.

    Attributes:
        artifact_id: ``persistence.Artifact`` id (the id all transports publish).
        item_type: ``Artifact.artifact_type`` — the workflow engine's item type.
        entity_id: id of the typed row backing the artifact (what
            ``WorkflowFacade`` keys on, never the Artifact id).
        workspace_id: owning workspace, read from ``Artifact.workspace_id``.
    """

    artifact_id: UUID
    item_type: str
    entity_id: UUID
    workspace_id: UUID


class ArtifactLifecycleService(ServiceBase):
    """Generic, transport-neutral reads and the single-artifact transition write."""

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def resolve(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        *,
        item_type: str | None = None,
    ) -> ArtifactTarget:
        """Return the typed target for *artifact_id*, or raise a typed error.

        Args:
            artifact_id: UUID of the backing ``Artifact`` row.
            ctx: Resolved caller context (tenant + roles).
            item_type: Optional caller-supplied type. When given it must equal
                the stored ``Artifact.artifact_type``; a mismatch is a request
                defect, not a silent retarget.

        Raises:
            NotFoundError: No such artifact in the caller's tenant, or the
                artifact has no typed row behind it (a data defect that must
                still not confirm the artifact exists).
            ValidationError: The caller-supplied ``item_type`` disagrees with
                the stored type, the artifact is workspace-less, or its type is
                not a backed artifact type.
        """
        self._set_tenant_context(ctx)

        artifact = (
            Artifact.objects.filter(id=artifact_id)
            .only("id", "artifact_type", "workspace_id")
            .first()
        )
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")

        stored_type = artifact.artifact_type
        if item_type is not None:
            requested = str(item_type).strip()
            if requested and requested != stored_type:
                raise ValidationError(
                    f"Artifact {artifact_id} is a '{stored_type}', not a "
                    f"'{requested}'"
                )

        if artifact.workspace_id is None:
            raise ValidationError(
                f"Artifact {artifact_id} has no workspace and cannot be "
                "addressed by a workspace-scoped operation"
            )
        if stored_type not in ARTIFACT_TYPE_MODELS:
            raise ValidationError(
                f"Artifact type '{stored_type}' has no typed row and cannot be "
                "transitioned, versioned or diffed"
            )

        entity_id = (
            model_for(stored_type)
            .objects.filter(artifact_id=artifact.id)
            .values_list("id", flat=True)
            .first()
        )
        if entity_id is None:
            raise NotFoundError(
                f"No {stored_type} row backs artifact {artifact_id}"
            )

        return ArtifactTarget(
            artifact_id=artifact.id,
            item_type=stored_type,
            entity_id=entity_id,
            workspace_id=artifact.workspace_id,
        )

    # ------------------------------------------------------------------
    # Transitions (read + write)
    # ------------------------------------------------------------------

    def available_transitions(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        *,
        item_type: str | None = None,
    ) -> dict[str, Any]:
        """Return the artifact's workflow state and the moves allowed from it.

        The payload mirrors the REST ``GET .../transitions/`` response
        (``WorkflowTransitionsMixin``) so an agent and the UI read one contract:
        ``current_state``, the workflow ``version`` a caller echoes back as
        ``expected_version``, the full ``states`` list and every
        ``allowed_transitions`` entry with its effective gates.

        #2503: each entry additionally carries ``allowed``/``reason`` — an
        entrance the CCB separation-of-duties rule would refuse is reported as
        ``allowed: false`` with its reason instead of being silently absent, so
        the caller learns that the move exists *and* why it is not theirs.
        """
        target = self.resolve(artifact_id, ctx, item_type=item_type)
        self._assert_item_read_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )

        from application.workflow_facade import WorkflowFacade

        available = WorkflowFacade().get_available_transitions(
            item_id=target.entity_id,
            ctx=ctx,
            item_type=target.item_type,
            workspace_id=target.workspace_id,
        )
        preset_requires = get_preset_policy_service().is_change_reason_required(
            str(target.workspace_id)
        )
        # #2503: predict the CCB separation-of-duties refusal instead of letting
        # the client discover it via a 403. Imported locally like every other
        # Layer-2 import in this method; the rule itself is NOT re-implemented
        # here -- ``predict_separation_of_duties`` asks the gate.
        from application.change_impact_gate import predict_separation_of_duties

        blocked = predict_separation_of_duties(
            item_type=target.item_type,
            item_id=target.entity_id,
            to_states=[transition.to_state for transition in available.transitions],
            actor=ctx,
        )
        return {
            "artifact_id": str(target.artifact_id),
            "item_type": target.item_type,
            "current_state": available.current_state,
            "version": self._workflow_version(target),
            "states": list(available.states),
            "allowed_transitions": [
                {
                    "target_state": transition.to_state,
                    # REQ-169: report the EFFECTIVE gate (transition flag OR
                    # workspace preset), exactly like the REST route, so a
                    # client collects a reason exactly when it is required.
                    "requires_change_reason": (
                        transition.requires_change_reason or preset_requires
                    ),
                    "signature_gate": transition.signature_gate,
                    # #2503 (additive): ``allowed`` is False only for a move the
                    # separation-of-duties rule will refuse, and ``reason`` names
                    # why. Both keys are always present so a client never has to
                    # branch on their existence. Dropping the entry instead would
                    # hide that the decision exists.
                    "allowed": transition.to_state not in blocked,
                    "reason": blocked.get(transition.to_state),
                }
                for transition in available.transitions
            ],
        }

    def transition(
        self,
        artifact_id: UUID,
        target_state: str,
        ctx: AuthContext,
        *,
        change_reason: str = "",
        credential: str = "",
        expected_version: int | None = None,
        item_type: str | None = None,
    ) -> dict[str, Any]:
        """Perform one gated workflow transition on an artifact.

        The workspace's own graph decides whether the edge exists; the preset /
        transition role gates, the change-reason policy and the signature gate
        all run inside the workflow engine (this service adds none of them).
        What it does add is the item-level write rule (issue #1716) and the
        artifact -> typed-row translation.

        Raises:
            ValidationError: Request defect, unknown edge, preset policy refusal.
            NotFoundError: Unknown artifact / typed row / item-level ``none``.
            PermissionDeniedError: Role gate refusal.
            OptimisticLockError: A concurrent transition won the race (409).
        """
        target = self.resolve(artifact_id, ctx, item_type=item_type)
        self._assert_item_write_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )
        previous_state = state_reader.current_state(
            target.item_type, target.entity_id
        )
        new_state = self.apply_transition(
            target,
            target_state,
            ctx,
            change_reason=change_reason,
            credential=credential,
            expected_version=expected_version,
        )
        return {
            "artifact_id": str(target.artifact_id),
            "item_type": target.item_type,
            "previous_state": previous_state,
            "new_state": new_state,
            # M3 parity with the REST route: the revision to send back as
            # ``expected_version`` on the next call.
            "version": self._workflow_version(target),
        }

    def apply_transition(
        self,
        target: ArtifactTarget,
        target_state: str,
        ctx: AuthContext,
        *,
        change_reason: str = "",
        credential: str = "",
        expected_version: int | None = None,
    ) -> str:
        """Run *target* through its owning transition path; return the new state.

        Documents are the one type whose transition carries side effects (the
        F-1 freeze, the F-5 ``Document.version`` bump and the ``ArtifactVersion``
        snapshot) implemented in ``DocumentService.transition_status`` — not in
        the bare facade. Routing Documents straight through the facade (issue
        #1981) skipped all three, so a released document stayed writable and had
        no revision provenance. Every other type stays on the facade.

        Shared with :meth:`application.bulk_update_service.BulkUpdateService.bulk_transition`
        so the single and batch paths cannot diverge.
        """
        # Issue #2577 (system audit 2026-12-20): bulk_transition reaches this
        # method directly, so the item-level write rule has to live here as
        # well as in ``transition`` above. Without it a caller holding only
        # ``read`` (or ``none``) could move any artifact through the batch
        # endpoint while PATCH/DELETE correctly refused.
        self._assert_item_write_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )
        if target.item_type == "Document":
            from application.document_service import DocumentService

            DocumentService().transition_status(
                document_id=target.entity_id,
                target_state=target_state,
                ctx=ctx,
                change_reason=change_reason,
                credential=credential,
                expected_version=expected_version,
            )
            return str(
                state_reader.current_state("Document", target.entity_id)
            )

        from application.workflow_facade import WorkflowFacade

        result = WorkflowFacade().transition(
            target.entity_id,
            target_state,
            change_reason,
            ctx,
            credential=credential,
            item_type=target.item_type,
            workspace_id=target.workspace_id,
            expected_version=expected_version,
        )
        return str(result.new_state)

    # ------------------------------------------------------------------
    # History
    # ------------------------------------------------------------------

    def history(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        *,
        source: str = "workflow",
        item_type: str | None = None,
        page: int = 1,
        page_size: int = _AUDIT_DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        """Return the artifact's append-only history.

        ``source="workflow"`` (default) reads ``WorkflowHistoryEntry`` through
        the facade — the transition audit trail the REST
        ``GET .../workflow-history/`` route serves. ``source="audit"`` reads
        ``AuditEntry`` through ``AuditLogQuery`` — the operation trail the REST
        ``GET /requirements/{id}/history/`` route serves, for every artifact
        type here.

        Raises:
            ValidationError: Unknown ``source`` or out-of-range pagination.
        """
        if source not in ("workflow", "audit"):
            raise ValidationError(
                f"source must be 'workflow' or 'audit', got {source!r}"
            )
        target = self.resolve(artifact_id, ctx, item_type=item_type)
        self._assert_item_read_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )

        if source == "workflow":
            return self._workflow_history(target, ctx)
        return self._audit_history(target, ctx, page=page, page_size=page_size)

    def _workflow_history(
        self, target: ArtifactTarget, ctx: AuthContext
    ) -> dict[str, Any]:
        from application.workflow_facade import WorkflowFacade

        entries = WorkflowFacade().get_history(
            item_id=target.entity_id,
            ctx=ctx,
            item_type=target.item_type,
            workspace_id=target.workspace_id,
        )
        results = [
            {
                "id": str(entry.id),
                "from_state": entry.from_state,
                "to_state": entry.to_state,
                "actor": entry.transitioned_by,
                "change_reason": entry.change_reason,
                "transitioned_at": entry.transitioned_at.isoformat(),
                # Only the boolean: the seal value itself is never exposed
                # (same rule as the REST route).
                "sealed": bool(entry.signature_seal),
            }
            for entry in entries
        ]
        return {
            "artifact_id": str(target.artifact_id),
            "item_type": target.item_type,
            "source": "workflow",
            "count": len(results),
            "results": results,
        }

    def _audit_history(
        self,
        target: ArtifactTarget,
        ctx: AuthContext,
        *,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        if page < 1:
            raise ValidationError("page must be >= 1")
        if page_size < 1:
            raise ValidationError("page_size must be >= 1")
        page_size = min(page_size, _AUDIT_MAX_PAGE_SIZE)

        from audit.query import AuditLogQuery, AuditQueryFilters

        result = AuditLogQuery.query(
            filters=AuditQueryFilters(
                entity_id=target.entity_id,
                entity_type=target.item_type,
            ),
            page=page,
            page_size=page_size,
        )
        results = [
            {
                "id": str(entry.id),
                "actor": entry.actor,
                "actor_type": entry.actor_type,
                "operation": entry.op,
                "timestamp": entry.timestamp.isoformat(),
                "change_reason": entry.change_reason,
                "entity_version": entry.entity_version,
                "source": entry.source,
            }
            for entry in result.entries
        ]
        return {
            "artifact_id": str(target.artifact_id),
            "item_type": target.item_type,
            "source": "audit",
            "page": result.page,
            "page_size": result.page_size,
            "total": result.total,
            "count": len(results),
            "results": results,
        }

    # ------------------------------------------------------------------
    # Versions / diff (delegated to ArtifactDiffService — no second differ)
    # ------------------------------------------------------------------

    def versions(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        *,
        item_type: str | None = None,
    ) -> dict[str, Any]:
        """List an artifact's retrievable content revisions, oldest first."""
        target = self.resolve(artifact_id, ctx, item_type=item_type)
        self._assert_item_read_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )

        from application.artifact_diff_service import ArtifactDiffService

        versions = ArtifactDiffService().list_versions(target.artifact_id, ctx)
        return {
            "artifact_id": str(target.artifact_id),
            "item_type": target.item_type,
            "versions": versions,
            "count": len(versions),
        }

    def diff(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        *,
        from_version: int = 0,
        to_version: int | None = None,
        item_type: str | None = None,
    ) -> dict[str, Any]:
        """Field-level diff between two revisions, via ``ArtifactDiffService``.

        ``to_version`` defaults to the newest stored revision (``0`` when the
        artifact has none yet), which is what "show me what changed last" means
        for a caller that does not track revision numbers.
        """
        target = self.resolve(artifact_id, ctx, item_type=item_type)
        self._assert_item_read_permission(
            ctx, target.artifact_id, workspace_id=target.workspace_id
        )

        from application.artifact_diff_service import ArtifactDiffService

        service = ArtifactDiffService()
        resolved_to = to_version
        if resolved_to is None:
            revisions = service.list_versions(target.artifact_id, ctx)
            resolved_to = max(
                (int(entry["version"]) for entry in revisions), default=0
            )
        return service.diff(
            artifact_id=target.artifact_id,
            from_version=from_version,
            to_version=resolved_to,
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _workflow_version(self, target: ArtifactTarget) -> int | None:
        """Return the ``WorkflowItemState.version`` for *target*, or ``None``.

        ``None`` means "no workflow state row" (a workspace without a definition
        for this type), never revision 0.
        """
        return (
            WorkflowItemState.objects.filter(
                item_id=target.entity_id,
                item_type=target.item_type,
                workspace_id=target.workspace_id,
            )
            .values_list("version", flat=True)
            .first()
        )
