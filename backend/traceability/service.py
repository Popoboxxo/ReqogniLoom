"""
ARCH-L1-007 TraceabilityEngine — Read-model service (recursive CTE queries).

leaf_id: COMP-TE-002_QueryEngine (read-model extension)
req_id:  REQ-L2-TE-019

This module provides higher-level *read-model* graph queries built directly on
PostgreSQL recursive CTEs (Postgres 14+). It complements ``query_engine.py``
(neighbor / transitive-hull queries) with:

- ``impact_analysis`` — reachability with per-node path + depth tracking and a
  cycle guard, enriched with domain title/uid via a single batched query.
- ``find_path``       — shortest path(s) between two artifacts (BFS-style CTE).
- ``detect_cycles``   — enumerate cycles in a workspace's trace graph.

All queries are tenant-scoped: ``tenant_id`` is applied inside every CTE so no
row from another tenant can ever leak (multi-tenancy, REQ-L2-TE-011).

Performance:
- ``max_depth`` is hard-capped by the caller (REST layer) at 20 to prevent
  runaway recursion; this module additionally clamps it defensively.
- Enrichment fetches Artifact + domain-entity rows with ``artifact_id__in``
  batches — never per node (no N+1).

Public import surface:
    from traceability.service import (
        ImpactNode, TracePath,
        impact_analysis, find_path, detect_cycles,
    )
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from django.db import connection

from persistence.tenancy import TenantContextNotSetError
from traceability.types import VALID_LINK_TYPES

logger = logging.getLogger(__name__)

# Defensive hard cap (the REST layer also enforces this — REQ-L2-TE-019).
MAX_DEPTH_CAP = 20
DEFAULT_MAX_DEPTH = 10
DEFAULT_LIMIT = 200
MAX_LIMIT = 1000

# REQ-L2-TE-019 / Task 3.2a: hard cap on the number of artifact_ids a single
# ``resolve`` call may request, mirroring the impact/path row caps above.
RESOLVE_BATCH_LIMIT = 200


# ---------------------------------------------------------------------------
# Result dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ImpactNode:
    """A single artifact reachable from the impact-analysis start node."""

    artifact_id: str
    artifact_type: str          # from Artifact.artifact_type
    title: str                  # from the backing domain entity
    uid: str | None          # from the backing domain entity (may be None)
    link_type: str              # the link type that led to this node
    depth: int                  # hops from the start node (>= 1)
    path: list[str] = field(default_factory=list)  # artifact_ids start -> node

    def to_dict(self) -> dict:
        return {
            "artifact_id": self.artifact_id,
            "artifact_type": self.artifact_type,
            "title": self.title,
            "uid": self.uid,
            "link_type": self.link_type,
            "depth": self.depth,
            "path": self.path,
        }


@dataclass
class TracePath:
    """A single path between two artifacts (list of artifact_ids)."""

    nodes: list[str]
    length: int

    def to_dict(self) -> dict:
        return {"nodes": self.nodes, "length": self.length}


@dataclass
class ResolvedArtifact:
    """Result of resolving one ``Artifact.id`` to its backing domain entity.

    Task 3.2a (UI-Konzept Vollrollout): the trace graph (TraceLink,
    impact_analysis) is keyed by ``Artifact.id`` while detail routes take
    domain-entity ids (Requirement.id, Adr.id, ...). ``resolved=False`` means
    *artifact_id* does not exist, is not visible to the caller's tenant, or
    has no backing domain row (e.g. deleted) — the frontend keeps such
    entries visible-but-not-clickable rather than treating this as an error.
    """

    artifact_id: str
    resolved: bool
    entity_type: str | None = None
    entity_id: str | None = None
    #: Human-readable label of the backing domain row (issue #2344). Empty
    #: when the entity type carries neither ``title`` nor ``uid`` (MainGoal
    #: has ``content``), so the caller falls back to the short artifact id.
    title: str = ""
    #: Local readable key (``REQ-L1-007``) when the model has a ``uid`` column.
    uid: str | None = None

    def to_dict(self) -> dict:
        return {
            "artifact_id": self.artifact_id,
            "resolved": self.resolved,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "title": self.title,
            "uid": self.uid,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clamp_depth(max_depth: int) -> int:
    if max_depth is None or max_depth < 1:
        return DEFAULT_MAX_DEPTH
    return min(int(max_depth), MAX_DEPTH_CAP)


def _clamp_limit(limit: int) -> int:
    if limit is None or limit < 1:
        return DEFAULT_LIMIT
    return min(int(limit), MAX_LIMIT)


def _validate_link_types(link_types: list[str] | None) -> list[str] | None:
    """Return a cleaned link_types list, or None. Unknown values are dropped."""
    if not link_types:
        return None
    cleaned = [lt for lt in link_types if lt in VALID_LINK_TYPES]
    return cleaned or None


def _enrich(artifact_ids: list[str], tenant_id: uuid.UUID) -> dict[str, dict]:
    """Batch-fetch artifact_type + title/uid for a set of artifact ids.

    Runs at most six queries total (Artifact + 4 persistence domain tables +
    1 application-layer ADR), independent of the number of nodes — avoids N+1
    (REQ-L2-TE-019, REQ-002).
    """
    from persistence.models import (
        ArchitectureElement,
        Artifact,
        Requirement,
        StakeholderNeed,
        TestCase,
    )

    if not artifact_ids:
        return {}

    info: dict[str, dict] = {}
    for art in Artifact.objects.filter(id__in=artifact_ids).values(
        "id", "artifact_type"
    ):
        info[str(art["id"])] = {
            "artifact_type": art["artifact_type"],
            "title": "",
            "uid": None,
        }

    # Domain entities carry the human-readable title + uid. Each is OneToOne on
    # Artifact, so a single artifact_id__in scan per table fully enriches.
    domain_models = (
        Requirement,
        ArchitectureElement,
        StakeholderNeed,
        TestCase,
    )
    for model in domain_models:
        for row in model.objects.filter(artifact_id__in=artifact_ids).values(
            "artifact_id", "title", "uid"
        ):
            key = str(row["artifact_id"])
            entry = info.get(key)
            if entry is not None:
                entry["title"] = row["title"] or ""
                entry["uid"] = row["uid"]

    # REQ-002: ADR lives in the application layer — enrich separately so that
    # impact-analysis nodes linked to ADRs also receive a human-readable title.
    # SA-21: resolved via the Layer-0 domain-model registry rather than
    # importing application.models directly (Layer 1 -> Layer 2) — see
    # persistence.domain_model_registry's module docstring.
    from persistence.domain_model_registry import get_model

    Adr = get_model("Adr")
    if Adr is not None:
        try:
            for row in Adr.objects.filter(artifact_id__in=artifact_ids).values(
                "artifact_id", "title"
            ):
                key = str(row["artifact_id"])
                entry = info.get(key)
                if entry is not None:
                    entry["title"] = row["title"] or ""
        # Datenmodell-Konsolidierung Phase 2: Adr.objects is now tenant-scoped,
        # so a missing TenantContext raises TenantContextNotSetError here and is
        # swallowed — ADR nodes silently lose their title instead of failing
        # loudly. Same exposure the four persistence models above already have
        # (they are tenant-scoped too); left as-is rather than redesigned.
        # Only that documented cause is swallowed; unexpected errors surface.
        except TenantContextNotSetError:
            logger.debug("ADR title enrichment skipped", exc_info=True)

    return info


# ---------------------------------------------------------------------------
# 2a. Impact analysis
# ---------------------------------------------------------------------------

def impact_analysis(
    artifact_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    tenant_id: uuid.UUID,
    link_types: list[str] | None = None,
    direction: str = "outgoing",
    max_depth: int = DEFAULT_MAX_DEPTH,
    limit: int = DEFAULT_LIMIT,
) -> list[ImpactNode]:
    """Return all artifacts reachable from *artifact_id* following TraceLinks.

    Uses a recursive CTE with an in-path cycle guard. Each returned node keeps
    the link_type that led to it, its depth, and the full artifact_id path.

    Args:
        artifact_id: Start artifact (Artifact.id).
        workspace_id: Unused for traversal (links are tenant-global) but kept
            for signature symmetry / future scoping.
        tenant_id: Active tenant — applied in every CTE branch.
        link_types: Optional whitelist of link_type values to traverse.
        direction: "outgoing" | "incoming" | "both".
        max_depth: Traversal depth cap (clamped to 20).
        limit: Max rows returned (clamped to 1000).

    Returns:
        List of ImpactNode, one per reachable artifact (shortest depth kept).
    """
    depth = _clamp_depth(max_depth)
    row_limit = _clamp_limit(limit)
    cleaned_types = _validate_link_types(link_types)

    direction = direction if direction in ("outgoing", "incoming", "both") else "outgoing"

    if direction == "outgoing":
        edge_sql = (
            "SELECT source_id AS frm, target_id AS to_, link_type "
            "FROM pl_tracelink WHERE tenant_id = %(tenant)s"
        )
    elif direction == "incoming":
        edge_sql = (
            "SELECT target_id AS frm, source_id AS to_, link_type "
            "FROM pl_tracelink WHERE tenant_id = %(tenant)s"
        )
    else:  # both — treat the graph as undirected
        edge_sql = (
            "SELECT source_id AS frm, target_id AS to_, link_type "
            "FROM pl_tracelink WHERE tenant_id = %(tenant)s "
            "UNION ALL "
            "SELECT target_id AS frm, source_id AS to_, link_type "
            "FROM pl_tracelink WHERE tenant_id = %(tenant)s"
        )

    params: dict = {
        "tenant": str(tenant_id),
        "start": str(artifact_id),
        "max_depth": depth,
        "limit": row_limit,
    }

    link_filter = ""
    if cleaned_types is not None:
        link_filter = "WHERE link_type = ANY(%(link_types)s)"
        params["link_types"] = cleaned_types

    sql = f"""
        WITH RECURSIVE all_edges AS ( {edge_sql} ),
        edges AS (
            SELECT frm, to_, link_type FROM all_edges {link_filter}
        ),
        impact(artifact_id, link_type, depth, path, cycle) AS (
            SELECT e.to_, e.link_type, 1,
                   ARRAY[e.frm, e.to_], (e.to_ = e.frm)
            FROM edges e
            WHERE e.frm = %(start)s
            UNION ALL
            SELECT e.to_, e.link_type, i.depth + 1,
                   i.path || e.to_, e.to_ = ANY(i.path)
            FROM edges e
            JOIN impact i ON e.frm = i.artifact_id
            WHERE NOT i.cycle AND i.depth < %(max_depth)s
        )
        SELECT artifact_id, link_type, depth, path
        FROM impact
        WHERE NOT cycle
        ORDER BY depth, artifact_id
        LIMIT %(limit)s
    """

    with connection.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    # Deduplicate to one node per artifact (keep shallowest depth — rows are
    # already ordered by depth ascending).
    seen: set[str] = set()
    ordered: list[tuple] = []
    node_ids: list[str] = []
    for art_id, link_type, node_depth, path in rows:
        key = str(art_id)
        if key in seen:
            continue
        seen.add(key)
        ordered.append((key, link_type, node_depth, [str(p) for p in path]))
        node_ids.append(key)

    enrichment = _enrich(node_ids, tenant_id)

    result: list[ImpactNode] = []
    for key, link_type, node_depth, path in ordered:
        meta = enrichment.get(key, {})
        result.append(
            ImpactNode(
                artifact_id=key,
                artifact_type=meta.get("artifact_type", ""),
                title=meta.get("title", ""),
                uid=meta.get("uid"),
                link_type=link_type,
                depth=node_depth,
                path=path,
            )
        )
    return result


# ---------------------------------------------------------------------------
# 2b. Path finding
# ---------------------------------------------------------------------------

def find_path(
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    tenant_id: uuid.UUID,
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> list[TracePath] | None:
    """Return the shortest path(s) from *source_id* to *target_id*.

    Follows directed outgoing edges (source -> target). Uses a BFS-style
    recursive CTE with an in-path cycle guard, then keeps only the paths of
    minimal length.

    Returns:
        A list of TracePath (all shortest paths), or None if unreachable.
    """
    depth = _clamp_depth(max_depth)

    sql = """
        WITH RECURSIVE search(node, path, depth, cycle) AS (
            SELECT tl.target_id,
                   ARRAY[tl.source_id, tl.target_id],
                   1,
                   (tl.target_id = tl.source_id)
            FROM pl_tracelink tl
            WHERE tl.source_id = %(source)s
              AND tl.tenant_id = %(tenant)s
            UNION ALL
            SELECT tl.target_id,
                   s.path || tl.target_id,
                   s.depth + 1,
                   tl.target_id = ANY(s.path)
            FROM pl_tracelink tl
            JOIN search s ON tl.source_id = s.node
            WHERE NOT s.cycle
              AND s.depth < %(max_depth)s
              AND tl.tenant_id = %(tenant)s
        )
        SELECT path, depth
        FROM search
        WHERE node = %(target)s
        ORDER BY depth
        LIMIT 100
    """
    params = {
        "source": str(source_id),
        "target": str(target_id),
        "tenant": str(tenant_id),
        "max_depth": depth,
    }

    with connection.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    if not rows:
        return None

    min_depth = min(r[1] for r in rows)
    paths: list[TracePath] = []
    seen: set[tuple] = set()
    for path, node_depth in rows:
        if node_depth != min_depth:
            continue
        nodes = tuple(str(p) for p in path)
        if nodes in seen:
            continue
        seen.add(nodes)
        paths.append(TracePath(nodes=list(nodes), length=len(nodes) - 1))
    return paths or None


# ---------------------------------------------------------------------------
# 2c. Cycle detection
# ---------------------------------------------------------------------------

def detect_cycles(
    workspace_id: uuid.UUID,
    tenant_id: uuid.UUID,
    limit: int = 100,
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> list[list[str]]:
    """Return cycles found in the workspace's trace graph.

    A cycle is detected when a walk returns to its origin artifact. Each cycle
    is returned in a normalized minimal representation (rotated so the smallest
    artifact_id is first, without the repeated closing node), deduplicated.

    Uses a recursive CTE scoped to the workspace and tenant.
    """
    depth = _clamp_depth(max_depth)
    row_limit = _clamp_limit(limit)

    sql = """
        WITH RECURSIVE walk(origin, node, path, closed) AS (
            SELECT tl.source_id, tl.target_id,
                   ARRAY[tl.source_id, tl.target_id],
                   (tl.target_id = tl.source_id)
            FROM pl_tracelink tl
            JOIN pl_artifact a ON a.id = tl.source_id
            WHERE tl.tenant_id = %(tenant)s
              AND a.workspace_id = %(workspace)s
            UNION ALL
            SELECT w.origin, tl.target_id,
                   w.path || tl.target_id,
                   (tl.target_id = w.origin)
            FROM pl_tracelink tl
            JOIN walk w ON tl.source_id = w.node
            WHERE NOT w.closed
              AND array_length(w.path, 1) < %(max_depth)s
              AND tl.tenant_id = %(tenant)s
              AND NOT (tl.target_id = ANY(w.path) AND tl.target_id <> w.origin)
        )
        SELECT path
        FROM walk
        WHERE closed
        LIMIT %(limit)s
    """
    params = {
        "tenant": str(tenant_id),
        "workspace": str(workspace_id),
        "max_depth": depth,
        "limit": row_limit,
    }

    with connection.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    unique: dict[tuple, list[str]] = {}
    for (path,) in rows:
        nodes = [str(p) for p in path]
        # Drop the repeated closing node (path[-1] == path[0] == origin).
        if len(nodes) > 1 and nodes[0] == nodes[-1]:
            nodes = nodes[:-1]
        if len(nodes) < 2:
            continue
        # Normalize rotation: start at the smallest id for stable dedup.
        pivot = nodes.index(min(nodes))
        normalized = nodes[pivot:] + nodes[:pivot]
        unique[tuple(normalized)] = normalized

    return list(unique.values())


# ---------------------------------------------------------------------------
# 2d. Artifact <-> domain-entity resolution (Task 3.2a, UI-Konzept Vollrollout)
# ---------------------------------------------------------------------------

#: Ordered (entity_type label, model) pairs covering every Generic Artifact
#: Model type that carries a backing ``Artifact`` (OneToOne). Order mirrors
#: TraceLinkService._resolve_artifact_id's probe order for consistency.
#: Kept as a function-local import list (not module-level) to avoid circular
#: imports between ``traceability`` and ``persistence``/``application``,
#: exactly like ``_enrich`` above.
def _domain_model_registry() -> list[tuple[str, object, bool]]:
    """Return ``(entity_type_label, model, is_tenant_scoped)`` for every type.

    ``is_tenant_scoped`` drives an explicit, redundant ``tenant_id`` filter in
    :func:`resolve_artifacts` for the five application-layer models that are
    plain ``models.Model`` (no ``TenantManager``). The single-point invariant
    (tenant check happens once, on the ``Artifact`` side, via
    ``verified_ids``) already holds without it — this is defense-in-depth so a
    future refactor that queries these five tables directly from
    caller-supplied ids, bypassing ``verified_ids``, does not silently
    reintroduce a cross-tenant leak (review finding, Task 3.2a hardening
    round; this codebase has shipped exactly this bug class before).

    SA-21: the five application-layer models are resolved via the Layer-0
    domain-model registry rather than importing application.models directly
    (Layer 1 -> Layer 2) — see persistence.domain_model_registry's module
    docstring. ``application`` is a core, always-installed app, so a missing
    entry here (``KeyError``) means ``ApplicationConfig.ready()`` has not run
    yet — the same failure class as the previous direct import raising
    ``ImportError`` in that situation.
    """
    from persistence.domain_model_registry import get_models
    from persistence.models import (
        ArchitectureElement,
        Requirement,
        StakeholderNeed,
        TestCase,
    )

    app_models = get_models("Adr", "Risk", "Issue", "Goal", "MainGoal")
    Adr = app_models["Adr"]
    Risk = app_models["Risk"]
    Issue = app_models["Issue"]
    Goal = app_models["Goal"]
    MainGoal = app_models["MainGoal"]

    return [
        ("Requirement", Requirement, True),
        ("ArchitectureElement", ArchitectureElement, True),
        ("StakeholderNeed", StakeholderNeed, True),
        ("TestCase", TestCase, True),
        ("Adr", Adr, False),
        ("Risk", Risk, False),
        ("Issue", Issue, False),
        ("Goal", Goal, False),
        ("MainGoal", MainGoal, False),
    ]


def _display_field_names(model: object) -> list[str]:
    """Return the display fields (``title``/``uid``) *model* actually declares.

    The resolve result carries a row label so the frontend does not have to
    fetch every linked artifact's detail just to render its name (issue
    #2344). Not every model has both columns (``MainGoal`` has ``content``
    instead of ``title``; ``Goal`` has no ``uid``), and ``.values()`` raises on
    an unknown field name, so the field list is derived from the model's own
    meta instead of hard-coded per type.
    """
    names = {field.name for field in model._meta.get_fields()}  # type: ignore[attr-defined]
    return [name for name in ("title", "uid") if name in names]


def resolve_artifacts(
    artifact_ids: list[uuid.UUID | str],
    tenant_id: uuid.UUID,
) -> list[ResolvedArtifact]:
    """Resolve each ``Artifact.id`` in *artifact_ids* to ``(entity_type, entity_id)``.

    REQ-L2-TE-019 (Task 3.2a): the trace graph (TraceLink, impact_analysis) is
    keyed by ``Artifact.id`` for every artifact type; UI detail routes take the
    domain-entity id instead (``Requirement.id``, ``Adr.id``, ...). No single
    endpoint previously mapped one to the other for *every* type — this closes
    that gap, covering all nine Generic Artifact Model types with a backing
    Artifact: Requirement, ArchitectureElement, StakeholderNeed, TestCase,
    Adr, Risk, Issue, Goal, MainGoal.

    Tenant isolation (mirrors ``_enrich`` above, REQ-L2-TE-011):
    ``Artifact.objects`` is the tenant-isolating default manager (see
    ``persistence.tenancy.TenantManager`` / ``TenantContext``), so
    ``Artifact.objects.filter(id__in=...)`` silently drops any id belonging to
    another tenant — the caller MUST have already propagated the active
    tenant into ``TenantContext`` (e.g. via ``ServiceBase._set_tenant_context``)
    before calling this function, exactly as every other read in this module
    requires. Only ids that survive that *first* tenant-scoped Artifact query
    are ever used to probe the nine domain tables below. This is safe even
    for Adr/Risk/Issue/Goal/MainGoal, which are plain (non-tenant-scoped)
    Django models with their own ``tenant_id`` column: each has a UNIQUE
    OneToOne ``artifact`` FK, so a row can only be found via an artifact_id
    that already passed the tenant check — there is no path for a
    cross-tenant Adr/Risk/Issue/Goal/MainGoal row to be reached from a
    tenant-verified artifact_id set. As defense-in-depth on top of that
    single-point invariant (Task 3.2a hardening round), *tenant_id* is also
    applied as an explicit ``.filter(tenant_id=...)`` for exactly those five
    models — redundant with the Artifact-side check today, but a second,
    independent barrier against a future refactor that queries them directly.

    Batch size is defensively re-clamped to ``RESOLVE_BATCH_LIMIT`` inside
    this function (silently truncating, mirroring ``impact_analysis``'s own
    ``_clamp_depth``/``_clamp_limit``), in addition to the REST layer's 400
    on an over-limit request — this function is a Layer 1 export
    (``__all__``), so a future non-REST caller must not be able to build an
    unbounded ``IN`` clause across nine domain tables just by skipping the
    view.

    Args:
        artifact_ids: Candidate Artifact ids (deduplication is caller's
            concern; duplicates simply produce duplicate result entries in
            the same input order). Truncated to ``RESOLVE_BATCH_LIMIT``
            entries if longer.
        tenant_id: Active tenant. Enforced twice: implicitly via
            ``TenantContext`` (as described above, for the Artifact-side
            check and the four ``TenantScopedModel`` domain tables), and
            explicitly via this parameter for the five non-tenant-scoped
            application-layer models (Adr/Risk/Issue/Goal/MainGoal).

    Returns:
        One :class:`ResolvedArtifact` per input id, in input order.
        ``resolved=False`` for ids that don't exist, aren't visible to the
        active tenant, or have no backing domain row (e.g. an Artifact left
        behind after a domain-entity delete) — never raised as an error, so a
        mixed batch of resolvable and unresolvable ids always returns 200.
        Resolved entries also carry the row's display ``title``/``uid``
        (issue #2344), read in the same per-type scan that resolves the ids.
    """
    str_ids = [str(a) for a in artifact_ids if a]
    if not str_ids:
        return []

    # Defensive re-clamp (Task 3.2a hardening round, review finding 1):
    # the REST layer (rest_api.views.TraceabilityViewSet.resolve) already
    # rejects an over-limit batch with a 400 before this function is ever
    # called, but resolve_artifacts is a Layer 1 export in __all__ — any
    # future non-REST caller (MCP tool, Celery task, another service) could
    # call it directly with an unbounded id list. Silently truncating here
    # mirrors impact_analysis's own defensive re-clamp via _clamp_depth /
    # _clamp_limit ("the REST layer also enforces this" — see MAX_DEPTH_CAP
    # above) rather than raising, so a direct caller degrades gracefully
    # instead of crashing.
    if len(str_ids) > RESOLVE_BATCH_LIMIT:
        str_ids = str_ids[:RESOLVE_BATCH_LIMIT]

    from persistence.models import Artifact

    # Step 1 — the ONLY tenant-scoping check: an id absent here is either
    # nonexistent or belongs to another tenant; both cases resolve to
    # resolved=False without distinguishing them (no tenant-existence oracle
    # is exposed to the caller).
    verified_ids = [
        str(row["id"])
        for row in Artifact.objects.filter(id__in=str_ids).values("id")
    ]
    verified_set = set(verified_ids)

    str_tenant_id = str(tenant_id)
    resolved_map: dict[str, tuple[str, str, str, str | None]] = {}
    for entity_type, model, is_tenant_scoped in _domain_model_registry():
        qs = model.objects.filter(artifact_id__in=verified_ids)
        if not is_tenant_scoped:
            # Review finding 2 (Task 3.2a hardening round): Adr/Risk/Issue/
            # Goal/MainGoal are plain models.Model, not TenantScopedModel, so
            # they carry no automatic ORM-level tenant filter. The
            # verified_ids restriction above already makes this safe (each
            # has a UNIQUE artifact FK, and verified_ids only ever contains
            # this tenant's Artifact ids), but adding the explicit
            # tenant_id filter turns that single-point invariant into a
            # redundant, defense-in-depth one — directly relevant given this
            # codebase's history of tenant-scoping gaps.
            qs = qs.filter(tenant_id=str_tenant_id)
        # Title/uid ride along in the SAME scan as the id mapping (issue
        # #2344) — one query per type either way. The frontend used to issue
        # a typed detail request per linked artifact just to label the row.
        display_fields = _display_field_names(model)
        for row in qs.values("id", "artifact_id", *display_fields):
            key = str(row["artifact_id"])
            # Defensive: artifact_id__in was already restricted to
            # verified_ids, so `key` is always in verified_set here.
            resolved_map[key] = (
                entity_type,
                str(row["id"]),
                row.get("title") or "",
                row.get("uid"),
            )

    results: list[ResolvedArtifact] = []
    for aid in str_ids:
        if aid in verified_set and aid in resolved_map:
            entity_type, entity_id, title, uid = resolved_map[aid]
            results.append(
                ResolvedArtifact(
                    artifact_id=aid,
                    resolved=True,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    title=title,
                    uid=uid,
                )
            )
        else:
            results.append(ResolvedArtifact(artifact_id=aid, resolved=False))
    return results


__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_MAX_DEPTH",
    "MAX_DEPTH_CAP",
    "MAX_LIMIT",
    "RESOLVE_BATCH_LIMIT",
    "ImpactNode",
    "ResolvedArtifact",
    "TracePath",
    "detect_cycles",
    "find_path",
    "impact_analysis",
    "resolve_artifacts",
]
