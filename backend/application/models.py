"""
ARCH-L1-004 ApplicationService — Models.

COMP-AS-016 DomainEventBus owns the Transactional Outbox store.
COMP-AS-011 WebhookDispatcher owns WebhookSubscription and WebhookDLQ.
All other entities are owned by the persistence app (ARCH-L1-010).

leaf_id : COMP-AS-016, COMP-AS-011
req_id  : REQ-L2-AS-026, REQ-L2-AS-029, REQ-L1-024

Reference:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-016_DomainEventBus/
      L3_COMP-AS-016_DomainEventBus_Architecture.md
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-011_WebhookDispatcher/
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

# Datenmodell-Konsolidierung Phase 2 (spec section 3): these seven domain models
# moved to Layer 0 (persistence/models.py) so the domain data model is owned by
# exactly one app. Re-exported here because ``from application.models import
# Adr`` is the established import path across ~40 modules and the move is about
# ownership, not call-site churn. Their tables (``as_adr``, ...) never moved —
# only the Django app label did (persistence/0071 + application/0024, a
# SeparateDatabaseAndState pair that emits no SQL).
from persistence.models import (
    Adr,
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Goal,
    Issue,
    MainGoal,
    Risk,
    TenantScopedModel,
)


class DomainEventOutbox(models.Model):
    """Transactional Outbox record for COMP-AS-016 DomainEventBus.

    Events are inserted in the same DB transaction as the mutating operation
    — see REQ-L2-AS-029, SA-02. (ADR-L3-DEB-02 originally called for a
    ``transaction.on_commit`` hook instead; SA-02 supersedes it, because
    ``on_commit`` runs *after* COMMIT and a crash in that window dropped the
    event while the mutation stayed committed.)

    The async OutboxPoller claims WHERE published=FALSE under SELECT FOR UPDATE,
    stamps ``claimed_at`` and commits, then dispatches to subscribers *outside*
    that transaction, then writes the outcome back in a second short
    transaction (SA-04).

    REQ-L3-DEB-001 (outbox table), REQ-L3-DEB-006 (exactly-once delivery).
    """

    # Event types supported by the bus
    class EventType(models.TextChoices):
        REQUIREMENT_CREATED = "RequirementCreated"
        REQUIREMENT_UPDATED = "RequirementUpdated"
        REQUIREMENT_DELETED = "RequirementDeleted"
        ARCHITECTURE_ELEMENT_CREATED = "ArchitectureElementCreated"
        ARCHITECTURE_ELEMENT_UPDATED = "ArchitectureElementUpdated"
        ARCHITECTURE_ELEMENT_DELETED = "ArchitectureElementDeleted"
        TEST_CASE_CREATED = "TestCaseCreated"
        TEST_CASE_UPDATED = "TestCaseUpdated"
        TEST_CASE_DELETED = "TestCaseDeleted"
        BASELINE_CREATED = "BaselineCreated"
        WORKFLOW_TRANSITIONED = "WorkflowTransitioned"
        ADR_CREATED = "AdrCreated"
        ADR_UPDATED = "AdrUpdated"
        ADR_DELETED = "AdrDeleted"
        RISK_CREATED = "RiskCreated"
        RISK_UPDATED = "RiskUpdated"
        RISK_DELETED = "RiskDeleted"
        ISSUE_CREATED = "IssueCreated"
        ISSUE_UPDATED = "IssueUpdated"
        ISSUE_DELETED = "IssueDeleted"
        CHANGE_REQUEST_CREATED = "ChangeRequestCreated"
        CHANGE_REQUEST_UPDATED = "ChangeRequestUpdated"
        CHANGE_REQUEST_DELETED = "ChangeRequestDeleted"
        # Issue #377 (context_graph, Task 2): TraceLink domain events — were
        # never emitted before this. See trace_link_service.py.
        TRACE_LINK_CREATED = "TraceLinkCreated"
        TRACE_LINK_UPDATED = "TraceLinkUpdated"
        TRACE_LINK_DELETED = "TraceLinkDeleted"
        # Issue #377 Task 2: these three were already being written to the
        # outbox as bare strings (goal_service.py / main_goal_service.py /
        # stakeholder_need_service.py) that matched no EventType.choices
        # entry — purely additive, declares what already happens at runtime,
        # no behavior change.
        STAKEHOLDER_NEED_CREATED = "StakeholderNeedCreated"
        STAKEHOLDER_NEED_UPDATED = "StakeholderNeedUpdated"
        STAKEHOLDER_NEED_DELETED = "StakeholderNeedDeleted"
        GOAL_CREATED = "GoalCreated"
        MAIN_GOAL_CREATED = "MainGoalCreated"
        # ai-memory-and-search plan, Task 4: feed the memory projector
        # (a later task) with interview-chat and formalize completion
        # events. Purely additive -- no existing emitter changes.
        INTERVIEW_CHAT_TURN = "InterviewChatTurn"
        INTERVIEW_FORMALIZED = "InterviewFormalized"
        # W2 audit slice CR-07: InterviewService.abandon() mutated the status
        # with neither an audit entry nor an outbox event, so a user-cancelled
        # session left no trace in either seam. Declared next to the two events
        # above because it is the third face of the same session lifecycle.
        # Purely additive: no existing emitter changed.
        INTERVIEW_ABANDONED = "InterviewAbandoned"
        # Issue #1300 (Welle 7, Strom H1): the memory learning loop was fed by
        # interview events only. This is the generic "a generating step was
        # completed and CONFIRMED by a human" signal any generative service
        # emits after an accepted/committed step (e.g. an accepted AI
        # derivation), carrying the payload memory.projector needs
        # (``user_id``, ``tenant_id``, ``interaction_text``). Emitted only for
        # confirmed outcomes, never for intermediate drafts (cost). Purely
        # additive: no existing emitter changed.
        INTERACTION_COMPLETED = "InteractionCompleted"
        # ai-memory-and-search Plan A, Task T-A2-4: the index hooks need an
        # event for every indexed entity type, and these five had none (Goal
        # and MainGoal only a bare "Created" string). Purely additive --
        # declares what the new emission sites in goal_service /
        # main_goal_service / glossary_service / diagram / icd write, and
        # extends the outbox choices (application/0036).
        GOAL_UPDATED = "GoalUpdated"
        GOAL_DELETED = "GoalDeleted"
        MAIN_GOAL_UPDATED = "MainGoalUpdated"
        GLOSSARY_TERM_CREATED = "GlossaryTermCreated"
        GLOSSARY_TERM_UPDATED = "GlossaryTermUpdated"
        GLOSSARY_TERM_DELETED = "GlossaryTermDeleted"
        DIAGRAM_CREATED = "DiagramCreated"
        DIAGRAM_UPDATED = "DiagramUpdated"
        DIAGRAM_DELETED = "DiagramDeleted"
        ICD_CREATED = "IcdCreated"
        ICD_UPDATED = "IcdUpdated"
        ICD_DELETED = "IcdDeleted"
        # Issue #2329: the TestPlan artifact's lifecycle. Purely additive --
        # declares the emission sites TestPlanService writes.
        TEST_PLAN_CREATED = "TestPlanCreated"
        TEST_PLAN_UPDATED = "TestPlanUpdated"
        TEST_PLAN_DELETED = "TestPlanDeleted"
        # Plan F F2-T7 (#1374): the Document artifact's lifecycle. Purely
        # additive -- declares the emission sites DocumentService now writes
        # (application/0037). ``DocumentStateChanged``/``DocumentPublished``
        # are not indexer hooks: the indexer derives its entity mapping from
        # ``<EntityType>{Created,Updated,Deleted}`` only, and a release is a
        # state transition, not a content revision.
        DOCUMENT_CREATED = "DocumentCreated"
        DOCUMENT_UPDATED = "DocumentUpdated"
        DOCUMENT_DELETED = "DocumentDeleted"
        DOCUMENT_STATE_CHANGED = "DocumentStateChanged"
        DOCUMENT_PUBLISHED = "DocumentPublished"
        # Phase G / #1374 S3: a repo-external document became loom-owned.
        DOCUMENT_ADOPTED = "DocumentAdopted"
        # Plan F F3-T8 (#1374): the work item's lifecycle. Purely additive --
        # declares the emission sites ``WorkItemService`` now writes
        # (application/0038). ``ItemStateChanged`` is the item's observable
        # state transition (workflow state and progress); ``ItemBlocked`` is
        # the separate, mandatory-reason signal a subscriber needs to react to
        # a blocked item without comparing state names. Neither is an indexer
        # hook: the indexer derives its entity mapping from
        # ``<EntityType>{Created,Updated,Deleted}`` only.
        ITEM_STATE_CHANGED = "ItemStateChanged"
        ITEM_BLOCKED = "ItemBlocked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_id = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(max_length=64, choices=EventType.choices)
    # G1.4/#1403: a real FK so a workspace delete cascades the outbox rows
    # instead of leaving unreachable events behind. ``db_column`` keeps the
    # column name, so every ``workspace_id=...`` filter keeps working through
    # the FK's attname.
    workspace = models.ForeignKey(
        "persistence.Workspace",
        on_delete=models.CASCADE,
        db_column="workspace_id",
        related_name="+",
        db_index=False,
    )
    # Staged RLS (#1136): nullable tenant anchor backfilled from
    # ``pl_workspace.tenant_id`` (application/0031) and guarded by a
    # GUC-permissive policy (application/0032, DEFAULT OFF). Still a plain
    # ``models.Model`` with no Python FK so ``makemigrations --check`` stays
    # clean — the FK to ``pl_tenant`` is raw SQL only.
    tenant_id = models.UUIDField(null=True, blank=True, db_index=True)
    entity_id = models.UUIDField()
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    published = models.BooleanField(default=False)
    retry_count = models.IntegerField(default=0)
    #: Issue #2588. Consecutive *lost workers* on this row — a claim whose
    #: lease expired before the worker wrote an outcome back. Deliberately a
    #: separate counter from :attr:`retry_count`: a reclaim is evidence that the
    #: worker died, **not** that the event failed to publish (the outbox is
    #: at-least-once, so the redelivery is the mechanism working as designed).
    #: Sharing one budget meant five worker deaths — a restart storm, a Celery
    #: hard-limit kill, a deploy — quietly moved a perfectly deliverable event
    #: into the DLQ with ``retry_count`` at ``MAX_RETRIES``. Reset to 0 by
    #: :func:`application.event_bus._finalize_failure`, i.e. it counts a
    #: *streak*: any attempt that actually produced an outcome ends it.
    reclaim_count = models.IntegerField(default=0, db_default=0)
    #: SA-04. Set by ``poll_and_dispatch`` in a short claim transaction that
    #: commits *before* the (potentially slow, network-bound) subscriber
    #: dispatch runs, so the row lock is not held across external I/O. While
    #: non-NULL and younger than ``CLAIM_TIMEOUT_SECONDS`` the row is invisible
    #: to peer workers; an older value means the claiming worker died mid-flight
    #: and the row is reclaimable. Cleared again on success and on failure.
    claimed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "as_domain_event_outbox"
        indexes = [
            # Worker query: WHERE published=FALSE ORDER BY created_at
            models.Index(
                fields=["published", "created_at"],
                name="idx_outbox_unpublished",
            ),
            models.Index(fields=["workspace", "created_at"], name="idx_outbox_ws"),
        ]
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.event_type}:{self.entity_id}:{self.published}"


class DomainEventDLQ(models.Model):
    """Dead-Letter Queue for failed domain events — COMP-AS-016.

    Events that exceed max_retries are moved here (REQ-L3-DEB-007).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_id = models.UUIDField(unique=True)
    event_type = models.CharField(max_length=64)
    workspace_id = models.UUIDField()
    # Staged RLS (#1136): see DomainEventOutbox.tenant_id.
    tenant_id = models.UUIDField(null=True, blank=True, db_index=True)
    entity_id = models.UUIDField()
    payload = models.JSONField(default=dict)
    error_message = models.TextField(blank=True)
    retry_count = models.IntegerField(default=0)
    moved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "as_domain_event_dlq"
        indexes = [
            # DB-09: the admin/DLQ list filters by workspace_id on every call.
            models.Index(fields=["workspace_id"], name="idx_dlq_workspace"),
        ]

    def __str__(self) -> str:
        return f"DLQ:{self.event_type}:{self.event_id}"


class WebhookSubscription(models.Model):
    """Webhook subscription configuration — COMP-AS-011 WebhookDispatcher.

    Stores per-workspace webhook endpoints with event-type filtering.
    REQ-L1-024, REQ-L3-WHOOK-002 (webhook config), REQ-L3-WHOOK-009 (tenant).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace_id = models.UUIDField(db_index=True)
    # Staged RLS (#1136): see DomainEventOutbox.tenant_id.
    tenant_id = models.UUIDField(null=True, blank=True, db_index=True)
    # Comma-separated event types, e.g. "RequirementCreated,WorkflowTransitioned"
    event_types = models.CharField(max_length=512, default="")
    url = models.URLField(max_length=2048)
    # Optional HMAC secret for payload signing (REQ-L3-WHOOK-004)
    secret = models.CharField(max_length=255, blank=True)
    enabled = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "as_webhook_subscription"
        indexes = [
            models.Index(
                fields=["workspace_id", "enabled"],
                name="idx_webhook_ws_enabled",
            ),
        ]

    def get_event_types_list(self) -> list:
        """Return event_types as a Python list."""
        return [t.strip() for t in self.event_types.split(",") if t.strip()]

    def __str__(self) -> str:
        return f"WebhookSubscription:{self.workspace_id}:{self.url}"


class WebhookDeliveryLog(models.Model):
    """Delivery log entry per webhook attempt — COMP-AS-011.

    REQ-L3-WHOOK-008: monitoring, DLQ inspection.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subscription = models.ForeignKey(
        WebhookSubscription,
        on_delete=models.CASCADE,
        related_name="delivery_logs",
    )
    # Staged RLS (#1136): backfilled from the owning subscription's workspace
    # (application/0031); guarded by a GUC-permissive policy (application/0032).
    tenant_id = models.UUIDField(null=True, blank=True, db_index=True)
    event_id = models.UUIDField(db_index=True)
    event_type = models.CharField(max_length=64)
    attempt = models.IntegerField(default=1)
    status_code = models.IntegerField(null=True, blank=True)
    success = models.BooleanField(default=False)
    error_message = models.TextField(blank=True)
    dispatched_at = models.DateTimeField(auto_now_add=True)
    # After MAX_RETRIES this row is "dead" — operators may retry manually
    is_dead_letter = models.BooleanField(default=False)

    class Meta:
        db_table = "as_webhook_delivery_log"
        indexes = [
            models.Index(
                fields=["subscription", "event_id"],
                name="idx_webhook_log_sub_event",
            ),
        ]

    def __str__(self) -> str:
        return f"WebhookDelivery:{self.subscription_id}:{self.event_type}:{self.attempt}"


class Comment(TenantScopedModel):
    """A human comment on any artifact (Menschen-im-System spec §4).

    Hangs on the generic ``persistence.Artifact`` rather than on a specialized
    table, so it works for all ten artifact types with no per-type branch —
    including Diagram/Icd/GlossaryTerm once the Datenmodell-Konsolidierung spec
    has given them their Artifact backing.

    Comments are **not editable**: create, resolve, delete. That is why there is
    no change history here — ``author``/``resolved_by``/``resolved_at`` already
    answer "who did what" (spec §3.3).

    ``id``, ``created_at``, ``created_by``, ``modified_at``, ``modified_by`` and
    ``version`` are inherited from ``AuditableModel`` via ``TenantScopedModel``.
    """

    artifact = models.ForeignKey(
        "persistence.Artifact",
        on_delete=models.CASCADE,
        related_name="comments",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    text = models.TextField()
    resolved = models.BooleanField(default=False)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    rule_key = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="Key of the reaction rule that wrote the comment; NULL for people.",
    )

    class Meta:
        db_table = "as_comment"
        indexes = [
            models.Index(fields=["artifact", "created_at"], name="idx_comment_artifact_ts"),
            models.Index(
                fields=["artifact", "rule_key", "resolved"],
                name="idx_comment_artifact_rule",
            ),
        ]
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Comment:{self.pk}:{self.text[:40]}"


class Notification(TenantScopedModel):
    """A pending human-facing signal (Menschen-im-System spec §5).

    Exactly four kinds, no more — the spec's scope boundary is explicit. There
    is no real-time push: the frontend fetches this table once when the
    NavigationShell mounts.

    ``artifact`` is nullable because the workflow trigger resolves it
    best-effort from a business-entity id and must never fail the transition it
    is reacting to.
    """

    KIND_TRANSITION_PENDING = "transition_pending"
    KIND_SUSPECT_FLAGGED = "suspect_flagged"
    KIND_ASSIGNED = "assigned"
    KIND_COMMENT_ADDED = "comment_added"

    KIND_CHOICES = [
        (KIND_TRANSITION_PENDING, "Transition Pending"),
        (KIND_SUSPECT_FLAGGED, "Suspect Flagged"),
        (KIND_ASSIGNED, "Assigned"),
        (KIND_COMMENT_ADDED, "Comment Added"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    kind = models.CharField(max_length=32, choices=KIND_CHOICES)
    artifact = models.ForeignKey(
        "persistence.Artifact",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    message = models.TextField()
    read = models.BooleanField(default=False)

    class Meta:
        db_table = "as_notification"
        indexes = [
            models.Index(fields=["user", "read", "created_at"], name="idx_notif_user_read_ts"),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Notification:{self.pk}:{self.kind}"


class ImportIdempotencyRecord(models.Model):
    """Replay store for the optional ``Idempotency-Key`` import contract.

    ADR-014 §3: the first request with a key claims the row (``in_flight``);
    a replay of the *same* payload after a terminal success is served from
    ``response_body`` with ``idempotent_replay=true``; a different payload on
    the same key is a ``409`` conflict. The scope is
    ``(tenant_id, user_id, endpoint, key)`` — the tenant/user dimension is
    what prevents cross-tenant key spoofing (ADR-014 §7). Only terminal
    **successes** are stored (``state=succeeded``); transient/failed runs
    delete the claim so a retry can succeed.

    Plain model (not ``TenantScopedModel``): the table carries an explicit
    ``tenant_id`` and every store query filters it, so no row-level-security
    policy is required; it deliberately has no FK to ``Tenant`` so a tenant
    deletion cannot be blocked by an infrastructure row.
    """

    STATE_IN_FLIGHT = "in_flight"
    STATE_SUCCEEDED = "succeeded"
    STATE_CHOICES = [
        (STATE_IN_FLIGHT, "In flight"),
        (STATE_SUCCEEDED, "Succeeded"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField(db_index=True)
    user_id = models.UUIDField(db_index=True)
    #: Logical endpoint identity, e.g. the URL route name
    #: (``workspace-reqif-import``); keeps the key space per-endpoint.
    endpoint = models.CharField(max_length=64)
    key = models.CharField(max_length=255)
    #: Keyed HMAC-SHA-256 over (method, path, payload, dry_run) — hex digest,
    #: 64 chars, no plaintext payload. Keyed with IMPORT_FINGERPRINT_SECRET (or
    #: a SECRET_KEY-derived fallback) per ADR-014 §7 / D2a; the column width is
    #: unchanged because the digest is still 64 hex chars (no migration).
    request_fingerprint = models.CharField(max_length=64)
    state = models.CharField(
        max_length=16, choices=STATE_CHOICES, default=STATE_IN_FLIGHT
    )
    status_code = models.IntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    #: Set on claim/takeover; an in-flight row older than the stale window may
    #: be taken over by a new request (crashed worker must not lock a key).
    claimed_at = models.DateTimeField(default=timezone.now)
    #: ``expires_at`` is queried by the purge task but needs no leading-column
    #: index of its own: the opportunistic purge filters ``expires_at__lt`` and
    #: the row volume is bounded by TTL × rate + the per-tenant cap (ADR-014
    #: §3/§7), so a full scan of a small table is cheaper than maintaining an
    #: index on every claim/finalize write. F7: ``db_index=True`` removed.
    expires_at = models.DateTimeField()

    class Meta:
        db_table = "as_import_idempotency"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant_id", "user_id", "endpoint", "key"],
                name="uniq_import_idem_scope_key",
            ),
        ]

    def __str__(self) -> str:
        return f"ImportIdempotency:{self.endpoint}:{self.key}:{self.state}"


__all__ = [
    "Adr",
    "ChangeRequest",
    "ChangeRequestAffectedItem",
    "Comment",
    "DomainEventDLQ",
    "DomainEventOutbox",
    "Goal",
    "ImportIdempotencyRecord",
    "Issue",
    "MainGoal",
    "Notification",
    "Risk",
    "WebhookDeliveryLog",
    "WebhookSubscription",
]
