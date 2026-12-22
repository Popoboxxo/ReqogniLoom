"""TestPlanService (COMP-AS-023 sibling) — test strategy artifact CRUD.

Issue #2329 (ISTQB CTAL-TM): a ``TestPlan`` is the strategy object above the
individual ``TestCase``. This service is the single write entry point (ADR-01)
for it, following the established ``AdrService`` shape: backing ``Artifact`` +
local ``uid`` + workflow initialisation + audit + a recorded content revision.

The structured strategy fields (``test_levels``, ``entry_criteria``,
``exit_criteria``, ``risk_class``, ``environments``) live on
``persistence.models.TestPlan`` as real columns: they are small ordered value
lists / bounded prose that are always read and written with the plan, and
``Artifact.custom_fields`` is flat (REQ-L2-AS-037) so it cannot carry arrays.

The lifecycle state is owned by the workflow engine (REQ-143, ADR-026 R2):
this service never writes a status column, it delegates transitions to
``WorkflowFacade`` and soft-delete to the workflow engine's outdate escape
hatch (Plan G G1.5).

leaf_id : none yet -- TestPlanService is new and not part of the SE cascade
req_id  : REQ-L2-AS-005 (test artifact CRUD), REQ-L1-012 (test management)
"""
from __future__ import annotations

import logging
from uuid import UUID

from django.db.models import F, Q, QuerySet

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import (
    FieldFrozenError,
    NotFoundError,
    ServiceBase,
    ValidationError,
)
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
from persistence.models import Artifact, Tenant, TestPlan, Workspace
from persistence.transactions import atomic_transaction
from workflow import state_reader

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

#: The workflow item type this service owns.
TEST_PLAN_ITEM_TYPE = "TestPlan"

#: Title limit mirrors ``TestPlan.title``'s ``max_length``.
_MAX_TITLE_LENGTH = 255
#: Prose caps mirror the model's TextFields (form-validated, documented here).
_MAX_PROSE_LENGTH = 20_000
#: Upper bound for one environment label.
_MAX_ENVIRONMENT_LENGTH = 100
#: Upper bound for the two JSON lists so one payload cannot explode a row.
_MAX_LIST_ENTRIES = 50

_VALID_LEVELS: frozenset[str] = frozenset(TestPlan.TestLevel.values)
_VALID_RISK_CLASSES: frozenset[str] = frozenset(TestPlan.RiskClass.values)

#: Content fields an approval locks (``state_meta.freeze_on_enter``). The
#: Artifact-level ``custom_fields`` is deliberately absent: like Document's F-2,
#: Loom-owned metadata stays writable while the plan is approved.
_FREEZABLE_FIELDS: tuple[str, ...] = (
    "title",
    "description",
    "test_levels",
    "entry_criteria",
    "exit_criteria",
    "risk_class",
    "environments",
)


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------


def _validate_title(title: str) -> None:
    """Reject a blank/whitespace-only or over-long title."""
    if not title or not title.strip():
        raise ValidationError("TestPlan title must not be empty")
    if len(title) > _MAX_TITLE_LENGTH:
        raise ValidationError(
            f"TestPlan title must not exceed {_MAX_TITLE_LENGTH} characters"
        )


def _validate_prose(value: object, field: str) -> str:
    """Validate one free-text field and return it unchanged.

    A non-string value is a client type error, not something to stringify:
    ``str({"x": 1})`` would store ``"{'x': 1}"`` and hide the mistake.
    """
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        raise ValidationError(f"TestPlan {field} must be a string")
    if len(text) > _MAX_PROSE_LENGTH:
        raise ValidationError(
            f"TestPlan {field} must not exceed {_MAX_PROSE_LENGTH} characters"
        )
    return text


def _validate_test_levels(value: object) -> list[str]:
    """Validate the ISTQB test-level list.

    Order is preserved (it is the plan's own reading order) and duplicates are
    collapsed so the stored list is a set with a meaningful order.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValidationError("TestPlan test_levels must be a list of strings")
    result: list[str] = []
    for raw in value:
        level = raw if isinstance(raw, str) else ""
        if level not in _VALID_LEVELS:
            raise ValidationError(
                f"Invalid TestPlan test level {level!r}; "
                f"must be one of {sorted(_VALID_LEVELS)}"
            )
        if level not in result:
            result.append(level)
    if len(result) > _MAX_LIST_ENTRIES:
        raise ValidationError(
            f"TestPlan test_levels must not have more than {_MAX_LIST_ENTRIES} entries"
        )
    return result


def _validate_environments(value: object) -> list[str]:
    """Validate the environment label list (order preserved, duplicates kept)."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValidationError("TestPlan environments must be a list of strings")
    if len(value) > _MAX_LIST_ENTRIES:
        raise ValidationError(
            f"TestPlan environments must not have more than {_MAX_LIST_ENTRIES} entries"
        )
    result: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise ValidationError("TestPlan environment labels must be strings")
        label = raw.strip()
        if not label:
            raise ValidationError("TestPlan environment labels must not be empty")
        if len(label) > _MAX_ENVIRONMENT_LENGTH:
            raise ValidationError(
                "TestPlan environment labels must not exceed "
                f"{_MAX_ENVIRONMENT_LENGTH} characters"
            )
        result.append(label)
    return result


def _validate_risk_class(value: object) -> str:
    """Validate the risk-based testing class."""
    risk_class = str(value)
    if risk_class not in _VALID_RISK_CLASSES:
        raise ValidationError(
            f"Invalid TestPlan risk_class {risk_class!r}; "
            f"must be one of {sorted(_VALID_RISK_CLASSES)}"
        )
    return risk_class


# ---------------------------------------------------------------------------
# TestPlanService
# ---------------------------------------------------------------------------


class TestPlanService(ServiceBase):
    """Test strategy artifact CRUD with workflow and TraceLink participation.

    leaf_id : COMP-PL-001
    req_id  : REQ-L2-PL-004
    """

    # ---------- Freeze helpers ----------

    @staticmethod
    def _assert_not_frozen(test_plan: TestPlan, supplied: set[str]) -> None:
        """Refuse content writes while the plan sits in its approval state.

        ``state_meta.freeze_on_enter`` is the workspace's own signal (the same
        one ``document_default`` uses): the state is read from the engine and
        the metadata from the workspace's current workflow definition, so a
        customised lifecycle follows without a hard-coded state name.
        """
        from workflow.definition_store import get_state_meta
        from workflow.services import get_workflow_json

        current = state_reader.current_state(TEST_PLAN_ITEM_TYPE, test_plan.id)
        if not current:
            return
        workflow_json = (
            get_workflow_json(test_plan.workspace_id, TEST_PLAN_ITEM_TYPE) or {}
        )
        if not get_state_meta(workflow_json, current).get("freeze_on_enter"):
            return
        offending = sorted(supplied & set(_FREEZABLE_FIELDS))
        if not offending:
            return
        raise FieldFrozenError(
            "This test plan is approved; its frozen field(s) cannot be changed: "
            + ", ".join(offending)
            + ". Re-open it (Freigegeben -> In Prüfung) to start a new revision.",
            details=[{"field": field} for field in offending],
        )

    # ---------- CRUD ----------

    @atomic_transaction
    @rule_write()
    def create_test_plan(
        self,
        workspace_id: UUID,
        title: str,
        ctx: AuthContext,
        description: str = "",
        test_levels: list[str] | None = None,
        entry_criteria: str = "",
        exit_criteria: str = "",
        risk_class: str = "medium",
        environments: list[str] | None = None,
        uid: str | None = None,
        custom_fields: dict | None = None,
    ) -> TestPlan:
        """Create a TestPlan with its initial workflow state (issue #2329).

        The initial state comes from the workflow definition, never from the
        caller (Datenmodell-Konsolidierung Phase 1).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        _validate_title(title)
        description = _validate_prose(description, "description")
        entry_criteria = _validate_prose(entry_criteria, "entry_criteria")
        exit_criteria = _validate_prose(exit_criteria, "exit_criteria")
        levels = _validate_test_levels(test_levels)
        envs = _validate_environments(environments)
        risk = _validate_risk_class(risk_class)

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")
        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type=TEST_PLAN_ITEM_TYPE,
            custom_fields=_clean_custom_fields(custom_fields),
        )

        test_plan = TestPlan.objects.create(
            artifact=artifact,
            workspace=workspace,
            tenant_id=ctx.tenant_id,
            title=title,
            description=description,
            test_levels=levels,
            entry_criteria=entry_criteria,
            exit_criteria=exit_criteria,
            risk_class=risk,
            environments=envs,
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid(TEST_PLAN_ITEM_TYPE, workspace_id),
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision.
        ArtifactVersionService().record(
            test_plan.artifact_id, snapshot_fields(test_plan, TEST_PLAN_ITEM_TYPE), ctx
        )

        # Initialize workflow state (IF-AS-EXT-OUT-001).
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[test_plan.id],
                item_type=TEST_PLAN_ITEM_TYPE,
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug(
                "TestPlanService: workflow init skipped for test_plan=%s", test_plan.id
            )

        self._audit(
            ctx=ctx,
            operation="create",
            entity_type=TEST_PLAN_ITEM_TYPE,
            entity_id=test_plan.id,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_PLAN_CREATED,
                entity_id=test_plan.id,
                workspace_id=workspace_id,
                payload={"title": title, "artifact_id": str(artifact.id)},
            )
        )
        note_write(ctx, test_plan, "TestPlan", {}, chosen_names({"title": title, "description": description, "test_levels": test_levels, "entry_criteria": entry_criteria, "exit_criteria": exit_criteria, "risk_class": risk_class, "environments": environments, "custom_fields": custom_fields, "uid": uid}, risk_class="medium"))
        return test_plan

    @atomic_transaction
    @rule_write()
    def update_test_plan(
        self,
        test_plan_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        test_levels: list[str] | None = None,
        entry_criteria: str | None = None,
        exit_criteria: str | None = None,
        risk_class: str | None = None,
        environments: list[str] | None = None,
        change_reason: str | None = None,
        custom_fields: object = _UNSET,
        expected_version: int | None = None,
    ) -> TestPlan:
        """Update a TestPlan, appending a content revision on a real change."""
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_plan = lock_for_version_check(
            TestPlan.objects.filter(id=test_plan_id, tenant_id=ctx.tenant_id),
            expected_version,
        ).first()
        if test_plan is None:
            raise NotFoundError(f"TestPlan {test_plan_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, test_plan.artifact_id, workspace_id=test_plan.workspace_id
        )
        assert_expected_version(test_plan, expected_version, entity_type=TEST_PLAN_ITEM_TYPE)

        # F-3 analogue: an approved plan's content is frozen until it is
        # re-opened through the workflow (Freigegeben -> In Prüfung).
        supplied = {
            name
            for name, value in (
                ("title", title),
                ("description", description),
                ("test_levels", test_levels),
                ("entry_criteria", entry_criteria),
                ("exit_criteria", exit_criteria),
                ("risk_class", risk_class),
                ("environments", environments),
            )
            if value is not None
        }
        self._assert_not_frozen(test_plan, supplied)

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change.
        _attributes_before = attribute_values(test_plan)
        before = snapshot_versioned_fields(test_plan)
        custom_fields_changed = False

        if title is not None:
            _validate_title(title)
            test_plan.title = title
        if description is not None:
            test_plan.description = _validate_prose(description, "description")
        if test_levels is not None:
            test_plan.test_levels = _validate_test_levels(test_levels)
        if entry_criteria is not None:
            test_plan.entry_criteria = _validate_prose(entry_criteria, "entry_criteria")
        if exit_criteria is not None:
            test_plan.exit_criteria = _validate_prose(exit_criteria, "exit_criteria")
        if risk_class is not None:
            test_plan.risk_class = _validate_risk_class(risk_class)
        if environments is not None:
            test_plan.environments = _validate_environments(environments)

        if custom_fields is not _UNSET:
            cleaned = _clean_custom_fields(custom_fields)
            custom_fields_changed = cleaned != (test_plan.artifact.custom_fields or {})
            test_plan.artifact.custom_fields = cleaned
            test_plan.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Atomic version increment (REQ-L3-PL001-002): a single SQL UPDATE at
        # the database level avoids the read-modify-write race.
        test_plan.save()
        if has_field_changes(test_plan, before) or custom_fields_changed:
            TestPlan.objects.filter(id=test_plan.id).update(version=F("version") + 1)
            test_plan.refresh_from_db(fields=["version"])
            ArtifactVersionService().record(
                test_plan.artifact_id,
                snapshot_fields(test_plan, TEST_PLAN_ITEM_TYPE),
                ctx,
                change_reason=change_reason or "",
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type=TEST_PLAN_ITEM_TYPE,
            entity_id=test_plan_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_PLAN_UPDATED,
                entity_id=test_plan_id,
                workspace_id=test_plan.workspace_id,
                payload={
                    "change_reason": change_reason,
                    "version": test_plan.version,
                    "artifact_id": str(test_plan.artifact_id),
                },
            )
        )
        note_write(ctx, test_plan, "TestPlan", _attributes_before, updated_names(
            {"title": title, "description": description, "test_levels": test_levels, "entry_criteria": entry_criteria, "exit_criteria": exit_criteria, "risk_class": risk_class, "environments": environments},
            custom_fields=custom_fields,
        ))
        return test_plan

    @atomic_transaction
    def delete_test_plan(
        self, test_plan_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete a TestPlan through the workflow engine's outdate path."""
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_plan = TestPlan.objects.filter(
            id=test_plan_id, tenant_id=ctx.tenant_id
        ).first()
        if test_plan is None:
            raise NotFoundError(f"TestPlan {test_plan_id} not found")

        workspace_id = test_plan.workspace_id
        self._assert_item_write_permission(
            ctx, test_plan.artifact_id, workspace_id=workspace_id
        )

        before_delete(ctx, test_plan.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=test_plan.id,
            item_type=TEST_PLAN_ITEM_TYPE,
            workspace_id=workspace_id,
            ctx=ctx,
            reason=change_reason or "deleted via test_plan.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type=TEST_PLAN_ITEM_TYPE,
            entity_id=test_plan_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.TEST_PLAN_DELETED,
                entity_id=test_plan_id,
                workspace_id=workspace_id,
            )
        )

    def get_test_plan(self, test_plan_id: UUID, ctx: AuthContext) -> TestPlan:
        """Fetch a single TestPlan (tenant-scoped)."""
        self._set_tenant_context(ctx)
        test_plan = TestPlan.objects.filter(
            id=test_plan_id, tenant_id=ctx.tenant_id
        ).first()
        if test_plan is None:
            raise NotFoundError(f"TestPlan {test_plan_id} not found")
        self._assert_item_read_permission(
            ctx, test_plan.artifact_id, workspace_id=test_plan.workspace_id
        )
        return test_plan

    def list_test_plans(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> QuerySet[TestPlan]:
        """Return TestPlans in *workspace_id* (tenant-scoped).

        Soft-deleted plans are hidden unless ``include_deleted`` is true (or
        ``status="outdated"`` is filtered explicitly), matching the Adr list.
        """
        self._set_tenant_context(ctx)
        qs = TestPlan.objects.filter(
            workspace_id=workspace_id, tenant_id=ctx.tenant_id
        )
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        if not include_deleted and status != "outdated":
            from workflow.services import outdated_item_ids

            qs = qs.exclude(
                id__in=outdated_item_ids(TEST_PLAN_ITEM_TYPE, tenant_id=ctx.tenant_id)
            )
        if status:
            from workflow.services import item_ids_with_status

            qs = qs.filter(
                id__in=item_ids_with_status(
                    TEST_PLAN_ITEM_TYPE, status, tenant_id=ctx.tenant_id
                )
            )
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # #1398/#1390: eager-load the backing Artifact and order by a unique
        # tie-breaker so pagination is deterministic.
        return (
            qs.select_related("artifact", "artifact__owner", "artifact__reporter")
            .order_by("created_at", "id")
        )

    # ---------- Status transition ----------

    @atomic_transaction
    def transition_status(
        self,
        test_plan_id: UUID,
        target_status: str,
        ctx: AuthContext,
        change_reason: str | None = None,
        credential: str | None = None,
        expected_version: int | None = None,
    ) -> TestPlan:
        """Transition a TestPlan through the workspace's workflow graph."""
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        test_plan = TestPlan.objects.filter(
            id=test_plan_id, tenant_id=ctx.tenant_id
        ).first()
        if test_plan is None:
            raise NotFoundError(f"TestPlan {test_plan_id} not found")

        # REQ-165/REQ-167: the WorkflowEngine is the SOLE authority for the
        # transition; role, change_reason and signature gates are enforced
        # there and their errors propagate instead of being swallowed.
        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=test_plan_id,
            item_type=TEST_PLAN_ITEM_TYPE,
            target_state=target_status,
            workspace_id=test_plan.workspace_id,
            ctx=ctx,
            change_reason=change_reason or "",
            credential=credential or "",
            expected_version=expected_version,
        )
        test_plan.refresh_from_db(fields=["version"])
        # Surface the real current state on the in-memory instance; the column
        # itself is workflow-owned (no status column on the model).
        test_plan.status = state_reader.current_state(
            TEST_PLAN_ITEM_TYPE, test_plan.id
        ) or state_reader.initial_state(TEST_PLAN_ITEM_TYPE)
        return test_plan


__all__ = [
    "TEST_PLAN_ITEM_TYPE",
    "TestPlanService",
]
