"""
COMP-AS-019 ArtifactDiffService — Structured field-level diff for artifacts.

leaf_id : COMP-AS-019
req_id  : REQ-L2-AS-032 (diff calculation),
          REQ-L1-040 (visual artifact diff),
          REQ-L2-RF-014 (visual diff rendering support)

Provides structured JSON diff output comparing artifact field values between
two versions. Supports Requirement, ArchitectureElement, and TestCase entities.

Interface:
    IF-AS-EXT-IN-001: GET /artifacts/{id}/diff?from=v1&to=v2

Architecture decision (ADR-AS-019):
    Option (a) — single-row version model. Only the current entity state is
    stored; version 0 represents the creation baseline (no data). Historical
    snapshot reconstruction is not available for these types. The response
    includes a ``note`` field documenting this limitation when applicable.

    The diff computation logic (_compute_fields_diff) is separated from the
    data-fetching logic (_resolve_entity_snapshot) so that adding historical
    snapshot support later requires only implementing the snapshot resolver —
    the diff algorithm stays unchanged.

Amendment (Datenmodell-Konsolidierung Phase 5, Task 29 — Milestone M5):
    ``diff()`` and ``list_versions()`` are the **only** two entry points for
    every artifact type now: both read exclusively from the shared revision
    store, ``persistence.ArtifactVersion``
    (see :mod:`application.artifact_version_service`). The ADR-AS-019
    single-row limitation described by the issue #213 amendment below no
    longer applies to these two methods — every entry ``list_versions``
    returns has retrievable content, because every write records a real
    snapshot (Task 27). The per-type variants that used to exist for Diagram
    and GlossaryTerm (each reading the same store by hand) are gone; ICD's
    REST ``versions``/``diff`` actions were unified onto this same pair too.

    ``diff_for_entity``/``list_versions_for_entity`` are unaffected by this
    amendment — they still serve the handful of call sites (Adr, Risk, Issue)
    that address an entity by ``entity_id`` rather than ``artifact_id``, and
    the issue #213 amendment below still describes their behaviour. Goal and
    MainGoal keep their own lineage-anchored listing
    (``list_versions_for_goal``/``list_versions_for_main_goal``) — a different
    id space (lineage, not artifact).

    Cross-artifact point-in-time history remains the job of Baselines
    (:mod:`baseline`), and the append-only operation trail that of
    :mod:`audit`.

Amendment (issue #213 — applies to diff_for_entity/list_versions_for_entity only):
    The version number of a single-row type is ``AuditableModel.version``, an
    optimistic-lock counter — not a revision number. Originally *every*
    non-zero version resolved to the current row, so ``diff(1, 2)`` on an
    entity sitting at version 5 answered "no changes": the current state
    compared against itself. That is a wrong answer dressed as a correct one.

    Now only the current lock version resolves to a snapshot. Other non-zero
    versions resolve to ``None``, which surfaces as the ``note`` (from-side) or
    a ``NotFoundError`` (to-side), and version lists mark each entry with
    ``content_available``.

Diff library: Python stdlib ``difflib`` (no external dependency).
"""
from __future__ import annotations

import difflib
import json
import logging
from typing import Any
from uuid import UUID

from application.artifact_version_service import (
    ArtifactVersionService,
    json_safe,
    lineage_anchor_artifact_id,
)
from application.base import NotFoundError, ServiceBase
from application.models import Adr, Goal, Issue, MainGoal, Risk
from auth_tenancy.context import AuthContext
from baseline.state_capture import capture_envelope_fields
from link_types.catalog import normalize_artifact_type
from persistence.models import (
    ArchitectureElement,
    Artifact,
    GlossaryTerm,
    Requirement,
    StakeholderNeed,
    TestCase,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Field definitions per entity type
# ---------------------------------------------------------------------------

# Fields that contain Markdown / multiline text → line-level diff
# "payload" holds diagram source (Mermaid/PlantUML) — also line-diffed.
# "content" holds the aggregated MainGoal text (REQ-L2-TE-020) — same shape.
_TEXT_FIELDS = frozenset({"description", "payload", "content"})

# Fields that contain JSON-serialisable data → serialise before comparison
_JSON_FIELDS = frozenset({"steps"})

# Comparable fields per entity model
#
# Issue #767 (QA Audit Follow-up #737): ``status`` was listed here for the
# seven types below, but a workflow transition writes ``status`` via
# ``StateLifecycleManager._sync_status_mirror`` with a bare ``.update()`` that
# deliberately does NOT bump ``AuditableModel.version`` — see that method's
# docstring: "a workflow transition is not a content edit". This diff service
# resolves a version number to a *fixed* snapshot only for the single-row
# model's current lock version (ADR-AS-019 / issue #213 amendment), i.e. it
# assumes "version N" is immutable once assigned. ``status`` broke that
# assumption: two calls to diff(..., to_version=N) made at different times
# could disagree about "version N"'s content purely because a transition ran
# in between, with no version bump to signal the change.
#
# Fix: ``status`` is excluded from the version-bound diff for every type it
# would otherwise apply to, so the diffable field set here matches exactly
# the fields that are guaranteed to bump ``version`` when they change. Status
# history remains available separately via ``WorkflowHistoryEntry``
# (append-only, one row per transition) — that is the correct place to show
# "status changed from X to Y", not a content diff keyed on a lock counter
# that status changes never advance.
_ENTITY_FIELDS: dict[str, list[str]] = {
    "Requirement": [
        "title",
        "description",
        "category",
        "uid",
        "type",
        "rationale",
        "source",
        "acceptance_criteria",
        "acceptance_criteria_items",
        "level",
        "allocation_intent",
        "complexity_fibonacci",
        "verification_method",
    ],
    "ArchitectureElement": [
        "title",
        "description",
        "element_type",
        "uid",
        "parent_id",
        "asil_level",
        "make_or_buy",
    ],
    "TestCase": [
        "title",
        "description",
        "steps",
        "origin",
        "reviewed",
        "scenario_kind",
        "test_type",
    ],
    "StakeholderNeed": ["title", "description", "category", "moscow_priority"],
    "Adr": ["title", "description", "context", "decision", "consequences"],
    "Risk": [
        "title",
        "description",
        "category",
        "probability",
        "impact",
        "detection",
        "severity",
        "mitigation_strategy",
        "owner_name",
        "owner_user_id",
    ],
    "Issue": [
        "title",
        "description",
        "severity",
        "category",
        "assignee_id",
        "due_date",
        "tags",
    ],
    "GlossaryTerm": ["term", "definition", "synonyms", "abbreviation"],
    # REQ-142: Diagram records a real snapshot per content revision, unlike the
    # single-row entities above — served through the generic diff()/list_versions()
    # since Task 29 (Milestone M5).
    "Diagram": ["payload_format", "payload", "canvas_json"],
    # REQ-L2-TE-020: Goal/MainGoal use an immutable-row-per-version pattern
    # (list_versions_for_goal/list_versions_for_main_goal go through
    # GoalService/MainGoalService for that). The fields listed here are what
    # ``snapshot_fields`` records into the shared ArtifactVersion store, keyed
    # by the lineage's ``sequence_number`` on the sequence-1 Artifact.
    # ``diff_for_entity`` still only resolves v0 -> current (Goal.version is
    # the never-incremented optimistic-lock counter, not a revision number),
    # but ``diff_for_goal``/``diff_for_main_goal`` resolve the lineage anchor
    # and delegate to ``diff()``, so the real 1..N version history is
    # diffable. Issue #767: "status" excluded here too — same reasoning as
    # above.
    "Goal": ["title", "description"],
    "MainGoal": ["content", "source"],
    # Plan F F2-T4 / ADR-026 F-5: releasing a document records the approved
    # content as an ``ArtifactVersion`` snapshot, which is what makes "the
    # released state remains provable" true. ``snapshot_fields`` reads exactly
    # this table, so a missing entry would record an empty payload. ``frozen_at``
    # and ``frozen_fields`` are deliberately excluded: they are the freeze
    # bookkeeping, not document content, and would turn every release into a
    # diff of themselves. ``custom_fields`` lives on the backing Artifact and
    # is Loom-owned content (F-2): issue #2026 requires it to be snapshotted
    # and diffable just like the other Document fields.
    "Document": [
        "title",
        "description",
        "body",
        "kind",
        "doc_date",
        "custom_fields",
    ],
    # Plan F F3-T5: a work item records a content revision on create and on
    # every write, so ``/work-items/{id}/versions/`` and ``/diff/`` have a
    # payload to compare. ``status`` is deliberately absent — it lives in
    # ``WorkflowItemState`` and has no column on the row; including it would
    # snapshot ``None`` on both sides and never render a change.
    "WorkItem": [
        "kind",
        "ordinal",
        "title",
        "body",
        "progress",
        "blocked_reason",
        "next_action",
        "evidence_ref",
        "due_date",
        "exit_criteria",
    ],
    # Datenmodell-Konsolidierung Phase 5 (Task 27): these two types record
    # content revisions into ArtifactVersion and therefore need a field list —
    # `snapshot_fields()` reads exactly this table, so a missing entry would be
    # a silently empty snapshot. They have no `_ENTITY_MODELS` entry, so the
    # generic entity-diff dispatch is unaffected by their presence here.
    #
    # `icd_manager._record_artifact_revision` assembles the Icd payload itself
    # rather than calling `snapshot_fields` (Layer 1/Ext must not import
    # Layer 2, ADR-01), so this list and that dict literal have to stay in
    # lockstep — a field here that the writer never fills renders as
    # "changed to empty" on every comparison.
    #
    # `parameters_snapshot` (Task 28c-2) is the by-value rendering of the
    # structured IcdParameter child rows, which are current-state-only and
    # would otherwise be the one part of an ICD with no recoverable history.
    # The name deliberately differs from the `parameters` related manager:
    # `snapshot_fields`' plain `getattr` on that name would hand the store an
    # unserialisable manager object.
    #
    # One-time, expected consequence of adding it: `_compute_fields_diff`
    # unions the field names of both snapshots, so a key present only in the
    # newer one renders as `status: "added"`. The first diff after this
    # cut-over therefore shows `parameters_snapshot` as *added* on every ICD
    # that already had history. Inert — the older revision genuinely has no
    # recorded parameter set, and "added" is the honest rendering of that.
    "Icd": [
        "name",
        "direction",
        "interface_type",
        "semantic_description",
        "preconditions",
        "postconditions",
        "invariants",
        "parameters_snapshot",
    ],
    "ChangeRequest": [
        "title",
        "description",
        "impact_assessment",
        "change_reason",
        "assigned_reviewer_id",
        "impact_override_reason",
    ],
    # Issue #2329: the strategy artifact records a content revision on create
    # and on every write, so ``versions``/``diff`` need a payload. ``status`` is
    # deliberately absent: it lives in ``WorkflowItemState`` and has no column
    # on the row, so it would snapshot ``None`` on both sides forever.
    "TestPlan": [
        "title",
        "description",
        "test_levels",
        "entry_criteria",
        "exit_criteria",
        "risk_class",
        "environments",
    ],
}

_ENTITY_MODELS = {
    "Requirement": Requirement,
    "ArchitectureElement": ArchitectureElement,
    "TestCase": TestCase,
    "StakeholderNeed": StakeholderNeed,
    "Adr": Adr,
    "Risk": Risk,
    "Issue": Issue,
    "GlossaryTerm": GlossaryTerm,
    "Goal": Goal,
    "MainGoal": MainGoal,
}


# ---------------------------------------------------------------------------
# Version-list helpers (issue #213)
#
# ``version`` on AuditableModel is an optimistic-lock counter, not a revision
# number. Version-list entries therefore state explicitly whether a retrievable
# snapshot exists behind the number, so clients stop treating "v7" as "seven
# revisions I can open".
# ---------------------------------------------------------------------------


def creation_baseline_entry() -> dict[str, Any]:
    """Return the synthetic version-0 row (empty creation baseline).

    #272 (cluster 5, spec section 7.4.2 / decision D6): ``content_available``
    keeps its ``False`` value — it means "a stored ``ArtifactVersion`` payload
    exists behind this version number", and v0 is a *synthetic* row with no
    stored payload (``ArtifactVersionService.get_payload`` returns ``None``).
    Reporting ``True`` would deceive a client that binds an "open content"
    action to the flag.

    The additive ``is_creation_baseline`` key lets a client recognise this
    synthetic row unambiguously instead of inferring it from the flag. Every
    non-v0 producer must state ``False`` explicitly; see the module-level
    producers below (``ArtifactVersionService.list_revisions`` and
    ``_current_version_entry``) — the three sources together are the contract.
    """
    return {
        "version": 0,
        "label": "Creation baseline",
        "modified_at": None,
        # Version 0 is the empty "before creation" state: diffing *against* it
        # is supported, but there is no stored content to display.
        "content_available": False,
        #: #272: distinguishes the synthetic v0 row from a real revision.
        "is_creation_baseline": True,
    }


def _entity_timestamp(entity: Any) -> str | None:
    """Return the entity's last-modified timestamp as ISO-8601, if any."""
    for attr in ("updated_at", "modified_at"):
        value = getattr(entity, attr, None)
        if value is not None and hasattr(value, "isoformat"):
            return value.isoformat()
    return None


# ---------------------------------------------------------------------------
# ArtifactDiffService
# ---------------------------------------------------------------------------


class ArtifactDiffService(ServiceBase):
    """COMP-AS-019 — Structured field-level diff for artifacts.

    ``diff()``/``list_versions()`` serve every artifact type through the
    shared ``persistence.ArtifactVersion`` store (Task 29 — Milestone M5).
    Uses Python stdlib ``difflib`` for line-level text comparison.
    """

    def diff(
        self,
        artifact_id: UUID,
        from_version: int,
        to_version: int,
        ctx: AuthContext,
    ) -> dict[str, Any]:
        """Compute structured field-level diff between two revisions.

        Datenmodell-Konsolidierung Task 29 (Milestone M5): the **only**
        diff entry point for every artifact type. Both sides are resolved
        from the shared ``persistence.ArtifactVersion`` store via
        ``ArtifactVersionService`` — version 0 is the synthetic empty
        creation baseline, every other number must be a stored revision.

        Args:
            artifact_id: UUID of the Artifact (not the entity PK).
            from_version: Source version (0 = creation baseline / no data).
            to_version: Target version.
            ctx: Auth context for tenant scoping.

        Returns:
            Structured diff dict with ``from_version``, ``to_version``,
            ``entity_type``, ``fields`` list, and optional ``note``.

        Raises:
            NotFoundError: The artifact does not exist, or ``to_version`` has
                no stored revision.
        """
        self._set_tenant_context(ctx)

        artifact = Artifact.objects.filter(id=artifact_id).first()
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")

        # #737 / #816: _ENTITY_FIELDS keys on the plain type name, while a
        # pre-0093 TestCase row still carries its test type as the deprecated
        # "TestCase:Unit" sub-type suffix. Normalising is therefore still
        # required for legacy rows — no write path emits the suffix any more.
        entity_type = normalize_artifact_type(artifact.artifact_type)

        versions = ArtifactVersionService()
        from_snapshot = (
            {}
            if from_version == 0
            else versions.get_payload(artifact_id, from_version, ctx)
        )
        to_snapshot = (
            {}
            if to_version == 0
            else versions.get_payload(artifact_id, to_version, ctx)
        )

        if to_snapshot is None:
            raise NotFoundError(
                f"Version {to_version} not available for {entity_type} "
                f"artifact {artifact_id}"
            )

        note = None
        if from_snapshot is None:
            from_snapshot = {}
            note = f"Version {from_version} has no stored content."

        # Compute field-level diff
        fields = self._compute_fields_diff(from_snapshot, to_snapshot, entity_type)

        result: dict[str, Any] = {
            "from_version": from_version,
            "to_version": to_version,
            "entity_type": entity_type,
            "fields": fields,
        }
        if note is not None:
            result["note"] = note

        return result

    @staticmethod
    def _entity_to_snapshot(
        entity: Any, entity_type: str
    ) -> dict[str, Any]:
        """Extract comparable field values from an entity instance."""
        fields = _ENTITY_FIELDS.get(entity_type, [])
        snapshot: dict[str, Any] = {}
        for field_name in fields:
            value = json_safe(getattr(entity, field_name, None))
            if field_name == "steps" and value is not None:
                # Issue #1564: a legacy and a typed row that describe the same
                # scenario must diff as equal. An unparseable shape keeps its
                # raw value instead of failing the whole diff.
                from application.base import ValidationError
                from application.test_steps import normalize_steps

                try:
                    value = normalize_steps(value)
                except ValidationError:
                    pass
            # Serialise JSON fields to a stable string representation
            if field_name in _JSON_FIELDS and value is not None:
                value = json.dumps(value, sort_keys=True, ensure_ascii=False)
            snapshot[field_name] = value if value is not None else ""
        if fields:
            # ``custom_fields``/``owner``/``reporter``/``priority`` live on the
            # backing Artifact: a plain getattr would render them always empty.
            envelope = capture_envelope_fields(
                getattr(entity, "artifact_id", None),
                getattr(entity, "tenant_id", None),
            )
            for name, value in envelope.items():
                snapshot[name] = value if value is not None else ""
        return snapshot

    # ------------------------------------------------------------------
    # Diff computation (pure function — no DB access)
    # ------------------------------------------------------------------

    def _compute_fields_diff(
        self,
        from_data: dict[str, Any],
        to_data: dict[str, Any],
        entity_type: str,
    ) -> list[dict[str, Any]]:
        """Compare two snapshots field-by-field.

        Returns a list of field diff entries, each with:
          - ``name``: field name
          - ``status``: one of ``added``, ``removed``, ``modified``, ``unchanged``
          - ``from``: old value (absent for ``added``)
          - ``to``: new value (absent for ``removed``)
          - ``lines``: unified diff lines (only for text fields with changes)

        Issue #2026: for ``Document`` the MCP ``document.diff`` response is a
        delta, so entries whose value did not change are dropped. Every other
        artifact type keeps the historical ``unchanged`` entries in its
        published diff contract.
        """
        fields = _ENTITY_FIELDS.get(entity_type, [])
        drop_unchanged = entity_type == "Document"
        result: list[dict[str, Any]] = []

        all_field_names = list(
            dict.fromkeys(fields + list(from_data.keys()) + list(to_data.keys()))
        )

        for field_name in all_field_names:
            has_old = field_name in from_data
            has_new = field_name in to_data

            if not has_old and has_new:
                entry: dict[str, Any] = {
                    "name": field_name,
                    "status": "added",
                    "to": to_data[field_name],
                }
                result.append(entry)
                continue

            if has_old and not has_new:
                result.append(
                    {
                        "name": field_name,
                        "status": "removed",
                        "from": from_data[field_name],
                    }
                )
                continue

            if not has_old and not has_new:
                # Task 29 (M5): reachable when both snapshots are the empty
                # creation baseline ({}) — e.g. diff(0, 0) — for a field name
                # that only comes from the static _ENTITY_FIELDS list, not
                # from either actual snapshot. Nothing to compare; "unchanged"
                # with empty values is the honest rendering (both sides
                # genuinely have no content) — except for Document, whose
                # delta-only contract omits it (issue #2026).
                if drop_unchanged:
                    continue
                result.append(
                    {
                        "name": field_name,
                        "status": "unchanged",
                        "from": "",
                        "to": "",
                    }
                )
                continue

            old_val = from_data[field_name]
            new_val = to_data[field_name]

            # Normalise for comparison
            old_cmp = self._normalise(old_val)
            new_cmp = self._normalise(new_val)

            if old_cmp == new_cmp:
                if not drop_unchanged:
                    result.append(
                        {
                            "name": field_name,
                            "status": "unchanged",
                            "from": old_val,
                            "to": new_val,
                        }
                    )
            else:
                entry = {
                    "name": field_name,
                    "status": "modified",
                    "from": old_val,
                    "to": new_val,
                }
                # Line-level diff for text fields
                if field_name in _TEXT_FIELDS:
                    entry["lines"] = self._compute_line_diff(
                        str(old_val), str(new_val)
                    )
                result.append(entry)

        return result

    @staticmethod
    def _normalise(value: Any) -> str:
        """Normalise a value for comparison."""
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, sort_keys=True, ensure_ascii=False)
        return str(value).strip()

    @staticmethod
    def _compute_line_diff(old_text: str, new_text: str) -> list[str]:
        """Compute unified diff lines between two text blocks.

        Returns a list of diff lines with standard prefixes:
          ``-`` removed, ``+`` added, ``@@`` hunk header.
        """
        old_lines = old_text.splitlines(keepends=True)
        new_lines = new_text.splitlines(keepends=True)

        diff = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile="before",
                tofile="after",
                lineterm="",
            )
        )
        return [line.rstrip("\n") for line in diff]

    # ------------------------------------------------------------------
    # Version listing helper
    # ------------------------------------------------------------------

    def list_versions(
        self,
        artifact_id: UUID,
        ctx: AuthContext,
    ) -> list[dict[str, Any]]:
        """List an artifact's retrievable content revisions, oldest first.

        Datenmodell-Konsolidierung Task 29 (Milestone M5): one implementation
        for every artifact type. Every listed entry is a stored snapshot in
        ``persistence.ArtifactVersion``, so ``content_available`` is always
        ``True`` — the ADR-AS-019 single-row limitation (issue #213) is gone
        for this entry point.
        """
        self._set_tenant_context(ctx)

        if not Artifact.objects.filter(id=artifact_id).exists():
            raise NotFoundError(f"Artifact {artifact_id} not found")

        return [creation_baseline_entry()] + ArtifactVersionService().list_revisions(
            artifact_id, ctx
        )

    # ------------------------------------------------------------------
    # Entity-based version/diff helpers (no artifact FK required)
    # REQ-L1-090, REQ-L1-091, REQ-L1-095
    # ------------------------------------------------------------------

    def list_versions_for_entity(
        self,
        entity_type: str,
        entity_id: UUID,
        ctx: AuthContext,
    ) -> list[dict[str, Any]]:
        """List retrievable versions for an entity by type and ID.

        Works for entities with a ``version`` field but no artifact FK
        (ADR, Risk, Issue, GlossaryTerm). Returns the same shape as
        ``list_versions`` for consistency, including ``content_available``.
        """
        self._set_tenant_context(ctx)

        model_class = _ENTITY_MODELS.get(entity_type)
        if model_class is None:
            return [creation_baseline_entry()]

        entity = model_class.objects.filter(id=entity_id).first()
        if entity is None:
            raise NotFoundError(f"{entity_type} {entity_id} not found")

        versions = [creation_baseline_entry()]
        if hasattr(entity, "version"):
            versions.append(self._current_version_entry(entity))
        return versions

    def _current_version_entry(self, entity: Any) -> dict[str, Any]:
        """Build the "current state" row of a version list.

        The label deliberately omits the lock-counter value: rendering
        ``Current (v7)`` invited readers to assume seven retrievable
        revisions exist (issue #213). ``version`` is still returned because
        it is the addressing token for ``/diff/`` and for baseline pinning.

        #272: ``is_creation_baseline`` is stated explicitly (producer contract,
        spec section 7.4.2) — this row is the entity's live state, never the
        synthetic v0 row.
        """
        return {
            "version": self._current_lock_version(entity),
            "label": "Current",
            "modified_at": _entity_timestamp(entity),
            "content_available": True,
            "is_creation_baseline": False,
        }

    def diff_for_entity(
        self,
        entity_type: str,
        entity_id: UUID,
        from_version: int,
        to_version: int,
        ctx: AuthContext,
    ) -> dict[str, Any]:
        """Compute structured diff for an entity by type and ID.

        Works for entities with a ``version`` field but no artifact FK.
        Returns the same shape as ``diff`` for consistency.
        """
        self._set_tenant_context(ctx)

        if entity_type not in _ENTITY_FIELDS:
            raise NotFoundError(
                f"Diff not supported for entity type '{entity_type}'"
            )

        model_class = _ENTITY_MODELS.get(entity_type)
        if model_class is None:
            raise NotFoundError(f"Entity model for '{entity_type}' not found")

        entity = model_class.objects.filter(id=entity_id).first()
        if entity is None:
            raise NotFoundError(f"{entity_type} {entity_id} not found")

        # Resolve snapshots
        from_snapshot = self._resolve_entity_snapshot_for_entity(
            entity, entity_type, from_version
        )
        to_snapshot = self._resolve_entity_snapshot_for_entity(
            entity, entity_type, to_version
        )

        if to_snapshot is None:
            raise NotFoundError(
                f"Version {to_version} not available for {entity_type} "
                f"entity {entity_id}"
            )

        # Compute field-level diff
        fields = self._compute_fields_diff(
            from_snapshot or {},
            to_snapshot,
            entity_type,
        )

        result: dict[str, Any] = {
            "from_version": from_version,
            "to_version": to_version,
            "entity_type": entity_type,
            "fields": fields,
        }

        # Document limitation when historical data is not available
        if from_version > 0 and from_snapshot is None:
            result["note"] = (
                f"Historical version {from_version} is not available. "
                "Only the current state is stored. "
                "Use version 0 to compare against the creation baseline."
            )

        return result

    def _resolve_entity_snapshot_for_entity(
        self,
        entity: Any,
        entity_type: str,
        version: int,
    ) -> dict[str, Any] | None:
        """Resolve entity field values for a given version (no artifact FK).

        Version 0 → None (creation baseline, no data).
        Current lock version → current entity state (single-row model).
        Any other version → None (no snapshot stored — issue #213).

        Historical lock-counter values deliberately do **not** fall back to the
        current row. Doing so made the API answer "these two versions are
        identical" for writes it simply never stored, which is worse than
        admitting the snapshot is unavailable.
        """
        if version == 0:
            return None

        if version != self._current_lock_version(entity):
            return None

        return self._entity_to_snapshot(entity, entity_type)

    @staticmethod
    def _current_lock_version(entity: Any) -> int:
        """Return the entity's optimistic-lock counter, defaulting to 1.

        Legacy rows created before the counter was consistently maintained can
        carry ``None``; those are treated as version 1 so that the creation
        state stays addressable.
        """
        raw = getattr(entity, "version", None)
        return raw if isinstance(raw, int) else 1

    def list_versions_for_goal(self, lineage_id: UUID, ctx: AuthContext) -> list[dict[str, Any]]:
        """List all versions of a Goal lineage, chronologically (REQ-L2-TE-020, Task 6)."""
        from application.goal_service import GoalService

        return GoalService().list_versions(lineage_id, ctx)

    def list_versions_for_main_goal(
        self, workspace_id: UUID, ctx: AuthContext
    ) -> list[dict[str, Any]]:
        """List all MainGoal versions for a workspace, chronologically (Task 6)."""
        from application.main_goal_service import MainGoalService

        return MainGoalService().list_versions(workspace_id, ctx)

    def diff_for_goal(
        self,
        lineage_id: UUID,
        from_version: int,
        to_version: int,
        ctx: AuthContext,
    ) -> dict[str, Any]:
        """Compute a field-level diff between two versions of a Goal lineage.

        GH-1200: Goal is immutable-row-per-version — every edit writes a new
        Goal row *and* a new Artifact (``GoalService.create_version``), and the
        lineage's revisions are anchored on the sequence-1 Artifact's
        ``ArtifactVersion`` rows with ``revision == sequence_number``. Resolving
        that anchor and delegating to :meth:`diff` therefore gives Goal the same
        real 1..N history every other artifact type has, instead of the
        single-row ``diff_for_entity`` path that can only answer v0 -> current.

        Args:
            lineage_id: The ``lineage_id`` shared by every Goal version.
            from_version: Source revision (0 = empty creation baseline).
            to_version: Target revision (the lineage's ``sequence_number``).
            ctx: Auth context for tenant scoping.

        Returns:
            The same structured diff dict shape as :meth:`diff`.

        Raises:
            NotFoundError: The lineage has no version-1 Artifact, or a
                version has no stored revision.
        """
        self._set_tenant_context(ctx)

        anchor_artifact_id = lineage_anchor_artifact_id(Goal, lineage_id)
        if anchor_artifact_id is None:
            raise NotFoundError(f"Goal lineage {lineage_id} not found")

        return self.diff(anchor_artifact_id, from_version, to_version, ctx)

    def diff_for_main_goal(
        self,
        workspace_id: UUID,
        from_version: int,
        to_version: int,
        ctx: AuthContext,
    ) -> dict[str, Any]:
        """Compute a field-level diff between two versions of a MainGoal chain.

        GH-1200: MainGoal has no ``lineage_id`` column — its chain is the
        workspace itself, and ``sequence_number`` is unique per workspace
        (``uq_main_goal_workspace_sequence``). The revisions are anchored on the
        sequence-1 Artifact (``MainGoalService._create_row``), so the anchor is
        resolved by ``workspace_id`` and the diff delegates to :meth:`diff`.

        Args:
            workspace_id: The owning workspace (the MainGoal's "lineage").
            from_version: Source revision (0 = empty creation baseline).
            to_version: Target revision (the chain's ``sequence_number``).
            ctx: Auth context for tenant scoping.

        Returns:
            The same structured diff dict shape as :meth:`diff`.

        Raises:
            NotFoundError: The workspace has no version-1 Artifact, or a
                version has no stored revision.
        """
        self._set_tenant_context(ctx)

        anchor_artifact_id = lineage_anchor_artifact_id(
            MainGoal, workspace_id=workspace_id
        )
        if anchor_artifact_id is None:
            raise NotFoundError(
                f"MainGoal chain for workspace {workspace_id} not found"
            )

        return self.diff(anchor_artifact_id, from_version, to_version, ctx)


__all__ = [
    "ArtifactDiffService",
]
