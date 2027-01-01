"""
COMP-AS-002 RequirementService — Requirement CRUD + Decomposition.

leaf_id : COMP-AS-002
req_id  : REQ-L2-AS-003 (Requirement CRUD), REQ-L2-AS-013 (LLM Orchestration),
          REQ-L2-AS-024 (Decomposition), REQ-L2-AS-015 (GitHub Integration)

Orchestrates:
  IF-AS-INT-002   TraceLinkService.create_trace_link         (parent-child links)
  IF-AS-INT-008   PresetPolicyService.is_change_reason_required
  IF-AS-INT-009   DomainEventBus  →  RequirementCreated/Updated/Deleted (Outbox)
  IF-AS-EXT-OUT-001  workflow.services.initialize_workflow_states / transition
  IF-AS-EXT-OUT-005  llm_adapter.services.decompose_requirement / validate_artifact
  IF-AS-EXT-OUT-007  persistence.models.Requirement / Artifact (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-002_RequirementService/
      L3_COMP-AS-002_RequirementService_Architecture.md

ADR-L3-AS002-01: Decomposition is one atomic TX.
ADR-L3-AS002-02: change_reason validated via PresetPolicyService.
ADR-L3-AS002-03: LLM not configured → explicit LlmNotConfiguredError.
"""
from __future__ import annotations

import functools
import logging
import re
from dataclasses import asdict, dataclass, field, is_dataclass
from typing import Any, NamedTuple
from uuid import UUID

from django.core.cache import cache
from django.db import IntegrityError
from django.db.models import F, Q, QuerySet

from application.artifact_service import (
    ArtifactService,
    _clean_custom_fields,
    _parent_id_error,
    _recompute_derived_levels,
    clean_free_text_field,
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
from application.embedding_dispatch import enqueue_rows_after_commit
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from application.reaction_rules.writes import (
    attribute_values,
    before_delete,
    note_write,
    rule_write,
    sent_names,
)
from application.requirement_filters import allocated_q, level_q
from application.requirement_update import RequirementUpdate
from application.vector_port import (
    COLLECTION_REQUIREMENT,
    QdrantBackendUnavailableError,
    VectorBackendUnavailableError,
    get_vector_port,
)
from attribute_definitions.field_validation import (
    FieldValidationError,
    normalize_criteria_list,
)
from auth_tenancy.context import AuthContext
from persistence.models import (
    Artifact,
    Requirement,
    RequirementLevelSource,
    Tenant,
    Workspace,
)
from persistence.transactions import TransactionContextManager, atomic_transaction
from traceability.types import LinkType
from workflow import state_reader

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET



logger = logging.getLogger(__name__)

# #45 (IEEE 29148 §5.2.4): "and"/"or" conjunctions in a requirement title
# usually indicate it bundles more than one testable statement. Word-boundary
# match so this doesn't false-positive on substrings ("Android", "Norway").
_NON_ATOMIC_TERM_PATTERN = re.compile(r"\b(and|or)\b", re.IGNORECASE)

# GH-796: check_consistency() dispatches an async Celery task and returns
# only a task_id -- with no record of which tenant dispatched it, a status
# poll could not be scoped and any authenticated caller could probe another
# tenant's task_id. Mirrors bundle_compression_service's
# _TASK_TENANT_CACHE_PREFIX pattern (ADR-03 row-level tenant isolation).
_CONSISTENCY_TASK_TENANT_CACHE_PREFIX = "requirement_consistency_task_tenant"
_CONSISTENCY_TASK_TENANT_TTL_SECONDS = 86400

# #2012: the legacy free-text ``acceptance_criteria`` column is a synchronous
# *mirror* of the authoritative structured ``acceptance_criteria_items`` list.
# The cap matches ``RequirementWriteSerializer.acceptance_criteria``'s
# ``SanitizedCharField(max_length=20000)`` (rest_api/serializers_entity.py), so a
# mirror produced through a service/MCP write obeys the same limit a REST write
# would. The structured list keeps the full text; only the mirror is capped.
_ACCEPTANCE_TEXT_MAX_LENGTH = 20_000


def _materialize_acceptance_text(criteria: list[dict[str, Any]]) -> str:
    """Deterministic free-text projection of the authoritative criteria list.

    #2012: every structured write re-materializes the mirror in the same
    transaction. Joining the normalized (already stripped) ``text`` values with
    newlines makes the projection stable and independent of dict ordering; the
    sanitizer is the same guard the free-text write paths use (HTML/script URI
    rejection). ``fulfilled`` / ``evidence_ref`` live only in the list and are
    never derived from, or overwritten by, this text.

    Each text is sanitized INDIVIDUALLY, before the join. The guard normalizes a
    value by stripping C0 controls (including ``\\n``) before matching dangerous
    URI schemes, so sanitizing the synthesized joined string would reject two
    perfectly harmless criteria ("see java" + "script:alert(1)") that only form
    a token across the boundary. No check is skipped: every individual text
    still goes through :func:`clean_free_text_field` exactly as before.
    """
    cleaned_texts = [
        clean_free_text_field(str(item.get("text", "")).strip(), "acceptance_criteria")
        or ""
        for item in criteria
    ]
    joined = "\n".join(cleaned_texts).strip()
    return joined[:_ACCEPTANCE_TEXT_MAX_LENGTH].rstrip()


def _seed_criteria_from_text(text: str) -> list[dict[str, Any]]:
    """The single criterion a text-only write seeds into the structured list.

    #2012: a text-only write (create / update without ``acceptance_criteria_items``)
    makes that text authoritative, so the list becomes exactly one unchecked,
    unevidenced criterion. Structured writes overwrite this seed through
    :meth:`RequirementService.set_acceptance_criteria` (REST precedence:
    structured wins when both fields are supplied in one request).
    """
    return [{"text": text.strip(), "fulfilled": False, "evidence_ref": None}]


def _sync_criteria(requirement: Requirement, computed: set[str]) -> set[str]:
    """Seed the authoritative criteria list from a text set by a rule (#2012)."""
    if "acceptance_criteria" not in computed:
        return set()
    text = requirement.acceptance_criteria or ""
    items = _seed_criteria_from_text(text) if text.strip() else []
    requirement.acceptance_criteria_items = items
    requirement.acceptance_criteria = _materialize_acceptance_text(items)
    return {"acceptance_criteria_items", "acceptance_criteria"}


def detect_non_atomic_terms(title: str) -> list[str]:
    """Return the distinct conjunction words found in ``title``, lowercased.

    Deliberately a lightweight, always-available heuristic (no LLM call) —
    a non-blocking hint, not a validation gate. Empty list means "no
    conjunctions found", not "confirmed atomic": the check cannot detect
    every non-atomic phrasing (e.g. semicolon-joined clauses), only the
    literal 'and'/'or' pattern IEEE 29148 §5.2.4 calls out.
    """
    return sorted({m.group(1).lower() for m in _NON_ATOMIC_TERM_PATTERN.finditer(title or "")})


def normalized_title(title: str) -> str:
    """Return *title* in the one form duplicate detection compares (issue #1178).

    NORMALISATION RULE (defined here once, reused by every caller):

        ``str(title).strip().casefold()``

    * ``str()`` first, so a non-string cell cannot raise on the way in;
    * ``strip()`` drops the surrounding whitespace a CSV cell or a paste
      carries (``"  Foo Bar "``);
    * ``casefold()`` makes the comparison case-insensitive (``"Foo Bar"`` ==
      ``"foo bar"``).

    Whitespace *inside* the title stays significant, on purpose: the CSV
    importer applies exactly this rule too (``ImportService._natural_key`` /
    ``_dedupe_rows``), so both entry paths agree on what "the same title"
    means. Collapsing inner runs of whitespace would make the two rules
    disagree — a row the importer calls a duplicate the create path would
    accept, and vice versa.
    """
    return str(title or "").strip().casefold()


def _dto_value(value: object) -> Any:
    """Resolve a command field to the legacy service-local value.

    ``UNSET`` means "the caller did not send this field" and becomes ``None``
    at the service boundary, which the existing ``is not None`` /
    ``is not _UNSET`` checks already interpret correctly. Every other value —
    including an explicit ``None`` — is passed through unchanged, so the
    nullable-field "clear to NULL" path keeps its distinct meaning.
    """
    return None if value is _UNSET else value


class _UpdateLocals(NamedTuple):
    """The resolved service-locals of :meth:`RequirementService.update_requirement`.

    R2C-003: the DTO-driven update body needs exactly the locals the legacy
    keyword body declared inline. Resolving them once, here, keeps that body a
    pure transcription — every downstream ``is not None`` / ``is not _UNSET``
    check keeps its original meaning.

    The first group went through :func:`_dto_value`, so ``UNSET`` and an
    explicit ``None`` both read as ``None`` ("unchanged"). The trailing group
    keeps the ``UNSET`` sentinel: its ``is not _UNSET`` branches are the
    load-bearing partial-PATCH distinction between "omitted" and "clear to
    NULL", so it must stay distinguishable from an explicit ``None``.
    """

    title: Any
    description: Any
    acceptance_criteria: Any
    rationale: Any
    source: Any
    category: Any
    change_reason: Any
    type: Any
    suspect: Any
    allocation_intent: Any
    expected_version: Any
    complexity_fibonacci: object
    verification_method: object
    parent_id: object
    uid: object
    custom_fields: object


#: #2294: the ``pl_artifact.parent_id`` foreign key. Its constraint name carries
#: a migration-generated hash suffix
#: (``pl_artifact_parent_id_71baafe4_fk_pl_artifact_id``), so the check below
#: keys on the column prefix rather than the full name — same narrow matching
#: pattern as ``main_goal_service._is_sequence_number_collision``.
_PARENT_FK_COLUMN = "pl_artifact_parent_id"


def _is_parent_fk_violation(exc: IntegrityError) -> bool:
    """True only when *exc* is the ``pl_artifact.parent_id`` foreign key.

    Prefers psycopg's structured diagnostics
    (``exc.__cause__.diag.constraint_name``), which a real Postgres driver
    populates and unrelated error text cannot spoof; falls back to the message
    for callers/tests that raise a bare ``IntegrityError``.
    """
    diag = getattr(exc.__cause__, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name is not None:
        return constraint_name.startswith(_PARENT_FK_COLUMN)
    return _PARENT_FK_COLUMN in str(exc)


def _map_parent_fk_error(func):
    """Translate the deferred ``parent_id`` FK violation into a typed 400 (#2294).

    ``Artifact.parent`` is ``DEFERRABLE INITIALLY DEFERRED``, so PostgreSQL only
    rejects a dangling parent id at COMMIT — i.e. when the inner
    ``@atomic_transaction`` closes its block, after the method body has already
    returned. That is precisely why a bad ``parent_id`` used to escape as an
    opaque 500 (REST) / ``INTERNAL_ERROR`` (MCP): the exception is raised
    outside the body, so no ``try`` inside it can see it.

    ``create_requirement`` resolves and validates the parent before writing
    (:meth:`RequirementService._resolve_create_parent`), so this wrapper is
    defence in depth for the residual race (the parent being deleted between
    validation and commit) and for any future writer of the FK.

    Only this one constraint is translated; every other ``IntegrityError``
    propagates untouched so a genuine data fault stays loud.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except IntegrityError as exc:
            if not _is_parent_fk_violation(exc):
                raise
            raise _parent_id_error(
                "'parent_id' does not reference an existing artifact"
            ) from exc

    return wrapper


class PgVectorUnavailableError(RuntimeError):
    """Raised when pgvector (package or ``vector`` extension) is unavailable.

    REQ-L2-VS-004: similarity search depends on pgvector. When the Python
    package is missing or the DB extension is not installed, the REST layer
    maps this to HTTP 503 (service unavailable) rather than a 500.
    """


class QdrantUnavailableError(PgVectorUnavailableError):
    """Raised when the optional Qdrant vector backend is unavailable.

    ADR-020 V2. Subclasses :class:`PgVectorUnavailableError` so the existing
    REST mapping (HTTP 503, ``SERVICE_UNAVAILABLE``) is unchanged; only the
    message names the actual backend. The port's
    :class:`application.vector_port.QdrantBackendUnavailableError` is
    translated into this class at the call site.
    """


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class RequirementDTO:
    """Read-oriented DTO returned by RequirementService methods."""

    id: UUID
    workspace_id: UUID
    title: str
    description: str
    category: str
    status: str
    version: int

    @classmethod
    def from_orm(cls, req: Requirement) -> RequirementDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1).

        Task 12: the ``status`` column is dropped. Falls back to the
        "draft" preset initial state when the engine has no
        ``WorkflowItemState`` row for it -- Requirement can live in a
        definition-less workspace (no WorkflowEngineDefinition at all), so
        this is a real, not just theoretical, case -- or when no tenant
        context is active (e.g. a caller building the DTO outside a
        request-scoped service call). Documented, reviewed data-loss
        tradeoff (see Task 12 report Finding 2).
        """
        try:
            engine_status = state_reader.current_state("Requirement", req.id)
        except Exception:  # noqa: BLE001 -- TenantContextNotSetError or similar
            engine_status = None
        return cls(
            id=req.id,
            workspace_id=req.artifact.workspace_id,
            title=req.title,
            description=req.description,
            category=req.category,
            status=engine_status or state_reader.initial_state("Requirement"),
            version=req.version,
        )


@dataclass
class DecompositionResultDTO:
    """Result of a decompose() operation."""

    parent_id: UUID
    children: list[RequirementDTO] = field(default_factory=list)
    trace_link_ids: list[UUID] = field(default_factory=list)


@dataclass
class SimilarRequirementDTO:
    """A single similarity-search hit (REQ-L2-VS-004)."""

    id: UUID
    uid: str | None
    title: str
    category: str
    status: str
    similarity_score: float


# ---------------------------------------------------------------------------
# RequirementService
# ---------------------------------------------------------------------------


class RequirementService(ServiceBase):
    """COMP-AS-002 — Requirement CRUD, decomposition and LLM validation."""

    def __init__(
        self,
        trace_link_service=None,
        preset_policy_service=None,
    ) -> None:
        from application.preset_policy_service import get_preset_policy_service
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()
        self._preset_policy = preset_policy_service or get_preset_policy_service()

    # ---------- CRUD (REQ-L2-AS-003) ----------

    def _validate_no_parent_cycle(
        self, artifact_id: UUID, new_parent_id: UUID
    ) -> None:
        """Reject a re-parent that would make *artifact_id* its own ancestor.

        Delegates to :meth:`ArtifactService._detect_cycle` (a static method, and
        the single ancestor walk in the codebase) so ADR-005's new
        ``update_requirement(parent_id=...)`` path refuses exactly the same
        cycles ``ArtifactService.update_artifact`` refuses — a self-reference
        and a longer ``A -> B -> C, C.parent = A`` chain alike. Without it a
        Requirement PATCH could build a cycle that the derivation's own cycle
        guard would then have to silently answer with NULL levels for.
        """
        if new_parent_id == artifact_id:
            raise ValidationError(
                f"Cycle detected: self-reference (id={artifact_id})"
            )
        cycle_path = ArtifactService._detect_cycle(new_parent_id, artifact_id)
        if cycle_path:
            path_str = "→".join(str(node) for node in cycle_path)
            raise ValidationError(f"Cycle detected: {path_str}→{artifact_id}")

    def _duplicate_title_warning(
        self, workspace_id: UUID, title: str
    ) -> str | None:
        """Issue #1178: NON-BLOCKING warning for a normalized-equal title.

        Returns a human-readable warning when the workspace already stores a
        requirement with the same title under :func:`normalized_title`, else
        ``None``. The caller still creates its row — a hard rejection would be
        a breaking change for every create client (REST and MCP), which the
        issue explicitly rules out. Titles carry no uniqueness constraint, so
        this reports a likely-unintended duplicate instead of enforcing one.

        Workspace-scoped (not tenant): ReqIF/CSV import legitimately copies the
        same titles into a different workspace of the same tenant, exactly like
        ``_dedupe_rows`` scopes its own title lookup (issue #1194).

        The message names the existing row's ``uid`` so the user can find it,
        and echoes no user-controlled text of its own.
        """
        normalized = normalized_title(title)
        if not normalized:
            return None
        existing = (
            Requirement.objects.filter(
                artifact__workspace_id=workspace_id, title__iexact=normalized
            )
            .values("uid")
            .first()
        )
        if existing is None:
            return None
        return (
            "A requirement with a normalized-equal title already exists in "
            f"this workspace (uid '{existing['uid'] or 'unset'}'); this "
            "requirement was created anyway."
        )

    def _assert_uid_unique_in_workspace(
        self,
        workspace_id: UUID,
        uid: str | None,
        *,
        exclude_id: UUID | None = None,
    ) -> None:
        """#44: reject a client-supplied ``uid`` that collides within the
        same workspace.

        Scoped to workspace (not tenant): ReqIF import legitimately
        duplicates identifiers into a different workspace of the same
        tenant, so a tenant-wide constraint would be a behaviour change for
        that path. This check only guards the API/service-level create and
        update entry points.
        """
        if not uid:
            return
        qs = Requirement.objects.filter(artifact__workspace_id=workspace_id, uid=uid)
        if exclude_id is not None:
            qs = qs.exclude(id=exclude_id)
        if qs.exists():
            raise ValidationError(
                f"uid '{uid}' already exists in this workspace"
            )

    @_map_parent_fk_error
    @atomic_transaction
    @rule_write()
    def create_requirement(
        self,
        workspace_id: UUID,
        title: str,
        ctx: AuthContext,
        description: str = "",
        acceptance_criteria: str = "",
        rationale: str = "",
        source: str = "",
        category: str = "",
        parent_id: UUID | None = None,
        type: str = "SyReq",
        complexity_fibonacci: int | None = None,
        verification_method: str | None = None,
        uid: str | None = None,
        custom_fields: dict | None = None,
    ) -> Requirement:
        """Create a Requirement with initial workflow state.

        REQ-L2-AS-003: creates Requirement + initialises WorkflowState.
        REQ-L3-RF003-005: Accepts SE mask fields (type,
        complexity_fibonacci, verification_method).
        Note: moscow_priority lives on StakeholderNeed (migration 0020).
        REQ-L2-RF-025 AC3: Accepts uid for stable identification.

        ADR-005: there is deliberately **no** ``level`` parameter. The V-model
        cascade level is derived from the hierarchy, so the only way to place a
        new Requirement in the cascade is to give it a parent
        (:func:`traceability.audit.hierarchy.recompute_requirement_levels` runs
        at the end of this method and derives the level from the ``parent_id``
        written above). A client that used to pass a level here would silently
        store something the hierarchy does not say — the exact defect ADR-005
        removes.

        Issue #1178: when the workspace already holds a requirement with a
        normalized-equal title, the returned ORM object carries a transient
        ``duplicate_title_warning`` attribute (never persisted) that the create
        transports mirror into an additive ``warnings`` list. The row is still
        created — a rejection here would break every create client.

        Issue #2294: ``parent_id`` is resolved and validated here, exactly like
        the update path (#2008) — see :meth:`_resolve_create_parent`. The value
        used to be written straight into ``pl_artifact.parent_id``, so the
        Requirement *entity* id every read endpoint returns (``id``, as opposed
        to ``artifact_id``) became a deferred foreign-key violation at COMMIT
        and answered 500 instead of 201/400.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        # #2441: ``type`` is a closed enum on the wire (REST serializer, MCP
        # schema) but was never checked here - the one layer every transport
        # funnels through. A suggestion payload carrying ``type: "functional"``
        # was therefore written to the column and failed later, outside this
        # method, as an unmapped 500 on accept. Rejecting at the boundary turns
        # that into a 400 that names the field, and no invalid row is written.
        from application.requirement_types import (
            REQUIREMENT_TYPES,
            is_requirement_type,
        )

        if not is_requirement_type(type):
            raise ValidationError(
                "type must be one of "
                f"{', '.join(REQUIREMENT_TYPES)} (got {type!r})."
            )

        # Tenant and Workspace are imported at module level to allow test mocking.
        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        self._assert_uid_unique_in_workspace(workspace_id, uid)

        # #2294: resolve entity id -> artifact id, validate type and workspace
        # BEFORE the row is written (the update path's _apply_parent_update is
        # the reference implementation).
        parent_artifact_id = self._resolve_create_parent(parent_id, workspace_id)

        # #709: reject HTML markup / script URIs before any row is written.
        # Defense in depth (see clean_free_text_field docstring) — this is
        # what closes the MCP `requirement.create` bypass, since MCP calls
        # this service directly and never runs the REST serializer/ViewSet
        # guard that already protects the REST boundary.
        title = clean_free_text_field(title, "title")
        description = clean_free_text_field(description, "description")
        acceptance_criteria = clean_free_text_field(
            acceptance_criteria, "acceptance_criteria"
        ) or ""
        # #2012: the structured list is the single authoritative store. A
        # text-only create seeds exactly one criterion from the (sanitized) text
        # and derives the mirror back from it, so read-back through MCP and the
        # release gate sees what was just written.
        criteria_items = (
            _seed_criteria_from_text(acceptance_criteria)
            if acceptance_criteria.strip()
            else []
        )
        # #871/#583: rationale/source are free text too — same defense in depth
        # as description/acceptance_criteria (closes the MCP bypass).
        rationale = clean_free_text_field(rationale, "rationale")
        source = clean_free_text_field(source, "source")

        # Issue #1178: BEFORE the row exists, so the new row cannot be its own
        # duplicate. Non-blocking (see the docstring).
        duplicate_title_warning = self._duplicate_title_warning(workspace_id, title)

        # Create the backing Artifact first. P1: append it to the end of its
        # sibling block so a new requirement never jumps ahead of an existing
        # fractional order.
        from application.artifact_service import append_sort_key

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
            # #2294: the RESOLVED artifact id, never the caller's raw value —
            # this column's FK points at pl_artifact.id.
            parent_id=parent_artifact_id,
            custom_fields=_clean_custom_fields(custom_fields),
            sort_key=append_sort_key(workspace_id, parent_artifact_id, "Requirement"),
        )

        requirement = Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            # #133: denormalized workspace back-reference for the DB-level
            # (workspace, uid) UniqueConstraint.
            workspace=workspace,
            title=title,
            description=description,
            rationale=rationale,
            source=source,
            # #2012: both stores are written synchronously in this one insert.
            acceptance_criteria=_materialize_acceptance_text(criteria_items),
            acceptance_criteria_items=criteria_items,
            category=category,
            type=type,
            complexity_fibonacci=complexity_fibonacci,
            verification_method=verification_method,
            # ADR-005: ``level`` is derived, never assigned here — see the
            # docstring and the recompute call at the end of this method.
            # Issue #932: allocate the local readable uid when the caller did
            # not supply one (ReqIF's external identity lives on the Artifact).
            uid=uid or generate_local_uid("Requirement", workspace_id),
        )

        # ADR-005: the new node's cascade level follows from the ``parent_id``
        # written above — no parent means it is the top of the cascade (L1).
        # A fresh Requirement has no children yet, so this touches one row.
        #
        # The refresh is not optional: the derivation writes through a bulk
        # UPDATE, so the in-memory instance would otherwise still carry the
        # ``level=None`` it was constructed with. Callers serialise *this*
        # object — ``_dto_from_orm`` in the REST view, ``RequirementDTO.from_orm``
        # in ``decompose`` — so a stale attribute here would put ``level: null``
        # in a 201 body for a row whose level is 1. The same response-fidelity
        # class ``_dto_from_orm``'s own docstring is about.
        _recompute_derived_levels([requirement.artifact_id])
        requirement.refresh_from_db(fields=["level"])

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_requirement takes no change_reason, so the
        # first revision is recorded without one.
        ArtifactVersionService().record(
            requirement.artifact_id,
            snapshot_fields(requirement, "Requirement"),
            ctx,
        )

        # Initialise workflow state (IF-AS-EXT-OUT-001)
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[requirement.id],
                item_type="Requirement",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug(
                "RequirementService: workflow init skipped (no definition) "
                "for req=%s",
                requirement.id,
            )

        # REQ-L2-VS-004: best-effort semantic embedding for similarity search.
        # #1401: the vector is a derived search index, so it is dispatched after
        # the commit instead of being generated inside this request — a cold
        # provider used to add seconds to the 201 (see
        # ``application.embedding_dispatch``).
        enqueue_rows_after_commit(
            "requirement",
            [requirement.id],
            requirement.tenant_id,
            source="RequirementService.create_requirement",
        )

        chosen = {
            "title": title,
            "description": description,
            "acceptance_criteria": acceptance_criteria,
            "rationale": rationale,
            "source": source,
            "category": category,
            "complexity_fibonacci": complexity_fibonacci,
            "verification_method": verification_method,
            "custom_fields": custom_fields,
        }
        if type != "SyReq":  # the default is not a value somebody chose
            chosen["type"] = type
        note_write(
            ctx, requirement, "Requirement", {}, sent_names(chosen), derive=_sync_criteria
        )

        self._audit(ctx=ctx, operation="create", entity_type="Requirement", entity_id=requirement.id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.REQUIREMENT_CREATED,
                entity_id=requirement.id,
                workspace_id=workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue
                # #377) — entity_id above is Requirement.id, not Artifact.id.
                payload={"title": title, "artifact_id": str(requirement.artifact_id)},
            )
        )

        # Issue #1178: the duplicate-title warning rides on the returned ORM
        # object as a transient, non-persisted attribute. The create transports
        # read it back and mirror it into an additive ``warnings`` list (REST:
        # ``_service_warnings`` in rest_api/views.py). Every other caller
        # ignores it, so no call site changes. Set last so the audit event, the
        # embedding dispatch and the level refresh above cannot drop it.
        if duplicate_title_warning:
            requirement.duplicate_title_warning = duplicate_title_warning
        try:
            from application.memory_capture import capture_decision
            capture_decision(
                ctx,
                workspace_id=workspace_id,
                artifact_id=requirement.artifact_id,
                artifact_type="Requirement",
                action="created",
                title=title,
                rationale=rationale or "",
                status=str(getattr(requirement, "status", "")),
            )
        except Exception:  # noqa: BLE001
            pass
        return requirement

    def derive_requirement(
        self,
        parent_requirement_id: UUID,
        architecture_element_id: UUID,
        title: str,
        ctx: AuthContext,
        description: str = "",
    ) -> DecompositionResultDTO:
        """Derive a single child Requirement from *parent_requirement_id*, allocated
        to *architecture_element_id* (decomposition onto the next system level).

        Thin single-child convenience wrapper around :meth:`decompose` — reuses its
        atomic parent-child TraceLink + allocation logic (REQ-L1-043) so the "Ableiten"
        action (UI, REST, MCP) stays consistent with AI-driven decomposition. The
        architecture target is mandatory here: derivation must always state which
        system element the derived requirement belongs to.

        Issue #459 (finding 2): if no *description* is given, the child inherits
        the parent's description instead of being created with an empty one — an
        empty description otherwise leads a subsequent AI derivation on the child
        to reason about the allocated ArchitectureElement instead of the actual
        requirement content. An explicitly passed (non-empty) *description* is
        never overridden.
        """
        if not description:
            self._set_tenant_context(ctx)
            parent_req = Requirement.objects.filter(id=parent_requirement_id).first()
            if parent_req is not None:
                description = parent_req.description or ""

        return self.decompose(
            requirement_id=parent_requirement_id,
            ctx=ctx,
            children=[{"title": title, "description": description}],
            target_architecture_elements=[architecture_element_id],
        )

    def _load_requirement_for_update(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        expected_version: int | None,
    ) -> Requirement:
        """Load the Requirement row for :meth:`update_requirement` under the
        optimistic-lock check, or raise.

        SYSTEMAUDIT_2026-08-29 REST finding 1: ``expected_version`` carries
        the caller's last-seen ``version``. When supplied and stale, the
        update is refused with ``OptimisticLockError`` here (409 CONFLICT)
        instead of silently overwriting a concurrent edit. Omitting it keeps
        the previous last-writer-wins behaviour, so existing clients are
        unaffected.

        Tenant context and the write-permission check run first so the locked
        read and every validation below is scoped to the caller's tenant
        (ADR-03 row-level isolation).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        requirement = lock_for_version_check(
            Requirement.objects.select_related("artifact").filter(id=requirement_id),
            expected_version,
        ).first()
        if requirement is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")
        assert_expected_version(
            requirement, expected_version, entity_type="Requirement"
        )
        return requirement

    def _apply_requirement_content_updates(
        self,
        requirement: Requirement,
        workspace_id: UUID,
        title: str | None = None,
        description: str | None = None,
        acceptance_criteria: str | None = None,
        rationale: str | None = None,
        source: str | None = None,
        category: str | None = None,
        type: str | None = None,
        complexity_fibonacci: object = _UNSET,
        verification_method: object = _UNSET,
        uid: object = _UNSET,
    ) -> None:
        """Apply the free-text and scalar field updates of
        :meth:`update_requirement` to *requirement* (in place).

        #709: same MCP-bypass defense in depth as create_requirement — only
        applied to fields actually being changed (``is not None`` already
        gates "was this field provided"). #871/#583: rationale/source are
        free text too — same defense in depth as description/
        acceptance_criteria (closes the MCP bypass). REQ-L2-RF-025 AC3: the
        uid branch keeps the per-workspace uniqueness guard of create,
        excluding the row itself.
        """
        if title is not None:
            requirement.title = clean_free_text_field(title, "title")
        if description is not None:
            requirement.description = clean_free_text_field(description, "description")
        if acceptance_criteria is not None:
            cleaned = clean_free_text_field(acceptance_criteria, "acceptance_criteria") or ""
            # #2012: a text-only update makes that text the source of truth —
            # seed one criterion in the authoritative list, then re-materialize
            # the mirror. A structured list supplied in the same request is
            # applied afterwards by the REST view (structured wins there).
            items = _seed_criteria_from_text(cleaned) if cleaned.strip() else []
            requirement.acceptance_criteria_items = items
            requirement.acceptance_criteria = _materialize_acceptance_text(items)
        if rationale is not None:
            requirement.rationale = clean_free_text_field(rationale, "rationale")
        if source is not None:
            requirement.source = clean_free_text_field(source, "source")
        if category is not None:
            requirement.category = category
        if type is not None:
            requirement.type = type
        if complexity_fibonacci is not _UNSET:
            requirement.complexity_fibonacci = complexity_fibonacci
        if verification_method is not _UNSET:
            requirement.verification_method = verification_method
        if uid is not _UNSET:
            self._assert_uid_unique_in_workspace(
                workspace_id, uid, exclude_id=requirement.id
            )
            requirement.uid = uid

    def _apply_custom_fields_update(
        self, requirement: Requirement, custom_fields: object
    ) -> bool:
        """Write *custom_fields* to the backing Artifact and report whether
        they actually changed.

        REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        outside the Requirement snapshot and has to be compared separately —
        the returned flag is what gates the version bump and revision record
        in :meth:`_persist_requirement_update`.
        """
        if custom_fields is _UNSET:
            return False
        cleaned_custom_fields = _clean_custom_fields(custom_fields)
        custom_fields_changed = (
            cleaned_custom_fields != (requirement.artifact.custom_fields or {})
        )
        requirement.artifact.custom_fields = cleaned_custom_fields
        requirement.artifact.save(update_fields=["custom_fields", "modified_at"])
        return custom_fields_changed

    def _resolve_create_parent(
        self, parent_id: object, workspace_id: UUID
    ) -> UUID | None:
        """Resolve and validate ``parent_id`` for a *new* Requirement (#2294).

        Parity with :meth:`_apply_parent_update` (#2008): both id kinds are
        accepted. The FK tree stores Artifact ids, but callers naturally hold
        the user-facing Requirement id — ``create``/``get`` return it as
        ``id`` and echo the Artifact id separately as ``artifact_id``. Writing
        the entity id into ``pl_artifact.parent_id`` violated that column's
        foreign key, and because the constraint is ``DEFERRABLE INITIALLY
        DEFERRED`` the violation only fired at COMMIT and surfaced as a 500
        (see :func:`_map_parent_fk_error`).

        Args:
            parent_id: ``None``, or a Requirement id / its backing Artifact id
                (the raw payload value: ``UUID``-shaped is required, but the
                value is coerced here because MCP forwards it unchecked).
            workspace_id: Workspace the new Requirement is created in.

        Returns:
            The parent **Artifact** id, or ``None`` for a root requirement.

        Raises:
            ValidationError: *parent_id* is not UUID-shaped, names nothing,
                names a non-Requirement artifact, or points at a parent in a
                different workspace. Always field-level
                (``details[0].field == "parent_id"`` → 400), not 404: the
                request addresses the collection, so 404 would wrongly imply
                ``POST /requirements/`` itself does not exist.

        A cycle needs no check here: the child artifact does not exist yet, so
        it has no descendants to walk back through. The self-parent case is
        equally impossible for the same reason.
        """
        if parent_id is None:
            return None
        try:
            candidate = UUID(str(parent_id))
        except (AttributeError, TypeError, ValueError) as exc:
            raise _parent_id_error("'parent_id' must be a UUID or null") from exc

        from application.trace_link_service import TraceLinkService

        try:
            resolved = TraceLinkService()._resolve_artifact_id(candidate)
        except (NotFoundError, ValueError, TypeError) as exc:
            # A NULL-FK entity row makes the resolver raise ValueError; it is
            # the same "no usable parent" caller error as a miss.
            raise _parent_id_error(
                f"'parent_id' {parent_id} does not name an existing artifact"
            ) from exc

        # The resolver accepts ANY artifact-backed entity (Adr,
        # ArchitectureElement, TestCase, ...). A Requirement's parent FK must
        # point at a Requirement's Artifact, so verify the resolved Artifact
        # actually backs a Requirement row (#2008's check, reused here).
        if not Requirement.objects.filter(artifact_id=resolved).exists():
            raise _parent_id_error(
                f"'parent_id' {parent_id} does not name a Requirement "
                f"(pass a Requirement id or its Artifact id)"
            )
        parent_artifact = Artifact.objects.filter(id=resolved).first()
        if parent_artifact is None:
            raise _parent_id_error(
                f"'parent_id' {parent_id} does not name an existing artifact"
            )
        if parent_artifact.workspace_id != workspace_id:
            # Cross-workspace was accepted silently by the artifact service's
            # create path too — one rule for every writer (#2294).
            raise _parent_id_error(
                f"'parent_id' {parent_id} belongs to another workspace"
            )
        return resolved

    def _apply_parent_update(
        self, requirement: Requirement, parent_id: object, workspace_id: UUID
    ) -> bool:
        """Apply a re-parent of the backing Artifact and report whether the
        hierarchy actually moved.

        ADR-005: apply the re-parent (see the update docstring — the value
        used to be declared by the serializer and silently discarded by the
        view). The FK tree and the TraceLink graph are two separate
        hierarchies; this writes the FK half, and the derivation reads the
        union of both, so ``level`` follows the re-parent even though no link
        is created. Whether the reciprocal ``derives-from`` link should be
        created here too (as ``decompose()`` does, and as the
        ``Artifact.parent`` docstring requires of *any* writer of one half)
        is **not** decided here — it changes link-creation semantics, which
        ADR-005 does not authorise. Recorded as an open follow-up in the
        ADR-005 report.

        Raises:
            ValidationError: *parent_id* is neither ``None`` nor UUID-shaped
                (coerced HERE, at the single write entry point: the MCP update
                tool forwards the raw payload value, so a bare
                ``UUID(str(parent_id))`` escaped as an unhandled ``ValueError``
                and answered ``INTERNAL_ERROR`` instead of a 4xx), the parent
                would be the Requirement itself, it lives in another workspace,
                or the resolved id names a non-Requirement artifact-backed
                entity (e.g. an ADR or ArchitectureElement).
            NotFoundError: No ``Artifact`` or artifact-backed entity exists
                for a UUID-shaped *parent_id* (both id kinds are accepted).
        """
        if parent_id is _UNSET:
            return False
        if parent_id is None:
            new_parent_id: UUID | None = None
        else:
            try:
                new_parent_id = UUID(str(parent_id))
            except (AttributeError, TypeError, ValueError) as exc:
                raise ValidationError("'parent_id' must be a UUID or null") from exc
            # #2008: the FK tree stores Artifact ids, but callers naturally hold
            # the user-facing Requirement id (requirement.create/get's ``id``),
            # a distinct UUID. Resolve both kinds through the canonical helper
            # artifact_service.get_tree uses; an already-Artifact id passes
            # through unchanged. Must happen before the self/workspace/cycle
            # checks below, which all compare Artifact ids.
            from application.trace_link_service import TraceLinkService

            try:
                new_parent_id = TraceLinkService()._resolve_artifact_id(new_parent_id)
            except (NotFoundError, ValueError, TypeError) as exc:
                # A NULL-FK entity row makes the resolver raise ValueError;
                # it is the same "no usable parent" caller error as a miss.
                raise NotFoundError(
                    f"Parent artifact or Requirement id {parent_id} not found "
                    f"(pass an Artifact id or a Requirement id)"
                ) from exc
            # The resolver accepts ANY artifact-backed entity (Adr,
            # ArchitectureElement, TestCase, ...). A Requirement's parent FK
            # must point at a Requirement's Artifact, so verify the resolved
            # Artifact actually backs a Requirement row — otherwise a foreign
            # entity id silently corrupts the V-model hierarchy. Checking the
            # entity (rather than the artifact_type string) is authoritative
            # and independent of the stored type spelling.
            if not Requirement.objects.filter(artifact_id=new_parent_id).exists():
                raise ValidationError(
                    f"Parent id {parent_id} does not name a Requirement "
                    f"(pass a Requirement id or its Artifact id)"
                )
        current_parent_id = requirement.artifact.parent_id
        parent_changed = new_parent_id != current_parent_id
        if parent_changed:
            if new_parent_id is not None:
                if new_parent_id == requirement.artifact_id:
                    raise ValidationError(
                        "parent_id cannot be the requirement itself"
                    )
                parent_artifact = Artifact.objects.filter(id=new_parent_id).first()
                if parent_artifact is None:
                    raise NotFoundError(
                        f"Parent artifact {new_parent_id} not found"
                    )
                if parent_artifact.workspace_id != workspace_id:
                    raise ValidationError(
                        f"Parent artifact {new_parent_id} is not in "
                        f"workspace {workspace_id}"
                    )
                self._validate_no_parent_cycle(
                    artifact_id=requirement.artifact_id,
                    new_parent_id=new_parent_id,
                )
            requirement.artifact.parent_id = new_parent_id
            requirement.artifact.save(
                update_fields=["parent_id", "modified_at"]
            )
        return parent_changed

    def _persist_requirement_update(
        self,
        requirement: Requirement,
        ctx: AuthContext,
        change_reason: str | None,
        before_snapshot: dict[str, Any],
        custom_fields_changed: bool,
        parent_changed: bool,
    ) -> None:
        """Persist a changed Requirement: save it, re-derive levels after a
        re-parent, then bump version and record a revision — but only for a
        real content change.

        ADR-005: a re-parent changes the cascade position of the moved node
        *and of everything below it*, so the whole subtree is re-derived.
        Runs after the FK write (the derivation reads the persisted tree) and
        inside this method's transaction, so a failure rolls the re-parent
        back rather than leaving a moved node with its old level.

        Atomic version increment (REQ-L3-PL001-002): requirement_service was
        missing any version bump at all — the baseline diff engine compares
        stored version numbers, so without this increment every update
        appears as version=1 forever, producing incorrect/empty diffs.

        #269 finding 5: gated on an actual value change. Bumping on every
        call made a no-op PATCH (unknown field, or a field re-sent with its
        current value) look like a new revision and produced diffs between
        identical snapshots. Datenmodell-Konsolidierung Phase 5 (spec §6.1):
        a revision is recorded under exactly the condition that makes this a
        content write. Recording unconditionally would append an identical
        snapshot for a no-op PATCH — the same phantom-revision noise #269
        finding 5 removed from the version counter itself.

        The level is re-read before the change detection (it is part of the
        versioned snapshot, so a stale attribute would make the re-derived
        level look like no change at all).
        """
        requirement.save()
        if parent_changed:
            _recompute_derived_levels([requirement.artifact_id])
            requirement.refresh_from_db(fields=["level"])
        if has_field_changes(requirement, before_snapshot) or custom_fields_changed:
            Requirement.objects.filter(id=requirement.id).update(
                version=F("version") + 1
            )
            requirement.refresh_from_db(fields=["version"])
            ArtifactVersionService().record(
                requirement.artifact_id,
                snapshot_fields(requirement, "Requirement"),
                ctx,
                change_reason=change_reason or "",
            )

    def _resolve_update_locals(self, command: RequirementUpdate) -> _UpdateLocals:
        """Resolve *command* into the locals the update body works with.

        Pure transcription of the pre-DTO locals (R2C-003): the split between
        :func:`_dto_value` and the raw ``UNSET``-carrying fields is the whole
        point, so it is documented on :class:`_UpdateLocals` and reproduced
        here one-to-one.
        """
        return _UpdateLocals(
            title=_dto_value(command.title),
            description=_dto_value(command.description),
            acceptance_criteria=_dto_value(command.acceptance_criteria),
            rationale=_dto_value(command.rationale),
            source=_dto_value(command.source),
            category=_dto_value(command.category),
            change_reason=_dto_value(command.change_reason),
            type=_dto_value(command.type),
            suspect=_dto_value(command.suspect),
            allocation_intent=_dto_value(command.allocation_intent),
            expected_version=_dto_value(command.expected_version),
            complexity_fibonacci=command.complexity_fibonacci,
            verification_method=command.verification_method,
            parent_id=command.parent_id,
            uid=command.uid,
            custom_fields=command.custom_fields,
        )

    def _apply_suspect_flag(
        self, requirement: Requirement, suspect: bool | None
    ) -> bool:
        """Assign the ``suspect`` flag in memory (SN-30) and report whether the
        attribute was set.

        ``suspect=None`` — the :func:`_dto_value` resolution of an omitted or
        explicitly ``None`` command field — means "unchanged", so a PATCH that
        does not mention ``suspect`` never clears a marker another writer set.
        The ``hasattr`` guard keeps the update path working for a Requirement
        instance that carries no such column.

        The *changed_critical* trigger that decides whether
        ``propagate_suspect_status`` runs (derived from title/description being
        supplied) and the persistence of the attribute (in
        :meth:`_persist_requirement_update`) are separate concerns and stay
        with the caller.
        """
        if suspect is None:
            return False
        if not hasattr(requirement, "suspect"):
            return False
        requirement.suspect = suspect
        return True

    def _apply_allocation_intent(
        self, requirement: Requirement, allocation_intent: str | None
    ) -> None:
        """Apply the P2 ``allocation_intent`` of :meth:`update_requirement`.

        ``None`` means "unchanged" here too (the historical gate was
        ``if allocation_intent is not None``), so that gate lives inside this
        stage instead of at the call site.

        Raises:
            ValidationError: *allocation_intent* is not an
                :class:`~persistence.models.AllocationIntent` value, or it is
                ``not_allocatable`` while the Requirement still has a live
                ``allocated-to`` edge — the flag is a deliberate exclusion, so
                it must not contradict an existing allocation.
        """
        if allocation_intent is None:
            return
        from persistence.models import AllocationIntent, TraceLink

        if allocation_intent not in AllocationIntent.values:
            raise ValidationError(
                f"Unknown allocation_intent: {allocation_intent!r}"
            )
        if (
            allocation_intent == AllocationIntent.NOT_ALLOCATABLE
            and TraceLink.objects.filter(
                source_id=requirement.artifact_id,
                link_type="allocated-to",
            ).exists()
        ):
            raise ValidationError(
                "Deallocate the requirement before marking it "
                "not_allocatable."
            )
        requirement.allocation_intent = allocation_intent

    @atomic_transaction
    @rule_write()
    def update_requirement(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        acceptance_criteria: str | None = None,
        rationale: str | None = None,
        source: str | None = None,
        category: str | None = None,
        change_reason: str | None = None,
        type: str | None = None,
        complexity_fibonacci: object = _UNSET,
        verification_method: object = _UNSET,
        parent_id: object = _UNSET,
        uid: object = _UNSET,
        suspect: bool | None = None,
        allocation_intent: str | None = None,
        custom_fields: object = _UNSET,
        expected_version: int | None = None,
        *,
        command: RequirementUpdate | None = None,
    ) -> Requirement:
        """Update a Requirement, enforcing change_reason policy.

        REQ-L2-AS-003: change_reason required in Extended preset.
        ADR-L3-AS002-02: delegates policy check to PresetPolicyService.
        REQ-L3-RF003-005: Accepts SE mask fields (type, moscow_priority,
        complexity_fibonacci, verification_method).
        REQ-L2-RF-025 AC3: Accepts uid for stable identification.

        ADR-005: there is deliberately **no** ``level`` parameter any more —
        the cascade level is derived from the hierarchy
        (:func:`traceability.audit.hierarchy.recompute_requirement_levels`).

        ADR-005 / AUC: *``parent_id`` is now applied.* The method used to have no
        ``parent_id`` parameter at all while ``RequirementSerializer.parent_id``
        declared one, so a ``PATCH {"parent_id": ...}`` answered 200 and moved
        nothing — a silently discarded field, which is the same failure class
        this wave exists to close. The value moves the Requirement inside the
        ``Artifact.parent_id`` FK tree and then re-derives ``level`` for the
        moved node and its whole subtree. Omitted leaves the hierarchy alone;
        an explicit ``None`` detaches the Requirement to the top of the cascade
        (the ``_UNSET`` sentinel is what distinguishes the two).

        REQ-143: `status` is the WorkflowEngine-owned lifecycle mirror; state
        changes must go through a workflow transition (see
        docs/architecture/ADR-status-single-source.md), never this method.
        Task 12: the underlying column is dropped, so this method no longer
        accepts a `status` parameter at all -- it used to be retained here as
        a no-op-at-the-REST/MCP-boundary escape hatch for low-level callers,
        but a dropped column has nothing left for even a low-level caller to
        write to.

        SYSTEMAUDIT_2026-08-29 REST finding 1: ``expected_version`` carries the
        caller's last-seen ``version``. When supplied and stale, the update is
        refused with ``OptimisticLockError`` (409 CONFLICT) instead of silently
        overwriting a concurrent edit. Omitting it keeps the previous
        last-writer-wins behaviour, so existing clients are unaffected.

        R2C-003: new callers should pass an immutable :class:`RequirementUpdate`
        via ``command``. The explicit legacy keyword parameters above are a
        one-release compatibility wrapper; they remain individually named (no
        ``**kwargs``) so an unsupported keyword such as ``status`` or ``level``
        keeps raising ``TypeError``.
        """
        if command is None:
            command = RequirementUpdate.from_legacy_kwargs(
                {
                    "title": title,
                    "description": description,
                    "acceptance_criteria": acceptance_criteria,
                    "rationale": rationale,
                    "source": source,
                    "category": category,
                    "change_reason": change_reason,
                    "type": type,
                    "complexity_fibonacci": complexity_fibonacci,
                    "verification_method": verification_method,
                    "parent_id": parent_id,
                    "uid": uid,
                    "suspect": suspect,
                    "allocation_intent": allocation_intent,
                    "custom_fields": custom_fields,
                    "expected_version": expected_version,
                }
            )
        return self._apply_requirement_update(requirement_id, ctx, command)

    def _apply_requirement_update(
        self, requirement_id: UUID, ctx: AuthContext, command: RequirementUpdate
    ) -> Requirement:
        """DTO-driven implementation of :meth:`update_requirement`.

        Resolves the command into the same locals the legacy body used (see
        :meth:`_resolve_update_locals`), so the write logic below is unchanged.
        """
        (
            title,
            description,
            acceptance_criteria,
            rationale,
            source,
            category,
            change_reason,
            type,
            suspect,
            allocation_intent,
            expected_version,
            complexity_fibonacci,
            verification_method,
            parent_id,
            uid,
            custom_fields,
        ) = self._resolve_update_locals(command)

        requirement = self._load_requirement_for_update(
            requirement_id, ctx, expected_version
        )

        workspace_id = requirement.artifact.workspace_id

        # #1716: the coarse RBAC gate in ``_assert_write_permission`` (inside
        # ``_load_requirement_for_update``) is not the whole story — an item-level
        # rule may narrow this caller to read-only or deny the artifact.
        self._assert_item_write_permission(
            ctx, requirement.artifact_id, workspace_id=workspace_id
        )

        # Enforce change_reason policy (ADR-L3-AS002-02)
        if self._preset_policy.is_change_reason_required(str(workspace_id)):
            if not change_reason:
                raise ValidationError("change_reason required by workspace preset policy")

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change.
        _before = snapshot_versioned_fields(requirement)
        _attributes_before = attribute_values(requirement)

        self._apply_requirement_content_updates(
            requirement,
            workspace_id,
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria,
            rationale=rationale,
            source=source,
            category=category,
            type=type,
            complexity_fibonacci=complexity_fibonacci,
            verification_method=verification_method,
            uid=uid,
        )
        _custom_fields_changed = self._apply_custom_fields_update(
            requirement, custom_fields
        )
        _parent_changed = self._apply_parent_update(
            requirement, parent_id, workspace_id
        )

        # SN-30: If title or description changed, we will propagate suspect
        # (Task 12: `status` dropped from this list -- it is no longer a
        # settable field on this method at all, see the docstring above).
        changed_critical = any(x is not None for x in [title, description])

        self._apply_suspect_flag(requirement, suspect)
        self._apply_allocation_intent(requirement, allocation_intent)

        self._persist_requirement_update(
            requirement,
            ctx,
            change_reason=change_reason,
            before_snapshot=_before,
            custom_fields_changed=_custom_fields_changed,
            parent_changed=_parent_changed,
        )
        note_write(
            ctx,
            requirement,
            "Requirement",
            _attributes_before,
            sent_names(vars(command)),
            derive=_sync_criteria,
        )

        # REQ-L2-VS-004: refresh the embedding only when embedding-relevant text
        # (title/description) changed, to avoid needless LLM calls on metadata-
        # only updates. #1401: dispatched after the commit, never generated in
        # this request — see ``application.embedding_dispatch``.
        if title is not None or description is not None:
            enqueue_rows_after_commit(
                "requirement",
                [requirement.id],
                requirement.tenant_id,
                source="RequirementService.update_requirement",
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Requirement",
            entity_id=requirement_id,
            change_reason=change_reason,
            # #399: durable drift marking on the edit of a baselined artifact
            # (fail-open — a label must never fail the write).
            details=self._baseline_drift_details(requirement.artifact_id, ctx),
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.REQUIREMENT_UPDATED,
                entity_id=requirement_id,
                workspace_id=workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"change_reason": change_reason, "artifact_id": str(requirement.artifact_id)},
            )
        )

        if changed_critical:
            try:
                self._trace_link_service.propagate_suspect_status(requirement.artifact_id, ctx)
            except Exception as e:
                logger.error(f"Error propagating suspect status: {e}", exc_info=True)

        try:
            from application.memory_capture import capture_decision
            capture_decision(
                ctx,
                workspace_id=workspace_id,
                artifact_id=requirement.artifact_id,
                artifact_type="Requirement",
                action="updated",
                title=getattr(requirement, "title", ""),
                rationale=change_reason or "",
                status=str(getattr(requirement, "status", "")),
            )
        except Exception:  # noqa: BLE001
            pass
        return requirement

    @atomic_transaction
    @rule_write()
    def set_manual_level(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        level: int | None,
        *,
        change_reason: str | None = None,
    ) -> Requirement:
        """Set or clear an explicit manual override of the V-model level (#1289).

        ADR-005 makes ``level`` derived and read-only; #1289 adds an explicit
        escape hatch. ``level`` is validated against the cascade (1..4), stored
        together with ``level_source = manual``, and thereafter **never
        overwritten** by :func:`traceability.audit.hierarchy.recompute_requirement_levels`.

        Passing ``level=None`` clears the override: the row is reset to
        ``level_source = derived`` and the hierarchy-derived value is recomputed
        immediately, so clearing is symmetric with setting.

        Args:
            requirement_id: The Requirement row id (not the Artifact id).
            ctx: Authenticated, tenant-scoped, write-permitted context.
            level: The cascade level (1..4) to force, or ``None`` to clear.
            change_reason: Optional audit reason.

        Raises:
            ValidationError: *level* is not ``None`` and not in 1..4.
            NotFoundError: no such Requirement in the active tenant.
        """
        if level is not None and int(level) not in (1, 2, 3, 4):
            raise ValidationError("level must be one of 1, 2, 3, 4 or null")

        requirement = self._load_requirement_for_update(requirement_id, ctx, None)

        # #2518 H-242: the item-level rule set narrows the coarse RBAC gate on
        # every write path, not only update/delete.
        self._assert_item_write_permission(
            ctx, requirement.artifact_id, workspace_id=requirement.artifact.workspace_id
        )

        before = snapshot_versioned_fields(requirement)
        attributes_before = attribute_values(requirement)
        if level is None:
            requirement.level_source = RequirementLevelSource.DERIVED
            requirement.save(update_fields=["level_source", "modified_at"])
            _recompute_derived_levels([requirement.artifact_id])
            requirement.refresh_from_db(fields=["level", "level_source"])
        else:
            requirement.level = int(level)
            requirement.level_source = RequirementLevelSource.MANUAL
            requirement.save(update_fields=["level", "level_source", "modified_at"])

        if has_field_changes(requirement, before):
            ArtifactVersionService().record(
                requirement.artifact_id,
                snapshot_fields(requirement, "Requirement"),
                ctx,
                change_reason=change_reason or "",
            )

        note_write(
            ctx,
            requirement,
            "Requirement",
            attributes_before,
            {"level"},
            derive=_sync_criteria,
        )
        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Requirement",
            entity_id=requirement_id,
            change_reason=change_reason,
            details={
                "field": "level",
                "level": requirement.level,
                "level_source": requirement.level_source,
            },
        )
        return requirement

    def list_acceptance_criteria(
        self, requirement_id: UUID, ctx: AuthContext
    ) -> list[dict]:
        """Return the structured acceptance criteria of a Requirement (#1288).

        Tenant-scoped read (delegates to :meth:`get_requirement`). Returns the
        stored ordered list — empty until the legacy free text is imported or
        criteria are authored.

        Follow-up hook (deliberately **not** implemented here): an LLM-backed
        ``requirement.refine_acceptance_criteria`` that *proposes* improved
        criteria. When it lands it must go through the ADR-019 suggestion
        lifecycle (a ``Suggestion`` row a human accepts), never write the list
        directly — the same "no silent set" rule #1289 uses for the level.
        """
        requirement = self.get_requirement(requirement_id, ctx)
        return list(requirement.acceptance_criteria_items or [])

    def get_acceptance_criterion(
        self, requirement_id: UUID, ctx: AuthContext, index: int
    ) -> dict:
        """Return one criterion by 0-based *index* (#1288).

        Raises:
            NotFoundError: the index is out of range for this requirement.
        """
        items = self.list_acceptance_criteria(requirement_id, ctx)
        if index < 0 or index >= len(items):
            raise NotFoundError(
                f"Acceptance criterion index {index} is out of range "
                f"(requirement has {len(items)})."
            )
        return {"index": index, "criterion": items[index], "total": len(items)}

    @atomic_transaction
    @rule_write()
    def update_acceptance_criterion(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        index: int,
        *,
        text: str | None = None,
        fulfilled: bool | None = None,
        evidence_ref: str | None = None,
        change_reason: str | None = None,
    ) -> dict:
        """Update only ``text`` / ``fulfilled`` / ``evidence_ref`` of one criterion.

        The single-criterion write an external verification tool needs to
        "check off" item *index* without resending the full list (#1288).

        Raises:
            NotFoundError: the index is out of range.
            ValidationError: *text* is not a non-empty string, or *fulfilled* is
                not a boolean.
        """
        requirement = self._load_requirement_for_update(requirement_id, ctx, None)
        # #2518 H-242: item-level write gate (see set_manual_level).
        self._assert_item_write_permission(
            ctx, requirement.artifact_id, workspace_id=requirement.artifact.workspace_id
        )
        items = list(requirement.acceptance_criteria_items or [])
        if index < 0 or index >= len(items):
            raise NotFoundError(
                f"Acceptance criterion index {index} is out of range "
                f"(requirement has {len(items)})."
            )

        criterion = dict(items[index])
        if text is not None:
            if not isinstance(text, str) or not text.strip():
                raise ValidationError("criterion 'text' must be a non-empty string")
            criterion["text"] = text.strip()
        if fulfilled is not None:
            if not isinstance(fulfilled, bool):
                raise ValidationError("criterion 'fulfilled' must be a boolean")
            criterion["fulfilled"] = fulfilled
        if evidence_ref is not None:
            criterion["evidence_ref"] = evidence_ref or None

        before = snapshot_versioned_fields(requirement)
        attributes_before = attribute_values(requirement)
        items[index] = criterion
        try:
            requirement.acceptance_criteria_items = normalize_criteria_list(items)
        except FieldValidationError as exc:
            raise ValidationError(str(exc)) from exc
        # #2012: mirror the (possibly edited) text back into the free-text
        # column in the same write. Only ``text`` feeds the mirror; the
        # fulfilled/evidence_ref values changed above stay in the list.
        requirement.acceptance_criteria = _materialize_acceptance_text(
            requirement.acceptance_criteria_items
        )
        requirement.save(
            update_fields=[
                "acceptance_criteria_items",
                "acceptance_criteria",
                "modified_at",
            ]
        )
        if has_field_changes(requirement, before):
            ArtifactVersionService().record(
                requirement.artifact_id,
                snapshot_fields(requirement, "Requirement"),
                ctx,
                change_reason=change_reason or "",
            )
        note_write(
            ctx,
            requirement,
            "Requirement",
            attributes_before,
            {"acceptance_criteria_items", "acceptance_criteria"},
            derive=_sync_criteria,
        )
        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Requirement",
            entity_id=requirement_id,
            change_reason=change_reason,
            details={"field": "acceptance_criteria_items", "index": index, "criterion": criterion},
        )
        return {
            "index": index,
            "criterion": requirement.acceptance_criteria_items[index],
            "total": len(requirement.acceptance_criteria_items),
        }

    @atomic_transaction
    @rule_write()
    def set_acceptance_criteria(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        criteria: list[dict],
        *,
        change_reason: str | None = None,
    ) -> dict:
        """Replace the whole structured criteria list (MCP ``..._set``, #1288).

        Validated through the same ``criteria-list`` contract REST uses
        (:func:`attribute_definitions.field_validation.normalize_criteria_list`).
        """
        try:
            normalized = normalize_criteria_list(criteria)
        except FieldValidationError as exc:
            raise ValidationError(str(exc)) from exc
        requirement = self._load_requirement_for_update(requirement_id, ctx, None)
        # #2518 H-242: item-level write gate (see set_manual_level).
        self._assert_item_write_permission(
            ctx, requirement.artifact_id, workspace_id=requirement.artifact.workspace_id
        )
        before = snapshot_versioned_fields(requirement)
        attributes_before = attribute_values(requirement)
        requirement.acceptance_criteria_items = normalized
        # #2012: synchronous, deterministic mirror in the same transaction —
        # an MCP ``..._set`` now produces read-back text the release gate can
        # see. The list remains authoritative; re-materializing never rewrites
        # a criterion's fulfilled/evidence_ref.
        requirement.acceptance_criteria = _materialize_acceptance_text(normalized)
        requirement.save(
            update_fields=[
                "acceptance_criteria_items",
                "acceptance_criteria",
                "modified_at",
            ]
        )
        if has_field_changes(requirement, before):
            ArtifactVersionService().record(
                requirement.artifact_id,
                snapshot_fields(requirement, "Requirement"),
                ctx,
                change_reason=change_reason or "",
            )
        note_write(
            ctx,
            requirement,
            "Requirement",
            attributes_before,
            {"acceptance_criteria_items", "acceptance_criteria"},
            derive=_sync_criteria,
        )
        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Requirement",
            entity_id=requirement_id,
            change_reason=change_reason,
            details={"field": "acceptance_criteria_items", "total": len(normalized)},
        )
        return {"criteria": normalized, "total": len(normalized)}

    @atomic_transaction
    def delete_requirement(
        self, requirement_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete Requirement by setting lifecycle_status to 'deleted' (REQ-006).

        Physical deletion is intentionally avoided for end-user operations.
        The Requirement and its TraceLinks remain in the database for audit
        trail purposes. Hard-delete is available only via the Django admin panel.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        requirement = Requirement.objects.select_related("artifact").filter(
            id=requirement_id
        ).first()
        if requirement is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")

        workspace_id = requirement.artifact.workspace_id

        # #1716: delete is the obvious way around a read-only/none rule, so the
        # same item-level gate applies here (soft-delete included).
        self._assert_item_write_permission(
            ctx, requirement.artifact_id, workspace_id=workspace_id
        )

        # #604: delete used to skip the workspace's change_reason preset
        # policy entirely -- a silent audit-trail gap next to
        # StakeholderNeedService.delete(), which already enforces it.
        if self._preset_policy.is_change_reason_required(str(workspace_id)):
            if not change_reason:
                raise ValidationError("change_reason is required by preset policy.")

        before_delete(ctx, requirement.artifact_id)

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of writing lifecycle_status directly.
        from workflow.services import outdate

        outdate(
            item_id=requirement.id,
            item_type="Requirement",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via requirement.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="Requirement",
            entity_id=requirement_id,
            change_reason=change_reason,
            # #399: same durable drift marking as update (spec section 6.2).
            details=self._baseline_drift_details(requirement.artifact_id, ctx),
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.REQUIREMENT_DELETED,
                entity_id=requirement_id,
                workspace_id=workspace_id,
            )
        )

    def get_requirement(self, requirement_id: UUID, ctx: AuthContext) -> Requirement:
        """Fetch a single Requirement (tenant-scoped).

        GH-443: a soft-deleted requirement (``status == "outdated"``, written
        by :meth:`delete_requirement` via ``workflow.services.outdate()``) is
        returned normally, carrying that status. It used to be reported as
        *not found*, which made DELETE look like a hard delete from the
        outside — the row was still there, but no caller could observe it, and
        the behaviour disagreed with every sibling service
        (``get_test_case`` / ``get_adr`` / ``get_issue`` / ``get_risk``, none
        of which filter on the soft-delete state either).

        Detail reads therefore stay reachable after a delete, so a client can
        tell "gone" (404) apart from "soft-deleted" (200 +
        ``status="outdated"``) and can restore the item via
        ``POST /api/v1/requirements/{id}/reactivate/``. *List* reads still hide
        outdated requirements by default — see :meth:`list_requirements`.
        """
        self._set_tenant_context(ctx)
        req = Requirement.objects.select_related("artifact").filter(
            id=requirement_id
        ).first()
        if req is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")
        self._assert_item_read_permission(
            ctx, req.artifact_id, workspace_id=req.workspace_id
        )
        return req

    def list_requirements(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
        allocated: bool | None = None,
        level: int | None = None,
        *,
        workflow_state: str | None = None,
        lifecycle_status: str | None = None,
        filter_q: Q | None = None,
    ) -> QuerySet[Requirement]:
        """Return Requirements in *workspace_id*.

        REQ-006: Excludes soft-deleted requirements (lifecycle_status='deleted') by default.
        Pass ``include_deleted=True`` for admin/audit access.

        REQ-144: Pass ``status`` to filter by the WorkflowEngine's current
        state (e.g. ``status="in_review"`` for the review queue), resolved
        through ``workflow.state_reader`` since Datenmodell-Konsolidierung
        Phase 1 — it does not affect the workflow engine and does not accept
        the client to *write* status (see ``update_requirement``).

        #2223 — two independent axes. ``workflow_state`` addresses the
        WorkflowEngine state only; ``lifecycle_status`` (``active`` |
        ``outdated`` | ``all``) addresses the soft-delete flag only. The old
        ``status=outdated`` overload is refused with ``FILTER_UNKNOWN_VALUE``:
        it merged the two axes and made two controls filter the same thing.
        ``status`` stays as a deprecated alias for ``workflow_state`` (every
        other value is forwarded unchanged); ``include_deleted`` stays as a
        deprecated alias for ``lifecycle_status="all"``.

        #2224 — ``filter_q`` is the already-compiled predicate of the
        exchangeable filter language. The REST layer composes it through
        :class:`application.filter_service.FilterService` (dialect parsing plus
        the workspace's resolved attribute definition) and hands the opaque
        ``Q`` in here, so this service stays dialect-agnostic and the filter
        modules never import back into the domain services (R2S-009). It is
        applied **after** the workspace and item-permission scoping, so it can
        never widen what the caller may read.

        Issue #267 regression fix: ``search`` case-insensitively filters on
        title/description/uid via ``icontains`` (bound query parameters — not
        raw SQL, so search terms are always treated as literal text, never
        interpreted as SQL). Previously this parameter did not exist at all,
        so ``?search=`` was silently ignored by the ViewSet and every item in
        the workspace was returned unfiltered regardless of the search term.

        REQ-088: Returns a lazy ``QuerySet`` (no ``list()``) so the caller —
        e.g. the paginating ViewSet (REQ-034) — can slice with LIMIT/OFFSET
        instead of materialising the full result set.
        """
        from application.filter_ast import (
            FILTER_UNKNOWN_VALUE,
            FilterError,
            FilterIssue,
        )
        from workflow.services import outdated_item_ids

        self._set_tenant_context(ctx)
        # #2223: the two axes are separate parameters. ``status`` remains a
        # deprecated alias for the workflow axis only.
        if status is not None and status in ("outdated", "archived", "deleted"):
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_VALUE,
                    f"'{status}' is a lifecycle state, not a workflow state. "
                    "Use lifecycle_status=outdated instead of status=outdated.",
                    0,
                )
            )
        effective_state = workflow_state if workflow_state is not None else status
        effective_lifecycle = lifecycle_status
        if effective_lifecycle is None:
            effective_lifecycle = "all" if include_deleted else "active"
        if effective_lifecycle not in ("active", "outdated", "all"):
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_VALUE,
                    "lifecycle_status must be one of active, outdated, all; "
                    f"got {effective_lifecycle!r}",
                    0,
                )
            )

        # G2.2 (#1400): filter the denormalised workspace FK directly, so the
        # list query can use ``idx_req_ws_created`` (workspace, created_at, id)
        # instead of a join through ``pl_artifact``. The column is backfilled,
        # enforced on every create path (G1.3) and derived in Requirement.save.
        # The deterministic order is applied once at the end of this method.
        qs = Requirement.objects.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).filter(
            workspace_id=workspace_id
        )
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)

        if effective_lifecycle == "active":
            # Datenmodell-Konsolidierung Phase 4 (D-3): delete_requirement()
            # routes through workflow.services.outdate(), which sets
            # Artifact.lifecycle_status and no longer writes an "outdated"
            # workflow state -- so this must read the flag seam, not
            # state_reader.item_ids_in_state, which would match nothing.
            qs = qs.exclude(
                id__in=outdated_item_ids("Requirement", tenant_id=ctx.tenant_id)
            )
        elif effective_lifecycle == "outdated":
            # The lifecycle axis on its own: only soft-deleted rows. The
            # workflow axis is deliberately unaffected (an outdated row can
            # still carry any workflow state).
            qs = qs.filter(
                id__in=outdated_item_ids("Requirement", tenant_id=ctx.tenant_id)
            )

        if effective_state:
            # Datenmodell-Konsolidierung Phase 1: the mirror column this
            # filter used to read is no longer written by the engine, so an
            # explicit workflow state is matched through WorkflowItemState.
            # BE-11: the match is a SQL subquery (``projected_state_q``) rather
            # than "materialise every id, then build an ``IN`` list" — the old
            # form made the query and its parameter list grow with the
            # workspace size even though the caller only renders one page.
            # The projection keeps both documented behaviours: a row with no
            # WorkflowItemState falls back to the "draft" preset initial state,
            # and a soft-deleted row projects "outdated" (so it never matches a
            # live state, even with ``lifecycle_status="all"``).
            qs = qs.filter(
                state_reader.projected_state_q(
                    "Requirement", effective_state, tenant_id=ctx.tenant_id
                )
            )
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        if level is not None:
            qs = qs.filter(level_q(int(level)))
        if allocated is not None:
            # #1668 + Tabellenansicht S1: one implementation shared with the
            # table filter DSL's ``allocated`` pseudo-field, so `?allocated=` and
            # a stored view filter cannot disagree about "allocated".
            qs = qs.filter(allocated_q(allocated=allocated, tenant_id=ctx.tenant_id))
        if filter_q is not None:
            # #2224: the predicate was parsed and compiled by
            # ``FilterService`` (layer 3 composes it); this service only applies
            # it, last, so it narrows the already-scoped queryset.
            qs = qs.filter(filter_q)
        # P1: siblings follow the persistent fractional order. ``sort_key`` is
        # NULL for requirements created before the backfill or outside an
        # ordered block; those sort last, then by creation (the former
        # deterministic order, which stays the tie-breaker for pagination).
        return qs.order_by(
            F("artifact__sort_key").asc(nulls_last=True), "created_at", "id"
        )

    # ---------- Semantic similarity (REQ-L2-VS-004) ----------

    @staticmethod
    def _generate_and_store_embedding(
        requirement: Requirement,
    ) -> list[float] | None:
        """Best-effort: generate and persist the requirement's embedding.

        REQ-L2-VS-004. Uses a bare ``.update()`` so it neither bumps the
        version nor emits a domain event. Never raises: the embedding is
        supplementary to full-text search, so a provider/network failure must
        not fail the surrounding request.

        Callers (#1401): only the *lazy read path*
        (:meth:`find_similar_requirements`) still generates here. The create and
        update paths dispatch ``embed_rows_task`` after the commit through
        ``application.embedding_dispatch`` instead, so a cold provider never
        sits inside a 201/200. The former 3 s watchdog thread existed solely to
        bound that write path; on the read path it was actively harmful — a cold
        local model took longer than the budget and the search silently degraded
        to an empty result instead of waiting for the vector it had just asked
        for. The provider's own ``EMBEDDING_TIMEOUT`` is the bound now.

        Returns:
            The generated vector when it was persisted, else ``None`` (no
            provider configured, generation failure, or dimension mismatch).
            Issue #847: ``find_similar_requirements`` reuses this vector as the
            pgvector query vector, because the bare ``.update()`` above does not
            refresh the in-memory ``requirement.embedding`` (which stays
            ``None``); passing ``None`` to ``CosineDistance`` is invalid.

        ``Requirement.embedding`` is a fixed-dimension pgvector column, sized
        from ``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS``.
        A vector of any other width is rejected by Postgres at the DB level
        (``DataError``), and — because ``.update()`` runs inside the caller's
        ambient transaction — an uncaught DataError here would poison that
        whole transaction (every subsequent query on the connection then fails
        with "current transaction is aborted") rather than just skip the
        embedding. Guard by comparing the generated vector's length against
        the column's declared dimension *before* issuing the write, so a
        mismatch is a no-op skip, not a DB round-trip that fails.

        Issue #794: that guard used to skip 100% of writes under the shipped
        default (a 384-dim provider against a hardcoded ``vector(1536)``
        column) and reported it only at DEBUG, so the feature was silently
        dead. The column now matches the default provider, and a mismatch
        left by a non-default provider is reported at WARNING via
        ``warn_dimension_mismatch``.
        """
        try:
            from llm_adapter.embedding_service import (
                generate_embedding_with_model,
                get_embedding_text,
                warn_dimension_mismatch,
            )

            # T-A0-6: one call yields the vector AND the id of the model that
            # produced it, so the two columns cannot drift apart. The id is only
            # persisted together with the vector (never on a skipped write).
            embedding, model_id = generate_embedding_with_model(
                get_embedding_text(requirement)
            )
            field_dimensions = Requirement._meta.get_field("embedding").dimensions
            if embedding is not None and len(embedding) == field_dimensions:
                Requirement.objects.filter(id=requirement.id).update(
                    embedding=embedding, embedding_model=model_id
                )
                return embedding
            if embedding is not None:
                warn_dimension_mismatch(
                    "RequirementService", len(embedding), field_dimensions
                )
        except Exception as exc:  # noqa: BLE001 — best-effort embedding; never fatal
            # AUD-009: WARNING, not DEBUG. A skipped embedding silently kills
            # semantic search, which is exactly the failure class #794 raised
            # for dimension mismatches. The non-fatal contract (return None)
            # stays; the message shape is unchanged.
            logger.warning(
                "RequirementService: embedding generation skipped for req=%s: %s",
                requirement.id,
                exc,
            )
        return None

    def find_similar_requirements(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        limit: int = 10,
        workspace_id: UUID | None = None,
    ) -> list[SimilarRequirementDTO]:
        """Return the top-N requirements most similar to *requirement_id*.

        REQ-L2-VS-004: cosine-distance nearest-neighbour search over the
        pgvector ``embedding`` column, tenant-scoped and excluding the query
        requirement itself.

        Issue #847: when the query requirement has no stored embedding, one is
        generated lazily and persisted via the existing best-effort helper
        before the search runs. If no embedding can be produced -- provider
        unconfigured, generation failure, or dimension mismatch -- the search
        degrades gracefully to an empty result (logged at WARNING) instead of
        raising, so an artifact that predates embeddings stays usable.

        Deliberate read-path write (derived-field exception): this read method
        lazily persists the query requirement's embedding. That is intentional:
        ``embedding`` is a derived/cache field, and the write goes through
        ``_generate_and_store_embedding``'s bare ``.update()``, which neither
        bumps the artifact version nor emits a domain event. Generation is
        idempotent (an already-stored vector is reused, never regenerated) and
        bounded by the provider's ``EMBEDDING_TIMEOUT``, so the side effect
        stays small and self-healing. No permission gate is applied to this
        conditional write on purpose: adding one would change the required
        behavior for callers whose role set is not resolvable here.

        Args:
            requirement_id: Query requirement (its embedding is generated on
                demand when missing).
            ctx: AuthContext for tenant scoping.
            limit: Max results (clamped to 1..50, default 10).
            workspace_id: Optional workspace filter.

        Returns:
            Ordered list of SimilarRequirementDTO (closest first); empty when
            no query embedding is available.

        Raises:
            NotFoundError: Query requirement does not exist.
            PgVectorUnavailableError: pgvector package/extension unavailable.
        """
        self._set_tenant_context(ctx)

        req = Requirement.objects.select_related("artifact").filter(
            id=requirement_id
        ).first()
        if req is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")
        if req.embedding is None:
            # Issue #847: generate + persist lazily instead of hard-failing.
            # The helper's bare ``.update()`` does not refresh ``req.embedding``
            # (which stays ``None``), so the returned vector -- not the
            # attribute -- must be used as the query vector: ``CosineDistance``
            # cannot take ``None``.
            query_embedding = self._generate_and_store_embedding(req)
            if query_embedding is None:
                logger.warning(
                    "RequirementService.find_similar_requirements: no embedding "
                    "available for requirement %s (generation failed, provider "
                    "unconfigured, or dimension mismatch) -- returning no "
                    "similar requirements.",
                    req.id,
                )
                return []
        else:
            query_embedding = req.embedding

        safe_limit = max(1, min(int(limit or 10), 50))

        try:
            hits = get_vector_port().query_similar(
                collection=COLLECTION_REQUIREMENT,
                query_vector=query_embedding,
                tenant_id=ctx.tenant_id,
                workspace_id=workspace_id,
                workspace_field="artifact__workspace_id",
                exclude_id=req.id,
                limit=safe_limit,
                # Issue #977: the workspace filter is applied *after* the HNSW
                # candidate scan, so with pgvector's default ef_search=40 a small
                # workspace can get fewer hits than exist (or none). The port
                # enables the iterative scan for this query; no-op on < 0.8.
                iterative_scan=True,
                # QR-S07: the port's READ gate needs the caller identity. It is
                # ignored by the pgvector adapter (default path, byte-identical)
                # and REQUIRED by the Qdrant adapter, which fails closed without
                # it -- i.e. omitting it would silently empty this method's
                # results under Qdrant instead of merely skipping a check.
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
            row.id: row
            for row in Requirement.objects.filter(id__in=list(distances)).select_related(
                "artifact"
            )
        }
        rows = [rows_by_id[hit.id] for hit in hits if hit.id in rows_by_id]

        # Datenmodell-Konsolidierung Phase 1: ``status`` is no longer written
        # by the workflow engine — resolved through state_reader (batched).
        # Task 12: the ``status`` column is dropped, so a row with no
        # WorkflowItemState falls back to the "draft" preset initial state
        # instead (documented, reviewed data-loss tradeoff, see Task 12
        # report Finding 2).
        states = state_reader.current_states("Requirement", (row.id for row in rows))
        requirement_initial_state = state_reader.initial_state("Requirement")

        return [
            SimilarRequirementDTO(
                id=row.id,
                uid=row.uid,
                title=row.title,
                category=row.category,
                status=states.get(str(row.id)) or requirement_initial_state,
                # Cosine distance in [0, 2]; similarity = 1 - distance.
                similarity_score=round(1.0 - distances[row.id], 6),
            )
            for row in rows
        ]

    # ---------- Decomposition (REQ-L2-AS-024) ----------

    def decompose(
        self,
        requirement_id: UUID,
        ctx: AuthContext,
        children: list[dict[str, Any]] | None = None,
        target_architecture_elements: list[UUID] | None = None,
    ) -> DecompositionResultDTO:
        """Decompose a Requirement into child Requirements.

        If *children* are provided: validate + persist directly.
        Otherwise: delegate to LlmAdapter for AI decomposition.

        REQ-L2-AS-024: decomposition logic
        REQ-L1-043: optional allocation of children to ArchitectureElements
        ADR-L3-AS002-01 (single atomic TX).

        Links emitted per child (issue #395 — the full SE decomposition set,
        identical to ``ArchitectureDecomposeService._link_node``):

        * ``decomposes``   : parent Requirement -> child Requirement
        * ``derives-from`` : child Requirement -> parent Requirement
        * ``allocated-to`` : child Requirement -> ArchitectureElement
          (only when *target_architecture_elements* is given)

        Each child also gets a derived V-model cascade level, one below its
        parent — see ADR-005 and
        :func:`traceability.audit.hierarchy.recompute_requirement_levels`, which
        ``create_requirement`` calls for the child it just wrote.

        Args:
            requirement_id: UUID of parent requirement to decompose.
            ctx: AuthContext for tenant scoping and audit.
            children: Optional list of child requirement data dicts.
                     If None, LLM will generate decomposition.
            target_architecture_elements: Optional list of ArchitectureElement UUIDs
                                         to allocate children to (in order).
                                         If provided, must match children count.

        Returns:
            DecompositionResultDTO containing created children and trace links.

        Raises:
            NotFoundError: Parent requirement or ArchitectureElement not found.
            ValidationError: Mismatch between children and target elements count,
                            or empty target_architecture_elements list.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        parent_req = Requirement.objects.select_related("artifact").filter(
            id=requirement_id
        ).first()
        if parent_req is None:
            raise NotFoundError(f"Requirement {requirement_id} not found")

        workspace_id = parent_req.artifact.workspace_id

        if children is None:
            children = self._decompose_via_llm(
                str(requirement_id),
                title=parent_req.title,
                content=parent_req.description or "",
            )

        # REQ-L1-043: Validate target_architecture_elements if provided
        if target_architecture_elements is not None:
            if len(target_architecture_elements) == 0:
                raise ValidationError(
                    "target_architecture_elements cannot be empty when provided"
                )
            if len(target_architecture_elements) != len(children):
                raise ValidationError(
                    f"Number of target_architecture_elements ({len(target_architecture_elements)}) "
                    f"must match number of children ({len(children)})"
                )

            # Validate existence and workspace membership of all ArchitectureElements
            from persistence.models import ArchitectureElement
            for arch_el_id in target_architecture_elements:
                arch_el = ArchitectureElement.objects.filter(id=arch_el_id).first()
                if arch_el is None:
                    raise NotFoundError(f"ArchitectureElement {arch_el_id} not found")
                if arch_el.artifact.workspace_id != workspace_id:
                    raise ValidationError(
                        f"ArchitectureElement {arch_el_id} is not in workspace {workspace_id}"
                    )

        # UMSETZUNGSPLAN_SYSENG_2.0.md §1.4: decompose() is hardcoded to always
        # create LinkType.DECOMPOSES links, for ALL workspaces, regardless of
        # Workspace.decomposition_link_type. That field is now functionally
        # dead for this creation path (kept on the model — no migration/backfill;
        # existing parent-child TraceLinks and baselines remain untouched).
        decomposition_link_type = LinkType.DECOMPOSES.value

        result = DecompositionResultDTO(parent_id=requirement_id)

        # ADR-005: the child's V-model cascade level is no longer computed
        # here. ``create_requirement`` writes the ``parent_id`` FK and then
        # re-derives the level from the hierarchy, and the two TraceLink writes
        # below re-derive it again through ``TraceLinkManager`` — so all three
        # hierarchy sources agree on one value, computed in one place. The
        # previous local ``parent_level + 1`` (P1-9) deliberately left the child
        # NULL when the parent's level was unknown or already L4; that behaviour
        # is preserved, but as a property of the derivation (see
        # ``traceability.audit.hierarchy.derive_requirement_levels``) rather than
        # as a second, divergent implementation of it.

        with TransactionContextManager():
            for idx, child_data in enumerate(children):
                child_req = self.create_requirement(
                    workspace_id=workspace_id,
                    title=child_data.get("title", ""),
                    ctx=ctx,
                    description=child_data.get("description", ""),
                    parent_id=parent_req.artifact_id,
                )
                result.children.append(RequirementDTO.from_orm(child_req))

                # IF-AS-INT-002: create TraceLink using configured type.
                #
                # SDD Task 15 (spec §3.3): create_requirement() already wrote
                # child_req.artifact.parent = parent_req.artifact above, in
                # this same TransactionContextManager block. The 'decomposes'
                # link is the *other* half of that one relationship (see the
                # Artifact.parent docstring: "Any service that writes one of
                # them ... must write the other in the same transaction").
                # A previous best-effort try/except swallowed failures here,
                # so a workspace could end up with a parent FK and no link
                # (invisible to the SE-Auditor) or vice versa. Letting the
                # exception propagate lets the surrounding atomic block roll
                # back both writes together instead of leaving a half-built
                # hierarchy.
                tl = self._trace_link_service.create_trace_link(
                    source_id=UUID(str(parent_req.artifact_id)),
                    target_id=UUID(str(child_req.artifact_id)),
                    link_type=decomposition_link_type,
                    ctx=ctx,
                )
                if hasattr(tl, "id"):
                    result.trace_link_ids.append(tl.id)

                # Issue #395: the reciprocal 'derives-from' link (child ->
                # parent). TRACE-P5 explicitly requires the pair — "a
                # Requirement decomposed via 'decomposes' must carry a
                # matching 'derives-from' back to that parent" — and
                # TRACE-P1b requires every Requirement to have an outgoing
                # 'derives-from'. Emitting only 'decomposes' meant the tool's
                # own guided "Ableiten" flow produced two blocking
                # SE-Auditor findings per derived Requirement and made
                # baseline creation impossible without manual repair. This
                # mirrors ArchitectureDecomposeService._link_node, which has
                # always emitted all three links (allocated-to, decomposes,
                # derives-from) for the AI decomposition path.
                #
                # Deliberately NOT wrapped in the best-effort try above (F2 of
                # the #395 review): sharing that scope would let a failure
                # here commit the 'decomposes' half of the pair on its own —
                # precisely the state TRACE-P5 reports as a BLOCKER, produced
                # silently by the very code meant to prevent it. The
                # back-link is a correctness precondition of this method, so
                # it propagates and the surrounding TransactionContextManager
                # rolls the whole decomposition back. Same reasoning as the
                # allocation block below.
                #
                # No backfill ships with this change (F6 of the #395 review):
                # Requirements derived before it still carry 'decomposes'
                # without the back-link and keep reporting TRACE-P5. That is
                # intentional — TRACE-P5 has a deterministic, automatic
                # remediation (RequirementDecompositionDerivationRemediation,
                # "Anpassen" in the audit dashboard) that creates exactly this
                # link from the finding's own endpoints, so existing data is
                # repairable per finding without a migration.
                derives = self._trace_link_service.create_trace_link(
                    source_id=UUID(str(child_req.artifact_id)),
                    target_id=UUID(str(parent_req.artifact_id)),
                    link_type=LinkType.DERIVES_FROM.value,
                    ctx=ctx,
                )
                if hasattr(derives, "id"):
                    result.trace_link_ids.append(derives.id)

                # REQ-L1-043: Allocation to ArchitectureElements. Not caught: a
                # caller that explicitly passes target_architecture_elements
                # expects the allocation to actually happen (REQ-L1-042), so
                # NotFoundError/ValidationError must propagate rather than be
                # silently swallowed — otherwise "derive" could create the
                # child requirement while its mandatory allocation silently
                # fails.
                if target_architecture_elements is not None:
                    target_arch_id = target_architecture_elements[idx]
                    alloc_link = self._trace_link_service.allocate(
                        requirement_id=child_req.id,
                        architecture_element_id=target_arch_id,
                        ctx=ctx,
                    )
                    if hasattr(alloc_link, "id"):
                        result.trace_link_ids.append(alloc_link.id)

        return result

    @staticmethod
    def _decompose_via_llm(
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
    ) -> list[dict[str, Any]]:
        """Call LlmAdapter to generate child requirements.

        The parent requirement's ``title`` / ``content`` are forwarded so the
        provider embeds the real requirement text into the prompt instead of
        only the opaque UUID (REQ-046).

        ADR-L3-AS002-03: explicit LlmNotConfiguredError if LLM unavailable.
        REQ-L2-AS-013 / REQ-L2-AS-024.
        """
        from llm_adapter.services import decompose_requirement

        response = decompose_requirement(
            requirement_id=requirement_id,
            title=title,
            content=content,
        )

        if "error" in response:
            error = response["error"]
            typed_error = llm_error_for_code(
                error.get("code", ""),
                error.get("message")
                or "LLM not configured — cannot decompose requirement automatically",
            )
            if typed_error is not None:
                raise typed_error
            raise ValueError(f"LLM decomposition failed: {error.get('message', response)}")

        # Parse the LLM result (may be a task_id for async)
        # Structural validation: expect list of {title, description}
        raw_children = response.get("children") or response.get("result", {}).get(
            "children", []
        )
        if not isinstance(raw_children, list):
            raise ValueError(
                "LLM returned unexpected decomposition structure; expected 'children' list"
            )

        validated: list[dict[str, Any]] = []
        for item in raw_children:
            if not isinstance(item, dict) or "title" not in item:
                raise ValueError(
                    "Structurally invalid LLM child requirement — missing 'title'"
                )
            validated.append({"title": item["title"], "description": item.get("description", "")})

        return validated

    # ---------- LLM Validation (REQ-L2-AS-013) ----------

    def validate_requirement(self, requirement_id: UUID, ctx: AuthContext) -> dict[str, Any]:
        """Validate a Requirement using the LlmAdapter.

        REQ-L2-AS-013: returns structured result or raises LlmNotConfiguredError.
        """
        self._set_tenant_context(ctx)

        from llm_adapter.services import validate_artifact

        # REQ-046: fetch the requirement so the provider embeds its real text
        # into the prompt instead of only the opaque UUID. A missing row simply
        # degrades to an id-only prompt (title/content stay None).
        req = (
            Requirement.objects.filter(id=requirement_id)
            .only("id", "title", "description")
            .first()
        )
        result = validate_artifact(
            artifact_id=str(requirement_id),
            title=req.title if req is not None else None,
            content=(req.description or "") if req is not None else None,
        )
        if isinstance(result, dict) and "error" in result:
            error = result["error"]
            typed_error = llm_error_for_code(
                error.get("code", ""), error.get("message") or "LLM not configured"
            )
            if typed_error is not None:
                raise typed_error
            raise ValueError(error.get("message", str(result)))

        # validate_artifact() returns an LlmResult dataclass on success (see
        # its docstring) -- serialise it into a plain dict instead of a
        # Python repr string, which API/MCP consumers can't parse (#576).
        if is_dataclass(result) and not isinstance(result, type):
            return asdict(result)
        return result if isinstance(result, dict) else {"result": str(result)}

    def check_consistency(
        self, workspace_id: UUID, ctx: AuthContext
    ) -> dict[str, Any]:
        """Check consistency across a workspace's requirements via the LlmAdapter.

        REQ-089: wires the previously unreachable ``check_consistency``
        capability into the application layer — before this, the LlmAdapter
        exposed it but no service or MCP tool ever invoked it.

        REQ-046: forwards each requirement's real title/content as artifact
        summary dicts so the provider embeds the artifact text into the
        consistency prompt instead of only opaque IDs.

        The capability is asynchronous: it returns a ``{"task_id": ...}`` dict
        immediately; poll the outcome via ``llm_adapter.services.get_task_status``.
        """
        self._set_tenant_context(ctx)

        from llm_adapter.services import check_consistency as _llm_check_consistency
        from workflow.services import outdated_item_ids

        rows = (
            Requirement.objects.filter(artifact__workspace_id=workspace_id)
            # Datenmodell-Konsolidierung Phase 4 (D-3): read "outdated" from
            # the Artifact.lifecycle_status flag -- it is no longer a
            # workflow state, so item_ids_in_state would match nothing.
            .exclude(id__in=outdated_item_ids("Requirement", tenant_id=ctx.tenant_id))
            .only("id", "title", "description")
        )
        artifacts = [
            {"id": str(r.id), "title": r.title, "content": r.description or ""}
            for r in rows
        ]
        result = _llm_check_consistency(str(workspace_id), artifacts=artifacts)
        if isinstance(result, dict) and "error" in result:
            error = result["error"]
            # #2316: exact code -> exception mapping, shared with the other
            # three LLM error-dict sites. A gated-off capability (#2312) raises
            # LlmCapabilityDisabledError so the MCP boundary can answer
            # LLM_CAPABILITY_DISABLED (-32012); LLM_NOT_CONFIGURED raises the
            # not-configured error; every other code stays generic.
            typed_error = llm_error_for_code(
                error.get("code", ""),
                error.get("message") or "LLM capability 'check_consistency' is disabled.",
            )
            if typed_error is not None:
                raise typed_error
            raise ValueError(error.get("message", str(result)))

        # GH-796: record which tenant dispatched this task_id so
        # get_consistency_status() can enforce ownership on every poll --
        # the Celery result backend itself has no concept of tenant.
        task_id = result.get("task_id") if isinstance(result, dict) else None
        if task_id:
            cache.set(
                f"{_CONSISTENCY_TASK_TENANT_CACHE_PREFIX}:{task_id}",
                str(ctx.tenant_id),
                _CONSISTENCY_TASK_TENANT_TTL_SECONDS,
            )

        return result if isinstance(result, dict) else {"result": str(result)}

    def get_consistency_status(self, task_id: str, ctx: AuthContext) -> dict[str, Any]:
        """Poll the outcome of a previously dispatched ``check_consistency`` task.

        GH-796: ``check_consistency`` returned a ``task_id`` with no way for a
        caller to ever retrieve the result -- the LlmAdapter's generic
        ``get_task_status`` existed but was never wired to this capability.
        Tenant-scoped the same way as
        ``BundleCompressionService.get_compression_status`` (ADR-03): an
        unknown or foreign-tenant task_id is deliberately reported as
        ``status="not_found"`` so a cross-tenant probe cannot even learn
        "this task_id exists but isn't mine".
        """
        self._set_tenant_context(ctx)

        from llm_adapter.services import get_task_status as _llm_get_task_status

        owning_tenant_id = cache.get(
            f"{_CONSISTENCY_TASK_TENANT_CACHE_PREFIX}:{task_id}"
        )
        if owning_tenant_id is None or owning_tenant_id != str(ctx.tenant_id):
            return {"task_id": task_id, "status": "not_found"}

        status = _llm_get_task_status(task_id)
        return status if isinstance(status, dict) else {"result": str(status)}


__all__ = [
    "DecompositionResultDTO",
    "PgVectorUnavailableError",
    "QdrantUnavailableError",
    "RequirementDTO",
    "RequirementService",
    "SimilarRequirementDTO",
]
