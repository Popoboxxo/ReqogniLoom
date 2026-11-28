"""
COMP-AS-007 WorkflowFacade — Workflow state transition orchestrator.

leaf_id : COMP-AS-007
req_id  : REQ-L1-009, REQ-L2-AS-009, REQ-L2-AS-010

Orchestrates workflow transitions for all artifact types. Delegates the actual
state machine execution to workflow.services (IF-WE-EXT-IN-001/002). Ensures
audit logging via _audit and preset-role validation via PresetPolicyService.

Interface contracts implemented:
  IF-AS-EXT-IN-001  — inbound: transition, initialize_workflow_states
  IF-AS-INT-007     — outbound: PresetPolicyService.validate_transition_roles(workspace_id)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/Components/
    COMP-AS-007_WorkflowFacade/
"""
from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from django.db import DatabaseError, transaction

from auth_tenancy.context import AuthContext

# Backward-compat alias used by tests that patch 'application.workflow_facade.TenantContext'
TenantContext = AuthContext

from application.base import (
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.preset_policy_service import get_preset_policy_service

logger = logging.getLogger(__name__)

#: Soft wall-clock budget for the ``on_submit`` auto-analysis. The traversal is
#: already bounded by the node cap; this bound exists so a policy-induced slow
#: run cannot silently pass for a fast one — a breach blocks (409
#: ``CHANGE_IMPACT_TIMEOUT``) instead of allowing the transition.
_ON_SUBMIT_ANALYSIS_BUDGET_SECONDS: float = 120.0


def global_graph_payload(
    obj: Any,
    *,
    tenant_id: str,
    item_type: str,
    preset: str,
    propagated: int | None = None,
) -> dict[str, Any]:
    """Serialise a ``GlobalWorkflowDefinition`` (or ``None``) as ``WorkflowGraphGlobal``.

    Single source for the global workflow graph shape. Both transports render
    through this helper — the REST surface (``rest_api.global_default_views``)
    and the MCP ``workflow_default.*`` group — so the two cannot drift into two
    graph shapes (REQ-178, P1.8/M-11).

    ``obj is None`` is the *empty graph* of an uninitialised
    ``(item_type, preset)`` pair — ``initialized: False`` with no states and no
    transitions — not an error. When *obj* is present, ``initial_state`` is the
    first declared state (the store's convention) and ``states`` stays the
    stored document as-is.

    Args:
        obj: The ``GlobalWorkflowDefinition`` row, or ``None`` when the pair
            was never initialised.
        tenant_id: Tenant id used for the empty-graph branch (the row's own
            ``tenant_id`` wins when *obj* is present).
        item_type: Workflow item type, e.g. ``"Document"``.
        preset: Preset key, e.g. ``"ccb_approval"``.
        propagated: Additive and present only when supplied — the number of
            inheriting workspaces a mutation propagated to. The frontend reads
            it as optional (``frontend/src/api/workflow-defaults.ts``).

    Returns:
        The transport-neutral dict both surfaces serialise.
    """
    if obj is None:
        data: dict[str, Any] = {
            "scope": "global",
            "tenant_id": str(tenant_id),
            "item_type": item_type,
            "preset": preset,
            "initialized": False,
            "initial_state": None,
            "states": [],
            "transitions": [],
            "state_meta": {},
            "updated_at": None,
        }
    else:
        wf = obj.workflow_json or {}
        states = list(wf.get("states", []))
        data = {
            "scope": "global",
            "tenant_id": str(obj.tenant_id),
            "item_type": obj.item_type,
            "preset": obj.preset,
            "initialized": True,
            "initial_state": states[0] if states else None,
            "states": states,
            "state_meta": wf.get("state_meta", {}),
            "transitions": [
                {
                    "from_state": t.get("from_state"),
                    "to_state": t.get("to_state"),
                    "allowed_roles": list(t.get("allowed_roles", [])),
                    "requires_change_reason": bool(
                        t.get("requires_change_reason", False)
                    ),
                    "signature_gate": bool(t.get("signature_gate", False)),
                    "change_impact_gate": bool(t.get("change_impact_gate", False)),
                    "change_impact_refresh": bool(
                        t.get("change_impact_refresh", False)
                    ),
                    "change_set_freeze": bool(t.get("change_set_freeze", False)),
                }
                for t in wf.get("transitions", [])
            ],
            "updated_at": obj.modified_at,
        }
    if propagated is not None:
        # Additive field the UI spec surfaces as a toast; the frontend reads it
        # as optional (documented tolerance in api/workflow-defaults.ts).
        data["propagated_workspace_count"] = propagated
    return data


class WorkflowFacade(ServiceBase):
    """Single entry point for workflow state transitions.

    COMP-AS-007 (IF-AS-EXT-IN-001, IF-AS-INT-007).

    REQ-L3-WF-006: All engine calls + audit writes run inside transaction.atomic().

    Usage::

        facade = WorkflowFacade()
        result = facade.transition(
            item_id=req_uuid,
            target_state="In Review",
            change_reason="ready for review",
            ctx=auth_ctx,
            item_type="Requirement",
            workspace_id=ws_uuid,
        )
    """

    # ---------- Public API ----------

    def transition(
        self,
        item_id: UUID | str,
        target_state: str,
        change_reason: str,
        ctx: AuthContext,
        *,
        credential: str = "",
        item_type: str = "Requirement",
        workspace_id: UUID | str,
        expected_version: int | None = None,
    ):
        """Execute a workflow transition for an artifact.

        REQ-L3-WF-001 (validation), REQ-L3-WF-002 (delegation),
        REQ-L3-WF-003 (audit), REQ-L3-WF-004 (change_reason check),
        REQ-L3-WF-005/006 (atomic + rollback on error).

        Args:
            item_id: UUID of the item to transition.
            target_state: Requested new state name.
            change_reason: Required when preset mandates it.
            ctx: Fully resolved AuthContext.
            credential: Optional TOTP/password for SignatureGate transitions.
            item_type: Entity type (default "Requirement").
            workspace_id: Workspace UUID.
            expected_version: Optional caller's last-seen
                ``WorkflowItemState.version`` (CR-08). Forwarded to the engine
                so the version compare runs inside its row-locked transaction;
                a concurrent transition then answers 409 instead of silently
                overwriting the winner. When omitted (``None``) the row lock
                still serialises concurrent writers, but inside that lock the
                write is plain last-writer-wins: a caller that transitions
                without a revision cannot detect that someone else moved the
                item on and will overwrite it. The service wrappers that call
                this facade directly (the ADR, risk, issue, change-request,
                main-goal services and the Goal archive/restore paths) thread
                the revision through since AUD-2026-09-282; callers that omit
                it remain unprotected in that last-writer-wins sense.

        Returns:
            workflow.services.TransitionResult

        Raises:
            PermissionDeniedError: Preset-level role gate blocked transition.
            ValidationError: change_reason missing or transition not allowed.
            OptimisticLockError: A concurrent transition won the race (409).
        """
        self._set_tenant_context(ctx)

        item_uuid = UUID(str(item_id))
        ws_uuid = UUID(str(workspace_id))

        # REQ-L3-WF-004: change_reason check via PresetPolicyService (IF-AS-INT-008)
        self._check_change_reason(str(ws_uuid), change_reason)

        # REQ-L3-WF-001: preset-level role gate (IF-AS-INT-007)
        self._check_transition_roles(ctx, target_state, str(ws_uuid))

        # Spec §4.5 / plan S5.2b: the ``on_submit`` auto-analysis runs BEFORE
        # the transition transaction, in its own atomic block, only on the
        # ChangeRequest gate edge. Every entry point (``/transition/``,
        # ``/transitions/``, ``review.approve``, ``change_request.
        # submit_for_review``, ``artifact.bulk_transition``) reaches the engine
        # through this one seam. A failure/timeout blocks, never allows.
        self._maybe_auto_analyze_on_submit(
            item_uuid=item_uuid,
            ws_uuid=ws_uuid,
            item_type=item_type,
            target_state=target_state,
            ctx=ctx,
        )

        # REQ-L3-WF-002 + REQ-L3-WF-006: atomic wrap
        with transaction.atomic():
            from workflow.services import transition as wf_transition

            try:
                result = wf_transition(
                    item_id=item_uuid,
                    target_state=target_state,
                    change_reason=change_reason,
                    ctx=ctx,
                    credential=credential,
                    item_type=item_type,
                    workspace_id=ws_uuid,
                    expected_version=expected_version,
                )
            except Exception as exc:  # noqa: BLE001 — remaps domain errors and re-raises
                _remap_workflow_exc(exc)

            # REQ-L3-WF-003: audit inside same transaction. The operation MUST be
            # one of AuditEntry.OP_CHOICES ("transition"); "workflow.transition"
            # is not a valid choice and made AuditEntry.full_clean reject every
            # engine-audited transition (latent: unit tests mock _audit, so it was
            # only reachable once the service-level transition_status bypass — which
            # swallowed the resulting error — was retired in REQ-165/REQ-167).
            self._audit(
                ctx=ctx,
                operation="transition",
                entity_type=item_type,
                entity_id=item_uuid,
                change_reason=change_reason,
                details={
                    "previous_state": result.previous_state,
                    "new_state": result.new_state,
                    "workspace_id": str(ws_uuid),
                },
            )

            # Domain event (WorkflowTransitioned)
            self._emit_event(
                self._make_event(
                    event_type="WorkflowTransitioned",
                    entity_id=item_uuid,
                    workspace_id=ws_uuid,
                    payload={
                        "item_type": item_type,
                        "previous_state": result.previous_state,
                        "new_state": result.new_state,
                    },
                )
            )

        return result

    def _maybe_auto_analyze_on_submit(
        self,
        *,
        item_uuid: UUID,
        ws_uuid: UUID,
        item_type: str,
        target_state: str,
        ctx: AuthContext,
    ) -> None:
        """Run the ``on_submit`` change-impact analysis on the gate edge (S5.2b).

        Spec §4.5: when the policy trigger is ``on_submit``, submitting a
        ChangeRequest runs the analysis automatically; ``manual`` blocks with
        ``CHANGE_IMPACT_MISSING`` until a human starts it, and
        ``on_write``/``scheduled`` never run here.

        Runs in its **own** transaction before the transition and therefore
        contains the graph walk, ``bulk_create`` and any LLM call — the
        transition transaction itself only re-checks the fingerprint.

        Raises:
            ChangeImpactMissingError: The run failed unexpectedly; the
                transition is blocked rather than silently allowed.
            ChangeImpactTimeoutError: The run exceeded the soft time budget.
            PermissionDeniedError/NotFoundError: Propagate from the engine
                unchanged (authorization/existence, not a gate verdict).
        """
        if item_type != "ChangeRequest":
            return

        from workflow import state_reader
        from workflow.definition_store import (
            WorkflowDefinitionError,
            WorkflowDefinitionStore,
        )

        try:
            current_state = state_reader.current_state("ChangeRequest", item_uuid)
            if current_state is None:
                return
            definition = WorkflowDefinitionStore().get_definition(
                str(ws_uuid), "ChangeRequest"
            )
        except WorkflowDefinitionError:
            return

        edge = definition.get_transition(current_state, target_state)
        if edge is None or not edge.change_impact_gate:
            return

        from application.change_impact_policy import TRIGGER_KEY, resolved_policy

        try:
            policy = resolved_policy(
                tenant_id=ctx.tenant_id, workspace_id=ws_uuid
            )
        except Exception:  # noqa: BLE001 — the gate answers POLICY_UNAVAILABLE
            return
        if policy["effective"].get(TRIGGER_KEY) != "on_submit":
            return

        from application.base import (
            ChangeImpactMissingError,
            ChangeImpactTimeoutError,
            NotFoundError,
        )
        from application.change_impact_engine import ChangeImpactEngine
        from application.change_impact_summary import generate_summary, latest_completed_run

        started = time.monotonic()
        try:
            with transaction.atomic():
                run = ChangeImpactEngine().analyze(
                    item_uuid, ctx, trigger="on_submit"
                )
                if run.status == "completed":
                    # S5.4 generator: the gate requires the summary to belong to
                    # the latest completed run, so a successful auto-run must
                    # leave one behind.
                    generate_summary(item_uuid, ctx=ctx, run_id=run.id)
        except (PermissionDeniedError, NotFoundError):
            raise
        except Exception:  # noqa: BLE001 — a failed auto-run must block
            logger.exception(
                "workflow_facade: on_submit impact analysis failed for cr=%s",
                item_uuid,
            )
            raise ChangeImpactMissingError(
                "The automatic change-impact analysis for this change request "
                "failed. Run the analysis manually before submitting."
            ) from None

        elapsed = time.monotonic() - started
        if elapsed > _ON_SUBMIT_ANALYSIS_BUDGET_SECONDS:
            raise ChangeImpactTimeoutError(
                "The automatic change-impact analysis exceeded its time "
                f"budget ({_ON_SUBMIT_ANALYSIS_BUDGET_SECONDS:.0f}s). Re-run "
                "the analysis before submitting."
            )

        if run.status != "completed" and latest_completed_run(item_uuid) is None:
            raise ChangeImpactMissingError(
                "No completed change-impact analysis exists after the "
                "automatic run. Re-run the analysis before submitting."
            )

    def reactivate(
        self,
        item_id: UUID | str,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
    ):
        """Undo a soft-delete: restore an "outdated" item to its previous state.

        GH-443. The counterpart to the ``outdate()`` escape hatch that every
        ``*Service.delete_*`` method routes through: without it a soft-delete
        would be a one-way street through the REST API, since "outdated" is not
        part of any preset's state list and therefore cannot be left through
        the regular ``POST .../transitions/`` gate.

        Like :meth:`transition` this is a *write*: it checks the RBAC write gate
        (the workflow engine's ``force_transition`` deliberately performs no
        preset-role validation), runs atomically and writes an audit entry plus
        a ``WorkflowTransitioned`` domain event, so a restore is as traceable as
        the delete that preceded it.

        Args:
            item_id:      UUID of the outdated item.
            ctx:          Fully resolved AuthContext.
            item_type:    Entity type (e.g. "Requirement").
            workspace_id: Workspace UUID.

        Returns:
            workflow.services.TransitionResult — ``new_state`` is the state the
            item held immediately before it was outdated.

        Raises:
            PermissionDeniedError: caller lacks the write role.
            ValidationError: the item is not currently "outdated".
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        item_uuid = UUID(str(item_id))
        ws_uuid = UUID(str(workspace_id))

        with transaction.atomic():
            from workflow.services import reactivate as wf_reactivate

            try:
                result = wf_reactivate(
                    item_id=item_uuid,
                    item_type=item_type,
                    workspace_id=ws_uuid,
                    ctx=ctx,
                )
            except ValueError as exc:
                # workflow.services.reactivate() signals "not outdated" with a
                # bare ValueError; surface it as a 400, not a 500.
                raise ValidationError(str(exc)) from exc
            except Exception as exc:  # noqa: BLE001 — remaps domain errors and re-raises
                _remap_workflow_exc(exc)

            self._audit(
                ctx=ctx,
                operation="transition",
                entity_type=item_type,
                entity_id=item_uuid,
                change_reason="reactivated",
                details={
                    "previous_state": result.previous_state,
                    "new_state": result.new_state,
                    "workspace_id": str(ws_uuid),
                },
            )

            self._emit_event(
                self._make_event(
                    event_type="WorkflowTransitioned",
                    entity_id=item_uuid,
                    workspace_id=ws_uuid,
                    payload={
                        "item_type": item_type,
                        "previous_state": result.previous_state,
                        "new_state": result.new_state,
                    },
                )
            )

        return result

    def initialize_workflow_states(
        self,
        item_ids: list[UUID | str],
        item_type: str,
        workspace_id: UUID | str,
        ctx: AuthContext,
    ) -> list:
        """Create initial workflow states for a batch of items.

        IF-WE-EXT-IN-002. REQ-L2-WE-005.

        Args:
            item_ids: List of item UUIDs.
            item_type: Entity type (e.g. "Requirement").
            workspace_id: Workspace UUID.
            ctx: AuthContext for tenant propagation.

        Returns:
            List of WorkflowItemState instances.
        """
        self._set_tenant_context(ctx)

        from workflow.services import initialize_workflow_states as wf_init

        try:
            return wf_init(
                item_ids=item_ids,
                item_type=item_type,
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception as exc:  # noqa: BLE001 — remaps domain errors and re-raises
            _remap_workflow_exc(exc)

    def get_available_transitions(
        self,
        item_id: UUID | str,
        ctx: AuthContext,
        *,
        item_type: str = "Requirement",
        workspace_id: UUID | str,
    ):
        """Return current state + allowed next transitions for an item (REQ-143).

        Read-only. Sets the tenant context and delegates to
        ``workflow.services.get_available_transitions``. Returns an
        ``AvailableTransitions`` DTO (never raises for "not configured").
        """
        self._set_tenant_context(ctx)

        from workflow.services import (
            get_available_transitions as wf_available_transitions,
        )

        return wf_available_transitions(
            item_id=item_id,
            item_type=item_type,
            workspace_id=workspace_id,
        )

    def get_definition(
        self,
        ctx: AuthContext,
        *,
        item_type: str = "Requirement",
        workspace_id: UUID | str,
    ):
        """Return the full workflow definition (all states + transitions).

        Read-only. Unlike ``get_available_transitions`` (which is instance- and
        current-state-scoped), this returns the COMPLETE state machine for an
        entity type so a visual editor can render the whole graph (REQ-176).

        Sets the tenant context and delegates to ``workflow.services.get_definition``.
        Returns the ``WorkflowDefinitionDTO`` or ``None`` when no workflow is
        configured for the workspace/type (never raises for "not configured", so
        callers can treat it as an empty graph uniformly).
        """
        self._set_tenant_context(ctx)

        from workflow.definition_store import WorkflowDefinitionError
        from workflow.services import get_definition as wf_get_definition

        try:
            return wf_get_definition(
                workspace_id=workspace_id, item_type=item_type
            )
        except WorkflowDefinitionError:
            return None

    def resolve_item_type(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
    ) -> str | None:
        """Resolve a caller-supplied ``item_type`` to its canonical spelling.

        Issue #1356: read path for callers that receive the type as a free
        string (the ``review.*`` MCP tools — their ``item_type`` parameter has
        no enum) and must resolve it against the workspace's own workflow
        definitions before every engine lookup, because those match the type
        exactly. Sets the tenant context and delegates to
        ``workflow.services.resolve_item_type``.

        Returns:
            The stored spelling, or ``None`` when the workspace has no
            definition for that type. Read-only; never raises for "unknown".
        """
        self._set_tenant_context(ctx)

        from workflow.services import resolve_item_type as wf_resolve_item_type

        return wf_resolve_item_type(
            workspace_id=workspace_id, item_type=item_type
        )

    # ---------- Definition edit-mode mutations (REQ-177) ----------
    #
    # The Workflow Editor's edit mode calls these to mutate the state-machine
    # graph. Each sets the tenant context, delegates to the WorkflowEngine
    # service, and audits the change. WorkflowDefinitionError (and its
    # subclasses OrphanedStateError / StateReferencedError) propagate unchanged
    # so the REST layer maps them to precise HTTP statuses. Editing requires the
    # workspace to be on the Extended preset (REQ-L3-WE001-002 configurability
    # gate) — the service raises WorkflowNotConfigurableError otherwise.

    def add_state(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        name: str,
    ):
        """Append a new state to the workflow definition (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import add_definition_state

        dto = add_definition_state(str(workspace_id), item_type, name)
        self._audit_definition(ctx, item_type, workspace_id, "state.add", {"name": name})
        return dto

    def update_state(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        old_name: str,
        new_name: str,
    ):
        """Rename a state and rewire its transitions (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import rename_definition_state

        dto = rename_definition_state(
            str(workspace_id), item_type, old_name, new_name
        )
        self._audit_definition(
            ctx, item_type, workspace_id, "state.rename",
            {"from": old_name, "to": new_name},
        )
        return dto

    def delete_state(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        name: str,
    ):
        """Delete a fully-disconnected state (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import delete_definition_state

        dto = delete_definition_state(str(workspace_id), item_type, name)
        self._audit_definition(
            ctx, item_type, workspace_id, "state.delete", {"name": name}
        )
        return dto

    def add_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        from_state: str,
        to_state: str,
        allowed_roles: list[str] | None = None,
        requires_change_reason: bool = False,
        signature_gate: bool = False,
        change_impact_gate: bool = False,
        change_impact_refresh: bool = False,
        change_set_freeze: bool = False,
    ):
        """Add a transition between two existing states (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import add_definition_transition

        dto = add_definition_transition(
            str(workspace_id),
            item_type,
            from_state,
            to_state,
            allowed_roles=allowed_roles,
            requires_change_reason=requires_change_reason,
            signature_gate=signature_gate,
            change_impact_gate=change_impact_gate,
            change_impact_refresh=change_impact_refresh,
            change_set_freeze=change_set_freeze,
        )
        self._audit_definition(
            ctx, item_type, workspace_id, "transition.add",
            {"from": from_state, "to": to_state},
        )
        return dto

    def update_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        from_state: str,
        to_state: str,
        allowed_roles: list[str] | None = None,
        requires_change_reason: bool | None = None,
        signature_gate: bool | None = None,
        change_impact_gate: bool | None = None,
        change_impact_refresh: bool | None = None,
        change_set_freeze: bool | None = None,
    ):
        """Edit an existing transition's rule metadata (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import update_definition_transition

        dto = update_definition_transition(
            str(workspace_id),
            item_type,
            from_state,
            to_state,
            allowed_roles=allowed_roles,
            requires_change_reason=requires_change_reason,
            signature_gate=signature_gate,
            change_impact_gate=change_impact_gate,
            change_impact_refresh=change_impact_refresh,
            change_set_freeze=change_set_freeze,
        )
        self._audit_definition(
            ctx, item_type, workspace_id, "transition.update",
            {"from": from_state, "to": to_state},
        )
        return dto

    def delete_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
        from_state: str,
        to_state: str,
    ):
        """Delete a transition (REQ-177)."""
        self._set_tenant_context(ctx)
        from workflow.services import delete_definition_transition

        dto = delete_definition_transition(
            str(workspace_id), item_type, from_state, to_state
        )
        self._audit_definition(
            ctx, item_type, workspace_id, "transition.delete",
            {"from": from_state, "to": to_state},
        )
        return dto

    def initialize_definition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
    ):
        """Create the preset-default workflow for an entity type (REQ-177).

        Idempotent — returns the existing definition when one is already
        configured. Powers the editor's "Initialize Workflow" empty-state action.
        """
        self._set_tenant_context(ctx)
        from workflow.services import initialize_definition as wf_initialize

        dto = wf_initialize(str(workspace_id), item_type, tenant_id=ctx.tenant_id)
        self._audit_definition(
            ctx, item_type, workspace_id, "initialize", {"preset": dto.preset}
        )
        return dto

    def reset_definition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        workspace_id: UUID | str,
    ):
        """Reset a workspace definition to its global default (REQ-180).

        NoGlobalSourceError (subclass of WorkflowDefinitionError) propagates so
        the REST layer can map it to 409 NO_GLOBAL_SOURCE.
        """
        self._set_tenant_context(ctx)
        from workflow.services import reset_definition_to_global

        dto = reset_definition_to_global(str(workspace_id), item_type)
        self._audit_definition(
            ctx, item_type, workspace_id, "reset_to_default", {}
        )
        return dto

    # ---------- Global workflow defaults (REQ-178) ----------
    #
    # Tenant-wide per-preset defaults from which non-customized workspace
    # definitions inherit. All methods set the tenant context and delegate to
    # workflow.global_definition_store.GlobalWorkflowDefinitionStore; mutations
    # return ``(GlobalWorkflowDefinition, propagated_workspace_count)`` and audit
    # the change. WorkflowDefinitionError (+ StateReferencedError) propagate for
    # precise HTTP mapping.

    def _global_store(self):
        from workflow.global_definition_store import GlobalWorkflowDefinitionStore

        return GlobalWorkflowDefinitionStore()

    def list_global_definitions(
        self,
        ctx: AuthContext,
        *,
        item_type: str | None = None,
        preset: str | None = None,
    ):
        """Return the tenant's global workflow definitions (REQ-178)."""
        self._set_tenant_context(ctx)
        return self._global_store().list(
            ctx.tenant_id, item_type=item_type, preset=preset
        )

    def get_global_definition(
        self, ctx: AuthContext, *, item_type: str, preset: str
    ):
        """Return one global workflow definition or None (REQ-178)."""
        self._set_tenant_context(ctx)
        return self._global_store().get(ctx.tenant_id, item_type, preset)

    def initialize_global_definition(
        self, ctx: AuthContext, *, item_type: str, preset: str
    ):
        """Create an empty global workflow definition (REQ-178)."""
        self._set_tenant_context(ctx)
        obj = self._global_store().initialize(ctx.tenant_id, item_type, preset)
        self._audit_global(ctx, item_type, preset, "initialize", {})
        return obj

    def add_global_state(
        self, ctx: AuthContext, *, item_type: str, preset: str, name: str
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().add_state(
            ctx.tenant_id, item_type, preset, name
        )
        self._audit_global(ctx, item_type, preset, "state.add", {"name": name})
        return obj, count

    def rename_global_state(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        preset: str,
        old_name: str,
        new_name: str,
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().rename_state(
            ctx.tenant_id, item_type, preset, old_name, new_name
        )
        self._audit_global(
            ctx, item_type, preset, "state.rename",
            {"from": old_name, "to": new_name},
        )
        return obj, count

    def set_global_state_freeze(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        preset: str,
        state: str,
        freeze: bool,
    ):
        """Toggle ``state_meta.freeze_on_enter`` for one global workflow state."""
        self._set_tenant_context(ctx)
        obj, count = self._global_store().set_state_freeze(
            ctx.tenant_id, item_type, preset, state, freeze
        )
        self._audit_global(
            ctx, item_type, preset, "state.freeze",
            {"state": state, "freeze": bool(freeze)},
        )
        return obj, count

    def delete_global_state(
        self, ctx: AuthContext, *, item_type: str, preset: str, name: str
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().delete_state(
            ctx.tenant_id, item_type, preset, name
        )
        self._audit_global(ctx, item_type, preset, "state.delete", {"name": name})
        return obj, count

    def add_global_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        preset: str,
        from_state: str,
        to_state: str,
        allowed_roles: list[str] | None = None,
        requires_change_reason: bool = False,
        signature_gate: bool = False,
        change_impact_gate: bool = False,
        change_impact_refresh: bool = False,
        change_set_freeze: bool = False,
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().add_transition(
            ctx.tenant_id,
            item_type,
            preset,
            from_state,
            to_state,
            allowed_roles=allowed_roles,
            requires_change_reason=requires_change_reason,
            signature_gate=signature_gate,
            change_impact_gate=change_impact_gate,
            change_impact_refresh=change_impact_refresh,
            change_set_freeze=change_set_freeze,
        )
        self._audit_global(
            ctx, item_type, preset, "transition.add",
            {"from": from_state, "to": to_state},
        )
        return obj, count

    def update_global_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        preset: str,
        from_state: str,
        to_state: str,
        allowed_roles: list[str] | None = None,
        requires_change_reason: bool | None = None,
        signature_gate: bool | None = None,
        change_impact_gate: bool | None = None,
        change_impact_refresh: bool | None = None,
        change_set_freeze: bool | None = None,
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().update_transition(
            ctx.tenant_id,
            item_type,
            preset,
            from_state,
            to_state,
            allowed_roles=allowed_roles,
            requires_change_reason=requires_change_reason,
            signature_gate=signature_gate,
            change_impact_gate=change_impact_gate,
            change_impact_refresh=change_impact_refresh,
            change_set_freeze=change_set_freeze,
        )
        self._audit_global(
            ctx, item_type, preset, "transition.update",
            {"from": from_state, "to": to_state},
        )
        return obj, count

    def delete_global_transition(
        self,
        ctx: AuthContext,
        *,
        item_type: str,
        preset: str,
        from_state: str,
        to_state: str,
    ):
        self._set_tenant_context(ctx)
        obj, count = self._global_store().delete_transition(
            ctx.tenant_id, item_type, preset, from_state, to_state
        )
        self._audit_global(
            ctx, item_type, preset, "transition.delete",
            {"from": from_state, "to": to_state},
        )
        return obj, count

    def _audit_global(
        self,
        ctx: AuthContext,
        item_type: str,
        preset: str,
        action: str,
        details: dict,
    ) -> None:
        """Best-effort audit for a global-definition graph edit (REQ-178)."""
        obj = self._global_store().get(ctx.tenant_id, item_type, preset)
        entity_id = obj.id if obj is not None else UUID(int=0)
        self._audit(
            ctx=ctx,
            operation="update",
            entity_type=f"GlobalWorkflowDefinition:{item_type}/{preset}",
            entity_id=entity_id,
            details={"action": action, **details},
        )

    def _audit_definition(
        self,
        ctx: AuthContext,
        item_type: str,
        workspace_id: UUID | str,
        action: str,
        details: dict,
    ) -> None:
        """Best-effort audit for a definition-graph edit (REQ-177)."""
        self._audit(
            ctx=ctx,
            operation="update",
            entity_type=f"WorkflowDefinition:{item_type}",
            entity_id=UUID(str(workspace_id)),
            details={"action": action, **details},
        )

    def get_history(
        self,
        item_id: UUID | str,
        ctx: AuthContext,
        *,
        item_type: str = "Requirement",
        workspace_id: UUID | str,
    ) -> list:
        """Return the workflow transition history for an item (REQ-144).

        Read-only. Sets the tenant context and delegates to
        ``workflow.services.get_history``. Returns a chronological list of
        ``WorkflowHistoryEntry`` ORM instances (never raises for "no history").
        """
        self._set_tenant_context(ctx)

        from workflow.services import get_history as wf_get_history

        return wf_get_history(
            item_id=item_id,
            item_type=item_type,
            workspace_id=workspace_id,
        )

    # ---------- Private helpers ----------

    @staticmethod
    def _check_change_reason(workspace_id: str, change_reason: str) -> None:
        """Raise ValidationError if change_reason is required but absent.

        REQ-L3-WF-004. Delegates to IF-AS-INT-008.
        """
        # get_preset_policy_service is imported at module level to allow test mocking.
        policy = get_preset_policy_service()
        if policy.is_change_reason_required(workspace_id):
            if not change_reason or not change_reason.strip():
                raise ValidationError(
                    "change_reason is required by the workspace preset for state transitions."
                )
            if len(change_reason) > 500:
                raise ValidationError(
                    "change_reason must not exceed 500 characters."
                )

    @staticmethod
    def _check_transition_roles(
        ctx: AuthContext, target_state: str, workspace_id: str
    ) -> None:
        """Raise PermissionDeniedError if preset blocks this role for target_state.

        REQ-L3-WF-001. Delegates to IF-AS-INT-007.

        ``workspace_id`` (NOT ``ctx.tenant_id``) governs which preset applies —
        a tenant can own many workspaces, each with its own preset (GitHub
        issue #215).
        """
        # get_preset_policy_service is imported at module level to allow test mocking.
        policy = get_preset_policy_service()
        allowed, error_msg = policy.validate_transition_roles(
            ctx, target_state, workspace_id
        )
        if not allowed:
            raise PermissionDeniedError(error_msg or "Transition denied by preset policy.")


# ---------- Exception remapping ----------

def _state_guard_message(exc: Exception) -> str | None:
    """Client-facing message when *exc* is a DATA-06 ``we_item_state`` DB guard.

    The migration ``workflow/0021_we_item_state_integrity`` installs two guards
    on ``we_item_state`` whose violations Django surfaces as ``DatabaseError`` /
    ``IntegrityError``:

    * ``trg_we_state_current_state_in_definition`` — the target state must be
      one of the definition's own ``workflow_json->'states'`` (a cross-table
      rule the trigger enforces with ``check_violation``);
    * ``ck_we_state_current_state_nonempty`` — a state key must not be blank.

    These are *request* rejections, not server faults: an item cannot be moved
    into a state the workspace does not declare. Without this translation the
    raw DB error is not in ``rest_api.views._EXC_TO_HTTP``, so both REST and
    MCP answer 500. Returns ``None`` for any other database error, which must
    stay loud.
    """
    if not isinstance(exc, DatabaseError):
        return None
    text = str(exc)
    if "is not declared in workflow definition" in text:
        import re

        match = re.search(r"current_state (\S+) is not declared", text)
        state = match.group(1) if match else "the requested state"
        return (
            f"Transition rejected: target state {state!r} is not declared in "
            "this workspace's workflow definition."
        )
    if "ck_we_state_current_state_nonempty" in text:
        return "Transition rejected: a workflow state must not be empty."
    return None


def _remap_workflow_exc(exc: Exception) -> None:
    """Re-raise workflow-domain exceptions as application-layer exceptions."""
    from application.base import (
        ChangeImpactGateError,
        ChangeImpactIncompleteError,
        ChangeImpactMissingError,
        ChangeImpactOpenFindingsError,
        ChangeImpactPolicyForbiddenError,
        ChangeImpactPolicyUnavailableError,
        ChangeImpactRateLimitedError,
        ChangeImpactRunningError,
        ChangeImpactStaleError,
        ChangeImpactTimeoutError,
        ChangeSetFrozenError,
        DocumentGateFailedError,
        OptimisticLockError,
        PermissionDeniedError,
        ValidationError,
    )
    from workflow.lifecycle_manager import WorkflowConflictError
    from workflow.precondition_rules import (
        EC_CHANGE_IMPACT_INCOMPLETE,
        EC_CHANGE_IMPACT_MISSING,
        EC_CHANGE_IMPACT_OPEN_FINDINGS,
        EC_CHANGE_IMPACT_POLICY_FORBIDDEN,
        EC_CHANGE_IMPACT_POLICY_UNAVAILABLE,
        EC_CHANGE_IMPACT_RATE_LIMITED,
        EC_CHANGE_IMPACT_RUNNING,
        EC_CHANGE_IMPACT_STALE,
        EC_CHANGE_IMPACT_TIMEOUT,
        EC_CHANGE_SET_FROZEN,
    )
    from workflow.services import WorkflowTransitionError
    from workflow.transition_validator import (
        EC_AGENT_SELF_CONFIRM,
        EC_DOCUMENT_GATE_FAILED,
        EC_ROLE_NOT_ALLOWED,
    )

    # Design §4.5 / plan S5.3: the structured change-impact gate is a
    # precondition on the transition, so its verdict reaches this seam exactly
    # like the document gates do. Without this table every gate refusal would
    # degrade to the generic ``VALIDATION_ERROR`` / 400 branch below — losing
    # both the dedicated code and the structured ``details``. The map is
    # marker → concrete subclass, mirroring the EC_* values one-to-one.
    change_impact_types: dict[str, type[ChangeImpactGateError]] = {
        EC_CHANGE_IMPACT_MISSING: ChangeImpactMissingError,
        EC_CHANGE_IMPACT_STALE: ChangeImpactStaleError,
        EC_CHANGE_IMPACT_OPEN_FINDINGS: ChangeImpactOpenFindingsError,
        EC_CHANGE_IMPACT_INCOMPLETE: ChangeImpactIncompleteError,
        EC_CHANGE_IMPACT_RUNNING: ChangeImpactRunningError,
        EC_CHANGE_IMPACT_TIMEOUT: ChangeImpactTimeoutError,
        EC_CHANGE_IMPACT_POLICY_FORBIDDEN: ChangeImpactPolicyForbiddenError,
        EC_CHANGE_IMPACT_POLICY_UNAVAILABLE: ChangeImpactPolicyUnavailableError,
        EC_CHANGE_SET_FROZEN: ChangeSetFrozenError,
        EC_CHANGE_IMPACT_RATE_LIMITED: ChangeImpactRateLimitedError,
    }

    # DATA-06 (findings 171/180/186/227): the DB state guard fires where the
    # application-level edge check could not (a definition whose ``states`` no
    # longer cover a declared transition, legacy/migrated data, direct writes).
    # Translate it to the same 400 the validator produces instead of a 500.
    state_guard = _state_guard_message(exc)
    if state_guard is not None:
        raise ValidationError(state_guard) from exc

    if isinstance(exc, WorkflowTransitionError):
        impact_type = change_impact_types.get(exc.error_code)
        if impact_type is not None:
            # Same treatment as EC_DOCUMENT_GATE_FAILED below: the dedicated
            # type (still a ValidationError) is what lets REST and MCP answer
            # the gate code and forward the structured ``details`` instead of
            # one opaque sentence.
            raise impact_type(
                exc.error_message, details=getattr(exc, "details", None)
            ) from exc
        if exc.error_code == EC_DOCUMENT_GATE_FAILED:
            # Plan F F2-T4: the document release gates are a business-rule
            # refusal with a per-gate payload. Keeping the dedicated type (still
            # a ValidationError) is what lets F2-T5 answer ``DOCUMENT_GATE_FAILED``
            # with structured ``details`` instead of one opaque sentence.
            raise DocumentGateFailedError(
                exc.error_message, details=getattr(exc, "details", None)
            ) from exc
        if exc.error_code in (EC_ROLE_NOT_ALLOWED, EC_AGENT_SELF_CONFIRM):
            # GH-913: the agent self-confirm/self-approve guard is a policy
            # denial, not a malformed request. It already shares its error code
            # with the role gate, and it must answer 403 PERMISSION_DENIED like
            # every other "an AI agent may not ..." denial (see GH-914 for the
            # trace-link sibling) instead of a 400 that reads like bad input.
            raise PermissionDeniedError(exc.error_message) from exc
        raise ValidationError(exc.error_message) from exc
    if isinstance(exc, WorkflowConflictError):
        # CR-08: the engine's optimistic-locking conflict is a version
        # conflict, which is exactly what ``OptimisticLockError`` already means
        # everywhere else in this layer — so remapping it HERE is what brings
        # both callers (REST ``_EXC_TO_HTTP`` and the MCP tools) to the same
        # 409 / "VALIDATION_ERROR: Version conflict" answer without a second,
        # parallel mapping in either protocol layer.
        raise OptimisticLockError(str(exc)) from exc
    raise exc


__all__ = ["WorkflowFacade"]
