"""
COMP-TE-001 TraceLinkManager — TraceLink CRUD, validation, cycle detection.

leaf_id: COMP-TE-001_TraceLinkManager
req_id: REQ-L2-TE-001, REQ-L2-TE-002, REQ-L2-TE-003, REQ-L2-TE-009,
        REQ-L2-TE-010, REQ-L2-TE-011

Responsibilities:
- TraceLink CRUD with 8 link types (REQ-L2-TE-001)
- Eager cycle detection for single links via DFS (REQ-L2-TE-002)
- Atomic batch operations with Tarjan SCC cycle check at transaction end
  (REQ-L2-TE-003)
- Tenant isolation on all operations (REQ-L2-TE-011)
- Audit metadata capture: created_by, modified_by (REQ-L2-TE-010)
- Referential integrity via ORM CASCADE is enforced at DB level (REQ-L2-TE-009)

Interface contracts consumed:
- IF-TE-EXT-OUT-001: PersistenceLayer — Django ORM TraceLink entity
- IF-TE-EXT-OUT-002: validate_cross_tenant_boundary via TenantContext

Interface contracts exposed:
- IF-TE-INT-001 / IF-TE-INT-002: get_trace_links(workspace_id, filters)
- IF-TE-INT-003: validate_graph_integrity() -> ValidationResult

Architecture:
  docs/se/L1/Gesamtsystem/L2/TraceabilityEngineSystem/Components/
  COMP-TE-001_TraceLinkManager/L3_COMP-TE-001_TraceLinkManager_Architecture.md

Advisory-lock scope (L1-002)
----------------------------
Only the four methods that perform a graph read-decide-write over an *undetermined*
edge take the tenant advisory lock: ``create()``, ``batch_create()``,
``update()`` and ``delete()``. ``batch_delete()`` (bulk removal of an already
identified set of link ids) and the read-only ``validate_graph_integrity()`` are
deliberately **out of scope** for this slice — they are not given the lock here.
Do not expand that scope without a fresh concurrency/deadlock analysis (the
lock-ordering contract in ``persistence.advisory_locks`` applies to every new
caller).
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from persistence.advisory_locks import (
    TRACE_GRAPH_NAMESPACE,
    acquire_tenant_advisory_lock,
)
from persistence.models import Artifact, TraceLink
from persistence.tenancy import TenantContext
from traceability.audit.hierarchy import (
    HIERARCHY_LINK_TYPES,
    normalise_hierarchy_edge,
    recompute_requirement_levels,
)
from traceability.exceptions import (
    ContradictoryHierarchyLinkError,
    CrossTenantLinkError,
    CycleDetectedError,
    InvalidLinkTypeError,
    SelfLinkError,
    SourceNotFoundError,
    TargetNotFoundError,
)
from traceability.types import VALID_LINK_TYPES

# ---------------------------------------------------------------------------
# Link-type validation
# ---------------------------------------------------------------------------

def _validate_link_type(link_type: str) -> None:
    """Coarse fail-safe against the ``LinkType`` enum (REQ-L2-TE-001).

    **Not the authority.** Which link types a workspace accepts, and between
    which endpoint types, is decided by
    ``link_types.catalog.validate_link_pair`` before the call reaches here
    (``application.trace_link_service.TraceLinkService._check_link_pair``).
    ``VALID_LINK_TYPES`` is deliberately kept a superset of the catalog so
    this check can never reject a key the catalog just accepted; it exists
    only to stop an arbitrary string from a direct Layer-1 caller (the diagram
    and ICD reconcilers) reaching the CharField, which accepts anything.
    """
    if link_type not in VALID_LINK_TYPES:
        raise InvalidLinkTypeError(link_type)


# ---------------------------------------------------------------------------
# Cross-tenant guard (IF-TE-EXT-OUT-002)
# ---------------------------------------------------------------------------

def _validate_cross_tenant_boundary(source: Artifact, target: Artifact) -> None:
    """Reject links whose endpoints belong to different tenants.

    REQ-L2-TE-011 / IF-TE-EXT-OUT-002. Fail-closed: if tenant IDs cannot be
    compared (None), the link is rejected.
    """
    if source.tenant_id != target.tenant_id:
        raise CrossTenantLinkError()


# ---------------------------------------------------------------------------
# Cycle detection helpers
# ---------------------------------------------------------------------------

def _build_adjacency_from_edges(
    edges: Iterable[tuple[uuid.UUID, uuid.UUID]],
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Build an adjacency list from bare ``(source_id, target_id)`` pairs.

    Cycle detection only ever reads the two FK id columns (see
    :func:`_dfs_has_cycle_to`), so every write-path caller (create(),
    batch_create(), validate_graph_integrity() — #629) feeds this from a
    ``values_list()`` query instead of materializing whole ``TraceLink``
    objects (with their wide pgvector embedding) per existing link.
    """
    adj: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for source_id, target_id in edges:
        adj[source_id].append(target_id)
    return adj


def _build_adjacency_by_link_type(
    edges: Iterable[tuple[str, uuid.UUID, uuid.UUID]],
) -> dict[str, dict[uuid.UUID, list[uuid.UUID]]]:
    """Group ``(link_type, source_id, target_id)`` rows into per-type graphs.

    H-234: the link types are semantically distinct directed graphs (see the
    scoping note in :meth:`TraceLinkManager.create`), so a cycle check must
    never merge them. One query can feed every per-type Tarjan run.
    """
    by_type: dict[str, dict[uuid.UUID, list[uuid.UUID]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for link_type, source_id, target_id in edges:
        by_type[link_type][source_id].append(target_id)
    return by_type


def _dfs_has_cycle_to(
    start: uuid.UUID,
    goal: uuid.UUID,
    adj: dict[uuid.UUID, list[uuid.UUID]],
) -> bool:
    """Return True if there is any path from *start* to *goal* in *adj*.

    Used for eager single-link cycle check (REQ-L2-TE-002):
    Before adding edge (source→target) we check if target already reaches
    source — that would form a cycle.
    """
    visited: set[uuid.UUID] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(adj.get(node, []))
    return False


def _dfs_find_path(
    start: uuid.UUID,
    goal: uuid.UUID,
    adj: dict[uuid.UUID, list[uuid.UUID]],
) -> list[uuid.UUID] | None:
    """Return one node path ``start -> ... -> goal`` (inclusive), or None.

    Same O(V+E) traversal as :func:`_dfs_has_cycle_to`, but keeps a parent map
    so the cycle can be *reported* instead of only rejected (#2460: the bare
    "Cycle detected" sent users hunting for an edge they could not see).
    """
    parent: dict[uuid.UUID, uuid.UUID | None] = {start: None}
    stack = [start]
    while stack:
        node = stack.pop()
        if node == goal:
            path = [node]
            while parent[path[-1]] is not None:
                path.append(parent[path[-1]])  # type: ignore[arg-type]
            return list(reversed(path))
        for neighbour in adj.get(node, []):
            if neighbour not in parent:
                parent[neighbour] = node
                stack.append(neighbour)
    return None


def _tarjan_find_cycle(
    adj: dict[uuid.UUID, list[uuid.UUID]],
) -> list[uuid.UUID] | None:
    """Tarjan SCC algorithm — return a cycle path or None.

    O(V+E) complexity (REQ-L2-TE-003, ADR-TE-03).
    Returns the nodes of the first detected SCC with size > 1 (cycle).
    """
    index_counter = [0]
    stack: list[uuid.UUID] = []
    on_stack: set[uuid.UUID] = set()
    index: dict[uuid.UUID, int] = {}
    lowlink: dict[uuid.UUID, int] = {}
    cycle_found: list[list[uuid.UUID]] = []

    all_nodes = set(adj.keys())
    for neighbors in adj.values():
        all_nodes.update(neighbors)

    def strongconnect(v: uuid.UUID) -> None:
        index[v] = lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)

        for w in adj.get(v, []):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])

        if lowlink[v] == index[v]:
            scc: list[uuid.UUID] = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                cycle_found.append(scc)

    for node in all_nodes:
        if node not in index:
            strongconnect(node)
        if cycle_found:
            break

    if cycle_found:
        return cycle_found[0]
    return None


def _format_cycle_path(cycle: list[uuid.UUID]) -> str:
    """Format a cycle as a human-readable path string."""
    parts = [str(n) for n in cycle]
    return " -> ".join(parts) + " -> " + parts[0]


# ---------------------------------------------------------------------------
# Public component class
# ---------------------------------------------------------------------------

class TraceLinkManager:
    """COMP-TE-001: TraceLink CRUD, validation, and cycle detection.

    All write methods are designed to be called inside an atomic transaction
    by the caller (or the batch helpers below). The manager never opens its
    own transaction — atomicity is delegated to the caller or to
    persistence.transactions.atomic_transaction.

    REQ-L2-TE-001 / REQ-L2-TE-002 / REQ-L2-TE-003 / REQ-L2-TE-009
    REQ-L2-TE-010 / REQ-L2-TE-011
    """

    def _filtered_queryset(
        self,
        workspace_id: uuid.UUID | None = None,
        filters: dict[str, Any] | None = None,
        link_type: str | None = None,
    ) -> QuerySet[TraceLink]:
        """Shared filter-building for get_trace_links()/get_trace_links_queryset().

        Review fix (F7, follow-up to #571): ``embedding`` (a wide pgvector
        VectorField) is deferred here — for *every* caller, not just the
        paginated REST listing — because ``get_trace_links()`` used to also be
        called eagerly, tenant-wide (no workspace filter), on every single
        ``create()``. Fetching the full vector for every existing link on
        every write was the same OOM shape as #571, just on the write path.
        ``create()`` no longer calls this method at all (it builds the
        cycle-detection adjacency from a bare ``values_list("source_id",
        "target_id")``), but the ``defer`` stays: it is correct for every
        remaining caller for the same reason. No known caller of
        ``get_trace_links()`` reads ``.embedding`` — the only two reads in
        this codebase (``application/trace_link_service.py`` similarity
        search) go through ``TraceLinkManager.get()``/an explicit
        ``CosineDistance`` queryset, not this method. Pinned by
        ``traceability/tests/test_trace_link_create_query_571.py``.
        """
        qs = TraceLink.objects.all()  # TenantManager applies tenant filter
        if workspace_id is not None:
            qs = qs.filter(source__workspace_id=workspace_id)
        if link_type is not None:
            qs = qs.filter(link_type=link_type)
        if filters:
            qs = qs.filter(**filters)
        return qs.defer("embedding")

    # IF-TE-INT-001 / IF-TE-INT-002
    def get_trace_links(
        self,
        workspace_id: uuid.UUID | None = None,
        filters: dict[str, Any] | None = None,
        link_type: str | None = None,
    ) -> list[TraceLink]:
        """Return TraceLinks for the active tenant, optionally filtered.

        IF-TE-INT-001 (QueryEngine): workspace_id + generic filters.
        IF-TE-INT-002 (CoverageCalculator): link_type shorthand.

        Eager (materializes the full result set) — callers that need graph
        traversal or cycle detection over the whole set. Paginated REST
        listings must use :meth:`get_trace_links_queryset` instead (#571).

        #1390: the rows are ordered by ``(created_at, id)`` — the same order
        :meth:`get_trace_links_queryset` pins for the workspace-level listing.
        This method backs the ``GET /api/v1/tracelinks/?artifact_id=...``
        branch too, which merges two of these results (upstream + downstream)
        into one in-memory list that DRF then slices: without an ORDER BY the
        page windows of that listing were only accidentally stable, and no
        ``UnorderedObjectListWarning`` can fire for a Python sequence.
        """
        qs = self._filtered_queryset(
            workspace_id=workspace_id, filters=filters, link_type=link_type
        )
        return list(
            qs.select_related("source", "target").order_by("created_at", "id")
        )

    # Fix #571: lazy variant for paginated listing endpoints.
    def get_trace_links_queryset(
        self,
        workspace_id: uuid.UUID | None = None,
        filters: dict[str, Any] | None = None,
        link_type: str | None = None,
    ) -> QuerySet[TraceLink]:
        """Lazy (un-evaluated) variant of :meth:`get_trace_links`.

        Fix #571: ``GET /api/v1/tracelinks/?workspace_id=...`` used to call
        ``get_trace_links()``, which materializes *every* matching row —
        including ``select_related("source", "target")`` and the wide pgvector
        ``embedding`` VectorField per row — before pagination ever gets a
        chance to slice it. At ~2000 links in a workspace that OOM-killed the
        worker (512 MB container limit) regardless of the requested
        ``page_size``, since the whole set was already in memory by the time
        pagination ran.

        This method returns the queryset itself (no ``list()``) — ``embedding``
        is already deferred by :meth:`_filtered_queryset` (F7) — so a caller
        can pass it straight to DRF's paginator, which pushes ``LIMIT``/
        ``OFFSET`` down to the database — memory cost becomes O(page_size),
        not O(N). No ``select_related`` here either: dict-based list
        serialization only needs the plain FK id columns (``source_id``/
        ``target_id``), not the related Artifact rows.
        """
        qs = self._filtered_queryset(
            workspace_id=workspace_id, filters=filters, link_type=link_type
        )
        return qs.order_by("created_at", "id")

    # IF-TE-EXT-IN-003: create
    @transaction.atomic
    def create(
        self,
        source_id: uuid.UUID,
        target_id: uuid.UUID,
        link_type: str,
        created_by_id: uuid.UUID | None = None,
        rationale: str = "",
    ) -> TraceLink:
        """Create a single TraceLink with full validation.

        Performs:
        1. Link-type validation (REQ-L2-TE-001)
        2. Self-link guard (DATA-05, finding 157)
        3. Source/Target existence check (REQ-L2-TE-001)
        4. Cross-tenant guard (REQ-L2-TE-011)
        5. Eager cycle detection via DFS (REQ-L2-TE-002)
        6. Persist (REQ-L2-TE-001, audit: REQ-L2-TE-010)

        *rationale* (Q1.6) is optional free text explaining why these two
        artifacts are linked; it is stored verbatim (sanitization happens at
        the transport boundary) and defaults to "".

        ADR-005: creating a ``decomposes``/``derives-from`` link is a hierarchy
        change, so the derived ``Requirement.level`` of both endpoints (and of
        whatever hangs below them) is recomputed. This path used to write the
        link and nothing else, which is one of the three ways the field could
        silently go stale.

        ADR-005: the new ``@transaction.atomic`` is what makes that promise
        hold. Without it, ``link.save()`` would commit and a failing derivation
        would leave the edge persisted with a stale level — a fail-open hole
        that reintroduces exactly the defect the recompute exists to remove.
        Nesting inside a caller's existing transaction (``TraceLinkService``
        already wraps this) is a savepoint, so this is additive.

        L1-002 (concurrency): the advisory lock is taken *before the first
        read*. Under READ COMMITTED two transactions could otherwise both read
        a graph with no A→B edge, both pass the DFS/Tarjan cycle check, and
        both commit (A→B and B→A), closing a cycle. The tenant-scoped advisory
        lock serialises the read-decide-write window. The four advisory-locked
        methods (create/batch_create/update/delete) use the same lock family;
        ``batch_delete`` and ``validate_graph_integrity`` are out of scope (see
        the module docstring). ``persistence.advisory_locks`` documents the
        ordering rule vs. the workflow row lock (advisory first, row lock second
        — never reversed).
        """
        _validate_link_type(link_type)

        # DATA-05 (finding 157): a link from an artifact to itself carries no
        # information and makes every graph traversal treat the artifact as its
        # own ancestor/descendant. Rejected here, before any DB round-trip; the
        # same invariant is enforced at the DB level by ck_tracelink_no_self_link
        # so a raw ORM insert cannot bypass it either.
        if source_id == target_id:
            raise SelfLinkError(source_id)

        tenant_id = TenantContext.get_tenant()
        # L1-002: must precede the first read (the Artifact lookups below).
        # @transaction.atomic on this method keeps the xact-scoped lock until
        # the edge (and any hierarchy level recompute) is committed; a nesting
        # caller's outer transaction keeps it even longer, which is safe.
        acquire_tenant_advisory_lock(tenant_id, namespace=TRACE_GRAPH_NAMESPACE)

        # Fetch source and target using unscoped to allow explicit tenant check
        try:
            source = Artifact.unscoped.get(pk=source_id)
        except Artifact.DoesNotExist as exc:
            raise SourceNotFoundError(source_id) from exc

        try:
            target = Artifact.unscoped.get(pk=target_id)
        except Artifact.DoesNotExist as exc:
            raise TargetNotFoundError(target_id) from exc

        _validate_cross_tenant_boundary(source, target)

        # Verify tenant context matches source (defense-in-depth)
        if str(source.tenant_id) != str(tenant_id):
            raise CrossTenantLinkError()

        # Eager cycle detection: does target already reach source?
        # Scoped to this link_type only — the 8 relation types are semantically
        # distinct directed graphs (e.g. "allocated-to" Requirement->ArchitectureElement
        # combined with "decomposes" and "derives-from" edges produces coincidental
        # paths that are not real domain cycles; mixing them made the textbook
        # decomposition pattern "derive a child requirement and allocate it to the
        # same ArchitectureElement its parent is already allocated to" falsely
        # rejected as a cycle).
        #
        # Only the two FK id columns are read (_build_adjacency_from_edges ->
        # _dfs_has_cycle_to), so this uses values_list() rather than the eager
        # get_trace_links(). That method adds select_related("source",
        # "target"), which made every single link creation materialize *two
        # joined Artifact rows per existing link of this type* — pure waste
        # here, and quadratic over a bulk import or a demo seed (the #571 F7
        # write-path shape, one layer deeper: F7 removed the embedding column,
        # this removes the Artifact joins).
        edges = TraceLink.objects.filter(link_type=link_type).values_list(
            "source_id", "target_id"
        )
        adj = _build_adjacency_from_edges(edges)
        cycle_path = _dfs_find_path(target_id, source_id, adj)
        if cycle_path is not None:
            # #2460: name the existing chain that closes the cycle. The ids are
            # Artifact ids (the link columns), not the entity ids a REST read
            # returns -- that is why a manual TraceLink search for the entity
            # ids finds nothing even when the cycle is real.
            raise CycleDetectedError(
                link_type,
                _format_cycle_path([source_id, *cycle_path[:-1]]),
            )

        # Issue #1021: the check above is deliberately scoped to ONE link type,
        # and that scoping is exactly what let the contradictory combination
        # through. `decomposes` (parent -> child) and `derives-from`
        # (child -> parent) are the two spellings of one hierarchy fact: on the
        # same object pair in the same direction each is a DAG on its own, but
        # the *normalised union* of the two carries both (a, b) and (b, a) —
        # a cycle in which every involved Requirement is its own ancestor.
        # root/leaf classification (TRACE-P1/VERIF-P8) then returns nothing at
        # all for that component, so the audit silently stops reporting instead
        # of blocking. Rejected at the write path, on the union graph.
        if link_type in HIERARCHY_LINK_TYPES:
            self._reject_hierarchy_contradiction(
                source_id=source_id, target_id=target_id, link_type=link_type
            )

        link = TraceLink(
            source=source,
            target=target,
            link_type=link_type,
            tenant_id=tenant_id,
            rationale=rationale or "",
        )
        if created_by_id is not None:
            link.created_by_id = created_by_id
            link.modified_by_id = created_by_id
        link.save()
        if link_type in HIERARCHY_LINK_TYPES:
            # ADR-005: re-derive the cascade level. Both endpoints, not just the
            # child: adding a parent edge can also change where the *parent*
            # sits (it may gain a hierarchy parent of its own through the
            # `derives-from` inverse spelling), and the derivation closes over
            # ancestors and descendants anyway, so the seed set is the cheap
            # part. No-op for non-Requirement endpoints.
            recompute_requirement_levels([source_id, target_id])
        return link

    def _reject_hierarchy_contradiction(
        self,
        *,
        source_id: uuid.UUID,
        target_id: uuid.UUID,
        link_type: str,
        exclude_link_id: uuid.UUID | None = None,
    ) -> None:
        """Reject a hierarchy write that would close a cycle in the union graph.

        Issue #1021. Normalises every existing hierarchy link (both link types,
        see :mod:`traceability.audit.hierarchy`) into the ``(parent_id,
        child_id)`` orientation and runs the same DFS the per-type check above
        uses — only now over ``PARENT_TO_CHILD_LINK_TYPES ∪
        CHILD_TO_PARENT_LINK_TYPES``, so a cycle whose two halves carry
        different link types is visible.

        The direct contradictory pair is called out by name in the raised
        error (both links are known); a longer mixed cycle is reported as a
        cycle, with the pair that closes it.

        Read cost is one ``values_list`` over the tenant's hierarchy links —
        the same O(N) shape the per-type check above already pays on every
        write, and the alternative (a fully targeted pair lookup only) would
        not see a longer cycle at all.

        *exclude_link_id* is set by :meth:`update`: the edge being retyped is
        about to disappear from the union in its old spelling, so counting it
        would reject a legitimate ``derives-from`` -> ``decomposes`` retype of
        the very same pair as a self-contradiction.
        """
        normalised = normalise_hierarchy_edge(link_type, source_id, target_id)
        if normalised is None:  # pragma: no cover — caller guards on membership
            return
        parent_id, child_id = normalised

        edges: list[tuple[uuid.UUID, uuid.UUID]] = []
        conflict: tuple[uuid.UUID, uuid.UUID, str] | None = None
        rows = TraceLink.objects.filter(
            link_type__in=HIERARCHY_LINK_TYPES
        ).values_list("source_id", "target_id", "link_type")
        if exclude_link_id is not None:
            rows = rows.exclude(pk=exclude_link_id)
        for existing_source, existing_target, existing_type in rows:
            existing = normalise_hierarchy_edge(
                existing_type, existing_source, existing_target
            )
            if existing is None:  # pragma: no cover — filtered above
                continue
            edges.append(existing)
            if existing == (child_id, parent_id):
                conflict = (existing_source, existing_target, existing_type)

        adjacency = _build_adjacency_from_edges(edges)
        if not _dfs_has_cycle_to(child_id, parent_id, adjacency):
            return

        conflict_source, conflict_target, conflict_type = (
            conflict if conflict is not None else (child_id, parent_id, link_type)
        )
        raise ContradictoryHierarchyLinkError(
            link_type=link_type,
            source_id=source_id,
            target_id=target_id,
            conflicting_link_type=conflict_type,
            conflicting_source_id=conflict_source,
            conflicting_target_id=conflict_target,
        )

    # IF-TE-EXT-IN-003: read
    def get(self, link_id: uuid.UUID) -> TraceLink:
        """Retrieve a single TraceLink (tenant-scoped).

        REQ-L2-TE-011: not found = "TraceLink not found" from perspective of
        wrong-tenant caller.
        """
        return TraceLink.objects.get(pk=link_id)

    # IF-TE-EXT-IN-003: update
    @transaction.atomic
    def update(
        self,
        link_id: uuid.UUID,
        link_type: str | None = None,
        modified_by_id: uuid.UUID | None = None,
    ) -> TraceLink:
        """Update link_type on an existing TraceLink.

        REQ-L2-TE-010: modified_by / modified_at are captured.

        H-233: changing a link's type moves the edge into a different directed
        graph, so the same graph checks :meth:`create` runs are applied for the
        NEW type: eager cycle detection (does the target already reach the
        source among that type's edges?) and, for hierarchy types, the
        normalised-union contradiction check (#1021). The edge under update is
        excluded from both checks because its old-type edge disappears with
        this write. A change into or out of a hierarchy type also re-derives
        ``Requirement.level`` for both endpoints (ADR-005) — a ``decomposes``
        edge that becomes ``references`` stops being a parent relation, so the
        child's level must drop back.

        L1-002: changing a link's type changes which directed graph the edge
        belongs to, so this is a graph mutation. The advisory lock is taken
        before the row is read; ``@transaction.atomic`` is required for the
        transaction-scoped lock to survive past the lock statement (without it
        PostgreSQL would drop the lock immediately and the guard would be a
        no-op). Nesting inside a caller's transaction is a savepoint.
        """
        tenant_id = TenantContext.get_tenant()
        acquire_tenant_advisory_lock(tenant_id, namespace=TRACE_GRAPH_NAMESPACE)
        link = TraceLink.objects.get(pk=link_id)
        old_link_type = link.link_type
        type_changed = link_type is not None and link_type != old_link_type
        if type_changed:
            _validate_link_type(link_type)
            source_id, target_id = link.source_id, link.target_id
            edges = (
                TraceLink.objects.filter(link_type=link_type)
                .exclude(pk=link.id)
                .values_list("source_id", "target_id")
            )
            adj = _build_adjacency_from_edges(edges)
            cycle_path = _dfs_find_path(target_id, source_id, adj)
            if cycle_path is not None:
                raise CycleDetectedError(
                    link_type,
                    _format_cycle_path([source_id, *cycle_path[:-1]]),
                )
            if link_type in HIERARCHY_LINK_TYPES:
                self._reject_hierarchy_contradiction(
                    source_id=source_id,
                    target_id=target_id,
                    link_type=link_type,
                    exclude_link_id=link.id,
                )
            link.link_type = link_type
        elif link_type is not None:
            _validate_link_type(link_type)
        if modified_by_id is not None:
            link.modified_by_id = modified_by_id
        link.save(update_fields=["link_type", "modified_by", "modified_at", "version"])
        if type_changed and (
            old_link_type in HIERARCHY_LINK_TYPES
            or link.link_type in HIERARCHY_LINK_TYPES
        ):
            recompute_requirement_levels([source_id, target_id])
        return link

    # IF-TE-EXT-IN-003: delete
    @transaction.atomic
    def delete(self, link_id: uuid.UUID) -> None:
        """Delete a TraceLink (tenant-scoped).

        REQ-L2-TE-011: raises DoesNotExist if not in active tenant.

        ADR-005: removing a ``decomposes``/``derives-from`` link is a hierarchy
        change too — the child loses a parent and the parent may become a root —
        so the derived ``Requirement.level`` of both endpoints is recomputed.
        The row is read before the delete because afterwards its link type and
        endpoints are gone. ``@transaction.atomic`` (ADR-005) keeps the delete
        and the re-derivation all-or-nothing, for the same reason as ``create``.

        L1-002: a delete removes an edge from the tenant graph and re-derives
        hierarchy levels, so it joins the same advisory-lock family as the
        other graph mutations. The lock precedes the row read; the method's
        ``@transaction.atomic`` holds it until the delete and re-derivation
        commit.
        """
        tenant_id = TenantContext.get_tenant()
        acquire_tenant_advisory_lock(tenant_id, namespace=TRACE_GRAPH_NAMESPACE)
        link = TraceLink.objects.get(pk=link_id)
        link_type, source_id, target_id = link.link_type, link.source_id, link.target_id
        link.delete()
        if link_type in HIERARCHY_LINK_TYPES:
            recompute_requirement_levels([source_id, target_id])

    # IF-TE-EXT-IN-003: batch
    @transaction.atomic
    def batch_create(
        self,
        items: list[dict],
        created_by_id: uuid.UUID | None = None,
    ) -> list[TraceLink]:
        """Atomically create multiple TraceLinks with Tarjan cycle check.

        REQ-L2-TE-003:
        - All links are validated and persisted inside one transaction.
        - Tarjan SCC is run once at the end.
        - Any error (validation or cycle) triggers a full rollback.

        items: list of {source_id, target_id, link_type}

        ADR-005: hierarchy links re-derive ``Requirement.level`` for their
        endpoints once, after the whole batch has been written, so a batch that
        builds a chain (``A decomposes B``, ``B decomposes C``) derives the
        final, consistent answer in one pass instead of an intermediate one per
        link. The derivation runs inside this method's transaction, so the
        Tarjan rollback below also undoes it.
        """
        tenant_id = TenantContext.get_tenant()
        # L1-002: serialise the whole read-decide-write window. The Tarjan check
        # at the end of this batch reads the graph *after* the inserts below;
        # without the lock two batches on the same tenant could each see an
        # acyclic snapshot and together commit a cycle.
        acquire_tenant_advisory_lock(tenant_id, namespace=TRACE_GRAPH_NAMESPACE)
        created: list[TraceLink] = []
        hierarchy_seeds: list[uuid.UUID] = []

        for item in items:
            link_type = item["link_type"]
            source_id = uuid.UUID(str(item["source_id"]))
            target_id = uuid.UUID(str(item["target_id"]))

            _validate_link_type(link_type)

            # DATA-05 (finding 157): reject self-links in the batch path too —
            # batch_create is the bulk write entry point and must not let a
            # self-edge through to the DB CHECK (which would roll back the whole
            # batch with an opaque IntegrityError instead of a domain error).
            if source_id == target_id:
                raise SelfLinkError(source_id)

            try:
                source = Artifact.unscoped.get(pk=source_id)
            except Artifact.DoesNotExist as exc:
                raise SourceNotFoundError(source_id) from exc

            try:
                target = Artifact.unscoped.get(pk=target_id)
            except Artifact.DoesNotExist as exc:
                raise TargetNotFoundError(target_id) from exc

            _validate_cross_tenant_boundary(source, target)
            if str(source.tenant_id) != str(tenant_id):
                raise CrossTenantLinkError()

            link = TraceLink(
                source=source,
                target=target,
                link_type=link_type,
                tenant_id=tenant_id,
            )
            if created_by_id is not None:
                link.created_by_id = created_by_id
                link.modified_by_id = created_by_id
            link.save()
            created.append(link)
            if link_type in HIERARCHY_LINK_TYPES:
                hierarchy_seeds.extend((source_id, target_id))

        # Tarjan SCC per link type at transaction end (REQ-L2-TE-003).
        # H-234: create() scopes its cycle check to ONE link type because the
        # relation types are semantically distinct directed graphs (see the
        # #1021 note in create()); a Tarjan run over the mixed graph here
        # reintroduced exactly the cross-type false positives that scoping
        # removes (e.g. the textbook `A decomposes B` + `B derives-from A`
        # pair reads as B -> A -> B when the types are merged, though it is
        # one consistent hierarchy fact). Only the types written by this
        # batch are re-checked: a NEW cycle must contain a NEW edge, so a
        # type untouched by the batch cannot have gained one.
        # #629: values_list(), not list(TraceLink.objects.all()) -- cycle
        # detection only reads the FK id columns, so materializing full
        # TraceLink rows (with their wide pgvector embedding) here was the
        # same OOM shape as #571, on every batch_create() call.
        batch_types = {link.link_type for link in created}
        edges = TraceLink.objects.filter(link_type__in=batch_types).values_list(
            "link_type", "source_id", "target_id"
        )
        for cycle_type, adj in _build_adjacency_by_link_type(edges).items():
            cycle = _tarjan_find_cycle(adj)
            if cycle:
                path = _format_cycle_path(cycle)
                # Raising here triggers the @atomic rollback
                raise CycleDetectedError(link_type=cycle_type, cycle_path=path)

        if hierarchy_seeds:
            recompute_requirement_levels(hierarchy_seeds)
        return created

    @transaction.atomic
    def batch_delete(self, link_ids: list[uuid.UUID]) -> int:
        """Atomically delete multiple TraceLinks.

        REQ-L2-TE-003: partial failure rolls back all deletes.
        Returns the number of deleted links.

        ADR-005: hierarchy links among the deleted set re-derive
        ``Requirement.level`` for their endpoints, once, after the batch. This
        is the path ``cascade_delete_trace_links`` takes, so deleting an
        Requirement also re-levels the Requirements that were its children.
        """
        count = 0
        hierarchy_seeds: list[uuid.UUID] = []
        # AUD-012: ONE query for the whole set instead of one per id. The
        # tenant-scoped manager keeps the tenant isolation contract: an id that
        # is missing or belongs to another tenant is absent from the map and
        # still raises TraceLink.DoesNotExist, exactly like the per-id get().
        links_by_id = {
            link.id: link for link in TraceLink.objects.filter(id__in=link_ids)
        }
        for link_id in link_ids:
            link = links_by_id.get(link_id)
            if link is None:
                raise TraceLink.DoesNotExist(
                    f"TraceLink matching query does not exist: {link_id}"
                )
            if link.link_type in HIERARCHY_LINK_TYPES:
                hierarchy_seeds.extend((link.source_id, link.target_id))
            link.delete()
            count += 1
        if hierarchy_seeds:
            recompute_requirement_levels(hierarchy_seeds)
        return count

    # IF-TE-INT-003
    def validate_graph_integrity(self) -> dict:
        """Check full tenant graph for cycles (called by QueryEngine).

        IF-TE-INT-003. Returns a dict with 'valid' bool and optional 'cycle_path'.
        """
        # #629: see the identical values_list() note in batch_create() above.
        edges = TraceLink.objects.all().values_list("source_id", "target_id")
        adj = _build_adjacency_from_edges(edges)
        cycle = _tarjan_find_cycle(adj)
        if cycle:
            return {"valid": False, "cycle_path": _format_cycle_path(cycle)}
        return {"valid": True, "cycle_path": None}


__all__ = ["TraceLinkManager"]
