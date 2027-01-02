"""
COMP-AS-005 TraceLinkService — TraceLink CRUD and cascade-delete.

leaf_id : COMP-AS-005
req_id  : REQ-L2-AS-010 (TraceLink Orchestration)

Orchestrates TraceLink operations via the TraceabilityEngine (IF-AS-EXT-OUT-003).
Validates Source/Target existence and workspace membership before INSERT.
Cascade-delete runs inside the caller's transaction context (ADR-L3-AS005-02).

Interfaces served:
  IF-AS-INT-001  ArtifactService     → cascade_delete_trace_links(artifact_id)
  IF-AS-INT-002  RequirementService  → create_trace_link(source_id, target_id, type)

GH-484: TestService and IssueService/RiskService used to call
cascade_delete_trace_links(...) on soft-delete (formerly IF-AS-INT-005) —
removed, TraceLinks now survive soft-delete like every other entity so
reactivate() (GH-443) restores them intact. cascade_delete_trace_links()
itself is unchanged and still used by ArtifactService.delete_artifact()
(hard delete, IF-AS-INT-001).

Interfaces consumed:
  IF-AS-EXT-OUT-003  TraceabilityEngine:
      create_trace_link, delete_trace_link, batch_delete_trace_links, query
  link_types.catalog.validate_link_pair:
      always-on, per-workspace endpoint validation for every link type
      (replaces traceability.types.check_se_link_semantics and its se_mode gate)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-005_TraceLinkService/
      L3_COMP-AS-005_TraceLinkService_Architecture.md

ADR-L3-AS005-01: cross-workspace prevention.
ADR-L3-AS005-02: cascade-delete in caller TX.
ADR-L3-AS005-03: polymorphic source_type/target_type.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q

from application.base import (
    AllocationConflictError,
    AnchorsPresentError,
    NotFoundError,
    ServiceBase,
    ValidationError,
)
from application.embedding_dispatch import enqueue_rows_after_commit
from auth_tenancy.context import AuthContext
from persistence.transactions import atomic_transaction
from traceability.audit.hierarchy import recompute_requirement_levels

# VALID_LINK_TYPES/MANUAL_LINK_TYPES are re-exported for backwards
# compatibility only (application.services re-exports them again, and the MCP
# tool schemas still publish MANUAL_LINK_TYPES as their enum). Neither is a
# validation authority any more: link_types.catalog.validate_link_pair is,
# per workspace. See _check_link_pair.
from traceability.types import (  # noqa: F401 — re-exported via __all__
    MANUAL_LINK_TYPES,
    VALID_LINK_TYPES,
    LinkType,
)

if TYPE_CHECKING:  # pragma: no cover — import cycle at runtime
    from persistence.models import Artifact, TraceLink

logger = logging.getLogger(__name__)


class AgentSelfConfirmError(PermissionError):
    """An AI agent tried to confirm or discard a proposal (spec §4.3/§5).

    Mirrors ``workflow.transition_validator``'s rule 0 for the one artifact
    kind that has no workflow state: a trace link.
    """


@dataclass
class SimilarTraceLinkDTO:
    """A single trace-link similarity-search hit (REQ-L2-VS-004)."""

    id: UUID
    source_id: UUID
    target_id: UUID
    link_type: str
    similarity_score: float


@dataclass
class TraceEdgeDTO:
    """A single incoming/outgoing TraceLink edge (MCP-05, Codeberg #117)."""

    source_id: UUID
    target_id: UUID
    link_type: str


#: Hard ceiling for one page of the workspace-wide link listing (#1098).
#: Mirrors ``rest_api.serializers.TraceLinkPagination.max_page_size`` so the
#: REST and MCP transports accept the same upper bound; kept here (Layer 2) so
#: Layer 3 (mcp_server) does not have to import rest_api just for the number.
MAX_WORKSPACE_LINKS_PAGE_SIZE = 500


def _catalog_uses_subtypes(
    catalog: dict[str, dict[str, Any]], link_type: str
) -> bool:
    """Does *link_type*'s definition use a ``Typ:Subtag`` pair?

    Scoped to the one link type being written on purpose: since #877 the
    provisioned catalog always contains a tagged built-in (``performs``), so a
    workspace-wide probe would answer "yes" for every workspace and pay the
    sub-type lookup on every single link — including those whose own pairs are
    untagged. Only the pairs of *link_type* decide whether the endpoint type has
    to be resolved to ``Typ:Subtag``.

    A malformed entry is skipped rather than raising: ``allowed_pairs`` is
    validated on every write path, so a non-mapping here means a corrupt row,
    and that must surface as a :class:`ValidationError` from
    :func:`link_types.catalog.validate_link_pair` — not as an ``AttributeError``
    (HTTP 500) on the way there.
    """
    definition = catalog.get(link_type) or {}
    for pair in definition.get("allowed_pairs") or ():
        if not isinstance(pair, dict):
            continue
        if ":" in str(pair.get("source_type") or "") or ":" in str(
            pair.get("target_type") or ""
        ):
            return True
    return False


def _endpoint_type(artifact: "Artifact", subtype_fields: dict[str, str]) -> str:
    """``artifact.artifact_type``, tagged with its sub-type when registered.

    The register names the artifact type and its field; the entity model comes
    from the Artifact's own reverse one-to-one relation, so a new registration
    needs no second table here. One ``values_list`` query, sub-type column only
    — never a full row. Anything unregistered/unset falls back to the base type.
    """
    from link_types.catalog import normalize_artifact_type

    base = normalize_artifact_type(artifact.artifact_type)
    field_name = subtype_fields.get(base)
    if field_name is None:
        return artifact.artifact_type

    for relation in artifact._meta.related_objects:
        if not relation.one_to_one or relation.related_model.__name__ != base:
            continue
        value = (
            relation.related_model.objects.filter(
                **{relation.field.attname: artifact.id}
            )
            .values_list(field_name, flat=True)
            .first()
        )
        # Normalise exactly like the write path (``architecture_service``):
        # a legacy row with ``ElementType``/padded casing would otherwise
        # compose a tag the catalog can never match.
        tag = str(value).strip().lower() if value is not None else ""
        return f"{base}:{tag}" if tag else base
    return artifact.artifact_type


def _json_safe(value: Any) -> Any:
    """Render a UUID/datetime scalar as a JSON-serializable primitive.

    The MCP response encoder calls ``json.dumps`` without a ``default=`` hook
    (``mcp_server.protocol_handler``), so a raw ``datetime``/``UUID`` in a tool
    payload crashes the transport. Mirrors ``GenericCrudToolGroup._jsonify``.
    """
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def _trace_link_to_dict(link: Any) -> dict:
    """REST-shaped TraceLink dict for the workspace-wide MCP listing (#1098).

    Mirrors the scalar fields of ``rest_api.views._tracelink_to_dict`` without
    importing ``rest_api`` (ADR-01: Layer 2 may not depend on Layer 3) — the
    two transports must agree on the wire shape, but the dependency must point
    from Layer 3 down to Layer 2, never the reverse.

    ``source_id``/``target_id`` are the real stored *Artifact* ids rendered as
    strings, exactly like the REST dict, so an id returned here can be fed
    straight back into ``traceability.query`` or a ``DELETE /tracelinks/<id>/``.
    Dates/UUIDs are ISO-/str-rendered (matching DRF's wire form) because the
    MCP encoder requires JSON-safe primitives — see :func:`_json_safe`.

    Display-only enrichment that needs other rows is deliberately omitted:
    ``source_title``/``target_title``/``*_type``/``*_is_outdated`` would add an
    endpoint-resolution query per row, and ``proposed_by_label`` a relation
    fetch — both defeat the O(page_size) memory intent of the paginated read
    (#571) that this listing follows. Callers that need titles use the REST
    endpoint or resolve ids through the artifact tools.
    """
    return {
        "id": str(link.id),
        "source_id": str(link.source_id),
        "target_id": str(link.target_id),
        "link_type": link.link_type,
        "version": link.version,
        "created_at": _json_safe(link.created_at),
        "rationale": getattr(link, "rationale", "") or "",
        "suspect_flagged_at": _json_safe(getattr(link, "suspect_flagged_at", None)),
        "suspect_source_change": _json_safe(
            getattr(link, "suspect_source_change", None)
        ),
        "proposed_by_id": _json_safe(getattr(link, "proposed_by_id", None)),
        "proposed_at": _json_safe(getattr(link, "proposed_at", None)),
    }


class TraceLinkService(ServiceBase):
    """TraceLink CRUD and cascade-delete for COMP-AS-005.

    Transaction binding (issue #1438): ``create_trace_link``,
    ``delete_trace_link`` and ``allocate`` wrap themselves in
    ``@atomic_transaction``, so the outbox row their domain event writes
    (SA-02) is committed together with the link — a failed outbox insert
    rolls the mutation back instead of silently losing the event, and a
    rollback of the mutation takes the event with it.

    Before #1438 ``create_trace_link`` (and ``allocate``, which deletes the
    previous allocation and creates a new one) were the only event-producing
    service methods without that wrapper. Their outbox row was therefore
    autocommitted on its own — bound to no mutation — and every created link
    logged a "publish() called outside a transaction" warning; the
    ``seed_toothbrush`` run produced 1879 of them.

    ``cascade_delete_trace_links`` is the one deliberate exception: per
    ADR-L3-AS005-02 it deliberately runs inside the *caller's* transaction
    context (its only production caller, ``ArtifactService.delete_artifact``,
    is itself ``@atomic_transaction``-wrapped) rather than nesting its own —
    the ADR rejects an internal wrapper on complexity grounds (nested
    savepoints), not because atomicity is unwanted there.
    """

    # ---------- IF-AS-INT-002 ----------

    def _resolve_artifact_id(self, entity_id: UUID) -> UUID:
        """Resolve a business-entity ID to its backing Artifact ID.

        Thin wrapper around :meth:`_resolve_artifact` for callers that only
        need the id and would throw the resolved instance away.
        """
        return self._resolve_artifact(entity_id)[0]

    def _resolve_artifact(self, entity_id: UUID) -> tuple[UUID, Artifact | None]:
        """Resolve a business-entity ID to its backing Artifact (id + row).

        The TraceabilityEngine stores links between Artifact IDs.  Callers may
        pass the more user-facing Requirement, ArchitectureElement, ADR, Goal
        or MainGoal IDs; this helper transparently maps those to their
        backing Artifact.

        Returns the resolved Artifact id **and**, when this method happened to
        read the Artifact row itself, that row — so the caller does not have to
        re-SELECT a row that was just fetched and thrown away (#625).

        The row is only returned for step 1, the "*entity_id* is already an
        Artifact id" case, because that is the only probe that reads
        ``pl_artifact`` at all; it is also the shape every bulk producer uses
        (seeders, importers, and both Layer-3 transports, which resolve ids
        before delegating). The remaining probes read a *business entity* and
        would need an extra join to also produce its Artifact, so they return
        ``None`` and the caller falls back to its own lookup — one query on a
        single interactive request, versus a join on every resolution.

        Resolution order:
          1. If *entity_id* is already an Artifact ID, return it unchanged.
          2. If it matches a Requirement, return Requirement.artifact_id.
          3. If it matches an ArchitectureElement, return its artifact_id.
          4. If it matches an ADR, return Adr.artifact_id (REQ-L2-TE-020).
          5. If it matches a Goal, return Goal.artifact_id (fix #237: Goal is
             a first-class artifact type with its own dedicated Artifact row,
             see GoalService.create_version, but was missing here so any
             Goal<->Requirement trace link raised "Entity not found").
          6. If it matches a MainGoal, return MainGoal.artifact_id (same gap
             as Goal — fix #237).
          7. If it matches a TestCase, return TestCase.artifact_id (fix #264).
          8. If it matches a StakeholderNeed, return its artifact_id (#264).
          9. If it matches a Risk, return Risk.artifact_id (fix #407).
          10. If it matches an Issue, return Issue.artifact_id (fix #407).
          11. Otherwise ask the Artifact-backing registry, which walks every
              registered artifact subtype (Icd, Diagram, GlossaryTerm, ...) and
              returns the backing Artifact id of the row whose OWN id matches
              (#1075).
          12. Otherwise raise NotFoundError.

        Step 11 exists because steps 2-10 are a *hand-maintained* list and the
        drift is silent: every specialised table owns its own primary key AND a
        backing ``Artifact`` row with a different primary key, so a type missing
        from the list is simply not a linkable endpoint. ``Icd`` was missing
        (95 rows, 0 of their ``icd_icd`` UUIDs present in ``pl_artifact``), so
        ``GET /icds/{id}/`` handed a client a UUID that ``POST /tracelinks/``
        answered 404 for. ``Requirement``/``TestCase`` are in the same
        situation and only work *because* they are on the list.

        Fix #264: TestCase and StakeholderNeed were missing from this chain
        even though both are plain ``OneToOneField(Artifact)`` entities like
        Requirement. Every caller that passes the user-facing id — the one
        ``GET /testcases/{id}`` and ``GET /needs/{id}`` return — therefore got
        NotFoundError, which surfaced as a 404 on ``traceability.create_link``
        for ``verifies`` (Requirement -> TestCase) and ``derives-from``
        (Requirement -> StakeholderNeed), i.e. exactly the pairs the SE
        endpoint matrix in ``traceability.types`` advertises as legal.

        Fix #407: Risk and Issue have the same ``OneToOneField(Artifact)``
        shape (see ``application.models.Risk``/``Issue``) but were never
        added here, so a Risk<->Requirement trace link (needed for
        trade-study support) raised NotFoundError on the Risk/Issue side
        even though both are already linkable *targets* once resolved (the
        gap was purely in resolving their business-entity id to an
        Artifact id).

        They are appended at the end rather than next to Requirement so the
        earlier steps keep their established probe order; the id spaces are
        disjoint UUIDs, so order is irrelevant for correctness.

        #1075: the registry fallback (step 11) was preferred over *replacing*
        this list with ``resolve_backing_artifact_id``, but the list was kept:
        replacing it is not behaviour-preserving. (a) The registry probe is a
        strict superset, so the resolution *result* set grows — Diagram,
        GlossaryTerm, ChangeRequest and Icd ids would start resolving, i.e. a
        deliberate behaviour change, not a refactor. (b) On the common miss
        path (an id that names no entity at all) the registry costs up to 14
        sequential probes where the list costs 10. (c) Steps 2-8/10 do not
        guard ``artifact_id is None`` and therefore raise ``ValueError`` on a
        row whose nullable FK is empty, where the registry excludes NULL and
        falls through to a clean 404 — better, but a changed error path.
        Because both places must agree, the invariant below is load-bearing.
        """
        from persistence.models import Artifact

        # 1. Already an Artifact ID?
        artifact = Artifact.objects.filter(id=entity_id).first()
        if artifact is not None:
            return entity_id, artifact

        # 2.-10. Business entities -> backing Artifact (hand-maintained probe
        # list, see _resolve_business_entity_artifact for why it still exists
        # next to the registry fallback below).
        business_artifact_id = self._resolve_business_entity_artifact(entity_id)
        if business_artifact_id is not None:
            return business_artifact_id, None

        # 11. Registry fallback (#1075) — every artifact subtype the list above
        # forgot, Icd first among them. Deliberately LAST: steps 1-10 stay
        # ahead of it, unchanged, so every pre-existing artifact-based link
        # resolves exactly as it did before and no stored endpoint id moves.
        # The probe reads each subtype's OWN ``id`` and is tenant-scoped (every
        # ARTIFACT_TYPE_MODELS entry is a TenantScopedModel), so a stale or
        # foreign id resolves to nobody's Artifact and falls through to the
        # NotFoundError below.
        #
        # INVARIANT: steps 2-10 above and
        # ``persistence.artifact_backing.ARTIFACT_TYPE_MODELS`` must stay in
        # sync. A new artifact type needs a registry entry (which this fallback
        # picks up automatically) and does NOT need a line above; the lines
        # above exist only to keep the common types on the fast path with
        # their established probe order and error behaviour.
        from persistence.artifact_backing import resolve_backing_artifact_id

        backing_artifact_id = resolve_backing_artifact_id(entity_id)
        if backing_artifact_id is not None:
            return backing_artifact_id, None

        raise NotFoundError(f"Entity {entity_id} not found")

    def _resolve_business_entity_artifact(self, entity_id: UUID) -> UUID | None:
        """Resolve a Requirement/ArchitectureElement/ADR/... ID (steps 2-10).

        The TraceabilityEngine stores links between Artifact IDs. Callers may
        pass the more user-facing Requirement, ArchitectureElement, ADR, Goal,
        MainGoal, TestCase, StakeholderNeed, Risk or Issue IDs; this helper
        transparently maps those to their backing Artifact, or ``None`` when
        no probe matches (the caller then tries the registry fallback).

        Fix #264: TestCase and StakeholderNeed were missing from this chain
        even though both are plain ``OneToOneField(Artifact)`` entities like
        Requirement. Every caller that passes the user-facing id — the one
        ``GET /testcases/{id}`` and ``GET /needs/{id}`` return — therefore got
        NotFoundError, which surfaced as a 404 on ``traceability.create_link``
        for ``verifies`` (Requirement -> TestCase) and ``derives-from``
        (Requirement -> StakeholderNeed), i.e. exactly the pairs the SE
        endpoint matrix in ``traceability.types`` advertises as legal.

        Fix #407: Risk and Issue have the same ``OneToOneField(Artifact)``
        shape (see ``application.models.Risk``/``Issue``) but were never
        added here, so a Risk<->Requirement trace link (needed for
        trade-study support) raised NotFoundError on the Risk/Issue side
        even though both are already linkable *targets* once resolved (the
        gap was purely in resolving their business-entity id to an
        Artifact id).

        Steps 4/9/10 (Adr, Risk, Issue) additionally guard
        ``artifact_id is None`` and fall through on an empty FK, where steps
        2-3/5-8 raise ``ValueError`` — #1075 keeps that error path intact
        deliberately. Both shapes are tenant-scoped (``objects`` applies the
        tenant filter), so a foreign-tenant id stays invisible.
        """
        # Adr/Goal/MainGoal/Issue/Risk live in the application app and are
        # imported locally to avoid a circular import: adr_service imports
        # TraceLinkService, and application.models imports trace_link_service
        # transitively (risk_service/issue_service -> application.services).
        from application.models import Adr, Goal, Issue, MainGoal, Risk
        from persistence.models import (
            ArchitectureElement,
            Requirement,
            StakeholderNeed,
            TestCase,
        )

        # Probe table in the established order (see the docstring of
        # :meth:`_resolve_artifact` for the full resolution order). The flag
        # marks the models whose nullable artifact FK was historically
        # guarded: an empty FK falls through to the next probe instead of
        # raising.
        probes = (
            (Requirement, False),
            (ArchitectureElement, False),
            (Adr, True),
            (Goal, False),
            (MainGoal, False),
            (TestCase, False),
            (StakeholderNeed, False),
            (Risk, True),
            (Issue, True),
        )
        for model, guard_empty_fk in probes:
            row = model.objects.filter(id=entity_id).first()
            if row is None:
                continue
            if guard_empty_fk and row.artifact_id is None:
                continue
            return UUID(str(row.artifact_id))

        return None

    def resolve_entity_to_artifact_id(
        self, entity_id: UUID, ctx: AuthContext | None = None
    ) -> UUID:
        """Public wrapper around :meth:`_resolve_artifact_id` (fix #264).

        Layer 3 (rest_api, mcp_server) needs the entity -> Artifact mapping to
        report and re-query the endpoints of a link it just created, but must
        not reach into a private method to get it (ADR-01 single entry point).

        Args:
            entity_id: Artifact, Requirement, ArchitectureElement, ADR, Goal,
                MainGoal, TestCase, StakeholderNeed, Risk or Issue UUID.
            ctx: AuthContext; when given, the tenant context is set first.

        Returns:
            The backing Artifact UUID.

        Raises:
            NotFoundError: *entity_id* matches none of the known tables.
        """
        if ctx is not None:
            self._set_tenant_context(ctx)
        return self._resolve_artifact_id(entity_id)

    def _check_link_pair(
        self,
        source_artifact_id: UUID,
        target_artifact_id: UUID,
        link_type: str,
        *,
        source_artifact: Artifact | None = None,
        target_artifact: Artifact | None = None,
        manual: bool = True,
    ) -> None:
        """Validate a link against the workspace's link-type catalog.

        Replaces the former ``_check_se_semantics``. Three escape hatches are
        gone on purpose (spec section 3.2, "gilt immer"):

        * the ``se_mode`` probe — a dev_mode or unconfigured workspace used to
          skip enforcement entirely;
        * the ``SE_CORE_ARTIFACT_TYPES`` allow-list — a Risk endpoint used to
          pass unchecked, which is audit finding U2 exactly;
        * the blanket ``except Exception: return`` — a resolution failure used
          to wave the link through instead of failing.

        The ids stay authoritative: a passed-in row is an optimisation, never
        a substitute. A mismatch drops the row and re-reads the real one —
        this is a validation gate, and checking the wrong endpoints silently
        is worse than one extra SELECT.

        Args:
            source_artifact_id: Resolved source Artifact id.
            target_artifact_id: Resolved target Artifact id.
            link_type: The catalog key under validation.
            source_artifact: Already-loaded source row, if the caller has one.
            target_artifact: Same for the target endpoint.
            manual: False only for system writers (the diagram reconciler),
                which may write ``system_owned`` types.

        Raises:
            ValidationError: Unknown/inactive type, a system-owned type on the
                manual path, or a disallowed endpoint pair.
            NotFoundError: Either endpoint does not exist.
        """
        from link_types.catalog import SUBTYPE_FIELDS, resolve_catalog, validate_link_pair
        from persistence.models import Artifact

        source = source_artifact
        if source is not None and str(source.id) != str(source_artifact_id):
            source = None
        if source is None:
            source = Artifact.objects.filter(id=source_artifact_id).first()

        target = target_artifact
        if target is not None and str(target.id) != str(target_artifact_id):
            target = None
        if target is None:
            target = Artifact.objects.filter(id=target_artifact_id).first()

        # Unlike the old permissive fallback, a missing endpoint is no longer
        # a reason to skip the gate: it is a hard error raised here rather
        # than an opaque IntegrityError further down.
        if source is None:
            raise NotFoundError("Source entity not found")
        if target is None:
            raise NotFoundError("Target entity not found")

        # Sub-types (#877 / B3-T2): a pair side may be written as
        # ``Typ:Subtag``. The register decides which artifact types can carry
        # such a tag, so the endpoint is only resolved when *this link type's*
        # pairs actually use a tag — otherwise the base type is passed
        # unchanged and no subtype row is ever read.
        tagged = _catalog_uses_subtypes(
            resolve_catalog(source.workspace_id), link_type
        )
        validate_link_pair(
            source.workspace_id,
            link_type,
            _endpoint_type(source, SUBTYPE_FIELDS) if tagged else source.artifact_type,
            _endpoint_type(target, SUBTYPE_FIELDS) if tagged else target.artifact_type,
            manual=manual,
        )

        if manual:
            self._assert_endpoints_live(link_type, source, target)

    @staticmethod
    def _assert_endpoints_live(link_type: str, source, target) -> None:
        """Refuse a *manually* created link whose endpoint is soft-deleted (#272).

        `validate_link_pair` answers "may these two artifact *types* be
        connected by this link type?" and knows nothing about the soft-delete
        state, so a manual link could previously be attached to an
        already-deleted (``lifecycle_status == "outdated"``) artifact —
        re-establishing a trace edge that coverage, the auditor and every list
        view treat as gone.

        Soft-delete is exactly ``Artifact.lifecycle_status``
        (Datenmodell-Konsolidierung Phase 4, D-3); both endpoint rows are
        already loaded by :meth:`_check_link_pair`, so this is a pure in-memory
        check — no ``outdated_item_ids`` round-trip and no
        entity-id-to-artifact-id resolution.

        Only the manual path is checked: the diagram reconciler
        (``manual=False``) and the import paths keep their existing behaviour,
        and existing links are untouched (soft-delete is not a cascade,
        GH-484). ``reactivate()`` makes an endpoint linkable again.
        """
        for artifact in (source, target):
            if getattr(artifact, "lifecycle_status", None) == "outdated":
                raise ValidationError(
                    f"Cannot create '{link_type}' link: the "
                    f"{artifact.artifact_type} endpoint '{artifact.id}' is "
                    "deleted (outdated). Reactivate it first."
                )

    @atomic_transaction
    def create_trace_link(
        self,
        source_id: UUID,
        target_id: UUID,
        link_type: str,
        ctx: AuthContext,
        rationale: str = "",
        proposal: bool = False,
    ):
        """Create a single TraceLink after validation.

        REQ-L2-AS-010: validates existence, workspace membership, link type.
        Accepts Artifact, Requirement or ArchitectureElement IDs for
        *source_id* and *target_id* and resolves them to Artifact IDs before
        delegating to the TraceabilityEngine.

        Runs inside ``@atomic_transaction`` (issue #1438): the
        ``TRACE_LINK_CREATED`` outbox row this method emits is written inline
        (SA-02) and therefore shares the link's fate — a failing outbox
        insert rolls the link back instead of committing a link whose event
        was lost, and a rollback of the link takes the event with it.

        Args:
            source_id: UUID of the source artifact or derived entity.
            target_id: UUID of the target artifact or derived entity.
            link_type: A key of this workspace's link-type catalog.
            ctx: Resolved AuthContext.
            rationale: Q1.6 — why *these two* artifacts are linked. Optional
                free text; empty string means "not stated".
            proposal: Explicitly mark the edge as an unconfirmed AI suggestion.
                Agent/API-key contexts are stamped automatically; this flag
                lets an authorized human-triggered suggestion run retain the
                same proposal lifecycle without a producing API key.

        Returns:
            Created TraceLink ORM instance.

        Raises:
            ValidationError: Unknown/inactive link_type, a system-managed type
                ('diagram-ref') on the manual path, an endpoint pair the type
                does not allow, or a cross-workspace link.
            NotFoundError:   Source or target entity does not exist.
        """
        self._set_tenant_context(ctx)

        (
            resolved_source,
            source_artifact,
            resolved_target,
            target_artifact,
        ) = self._resolve_trace_link_endpoints(source_id, target_id)

        self._validate_new_trace_link(
            resolved_source,
            resolved_target,
            link_type,
            ctx=ctx,
            source_artifact=source_artifact,
            target_artifact=target_artifact,
        )

        result = self._persist_trace_link(
            resolved_source,
            resolved_target,
            link_type,
            ctx,
            rationale,
        )

        # Spec §5: a link an agent created is a proposal until a human
        # confirms it. ``api_key_id`` is the proposing key; an explicit
        # suggestion-proposal flag also stamps a human-triggered AI proposal.
        self._stamp_proposed_trace_link(result, ctx, force=proposal)

        # REQ-L2-VS-004: best-effort semantic embedding for similarity search.
        # #1401: dispatched after the commit instead of generated in this
        # request — this call site had no budget at all, so a cold provider
        # blocked a link creation for its full timeout. The row is briefly
        # un-embedded; ``find_similar_trace_links`` reports that window as a
        # ValidationError and ``manage.py backfill_embeddings --model tracelink``
        # is the repair path for a missed dispatch.
        enqueue_rows_after_commit(
            "tracelink",
            [result.id],
            result.tenant_id,
            source="TraceLinkService.create_trace_link",
        )

        self._record_trace_link_created(
            ctx=ctx,
            result=result,
            fallback_entity_id=source_id,
            resolved_source=resolved_source,
            resolved_target=resolved_target,
            source_artifact=source_artifact,
        )

        # P2.6: an allocation is a tier input, not a hierarchy edge, so the
        # hierarchy recompute in ``TraceLinkManager.create`` (which only fires
        # for HIERARCHY_LINK_TYPES) never covered it. Recompute the source
        # Requirement's tier here so a generic ``allocated-to`` write and the
        # ``allocate()`` wrapper reach the same state. The call is a no-op for
        # a non-Requirement source (``recompute_requirement_levels`` filters on
        # ``artifact_type == "Requirement"``) and idempotent, which is why
        # ``allocate()`` may call it a second time after its intent write.
        if link_type == LinkType.ALLOCATED_TO:
            # ADR-028: the edge stays the graph truth; the object next to it
            # carries status/release/primary. One choke point covers
            # ``allocate()`` and a generic ``traceability.create_link``.
            from application.allocation_sync import sync_allocation_for_edge

            # ``result`` is a real row in production; unit tests replace the
            # persistence call with a double. Only a real UUID is a usable
            # tenant filter.
            edge_tenant_id = getattr(result, "tenant_id", None)
            sync_allocation_for_edge(
                requirement_artifact_id=resolved_source,
                element_artifact_id=resolved_target,
                tenant_id=edge_tenant_id if isinstance(edge_tenant_id, UUID) else None,
            )
            recompute_requirement_levels([resolved_source])
        try:
            from memory.capture import capture_decision
            from persistence.identifiers import parse_uuid_or_none

            ws_id = parse_uuid_or_none(
                getattr(ctx, "workspace_id", None)
            ) or getattr(source_artifact, "workspace_id", None)
            capture_decision(
                ctx,
                workspace_id=ws_id,
                artifact_id=resolved_source,
                artifact_type="TraceLink",
                action="link_created",
                title=link_type,
                rationale="",
                status="active",
                extra=f"target={resolved_target};link_id={result.id}",
            )
        except Exception:  # noqa: BLE001
            pass
        return result

    def _resolve_trace_link_endpoints(
        self,
        source_id: UUID,
        target_id: UUID,
    ) -> tuple[UUID, Artifact | None, UUID, Artifact | None]:
        """Resolve both endpoint ids to Artifact ids, keeping the rows (#625).

        Resolves Requirement/ArchitectureElement IDs to Artifact IDs. The
        Artifact rows come back with the ids so the caller's checks can reuse
        them instead of re-SELECTing the same two rows (see #625: seeding the
        E2E fixture workspace issued ~13k single-row pl_artifact SELECTs,
        because each link creation read its two endpoints up to six times).
        """
        resolved_source, source_artifact = self._resolve_artifact(source_id)
        resolved_target, target_artifact = self._resolve_artifact(target_id)
        return resolved_source, source_artifact, resolved_target, target_artifact

    def _validate_new_trace_link(
        self,
        resolved_source: UUID,
        resolved_target: UUID,
        link_type: str,
        *,
        ctx: AuthContext,
        source_artifact: Artifact | None = None,
        target_artifact: Artifact | None = None,
    ) -> None:
        """Validate endpoints and link type before the INSERT.

        Catalog validation: link type must exist, be active, be manually
        creatable, and allow this endpoint pair. Applies to every workspace
        and every artifact type — the se_mode gate and the "non-core types
        pass unchecked" escape are gone (spec section 3.2). This is also
        what rejects a hand-authored 'diagram-ref' (system_owned, see
        link_types/builtin.py), which used to be a hardcoded branch here.

        Raises:
            ValidationError: unknown/inactive link_type, a system-managed
                type on the manual path, a disallowed endpoint pair or a
                cross-workspace link.
            NotFoundError: source or target entity does not exist.
        """
        self._check_link_pair(
            resolved_source,
            resolved_target,
            link_type,
            source_artifact=source_artifact,
            target_artifact=target_artifact,
            manual=True,
        )

        # REQ-L1-044 I4: allocated-to must not target an ancestor of the
        # source (Extended rigor only, gated inside the validator).
        if link_type == LinkType.ALLOCATED_TO:
            self._check_allocation_invariant(resolved_source, resolved_target)
            # P2 (N:1): only ``allocate`` may replace an existing allocation.
            # The generic path must answer 409 instead of silently creating a
            # second edge (which the DB partial unique index would reject with
            # an IntegrityError anyway — this turns it into a clear conflict).
            #
            # The tenant comes from ``ctx`` rather than from the thread-local
            # ``TenantContext`` the default manager resolves: this pre-check
            # must work wherever ``create_trace_link`` is called with a valid
            # AuthContext. Going through ``TraceLink.objects`` made it raise
            # ``TenantContextNotSetError`` whenever the thread-local context
            # was absent (e.g. a service call outside a request, or a test
            # that stubs ``_set_tenant_context``) even though the tenant was
            # known all along. ``unscoped`` narrowed by ``tenant_id`` is the
            # established pattern for that (see e.g. artifact_service).
            from persistence.models import TraceLink

            if TraceLink.unscoped.filter(
                tenant_id=ctx.tenant_id,
                source_id=resolved_source,
                link_type=LinkType.ALLOCATED_TO,
            ).exists():
                # ADR-028 D9: the cardinality is a workspace setting. Under
                # ``multiple`` a second edge is legal; under ``single`` (the
                # default) it stays a conflict.
                from application.allocation_settings import (
                    CARDINALITY_MULTIPLE,
                    cardinality_for,
                )
                from persistence.models import Artifact

                workspace_id = (
                    Artifact.unscoped.filter(
                        id=resolved_source, tenant_id=ctx.tenant_id
                    )
                    .values_list("workspace_id", flat=True)
                    .first()
                )
                cardinality = cardinality_for(
                    tenant_id=ctx.tenant_id, workspace_id=workspace_id
                )
                if cardinality != CARDINALITY_MULTIPLE:
                    raise AllocationConflictError(
                        "This requirement is already allocated; use the "
                        "allocation endpoint to re-allocate it."
                    )

    def _persist_trace_link(
        self,
        resolved_source: UUID,
        resolved_target: UUID,
        link_type: str,
        ctx: AuthContext,
        rationale: str,
    ) -> TraceLink:
        """Delegate the INSERT to the TraceabilityEngine, mapping its errors.

        Raises:
            NotFoundError:   Source or target entity does not exist.
            ValidationError: A duplicate edge (uq_tracelink_edge, issue
                #126), a cross-workspace link, or any rejected input the
                engine reports as TraceLinkError (fix #264 Befund C).
        """
        from django.db import IntegrityError

        from traceability.services import (
            CrossTenantLinkError,
            SourceNotFoundError,
            TargetNotFoundError,
            TraceLinkError,
        )
        from traceability.services import (
            create_trace_link as te_create,
        )

        try:
            return te_create(
                source_id=resolved_source,
                target_id=resolved_target,
                link_type=link_type,
                created_by_id=ctx.user_id,
                rationale=rationale,
            )
        except SourceNotFoundError as exc:
            raise NotFoundError("Source entity not found") from exc
        except TargetNotFoundError as exc:
            raise NotFoundError("Target entity not found") from exc
        except IntegrityError as exc:
            # uq_tracelink_edge (issue #126): the identical edge already
            # exists. A duplicate is a client error, not a server fault.
            raise ValidationError(
                f"A '{link_type}' link between these two artifacts already exists"
            ) from exc
        except TraceLinkError as exc:
            # Fix #264 (Befund C): CycleDetectedError / CrossTenantLinkError /
            # InvalidLinkTypeError derive from Exception, not from this
            # layer's ValidationError, so they used to travel unmapped through
            # Layer 2 and out of the MCP tool — which only catches
            # NotFound/Validation/PermissionDenied — and became an opaque
            # HTTP 500 (-32603). They are all rejected *inputs*, so they map
            # to ValidationError and the caller gets a 400 with the reason.
            if isinstance(exc, CrossTenantLinkError):
                raise ValidationError(
                    "Cross-workspace TraceLinks are not permitted"
                ) from exc
            raise ValidationError(str(exc)) from exc
        except Exception as exc:
            # Re-map cross-tenant errors as ValidationError
            msg = str(exc)
            if "cross" in msg.lower() or "tenant" in msg.lower():
                raise ValidationError(
                    "Cross-workspace TraceLinks are not permitted"
                ) from exc
            raise

    def _stamp_proposed_trace_link(
        self, result: TraceLink, ctx: AuthContext, *, force: bool = False
    ) -> None:
        """Stamp an AI-suggested link as a proposal (Spec §5).

        The normal agent/API-key path is stamped from the credential. An
        explicit *force* is used by the suggestion adapter for a human-triggered
        AI run; in that case ``proposed_by`` stays NULL because the column is an
        API-key foreign key, while ``proposed_at`` is the authoritative M2
        proposal marker and the Suggestion receipt retains the human
        ``created_by``/trigger actor.
        """
        agent_key_context = ctx.actor_type == "agent" and ctx.api_key_id is not None
        if not force and not agent_key_context:
            return

        from django.utils import timezone

        from persistence.models import TraceLink

        proposed_at = timezone.now()
        proposed_by_id = ctx.api_key_id if agent_key_context else None
        TraceLink.objects.filter(id=result.id).update(
            proposed_by_id=proposed_by_id, proposed_at=proposed_at
        )
        result.proposed_by_id = proposed_by_id
        result.proposed_at = proposed_at

    def _record_trace_link_created(
        self,
        *,
        ctx: AuthContext,
        result: TraceLink,
        fallback_entity_id: UUID,
        resolved_source: UUID,
        resolved_target: UUID,
        source_artifact: Artifact | None,
    ) -> None:
        """Audit-entry and TRACE_LINK_CREATED event for the freshly created
        link (Issue #377, context_graph Task 2)."""
        self._audit(
            ctx=ctx,
            operation="create",
            entity_type="TraceLink",
            entity_id=result.id if hasattr(result, "id") else fallback_entity_id,
        )
        self._emit_trace_link_event(
            event_type_name="TRACE_LINK_CREATED",
            link_id=getattr(result, "id", None),
            source_artifact_id=resolved_source,
            target_artifact_id=resolved_target,
            source_artifact=source_artifact,
        )

    def confirm_proposed_link(self, link_id: UUID, ctx: AuthContext) -> TraceLink:
        """Accept an agent-proposed trace link (spec §5).

        Clears ``proposed_by``/``proposed_at`` — the link becomes an ordinary,
        human-owned edge. Idempotent: confirming an already-confirmed link is a
        no-op that returns it unchanged.

        Args:
            link_id: TraceLink primary key.
            ctx: The confirming principal.

        Returns:
            The refreshed TraceLink.

        Raises:
            AgentSelfConfirmError: ``ctx`` is an agent.
            NotFoundError: no such link in the active tenant.
        """
        from persistence.models import TraceLink

        self._set_tenant_context(ctx)
        if ctx.actor_type == "agent":
            raise AgentSelfConfirmError(
                "An AI agent may not confirm a proposed trace link."
            )
        link = TraceLink.objects.filter(id=link_id).first()
        if link is None:
            raise NotFoundError(f"TraceLink {link_id} not found")
        if link.proposed_at is not None or link.proposed_by_id is not None:
            link.proposed_by = None
            link.proposed_at = None
            link.save(update_fields=["proposed_by", "proposed_at", "modified_at"])
            self._audit(
                ctx=ctx,
                operation="update",
                entity_type="TraceLink",
                entity_id=link.id,
                details={"proposal": "confirmed"},
            )
        return link

    @atomic_transaction
    def discard_proposed_link(self, link_id: UUID, ctx: AuthContext) -> None:
        """Reject an agent-proposed trace link by deleting it (spec §5).

        Args:
            link_id: TraceLink primary key.
            ctx: The rejecting principal.

        Raises:
            AgentSelfConfirmError: ``ctx`` is an agent.
            NotFoundError: no such link in the active tenant.
            ValidationError: the link is not a proposal — deleting a confirmed
                link goes through the normal delete path, not this one.
        """
        from persistence.models import TraceLink
        from traceability.trace_link_manager import TraceLinkManager

        self._set_tenant_context(ctx)
        if ctx.actor_type == "agent":
            raise AgentSelfConfirmError(
                "An AI agent may not discard a proposed trace link."
            )
        link = TraceLink.objects.filter(id=link_id).first()
        if link is None:
            raise NotFoundError(f"TraceLink {link_id} not found")
        if not link.is_proposal:
            # Security review M2: a bare ValueError is outside the service
            # error taxonomy, so the REST layer had no mapping for it and the
            # endpoint answered 500 on a plain caller mistake. ValidationError
            # is the taxonomy's "your input is wrong" member -> 400.
            raise ValidationError(
                "TraceLink is not a proposal; use the regular delete endpoint."
            )
        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="TraceLink",
            entity_id=link.id,
            details={"proposal": "discarded"},
        )
        # Route the delete through the same manager path every other delete
        # uses (H-248): ``TraceLinkManager.delete`` takes the tenant graph
        # advisory lock and, for hierarchy link types, recomputes the derived
        # ``Requirement.level`` (ADR-005). Deleting the row directly bypassed
        # both, so a discarded ``decomposes`` / ``derives-from`` proposal left
        # the surviving sub-tree one level too deep and mutated the graph
        # outside the lock every other graph mutation takes.
        try:
            TraceLinkManager().delete(link_id)
        except TraceLink.DoesNotExist as exc:
            raise NotFoundError(f"TraceLink {link_id} not found") from exc

        try:
            from memory.capture import capture_decision
            from persistence.models import Artifact

            from persistence.identifiers import parse_uuid_or_none

            ws_id = parse_uuid_or_none(getattr(ctx, "workspace_id", None))
            if not ws_id:
                ws_id = (
                    Artifact.objects.filter(id=link.source_id)
                    .values_list("workspace_id", flat=True)
                    .first()
                )
            capture_decision(
                ctx,
                workspace_id=ws_id,
                artifact_id=link.source_id,
                artifact_type="TraceLink",
                action="link_deleted",
                title=link.link_type,
                status="deleted",
                extra=f"target={link.target_id};link_id={link_id}",
            )
        except Exception:  # noqa: BLE001
            pass
        from traceability.services import _notify_link_hook

        _notify_link_hook(
            [
                {
                    "action": "deleted",
                    "link_type": link.link_type,
                    "source_id": link.source_id,
                    "target_id": link.target_id,
                }
            ],
            actor_id=ctx.user_id,
        )

    def _emit_trace_link_event(
        self,
        *,
        event_type_name: str,
        link_id: UUID | None,
        source_artifact_id: UUID,
        target_artifact_id: UUID,
        source_artifact: Artifact | None = None,
    ) -> None:
        """Emit a TraceLink* domain event (Issue #377, context_graph Task 2).

        A link has a source AND a target artifact, so unlike every other
        producer's ``payload["artifact_id"]``, TraceLink events carry
        ``source_artifact_id``/``target_artifact_id`` — the projector
        re-derives both endpoints (Task 4). ``entity_id`` is the TraceLink's
        own id (falls back to the source artifact id if the link row is
        unavailable, e.g. a caller that only has the ids post-delete).

        Best-effort resolution, like :meth:`_generate_and_store_embedding`
        below: looking up the workspace id must never fail (or need an
        active tenant context in unit tests, most of which mock
        ``_set_tenant_context`` away entirely per this file's own test
        suite convention) the surrounding create/delete it's attached to —
        see Task 2's "Must not break" clause. That guarantee covers only
        the *lookup*: once a workspace id is known, the actual outbox
        insert (:meth:`_emit_event`) runs unguarded, so a real write
        failure there propagates and rolls back the enclosing
        ``@atomic_transaction`` (SA-02) instead of being swallowed here.
        """
        try:
            from application.models import DomainEventOutbox
            from persistence.models import Artifact

            workspace_id = None
            if source_artifact is not None:
                workspace_id = source_artifact.workspace_id
            if workspace_id is None:
                workspace_id = (
                    Artifact.objects.filter(id=source_artifact_id)
                    .values_list("workspace_id", flat=True)
                    .first()
                )
        except Exception as exc:  # noqa: BLE001 — best-effort, see docstring
            logger.debug(
                "TraceLinkService: %s workspace lookup failed for link=%s: %s",
                event_type_name,
                link_id,
                exc,
            )
            return

        if workspace_id is None:
            # Source artifact already gone (hard-delete cascade) — nothing
            # left to scope the event to; skip rather than emit a
            # malformed event with no workspace.
            return

        self._emit_event(
            self._make_event(
                event_type=getattr(DomainEventOutbox.EventType, event_type_name),
                entity_id=link_id or source_artifact_id,
                workspace_id=workspace_id,
                payload={
                    "source_artifact_id": str(source_artifact_id),
                    "target_artifact_id": str(target_artifact_id),
                },
            )
        )

    # ---------- Semantic similarity (REQ-L2-VS-004) ----------

    def find_similar_trace_links(
        self,
        trace_link_id: UUID,
        ctx: AuthContext,
        limit: int = 10,
        workspace_id: UUID | None = None,
    ) -> list[SimilarTraceLinkDTO]:
        """Return the top-N trace links most similar to *trace_link_id*.

        REQ-L2-VS-004: cosine-distance nearest-neighbour search over the
        pgvector ``embedding`` column, tenant-scoped and excluding the query
        link itself. Mirrors RequirementService.find_similar_requirements.

        Args:
            trace_link_id: Query link (must have a non-null embedding).
            ctx: Caller identity. Required -- the port's QR-S07 READ gate checks
                every hit against it and fails closed without one.
            limit: Max results (clamped to 1..50, default 10).
            workspace_id: Scope of the query link's **source artifact** (T-A2-8).
                With it, the Qdrant adapter addresses the per-workspace alias;
                without it the call degrades to pgvector with
                ``degraded_reason="no_workspace_scope"`` instead of raising.
                The pgvector query is unchanged (it takes no workspace filter
                here), so the default deployment stays byte-identical.

        Raises:
            NotFoundError: Query trace link does not exist.
            ValidationError: Query trace link has no embedding. Since #1401 the
                write path embeds *after* the commit, so a link created in the
                last few seconds legitimately reports this until
                ``embed_rows_task`` has run; ``manage.py backfill_embeddings
                --model tracelink`` is the repair path for a missed dispatch.
            PgVectorUnavailableError: pgvector package/extension unavailable.
            QdrantUnavailableError: Qdrant outage (explicit opt-in only).
        """
        from application.requirement_service import (
            PgVectorUnavailableError,
            QdrantUnavailableError,
        )
        from application.vector_port import (
            COLLECTION_TRACE_LINK,
            QdrantBackendUnavailableError,
            VectorBackendUnavailableError,
            get_similarity_vector_port,
        )
        from persistence.models import TraceLink

        self._set_tenant_context(ctx)

        link = TraceLink.objects.filter(id=trace_link_id).first()
        if link is None:
            raise NotFoundError(f"TraceLink {trace_link_id} not found")
        if link.embedding is None:
            raise ValidationError(
                "TraceLink has no embedding — similarity search not possible"
            )

        safe_limit = max(1, min(int(limit or 10), 50))

        try:
            hits = get_similarity_vector_port(workspace_id).query_similar(
                collection=COLLECTION_TRACE_LINK,
                query_vector=link.embedding,
                tenant_id=ctx.tenant_id,
                # T-A2-8: scope only the Qdrant adapter addresses. No
                # ``workspace_field`` on purpose -- the pgvector path must stay
                # byte-identical to the pre-port site, which had no workspace
                # filter here (the workspace fence for Qdrant hits is applied by
                # the port's hydration step below).
                workspace_id=workspace_id,
                exclude_id=link.id,
                limit=safe_limit,
                # Mirrors the pre-port site: no transaction/iterative scan
                # here. Strict mode still gets one -- the port forces it on
                # whenever it has to post-filter by embedding_model (T-A0-6).
                iterative_scan=False,
                # QR-S07: the port's READ gate needs the caller identity. It is
                # ignored by the pgvector adapter (default path, byte-identical)
                # and REQUIRED by the Qdrant adapter, which fails closed without
                # it -- omitting it would silently empty this method's results.
                ctx=ctx,
            )
        except QdrantBackendUnavailableError as exc:
            raise QdrantUnavailableError(str(exc)) from exc
        except VectorBackendUnavailableError as exc:
            raise PgVectorUnavailableError(str(exc)) from exc

        if not hits:
            return []

        # The port returns only (id, distance); re-fetch the rows to build the
        # DTOs, preserving the port's closest-first order.
        distances = {hit.id: float(hit.distance) for hit in hits}
        rows_by_id = {
            row.id: row for row in TraceLink.objects.filter(id__in=list(distances))
        }

        return [
            SimilarTraceLinkDTO(
                id=rows_by_id[hit.id].id,
                source_id=rows_by_id[hit.id].source_id,
                target_id=rows_by_id[hit.id].target_id,
                link_type=rows_by_id[hit.id].link_type,
                # Cosine distance in [0, 2]; similarity = 1 - distance.
                similarity_score=round(1.0 - distances[hit.id], 6),
            )
            for hit in hits
            if hit.id in rows_by_id
        ]

    # ---------- IF-AS-INT-001 (hard delete only, GH-484) ----------

    def cascade_delete_trace_links(
        self, entity_id: UUID, ctx: AuthContext
    ) -> int:
        """Delete all TraceLinks where source OR target is *entity_id*.

        Runs in the caller's transaction context (ADR-L3-AS005-02) and is the
        one deliberate exception to this service's ``@atomic_transaction``
        wrappers.

        Precondition: this method MUST be called from inside a transaction.
        Outside one, the ``TRACE_LINK_DELETED`` events it emits are not
        atomically bound to the deletion — the outbox rows are autocommitted
        on their own, and the bus reports every one of them as "publish()
        called outside a transaction" (issue #1438). The only production
        caller, ``ArtifactService.delete_artifact``, is ``@atomic_transaction``
        -wrapped and therefore satisfies the precondition.

        Idempotent: deleting a non-existent entity's links is a no-op.

        Returns:
            Number of deleted TraceLinks.
        """
        self._set_tenant_context(ctx)

        from traceability.services import batch_delete_trace_links, query
        from traceability.types import Direction

        # Gather all link IDs where this entity is source or target. The query
        # returns an empty list for an entity without links; it does not raise
        # for that (H-249). A real failure (e.g. QueryTimeoutError) must abort
        # the cascade instead of being logged as "no links" and reported as a
        # successful 0-deleted run.
        link_ids: list[UUID] = []
        for direction in ("upstream", "downstream"):
            results = query(
                artifact_id=entity_id,
                direction=direction,
                transitive=False,
            )
            for item in results:
                if hasattr(item, "link_id"):
                    link_ids.append(item.link_id)

        if not link_ids:
            return 0

        # Snapshot endpoints before delete (Issue #377 Task 2) — batch paths
        # emit one event per affected link, not one batched event, so the
        # projector's per-artifact re-derivation stays simple (Task 4).
        # Best-effort like _emit_trace_link_event itself (see its docstring):
        # this must never block the actual deletion.
        from persistence.models import TraceLink

        try:
            endpoints = list(
                TraceLink.objects.filter(id__in=link_ids).values("id", "source_id", "target_id")
            )
        except Exception:  # noqa: BLE001 — best-effort, see comment above
            endpoints = []

        deleted = batch_delete_trace_links(link_ids)

        for row in endpoints:
            self._emit_trace_link_event(
                event_type_name="TRACE_LINK_DELETED",
                link_id=row["id"],
                source_artifact_id=row["source_id"],
                target_artifact_id=row["target_id"],
            )
        return deleted

    def get_trace_link(self, link_id: UUID, ctx: AuthContext) -> TraceLink:
        """Return a single TraceLink by its own id (Plan E E2.3).

        Backs ``GET /api/v1/tracelinks/{id}/`` and its ``trace-links`` alias.
        Before this method the REST handler was a fixed 404 (there was no
        read-by-id in the service layer), so the route was advertised in the
        OpenAPI document without ever resolving a link.

        The lookup runs on the tenant-scoped default manager after
        :meth:`_set_tenant_context`, mirroring :meth:`delete_trace_link`: a row
        owned by another tenant is therefore indistinguishable from a missing
        one (REQ-L2-TE-011). The related endpoints are selected eagerly because
        the REST layer renders both the link and its suspected/proposal
        metadata in one response.

        Raises:
            NotFoundError: *link_id* does not exist in the active tenant.
        """
        from persistence.models import TraceLink

        self._set_tenant_context(ctx)
        link = (
            TraceLink.objects.select_related("source", "target", "proposed_by")
            .filter(id=link_id)
            .first()
        )
        if link is None:
            raise NotFoundError(f"TraceLink {link_id} not found")
        return link

    @atomic_transaction
    def delete_trace_link(
        self,
        link_id: UUID,
        ctx: AuthContext,
        *,
        confirm_anchor_count: int | None = None,
    ) -> None:
        """Delete a single TraceLink by its own id (Codeberg #336).

        Unlike :meth:`cascade_delete_trace_links` (which deletes links whose
        source/target matches an *entity* id), this deletes the TraceLink
        identified by *link_id* itself, e.g. for ``DELETE
        /api/v1/trace-links/{id}/``.

        Plan F F3-T7 / I-3: a link that still carries ``InlineAnchor`` rows is
        a trace edge *with a text place*. Deleting it silently would leave the
        stored token in the markdown and no edge behind it, so the first call
        answers ``409 ANCHORS_PRESENT`` with the affected count; the caller
        repeats the request with ``confirm_anchor_count=n`` (naming the exact
        count it saw) and this method removes the anchors and the link in one
        transaction. A stale/tampered count is refused with the current count.

        Args:
            link_id: UUID of the TraceLink to delete.
            ctx: Resolved AuthContext.
            confirm_anchor_count: The anchor count the caller explicitly
                confirmed. ``None`` means "I did not see a confirmation" and is
                refused when anchors exist.

        Raises:
            NotFoundError: *link_id* does not exist in the active tenant.
            AgentSelfConfirmError: ``ctx`` is an agent and the link is still a
                proposal (Rule 0, security review M1).
            AnchorsPresentError: The link still has inline anchors and the
                supplied confirmation does not match their count (409).
        """
        from persistence.models import InlineAnchor, TraceLink
        from traceability.trace_link_manager import TraceLinkManager

        self._set_tenant_context(ctx)

        # Snapshot endpoints before delete (Issue #377 Task 2) — gone once
        # TraceLinkManager().delete() removes the row. Kept best-effort for the
        # event/allocation follow-ups below, but a failure is captured, not
        # dropped: the Rule-0 guard needs to know it could not read the
        # proposal state (H-247).
        snapshot_error: Exception | None = None
        try:
            row = (
                TraceLink.objects.filter(id=link_id)
                .values(
                    "source_id",
                    "target_id",
                    "link_type",
                    "proposed_by_id",
                    "proposed_at",
                    "source__workspace_id",
                )
                .first()
            )
        except Exception as exc:  # captured for the guard below, not swallowed
            logger.exception(
                "TraceLinkService: endpoint snapshot failed for link=%s", link_id
            )
            row = None
            snapshot_error = exc

        # Rule 0 (security review M1): ``discard_proposed_link`` refuses an
        # agent, but this generic delete reaches the very same row and used to
        # let the proposing agent erase its own proposal — the human review
        # disappears either way, so the same rule has to hold on both paths.
        # Deliberately NOT best-effort: a security guard that silently skips on
        # a lookup failure is not a guard. Without the snapshot the proposal
        # state is unknown, so an agent is refused (fail closed, H-247) rather
        # than allowed to delete what might be a proposal.
        if ctx.actor_type == "agent":
            if snapshot_error is not None:
                raise AgentSelfConfirmError(
                    "An AI agent may not delete a trace link whose proposal "
                    "state could not be verified."
                ) from snapshot_error
            if row is not None and (
                row["proposed_by_id"] is not None or row["proposed_at"] is not None
            ):
                raise AgentSelfConfirmError(
                    "An AI agent may not delete a proposed trace link. A human "
                    "principal must confirm or discard it."
                )

        # I-3: the anchor register is part of the link's visible state, so a
        # deletion always names the number of text places it will remove.
        anchor_count = InlineAnchor.objects.filter(link_id=link_id).count()
        if anchor_count and confirm_anchor_count != anchor_count:
            raise AnchorsPresentError(
                f"TraceLink {link_id} has {anchor_count} inline anchor(s). "
                "Repeat the deletion with confirm_anchor_count="
                f"{anchor_count} to remove the anchors and the link.",
                count=anchor_count,
            )
        if anchor_count:
            InlineAnchor.objects.filter(link_id=link_id).delete()

        try:
            TraceLinkManager().delete(link_id)
        except TraceLink.DoesNotExist as exc:
            raise NotFoundError(f"TraceLink {link_id} not found") from exc

        if row is not None:
            try:
                from memory.capture import capture_decision

                from persistence.identifiers import parse_uuid_or_none

                ws_id = parse_uuid_or_none(
                    getattr(ctx, "workspace_id", None)
                ) or row.get("source__workspace_id")
                capture_decision(
                    ctx,
                    workspace_id=ws_id,
                    artifact_id=row["source_id"],
                    artifact_type="TraceLink",
                    action="link_deleted",
                    title=row["link_type"],
                    status="deleted",
                    extra=f"target={row['target_id']};link_id={link_id}",
                )
            except Exception:  # noqa: BLE001
                pass

        if row is not None:
            from traceability.services import _notify_link_hook

            _notify_link_hook(
                [
                    {
                        "action": "deleted",
                        "link_type": row["link_type"],
                        "source_id": row["source_id"],
                        "target_id": row["target_id"],
                    }
                ],
                actor_id=ctx.user_id,
            )

        # ADR-028: deleting the edge archives its allocation object. The
        # snapshot above is used because the row is gone at this point.
        if row is not None and row["link_type"] == LinkType.ALLOCATED_TO:
            from application.allocation_sync import revoke_allocation_for_edge

            revoke_allocation_for_edge(
                requirement_artifact_id=row["source_id"],
                element_artifact_id=row["target_id"],
                reason="Trace link deleted.",
            )

        if row is not None:
            # P2.6: dropping an allocation removes the requirement's strongest
            # tier source, so the derived tier must fall back to the hierarchy
            # (or the type/unresolved fallback). ``TraceLinkManager.delete``
            # only recomputes for HIERARCHY_LINK_TYPES; ``allocated-to`` is not
            # one, hence the explicit call here. The snapshot above is
            # best-effort: without it the link type is unknown and the caller's
            # own delete path (e.g. the seed) is responsible for the recompute.
            if row["link_type"] == LinkType.ALLOCATED_TO:
                recompute_requirement_levels([row["source_id"]])
            self._emit_trace_link_event(
                event_type_name="TRACE_LINK_DELETED",
                link_id=link_id,
                source_artifact_id=row["source_id"],
                target_artifact_id=row["target_id"],
            )

    # ---------- Allocation (REQ-L1-042, REQ-L1-044) ----------

    def _check_allocation_invariant(
        self, source_artifact_id: UUID, target_artifact_id: UUID
    ) -> None:
        """Enforce invariant I4 for allocated-to links (REQ-L1-044).

        Applies only when both endpoints resolve to ArchitectureElements
        (Requirement → ArchitectureElement allocations are unaffected).
        The check itself is rigor-gated inside the validator (Extended only).

        Raises:
            ValidationError: If the target is an ancestor of the source.
        """
        from application.validators import ArchitectureElementInvariantValidator
        from persistence.models import ArchitectureElement

        source_el = (
            ArchitectureElement.objects.select_related("artifact")
            .filter(artifact_id=source_artifact_id)
            .first()
        )
        target_el = ArchitectureElement.objects.filter(
            artifact_id=target_artifact_id
        ).first()
        if source_el is None or target_el is None:
            return

        validator = ArchitectureElementInvariantValidator.for_workspace(
            source_el.artifact.workspace_id
        )
        validator.validate_allocation(
            source_element=source_el, target_element=target_el
        )

    @atomic_transaction
    def allocate(
        self,
        requirement_id: UUID,
        architecture_element_id: UUID,
        ctx: AuthContext,
        *,
        mode: str = "replace",
    ):
        """Allocate a Requirement to an ArchitectureElement via allocated-to TraceLink.

        REQ-L1-042: Creates or replaces the allocated-to link. Only one allocation
        per Requirement is allowed; if a previous allocation exists, it is deleted first.

        Runs inside ``@atomic_transaction`` (issue #1438): the replacement is
        two writes (delete the old link, create the new one) plus the
        ``TRACE_LINK_CREATED`` outbox row, and they must share one fate — a
        half-applied allocation or a committed allocation whose event was
        lost are both worse than a clean rollback.

        Args:
            requirement_id: UUID of the Requirement to allocate.
            architecture_element_id: UUID of the target ArchitectureElement.
            ctx: AuthContext for tenant scoping and audit.

        Returns:
            Created TraceLink instance.

        Raises:
            NotFoundError: Requirement or ArchitectureElement not found.
            ValidationError: Invalid entity types or cross-tenant link.
        """
        from persistence.models import (
            AllocationIntent,
            ArchitectureElement,
            Requirement,
            TraceLink,
        )
        from traceability.types import LinkType

        self._set_tenant_context(ctx)

        # Validate that requirement_id is a Requirement
        req = Requirement.objects.filter(id=requirement_id).first()
        if req is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")
        self._assert_not_frozen(req)

        # Validate that architecture_element_id is an ArchitectureElement
        arch_el = ArchitectureElement.objects.filter(id=architecture_element_id).first()
        if arch_el is None:
            raise NotFoundError(f"ArchitectureElement {architecture_element_id} not found")

        # Delete any previous allocated-to link for this requirement
        req_artifact_id = UUID(str(req.artifact_id))
        existing = TraceLink.objects.filter(
            source_id=req_artifact_id,
            link_type=LinkType.ALLOCATED_TO,
        )
        if existing.exists():
            from application.allocation_settings import (
                CARDINALITY_MULTIPLE,
                cardinality_for,
            )

            cardinality = cardinality_for(
                tenant_id=ctx.tenant_id, workspace_id=req.workspace_id
            )
            if mode == "add":
                if cardinality != CARDINALITY_MULTIPLE:
                    from application.base import AllocationConflictError

                    raise AllocationConflictError(
                        "This workspace allows exactly one allocation per "
                        "requirement; switch allocation.cardinality to "
                        "'multiple' to add another."
                    )
                # D9: keep the existing edge; the new allocation becomes a
                # secondary one (is_primary=False via the sync helper).
            else:
                # ADR-028: the replaced allocation is archived, not forgotten.
                from application.allocation_sync import (
                    revoke_allocations_for_requirement,
                )

                revoke_allocations_for_requirement(
                    requirement_artifact_id=req_artifact_id,
                    reason="Replaced by a new allocation.",
                )
                existing.delete()

        # Create new allocated-to link
        result = self.create_trace_link(
            source_id=requirement_id,
            target_id=architecture_element_id,
            link_type=LinkType.ALLOCATED_TO,
            ctx=ctx,
        )
        Requirement.objects.filter(id=requirement_id).update(
            allocation_intent=AllocationIntent.ALLOCATED
        )
        # P2.6: allocation create/change/replace is a tier input. The
        # ``create_trace_link`` call above already recomputed once for the new
        # edge; this second call re-derives after the ``allocation_intent``
        # write. It is idempotent: when the tier did not move the recompute
        # returns no changes and writes nothing, so the duplicate is a no-op
        # rather than a second mutation.
        recompute_requirement_levels([req_artifact_id])
        return result

    def _assert_not_frozen(self, requirement) -> None:
        """Raise 409 when the requirement's workflow state freezes it (P4)."""
        from application.artifact_freeze import is_frozen
        from application.base import WorkflowFrozenError

        info = is_frozen(requirement.artifact)
        if info is not None:
            raise WorkflowFrozenError(
                f"Requirement is frozen in state '{info.state_name}' and "
                "cannot be (re-)allocated.",
                info.state_name,
            )

    @atomic_transaction
    def deallocate(self, *, requirement_id: UUID, ctx: AuthContext) -> None:
        """Remove the requirement's ``allocated-to`` edge (P2).

        Idempotent: no edge means nothing to do. The requirement and its
        workspace are validated so a foreign-tenant id cannot be probed.
        """
        from persistence.models import Requirement, TraceLink
        from traceability.types import LinkType

        self._set_tenant_context(ctx)
        req = Requirement.objects.filter(id=requirement_id).first()
        if req is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")
        self._assert_not_frozen(req)

        from application.allocation_sync import revoke_allocations_for_requirement

        TraceLink.objects.filter(
            source_id=req.artifact_id, link_type=LinkType.ALLOCATED_TO
        ).delete()
        revoke_allocations_for_requirement(
            requirement_artifact_id=UUID(str(req.artifact_id)),
            reason="Requirement deallocated.",
        )
        Requirement.objects.filter(id=requirement_id).update(
            allocation_intent="unassigned"
        )
        recompute_requirement_levels([req.artifact_id])

    def get_allocation_coverage(
        self,
        architecture_element_id: UUID,
        ctx: AuthContext,
    ) -> dict:
        """Get allocation coverage metrics for an ArchitectureElement.

        REQ-L1-042: Returns metrics on how many Requirements are allocated to
        **this** ArchitectureElement.

        Semantics (review finding F8 — the docstring used to promise "and its
        descendants", which the implementation never did and still does not):
        membership is decided solely by the ``allocated-to`` TraceLinks whose
        *target* is this element's Artifact. A Requirement allocated to a child
        element does **not** count towards the parent — the allocation lives on
        the child's own coverage report. ``all_reqs`` is every Requirement in the
        element's workspace, so ``coverage_percent`` is "share of the workspace's
        Requirements that point at this element", not a subtree metric.

        Args:
            architecture_element_id: UUID of the ArchitectureElement to analyze.
            ctx: AuthContext for tenant scoping.

        Returns:
            Dict with keys:
              - allocated_count: Requirements allocated directly to this element.
              - not_allocatable_count: Requirements deliberately excluded
                (``allocation_intent="not_allocatable"``); removed from the
                coverage denominator.
              - coverage_percent: Percentage (0-100) of ``allocated_count`` over
                the allocatable Requirements in the element's workspace
                (GH-1883: renamed from ``coverage_ratio``; the value was always a
                percentage, not a ratio).
              - unallocated_requirements: List of ``{id, uid, title}`` for the
                workspace Requirements not allocated to this element.

        Raises:
            NotFoundError: ArchitectureElement not found.

        Issue #1384: the coverage set is resolved in two bulk queries (the
        workspace's requirements plus the ``allocated-to`` links pointing at
        this element). The previous implementation called
        ``traceability.services.query(direction="downstream")`` once per
        requirement, and that engine issues two SQL statements per call
        (``SET LOCAL statement_timeout`` + ``SELECT``) — 2N+3 queries for N
        requirements. The numbers and the response shape are unchanged.

        F9: the per-requirement path used to inherit that engine's
        ``SET LOCAL statement_timeout = 5000`` (REQ-L2-TE-012). The two bulk
        SELECTs below now run inside
        :class:`persistence.transactions.TransactionContextManager` with the
        same ``GRAPH_QUERY_TIMEOUT_S`` budget, so the timeout guarantee is kept
        rather than silently dropped with the per-row queries.
        """
        from persistence.models import ArchitectureElement, Requirement, TraceLink
        from persistence.transactions import TransactionContextManager
        from traceability.query_engine import GRAPH_QUERY_TIMEOUT_S
        from traceability.types import LinkType

        self._set_tenant_context(ctx)

        # F10: select_related("artifact") — ``arch_el.artifact.workspace_id``
        # below would otherwise cost a second query.
        arch_el = (
            ArchitectureElement.objects.select_related("artifact")
            .filter(id=architecture_element_id)
            .first()
        )
        if arch_el is None:
            raise NotFoundError(f"ArchitectureElement {architecture_element_id} not found")

        # Get all child requirements in the workspace
        # Child requirements are those in the same workspace
        workspace_id = arch_el.artifact.workspace_id
        arch_el_artifact_id = arch_el.artifact_id

        # F9/REQ-L2-TE-012: keep the statement timeout the per-row engine used
        # to enforce. ``SET LOCAL`` is transaction-scoped, hence the explicit
        # atomic block — outside one it would be reverted with its own
        # statement and never apply to the SELECTs.
        with TransactionContextManager(timeout_seconds=GRAPH_QUERY_TIMEOUT_S):
            all_reqs = list(
                Requirement.objects.filter(
                    artifact__workspace_id=workspace_id
                ).values("id", "uid", "title", "artifact_id", "allocation_intent")
            )

            # Issue #1384: one bulk lookup for the allocation edges instead of
            # one graph query per requirement. ``source_id``/``target_id`` are
            # Artifact ids, so the requirement's ``artifact_id`` is the
            # membership key. The queryset is tenant-scoped by ``TenantManager``
            # (as the per-row raw SQL was), and the FK join to the target
            # artifact the raw query performed is implicit here because
            # ``target_id`` is a non-null FK.
            allocated_source_ids = set(
                TraceLink.objects.filter(
                    target_id=arch_el_artifact_id,
                    link_type=LinkType.ALLOCATED_TO,
                ).values_list("source_id", flat=True)
            )

        # Count how many are allocated to this element. ``not_allocatable`` is
        # a deliberate exclusion (P2), so it is never reported as a gap and is
        # removed from the coverage denominator.
        allocated_count = 0
        not_allocatable_count = 0
        unallocated_list = []

        for req in all_reqs:
            if req["artifact_id"] in allocated_source_ids:
                allocated_count += 1
            elif req["allocation_intent"] == "not_allocatable":
                not_allocatable_count += 1
            else:
                unallocated_list.append({
                    "id": req["id"],
                    "uid": req["uid"],
                    "title": req["title"],
                })

        # Calculate coverage percentage over the allocatable requirements only.
        allocatable_total = len(all_reqs) - not_allocatable_count
        coverage_percent = (
            (allocated_count / allocatable_total * 100) if allocatable_total > 0 else 0.0
        )

        return {
            "allocated_count": allocated_count,
            "not_allocatable_count": not_allocatable_count,
            "coverage_percent": coverage_percent,
            "unallocated_requirements": unallocated_list,
        }

    def get_requirement_allocations(
        self,
        requirement_artifact_id: UUID,
        tenant_id: UUID,
        ctx: AuthContext,
    ) -> list[dict]:
        """Return the ArchitectureElements a requirement is allocated to.

        REQ-L1-058 AC3: resolves all ``allocated-to`` TraceLinks whose source is
        the requirement's artifact and returns the target ArchitectureElement
        details. REQ-066: ORM access lives in the service layer.

        Issue #129: the target levels are pre-computed for all resolved
        elements in a single recursive-CTE query via
        ``ArchitectureElement.annotate_levels`` before the dicts are built.
        Reading ``ae.level`` per element would otherwise fall back to a
        per-instance lookup (N+1). A previous ``get_with_level()`` prefetch was
        dead code — ``objects`` is a plain ``TenantManager`` without that
        method, so the endpoint raised ``AttributeError`` on every call; the
        annotation would also have been shadowed by the ``level`` property.

        Args:
            requirement_artifact_id: Artifact UUID of the source requirement.
            tenant_id: Tenant UUID for row scoping.
            ctx: AuthContext for tenant scoping.

        Returns:
            List of dicts with architecture_element_id, architecture_element_title,
            target_level, asil_level, make_or_buy.
        """
        from django.db.models import Prefetch

        from persistence.models import ArchitectureElement, TraceLink

        self._set_tenant_context(ctx)

        trace_links = (
            TraceLink.objects.filter(
                source_id=requirement_artifact_id,
                link_type="allocated-to",
                tenant_id=tenant_id,
            )
            .select_related("target")
            .prefetch_related(
                Prefetch(
                    "target__architecture_element",
                    queryset=ArchitectureElement.objects.all(),
                )
            )
        )

        elements = [
            tl.target.architecture_element
            for tl in trace_links
            if tl.target and hasattr(tl.target, "architecture_element")
        ]
        # Issue #129: one CTE query for all levels instead of one query per
        # ancestor per element.
        ArchitectureElement.annotate_levels(elements)

        return [
            {
                "architecture_element_id": str(ae.id),
                "architecture_element_title": ae.title,
                "target_level": ae.level,
                "asil_level": ae.asil_level,
                "make_or_buy": ae.make_or_buy,
            }
            for ae in elements
        ]

    # ---------- Query ----------

    def query_trace_links(
        self,
        entity_id: UUID,
        direction: str,
        link_type: str | None = None,
        ctx: AuthContext | None = None,
    ) -> list:
        """Query TraceLinks for *entity_id* with optional direction/type filter.

        REQ-L2-AS-010.

        Args:
            entity_id: Starting artifact, Requirement or ArchitectureElement UUID.
            direction: "upstream" | "downstream".
            link_type: Optional filter; ignored if None.
            ctx: AuthContext (required for tenant scoping).
        """
        if ctx is not None:
            self._set_tenant_context(ctx)

        from traceability.services import query

        # Resolve Requirement/ArchitectureElement IDs to Artifact IDs so the
        # TraceabilityEngine can look them up (B-TR-002).
        resolved_id = self._resolve_artifact_id(entity_id)
        results = query(artifact_id=resolved_id, direction=direction)
        if link_type is not None:
            results = [
                r
                for r in results
                if getattr(r, "link_type", None) == link_type
            ]
        return results

    def list_links_for_entity(
        self,
        entity_id: UUID,
        direction: str,
        ctx: AuthContext,
        link_type: str | None = None,
    ) -> list:
        """Return the real TraceLink rows attached to *entity_id* (fix #264).

        Unlike :meth:`query_trace_links`, which returns ``NeighborResult``
        projections carrying only the *neighbour* endpoint, this returns the
        persisted TraceLink ORM instances — with their own primary key and
        both endpoints. That is what a caller needs to prove that a link
        created via :meth:`create_trace_link` actually reached the database
        (Befund B in #264: the write succeeded but every read-back path
        reported nothing, which looked like silent data loss).

        Args:
            entity_id: Artifact or business-entity UUID (resolved internally).
            direction: ``"upstream"`` (entity is the link target) or
                ``"downstream"`` (entity is the link source).
            ctx: AuthContext for tenant scoping.
            link_type: Optional link-type filter.

        Returns:
            List of TraceLink ORM instances.

        Raises:
            NotFoundError: *entity_id* resolves to no known entity.
            ValidationError: *direction* is neither upstream nor downstream.
        """
        if direction not in ("upstream", "downstream"):
            raise ValidationError(
                f"Invalid direction '{direction}'. "
                "Valid directions: ['downstream', 'upstream']"
            )

        self._set_tenant_context(ctx)
        resolved_id = self._resolve_artifact_id(entity_id)

        from traceability.services import list_trace_links

        key = "target_id" if direction == "upstream" else "source_id"
        return list_trace_links(
            filters={key: resolved_id}, link_type=link_type
        )

    def list_links_for_workspace(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        link_type: str | None = None,
    ) -> list:
        """Return every TraceLink whose source lives in *workspace_id* (#264).

        Backs the workspace-level listing of ``GET /api/v1/tracelinks/``,
        which previously returned an unconditional empty page — so a caller
        verifying a freshly created link that way always saw ``count: 0``
        regardless of what was in the database (Befund B in #264).
        """
        self._set_tenant_context(ctx)

        from traceability.services import list_trace_links

        return list_trace_links(workspace_id=workspace_id, link_type=link_type)

    def list_links_for_workspace_queryset(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        link_type: str | None = None,
    ):
        """Lazy variant of :meth:`list_links_for_workspace` (fix #571).

        Returns the queryset itself (not materialized) so the REST layer can
        apply DB-level pagination instead of loading every TraceLink in the
        workspace into memory before slicing — see
        ``traceability.services.list_trace_links_queryset``.
        """
        self._set_tenant_context(ctx)

        from traceability.services import list_trace_links_queryset

        return list_trace_links_queryset(workspace_id=workspace_id, link_type=link_type)

    def list_workspace_links_page(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        link_type: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> dict:
        """Return one page of a workspace's TraceLinks, REST-shaped (#1098).

        Backs the MCP ``traceability.query_links`` tool — the workspace-wide
        enumeration counterpart to ``traceability.query`` (which needs an
        ``artifact_id``). Mirrors the workspace branch of
        ``GET /api/v1/tracelinks/?workspace_id=``: it paginates on the *lazy*
        queryset (:meth:`list_links_for_workspace_queryset`, fix #571), so
        ``LIMIT``/``OFFSET`` are pushed to the database and memory stays
        O(page_size) instead of materializing every link (and its wide pgvector
        embedding) in the workspace.

        Args:
            workspace_id: Workspace whose links to list.
            ctx: AuthContext for tenant scoping.
            link_type: Optional link-type filter (additive; ``None`` = all).
            page: 1-based page number.
            page_size: Rows per page (caller enforces the ceiling).

        Returns:
            A dict with ``count`` (total matching rows), ``page``, ``page_size``,
            ``max_page_size`` and ``results`` (the REST-shaped link dicts).
        """
        queryset = self.list_links_for_workspace_queryset(workspace_id, ctx, link_type)
        total = queryset.count()
        offset = (page - 1) * page_size
        page_rows = list(queryset[offset : offset + page_size])
        return {
            "count": total,
            "page": page,
            "page_size": page_size,
            "max_page_size": MAX_WORKSPACE_LINKS_PAGE_SIZE,
            "results": [_trace_link_to_dict(link) for link in page_rows],
        }

    def list_incoming(self, entity_id: UUID, ctx: AuthContext) -> list[TraceEdgeDTO]:
        """List TraceLinks where *entity_id* is the target (MCP-05, Codeberg #117).

        "Incoming" mirrors upstream traversal (QueryEngine returns the link
        sources for links whose target is *entity_id*, see
        propagate_suspect_status below for the upstream/downstream convention).
        """
        neighbors = self.query_trace_links(entity_id, direction="upstream", ctx=ctx)
        return [
            TraceEdgeDTO(
                source_id=n.entity_id, target_id=entity_id, link_type=n.link_type
            )
            for n in neighbors
        ]

    def list_outgoing(self, entity_id: UUID, ctx: AuthContext) -> list[TraceEdgeDTO]:
        """List TraceLinks where *entity_id* is the source (MCP-05, Codeberg #117)."""
        neighbors = self.query_trace_links(entity_id, direction="downstream", ctx=ctx)
        return [
            TraceEdgeDTO(
                source_id=entity_id, target_id=n.entity_id, link_type=n.link_type
            )
            for n in neighbors
        ]

    def propagate_suspect_status(
        self,
        source_id: UUID,
        ctx: AuthContext,
        *,
        audit_entry_id: UUID | None = None,
    ) -> int:
        """Flag the artifacts a change to *source_id* makes questionable (SN-30).

        Dispatches on each link type's ``suspect_rule`` from the workspace
        catalog rather than flooding a direction-agnostic transitive hull.
        This is the mechanism behind P0 issue #849: the ``suspect`` column and
        its serializer field already existed, but nothing ever consulted the
        link type, so ``allocated-to`` (which propagates source -> target)
        never fired at all and ``references`` fired when it should not have.

        Rule dispatch (direction convention: ``decomposes`` runs
        parent -> child, ``derives-from`` runs child -> parent — see
        ``traceability/audit/hierarchy.py``)::

            target_change_flags_source     changed == link.target -> flag source
            source_change_flags_target     changed == link.source -> flag target
            parent_change_flags_children   changed == link.source (the parent)
                                                            -> flag target (child)
            none                           nothing

        ``parent_change_flags_children`` shares the ``source_change_flags_target``
        branch on purpose: for a hierarchy link the parent *is* the source, so
        the two are the same traversal. It stays a distinct configurable value
        because it documents intent for hierarchy types.

        **One hop only.** The previous implementation walked the full recursive
        CTE closure; the spec describes a single hop, and each flagged artifact
        propagates further when *it* is edited. ``SUSPECT_PROPAGATION_MAX_DEPTH``
        is consequently no longer read.

        Args:
            source_id: The artifact (or business entity) that changed.
            ctx: Resolved AuthContext.
            audit_entry_id: ``audit.AuditEntry.id`` of the triggering change,
                recorded on every link that actually *caused a flag* — not on
                every link whose rule matched. A link whose far end is a type
                with no ``suspect`` column, or is already suspect, fires no
                flag and is therefore left unstamped.

        Returns:
            Number of artifacts newly flagged suspect.
        """
        if ctx is not None:
            self._set_tenant_context(ctx)

        try:
            resolved_id = self._resolve_artifact_id(source_id)
        except NotFoundError:
            return 0

        from link_types.catalog import resolve_catalog
        from persistence.models import (
            ArchitectureElement,
            Artifact,
            Requirement,
            TestCase,
            TraceLink,
        )

        artifact = Artifact.objects.filter(id=resolved_id).only("workspace_id").first()
        if artifact is None:
            return 0
        catalog = resolve_catalog(artifact.workspace_id)

        # One query for both directions; the rule decides which side counts.
        links = list(
            TraceLink.objects.filter(
                Q(source_id=resolved_id) | Q(target_id=resolved_id)
            ).only("id", "source_id", "target_id", "link_type")
        )

        dependent_ids, fired = self._collect_suspect_dependents(
            resolved_id, catalog, links
        )
        if not dependent_ids:
            return 0

        # H-251: the suspect flags, their provenance stamps and the
        # notifications are one propagation. Without a transaction boundary a
        # failure after the flags were written left them set with no stamp (and
        # possibly no notification) — half-propagated state. The notification
        # keeps its "never breaks the caller" contract inside its own
        # savepoint: a swallowed DB error rolls back only the notification
        # rows, never the surrounding write transaction.
        flagged = 0
        newly_flagged_ids: set[UUID] = set()
        stamped_link_ids: list[UUID] = []
        with transaction.atomic():
            flagged, newly_flagged_ids = self._flag_suspect_artifacts(
                dependent_ids, (Requirement, ArchitectureElement, TestCase)
            )

            stamped_link_ids = self._stamp_suspect_provenance(
                fired, newly_flagged_ids, audit_entry_id
            )

            with transaction.atomic():
                self._notify_suspect_flagged(newly_flagged_ids, ctx)

        logger.info(
            "Suspect propagation from %s: %d artifact(s) flagged; "
            "%d of %d matching link(s) stamped.",
            resolved_id,
            flagged,
            len(stamped_link_ids),
            len(fired),
        )
        return flagged

    def _collect_suspect_dependents(
        self,
        resolved_id: UUID,
        catalog,
        links,
    ) -> tuple[set[UUID], list[tuple[UUID, UUID]]]:
        """Apply each link's ``suspect_rule`` (see the rule-dispatch table on
        :meth:`propagate_suspect_status`) to collect the endpoints to flag.

        Returns:
            ``(dependent_ids, fired)`` — the artifact ids to flag and, per
            firing link, ``(link id, the artifact id at the *other* end)``.
            The second element is what decides whether the link may carry the
            provenance stamp.
        """
        dependent_ids: set[UUID] = set()
        fired: list[tuple[UUID, UUID]] = []

        for link in links:
            definition = catalog.get(link.link_type)
            if definition is None:
                continue  # unknown or deactivated type: no propagation
            rule = definition.get("suspect_rule", "none")
            if rule == "none":
                continue

            if rule == "target_change_flags_source":
                if link.target_id != resolved_id:
                    continue
                other_id = link.source_id
            elif rule in ("source_change_flags_target", "parent_change_flags_children"):
                # Identical traversal: for a hierarchy link the parent is the
                # source (see the direction table in the docstring).
                if link.source_id != resolved_id:
                    continue
                other_id = link.target_id
            else:
                logger.warning(
                    "Unknown suspect_rule '%s' on link type '%s'; skipping.",
                    rule,
                    link.link_type,
                )
                continue

            if other_id == resolved_id:
                continue  # self-link: never flag the changed artifact itself
            dependent_ids.add(other_id)
            fired.append((link.id, other_id))

        return dependent_ids, fired

    def _flag_suspect_artifacts(
        self,
        dependent_ids: set[UUID],
        models,
    ) -> tuple[int, set[UUID]]:
        """Flag every dependent artifact that is not yet suspect.

        Only the passed-in models carry a ``suspect`` column today (see the
        Merkposten in the Task 14 ledger entry: it belongs on ``Artifact``).
        An ``Adr``/``Risk``/``StakeholderNeed``/``Goal``/``Issue`` at the far
        end is silently skipped — and so is an artifact that was already
        suspect.

        Returns:
            ``(flagged count, ids actually written)``.
        """
        flagged = 0
        newly_flagged_ids: set[UUID] = set()
        for model in models:
            # H-250: a bare re-read + UPDATE is racy. Between the two another
            # transaction may flag the same rows first, and ORing the candidate
            # set into ``newly_flagged_ids`` then reported ids this call never
            # transitioned (wrong provenance stamps, false notifications).
            # ``select_for_update`` runs in the caller's transaction and makes
            # the read-decide-write window exclusive, so the rows returned here
            # are exactly the ones this call flips.
            candidate_ids = list(
                model.objects.select_for_update()
                .filter(artifact_id__in=dependent_ids, suspect=False)
                .values_list("artifact_id", flat=True)
            )
            if not candidate_ids:
                continue
            written = model.objects.filter(
                artifact_id__in=candidate_ids, suspect=False
            ).update(suspect=True)
            if written:
                flagged += written
                # The locked rows cannot have been changed by anyone else, so
                # every candidate was transitioned by this call.
                newly_flagged_ids.update(candidate_ids)

        return flagged, newly_flagged_ids

    def _stamp_suspect_provenance(
        self,
        fired: list[tuple[UUID, UUID]],
        newly_flagged_ids: set[UUID],
        audit_entry_id: UUID | None,
    ) -> list[UUID]:
        """Stamp every link that actually caused a flag.

        Returns:
            The stamped link ids (the caller logs the count).
        """
        from django.utils import timezone

        from persistence.models import TraceLink

        stamped_link_ids = [
            link_id for link_id, other_id in fired if other_id in newly_flagged_ids
        ]
        if stamped_link_ids:
            TraceLink.objects.filter(id__in=stamped_link_ids).update(
                suspect_flagged_at=timezone.now(),
                suspect_source_change=audit_entry_id,
            )
        return stamped_link_ids

    def _notify_suspect_flagged(
        self, newly_flagged_ids: set[UUID], ctx: AuthContext
    ) -> None:
        """Notify owner/reporter of freshly flagged artifacts (MiS spec §5.2).

        ``newly_flagged_ids`` — not ``fired`` — is the ground truth for "was
        actually flagged"; notifying off ``fired`` would raise false
        notifications for far ends that are non-flaggable or were already
        suspect. Best-effort: the producer never raises, and the local import
        avoids a module-load cycle (notification_service imports from
        application, comment_service imports notification_service).
        """
        if not newly_flagged_ids or ctx is None:
            return

        from application.notification_service import notify_suspect_flagged

        for flagged_artifact_id in newly_flagged_ids:
            notify_suspect_flagged(
                artifact_id=flagged_artifact_id,
                tenant_id=ctx.tenant_id,
                actor_user_id=ctx.user_id,
            )


def resolve_artifact_id_or_none(entity_id: UUID) -> UUID | None:
    """Best-effort business-entity id -> Artifact id, ``None`` on a miss.

    Menschen-im-System spec §5: notifications reference the generic Artifact,
    but their producers (workflow engine, the ten update services) hold
    business-entity ids. Reuses ``TraceLinkService.resolve_entity_to_artifact_id``
    — the public wrapper added by fix #264 — instead of adding a twelfth place
    that has to learn about every new artifact type; reaching into the private
    ``_resolve_artifact_id`` is exactly what #264 fixed (the recurring root
    cause of #237 / #264 / #407).

    Returns None instead of raising: a missing Artifact must never break the
    mutation that triggered the notification.
    """
    try:
        return TraceLinkService().resolve_entity_to_artifact_id(entity_id)
    except NotFoundError:
        return None


__all__ = [
    "MANUAL_LINK_TYPES",
    "VALID_LINK_TYPES",
    "SimilarTraceLinkDTO",
    "TraceLinkService",
    "resolve_artifact_id_or_none",
]
