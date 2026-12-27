"""
COMP-AS-001 ArtifactService — Artifact hierarchy CRUD and cycle detection.

leaf_id : COMP-AS-001
req_id  : REQ-L2-AS-001 (Cycle Detection), REQ-L2-AS-002 (Tree Query)

Manages Artifact entities (the root of the polymorphic hierarchy).
Provides cycle detection (DFS, REQ-L3-AS001-001) and recursive tree queries
via PostgreSQL Recursive CTE (ADR-L3-AS001-02).

Interfaces consumed:
  IF-AS-INT-001     TraceLinkService.cascade_delete_trace_links (on delete)
  IF-AS-EXT-OUT-007 persistence.models.Artifact (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-001_ArtifactService/
      L3_COMP-AS-001_ArtifactService_Architecture.md

ADR-L3-AS001-01: DFS cycle detection before persist.
ADR-L3-AS001-02: Recursive CTE for tree query (no N+1).
ADR-L3-AS001-03: Cascade-delete via TraceLinkService.

TODO (hierarchy consolidation): Artifact.parent (persistence/models.py) is
deprecated in favor of 'derives-from' TraceLinks as the single source of
truth for hierarchy. RequirementService/StakeholderNeedService/AdrService/...
never populate it. This service's parent-based cycle detection / tree query
still work but operate on a parallel, generally-unpopulated mechanism —
callers should prefer TraceLinkService for hierarchy going forward.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from django.db import connection, transaction
from django.db.models import F

from auth_tenancy.context import AuthContext

# Backward-compat alias used by tests that patch 'application.artifact_service.TenantContext'
TenantContext = AuthContext

from application.artifact_version_service import refresh_head_revision
from application.reaction_rules.writes import (
    attribute_values,
    before_delete,
    note_write,
    rule_write,
    sent_names,
)
from application.base import NotFoundError, ServiceBase, ValidationError
from application.event_bus import DomainEvent
from application.models import DomainEventOutbox
from persistence.custom_fields import coerce_custom_fields
from persistence.models import Artifact, Tenant, Workspace
from persistence.sort_keys import key_between, rebalance_keys
from persistence.tenancy import TenantContextNotSetError
from persistence.transactions import atomic_transaction
from traceability.audit.hierarchy import recompute_requirement_levels

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET



logger = logging.getLogger(__name__)

# Sentinel distinguishing "parameter omitted" from "clear custom_fields to {}".
#: Public alias for transport adapters (REST/MCP) that must pass the same
#: sentinel object through for "after_id omitted".
UNSET = _UNSET

#: Datenmodell-Konsolidierung Phase 1: status is no longer denormalized onto
#: the entity row. WorkflowItemState is the only store; read it through
#: ``workflow.services.outdated_item_ids`` / ``workflow.state_reader``.

#: Artifact types that participate in persistent sibling ordering (P1). Every
#: other type keeps ``sort_key = NULL`` and keeps sorting by ``created_at, id``.
_ORDERED_ARTIFACT_TYPES = frozenset({"Requirement", "ArchitectureElement"})


def _parent_id_error(message: str) -> ValidationError:
    """A ``ValidationError`` naming ``parent_id`` as the offending field (#2294).

    ``_service_error_response`` forwards a mapped exception's ``details`` into
    the error envelope, so a REST caller sees the same
    ``details: [{"field": "parent_id", "errors": [...]}]`` shape the serializer
    emits for an invalid field. Set on the instance because the domain
    exceptions are deliberately marker classes with no behaviour (see
    ``persistence/errors.py``); ``InterviewProtocolError`` attaches its
    ``details`` the same way.

    Lives here (not in ``application.base``) on purpose: ``parent_id`` is an
    ``Artifact`` column, every writer of it is a service, and this fix's blast
    radius stays inside the two write services —
    ``RequirementService`` imports it exactly like the other private
    ArtifactService helpers it already reuses (``_clean_custom_fields``,
    ``_recompute_derived_levels``).
    """
    error = ValidationError(message)
    error.details = [{"field": "parent_id", "errors": [message]}]
    return error


def _sibling_queryset(workspace_id: UUID, parent_id: UUID | None, artifact_type: str):
    """Sibling block of one ``(workspace, parent, type)`` group.

    Roots (``parent_id is None``) are grouped per ``(workspace, artifact_type)``
    so the two trees never share a root block.
    """
    qs = Artifact.unscoped.filter(
        workspace_id=workspace_id, artifact_type=artifact_type
    )
    if parent_id is None:
        return qs.filter(parent_id__isnull=True)
    return qs.filter(parent_id=parent_id)


def ensure_sibling_keys(
    workspace_id: UUID, parent_id: UUID | None, artifact_type: str
) -> list[tuple[UUID, str]]:
    """Return the ordered ``(artifact_id, sort_key)`` block, building keys if needed.

    New rows normally always carry a key; this repairs legacy rows (or a block
    whose keys are missing/duplicated/non-monotonic) by one ``rebalance_keys``
    pass. Called under the parent-row lock from :meth:`ArtifactService.move`.
    """
    rows = list(
        _sibling_queryset(workspace_id, parent_id, artifact_type)
        .order_by("sort_key", "created_at", "id")
        .values_list("id", "sort_key")
    )
    keys = [key for _, key in rows]
    if all(key is not None for key in keys) and keys == sorted(keys) and len(set(keys)) == len(keys):
        return [(artifact_id, key) for artifact_id, key in rows]

    rebuilt = rebalance_keys(len(rows))
    for (artifact_id, _), new_key in zip(rows, rebuilt, strict=True):
        Artifact.unscoped.filter(id=artifact_id).update(sort_key=new_key)
    return list(zip((artifact_id for artifact_id, _ in rows), rebuilt, strict=True))


def append_sort_key(
    workspace_id: UUID, parent_id: UUID | None, artifact_type: str
) -> str | None:
    """Key that appends a new artifact at the end of its sibling block."""
    if artifact_type not in _ORDERED_ARTIFACT_TYPES:
        return None
    block = ensure_sibling_keys(workspace_id, parent_id, artifact_type)
    if not block:
        return key_between(None, None)
    last_key = block[-1][1]
    try:
        return key_between(last_key, None)
    except ValueError:
        rebuilt = rebalance_keys(len(block))
        for (row_id, _old), fresh in zip(block, rebuilt, strict=True):
            Artifact.unscoped.filter(id=row_id).update(sort_key=fresh)
        return key_between(rebuilt[-1], None)


def assign_sort_keys_in_order(artifacts: list[Artifact]) -> None:
    """Write sequential keys to *artifacts*, preserving their list order.

    Used by importers: the caller hands the artifacts in source order, grouped
    by sibling block internally. Non-ordered types are ignored. Existing
    siblings that are not part of *artifacts* keep their position; the imported
    block is appended after them.
    """
    groups: dict[tuple[UUID, UUID | None, str], list[Artifact]] = {}
    for artifact in artifacts:
        if artifact.artifact_type not in _ORDERED_ARTIFACT_TYPES:
            continue
        key = (artifact.workspace_id, artifact.parent_id, artifact.artifact_type)
        groups.setdefault(key, []).append(artifact)

    for (workspace_id, parent_id, artifact_type), members in groups.items():
        member_ids = [member.id for member in members]
        last_key = (
            _sibling_queryset(workspace_id, parent_id, artifact_type)
            .exclude(id__in=member_ids)
            .exclude(sort_key__isnull=True)
            .order_by("-sort_key")
            .values_list("sort_key", flat=True)
            .first()
        )
        for member in members:
            new_key = key_between(last_key, None)
            Artifact.unscoped.filter(id=member.id).update(sort_key=new_key)
            member.sort_key = new_key
            last_key = new_key


def _clean_custom_fields(value: object) -> dict:
    """Validate + normalize custom_fields at the service boundary (REQ-L2-AS-037).

    Defense in depth: the REST serializer validates first, but the service is
    the single write entry point (ADR-01) and may be called by MCP/import too.
    Raises :class:`application.base.ValidationError` on invalid input.
    """
    from django.core.exceptions import ValidationError as DjangoValidationError

    from persistence.custom_fields import validate_custom_fields

    try:
        return validate_custom_fields(value)
    except DjangoValidationError as exc:
        raise ValidationError(exc.messages[0] if exc.messages else str(exc))


def clean_free_text_field(value: str | None, field_name: str) -> str | None:
    """Reject HTML markup / script URIs in a single free-text field (#269, #709).

    Defense in depth, same shape as :func:`_clean_custom_fields`: the REST
    serializer's ``SanitizedCharField`` plus ``FreeTextSanitizationMixin``
    already reject this at the REST boundary (GitHub #269), but that guard
    lives in ``rest_api`` and only fires for requests that go through a DRF
    ViewSet. The service is the single write entry point (ADR-01); MCP tools
    (e.g. ``requirement.create``) call it directly and never touch the DRF
    layer, so without this check a ``<script>`` payload sent over MCP was
    persisted verbatim (#709 regression).

    ``None`` passes through unchanged (mirrors the "field not provided" idiom
    used by ``update_*`` methods across this module — callers gate the
    assignment on ``is not None``, not this helper).

    Raises:
        application.base.ValidationError: if *value* contains HTML markup or
            a script-capable URI scheme.
    """
    if value is None:
        return None

    from persistence.free_text import find_free_text_violation

    violation = find_free_text_violation(value)
    if violation is not None:
        raise ValidationError(f"{field_name} {violation}")
    return value


# ---------------------------------------------------------------------------
# Version-bump gating (#269, finding 5)
# ---------------------------------------------------------------------------

#: Columns that must not take part in the "did anything actually change?"
#: comparison: ``version`` is the counter under test, and the timestamps are
#: bookkeeping that changes on every write by definition.
_VERSION_NEUTRAL_FIELDS = frozenset({"version", "created_at", "modified_at"})


def snapshot_versioned_fields(instance: Any) -> dict[str, Any]:
    """Capture an entity's concrete column values before an update applies.

    Pair with :func:`has_field_changes` to decide whether an update is a real
    change or a no-op. Reads ``_meta.concrete_fields`` so a newly added column
    is covered automatically rather than needing a hand-maintained list.

    Returns an empty mapping for anything that cannot be introspected (a test
    double, most notably), which :func:`has_field_changes` reads as "unknown"
    and therefore treats as changed — see its docstring.

    Args:
        instance: A loaded Django model instance, before any field assignment.

    Returns:
        Mapping of column attname -> current value; empty if not introspectable.
    """
    try:
        concrete_fields = list(instance._meta.concrete_fields)
    except (AttributeError, TypeError):
        return {}
    return {
        field.attname: getattr(instance, field.attname)
        for field in concrete_fields
        if field.attname not in _VERSION_NEUTRAL_FIELDS
    }


def has_field_changes(instance: Any, snapshot: dict[str, Any]) -> bool:
    """Return True if any snapshotted column now holds a different value.

    #269 finding 5: ``version`` used to be incremented for every ``update_*()``
    call regardless of whether a single column actually moved, so a PATCH that
    changed nothing still reported a bumped version. Since the baseline diff
    engine compares stored version numbers, those phantom bumps produced diffs
    between identical snapshots. Gating the increment on this predicate keeps
    ``version`` an honest change counter.

    An **empty snapshot means "cannot tell"**, not "nothing changed", and is
    reported as changed. Every real model has at least a primary key, so this
    only triggers for non-introspectable objects — in practice the ``MagicMock``
    ORM doubles in the service unit tests. Failing towards a bump keeps the
    conservative pre-existing behaviour whenever the comparison is blind: losing
    a legitimate version increment would corrupt the baseline history, whereas a
    surplus one is merely the old, tolerated inaccuracy.

    Args:
        instance: The same instance passed to :func:`snapshot_versioned_fields`,
            after the update assignments have been applied.
        snapshot: The mapping returned by :func:`snapshot_versioned_fields`.

    Returns:
        True if at least one column differs from its snapshotted value, or if
        the snapshot is empty.
    """
    if not snapshot:
        return True
    return any(
        getattr(instance, name) != value for name, value in snapshot.items()
    )


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class TreeNodeDTO:
    """Nested artifact tree node for API responses (REQ-L2-AS-002)."""

    id: UUID
    artifact_type: str
    children: list[TreeNodeDTO] = field(default_factory=list)
    #: REQ-L2-AS-037 / Epic #934 WS1: extended attributes of this node's
    #: backing Artifact, so ``artifact.get_tree`` reports attributes too.
    custom_fields: dict[str, Any] = field(default_factory=dict)
    #: P1: the node's fractional sort key, so a tree client can send an exact
    #: ``after_id`` back on reorder without a second lookup.
    sort_key: str | None = None
    # Issue #2027: a tree node without these is unusable to an MCP client —
    # it cannot label the node, resolve its local id or tell a live node from
    # an outdated one. Defaults keep direct constructors (and the REST tree
    # roots) source-compatible.
    title: str = ""
    uid: str = ""
    status: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "artifact_type": self.artifact_type,
            "title": self.title,
            "uid": self.uid,
            "status": self.status,
            "sort_key": self.sort_key,
            "custom_fields": (
                dict(self.custom_fields)
                if isinstance(self.custom_fields, dict)
                else {}
            ),
            "children": [c.as_dict() for c in self.children],
        }


# ---------------------------------------------------------------------------
# ArtifactService
# ---------------------------------------------------------------------------


def _recompute_derived_levels(artifact_ids: list[UUID]) -> None:
    """Re-derive ``Requirement.level`` for *artifact_ids* (ADR-005).

    A thin, deliberately un-guarded delegation to the single writer,
    :func:`traceability.audit.hierarchy.recompute_requirement_levels`. Defined
    here, in the lower of the two Layer-2 modules that need it, so both
    ``ArtifactService`` and ``RequirementService`` share one seam.

    There is no ``try``/``except`` on purpose: the whole point of ADR-005 is
    that ``level`` is *never* allowed to silently disagree with the hierarchy,
    and a best-effort derivation that swallowed a failure would restore exactly
    that defect while looking fixed. A failure propagates into the caller's
    ``@atomic_transaction`` and rolls the whole write back — the same reasoning
    ``RequirementService.decompose`` applies to its TraceLink writes.
    """
    recompute_requirement_levels(artifact_ids)


class ArtifactService(ServiceBase):
    """COMP-AS-001 — Artifact lifecycle management.

    Requires a TraceLinkService instance for cascade-delete (IF-AS-INT-001).
    """

    def __init__(self, trace_link_service=None) -> None:
        # Lazy import to avoid circular dependency at module load time.
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- Cycle Detection (REQ-L2-AS-001, ADR-L3-AS001-01) ----------

    @staticmethod
    def _detect_cycle(new_parent_id: UUID, child_id: UUID) -> list[UUID] | None:
        """Walk UP the ancestor chain from *new_parent_id* looking for *child_id*.

        Returns a list of UUIDs forming the cycle path if found, else None.
        O(depth) — acceptable for < 10-level hierarchies per ADR-L3-AS001-01.
        """
        path: list[UUID] = []
        # #1660: a visited-set is what makes the walk terminate on a
        # *pre-existing* cycle (e.g. a self-parent written before the guard
        # existed). The old list only detected a cycle that closed on
        # ``child_id``; any other loop walked forever.
        visited: set[UUID] = set()
        current_id: UUID | None = new_parent_id

        while current_id is not None:
            if current_id == child_id:
                path.append(current_id)
                return path
            if current_id in visited:
                logger.debug(
                    "Cycle detection aborted at pre-existing cycle node %s",
                    current_id,
                )
                return None
            visited.add(current_id)
            path.append(current_id)
            try:
                artifact = Artifact.unscoped.filter(id=current_id).values("parent_id").first()
            except Exception as exc:
                logger.exception("Cycle detection failed at node %s", current_id)
                raise ValidationError(
                    "Could not verify the artifact hierarchy for a cycle; "
                    "the move was refused."
                ) from exc
            if artifact is None:
                break
            current_id = artifact["parent_id"]

        return None

    def _assert_parent_in_workspace(self, parent_id: UUID, workspace_id: UUID) -> Artifact:
        """Load the parent Artifact and reject a cross-workspace reference.

        #2294: ``create_artifact`` checked existence only, so a parent id from
        a *different* workspace was accepted and written into the tree — a
        silent cross-workspace hierarchy with no tenant/workspace guard.
        ``update_artifact`` had no parent existence check at all, so a dangling
        id became a deferred foreign-key violation at COMMIT and answered 500
        (same class as the requirement-create defect).

        Raises:
            NotFoundError: no Artifact with this id is visible.
            ValidationError: the parent lives in another workspace — a
                field-level 400 naming ``parent_id`` (the request addresses the
                artifact, so 404 would wrongly imply the artifact is missing).
        """
        parent = Artifact.objects.filter(id=parent_id).first()
        if parent is None:
            raise NotFoundError(f"Parent artifact {parent_id} not found")
        if parent.workspace_id != workspace_id:
            raise _parent_id_error(
                f"'parent_id' {parent_id} belongs to another workspace"
            )
        return parent

    def _validate_no_cycle(self, artifact_id: UUID, new_parent_id: UUID | None) -> None:
        """Raise ValidationError if setting parent to *new_parent_id* creates a cycle.

        REQ-L2-AS-001 acceptance criteria:
          - self-reference → exception
          - chain A→B→C, try C.parent=A → exception with path
        """
        if new_parent_id is None:
            return
        if new_parent_id == artifact_id:
            raise ValidationError(
                f"Cycle detected: self-reference (id={artifact_id})"
            )
        cycle_path = self._detect_cycle(new_parent_id, artifact_id)
        if cycle_path:
            path_str = "→".join(str(p) for p in cycle_path)
            raise ValidationError(f"Cycle detected: {path_str}→{artifact_id}")

    # ---------- CRUD ----------

    @atomic_transaction
    @rule_write()
    def create_artifact(
        self,
        workspace_id: UUID,
        artifact_type: str,
        ctx: AuthContext,
        parent_id: UUID | None = None,
        custom_fields: dict | None = None,
    ) -> Artifact:
        """Create a new Artifact, validating parent cycle if supplied.

        REQ-L2-AS-001, REQ-L2-AS-018 (ACID).
        REQ-L2-AS-037: optional user-defined custom_fields (validated flat map).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        # Workspace and Tenant are imported at module level to allow test mocking.
        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        if parent_id is not None:
            # #2294: existence (404) AND workspace membership (400). The
            # workspace half was missing, so a cross-workspace parent id was
            # written into the tree without a word.
            self._assert_parent_in_workspace(parent_id, workspace_id)

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        # Serialise concurrent creates/additions in the same sibling block.
        if parent_id is not None:
            Artifact.unscoped.select_for_update().filter(id=parent_id).first()
        else:
            Workspace.objects.select_for_update().filter(id=workspace_id).first()

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type=artifact_type,
            parent_id=parent_id,
            custom_fields=_clean_custom_fields(custom_fields),
            sort_key=append_sort_key(workspace_id, parent_id, artifact_type),
        )

        note_write(
            ctx,
            artifact,
            artifact_type,
            {},
            sent_names({"custom_fields": custom_fields}),
        )
        self._audit(
            ctx=ctx,
            operation="create",
            entity_type="Artifact",
            entity_id=artifact.id,
        )
        if artifact_type == "Requirement":
            self._emit_event(
                self._make_event(
                    event_type=DomainEventOutbox.EventType.REQUIREMENT_CREATED,
                    entity_id=artifact.id,
                    workspace_id=workspace_id,
                )
            )
        return artifact

    @atomic_transaction
    @rule_write()
    def update_artifact(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
        parent_id: UUID | None = None,
        artifact_type: str | None = None,
        custom_fields: object = _UNSET,
    ) -> Artifact:
        """Update parent, type or custom_fields; validates cycle if parent changes.

        REQ-L2-AS-001.
        REQ-L2-AS-037: custom_fields replaces the stored map when provided
        (``_UNSET`` sentinel distinguishes "omitted" from "cleared to {}").

        ADR-005: a ``parent_id`` write is a **hierarchy** change, so a moved
        Requirement's derived ``level`` — and that of every Requirement below
        it — is re-derived here. This path used to move the FK and nothing
        else, so the field silently kept the pre-move value while the audit
        graph (TraceLink-normalised) and the field disagreed. The derivation
        reads the union of both hierarchy sources, so it sees this write.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        artifact = Artifact.objects.filter(id=artifact_id).first()
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")
        self._assert_not_frozen(artifact)

        _attributes_before = attribute_values(artifact)
        _parent_changed = False
        if parent_id is not None:
            # #2294: a dangling parent used to reach the deferred FK and answer
            # 500; a cross-workspace parent was applied silently.
            self._assert_parent_in_workspace(parent_id, artifact.workspace_id)
            self._validate_no_cycle(artifact_id, parent_id)
            _parent_changed = artifact.parent_id != parent_id
            artifact.parent_id = parent_id

        if artifact_type is not None:
            artifact.artifact_type = artifact_type

        if custom_fields is not _UNSET:
            artifact.custom_fields = _clean_custom_fields(custom_fields)

        artifact.save()
        if custom_fields is not _UNSET:
            refresh_head_revision(artifact.id, ctx)
        if _parent_changed:
            if artifact.artifact_type == "Requirement":
                _recompute_derived_levels([artifact.id])
            else:
                recompute_requirement_levels(workspace_id=artifact.workspace_id)
        note_write(
            ctx,
            artifact,
            artifact.artifact_type,
            _attributes_before,
            sent_names({"custom_fields": custom_fields}),
        )
        self._audit(ctx=ctx, operation="update", entity_type="Artifact", entity_id=artifact.id)
        return artifact

    def _assert_not_frozen(self, artifact: Artifact) -> None:
        """Raise 409 when the artifact's workflow state freezes it (P4)."""
        from application.artifact_freeze import is_frozen
        from application.base import WorkflowFrozenError

        info = is_frozen(artifact)
        if info is not None:
            raise WorkflowFrozenError(
                f"Artifact is frozen in state '{info.state_name}' and cannot "
                "be moved.",
                info.state_name,
            )

    @atomic_transaction
    def move(
        self,
        *,
        artifact_id: UUID,
        new_parent_id: UUID | None,
        ctx: AuthContext,
        after_id: UUID | None | object = _UNSET,
    ) -> Artifact:
        """Reparent and/or reorder an ordered artifact (P1, B8).

        The single move entry point (REST ``POST …/move/``, MCP
        ``artifact.move``). Semantics:

        * ``after_id`` omitted (``_UNSET``) — append at the end of the new
          sibling block;
        * ``after_id=None`` — insert first;
        * ``after_id=<id>`` — insert directly behind that sibling, which must
          be a child of ``new_parent_id`` (else 400).

        Only ``Requirement`` and ``ArchitectureElement`` participate. The write
        is one ``QuerySet.update()`` on the artifact row (no ``save()``, so
        ``version`` and ``modified_at`` stay untouched); the architecture
        element hierarchy mirror is updated alongside.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        artifact = Artifact.objects.filter(id=artifact_id).first()
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")
        if artifact.artifact_type not in _ORDERED_ARTIFACT_TYPES:
            raise ValidationError(
                f"Artifact type {artifact.artifact_type!r} does not participate "
                "in ordered trees"
            )
        if after_id is not _UNSET and after_id is not None:
            try:
                after_id = UUID(str(after_id))
            except (TypeError, ValueError):
                raise ValidationError(f"Invalid after_id: {after_id!r}") from None

        workspace_id = artifact.workspace_id
        old_parent_id = artifact.parent_id
        self._assert_not_frozen(artifact)

        parent_artifact: Artifact | None = None
        if new_parent_id is not None:
            parent_artifact = Artifact.objects.filter(id=new_parent_id).first()
            if parent_artifact is None:
                raise NotFoundError(f"Parent artifact {new_parent_id} not found")
            if parent_artifact.workspace_id != workspace_id:
                raise ValidationError(
                    "Cannot move an artifact across workspaces"
                )
            if parent_artifact.artifact_type != artifact.artifact_type:
                raise ValidationError(
                    f"A {artifact.artifact_type} cannot be moved under a "
                    f"{parent_artifact.artifact_type}"
                )
        # Serialise concurrent moves/additions in the same sibling block.
        if parent_artifact is not None:
            Artifact.unscoped.select_for_update().filter(id=parent_artifact.id).first()
            self._validate_no_cycle(artifact.id, parent_artifact.id)
        else:
            Workspace.objects.select_for_update().filter(id=workspace_id).first()

        typed_element = None
        typed_parent_id: UUID | None = None
        if artifact.artifact_type == "ArchitectureElement":
            from persistence.models import ArchitectureElement

            typed_element = ArchitectureElement.objects.filter(
                artifact_id=artifact.id
            ).first()
            if parent_artifact is not None:
                typed_parent_id = (
                    ArchitectureElement.objects.filter(
                        artifact_id=parent_artifact.id
                    )
                    .values_list("id", flat=True)
                    .first()
                )
                if typed_parent_id is None:
                    raise ValidationError(
                        "Parent artifact has no backing ArchitectureElement"
                    )
            if typed_element is not None:
                from application.validators import (
                    ArchitectureElementInvariantValidator,
                )

                validator = ArchitectureElementInvariantValidator.for_workspace(
                    workspace_id
                )
                validator.validate_parent_assignment(
                    parent_id=typed_parent_id,
                    element=typed_element,
                    element_id=typed_element.id,
                    workspace_id=workspace_id,
                )

        block = [
            row
            for row in ensure_sibling_keys(
                workspace_id, new_parent_id, artifact.artifact_type
            )
            if row[0] != artifact.id
        ]
        if after_id is _UNSET:
            insertion_index = len(block)
        elif after_id is None:
            insertion_index = 0
        else:
            index = next(
                (i for i, (row_id, _) in enumerate(block) if row_id == after_id),
                None,
            )
            if index is None:
                raise ValidationError(
                    f"after_id {after_id} is not a child of the target parent"
                )
            insertion_index = index + 1

        before_key = block[insertion_index - 1][1] if insertion_index > 0 else None
        following_key = (
            block[insertion_index][1] if insertion_index < len(block) else None
        )
        try:
            new_key = key_between(before_key, following_key)
        except ValueError:
            ordered_ids = [row_id for row_id, _ in block]
            ordered_ids.insert(insertion_index, artifact.id)
            rebuilt = rebalance_keys(len(ordered_ids))
            for row_id, fresh in zip(ordered_ids, rebuilt, strict=True):
                if row_id != artifact.id:
                    Artifact.unscoped.filter(id=row_id).update(sort_key=fresh)
            new_key = rebuilt[insertion_index]

        Artifact.unscoped.filter(id=artifact.id).update(
            parent_id=new_parent_id, sort_key=new_key
        )
        artifact.parent_id = new_parent_id
        artifact.sort_key = new_key

        if typed_element is not None and new_parent_id != old_parent_id:
            from persistence.models import ArchitectureElement

            ArchitectureElement.objects.filter(pk=typed_element.pk).update(
                parent_id=typed_parent_id
            )

        if new_parent_id != old_parent_id:
            if artifact.artifact_type == "Requirement":
                _recompute_derived_levels([artifact.id])
            else:
                # An architecture move shifts the leaf-relative tier of every
                # requirement allocated in that tree.
                recompute_requirement_levels(workspace_id=workspace_id)

        self._audit(
            ctx=ctx,
            operation="reordered",
            entity_type="Artifact",
            entity_id=artifact.id,
            details={
                "from_parent_id": str(old_parent_id) if old_parent_id else None,
                "to_parent_id": str(new_parent_id) if new_parent_id else None,
                "after_id": str(after_id) if after_id not in (_UNSET, None) else None,
            },
        )
        return artifact

    @atomic_transaction
    def delete_artifact(self, artifact_id: UUID, ctx: AuthContext) -> None:
        """Delete artifact after cascading TraceLinks (ADR-L3-AS001-03).

        REQ-L2-AS-018: atomic — TraceLink cascade + Artifact delete in one TX.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        artifact = Artifact.objects.filter(id=artifact_id).first()
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")

        # Rule 0 (security review M1): a hard delete bypasses the
        # TransitionValidator exactly like outdate() does, so an AI agent
        # could erase its own proposal here instead of leaving it for a human
        # — worse than discarding it, because nothing is left behind. Guarded
        # against the *backing artifact's* own state: delete_artifact is the
        # generic path, so the concrete item_type is whatever the row says.
        from workflow.services import assert_agent_may_not_delete_proposed_artifact

        assert_agent_may_not_delete_proposed_artifact(
            ctx, artifact_id, artifact.artifact_type, artifact.workspace_id
        )

        before_delete(ctx, artifact_id)

        # IF-AS-INT-001: cascade delete trace links first
        self._trace_link_service.cascade_delete_trace_links(artifact_id, ctx)

        workspace_id = artifact.workspace_id
        artifact.delete()

        self._audit(ctx=ctx, operation="delete", entity_type="Artifact", entity_id=artifact_id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.REQUIREMENT_DELETED,
                entity_id=artifact_id,
                workspace_id=workspace_id,
            )
        )

    def get_artifact(self, artifact_id: UUID, ctx: AuthContext) -> Artifact:
        """Fetch a single artifact (tenant-scoped)."""
        self._set_tenant_context(ctx)
        artifact = Artifact.objects.filter(id=artifact_id).first()
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")
        return artifact

    # ---------- Read / label resolution (REQ-066 Phase 2) ----------

    def list_child_summaries(self, ctx: AuthContext, workspace_id: UUID):
        """Return a lazy QuerySet of artifact summary rows for a workspace.

        REQ-034: the caller hands the QuerySet straight to the paginator so it
        slices lazily (LIMIT/OFFSET) instead of materializing every row.
        REQ-066: keeps the ORM access inside the service layer.
        """
        self._set_tenant_context(ctx)
        # Deterministic order for pagination (#1390): Artifact declares no
        # Meta.ordering, so an unordered queryset let LIMIT/OFFSET pages
        # overlap or skip rows (DRF's UnorderedObjectListWarning). Oldest
        # first by creation, with the primary key as a unique tie-breaker.
        # SEC-01/DB-01: the workspace_id comes from the query string, so the
        # tenant-scoped manager must apply the tenant filter. ``.unscoped``
        # skipped it and let a foreign workspace UUID read another tenant's
        # artifact list (RLS is off by default, so there was no DB backstop).
        return (
            Artifact.objects.filter(workspace_id=workspace_id)
            .values("id", "parent_id", "artifact_type", "sort_key")
            .order_by(F("sort_key").asc(nulls_last=True), "created_at", "id")
        )

    def resolve_artifact_titles(
        self, artifact_ids: list[Any]
    ) -> dict[str, dict[str, Any]]:
        """Batch-resolve artifact IDs to ``{title, artifact_type, is_outdated}``.

        REQ-002: Provides human-readable labels for TraceLink endpoints without
        N+1 queries. Runs a small, constant number of DB queries regardless of
        the number of links: one Artifact query for types + one per domain
        entity table (+1 for the ArchitectureElement workflow-state lookup).
        REQ-066: ORM access lives in the service layer, not the REST view.

        ``is_outdated`` reports whether the backing entity has been soft-deleted
        via ``workflow.services.outdate()``. TraceLinks are deliberately
        *preserved* when their endpoint is soft-deleted (see
        ``AdrService.delete_adr``: "TraceLinks are preserved for audit trail
        purposes"), so the link keeps showing up in
        ``GET /api/v1/tracelinks/``. Without this flag every consumer rendered
        such a link as a perfectly live, named neighbour — indistinguishable
        from a link to an existing artifact. The title is still resolved on
        purpose: dropping it would only degrade the row to a raw UUID stub and
        hide *why* it looks odd. Marking lets the presentation layer grey the
        row out and keep it out of "live neighbour" counts.

        Datenmodell-Konsolidierung Phase 1: the ``status``/``lifecycle_status``
        columns are no longer written by the workflow engine for any entity,
        so every type here (Requirement, StakeholderNeed, TestCase, Adr,
        ArchitectureElement) resolves ``is_outdated`` the same way — via
        ``workflow.services.outdated_item_ids`` (same idiom as
        ``ArchitectureService.list_architecture_elements``).

        Only the literal state ``"outdated"`` counts as soft-deleted. Business-
        terminal states (an ADR's ``Rejected``/``Superseded``, a Requirement's
        ``deprecated``) stay live on purpose — see the contract note on
        ``workflow.services.outdated_item_ids``.
        """
        from persistence.models import (
            ArchitectureElement,
            Requirement,
            StakeholderNeed,
            TestCase,
        )

        str_ids = [str(aid) for aid in artifact_ids if aid]
        if not str_ids:
            return {}

        result: dict[str, dict[str, Any]] = {}

        # Fetch artifact types first.
        for art in Artifact.objects.filter(id__in=str_ids).values(
            "id", "artifact_type"
        ):
            result[str(art["id"])] = {
                "title": "",
                "artifact_type": art["artifact_type"],
                "is_outdated": False,
            }

        from workflow.services import outdated_item_ids

        # Each domain entity is OneToOne on Artifact — a single artifact_id__in
        # scan per table enriches all matching entries without N+1 queries.
        # Datenmodell-Konsolidierung Phase 4 (D-3): ``is_outdated`` is resolved
        # through ``Artifact.lifecycle_status`` — same seam as the
        # ArchitectureElement block below, narrowed to the ids referenced
        # here instead of materializing every outdated item of the tenant.
        # The narrowing filter is ``id__in``: ``outdated_item_ids`` now returns
        # a queryset over the *entity* table (whose pk is ``id``), not over
        # ``WorkflowItemState`` (whose entity key was ``item_id``).
        for model, item_type in (
            (Requirement, "Requirement"),
            (StakeholderNeed, "StakeholderNeed"),
            (TestCase, "TestCase"),
        ):
            rows = list(
                model.objects.filter(artifact_id__in=str_ids).values(
                    "id", "artifact_id", "title"
                )
            )
            if not rows:
                continue
            outdated_ids = set(
                outdated_item_ids(item_type).filter(
                    id__in=[row["id"] for row in rows]
                )
            )
            for row in rows:
                key = str(row["artifact_id"])
                if key in result:
                    result[key]["title"] = row["title"] or ""
                    result[key]["is_outdated"] = row["id"] in outdated_ids

        # ArchitectureElement has no status mirror — consult WorkflowItemState.
        ae_rows = list(
            ArchitectureElement.objects.filter(artifact_id__in=str_ids).values(
                "id", "artifact_id", "title"
            )
        )
        if ae_rows:
            # Narrow the state lookup to the elements actually referenced here
            # instead of materializing every outdated element of the tenant.
            outdated_ae_ids = set(
                outdated_item_ids("ArchitectureElement").filter(
                    id__in=[row["id"] for row in ae_rows]
                )
            )
            for row in ae_rows:
                key = str(row["artifact_id"])
                if key in result:
                    result[key]["title"] = row["title"] or ""
                    result[key]["is_outdated"] = row["id"] in outdated_ae_ids

        # ADR lives in the application layer (not persistence) — import locally
        # to avoid circular imports (adr_service imports TraceLinkService).
        # Degrades to "no ADR titles" only for the two documented causes: the
        # Adr model is absent in some test configs (ImportError) or the caller
        # has no tenant context (TenantContextNotSetError). Anything else is a
        # real error and must surface.
        try:
            from application.models import Adr

            adr_rows = list(
                Adr.objects.filter(artifact_id__in=str_ids).values(
                    "id", "artifact_id", "title"
                )
            )
            if adr_rows:
                outdated_adr_ids = set(
                    outdated_item_ids("Adr").filter(
                        id__in=[row["id"] for row in adr_rows]
                    )
                )
                for row in adr_rows:
                    key = str(row["artifact_id"])
                    if key in result:
                        result[key]["title"] = row["title"] or ""
                        result[key]["is_outdated"] = row["id"] in outdated_adr_ids
        except (ImportError, TenantContextNotSetError):
            logger.debug("ADR title enrichment skipped", exc_info=True)

        # #2487: Icd is an Ext-layer artifact type whose human label lives in
        # ``Icd.name``. Without this block every TraceLink / traceability row
        # touching an ICD rendered an empty title (the caller serialised that as
        # ``null``), so the interface was indistinguishable from a bare UUID.
        try:
            from icd.models import Icd

            icd_rows = list(
                Icd.objects.filter(artifact_id__in=str_ids).values(
                    "id", "artifact_id", "name"
                )
            )
            if icd_rows:
                outdated_icd_ids = set(
                    outdated_item_ids("Icd").filter(
                        id__in=[row["id"] for row in icd_rows]
                    )
                )
                for row in icd_rows:
                    key = str(row["artifact_id"])
                    if key in result:
                        result[key]["title"] = row["name"] or ""
                        result[key]["is_outdated"] = row["id"] in outdated_icd_ids
        except (ImportError, TenantContextNotSetError):
            logger.debug("ICD title enrichment skipped", exc_info=True)

        return result

    def get_artifact_workspace_id(
        self, artifact_id: UUID | str, ctx: AuthContext
    ) -> UUID | None:
        """Return the workspace owning *artifact_id*, or ``None``.

        Tenant-scoped: an artifact of another tenant is indistinguishable from
        a missing one (the caller asked for a 404, not an existence oracle).
        Backs the MCP ``resources/read`` workspace gate, which narrows a
        resource read to the workspaces the caller holds a role in — the same
        narrowing :meth:`list_artifact_resources` applies to ``resources/list``.
        """
        self._set_tenant_context(ctx)
        return (
            Artifact.objects.filter(id=artifact_id)
            .values_list("workspace_id", flat=True)
            .first()
        )

    def list_artifact_resources(
        self,
        ctx: AuthContext,
        workspace_id: UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return a bounded page of artifacts for the MCP resource surface.

        Scoping mirrors ``artifact.search`` and ``prompt_template.list``: with
        an explicit *workspace_id* the dispatcher has already gated the caller
        on that workspace; without one, the result spans exactly the workspaces
        the caller holds an active role in — never the whole tenant.

        Args:
            ctx: Caller identity.
            workspace_id: Restrict to one workspace, or ``None`` for every
                accessible one.
            limit: Page size. Callers clamp; this method does not.
            offset: Rows to skip.

        Returns:
            ``[{"artifact_id": str, "artifact_type": str, "title": str}]``,
            newest first. Every value is a string: the MCP transport serialises
            with the stdlib JSON encoder, which cannot encode UUIDs.
        """
        self._set_tenant_context(ctx)
        if offset < 0 or limit < 0:
            raise ValidationError("offset and limit must be non-negative")

        queryset = Artifact.objects.all()
        if workspace_id is not None:
            queryset = queryset.filter(workspace_id=workspace_id)
        else:
            from auth_tenancy.services.authorization import AuthorizationService

            accessible = list(
                AuthorizationService().accessible_workspace_ids(
                    user_id=ctx.user_id, tenant_id=ctx.tenant_id
                )
            )
            queryset = queryset.filter(workspace_id__in=accessible)

        rows = list(
            queryset.order_by("-created_at", "-id").values("id", "artifact_type")[
                offset : offset + limit
            ]
        )
        titles = self.resolve_artifact_titles([row["id"] for row in rows])
        return [
            {
                "artifact_id": str(row["id"]),
                "artifact_type": row["artifact_type"],
                "title": titles.get(str(row["id"]), {}).get("title", ""),
            }
            for row in rows
        ]

    def collect_artifact_names(
        self, item_ids: list[str], tenant_id: UUID
    ) -> dict[str, str]:
        """Batch-resolve ``{item_id: title}`` for baseline-diff items (REQ-006).

        ``item_id`` is the Artifact UUID for ``entity_type == "item"`` entries
        (REQ-L2-BL-001). The concrete domain entity is discovered by
        batch-querying each candidate table on ``artifact_id__in``, mirroring
        ``baseline.state_capture._capture_items``. Non-UUID or unresolved ids
        (e.g. icd/trace_link/glossary_term entries) are simply omitted so
        callers can fall back to the raw id. REQ-066: ORM stays in the service.
        """
        from persistence.models import (
            ArchitectureElement,
            Requirement,
            StakeholderNeed,
            TestCase,
        )

        uuids: list[UUID] = []
        for raw in item_ids:
            try:
                uuids.append(UUID(str(raw)))
            except (ValueError, TypeError):
                continue
        if not uuids:
            return {}

        names: dict[str, str] = {}
        for model in (Requirement, StakeholderNeed, ArchitectureElement, TestCase):
            for artifact_id, title in model.unscoped.filter(
                artifact_id__in=uuids, tenant_id=tenant_id
            ).values_list("artifact_id", "title"):
                names[str(artifact_id)] = title
        return names

    # ---------- Tree Query (REQ-L2-AS-002, ADR-L3-AS001-02) ----------

    def get_tree(
        self, root_id: UUID, workspace_id: UUID, ctx: AuthContext
    ) -> TreeNodeDTO:
        """Return the full subtree rooted at *root_id* using a Recursive CTE.

        REQ-L2-AS-002: < 200ms for 500 artifacts in 5 levels.
        ADR-L3-AS001-02: one recursive CTE for the subtree, no N+1. The
        label enrichment (issue #2027) adds one batch scan per distinct
        entity type present in the subtree, never one per node.

        #38: *root_id* is resolved the same way TraceLinkService resolves
        TraceLink endpoints — callers naturally pass the more user-facing
        Requirement/ArchitectureElement/Adr ID (as returned by
        requirement.create, etc.), which is a distinct UUID from its backing
        Artifact row. Without this resolution step the CTE's anchor query
        (``WHERE id = %s``) never matches and a real, existing artifact is
        reported as "not found".
        """
        self._set_tenant_context(ctx)

        from application.trace_link_service import TraceLinkService

        root_id = TraceLinkService()._resolve_artifact_id(root_id)

        # Recursive CTE: fetch all descendants in one query. ``status`` is the
        # Artifact's single soft-delete/lifecycle flag (issue #2027); title and
        # uid live on the type-specific rows and are resolved in one batch
        # below, so no column that does not exist on pl_artifact is selected.
        sql = """
            WITH RECURSIVE tree AS (
                SELECT id, parent_id, artifact_type, sort_key, custom_fields,
                       lifecycle_status, tenant_id, 0 AS depth
                FROM pl_artifact
                WHERE id = %s
                  AND workspace_id = %s
                  AND tenant_id = %s
                  AND lifecycle_status <> 'outdated'

                UNION ALL

                SELECT a.id, a.parent_id, a.artifact_type, a.sort_key,
                       a.custom_fields, a.lifecycle_status, a.tenant_id, t.depth + 1
                FROM pl_artifact a
                INNER JOIN tree t ON a.parent_id = t.id
                                 AND a.tenant_id = t.tenant_id
                WHERE t.depth < 20
                  AND a.lifecycle_status <> 'outdated'
            )
            SELECT id, parent_id, artifact_type, sort_key, custom_fields,
                   lifecycle_status
            FROM tree
            ORDER BY depth, sort_key NULLS LAST, id;
        """

        rows: dict[UUID, dict] = {}
        with connection.cursor() as cursor:
            cursor.execute(
                sql, [str(root_id), str(workspace_id), str(ctx.tenant_id)]
            )
            for (
                row_id,
                parent_id,
                artifact_type,
                sort_key,
                custom_fields,
                lifecycle_status,
            ) in cursor.fetchall():
                rows[row_id] = {
                    "parent_id": parent_id,
                    "artifact_type": artifact_type,
                    "sort_key": sort_key,
                    "custom_fields": coerce_custom_fields(custom_fields),
                    "status": lifecycle_status,
                    "children": [],
                }

        if not rows:
            raise NotFoundError(
                f"Artifact {root_id} not found in workspace {workspace_id}"
            )

        # Issue #2027: title/uid are not columns on pl_artifact — they live on
        # the type-specific entity rows. Scan only the types actually present
        # in the subtree: one batch query per present type, never N+1.
        from persistence.models import (
            ArchitectureElement,
            Document,
            Issue,
            Requirement,
            Risk,
            StakeholderNeed,
            TestCase,
            WorkItem,
        )

        label_models: dict[str, Any] = {
            "Requirement": Requirement,
            "ArchitectureElement": ArchitectureElement,
            "StakeholderNeed": StakeholderNeed,
            "TestCase": TestCase,
            "Document": Document,
            "Risk": Risk,
            "Issue": Issue,
            "WorkItem": WorkItem,
        }
        try:
            from application.models import Adr

            label_models["Adr"] = Adr
        except ImportError:  # Adr is absent in some minimal test configs.
            pass

        labels: dict[UUID, tuple[str, str]] = {}
        present_types = {data["artifact_type"] for data in rows.values()}
        tree_ids = list(rows)
        for artifact_type, model in label_models.items():
            if artifact_type not in present_types:
                continue
            for artifact_id, title, uid in model.objects.filter(
                artifact_id__in=tree_ids
            ).values_list("artifact_id", "title", "uid"):
                labels[artifact_id] = (title or "", uid or "")

        # Build nested structure
        nodes: dict[UUID, TreeNodeDTO] = {
            uid: TreeNodeDTO(
                id=uid,
                artifact_type=data["artifact_type"],
                custom_fields=data["custom_fields"],
                sort_key=data["sort_key"],
                title=labels.get(uid, ("", ""))[0],
                uid=labels.get(uid, ("", ""))[1],
                status=data["status"] or "",
            )
            for uid, data in rows.items()
        }
        root_node: TreeNodeDTO | None = None
        for uid, data in rows.items():
            parent_id = data["parent_id"]
            if parent_id and parent_id in nodes:
                nodes[parent_id].children.append(nodes[uid])
            else:
                root_node = nodes[uid]

        if root_node is None:
            root_node = nodes[root_id]

        return root_node

    def get_workspace_tree(
        self, workspace_id: UUID, artifact_type: str, ctx: AuthContext
    ) -> list[TreeNodeDTO]:
        """Return every ordered root of *artifact_type* in *workspace_id*.

        Sorted sibling forest for ``GET /api/v1/workspaces/{id}/tree/``. Soft-
        deleted rows are hidden: Requirements carry the flag on
        ``Artifact.lifecycle_status``, ArchitectureElements in
        ``WorkflowItemState`` (their artifact row has no status mirror).
        """
        self._set_tenant_context(ctx)
        if artifact_type not in _ORDERED_ARTIFACT_TYPES:
            raise ValidationError(
                f"Artifact type {artifact_type!r} does not participate in "
                "ordered trees"
            )

        # SEC-01/DB-01: ``workspace_id`` is the URL path parameter; use the
        # tenant-scoped manager so a foreign tenant's workspace UUID yields an
        # empty tree instead of another tenant's rows.
        queryset = Artifact.objects.filter(
            workspace_id=workspace_id, artifact_type=artifact_type
        ).order_by(F("sort_key").asc(nulls_last=True), "created_at", "id")
        if artifact_type == "Requirement":
            queryset = queryset.exclude(lifecycle_status="outdated")
        else:
            from persistence.models import ArchitectureElement
            from workflow.services import outdated_item_ids

            element_by_artifact = dict(
                ArchitectureElement.objects.filter(
                    artifact__workspace_id=workspace_id
                ).values_list("artifact_id", "id")
            )
            outdated_elements = set(
                outdated_item_ids("ArchitectureElement").filter(
                    id__in=element_by_artifact.values()
                )
            )
            if outdated_elements:
                queryset = queryset.exclude(
                    id__in=[
                        artifact_id
                        for artifact_id, element_id in element_by_artifact.items()
                        if element_id in outdated_elements
                    ]
                )

        rows = list(queryset)
        nodes = {
            row.id: TreeNodeDTO(
                id=row.id,
                artifact_type=row.artifact_type,
                custom_fields=coerce_custom_fields(row.custom_fields),
                sort_key=row.sort_key,
            )
            for row in rows
        }

        # DB-03: #2027 added title/uid/status to TreeNodeDTO, but this REST tree
        # constructor never filled them, so every node answered "" for all
        # three. Resolve them for the two ordered entity types in two queries
        # (metadata + workflow state), never one per node.
        if nodes:
            from persistence.models import ArchitectureElement, Requirement

            meta_model = (
                Requirement if artifact_type == "Requirement" else ArchitectureElement
            )
            meta = meta_model.objects.filter(
                artifact_id__in=list(nodes)
            ).values("artifact_id", "id", "title", "uid")
            entity_ids: list[UUID] = []
            for entry in meta:
                node = nodes.get(entry["artifact_id"])
                if node is not None:
                    node.title = entry["title"] or ""
                    node.uid = entry["uid"] or ""
                entity_ids.append(entry["id"])
            from workflow import state_reader

            states = state_reader.current_states(artifact_type, entity_ids)
            initial = state_reader.initial_state(artifact_type)
            for entry in meta:
                node = nodes.get(entry["artifact_id"])
                if node is not None:
                    node.status = states.get(str(entry["id"])) or initial
        roots: list[TreeNodeDTO] = []
        for row in rows:
            if row.parent_id in nodes:
                nodes[row.parent_id].children.append(nodes[row.id])
            elif row.parent_id is None:
                roots.append(nodes[row.id])
        return roots


__all__ = [
    "ArtifactService",
    "TreeNodeDTO",
]
