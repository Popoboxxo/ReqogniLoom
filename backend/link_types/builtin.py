"""The core built-in link types — Startbelegung of the tenant catalog.

Single source of truth for three consumers that must never drift apart:
the seed/backfill migrations (``0003_seed_builtin_link_types``,
``0008_seed_satisfaction_link_types``, ``0011_seed_validates_link_type``,
``0012_seed_performs_and_satisfies_function_pair``,
``0013_seed_issue_risk_link_types``, ``0014_seed_document_link_types`` and
``0015_merge_work_item_pairs``),
workspace provisioning
(``link_types.workspace_store.provision_workspace_link_types``), and the tests
that pin the spec table.

This module is deliberately import-free (no Django, no models) so a migration
can import it without triggering app-registry side effects.

Direction conventions, authoritative for every ``allowed_pairs`` entry below
(see ``traceability/audit/hierarchy.py``)::

    decomposes     source = parent (the decomposed)   target = child
    derives-from   source = child (the derived)       target = parent
                   (the V-model chain also allows the forward spelling
                   StakeholderNeed -> Requirement, #2349)
    refines        source = refining (lower-level)    target = refined
    allocated-to   source = Requirement               target = ArchitectureElement
    verifies       source = TestCase                  target = Requirement/Arch
    validates      source = TestCase                  target = StakeholderNeed
    mitigates      source = Risk                      target = Requirement/Arch
    decides        source = Adr                       target = anything
    satisfies      source = Requirement               target = Goal or
                                                       ArchitectureElement
    performs       source = ArchitectureElement       target = ArchitectureElement:function
    realizes       source = Requirement               target = Goal
    blocks         source = Issue                     target = anything
    resolves       source = anything                  target = Issue
    threatens      source = Risk                      target = anything
    documented-in  source = the documented artifact   target = Document
    evidences      source = Document:<kind>           target = Requirement/Arch/StakeholderNeed
    depends-on     source = WorkItem                  target = WorkItem
    references     source = anything                  target = a reference entity
    diagram-ref    source = Diagram                   target = anything

``"*"`` is a wildcard on either side.

Vocabulary mapping of the Issue/Risk verbs (Plan F F1.1-T2, ENT-F1 = b adds
+3 built-ins: ``blocks``, ``resolves``, ``threatens``)::

    blocked-by     = upstream label of ``blocks``        (no own type)
    mitigated-by   = upstream label of ``mitigates``     (no own type)
    caused-by      = alias of ``references``             (no own type)
    related-to     = alias of ``references``             (no own type)
"""
from __future__ import annotations

import copy
from typing import Any

#: The four propagation behaviours the suspect engine can dispatch on. This is
#: the one part of a definition a tenant may only *choose* from, never extend:
#: ``application.trace_link_service.TraceLinkService.propagate_suspect_status``
#: branches on the value, so a new behaviour is a code change (spec section 4,
#: "Grenze — suspect_rule ist kein freier Code").
SUSPECT_RULES: frozenset[str] = frozenset(
    {
        "none",
        "target_change_flags_source",
        "source_change_flags_target",
        "parent_change_flags_children",
    }
)

#: Old link-type key -> new key. ``None`` means the type is retired without a
#: successor (``parent-child`` is deduplicated into ``decomposes`` by the data
#: migration; ``copy-of`` moves into ``Artifact.copied_from``).
#:
#: Historical, migration-only (``link_types.migration_ops``): it describes what
#: the pre-consolidation rows became, not a live normalisation. Note that three
#: of these keys — ``satisfies``, ``refines``, ``realizes`` — were **re-introduced
#: as built-ins with new semantics** by issue #950 (Requirement -> Goal and
#: Requirement -> Requirement), so the mapping must never be applied to a link
#: created under the current catalog.
LEGACY_LINK_TYPE_MAPPING: dict[str, str | None] = {
    "parent-child": None,
    "satisfies": "allocated-to",
    "implements": "allocated-to",
    "refines": "derives-from",
    "realizes": "decomposes",
    "documents": "references",
    "traces": "references",
    "uses-term": "references",
    "copy-of": None,
}

#: Legacy keys whose rows must have source and target swapped when migrated.
#: ``satisfies`` was ArchitectureElement -> Requirement and ``implements`` was
#: ArchitectureElement -> Requirement; ``allocated-to`` runs the other way
#: (Requirement -> ArchitectureElement), so the endpoints move with the rename.
SWAPPED_LEGACY_KEYS: frozenset[str] = frozenset({"satisfies", "implements"})

#: The retired key a glossary term usage link (``Artifact --uses-term-->
#: GlossaryTerm``) carried before the consolidation folded it into
#: ``references`` (see :data:`LEGACY_LINK_TYPE_MAPPING`). Exposed as a named
#: handle because this module is the one sanctioned home for retired keys: a
#: consumer that must honour a tenant still carrying the historical key (e.g.
#: ``application.glossary_reference_service``, #1266) references it through
#: this constant instead of hardcoding the literal.
GLOSSARY_TERM_LEGACY_LINK_TYPE = "uses-term"


def _pairs(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"source_type": s, "target_type": t} for s, t in pairs]


BUILTIN_LINK_TYPES: dict[str, dict[str, Any]] = {
    "derives-from": {
        "label": {
            "de": {
                "downstream": "leitet sich ab von",
                "upstream": "ist Grundlage für",
                "neutral": "Ableitung",
            },
            "en": {
                "downstream": "derives from",
                "upstream": "is basis for",
                "neutral": "Derivation",
            },
        },
        # Arch<->Arch is new here: it arrives from the retired `refines` type.
        #
        # #2349: the V-model chain also has to be expressible in the forward
        # direction Need -> Requirement (a need is the origin, the requirement
        # the derived child). The reverse Requirement -> StakeholderNeed stays
        # for two reasons: existing rows carry it, and the AI derivation tools
        # write the new artifact as source (child -> parent).
        "allowed_pairs": _pairs(
            ("Requirement", "Requirement"),
            ("Requirement", "StakeholderNeed"),
            ("StakeholderNeed", "Requirement"),
            ("StakeholderNeed", "StakeholderNeed"),
            ("ArchitectureElement", "ArchitectureElement"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "decomposes": {
        "label": {
            "de": {
                "downstream": "zerlegt sich in",
                "upstream": "ist Teil von",
                "neutral": "Zerlegung",
            },
            "en": {
                "downstream": "decomposes into",
                "upstream": "is part of",
                "neutral": "Decomposition",
            },
        },
        "allowed_pairs": _pairs(
            ("Requirement", "Requirement"),
            ("ArchitectureElement", "ArchitectureElement"),
            # Plan F F3-T3 (spec §5): a Document is broken into WorkItems, and a
            # WorkItem (phase) into further WorkItems (steps). Additive pairs on
            # the shipped type — no second decomposition key.
            ("Document", "WorkItem"),
            ("WorkItem", "WorkItem"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "parent_change_flags_children",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    # Issue #950: the three SE validation/satisfaction semantics the catalog was
    # missing. `refines`, `satisfies` and `realizes` were *retired* by the
    # link-type consolidation (their old rows migrated to derives-from /
    # allocated-to / decomposes, see LEGACY_LINK_TYPE_MAPPING); they return here
    # as new built-ins with narrower, explicit pairs.
    "refines": {
        "label": {
            "de": {
                "downstream": "verfeinert",
                "upstream": "wird verfeinert durch",
                "neutral": "Verfeinerung",
            },
            "en": {
                "downstream": "refines",
                "upstream": "is refined by",
                "neutral": "Refinement",
            },
        },
        # Same direction as `derives-from` (source is the refining, lower-level
        # requirement), but a *weaker* claim: refinement is not a derivation, so
        # it carries no coverage obligation.
        "allowed_pairs": _pairs(("Requirement", "Requirement")),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.8,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "satisfies": {
        "label": {
            "de": {
                "downstream": "erfüllt",
                "upstream": "wird erfüllt von",
                "neutral": "Erfüllung",
            },
            "en": {
                "downstream": "satisfies",
                "upstream": "is satisfied by",
                "neutral": "Satisfaction",
            },
        },
        # ISO 15288 / 29148 validation chain: which requirement satisfies which
        # stakeholder Goal. Coverage-relevant, unlike the generic `references`
        # link that used to be the only way to express it. The legacy
        # `satisfies` (ArchitectureElement -> Requirement) is unrelated.
        #
        # #402 (cluster 5): the direct StakeholderNeed -> Goal edge. The
        # validation pillar needs the stakeholder layer connected to the goal
        # layer; the transitive alternative (Need <- derives-from - Requirement
        # - satisfies -> Goal) exists but is invisible to a user remediating a
        # VAL-P1 finding, so the explicit edge is offered instead.
        #
        # #877 (Plan B B3-T3): a Requirement may also satisfy an architecture
        # element. That is what justifies a function in TRACE-P3 without an
        # ``allocated-to`` link — functions are allocated nothing, they are
        # justified by the requirement they fulfil.
        #
        # #2349: the pair is deliberately untagged (``ArchitectureElement``,
        # not ``ArchitectureElement:function``) so it matches every element
        # type a requirement can be satisfied by — subsystem, component,
        # function, and a future workspace-defined type. The untagged side is
        # the documented expand guarantee of the catalog: a pair without a
        # ``Typ:Subtag`` accepts the normalised base type, so the function case
        # #877 added is still covered. A tag is only for *narrowing* a type to
        # one sub-type, which is what ``performs`` does.
        "allowed_pairs": _pairs(
            ("Requirement", "Goal"),
            ("StakeholderNeed", "Goal"),
            ("Requirement", "ArchitectureElement"),
        ),
        "coverage_relevant": True,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "performs": {
        "label": {
            "de": {
                "downstream": "führt aus",
                "upstream": "wird ausgeführt von",
                "neutral": "Funktionszuordnung",
            },
            "en": {
                "downstream": "performs",
                "upstream": "is performed by",
                "neutral": "Function allocation",
            },
        },
        # #877 (Plan B B3-T3): the functional architecture layer. An element
        # (component/subsystem) *performs* a function; the function itself is
        # justified by an incoming ``satisfies`` from a Requirement, so this
        # edge carries no coverage obligation of its own.
        "allowed_pairs": _pairs(
            ("ArchitectureElement", "ArchitectureElement:function"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.8,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "realizes": {
        "label": {
            "de": {
                "downstream": "realisiert",
                "upstream": "wird realisiert durch",
                "neutral": "Realisierung",
            },
            "en": {
                "downstream": "realizes",
                "upstream": "is realized by",
                "neutral": "Realization",
            },
        },
        # The *realization* claim (a requirement realizes a Goal), deliberately
        # distinct from `satisfies`: it is not the coverage-relevant validation
        # edge, so the goal-satisfaction audit keys on `satisfies` alone.
        "allowed_pairs": _pairs(("Requirement", "Goal")),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.8,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "allocated-to": {
        "label": {
            "de": {
                "downstream": "ist zugewiesen an",
                "upstream": "erfüllt",
                "neutral": "Zuweisung",
            },
            "en": {
                "downstream": "is allocated to",
                "upstream": "fulfils",
                "neutral": "Allocation",
            },
        },
        # Arch->Arch is deliberately gone: it duplicated `decomposes`.
        "allowed_pairs": _pairs(("Requirement", "ArchitectureElement")),
        "coverage_relevant": True,
        "suspect_rule": "source_change_flags_target",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "grouped-in": {
        "label": {
            "de": {
                "downstream": "ist gruppiert in",
                "upstream": "enthält",
                "neutral": "Gruppenzugehörigkeit",
            },
            "en": {
                "downstream": "is grouped in",
                "upstream": "contains",
                "neutral": "Group membership",
            },
        },
        # P6 (V11): a requirement may be in several visual groups.
        "allowed_pairs": _pairs(("Requirement", "Group")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.2,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "verifies": {
        "label": {
            "de": {
                "downstream": "verifiziert",
                "upstream": "wird verifiziert von",
                "neutral": "Verifikation",
            },
            "en": {
                "downstream": "verifies",
                "upstream": "is verified by",
                "neutral": "Verification",
            },
        },
        "allowed_pairs": _pairs(
            ("TestCase", "Requirement"),
            ("TestCase", "ArchitectureElement"),
        ),
        "coverage_relevant": True,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "validates": {
        "label": {
            "de": {
                "downstream": "validiert",
                "upstream": "wird validiert durch",
                "neutral": "Validierung",
            },
            "en": {
                "downstream": "validates",
                "upstream": "is validated by",
                "neutral": "Validation",
            },
        },
        # #878: validation of a StakeholderNeed by a TestCase. Deliberately
        # distinct from `verifies`, which runs against Requirement/Architecture
        # — this is the stakeholder-layer counterpart.
        "allowed_pairs": _pairs(("TestCase", "StakeholderNeed")),
        "coverage_relevant": True,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 1.0,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "decides": {
        "label": {
            "de": {
                "downstream": "entscheidet über",
                "upstream": "wird entschieden durch",
                "neutral": "Entscheidung",
            },
            "en": {
                "downstream": "decides",
                "upstream": "is decided by",
                "neutral": "Decision",
            },
        },
        "allowed_pairs": _pairs(("Adr", "*")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.3,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "mitigates": {
        "label": {
            "de": {
                "downstream": "mindert",
                "upstream": "wird gemindert durch",
                "neutral": "Risikominderung",
            },
            "en": {
                "downstream": "mitigates",
                "upstream": "is mitigated by",
                "neutral": "Mitigation",
            },
        },
        "allowed_pairs": _pairs(
            ("Risk", "Requirement"),
            ("Risk", "ArchitectureElement"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.5,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    # Plan F F1.1-T2 (ENT-F1 = b): the Issue/Risk vocabulary as own built-ins.
    # `blocked-by` is the upstream label of `blocks`, `mitigated-by` the
    # upstream label of `mitigates`, and `caused-by`/`related-to` stay aliases
    # of `references` -- none of them needs a type of its own.
    "blocks": {
        "label": {
            "de": {
                "downstream": "blockiert",
                "upstream": "wird blockiert durch",
                "neutral": "Blockade",
            },
            "en": {
                "downstream": "blocks",
                "upstream": "is blocked by",
                "neutral": "Blocker",
            },
        },
        "allowed_pairs": _pairs(("Issue", "*")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.5,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "resolves": {
        "label": {
            "de": {
                "downstream": "löst",
                "upstream": "wird gelöst durch",
                "neutral": "Lösung",
            },
            "en": {
                "downstream": "resolves",
                "upstream": "is resolved by",
                "neutral": "Resolution",
            },
        },
        "allowed_pairs": _pairs(("*", "Issue")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.3,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "threatens": {
        "label": {
            "de": {
                "downstream": "bedroht",
                "upstream": "wird bedroht durch",
                "neutral": "Bedrohung",
            },
            "en": {
                "downstream": "threatens",
                "upstream": "is threatened by",
                "neutral": "Threat",
            },
        },
        "allowed_pairs": _pairs(("Risk", "*")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.5,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    # Plan F F2-T3 (ADR-026, spec §5): exactly three new link types for the
    # document artifact — no matrix extension. ``documented-in`` records
    # provenance, ``evidences`` is the non-test evidence edge (test coverage
    # stays exclusively ``verifies``), and ``depends-on`` orders WorkItems
    # (inert until F3 ships the WorkItem artifact).
    #
    # The kind restriction of ``evidences`` (Conclusion/Review/AuditReport) is a
    # ``Document:<kind>`` tag in the generic sub-type register
    # (``link_types.catalog.SUBTYPE_FIELDS``, Plan B B3-T2) — never a second
    # validation rule.
    "documented-in": {
        "label": {
            "de": {
                "downstream": "dokumentiert in",
                "upstream": "dokumentiert",
                "neutral": "Dokumentation",
            },
            "en": {
                "downstream": "documented in",
                "upstream": "documents",
                "neutral": "Documentation",
            },
        },
        "allowed_pairs": _pairs(
            ("Requirement", "Document"),
            ("StakeholderNeed", "Document"),
            ("ArchitectureElement", "Document"),
            ("Adr", "Document"),
            ("Risk", "Document"),
            ("Issue", "Document"),
            ("Goal", "Document"),
            # Issue #2443: a ChangeRequest is a CCB record about the artifacts
            # it changes, so it documents itself in a Document like every other
            # artifact. Additive to the shipped list.
            ("ChangeRequest", "Document"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.3,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "evidences": {
        "label": {
            "de": {
                "downstream": "belegt",
                "upstream": "wird belegt durch",
                "neutral": "Beleg",
            },
            "en": {
                "downstream": "evidences",
                "upstream": "is evidenced by",
                "neutral": "Evidence",
            },
        },
        # Only the document kinds that state a result — a Spec/Plan/Concept is
        # not evidence. The tag is lower-cased like every stored sub-type value.
        "allowed_pairs": _pairs(
            ("Document:conclusion", "Requirement"),
            ("Document:conclusion", "ArchitectureElement"),
            ("Document:conclusion", "StakeholderNeed"),
            ("Document:review", "Requirement"),
            ("Document:review", "ArchitectureElement"),
            ("Document:review", "StakeholderNeed"),
            ("Document:auditreport", "Requirement"),
            ("Document:auditreport", "ArchitectureElement"),
            ("Document:auditreport", "StakeholderNeed"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.5,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    # Ordering edge of the WorkItem layer (F3): step B needs step A, also across
    # documents. Shipped now so F3 only has to make WorkItem linkable; until
    # then the pair can never match, which is inert, not an error.
    "depends-on": {
        "label": {
            "de": {
                "downstream": "hängt ab von",
                "upstream": "ist Voraussetzung für",
                "neutral": "Abhängigkeit",
            },
            "en": {
                "downstream": "depends on",
                "upstream": "is prerequisite for",
                "neutral": "Dependency",
            },
        },
        "allowed_pairs": _pairs(("WorkItem", "WorkItem")),
        "coverage_relevant": False,
        "suspect_rule": "target_change_flags_source",
        "impact_weight": 0.5,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "references": {
        "label": {
            "de": {
                "downstream": "verweist auf",
                "upstream": "wird referenziert von",
                "neutral": "Verweis",
            },
            "en": {
                "downstream": "references",
                "upstream": "is referenced by",
                "neutral": "Reference",
            },
        },
        # Replaces documents/traces/uses-term. The target list is data, not a
        # fixed triple: the GitHub/Jira spec appends {"*", "ExternalRef"} here
        # with a one-row data migration and no validator change. GlossaryTerm
        # and Icd only become reachable once the Datenmodell-Konsolidierung
        # spec has given them Artifact rows — until then the pair simply never
        # matches, which is inert, not an error.
        #
        # Goal / MainGoal / Interview are wildcards on *both* sides, unlike the
        # reference entities above. They are shipped, user-authored endpoints:
        # fix #237 exists solely so a Goal/MainGoal id resolves in
        # TraceLinkService._resolve_artifact_id, and no production code writes
        # these links — the user picks both endpoints through the generic
        # trace-link REST/MCP surface, in either direction (see
        # mcp_server/tests/test_traceability_link_issue264.py, which pins Goal
        # as source *and* as target). They are regular built-ins, not
        # grandfathered legacy: see link_types/grandfathered.py for the four
        # pairs that are legacy-only on purpose.
        #
        # Issue is a wildcard on both sides for the same reason, added for the
        # same reason one step later: it was the one grandfathered triple with
        # no built-in successor at all (55 rows of `Issue --traces-->
        # ArchitectureElement` in the inventory), so a fresh tenant could not
        # link an Issue to anything — including via `seed_toothbrush`, the
        # app's own seeder. Issue links are user-authored through the generic
        # trace-link surface in either direction, exactly like Goal's.
        "allowed_pairs": _pairs(
            ("*", "GlossaryTerm"),
            ("*", "Diagram"),
            ("*", "Icd"),
            ("*", "Goal"),
            ("Goal", "*"),
            ("*", "MainGoal"),
            ("MainGoal", "*"),
            ("*", "Interview"),
            ("Interview", "*"),
            ("*", "Issue"),
            ("Issue", "*"),
            # Plan F F2-T3: Document is a reference endpoint in both directions,
            # additive to the shipped list (spec §5). Distinct from
            # ``documented-in`` (provenance) and ``evidences`` (result edge).
            ("Document", "*"),
            ("*", "Document"),
            # Issue #2329: the TestPlan links N:M to the TestCases it governs
            # and to the Requirements/Baselines it covers. ``references`` is
            # the generic artifact edge, so a wildcard on both sides is the
            # semantic fit (and what Document/Issue/Goal already do).
            ("TestPlan", "*"),
            ("*", "TestPlan"),
            # Plan F F3-T3 (spec §5): a WorkItem references anything (replaces
            # the concept's ``implements``/``traces``, which stay aliases of
            # ``references``). WorkItem is only a *source* here; the target side
            # stays whatever the other pairs already accept.
            ("WorkItem", "*"),
            # Issue #2443: ChangeRequest was in no link type at all, so a CCB
            # record could not be wired to the artifacts/baselines it changes.
            # Source-only wildcard, same shape as Issue/Goal/WorkItem: the
            # change request points at its affected items, not the other way.
            ("ChangeRequest", "*"),
        ),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.2,
        "manual_creatable": True,
        "system_owned": False,
        "active": True,
        "built_in": True,
    },
    "diagram-ref": {
        "label": {
            "de": {
                "downstream": "stellt dar",
                "upstream": "wird dargestellt in",
                "neutral": "Diagrammbezug",
            },
            "en": {
                "downstream": "depicts",
                "upstream": "is depicted in",
                "neutral": "Diagram reference",
            },
        },
        "allowed_pairs": _pairs(("Diagram", "*")),
        "coverage_relevant": False,
        "suspect_rule": "none",
        "impact_weight": 0.2,
        # Reconciler-owned (diagram.traceability_connector.sync_node_links).
        # A hand-authored one is silently deleted on the diagram's next
        # node_graph save, which looks like unexplained data loss.
        "manual_creatable": False,
        "system_owned": True,
        "active": True,
        "built_in": True,
    },
}


def builtin_definition(key: str) -> dict[str, Any]:
    """Return a deep copy of the built-in definition for *key*.

    Always a copy: the seed migration, provisioning and the reset endpoint all
    persist the result, and a shared mutable reference would let one tenant's
    edit leak into another's row.

    Raises:
        KeyError: *key* is not a built-in type.
    """
    return copy.deepcopy(BUILTIN_LINK_TYPES[key])


def builtin_pair_matrix() -> str:
    """Render the built-in ``allowed_pairs`` matrix, one line per link type.

    Derived from :data:`BUILTIN_LINK_TYPES` itself, so the text can never drift
    from the definitions the seed migration and workspace provisioning write.
    It is embedded in the OpenAPI description of the TraceLink request
    (issue #2349) so a client reads the matrix instead of guessing it from a
    validation error.

    This is the *built-in default*: a workspace may customize its catalog, and
    ``GET /api/v1/workspaces/{workspace_id}/link-type-definitions/`` serves the
    effective matrix of one workspace.
    """
    lines: list[str] = []
    for key in sorted(BUILTIN_LINK_TYPES):
        pairs = BUILTIN_LINK_TYPES[key]["allowed_pairs"]
        rendered = ", ".join(
            f"{pair['source_type']} -> {pair['target_type']}" for pair in pairs
        )
        lines.append(f"* {key}: {rendered}")
    return "\n".join(lines)
