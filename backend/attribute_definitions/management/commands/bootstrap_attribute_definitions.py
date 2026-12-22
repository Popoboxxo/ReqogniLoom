"""Seed the initial GlobalAttributeDefinition rows from model introspection.

Spec section 3.2 ("the cheap core list", Audit N4 step 1). Runs once per tenant
as part of the rollout, not live on every read: later new Django model fields
need an explicit ``--sync-new-fields`` run, which is deliberate — model fields
change rarely and an automatic sync would silently reintroduce columns an admin
had removed from the form.

Four additive/recovery modes, none of which runs by default:

``--sync-new-fields``
    Append core attributes the stored definition lacks. Never modifies an
    existing entry.
``--backfill-length-validation``
    Publish ``validation.length`` (the model column's own ``max_length``) on
    already-bootstrapped attributes that carry NO validation block at all
    (#1392). Additive and idempotent: an attribute with any stored rule is left
    untouched, as is every other property. Rejected together with ``--reset``.
``--relabel``
    Overwrite ONLY ``label``/``help_text`` on an already-bootstrapped definition
    and preserve every other admin customization. Added for #1090: instances
    bootstrapped before the German core-attribute labels shipped still carry the
    raw field name in ``label.de``, which renders as a label in a German
    workspace and — because the value is non-empty — makes the UI's "no label in
    this language" error path structurally unreachable. ``--reset`` also repairs
    that data but documentedly destroys every admin customization of the global
    rows, so it is the wrong tool for a label repair. Idempotent; never touches
    a customized workspace-level row. Composes with ``--sync-new-fields``;
    rejected together with ``--reset``.
``--reset``
    Wholesale replacement from a fresh introspection. The recovery path out of a
    bad initial payload, and the only one that can undo a malformed seed
    (core/locked attributes cannot be repaired through the API) — at the cost of
    every admin customization of the global rows.

Two design points that make this command order-independent with respect to the
Datenmodell-Konsolidierung spec:

1. ``status`` is NOT introspected from a column. It is injected synthetically
   (``locked``, ``editable="workflow"``) because the single status axis after
   that migration is ``WorkflowItemState.current_state``, not a per-model
   column. ``options`` stays empty: the concrete states come from the workflow
   definition, which is already their single source of truth.
2. Every column that migration drops is in ``EXCLUDED_MODEL_FIELDS``, so the
   output is byte-identical before and after it.

Models are resolved through ``apps.get_model`` with an ordered candidate list
because Adr / Risk / Issue / Goal historically lived in ``application.models``
and moved to ``persistence.models`` in that same migration.

Tenancy: ``Command.handle`` arms both isolation layers per tenant via
``persistence.middleware.set_request_tenant``/``clear_request_tenant`` (paired
in a ``finally``). A management command has no request/middleware around it,
so without this the least-privilege runtime role (``reqogniloom_app``) hits
Postgres RLS: ``GlobalAttributeDefinitionStore.get`` silently returns nothing
and ``.initialize`` raises ``ProgrammingError`` ("new row violates row-level
security policy") — verified live against the dev stack, not just inferred
from the store's docstring. Same pattern as
``application.management.commands.backfill_embeddings``.
"""
from __future__ import annotations

import copy
from typing import Any

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction

from application.cache_invalidation import invalidate_workspace_caches
from attribute_definitions.field_aliases import WIDGET_FIELD_ALIASES
from attribute_definitions.global_definition_store import GlobalAttributeDefinitionStore
from attribute_definitions.mandatory_fields import LEGACY_MANDATORY_FIELDS_ITEM_TYPE
from attribute_definitions.models import GlobalAttributeDefinition
from attribute_definitions.schema import (
    ITEM_TYPES,
    PRESETS,
    SYSTEM_FIELDS_ENABLED_ITEM_TYPES,
    materialize_sections,
    normalize_attribute,
    stored_attributes,
    stored_sections,
)
from attribute_definitions.stage_matrix import (
    OWNER_MANDATORY_STAGES,
    PRESET_STAGE,
    PRIORITY_MANDATORY_STAGES,
    SEC_ATTRIBUTION,
    SEC_CHANGE,
    SEC_CLASSIFICATION,
    SEC_CONTENT,
    SEC_IDENTIFICATION,
    SEC_PLANNING,
    SEC_TRACEABILITY,
    SEC_TYPE_SPECIFIC,
    SEC_VERIFICATION,
    apply_stage_overrides,
    build_stage_attributes,
    resolve_core_label,
)
from persistence.models import Tenant
from presets.registry import PresetRegistry

#: Historical alias. The list itself moved to ``attribute_definitions.schema``
#: so the store can reject a typo'd ``(item_type, preset)`` key without
#: importing a management command (ledger item (h)).
BOOTSTRAP_ITEM_TYPES: tuple[str, ...] = ITEM_TYPES

#: Ordered ``(app_label, model_name)`` candidates per item type. The first that
#: resolves wins, so a model that moves between apps does not break the command.
MODEL_LOCATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "Requirement": (("persistence", "Requirement"),),
    "StakeholderNeed": (("persistence", "StakeholderNeed"),),
    "ArchitectureElement": (("persistence", "ArchitectureElement"),),
    "TestCase": (("persistence", "TestCase"),),
    "GlossaryTerm": (("persistence", "GlossaryTerm"),),
    "Icd": (("icd", "Icd"),),
    "Adr": (("persistence", "Adr"), ("application", "Adr")),
    "Risk": (("persistence", "Risk"), ("application", "Risk")),
    "Issue": (("persistence", "Issue"), ("application", "Issue")),
    "Goal": (("persistence", "Goal"), ("application", "Goal")),
    "ChangeRequest": (("persistence", "ChangeRequest"),),
    # Plan F F2-T7 (#1374): Document's content columns.
    "Document": (("persistence", "Document"),),
    # Issue #2329: TestPlan's content columns.
    "TestPlan": (("persistence", "TestPlan"),),
}

#: Columns that are never user-facing attributes. ``status`` and
#: ``lifecycle_status`` are here because they are the two status axes the
#: Datenmodell-Konsolidierung removes; ``status`` comes back synthetically.
#:
#: The trailing block is server-owned state that a client neither sends nor may
#: set. It matters beyond cosmetics since Task 11: ``required`` is derived from
#: ``blank=False``, and these columns are all ``blank=False``, so leaving them
#: in made ``validate_artifact_fields`` demand them on every create — a payload
#: no client can produce (``suspect`` is the SN-30 upstream-change flag,
#: ``lineage_id``/``sequence_number`` are the Goal version-chain keys the
#: service assigns, ``current_revision`` is the ICD revision counter), i.e. a
#: definition that made its own item type uncreatable.
EXCLUDED_MODEL_FIELDS: frozenset[str] = frozenset(
    {
        "current_revision",
        "lineage_id",
        "sequence_number",
        "suspect",
        "id",
        "tenant",
        "tenant_id",
        "workspace",
        "workspace_id",
        "artifact",
        "artifact_id",
        "created_at",
        "modified_at",
        "updated_at",
        "created_by",
        "modified_by",
        "version",
        "lock_version",
        "status",
        "lifecycle_status",
        "risk_score",
        "term_fk",
        # Task 19 finding: an internal legacy actor-name column, never exposed
        # by ANY REST serializer (verified: zero matches across
        # rest_api/serializers.py). Present on Adr/Risk/Goal/MainGoal/Issue/
        # ChangeRequest — introspecting it produced a visible, editable text
        # attribute whose value is always empty on read (the REST response
        # never carries it) and silently discarded on write (unknown
        # top-level key, see field_validation.py's docstring).
        "created_by_name",
        # Task 20 finding: `Issue.assignee_id` changes are deliberately routed
        # through the dedicated `IssueService.assign_issue()` method (REQ-L3-
        # ISSUE-008, ADR-L3-ISSUE-02 — its own audit trail with old/new
        # assignee), not through the generic update path — see
        # `update_issue()`'s own docstring note ("Assignee changes are handled
        # by assign_issue() for proper tracking"). No REST or MCP route calls
        # `assign_issue()` at all (verified: zero matches for `assign_issue`
        # outside application/issue_service.py), so introspecting `assignee_id`
        # produced a visible, editable User-picker attribute — same
        # silent-discard class as `owner_user`/`created_by_name` above, minus
        # even a serializer field to alias onto. Wiring a real `/assign/`
        # endpoint is a standalone feature, not part of this rollout wave —
        # excluded here rather than shipped as a landmine.
        "assignee_id",
        # Task 20 finding: the audit timestamp `assign_issue()` itself sets on
        # every (re)assignment — derived server state, same class as
        # `created_at`/`updated_at` above, not a user-editable field.
        "assignee_changed_date",
        # Gap #4a finding (ChangeRequest bootstrap): `ChangeRequest.baseline`
        # has no `ChangeRequestSerializer` field at all — introspecting it
        # produced a visible, editable reference picker whose every write
        # silently no-op'd (unknown top-level key, dropped by
        # field_validation.py before the serializer ever sees it), same
        # silent-discard class as `owner_user`/`assignee_id` above.
        "baseline",
        # Plan A T-A0-5 (PR-A3): `embedding_model` is the provenance id of the
        # vector next to it ("<provider>:<model>:<dims>"), written by the
        # embedding pipeline on every (re)write. It is derived server state,
        # not a user-editable attribute: introspecting it produced an editable
        # text core attribute that no serializer accepts (REST 400 "Unknown
        # field", MCP read-back omits it) and that has no German label. Kept
        # out of the introspected definition exactly like the other
        # system-managed columns above.
        "embedding_model",
        # Plan F F2-T7: the release-freeze bookkeeping (F-1/F-5). ``frozen_at``
        # is set/cleared only by DocumentService's lifecycle transition, never
        # by a create or PATCH payload; exposing it as an editable (or even
        # read-only) attribute would advertise a control whose value the
        # service owns. ``frozen_fields`` is a JSONField and would be dropped
        # anyway (no basic renderer) -- named explicitly so the decision is not
        # mistaken for the JSON fallback.
        "frozen_at",
        "frozen_fields",
    }
)

#: Per-item-type exclusions layered on top of ``EXCLUDED_MODEL_FIELDS``, for a
#: column name that is genuine derived server state on ONE model sharing that
#: name but an ordinary user-editable field on another.
#:
#: Task 20 review finding F-1: ``severity`` used to sit in the global
#: exclusion set above. ``Risk.severity`` is now introspected **on purpose**
#: (#1707, beta.29): it became a writable enum (``low|medium|high``) with a
#: configurable write policy (``editable: true|automation``), so the resolved
#: attribute definition has to carry it as a real attribute. Excluding the
#: column was exactly why the attribute gateway never knew the field and the
#: DRF serializer plus the old ``number`` ext twin disagreed about its type.
#: ``Issue.severity`` was never excluded after F-1 and still is not.
#:
#: ``Risk.owner`` (Attribut v3 WS2, #936) stays here: it is the
#: legacy free-text owner column the spec retires in favour of the
#: Artifact-level ``owner`` Actor FK (spec sections 3/10). WS7 (#940) renamed
#: the column to ``Risk.owner_name`` (same DB column) and folds it onto the
#: Actor carrier via AWMS; the renamed column stays out of the introspected
#: definition so it cannot collide with the artifact-level ``owner`` attribute
#: (duplicate name -> AttributeSchemaError during normalize). The physical
#: column is dropped in a later contract step.
#:
#: #402 review finding M-A: ``TestCase.scenario_kind`` is deliberately owned by
#: the ``TestCaseArtifactForm`` adapter, which already renders its own
#: ``tc-scenario-kind-select`` and carries the value into the same PATCH
#: (TestCaseArtifactForm.tsx:256). The generic introspection would render a
#: SECOND, competing enum select bound to the same key. It is excluded here
#: rather than marked read-only because the field is genuinely writable — the
#: adapter is its one intended editor, not the definition-driven renderer.
PER_ITEM_TYPE_EXCLUDED_FIELDS: dict[str, frozenset[str]] = {
    "Risk": frozenset({"owner_name"}),
    "TestCase": frozenset({"scenario_kind"}),
    # REQ-216 (S3.7/S5.5): the structured change-impact columns are
    # server-generated state, not client inputs. ``impact_summary`` and its
    # provenance (``summary_run_id``/``impact_source``/``impact_generated_at``)
    # are written only by the analysis pipeline, and the truncation-waiver
    # block (``impact_truncation_waiver_reason``/``truncation_waiver_run_id``/
    # ``truncation_waiver_by``/``truncation_waiver_expires_at``) is written
    # only by the waiver endpoint. Introspecting them would advertise editable
    # attributes no CR create/PATCH accepts. ``impact_override_reason`` is
    # deliberately NOT listed: the client writes it and the serializer declares
    # it.
    "ChangeRequest": frozenset(
        {
            "impact_summary",
            "summary_run_id",
            "impact_source",
            "impact_generated_at",
            "impact_truncation_waiver_reason",
            "truncation_waiver_run_id",
            "truncation_waiver_by",
            "truncation_waiver_expires_at",
        }
    ),
}

#: Attributes an interview must elicit ON TOP of the ``title``/``description``
#: pair every item type shares, because the type's ``create_X()`` service
#: method declares them **without a default** — an interview that never asks
#: for them can only produce a session ``formalize()`` rejects.
#:
#: This is the tier-2 half of the same rule ``interview_protocol.
#: _EXTRA_REQUIRED_FIELDS`` states for tier 3 (the hardcoded factory-default
#: protocol). ``InterviewProtocol.get_protocol()`` prefers the
#: attribute-definition-derived protocol whenever a definition exists, and
#: ``application.self_init`` bootstraps one for every new tenant — so tier 2
#: is what every real deployment resolves, and marking the fields here is what
#: actually fixes Risk interviews. Keep the two in sync.
#:
#: Risk: ``RiskService.create_risk(workspace_id, title, probability, impact,
#: ctx)``. ``Adr.description`` needs no entry — it is already in the shared
#: pair below.
PER_ITEM_TYPE_AI_ELICIT_FIELDS: dict[str, frozenset[str]] = {
    # `probability`/`impact` are create_risk()'s two required fields and have
    # been elicited on every preset since 0007. #1991 adds the documented
    # optional fields so their create_risk() defaults are no longer applied
    # without the user being asked.
    "Risk": frozenset(
        {"probability", "impact", "mitigation_strategy", "category", "detection"}
    ),
    # #272/Plan B B1-T1: a Requirement interview that never asks for these
    # produces an artifact whose SE tail is empty -- the interview was the one
    # path into the model that bypassed the SE attributes entirely.
    "Requirement": frozenset(
        {"acceptance_criteria", "verification_method", "rationale"}
    ),
    # Issue #1991: the create tools document these fields, but an interview
    # never asked for them, so the create_X() service applied its default
    # silently (Issue severity/category, TestCase test_type,
    # ArchitectureElement element_type). ADR's context/decision/consequences
    # are rendered by the `decision_record` widget yet stayed empty because
    # widget-bound attributes were skipped by the protocol derivation.
    "Adr": frozenset({"context", "decision", "consequences"}),
    "Issue": frozenset({"severity", "category"}),
    "TestCase": frozenset({"test_type"}),
    # #2043: `parent_id` is the aliased FK column (see WIDGET_FIELD_ALIASES
    # below) -- without eliciting it an interview can never choose a parent,
    # so every element after the first is rejected by I5 as a forbidden
    # second root. Asked at the same SE stage as `element_type`.
    "ArchitectureElement": frozenset({"element_type", "parent_id"}),
}

#: Lowest preset stage at which the entries above are elicited. ``minimal``
#: (stage 1) is the lightweight-backlog preset: a type listed here keeps its
#: short interview there unless the workspace follows an SE discipline.
#: Default 1 (every preset) -- ``Risk``'s probability/impact must stay elicited
#: in ``minimal`` too, or its interview cannot be formalized at all (0007).
#: ``Requirement`` starts at stage 2 (standard/extended), which is also the
#: scope of the 0011 repair migration, so a fresh bootstrap and the repair
#: cannot diverge.
AI_ELICIT_MIN_STAGE: dict[str, int] = {"Requirement": 2}

#: Issue #1991: the fields added above (everything except the pre-existing
#: Risk/Requirement entries) are SE-discipline questions. They are asked from
#: stage 2 (standard/extended) only, so a minimal workspace keeps its short
#: interview. Per-field rather than per-item-type so Risk's mandatory
#: probability/impact stay at stage 1 while its optional documented fields
#: follow the SE discipline.
_AI_ELICIT_FIELD_MIN_STAGE: dict[tuple[str, str], int] = {
    ("Adr", "context"): 2,
    ("Adr", "decision"): 2,
    ("Adr", "consequences"): 2,
    ("Issue", "severity"): 2,
    ("Issue", "category"): 2,
    ("Risk", "mitigation_strategy"): 2,
    ("Risk", "category"): 2,
    ("Risk", "detection"): 2,
    ("TestCase", "test_type"): 2,
    ("ArchitectureElement", "element_type"): 2,
    # #2043: parent choice is an SE-hierarchy question, same stage as
    # element_type (a minimal workspace keeps its short interview).
    ("ArchitectureElement", "parent_id"): 2,
}


def ai_elicit_min_stage(item_type: str, name: str) -> int:
    """Lowest preset stage at which *name* is elicited for *item_type*."""
    return _AI_ELICIT_FIELD_MIN_STAGE.get(
        (item_type, name), AI_ELICIT_MIN_STAGE.get(item_type, 1)
    )

#: Elicited for every item type: the two attributes every ``create_X()``
#: accepts and every artifact needs.
SHARED_AI_ELICIT_FIELDS: frozenset[str] = frozenset({"title", "description"})

#: The canonical SE section ("Gruppe") vocabulary every bootstrapped item type
#: is grouped by — ``docs/se/attribut/attribut-modell-3-stufen.md`` §5.2 and
#: ``docs/se/attribut/attribut-detailtabellen.md`` §14.1. GitHub #803: the
#: earlier three-way split (``general``/``classification``/``change_control``)
#: left every SE-relevant core field — title, description, acceptance criteria,
#: verification method — in the ``general`` catch-all, so the Requirement form
#: rendered "two sections, then six loose fields". The names are the SAME ones
#: the stage matrix already uses for its new attributes (``stage_matrix.SEC_*``),
#: so core and extended attributes of one item type now share one vocabulary.
IDENTIFICATION_FIELDS: frozenset[str] = frozenset({"uid", "title", "name", "term"})
CONTENT_FIELDS: frozenset[str] = frozenset(
    {"description", "acceptance_criteria", "body"}
)
ATTRIBUTION_FIELDS: frozenset[str] = frozenset({"owner", "reporter"})
VERIFICATION_FIELDS: frozenset[str] = frozenset({"verification_method"})

CLASSIFICATION_FIELDS: frozenset[str] = frozenset(
    {
        "category", "type", "kind", "level", "test_type", "element_type",
        "severity_level", "moscow_priority", "complexity_fibonacci",
        "probability", "impact", "detection",
        # #1707: ``Risk.severity``/``Issue.severity`` sit in the matrix's
        # "Klassifikation" group, not in the ``general`` catch-all.
        "severity",
    }
)

#: ``uid`` moved to :data:`IDENTIFICATION_FIELDS` (matrix Requirement row:
#: uid is an identity, not a change-control field). ``suspect``/``baseline_id``
#: stay here — they are change-control state, not identity.
CHANGE_CONTROL_FIELDS: frozenset[str] = frozenset({"suspect", "baseline_id"})

#: Section order a bootstrapped definition materializes in (spec §5.2): the
#: SE cascade reads identity -> content -> classification -> justification ->
#: proof -> traceability -> change control. ``general`` is the documented
#: fallback bucket for anything the mapping above does not name and is sorted
#: after the canonical groups; a section name outside this list (an admin's own
#: section) keeps its first-appearance position behind them. GitHub #803: the
#: sections list used to materialize in **alphabetical** first-appearance order,
#: which put ``attribution``/``change_control`` before ``title``'s group.
SECTION_ORDER: tuple[str, ...] = (
    SEC_IDENTIFICATION,
    SEC_CONTENT,
    SEC_CLASSIFICATION,
    SEC_ATTRIBUTION,
    SEC_VERIFICATION,
    SEC_TRACEABILITY,
    SEC_CHANGE,
    # Issue #2330: project-management planning attributes (Termin, Aufwand,
    # Meilenstein, Budget, Sprint) get their own group after the SE sections.
    SEC_PLANNING,
    SEC_TYPE_SPECIFIC,
    "general",
)

_SECTION_INDEX: dict[str, int] = {name: index for index, name in enumerate(SECTION_ORDER)}


#: The only definition keys ``--relabel`` overwrites on an already-bootstrapped
#: attribute. Everything else an admin may have tuned through the attribute
#: editor — section, order, visible, audience, editable, locked, required,
#: options, kind, type, the whole attribute list, the sections list — is left
#: exactly as stored.
#:
#: Deliberately narrow: the mode exists to repair the #1090 label data gap on
#: instances that were bootstrapped before the German labels shipped, and
#: ``--reset`` (the previous, only remedy) achieves that by DISCARDING every
#: admin customization of the global rows. Labels are the one thing this mode
#: will overwrite, including a label an admin has since customised — that is the
#: point of the mode; every other property is preserved.
RELABEL_KEYS: tuple[str, ...] = ("label", "help_text")

#: The structural "field kind" properties of an attribute entry — what the
#: field *is*, as opposed to the admin-editable presentation metadata in
#: ``schema.CORE_EDITABLE_META_PROPERTIES``. ``--reconcile-field-kinds``
#: overwrites exactly these on an already-bootstrapped attribute; every other
#: property (``label``/``help_text``/``section``/``order``/``visible``/
#: ``required``/``editable``/``audience``/...) is carried over untouched. See
#: :func:`_apply_field_kind`.
FIELD_KIND_KEYS: tuple[str, ...] = (
    "kind",
    "type",
    "multiple",
    "allow_external",
    "widget_key",
    "fields",
)

#: Extra keys copied together with :data:`FIELD_KIND_KEYS` **only when the**
#: ``kind``/``type`` **actually changes**. They describe the value shape of the
#: (new) type: an ``enum``/``multi-enum`` needs a non-empty ``options`` list,
#: and ``validation`` rules follow the type, so both would be invalid or stale
#: on the old shape. When the type is unchanged they stay admin-owned — a
#: reconcile that does not retype a field therefore never reverts a custom
#: option list (``options`` is in ``CORE_EDITABLE_META_PROPERTIES``).
FIELD_KIND_TYPE_PAYLOAD_KEYS: tuple[str, ...] = ("options", "validation")


def _apply_field_kind(
    attribute: dict[str, Any], source: dict[str, Any]
) -> bool:
    """Copy *source*'s structural field kind onto *attribute* in place (#1112).

    Both dicts must be normalized attribute entries (``schema.normalize_attribute``
    via ``stored_attributes`` / ``introspect_core_attributes``). Only the keys in
    :data:`FIELD_KIND_KEYS` are overwritten; when ``kind``/``type`` change, the
    old type's payload keys (:data:`FIELD_KIND_TYPE_PAYLOAD_KEYS`) are pulled
    along so the entry stays a valid, self-consistent definition.

    Returns:
        True when at least one value changed, False for a genuine no-op (the
        idempotency signal the caller reports).
    """
    kind_changed = (
        attribute.get("kind") != source.get("kind")
        or attribute.get("type") != source.get("type")
    )
    keys = FIELD_KIND_KEYS + (
        FIELD_KIND_TYPE_PAYLOAD_KEYS if kind_changed else ()
    )
    changed = False
    for key in keys:
        value = copy.deepcopy(source.get(key))
        if attribute.get(key) != value:
            attribute[key] = value
            changed = True
    return changed


def droppable_attribute_names(
    row: GlobalAttributeDefinition, introspected: list[dict[str, Any]]
) -> list[str]:
    """Names the stored definition has that the current introspection lacks.

    These are the attributes ``--reconcile-field-kinds`` *could* remove. They
    are **not** necessarily catalogue retirees: an admin-added global attribute
    (``attribute_definition_service.create_global``) is absent from the
    introspection in exactly the same way and cannot be told apart from a
    retired entry in the stored blob. That is why removal is gated behind the
    explicit ``--allow-attribute-removal`` opt-in and every name is previewed
    before any write (review F-1112-1). Read-only.
    """
    known = {a["name"] for a in introspected}
    return [a["name"] for a in stored_attributes(row.definition_json) if a["name"] not in known]


def section_order_index(section: str) -> int:
    """Sort key for a section name: canonical order, unknown names last."""
    return _SECTION_INDEX.get(section, len(SECTION_ORDER))

#: Model fields that are real, visible, serializer-declared columns (so they
#: must NOT be excluded like ``created_by_name``) but are declared
#: ``read_only=True`` on every serializer that exposes them (verified: all 8
#: ``uid = serializers.CharField(read_only=True, ...)`` declarations across
#: rest_api/serializers.py). ``uid`` is also listed in
#: ``_PROTECTED_PATCH_FIELDS`` (rest_api/mixins/workflow_transitions.py),
#: which rejects any PATCH containing it outright. Introspecting it as
#: ``editable=True`` (the loop's default) therefore produced a definition
#: that both the form renderer AND every ArtifactForm-driven save round-trip
#: (GET -> edit -> PATCH) sent straight back — a 400 on every single save.
#: Template bug: present in every bootstrapped item type, not just Risk.
#:
#: Gap #4a finding: `ChangeRequest.requestor_id` is real and serializer-
#: declared, but `ChangeRequestSerializer.requestor_id` is
#: `read_only=True` — same landmine class as `uid` above (introspected as
#: `editable=True`, every PATCH round-trip 400s).
#:
#: #424 (cluster 5): `TestCase.reviewed` is a real column, but it is the
#: in-content human-approval flag and the spec makes it write-once through the
#: dedicated review action only ("`reviewed` ist nicht Parameter — ausschließlich
#: über `mark_reviewed` änderbar"). `TestCaseSerializer.reviewed` is
#: `read_only=True` and `validate()` rejects a supplied value; introspecting it
#: as `editable=True` made the definition-driven ArtifactForm render a control
#: whose PATCH the serializer refuses. Keeping it editable would re-open the
#: silent-no-op class this set exists to close.
#:
#: ADR-005: `Requirement.level` joins the set for a *stronger* reason than the
#: others — it is not merely read-only on the serializer, it is **derived**:
#: `traceability.audit.hierarchy.recompute_requirement_levels` recomputes it from
#: the hierarchy on every hierarchy change, and `RequirementService` no longer
#: accepts a `level` parameter at all. Rendering an editable control for it would
#: offer the user a value the system is about to overwrite. Its `mandatory` flag
#: in the extended stage matrix had to go for the same reason — a derived field
#: cannot be *demanded* on a create (see `attribute_definitions/stage_matrix.py`,
#: `MATRIX_OVERRIDES["Requirement"]["level"]`).
#:
#: #424 (cluster 5) review finding M-A: `TestCase.origin` has the same
#: write-once shape. The spec makes it immutable after creation
#: ("`origin` ist nach dem Anlegen immutable", §4.3/§4.4) and the client
#: vocabulary is `{manual, ai_generated}` only (`unknown` is system/migration
#: state). `TestCaseSerializer.origin` is declared writable (it must be, for
#: create), but `TestCaseSerializer.validate()` rejects it on every update —
#: including PATCH — so an `editable=True` introspection rendered an edit
#: control whose save could never round-trip. Marking it `editable=False` here
#: is deliberately safe for the create path: `editable` is only enforced as a
#: rejection in the UPDATE branch of
#: `attribute_definitions.field_validation.validate_values`
#: (`if not is_create and attribute["editable"] is False`, field_validation.py
#: :369), so a create payload may still carry `origin`. The definition thus
#: stays complete (origin is still declared, still validated) while the form
#: renderer omits it from the editable surface, closing the silent-discard
#: class this set exists to close.
READ_ONLY_MODEL_FIELDS: frozenset[str] = frozenset(
    {
        "uid",
        "requestor_id",
        "reviewed",
        "origin",
        # P2: the tier ladder key. Derived by ``tier_compute`` (single writer)
        # from the allocation/hierarchy and read-only on the serializer, exactly
        # like ``level`` below; a definition-driven form control would render a
        # value the PATCH drops.
        "tier_key",
        # ADR-028 D11: the tier pinned at release. Only the release path writes
        # it and the baseline reads it; a definition-driven form control would
        # render a value the PATCH drops.
        "released_tier_key",
        # Phase G / #1374 S3: written by import/adopt/confirm only; a
        # definition-driven form control would render values PATCH drops.
        "owner_mode",
        "source_path",
        "source_sha256",
        "projection_mode",
        "projected_sha256",
        "projected_version",
        # P2: why a requirement is (not) allocated. The allocation service is
        # the only writer of "allocated" — a generic create/PATCH carrying it
        # answers a deliberate 400 ("Use the allocation endpoint to mark a
        # requirement allocated."), so the attribute is service-owned and not an
        # editable form field (the "set as not allocatable" path stays a create
        # payload, which ``editable=False`` does not gate).
        "allocation_intent",
        "level",
        # #1289: the provenance marker of the derived `level`. Read-only on the
        # serializer; a manual override rides the separate `level_override`
        # write field, never this one.
        "level_source",
        # #1288: the structured acceptance criteria are written through the
        # dedicated single-criterion endpoint / MCP tools, not the generic
        # ArtifactForm payload, so the introspected attribute is read-only.
        "acceptance_criteria_items",
    }
)

#: Curated widget attributes (spec section 6.3). ``fields[]`` names the core
#: attributes the widget renders; the form renderer skips those individually so
#: they are not drawn twice.
WIDGET_ATTRIBUTES: dict[str, tuple[dict[str, Any], ...]] = {
    "Risk": (
        {
            "name": "risk_matrix",
            "kind": "core",
            "type": "widget",
            "widget_key": "risk_matrix_rpz",
            "fields": ["probability", "impact", "detection"],
            "section": SEC_CLASSIFICATION,
            "order": 10,
            "label": {"de": "Risikomatrix", "en": "Risk matrix"},
        },
    ),
    "Adr": (
        {
            "name": "decision_record",
            "kind": "core",
            "type": "widget",
            "widget_key": "markdown_tab_group",
            "fields": ["description", "context", "consequences"],
            "section": SEC_CONTENT,
            "order": 10,
            "label": {"de": "Entscheidung", "en": "Decision"},
        },
    ),
    "TestCase": (
        {
            "name": "steps",
            "kind": "core",
            "type": "widget",
            "widget_key": "steps_editor",
            "fields": ["steps_data"],
            "section": SEC_CONTENT,
            "order": 20,
            "label": {"de": "Testschritte", "en": "Test steps"},
        },
    ),
    "Issue": (
        {
            # Task 20 review finding F-1: `Issue.tags` is a JSONField, so
            # `_attribute_type` returns None for it (no basic renderer) and it
            # was silently dropped from the introspected definition entirely —
            # never editable in the migrated ArtifactForm. Registering it as a
            # widget (same class fix as `steps`/`steps_editor` above) keeps the
            # raw `tags` column in the definition (still validated/patchable)
            # while binding an actual editor to it. `name` deliberately differs
            # from `tags` (the bound field) so the two entries do not collide
            # under `stored_attributes`' duplicate-name check.
            "name": "tag_list",
            "kind": "core",
            "type": "widget",
            "widget_key": "tag_input",
            "fields": ["tags"],
            "section": "general",
            "order": 30,
            "label": {"de": "Tags", "en": "Tags"},
        },
    ),
    "ArchitectureElement": (
        {
            # Task 24 finding: the deleted hand-written `ArchitectureForm`
            # edited `description` through `<MarkdownPreview>` (edit/preview
            # toggle). A bare `description` attribute renders through the
            # generic `textarea` field type, which has no such toggle — a
            # parity regression under this migration's own documented policy
            # ("the migration unifies upward... it never cuts one",
            # ArtifactForm.tsx). `markdown_tab_group` already supports a
            # single bound field (`WIDGET_FIELD_CONTRACTS`: any non-empty
            # `fields` list renders, one tab per field), the same widget Adr's
            # `decision_record` uses for three fields — reused here for one,
            # no new widget component needed. `name` deliberately differs
            # from `description` (the bound field) so the two entries do not
            # collide under `stored_attributes`' duplicate-name check, same
            # convention as Issue's `tag_list`/`tags` above.
            "name": "description_editor",
            "kind": "core",
            "type": "widget",
            "widget_key": "markdown_tab_group",
            "fields": ["description"],
            "section": SEC_CONTENT,
            "order": 2,
            "label": {"de": "Beschreibung", "en": "Description"},
        },
    ),
    "Requirement": (
        {
            # Task 25 finding, same parity regression as ArchitectureElement's
            # `description_editor` above (Task 24): the deleted hand-written
            # `RequirementForm` edited `description` through
            # `<MarkdownPreview>` (edit/preview toggle). A bare `description`
            # attribute renders through the generic `textarea` field type,
            # which has no such toggle. Reuses the same single-field
            # `markdown_tab_group` binding, no new widget component needed.
            "name": "description_editor",
            "kind": "core",
            "type": "widget",
            "widget_key": "markdown_tab_group",
            "fields": ["description"],
            "section": SEC_CONTENT,
            "order": 2,
            "label": {"de": "Beschreibung", "en": "Description"},
        },
    ),
}

#: Model fields whose introspected name would not match the actual wire
#: contract, so the attribute is served under a different name than the
#: Django column. Maps ``item_type -> {model_field: attribute_name}``.
#: Two distinct reasons feed this map:
#:   - a widget consumes the raw column under its own name (TestCase.steps
#:     <-> the ``steps`` widget);
#:   - the REST serializer names the field differently than the model column
#:     (Task 19 finding: ``Risk.owner_user`` is a ``ForeignKey`` — Django names
#:     it ``owner_user`` — but ``RiskSerializer`` only declares
#:     ``owner_user_id``/``owner_user_display``, DRF's own convention for a
#:     FK's raw id. An unaliased ``owner_user`` attribute rendered a working
#:     User picker whose every assignment silently no-op'd on save (unknown
#:     top-level key, dropped both by ``field_validation.py`` and by the
#:     serializer) while always reading back empty. Proven live via
#:     ``introspect_core_attributes("Risk", "standard")`` against the real
#:     model/serializer pair.
#   - Task 24 finding: same class as `Risk.owner_user` above.
#     `ArchitectureElement.parent` is a self-referential `ForeignKey` — Django
#     names the field `parent`, but `ArchitectureElementSerializer` only
#     declares `parent_id` (DRF's own convention for a FK's raw id, matching
#     `_arch_to_dict`'s response shape and `architectureApi.update`'s payload
#     shape). An unaliased `parent` attribute rendered a working reference
#     picker whose every reparent silently no-op'd on save (unknown top-level
#     key, dropped by both `field_validation.py` and the serializer).
#   - Task 22 finding: `TestCase.steps` is the odd one out in this map — it is
#     a `JSONField`, so `_attribute_type` returns `None` for it regardless of
#     aliasing, and `introspect_core_attributes` now unconditionally drops any
#     column it cannot render (see the loop below). The `steps -> steps_data`
#     entry therefore no longer changes what gets emitted for the *raw*
#     column (nothing does, aliased or not) — it is kept purely as
#     documentation of the internal-only key (`steps_data`) that the
#     `steps_editor` widget's own `fields` entry, `StepsEditor.tsx` and
#     `TestCaseArtifactForm.tsx`'s `STEPS_WIRE_FIELD`/`STEPS_FORM_FIELD`
#     translation all agree on. `steps_data` is NOT a real column or
#     serializer field on `TestCase` (`TestCaseSerializer` declares `steps`,
#     matching the model) — do not "fix" this by making it one; the wire
#     translation belongs in the frontend adapter, same as Risk's
#     `owner_user_id` alias or Issue's `tag_list`/`tags` split.
# ``WIDGET_FIELD_ALIASES`` is imported above from
# ``attribute_definitions.field_aliases`` (shared with the reaction rules).


def synthetic_status_attribute() -> dict[str, Any]:
    """The one systemobligatory attribute every type carries (spec section 3.1).

    ``options`` is empty on purpose: the reachable states come from the
    workflow definition for ``(workspace, item_type)``, which is their single
    source of truth. The renderer fills the select from there.
    """
    return normalize_attribute(
        {
            "name": "status",
            "kind": "core",
            "type": "enum",
            "options": [
                {"value": "__workflow__", "label_de": "Workflow", "label_en": "Workflow"}
            ],
            "required": True,
            "visible": True,
            "locked": True,
            "editable": "workflow",
            # Matrix section 0: ``status`` is grouped with the classification
            # attributes, not in the ``general`` catch-all (#803).
            "section": SEC_CLASSIFICATION,
            "order": -100,
            "label": {"de": "Status", "en": "Status"},
            "export": True,
        }
    )


#: Artifact-level system attributes every item type inherits (spec section 3).
#:
#: ``introspect_core_attributes`` walks the *per-type* model (Requirement, Adr,
#: ...), which by construction has no column for a field that lives on
#: ``pl_artifact``. This constant is the ``ARTIFACT_LEVEL_CORE_ATTRIBUTES``
#: source the spec calls for; ``introspect_core_attributes`` merges it into
#: every item type's result (see there).
#:
#: ``id`` is the synthetic identity attribute: ``editable="system"`` (spec
#: section 6 — server-owned, never a payload field), ``locked`` and
#: ``visible=False`` (spec section 5: hidden by default, revealed/copied on
#: demand). Its generic display properties are configured right here
#: (spec section 5: ``reveal="click"`` / ``copyable=True`` / ``mask="short"``).
#: It is deliberately NOT introspected from the model PK: the model PK
#: is in ``EXCLUDED_MODEL_FIELDS`` precisely so the synthetic definition is the
#: single source of that attribute.
#:
#: ``owner``/``reporter``/``priority`` are the Artifact columns added in WS2
#: (#936). They are seeded ``visible=False`` and ``editable=False`` by default
#: for this workstream: the columns exist and are the right carrier, but a
#: transport only reads/writes them where it has been wired. A visible-but-
#: unwritable attribute would make the contract matrix (#934 WS0) demand a W/R
#: round-trip no transport can satisfy, and an editable one would render a
#: control whose PATCH is silently dropped.
#:
#: ``SYSTEM_FIELDS_ENABLED_ITEM_TYPES`` is the explicit transport rollout gate:
#: the three fields are flipped to ``editable=True`` **only** for the item types
#: whose REST and MCP transports carry them today. That is what keeps the
#: contract ratchet green while the remaining types are wired one wave at a
#: time (see the WS2 plan / issue #936).
#:
#: ``visible`` has a second, orthogonal gate since WS6 (#939): the matrix's
#: cross-cutting section 0 makes ``owner``/``reporter``/``priority`` hidden at
#: stage 1 (``-``) and visible from stage 2 (``o``/``P``), so for an enabled type
#: they are shown on standard/extended only. ``owner``/``reporter`` are the
#: ``actor`` type (spec section 4), single-valued and internal-only by default;
#: ``priority`` stays the enum with the ``low|medium|high|critical`` default
#: scale. Their stage-readiness rides on ``stage_mandatory`` (owner at stage 3,
#: priority at stages 2–3).
#:
#: WS2 part B2 (#936) wired the remaining transport paths, so the canonical
#: set now lives in ``attribute_definitions.schema`` (Django-free, importable
#: by the MCP helpers that mirror it) and is imported above. WS7 (#940) added
#: ``Risk``: its legacy free-text ``owner`` column was renamed to ``owner_name``
#: (same DB column), so the Artifact-level ``owner`` FK is no longer shadowed
#: and the introspected legacy column (see ``PER_ITEM_TYPE_EXCLUDED_FIELDS``)
#: no longer collides with it.

#: The names that the rollout gate above may flip.
_GATED_SYSTEM_FIELD_NAMES: frozenset[str] = frozenset(
    {"owner", "reporter", "priority"}
)

ARTIFACT_LEVEL_CORE_ATTRIBUTES: tuple[dict[str, Any], ...] = (
    {
        "name": "id",
        "kind": "core",
        "type": "text",
        "editable": "system",
        "locked": True,
        "visible": False,
        # Spec section 5: the id system field is the first consumer of the
        # generic display properties — hidden by default, revealed on click,
        # copy-to-clipboard enabled, and rendered as an 8-character short label
        # while ``copyable`` copies the full UUID (the ``mask`` contract).
        "reveal": "click",
        "copyable": True,
        "mask": "short",
        "required": False,
        "section": SEC_IDENTIFICATION,
        "order": -300,
        "label": {"de": "ID", "en": "ID"},
    },
    {
        "name": "owner",
        "kind": "core",
        "type": "actor",
        "multiple": False,
        "allow_external": False,
        "editable": False,
        "visible": False,
        "required": False,
        "section": SEC_ATTRIBUTION,
        "order": -290,
        "label": {"de": "Owner", "en": "Owner"},
    },
    {
        "name": "reporter",
        "kind": "core",
        "type": "actor",
        "multiple": False,
        "allow_external": False,
        "editable": False,
        "visible": False,
        "required": False,
        "section": SEC_ATTRIBUTION,
        "order": -280,
        "label": {"de": "Reporter", "en": "Reporter"},
    },
    {
        "name": "priority",
        "kind": "core",
        "type": "enum",
        "options": [
            {"value": "low", "label_de": "Niedrig", "label_en": "Low"},
            {"value": "medium", "label_de": "Mittel", "label_en": "Medium"},
            {"value": "high", "label_de": "Hoch", "label_en": "High"},
            {"value": "critical", "label_de": "Kritisch", "label_en": "Critical"},
        ],
        "editable": False,
        "visible": False,
        "required": False,
        "section": SEC_CLASSIFICATION,
        "order": -300,
        "label": {"de": "Priorität", "en": "Priority"},
    },
)


def _resolve_model(item_type: str) -> type[models.Model]:
    for app_label, model_name in MODEL_LOCATIONS[item_type]:
        try:
            return apps.get_model(app_label, model_name)
        except LookupError:
            continue
    raise CommandError(
        f"Could not resolve a model for item type {item_type!r}; "
        f"tried {MODEL_LOCATIONS[item_type]}"
    )


#: Attribute types that render as a free-text control and can therefore honour
#: a character bound. ``enum`` is bounded by its options, ``date``/``number`` by
#: their format/range, and ``reference``/``user`` by an id — a ``length`` rule on
#: any of those would describe the wire id, not what the user types.
_LENGTH_BOUNDED_ATTRIBUTE_TYPES: frozenset[str] = frozenset({"text", "textarea"})


def _attribute_type(field: models.Field) -> str | None:
    """Map a Django field onto an attribute ``type``, or None to skip it."""
    if getattr(field, "choices", None):
        return "enum"
    if isinstance(field, models.BooleanField):
        return "boolean"
    if isinstance(field, (models.DateField, models.DateTimeField)):
        return "date"
    if isinstance(
        field, (models.IntegerField, models.FloatField, models.DecimalField)
    ):
        return "number"
    if isinstance(field, models.TextField):
        return "textarea"
    if isinstance(field, (models.CharField, models.SlugField, models.EmailField)):
        return "text"
    if isinstance(field, (models.ForeignKey, models.OneToOneField)):
        related = field.related_model
        if related is not None and related.__name__ == "User":
            return "user"
        return "reference"
    if isinstance(field, models.UUIDField):
        return "reference"
    # JSONField and everything else has no basic renderer; a special case must
    # be registered as a widget in WIDGET_ATTRIBUTES instead.
    return None


def _length_validation(
    field: models.Field, attribute_type: str | None
) -> dict[str, int]:
    """The column's own ``max_length``, as an Attribute-v3 ``validation`` block.

    GitHub #1392 (root cause): the built-in definitions published **no**
    ``validation`` rule for any item type, so all 43 text fields in the 12
    create dialogs rendered an unbounded control for a column the server
    rejects — ``Adr.title`` at 200, ``Risk.title`` at 255, ``TestCase.title``
    at 500 characters. The renderer was never the gap: ``TextField``/
    ``TextArea`` have mirrored ``attribute.validation.length`` onto the
    control's ``maxLength`` (and the #1282 counter) since they shipped, and
    ``attribute_definitions.field_validation`` enforces the same key.

    Strictly ADDITIVE and verbatim: the number is the model column's own
    ``max_length`` — the same boundary each serializer mirrors — never a
    literal invented here. A ``TextField`` carries no ``max_length``, so it
    yields ``{}`` and stays unbounded exactly as the server treats it; a
    non-text attribute (enum/date/reference) is bounded by its options or
    format, not by a character count.

    No migration: this is preset/seed DATA regenerated by
    ``bootstrap_attribute_definitions``; the stored ``ad_global_definition``
    rows are re-materialised from it.
    """
    if attribute_type not in _LENGTH_BOUNDED_ATTRIBUTE_TYPES:
        return {}
    max_length = getattr(field, "max_length", None)
    if not isinstance(max_length, int) or max_length <= 0:
        return {}
    return {"length": max_length}


def _options_from_choices(field: models.Field) -> list[dict[str, str]]:
    return [
        {"value": str(value), "label_de": str(label), "label_en": str(label)}
        for value, label in (field.choices or [])
    ]


def _section_for(name: str) -> str:
    """The canonical SE section for a model-backed core attribute (GitHub #803).

    One shared name -> group mapping for every item type (the "Gruppe" column
    of ``docs/se/attribut/attribut-matrix-3-stufen.md``), not per-entity markup:
    the renderer already groups by the definition's ``section``, so fixing the
    mapping here groups every artifact form at once. Unmapped names keep the
    documented ``general`` fallback.
    """
    if name in IDENTIFICATION_FIELDS:
        return SEC_IDENTIFICATION
    if name in CONTENT_FIELDS:
        return SEC_CONTENT
    if name in CLASSIFICATION_FIELDS:
        return SEC_CLASSIFICATION
    if name in ATTRIBUTION_FIELDS:
        return SEC_ATTRIBUTION
    if name in VERIFICATION_FIELDS:
        return SEC_VERIFICATION
    if name in CHANGE_CONTROL_FIELDS:
        return SEC_CHANGE
    return "general"


#: Matrix metadata a core attribute absorbs when the matrix also declares it.
_STAGE_MERGE_KEYS: tuple[str, ...] = (
    "section",
    "order",
    "label",
    "help_text",
    "options",
    "audience",
    "visible",
    "editable",
    "stage_mandatory",
    "ai_elicit",
)


def _merge_stage_attributes(
    attributes: list[dict[str, Any]], stage_entries: list[dict[str, Any]]
) -> None:
    """Append the matrix's new attributes, merging any a model field owns.

    Issue #871/#583: a matrix-declared attribute can now also be a real model
    column (``Requirement.rationale``/``source``). Appending it verbatim produced
    a duplicate-name definition that failed validation. Instead the model-walk
    entry keeps its identity (kind/type — so the value lands in the column, not
    in ``custom_fields``) and absorbs the matrix's staged metadata
    (section/help/label/visibility/stage flags), so the form keeps the SE
    section and the stage gating without a second, competing editor.
    """
    by_name = {attribute["name"]: attribute for attribute in attributes}
    for entry in stage_entries:
        current = by_name.get(entry["name"])
        if current is None:
            attributes.append(entry)
            by_name[entry["name"]] = entry
            continue
        for key in _STAGE_MERGE_KEYS:
            if key in entry:
                current[key] = entry[key]


def introspect_core_attributes(item_type: str, preset: str) -> list[dict[str, Any]]:
    """Return the normalized core attribute list for ``(item_type, preset)``.

    ``required`` comes from ``blank=False``/``has_default()`` on the model, and
    from nothing else: it is a **create-payload** contract ("the client must
    send this, the server cannot fill it in"), enforced by
    ``field_validation.validate_values`` at create time.

    Preset ``mandatory_fields`` are deliberately NOT folded in here, even
    though ``presets/registry.py``'s field docstring reads "required when
    creating a Requirement". That docstring describes an intent that was never
    implemented as a create gate: ``workflow/precondition_rules.py`` records
    that ``mandatory_fields`` "had zero consumers" and then implements it as
    **rule 5**, an *approval-transition* gate ("the moment an artifact is
    declared baseline-ready ... rather than at create time"). That is the one
    shipped meaning of the policy, and it is the right one — the whole stack
    is draft-first about these columns: ``Requirement.acceptance_criteria`` is
    ``blank=True, default=""`` on the model, ``allow_blank=True, default=""``
    on the serializer, ``= ""`` on ``RequirementService.create_requirement``,
    and ``params.get("acceptance_criteria", "")`` on the MCP create tool.

    Folding the policy in here anyway (Task 11) turned an approval gate into a
    create gate and 400'd every minimal Requirement create — the UI quick-create
    dialog, the MCP tool and ~15 E2E specs — with "acceptance_criteria: is
    required". Rule 5 still enforces the same policy at the moment SE practice
    actually cares about, so nothing is lost by not duplicating it here.
    Regression net: ``rest_api/tests/test_bootstrapped_definition_allows_creates``.

    ``required`` stays preset-invariant (it is the model's create contract).
    The *staged* part of the definition — per-stage ``visible``/``audience``
    plus the matrix's new extended attributes and its ``stage_mandatory``
    readiness flag — is layered on afterwards from
    :mod:`attribute_definitions.stage_matrix` (Epic #934 WS6, #939), so the
    ``(item_type, preset)`` key now genuinely selects the rigor stage.
    """
    model = _resolve_model(item_type)
    aliases = WIDGET_FIELD_ALIASES.get(item_type, {})

    attributes: list[dict[str, Any]] = [synthetic_status_attribute()]
    order = 0
    for field in model._meta.get_fields():
        if not isinstance(field, models.Field) or field.auto_created:
            continue
        if field.name in EXCLUDED_MODEL_FIELDS:
            continue
        if field.name in PER_ITEM_TYPE_EXCLUDED_FIELDS.get(item_type, frozenset()):
            continue
        attribute_type = _attribute_type(field)
        name = aliases.get(field.name, field.name)
        if attribute_type is None:
            # Task 22 finding: a JSONField-backed column with no basic
            # renderer used to be kept as a bare `textarea` fallback
            # whenever a widget's `fields` list already claimed it (steps,
            # tags) — that produced a SECOND, competing editor bound to the
            # exact same key as the widget's own entry (added below). For
            # `TestCase.steps` it was worse: the fallback surfaced under the
            # alias name (`steps_data`), which is not a real column or
            # serializer field on TestCase at all — nothing on the backend
            # accepts a `steps_data` PATCH, so that phantom attribute was
            # both a duplicate editor AND unpatchable. A column nothing
            # renders is simply dropped; the widget attribute added below is
            # the sole representation once something does claim it.
            continue
        order += 1
        attributes.append(
            normalize_attribute(
                {
                    "name": name,
                    "kind": "core",
                    "type": attribute_type,
                    "options": _options_from_choices(field) if attribute_type == "enum" else [],
                    # A column with a model default is fillable without the
                    # client naming it, so `blank=False` alone does not make it
                    # a REQUIRED payload field — it only means "must not end up
                    # empty in the DB", which the default already guarantees.
                    # This matters since Task 11 turned the definition into an
                    # enforced create gate: without `has_default()` the
                    # bootstrapped definition demanded `Risk.probability`,
                    # `Issue.category`, `Requirement.type` etc. in every create
                    # payload — fields whose service defaults exist precisely
                    # so a client can omit them — and 400'd every existing
                    # client. Proven by
                    # rest_api/tests/test_bootstrapped_definition_allows_creates.py.
                    "required": not field.blank and not field.has_default(),
                    # GitHub #1392: publish the column's OWN length bound, so a
                    # create dialog can set `maxlength` instead of letting the
                    # user type past the server boundary and collect a 400.
                    # Strictly additive data — see `_length_validation`.
                    "validation": _length_validation(field, attribute_type),
                    "visible": True,
                    "editable": name not in READ_ONLY_MODEL_FIELDS,
                    "section": _section_for(name),
                    "order": order,
                    # #1090: this used to be ``{"de": name, "en": name}`` — the
                    # raw field name in BOTH locales, which made a German
                    # workspace render "level"/"title"/"description"/"uid" as
                    # labels and structurally unreachable the UI's "no label in
                    # this language" error path. The German term per field name
                    # lives in ``stage_matrix.CORE_ATTRIBUTE_LABELS_DE``;
                    # ``en`` deliberately stays the field name.
                    "label": resolve_core_label(name),
                    "ai_elicit": name in SHARED_AI_ELICIT_FIELDS
                    or (
                        name in PER_ITEM_TYPE_AI_ELICIT_FIELDS.get(item_type, frozenset())
                        and PRESET_STAGE[preset] >= ai_elicit_min_stage(item_type, name)
                    ),
                    "export": True,
                }
            )
        )

    for entry in WIDGET_ATTRIBUTES.get(item_type, ()):
        attributes.append(normalize_attribute(dict(entry, export=False)))

    # Spec section 3: the Artifact-level system fields are inherited by every
    # item type and cannot come from the per-type model walk above. Merged here
    # so every `(item_type, preset)` definition carries them. The three
    # transport-backed fields are flipped visible/editable only for the item
    # types whose REST + MCP paths actually carry them (rollout gate above).
    stage = PRESET_STAGE[preset]
    system_fields_enabled = item_type in SYSTEM_FIELDS_ENABLED_ITEM_TYPES
    for entry in ARTIFACT_LEVEL_CORE_ATTRIBUTES:
        spec = dict(entry)
        name = spec["name"]
        if name in _GATED_SYSTEM_FIELD_NAMES:
            # Spec section 0 of the matrix: owner/reporter/priority become
            # visible from stage 2 (``o``) onwards; their transport rollout gate
            # (SYSTEM_FIELDS_ENABLED_ITEM_TYPES) still owns *whether* they may be
            # shown at all for this type.
            if system_fields_enabled:
                spec["visible"] = stage >= 2
                spec["editable"] = True
            if name == "owner":
                spec["stage_mandatory"] = (
                    system_fields_enabled and stage in OWNER_MANDATORY_STAGES
                )
            elif name == "priority":
                spec["stage_mandatory"] = (
                    system_fields_enabled and stage in PRIORITY_MANDATORY_STAGES
                )
            else:  # reporter: visible from stage 2, never stage-mandatory
                spec["stage_mandatory"] = False
        attributes.append(normalize_attribute(spec))

    # Epic #934 WS6 (#939): layer the declarative 3-stage matrix on top of the
    # introspection result — per-stage visibility/audience for existing
    # attributes, plus the matrix's new extended attributes.
    apply_stage_overrides(item_type, preset, attributes)
    _merge_stage_attributes(attributes, build_stage_attributes(item_type, preset))

    # #272/Plan B B1-T1: ``PER_ITEM_TYPE_AI_ELICIT_FIELDS`` declares the
    # attributes the interview asks for, but the merge above can overwrite the
    # flag: ``Requirement.rationale`` is BOTH a model column and a
    # ``MATRIX_ATTRIBUTES`` row, and that row's ``ai_elicit`` default (False)
    # won the merge -- the constant silently had no effect on the one field it
    # most needed to cover. Re-assert it here, AFTER the merge, so the constant
    # stays authoritative -- bounded by ``AI_ELICIT_MIN_STAGE`` and, inside that
    # stage, by ``visible`` (a hidden attribute is not asked for).
    elicit_names = PER_ITEM_TYPE_AI_ELICIT_FIELDS.get(item_type, frozenset())
    for attribute in attributes:
        if attribute["name"] in elicit_names:
            attribute["ai_elicit"] = (
                stage >= ai_elicit_min_stage(item_type, attribute["name"])
                and bool(attribute.get("visible", True))
            )

    # NOTE: preset `mandatory_fields` are deliberately not applied here — see
    # this function's docstring. They are an approval-transition contract
    # (workflow.precondition_rules rule 5), not a create-payload contract, and
    # the matrix's own stage-requiredness rides on ``stage_mandatory`` (also
    # not a create gate, see attribute_definitions.stage_matrix).

    # GitHub #803: sorted by the canonical SE section order, not
    # alphabetically — ``materialize_sections`` (below, in ``handle``) derives
    # the section list from first appearance, so this sort is what makes the
    # stored definition render identity -> content -> classification -> ... .
    attributes.sort(
        key=lambda a: (section_order_index(a["section"]), a["order"], a["name"])
    )
    return attributes


def unmatched_mandatory_fields(item_type: str, preset: str) -> list[str]:
    """Legacy preset ``mandatory_fields`` entries with no consumer.

    GitHub #912: preset ``mandatory_fields`` is Requirement-only. For the other
    ten item types the mandatory set is each definition's own ``required`` flags
    (``attribute_definitions.mandatory_fields``), so resolving the
    Requirement-shaped names against them only ever produced false positives
    (the 22-line migrate warning of issue #912). This hygiene check is therefore
    scoped to Requirement, where the legacy list is still folded into the
    approval gate.

    GitHub #912 follow-up: matching the names against *attributes alone* was
    still wrong for Requirement. ``classification`` is the policy name for the
    ``type`` column, ``change_reason`` is satisfied by the transition request and
    ``traceability_target`` is the Extended lever for rule 7
    (``workflow.precondition_rules``) — none of them is an attribute, all three
    are enforced, and the migrate log called them "ignored". The check therefore
    delegates to :func:`workflow.precondition_rules.policy_fields_without_consumer`,
    which knows which policy names actually have a consumer; only the ones that
    do not are reported. For the built-in presets that is the empty set, so a
    clean migrate is silent — while a genuinely dead entry (a renamed field, a
    preset edit that forgot to follow) still warns.
    """
    if item_type != LEGACY_MANDATORY_FIELDS_ITEM_TYPE:
        return []

    # Lazy: keeps this management command importable without dragging the whole
    # workflow package (and its persistence imports) into `bootstrap` for the
    # common no-warning path.
    from workflow.precondition_rules import policy_fields_without_consumer

    attributes = introspect_core_attributes(item_type, preset)
    model = _resolve_model(item_type)
    return policy_fields_without_consumer(
        PresetRegistry().get_preset_config(preset).mandatory_fields,
        item_type=item_type,
        attribute_names={a["name"] for a in attributes},
        model_field_names={
            field.name
            for field in model._meta.get_fields()
            if isinstance(field, models.Field)
        },
    )


class Command(BaseCommand):
    help = (
        "Seed GlobalAttributeDefinition rows from Django model introspection. "
        "Idempotent: existing rows are left alone unless --relabel, "
        "--sync-new-fields or --reconcile-field-kinds."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--tenant",
            dest="tenant",
            default=None,
            help="Tenant UUID. Omit to bootstrap every tenant.",
        )
        parser.add_argument(
            "--sync-new-fields",
            action="store_true",
            dest="sync_new_fields",
            help=(
                "Append core attributes that exist on the model but not yet in "
                "the stored definition. Never modifies an existing entry."
            ),
        )
        parser.add_argument(
            "--backfill-length-validation",
            action="store_true",
            dest="backfill_length_validation",
            help=(
                "Publish `validation.length` (the model column's own "
                "max_length) on already-bootstrapped attributes that carry NO "
                "validation block at all (#1392). Strictly additive: an "
                "attribute with any stored validation rule is left untouched, "
                "as is every other property. Idempotent; never touches a "
                "customized workspace-level row; rejected together with "
                "--reset."
            ),
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            dest="reset",
            help=(
                "RECOVERY: overwrite existing definitions with freshly "
                "introspected defaults, discarding every admin customization of "
                "the global rows. The only way back from a bad initial payload "
                "— core/locked attributes cannot be repaired through the API."
            ),
        )
        parser.add_argument(
            "--relabel",
            action="store_true",
            dest="relabel",
            help=(
                "Repair labels/help texts on already-bootstrapped definitions "
                "(#1090: instances bootstrapped before the German core-attribute "
                "labels shipped still store the raw field name as label.de). "
                "Overwrites ONLY 'label' and 'help_text' and preserves every "
                "other admin customization; idempotent, and never touches a "
                "customized workspace-level row. Composes with "
                "--sync-new-fields; rejected together with --reset."
            ),
        )
        parser.add_argument(
            "--reconcile-field-kinds",
            action="store_true",
            dest="reconcile_field_kinds",
            help=(
                "Migrate the stored definition ENTRY of already-bootstrapped "
                "rows to the current catalogue (#1112): overwrite the "
                "structural field kind (kind/type and its type payload) of "
                "existing attributes. Attributes absent from the current "
                "introspection are only PREVIEWED, never deleted, unless "
                "--allow-attribute-removal is also passed — an admin-added "
                "global attribute is indistinguishable from a retired "
                "catalogue entry and is at risk once removal is authorized. "
                "This does not touch artifact values (that is #940/AWMS). "
                "Admin-editable presentation properties of surviving "
                "attributes are preserved; never touches a customized "
                "workspace-level row; idempotent. Rejected together with "
                "--reset."
            ),
        )
        parser.add_argument(
            "--allow-attribute-removal",
            action="store_true",
            dest="allow_attribute_removal",
            help=(
                "DANGEROUS and only valid with --reconcile-field-kinds: delete "
                "attributes that are absent from the current introspection and "
                "propagate the deletion to non-customized workspace rows. An "
                "admin-added global attribute is INDISTINGUISHABLE from a "
                "retired catalogue entry and is deleted too. Every name removed "
                "is printed first, and the write bypasses the audit path."
            ),
        )

    def handle(self, *args, **options) -> None:
        if options.get("relabel") and options.get("reset"):
            # Contradictory, and silently picking one would be a trap: --reset
            # already overwrites every label (it rewrites the whole definition
            # from the fresh introspection) while destroying the admin
            # customizations --relabel exists to preserve.
            raise CommandError(
                "--relabel cannot be combined with --reset: --reset rewrites the "
                "whole definition from a fresh introspection, which already "
                "carries the fixed labels, but discards every admin "
                "customization. Run --relabel alone to keep them."
            )
        if options.get("backfill_length_validation") and options.get("reset"):
            # Same trap as --relabel + --reset: --reset rewrites the whole
            # definition from the fresh introspection (validation blocks
            # included) but discards every admin customization.
            raise CommandError(
                "--backfill-length-validation cannot be combined with --reset: "
                "--reset already rewrites the whole definition from a fresh "
                "introspection (validation blocks included) but discards every "
                "admin customization. Run --backfill-length-validation alone to "
                "keep them."
            )
        if options.get("reconcile_field_kinds") and options.get("reset"):
            # Same trap as --relabel + --reset: --reset already rewrites the
            # whole definition from the fresh introspection (current field kinds
            # included) but throws the admin customizations away, so combining
            # the two is contradictory rather than merely redundant.
            raise CommandError(
                "--reconcile-field-kinds cannot be combined with --reset: "
                "--reset already rewrites the whole definition from a fresh "
                "introspection (current field kinds included) but discards "
                "every admin customization. Run --reconcile-field-kinds alone "
                "to migrate the field kinds while keeping them."
            )
        if options.get("allow_attribute_removal") and not options.get(
            "reconcile_field_kinds"
        ):
            # Removal is a property of the reconcile mode; a bare
            # --allow-attribute-removal would be a no-op that looks armed.
            raise CommandError(
                "--allow-attribute-removal requires --reconcile-field-kinds: "
                "removal only happens while reconciling a row against the "
                "current catalogue."
            )
        # A management command has no request/middleware around it, so
        # without explicitly arming both isolation layers the least-privilege
        # runtime role (reqogniloom_app) hits Postgres RLS: reads return
        # nothing and writes raise ProgrammingError ("new row violates
        # row-level security policy"). Same pattern as
        # application.management.commands.backfill_embeddings.
        from persistence.middleware import clear_request_tenant, set_request_tenant

        store = GlobalAttributeDefinitionStore()
        tenant_ids = (
            [options["tenant"]]
            if options["tenant"]
            else list(Tenant.objects.values_list("id", flat=True))
        )
        created = updated = reset = relabelled = reconciled = backfilled = 0
        with transaction.atomic():
            for tenant_id in tenant_ids:
                set_request_tenant(tenant_id)
                try:
                    for item_type in BOOTSTRAP_ITEM_TYPES:
                        for preset in PRESETS:
                            attributes = introspect_core_attributes(item_type, preset)
                            # Epic #934 WS6 (#939): seed the matrix's ISO sections
                            # explicitly so discovery and the MCP
                            # `attribute_definition.update(sections)` contract have
                            # a non-empty section list from the first read.
                            sections = materialize_sections(attributes)
                            existing = store.get(tenant_id, item_type, preset)
                            if existing is None:
                                store.initialize(
                                    tenant_id, item_type, preset, attributes, sections
                                )
                                created += 1
                            elif options["reset"]:
                                # Ledger item (f): the recovery path out of a bad
                                # initial payload. store.update() cannot do this —
                                # its core/locked rules (correctly) make a bad seed
                                # permanent, so the escape hatch has to bypass them.
                                row, _propagated = store.reinitialize(
                                    tenant_id, item_type, preset, attributes, sections
                                )
                                for workspace_id in store.list_derived_workspace_ids(row):
                                    invalidate_workspace_caches(workspace_id)
                                reset += 1
                            else:
                                # #1392: legacy rows store no `validation`
                                # block at all, so their text fields render
                                # unbounded although the column is bounded.
                                # Opt-in (see `_backfill_length_validation`):
                                # the default path must stay write-free for
                                # existing rows, and a legacy-SHAPED row raises
                                # AttributeSchemaError under opt-in repair modes
                                # only — running this unconditionally would turn
                                # that into a failure of `migrate`'s
                                # post_migrate self-init.
                                if options["backfill_length_validation"] and (
                                    self._backfill_length_validation(
                                        store, existing, attributes
                                    )
                                ):
                                    backfilled += 1
                                # --relabel first: a row that predates a new model
                                # column has to be relabelled before a sync can
                                # append that column, otherwise the appended
                                # attribute would ship without its label.
                                if options["relabel"] and self._relabel(
                                    store, existing, attributes
                                ):
                                    relabelled += 1
                                # #1112: reconcile the field kinds before the
                                # additive sync, so one run converges the row.
                                # Removal is opt-in and always previewed
                                # (review F-1112-1).
                                if options["reconcile_field_kinds"]:
                                    droppable = droppable_attribute_names(
                                        existing, attributes
                                    )
                                    if droppable:
                                        self._report_droppable(
                                            item_type,
                                            preset,
                                            droppable,
                                            allow_removal=options[
                                                "allow_attribute_removal"
                                            ],
                                        )
                                    if self._append_missing(
                                        store,
                                        existing,
                                        attributes,
                                        reconcile=True,
                                        allow_removal=options[
                                            "allow_attribute_removal"
                                        ],
                                    ):
                                        reconciled += 1
                                if options["sync_new_fields"] and self._append_missing(
                                    store, existing, attributes
                                ):
                                    updated += 1
                finally:
                    clear_request_tenant()

        for item_type in BOOTSTRAP_ITEM_TYPES:
            for preset in PRESETS:
                unmatched = unmatched_mandatory_fields(item_type, preset)
                if unmatched:
                    # #912: this is the *only* remaining legitimate case — a
                    # policy name that neither an attribute, nor a model column
                    # alias, nor a request-/graph-level rule consumes. It is a
                    # configuration defect (the requirement it names is enforced
                    # nowhere), not routine noise, so it keeps warning.
                    self.stdout.write(
                        self.style.WARNING(
                            f"{item_type}/{preset}: preset mandatory_fields name "
                            f"{unmatched} has no consumer in the approval gate — "
                            "not enforced anywhere"
                        )
                    )

        self.stdout.write(
            self.style.SUCCESS(
                f"bootstrap_attribute_definitions: {created} created, "
                f"{updated} synced, {relabelled} relabelled, "
                f"{backfilled} backfilled, "
                f"{reconciled} reconciled, {reset} reset"
            )
        )

    @staticmethod
    def _relabel(
        store: GlobalAttributeDefinitionStore,
        row: GlobalAttributeDefinition,
        introspected: list[dict[str, Any]],
    ) -> bool:
        """Overwrite ONLY ``label``/``help_text`` on an existing row (#1090).

        The additive mode for instances that were bootstrapped before the German
        core-attribute labels shipped: their stored ``label.de`` is the raw field
        name, so a German workspace renders ``level``/``title``/``uid`` as labels
        and — because ``label.de`` is non-empty — the UI's "no label in this
        language" error path can never fire. ``--reset`` also fixes the data but
        documentedly DESTROYS every admin customization of the global rows, so
        it is the wrong tool for a label repair.

        Contract, all of it load-bearing:

        * **Labels only.** See :data:`RELABEL_KEYS`. Every other attribute
          property, the attribute list itself (admin-added attributes stay) and
          the ``sections`` list are carried over from the stored row untouched.
        * **Idempotent.** A row whose labels already match the fresh
          introspection is not written at all — no version bump, no propagation,
          no cache invalidation — so a second run is a genuine no-op rather than
          a rewrite that looks like a change.
        * **Order preserved.** ``stored_attributes`` re-runs the write-path
          validator, which sorts; the stored order is put back afterwards so a
          hand-arranged form layout is not reshuffled as a side effect of a label
          repair.
        * **Workspace rows.** Propagation runs through ``store._propagate()``,
          whose predicate is ``is_customized=False`` — so a customized
          workspace-level definition is never rewritten here either.

        Writes via a bare ``row.save()`` rather than ``store.update()``, for the
        same reason as :meth:`_append_missing`: ``update()`` runs
        ``validate_meta_only_change``, which rejects metadata changes on a locked
        core attribute — and most core attributes here are locked. The
        structural validation still runs, via ``stored_attributes``.

        Returns:
            True when the row was written, False when nothing changed.
        """
        stored_raw = row.definition_json if isinstance(row.definition_json, dict) else {}
        raw_attributes = stored_raw.get("attributes", [])
        original_order = [
            a.get("name") for a in raw_attributes if isinstance(a, dict)
        ]
        stored = stored_attributes(row.definition_json)
        fresh = {a["name"]: a for a in introspected}

        changed = False
        for attribute in stored:
            source = fresh.get(attribute["name"])
            if source is None:
                # An attribute the introspection does not produce (an admin's
                # own extended attribute, or a column since excluded) has no
                # authoritative label here — leave it alone rather than blanking
                # a perfectly good label.
                continue
            for key in RELABEL_KEYS:
                value = source.get(key)
                if value is None or attribute.get(key) == value:
                    continue
                attribute[key] = copy.deepcopy(value)
                changed = True

        if not changed:
            return False

        # Put the stored order back (see the docstring); a name that vanished
        # from the raw list keeps its normalized position at the end.
        position = {name: index for index, name in enumerate(original_order)}
        stored.sort(key=lambda a: position.get(a["name"], len(position)))
        # `dict(...)` rather than a fresh dict: the sections / section_flow keys
        # are preserved verbatim, which is the whole promise of this mode.
        row.definition_json = dict(stored_raw, attributes=stored)
        # Ledger binding (j), closed at Task 10: F("version") + 1 instead of a
        # read-modify-write, consistent with the other sites in this codebase.
        row.version = models.F("version") + 1
        row.save(update_fields=["definition_json", "version", "modified_at"])
        store._propagate(row)
        for workspace_id in store.list_derived_workspace_ids(row):
            invalidate_workspace_caches(workspace_id)
        return True

    @staticmethod
    def _backfill_length_validation(
        store: GlobalAttributeDefinitionStore,
        row: GlobalAttributeDefinition,
        introspected: list[dict[str, Any]],
    ) -> bool:
        """Publish ``validation.length`` on rows bootstrapped before #1392.

        The generation side (:func:`_length_validation`) only reaches rows that
        are seeded *now*: an instance bootstrapped before #1392 shipped keeps
        its stored attribute list verbatim, so its text fields still carry no
        ``validation`` block — and therefore no ``maxlength`` ever reaches the
        client. ``--reset`` would repair that data by discarding every admin
        customization, which is the wrong tool (same argument as ``--relabel``).

        Contract, all of it load-bearing:

        * **Additive only.** A stored attribute whose ``validation`` is empty
          gets the fresh block — which is the column's own ``max_length``, never
          a number invented here (see :func:`_length_validation`). An attribute
          that already has ANY validation rule is left untouched: that is an
          admin decision (``validation`` is editable meta), and a merge would
          silently add a rule the admin removed.
        * **Nothing else changes.** Labels, requiredness, options, order,
          sections and admin-added attributes are carried over verbatim.
        * **Idempotent.** A second run finds a non-empty ``validation`` on every
          attribute it wrote and performs no write at all — no version bump, no
          propagation, no cache invalidation.
        * **Workspace rows.** Propagation goes through ``store._propagate()``,
          whose predicate is ``is_customized=False``, so a customized
          workspace-level definition is never rewritten.

        Writes via a bare ``row.save()`` for the same reason as
        :meth:`_relabel`: ``store.update()`` runs ``validate_meta_only_change``,
        which rejects metadata changes on a locked core attribute.

        Opt-in on purpose. The default path stays write-free for existing rows
        (an operator diffing two bootstraps sees only real changes), and a
        legacy-SHAPED row — one predating a required attribute key — raises
        ``AttributeSchemaError`` here, which must not abort ``migrate``'s
        ``post_migrate`` self-init.

        Returns:
            True when the row was written, False when nothing changed.
        """
        stored_raw = row.definition_json if isinstance(row.definition_json, dict) else {}
        raw_attributes = stored_raw.get("attributes", [])
        original_order = [
            a.get("name") for a in raw_attributes if isinstance(a, dict)
        ]
        stored = stored_attributes(row.definition_json)
        fresh = {a["name"]: a for a in introspected}

        changed = False
        for attribute in stored:
            source = fresh.get(attribute["name"])
            if source is None:
                # An attribute the introspection does not produce has no
                # authoritative column limit — leave it alone.
                continue
            source_validation = source.get("validation") or {}
            if not source_validation:
                continue
            if attribute.get("validation"):
                # Admin-owned: never overwrite (and never merge into) a rule
                # set. `--reset` remains the documented escape hatch.
                continue
            attribute["validation"] = copy.deepcopy(source_validation)
            changed = True

        if not changed:
            return False

        # Put the stored order back (see `_relabel`): `stored_attributes` re-runs
        # the write-path validator, which sorts.
        position = {name: index for index, name in enumerate(original_order)}
        stored.sort(key=lambda a: position.get(a["name"], len(position)))
        row.definition_json = dict(stored_raw, attributes=stored)
        row.version = models.F("version") + 1
        row.save(update_fields=["definition_json", "version", "modified_at"])
        store._propagate(row)
        for workspace_id in store.list_derived_workspace_ids(row):
            invalidate_workspace_caches(workspace_id)
        return True

    def _report_droppable(
        self,
        item_type: str,
        preset: str,
        names: list[str],
        *,
        allow_removal: bool,
    ) -> None:
        """Preview the attributes a reconcile would drop (#1112 review F-1).

        The command writes through a bare ``row.save()`` and is not wired into
        the audit bus, so stdout is the only reporting channel it has. Printing
        the blast radius before the write is therefore mandatory: with
        ``--allow-attribute-removal`` the row write deletes the definition entry
        and propagates the deletion to every non-customized workspace copy, and
        an admin-added global attribute is indistinguishable from a retired
        catalogue entry.
        """
        for name in names:
            if allow_removal:
                self.stdout.write(
                    self.style.WARNING(
                        f"{item_type}/{preset}: removing attribute {name!r} — it "
                        "is absent from the current catalogue, so the definition "
                        "entry and every non-customized workspace copy are "
                        "deleted"
                    )
                )
            else:
                self.stdout.write(
                    self.style.WARNING(
                        f"{item_type}/{preset}: attribute {name!r} is absent from "
                        "the current catalogue — keeping it. Rerun with "
                        "--allow-attribute-removal to delete it (an admin-added "
                        "global attribute is indistinguishable from a retired "
                        "catalogue entry)."
                    )
                )

    @staticmethod
    def _append_missing(
        store: GlobalAttributeDefinitionStore,
        row: GlobalAttributeDefinition,
        introspected: list[dict[str, Any]],
        *,
        reconcile: bool = False,
        allow_removal: bool = False,
    ) -> bool:
        """Append attributes the stored definition lacks. Returns True on change.

        ``reconcile=True`` (:data:`--reconcile-field-kinds`) additionally brings
        already-seeded attributes up to the current catalogue (#1112): the
        structural field kind (see :data:`FIELD_KIND_KEYS`) of every attribute
        the introspection still produces is overwritten. This migrates the
        stored *definition entry* only — values already written to artifacts
        (e.g. a legacy ``origin_link`` value on a Requirement) are the AWMS
        value-migration territory of #940, not this command.

        Removal is deliberately NOT part of the reconcile default. An attribute
        absent from the current introspection is indistinguishable in the stored
        blob from an admin-added global ``kind="extended"`` attribute (created
        via ``attribute_definition_service.create_global``): both are simply not
        produced by the model/matrix walk. Silently dropping one would delete
        admin data and propagate the loss to every non-customized workspace row.
        ``allow_removal`` (operator flag ``--allow-attribute-removal``) must be
        passed explicitly to delete such names; the caller always prints a
        preview of them (``Command._report_droppable``) first.

        The default (``reconcile=False``) stays purely additive —
        ``--sync-new-fields`` keeps its "never modifies an existing entry"
        contract. Every surviving attribute keeps its admin-editable
        presentation properties (``CORE_EDITABLE_META_PROPERTIES``).

        Writes via a bare ``row.save()`` rather than ``store.update()``:
        ``update()`` runs ``validate_meta_only_change``, which correctly
        rejects adding a new *core* attribute "through the API" — that
        restriction targets admin edits, not this command's own
        introspection-driven sync. But ``update()`` is also the only place
        that calls ``_propagate()``, so bypassing it used to leave every
        non-customized workspace row permanently out of sync with the global
        default it mirrors (ledger binding (k), Task 6 review I-1). Calling
        ``store._propagate(row)`` directly after the save keeps the schema
        bypass (still needed) while closing the propagation gap.

        ``_propagate()`` itself bulk-``update()``s workspace rows, which
        bypasses ``save()``/signals and therefore the shared cache too —
        without the explicit ``invalidate_workspace_caches`` loop below, a
        warm worker keeps serving the pre-sync definition for every affected
        workspace until it restarts (Task 7 review I-2).
        """
        # Ledger item (e): normalize the STORED row before indexing ``a["name"]``
        # (and before re-sorting on ``a["section"]``/``a["order"]``). An older or
        # hand-edited row otherwise takes down the whole command with a bare
        # KeyError mid-transaction; now it raises AttributeSchemaError naming the
        # offending attribute, which the operator can act on.
        # #1112 review F-2: keep every unrelated top-level key of the stored
        # payload (e.g. ``section_flow``) — replace only the two lists this
        # method owns, mirroring ``_relabel``'s ``dict(stored_raw, ...)``.
        stored_raw = (
            row.definition_json if isinstance(row.definition_json, dict) else {}
        )
        stored = stored_attributes(row.definition_json)
        changed = False

        if reconcile:
            # #1112: migrate the structural field kind of every already-seeded
            # attribute to the current introspection. The additive diff below is
            # name-based only, so an attribute whose carrier changed (text ->
            # multi-enum/actor, extended -> core) would otherwise keep its stale
            # rendering forever. Admin-editable presentation metadata is
            # deliberately not touched; see :data:`FIELD_KIND_KEYS`.
            fresh = {a["name"]: a for a in introspected}
            for attribute in stored:
                source = fresh.get(attribute["name"])
                if source is None:
                    continue
                changed = _apply_field_kind(attribute, source) or changed
            # Removal is opt-in (see the docstring): an attribute absent from
            # introspection may be a retired catalogue entry OR an admin-added
            # global attribute, and the two are indistinguishable here. Without
            # ``allow_removal`` the name is kept; the caller previews it.
            if allow_removal:
                kept = [a for a in stored if a["name"] in fresh]
                if len(kept) != len(stored):
                    stored = kept
                    changed = True

        known = {a["name"] for a in stored}
        additions = [copy.deepcopy(a) for a in introspected if a["name"] not in known]
        if additions:
            stored.extend(additions)
            changed = True
        if not changed:
            return False
        stored.sort(key=lambda a: (section_order_index(a["section"]), a["order"], a["name"]))
        # Epic #934 WS6 (#939): keep the seeded ``sections`` list consistent with
        # the (possibly grown) attribute set. Existing sections keep their
        # admin-configured order/visibility/layout; a section a newly synced
        # attribute introduces is appended, never silently dropped.
        sections = stored_sections(row.definition_json)
        known_sections = {section["name"] for section in sections}
        for attribute in stored:
            if attribute["section"] not in known_sections:
                sections.append(
                    {
                        "name": attribute["section"],
                        "order": len(sections),
                        "visible": True,
                        "layout": "full",
                    }
                )
                known_sections.add(attribute["section"])
        row.definition_json = dict(stored_raw, attributes=stored, sections=sections)
        # Ledger binding (j), closed at Task 10: F("version") + 1 instead of a
        # read-modify-write, consistent with the other 3 sites in this
        # codebase (global_definition_store.py, workspace_definition_store.py
        # x2). No refresh_from_db here — unlike those 3 sites, nothing in this
        # function (or its caller) reads ``row.version`` again afterwards;
        # ``store._propagate(row)`` below only reads ``row.definition_json``
        # and ``row.id``/``row.tenant_id``/``row.preset``, none of which are
        # affected by the F() expression left on ``row.version`` in memory.
        row.version = models.F("version") + 1
        row.save(update_fields=["definition_json", "version", "modified_at"])
        store._propagate(row)
        for workspace_id in store.list_derived_workspace_ids(row):
            invalidate_workspace_caches(workspace_id)
        return True
