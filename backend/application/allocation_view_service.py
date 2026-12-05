"""Flat allocation view for the connection-view renderers (P3, V10/B9).

One paged read object feeds every renderer (tree with requirements, two
columns, matrix, card graph): a flat row per Requirement and per
ArchitectureElement, with the fields a renderer needs. Pagination is
``page_size`` (default 200, max 500); counters are computed over the filtered
set, never over the page.

``kind="requirement"|"element"`` narrows **only** the returned page (V2/B-1) —
``meta`` still describes the whole filtered set, so a client can read the two
row kinds in two targeted calls without losing the counters. Every row carries
the persisted ``sort_key`` of its backing artifact (V2/B-2); element rows have
``None`` when no artifact row exists.

BE-01: filters, the deterministic order (``created_at, id`` — insertion order,
now pinned so offset pagination cannot overlap or skip) and ``LIMIT/OFFSET``
run in SQL. The counters are SQL ``COUNT(*)`` over the same filtered set. Only
the requested page is materialised, so cost no longer grows with workspace
size. The combined (``kind=None``) order stays "every requirement, then every
element"; that is why a window which starts inside the requirement block is
filled across two per-kind slices instead of one query.
"""
from __future__ import annotations

from uuid import UUID

from django.db.models import Exists, OuterRef, Q

from application.base import ServiceBase, ValidationError
from application.tier_ladder_service import TierLadderService
from auth_tenancy.context import AuthContext
from persistence.models import ArchitectureElement, Artifact, Requirement, TraceLink
from workflow import state_reader

_OPEN_FINAL_STATES = frozenset(
    {"approved", "done", "closed", "Freigegeben", "Abgelöst", "Archiviert"}
)

#: Row kinds the caller may restrict the page to (B-1). ``meta`` always counts
#: the full filtered set, never only the requested kind.
_KINDS = frozenset({None, "requirement", "element"})


class AllocationViewService(ServiceBase):
    """Return the flat allocation view for one workspace."""

    def list(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        allocated: bool | None = None,
        intent: str | None = None,
        kind: str | None = None,
        tier: str | None = None,
        type: str | None = None,
        category: str | None = None,
        state: str | None = None,
        element_subtree: UUID | None = None,
        q: str | None = None,
        open: bool | None = None,
        page_size: int = 200,
        offset: int = 0,
    ) -> dict:
        self._set_tenant_context(ctx)
        if page_size < 1 or page_size > 500:
            raise ValidationError("page_size must be between 1 and 500")
        if offset < 0:
            raise ValidationError("offset must be >= 0")
        if kind not in _KINDS:
            raise ValidationError("kind must be 'requirement' or 'element'")

        ladder = TierLadderService().get(workspace_id)
        names = {
            entry.tier_key: (entry.name or {}).get("en")
            or (entry.name or {}).get("de")
            or entry.tier_key
            for entry in ladder.entries
        }

        # BE-01: filters, counts and the page window are pushed into SQL. The
        # combined (``kind=None``) page keeps the historical order "every
        # requirement, then every element"; only the two per-kind slices are
        # limited in the database, so the caller never materialises the
        # workspace. The counters stay over the *filtered* set (not the page).
        subtree_ids: set[UUID] | None = None
        if element_subtree is not None:
            subtree_ids = self._subtree_ids(workspace_id, element_subtree)

        requirements_qs = self._requirement_queryset(
            workspace_id,
            ctx,
            allocated=allocated,
            intent=intent,
            category=category,
            tier=tier,
            type=type,
            state=state,
            q=q,
            open=open,
            subtree_ids=subtree_ids,
        )
        elements_qs = self._element_queryset(
            workspace_id,
            ctx,
            allocated=allocated,
            intent=intent,
            category=category,
            tier=tier,
            type=type,
            state=state,
            q=q,
            open=open,
            subtree_ids=subtree_ids,
        )

        requirement_count = requirements_qs.count()
        element_count = elements_qs.count()
        filtered_total = requirement_count + element_count

        # ``kind`` narrows the page only (B-1) — applied to the per-kind slice
        # below, never to the counters.
        if kind == "requirement":
            page_requirements = list(requirements_qs[offset : offset + page_size])
            page_elements: list[dict] = []
        elif kind == "element":
            page_requirements = []
            page_elements = list(elements_qs[offset : offset + page_size])
        elif offset < requirement_count:
            # Combined order is requirements-then-elements, so a window that
            # starts inside the requirement block may continue into elements.
            page_requirements = list(requirements_qs[offset : offset + page_size])
            remaining = page_size - len(page_requirements)
            page_elements = (
                list(elements_qs[:remaining]) if remaining > 0 else []
            )
        else:
            page_requirements = []
            start = offset - requirement_count
            page_elements = list(elements_qs[start : start + page_size])

        artifact_rows = {
            row["id"]: row
            for row in Artifact.unscoped.filter(
                id__in=[
                    # one lookup for both row kinds: requirement artifacts for
                    # `parent_id`/`sort_key`, element artifacts for `sort_key`
                    # (B-2 — elements sort by their persisted key too).
                    *(req["artifact_id"] for req in page_requirements),
                    *(row["artifact_id"] for row in page_elements),
                ]
            ).values("id", "parent_id", "sort_key")
        }
        allocation_by_artifact = {
            source_id: (target_id, link_id)
            for source_id, target_id, link_id in TraceLink.objects.filter(
                link_type="allocated-to",
                source_id__in=[req["artifact_id"] for req in page_requirements],
            ).values_list("source_id", "target_id", "id")
        }
        # The allocating element may sit outside this page (an allocation is not
        # a page-local fact), so resolve the page's targets explicitly instead
        # of relying on the element rows that happen to be in the window.
        target_artifact_ids = {
            target for target, _link in allocation_by_artifact.values()
        }
        element_by_artifact = (
            {
                row["artifact_id"]: row
                for row in ArchitectureElement.objects.filter(
                    artifact_id__in=target_artifact_ids
                ).values("id", "artifact_id")
            }
            if target_artifact_ids
            else {}
        )
        states = state_reader.current_states(
            "Requirement", (req["id"] for req in page_requirements)
        )
        element_states = state_reader.current_states(
            "ArchitectureElement", (row["id"] for row in page_elements)
        )
        frozen_by_type = _frozen_states(workspace_id)

        def _requirement_row(req: dict) -> dict:
            allocation = allocation_by_artifact.get(req["artifact_id"])
            target = allocation[0] if allocation else None
            element = element_by_artifact.get(target) if target else None
            artifact = artifact_rows.get(req["artifact_id"], {})
            current_state = states.get(str(req["id"])) or "draft"
            return {
                "kind": "requirement",
                "id": str(req["id"]),
                "artifact_id": str(req["artifact_id"]),
                "parent_id": (
                    str(artifact.get("parent_id")) if artifact.get("parent_id") else None
                ),
                "sort_key": artifact.get("sort_key"),
                "title": req["title"],
                "state": current_state,
                "tier_key": req["tier_key"],
                "tier_name": names.get(req["tier_key"]),
                "level": req["level"],
                "type": req["type"],
                "category": req["category"],
                "allocated_to": str(target) if target else None,
                "allocation_trace_link_id": allocation[1] if allocation else None,
                "element_id": str(element["id"]) if element else None,
                "allocation_intent": req["allocation_intent"],
                "locked": (
                    current_state
                    if current_state in frozen_by_type["Requirement"]
                    else None
                ),
                "findings": [],
                "group": None,
            }

        def _element_row(row: dict) -> dict:
            artifact = artifact_rows.get(row["artifact_id"], {})
            return {
                "kind": "element",
                "id": str(row["id"]),
                "artifact_id": str(row["artifact_id"]),
                "parent_id": str(row["parent_id"]) if row["parent_id"] else None,
                # B-2: the persisted ordering key of the backing artifact;
                # ``None`` (row sorts last) when no artifact row exists.
                "sort_key": artifact.get("sort_key"),
                "title": row["title"],
                "state": element_states.get(str(row["id"])),
                "tier_key": None,
                "tier_name": None,
                "level": None,
                "type": row["element_type"],
                "category": None,
                "allocated_to": None,
                "element_id": str(row["id"]),
                "allocation_intent": None,
                "locked": (
                    element_states.get(str(row["id"]))
                    if element_states.get(str(row["id"]))
                    in frozen_by_type["ArchitectureElement"]
                    else None
                ),
                "findings": [],
                "group": None,
            }

        rows = [_requirement_row(req) for req in page_requirements]
        rows.extend(_element_row(row) for row in page_elements)

        return {
            "results": rows,
            "meta": {
                "total": filtered_total,
                "unallocated": self._unallocated_count(
                    requirements_qs, allocated=allocated, requirement_count=requirement_count
                ),
                "locked": self._locked_count(
                    requirements_qs,
                    "Requirement",
                    frozen_by_type["Requirement"],
                    ctx,
                    requirement_count,
                    fallback_initial=True,
                )
                + self._locked_count(
                    elements_qs,
                    "ArchitectureElement",
                    frozen_by_type["ArchitectureElement"],
                    ctx,
                    element_count,
                    fallback_initial=False,
                ),
                # Every row is built with an empty ``findings`` list today, so
                # the filtered-set sum is exactly 0 (kept as a field for the
                # renderers' contract).
                "findings": 0,
                "page_size": page_size,
                "offset": offset,
            },
        }

    # ------------------------------------------------------------------
    # SQL-side filters and counters (BE-01)
    # ------------------------------------------------------------------

    @staticmethod
    def _allocation_exists():
        """``Exists`` over an ``allocated-to`` link from the row's artifact.

        ``allocated=True`` means "has at least one allocation", which is what
        the old in-Python ``allocated_to is not None`` check produced.
        """
        return Exists(
            TraceLink.objects.filter(
                link_type="allocated-to", source_id=OuterRef("artifact_id")
            )
        )

    def _subtree_ids(self, workspace_id: UUID, root_id: UUID) -> set[UUID]:
        """Return *root_id* and every descendant element id.

        One query over ``(id, parent_id)`` — the same shape the old in-Python
        BFS walked, but only when the filter is actually used.
        """
        rows = ArchitectureElement.objects.filter(
            artifact__workspace_id=workspace_id
        ).values("id", "parent_id")
        children: dict[UUID, list[UUID]] = {}
        for row in rows:
            if row["parent_id"] is not None:
                children.setdefault(row["parent_id"], []).append(row["id"])
        subtree: set[UUID] = set()
        frontier = [root_id]
        while frontier:
            current = frontier.pop()
            if current in subtree:
                continue
            subtree.add(current)
            frontier.extend(children.get(current, ()))
        return subtree

    def _requirement_queryset(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        allocated: bool | None,
        intent: str | None,
        category: str | None,
        tier: str | None,
        type: str | None,
        state: str | None,
        q: str | None,
        open: bool | None,
        subtree_ids: set[UUID] | None,
    ):
        """Filtered requirement rows as a lazy queryset (never materialised)."""
        qs = Requirement.objects.filter(workspace_id=workspace_id)
        if allocated is not None:
            allocation = self._allocation_exists()
            qs = qs.filter(allocation) if allocated else qs.filter(~allocation)
        if intent is not None:
            qs = qs.filter(allocation_intent=intent)
        if category is not None:
            qs = qs.filter(category=category)
        if tier is not None:
            qs = qs.filter(tier_key=tier)
        if type is not None:
            qs = qs.filter(type=type)
        if state is not None:
            qs = qs.filter(
                state_reader.projected_state_q(
                    "Requirement", state, tenant_id=ctx.tenant_id
                )
            )
        if open is not None:
            # Mirrors the old ``is_open = state not in _OPEN_FINAL_STATES``:
            # a soft-deleted row projects "outdated", which is not a final
            # state, so it always counts as open.
            closed = state_reader.stored_state_in_q(
                "Requirement", _OPEN_FINAL_STATES, tenant_id=ctx.tenant_id
            ) & ~Q(artifact__lifecycle_status=state_reader.OUTDATED_STATUS)
            qs = qs.filter(~closed) if open else qs.filter(closed)
        if q is not None:
            # Django escapes ``%``/``_`` for ``icontains``; case folding is the
            # database collation's, not Python's (equivalent for ASCII).
            qs = qs.filter(title__icontains=q)
        if subtree_ids is not None:
            allocated_into_subtree = Exists(
                TraceLink.objects.filter(
                    link_type="allocated-to",
                    source_id=OuterRef("artifact_id"),
                    target_id__in=ArchitectureElement.objects.filter(
                        id__in=subtree_ids
                    ).values_list("artifact_id", flat=True),
                )
            )
            qs = qs.filter(Q(allocated_into_subtree))
        return qs.values(
            "id",
            "artifact_id",
            "title",
            "type",
            "category",
            "level",
            "tier_key",
            "level_source",
            "allocation_intent",
        ).order_by("created_at", "id")

    def _element_queryset(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        allocated: bool | None,
        intent: str | None,
        category: str | None,
        tier: str | None,
        type: str | None,
        state: str | None,
        q: str | None,
        open: bool | None,
        subtree_ids: set[UUID] | None,
    ):
        """Filtered element rows as a lazy queryset (never materialised).

        The requirement-only filters make every element row ineligible (same
        rule the old ``matches`` predicate applied): an element has no
        allocation, tier or workflow-open concept of its own.
        """
        if (
            allocated is not None
            or intent is not None
            or category is not None
            or tier is not None
            or open is not None
        ):
            return ArchitectureElement.objects.none()
        qs = ArchitectureElement.objects.filter(artifact__workspace_id=workspace_id)
        if type is not None:
            qs = qs.filter(element_type=type)
        if state is not None:
            qs = qs.filter(
                state_reader.projected_state_q(
                    "ArchitectureElement",
                    state,
                    tenant_id=ctx.tenant_id,
                    # Element rows display ``None`` when they have no state row
                    # (see _element_row), so no initial-state fallback here.
                    use_initial_fallback=False,
                )
            )
        if q is not None:
            qs = qs.filter(title__icontains=q)
        if subtree_ids is not None:
            qs = qs.filter(id__in=subtree_ids)
        return qs.values(
            "id", "artifact_id", "parent_id", "title", "element_type"
        ).order_by("created_at", "id")

    def _unallocated_count(
        self,
        requirements_qs,
        *,
        allocated: bool | None,
        requirement_count: int,
    ) -> int:
        """Unallocated requirements within the *filtered* requirement set."""
        if not requirement_count:
            return 0
        if allocated is False:
            # The ``allocated=false`` filter already selected exactly these.
            return requirement_count
        if allocated is True:
            return 0
        return requirements_qs.filter(~self._allocation_exists()).count()

    @staticmethod
    def _locked_count(
        qs,
        item_type: str,
        frozen: set[str],
        ctx: AuthContext,
        count: int,
        *,
        fallback_initial: bool,
    ) -> int:
        """Rows of *qs* whose projected state freezes the artifact.

        ``fallback_initial`` mirrors the row builders: requirement rows
        substitute "draft" when they have no state row, element rows do not.
        """
        if not count or not frozen:
            return 0
        return (
            qs.filter(
                state_reader.stored_state_in_q(
                    item_type,
                    frozen,
                    tenant_id=ctx.tenant_id,
                    fallback_initial=fallback_initial,
                )
            )
            .exclude(artifact__lifecycle_status=state_reader.OUTDATED_STATUS)
            .count()
        )


def _frozen_states(workspace_id) -> dict[str, set[str]]:
    """Return the freeze-triggering workflow states per item type."""
    from workflow.definition_store import get_state_meta
    from workflow.services import get_workflow_json

    result: dict[str, set[str]] = {}
    for item_type in ("Requirement", "ArchitectureElement"):
        try:
            workflow_json = get_workflow_json(workspace_id, item_type)
        except Exception:  # noqa: BLE001 - no definition = nothing frozen
            result[item_type] = set()
            continue
        states = {
            state
            for state in (workflow_json or {}).get("states", [])
            if (get_state_meta(workflow_json, state) or {}).get("freeze_on_enter")
        }
        result[item_type] = states
    return result
