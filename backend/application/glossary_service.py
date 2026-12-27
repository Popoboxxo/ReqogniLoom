"""
GlossaryService — Semantic Project Glossary CRUD and Versioning (REQ-L1-044).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db.models import F, Q

from application.artifact_service import _clean_custom_fields
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import NotFoundError, ServiceBase, ValidationError
from application.models import DomainEventOutbox
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
from persistence.artifact_backing import ensure_artifact
from persistence.models import GlossaryTerm, Workspace
from persistence.transactions import atomic_transaction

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
    track_reload,
)



logger = logging.getLogger(__name__)

#: Sentinel distinguishing "custom_fields omitted" from "clear to {}".


@dataclass
class GlossaryTermDTO:
    id: UUID
    workspace_id: UUID | None
    term: str
    definition: str
    synonyms: list
    abbreviation: str
    version: int
    # #831: the wire key is ``status`` like every other workflow-backed
    # artifact (Requirement/Adr/Risk/Issue/...) — ``lifecycle_status`` was the
    # lone outlier. REQ-006: soft-delete lifecycle state.
    status: str = "active"
    # Datenmodell-Konsolidierung Task 29 (Milestone M5): exposed so REST views
    # can call ArtifactDiffService.list_versions/.diff(artifact_id, ...)
    # without a direct GlossaryTerm ORM query (layering: views use
    # Serializer + Service, not the model directly).
    artifact_id: UUID | None = None
    # REQ-L2-AS-037 / Epic #934 WS1: extended user-defined attributes live on
    # the backing Artifact; exposed so both transports can read them back.
    custom_fields: dict | None = None
    # #2022: AuditableModel supplies created_at/modified_at on every
    # GlossaryTerm, but from_orm() used to drop them. Both the REST serializer
    # (created_at / updated_at) and the MCP tool group (which projects the
    # DTO's __dict__) declare these fields, so without them the timestamps
    # were silently absent from every glossary response.
    created_at: datetime | None = None
    modified_at: datetime | None = None

    @property
    def artifact(self) -> Any:
        """The DTO's backing ``persistence.Artifact`` row, or ``None``.

        Attribut v3 WS2 (#936): the ArtifactAttributeGateway needs the backing
        row to persist and read the Artifact-level system fields
        (owner/reporter/priority) — the DTO itself carries no persistence
        method. Mirror of ``StakeholderNeedDTO.artifact``: kept as an instance
        attribute (set in :meth:`from_orm`) rather than a dataclass field, so
        ``dataclasses.asdict()`` never tries to serialise a Django model.
        """
        return getattr(self, "_artifact", None)

    @classmethod
    def from_orm(cls, term: GlossaryTerm) -> GlossaryTermDTO:
        # Datenmodell-Konsolidierung Task 24: GlossaryTerm's own
        # `lifecycle_status` mirror column is dropped; the flag now lives
        # only on the backing Artifact (Decision D-3). Rows without one yet
        # (workspace-less legacy rows, Task 20) default to "active".
        # #831: surfaced on the DTO as ``status`` (the artifact-consistent
        # wire key), not ``lifecycle_status``.
        status = term.artifact.lifecycle_status if term.artifact_id else "active"
        dto = cls(
            id=term.id,
            workspace_id=term.workspace_id,
            term=term.term,
            definition=term.definition,
            synonyms=term.synonyms,
            abbreviation=term.abbreviation,
            version=term.version,
            status=status,
            artifact_id=term.artifact_id,
            custom_fields=(
                getattr(term.artifact, "custom_fields", None) or {}
                if term.artifact_id
                else {}
            ),
            created_at=term.created_at,
            modified_at=term.modified_at,
        )
        # WS2 #936: keep the backing row reachable so the gateway can persist
        # and read the Artifact-level system fields for both transports.
        dto._artifact = term.artifact if term.artifact_id else None
        return dto


class GlossaryService(ServiceBase):
    """Handles CRUD and versioning for GlossaryTerm."""

    def get(self, ctx: AuthContext, term_id: UUID) -> GlossaryTermDTO:
        """Fetch a single GlossaryTerm (detail view).

        Issue #440: GlossaryTerm has no mirrored ``status`` column (it is
        NOT wired into ``workflow.lifecycle_manager._STATUS_MIRROR_MODELS``,
        see ``list_by_workspace``), so ``delete()`` (which routes through
        ``workflow.services.outdate()``) never touches the model's
        ``lifecycle_status`` field — it stays ``"active"`` forever. Without
        this check, a soft-deleted term was still returned with
        ``status="active"`` via GET, even though it had already
        disappeared from the (WorkflowItemState-filtered) list. Overlay the
        real workflow state onto the DTO here so the detail view is
        consistent with the list view and with the other soft-deletable
        entities (TestCase, Issue, ADR, Risk, StakeholderNeed), which report
        ``status="outdated"`` on GET after delete via their mirrored column.
        """
        self._set_tenant_context(ctx)
        term = GlossaryTerm.objects.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).filter(
            id=term_id, tenant_id=ctx.tenant_id
        ).first()
        if not term:
            raise NotFoundError(f"GlossaryTerm {term_id} not found.")
        dto = GlossaryTermDTO.from_orm(term)

        from workflow.services import outdated_item_ids

        if term.id in outdated_item_ids("GlossaryTerm"):
            dto.status = "outdated"
        return dto

    def list_by_workspace(
        self,
        ctx: AuthContext,
        workspace_id: UUID,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> list[GlossaryTermDTO]:
        """Return GlossaryTerms for *workspace_id*.

        REQ-006: Excludes soft-deleted terms (``status`` == "outdated") by
        default. Pass ``include_deleted=True`` for admin/audit access.

        C3 / #1668: ``status`` filters by the workflow state (``"outdated"``
        routes to the soft-delete flag) and ``search`` matches term, definition
        or abbreviation case-insensitively.
        """
        # H-77 (#2518): workspace-less legacy rows have no workspace to scope
        # by, so they are only ever shown inside their OWN tenant. Setting the
        # tenant context from the caller's ctx (instead of trusting ambient
        # thread-local state) plus the explicit tenant_id on the legacy branch
        # keeps them from leaking into another tenant's workspace listing.
        self._set_tenant_context(ctx)
        qs = GlossaryTerm.objects.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).filter(
            Q(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
            | Q(workspace__isnull=True, tenant_id=ctx.tenant_id)
        )
        if not include_deleted and status != "outdated":
            # Phase 0: delete() routes soft-delete through
            # workflow.services.outdate(). GlossaryTerm is NOT wired into
            # _STATUS_MIRROR_MODELS (no mirrored status column), so the
            # workflow state lives solely in WorkflowItemState — filter there
            # instead of on the now-dead `lifecycle_status` column.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(id__in=outdated_item_ids("GlossaryTerm"))
        if status:
            from workflow.services import item_ids_with_status

            qs = qs.filter(
                id__in=item_ids_with_status(
                    "GlossaryTerm", status, tenant_id=ctx.tenant_id
                )
            )
        if search:
            qs = qs.filter(
                Q(term__icontains=search)
                | Q(definition__icontains=search)
                | Q(abbreviation__icontains=search)
            )
        return [GlossaryTermDTO.from_orm(t) for t in qs.order_by("term")]

    @atomic_transaction
    @rule_write()
    def create(
        self,
        ctx: AuthContext,
        workspace_id: UUID,
        term: str,
        definition: str,
        synonyms: list | None = None,
        abbreviation: str = "",
        custom_fields: dict | None = None,
    ) -> GlossaryTermDTO:
        self._set_tenant_context(ctx)
        if not term.strip() or not definition.strip():
            raise ValidationError("Term and definition are required.")

        workspace = Workspace.objects.filter(
            id=workspace_id, tenant_id=ctx.tenant_id
        ).first()
        if not workspace:
            raise NotFoundError(f"Workspace {workspace_id} not found.")

        if GlossaryTerm.objects.filter(workspace_id=workspace_id, term=term).exists():
            raise ValidationError(f"Glossary term '{term}' already exists in this workspace.")

        syns = synonyms or []

        gt = GlossaryTerm.objects.create(
            workspace=workspace,
            term=term,
            definition=definition,
            synonyms=syns,
            abbreviation=abbreviation,
            version=1,
            # Changed from actor_id to user_id to fix bug
        created_by_id=ctx.user_id,
            modified_by_id=ctx.user_id,
        )

        # Datenmodell-Konsolidierung Phase 3 (spec §4.3): create the backing
        # Artifact up front so a GlossaryTerm is a valid TraceLink endpoint
        # and interview target from birth (see the field's docstring in
        # persistence/models.py for the interview_artifact_adapters gap this
        # closes).
        ensure_artifact(gt, artifact_type="GlossaryTerm", workspace_id=workspace_id)

        # REQ-L2-AS-037 / Epic #934 WS1: persist extended attributes on the
        # backing Artifact (previously silently dropped by this service).
        if custom_fields is not None:
            gt.artifact.custom_fields = _clean_custom_fields(custom_fields)
            gt.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. Task 28b removed the legacy GlossaryTermVersion
        # dual-write below this comment — ArtifactVersionService is now the
        # only history store. create() takes no change_reason.
        ArtifactVersionService().record(
            gt.artifact_id, snapshot_fields(gt, "GlossaryTerm"), ctx
        )

        # Initialise workflow state (REQ-006/Phase 0): without this,
        # delete()'s workflow.services.outdate() call has no WorkflowItemState
        # to transition and raises WorkflowItemState.DoesNotExist.
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[gt.id],
                item_type="GlossaryTerm",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init
            logger.warning(
                "GlossaryService: workflow init failed for term=%s; workflow "
                "state will self-heal on outdate()",
                gt.id,
                exc_info=True,
            )

        # Plan A, T-A2-4: index hook (outbox row in this same transaction).
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.GLOSSARY_TERM_CREATED,
                entity_id=gt.id,
                workspace_id=workspace_id,
                payload={"term": gt.term},
            )
        )

        note_write(ctx, gt, "GlossaryTerm", {}, chosen_names({"term": term, "definition": definition, "synonyms": synonyms, "abbreviation": abbreviation, "custom_fields": custom_fields}))
        dto = GlossaryTermDTO.from_orm(gt)
        track_reload(dto)
        return dto

    @atomic_transaction
    @rule_write()
    def update(
        self,
        ctx: AuthContext,
        term_id: UUID,
        term: str | None = None,
        definition: str | None = None,
        synonyms: list | None = None,
        abbreviation: str | None = None,
        expected_version: int | None = None,
        custom_fields: object = _UNSET,
    ) -> GlossaryTermDTO:
        """Update a GlossaryTerm (REQ-L1-044).

        Args:
            term: New label for the term. #82: PATCH previously silently
                dropped this field, so a term's label could only ever be set
                at creation time (POST) — inconsistent with every other
                artifact type where the title/label is PATCH-able.
            definition: New narrative definition.
            synonyms: New synonym list.
            abbreviation: New abbreviation.
            expected_version: Caller's last-seen ``version``. When supplied and
                stale, the update is refused with ``OptimisticLockError`` (409)
                instead of overwriting a concurrent edit. Omitting it keeps the
                previous last-writer-wins behaviour.
            custom_fields: REQ-L2-AS-037 extended attributes. ``_UNSET`` leaves
                the stored map untouched; ``{}`` clears it.

        Raises:
            OptimisticLockError: *expected_version* does not match the stored one.
        """
        # #1716: `GlossaryService.update` is the method that breaks the
        # `update_*` naming convention, so the guard list names it explicitly.
        # Tenant context is armed first because this service never did — its
        # load below and the item-level lookup are both tenant-scoped.
        self._set_tenant_context(ctx)

        gt = lock_for_version_check(
            GlossaryTerm.objects.filter(id=term_id), expected_version
        ).first()
        if not gt:
            raise NotFoundError(f"GlossaryTerm {term_id} not found.")
        assert_expected_version(gt, expected_version, entity_type="GlossaryTerm")

        self._assert_item_write_permission(
            ctx, gt.artifact_id, workspace_id=gt.workspace_id
        )

        _attributes_before = attribute_values(gt)
        changed = False
        if term is not None and term != gt.term:
            if (
                GlossaryTerm.objects.filter(
                    workspace_id=gt.workspace_id, term=term
                )
                .exclude(id=gt.id)
                .exists()
            ):
                raise ValidationError(
                    f"Glossary term '{term}' already exists in this workspace."
                )
            gt.term = term
            changed = True
        if definition is not None and definition != gt.definition:
            gt.definition = definition
            changed = True
        if synonyms is not None and synonyms != gt.synonyms:
            gt.synonyms = synonyms
            changed = True
        if abbreviation is not None and abbreviation != gt.abbreviation:
            gt.abbreviation = abbreviation
            changed = True

        custom_fields_changed = False
        if custom_fields is not _UNSET:
            ensure_artifact(
                gt, artifact_type="GlossaryTerm", workspace_id=gt.workspace_id
            )
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            if cleaned_custom_fields != (gt.artifact.custom_fields or {}):
                gt.artifact.custom_fields = cleaned_custom_fields
                gt.artifact.save(update_fields=["custom_fields", "modified_at"])
                custom_fields_changed = True

        if not changed and not custom_fields_changed:
            return GlossaryTermDTO.from_orm(gt)

        # Update version and save
        gt.version = F("version") + 1
        gt.modified_by_id = ctx.user_id
        gt.save(update_fields=["term", "definition", "synonyms", "abbreviation", "version", "modified_at", "modified_by"])
        gt.refresh_from_db(fields=["version"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): guarded by the
        # ``if not changed: return`` above, so this only runs for a real
        # content write. ``ensure_artifact`` is idempotent and returns
        # immediately when the backing already exists — it is called here so a
        # pre-Phase-3 term (created before the backing Artifact was written at
        # create time) starts its history instead of being silently skipped.
        # update() takes no change_reason.
        ensure_artifact(gt, artifact_type="GlossaryTerm", workspace_id=gt.workspace_id)
        ArtifactVersionService().record(
            gt.artifact_id, snapshot_fields(gt, "GlossaryTerm"), ctx
        )

        # Plan A, T-A2-4: index hook. Reached only after the early return above,
        # so a no-op PATCH emits no event.
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.GLOSSARY_TERM_UPDATED,
                entity_id=gt.id,
                workspace_id=gt.workspace_id,
                payload={"term": gt.term, "version": gt.version},
            )
        )

        note_write(ctx, gt, "GlossaryTerm", _attributes_before, updated_names(
            {"term": term, "definition": definition, "synonyms": synonyms, "abbreviation": abbreviation},
            custom_fields=custom_fields,
        ))
        dto = GlossaryTermDTO.from_orm(gt)
        track_reload(dto)
        return dto

    @atomic_transaction
    def delete(
        self, ctx: AuthContext, term_id: UUID, change_reason: str = ""
    ) -> None:
        """Soft-delete GlossaryTerm by routing it through the workflow engine
        (``status`` becomes "outdated", REQ-006).

        Physical deletion is intentionally avoided for end-user operations.
        The term remains in the database for audit purposes.
        Hard-delete is available only via the Django admin panel.
        """
        # #1716: same item-level gate as update — delete must not bypass it.
        # Tenant context first: the load below and the item lookup are
        # tenant-scoped.
        self._set_tenant_context(ctx)

        gt = GlossaryTerm.objects.filter(id=term_id).first()
        if not gt:
            raise NotFoundError(f"GlossaryTerm {term_id} not found.")
        self._assert_item_write_permission(
            ctx, gt.artifact_id, workspace_id=gt.workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of writing lifecycle_status directly.
        before_delete(ctx, gt.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=gt.id,
            item_type="GlossaryTerm",
            workspace_id=gt.workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via glossary.delete",
        )

        # #1483: the delete path had no AuditEntry at all, so the caller's
        # change_reason had nowhere to land (REQ-L2-AS-019).
        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="GlossaryTerm",
            entity_id=term_id,
            change_reason=change_reason,
        )

        # Plan A, T-A2-4: index hook. Soft delete leaves the row in place, so
        # the point is removed by the projector, not by the row disappearing.
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.GLOSSARY_TERM_DELETED,
                entity_id=gt.id,
                workspace_id=gt.workspace_id,
                payload={"term": gt.term},
            )
        )
