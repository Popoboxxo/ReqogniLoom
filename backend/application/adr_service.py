"""
COMP-AS-013 AdrService — Architecture Decision Record CRUD.

leaf_id : COMP-AS-013
req_id  : REQ-L1-029

Orchestrates:
  IF-AS-INT-002   TraceLinkService.create_trace_link / cascade_delete_trace_links
  IF-AS-INT-003   WorkflowFacade.transition (status transitions)
  IF-AS-INT-015   DomainEventBus → AdrCreated/Updated/Deleted (Outbox)
  IF-AS-EXT-OUT-007  application.models.Adr (Django ORM — plain, no TenantScopedModel)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-013_AdrService/
      L3_COMP-AS-013_AdrService_Architecture.md

ADR-L3-ADR-01: Append-Only versioning (version counter incremented on update).
ADR-L3-ADR-02: TraceLinks as separate entities via TraceLinkService.
ADR-L3-ADR-03: All mutations inside atomic transactions.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import UUID

from django.db.models import F, Q, QuerySet

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import NotFoundError, ServiceBase, ValidationError
from application.local_uid import generate_local_uid
from application.models import Adr, DomainEventOutbox
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
from persistence.transactions import atomic_transaction
from traceability.types import LinkType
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


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class AdrDTO:
    """Read-oriented DTO returned by AdrService methods.

    leaf_id : COMP-AS-013
    req_id  : REQ-L1-029
    """

    id: UUID
    workspace_id: UUID
    tenant_id: UUID
    title: str
    description: str
    context: str
    decision: str
    consequences: str
    status: str
    version: int

    @classmethod
    def from_orm(cls, adr: Adr, *, status: str = "") -> AdrDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1)."""
        resolved_status = status
        return cls(
            id=adr.id,
            workspace_id=adr.workspace_id,
            tenant_id=adr.tenant_id,
            title=adr.title,
            description=adr.description,
            context=adr.context,
            decision=adr.decision,
            consequences=adr.consequences,
            status=resolved_status,
            version=adr.version,
        )


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class AdrValidator:
    """Schema validation for ADR payloads (REQ-L3-ADR-009).

    leaf_id : COMP-AS-013
    req_id  : REQ-L1-029
    """

    @classmethod
    def validate_create(cls, title: str, description: str) -> None:
        """Validate ADR create input. Status is not an input (Phase 1)."""
        cls._validate_title(title)
        cls._validate_description(description)

    @classmethod
    def _validate_title(cls, title: str) -> None:
        """Validate ADR title length constraints."""
        if not title or len(title) < 3:
            raise ValidationError("ADR title must be at least 3 characters")
        if len(title) > 200:
            raise ValidationError("ADR title must not exceed 200 characters")

    @classmethod
    def _validate_description(cls, description: str) -> None:
        """Validate ADR description length constraint."""
        if len(description) > 10000:
            raise ValidationError("ADR description must not exceed 10,000 characters")


# ---------------------------------------------------------------------------
# AdrService
# ---------------------------------------------------------------------------


class AdrService(ServiceBase):
    """COMP-AS-013 — Architecture Decision Record CRUD with Workflow and TraceLinks.

    leaf_id : COMP-AS-013
    req_id  : REQ-L1-029
    """

    def __init__(
        self,
        trace_link_service=None,
    ) -> None:
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- CRUD ----------

    @atomic_transaction
    @rule_write()
    def create_adr(
        self,
        workspace_id: UUID,
        title: str,
        description: str,
        ctx: AuthContext,
        context: str = "",
        decision: str = "",
        consequences: str = "",
        uid: str | None = None,
        custom_fields: dict | None = None,
    ) -> Adr:
        """Create an ADR with initial workflow state (REQ-L3-ADR-001).

        The initial state comes from the workflow definition, not from the
        caller (Datenmodell-Konsolidierung Phase 1).

        Args:
            workspace_id: Target workspace UUID.
            title: ADR title (3–200 chars).
            description: Full ADR description (max 10,000 chars).
            ctx: Resolved AuthContext (tenant + roles).
            context: Optional context section (max 5,000 chars).
            decision: Optional decision section (max 5,000 chars) — the
                standard ADR "Decision" text (#373).
            consequences: Optional consequences section (max 5,000 chars).

        Returns:
            Persisted Adr ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        AdrValidator.validate_create(title=title, description=description)

        # REQ-L2-TE-020: create the backing Artifact first so the ADR can
        # participate in the Artifact-to-Artifact TraceLink graph. Mirrors
        # RequirementService.create_requirement's Artifact pattern.
        from persistence.models import Artifact, Tenant, Workspace

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        # H-71: scope the lookup to the caller's tenant explicitly (same
        # pattern as MilestoneService._workspace) instead of relying on the
        # thread-local RLS filter alone.
        workspace = Workspace.objects.filter(
            id=workspace_id, tenant_id=ctx.tenant_id
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Adr",
            custom_fields=_clean_custom_fields(custom_fields),
        )

        # Datenmodell-Konsolidierung Phase 1: `status` is no longer a create
        # parameter at all — WorkflowItemState.current_state (seeded below by
        # initialize_workflow_states() from the workflow definition's own
        # initial_state) is the sole authority. The model field's own default
        # keeps the column non-null until it is dropped (Task 12).
        adr = Adr.objects.create(
            artifact=artifact,
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            title=title,
            description=description,
            context=context,
            decision=decision,
            consequences=consequences,
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid("Adr", workspace_id),
            created_by_name=str(ctx.user_id),
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_adr takes no change_reason.
        ArtifactVersionService().record(
            adr.artifact_id, snapshot_fields(adr, "Adr"), ctx
        )

        # Initialize workflow state (IF-AS-EXT-OUT-001)
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[adr.id],
                item_type="Adr",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001
            # H-75: deliberately swallowed, but never silently. The ADR content
            # and its backing Artifact are already persisted; a missing or
            # misconfigured workflow definition must not abort creation (the
            # same best-effort contract as the sibling Issue/Risk services,
            # pinned by test_workflow_init_failure_is_swallowed). Logged at
            # ERROR with the traceback so the failure stays visible.
            logger.exception("AdrService: workflow init failed for adr=%s", adr.id)

        self._audit(ctx=ctx, operation="create", entity_type="Adr", entity_id=adr.id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ADR_CREATED,
                entity_id=adr.id,
                workspace_id=workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"title": title, "artifact_id": str(artifact.id)},
            )
        )
        note_write(ctx, adr, "Adr", {}, chosen_names({"title": title, "description": description, "context": context, "decision": decision, "consequences": consequences, "custom_fields": custom_fields, "uid": uid}))
        return adr

    @atomic_transaction
    @rule_write()
    def update_adr(
        self,
        adr_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        context: str | None = None,
        decision: str | None = None,
        consequences: str | None = None,
        change_reason: str | None = None,
        custom_fields: object = _UNSET,
        expected_version: int | None = None,
    ) -> Adr:
        """Update an ADR, incrementing its version (REQ-L3-ADR-002, ADR-L3-ADR-01).

        Args:
            adr_id: UUID of the ADR to update.
            ctx: Resolved AuthContext.
            title: New title (optional).
            description: New description (optional).
            context: New context section (optional).
            decision: New decision section (optional, #373).
            consequences: New consequences section (optional).
            change_reason: Optional change rationale for audit.
            expected_version: Caller's last-seen ``version``. When supplied and
                stale, the update is refused with ``OptimisticLockError`` (409)
                instead of overwriting a concurrent edit. Omitting it keeps the
                previous last-writer-wins behaviour.

        Returns:
            Updated Adr ORM instance.

        Raises:
            OptimisticLockError: *expected_version* does not match the stored one.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        adr = lock_for_version_check(
            Adr.objects.filter(id=adr_id, tenant_id=ctx.tenant_id), expected_version
        ).first()
        if adr is None:
            raise NotFoundError(f"ADR {adr_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, adr.artifact_id, workspace_id=adr.workspace_id
        )

        assert_expected_version(adr, expected_version, entity_type="Adr")

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change.
        _attributes_before = attribute_values(adr)
        _before = snapshot_versioned_fields(adr)
        _custom_fields_changed = False

        if title is not None:
            if not title or len(title) < 3:
                raise ValidationError("ADR title must be at least 3 characters")
            adr.title = title
        if description is not None:
            if len(description) > 10000:
                raise ValidationError("ADR description must not exceed 10,000 characters")
            adr.description = description
        if context is not None:
            adr.context = context
        if decision is not None:
            adr.decision = decision
        if consequences is not None:
            adr.consequences = consequences

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        # outside the Adr snapshot and has to be compared separately. Legacy
        # rows created before REQ-L2-TE-020 may have no backing Artifact yet
        # (nullable FK) — reject rather than silently drop the write.
        if custom_fields is not _UNSET:
            if adr.artifact is None:
                raise ValidationError(
                    "ADR has no backing Artifact; custom_fields is unsupported "
                    "for this legacy record"
                )
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            _custom_fields_changed = (
                cleaned_custom_fields != (adr.artifact.custom_fields or {})
            )
            adr.artifact.custom_fields = cleaned_custom_fields
            adr.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Atomic version increment (REQ-L3-PL001-002): save payload fields first,
        # then issue a single SQL UPDATE that increments version at the database
        # level — avoids the read-modify-write race condition of `version += 1`.
        # #269 finding 5: only a real value change is a new revision.
        adr.save()
        if has_field_changes(adr, _before) or _custom_fields_changed:
            Adr.objects.filter(id=adr.id).update(version=F("version") + 1)
            adr.refresh_from_db(fields=["version"])
            # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded under
            # the same "this really changed something" gate as the version bump.
            ArtifactVersionService().record(
                adr.artifact_id,
                snapshot_fields(adr, "Adr"),
                ctx,
                change_reason=change_reason or "",
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Adr",
            entity_id=adr_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ADR_UPDATED,
                entity_id=adr_id,
                workspace_id=adr.workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={
                    "change_reason": change_reason,
                    "version": adr.version,
                    "artifact_id": str(adr.artifact_id),
                },
            )
        )
        note_write(ctx, adr, "Adr", _attributes_before, updated_names(
            {"title": title, "description": description, "context": context, "decision": decision, "consequences": consequences},
            custom_fields=custom_fields,
        ))
        return adr

    @atomic_transaction
    def delete_adr(
        self, adr_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete ADR by setting status to 'Deleted' (REQ-006).

        Physical deletion is intentionally avoided for end-user operations.
        The ADR and its backing Artifact remain in the database; TraceLinks
        are preserved for audit trail purposes. Hard-delete is available only
        via the Django admin panel.

        Args:
            adr_id: UUID of the ADR to soft-delete.
            ctx: Resolved AuthContext.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        adr = Adr.objects.filter(id=adr_id, tenant_id=ctx.tenant_id).first()
        if adr is None:
            raise NotFoundError(f"ADR {adr_id} not found")

        workspace_id = adr.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, adr.artifact_id, workspace_id=workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of writing status directly.
        before_delete(ctx, adr.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=adr.id,
            item_type="Adr",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via adr.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="Adr",
            entity_id=adr_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ADR_DELETED,
                entity_id=adr_id,
                workspace_id=workspace_id,
            )
        )

    def get_adr(self, adr_id: UUID, ctx: AuthContext) -> Adr:
        """Fetch a single ADR (tenant-scoped, REQ-L3-ADR-008).

        Args:
            adr_id: UUID of the ADR to retrieve.
            ctx: Resolved AuthContext.

        Returns:
            Adr ORM instance.
        """
        self._set_tenant_context(ctx)
        adr = Adr.objects.filter(id=adr_id, tenant_id=ctx.tenant_id).first()
        if adr is None:
            raise NotFoundError(f"ADR {adr_id} not found")
        self._assert_item_read_permission(
            ctx, adr.artifact_id, workspace_id=adr.workspace_id
        )
        return adr

    def list_adrs(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> QuerySet[Adr]:
        """Return ADRs in *workspace_id* (tenant-scoped, REQ-L3-ADR-008).

        REQ-006: Excludes soft-deleted ADRs (status='Deleted') by default.
        Pass ``include_deleted=True`` for admin/audit access.

        C3 / #1668: ``status`` filters by the workflow state (``"outdated"``
        routes to the soft-delete flag) and ``search`` matches title,
        description or uid case-insensitively — the same contract the
        Requirement list already had.
        """
        self._set_tenant_context(ctx)
        qs = Adr.objects.filter(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        if not include_deleted and status != "outdated":
            # Datenmodell-Konsolidierung Phase 4 (D-3): soft-delete routes
            # through workflow.services.outdate(), which sets
            # Artifact.lifecycle_status and no longer writes an "outdated"
            # workflow state -- so this must read the flag seam, not
            # state_reader.item_ids_in_state, which would match nothing.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(id__in=outdated_item_ids("Adr", tenant_id=ctx.tenant_id))
        if status:
            from workflow.services import item_ids_with_status

            qs = qs.filter(
                id__in=item_ids_with_status("Adr", status, tenant_id=ctx.tenant_id)
            )
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # #1398: the REST DTO builder reads the backing Artifact (custom_fields
        # + owner/reporter system fields) and the carrier-backed ``deciders``
        # selection for every row. Without eager loading each of those is its
        # own query per row, so a list response cost O(page_size) queries.
        # #1390/F2: ``created_at`` is not unique (a batch-created set shares
        # one timestamp), so the page windows of this paginated list need the
        # primary key as a unique tie-breaker.
        return qs.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).prefetch_related("deciders").order_by("created_at", "id")

    def list_adrs_by_status(
        self, workspace_id: UUID, status: str, ctx: AuthContext
    ) -> list[Adr]:
        """Return ADRs filtered by *status* (REQ-L3-ADR-008).

        Args:
            workspace_id: Target workspace UUID.
            status: One of the Adr.Status values.
            ctx: Resolved AuthContext.

        Returns:
            Filtered list of Adr ORM instances.
        """
        self._set_tenant_context(ctx)
        qs = Adr.objects.filter(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
        # H-73 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies -- same filter and same position (right after the base
        # filter, before the status narrowing) as list_adrs.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        # Phase 4 (D-3): *status* is caller-supplied and may be "outdated",
        # which now lives on Artifact.lifecycle_status rather than being a
        # workflow state -- item_ids_with_status routes it accordingly.
        from workflow.services import item_ids_with_status

        qs = qs.filter(
            id__in=item_ids_with_status("Adr", status, tenant_id=ctx.tenant_id)
        )
        return list(qs.order_by("created_at"))

    # ---------- Status Transition (REQ-L3-ADR-004, IF-AS-INT-003) ----------

    @atomic_transaction
    def transition_status(
        self,
        adr_id: UUID,
        target_status: str,
        ctx: AuthContext,
        change_reason: str | None = None,
        superseded_by_id: UUID | None = None,
        credential: str | None = None,
        expected_version: int | None = None,
    ) -> Adr:
        """Transition an ADR's workflow status (REQ-L3-ADR-004).

        Delegates to WorkflowFacade when available; falls back to direct
        status update if workflow engine is not configured.

        Args:
            adr_id: UUID of the ADR.
            target_status: Target status from Adr.Status choices.
            ctx: Resolved AuthContext.
            change_reason: Optional reason for audit.
            superseded_by_id: UUID of the successor ADR. Only meaningful when
                target_status is Adr.Status.SUPERSEDED (REQ-L3-ADR-005); a
                'decides' TraceLink is created from the successor ADR to this
                ADR so the TraceLink graph records which decision replaced it.
                Ignored for all other target statuses.
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to ``WorkflowFacade.transition`` so a concurrent
                transition answers 409 instead of silently overwriting the
                winner (AUD-2026-09-282). ``None`` keeps the historical
                last-writer-wins behaviour for callers that do not track it.

        Returns:
            Updated Adr ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        adr = Adr.objects.filter(id=adr_id, tenant_id=ctx.tenant_id).first()
        if adr is None:
            raise NotFoundError(f"ADR {adr_id} not found")

        # #1716 / H-72: item-level rule check (read -> 403, none -> 404). A
        # transition is a write path, so it must not bypass the same gate
        # update_adr/delete_adr already apply.
        self._assert_item_write_permission(
            ctx, adr.artifact_id, workspace_id=adr.workspace_id
        )

        # REQ-006: "Deleted" is a soft-delete marker set by delete_adr(); a
        # transition must not be able to move an ADR into it manually. This
        # is a target-state check for the (still-active) transition endpoint,
        # unrelated to create-time status (Datenmodell-Konsolidierung Phase 1
        # removed the latter, not this one).
        valid_target_statuses = frozenset(
            s for s in Adr.Status.values if s != Adr.Status.DELETED
        )
        if target_status not in valid_target_statuses:
            raise ValidationError(
                f"Invalid ADR status '{target_status}'; "
                f"must be one of {sorted(valid_target_statuses)}"
            )

        # REQ-165/REQ-167: the WorkflowEngine is the SOLE authority for the
        # transition (IF-AS-INT-003). Role, change_reason and signature gates are
        # enforced by the engine; their errors propagate and abort this atomic
        # transaction instead of being swallowed (the previous bare
        # ``except Exception: pass`` silently flipped the status even when a gate
        # denied the move). A workflow transition is not a content edit, so
        # ``version`` is not bumped — this matches the Requirement transition
        # endpoint.
        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=adr_id,
            item_type="Adr",
            target_state=target_status,
            workspace_id=adr.workspace_id,
            ctx=ctx,
            change_reason=change_reason or "",
            credential=credential or "",
            expected_version=expected_version,
        )
        adr.refresh_from_db(fields=["version"])
        # Datenmodell-Konsolidierung Phase 1 (Task 12): the ``status`` column
        # is dropped, so it can no longer be refreshed or read as a fallback.
        # Set the in-memory (not persisted) ``.status`` from the engine so
        # the returned Adr instance still exposes the real current state, same
        # fallback convention as GoalService.transition_status. The engine
        # state is guaranteed to exist here (the transition above just
        # succeeded), so ``state_reader.initial_state`` never actually
        # triggers for this call site — kept only for defensive symmetry with
        # the other resolvers.
        adr.status = state_reader.current_state("Adr", adr.id) or state_reader.initial_state(
            "Adr"
        )

        # REQ-L3-ADR-005: when an ADR is superseded, record which ADR replaced
        # it via a 'decides' TraceLink (new -> old). 'supersedes' is not a
        # member of VALID_LINK_TYPES; 'decides' is the closest semantic match
        # already used for ADR decision links (REQ-L2-TE-020).
        if target_status == Adr.Status.SUPERSEDED and superseded_by_id is not None:
            self._trace_link_service.create_trace_link(
                source_id=superseded_by_id,
                target_id=adr_id,
                link_type=LinkType.DECIDES.value,
                ctx=ctx,
            )

        # The transition audit entry is written authoritatively by the
        # WorkflowEngine (WorkflowFacade._audit, op="transition") inside the same
        # atomic transaction — a second service-level audit here would duplicate
        # that row (details are v1-ignored), so it is intentionally omitted.
        return adr

    # ---------- TraceLink management (REQ-L3-ADR-005, IF-AS-INT-002) ----------
    #
    # ADR TraceLinks are created through the generic TraceLinkService.create_trace_link
    # flow (source=ADR id, target=ArchitectureElement id, link_type="decides").
    # TraceLinkService._resolve_artifact_id maps the ADR id to its backing
    # Artifact id (REQ-L2-TE-020). The former AdrService.create_tracelink /
    # ADR_LINK_TYPES helper was dead code: its link types ("addresses",
    # "supersedes", "related-to") were never members of VALID_LINK_TYPES, so
    # every call failed downstream.
    #
    # ADR-to-ADR supersession links (REQ-L3-ADR-005) are created in
    # transition_status() above when target_status=SUPERSEDED and a
    # superseded_by_id is supplied — also via the 'decides' link type
    # (source=successor ADR, target=superseded ADR), since 'supersedes' is
    # not a member of VALID_LINK_TYPES either.


__all__ = [
    "AdrDTO",
    "AdrService",
]
