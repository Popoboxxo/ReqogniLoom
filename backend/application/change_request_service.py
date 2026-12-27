"""
COMP-AS-021 ChangeRequestService — Change Request CRUD + CCB Workflow.

leaf_id : COMP-AS-021
req_id  : REQ-157

Orchestrates:
  IF-AS-INT-003   WorkflowFacade.transition (status transitions via ccb_approval preset)
  IF-AS-EXT-OUT-021  application.models.ChangeRequest (Django ORM)

Architecture:
  Follows the same pattern as AdrService (COMP-AS-013) — plain Model (not
  TenantScopedModel) with explicit workspace_id/tenant_id UUID fields.
  All mutations are wrapped in atomic transactions (ADR-L3-ADR-03 pattern).

CCB workflow states: draft → submitted → under_review → approved|rejected → implemented
"""
from __future__ import annotations

import logging
import uuid as uuid_module
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import F, QuerySet

from application.artifact_service import _clean_custom_fields
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import (
    ChangeImpactPolicyUnavailableError,
    ChangeSetFrozenError,
    NotFoundError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.models import (
    ChangeRequest,
    ChangeRequestAffectedItem,
    DomainEventOutbox,
)
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from application.preset_policy_service import get_preset_policy_service
from persistence.artifact_backing import ensure_artifact
from workflow import state_reader

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET
from application.reaction_rules.writes import (
    attribute_values,
    before_delete,
    chosen_names,
    updated_names,
    note_write,
    rule_write,
)



logger = logging.getLogger(__name__)

#: Sentinel distinguishing "custom_fields omitted" from "clear to {}".

# CCB workflow states in lifecycle order.
CCB_STATES = frozenset(ChangeRequest.Status.values)

# Statuses that are valid for creation (not the terminal/reviewed ones by user init).
VALID_CREATE_STATUSES = frozenset({"draft"})

# CCB decision transitions — the ones a Change Control Board actually decides.
# Separation of duties (requestor != approver) is enforced on these only.
CCB_DECISION_STATES = frozenset(
    {ChangeRequest.Status.APPROVED, ChangeRequest.Status.REJECTED}
)

# States at which the "after" side of the affected-item snapshot is captured
# and the configuration baseline of record is linked.
CCB_CLOSING_STATES = frozenset(
    {ChangeRequest.Status.APPROVED, ChangeRequest.Status.IMPLEMENTED}
)

# Preset feature keys (presets.registry.FEATURE_KEYS) used for rigor gating.
#   minimal  : baselines=False, approval_workflows=False
#   standard : baselines=True,  approval_workflows=False
#   extended : baselines=True,  approval_workflows=True
FEATURE_BASELINES = "baselines"
FEATURE_APPROVAL_WORKFLOWS = "approval_workflows"

#: Spec 2026-11-28 §4.4/§4.5: in the ``extended`` rigor the free-text
#: ``impact_assessment`` is only an *addendum* to the generated summary and is
#: writable only together with an ``impact_override_reason``. Kept as a module
#: constant (mirrors ``presets.registry.FEATURE_STRUCTURED_CHANGE_IMPACT``) so
#: the rule above is readable without importing the presets subsystem here.
FEATURE_STRUCTURED_CHANGE_IMPACT = "structured_change_impact"

#: Addendum ceiling (plan S5.5 / REST serializer ``max_length``). Enforced in
#: the service too, because the MCP transport has no serializer to cap it.
IMPACT_ASSESSMENT_MAX_CHARS = 10_000

#: ``impact_source`` values (persistence.models.ChangeRequest.impact_source).
IMPACT_SOURCE_NONE = "none"
IMPACT_SOURCE_ANALYSIS = "analysis"
IMPACT_SOURCE_HYBRID = "hybrid"


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class ChangeRequestDTO:
    """Read-oriented DTO returned by ChangeRequestService methods.

    leaf_id : COMP-AS-017
    req_id  : REQ-157
    """

    id: UUID
    workspace_id: UUID
    tenant_id: UUID
    title: str
    description: str
    impact_assessment: str
    change_reason: str
    status: str
    requestor_id: UUID | None
    assigned_reviewer_id: UUID | None
    version: int
    baseline_id: UUID | None = None
    #: Id of the backing Artifact (#1763 parity, audit 2026-11-15 §5.3). The
    #: Artifact is created server-side by ``create_change_request``; nullable
    #: because the OneToOne is nullable for pre-Phase-3 rows.
    artifact_id: UUID | None = None

    @classmethod
    def from_orm(cls, cr: ChangeRequest) -> ChangeRequestDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1).

        Task 12: the ``status`` column is dropped. Falls back to the
        ``ccb_approval`` preset's initial state when the engine has no
        ``WorkflowItemState`` row for it (e.g. workflow init was skipped at
        create time), or when no tenant context is active (e.g. a caller
        building the DTO outside a request-scoped service call). Documented,
        reviewed data-loss tradeoff (see Task 12 report Finding 2).
        """
        try:
            engine_status = state_reader.current_state("ChangeRequest", cr.id)
        except Exception:  # noqa: BLE001 -- TenantContextNotSetError or similar
            engine_status = None
        return cls(
            id=cr.id,
            workspace_id=cr.workspace_id,
            tenant_id=cr.tenant_id,
            title=cr.title,
            description=cr.description,
            impact_assessment=cr.impact_assessment,
            change_reason=cr.change_reason,
            status=engine_status or state_reader.initial_state("ChangeRequest"),
            requestor_id=cr.requestor_id,
            assigned_reviewer_id=cr.assigned_reviewer_id,
            version=cr.version,
            baseline_id=getattr(cr, "baseline_id", None),
            artifact_id=getattr(cr, "artifact_id", None),
        )


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class ChangeRequestValidator:
    """Schema validation for ChangeRequest payloads (REQ-157).

    leaf_id : COMP-AS-017
    req_id  : REQ-157
    """

    @classmethod
    def validate_create(cls, title: str, description: str = "") -> None:
        """Validate fields for ChangeRequest creation."""
        if not title or len(title.strip()) < 3:
            raise ValidationError("ChangeRequest title must be at least 3 characters")
        if len(title) > 255:
            raise ValidationError("ChangeRequest title must not exceed 255 characters")
        if len(description) > 20000:
            raise ValidationError(
                "ChangeRequest description must not exceed 20,000 characters"
            )

    @classmethod
    def validate_status(cls, status: str) -> None:
        """Validate that *status* is a member of the CCB state set."""
        if status not in CCB_STATES:
            raise ValidationError(
                f"ChangeRequest status '{status}' invalid; "
                f"must be one of {sorted(CCB_STATES)}"
            )


# ---------------------------------------------------------------------------
# ChangeRequestService
# ---------------------------------------------------------------------------


class ChangeRequestService(ServiceBase):
    """COMP-AS-017 — Change Request CRUD with CCB Workflow.

    leaf_id : COMP-AS-017
    req_id  : REQ-157
    """

    # ---------- CRUD ----------

    @transaction.atomic
    @rule_write()
    def create_change_request(
        self,
        workspace_id: UUID,
        title: str,
        ctx,
        description: str = "",
        impact_assessment: str = "",
        change_reason: str = "",
        requestor_id: UUID | None = None,
        assigned_reviewer_id: UUID | None = None,
        affected_item_ids: Sequence[UUID | str] | None = None,
        custom_fields: dict | None = None,
        impact_override_reason: str = "",
    ) -> ChangeRequest:
        """Create a ChangeRequest in draft status (REQ-157).

        Args:
            workspace_id: Target workspace UUID.
            title: CR title (3–255 chars).
            ctx: Resolved AuthContext (tenant + roles).
            description: Full description (max 20,000 chars).
            impact_assessment: Impact text (optional).
            change_reason: Initial change rationale (optional at create time).
            requestor_id: UUID of the requesting user (defaults to ctx.user_id).
            assigned_reviewer_id: UUID of CCB reviewer (optional).
            affected_item_ids: Artifact UUIDs this CR proposes to change. Each
                is validated to exist inside *workspace_id* and the caller's
                tenant; the "before" state snapshot is captured immediately.
            custom_fields: REQ-L2-AS-037 extended attributes persisted on the
                backing Artifact.
            impact_override_reason: Audited justification for a manual impact
                assessment (spec 2026-11-28 §4.4). The CR create/PATCH
                transports declare it writable so a client can round-trip the
                value; the ``impact_assessment`` side is decided by the
                update-path rule.

        Returns:
            Persisted ChangeRequest ORM instance.

        Raises:
            ValidationError: Title/description invalid, or an affected item is
                unknown / outside the target workspace.
            NotFoundError: Workspace does not exist in the caller's tenant.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        from persistence.models import Workspace

        if not Workspace.objects.filter(
            id=workspace_id, tenant_id=ctx.tenant_id
        ).exists():
            raise NotFoundError(f"Workspace {workspace_id} not found")

        ChangeRequestValidator.validate_create(title=title, description=description)

        cr = ChangeRequest.objects.create(
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            title=title,
            description=description,
            impact_assessment=impact_assessment,
            # S5.5/A-C: persisted on create so the MCP ``change_request.create``
            # and REST POST /change-requests/ round-trip the attribute their
            # schemas advertise. Reason-only writes never flip ``impact_source``
            # (same rule as the update path's "reason only" branch).
            impact_override_reason=impact_override_reason,
            change_reason=change_reason,
            requestor_id=requestor_id or ctx.user_id,
            assigned_reviewer_id=assigned_reviewer_id,
            created_by_name=str(ctx.user_id),
        )

        if impact_assessment or impact_override_reason:
            self._apply_impact_freetext_rule(
                cr=cr,
                impact_assessment=impact_assessment,
                impact_override_reason=impact_override_reason,
            )
            cr.save(
                update_fields=[
                    "impact_assessment",
                    "impact_override_reason",
                    "impact_source",
                ]
            )

        # Datenmodell-Konsolidierung Phase 3 (spec §4, correction V-1): create
        # the backing Artifact up front — unlike its five sibling models, a
        # ChangeRequest never had one before, so it was never a valid
        # TraceLink endpoint or baseline subject.
        ensure_artifact(cr, artifact_type="ChangeRequest", workspace_id=workspace_id)

        # REQ-L2-AS-037 / Epic #934 WS1: persist extended attributes on the
        # backing Artifact (previously silently dropped by this service).
        if custom_fields is not None:
            cr.artifact.custom_fields = _clean_custom_fields(custom_fields)
            cr.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): a CR's impact
        # assessment is exactly the kind of text a CCB reviewer must be able to
        # compare across revisions; WorkflowHistoryEntry records only state
        # moves and would answer nothing about a silently rewritten assessment.
        ArtifactVersionService().record(
            cr.artifact_id,
            snapshot_fields(cr, "ChangeRequest"),
            ctx,
            change_reason=change_reason or "",
        )

        if affected_item_ids:
            self._replace_affected_items(
                cr=cr, item_ids=affected_item_ids, tenant_id=ctx.tenant_id
            )

        # Initialize workflow state via WorkflowEngine (ccb_approval preset).
        # Only a missing/unconfigured workflow definition is tolerated here —
        # any other failure (e.g. a real DB error) must propagate and roll
        # back the whole create_change_request transaction.
        try:
            from workflow.services import (
                WorkflowDefinitionError,
                WorkflowStateError,
                initialize_workflow_states,
            )

            initialize_workflow_states(
                item_ids=[cr.id],
                item_type="ChangeRequest",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except ImportError:
            logger.warning(
                "ChangeRequestService: WorkflowEngine unavailable, "
                "workflow init skipped for cr=%s", cr.id
            )
        except (WorkflowDefinitionError, WorkflowStateError):
            # Tolerated so that CR creation never hard-fails on a provisioning
            # gap, but logged loudly: without a WorkflowItemState every later
            # transition_status() call now raises WorkflowStateError instead of
            # silently bypassing the CCB gate (see transition_status).
            logger.warning(
                "ChangeRequestService: no WorkflowDefinition configured for "
                "ChangeRequest in workspace=%s — workflow init skipped for "
                "cr=%s; CCB transitions will fail until "
                "'provision_workflow_definitions' has been run",
                workspace_id,
                cr.id,
            )

        self._audit(
            ctx=ctx,
            operation="create",
            entity_type="ChangeRequest",
            entity_id=cr.id,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_CREATED,
                entity_id=cr.id,
                workspace_id=workspace_id,
                payload={"title": title},
            )
        )
        note_write(ctx, cr, "ChangeRequest", {}, chosen_names({"title": title, "description": description, "impact_assessment": impact_assessment, "change_reason": change_reason, "assigned_reviewer_id": assigned_reviewer_id, "custom_fields": custom_fields, "impact_override_reason": impact_override_reason}))
        return cr

    @transaction.atomic
    @rule_write()
    def update_change_request(
        self,
        cr_id: UUID,
        ctx,
        title: str | None = None,
        description: str | None = None,
        impact_assessment: str | None = None,
        change_reason: str | None = None,
        assigned_reviewer_id: UUID | None = None,
        affected_item_ids: Sequence[UUID | str] | None = None,
        expected_version: int | None = None,
        custom_fields: object = _UNSET,
        impact_override_reason: str | None = None,
    ) -> ChangeRequest:
        """Update a ChangeRequest, incrementing its version (REQ-157).

        Args:
            cr_id: UUID of the ChangeRequest to update.
            ctx: Resolved AuthContext.
            title: New title (optional).
            description: New description (optional).
            impact_assessment: New impact assessment text (optional). In the
                ``extended`` rigor preset this is an *addendum*: a non-empty
                value is only writable together with a non-empty
                ``impact_override_reason`` and forces ``impact_source="hybrid"``
                (spec 2026-11-28 §4.4, plan S5.5).
            change_reason: Update rationale for audit (optional).
            assigned_reviewer_id: New CCB reviewer UUID (optional).
            affected_item_ids: When not None, *replaces* the affected-item set
                (an empty sequence clears it). ``None`` leaves it untouched.
            expected_version: Caller's last-seen ``version``. When supplied and
                stale, the update is refused with ``OptimisticLockError`` (409)
                instead of overwriting a concurrent edit. Omitting it keeps the
                previous last-writer-wins behaviour.
            custom_fields: REQ-L2-AS-037 extended attributes. ``_UNSET`` leaves
                the stored map untouched; ``{}`` clears it.
            impact_override_reason: Audited justification for writing the
                free-text addendum. Declared last on purpose so no positional
                call site shifts. ``None`` leaves the stored value untouched.

        Returns:
            Updated ChangeRequest ORM instance.

        Raises:
            OptimisticLockError: *expected_version* does not match the stored one.
            ValidationError: the ``extended`` addendum rule is violated (missing
                override reason, addendum over 10,000 characters, or clearing
                the reason while ``impact_source="hybrid"``).
            ChangeImpactPolicyUnavailableError: the ``structured_change_impact``
                feature could not be resolved (fail-closed, spec §4.5).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        cr = lock_for_version_check(
            ChangeRequest.objects.filter(id=cr_id, tenant_id=ctx.tenant_id),
            expected_version,
        ).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, cr.artifact_id, workspace_id=cr.workspace_id
        )

        assert_expected_version(cr, expected_version, entity_type="ChangeRequest")

        _attributes_before = attribute_values(cr)
        if title is not None:
            if not title or len(title.strip()) < 3:
                raise ValidationError(
                    "ChangeRequest title must be at least 3 characters"
                )
            cr.title = title
        if description is not None:
            if len(description) > 20000:
                raise ValidationError(
                    "ChangeRequest description must not exceed 20,000 characters"
                )
            cr.description = description
        if impact_assessment is not None or impact_override_reason is not None:
            self._apply_impact_freetext_rule(
                cr=cr,
                impact_assessment=impact_assessment,
                impact_override_reason=impact_override_reason,
            )
        if change_reason is not None:
            cr.change_reason = change_reason
        if assigned_reviewer_id is not None:
            cr.assigned_reviewer_id = assigned_reviewer_id
        if affected_item_ids is not None:
            # Spec §4.5: the change set is frozen from the freeze edge on;
            # this is the `affected_item_ids=` PATCH path, so only that write is
            # gated (title/description edits stay possible).
            self.assert_change_set_mutable(cr)
            self._replace_affected_items(
                cr=cr, item_ids=affected_item_ids, tenant_id=ctx.tenant_id
            )

        cr.save()
        ChangeRequest.objects.filter(id=cr.id).update(version=F("version") + 1)
        cr.refresh_from_db(fields=["version"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1). Recorded
        # unconditionally, mirroring this service's unconditional version bump
        # above. ``ensure_artifact`` is idempotent and returns immediately when
        # the backing exists — called here so a pre-Phase-3 CR (created before
        # ChangeRequest had a backing Artifact at all) starts its history
        # instead of being silently skipped.
        ensure_artifact(cr, artifact_type="ChangeRequest", workspace_id=cr.workspace_id)

        # REQ-L2-AS-037: extended attributes on the backing Artifact. `_UNSET`
        # distinguishes "omit" from "clear to {}".
        if custom_fields is not _UNSET:
            cr.artifact.custom_fields = _clean_custom_fields(custom_fields)
            cr.artifact.save(update_fields=["custom_fields", "modified_at"])

        ArtifactVersionService().record(
            cr.artifact_id,
            snapshot_fields(cr, "ChangeRequest"),
            ctx,
            change_reason=change_reason or "",
        )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_UPDATED,
                entity_id=cr_id,
                workspace_id=cr.workspace_id,
                payload={"change_reason": change_reason, "version": cr.version},
            )
        )
        # Only after commit: the debounce key lives in the cache and would
        # survive a rollback, and a refusing rule rolls the write back.
        transaction.on_commit(lambda: self._queue_on_write_analysis(cr, ctx))
        note_write(ctx, cr, "ChangeRequest", _attributes_before, updated_names(
            {"title": title, "description": description, "impact_assessment": impact_assessment, "change_reason": change_reason, "assigned_reviewer_id": assigned_reviewer_id, "impact_override_reason": impact_override_reason},
            custom_fields=custom_fields,
        ))
        return cr

    def _queue_on_write_analysis(self, cr: ChangeRequest, ctx) -> None:
        """S4.12 ``on_write`` trigger: one debounced analysis per CR window.

        Delegates to the Layer-2 dispatch module (policy gate, 60 s cache
        debounce, ``on_commit`` task dispatch). Never raises: the CR write has
        already succeeded, and an automatic analysis is not part of its
        contract.
        """
        from application.change_impact_dispatch import (
            maybe_enqueue_on_write_analysis,
        )

        maybe_enqueue_on_write_analysis(cr, ctx)

    def _structured_change_impact_enabled(self, workspace_id: UUID) -> bool:
        """Resolve the ``structured_change_impact`` flag strictly (S5.5).

        The documented facade seam (``presets.services``) is imported *inside*
        the method on purpose: the presets subsystem stays out of this module's
        import graph, and a test can monkeypatch the seam to prove the
        fail-closed mapping.

        Args:
            workspace_id: Workspace the change request belongs to.

        Returns:
            True only on the ``extended`` tier.

        Raises:
            ChangeImpactPolicyUnavailableError: The preset/feature lookup could
                not be resolved — the addendum rule fails *closed* instead of
                silently allowing the write.
            presets.exceptions.CrossTenantWorkspaceError: Propagates unchanged
                (SA-15 tenant guard, not a lookup miss).
        """
        from presets.exceptions import (
            CrossTenantWorkspaceError,
            PresetPolicyUnavailable,
        )
        from presets.services import structured_change_impact_enabled_strict

        try:
            return structured_change_impact_enabled_strict(str(workspace_id))
        except CrossTenantWorkspaceError:
            raise
        except PresetPolicyUnavailable as exc:
            raise ChangeImpactPolicyUnavailableError(
                "The structured change-impact feature could not be resolved for "
                "this workspace; the free-text addendum rule stays closed."
            ) from exc

    def _apply_impact_freetext_rule(
        self,
        *,
        cr: ChangeRequest,
        impact_assessment: str | None,
        impact_override_reason: str | None,
    ) -> None:
        """Apply the spec §4.4 free-text addendum rule in place.

        Spec 2026-11-28 §4.4/§4.5 + plan slice S5.5. Three tiers, three rules:

        * ``extended`` (``structured_change_impact`` on): ``impact_assessment``
          is an addendum. Writing a non-empty value requires a non-empty
          effective override reason (the one supplied in this call or the stored
          one), is capped at 10,000 characters, and sets
          ``impact_source="hybrid"``. Clearing the addendum needs no reason and
          detaches the ``hybrid`` provenance again: back to ``analysis`` when a
          generated summary exists (``summary_run_id`` is set), else ``none``.
          Writing the reason *alone* persists it without flipping
          ``impact_source``. Clearing the reason while the row still claims
          ``hybrid`` is refused — the DB CheckConstraint
          (``ck_change_request_hybrid_override_reason``) must never be written
          against.
        * ``minimal``/``standard``: byte-identical to before — the addendum is
          free text, no reason is required and ``impact_source`` is untouched.

        Args:
            cr: Locked ``ChangeRequest`` row being updated.
            impact_assessment: Supplied addendum, or ``None`` when omitted.
            impact_override_reason: Supplied override reason, or ``None`` when
                omitted (``""`` is an explicit clear attempt).

        Raises:
            ValidationError: An ``extended`` rule is violated.
            ChangeImpactPolicyUnavailableError: The feature lookup failed.
        """
        structured = self._structured_change_impact_enabled(cr.workspace_id)

        supplied_reason = (
            impact_override_reason.strip()
            if isinstance(impact_override_reason, str)
            else None
        )
        stored_source = getattr(cr, "impact_source", IMPACT_SOURCE_NONE)

        if not structured:
            # minimal/standard: no new requirement, no provenance change.
            if impact_assessment is not None:
                cr.impact_assessment = impact_assessment
            if impact_override_reason is not None:
                cr.impact_override_reason = impact_override_reason
            return

        if impact_assessment is not None:
            if len(impact_assessment) > IMPACT_ASSESSMENT_MAX_CHARS:
                raise ValidationError(
                    "impact_assessment must not exceed "
                    f"{IMPACT_ASSESSMENT_MAX_CHARS:,} characters in the "
                    "'extended' rigor preset"
                )

            if impact_assessment.strip():
                effective_reason = (
                    supplied_reason
                    if supplied_reason is not None
                    else (getattr(cr, "impact_override_reason", "") or "").strip()
                )
                if not effective_reason:
                    raise ValidationError(
                        "impact_assessment is only an addendum in the 'extended' "
                        "rigor preset: writing it requires a non-empty "
                        "impact_override_reason (REQ-216, spec 2026-11-28 §4.4)."
                    )
                cr.impact_assessment = impact_assessment
                if impact_override_reason is not None:
                    cr.impact_override_reason = impact_override_reason
                cr.impact_source = IMPACT_SOURCE_HYBRID
                return

            # Clearing the addendum: no reason required. Only a ``hybrid``
            # provenance has to be detached, because it was justified by the
            # very text that is now gone.
            cr.impact_assessment = impact_assessment
            if impact_override_reason is not None:
                cr.impact_override_reason = impact_override_reason
            if stored_source == IMPACT_SOURCE_HYBRID:
                cr.impact_source = (
                    IMPACT_SOURCE_ANALYSIS
                    if getattr(cr, "summary_run_id", None)
                    else IMPACT_SOURCE_NONE
                )
            return

        # Reason only: persist it, never flip the provenance.
        if supplied_reason:
            cr.impact_override_reason = impact_override_reason
            return
        if stored_source == IMPACT_SOURCE_HYBRID:
            raise ValidationError(
                "impact_override_reason cannot be cleared while impact_source "
                "is 'hybrid'; clear impact_assessment first to detach the "
                "addendum."
            )
        cr.impact_override_reason = impact_override_reason

    @transaction.atomic
    def delete_change_request(
        self, cr_id: UUID, ctx, change_reason: str = ""
    ) -> None:
        """Outdate a change request (soft-delete via the workflow engine).

        Transitions the item's WorkflowItemState to "outdated" — the record is
        never removed from the database, and can be restored via
        workflow.services.reactivate().

        Args:
            cr_id: UUID of the ChangeRequest to delete.
            ctx: Resolved AuthContext.
            change_reason: Optional reason from the request (body or
                ``?change_reason=``). Falls back to the historical fixed string
                so existing callers and audit entries stay unchanged.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        cr = ChangeRequest.objects.filter(
            id=cr_id, tenant_id=ctx.tenant_id
        ).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        workspace_id = cr.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, cr.artifact_id, workspace_id=workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of a queryset-level hard delete.
        before_delete(ctx, cr.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=cr_id,
            item_type="ChangeRequest",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via change_request.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_DELETED,
                entity_id=cr_id,
                workspace_id=workspace_id,
            )
        )

    def get_change_request(self, cr_id: UUID, ctx) -> ChangeRequest:
        """Fetch a single ChangeRequest (tenant-scoped, REQ-157).

        Args:
            cr_id: UUID of the ChangeRequest to retrieve.
            ctx: Resolved AuthContext.

        Returns:
            ChangeRequest ORM instance.
        """
        self._set_tenant_context(ctx)
        cr = ChangeRequest.objects.filter(
            id=cr_id, tenant_id=ctx.tenant_id
        ).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")
        return cr

    def list_change_requests(
        self,
        workspace_id: UUID,
        ctx,
        status_filter: str | None = None,
        include_deleted: bool = False,
    ) -> QuerySet:
        """Return ChangeRequests in *workspace_id* (tenant-scoped, REQ-157).

        Args:
            workspace_id: Target workspace UUID.
            ctx: Resolved AuthContext.
            status_filter: Optional CCB state to filter by (e.g. 'under_review').
            include_deleted: If True, include outdated ChangeRequests.
                delete_change_request() routes through
                workflow.services.outdate(); the "outdated" state is read from
                WorkflowItemState (Datenmodell-Konsolidierung Phase 1).
                Excluded by default.

        Returns:
            QuerySet of ChangeRequest ORM instances ordered by creation date.
        """
        self._set_tenant_context(ctx)
        qs = ChangeRequest.objects.filter(
            workspace_id=workspace_id, tenant_id=ctx.tenant_id
        )
        # Datenmodell-Konsolidierung Phase 4 (D-3): "outdated" is the
        # Artifact.lifecycle_status flag, not a workflow state -- outdate()
        # stopped writing the state, so state_reader.item_ids_in_state would
        # match nothing for it. item_ids_with_status routes the runtime
        # *status_filter* value to whichever axis owns it, which is what keeps
        # GH-443's ``status_filter="outdated"`` working.
        from workflow.services import item_ids_with_status, outdated_item_ids

        if status_filter:
            qs = qs.filter(
                id__in=item_ids_with_status(
                    "ChangeRequest", status_filter, tenant_id=ctx.tenant_id
                )
            )
        if not include_deleted and status_filter != "outdated":
            # GH-443: an explicit ``status_filter="outdated"`` implies
            # include_deleted. Without the guard the two filters contradicted
            # each other and the query could only ever return an empty result
            # set, so there was no way to list soft-deleted CRs through the
            # status filter.
            qs = qs.exclude(
                id__in=outdated_item_ids("ChangeRequest", tenant_id=ctx.tenant_id)
            )
        # #1390/F2: ``created_at`` is not unique — a batch-created set of
        # rows shares one timestamp, and equal sort keys make the
        # paginator's LIMIT/OFFSET windows unstable. The primary key is the
        # unique tie-breaker.
        return qs.order_by("created_at", "id")

    # ---------- Status Transition (REQ-157, IF-AS-INT-003) ----------

    @transaction.atomic
    def transition_status(
        self,
        cr_id: UUID,
        target_status: str,
        ctx,
        change_reason: str | None = None,
        expected_version: int | None = None,
        *,
        capture_after_state: bool = True,
    ) -> ChangeRequest:
        """Transition a ChangeRequest's CCB workflow status (REQ-157).

        The WorkflowEngine (``ccb_approval`` preset) is the SOLE authority for
        the transition — there is no direct-status-write fallback. It enforces:
          - Role checks (editor for submit/implement, approver for review decisions)
          - change_reason requirement on submit and reject transitions

        On top of the engine's gates this method enforces CCB separation of
        duties on the decision transitions (``approved`` / ``rejected``) —
        see :meth:`_enforce_separation_of_duties`. That check is rigor-gated on
        the ``approval_workflows`` preset feature (extended tier), mirroring
        ``PresetPolicyService.validate_transition_roles``.

        When the CR reaches ``approved`` / ``implemented`` the affected-item
        "after" snapshot is captured and the configuration baseline of record
        is linked (no-op when the workspace preset has no ``baselines``).

        Args:
            cr_id: UUID of the ChangeRequest.
            target_status: Target CCB state (draft/submitted/under_review/
                           approved/rejected/implemented).
            ctx: Resolved AuthContext.
            change_reason: Transition rationale (required for some transitions).
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to ``WorkflowFacade.transition`` so a concurrent
                transition answers 409 instead of silently overwriting the
                winner (AUD-2026-09-282). ``None`` keeps the historical
                last-writer-wins behaviour for callers that do not track it.
            capture_after_state: When ``True`` (default) the affected-item
                ``state_after``/``version_after`` snapshot is captured as part
                of the closing transition. A caller that must run this
                transition *before* its own artifact writes (baseline rollback:
                the ``implemented`` edge's ``change_impact_refresh`` gate has to
                see the pre-implementation graph) passes ``False`` and calls
                :meth:`capture_affected_items_after` once its writes are in
                place, so the snapshot still reflects the post-write state.

        Returns:
            Updated ChangeRequest ORM instance.

        Raises:
            NotFoundError: No such ChangeRequest in the caller's tenant.
            ValidationError: ``target_status`` is not a CCB state, or an
                extended-tier approval has no affected items recorded.
            PermissionDeniedError: Separation of duties violated (requestor ==
                approver, or a foreign user acting on an assigned CR).
            workflow.services.WorkflowDefinitionError: The ``ccb_approval``
                workflow definition is not provisioned for this workspace —
                a configuration error that is now surfaced instead of silently
                bypassing every CCB control.
            workflow.lifecycle_manager.WorkflowStateError: The CR has no
                WorkflowItemState (workflow init was skipped at create time).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        cr = ChangeRequest.objects.filter(
            id=cr_id, tenant_id=ctx.tenant_id
        ).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        ChangeRequestValidator.validate_status(target_status)

        # CCB governance gates that the generic workflow engine cannot express
        # (they depend on ChangeRequest-specific columns).
        self._enforce_separation_of_duties(cr=cr, target_status=target_status, ctx=ctx)
        self._enforce_affected_items_recorded(cr=cr, target_status=target_status)

        # Delegate to WorkflowFacade (IF-AS-INT-003) with the ccb_approval
        # preset. The engine is the sole authority: role, change_reason and
        # signature gates are enforced there and every error — including
        # WorkflowDefinitionError ("definition not provisioned") and
        # WorkflowStateError ("item has no workflow state") — propagates and
        # aborts this atomic transaction.
        #
        # The previous implementation caught those two (plus ImportError),
        # logged at DEBUG and wrote ``cr.status`` directly. That silently
        # disabled ALL CCB control — role checks, change_reason enforcement and
        # the state machine — for any workspace whose ccb_approval definition
        # was missing, and surfaced nothing to the caller. ``ccb_approval`` is
        # provisioned for EVERY workspace on EVERY rigor tier (see
        # application.workspace_provisioning.WORKFLOW_ENTITY_TYPES), so a
        # missing definition is a genuine configuration error, not a tier
        # difference.
        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=cr_id,
            item_type="ChangeRequest",
            target_state=target_status,
            workspace_id=cr.workspace_id,
            ctx=ctx,
            change_reason=change_reason,
            expected_version=expected_version,
        )

        # Datenmodell-Konsolidierung Phase 1: WorkflowItemState is the seam
        # this service reads through (see ChangeRequestDTO.from_orm), so
        # "status" is dropped from the refresh below. The engine still writes
        # its own denormalized ``status`` mirror column on the row
        # (StateLifecycleManager._sync_status_mirror, ChangeRequest remains a
        # registered mirror model) — a ``cr.save()`` would clobber that with
        # the stale in-memory status, which is why this uses a queryset
        # ``.update()`` instead.
        update_fields: dict[str, Any] = {"version": F("version") + 1}
        if change_reason is not None:
            update_fields["change_reason"] = change_reason
        ChangeRequest.objects.filter(id=cr.id).update(**update_fields)
        cr.refresh_from_db(fields=["version", "change_reason"])

        if target_status in CCB_CLOSING_STATES:
            if capture_after_state:
                self._capture_affected_items_after(cr=cr, tenant_id=ctx.tenant_id)
            self._link_baseline_if_enabled(cr=cr, ctx=ctx)

        self._audit(
            ctx=ctx,
            operation="transition",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            change_reason=change_reason,
            details={"target_status": target_status},
        )
        return cr

    # ---------- CCB governance gates (separation of duties) ----------

    @staticmethod
    def _enforce_separation_of_duties(
        cr: ChangeRequest, target_status: str, ctx
    ) -> None:
        """Reject a CCB decision taken by the requestor or a foreign reviewer.

        ISO 15288 §6.4.3: the board deciding a change must not be the party
        requesting it. Two rules, both only on ``approved`` / ``rejected``:

        1. ``ctx.user_id == cr.requestor_id`` -> denied (self-approval).
        2. ``cr.assigned_reviewer_id`` set and the actor is neither that
           reviewer nor an ``admin`` -> denied. The admin override mirrors the
           ``ccb_approval`` preset itself, where every transition lists
           ``admin`` alongside the functional role.

        Rigor gating: enforced only when the workspace preset enables
        ``approval_workflows`` (extended tier). This mirrors
        ``PresetPolicyService.validate_transition_roles``, which gates its
        approver-role check on exactly the same feature — on minimal/standard a
        CCB is intentionally lightweight (frequently a single user), so
        enforcing SoD there would make the workflow unusable rather than safer.

        Args:
            cr: The ChangeRequest being transitioned.
            target_status: Requested CCB state.
            ctx: Resolved AuthContext of the acting user.

        Raises:
            PermissionDeniedError: A separation-of-duties rule was violated.
        """
        if target_status not in CCB_DECISION_STATES:
            return
        policy = get_preset_policy_service()
        if not policy.is_feature_enabled(
            str(cr.workspace_id), FEATURE_APPROVAL_WORKFLOWS
        ):
            return

        actor_id = getattr(ctx, "user_id", None)
        if actor_id is None:
            return

        requestor_id = getattr(cr, "requestor_id", None)
        if requestor_id is not None and str(actor_id) == str(requestor_id):
            raise PermissionDeniedError(
                "Separation of duties: the requestor of a change request must "
                f"not decide it (target status '{target_status}'). A different "
                "CCB member with the 'approver' role has to act."
            )

        reviewer_id = getattr(cr, "assigned_reviewer_id", None)
        if reviewer_id is not None and str(actor_id) != str(reviewer_id):
            roles = tuple(getattr(ctx, "active_roles", ()) or ())
            if not any(str(role).lower() == "admin" for role in roles):
                raise PermissionDeniedError(
                    f"Change request is assigned to reviewer {reviewer_id}; "
                    "only that reviewer or a user with the 'admin' role may "
                    f"set it to '{target_status}'."
                )

    @staticmethod
    def _enforce_affected_items_recorded(cr: ChangeRequest, target_status: str) -> None:
        """Require at least one affected item before an extended-tier approval.

        ISO 15288 §6.4.9: an approved change must state *what* it changes.
        Gated on the ``approval_workflows`` feature (extended tier only) —
        minimal/standard keep the CCB lightweight and never require this.

        Args:
            cr: The ChangeRequest being transitioned.
            target_status: Requested CCB state.

        Raises:
            ValidationError: Extended tier, target ``approved``, no items.
        """
        if target_status != ChangeRequest.Status.APPROVED:
            return
        policy = get_preset_policy_service()
        if not policy.is_feature_enabled(
            str(cr.workspace_id), FEATURE_APPROVAL_WORKFLOWS
        ):
            return
        if not ChangeRequestAffectedItem.objects.filter(change_request_id=cr.id).exists():
            raise ValidationError(
                "Change request cannot be approved without recorded affected "
                "items: the workspace runs the 'extended' rigor preset, which "
                "requires the configuration impact of a change to be explicit."
            )

    # ---------- Affected items (ISO 15288 §6.4.3/§6.4.9) ----------

    # S5.6 will add ``adopt_finding`` here; it must call
    # ``assert_change_set_mutable`` before creating/updating the affected-item
    # row, so adopting an analysis finding after ``submitted`` answers
    # ``CHANGE_SET_FROZEN`` (spec §4.5, plan S5.6). There is no adopt path yet.

    @staticmethod
    def assert_change_set_mutable(cr: ChangeRequest) -> None:
        """Refuse a change-set write once the CR's freeze edge is crossed.

        Spec 2026-11-28 §4.5 "Change-Set-Stabilität": from ``submitted`` on the
        change set is frozen; changes need a new CR revision. The freeze edge is
        **not** inferred from state names — it is the one transition the
        workspace's ChangeRequest definition marks with
        ``change_set_freeze`` (exactly one, verified at every definition write).

        Mutation is allowed only while the item's current state equals that
        transition's ``from_state`` (the stock graph: ``draft``). A workspace
        without a resolvable ChangeRequest definition or without a
        ``WorkflowItemState`` row is left untouched: creation already tolerates
        that provisioning gap, and inventing a freeze there would break it.

        Args:
            cr: The ChangeRequest whose change set is about to be written.

        Raises:
            ChangeSetFrozenError: The change set is frozen (409).
            ValidationError: The definition carries zero or several
                ``change_set_freeze`` markers (fail-closed configuration bug).
        """
        from workflow import state_reader
        from workflow.definition_store import (
            WorkflowDefinitionError,
            WorkflowDefinitionStore,
        )

        try:
            definition = WorkflowDefinitionStore().get_definition(
                str(cr.workspace_id), "ChangeRequest"
            )
        except WorkflowDefinitionError:
            return

        freeze_edges = [t for t in definition.transitions if t.change_set_freeze]
        if len(freeze_edges) != 1:
            raise ValidationError(
                "The ChangeRequest workflow must mark exactly one transition "
                f"with 'change_set_freeze'; this workspace has {len(freeze_edges)}."
            )

        current_state = state_reader.current_state("ChangeRequest", cr.id)
        if current_state is None:
            return
        if current_state != freeze_edges[0].from_state:
            raise ChangeSetFrozenError(
                "The change set of change request "
                f"{cr.id} is frozen in state '{current_state}'. Open a new "
                "change-request revision to change its affected items."
            )

    @transaction.atomic
    def set_affected_items(
        self,
        cr_id: UUID,
        item_ids: Sequence[UUID | str],
        ctx,
    ) -> list[ChangeRequestAffectedItem]:
        """Reconcile the affected-item set of a ChangeRequest (diff-based).

        Each id must be an Artifact of the CR's workspace and the caller's
        tenant. For *new* ids the "before" state snapshot is captured
        immediately using ``baseline.state_capture`` — the same curated
        per-artifact-type field set the baseline snapshots use. Ids that were
        already attached keep their row untouched (spec §4.2.2, review B5), so
        ``origin``/``rationale``/``removed_reason``/``change_action`` and the
        captured snapshots survive a re-set; ids that disappear lose only their
        own row.

        Each call bumps ``ChangeRequest.version`` once and emits exactly one
        ``CHANGE_REQUEST_UPDATED`` event.

        Available on every rigor tier: recording impact is plain data and never
        an error, only its *enforcement* varies by tier (see
        :meth:`_enforce_affected_items_recorded`).

        Args:
            cr_id: UUID of the ChangeRequest.
            item_ids: Artifact UUIDs. An empty sequence clears the set.
            ctx: Resolved AuthContext.

        Returns:
            The persisted ChangeRequestAffectedItem rows.

        Raises:
            NotFoundError: No such ChangeRequest in the caller's tenant.
            ValidationError: An id is not a UUID, or names an artifact outside
                the CR's workspace/tenant.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        # ``select_for_update``: the version bump below must not race a second
        # concurrent write on the same CR (same idiom as update_change_request).
        cr = (
            ChangeRequest.objects.select_for_update()
            .filter(id=cr_id, tenant_id=ctx.tenant_id)
            .first()
        )
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        self.assert_change_set_mutable(cr)

        rows = self._replace_affected_items(
            cr=cr, item_ids=item_ids, tenant_id=ctx.tenant_id
        )
        # Exactly one bump and one event per call (spec §4.2.2): the diff above
        # touches individual impact rows, the CR itself changes once — its
        # change set.
        ChangeRequest.objects.filter(id=cr.id).update(version=F("version") + 1)
        cr.refresh_from_db(fields=["version"])

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            details={"affected_item_count": len(rows)},
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_UPDATED,
                entity_id=cr.id,
                workspace_id=cr.workspace_id,
                payload={"affected_item_count": len(rows)},
            )
        )
        transaction.on_commit(lambda: self._queue_on_write_analysis(cr, ctx))
        return rows

    @transaction.atomic
    def update_affected_item(
        self,
        cr_id: UUID,
        item_id: UUID | str,
        ctx,
        *,
        change_action: str | None = None,
        rationale: str | None = None,
        origin: str | None = None,
        removed_reason: str | None = None,
    ) -> ChangeRequestAffectedItem:
        """Patch one affected-item row of a ChangeRequest (spec §4.2.2).

        PATCH semantics: only the supplied fields change, everything else
        (including the captured ``state_before``/``version_before``) stays as
        stored. This is the only path by which a human/agent can mark an item
        as ``remove``, adopt an analysis finding (``origin="analysis"``) or
        justify it (``rationale``) without re-writing the whole change set —
        and therefore without resetting the other rows' provenance.

        Args:
            cr_id: UUID of the ChangeRequest.
            item_id: Affected item reference — either the stored ``item_id``
                (the Artifact UUID string) or the row's own primary key.
            ctx: Resolved AuthContext.
            change_action: ``add`` | ``modify`` | ``remove`` (optional).
            rationale: Why the artifact is part of the change set (optional).
            origin: ``manual`` | ``analysis`` | ``suggestion`` (optional).
            removed_reason: Mandatory when the row ends up ``remove`` and none
                is stored yet (optional otherwise).

        Returns:
            The updated (not replaced) ChangeRequestAffectedItem row.

        Raises:
            NotFoundError: No such ChangeRequest or affected item in the
                caller's tenant.
            ValidationError: Nothing supplied, an invalid enum value, or
                ``change_action="remove"`` without a removable reason.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        supplied = {
            "change_action": change_action,
            "rationale": rationale,
            "origin": origin,
            "removed_reason": removed_reason,
        }
        changed = [name for name, value in supplied.items() if value is not None]
        if not changed:
            raise ValidationError(
                "Nothing to update: supply at least one of change_action, "
                "rationale, origin, removed_reason"
            )

        if change_action is not None and change_action not in {
            "add",
            "modify",
            "remove",
        }:
            raise ValidationError(
                f"Invalid change_action '{change_action}': expected add, "
                "modify or remove"
            )
        if origin is not None and origin not in {"manual", "analysis", "suggestion"}:
            raise ValidationError(
                f"Invalid origin '{origin}': expected manual, analysis or "
                "suggestion"
            )

        cr = ChangeRequest.objects.filter(id=cr_id, tenant_id=ctx.tenant_id).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        self.assert_change_set_mutable(cr)

        row = self._get_affected_item_row(cr, item_id, ctx)
        if row is None:
            raise NotFoundError(
                f"Affected item {item_id} not found on ChangeRequest {cr_id}"
            )

        # A row may only become 'remove' with a recorded justification — either
        # with this call or one that is already stored.
        if change_action == "remove":
            effective_reason = (
                removed_reason if removed_reason is not None else row.removed_reason
            )
            if not (effective_reason or "").strip():
                raise ValidationError(
                    "change_action='remove' requires a non-empty removed_reason"
                )

        for name, value in supplied.items():
            if value is not None:
                setattr(row, name, value)
        row.save()
        ChangeRequest.objects.filter(id=cr.id).update(version=F("version") + 1)
        cr.refresh_from_db(fields=["version"])
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.CHANGE_REQUEST_UPDATED,
                entity_id=cr.id,
                workspace_id=cr.workspace_id,
                payload={
                    "change_reason": "",
                    "version": cr.version,
                    "affected_item_fields": changed,
                },
            )
        )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="ChangeRequestAffectedItem",
            entity_id=row.id,
            details={"fields": changed, "change_request_id": str(cr.id)},
        )
        transaction.on_commit(lambda: self._queue_on_write_analysis(cr, ctx))
        return row

    def _get_affected_item_row(
        self, cr: ChangeRequest, item_id: UUID | str, ctx
    ) -> ChangeRequestAffectedItem | None:
        """Resolve an affected-item row by stored ``item_id`` or by row pk."""
        rows = ChangeRequestAffectedItem.objects.filter(
            change_request_id=cr.id, tenant_id=ctx.tenant_id
        )
        row = rows.filter(item_id=str(item_id)).first()
        if row is not None:
            return row
        try:
            pk = uuid_module.UUID(str(item_id))
        except (ValueError, AttributeError, TypeError):
            return None
        return rows.filter(id=pk).first()

    def list_affected_items(self, cr_id: UUID, ctx) -> list[ChangeRequestAffectedItem]:
        """Return the affected items of a ChangeRequest (tenant-scoped).

        Args:
            cr_id: UUID of the ChangeRequest.
            ctx: Resolved AuthContext.

        Returns:
            List of ChangeRequestAffectedItem rows ordered by creation time.

        Raises:
            NotFoundError: No such ChangeRequest in the caller's tenant.
        """
        self._set_tenant_context(ctx)
        cr = ChangeRequest.objects.filter(id=cr_id, tenant_id=ctx.tenant_id).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")
        return list(
            ChangeRequestAffectedItem.objects.filter(
                change_request_id=cr.id, tenant_id=ctx.tenant_id
            ).order_by("created_at")
        )

    def affected_item_ids_by_change_request(
        self, cr_ids: Sequence[UUID], ctx
    ) -> dict[UUID, list[str]]:
        """Return the affected-item ids of several ChangeRequests in ONE query.

        AUD-002 (audit 2026-12-09): the read used to live in
        ``ChangeRequestSerializer.to_representation`` and issued one query per
        serialized row. It is a persistence read, so it belongs here (ADR-01),
        and the list endpoint needs it batched for the whole page.

        Args:
            cr_ids: UUIDs of the ChangeRequests to read. Empty input answers
                an empty mapping without touching the database.
            ctx: Resolved AuthContext (tenant scope, REQ-L2-PL-010).

        Returns:
            Mapping ``change_request_id -> [item_id, ...]`` in creation order
            (the Artifact UUID as string, the same value the REST field
            publishes). Every requested id is present, with an empty list when
            it has no affected items.
        """
        unique_ids = list(dict.fromkeys(cr_ids))
        if not unique_ids:
            return {}
        self._set_tenant_context(ctx)
        grouped: dict[UUID, list[str]] = {cr_id: [] for cr_id in unique_ids}
        rows = (
            ChangeRequestAffectedItem.objects.filter(
                change_request_id__in=unique_ids, tenant_id=ctx.tenant_id
            )
            .order_by("created_at")
            .values_list("change_request_id", "item_id")
        )
        for cr_id, item_id in rows:
            grouped.setdefault(cr_id, []).append(str(item_id))
        return grouped

    def _replace_affected_items(
        self,
        cr: ChangeRequest,
        item_ids: Sequence[UUID | str],
        tenant_id: UUID,
    ) -> list[ChangeRequestAffectedItem]:
        """Reconcile the CR's affected-item rows against *item_ids*.

        Diff-based (spec §4.2.2, review B5), not delete-and-recreate:

          * an id that stays keeps its whole row untouched — ``state_before``,
            ``version_before``, ``origin``, ``rationale``, ``removed_reason``
            and ``change_action`` survive a re-set, so an adopted finding or a
            human decision is never silently reset to ``manual``/``modify``;
          * a new id gets a freshly captured ``state_before`` /
            ``version_before`` with ``origin="manual"``,
            ``change_action="modify"``;
          * an id that disappeared deletes only its own row.
        """
        normalized = self._validate_affected_items(
            item_ids=item_ids, workspace_id=cr.workspace_id, tenant_id=tenant_id
        )

        existing: dict[str, ChangeRequestAffectedItem] = {
            row.item_id: row
            for row in ChangeRequestAffectedItem.objects.filter(
                change_request_id=cr.id
            )
        }
        wanted = set(normalized)

        # Rows whose id is no longer wanted: delete those rows only.
        stale_item_ids = [item_id for item_id in existing if item_id not in wanted]
        if stale_item_ids:
            ChangeRequestAffectedItem.objects.filter(
                id__in=[existing[item_id].id for item_id in stale_item_ids]
            ).delete()
            for item_id in stale_item_ids:
                existing.pop(item_id)

        # Ids that are new: capture their "before" state and create.
        new_ids = [item_id for item_id in normalized if item_id not in existing]
        if new_ids:
            states = self._capture_states(new_ids, tenant_id)
            created = [
                ChangeRequestAffectedItem(
                    change_request_id=cr.id,
                    tenant_id=tenant_id,
                    item_id=item_id,
                    entity_type="item",
                    version_before=(states.get(item_id) or {}).get("version"),
                    state_before=states.get(item_id),
                    origin="manual",
                    change_action="modify",
                )
                for item_id in new_ids
            ]
            ChangeRequestAffectedItem.objects.bulk_create(created)
            for row in created:
                existing[row.item_id] = row

        # Return in the caller's requested order (de-duplicated by validation).
        return [existing[item_id] for item_id in normalized]

    @staticmethod
    def _validate_affected_items(
        item_ids: Sequence[UUID | str],
        workspace_id: UUID,
        tenant_id: UUID,
    ) -> list[str]:
        """Return de-duplicated artifact id strings, all verified to exist.

        Both id kinds are accepted (#2009): callers hold the user-facing
        entity id (``requirement.create/get``'s ``id``) as often as the backing
        Artifact id. Each id is resolved through the same canonical helper
        ``artifact_service.get_tree`` uses; the stored/states-captured value is
        always the Artifact id, so existing artifact-id callers are unchanged.

        Row-level isolation: the lookup filters on ``tenant_id`` explicitly
        (``unscoped`` manager, mirroring ``baseline.state_capture``) *and* on
        the CR's ``workspace_id``, so a CR can never reference an artifact of
        another tenant or another workspace.
        """
        from application.trace_link_service import TraceLinkService

        resolver = TraceLinkService()
        normalized: list[str] = []
        unresolved: list[str] = []
        for raw in item_ids or ():
            try:
                identifier = uuid_module.UUID(str(raw))
            except (ValueError, AttributeError, TypeError) as exc:
                raise ValidationError(
                    f"Affected item id '{raw}' is not a valid UUID"
                ) from exc
            try:
                artifact_id = resolver._resolve_artifact_id(identifier)
            except (NotFoundError, ValueError, TypeError):
                # Keep the historical ValidationError contract (a bad affected
                # id is a 400, not a 404) and the same error message. Besides
                # NotFoundError, the resolver can raise ValueError/TypeError
                # for an entity row whose nullable artifact FK is empty —
                # without these, that caller mistake escaped as a 500.
                unresolved.append(str(raw))
                continue
            normalized_id = str(artifact_id)
            if normalized_id not in normalized:
                normalized.append(normalized_id)

        if not normalized and not unresolved:
            return []

        from persistence.models import Artifact

        found = {
            str(artifact_id)
            for artifact_id in Artifact.unscoped.filter(
                id__in=normalized,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
            ).values_list("id", flat=True)
        }
        missing = unresolved + [
            item_id for item_id in normalized if item_id not in found
        ]
        if missing:
            raise ValidationError(
                "Affected items not found in workspace "
                f"{workspace_id}: {sorted(missing)}"
            )
        return normalized

    @staticmethod
    def _capture_states(
        item_ids: Sequence[str], tenant_id: UUID
    ) -> dict[str, dict[str, Any]]:
        """Capture curated per-artifact-type state via ``baseline.state_capture``.

        Reuses the baseline snapshot helper instead of duplicating a field-set
        per artifact type; a new artifact type added there is picked up here
        automatically. Failures are non-fatal — the impact record is still
        worth having without a state snapshot (mirrors BaselineDeltaIndexEntry,
        whose ``state`` is nullable for exactly that reason).
        """
        try:
            from baseline.state_capture import capture_states
            from baseline.types import DeltaIndexTuple

            return capture_states(
                [
                    DeltaIndexTuple(item_id=item_id, version=0, entity_type="item")
                    for item_id in item_ids
                ],
                tenant_id,
            )
        except Exception:
            logger.warning(
                "ChangeRequestService: affected-item state capture failed for "
                "tenant=%s — persisting the impact record without a snapshot",
                tenant_id,
                exc_info=True,
            )
            return {}

    def capture_affected_items_after(self, cr: ChangeRequest, ctx) -> None:
        """Re-capture the affected-item ``state_after``/``version_after`` values.

        Public seam for callers that run the closing transition **before** their
        own artifact writes and pass
        ``transition_status(..., capture_after_state=False)``: calling this once
        the writes are in place makes the "after" snapshot describe the final,
        persisted state while the gate on the transition still evaluated the
        pre-implementation graph. Idempotent — a second call simply rewrites the
        same columns.
        """
        self._capture_affected_items_after(cr=cr, tenant_id=ctx.tenant_id)

    def _capture_affected_items_after(
        self, cr: ChangeRequest, tenant_id: UUID
    ) -> None:
        """Fill ``state_after`` / ``version_after`` on every affected item.

        Rows with ``change_action="remove"`` are deliberately skipped
        (spec §4.2.2): the artifact is being decommissioned, so there is no
        "after" state to capture. They keep ``state_after``/``version_after``
        ``None`` and record ``removed_reason="removed"`` when none was stated.
        """
        rows = list(
            ChangeRequestAffectedItem.objects.filter(change_request_id=cr.id)
        )
        if not rows:
            return

        removed = [row for row in rows if row.change_action == "remove"]
        to_capture = [row for row in rows if row.change_action != "remove"]

        for row in removed:
            row.state_after = None
            row.version_after = None
            if not (row.removed_reason or "").strip():
                row.removed_reason = "removed"

        states = (
            self._capture_states([row.item_id for row in to_capture], tenant_id)
            if to_capture
            else {}
        )
        for row in to_capture:
            state = states.get(row.item_id)
            row.state_after = state
            row.version_after = (state or {}).get("version")

        # ``updated_at`` is deliberately omitted: bulk_update does not run
        # auto_now pre_save hooks, so listing it would rewrite the stale value.
        ChangeRequestAffectedItem.objects.bulk_update(
            rows, ["state_after", "version_after", "removed_reason"]
        )

    # ---------- Baseline linkage (ISO 15288 §6.4.9) ----------

    @transaction.atomic
    def link_baseline(
        self,
        cr_id: UUID,
        ctx,
        baseline_id: UUID | None = None,
    ) -> ChangeRequest:
        """Link a ChangeRequest to its configuration baseline of record.

        Rigor gating: a no-op (returns the CR unchanged) when the workspace
        preset does not enable ``baselines`` — the ``minimal`` tier has no
        baselines at all, so linkage there must not be an error. This reuses
        the existing per-tier feature flags rather than adding a gate.

        Args:
            cr_id: UUID of the ChangeRequest.
            ctx: Resolved AuthContext.
            baseline_id: Baseline to link. When omitted, the most recent
                baseline of the CR's workspace is used (if any exists).

        Returns:
            The ChangeRequest (with ``baseline`` set, when a baseline applies).

        Raises:
            NotFoundError: No such ChangeRequest, or ``baseline_id`` names a
                baseline outside the CR's workspace/tenant.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        cr = ChangeRequest.objects.filter(id=cr_id, tenant_id=ctx.tenant_id).first()
        if cr is None:
            raise NotFoundError(f"ChangeRequest {cr_id} not found")

        linked = self._link_baseline_if_enabled(
            cr=cr, ctx=ctx, baseline_id=baseline_id, override=True
        )
        if linked:
            self._audit(
                ctx=ctx,
                operation="update",
                entity_type="ChangeRequest",
                entity_id=cr_id,
                details={"baseline_id": str(cr.baseline_id)},
            )
        return cr

    def _link_baseline_if_enabled(
        self,
        cr: ChangeRequest,
        ctx,
        baseline_id: UUID | None = None,
        override: bool = False,
    ) -> bool:
        """Attach the baseline of record; return True when the CR was changed.

        Which baseline? The one the change is evaluated / implemented
        *against* — i.e. an already existing snapshot, chosen explicitly or
        defaulting to the workspace's most recent one. Deliberately NOT a
        baseline created by this service: no call site in this codebase creates
        a baseline in response to a CR (``BaselineFacade.create_baseline`` is
        only ever invoked from the REST/MCP baseline endpoints), so minting one
        here would introduce an unrequested side effect with a name-uniqueness
        constraint. A caller that *does* create a baseline for the change may
        record it via :meth:`link_baseline` with an explicit ``baseline_id``.
        """
        if not override and getattr(cr, "baseline_id", None) is not None:
            return False

        policy = get_preset_policy_service()
        if not policy.is_feature_enabled(str(cr.workspace_id), FEATURE_BASELINES):
            logger.debug(
                "ChangeRequestService: baselines disabled by preset for ws=%s "
                "— baseline linkage skipped for cr=%s",
                cr.workspace_id,
                cr.id,
            )
            return False

        from baseline.models import BaselineSnapshot

        qs = BaselineSnapshot.unscoped.filter(
            workspace_id=cr.workspace_id, tenant_id=ctx.tenant_id
        )
        if baseline_id is not None:
            snapshot = qs.filter(id=baseline_id).first()
            if snapshot is None:
                raise NotFoundError(
                    f"Baseline {baseline_id} not found in workspace "
                    f"{cr.workspace_id}"
                )
        else:
            # APP-005: ``-id`` is the unique tie-breaker so two snapshots with
            # an identical ``created_at`` yield a deterministic default pick.
            snapshot = qs.order_by("-created_at", "-id").first()
            if snapshot is None:
                logger.debug(
                    "ChangeRequestService: no baseline exists in ws=%s — "
                    "nothing to link for cr=%s",
                    cr.workspace_id,
                    cr.id,
                )
                return False

        ChangeRequest.objects.filter(id=cr.id).update(baseline_id=snapshot.id)
        cr.baseline_id = snapshot.id
        return True


__all__ = [
    "CCB_CLOSING_STATES",
    "CCB_DECISION_STATES",
    "ChangeRequestDTO",
    "ChangeRequestService",
    "ChangeRequestValidator",
]
