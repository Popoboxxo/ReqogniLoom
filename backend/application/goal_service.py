"""
GoalService — Goal CRUD with lineage-based versioning (Variante A).

leaf_id : (Task 4 of feat/ziele-hauptziel-design)
req_id  : REQ-L2-TE-020

Every edit of a Goal creates a brand-new ``Goal`` row (and a brand-new
dedicated ``Artifact`` row) instead of mutating the existing one in place.
All versions of the same logical goal share a ``lineage_id``; the
``sequence_number`` is a per-lineage monotonic counter starting at 1.

Mirrors RiskService.create_risk's Artifact + workflow-init + audit + event
pattern (backend/application/risk_service.py), adapted for lineage-based
versioning instead of in-place update.

Feature gate: the whole Goal feature is gated by ``Workspace.goals_enabled``
(default False, added in Task 2 / commit f419a23). ``create_version`` raises
``PermissionDeniedError`` when the flag is off (#271 item 4 — this is an
authorization concern, not input validation). AI-specific generation is gated
separately by ``Workspace.goals_ai_enabled`` — out of scope here, enforced by
whichever AI-derivation service consumes GoalService in a later task.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from django.db import IntegrityError, transaction

from application.artifact_service import _clean_custom_fields
from application.artifact_version_service import (
    ArtifactVersionService,
    lineage_anchor_artifact_id,
    snapshot_fields,
)
from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.models import DomainEventOutbox, Goal
from persistence.models import Artifact, Tenant, User, Workspace
from persistence.transactions import atomic_transaction
from workflow import state_reader

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET
from application.reaction_rules.writes import (
    after_rules,
    attribute_values,
    before_delete,
    carried_values,
    updated_names,
    note_write,
    rule_write,
)


def _lookup_username(user_id: Any) -> str:
    """Return the username for a creator, falling back to the user id as text."""
    try:
        username = (
            User.objects.filter(id=user_id)
            .values_list("username", flat=True)
            .first()
        )
    except (TypeError, ValueError):
        username = None
    if isinstance(username, str) and username.strip():
        return username.strip()
    return str(user_id)


def _creator_display_name(ctx) -> str:
    """Human-readable attribution for the legacy ``created_by_name`` column."""
    label = getattr(ctx, "agent_label", "")
    if (
        getattr(ctx, "is_agent", False) is True
        and isinstance(label, str)
        and label.strip()
    ):
        return label.strip()
    user_id = getattr(ctx, "user_id", None)
    if user_id is not None:
        return _lookup_username(user_id)
    return str(user_id) if user_id is not None else ""


logger = logging.getLogger(__name__)

#: Sentinel distinguishing "custom_fields omitted" from "clear to {}".

#: SA-16 analogue (AUD-2026-09-281): how often ``create_version`` re-reads the
#: next sequence_number after losing the ``uq_goal_lineage_sequence`` race.
#: Each retry only loses to a *committed* concurrent insert, so N attempts
#: tolerate N-1 simultaneous creators; beyond that the write is a genuine
#: fault, not contention worth spinning on. Mirrors
#: ``application.main_goal_service._SEQUENCE_ALLOCATION_ATTEMPTS``.
_SEQUENCE_ALLOCATION_ATTEMPTS = 5

#: Name of the UNIQUE constraint the retry loop below is allowed to absorb.
#: Any other IntegrityError (an unrelated FK/NOT NULL violation, ...) must
#: propagate immediately instead of being retried for a collision that can
#: never resolve itself.
_SEQUENCE_CONSTRAINT_NAME = "uq_goal_lineage_sequence"


def _is_sequence_number_collision(exc: IntegrityError) -> bool:
    """Return True only if *exc* came from the Goal sequence-number UNIQUE constraint.

    Prefers psycopg2's structured diagnostics (``exc.__cause__.diag``), which
    a real Postgres driver populates and unrelated error text cannot spoof.
    Falls back to matching the constraint name in ``str(exc)`` for tests / a
    mocked driver that raises a bare ``IntegrityError``.
    """
    diag = getattr(exc.__cause__, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name is not None:
        return constraint_name == _SEQUENCE_CONSTRAINT_NAME
    return _SEQUENCE_CONSTRAINT_NAME in str(exc)

# Fallbacks for the ``goal_default`` preset's states (workflow/definition_store.py).
# Only used when a workspace has no Goal workflow document at all — every code
# path that can resolve the workspace's actual definition prefers that, so a
# customised state machine (ADR-06) keeps working.
DRAFT_STATE = "Entwurf"
APPROVED_STATE = "Freigegeben"
ARCHIVED_STATE = "Archiviert"


class GoalService(ServiceBase):
    """Goal CRUD with lineage-based, immutable-row-per-version storage.

    leaf_id : (Task 4 of feat/ziele-hauptziel-design)
    req_id  : REQ-L2-TE-020
    """

    @atomic_transaction
    @rule_write()
    def create_version(
        self,
        *,
        workspace_id: uuid.UUID,
        title: str,
        description: str | None = None,
        lineage_id: uuid.UUID | None = None,
        ctx: Any,
        custom_fields: dict | None = None,
    ) -> dict:
        """Create a new Goal version, starting or continuing a lineage.

        Args:
            workspace_id: Target workspace UUID.
            title: Goal title.
            description: Optional goal description. ``None`` (omitted) inherits
                the description of the lineage's latest version when appending
                to an existing lineage; an explicit ``""`` still clears it.
                A brand-new lineage with no description defaults to ``""``.
            lineage_id: When ``None``, starts a brand-new lineage (sequence
                1). When given, appends the next version to that lineage.
            ctx: Resolved AuthContext.
            custom_fields: REQ-L2-AS-037 extended attributes persisted on the
                dedicated backing Artifact of this version.

        Returns:
            dict with the persisted Goal's id, lineage_id, sequence_number,
            title, description, custom_fields and status.

        Raises:
            PermissionDeniedError: ``Workspace.goals_enabled`` is False.
            ValidationError: ``title`` is empty.
            NotFoundError: Tenant or Workspace not found.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        if not title:
            raise ValidationError("Goal title is required")

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        workspace = Workspace.objects.filter(id=workspace_id, tenant_id=ctx.tenant_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        # Feature gate (Global Constraint, Task 2/f419a23): the entire Goal
        # feature is off by default and must be explicitly enabled per
        # workspace. Checked here (the sole write path) rather than in every
        # read method, mirroring the absence of any comparable feature-toggle
        # gate on RiskService's read methods (list_risks/get_risk are
        # ungated; only the mutating create/update/delete paths enforce
        # preconditions such as role and validation).
        if not workspace.goals_enabled:
            # Feature-gate/authorization concern, not input validation (#271
            # item 4): the caller is not permitted to use this feature for
            # this workspace, regardless of how well-formed the request is.
            raise PermissionDeniedError(
                f"Goals are not enabled for workspace {workspace_id}"
            )

        if lineage_id is None:
            resolved_lineage_id = uuid.uuid4()
        else:
            resolved_lineage_id = lineage_id

        # AUD-2026-09-281: the next sequence number is derived from a
        # ``MAX(sequence_number) + 1`` read. ``select_for_update`` serialises
        # writers that contend on the lineage's current row, but it cannot
        # serialise the first-ever insert (no row to lock) and a concurrent
        # INSERT of the *next* row is not covered by a lock on the old one.
        # The authoritative guard is therefore the ``uq_goal_lineage_sequence``
        # UNIQUE constraint; the loop below absorbs its IntegrityError by
        # re-reading the maximum. Only a collision matched to THIS constraint
        # is absorbed -- any other IntegrityError propagates immediately.
        last_error: IntegrityError | None = None
        goal: Goal | None = None
        artifact: Artifact | None = None
        sequence_number = 1
        previous: Goal | None = None
        for _ in range(_SEQUENCE_ALLOCATION_ATTEMPTS):
            if lineage_id is not None:
                last = (
                    Goal.objects.select_for_update()
                    .filter(
                        workspace_id=workspace.id,
                        lineage_id=resolved_lineage_id,
                    )
                    .order_by("-sequence_number")
                    .first()
                )
                if last is None:
                    # Issue #270 finding 4: an unknown lineage_id used to
                    # silently start a *second* lineage at sequence 1 under the
                    # caller's UUID. Clients that mistakenly pass a Goal
                    # *version* id then get a response whose lineage_id equals
                    # that version id and believe the lineage changed. Fail
                    # loudly instead, and name the real lineage when the UUID
                    # is recognisably a Goal id.
                    raise NotFoundError(
                        self._unknown_lineage_message(workspace.id, lineage_id)
                    )
                previous = last
                sequence_number = last.sequence_number + 1
                # #2023: a new version of an existing lineage inherits the
                # latest version's description when the caller omitted it.
                # ``GoalService.update`` already does this at its call site;
                # this seam covers every other caller (MCP goal.create_version,
                # interview adapter, direct service use). An explicit ``""``
                # is still written verbatim, so clearing stays possible.
                resolved_description = (
                    last.description if description is None else description
                )
            else:
                sequence_number = 1
                # No predecessor to inherit from — keep the historical default.
                resolved_description = "" if description is None else description

            try:
                with transaction.atomic():
                    cleaned = _clean_custom_fields(custom_fields)
                    carried = (
                        {"custom_fields": cleaned}
                        if previous is None or previous.artifact is None
                        else carried_values(previous.artifact, cleaned)
                    )
                    artifact_candidate = Artifact.objects.create(
                        tenant=tenant,
                        workspace=workspace,
                        artifact_type="Goal",
                        **carried,
                    )
                    # Datenmodell-Konsolidierung: `status` is no longer written
                    # explicitly -- WorkflowItemState.current_state (seeded
                    # below from the workflow definition's initial_state) is
                    # the authority; the model field's own default ("Entwurf")
                    # keeps the column non-null until it is dropped (Task 12).
                    goal_candidate = Goal(
                        artifact=artifact_candidate,
                        tenant_id=tenant.id,
                        workspace_id=workspace.id,
                        lineage_id=resolved_lineage_id,
                        sequence_number=sequence_number,
                        title=title,
                        description=resolved_description,
                        created_by_name=_creator_display_name(ctx),
                    )
                    goal_candidate.save()
                # Assign only AFTER the atomic block committed: on an
                # IntegrityError the savepoint rolls the row back, so a
                # candidate captured inside the block must not leak out as
                # "the goal was created" (that turned a bounded-retry
                # exhaustion into a downstream NotFoundError instead of the
                # real IntegrityError).
                artifact = artifact_candidate
                goal = goal_candidate
                break
            except IntegrityError as exc:
                if not _is_sequence_number_collision(exc):
                    # Not our race -- an unrelated constraint violation must not
                    # be silently retried and re-raised as a lost race.
                    raise
                last_error = exc
                logger.info(
                    "GoalService: sequence_number=%s already taken for "
                    "lineage=%s, retrying with a freshly read maximum",
                    sequence_number,
                    resolved_lineage_id,
                )

        if goal is None:
            assert last_error is not None  # loop body either returns/breaks or sets it
            raise last_error
        assert artifact is not None  # set in the same successful iteration as goal

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): anchor the lineage's
        # revisions on the sequence-1 Artifact so `list_revisions(anchor)`
        # returns the whole lineage. Recording against goal.artifact_id would
        # store one revision per Artifact (a new one is created above for every
        # version), which is storage without history. The revision number is
        # the lineage's own sequence_number, not an auto-allocated counter.
        anchor_artifact_id = (
            goal.artifact_id
            if sequence_number == 1
            else lineage_anchor_artifact_id(Goal, resolved_lineage_id)
        )
        if anchor_artifact_id is None:
            anchor_artifact_id = goal.artifact_id
        ArtifactVersionService().record(
            anchor_artifact_id,
            snapshot_fields(goal, "Goal"),
            ctx,
            revision=sequence_number,
        )

        # Initialize workflow state (best-effort, mirrors RiskService).
        # Absent a provisioned WorkflowEngineDefinition for this
        # workspace/item_type (only backfilled for pre-existing workspaces
        # via migration 0012), this is a silent no-op — the Goal has no
        # WorkflowItemState row and the still-present `status` column (via
        # the model default above) is the fallback the dict below reads.
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[goal.id],
                item_type="Goal",
                workspace_id=workspace.id,
                ctx=ctx,
            )
        except Exception:
            # WARNING (not DEBUG, unlike the sibling Adr/Risk/Issue services):
            # Goal has no WorkflowItemState backfill, so a row stranded here
            # can never self-heal (transition() requires an existing row) and
            # would silently drop out of list_current's archive exclusion,
            # list_effective and MainGoalService.get_current.
            logger.warning(
                "GoalService: workflow init skipped for goal=%s", goal.id, exc_info=True
            )

        self._audit(
            ctx=ctx, operation="create", entity_type="Goal", entity_id=goal.id
        )
        # Plan A, T-A2-4: a version appended to an EXISTING lineage is an
        # update of that goal (``create_version`` also backs GoalService.update,
        # which delegates here) -- sequence 1 is the creation. One event per
        # mutation, so the index hook never sees the same row twice.
        self._emit_event(
            self._make_event(
                event_type=(
                    DomainEventOutbox.EventType.GOAL_CREATED
                    if sequence_number == 1
                    else DomainEventOutbox.EventType.GOAL_UPDATED
                ),
                entity_id=goal.id,
                workspace_id=workspace.id,
                payload={
                    "title": title,
                    "lineage_id": str(resolved_lineage_id),
                    "sequence_number": sequence_number,
                },
            )
        )

        note_write(
            ctx,
            goal,
            "Goal",
            {} if previous is None else attribute_values(previous),
            updated_names(
                {"title": title, "description": description},
                custom_fields=custom_fields or {},
            ),
        )
        answer = {
            "id": str(goal.id),
            # Artifact backing PK (Variante A: one dedicated Artifact per Goal
            # version). Exposed so callers that need the Artifact row -- e.g.
            # InterviewSessionArtifact provenance / TraceLink endpoints --
            # never have to re-derive it from the Goal row id.
            "artifact_id": str(goal.artifact_id),
            "lineage_id": str(goal.lineage_id),
            "sequence_number": goal.sequence_number,
            "title": goal.title,
            "description": goal.description,
            # REQ-L2-AS-037 / Epic #934 WS1: Goals carry a dedicated Artifact
            # per version; its custom_fields map must round-trip on the wire.
            "custom_fields": dict(artifact.custom_fields or {}),
            # Datenmodell-Konsolidierung Phase 1 (Task 12): the `status`
            # column is dropped, so a Goal with no WorkflowItemState row yet
            # (e.g. workflow-init above was a silent no-op) can no longer
            # fall back to it — it reports the goal_default preset's initial
            # state instead (documented, reviewed data-loss tradeoff, see
            # Task 12 report Finding 2). Several MCP tools
            # (goal.create/goal.create_version) return this dict straight to
            # the wire without a serializer fallback in between.
            "status": state_reader.current_state("Goal", goal.id)
            or state_reader.initial_state("Goal"),
        }
        after_rules(
            lambda: answer.update(
                title=goal.title,
                description=goal.description,
                custom_fields=dict(goal.artifact.custom_fields or {}),
            )
        )
        return answer

    @staticmethod
    def _unknown_lineage_message(
        workspace_id: uuid.UUID, lineage_id: uuid.UUID
    ) -> str:
        """Build the NotFoundError message for an unknown ``lineage_id``.

        Adds a hint when the supplied UUID is in fact a Goal *version* id —
        the mix-up issue #270 finding 4 reported.
        """
        message = f"Goal lineage {lineage_id} not found in workspace {workspace_id}"
        stray = Goal.objects.filter(id=lineage_id, workspace_id=workspace_id).first()
        if stray is not None:
            message += (
                f" — {lineage_id} is the id of Goal version v"
                f"{stray.sequence_number}; its lineage_id is {stray.lineage_id}"
            )
        return message

    def get(self, goal_id: uuid.UUID, ctx: Any) -> Goal:
        """Fetch a single Goal version (tenant-scoped).

        Args:
            goal_id: UUID of the Goal row to retrieve.
            ctx: Resolved AuthContext.

        Returns:
            Goal ORM instance.

        Raises:
            NotFoundError: No such Goal in the active tenant.
        """
        self._set_tenant_context(ctx)
        goal = Goal.objects.filter(id=goal_id, tenant_id=ctx.tenant_id).first()
        if goal is None:
            raise NotFoundError(f"Goal {goal_id} not found")
        return goal

    def list_versions(self, lineage_id: uuid.UUID, ctx: Any) -> list[dict]:
        """Return all versions of a Goal lineage, oldest first.

        Args:
            lineage_id: The lineage UUID shared by all versions.
            ctx: Resolved AuthContext.

        Returns:
            List of dicts, one per version, ordered by sequence_number.
        """
        self._set_tenant_context(ctx)
        qs = list(
            Goal.objects.filter(
                lineage_id=lineage_id, tenant_id=ctx.tenant_id
            ).order_by("sequence_number")
        )
        # Batch-resolve status for the whole lineage in one query instead of
        # one engine lookup per version (N+1 avoidance). Falls back to the
        # goal_default preset's initial state (not the dropped `status`
        # column, Task 12) for any version with no WorkflowItemState row.
        status_map = state_reader.current_states("Goal", [g.id for g in qs])
        goal_initial_state = state_reader.initial_state("Goal")
        return [
            {
                "id": str(g.id),
                "version": g.sequence_number,
                "sequence_number": g.sequence_number,
                "label": f"v{g.sequence_number}",
                "title": g.title,
                "status": status_map.get(str(g.id)) or goal_initial_state,
                "modified_at": g.created_at.isoformat() if g.created_at else None,
                # Immutable per-version rows — content always retrievable (#213).
                "content_available": True,
            }
            for g in qs
        ]

    def list_current(
        self, workspace_id: uuid.UUID, ctx: Any, *, include_archived: bool = False
    ) -> list[Goal]:
        """Return the latest version of every lineage in a workspace.

        Args:
            workspace_id: Target workspace UUID.
            ctx: Resolved AuthContext.
            include_archived: When False (default), lineages whose newest
                version is "Archiviert" are omitted (UI/REST default listing
                behaviour, unchanged). When True, the latest version of every
                lineage is returned regardless of status — the basis for the
                MCP ``goal.query`` tool's ``include_archived`` param
                (issue #216), which mirrors ``{prefix}.query``'s
                ``include_outdated`` flag in ``mcp_server/tools/generic.py``.

        Returns:
            List of Goal ORM instances, one per lineage (the highest
            sequence_number).
        """
        self._set_tenant_context(ctx)
        all_rows = Goal.objects.filter(
            workspace_id=workspace_id, tenant_id=ctx.tenant_id
        )
        latest_ids = list(
            all_rows.order_by("lineage_id", "-sequence_number")
            .distinct("lineage_id")
            .values_list("id", flat=True)
        )
        if not include_archived:
            archived_ids = {
                str(value)
                for value in state_reader.item_ids_in_state(
                    "Goal", ARCHIVED_STATE, tenant_id=ctx.tenant_id
                )
            }
            latest_ids = [gid for gid in latest_ids if str(gid) not in archived_ids]
        return list(Goal.objects.filter(id__in=latest_ids))

    def list_effective(self, workspace_id: uuid.UUID, ctx: Any) -> list[Goal]:
        """Return the *effective* (approved) version of every lineage.

        Design spec sections 2.3/3/4.2: only Goal versions in the
        ``Freigegeben`` workflow state count as the "gültige Version" of their
        lineage and are therefore the only ones allowed to flow into MainGoal
        aggregation. A newer ``Entwurf`` row supersedes nothing until it is
        itself approved, so per lineage the highest-``sequence_number``
        ``Freigegeben`` row wins. Lineages that have never been approved
        contribute nothing (not "the previous version", but "no effective
        version" — same rule ``MainGoalService.get_current`` applies).

        Deliberately kept separate from ``list_current`` rather than filtering
        that method: ``list_current`` powers the UI/REST list, which must keep
        showing drafts. The workflow engine (``WorkflowItemState.current_state``
        via ``state_reader``) is the authority for reads.

        Args:
            workspace_id: Target workspace UUID.
            ctx: Resolved AuthContext.

        Returns:
            List of Goal ORM instances, at most one per lineage.
        """
        self._set_tenant_context(ctx)
        approved_ids = (
            Goal.objects.filter(
                workspace_id=workspace_id,
                tenant_id=ctx.tenant_id,
                id__in=state_reader.item_ids_in_state(
                    "Goal", APPROVED_STATE, tenant_id=ctx.tenant_id
                ),
            )
            .order_by("lineage_id", "-sequence_number")
            .distinct("lineage_id")
            .values_list("id", flat=True)
        )
        return list(Goal.objects.filter(id__in=list(approved_ids)))

    def update(
        self,
        goal_id: uuid.UUID,
        ctx: Any,
        *,
        title: str | None = None,
        description: str | None = None,
        custom_fields: object = _UNSET,
    ) -> dict:
        """Update a Goal by appending a new version to its lineage.

        Goals are immutable-row-per-version (see module docstring), so there is
        no in-place update: this reads the addressed version, merges the given
        fields over it and delegates to :meth:`create_version` with the same
        ``lineage_id``. The result is a fresh version at ``Entwurf`` — the
        previous version keeps its own status and stays readable, which is what
        makes the lineage an audit trail.

        Omitted fields are carried over unchanged, so a caller may send only
        the field it wants to change (PATCH semantics).

        Args:
            goal_id: UUID of the Goal *version* to base the new version on
                (any version of the lineage; the new version is always
                appended after the lineage's newest one).
            ctx: Resolved AuthContext.
            title: New title, or ``None`` to keep the current one.
            description: New description, or ``None`` to keep the current one.

        Returns:
            dict describing the newly created Goal version (same shape as
            :meth:`create_version`).

        Raises:
            NotFoundError: No such Goal in the active tenant.
            ValidationError: ``Workspace.goals_enabled`` is False, or the
                resulting title would be empty.
            PermissionDeniedError: Caller lacks write permission.
        """
        goal = self.get(goal_id, ctx)
        if custom_fields is _UNSET:
            resolved_custom_fields: dict | None = (
                dict(goal.artifact.custom_fields or {}) if goal.artifact_id else {}
            )
        else:
            resolved_custom_fields = custom_fields
        return self.create_version(
            workspace_id=goal.workspace_id,
            title=goal.title if title is None else title,
            description=goal.description if description is None else description,
            lineage_id=goal.lineage_id,
            ctx=ctx,
            custom_fields=resolved_custom_fields,
        )

    def get_available_transitions(
        self, goal_id: uuid.UUID, ctx: Any
    ) -> tuple[str | None, list[str]]:
        """Return ``(current_state, allowed target states)`` for a Goal version.

        Read-only, and the single seam both the REST ``transitions/`` endpoint
        and the MCP error paths use to answer "what may this Goal do next?" —
        it delegates to ``WorkflowFacade.get_available_transitions`` rather than
        re-deriving the state machine, so a workspace that customised its Goal
        workflow (ADR-06) is reflected automatically.

        Never raises for "no workflow configured": that degrades to an empty
        target list, matching ``workflow.services.get_available_transitions``.

        Args:
            goal_id: UUID of the Goal version.
            ctx: Resolved AuthContext.

        Returns:
            Tuple of the current state (``None`` when no workflow state exists)
            and the list of states reachable from it.

        Raises:
            NotFoundError: No such Goal in the active tenant.
        """
        goal = self.get(goal_id, ctx)

        from application.workflow_facade import WorkflowFacade

        available = WorkflowFacade().get_available_transitions(
            goal.id, ctx, item_type="Goal", workspace_id=goal.workspace_id
        )
        return available.current_state, [t.to_state for t in available.transitions]

    def _resolve_archive_state(self, goal: Goal) -> str:
        """Return the workflow state that means "archived" for this workspace.

        The ``goal_default`` preset flags ``Archiviert`` with
        ``is_outdated_equivalent`` (workflow/definition_store.py). Resolving the
        flag instead of hardcoding the German label keeps archiving working for
        a workspace whose Goal workflow was renamed or customised (ADR-06), and
        falls back to ``"Archiviert"`` when the workspace has no workflow
        document at all (then the transition itself decides).
        """
        from workflow.definition_store import get_state_meta
        from workflow.services import get_workflow_json

        workflow_json = get_workflow_json(goal.workspace_id, "Goal")
        for state in workflow_json.get("states", []) or []:
            if get_state_meta(workflow_json, state).get("is_outdated_equivalent"):
                return str(state)
        return ARCHIVED_STATE

    def _resolve_initial_state(self, goal: Goal, ctx: Any) -> str:
        """Return the Goal workflow's initial state for this workspace."""
        from application.workflow_facade import WorkflowFacade

        definition = WorkflowFacade().get_definition(
            ctx, item_type="Goal", workspace_id=goal.workspace_id
        )
        if definition is None:
            return DRAFT_STATE
        return definition.initial_state

    @atomic_transaction
    def archive(
        self,
        goal_id: uuid.UUID,
        ctx: Any,
        change_reason: str | None = None,
        expected_version: int | None = None,
    ) -> Goal:
        """Archive (soft-delete) a Goal version via the WorkflowEngine.

        Immutable lineage rows must never be hard-deleted — that would tear a
        hole in the version history and in MainGoal aggregation. Archiving is
        therefore an ordinary, fully gated workflow transition into the state
        flagged ``is_outdated_equivalent`` (``Archiviert`` by default), i.e. the
        exact same path :meth:`transition_status` takes. It is reversible via
        :meth:`restore`.

        Args:
            goal_id: UUID of the Goal version to archive.
            ctx: Resolved AuthContext.
            change_reason: Optional audit reason recorded on the transition.
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to :meth:`transition_status`; a stale value answers
                409 instead of silently overwriting the winner (AUD-2026-09-282).

        Returns:
            The refreshed Goal ORM instance.

        Raises:
            NotFoundError: No such Goal in the active tenant.
            ValidationError: The workspace's Goal workflow has no transition
                from the version's current state into the archived state.
            PermissionDeniedError: Preset-level role gate blocked the move.
            OptimisticLockError: A concurrent transition won the race.
        """
        goal = self.get(goal_id, ctx)
        before_delete(ctx, goal.artifact_id)
        archived = self.transition_status(
            goal.id,
            self._resolve_archive_state(goal),
            ctx,
            change_reason=change_reason,
            expected_version=expected_version,
        )
        # Plan A, T-A2-4: index hook. Archiving is the Goal soft-delete, so the
        # point must go away -- otherwise an archived version keeps matching
        # searches. Wrapped with the transition in ONE transaction (the
        # decorator) so an event can never outlive a rolled-back transition.
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.GOAL_DELETED,
                entity_id=archived.id,
                workspace_id=archived.workspace_id,
                payload={"lineage_id": str(archived.lineage_id)},
            )
        )
        return archived

    @atomic_transaction
    def restore(
        self,
        goal_id: uuid.UUID,
        ctx: Any,
        change_reason: str | None = None,
        expected_version: int | None = None,
    ) -> Goal:
        """Restore an archived Goal version to the workflow's initial state.

        Deliberately restores to ``initial_state`` (``Entwurf`` by default)
        rather than to whatever state the version held before it was archived:
        only ``Freigegeben`` versions are the *effective* version of their
        lineage and may feed MainGoal aggregation (see :meth:`list_effective`),
        so silently handing an un-archived Goal its old approval back would let
        content re-enter the aggregation without anyone approving it. A restored
        Goal is a draft and must be approved again.

        Uses the same gated :meth:`transition_status` path as every other Goal
        state change — not the ``workflow.services.outdate``/``reactivate``
        escape hatch, whose forced ``"outdated"`` state is foreign to the Goal
        state machine and would be mirrored into ``Goal.status``, making the
        row invisible to the ``Archiviert`` filters in :meth:`list_current`.

        Args:
            goal_id: UUID of the archived Goal version.
            ctx: Resolved AuthContext.
            change_reason: Reason recorded on the transition. Defaults to
                ``"reactivated"`` because the default ``Archiviert -> Entwurf``
                transition requires a non-empty reason.
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to :meth:`transition_status`; a stale value answers
                409 instead of silently overwriting the winner (AUD-2026-09-282).

        Returns:
            The refreshed Goal ORM instance.

        Raises:
            NotFoundError: No such Goal in the active tenant.
            ValidationError: The version is not in a state from which the
                workflow allows a move back to the initial state.
            PermissionDeniedError: Preset-level role gate blocked the move.
            OptimisticLockError: A concurrent transition won the race.
        """
        goal = self.get(goal_id, ctx)
        restored = self.transition_status(
            goal.id,
            self._resolve_initial_state(goal, ctx),
            ctx,
            change_reason=change_reason or "reactivated",
            expected_version=expected_version,
        )
        # Plan A, T-A2-4: the counterpart of GOAL_DELETED -- a restored version
        # is a searchable draft again, so its point is re-indexed.
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.GOAL_UPDATED,
                entity_id=restored.id,
                workspace_id=restored.workspace_id,
                payload={"lineage_id": str(restored.lineage_id), "restored": True},
            )
        )
        return restored

    def transition_status(
        self,
        goal_id: uuid.UUID,
        target_status: str,
        ctx: Any,
        change_reason: str | None = None,
        credential: str | None = None,
        expected_version: int | None = None,
    ) -> Goal:
        """Transition a Goal version's workflow state via the WorkflowEngine.

        Mirrors ``RiskService.transition_status``: the WorkflowEngine (through
        ``WorkflowFacade``, COMP-AS-007) is the sole authority — role,
        change_reason and signature gates are enforced there and their errors
        propagate. The engine also writes the denormalized ``status`` mirror,
        so no direct field assignment happens here. Target-state validation is
        left to the engine as well, because a workspace may override the
        ``goal_default`` preset's state set.

        Args:
            goal_id: UUID of the Goal version to transition.
            target_status: Target workflow state (e.g. ``"Freigegeben"``).
            ctx: Resolved AuthContext.
            change_reason: Reason recorded on the transition. The
                ``goal_default`` preset requires a non-empty reason for
                ``Entwurf`` -> ``Freigegeben``.
            credential: Password/TOTP token for signature-gated transitions.
            expected_version: Caller's last-seen ``WorkflowItemState.version``
                (CR-08). Forwarded verbatim; a stale value answers
                ``OptimisticLockError`` (409) from the engine.

        Returns:
            The refreshed Goal ORM instance.

        Raises:
            NotFoundError: No such Goal in the active tenant.
            ValidationError: Transition rejected by the WorkflowEngine.
            PermissionDeniedError: Preset-level role gate blocked the move.
            OptimisticLockError: A concurrent transition won the race.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        goal = Goal.objects.filter(id=goal_id, tenant_id=ctx.tenant_id).first()
        if goal is None:
            raise NotFoundError(f"Goal {goal_id} not found")

        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=goal.id,
            item_type="Goal",
            target_state=target_status,
            workspace_id=goal.workspace_id,
            ctx=ctx,
            change_reason=change_reason or "",
            credential=credential or "",
            expected_version=expected_version,
        )
        # The transition audit entry is written authoritatively by the
        # WorkflowEngine inside the same atomic transaction (mirrors
        # RiskService.transition_status) — no second service-level audit here.
        goal.refresh_from_db(fields=["version"])
        # Datenmodell-Konsolidierung Phase 1 (Task 12): ``status`` is dropped,
        # so it can no longer be refreshed or read as a fallback. In-memory-
        # only correction (not persisted) so the returned instance's
        # ``status`` reflects the real current state, same fallback
        # convention as the read-side DTO builders above. The engine state is
        # guaranteed to exist here (the transition above just succeeded), so
        # ``state_reader.initial_state`` never actually triggers.
        goal.status = state_reader.current_state(
            "Goal", goal.id
        ) or state_reader.initial_state("Goal")
        return goal


__all__ = [
    "APPROVED_STATE",
    "ARCHIVED_STATE",
    "DRAFT_STATE",
    "GoalService",
]
