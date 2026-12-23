"""
StakeholderNeedService — Stakeholder Need CRUD.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db.models import F, Q

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import (
    NotFoundError,
    ServiceBase,
    ValidationError,
    llm_error_for_code,
)
from application.local_uid import generate_local_uid
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
from persistence.models import Artifact, StakeholderNeed, Tenant, Workspace
from persistence.transactions import atomic_transaction
from workflow import state_reader

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET
from application.reaction_rules.writes import (
    attribute_values,
    before_delete,
    chosen_names,
    note_write,
    rule_write,
    sent_names,
    track_reload,
)



logger = logging.getLogger(__name__)


@dataclass
class StakeholderNeedDTO:
    """Read-oriented DTO returned by StakeholderNeedService methods."""

    id: UUID
    workspace_id: UUID
    artifact_id: UUID  # REQ-001: required by diff/versions endpoints in views.py
    parent_id: UUID | None
    title: str
    description: str
    category: str
    status: str
    moscow_priority: str | None
    uid: str | None
    suspect: bool
    version: int
    created_at: datetime
    modified_at: datetime
    custom_fields: dict = None  # REQ-L2-AS-037: user-defined attributes

    @property
    def artifact(self) -> Any:
        """Backing ``persistence.Artifact`` row, when built from an ORM instance.

        Attribut v3 WS2 (#936): the ArtifactAttributeGateway needs the backing
        row to persist/read the Artifact-level system fields (owner/reporter/
        priority). Kept as an instance attribute rather than a dataclass field
        so ``asdict()`` in :meth:`to_dict` never has to deep-copy a model
        instance.
        """
        return getattr(self, "_artifact", None)

    @classmethod
    def from_orm(
        cls, need: StakeholderNeed, *, status: str | None = None
    ) -> StakeholderNeedDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1).

        Pass a pre-resolved *status* when building many DTOs in one pass
        (see ``list_by_workspace``) so the engine lookup is batched via
        ``state_reader.current_states`` instead of once per row. When
        omitted, resolves a single item via ``state_reader.current_state``.
        Task 12: the ``status`` column is dropped, so a StakeholderNeed with
        no ``WorkflowItemState`` row (a real, not just theoretical, case --
        StakeholderNeed can live in a definition-less workspace with no
        WorkflowEngineDefinition at all -- or when no tenant context is
        active) falls back to the "draft" preset initial state instead
        (documented, reviewed data-loss tradeoff, see Task 12 report
        Finding 2).
        """
        if status is None:
            try:
                status = state_reader.current_state("StakeholderNeed", need.id)
            except Exception:  # noqa: BLE001 -- TenantContextNotSetError or similar
                status = None
        dto = cls(
            id=need.id,
            workspace_id=need.artifact.workspace_id,
            artifact_id=need.artifact_id,  # REQ-001: expose FK for diff/versions lookup
            # TODO (hierarchy consolidation): Artifact.parent is deprecated —
            # StakeholderNeedService never populates it, so this is always
            # None in practice. Hierarchy is expressed via 'derives-from'
            # TraceLinks; prefer TraceLinkService for consumers that need
            # need-to-need parentage.
            parent_id=need.artifact.parent_id,
            title=need.title,
            description=need.description,
            category=need.category,
            status=status or state_reader.initial_state("StakeholderNeed"),
            moscow_priority=need.moscow_priority,
            uid=need.uid,
            suspect=need.suspect,
            version=need.version,
            created_at=need.created_at,
            modified_at=need.modified_at,
            custom_fields=getattr(need.artifact, "custom_fields", None) or {},
        )
        # WS2 #936: keep the backing Artifact reachable so the shared gateway
        # can persist/read the Artifact-level system fields.
        dto._artifact = need.artifact if need.artifact_id else None
        return dto

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StakeholderNeedService(ServiceBase):
    """StakeholderNeed CRUD service."""

    def __init__(self, preset_policy_service=None):
        self.preset_policy_service = preset_policy_service

    @atomic_transaction
    @rule_write()
    def create(
        self,
        ctx: AuthContext,
        workspace_id: UUID | str,
        title: str,
        description: str = "",
        category: str = "",
        status: str = "draft",
        moscow_priority: str | None = None,
        custom_fields: dict | None = None,
    ) -> StakeholderNeedDTO:
        # REQ-022 (S-03): RBAC gate — must come before any domain logic.
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        try:
            workspace = Workspace.objects.get(id=workspace_id, tenant_id=ctx.tenant_id)
        except Workspace.DoesNotExist:
            raise NotFoundError(f"Workspace {workspace_id} not found.")


        artifact = Artifact.objects.create(
            workspace=workspace,
            artifact_type="StakeholderNeed",
            tenant_id=ctx.tenant_id,
            created_by_id=ctx.user_id,
            custom_fields=_clean_custom_fields(custom_fields),
        )
        # Datenmodell-Konsolidierung Task 12: the `status` column was dropped.
        # WorkflowItemState.current_state is now the sole source of truth,
        # seeded below by initialize_workflow_states() from the workflow
        # definition's own initial_state -- never from this argument. The
        # `status` parameter is kept only for backward API compatibility with
        # existing callers and is otherwise unused.
        need = StakeholderNeed.objects.create(
            artifact=artifact,
            tenant_id=ctx.tenant_id,
            # G1.3/#1402: denormalized workspace back-reference — a NULL here
            # would silently exempt the row from uq_stakeholder_need_workspace_uid.
            workspace=workspace,
            title=title,
            description=description,
            category=category,
            moscow_priority=moscow_priority,
            created_by_id=ctx.user_id,
            # Issue #932: allocate the local readable uid.
            uid=generate_local_uid("StakeholderNeed", workspace_id),
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create() takes no change_reason.
        ArtifactVersionService().record(
            need.artifact_id, snapshot_fields(need, "StakeholderNeed"), ctx
        )

        # Initialize workflow state (IF-AS-EXT-OUT-001). Without this, GET
        # never had a WorkflowItemState to resolve `status` from until the
        # first transition — the model column above masked the gap while it
        # was the wire source; it stopped doing so once
        # WorkflowStateSerializerMixin (Datenmodell-Konsolidierung) became
        # the source of truth. Mirrors create_issue/create_adr/create_risk.
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[need.id],
                item_type="StakeholderNeed",
                workspace_id=workspace.id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug(
                "StakeholderNeedService: workflow init skipped for need=%s", need.id
            )

        self._emit_event(
            self._make_event(
                event_type="StakeholderNeedCreated",
                entity_id=need.id,
                workspace_id=workspace.id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"title": need.title, "artifact_id": str(artifact.id)},
            )
        )
        note_write(ctx, need, "StakeholderNeed", {}, chosen_names({"title": title, "description": description, "category": category, "moscow_priority": moscow_priority, "custom_fields": custom_fields}))
        dto = StakeholderNeedDTO.from_orm(need)
        track_reload(dto)
        return dto

    def get(self, ctx: AuthContext, need_id: UUID | str) -> StakeholderNeedDTO:
        try:
            need = StakeholderNeed.objects.select_related(
                "artifact", "artifact__owner", "artifact__reporter"
            ).get(id=need_id, tenant_id=ctx.tenant_id)
            self._assert_item_read_permission(
                ctx, need.artifact_id, workspace_id=need.artifact.workspace_id
            )
            return StakeholderNeedDTO.from_orm(need)
        except StakeholderNeed.DoesNotExist:
            raise NotFoundError(f"StakeholderNeed {need_id} not found.")

    def list_by_workspace(
        self,
        ctx: AuthContext,
        workspace_id: UUID | str,
        include_deleted: bool = False,
        search: str | None = None,
    ) -> list[StakeholderNeedDTO]:
        """Return StakeholderNeeds in workspace_id.

        REQ-006: Excludes soft-deleted needs (lifecycle_status='deleted') by default.
        Pass include_deleted=True for admin/audit access.

        Issue #267 (same root cause as RequirementService.list_requirements):
        ``search`` case-insensitively filters on title/description/uid.
        """
        needs = StakeholderNeed.objects.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).filter(
            tenant_id=ctx.tenant_id, artifact__workspace_id=workspace_id
        )
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        needs = self._apply_item_read_filter(needs, ctx, workspace_id)
        if not include_deleted:
            # Datenmodell-Konsolidierung Phase 4 (D-3): "outdated" is the
            # Artifact.lifecycle_status flag, not a workflow state --
            # outdate() stopped writing the state, so
            # state_reader.item_ids_in_state would match nothing here.
            from workflow.services import outdated_item_ids

            needs = needs.exclude(
                id__in=outdated_item_ids("StakeholderNeed", tenant_id=ctx.tenant_id)
            )
        if search:
            needs = needs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance -- see
        # rest_api/mixins/workflow_state.py's identical batching rationale).
        # Task 12: the ``status`` column is dropped, so a need with no
        # WorkflowItemState falls back to the "draft" preset initial state
        # instead (documented, reviewed data-loss tradeoff, see Task 12
        # report Finding 2).
        # #1390: order *before* materialising. The result is a Python list that
        # the paginating ViewSet slices in memory, so DRF's
        # ``UnorderedObjectListWarning`` cannot fire here — an unordered row
        # order would silently let the page windows overlap or skip rows.
        # ``created_at`` is not unique, so the primary key is the tie-breaker.
        needs = list(needs.order_by("created_at", "id"))
        status_map = state_reader.current_states(
            "StakeholderNeed", [n.id for n in needs]
        )
        need_initial_state = state_reader.initial_state("StakeholderNeed")
        return [
            StakeholderNeedDTO.from_orm(
                n, status=status_map.get(str(n.id)) or need_initial_state
            )
            for n in needs
        ]

    @atomic_transaction
    @rule_write()
    def update(
        self,
        ctx: AuthContext,
        need_id: UUID | str,
        title: str | Any = _UNSET,
        description: str | Any = _UNSET,
        category: str | Any = _UNSET,
        moscow_priority: str | Any = _UNSET,
        change_reason: str = "",
        custom_fields: Any = _UNSET,
        expected_version: int | None = None,
    ) -> StakeholderNeedDTO:
        """Update a StakeholderNeed.

        SYSTEMAUDIT_2026-08-29 REST finding 1: ``expected_version`` carries the
        caller's last-seen ``version``. When supplied and stale, the update is
        refused with ``OptimisticLockError`` (409 CONFLICT) instead of silently
        overwriting a concurrent edit. Omitting it keeps the previous
        last-writer-wins behaviour.

        REQ-143 / Task 12: `status` is the WorkflowEngine-owned lifecycle
        state and its mirror column is dropped -- this method no longer
        accepts a `status` parameter at all; state changes must go through a
        workflow transition (see docs/architecture/ADR-status-single-source.md).
        """
        # REQ-022 (S-03) / #2518 H-184: the same entrance gate create() runs.
        # update()/delete() used to trust the REST layer alone, so a direct
        # service caller (MCP, script, task) bypassed the RBAC matrix.
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        try:
            need = lock_for_version_check(
                StakeholderNeed.objects.select_related("artifact__workspace"),
                expected_version,
            ).get(id=need_id, tenant_id=ctx.tenant_id)
        except StakeholderNeed.DoesNotExist:
            raise NotFoundError(f"StakeholderNeed {need_id} not found.")
        assert_expected_version(
            need, expected_version, entity_type="StakeholderNeed"
        )
        # Issue #2577 (system audit 2026-12-20): ``get`` already enforces the
        # item-level READ rule; update/delete are writes and must enforce the
        # WRITE rule too, or a ``none`` rule hides the row but does not protect
        # it from a caller that knows the UUID.
        self._assert_item_write_permission(
            ctx, need.artifact_id, workspace_id=need.artifact.workspace_id
        )

        if self.preset_policy_service:
            if self.preset_policy_service.is_change_reason_required(str(need.artifact.workspace_id)):
                if not change_reason:
                    raise ValidationError("change_reason is required by preset policy.")

        # #269 finding 5: ``changes`` below records which fields were *supplied*,
        # which is what the emitted event should name — but it is not a safe
        # trigger for the version bump, because re-sending a field with its
        # current value is a no-op. Snapshot the real column values instead.
        _attributes_before = attribute_values(need)
        _before = snapshot_versioned_fields(need)
        _custom_fields_changed = False

        changes = {}
        if title is not _UNSET:
            need.title = title
            changes["title"] = title
        if description is not _UNSET:
            need.description = description
            changes["description"] = description
        if category is not _UNSET:
            need.category = category
            changes["category"] = category
        if moscow_priority is not _UNSET:
            need.moscow_priority = moscow_priority
            changes["moscow_priority"] = moscow_priority

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        # outside the StakeholderNeed snapshot and compared separately.
        if custom_fields is not _UNSET:
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            _custom_fields_changed = (
                cleaned_custom_fields != (need.artifact.custom_fields or {})
            )
            need.artifact.custom_fields = cleaned_custom_fields
            need.artifact.save(update_fields=["custom_fields", "modified_at"])
            changes["custom_fields"] = True

        # Both conditions matter, and neither implies the other: ``changes``
        # keeps "no field was supplied at all" a silent no-op (no event, no
        # bump), while the value comparison additionally catches a field that
        # was supplied but carries its current value (#269 finding 5).
        if changes and (has_field_changes(need, _before) or _custom_fields_changed):
            need.version = F("version") + 1
            # REQ-159: AuthContext exposes user_id, not user.
            need.modified_by_id = ctx.user_id
            need.save()
            need.refresh_from_db()

            # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded under
            # the same "this really changed something" gate as the version bump.
            ArtifactVersionService().record(
                need.artifact_id,
                snapshot_fields(need, "StakeholderNeed"),
                ctx,
                change_reason=change_reason or "",
            )

            self._emit_event(
                self._make_event(
                    event_type="StakeholderNeedUpdated",
                    entity_id=need.id,
                    workspace_id=need.artifact.workspace_id,
                    # artifact_id: additive, for context_graph.projector (Issue #377).
                    payload={
                        "changes": list(changes.keys()),
                        "change_reason": change_reason,
                        "artifact_id": str(need.artifact_id),
                    },
                )
            )

        note_write(ctx, need, "StakeholderNeed", _attributes_before, sent_names({**changes, "custom_fields": custom_fields}))
        dto = StakeholderNeedDTO.from_orm(need)
        track_reload(dto)
        return dto

    @atomic_transaction
    def delete(
        self, ctx: AuthContext, need_id: UUID | str, change_reason: str = ""
    ) -> None:
        """Soft-delete StakeholderNeed via the workflow engine's outdate() (REQ-006, Phase 0).

        Physical deletion intentionally avoided — Hard-delete available only via
        Django admin.
        """
        # REQ-022 (S-03) / #2518 H-184: same entrance gate as create()/update().
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        try:
            need = StakeholderNeed.objects.select_related("artifact__workspace").get(
                id=need_id, tenant_id=ctx.tenant_id
            )
        except StakeholderNeed.DoesNotExist:
            raise NotFoundError(f"StakeholderNeed {need_id} not found.")

        self._assert_item_write_permission(
            ctx, need.artifact_id, workspace_id=need.artifact.workspace_id
        )

        if self.preset_policy_service:
            if self.preset_policy_service.is_change_reason_required(str(need.artifact.workspace_id)):
                if not change_reason:
                    raise ValidationError("change_reason is required by preset policy.")

        workspace_id = need.artifact.workspace_id

        before_delete(ctx, need.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=need.id,
            item_type="StakeholderNeed",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason="deleted via needs.delete",
        )

        # #1483: the delete path had no AuditEntry at all, so the caller's
        # change_reason had nowhere to land (REQ-L2-AS-019).
        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="StakeholderNeed",
            entity_id=need_id,
            change_reason=change_reason,
        )

        self._emit_event(
            self._make_event(
                event_type="StakeholderNeedDeleted",
                entity_id=need_id,
                workspace_id=workspace_id,
                payload={"change_reason": change_reason},
            )
        )

    def derive_requirements_async(self, ctx: AuthContext, need_id: UUID | str) -> dict[str, Any]:
        """Trigger an async LLM task to derive system requirements from a stakeholder need.

        Returns:
            Dict containing the task_id.
        """
        # #2518 H-185: dispatching an LLM derivation can create Requirement
        # rows, so it is a write-capable entry point -- it needs the same RBAC
        # gate and tenant context as every other write path. Without the
        # tenant context the tenant-scoped read below ran on an unarmed
        # thread-local (RLS) and the dispatched task inherited no tenant.
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        try:
            StakeholderNeed.objects.get(id=need_id, tenant_id=ctx.tenant_id)
        except StakeholderNeed.DoesNotExist:
            raise NotFoundError(f"StakeholderNeed {need_id} not found.")

        from llm_adapter.services import derive_requirements

        response = derive_requirements(str(need_id))

        if "error" in response:
            error = response["error"]
            # #2316: the same exact code -> exception mapping the requirement
            # service uses. Before this, EVERY router error code (including
            # LLM_NOT_CONFIGURED and BROKER_NOT_CONFIGURED) collapsed into an
            # untyped ValueError, so no caller could tell them apart.
            typed_error = llm_error_for_code(
                error.get("code", ""),
                error.get("message") or "LLM derivation dispatch failed.",
            )
            if typed_error is not None:
                raise typed_error
            raise ValueError(
                f"LLM derivation dispatch failed: {error.get('message', response)}"
            )

        return response
