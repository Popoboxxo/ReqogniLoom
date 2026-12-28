"""
COMP-AS-015 IssueService — Issue CRUD with Severity and Assignee Management.

leaf_id : COMP-AS-015
req_id  : REQ-L1-029

Orchestrates:
  IF-AS-INT-002   TraceLinkService.create_trace_link
  IF-AS-INT-003   WorkflowFacade.transition (status transitions)
  IF-AS-INT-017   DomainEventBus → IssueCreated/Updated/Deleted (Outbox)
  IF-AS-EXT-OUT-007  application.models.Issue (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-015_IssueService/
      L3_COMP-AS-015_IssueService_Architecture.md

ADR-L3-ISSUE-01: Enum severity (critical/high/medium/low) for clear SLA semantics.
ADR-L3-ISSUE-02: Assignee tracking with change-date field.
ADR-L3-ISSUE-03: Multi-filter support (status AND severity).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from django.db.models import F, Q, QuerySet
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import NotFoundError, ServiceBase, ValidationError
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox, Issue
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from auth_tenancy.context import AuthContext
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


def _normalize_due_date(value: object) -> datetime | None:
    """Validate and normalise an Issue ``due_date`` input.

    REST reaches the service through DRF's ``DateTimeField`` (a datetime),
    while the MCP generic tool group forwards the raw JSON value (an
    ISO-8601 string or ``None``). The baseline rollback restores a snapshot
    value through ``date.fromisoformat`` (a ``date``). Accept all shapes and
    reject anything else with a ``ValidationError`` instead of storing an
    arbitrary object. A naive datetime — and a date-only value — is attached
    to (midnight in) the current timezone, matching REST/MCP behaviour for
    other datetime fields.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        parsed = parse_datetime(value)
        if parsed is None:
            parsed_date = parse_date(value)
            if parsed_date is None:
                raise ValidationError(
                    f"Invalid due_date {value!r}; expected an ISO-8601 datetime."
                )
            parsed = datetime(
                parsed_date.year, parsed_date.month, parsed_date.day
            )
    else:
        raise ValidationError(
            f"Invalid due_date {value!r}; expected an ISO-8601 datetime."
        )
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


#: Task 20 review finding F-2: ``update_issue``'s ``due_date`` default used to
#: be plain ``None``, which cannot distinguish "the client omitted this
#: field" (leave the stored value unchanged) from "the client explicitly
#: cleared it" (``PATCH {"due_date": null}``) — both collapsed onto
#: ``if due_date is not None`` never firing, so a due date could be set but
#: never cleared. Same sentinel pattern already used for this exact class of
#: bug in architecture_service.py/artifact_service.py/requirement_service.py/
#: stakeholder_need_service.py (see also Issue #409 in rest_api/views.py).


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class IssueDTO:
    """Read-oriented DTO returned by IssueService methods.

    leaf_id : COMP-AS-015
    req_id  : REQ-L1-029
    """

    id: UUID
    workspace_id: UUID
    tenant_id: UUID
    title: str
    description: str
    severity: str
    category: str
    assignee_id: UUID | None
    status: str
    version: int
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_orm(cls, issue: Issue, *, status: str = "") -> IssueDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1)."""
        resolved_status = status
        return cls(
            id=issue.id,
            workspace_id=issue.workspace_id,
            tenant_id=issue.tenant_id,
            title=issue.title,
            description=issue.description,
            severity=issue.severity,
            category=issue.category,
            assignee_id=issue.assignee_id,
            status=resolved_status,
            version=issue.version,
            tags=issue.tags if isinstance(issue.tags, list) else [],
        )


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class IssueValidator:
    """Schema validation for Issue payloads (REQ-L3-ISSUE-002).

    leaf_id : COMP-AS-015
    req_id  : REQ-L1-029
    """

    VALID_SEVERITIES = frozenset(Issue.Severity.values)
    VALID_CATEGORIES = frozenset(Issue.Category.values)
    # Datenmodell-Konsolidierung Phase 1: still used by transition_status()'s
    # target-state validation — unrelated to create-time status, which is
    # retired below (no longer a validate_create input).
    VALID_STATUSES = frozenset(Issue.IssueStatus.values)

    @classmethod
    def validate_create(
        cls,
        title: str,
        severity: str,
        category: str = "defect",
    ) -> None:
        """Validate fields for Issue creation. Status is not an input (Phase 1)."""
        if not title:
            raise ValidationError("Issue title is required")
        if severity not in cls.VALID_SEVERITIES:
            raise ValidationError(
                f"Issue severity '{severity}' invalid; "
                f"must be one of {sorted(cls.VALID_SEVERITIES)}"
            )
        if category not in cls.VALID_CATEGORIES:
            raise ValidationError(
                f"Issue category '{category}' invalid; "
                f"must be one of {sorted(cls.VALID_CATEGORIES)}"
            )


# ---------------------------------------------------------------------------
# IssueService
# ---------------------------------------------------------------------------


class IssueService(ServiceBase):
    """COMP-AS-015 — Issue CRUD with severity, assignee management and TraceLinks.

    leaf_id : COMP-AS-015
    req_id  : REQ-L1-029
    """

    def __init__(
        self,
        trace_link_service=None,
    ) -> None:
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- CRUD ----------

    @atomic_transaction
    @rule_write()
    def create_issue(
        self,
        workspace_id: UUID,
        title: str,
        ctx: AuthContext,
        # REQ-127: default mirrors IssueSerializer's severity default so MCP
        # callers (which forward raw params with no serializer in front) don't
        # crash with a missing-argument TypeError when severity is omitted,
        # same as every other optional field below.
        severity: str = "medium",
        description: str = "",
        category: str = "defect",
        assignee_id: UUID | None = None,
        due_date=None,
        tags: list[str] | None = None,
        uid: str | None = None,
        custom_fields: dict | None = None,
    ) -> Issue:
        """Create an Issue with initial workflow state (REQ-L3-ISSUE-001).

        The initial state comes from the workflow definition, not from the
        caller (Datenmodell-Konsolidierung Phase 1).

        Args:
            workspace_id: Target workspace UUID.
            title: Issue title.
            severity: One of {"critical", "high", "medium", "low"}.
            ctx: Resolved AuthContext.
            description: Optional description.
            category: One of {"defect", "improvement", "documentation", "question"}.
            assignee_id: Optional UUID of the assignee.
            due_date: Optional due datetime (datetime or ISO-8601 string).
            tags: Optional list of string tags.

        Returns:
            Persisted Issue ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        IssueValidator.validate_create(
            title=title, severity=severity, category=category
        )
        due_date = _normalize_due_date(due_date)

        # REQ-L2-TE-020: create the backing Artifact first so the Issue can
        # participate in the Artifact-to-Artifact TraceLink graph. Mirrors
        # AdrService.create_adr. Replaces the former UUID-identity hack.
        from persistence.models import Artifact, Tenant, Workspace

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Issue",
            custom_fields=_clean_custom_fields(custom_fields),
        )

        # Datenmodell-Konsolidierung Phase 1: `status` is no longer a create
        # parameter at all — WorkflowItemState.current_state (seeded below
        # from the workflow definition's initial_state) is the sole
        # authority. The model field's own default keeps the column non-null
        # until it is dropped (Task 12).
        issue = Issue.objects.create(
            artifact=artifact,
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            title=title,
            description=description,
            severity=severity,
            category=category,
            assignee_id=assignee_id,
            due_date=due_date,
            tags=tags or [],
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid("Issue", workspace_id),
            created_by_name=str(ctx.user_id),
        )

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_issue takes no change_reason.
        ArtifactVersionService().record(
            issue.artifact_id, snapshot_fields(issue, "Issue"), ctx
        )

        # Initialize workflow state (IF-AS-EXT-OUT-001)
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[issue.id],
                item_type="Issue",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001
            # H-127: deliberately swallowed, but never silently. The Issue
            # content and its backing Artifact are already persisted; a missing
            # or misconfigured workflow definition must not abort creation
            # (pinned by test_workflow_failure_is_swallowed). Logged at ERROR
            # with the traceback so the failure stays visible.
            logger.exception("IssueService: workflow init failed for issue=%s", issue.id)

        self._audit(
            ctx=ctx, operation="create", entity_type="Issue", entity_id=issue.id
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ISSUE_CREATED,
                entity_id=issue.id,
                workspace_id=workspace_id,
                payload={"title": title, "severity": severity},
            )
        )
        note_write(ctx, issue, "Issue", {}, chosen_names({"title": title, "description": description, "severity": severity, "category": category, "assignee_id": assignee_id, "due_date": due_date, "tags": tags, "uid": uid, "custom_fields": custom_fields}, severity="medium", category="defect"))
        return issue

    @atomic_transaction
    @rule_write()
    def update_issue(
        self,
        issue_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        severity: str | None = None,
        category: str | None = None,
        due_date: object = _UNSET,
        tags: list[str] | None = None,
        change_reason: str | None = None,
        custom_fields: object = _UNSET,
        expected_version: int | None = None,
    ) -> Issue:
        """Update an Issue, incrementing its version (REQ-L3-ISSUE-003, ADR-L3-ISSUE-01).

        Note: Assignee changes are handled by assign_issue() for proper tracking.

        Args:
            issue_id: UUID of the Issue to update.
            ctx: Resolved AuthContext.
            title: New title (optional).
            description: New description (optional).
            severity: New severity (optional).
            category: New category (optional).
            due_date: New due date (datetime or ISO-8601 string), or ``None``
                to explicitly clear it.
                Defaults to the ``_UNSET`` sentinel, meaning "not sent by the
                caller, leave the stored value unchanged" — distinct from an
                explicit ``None`` (F-2 fix, Task 20 review round).
            tags: New tags list (optional).
            change_reason: Optional change rationale for audit.
            expected_version: Caller's last-seen ``version``. When supplied and
                stale, the update is refused with ``OptimisticLockError`` (409)
                instead of overwriting a concurrent edit. Omitting it keeps the
                previous last-writer-wins behaviour.

        Returns:
            Updated Issue ORM instance.

        Raises:
            OptimisticLockError: *expected_version* does not match the stored one.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        issue = lock_for_version_check(
            Issue.objects.filter(id=issue_id, tenant_id=ctx.tenant_id), expected_version
        ).first()
        if issue is None:
            raise NotFoundError(f"Issue {issue_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, issue.artifact_id, workspace_id=issue.workspace_id
        )

        assert_expected_version(issue, expected_version, entity_type="Issue")

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change.
        _attributes_before = attribute_values(issue)
        _before = snapshot_versioned_fields(issue)
        _custom_fields_changed = False

        if title is not None:
            if not title:
                raise ValidationError("Issue title is required")
            issue.title = title
        if description is not None:
            issue.description = description
        if severity is not None:
            if severity not in IssueValidator.VALID_SEVERITIES:
                raise ValidationError(f"Invalid severity '{severity}'")
            issue.severity = severity
        if category is not None:
            if category not in IssueValidator.VALID_CATEGORIES:
                raise ValidationError(f"Invalid category '{category}'")
            issue.category = category
        if due_date is not _UNSET:
            normalized_due_date = _normalize_due_date(due_date)
            issue.due_date = normalized_due_date
        if tags is not None:
            issue.tags = tags

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        # outside the Issue snapshot and has to be compared separately. Legacy
        # rows created before REQ-L2-TE-020 may have no backing Artifact yet
        # (nullable FK) — reject rather than silently drop the write.
        if custom_fields is not _UNSET:
            if issue.artifact is None:
                raise ValidationError(
                    "Issue has no backing Artifact; custom_fields is unsupported "
                    "for this legacy record"
                )
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            _custom_fields_changed = (
                cleaned_custom_fields != (issue.artifact.custom_fields or {})
            )
            issue.artifact.custom_fields = cleaned_custom_fields
            issue.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Atomic version increment (REQ-L3-PL001-002): save payload fields first,
        # then issue a single SQL UPDATE that increments version at the database
        # level — avoids the read-modify-write race condition of `version += 1`.
        # #269 finding 5: only a real value change is a new revision.
        issue.save()
        if has_field_changes(issue, _before) or _custom_fields_changed:
            Issue.objects.filter(id=issue.id).update(version=F("version") + 1)
            issue.refresh_from_db(fields=["version"])
            # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded under
            # the same "this really changed something" gate as the version bump.
            ArtifactVersionService().record(
                issue.artifact_id,
                snapshot_fields(issue, "Issue"),
                ctx,
                change_reason=change_reason or "",
            )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Issue",
            entity_id=issue_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ISSUE_UPDATED,
                entity_id=issue_id,
                workspace_id=issue.workspace_id,
                payload={"change_reason": change_reason, "version": issue.version},
            )
        )
        note_write(ctx, issue, "Issue", _attributes_before, updated_names(
            {"title": title, "description": description, "severity": severity, "category": category, "tags": tags},
            due_date=due_date,
            custom_fields=custom_fields,
        ))
        return issue

    @atomic_transaction
    def delete_issue(
        self, issue_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete an Issue via the workflow engine (REQ-L3-ISSUE-004).

        GH-484: TraceLinks are no longer hard-deleted on soft-delete — they
        survive alongside the outdated Issue, symmetric with
        Requirement/ADR/Need/etc., so ``reactivate()`` (GH-443) restores the
        record with its links intact instead of silently losing them.

        Args:
            issue_id: UUID of the Issue to delete.
            ctx: Resolved AuthContext.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        issue = Issue.objects.filter(id=issue_id, tenant_id=ctx.tenant_id).first()
        if issue is None:
            raise NotFoundError(f"Issue {issue_id} not found")

        workspace_id = issue.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, issue.artifact_id, workspace_id=workspace_id
        )

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of hard-deleting the row.
        before_delete(ctx, issue.artifact_id)
        from workflow.services import outdate

        outdate(
            item_id=issue.id,
            item_type="Issue",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via issue.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="Issue",
            entity_id=issue_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ISSUE_DELETED,
                entity_id=issue_id,
                workspace_id=workspace_id,
            )
        )

    def get_issue(self, issue_id: UUID, ctx: AuthContext) -> Issue:
        """Fetch a single Issue (tenant-scoped, REQ-L3-ISSUE-011).

        Args:
            issue_id: UUID of the Issue to retrieve.
            ctx: Resolved AuthContext.

        Returns:
            Issue ORM instance.
        """
        self._set_tenant_context(ctx)
        issue = Issue.objects.filter(id=issue_id, tenant_id=ctx.tenant_id).first()
        if issue is None:
            raise NotFoundError(f"Issue {issue_id} not found")
        self._assert_item_read_permission(
            ctx, issue.artifact_id, workspace_id=issue.workspace_id
        )
        return issue

    def list_issues(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> QuerySet[Issue]:
        """Return all Issues in *workspace_id* (tenant-scoped, REQ-L3-ISSUE-011).

        C3 / #1668: ``status`` filters by the workflow state (``"outdated"``
        routes to the soft-delete flag) and ``search`` matches title,
        description or uid case-insensitively.
        """
        self._set_tenant_context(ctx)
        qs = Issue.objects.filter(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        if not include_deleted and status != "outdated":
            # Datenmodell-Konsolidierung Phase 4 (D-3): soft-delete routes
            # through workflow.services.outdate(), which sets
            # Artifact.lifecycle_status and no longer writes an "outdated"
            # workflow state -- so this must read the flag seam, not
            # state_reader.item_ids_in_state, which would match nothing.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(id__in=outdated_item_ids("Issue", tenant_id=ctx.tenant_id))
        if status:
            from workflow.services import item_ids_with_status

            qs = qs.filter(
                id__in=item_ids_with_status("Issue", status, tenant_id=ctx.tenant_id)
            )
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # #1398: the REST DTO builder reads the backing Artifact (custom_fields
        # + owner/reporter system fields) and the carrier-backed ``assignee``
        # selection for every row. Without eager loading each of those is its
        # own query per row, so a list response cost O(page_size) queries.
        # #1390/F2: ``created_at`` is not unique (a batch-created set shares
        # one timestamp), so the page windows of this paginated list need the
        # primary key as a unique tie-breaker.
        return qs.select_related(
            "artifact", "artifact__owner", "artifact__reporter"
        ).prefetch_related("assignee").order_by("created_at", "id")

    def list_issues_by_status(
        self, workspace_id: UUID, status: str, ctx: AuthContext
    ) -> list[Issue]:
        """Return Issues filtered by workflow *status* (REQ-L3-ISSUE-011).

        Args:
            workspace_id: Target workspace UUID.
            status: Workflow state name to match.
            ctx: Resolved AuthContext.

        Returns:
            Filtered list of Issue ORM instances.
        """
        self._set_tenant_context(ctx)
        qs = Issue.objects.filter(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
        # H-129 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies -- same filter and same position (right after the base
        # filter, before the status narrowing) as list_issues.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        # Phase 4 (D-3): *status* is caller-supplied and may be "outdated",
        # which now lives on Artifact.lifecycle_status rather than being a
        # workflow state -- item_ids_with_status routes it accordingly.
        from workflow.services import item_ids_with_status

        qs = qs.filter(
            id__in=item_ids_with_status("Issue", status, tenant_id=ctx.tenant_id)
        )
        return list(qs.order_by("created_at"))

    def list_issues_by_severity(
        self, workspace_id: UUID, severity: str, ctx: AuthContext
    ) -> list[Issue]:
        """Query issues filtered by severity (REQ-L3-ISSUE-007, ADR-L3-ISSUE-01).

        Args:
            workspace_id: Target workspace UUID.
            severity: One of {"critical", "high", "medium", "low"}.
            ctx: Resolved AuthContext.

        Returns:
            Filtered list of Issue ORM instances.
        """
        self._set_tenant_context(ctx)
        if severity not in IssueValidator.VALID_SEVERITIES:
            raise ValidationError(
                f"Invalid severity '{severity}'; "
                f"must be one of {sorted(IssueValidator.VALID_SEVERITIES)}"
            )
        qs = Issue.objects.filter(
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            severity=severity,
        )
        # H-129 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies, same as list_issues.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        return list(qs.order_by("created_at"))

    def list_issues_by_assignee(
        self, workspace_id: UUID, assignee_id: UUID, ctx: AuthContext
    ) -> list[Issue]:
        """Query issues filtered by assignee (REQ-L3-ISSUE-008/011).

        Args:
            workspace_id: Target workspace UUID.
            assignee_id: UUID of the assignee.
            ctx: Resolved AuthContext.

        Returns:
            Filtered list of Issue ORM instances.
        """
        self._set_tenant_context(ctx)
        qs = Issue.objects.filter(
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            assignee_id=assignee_id,
        )
        # H-129 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies, same as list_issues.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        return list(qs.order_by("created_at"))

    def list_issues_multi_filter(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        statuses: list[str] | None = None,
        severities: list[str] | None = None,
    ) -> list[Issue]:
        """Query issues with combined status AND severity filters (ADR-L3-ISSUE-03).

        Args:
            workspace_id: Target workspace UUID.
            ctx: Resolved AuthContext.
            statuses: Optional list of status values to include.
            severities: Optional list of severity values to include.

        Returns:
            Filtered list of Issue ORM instances.
        """
        self._set_tenant_context(ctx)
        qs = Issue.objects.filter(
            workspace_id=workspace_id, tenant_id=ctx.tenant_id
        )
        # H-129 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies, same as list_issues.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        if statuses:
            # Datenmodell-Konsolidierung Phase 1: Issue.status is no longer
            # written by the workflow engine — resolve through the status
            # seams instead, same as list_issues_by_status. Phase 4 (D-3):
            # via item_ids_with_status, since "outdated" is a valid member of
            # *statuses* and now lives on Artifact.lifecycle_status. Each seam
            # only matches one status at a time, so the id sets are unioned in
            # Python (bounded by the small IssueStatus vocabulary, not a
            # per-row loop).
            from workflow.services import item_ids_with_status

            matched_ids: set = set()
            for status in statuses:
                matched_ids |= set(
                    item_ids_with_status("Issue", status, tenant_id=ctx.tenant_id)
                )
            qs = qs.filter(id__in=matched_ids)
        if severities:
            qs = qs.filter(severity__in=severities)
        return list(qs.order_by("created_at"))

    # ---------- Assignee Management (REQ-L3-ISSUE-008, ADR-L3-ISSUE-02) ----------

    @atomic_transaction
    @rule_write()
    def assign_issue(
        self,
        issue_id: UUID,
        assignee_id: UUID | None,
        ctx: AuthContext,
        change_reason: str | None = None,
    ) -> Issue:
        """Assign (or unassign) an Issue, tracking the change date (REQ-L3-ISSUE-008).

        Args:
            issue_id: UUID of the Issue.
            assignee_id: UUID of the new assignee, or None to unassign.
            ctx: Resolved AuthContext.
            change_reason: Optional reason for audit.

        Returns:
            Updated Issue ORM instance.
        """
        from django.utils import timezone

        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        issue = Issue.objects.filter(id=issue_id, tenant_id=ctx.tenant_id).first()
        if issue is None:
            raise NotFoundError(f"Issue {issue_id} not found")

        # #1716 / H-128: item-level rule check (read -> 403, none -> 404). An
        # assignee change is a write path, so it must not bypass the same gate
        # update_issue/delete_issue already apply.
        self._assert_item_write_permission(
            ctx, issue.artifact_id, workspace_id=issue.workspace_id
        )

        _attributes_before = attribute_values(issue)
        old_assignee = issue.assignee_id
        issue.assignee_id = assignee_id
        issue.assignee_changed_date = timezone.now()
        # Atomic version increment (REQ-L3-PL001-002)
        issue.save()
        Issue.objects.filter(id=issue.id).update(version=F("version") + 1)
        issue.refresh_from_db(fields=["version"])
        if issue.assignee_id != old_assignee:
            ArtifactVersionService().record(
                issue.artifact_id,
                snapshot_fields(issue, "Issue"),
                ctx,
                change_reason=change_reason or "",
            )

        self._audit(
            ctx=ctx,
            operation="assign",
            entity_type="Issue",
            entity_id=issue_id,
            change_reason=change_reason,
            details={
                "old_assignee": str(old_assignee) if old_assignee else None,
                "new_assignee": str(assignee_id) if assignee_id else None,
            },
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.ISSUE_UPDATED,
                entity_id=issue_id,
                workspace_id=issue.workspace_id,
                payload={"change_reason": change_reason, "version": issue.version},
            )
        )
        note_write(ctx, issue, "Issue", _attributes_before, ["assignee_id"])
        return issue

    # ---------- Status Transition (REQ-L3-ISSUE-005, IF-AS-INT-003) ----------

    @atomic_transaction
    def transition_status(
        self,
        issue_id: UUID,
        target_status: str,
        ctx: AuthContext,
        change_reason: str | None = None,
        credential: str | None = None,
        expected_version: int | None = None,
    ) -> Issue:
        """Transition an Issue's workflow status (REQ-L3-ISSUE-005).

        Args:
            issue_id: UUID of the Issue.
            target_status: Target status from Issue.IssueStatus choices.
            ctx: Resolved AuthContext.
            change_reason: Optional reason for audit.
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to ``WorkflowFacade.transition`` so a concurrent
                transition answers 409 instead of silently overwriting the
                winner (AUD-2026-09-282). ``None`` keeps the historical
                last-writer-wins behaviour for callers that do not track it.

        Returns:
            Updated Issue ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        issue = Issue.objects.filter(id=issue_id, tenant_id=ctx.tenant_id).first()
        if issue is None:
            raise NotFoundError(f"Issue {issue_id} not found")

        if target_status not in IssueValidator.VALID_STATUSES:
            raise ValidationError(
                f"Invalid Issue status '{target_status}'; "
                f"must be one of {sorted(IssueValidator.VALID_STATUSES)}"
            )

        # REQ-165/REQ-167: the WorkflowEngine is the SOLE authority for the
        # transition (IF-AS-INT-003). Role, change_reason and signature gates are
        # enforced by the engine; their errors propagate and abort this atomic
        # transaction instead of being swallowed (the previous bare
        # ``except Exception: pass`` silently flipped the status even when a gate
        # denied the move). A workflow transition is not a content edit, so
        # ``version`` is not bumped.
        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=issue_id,
            item_type="Issue",
            target_state=target_status,
            workspace_id=issue.workspace_id,
            ctx=ctx,
            change_reason=change_reason or "",
            credential=credential or "",
            expected_version=expected_version,
        )
        issue.refresh_from_db(fields=["version"])
        # Datenmodell-Konsolidierung Phase 1 (Task 12): the ``status`` column
        # is dropped, so it can no longer be refreshed or read as a fallback.
        # Set the in-memory (not persisted) ``.status`` from the engine so the
        # returned Issue instance still exposes the real current state, same
        # fallback convention as GoalService.transition_status. The engine
        # state is guaranteed to exist here (the transition above just
        # succeeded), so ``state_reader.initial_state`` never actually
        # triggers.
        issue.status = state_reader.current_state(
            "Issue", issue.id
        ) or state_reader.initial_state("Issue")

        # The transition audit entry is written authoritatively by the
        # WorkflowEngine (WorkflowFacade._audit, op="transition") inside the same
        # atomic transaction — a second service-level audit here would duplicate
        # that row (details are v1-ignored), so it is intentionally omitted.
        return issue

    # ---------- TraceLink management (REQ-L3-ISSUE-006, IF-AS-INT-002) ----------
    #
    # Issue TraceLinks are created through the generic
    # TraceLinkService.create_trace_link flow (source=Issue id, target=any
    # artifact the catalog allows, "references"). TraceLinkService resolves the
    # Issue id to its backing Artifact id (fix #407), and
    # link_types.catalog.validate_link_pair is the *single* validation
    # authority: Issue is a wildcard on both sides of the `references` entry.
    #
    # The former IssueService.create_tracelink method and its private link-type
    # frozenset were dead code with a second, divergent validation path
    # (F1.1-T1, finding R-F1-2): its vocabulary ("related-to", "blocks",
    # "blocked-by", "caused-by", "resolves") was never part of the workspace
    # catalog, so every call that passed the local check failed downstream.
    # Vocabulary mapping:
    #
    #   related-to                  -> references
    #   blocks / blocked-by /
    #   resolves / caused-by        -> references with `rationale` today;
    #                                  own built-ins (`blocks`, `resolves`)
    #                                  once ENT-F1 = b lands in PR-F2
    #
    # The generic surface is the user path (POST /api/v1/trace-links/ and the
    # traceability.* MCP tools); it was never reachable through this helper.


__all__ = [
    "IssueDTO",
    "IssueService",
]
