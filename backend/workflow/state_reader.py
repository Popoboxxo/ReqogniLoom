"""Read-only seam over the workflow read models (``WorkflowItemState``, ``WorkflowHistoryEntry``).

Every consumer that previously read a denormalized ``status`` column reads
through this module instead. Keeping the resolution in one place is what makes
dropping those columns (Phase 1) a mechanical change rather than an audit of
every reader.

Tenant isolation: all queries go through ``WorkflowItemState.objects``, the
tenant-scoped manager, so an active ``TenantContext`` is required — exactly like
every other Layer-1 read. ``item_ids_in_state`` and ``workflow_version``
additionally accept an explicit ``tenant_id`` for callers that already hold one
(mirrors ``workflow.services.outdated_item_ids``).
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING
from uuid import UUID

from django.db.models import Exists, OuterRef, Q

from persistence.artifact_backing import model_for
from persistence.models import Artifact, LifecycleStatus

from .definition_store import PRESET_SCHEMAS
from .item_types import (
    COLUMNLESS_ITEM_TYPES,
    STATUS_MIRROR_ITEM_TYPES,
    WORKFLOW_ITEM_TYPE_PRESETS,
)
from .models import WorkflowHistoryEntry, WorkflowItemState

#: The universal soft-delete marker. Before Datenmodell-Konsolidierung Phase 4
#: this was a pseudo *workflow state* written into
#: ``WorkflowItemState.current_state``; it is now the value of
#: ``Artifact.lifecycle_status`` (Decision D-3). Unchanged on the wire.
OUTDATED_STATUS = LifecycleStatus.OUTDATED

if TYPE_CHECKING:  # pragma: no cover - typing only
    from django.db.models import QuerySet

# Datenmodell-Konsolidierung Phase 1 (Task 12): fixed default-preset key per
# item type, used only to resolve the fallback initial state when
# ``current_state`` returns ``None`` (no ``WorkflowItemState`` row -- the
# item's workspace had no workflow definition when ``workflow/0003``/``0005``
# backfilled it). The canonical source is
# :data:`workflow.item_types.WORKFLOW_ITEM_TYPE_PRESETS` (Plan F F2-T2);
# ``Requirement``'s own preset is the workspace's rigor tier (minimal/
# standard/extended), but all three share ``"draft"`` as ``states[0]``, so it
# is hardcoded below rather than resolved per-workspace.
#
# Scoped to exactly the non-Requirement types whose ``status`` *column* Task 12
# drops -- used as-is by :data:`STATUS_TRACKED_ITEM_TYPES` below
# (``mcp_server.tools.generic`` needs to know precisely this set, not every
# workflow-tracked type, to decide whether a wire response should carry a
# ``"status"`` key at all).
_DEFAULT_PRESET_BY_ITEM_TYPE: dict[str, str] = {
    item_type: preset
    for item_type, preset in WORKFLOW_ITEM_TYPE_PRESETS.items()
    if item_type in STATUS_MIRROR_ITEM_TYPES
}

# Item types tracked by the WorkflowEngine that never had a denormalized
# ``status`` column to begin with (ArchitectureElement/Icd/Diagram/
# GlossaryTerm/Document — see e.g. ``workflow/definition_store.py``'s
# ``architecture_default``/``icd_default`` comments). Kept separate from
# :data:`_DEFAULT_PRESET_BY_ITEM_TYPE` so :data:`STATUS_TRACKED_ITEM_TYPES`
# stays exactly the Task 12 column-drop set — but :func:`initial_state` must
# still resolve these too, because ``rest_api.mixins.workflow_state
# .WorkflowStateSerializerMixin`` (this module's other consumer) serves both
# groups through the identical fallback path.
_COLUMNLESS_PRESET_BY_ITEM_TYPE: dict[str, str] = {
    item_type: preset
    for item_type, preset in WORKFLOW_ITEM_TYPE_PRESETS.items()
    if item_type in COLUMNLESS_ITEM_TYPES
}

#: Initial state of the tier-driven item types. They have no single preset key
#: in :data:`WORKFLOW_ITEM_TYPE_PRESETS` (their preset is the workspace tier),
#: but every tier shares the same ``states[0]`` — ``draft`` for Requirement,
#: ``todo`` for WorkItem (Plan F F3-T2) — so one literal per type is enough.
_TIER_DRIVEN_INITIAL_STATES: dict[str, str] = {
    "Requirement": "draft",
    "WorkItem": "todo",
}


def current_states(
    item_type: str,
    item_ids: Iterable[UUID | str],
    *,
    tenant_id: UUID | str | None = None,
) -> dict[str, str]:
    """Resolve the current workflow state of many items in one query.

    Args:
        item_type: Entity type string, e.g. ``"Requirement"``.
        item_ids:  Item UUIDs (or their string form).
        tenant_id: When given, queries via the ``unscoped`` manager with an
                   explicit tenant filter — for call sites that run outside a
                   request-scoped ``TenantContext`` and already do explicit
                   tenant filtering (mirrors :func:`item_ids_in_state`).
                   When ``None`` (default), uses the tenant-scoped ``objects``
                   manager, which relies on the active thread-local
                   ``TenantContext``. Keyword-only so it cannot be passed
                   positionally into a cross-tenant read.

    Returns:
        Mapping ``str(item_id) -> status``. Items without a
        ``WorkflowItemState`` row are **absent** from the mapping (not mapped to
        ``None``), so callers decide their own fallback — unless they are
        soft-deleted, see below.

    **Soft-delete overlay (Datenmodell-Konsolidierung Phase 4, D-3).** A
    soft-deleted item resolves to ``"outdated"`` here even though its
    ``WorkflowItemState`` now keeps its real state. This function is the single
    *status projection* in the system — every consumer of it (the REST
    ``WorkflowStateSerializerMixin``, ``mcp_server.tools.base``,
    ``WorkspaceContextService``, ``TraceabilitySuggestService``,
    ``baseline.state_capture``) is asking "what status should this item show?",
    not "what workflow state is it in". Decision D-1 pins that answer to one
    ``status`` key with an unchanged vocabulary, and GH-443 pins ``"outdated"``
    as the value a soft-deleted item reports; without the overlay every one of
    those consumers would silently stop being able to see a deletion.

    The workflow *engine* is unaffected: ``StateLifecycleManager`` and
    ``TransitionValidator`` read ``WorkflowItemState`` directly, never through
    this module, so transition validation still sees the item's real state and
    :func:`workflow.services.reactivate` restores it intact. That separation —
    real state in storage, projected status on the wire — is what D-3 buys.

    :func:`item_ids_in_state` deliberately does **not** overlay: it is a
    literal workflow-state match, and ``"outdated"`` is no longer one. Use
    :func:`outdated_ids` or ``workflow.services.item_ids_with_status`` for that
    value.
    """
    ids = [str(item_id) for item_id in item_ids]
    if not ids:
        return {}
    if tenant_id is not None:
        manager = WorkflowItemState.unscoped.filter(tenant_id=tenant_id)
    else:
        manager = WorkflowItemState.objects
    rows = manager.filter(item_type=item_type, item_id__in=ids).values_list(
        "item_id", "current_state"
    )
    states = {str(item_id): state for item_id, state in rows}

    for outdated_id in outdated_ids(item_type, tenant_id=tenant_id).filter(id__in=ids):
        states[str(outdated_id)] = OUTDATED_STATUS
    return states


def current_state(item_type: str, item_id: UUID | str) -> str | None:
    """Resolve the current status of a single item.

    Returns:
        The status name (``"outdated"`` when soft-deleted, see
        :func:`current_states`), or ``None`` if the item has no
        ``WorkflowItemState`` and is not soft-deleted.
    """
    return current_states(item_type, [item_id]).get(str(item_id))


def workflow_version(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
    *,
    tenant_id: UUID | str | None = None,
) -> int | None:
    """Return the item's current ``WorkflowItemState.version``, or ``None``.

    This is the revision a client echoes back as ``expected_version``/``If-Match``
    on a workflow transition (CR-08). ``None`` means "no workflow state row for
    this item", a legitimate answer for a definition-less workspace that must
    not be confused with revision 0.

    Args:
        item_id: Item UUID (or its string form).
        item_type: Entity type key stored on ``WorkflowItemState``.
        workspace_id: Workspace the item belongs to.
        tenant_id: When given, queries via the ``unscoped`` manager with an
            explicit tenant filter (the call site already holds the tenant).
            When ``None`` (default), uses the tenant-scoped ``objects``
            manager, which relies on the active thread-local
            ``TenantContext``. Same convention as :func:`current_states`, so
            a caller that resolves the tenant from its ``AuthContext`` does
            not depend on request middleware having armed the context.
    """
    if tenant_id is not None:
        base = WorkflowItemState.unscoped.filter(tenant_id=tenant_id)
    else:
        base = WorkflowItemState.objects.all()
    return (
        base.filter(
            item_id=item_id, item_type=item_type, workspace_id=workspace_id
        )
        .values_list("version", flat=True)
        .first()
    )


def latest_proposal_actor(
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str | None = None,
) -> str | None:
    """Return the actor of the newest ``-> "proposed"`` history entry, or None.

    Spec §4.4: the artifact header shows "Vorschlag von {agent_label}" for a
    proposed item, sourced from the transition history that put it there. The
    read lives here (not in the REST mixin) so the workflow read models keep a
    single consumer surface (ADR-01).

    ``workspace_id`` narrows the state lookup when the caller knows it; the
    proposal writer (``application.ai_proposal_service``) resolves the state by
    item alone, because the row was just written in the same transaction.
    """
    filters: dict = {"item_id": item_id, "item_type": item_type}
    if workspace_id is not None:
        filters["workspace_id"] = workspace_id
    state = WorkflowItemState.objects.filter(**filters).first()
    if state is None:
        return None
    entry = (
        WorkflowHistoryEntry.objects.filter(item_state=state, to_state="proposed")
        .order_by("-transitioned_at")
        .first()
    )
    return entry.transitioned_by if entry is not None else None


def resolve_proposed_by(
    current_state: str | None,
    item_id: UUID | str,
    item_type: str,
    workspace_id: UUID | str,
) -> str | None:
    """Return the proposing agent's label when the item is a proposal.

    Spec §4.4: the artifact header shows "Vorschlag von {agent_label}" instead
    of the plain status badge. Returns ``None`` for every non-proposed item so
    the UI can branch on a single nullable field. The pure decision is kept
    separate from :func:`latest_proposal_actor` so it stays testable without a
    database.
    """
    if current_state != "proposed":
        return None
    return latest_proposal_actor(item_id, item_type, workspace_id)


def outdated_ids(
    item_type: str, *, tenant_id: UUID | str | None = None
) -> QuerySet[UUID]:
    """Return the entity ids currently soft-deleted for *item_type*.

    The primitive behind ``workflow.services.outdated_item_ids`` (which is the
    documented public seam — see its docstring for the full contract) and
    behind :func:`current_states`' overlay. Lives here so both share one
    implementation and so this module needs no upward import.

    Datenmodell-Konsolidierung Phase 4 (D-3): the source is
    ``Artifact.lifecycle_status``. Returns *entity* ids, not Artifact ids.

    Args:
        item_type: Entity type key. An unbacked type yields an empty queryset
            rather than raising.
        tenant_id: Optional explicit tenant filter, keyword-only. Same
            semantics as :func:`item_ids_in_state`.

    Returns:
        Lazy ``QuerySet`` of entity UUIDs, usable as an ``__in`` subquery.
    """
    try:
        model = model_for(item_type)
    except KeyError:
        # ``unscoped`` on purpose: ``objects.none()`` still routes through
        # ``TenantManager.get_queryset``, which raises without a TenantContext.
        return Artifact.unscoped.none().values_list("id", flat=True)

    if tenant_id is not None:
        qs = model.unscoped.filter(
            tenant_id=tenant_id, artifact__lifecycle_status=OUTDATED_STATUS
        )
    else:
        qs = model.objects.filter(artifact__lifecycle_status=OUTDATED_STATUS)
    return qs.values_list("id", flat=True)


def item_ids_in_state(
    item_type: str, state: str, *, tenant_id: UUID | str | None = None
) -> QuerySet[UUID]:
    """Return the ``item_id`` values of *item_type* currently in *state*.

    Matches the state name literally — no ``state_meta`` interpretation (same
    contract as ``workflow.services.outdated_item_ids``).

    Args:
        item_type: Entity type string.
        state:     Exact state name to match.
        tenant_id: When given, queries via the ``unscoped`` manager with an
                   explicit tenant filter — for call sites that run outside a
                   request-scoped ``TenantContext`` and already do explicit
                   tenant filtering (mirrors ``workflow.services.outdated_item_ids``).
                   When ``None`` (default), uses the tenant-scoped ``objects``
                   manager, which relies on the active thread-local
                   ``TenantContext``. Keyword-only so it cannot be passed
                   positionally into a cross-tenant read.

    Returns:
        Lazy ``QuerySet`` of ``item_id`` UUIDs, usable as an ``__in`` subquery.
    """
    if tenant_id is not None:
        qs = WorkflowItemState.unscoped.filter(
            tenant_id=tenant_id, item_type=item_type, current_state=state
        )
    else:
        qs = WorkflowItemState.objects.filter(item_type=item_type, current_state=state)
    return qs.values_list("item_id", flat=True)


def initial_state(item_type: str) -> str:
    """Return *item_type*'s fixed default-preset initial state.

    Datenmodell-Konsolidierung Phase 1 (Task 12): fallback for
    ``current_state``/``current_states`` returning nothing. Before Task 12 an
    item with no ``WorkflowItemState`` row fell back to its (now-dropped)
    ``status`` column, which still carried its true legacy value. That column
    is gone, so such a row can no longer report its legacy value — it reports
    its type's initial state instead. This is an explicit, reviewed
    data-loss tradeoff (see the Task 12 report, Finding 2 resolution), not a
    bug: it only affects items whose workspace had no workflow definition
    provisioned when ``workflow/0003``/``0005`` backfilled
    ``WorkflowItemState``.

    Also resolves the column-less types
    (:data:`_COLUMNLESS_PRESET_BY_ITEM_TYPE`) for
    ``rest_api.mixins.workflow_state.WorkflowStateSerializerMixin``, which
    serves both groups through this same fallback path.

    Args:
        item_type: Entity type string, e.g. ``"Requirement"`` or ``"Adr"``.
            The tier-driven types resolve to their shared ``states[0]``:
            ``"Requirement"`` always to ``"draft"`` and ``"WorkItem"`` (Plan F
            F3-T2) always to ``"todo"`` — the workspace's rigor tier governs
            their live transitions, but every tier starts in the same state.

    Returns:
        The state name.
    """
    if item_type in _TIER_DRIVEN_INITIAL_STATES:
        return _TIER_DRIVEN_INITIAL_STATES[item_type]
    preset_key = _DEFAULT_PRESET_BY_ITEM_TYPE.get(item_type) or _COLUMNLESS_PRESET_BY_ITEM_TYPE[
        item_type
    ]
    return PRESET_SCHEMAS[preset_key]["states"][0]


def projected_state_q(
    item_type: str,
    state: str,
    *,
    tenant_id: UUID | str | None = None,
    item_id_field: str = "id",
    use_initial_fallback: bool = True,
) -> Q:
    """Return a ``Q`` matching entities whose *projected* status is *state*.

    The SQL counterpart of :func:`current_states` + :func:`initial_state`: a
    row projects ``"outdated"`` when its ``Artifact.lifecycle_status`` is
    outdated, otherwise its ``WorkflowItemState.current_state``, otherwise
    :func:`initial_state`. Expressing that as a subquery predicate lets a
    ``?status=`` list filter run inside the paginating query — the previous
    "materialise every id, build an ``IN`` list" approach made the query (and
    its parameter list) grow with the workspace size.

    Requires the entity model to expose the backing ``artifact`` FK (the
    three list services this serves all do). ``item_id_field`` is the entity
    column ``WorkflowItemState.item_id`` is matched against — ``"id"`` for
    Requirement/TestCase/ArchitectureElement.

    Args:
        item_type: Entity type key stored on ``WorkflowItemState``.
        state:     The projected status to match, including ``"outdated"``.
        tenant_id: Explicit tenant filter (uses the ``unscoped`` manager).
                   When ``None`` the tenant-scoped ``objects`` manager is used
                   and the caller must hold an active ``TenantContext``.
        item_id_field: Entity column matched against ``item_id``.
        use_initial_fallback: When ``True`` (the list-endpoint convention) an
            item without a ``WorkflowItemState`` row matches the type's
            initial state. Set ``False`` when the caller displays a ``None``
            state for such a row (the allocation view's element rows do).

    Returns:
        A ``Q`` object usable in ``.filter(...)`` — lazy, no rows in Python.
    """
    if tenant_id is not None:
        base = WorkflowItemState.unscoped.filter(tenant_id=tenant_id)
    else:
        base = WorkflowItemState.objects.all()
    base = base.filter(item_type=item_type)

    # Soft-delete overlay first: D-3 pins "outdated" to the lifecycle flag,
    # and it wins over any stored workflow state (same precedence as
    # current_states).
    if state == OUTDATED_STATUS:
        return Q(artifact__lifecycle_status=OUTDATED_STATUS)

    in_state = Exists(
        base.filter(item_id=OuterRef(item_id_field), current_state=state)
    )
    predicate = Q(in_state)
    if use_initial_fallback and state == initial_state(item_type):
        # Items with no WorkflowItemState row still project the preset's
        # initial state (see initial_state's docstring).
        predicate = predicate | ~Exists(base.filter(item_id=OuterRef(item_id_field)))
    # A soft-deleted item projects "outdated", never its stored state, so it
    # must not match a non-outdated status.
    return predicate & ~Q(artifact__lifecycle_status=OUTDATED_STATUS)


def stored_state_in_q(
    item_type: str,
    states: Iterable[str],
    *,
    tenant_id: UUID | str | None = None,
    item_id_field: str = "id",
    fallback_initial: bool = False,
) -> Q:
    """Return a ``Q`` matching a *stored* workflow state in *states*.

    Unlike :func:`projected_state_q` this applies **no** soft-delete overlay.
    It is the subquery form of "``WorkflowItemState.current_state`` is one of
    these names" — for filters defined over the raw engine state (e.g. the
    allocation view's ``open``/``locked`` columns, which look the name up in a
    set read from the workspace definition).

    Args:
        fallback_initial: When ``True`` an item without a ``WorkflowItemState``
            row also matches if :func:`initial_state` is in *states* (the same
            projection a caller that substitutes the preset initial state would
            apply). ``False`` (default) matches stored rows only.
    """
    names = [str(state) for state in states]
    if tenant_id is not None:
        base = WorkflowItemState.unscoped.filter(tenant_id=tenant_id)
    else:
        base = WorkflowItemState.objects.all()
    if not names:
        # An empty set matches nothing; ``item_id__in=[]`` would be falsy too,
        # but spelling the intent out keeps the caller's ``locked`` count at 0.
        return Q(pk__in=[])
    base = base.filter(item_type=item_type)
    predicate = Q(
        Exists(
            base.filter(item_id=OuterRef(item_id_field), current_state__in=names)
        )
    )
    if fallback_initial and initial_state(item_type) in names:
        predicate = predicate | ~Exists(base.filter(item_id=OuterRef(item_id_field)))
    return predicate


#: The full set of item types :func:`initial_state` can resolve -- i.e. every
#: type that carries a status/lifecycle-state concept at all (the ten types
#: whose ``status`` column Task 12 dropped). For callers that used to detect
#: "does this entity have a status" by checking for a ``status`` key/column on
#: the ORM row (now unreliable -- the column, and therefore any
#: ``obj.__dict__``-driven introspection of it, is gone) and must switch to a
#: static membership check instead (e.g.
#: ``mcp_server.tools.generic.GenericCrudToolGroup._to_dict``).
STATUS_TRACKED_ITEM_TYPES = frozenset({"Requirement", *_DEFAULT_PRESET_BY_ITEM_TYPE})

__all__ = [
    "STATUS_TRACKED_ITEM_TYPES",
    "current_state",
    "current_states",
    "initial_state",
    "item_ids_in_state",
    "latest_proposal_actor",
    "projected_state_q",
    "resolve_proposed_by",
    "stored_state_in_q",
    "workflow_version",
]
