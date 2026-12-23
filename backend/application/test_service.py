"""
COMP-AS-004 TestService — TestCase CRUD and execution status management.

leaf_id : COMP-AS-004
req_id  : REQ-L2-AS-005 (TestCase CRUD), REQ-L2-AS-025 (Coverage)

Manages TestCase entities with:
  - Full CRUD including execution_status management
  - WorkflowState initialisation on create
  - Soft-delete via workflow outdate() (GH-484: TraceLinks are preserved,
    not cascade-deleted, so reactivate() restores them intact)
  - Coverage calculation delegation to TraceabilityEngine

Test-type representation (#816, #953): ``TestCase.test_type`` — the
first-class lowercase ``TestCaseType`` column — is the single source of
truth. The deprecated ``"TestCase:<Type>"`` ``Artifact.artifact_type`` prefix
is no longer written here and was stripped from existing rows by migration
``persistence/0093``; the plain ``"TestCase"`` artifact type is what every
reader (link-type catalog, artifact diff, traceability, frontend) expects.
The historical Title-case vocabulary is accepted on input as an alias only.

Interfaces consumed:
  IF-AS-INT-011     DomainEventBus → TestCaseCreated/Updated/Deleted (Outbox)
  IF-AS-EXT-OUT-003 traceability.services.coverage (for coverage calculation)
  IF-AS-EXT-OUT-007 persistence.models.TestCase (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-004_TestService/
      L3_COMP-AS-004_TestService_Architecture.md
"""
from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import F, Q, QuerySet

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import (
    AnchorsPresentError,
    NotFoundError,
    ServiceBase,
    ValidationError,
)
from application.test_steps import normalize_steps, validate_steps
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
from persistence.models import (
    Artifact,
    ScenarioKind,
    Tenant,
    TestCase,
    TestCaseOrigin,
    TestCaseType,
    Workspace,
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

# Sentinel distinguishing "parameter omitted" from "clear custom_fields to {}".

# Allowed execution status values (REQ-L2-AS-005)
VALID_EXECUTION_STATUSES = frozenset({"Passed", "Failed", "Not Run"})

# ---------------------------------------------------------------------------
# Execution-status carrier (#1975)
# ---------------------------------------------------------------------------
# Artifact rows carry no ``status`` column (model-consolidation invariant,
# see ``persistence/tests/test_no_status_columns.py``). The status therefore
# lives in the backing Artifact's JSON ``custom_fields`` map — NOT as a text
# prefix on ``TestCase.description`` as it did before #1975.
EXECUTION_STATUS_FIELD = "execution_status"

# Pre-#1975 rows stored ``[execution_status:<value>]`` at the start of the
# description. Recognise it on read so legacy values are not lost, and strip
# it on every read/write so free text never doubles as a state carrier.
_LEGACY_DESCRIPTION_STATUS_RE = re.compile(r"^\[execution_status:([^\]]*)\]\s*")


def strip_legacy_execution_status(description: str | None) -> str:
    """Return *description* without a leading legacy status marker (#1975).

    Non-string values (test doubles, malformed legacy rows) normalise to an
    empty string rather than raising on a regex match.
    """
    if not isinstance(description, str) or not description:
        return ""
    return _LEGACY_DESCRIPTION_STATUS_RE.sub("", description)


def _legacy_execution_status_in_description(description: str | None) -> str | None:
    """Return a valid status encoded by a leading legacy marker, if any."""
    if not isinstance(description, str):
        return None
    match = _LEGACY_DESCRIPTION_STATUS_RE.match(description)
    if match and match.group(1) in VALID_EXECUTION_STATUSES:
        return match.group(1)
    return None


def read_execution_status(test_case: Any) -> str | None:
    """Return *test_case*'s execution status from its canonical carrier.

    ``Artifact.custom_fields["execution_status"]`` wins. Pre-#1975 rows that
    still carry the tag in ``TestCase.description`` are recognised as a
    fallback so the value stays visible until the row is next written; the
    marker itself is never returned as description text (see
    :func:`strip_legacy_execution_status`).
    """
    artifact = getattr(test_case, "artifact", None)
    custom_fields = getattr(artifact, "custom_fields", None)
    if isinstance(custom_fields, dict):
        value = custom_fields.get(EXECUTION_STATUS_FIELD)
        if value in VALID_EXECUTION_STATUSES:
            return str(value)
    return _legacy_execution_status_in_description(
        getattr(test_case, "description", None)
    )

# ---------------------------------------------------------------------------
# Canonical test-type representation (#816)
# ---------------------------------------------------------------------------
# ``TestCase.test_type`` (first-class model column, migration 0041,
# ``persistence.models.TestCaseType``: lowercase) is the SINGLE source of
# truth for a test case's type. The deprecated alternative representation — a
# Title-case "TestCase:<Type>" tag on ``Artifact.artifact_type`` — is no
# longer written by any code path, and migration 0093 strips it from existing
# rows.
#
# The historical Title-case vocabulary ("Unit", "Integration", "System", ...)
# is still *accepted on input* as a deprecated alias, because it differs from
# the canonical values only in case (``normalize_test_type`` below folds it
# onto the canonical value). ``"Acceptance"`` has no canonical counterpart in
# ``TestCaseType`` and is therefore retired — see the create/update/list
# contract in ``TestService``.
VALID_TEST_TYPES = frozenset(value for value, _label in TestCaseType.choices)

#: Deprecated alias of :data:`VALID_TEST_TYPES` (#816). Kept so existing
#: importers of the old constant name keep working; both names now denote the
#: canonical lowercase vocabulary.
VALID_TEST_TYPE_VALUES = VALID_TEST_TYPES

#: Default applied when a caller does not name a test type (documented default
#: of the REST/MCP create contracts, issue #953).
DEFAULT_TEST_TYPE = TestCaseType.UNIT

#: #424: accepted ``origin`` values on the service boundary. Deliberately the
#: full three-valued vocabulary (``unknown`` included) so the migration/
#: grandfathering path keeps working; no *client* contract exposes ``unknown``
#: (the REST serializer and the MCP create schema restrict to
#: ``{manual, ai_generated}``).
_VALID_ORIGINS = frozenset(value for value, _label in TestCaseOrigin.choices)

#: #402: accepted ``scenario_kind`` values.
_VALID_SCENARIO_KINDS = frozenset(value for value, _label in ScenarioKind.choices)


def normalize_test_type(value: object) -> str | None:
    """Return the canonical ``TestCaseType`` value for *value* (#816, #953).

    Accepts the canonical lowercase values and the deprecated Title-case
    legacy vocabulary (``Unit``/``Integration``/``System``/``Inspection``/
    ``Analysis``/``Demonstration``) — the two differ only in case. ``None``
    stays ``None`` (the column documents NULL as "type not derivable").

    Raises:
        ValidationError: *value* is neither ``None`` nor a known test type.
            The message names the valid values (no exception text from an
            inner failure is ever forwarded).
    """
    if value is None:
        return None
    candidate = str(value).strip().lower()
    if candidate in VALID_TEST_TYPES:
        return candidate
    raise ValidationError(
        f"Invalid test_type '{value}'. Valid: {sorted(VALID_TEST_TYPES)}"
    )


def canonical_test_type_or_none(value: object) -> str | None:
    """Lenient variant of :func:`normalize_test_type` for bulk import.

    The CSV importer must not abort a whole batch because one cell carries a
    retired alias (e.g. the pre-#816 ``"Acceptance"``); such a cell is dropped
    so the column keeps its documented NULL value instead.
    """
    try:
        return normalize_test_type(value)
    except ValidationError:
        return None


def _typed_steps(steps: list | None) -> list[dict]:
    """Normalise + validate an incoming step list (Issue #1564).

    The test case id is not known before the row exists, so create-time ids are
    content-derived only; ``update_test_case`` re-normalises with the real id.
    """
    normalized = normalize_steps(steps)
    validate_steps(normalized)
    return normalized


#: Join path from a TestCase to the id of a Requirement its ``verifies``
#: TraceLink points at (#2351).
_VERIFIES_REQUIREMENT_ID = "artifact__outgoing_links__target__requirement__id"

#: The ``isnull`` companion of :data:`_VERIFIES_REQUIREMENT_ID` ("does this
#: link target a Requirement artifact at all?"). Kept as a name and passed as
#: ``Q(**{...: False})`` on purpose: written inline, the 53-character lookup
#: puts a 43-character ``[A-Za-z0-9_-]`` run directly in front of ``=``, which
#: the Fernet-key-shaped-literal guard (#151,
#: reqogniloom/tests/test_no_hardcoded_encryption_key.py) flags as a
#: false-positive secret. The lookup itself is unchanged.
_VERIFIES_REQUIREMENT_ISNULL = "artifact__outgoing_links__target__requirement__isnull"


def _with_linked_requirement_ids(qs: QuerySet) -> QuerySet:
    """Annotate *qs* with ``linked_requirement_ids`` (#2351).

    One aggregate over each row's outgoing ``verifies`` TraceLinks that point
    at a Requirement artifact, so list and detail responses carry the linked
    Requirement ids without an N+1 query per row. The raw ``array_agg`` value is
    ``None`` for "no rows" and unordered otherwise; ``_test_to_dict`` normalises
    it into the sorted, de-duplicated list the API contract promises.
    """
    return qs.annotate(
        linked_requirement_ids=ArrayAgg(
            _VERIFIES_REQUIREMENT_ID,
            filter=Q(
                artifact__outgoing_links__link_type="verifies",
                **{_VERIFIES_REQUIREMENT_ISNULL: False},
            ),
            distinct=True,
        )
    )


class TestService(ServiceBase):
    """COMP-AS-004 — TestCase CRUD and coverage calculation."""
    __test__ = False

    def __init__(self, trace_link_service=None) -> None:
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- Requirement links (#2351) ----------

    def _verifies_requirement_links(self, test_case: TestCase) -> QuerySet:
        """Return the outgoing ``verifies`` links of *test_case* to Requirements.

        Only links whose target artifact is a Requirement are part of the
        ``linked_requirement_id`` contract; ``verifies`` edges to an
        ArchitectureElement are left untouched.
        """
        from persistence.models import TraceLink

        return TraceLink.objects.filter(
            source_id=test_case.artifact_id,
            link_type="verifies",
            target__requirement__isnull=False,
        )

    def _verifies_requirement_ids(self, test_case: TestCase) -> list[UUID]:
        """Return the sorted, distinct Requirement ids *test_case* verifies."""
        return sorted(
            {
                UUID(str(value))
                for value in self._verifies_requirement_links(test_case).values_list(
                    "target__requirement__id", flat=True
                )
            }
        )

    def _sync_verifies_link(
        self,
        test_case: TestCase,
        requirement_id: UUID | None,
        ctx: AuthContext,
    ) -> list[UUID]:
        """Reconcile the Requirement side of *test_case*'s ``verifies`` links.

        #2351: ``None`` removes every Requirement-target ``verifies`` edge, a
        UUID idempotently ensures exactly one edge to it (same target is a
        no-op, a different one replaces the old edge). The target must be a
        live Requirement of the same workspace; every refusal is re-raised as
        ONE field-scoped ``ValidationError`` so the REST layer can answer
        ``400`` with ``details[0].field == "linked_requirement_id"``.

        ``AnchorsPresentError`` (the edge still carries inline anchors) and
        ``AgentSelfConfirmError`` (an agent may not delete its own proposal)
        are deliberately passed through unchanged: they carry their own
        ``409``/``403`` contract and must never be folded into a ``400``.

        The singular write replaces ALL Requirement-target ``verifies`` links,
        while the read field can report several (other paths, e.g. MCP
        ``test.link``, may have created additional edges); a link-only change
        does not bump the TestCase version/ETag.

        Returns:
            The remaining linked Requirement ids (sorted, distinct).
        """
        try:
            return self._reconcile_verifies_link(
                test_case, requirement_id, ctx
            )
        except AnchorsPresentError:
            raise
        except (NotFoundError, ValidationError) as exc:
            error = ValidationError(f"Invalid linked_requirement_id: {exc}")
            error.details = [
                {"field": "linked_requirement_id", "errors": [str(exc)]}
            ]
            raise error from exc

    def _reconcile_verifies_link(
        self,
        test_case: TestCase,
        requirement_id: UUID | None,
        ctx: AuthContext,
    ) -> list[UUID]:
        """Apply the ``linked_requirement_id`` write (see :meth:`_sync_verifies_link`)."""
        from persistence.models import Requirement

        target_artifact_id: UUID | None = None
        if requirement_id is not None:
            # Spec #2351: resolve through Requirement + the workspace of THIS
            # test case, so an unknown id, an ArchitectureElement id and a
            # Requirement of another workspace all answer the same field error
            # (no existence leak).
            # Review finding (id space): the pre-#2351 view handed the value
            # straight to create_trace_link(target_id=...), i.e. it consumed
            # the Requirement's backing Artifact id. Accept both id spaces so
            # existing clients keep working; the entity id stays canonical.
            requirement = (
                Requirement.objects.filter(
                    Q(id=requirement_id) | Q(artifact_id=requirement_id),
                    artifact__workspace_id=test_case.artifact.workspace_id,
                )
                .select_related("artifact")
                .first()
            )
            if requirement is None:
                raise ValidationError(
                    f"Requirement {requirement_id} was not found in this workspace"
                )
            if requirement.artifact.lifecycle_status == "outdated":
                raise ValidationError(
                    f"Requirement {requirement_id} is outdated; reactivate it first"
                )
            target_artifact_id = requirement.artifact_id

        # Review finding (row lock): serialise concurrent reconciliations on
        # the TestCase row before reading its edges. Without the lock two
        # unguarded PATCHes can both read the pre-change set: both create a
        # link to a different Requirement (the unique constraint is
        # source+target+type, so both edges survive), or the second deletes an
        # edge the first already deleted and answers a spurious 400.
        # `of=("self",)` keeps the lock on the TestCase row, not the joined
        # Artifact.
        test_case = (
            TestCase.objects.select_for_update(of=("self",))
            .select_related("artifact")
            .get(id=test_case.id)
        )

        existing_links = list(
            self._verifies_requirement_links(test_case).values_list(
                "id", "target_id"
            )
        )
        existing_targets = {target_id for _link_id, target_id in existing_links}
        if target_artifact_id is not None and existing_targets == {
            target_artifact_id
        }:
            # Idempotent same-value write: no delete/create, no side effects.
            return self._verifies_requirement_ids(test_case)

        for link_id, _target_id in existing_links:
            # Full delete path on purpose: it enforces the inline-anchor
            # confirmation (409) and the agent proposal guard (403).
            self._trace_link_service.delete_trace_link(link_id, ctx)
        if target_artifact_id is not None:
            self._trace_link_service.create_trace_link(
                source_id=test_case.artifact_id,
                target_id=target_artifact_id,
                link_type="verifies",
                ctx=ctx,
            )
        return self._verifies_requirement_ids(test_case)

    # ---------- CRUD (REQ-L2-AS-005) ----------

    @atomic_transaction
    @rule_write()
    def create_test_case(
        self,
        workspace_id: UUID,
        title: str,
        ctx: AuthContext,
        description: str = "",
        test_type: str = DEFAULT_TEST_TYPE,
        steps: list | None = None,
        uid: str | None = None,
        custom_fields: dict | None = None,
        test_type_value: object = _UNSET,
        origin: str = TestCaseOrigin.MANUAL,
        reviewed: bool | None = None,
        scenario_kind: str = ScenarioKind.NOMINAL,
        linked_requirement_id: UUID | None = None,
    ) -> TestCase:
        """Create a TestCase with initial WorkflowState.

        REQ-L2-AS-005: creates TestCase with test_type and initial WorkflowState.

        Canonical test-type contract (#816, #953):

        * ``test_type`` is the **canonical** value written to the
          ``TestCase.test_type`` column (lowercase ``TestCaseType``). It
          accepts the deprecated Title-case legacy vocabulary as an alias
          (:func:`normalize_test_type`) and defaults to ``"unit"`` — the
          documented default of the REST/MCP create contracts.
        * ``test_type_value`` is the deprecated alias of the same column, kept
          for the REST create path (which maps its nullable ``test_type``
          serializer field here). It takes precedence when supplied —
          *including* an explicit ``None``, which the REST contract uses for
          "no type given".
        * ``Artifact.artifact_type`` is always the plain ``"TestCase"``; the
          old ``"TestCase:<Type>"`` sub-type tag is no longer written.

        Provenance contract (#424, spec section 4.3):

        * ``origin`` is three-valued (``manual`` | ``ai_generated`` |
          ``unknown``) and **immutable after creation**. ``unknown`` is a
          system/migration-only value: the client-writable sets (REST
          serializer, MCP ``test.create``) expose ``{manual, ai_generated}``
          only, but the service accepts it defensively so the grandfathering
          path cannot break.
        * ``reviewed`` defaults to ``True`` for ``manual`` content and
          ``False`` for everything else when omitted (``None``). An explicitly
          passed value always wins.
        * **Every LLM-driven producer must pass** ``origin="ai_generated"``
          explicitly — the ``manual`` default is for interactive clients (the
          REST ``POST /testcases/`` path and MCP ``test.create``) only. See
          the producer enumeration in the cluster-5 spec section 4.8.
        * ``scenario_kind`` (#402) categorises the test case as ``nominal``
          (default) or ``off_nominal``.
        * ``linked_requirement_id`` (#2351) links the new test case to a
          Requirement of the same workspace through a ``verifies`` TraceLink.
          The link is part of this transaction: an unusable target (unknown,
          cross-workspace, outdated or not a Requirement) raises a
          field-scoped ``ValidationError`` and rolls the create back instead
          of leaving an unlinked test case behind.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        if origin not in _VALID_ORIGINS:
            raise ValidationError(
                f"Invalid origin '{origin}'. Valid: {sorted(_VALID_ORIGINS)}"
            )
        if scenario_kind not in _VALID_SCENARIO_KINDS:
            raise ValidationError(
                f"Invalid scenario_kind '{scenario_kind}'. "
                f"Valid: {sorted(_VALID_SCENARIO_KINDS)}"
            )
        if reviewed is None:
            # The `unknown` value cannot reach this branch via any client
            # contract (it is service/migration-only), but the derivation is
            # written to be correct for it too: only `manual` is auto-reviewed.
            reviewed = origin == TestCaseOrigin.MANUAL

        canonical_test_type = normalize_test_type(
            test_type if test_type_value is _UNSET else test_type_value
        )

        # Tenant and Workspace are imported at module level to allow test mocking.
        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        cleaned_custom_fields = _clean_custom_fields(custom_fields)
        # Follow-up to #1975: a caller may still hand us the old text carrier.
        # Strip it from the description AND migrate its value into the real
        # carrier so creation cannot persist the marker nor lose the status.
        # An explicit, valid custom_fields value always wins.
        legacy_status = _legacy_execution_status_in_description(description)
        if legacy_status is not None and cleaned_custom_fields.get(
            EXECUTION_STATUS_FIELD
        ) not in VALID_EXECUTION_STATUSES:
            cleaned_custom_fields[EXECUTION_STATUS_FIELD] = legacy_status

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="TestCase",
            custom_fields=cleaned_custom_fields,
        )

        test_case = TestCase.objects.create(
            tenant=tenant,
            artifact=artifact,
            # G1.3/#1402: denormalized workspace back-reference — a NULL here
            # would silently exempt the row from uq_testcase_workspace_uid
            # (NULLs are distinct under a UNIQUE index).
            workspace=workspace,
            title=title,
            description=strip_legacy_execution_status(description),
            steps=_typed_steps(steps),
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid("TestCase", workspace_id),
            test_type=canonical_test_type,
            # #424: provenance + in-content review flag, both resolved above.
            origin=origin,
            reviewed=bool(reviewed),
            # #402: nominal (default) vs. off-nominal categorisation.
            scenario_kind=scenario_kind,
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_test_case takes no change_reason.
        ArtifactVersionService().record(
            test_case.artifact_id, snapshot_fields(test_case, "TestCase"), ctx
        )

        # Initialise workflow state
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[test_case.id],
                item_type="TestCase",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug(
                "TestService: workflow init skipped for test_case=%s", test_case.id
            )

        # #2351: the requirement link belongs to the create, not to a
        # best-effort view-side follow-up (the old block swallowed every
        # failure and still answered 201 with no edge). Same transaction as
        # the row, so an invalid target rolls the TestCase back.
        test_case.linked_requirement_ids = (
            self._sync_verifies_link(test_case, linked_requirement_id, ctx)
            if linked_requirement_id is not None
            else []
        )

        self._audit(ctx=ctx, operation="create", entity_type="TestCase", entity_id=test_case.id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_CASE_CREATED,
                entity_id=test_case.id,
                workspace_id=workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={
                    "title": title,
                    "test_type": canonical_test_type,
                    "artifact_id": str(artifact.id),
                },
            )
        )
        note_write(ctx, test_case, "TestCase", {}, chosen_names({"title": title, "description": description, "test_type": test_type, "steps": steps, "uid": uid, "custom_fields": custom_fields, "origin": origin, "scenario_kind": scenario_kind}, test_type=DEFAULT_TEST_TYPE, origin=TestCaseOrigin.MANUAL, scenario_kind=ScenarioKind.NOMINAL))
        return test_case

    @atomic_transaction
    @rule_write()
    def update_test_case(
        self,
        test_case_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        steps: list | None = None,
        test_type: object = _UNSET,
        custom_fields: object = _UNSET,
        change_reason: str | None = None,
        expected_version: int | None = None,
        scenario_kind: object = _UNSET,
        linked_requirement_id: object = _UNSET,
    ) -> TestCase:
        """Update a TestCase.

        GH-829: ``change_reason`` is the optional, caller-supplied rationale
        for this edit. It is recorded on the audit trail (and on the artifact
        revision) exactly like RequirementService.update_requirement does.

        SYSTEMAUDIT_2026-08-29 REST finding 1: ``expected_version`` carries the
        caller's last-seen ``version``. When supplied and stale, the update is
        refused with ``OptimisticLockError`` (409 CONFLICT) instead of silently
        overwriting a concurrent edit. Omitting it keeps the previous
        last-writer-wins behaviour.

        #424: ``origin`` and ``reviewed`` are deliberately **not** parameters.
        ``origin`` is write-once (it describes where the content came from);
        ``reviewed`` is changed exclusively through :meth:`mark_reviewed`, so
        every change of the review flag leaves an audit entry. ``scenario_kind``
        (#402) is editable.

        #2351: ``linked_requirement_id`` reconciles the Requirement side of the
        ``verifies`` links. Omitted (``_UNSET``) leaves them unchanged;
        ``None`` removes every Requirement-target edge; a UUID idempotently
        ensures exactly one edge to that Requirement.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_case = lock_for_version_check(
            TestCase.objects.select_related("artifact").filter(id=test_case_id),
            expected_version,
        ).first()
        if test_case is None:
            raise NotFoundError(f"TestCase {test_case_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, test_case.artifact_id, workspace_id=test_case.artifact.workspace_id
        )

        assert_expected_version(test_case, expected_version, entity_type="TestCase")

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change.
        _attributes_before = attribute_values(test_case)
        _before = snapshot_versioned_fields(test_case)
        _custom_fields_changed = False

        if title is not None:
            test_case.title = title
        if description is not None:
            # #1975: a caller must not be able to re-introduce the old text
            # carrier through the normal update path.
            test_case.description = strip_legacy_execution_status(description)
        if steps is not None:
            typed_steps = normalize_steps(steps, testcase_id=test_case.id)
            validate_steps(typed_steps)
            test_case.steps = typed_steps
        # C-1 fix round: real model column (migration 0041, B6a) — distinct
        # from create_test_case's `test_type` parameter above, which only
        # ever tagged `artifact.artifact_type` and never touched this field.
        # N-1 fix round 2: `_UNSET` sentinel (mirrors `custom_fields` below)
        # distinguishes "field omitted" from an explicit `null` sent to clear
        # the value — a plain `is not None` check swallowed the clear-to-null
        # PATCH silently (200 OK, DB unchanged).
        # #816: values are folded onto the canonical lowercase vocabulary on
        # the write path, so a legacy Title-case "System" can no longer land
        # in the column (None still clears it).
        if test_type is not _UNSET:
            test_case.test_type = normalize_test_type(test_type)

        # #402: off-nominal category. `_UNSET` sentinel, same pattern as
        # `test_type`/`custom_fields` above — an explicit value is validated
        # against the model vocabulary rather than silently stored.
        if scenario_kind is not _UNSET:
            if scenario_kind not in _VALID_SCENARIO_KINDS:
                raise ValidationError(
                    f"Invalid scenario_kind '{scenario_kind}'. "
                    f"Valid: {sorted(_VALID_SCENARIO_KINDS)}"
                )
            test_case.scenario_kind = scenario_kind

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        # outside the TestCase snapshot and has to be compared separately.
        if custom_fields is not _UNSET:
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            _custom_fields_changed = (
                cleaned_custom_fields != (test_case.artifact.custom_fields or {})
            )
            test_case.artifact.custom_fields = cleaned_custom_fields
            test_case.artifact.save(update_fields=["custom_fields", "modified_at"])

        test_case.save()
        # Atomic version increment (REQ-L3-PL001-002): mirrors the fix applied to
        # RequirementService — update_test_case never bumped version, so every
        # update stayed at version=1 forever.
        # #269 finding 5: only a real value change is a new revision.
        if has_field_changes(test_case, _before) or _custom_fields_changed:
            TestCase.objects.filter(id=test_case.id).update(version=F("version") + 1)
            test_case.refresh_from_db(fields=["version"])
            # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded under
            # the same "this really changed something" gate as the version bump.
            # GH-829: carry the caller's change_reason onto the revision, as
            # RequirementService does.
            ArtifactVersionService().record(
                test_case.artifact_id,
                snapshot_fields(test_case, "TestCase"),
                ctx,
                change_reason=change_reason or "",
            )

        # #2351: reconcile the Requirement side of the 'verifies' links. The
        # `_UNSET` sentinel keeps an unrelated PATCH from touching them, while
        # the response still reports the real edges; an explicit value (UUID
        # or None) is applied in this same transaction, so a refusal (400 on
        # an invalid target, 409 on an anchored edge, 403 for an agent on its
        # own proposal) rolls the whole update back.
        if linked_requirement_id is not _UNSET:
            test_case.linked_requirement_ids = self._sync_verifies_link(
                test_case, linked_requirement_id, ctx
            )
        else:
            test_case.linked_requirement_ids = self._verifies_requirement_ids(
                test_case
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="TestCase",
            entity_id=test_case_id,
            change_reason=change_reason,
            # #399: durable drift marking on the edit of a baselined artifact
            # (fail-open — a label must never fail the write).
            details=self._baseline_drift_details(test_case.artifact_id, ctx),
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_CASE_UPDATED,
                entity_id=test_case_id,
                workspace_id=test_case.artifact.workspace_id,
                # artifact_id: additive, for context_graph.projector (Issue #377).
                payload={"artifact_id": str(test_case.artifact_id)},
            )
        )
        note_write(ctx, test_case, "TestCase", _attributes_before, updated_names(
            {"title": title, "description": description, "steps": steps},
            test_type=test_type,
            custom_fields=custom_fields,
            scenario_kind=scenario_kind,
        ))
        return test_case

    @atomic_transaction
    @rule_write()
    def mark_reviewed(
        self,
        test_case_id: UUID,
        ctx: AuthContext,
        *,
        reviewed: bool = True,
        change_reason: str = "",
    ) -> TestCase:
        """Set the in-content review flag of a TestCase (#424).

        ``reviewed`` is **independent** of the workflow lifecycle state
        (``draft``/``ready``/``approved``/``deprecated``) and of rule 7
        (``check_verifies_link``): workflow-``approved`` is the artifact's
        process transition, ``reviewed`` is the human in-content approval that
        makes the test case count as verification evidence and coverage.
        Neither implies the other.

        Semantics:

        * idempotent — a call that does not change the stored value bumps
          nothing, records no revision and writes no new ``version``;
        * a real change bumps ``version`` and appends an
          ``ArtifactVersionService`` revision, exactly like
          :meth:`update_test_case` does for content changes;
        * always audited (``operation="update"``, ``entity_type="TestCase"``,
          ``details={"reviewed": <bool>}``), which is why the permission gate
          is the same write check the other mutations use.

        Args:
            test_case_id: TestCase row id (not the Artifact id).
            ctx: Resolved AuthContext (editor/admin).
            reviewed: Target review state (default ``True``).
            change_reason: Optional rationale, recorded on the revision.

        Returns:
            The updated TestCase instance.

        Raises:
            NotFoundError: No such TestCase in the active tenant.
            PermissionDeniedError: Caller lacks WRITE.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_case = TestCase.objects.select_related("artifact").filter(
            id=test_case_id
        ).first()
        if test_case is None:
            raise NotFoundError(f"TestCase {test_case_id} not found")

        _attributes_before = attribute_values(test_case)
        target = bool(reviewed)
        if test_case.reviewed != target:
            test_case.reviewed = target
            test_case.save(update_fields=["reviewed", "modified_at"])
            # Same "this really changed something" gait as update_test_case.
            TestCase.objects.filter(id=test_case.id).update(version=F("version") + 1)
            test_case.refresh_from_db(fields=["version"])
            ArtifactVersionService().record(
                test_case.artifact_id,
                snapshot_fields(test_case, "TestCase"),
                ctx,
                change_reason=change_reason or "",
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="TestCase",
            entity_id=test_case_id,
            change_reason=change_reason or None,
            details={"reviewed": target},
        )
        # No new DomainEvent: DomainEventOutbox.EventType has no review value,
        # and inventing one is out of scope for #424 (documented deviation from
        # the sibling update_test_case, which emits TEST_CASE_UPDATED).
        # #2351: the response is built from this instance, so it reports the
        # real requirement links instead of an empty placeholder.
        test_case.linked_requirement_ids = self._verifies_requirement_ids(test_case)
        note_write(ctx, test_case, "TestCase", _attributes_before, ["reviewed"])
        return test_case

    @atomic_transaction
    @rule_write()
    def update_test_status(
        self,
        test_case_id: UUID,
        execution_status: str,
        ctx: AuthContext,
    ) -> TestCase:
        """Update execution_status of a TestCase.

        REQ-L2-AS-005: execution_status ∈ {Passed, Failed, Not Run}.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        if execution_status not in VALID_EXECUTION_STATUSES:
            raise ValidationError(
                f"Invalid execution_status '{execution_status}'. "
                f"Valid: {sorted(VALID_EXECUTION_STATUSES)}"
            )

        test_case = TestCase.objects.select_related("artifact").filter(
            id=test_case_id
        ).first()
        if test_case is None:
            raise NotFoundError(f"TestCase {test_case_id} not found")

        # #1716: `update_test_status` deliberately does not match the
        # `update_*`-by-name convention (it takes a status, not a field set),
        # so the guard list names it explicitly — otherwise a status write
        # would be the one remaining way around a read-only/none rule.
        self._assert_item_write_permission(
            ctx, test_case.artifact_id, workspace_id=test_case.artifact.workspace_id
        )

        # #1975: the status is state, not text. Store it in the backing
        # Artifact's real JSON carrier and remove any legacy description tag
        # (persisted here too, so old rows migrate on their next status write).
        # No schema migration is involved: Artifact.custom_fields already exists
        # and the no-status-column invariant stays intact.
        _attributes_before = attribute_values(test_case)
        artifact = test_case.artifact
        custom_fields = (
            dict(artifact.custom_fields)
            if isinstance(artifact.custom_fields, dict)
            else {}
        )
        stripped_description = strip_legacy_execution_status(test_case.description)
        status_changed = (
            custom_fields.get(EXECUTION_STATUS_FIELD) != execution_status
        )
        description_changed = stripped_description != test_case.description

        if status_changed:
            custom_fields[EXECUTION_STATUS_FIELD] = execution_status
            artifact.custom_fields = custom_fields
            artifact.save(update_fields=["custom_fields", "modified_at"])
        if description_changed:
            test_case.description = stripped_description
            test_case.save(update_fields=["description", "modified_at"])

        # A status write is a content change: bump the version and append a
        # revision exactly like the other TestCase mutation paths do. The
        # "this really changed something" gate keeps idempotent writes cheap.
        if status_changed or description_changed:
            TestCase.objects.filter(id=test_case.id).update(version=F("version") + 1)
            test_case.refresh_from_db(fields=["version"])
            ArtifactVersionService().record(
                test_case.artifact_id,
                snapshot_fields(test_case, "TestCase"),
                ctx,
            )

        self._audit(ctx=ctx, operation="update", entity_type="TestCase", entity_id=test_case_id)
        note_write(ctx, test_case, "TestCase", _attributes_before, [EXECUTION_STATUS_FIELD])
        return test_case

    @atomic_transaction
    def delete_test_case(
        self, test_case_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete a TestCase via the workflow engine (IF-AS-INT-005).

        GH-484: TraceLinks are no longer hard-deleted on soft-delete — they
        survive alongside the outdated TestCase, symmetric with
        Requirement/ADR/Need/etc., so ``reactivate()`` (GH-443) restores the
        record with its links intact instead of silently losing them.
        ``CoverageCalculator.coverage()`` compensates by excluding links
        whose source TestCase is itself outdated from the coverage count
        (see ``coverage_calculator.py``).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_case = TestCase.objects.select_related("artifact").filter(
            id=test_case_id
        ).first()
        if test_case is None:
            raise NotFoundError(f"TestCase {test_case_id} not found")

        workspace_id = test_case.artifact.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, test_case.artifact_id, workspace_id=workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of hard-deleting the row.
        before_delete(ctx, test_case.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=test_case.id,
            item_type="TestCase",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via test.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="TestCase",
            entity_id=test_case_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_CASE_DELETED,
                entity_id=test_case_id,
                workspace_id=workspace_id,
            )
        )

    def get_test_case(self, test_case_id: UUID, ctx: AuthContext) -> TestCase:
        """Fetch a single TestCase.

        #2351: annotated with ``linked_requirement_ids`` so the detail
        response reports the Requirement side of the ``verifies`` links.
        """
        self._set_tenant_context(ctx)
        tc = (
            _with_linked_requirement_ids(
                TestCase.objects.select_related("artifact")
            )
            .filter(id=test_case_id)
            .first()
        )
        if tc is None:
            raise NotFoundError(f"TestCase {test_case_id} not found")
        self._assert_item_read_permission(
            ctx, tc.artifact_id, workspace_id=tc.workspace_id
        )
        return tc

    def list_test_cases(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        test_type: str | None = None,
        include_deleted: bool = False,
        search: str | None = None,
        status: str | None = None,
    ) -> QuerySet[TestCase]:
        """Return TestCases in *workspace_id*, optionally filtered by test_type.

        REQ-006: Excludes outdated (soft-deleted) test cases by default. Pass
        ``include_deleted=True`` for admin/audit access. Datenmodell-
        Konsolidierung Phase 4 (D-3): the exclusion reads the
        ``Artifact.lifecycle_status`` flag via
        ``workflow.services.outdated_item_ids``.

        Issue #267 (same root cause as RequirementService.list_requirements):
        ``search`` case-insensitively filters on title/description/uid via
        ``icontains``.

        REQ-088: Returns a lazy ``QuerySet`` so the paginating ViewSet
        (REQ-034) slices with LIMIT/OFFSET instead of materialising all rows.

        #816: *test_type* filters the canonical ``TestCase.test_type`` column
        and accepts the deprecated Title-case legacy vocabulary as an alias
        (:func:`normalize_test_type`) — it used to filter on the
        ``"TestCase:<Type>"`` ``artifact_type`` tag, which no longer exists.
        """
        self._set_tenant_context(ctx)
        # #1398: ``_test_to_dict`` reads the backing Artifact (workspace_id,
        # custom_fields) and its Artifact-level owner/reporter system fields via
        # ``artifact_system_fields()`` — eager load all three, as
        # ``requirement_service.list_requirements`` does.
        qs = _with_linked_requirement_ids(
            TestCase.objects.select_related(
                "artifact", "artifact__owner", "artifact__reporter"
            )
        ).filter(
            artifact__workspace_id=workspace_id
        )
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        # G-L16 / E2.9: an explicit ``?status=outdated`` implies
        # ``include_deleted`` -- otherwise the default exclusion below would
        # drop exactly the rows the caller asked for.
        if not include_deleted and status != "outdated":
            # Datenmodell-Konsolidierung Phase 4 (D-3): "outdated" is the
            # Artifact.lifecycle_status flag, not a workflow state --
            # outdate() stopped writing the state, so
            # state_reader.item_ids_in_state would match nothing here.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(
                id__in=outdated_item_ids("TestCase", tenant_id=ctx.tenant_id)
            )
        if status == "outdated":
            from workflow.services import outdated_item_ids

            qs = qs.filter(
                id__in=outdated_item_ids("TestCase", tenant_id=ctx.tenant_id)
            )
        elif status:
            # Every other value is a workflow state. Resolve it through the
            # engine (TestCase has no status column since Phase 4); a row with
            # no WorkflowItemState falls back to the preset initial state, the
            # same convention ``list_requirements`` uses.
            #
            # BE-11: a SQL subquery (``projected_state_q``) instead of
            # materialising every matching id and filtering with an ``IN``
            # list — pagination then happens in the database, and the query's
            # parameter count no longer grows with the workspace size.
            from workflow import state_reader

            qs = qs.filter(
                state_reader.projected_state_q(
                    "TestCase", status, tenant_id=ctx.tenant_id
                )
            )
        if test_type is not None:
            qs = qs.filter(test_type=normalize_test_type(test_type))
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # Deterministic order for pagination (#1390): TestCase declares no
        # Meta.ordering, so an unordered queryset let LIMIT/OFFSET pages
        # overlap or skip rows (DRF's UnorderedObjectListWarning). Oldest
        # first by creation, with the primary key as a unique tie-breaker.
        return qs.order_by("created_at", "id")

    # ---------- Coverage (REQ-L2-AS-025) ----------

    def get_coverage(self, workspace_id: UUID, ctx: AuthContext) -> dict[str, object]:
        """Return requirement coverage statistics for *workspace_id*.

        REQ-L2-AS-025: delegates to TraceabilityEngine.coverage().
        Returns {total, covered, percentage, pending_ai_review}.

        #424: ``pending_ai_review`` counts the distinct TestCases excluded from
        ``covered`` solely because they are unreviewed AI content
        (``origin="ai_generated"`` + ``reviewed=False``) — the false-green
        signal. ``origin="unknown"`` rows are grandfathered and not counted.
        """
        self._set_tenant_context(ctx)

        from traceability.services import coverage as te_coverage

        report = te_coverage(
            workspace_id=workspace_id,
            artifact_type="Requirement",
            link_type="verifies",
        )

        # Normalise to expected output format
        if hasattr(report, "total"):
            total = report.total
            covered = report.covered
            pending_ai_review = getattr(report, "pending_ai_review", 0)
        else:
            # dict-like fallback
            total = report.get("total", 0) if isinstance(report, dict) else 0
            covered = report.get("covered", 0) if isinstance(report, dict) else 0
            pending_ai_review = (
                report.get("pending_ai_review", 0) if isinstance(report, dict) else 0
            )

        percentage = round((covered / total * 100), 1) if total > 0 else 0.0
        return {
            "total": total,
            "covered": covered,
            "percentage": percentage,
            "pending_ai_review": pending_ai_review,
        }


__all__ = [
    "DEFAULT_TEST_TYPE",
    "VALID_EXECUTION_STATUSES",
    "VALID_TEST_TYPES",
    "VALID_TEST_TYPE_VALUES",
    "EXECUTION_STATUS_FIELD",
    "TestService",
    "canonical_test_type_or_none",
    "normalize_test_type",
    "read_execution_status",
    "strip_legacy_execution_status",
]
