"""Declarative 3-stage attribute matrix (Epic #934 WS6, #939).

Single source of truth for the *staged* part of a bootstrapped attribute
definition, transcribed from ``docs/se/attribut/attribut-matrix-3-stufen.md``.
The bootstrap command (:mod:`attribute_definitions.management.commands.
bootstrap_attribute_definitions`) already derives every model-backed *core*
attribute from Django introspection. This module adds the two things the model
walk cannot know:

1. **New attributes** that have no dedicated model column yet and therefore
   live in ``Artifact.custom_fields`` (``kind="extended"``) — the ``**Neu**``
   rows of the matrix.
2. **Column-backed attributes** that the flat map structurally cannot hold
   (ADR-006): a value that is a **list** or a **reference to a person**. They
   arrive here as ``kind="core"`` entries (``_new(..., kind="core")``) because
   the bootstrap's model walk cannot introspect a ``ManyToManyField`` or a
   ``JSONField`` — see :func:`_new` and the ``stakeholder``/``deciders``/
   ``assignee`` rows for what each one is and why.
3. **Per-stage metadata** for the attributes that already exist: at which rigor
   stage an attribute becomes visible, whether it is required at that stage for
   approval/baseline readiness, and which ISO/SE section it belongs to.

Stages map 1:1 onto the rigor presets (spec section 13)::

    minimal  -> stage 1 (Basissatz)
    standard -> stage 2 (gehobene Stringenz)
    extended -> stage 3 (Full-SE)

``required`` vs ``stage_mandatory``
-----------------------------------
The attribute property ``required`` is, and stays, the **create-payload**
contract enforced by ``field_validation.validate_values`` ("the client must
send this; the server cannot fill it in"). The matrix's ``P`` (Pflicht) is a
different thing: "this must be filled in before the artifact may be approved /
declared baseline-ready". Enforcing that as a create gate was explicitly
rejected once already (see the bootstrap command's ``introspect_core_attributes``
docstring and migration ``0005_relax_requirement_create_required``): it 400s
every existing client, every quick-create dialog and every E2E flow.

The matrix's ``P`` is therefore carried by the additive ``stage_mandatory``
property. It is **seeded and discoverable but deliberately not yet consumed**
by ``attribute_definitions.mandatory_fields``: turning it into an approval gate
requires the WS7/AWMS value migration (#940) to first backfill the new fields on
existing artifacts, otherwise every already-approved artifact becomes
un-reapprovable overnight — the same grandfathering rule ``required`` obeys.
This deviation is documented in the WS6 report and covered by
``tests/test_stage_matrix.py``.

Carrier rule (spec section 2 / ADR-004)
---------------------------------------
Only attributes whose carrier is ``core``/``ext``/``system`` are seeded here.
``link`` rows (``allocated-to``, ``derives-from``, ``verifies``, ``affects`` …)
are ``TraceLink`` edges and are *not* definition attributes (spec section 14);
``entity`` rows (``Measure``, #393) have no table yet. Both are intentionally
absent and listed in the report as open points.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from attribute_definitions.schema import normalize_attribute

#: Preset tier -> stage number (spec section 13 / matrix header).
PRESET_STAGE: Mapping[str, int] = {
    "minimal": 1,
    "standard": 2,
    "extended": 3,
}

#: Section names reused across item types (matrix "Gruppe" column). Existing
#: core attributes keep their introspected section; only new attributes use
#: these richer ISO-oriented groups.
SEC_IDENTIFICATION = "identification"
SEC_CONTENT = "content"
SEC_CLASSIFICATION = "classification"
SEC_ATTRIBUTION = "attribution"
SEC_VERIFICATION = "verification"
SEC_TRACEABILITY = "traceability"
SEC_CHANGE = "change_control"
SEC_TYPE_SPECIFIC = "type_specific"
#: Project-management planning attributes (issue #2330): due date, effort,
#: milestone, budget, sprint. A section of its own because planning data is
#: neither classification nor change control, and grouping it keeps the SE
#: sections ("what the requirement IS") separate from "when/how much it costs".
SEC_PLANNING = "planning"


# ---------------------------------------------------------------------------
# German labels for the introspected **core** attributes (#1090)
# ---------------------------------------------------------------------------
#
# Why this registry lives here
# ---------------------------
# The bootstrapped catalog has two label sources. The *matrix* attributes
# (:data:`MATRIX_ATTRIBUTES`) and the hand-written widget/system tables carry
# their own ``label_de``/``label_en`` and have always been translated. The
# model-introspected **core** attributes did not: the bootstrap command used to
# emit ``{"de": name, "en": name}`` — the raw field name as *both* locales.
#
# That is a data bug, not a renderer bug, and it is invisible in English: a
# German workspace with ``language=de`` rendered ``level``, ``title``,
# ``description``, ``uid`` (and 61 further occurrences) as labels. Because
# ``label.de`` was non-empty, no fallback could ever fire — the "no label in the
# workspace language" error path the UI is supposed to surface was structurally
# unreachable for these attributes.
#
# The German terms are kept HERE, next to the matrix labels, on purpose: this is
# then the single place where a German term for an attribute is decided, so
# ``Begründung``/``Verifikationsmethode``/``Behandlungsstrategie`` cannot drift
# between the extended and the core half of the same catalog.
#
# Scope and non-goals
# -------------------
# * :data:`CORE_ATTRIBUTE_LABELS_DE` is **complete by construction**: every
#   introspected core attribute name must appear. ``tests/
#   test_attribute_label_i18n_1090.py`` asserts completeness against the live
#   introspection result, so a new model column fails the suite until it has a
#   decided German term. That is the rule; a per-attribute assertion list
#   would just be the same data twice.
# * ``label_en`` deliberately stays the bare field name. The English label is
#   not what this issue is about, and pinning it here would silently change
#   every English API response. It also keeps the enforcement rule crisp: for a
#   core attribute the English label *is* the field name, so "German label
#   differs from the English label" is exactly "German label is not a field-name
#   leak".
# * Enum **option** labels are NOT touched. Options are a separate carrier with
#   their own convention (``_opt`` above): a deliberately untranslated machine
#   value such as ``unit``/``integration``/``major`` keeps one spelling for both
#   locales, because those are stored values, not prose.
# * A handful of entries are German/English homographs on purpose. ``name ->
#   "Name"`` is a correct German label that merely differs from the identifier
#   by case, just as this module already ships ``Version``/``Version`` and
#   ``Timing``/``Timing`` for the matrix attributes. ``Make-or-Buy``,
#   ``MOSCOW-Priorität`` and ``Reviewer`` are established loanwords in German
#   SE practice (ISO 42010/26262 vocabulary) and are not mistranslated.
CORE_ATTRIBUTE_LABELS_DE: Mapping[str, str] = {
    # -- identification -----------------------------------------------------
    "title": "Titel",
    # The user-facing, stable business key of an artifact (REQ-L2-RF-025).
    # Not the technical surrogate key: that one is the artifact-level ``id``,
    # already labelled "ID".
    "uid": "System-ID",
    "name": "Name",
    "abbreviation": "Abkürzung",
    # -- content ------------------------------------------------------------
    "description": "Beschreibung",
    # Plan F F2-T7: Document's markdown content column.
    "body": "Inhalt",
    "semantic_description": "Semantische Beschreibung",
    "context": "Kontext",
    "decision": "Entscheidung",
    "consequences": "Konsequenzen",
    "definition": "Definition",
    "term": "Begriff",
    "acceptance_criteria": "Abnahmekriterien",
    # -- classification -----------------------------------------------------
    "category": "Kategorie",
    "type": "Typ",
    # Plan F F2-T7: Document.Kind (Spec/Plan/AuditReport/...).
    "kind": "Dokumentart",
    # Decomposition/hierarchy level. ``TestCase.test_level`` uses "Testebene",
    # so the bare hierarchy level stays "Ebene".
    "level": "Ebene",
    # #1289: provenance marker of the derived ``level`` — 'derived' (recomputed
    # from the hierarchy) or 'manual' (an explicit override via
    # ``level_override``). Read-only on every transport; "Ebenen-Herkunft" is
    # the composition of the ``level`` term above ("Ebene") and the existing
    # ``origin`` term ("Herkunft").
    "level_source": "Ebenen-Herkunft",
    # P2: the stable key of the workspace tier ladder entry a requirement
    # resolves to (the name-independent carrier behind ``level``). Derived by
    # ``tier_compute`` and read-only, so it is a displayed classification, not
    # an editor: "Stufen-Schlüssel" composes the ladder vocabulary the
    # WorkspaceSettings surface uses ("Stufe") with the key carrier.
    "tier_key": "Stufen-Schlüssel",
    # ADR-028 D11: the tier the item had at release. Composed from the ladder
    # vocabulary above and the release term; read-only like ``tier_key``.
    "released_tier_key": "Stufen-Schlüssel bei Freigabe",
    # Phase G / #1374 S3: Document dual-source and projection fields.
    "owner_mode": "Quell-Eigentum",
    "source_path": "Quelldatei",
    "source_sha256": "Quell-Prüfsumme",
    "projection_mode": "Projektionsmodus",
    "projected_sha256": "Projektions-Prüfsumme",
    "projected_version": "Projektions-Version",
    # P2: why a requirement is (not) allocated — allocated | not_allocatable |
    # unassigned. Only the allocation service writes "allocated"; the generic
    # create/PATCH rejects it by design. "Zuordnungsabsicht" is the intent
    # behind an allocation, deliberately distinct from the allocation state
    # itself (``allocated`` is not a Requirement column).
    "allocation_intent": "Zuordnungsabsicht",
    "complexity_fibonacci": "Komplexität (Fibonacci)",
    "criticality": "Kritikalität",
    "difficulty": "Schwierigkeit",
    "severity": "Schweregrad",
    "probability": "Wahrscheinlichkeit",
    "impact": "Auswirkung",
    "impact_assessment": "Auswirkungsanalyse",
    # Change-Artefakt Wirkketten (REQ-216/REQ-218): the deterministic impact
    # summary and its provenance fields. All are generator-written and
    # read-only on the API surface, so each German term names the read-out,
    # not an editor. ``impact_override_reason`` and
    # ``impact_truncation_waiver_reason`` are kept distinct on purpose — the
    # first justifies a manual edit of the assessment, the second acknowledges
    # a truncated analysis run (a different decision, a different audit entry).
    "impact_generated_at": "Auswirkungsanalyse erzeugt am",
    "impact_override_reason": "Begründung der manuellen Auswirkungsanalyse",
    "impact_source": "Herkunft der Auswirkungsanalyse",
    "impact_summary": "Zusammenfassung der Auswirkungsanalyse",
    "impact_truncation_waiver_reason": "Begründung der Vollständigkeits-Quittung",
    "summary_run_id": "Analyse-Lauf der Zusammenfassung",
    "truncation_waiver_by": "Quittiert von",
    "truncation_waiver_expires_at": "Quittung gültig bis",
    "truncation_waiver_run_id": "Quittierter Analyse-Lauf",
    # FMEA "Detection" — detectability of the failure mode.
    "detection": "Erkennbarkeit",
    # FMEA mitigation (the planned counter-measure) — deliberately NOT
    # "Behandlungsstrategie", which is ``response_strategy`` below. Both
    # attributes are visible on Risk, so sharing one German term would render
    # two identically labelled fields in the same form.
    "mitigation_strategy": "Maßnahmenstrategie",
    "element_type": "Elementtyp",
    "make_or_buy": "Make-or-Buy",
    "asil_level": "ASIL-Ebene",
    "test_type": "Testtyp",
    "test_level": "Testebene",
    "protocol": "Protokoll",
    "direction": "Richtung",
    "interface_type": "Schnittstellentyp",
    "moscow_priority": "MOSCOW-Priorität",
    # -- verification -------------------------------------------------------
    "verification_method": "Verifikationsmethode",
    "validation_method": "Validierungsmethode",
    "verification_status": "Verifikationsstatus",
    "reviewed": "Geprüft",
    # -- attribution --------------------------------------------------------
    "origin": "Herkunft",
    "source": "Quelle",
    "rationale": "Begründung",
    "stakeholder": "Stakeholder",
    "viewpoint": "Viewpoint",
    "concern": "Concern",
    "owner_user_id": "Verantwortlicher",
    "requestor_id": "Anforderer",
    "assigned_reviewer_id": "Zugewiesener Reviewer",
    "owner": "Verantwortlicher",
    "reporter": "Melder",
    # -- traceability -------------------------------------------------------
    "parent_id": "Übergeordnetes Element",
    "source_element_id": "Quellelement-ID",
    "target_element_id": "Zielelement-ID",
    "parent_goal": "Übergeordnetes Ziel",
    "supersedes": "Ersetzt",
    # -- lifecycle ----------------------------------------------------------
    "due_date": "Fälligkeitsdatum",
    # Plan F F2-T7: the document's own date (not a workflow due date).
    "doc_date": "Dokumentdatum",
    "change_reason": "Änderungsgrund",
    "change_class": "Änderungsklasse",
    "target_baseline": "Ziel-Baseline",
    "decided_at": "Entschieden am",
    "review_status": "Review-Status",
    "review_cycle": "Review-Zyklus",
    "unit": "Einheit",
    "threshold": "Schwellwert",
    "target_value": "Zielwert",
    "measure_name": "Messgröße",
    "timeframe": "Zeitrahmen",
    "data_elements": "Datenelemente",
    "version": "Version",
    "timing": "Timing",
    "synonyms": "Synonyme",
    "performance_budget": "Performance-Budget",
    "safety_classification": "Sicherheitsklassifikation",
    "resolution": "Lösung",
    "root_cause": "Ursache",
    "validation_criteria": "Validierungskriterien",
    "alternatives": "Alternativen",
    "decision_drivers": "Entscheidungstreiber",
    "deciders": "Entscheider",
    "assignee": "Zugewiesen an",
    "expected_result": "Erwartetes Ergebnis",
    "preconditions": "Vorbedingungen",
    "postconditions": "Nachbedingungen",
    "test_data": "Testdaten",
    "test_environment": "Testumgebung",
    # Issue #2329: TestPlan strategy fields.
    "test_levels": "Teststufen",
    "entry_criteria": "Eingangskriterien",
    "exit_criteria": "Ausgangskriterien",
    "risk_class": "Risikoklasse",
    "environments": "Testumgebungen",
    "risk_type": "Risikoart",
    "residual_risk": "Restrisiko",
    "response_strategy": "Behandlungsstrategie",
    "ccb_decision": "CCB-Entscheidung",
    "verification_of_change": "Verifikation der Änderung",
    "technology": "Technologie",
    "id": "ID",
    "status": "Status",
    "priority": "Priorität",
}


def resolve_core_label(name: str) -> dict[str, str]:
    """Return the ``{"de": ..., "en": ...}`` label for a core attribute.

    ``en`` stays the bare field name (see the section comment above); ``de`` is
    the decided German term, falling back to the field name only for a name
    that is not (yet) in the registry. That fallback is what
    ``tests/test_attribute_label_i18n_1090.py`` pins shut: the suite asserts
    the registry is complete, so the fallback can never be reached in a green
    run.
    """
    return {"de": CORE_ATTRIBUTE_LABELS_DE.get(name, name), "en": name}


def _opt(value: str, de: str, en: str) -> dict[str, str]:
    """One enum option in the schema's normalized shape."""
    return {"value": value, "label_de": de, "label_en": en}


# -- Shared option sets ------------------------------------------------------

PRIORITY_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("low", "Niedrig", "Low"),
    _opt("medium", "Mittel", "Medium"),
    _opt("high", "Hoch", "High"),
    _opt("critical", "Kritisch", "Critical"),
)

CRITICALITY_OPTIONS: tuple[dict[str, str], ...] = PRIORITY_OPTIONS

DIFFICULTY_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("low", "Niedrig", "Low"),
    _opt("medium", "Mittel", "Medium"),
    _opt("high", "Hoch", "High"),
)

VERIFICATION_STATUS_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("not_verified", "Nicht verifiziert", "Not verified"),
    _opt("in_progress", "In Arbeit", "In progress"),
    _opt("verified", "Verifiziert", "Verified"),
    _opt("failed", "Fehlgeschlagen", "Failed"),
)

VERIFICATION_METHOD_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("inspection", "Inspektion", "Inspection"),
    _opt("analysis", "Analyse", "Analysis"),
    _opt("demonstration", "Demonstration", "Demonstration"),
    _opt("test", "Test", "Test"),
)

TEST_LEVEL_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("unit", "Unit", "Unit"),
    _opt("integration", "Integration", "Integration"),
    _opt("system", "System", "System"),
    _opt("acceptance", "Abnahme", "Acceptance"),
)

REVIEW_STATUS_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("draft", "Entwurf", "Draft"),
    _opt("in_review", "In Prüfung", "In review"),
    _opt("approved", "Freigegeben", "Approved"),
    _opt("rejected", "Abgelehnt", "Rejected"),
)

VIEWPOINT_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("logical", "Logisch", "Logical"),
    _opt("functional", "Funktional", "Functional"),
    _opt("physical", "Physisch", "Physical"),
    _opt("operational", "Betrieblich", "Operational"),
    _opt("deployment", "Deployment", "Deployment"),
)

RISK_TYPE_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("threat", "Bedrohung", "Threat"),
    _opt("opportunity", "Chance", "Opportunity"),
)

RESIDUAL_RISK_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("low", "Niedrig", "Low"),
    _opt("medium", "Mittel", "Medium"),
    _opt("high", "Hoch", "High"),
)

RESPONSE_STRATEGY_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("avoid", "Vermeiden", "Avoid"),
    _opt("reduce", "Reduzieren", "Reduce"),
    _opt("transfer", "Übertragen", "Transfer"),
    _opt("accept", "Akzeptieren", "Accept"),
)

CHANGE_CLASS_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("major", "Major", "Major"),
    _opt("minor", "Minor", "Minor"),
)

CCB_DECISION_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("approved", "Angenommen", "Approved"),
    _opt("rejected", "Abgelehnt", "Rejected"),
    _opt("deferred", "Zurückgestellt", "Deferred"),
)

#: ISO 42010 stakeholder roles/groups (ADR-006). Deliberately a **seed**, not a
#: closed vocabulary: a workspace replaces it through the attribute catalogue
#: (``attribute_definitions.schema.CORE_EDITABLE_META_PROPERTIES`` lists
#: ``options``, so ``options`` is admin-editable on a core attribute and
#: ``attribute_definition.update`` persists it per workspace). The values are
#: roles a *need* has, never persons — that is exactly why
#: ``StakeholderNeed.stakeholder`` is a classification and not an Actor
#: reference.
STAKEHOLDER_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("customer", "Kunde", "Customer"),
    _opt("end_user", "Endanwender", "End user"),
    _opt("operations", "Betrieb", "Operations"),
    _opt("maintenance", "Instandhaltung", "Maintenance"),
    _opt("regulator", "Regulator", "Regulator"),
    _opt("supplier", "Lieferant", "Supplier"),
)

SAFETY_CLASSIFICATION_OPTIONS: tuple[dict[str, str], ...] = (
    _opt("qm", "QM", "QM"),
    _opt("asil_a", "ASIL A", "ASIL A"),
    _opt("asil_b", "ASIL B", "ASIL B"),
    _opt("asil_c", "ASIL C", "ASIL C"),
    _opt("asil_d", "ASIL D", "ASIL D"),
)

#: Stages on which the artifact-level ``owner`` system field is mandatory.
OWNER_MANDATORY_STAGES = frozenset({3})
#: Stages on which ``priority`` is mandatory.
PRIORITY_MANDATORY_STAGES = frozenset({2, 3})


def _new(
    name: str,
    type_: str,
    *,
    section: str,
    order: int,
    label_de: str,
    label_en: str,
    visible_stages: Iterable[int],
    mandatory_stages: Iterable[int] = (),
    options: tuple[dict[str, str], ...] | None = None,
    multiple: bool = False,
    allow_external: bool = False,
    editable: Any = True,
    help_de: str = "",
    help_en: str = "",
    ai_elicit: bool = False,
    export: bool = True,
    validation: dict[str, Any] | None = None,
    kind: str = "extended",
) -> dict[str, Any]:
    """Build one raw matrix attribute entry (pre-normalization).

    ``visible_stages``/``mandatory_stages`` are consumed by
    :func:`build_stage_attributes` and stripped before normalization; every
    other key is a documented schema key.

    ``kind`` defaults to ``"extended"`` (the flat ``custom_fields`` carrier).
    ADR-006 added ``"core"`` for the attributes whose value the flat map
    structurally cannot hold — a list (``stakeholder``) or a multi-value
    person reference (``deciders``/``assignee``). Those need a real column,
    which is also why the bootstrap's model walk cannot see them: it skips
    ``ManyToManyField``/``JSONField`` entirely, so the entry below is the only
    place that declares them. ``_merge_stage_attributes`` still lets a
    genuinely introspected column win over the matrix (it keeps the walked
    entry's ``kind``/``type`` and only merges metadata), so passing
    ``kind="core"`` here can never *downgrade* a model-backed attribute.
    """
    return {
        "name": name,
        "kind": kind,
        "type": type_,
        "section": section,
        "order": order,
        "label": {"de": label_de, "en": label_en},
        "help_text": {"de": help_de, "en": help_en},
        "options": list(options or ()),
        "multiple": multiple,
        "allow_external": allow_external,
        "editable": editable,
        "ai_elicit": ai_elicit,
        "export": export,
        "validation": validation or {},
        # Consumed by build_stage_attributes, never stored.
        "_visible_stages": frozenset(visible_stages),
        "_mandatory_stages": frozenset(mandatory_stages),
    }


def _new_core(
    name: str,
    type_: str,
    *,
    section: str,
    order: int,
    visible_stages: Iterable[int],
    mandatory_stages: Iterable[int] = (),
    **kwargs: Any,
) -> dict[str, Any]:
    """A :func:`_new` entry for a column-backed (``kind="core"``) attribute.

    The label is resolved through :func:`resolve_core_label` — the same decided
    German term the model walk uses — so the two halves of the catalogue cannot
    drift. Per the registry's own rule (see
    ``CORE_ATTRIBUTE_LABELS_DE``'s comment) the English label of a core
    attribute *is* its field name, which is what makes the "no field-name leak"
    rule in ``test_attribute_label_i18n_1090.py`` catch a missing German term.
    """
    label = resolve_core_label(name)
    return _new(
        name,
        type_,
        section=section,
        order=order,
        label_de=label["de"],
        label_en=label["en"],
        visible_stages=visible_stages,
        mandatory_stages=mandatory_stages,
        kind="core",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# New attributes per item type (matrix ``**Neu**`` rows, core/ext/system only)
# ---------------------------------------------------------------------------

MATRIX_ATTRIBUTES: Mapping[str, tuple[dict[str, Any], ...]] = {
    "Requirement": (
        _new("difficulty", "enum", section=SEC_CLASSIFICATION, order=120,
             label_de="Schwierigkeit", label_en="Difficulty",
             visible_stages={2, 3}, mandatory_stages={3}, options=DIFFICULTY_OPTIONS),
        _new("criticality", "enum", section=SEC_CLASSIFICATION, order=121,
             label_de="Kritikalität", label_en="Criticality",
             visible_stages={2, 3}, mandatory_stages={3}, options=CRITICALITY_OPTIONS),
        _new("verification_status", "enum", section=SEC_VERIFICATION, order=120,
             label_de="Verifikationsstatus", label_en="Verification status",
             visible_stages={2, 3}, mandatory_stages={3},
             options=VERIFICATION_STATUS_OPTIONS),
        _new("validation_method", "enum", section=SEC_VERIFICATION, order=121,
             label_de="Validierungsmethode", label_en="Validation method",
             visible_stages={3}, mandatory_stages={3},
             options=VERIFICATION_METHOD_OPTIONS),
        _new("rationale", "textarea", section=SEC_ATTRIBUTION, order=120,
             label_de="Begründung", label_en="Rationale",
             visible_stages={2, 3}, mandatory_stages={2, 3},
             help_de="Warum diese Anforderung existiert (ISO 29148).",
             help_en="Why this requirement exists (ISO 29148)."),
        _new("source", "text", section=SEC_ATTRIBUTION, order=121,
             label_de="Quelle", label_en="Source",
             visible_stages={2, 3}, mandatory_stages={3},
             help_de="Herkunft der Anforderung (Freitext).",
             help_en="Origin of the requirement (free text)."),
        # ADR-006: `origin_link` was REMOVED here. It had **zero writers** in
        # the whole backend — no model field, no serializer, no service
        # parameter, no import, no export — and these two catalogue references
        # were its only occurrence in the codebase. It was presented to the user
        # as a fillable field that nothing could ever fill, i.e. a phantom
        # attribute. Removal is the honest option: a reference to a source
        # passage (ISO 29148 §5.2.8) needs a producer that records WHERE a
        # requirement came from, and inventing one (an import-run id, a ReqIF
        # coordinate, an LLM prompt citation) is a feature of its own, not a
        # field. Its `Requirement.origin_link` label entry is gone from
        # CORE_ATTRIBUTE_LABELS_DE for the same reason — a label for a
        # non-existent attribute is dead data.
        #
        # Issue #2330: the PMBOK planning side of a requirement. All five are
        # `kind="extended"` (the flat custom_fields carrier) on purpose: the
        # issue asks for planning *attributes*, not new model columns, so the
        # attribute-definition mechanism stays the steering point (presets and
        # per-workspace definitions) and no migration of the domain schema is
        # needed. They carry no `stage_mandatory` flag: planning data is
        # optional and must never block an approval.
        _new("due_date", "date", section=SEC_PLANNING, order=120,
             label_de="Termin", label_en="Due date",
             visible_stages={2, 3},
             help_de="Geplantes Fälligkeitsdatum der Anforderung.",
             help_en="Planned due date of the requirement."),
        _new("effort_hours", "number", section=SEC_PLANNING, order=121,
             label_de="Aufwand (Stunden)", label_en="Effort (hours)",
             visible_stages={2, 3}, validation={"min": 0},
             help_de="Geschätzter Aufwand in Stunden.",
             help_en="Estimated effort in hours."),
        _new("milestone_id", "reference", section=SEC_PLANNING, order=122,
             label_de="Meilenstein", label_en="Milestone",
             visible_stages={2, 3},
             help_de="ID des zugeordneten Meilensteins (/api/v1/milestones/).",
             help_en="ID of the assigned milestone (/api/v1/milestones/)."),
        _new("budget_eur", "number", section=SEC_PLANNING, order=123,
             label_de="Budget (EUR)", label_en="Budget (EUR)",
             visible_stages={2, 3}, validation={"min": 0},
             help_de="Geplantes Budget in Euro.",
             help_en="Planned budget in EUR."),
        # Free text, not enum: a sprint vocabulary is project-specific and has
        # no closed option list the catalogue could honestly ship. A workspace
        # that wants a fixed set can retype this attribute to `enum` (extended
        # attributes are admin-editable) and add its own options.
        _new("sprint", "text", section=SEC_PLANNING, order=124,
             label_de="Sprint", label_en="Sprint",
             visible_stages={2, 3},
             help_de="Sprint/Iteration (Freitext, projektabhängiger Name).",
             help_en="Sprint/iteration (free text, project-specific name)."),
    ),
    "StakeholderNeed": (
        # ADR-006: `stakeholder` is a **multi-selection of classifications**,
        # NOT a person reference. The matrix carrier is `multi-enum` and the
        # option list lives here, next to every other enum's, so bootstrap, REST
        # and MCP pick it up through the ordinary catalogue path and a
        # workspace can replace it (`options` is admin-editable on a core
        # attribute, see schema.CORE_EDITABLE_META_PROPERTIES).
        #
        # It is `kind="core"` because the value is a LIST and
        # `Artifact.custom_fields` rejects arrays (REQ-L2-AS-037) — the column
        # is `Artifact.stakeholder` (ADR-006). An Actor reference was
        # deliberately rejected: the stakeholder of a need is a role or a group
        # (ISO 42010), so an Actor row per role would be invented data.
        _new_core("stakeholder", "multi-enum", section=SEC_ATTRIBUTION, order=120,
                  visible_stages={2, 3}, mandatory_stages={2, 3},
                  options=STAKEHOLDER_OPTIONS,
                  help_de="Rolle/Gruppe, die den Bedarf hat (ISO 42010). "
                          "Mehrfachauswahl aus den Katalog-Optionen.",
                  help_en="Role/group that owns the need (ISO 42010). "
                          "Multi-selection of the catalogue options."),
        _new("rationale", "textarea", section=SEC_ATTRIBUTION, order=121,
             label_de="Begründung", label_en="Rationale",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("validation_criteria", "textarea", section=SEC_VERIFICATION, order=120,
             label_de="Validierungskriterien", label_en="Validation criteria",
             visible_stages={2, 3}, mandatory_stages={3}),
        # Matrix carrier is ``multi-enum``; the flat custom_fields map rejects
        # list values, so the interim carrier is a comma-separated text.
        _new("concern", "text", section=SEC_CLASSIFICATION, order=120,
             label_de="Concern", label_en="Concern",
             visible_stages={3}, mandatory_stages={3},
             help_de="ISO 42010 Concern(s) dieses Bedarfs "
                     "(kommasepariert, Interim bis zum strukturierten Träger).",
             help_en="ISO 42010 concern(s) of this need "
                     "(comma-separated, interim until the structured carrier)."),
    ),
    "ArchitectureElement": (
        _new("rationale", "textarea", section=SEC_ATTRIBUTION, order=120,
             label_de="Begründung", label_en="Rationale",
             visible_stages={2, 3}, mandatory_stages={3},
             help_de="Architecture Rationale (ISO 42010).",
             help_en="Architecture rationale (ISO 42010)."),
        _new("viewpoint", "enum", section=SEC_CLASSIFICATION, order=120,
             label_de="Viewpoint", label_en="Viewpoint",
             visible_stages={3}, mandatory_stages={3}, options=VIEWPOINT_OPTIONS),
        _new("technology", "text", section=SEC_CLASSIFICATION, order=121,
             label_de="Technologie", label_en="Technology",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("verification_method", "enum", section=SEC_VERIFICATION, order=120,
             label_de="Verifikationsmethode", label_en="Verification method",
             visible_stages={2, 3}, mandatory_stages={3},
             options=VERIFICATION_METHOD_OPTIONS),
        _new("performance_budget", "number", section=SEC_CLASSIFICATION, order=122,
             label_de="Performance-Budget", label_en="Performance budget",
             visible_stages={3}, mandatory_stages={3}),
    ),
    "TestCase": (
        _new("objective", "textarea", section=SEC_CONTENT, order=120,
             label_de="Ziel", label_en="Objective",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("preconditions", "textarea", section=SEC_CONTENT, order=121,
             label_de="Vorbedingungen", label_en="Preconditions",
             visible_stages={2, 3}, mandatory_stages={2, 3}),
        _new("postconditions", "textarea", section=SEC_CONTENT, order=122,
             label_de="Nachbedingungen", label_en="Postconditions",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("expected_result", "textarea", section=SEC_CONTENT, order=123,
             label_de="Erwartetes Ergebnis", label_en="Expected result",
             visible_stages={2, 3}, mandatory_stages={2, 3}),
        _new("test_level", "enum", section=SEC_CLASSIFICATION, order=120,
             label_de="Testebene", label_en="Test level",
             visible_stages={2, 3}, mandatory_stages={3}, options=TEST_LEVEL_OPTIONS),
        _new("test_data", "textarea", section=SEC_VERIFICATION, order=120,
             label_de="Testdaten", label_en="Test data",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("test_environment", "textarea", section=SEC_VERIFICATION, order=121,
             label_de="Testumgebung", label_en="Test environment",
             visible_stages={3}, mandatory_stages={3}),
        _new("review_status", "enum", section=SEC_ATTRIBUTION, order=120,
             label_de="Review-Status", label_en="Review status",
             visible_stages={2, 3}, mandatory_stages={3},
             options=REVIEW_STATUS_OPTIONS),
    ),
    "Adr": (
        _new("alternatives", "textarea", section=SEC_CONTENT, order=120,
             label_de="Alternativen", label_en="Alternatives",
             visible_stages={2, 3}, mandatory_stages={2, 3},
             help_de="Betrachtete und verworfene Optionen (ISO 42010/MADR).",
             help_en="Considered and rejected options (ISO 42010/MADR)."),
        # A list of free-text reasons has no closed vocabulary to become an enum
        # from, so the interim carrier stays a comma-separated text — an honest
        # limitation, not a deferred one. (The matrix carrier IS ``multi-enum``;
        # the flat custom_fields map rejects list values, REQ-L2-AS-037, so a
        # structured form would need its own column the way ``deciders`` below
        # got one. It is not worth a column for a list of prose.)
        _new("decision_drivers", "text", section=SEC_CLASSIFICATION, order=120,
             label_de="Entscheidungstreiber", label_en="Decision drivers",
             visible_stages={2, 3}, mandatory_stages={3},
             help_de="Kommasepariert (Interim bis zum strukturierten Träger).",
             help_en="Comma-separated (interim until the structured carrier)."),
        # ADR-006: `deciders` is now a **multi-value Actor reference**, the same
        # carrier `Artifact.owner`/`reporter` use (WS2/#936) — not a typed,
        # comma-separated name list. The column is `Adr.deciders`; the entry is
        # `kind="core"` because `Artifact.custom_fields` rejects objects
        # (REQ-L2-AS-037) and because the model walk cannot introspect a
        # ManyToManyField. `decision_drivers` above keeps the interim text form
        # deliberately: those are *reasons for the decision*, which are free
        # text by nature, not a person reference.
        _new_core("deciders", "actor", section=SEC_ATTRIBUTION, order=120,
                  visible_stages={2, 3}, mandatory_stages={3},
                  multiple=True,
                  help_de="Personen/Teams, die entschieden haben (ISO 42010), "
                          "als Mehrfachauswahl aus den System-Personen.",
                  help_en="Persons/teams that decided (ISO 42010), as a "
                          "multi-selection of the system's people."),
        _new("decided_at", "date", section=SEC_ATTRIBUTION, order=121,
             label_de="Entschieden am", label_en="Decided at",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("supersedes", "reference", section=SEC_TRACEABILITY, order=120,
             label_de="Ersetzt", label_en="Supersedes",
             visible_stages={2, 3}, mandatory_stages={3}),
    ),
    "Risk": (
        _new("risk_type", "enum", section=SEC_CLASSIFICATION, order=120,
             label_de="Risikoart", label_en="Risk type",
             visible_stages={2, 3}, mandatory_stages={3}, options=RISK_TYPE_OPTIONS),
        _new("residual_risk", "enum", section=SEC_CLASSIFICATION, order=121,
             label_de="Restrisiko", label_en="Residual risk",
             visible_stages={2, 3}, mandatory_stages={3},
             options=RESIDUAL_RISK_OPTIONS),
        _new("response_strategy", "enum", section=SEC_ATTRIBUTION, order=120,
             label_de="Behandlungsstrategie", label_en="Response strategy",
             visible_stages={2, 3}, mandatory_stages={3},
             options=RESPONSE_STRATEGY_OPTIONS),
        _new("review_cycle", "date", section=SEC_ATTRIBUTION, order=121,
             label_de="Review-Zyklus", label_en="Review cycle",
             visible_stages={2, 3}, mandatory_stages={3}),
        # #1707: ``Risk.severity`` is a real, column-backed enum
        # (``low|medium|high``) and is introspected by the bootstrap like every
        # other model column — there is no second, extended carrier any more.
        # The old ext twin here declared ``number``, so the attribute gateway
        # rejected the wire value ``"high"`` with "must be a number" while the
        # serializer rejected ``7``; exactly one carrier, one type. The staged
        # visibility/mandatory flags moved to ``PER_ITEM_TYPE_STAGE_METADATA``.
    ),
    "Issue": (
        # ADR-006: `assignee` is now a **multi-value Actor reference** (column
        # `Issue.assignee`), the same carrier `Artifact.owner`/`reporter` use —
        # not free text. Distinct from the legacy `Issue.assignee_id` User UUID,
        # which the dedicated `IssueService.assign_issue()` method owns and which
        # stays excluded from introspection; folding that legacy value onto this
        # carrier is an AWMS value-migration step (issue #940), a separate
        # concern from the carrier landing.
        _new_core("assignee", "actor", section=SEC_ATTRIBUTION, order=120,
                  visible_stages={2, 3}, mandatory_stages={3},
                  multiple=True,
                  help_de="Personen/Teams, denen der Vorgang zugewiesen ist, "
                          "als Mehrfachauswahl aus den System-Personen.",
                  help_en="Persons/teams this issue is assigned to, as a "
                          "multi-selection of the system's people."),
        _new("resolution", "textarea", section=SEC_CONTENT, order=120,
             label_de="Lösung", label_en="Resolution",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("root_cause", "textarea", section=SEC_CONTENT, order=121,
             label_de="Ursache", label_en="Root cause",
             visible_stages={2, 3}, mandatory_stages={3}),
    ),
    "Goal": (
        _new("timeframe", "date", section=SEC_ATTRIBUTION, order=120,
             label_de="Zeitrahmen", label_en="Timeframe",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("measure_name", "text", section=SEC_CLASSIFICATION, order=120,
             label_de="Messgröße", label_en="Measure name",
             visible_stages={2, 3}, mandatory_stages={3},
             help_de="Interim bis zur Measure-Entität (#393).",
             help_en="Interim until the Measure entity lands (#393)."),
        _new("target_value", "number", section=SEC_CLASSIFICATION, order=121,
             label_de="Zielwert", label_en="Target value",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("unit", "text", section=SEC_CLASSIFICATION, order=122,
             label_de="Einheit", label_en="Unit",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("threshold", "number", section=SEC_CLASSIFICATION, order=123,
             label_de="Schwellwert", label_en="Threshold",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("parent_goal", "reference", section=SEC_TRACEABILITY, order=120,
             label_de="Übergeordnetes Ziel", label_en="Parent goal",
             visible_stages={2, 3}, mandatory_stages={3}),
    ),
    "Icd": (
        _new("data_elements", "textarea", section=SEC_CONTENT, order=120,
             label_de="Datenelemente", label_en="Data elements",
             visible_stages={2, 3}, mandatory_stages={2, 3},
             help_de="Payload/Struktur der Schnittstelle.",
             help_en="Interface payload/structure."),
        _new("protocol", "text", section=SEC_CLASSIFICATION, order=120,
             label_de="Protokoll", label_en="Protocol",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("version", "text", section=SEC_CLASSIFICATION, order=121,
             label_de="Version", label_en="Version",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("timing", "text", section=SEC_CLASSIFICATION, order=122,
             label_de="Timing", label_en="Timing",
             visible_stages={3}, mandatory_stages={3}),
        _new("safety_classification", "enum", section=SEC_CLASSIFICATION, order=123,
             label_de="Sicherheitsklassifikation", label_en="Safety classification",
             visible_stages={3}, mandatory_stages={3},
             options=SAFETY_CLASSIFICATION_OPTIONS),
    ),
    "GlossaryTerm": (
        # Matrix carrier is ``multi-enum``; free-form synonyms cannot be
        # expressed as a closed option list, so the honest schema type here is
        # ``text`` (comma-separated). Documented deviation in the WS6 report.
        _new("synonyms", "text", section=SEC_CONTENT, order=120,
             label_de="Synonyme", label_en="Synonyms",
             visible_stages={2, 3}, mandatory_stages={}),
        _new("source", "text", section=SEC_ATTRIBUTION, order=120,
             label_de="Quelle", label_en="Source",
             visible_stages={2, 3}, mandatory_stages={3}),
    ),
    "ChangeRequest": (
        _new("change_class", "enum", section=SEC_CLASSIFICATION, order=120,
             label_de="Änderungsklasse", label_en="Change class",
             visible_stages={2, 3}, mandatory_stages={2, 3},
             options=CHANGE_CLASS_OPTIONS),
        _new("ccb_decision", "enum", section=SEC_CHANGE, order=120,
             label_de="CCB-Entscheidung", label_en="CCB decision",
             visible_stages={2, 3}, mandatory_stages={2, 3},
             options=CCB_DECISION_OPTIONS),
        _new("decided_at", "date", section=SEC_CHANGE, order=121,
             label_de="Entschieden am", label_en="Decided at",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("target_baseline", "reference", section=SEC_TRACEABILITY, order=120,
             label_de="Ziel-Baseline", label_en="Target baseline",
             visible_stages={2, 3}, mandatory_stages={3}),
        _new("verification_of_change", "textarea", section=SEC_VERIFICATION, order=120,
             label_de="Verifikation der Änderung", label_en="Verification of change",
             visible_stages={3}, mandatory_stages={3}),
    ),
}


# ---------------------------------------------------------------------------
# Per-stage overrides for attributes that already exist (model introspection or
# the artifact-level system fields).
# ---------------------------------------------------------------------------
#
# ``visible``/``mandatory`` are stage sets; ``section``/``audience`` optionally
# correct their metadata. Only attributes the matrix actually stages are listed
# — an attribute the matrix omits keeps its introspected defaults untouched.

MATRIX_OVERRIDES: Mapping[str, Mapping[str, Mapping[str, Any]]] = {
    "Requirement": {
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "type": {"visible": {2, 3}, "mandatory": {3}},
        # ADR-005: `level` keeps its stage-2/3 visibility but loses the
        # `mandatory` flag for stage 3. The field is now DERIVED
        # (`traceability.audit.hierarchy.recompute_requirement_levels`) and
        # read-only on every transport, so no create payload can legitimately
        # carry it — demanding it in the extended preset would 400 every single
        # create with a message the client cannot act on. Visible stays, so the
        # derived value is still rendered (it is the only L4 filter TRACE-P5,
        # ARCH-003 and VERIF-P8 have).
        "level": {"visible": {2, 3}, "mandatory": {}},
        "acceptance_criteria": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "verification_method": {"visible": {2, 3}, "mandatory": {2, 3}},
        "complexity_fibonacci": {"visible": {2, 3}, "mandatory": {}},
        "change_reason": {"visible": {2, 3}, "mandatory": {3}},
    },
    "StakeholderNeed": {
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        # moscow_priority stays a *core* model column until the AWMS fold (WS7,
        # #940); the matrix's extended carrier only governs its staged
        # visibility/mandatory-ness here.
        "moscow_priority": {"visible": {2, 3}, "mandatory": {2, 3}},
    },
    "ArchitectureElement": {
        "element_type": {"visible": {1, 2, 3}, "mandatory": {3}},
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "parent_id": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "asil_level": {"visible": {2, 3}, "mandatory": {3}},
        "make_or_buy": {"visible": {2, 3}, "mandatory": {3}},
    },
    "TestCase": {
        "description": {"visible": {1, 2, 3}, "mandatory": {3}},
        "steps": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "test_type": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
    },
    "Adr": {
        "consequences": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
    },
    "Risk": {
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "probability": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "impact": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "detection": {"visible": {2, 3}, "mandatory": {}},
        "risk_matrix": {"visible": {2, 3}, "mandatory": {3}},
        "mitigation_strategy": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        # #1707: `severity` is now the introspected core column (enum
        # `low|medium|high`, no extended twin). Its staged visibility flags are
        # carried here exactly as the matrix document specifies.
        # SPEC-reaction-rules 7.4 (A-05): no longer stage-mandatory -- the
        # shipped rule computes it and an empty severity is the legitimate
        # "nicht bewertet" state, so demanding it from the client would make
        # that state unsaveable.
        "severity": {"visible": {2, 3}, "mandatory": {}},
    },
    "Issue": {
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "severity": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "due_date": {"visible": {2, 3}, "mandatory": {3}},
        "tag_list": {"visible": {2, 3}, "mandatory": {}},
    },
    "Goal": {
        "description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
    },
    "Icd": {
        "semantic_description": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
    },
    "ChangeRequest": {
        "impact_assessment": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
        "change_reason": {"visible": {1, 2, 3}, "mandatory": {2, 3}},
    },
}


#: Names the matrix marks ``P`` at **every** stage (S1/S2/S3) for the given
#: item type. They are already create-required where the model says so; this
#: set only records their stage-readiness explicitly so the staged model is
#: complete. Identity names that differ per type (``term``/``name``) included.
_ALWAYS_MANDATORY_NAMES: Mapping[str, frozenset[str]] = {
    "Requirement": frozenset({"title"}),
    "StakeholderNeed": frozenset({"title"}),
    "ArchitectureElement": frozenset({"title"}),
    "TestCase": frozenset({"title"}),
    "Adr": frozenset({"title", "context", "decision"}),
    "Risk": frozenset({"title"}),
    "Issue": frozenset({"title"}),
    "Goal": frozenset({"title"}),
    "Icd": frozenset(
        {
            "name",
            "source_element_id",
            "target_element_id",
            "direction",
            "interface_type",
        }
    ),
    "GlossaryTerm": frozenset({"term", "definition"}),
    "ChangeRequest": frozenset({"title", "description"}),
}


def _audience_for(visible_stages: frozenset[int]) -> str:
    """Rigor audience of a staged attribute (spec section 14.3).

    An attribute first shown at Full-SE is ``expert``; anything visible at an
    earlier stage is ``basic`` — the same "Stufe 3 = audience expert" rule the
    matrix's rollout note states.
    """
    return "expert" if visible_stages == frozenset({3}) else "basic"


def build_stage_attributes(
    item_type: str, preset: str
) -> list[dict[str, Any]]:
    """Return the matrix's **new** attributes for ``(item_type, preset)``.

    Every entry is normalized (``normalize_attribute``) and carries the
    concrete ``visible``/``stage_mandatory``/``audience`` of *preset*'s stage.
    An attribute not visible at the stage is still emitted — hidden
    (``visible=False``) so an admin can reveal it without a schema round-trip,
    exactly how the artifact-level carrier fields behave.
    """
    stage = PRESET_STAGE[preset]
    out: list[dict[str, Any]] = []
    for raw in MATRIX_ATTRIBUTES.get(item_type, ()):
        entry = {k: v for k, v in raw.items() if not k.startswith("_")}
        visible_stages = raw["_visible_stages"]
        entry["visible"] = stage in visible_stages
        entry["stage_mandatory"] = stage in raw["_mandatory_stages"]
        entry["audience"] = _audience_for(visible_stages)
        out.append(normalize_attribute(entry))
    return out


def apply_stage_overrides(
    item_type: str, preset: str, attributes: list[dict[str, Any]]
) -> None:
    """Apply the matrix's per-stage metadata to *attributes* in place.

    *attributes* must be the already-normalized introspection result. Only the
    keys ``visible``/``stage_mandatory``/``audience``/``section`` are touched;
    ``required`` is deliberately left alone (see the module docstring).
    """
    stage = PRESET_STAGE[preset]
    by_name = {a["name"]: a for a in attributes}
    for name in _ALWAYS_MANDATORY_NAMES.get(item_type, frozenset()):
        attribute = by_name.get(name)
        if attribute is not None:
            attribute["stage_mandatory"] = True
    overrides = MATRIX_OVERRIDES.get(item_type)
    if not overrides:
        return
    for name, override in overrides.items():
        attribute = by_name.get(name)
        if attribute is None:
            continue
        visible_stages = override.get("visible")
        if visible_stages is not None:
            attribute["visible"] = stage in visible_stages
            attribute["audience"] = _audience_for(frozenset(visible_stages))
        mandatory_stages = override.get("mandatory")
        if mandatory_stages is not None:
            attribute["stage_mandatory"] = stage in mandatory_stages
        if "section" in override:
            attribute["section"] = override["section"]


def stage_mandatory_names(
    attributes: list[dict[str, Any]],
    sections: list[dict[str, Any]] | None = None,
) -> tuple[str, ...]:
    """Names of *attributes* the resolved definition marks mandatory for its stage.

    Mirrors :func:`attribute_definitions.mandatory_fields.required_attribute_names`
    (visible + non-hidden-section + client-fillable) but reads ``stage_mandatory``
    instead of ``required``. Exposed so a later wave (WS7/AWMS) can wire it into
    the approval/baseline gates without re-deriving the predicate.
    """
    hidden_sections = {
        section["name"] for section in (sections or []) if not section.get("visible", True)
    }
    return tuple(
        attribute["name"]
        for attribute in attributes
        if attribute.get("stage_mandatory", False)
        and attribute["visible"]
        and attribute["section"] not in hidden_sections
        and attribute["type"] != "widget"
        and attribute["editable"] not in ("workflow", "system")
    )


__all__ = [
    "CORE_ATTRIBUTE_LABELS_DE",
    "MATRIX_ATTRIBUTES",
    "MATRIX_OVERRIDES",
    "OWNER_MANDATORY_STAGES",
    "PRESET_STAGE",
    "PRIORITY_MANDATORY_STAGES",
    "SEC_ATTRIBUTION",
    "SEC_CHANGE",
    "SEC_CLASSIFICATION",
    "SEC_CONTENT",
    "SEC_IDENTIFICATION",
    "SEC_PLANNING",
    "SEC_TRACEABILITY",
    "SEC_TYPE_SPECIFIC",
    "SEC_VERIFICATION",
    "apply_stage_overrides",
    "build_stage_attributes",
    "resolve_core_label",
    "stage_mandatory_names",
]
