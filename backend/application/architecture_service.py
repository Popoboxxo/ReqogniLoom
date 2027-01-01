"""
COMP-AS-003 ArchitectureService — ArchitectureElement CRUD with versioning.

leaf_id : COMP-AS-003
req_id  : REQ-L2-AS-004 (ArchitectureElement CRUD with Versioning)

Manages ArchitectureElement entities with:
  - Automatic version increment on each update
  - Optimistic locking (OptimisticLockError on stale version)
  - Cascade TraceLink deletion on delete

Interfaces consumed:
  IF-AS-INT-004     TraceLinkService.cascade_delete_trace_links (on delete)
  IF-AS-INT-010     DomainEventBus → ArchitectureElementCreated/Updated/Deleted
  IF-AS-EXT-OUT-007 persistence.models.ArchitectureElement (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-003_ArchitectureService/
      L3_COMP-AS-003_ArchitectureService_Architecture.md
"""
from __future__ import annotations

import logging
from uuid import UUID

from django.db.models import F, Q

from application.artifact_service import _clean_custom_fields
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import NotFoundError, OptimisticLockError, ServiceBase, ValidationError
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox
from application.optimistic_lock import assert_expected_version
from application.validators import ArchitectureElementInvariantValidator
from auth_tenancy.context import AuthContext
from persistence.models import (
    ArchitectureElement,
    Artifact,
    ElementType,
    Tenant,
    Workspace,
    derive_architecture_role,
)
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
)



logger = logging.getLogger(__name__)

# Sentinel distinguishing "parameter omitted" from "set parent to None (root)"


class ArchitectureService(ServiceBase):
    """COMP-AS-003 — ArchitectureElement lifecycle management."""

    # Built-in element types — used as defaults/suggestions only. REQ-006
    # (D5): element_type is a free-vocabulary field; this set no longer
    # restricts which values may be stored.
    VALID_ELEMENT_TYPES = frozenset(ElementType.values)

    def __init__(self, trace_link_service=None) -> None:
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- helpers ----------

    @staticmethod
    def _validate_element_type(element_type: str) -> str:
        """Normalize *element_type* to a lowercase, trimmed string.

        REQ-006 (D5): element_type is a free-vocabulary field — any
        workspace-defined type is accepted (e.g. ``"actor"``,
        ``"boundary"``), not just the built-in ElementType enum values.
        Falls back to the default COMPONENT type when blank.
        """
        normalized = (element_type or "").strip().lower()
        return normalized or ElementType.COMPONENT

    @staticmethod
    def _parent_artifact_id(parent_element_id: UUID | None) -> UUID | None:
        """Map an ArchitectureElement parent id to its backing Artifact id.

        Issue #366: ``ArchitectureElement.parent`` and ``Artifact.parent`` are
        two representations of the same hierarchy, but live in different id
        spaces. Only the former was ever populated, so the recursive-CTE tree
        queries over ``pl_artifact.parent_id`` (``ArtifactService.get_tree``,
        document-scope baselines) saw a forest of roots instead of the real
        decomposition tree.

        Returns ``None`` for a root element and for an unresolvable parent —
        the latter is already rejected by the I3 invariant check / the
        ArchitectureElement FK constraint, which stay the single source of the
        error message.
        """
        if parent_element_id is None:
            return None
        return (
            ArchitectureElement.objects.filter(id=parent_element_id)
            .values_list("artifact_id", flat=True)
            .first()
        )

    # ---------- CRUD (REQ-L2-AS-004) ----------

    @atomic_transaction
    @rule_write()
    def create_architecture_element(
        self,
        workspace_id: UUID,
        title: str,
        ctx: AuthContext,
        description: str = "",
        element_type: str = ElementType.COMPONENT,
        parent_id: UUID | None = None,
        asil_level: str | None = None,
        make_or_buy: str | None = None,
        uid: str | None = None,
        custom_fields: dict | None = None,
    ) -> ArchitectureElement:
        """Create an ArchitectureElement with initial version=1.

        REQ-L2-AS-004 acceptance: create → version=1, initial WorkflowState.
        REQ-L3-RF004-004: Accepts ASIL level and Make-or-Buy decision.
        REQ-L2-RF-025 AC3: Accepts uid for stable identification.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        # Validate element_type against enum (rejects "banane" etc.)
        element_type = self._validate_element_type(element_type)

        # Tenant and Workspace are imported at module level to allow test mocking.
        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        # REQ-L1-044 + SysEng 2.0 §1.2 (I5): hierarchy invariants, rigor-gated via
        # workspace preset. For a child (parent_id set) I1/I3 apply; for a root
        # (parent_id is None) I5 rejects a second root in the same workspace. The
        # validator is therefore invoked for every create, not only for children.
        # I3 also rejects cross-workspace parents (400 instead of 404 for a
        # dangling parent_id).
        # Runs before the Artifact row is written so a rejected parent leaves no
        # trace at all (previously the backing Artifact was created first).
        validator = ArchitectureElementInvariantValidator.for_workspace(workspace_id)
        validator.validate_parent_assignment(
            parent_id=parent_id, workspace_id=workspace_id
        )

        # Issue #366: mirror the element hierarchy onto the backing Artifact
        # tree. ``parent_id`` is an ArchitectureElement primary key, while
        # ``Artifact.parent`` points at another *Artifact* — two disjoint id
        # spaces. Leaving Artifact.parent NULL made artifact.get_tree (a
        # recursive CTE over pl_artifact.parent_id) report every architecture
        # element as a childless root.
        from application.artifact_service import append_sort_key

        artifact_parent_id = self._parent_artifact_id(parent_id)
        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="ArchitectureElement",
            parent_id=artifact_parent_id,
            custom_fields=_clean_custom_fields(custom_fields),
            sort_key=append_sort_key(
                workspace_id, artifact_parent_id, "ArchitectureElement"
            ),
        )

        arch_el = ArchitectureElement.objects.create(
            tenant=tenant,
            artifact=artifact,
            # G1.3/#1402: denormalized workspace back-reference — a NULL here
            # would silently exempt the row from
            # uq_architecture_element_workspace_uid.
            workspace=workspace,
            title=title,
            description=description,
            element_type=element_type,
            parent_id=parent_id,
            version=1,
            asil_level=asil_level,
            make_or_buy=make_or_buy,
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid("ArchitectureElement", workspace_id),
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_architecture_element takes no change_reason.
        ArtifactVersionService().record(
            arch_el.artifact_id,
            snapshot_fields(arch_el, "ArchitectureElement"),
            ctx,
        )

        # Initialise workflow state
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[arch_el.id],
                item_type="ArchitectureElement",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug(
                "ArchitectureService: workflow init skipped for arch_el=%s", arch_el.id
            )

        self._audit(ctx=ctx, operation="create", entity_type="ArchitectureElement", entity_id=arch_el.id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ARCHITECTURE_ELEMENT_CREATED,
                entity_id=arch_el.id,
                workspace_id=workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"title": title, "element_type": element_type, "artifact_id": str(artifact.id)},
            )
        )
        note_write(ctx, arch_el, "ArchitectureElement", {}, chosen_names({"title": title, "description": description, "element_type": element_type, "parent_id": parent_id, "asil_level": asil_level, "make_or_buy": make_or_buy, "uid": uid, "custom_fields": custom_fields}, element_type=ElementType.COMPONENT))
        try:
            from application.memory_capture import capture_decision
            capture_decision(
                ctx,
                workspace_id=workspace_id,
                artifact_id=arch_el.artifact_id,
                artifact_type="ArchitectureElement",
                action="created",
                title=title,
                status=str(getattr(arch_el, "status", "")),
            )
        except Exception:  # noqa: BLE001
            pass
        return arch_el

    @atomic_transaction
    @rule_write()
    def update_architecture_element(
        self,
        arch_el_id: UUID,
        ctx: AuthContext,
        expected_version: int | None = None,
        title: str | None = None,
        description: str | None = None,
        element_type: str | None = None,
        parent_id: object = _UNSET,
        asil_level: str | None = _UNSET,
        make_or_buy: str | None = _UNSET,
        uid: str | None = _UNSET,
        custom_fields: object = _UNSET,
    ) -> ArchitectureElement:
        """Update an ArchitectureElement with optimistic locking.

        REQ-L2-AS-004: version incremented on every update; stale
        expected_version → OptimisticLockError.  When *expected_version* is
        omitted, no optimistic lock check is performed (backwards-compatible
        path for callers that do not track versions).

        REQ-L1-044: when *parent_id* is provided (UUID or None to detach),
        the hierarchy invariants I1-I3 are enforced according to the
        workspace's rigor preset before the new parent is persisted.

        REQ-L3-RF004-004: Accepts ASIL level and Make-or-Buy decision.
        REQ-L2-RF-025 AC3: Accepts uid for stable identification.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        arch_el = ArchitectureElement.objects.select_related("artifact").filter(
            id=arch_el_id
        ).first()
        if arch_el is None:
            raise NotFoundError(f"ArchitectureElement {arch_el_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, arch_el.artifact_id, workspace_id=arch_el.artifact.workspace_id
        )

        # Optimistic lock check (REQ-L2-AS-004). No ``lock_for_version_check``
        # here, unlike the other versioned services: this method persists via a
        # compare-and-swap ``UPDATE ... WHERE version = <current>`` below whose
        # row count is checked, so a concurrent writer is caught at write time
        # without holding a row lock. The services that persist via a full-row
        # ``save()`` have no such guard and must lock the row instead.
        assert_expected_version(
            arch_el, expected_version, entity_type="ArchitectureElement"
        )

        _attributes_before = attribute_values(arch_el)
        changed_fields: dict = {}
        if title is not None:
            arch_el.title = title
            changed_fields["title"] = title
        if description is not None:
            arch_el.description = description
            changed_fields["description"] = description
        if element_type is not None:
            arch_el.element_type = self._validate_element_type(element_type)
            changed_fields["element_type"] = arch_el.element_type
        if asil_level is not _UNSET:
            arch_el.asil_level = asil_level
            changed_fields["asil_level"] = asil_level
        if make_or_buy is not _UNSET:
            arch_el.make_or_buy = make_or_buy
            changed_fields["make_or_buy"] = make_or_buy
        if uid is not _UNSET:
            arch_el.uid = uid
            changed_fields["uid"] = uid

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, not on the
        # ArchitectureElement row — persist it separately from changed_fields.
        if custom_fields is not _UNSET:
            arch_el.artifact.custom_fields = _clean_custom_fields(custom_fields)
            arch_el.artifact.save(update_fields=["custom_fields", "modified_at"])

        # #1660: defence in depth — the invariant validator below rejects a
        # self-parent on every tier, but the service must not rely on a single
        # call site for an invariant whose violation corrupts the tree.
        if (
            parent_id is not _UNSET
            and parent_id is not None
            and str(parent_id) == str(arch_el_id)
        ):
            raise ValidationError(
                f"ArchitectureElement {arch_el_id} cannot be its own parent"
            )

        # REQ-L1-044 + SysEng 2.0 §1.2 (I5): invariant checks before re-parenting.
        # Runs for any explicit parent_id change, including detaching to root
        # (parent_id=None) so I5 rejects creating a second root. The element
        # itself is excluded from the I5 root scan via element_id, so re-saving
        # the existing root as root stays valid.
        if parent_id is not _UNSET:
            workspace_id = arch_el.artifact.workspace_id
            validator = ArchitectureElementInvariantValidator.for_workspace(
                workspace_id
            )
            validator.validate_parent_assignment(
                parent_id=parent_id,
                element=arch_el,
                element_id=arch_el_id,
                workspace_id=workspace_id,
            )
            arch_el.parent_id = parent_id
            changed_fields["parent_id"] = parent_id
            # Issue #366: keep the backing Artifact tree in sync with the
            # element tree, otherwise a re-parented element keeps reporting
            # its old position through artifact.get_tree.
            new_artifact_parent_id = self._parent_artifact_id(parent_id)
            if arch_el.artifact.parent_id != new_artifact_parent_id:
                arch_el.artifact.parent_id = new_artifact_parent_id
                arch_el.artifact.save(update_fields=["parent", "modified_at"])

        # Atomic version increment + field persistence — guarded by
        # expected_version when provided.  Changed fields are written in the
        # same UPDATE (fix: they were previously assigned in memory only).
        #
        # Code review finding: this compare-and-swap UPDATE's row count was
        # previously discarded. When another request modified (and thus
        # version-bumped) this row between our read above and this UPDATE,
        # filter(id=..., version=current_version) legitimately matches zero
        # rows — Django's .update() returns 0 and raises nothing on its own.
        # Silently continuing meant changed_fields were dropped with no
        # error, and the caller's own edits (already merged onto the
        # in-memory arch_el above) were reported back as if persisted,
        # while refresh_from_db(["version"]) only reloaded the *other*
        # request's version number. This is exactly the class of bug
        # optimistic locking exists to prevent, on the REST API's normal
        # (expected_version-omitted) path specifically.
        current_version = expected_version if expected_version is not None else arch_el.version
        updated_count = ArchitectureElement.objects.filter(
            id=arch_el_id, version=current_version
        ).update(version=F("version") + 1, **changed_fields)
        if updated_count == 0:
            raise OptimisticLockError(
                f"Concurrent modification detected: ArchitectureElement "
                f"{arch_el_id} was changed by another request between read "
                f"and write (expected version {current_version})."
            )
        arch_el.refresh_from_db(fields=["version"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded after the
        # compare-and-swap UPDATE, which is this service's version-bump gate.
        # Unlike its sibling services it bumps unconditionally, so the revision
        # follows that same (pre-existing) semantics. update_architecture_element
        # takes no change_reason.
        ArtifactVersionService().record(
            arch_el.artifact_id,
            snapshot_fields(arch_el, "ArchitectureElement"),
            ctx,
        )

        self._audit(ctx=ctx, operation="update", entity_type="ArchitectureElement", entity_id=arch_el_id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ARCHITECTURE_ELEMENT_UPDATED,
                entity_id=arch_el_id,
                workspace_id=arch_el.artifact.workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"artifact_id": str(arch_el.artifact_id)},
            )
        )
        note_write(ctx, arch_el, "ArchitectureElement", _attributes_before, updated_names(
            {"title": title, "description": description, "element_type": element_type},
            asil_level=asil_level,
            make_or_buy=make_or_buy,
            uid=uid,
            parent_id=parent_id,
            custom_fields=custom_fields,
        ))
        try:
            from application.memory_capture import capture_decision
            capture_decision(
                ctx,
                workspace_id=arch_el.artifact.workspace_id,
                artifact_id=arch_el.artifact_id,
                artifact_type="ArchitectureElement",
                action="updated",
                title=getattr(arch_el, "title", ""),
                status=str(getattr(arch_el, "status", "")),
            )
        except Exception:  # noqa: BLE001
            pass
        return arch_el

    @atomic_transaction
    def delete_architecture_element(
        self, arch_el_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete ArchitectureElement by setting lifecycle_status to 'deleted' (REQ-006).

        Physical deletion is intentionally avoided for end-user operations.
        The element and its TraceLinks remain in the database for audit purposes.
        Hard-delete is available only via the Django admin panel.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        arch_el = ArchitectureElement.objects.select_related("artifact").filter(
            id=arch_el_id
        ).first()
        if arch_el is None:
            raise NotFoundError(f"ArchitectureElement {arch_el_id} not found")

        workspace_id = arch_el.artifact.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, arch_el.artifact_id, workspace_id=workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of writing lifecycle_status directly.
        before_delete(ctx, arch_el.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=arch_el.id,
            item_type="ArchitectureElement",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via architecture.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="ArchitectureElement",
            entity_id=arch_el_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ARCHITECTURE_ELEMENT_DELETED,
                entity_id=arch_el_id,
                workspace_id=workspace_id,
            )
        )

    def get_architecture_element(
        self, arch_el_id: UUID, ctx: AuthContext, *, include_deleted: bool = False
    ) -> ArchitectureElement:
        """Fetch a single ArchitectureElement.

        #1381: detail reads follow the system-wide soft-delete contract —
        ``DELETE`` 204, then ``GET`` 200 with ``status="outdated"`` — matching
        every other artifact type. ``list_architecture_elements()`` still hides
        outdated elements by default; only the detail read is reachable so a
        client can tell "gone" (404) from "soft-deleted" and restore it.

        ``include_deleted`` is kept for callers that ask for the row regardless
        of its lifecycle state; it no longer turns a soft-deleted element into a
        404. The serializer/status projection reports ``"outdated"``.
        Note: ``include_deleted`` has no effect on detail reads (#1381).
        """
        self._set_tenant_context(ctx)
        arch_el = ArchitectureElement.objects.select_related("artifact").filter(
            id=arch_el_id
        ).first()
        if arch_el is None:
            raise NotFoundError(f"ArchitectureElement {arch_el_id} not found")
        self._assert_item_read_permission(
            ctx,
            arch_el.artifact_id,
            workspace_id=arch_el.artifact.workspace_id,
        )
        return arch_el

    def list_architecture_elements(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        search: str | None = None,
        status: str | None = None,
    ) -> list[ArchitectureElement]:
        """Return ArchitectureElements in *workspace_id*.

        REQ-006: Excludes soft-deleted elements (``Artifact.lifecycle_status ==
        "outdated"``) by default. Pass ``include_deleted=True`` for admin/audit access.

        Issue #267 (same root cause as RequirementService.list_requirements):
        ``search`` case-insensitively filters on title/description/uid, applied
        in the queryset (``icontains``, bound parameters) like
        ``RequirementService.list_requirements`` does.

        Issue #2225: ``status`` filters by the element's *workflow* state
        (``draft``/``in_review``/``approved``/``released``/``deprecated``),
        mirroring ``RequirementService.list_requirements`` and
        ``TestService.list_test_cases``. ArchitectureElement has no
        denormalized ``status`` column — the state lives only in
        ``WorkflowItemState`` — so it is resolved through
        :mod:`workflow.state_reader` as a SQL subquery
        (``projected_state_q``), with the same initial-state fallback the
        TestCase list uses for rows without a state row. The soft-delete axis
        stays separate: ``status="outdated"`` keeps its universal meaning
        (list only soft-deleted elements) and ``include_deleted`` remains the
        visibility switch, exactly as on every other list endpoint.

        AUD-003: both filters run inside the queryset instead of
        materialising the workspace and filtering the Python list. Ordering
        stays applied before the ViewSet paginates the returned list.
        """
        self._set_tenant_context(ctx)
        # #1398: the REST DTO builder (``_arch_to_dict``) reads the backing
        # Artifact (workspace_id, custom_fields) *and* the Artifact-level
        # owner/reporter system fields via ``artifact_system_fields()``, so all
        # three relations are eager loaded here — mirroring
        # ``requirement_service.list_requirements``. Without the owner/reporter
        # joins each row paid its own query.
        qs = ArchitectureElement.objects.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).filter(
            artifact__workspace_id=workspace_id
        )
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        # G-L16 / E2.9 / #2225: ``?status=outdated`` implies
        # ``include_deleted`` — otherwise the default exclusion below would drop
        # exactly the rows the caller asked for.
        if not include_deleted and status != "outdated":
            # Phase 0/Phase 4: delete_architecture_element() routes soft-delete
            # through workflow.services.outdate(), which flips the single
            # soft-delete flag ``Artifact.lifecycle_status`` to "outdated"
            # (Decision D-3). ``outdated_item_ids()`` is the documented seam
            # for "is it soft-deleted?" and reads that flag, so filter there
            # rather than through WorkflowItemState.current_state.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(id__in=outdated_item_ids("ArchitectureElement"))
        if status:
            # Every value is a workflow state (or the universal "outdated"
            # soft-delete marker). Resolved through the engine as a SQL
            # subquery: ArchitectureElement never had a status column, and a
            # row with no WorkflowItemState falls back to the preset initial
            # state, the same convention ``list_test_cases``/
            # ``list_requirements`` use. AUD-003: the previous form
            # materialised every id and compared states in Python.
            from workflow import state_reader

            qs = qs.filter(
                state_reader.projected_state_q(
                    "ArchitectureElement", status, tenant_id=ctx.tenant_id
                )
            )
        if search:
            # Issue #267: same queryset form as list_requirements.
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # #1390: order *before* materialising. ``list_architecture_elements``
        # hands a Python list to the paginating ViewSet, so DRF slices an
        # in-memory sequence — its ``UnorderedObjectListWarning`` cannot fire
        # and an unordered row order would silently make LIMIT/OFFSET windows
        # (the paginator's slicing) overlap or skip rows. ``created_at`` is not
        # unique, so the primary key is the tie-breaker.
        # P1: follow the persistent fractional sibling order; NULL keys sort
        # last, then by creation (the former deterministic order).
        qs = qs.order_by(
            F("artifact__sort_key").asc(nulls_last=True), "created_at", "id"
        )
        elements = list(qs)
        # REQ-L2-RA-013 / REQ-070: eliminate N+1 on tree depth. The ``level``
        # property recurses into the DB (one query per ancestor per element)
        # unless ``_level_annotated`` is pre-set. Compute all levels in a single
        # in-memory pass over the already-fetched set instead.
        self._annotate_levels(elements)
        # SysEng 2.0 §1.2: derive the structural role (system/subsystem/component)
        # from tree position in the same single-pass fashion (no per-element
        # children query).
        self._annotate_roles(elements)
        return elements

    @staticmethod
    def _annotate_levels(elements: list[ArchitectureElement]) -> None:
        """Set ``_level_annotated`` on each element via a single in-memory pass.

        REQ-070: The ArchitectureElement.level property otherwise recurses into
        the database (get_level) once per ancestor, producing N+1 queries when a
        list of elements is serialized. Since the whole workspace set is already
        loaded, tree depth can be derived without any extra query.

        Elements whose parent is not part of ``elements`` (e.g. a soft-deleted
        ancestor filtered out of the queryset) fall back to the recursive
        property so the reported depth stays correct.
        """
        parent_by_id = {el.id: el.parent_id for el in elements}
        level_cache: dict[UUID, int] = {}

        def resolve(el_id: UUID) -> int | None:
            depth = 0
            current: UUID | None = el_id
            seen: set[UUID] = set()
            while current is not None:
                if current in level_cache:
                    return depth + level_cache[current]
                if current not in parent_by_id or current in seen:
                    # Parent outside the loaded set or a cycle: cannot resolve
                    # purely in memory — signal fallback.
                    return None
                seen.add(current)
                parent = parent_by_id[current]
                if parent is None:
                    return depth
                depth += 1
                current = parent
            return depth

        for el in elements:
            resolved = resolve(el.id)
            if resolved is None:
                # Fallback: let the property compute it (recursive, rare path).
                resolved = el.get_level()
            level_cache[el.id] = resolved
            el._level_annotated = resolved

    @staticmethod
    def _annotate_roles(elements: list[ArchitectureElement]) -> None:
        """Set ``_role_annotated`` on each element via a single in-memory pass.

        SysEng 2.0 §1.2: the structural role is derived from tree position, not
        read from the stored ``element_type``. Root (no parent) → 'system',
        inner node (appears as some element's parent) → 'subsystem', leaf →
        'component'. Root precedence over leaf is handled by
        ``derive_architecture_role``.

        The children check is resolved purely from the loaded set: any id that
        appears as another element's ``parent_id`` has children. This mirrors
        ``_annotate_levels`` and avoids one EXISTS query per element. When
        ``list_architecture_elements`` excludes soft-deleted elements (the
        default), their parents correctly collapse to leaves.
        """
        parent_ids_with_children = {
            el.parent_id for el in elements if el.parent_id is not None
        }
        for el in elements:
            el._role_annotated = derive_architecture_role(
                has_parent=el.parent_id is not None,
                has_children=el.id in parent_ids_with_children,
            )


__all__ = ["ArchitectureService"]
