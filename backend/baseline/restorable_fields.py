"""Plan F F4.1 — the single source of truth for what a baseline rollback may restore.

ADR-025 (additiver Baseline-Rollback) restores **only** the fields declared in
:data:`RESTORABLE_FIELDS`. Everything else a snapshot may carry is deliberately
out of scope, and :data:`NON_RESTORABLE` says why per field, so a reader never
has to infer the reason from the capture code.

The two lists answer two different questions:

* :data:`RESTORABLE_FIELDS` — **captured AND writable through a domain service**.
  These are exactly the keys an additive rollback (F4.4) writes back; a key that
  is captured but not writable here would be a rollback that silently does
  nothing, so the two are kept in lockstep by
  ``baseline.tests.test_state_capture_completeness_1374``.
* :data:`NON_RESTORABLE` — **captured-or-derived, but never written by a
  rollback**: identity (``uid``), governance (``status``), locking
  (``version``), derived values (``level``, ``suspect``, ``risk_score``,
  ``severity``), structural keys, state that only a dedicated lifecycle
  transition may change (``lifecycle_status`` via ``reactivate``), and — Plan F
  F4.4 — content a domain service accepts only through a path the rollback
  update contract cannot use (``level_source``, ``TestCase.origin``/
  ``reviewed``, ``Issue.assignee_id``/``assignee_changed_date``).

``RESTORABLE_FIELDS`` names **captured keys** (not model attribute names), so a
rollback can address the snapshot dict directly. The two differ in exactly one
published alias: ``Risk.owner_name`` is captured as ``owner`` (Attribut v3 WS7
#940 kept the published baseline key). Because the shared Artifact hull also
owns an ``owner`` key, the hull merge uses ``setdefault`` — for Risk the legacy
free-text owner wins and the Artifact-level Actor owner is not captured (see
the ``Risk.actor_owner`` entry in :data:`NON_RESTORABLE`).

Only one deliberate capture gap remains, and it is system-owned rather than
editable content:

* ``embedding_model`` — provenance of the embedding vector, system-owned.

No Django model is imported here: these are plain constants, so any layer
(service, REST, MCP) can import them without an app-load cycle.
"""
from __future__ import annotations

__all__ = ["NON_RESTORABLE", "RESTORABLE_FIELDS"]

#: Captured Artifact-hull keys (see ``state_capture._capture_items``) that a
#: rollback may write back through the type's domain service.
_ARTIFACT_HULL_RESTORABLE: tuple[str, ...] = (
    "owner",
    "reporter",
    "priority",
    "stakeholder",
    "custom_fields",
)

#: Captured hull keys that are structural rather than content.
_ARTIFACT_HULL_NON_RESTORABLE: dict[str, str] = {
    "artifact_type": "identity/type discriminator",
    "artifact_parent_id": "structural hierarchy, not additive content",
    # P1: persistent sibling ordering. Captured and diffed, but a rollback must
    # not silently reorder a tree; moves are explicit operations.
    "sort_key": "structural ordering, not additive content (P1)",
}

#: ``artifact_type -> captured keys a rollback may write back``.
#:
#: Only content a user can author and a domain service can write is listed.
#: Identity, governance, derived and locking keys live in NON_RESTORABLE.
RESTORABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "Requirement": (
        "title",
        "description",
        # #871/#583 and #1288/#1289 requirement attributes (Plan F F4.1).
        "rationale",
        "source",
        "acceptance_criteria",
        "acceptance_criteria_items",
        "category",
        "type",
        # P2 (V2): the allocation decision is editable content and
        # ``RequirementService.update_requirement`` accepts it, so a rollback
        # can restore it. ``tier_key`` is its derived counterpart and stays
        # NON_RESTORABLE (single writer: application.tier_compute).
        "allocation_intent",
        "complexity_fibonacci",
        "verification_method",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "StakeholderNeed": (
        "title",
        "description",
        "category",
        "moscow_priority",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "ArchitectureElement": (
        "title",
        "description",
        "element_type",
        # Captured as the FK's ``parent_id`` attname (a plain element UUID).
        "parent_id",
        "asil_level",
        "make_or_buy",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "TestCase": (
        "title",
        "description",
        "steps",
        "test_type",
        # #402: the nominal/off-nominal categorisation is editable content.
        # #424's ``origin`` (write-once provenance) and ``reviewed`` (changed
        # only through ``TestService.mark_reviewed``, which carries no
        # ``expected_version``) have no parameter on the update path a rollback
        # uses, so they stay in NON_RESTORABLE (Plan F F4.4).
        "scenario_kind",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "Adr": (
        "title",
        "description",
        "context",
        "decision",
        "consequences",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "Risk": (
        "title",
        "description",
        "category",
        "probability",
        "impact",
        "detection",
        "mitigation_strategy",
        # #1707: ``severity`` is a writable enum now, so a rollback must
        # restore it — leaving it out would keep the post-baseline value while
        # everything else is rewound, i.e. a half-restored snapshot. It is no
        # longer listed in NON_RESTORABLE ("derived (risk_score)"): the
        # score-derived value is only the *initial* value of a manual workspace.
        "severity",
        # Legacy published keys: ``owner`` is ``Risk.owner_name`` (WS7 #940),
        # ``owner_user_id`` is the User FK.
        "owner",
        "owner_user_id",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    "Issue": (
        "title",
        "description",
        "severity",
        "category",
        # Plan F F4.4: ``assignee_id``/``assignee_changed_date`` are owned by
        # ``IssueService.assign_issue`` (no ``expected_version``, and it stamps
        # the change date with "now"), so they stay in NON_RESTORABLE.
        "due_date",
        "tags",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    # Restored from the ``glossary_term`` entry, never from the bare ``item``
    # hull (see baseline.state_capture's module docstring).
    "GlossaryTerm": (
        "term",
        "definition",
        "synonyms",
        "abbreviation",
    ),
    # Plan F F2-T7 (ADR-026 §11): the Document artifact's authored content.
    # ``frozen_at``/``frozen_fields`` are release bookkeeping and stay
    # NON_RESTORABLE — a rollback must not move a document in or out of the
    # release freeze without going through the lifecycle transition.
    "Document": (
        "title",
        "description",
        "body",
        "kind",
        "doc_date",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
    # Issue #2329: the TestPlan strategy payload, all writable through
    # ``TestPlanService.update_test_plan``.
    "TestPlan": (
        "title",
        "description",
        "test_levels",
        "entry_criteria",
        "exit_criteria",
        "risk_class",
        "environments",
        *_ARTIFACT_HULL_RESTORABLE,
    ),
}

#: ``artifact_type -> {field: reason}`` — captured (or model-level) fields a
#: rollback must not write back, each with the reason it is excluded.
NON_RESTORABLE: dict[str, dict[str, str]] = {
    "Requirement": {
        "level": "derived (ADR-005)",
        "level_source": (
            "only writable together with the derived 'level' via "
            "RequirementService.set_manual_level (ADR-005); Plan F F4.4"
        ),
        "tier_key": (
            "derived leaf-relative tier ladder key (P2 V4); single writer "
            "application.tier_compute"
        ),
        "released_tier_key": (
            "ADR-028 D11 release pin; the release path is its only writer and "
            "the baseline reads it in preference to tier_key"
        ),
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "suspect": "derived",
        "lifecycle_status": "via reactivate",
        "embedding_model": "system-owned (embedding provenance)",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "StakeholderNeed": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "suspect": "derived",
        "lifecycle_status": "via reactivate",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "ArchitectureElement": {
        "uid": "identity",
        "version": "optimistic lock",
        "suspect": "derived",
        "lifecycle_status": "via reactivate",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "TestCase": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "suspect": "derived",
        "lifecycle_status": "via reactivate",
        "origin": "write-once provenance (#424); no update-service parameter",
        "reviewed": (
            "changed only through TestService.mark_reviewed (#424), which "
            "carries no expected_version; Plan F F4.4"
        ),
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "Adr": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "lifecycle_status": "via reactivate",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "Risk": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "risk_score": "derived (probability x impact)",
        "lifecycle_status": "via reactivate",
        # Documented capture gap, not a captured key: the shared Artifact hull's
        # Actor ``owner`` is suppressed for Risk by the ``setdefault`` merge
        # because the published ``owner`` key already carries ``Risk.owner_name``
        # (WS7 #940). A rollback therefore cannot restore the Actor owner.
        "actor_owner": "key occupied by owner_name; actor owner not captured",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "Issue": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "lifecycle_status": "via reactivate",
        "assignee_id": (
            "changed only through IssueService.assign_issue (no "
            "expected_version); Plan F F4.4"
        ),
        "assignee_changed_date": (
            "assign_issue stamps the current time; a historical value has no "
            "service path; Plan F F4.4"
        ),
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "GlossaryTerm": {
        "version": "optimistic lock",
        "lifecycle_status": "via reactivate",
        "artifact_type": "identity/type discriminator",
    },
    "Document": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "lifecycle_status": "via reactivate",
        # F-1/F-5: the freeze is entered/left only through the lifecycle
        # transition (DocumentService.transition_status), never by a rollback.
        "frozen_at": "release bookkeeping (freeze F-1), set by the transition",
        "frozen_fields": "release bookkeeping (freeze F-1), set by the transition",
        # Phase G / #1374 S3: ownership, source binding and projection hashes
        # are written by import/adopt/confirm only. A rollback that wrote them
        # back would forge provenance or make a client believe a file matches.
        "owner_mode": "dual-source governance, set by adoption",
        "source_path": "source binding, set by import/adoption",
        "source_sha256": "source binding, set by import/adoption",
        "projection_mode": "projection governance, set by adoption",
        "projected_sha256": "projection bookkeeping, set by confirm",
        "projected_version": "projection bookkeeping, set by confirm",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
    "TestPlan": {
        "status": "workflow governance",
        "uid": "identity",
        "version": "optimistic lock",
        "lifecycle_status": "via reactivate",
        **_ARTIFACT_HULL_NON_RESTORABLE,
    },
}
