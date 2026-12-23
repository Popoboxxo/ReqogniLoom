"""Reaction jobs and linked recomputation (SPEC-reaction-rules 4.2, 4.4, 6.5).

A ``ReactionJob`` is created inline in the transaction of the write/link/delete
that caused it. ``transaction.on_commit`` nudges the Celery task; the beat
sweeper picks up queued jobs that no nudge reached. The job always recomputes
from the current state, locks each target item with ``select_for_update`` and
tracks runtime loops per path (diamonds are allowed, a repeated ``(item, rule)``
pair on one path sets ``loop_detected`` and ends the chain).
"""
from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from celery import current_app
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Model
from django.utils import timezone

import application.reaction_rules.engine as engine_module
from application import artifact_freeze
from application.artifact_attribute_gateway import ARTIFACT_SYSTEM_FIELD_NAMES
from application.artifact_freeze import ArtifactFreezeLookupError, is_released
from application.artifact_version_service import refresh_head_revision
from application.comment_service import CommentService
from application.reaction_rule_service import ReactionRuleService
from application.reaction_rules.engine import (
    RecomputeAction,
    RuleOutcome,
    apply_recompute,
)
from application.reaction_rules.graph import rule_expressions
from application.reaction_rules.writes import rules_suspended
from audit.events import AuditableOperationOccurred
from audit.writer import get_writer
from auth_tenancy.admin_gates import is_tenant_admin
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN
from auth_tenancy.services.authorization import AuthorizationService
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for
from persistence.custom_fields import coerce_custom_fields
from persistence.errors import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from persistence.middleware import tenant_scoped
from persistence.models import (
    Artifact,
    LifecycleStatus,
    ReactionJob,
    ReactionRule,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext

logger = logging.getLogger(__name__)

#: Items processed per workspace recompute block (spec 4.4).
BLOCK_SIZE = 200
#: Maximum items a single triggered chain may touch before ``partial``.
MAX_CHAIN_ITEMS = 1000
#: Maximum chain depth (spec 4.2); deeper branches end.
MAX_CHAIN_DEPTH = 10
#: Retries for a version conflict outside the row lock (spec 4.4).
MAX_VERSION_RETRIES = 3
#: Comment text a released target gets instead of a recomputation.
RECOMPUTE_COMMENT = "Neuberechnung nötig"
#: ``Comment.rule_key`` for a workspace-wide recomputation (no single rule).
RECOMPUTE_RULE_KEY = "recompute"
LOOP_PROTOCOL_CODE = "RULE_LOOP_DETECTED"
CASCADE_LIMIT_CODE = "RULE_CASCADE_LIMIT"
RUN_JOB_FAILED_CODE = "RULE_JOB_FAILED"
#: Running jobs untouched for this long are reclaimed by the sweeper.
DEFAULT_RUNNING_STALE_SECONDS = 900


class VersionConflict(RuntimeError):
    """A foreign writer changed the target between read and compare-and-swap."""


class _LoopDetected(Exception):
    """A ``(item, rule)`` pair repeated on the current path (spec 4.2)."""

    def __init__(
        self,
        artifact_id: UUID,
        entity_id: UUID,
        item_type: str,
        rule: ReactionRule,
        *,
        workspace_id: UUID | None = None,
    ) -> None:
        super().__init__(f"Reaction rule loop at {item_type} {artifact_id}")
        self.artifact_id = artifact_id
        self.entity_id = entity_id
        self.item_type = item_type
        self.rule = rule
        self.workspace_id = workspace_id


@dataclass
class _ItemResult:
    changed: int = 0
    skipped: int = 0
    failed: int = 0
    error: dict[str, Any] | None = None
    loop_detected: bool = False
    outcome: RuleOutcome | None = None
    applied_rules: list[ReactionRule] = field(default_factory=list)
    recomputes: list[RecomputeAction] = field(default_factory=list)
    workspace_id: UUID | None = None
    item_type: str = ""


def _cascade_limit() -> int:
    return int(getattr(settings, "REACTION_RULES_CASCADE_LIMIT", MAX_CHAIN_ITEMS))


def _block_size() -> int:
    return int(getattr(settings, "REACTION_RULES_RECOMPUTE_BLOCK_SIZE", BLOCK_SIZE))


def _set_tenant(ctx: AuthContext) -> None:
    # A local test double may carry no tenant; leave the active context alone
    # then instead of clearing it (rules stay off, see the hooks below).
    tenant_id = getattr(ctx, "tenant_id", None)
    if tenant_id is None:
        return
    TenantContext.set_tenant(tenant_id)


def _workspace_roles(ctx: AuthContext, workspace_id: UUID) -> tuple[str, ...]:
    """The caller's roles in exactly this workspace (never the union)."""
    fence = ctx.api_key_workspace_ids
    if fence and str(workspace_id) not in fence:
        return ()
    if ctx.workspace_id == workspace_id:
        return ctx.active_roles
    return AuthorizationService().active_roles_for(
        user_id=ctx.user_id, workspace_id=workspace_id
    )


def _require_workspace_write(ctx: AuthContext, workspace_id: UUID | None) -> None:
    """Require the workspace admin role in exactly this workspace.

    Tenant-wide state (``workspace_id is None``) requires a strict, unfenced
    tenant administrator. A workspace-scoped job/recompute requires ``admin``
    in that exact workspace — editors and a pure tenant administrator are not
    workspace administrators (REQ-L2-AT-021).
    """
    if workspace_id is None:
        if ctx.api_key_workspace_ids or not is_tenant_admin(ctx):
            raise PermissionDeniedError(
                "Tenant-wide reaction jobs require a tenant administrator."
            )
        return
    if ctx.api_key_workspace_ids and str(workspace_id) not in ctx.api_key_workspace_ids:
        raise PermissionDeniedError(
            "Reaction jobs require the admin role in this workspace."
        )
    roles = set(_workspace_roles(ctx, workspace_id))
    if ROLE_ADMIN not in roles:
        raise PermissionDeniedError(
            "Reaction jobs require the admin role in this workspace."
        )


def _require_job_write(ctx: AuthContext, job: ReactionJob) -> None:
    """Job actions follow the job's rule scope (REQ-L2-AT-021)."""
    rule = job.rule if job.rule_id else None
    if rule is not None and rule.workspace_id is None:
        _require_workspace_write(ctx, None)
        return
    if rule is not None and rule.workspace_id is not None:
        _require_workspace_write(ctx, rule.workspace_id)
        return
    _require_workspace_write(ctx, _job_workspace_id(job))


def _job_workspace_id(job: ReactionJob) -> UUID | None:
    if job.workspace_id is not None:
        return job.workspace_id
    if job.source_artifact_id is not None:
        workspace_id = (
            Artifact.objects.filter(id=job.source_artifact_id)
            .values_list("workspace_id", flat=True)
            .first()
        )
        if workspace_id is not None:
            return workspace_id
    if job.rule_id is not None:
        return (
            ReactionRule.objects.filter(id=job.rule_id)
            .values_list("workspace_id", flat=True)
            .first()
        )
    return None


def _trigger_user_id(ctx: AuthContext) -> UUID | None:
    return None if ctx.user_id == UUID(int=0) else ctx.user_id


def _context_for_job(job: ReactionJob) -> AuthContext:
    if job.triggered_by_id:
        return AuthContext(
            user_id=job.triggered_by_id,
            tenant_id=job.tenant_id,
            active_roles=(),
            auth_method=AuthMethod.SYSTEM,
        )
    return AuthContext.system(tenant_id=job.tenant_id)


def _context_for_hook(tenant_id: UUID, actor_id: UUID | None) -> AuthContext:
    if actor_id is not None and User.objects.filter(id=actor_id).exists():
        return AuthContext(
            user_id=actor_id,
            tenant_id=tenant_id,
            active_roles=(),
            auth_method=AuthMethod.SYSTEM,
        )
    return AuthContext.system(tenant_id=tenant_id)


def _rules_enabled() -> bool:
    return bool(getattr(settings, "REACTION_RULES_ENABLED", True))


def _has_active_rules(ctx: AuthContext, workspace_id: UUID | None = None) -> bool:
    from django.db.models import Q

    rows = ReactionRule.objects.filter(active=True)
    if workspace_id is not None:
        rows = rows.filter(Q(workspace_id=workspace_id) | Q(workspace_id__isnull=True))
    return rows.exists()


def _workspace_rules(ctx: AuthContext, workspace_id: UUID) -> list[ReactionRule]:
    return ReactionRuleService().effective_rules_for_workspace(ctx, workspace_id)


def _rule_linked_reads(rule: ReactionRule) -> set[tuple[str, str, str | None]]:
    reads: set[tuple[str, str, str | None]] = set()
    for expression in rule_expressions(rule):
        reads.update(expression.linked_reads)
    return reads


def _recompute_actions(rule: ReactionRule) -> list[dict[str, Any]]:
    return [
        action
        for action in (rule.actions or [])
        if isinstance(action, dict) and action.get("type") == "recompute_linked"
    ]


def _targets_for_action(
    action: dict[str, Any], source_artifact_id: UUID, workspace_id: UUID | None
) -> set[str]:
    link_type = action.get("link_type")
    direction = action.get("direction")
    target_type = action.get("item_type")
    if not link_type or not target_type:
        return set()
    if direction == "incoming":
        rows = TraceLink.objects.filter(
            link_type=link_type,
            target_id=source_artifact_id,
            source__artifact_type=target_type,
            **(
                {"source__workspace_id": workspace_id}
                if workspace_id is not None
                else {}
            ),
        ).values_list("source_id", flat=True)
    else:
        rows = TraceLink.objects.filter(
            link_type=link_type,
            source_id=source_artifact_id,
            target__artifact_type=target_type,
            **(
                {"target__workspace_id": workspace_id}
                if workspace_id is not None
                else {}
            ),
        ).values_list("target_id", flat=True)
    return {str(value) for value in rows.distinct()}


def _targets_for_linked_reads(
    rule: ReactionRule,
    source_artifact_id: UUID,
    workspace_id: UUID,
    *,
    changed_fields: set[str] | None = None,
    all_fields: bool = False,
) -> set[str]:
    targets: set[str] = set()
    for link_type, direction, attribute in _rule_linked_reads(rule):
        if not all_fields:
            if attribute is None:
                continue
            if changed_fields is not None and attribute not in changed_fields:
                continue
        if direction == "incoming":
            rows = TraceLink.objects.filter(
                link_type=link_type,
                source_id=source_artifact_id,
                target__workspace_id=workspace_id,
                target__artifact_type=rule.item_type,
            ).values_list("target_id", flat=True)
        else:
            rows = TraceLink.objects.filter(
                link_type=link_type,
                target_id=source_artifact_id,
                source__workspace_id=workspace_id,
                source__artifact_type=rule.item_type,
            ).values_list("source_id", flat=True)
        targets.update(str(value) for value in rows.distinct())
    return targets


def _aggregation_jobs(
    ctx: AuthContext,
    workspace_id: UUID,
    source_artifact_id: UUID,
    *,
    changed_fields: set[str] | None = None,
    all_fields: bool = False,
) -> list[tuple[ReactionRule, set[str]]]:
    jobs: list[tuple[ReactionRule, set[str]]] = []
    for rule in _workspace_rules(ctx, workspace_id):
        if rule.trigger.get("kind") != "attributes_changed":
            continue
        if not any(
            isinstance(action, dict) and action.get("type") == "set_value"
            for action in (rule.actions or [])
        ):
            continue
        if not _rule_linked_reads(rule):
            continue
        targets = _targets_for_linked_reads(
            rule,
            source_artifact_id,
            workspace_id,
            changed_fields=changed_fields,
            all_fields=all_fields,
        )
        if targets:
            jobs.append((rule, targets))
    return jobs


def _enqueue_job(
    ctx: AuthContext,
    rule: ReactionRule,
    source_artifact_id: UUID,
    targets: set[str] | list[str],
    *,
    workspace_id: UUID | None = None,
    item_type: str | None = None,
) -> ReactionJob:
    target_ids = list(dict.fromkeys(str(target) for target in targets))
    for _attempt in range(3):
        try:
            with transaction.atomic():
                existing = (
                    ReactionJob.objects.select_for_update()
                    .filter(
                        rule=rule,
                        source_artifact_id=source_artifact_id,
                        status=ReactionJob.Status.QUEUED,
                    )
                    .order_by("created_at")
                    .first()
                )
                if existing is not None:
                    merged = list(
                        dict.fromkeys([*(existing.targets or []), *target_ids])
                    )
                    if merged != (existing.targets or []):
                        existing.targets = merged
                        existing.total = len(merged)
                        existing.save(
                            update_fields=["targets", "total", "modified_at"]
                        )
                    return existing
                try:
                    with transaction.atomic():
                        job = ReactionJob.objects.create(
                            tenant_id=ctx.tenant_id,
                            rule=rule,
                            source_artifact_id=source_artifact_id,
                            triggered_by_id=_trigger_user_id(ctx),
                            status=ReactionJob.Status.QUEUED,
                            kind=ReactionJob.Kind.LINKED,
                            workspace_id=(
                                workspace_id
                                if workspace_id is not None
                                else rule.workspace_id
                            ),
                            item_type=item_type or rule.item_type,
                            targets=target_ids,
                            total=len(target_ids),
                        )
                except IntegrityError:
                    # A concurrent enqueue won the partial unique index: loop
                    # and lock/re-check the queued row; if it moved to running,
                    # the next iteration creates a fresh queued job.
                    continue
                _schedule_nudge(str(job.id), str(ctx.tenant_id))
                return job
        except IntegrityError:
            continue
    raise RuntimeError("Could not enqueue reaction job after concurrent races")


def _schedule_nudge(job_id: str, tenant_id: str) -> None:
    transaction.on_commit(lambda: _nudge(job_id, tenant_id))


def _nudge(job_id: str, tenant_id: str) -> None:
    try:
        # Sent by task name instead of importing application.tasks: tasks
        # already imports this module lazily and the architecture gate rejects
        # the resulting module-level import cycle.
        current_app.send_task(
            "application.run_reaction_job", args=[job_id, tenant_id]
        )
    except Exception:
        logger.exception("Reaction job nudge failed for job=%s", job_id)


# ---------------------------------------------------------------------------
# Public interface (spec 6.5)
# ---------------------------------------------------------------------------


def enqueue(
    ctx: AuthContext, rule: ReactionRule, source_artifact_id: UUID | str
) -> ReactionJob:
    """Create (or reuse) a linked recompute job for *rule* and its source."""
    _set_tenant(ctx)
    source_id = UUID(str(source_artifact_id))
    if not isinstance(rule, ReactionRule):
        rule = ReactionRule.objects.filter(id=UUID(str(rule))).first()
        if rule is None:
            raise NotFoundError(f"Reaction rule '{rule}' not found")
    artifact = Artifact.objects.filter(id=source_id).first()
    workspace_id = artifact.workspace_id if artifact else rule.workspace_id
    if rule.workspace_id is None:
        _require_workspace_write(ctx, None)
    else:
        _require_workspace_write(ctx, rule.workspace_id)
        if workspace_id is not None and workspace_id != rule.workspace_id:
            _require_workspace_write(ctx, workspace_id)
    targets: set[str] = set()
    for action in _recompute_actions(rule):
        targets |= _targets_for_action(action, source_id, workspace_id)
    if _rule_linked_reads(rule) and workspace_id is not None:
        targets |= _targets_for_linked_reads(
            rule, source_id, workspace_id, all_fields=True
        )
    return _enqueue_job(
        ctx,
        rule,
        source_id,
        targets,
        workspace_id=workspace_id,
        item_type=rule.item_type,
    )


def run(job_id: UUID | str) -> None:
    """Execute one job (Celery task ``application.run_reaction_job``)."""
    job_uuid = UUID(str(job_id))
    if TenantContext.is_set():
        job = ReactionJob.objects.filter(id=job_uuid).first()
        if job is None:
            return
        tenant_id = job.tenant_id
    else:
        job = ReactionJob.unscoped.filter(id=job_uuid).first()
        if job is None:
            return
        tenant_id = job.tenant_id
    with tenant_scoped(tenant_id):
        _run(job_uuid)


def _failed_artifact_ids(job: ReactionJob) -> list[str]:
    return list(
        dict.fromkeys(
            str(error["artifact_id"])
            for error in (job.errors or [])
            if isinstance(error, dict) and error.get("artifact_id")
        )
    )


def retry_failed(ctx: AuthContext, job_id: UUID | str) -> ReactionJob:
    """Requeue only the items a previous run reported as failed."""
    _set_tenant(ctx)
    job_uuid = UUID(str(job_id))
    with transaction.atomic():
        job = ReactionJob.objects.select_for_update().filter(id=job_uuid).first()
        if job is None:
            raise NotFoundError(f"Reaction job '{job_id}' not found")
        _require_job_write(ctx, job)
        if job.status == ReactionJob.Status.RUNNING:
            raise ValidationError("Reaction job is running; it cannot be retried")
        if job.status == ReactionJob.Status.QUEUED:
            return job
        failed_ids = _failed_artifact_ids(job)
        if not failed_ids:
            return job
        if job.kind == ReactionJob.Kind.WORKSPACE:
            job.targets = list(dict.fromkeys([*(job.targets or []), *failed_ids]))
            job.failed_count = 0
            job.errors = []
            job.loop_detected = False
            job.status = ReactionJob.Status.QUEUED
            job.save(
                update_fields=[
                    "targets",
                    "failed_count",
                    "errors",
                    "loop_detected",
                    "status",
                    "modified_at",
                ]
            )
            _schedule_nudge(str(job.id), str(ctx.tenant_id))
            return job
        job.targets = list(dict.fromkeys(failed_ids))
        job.total = len(job.targets)
        job.changed = 0
        job.skipped = 0
        job.failed_count = 0
        job.errors = []
        job.loop_detected = False
        job.status = ReactionJob.Status.QUEUED
        job.save(
            update_fields=[
                "targets",
                "total",
                "changed",
                "skipped",
                "failed_count",
                "errors",
                "loop_detected",
                "status",
                "modified_at",
            ]
        )
        _schedule_nudge(str(job.id), str(ctx.tenant_id))
        return job


def cancel(ctx: AuthContext, job_id: UUID | str) -> ReactionJob:
    """Cancel a queued job immediately; a running job stops at its next item."""
    _set_tenant(ctx)
    job_uuid = UUID(str(job_id))
    with transaction.atomic():
        job = ReactionJob.objects.select_for_update().filter(id=job_uuid).first()
        if job is None:
            raise NotFoundError(f"Reaction job '{job_id}' not found")
        _require_job_write(ctx, job)
        if job.status in (ReactionJob.Status.QUEUED, ReactionJob.Status.RUNNING):
            job.status = ReactionJob.Status.CANCELLED
            job.save(update_fields=["status", "modified_at"])
        return job


def cancel_for_rule(ctx: AuthContext, rule_id: UUID | str) -> int:
    """Cancel waiting jobs of a deleted or deactivated rule (spec 4.4)."""
    _set_tenant(ctx)
    return ReactionJob.objects.filter(
        rule_id=UUID(str(rule_id)), status=ReactionJob.Status.QUEUED
    ).update(status=ReactionJob.Status.CANCELLED, modified_at=timezone.now())


def recompute_workspace(
    ctx: AuthContext,
    workspace_id: UUID | str,
    item_type: str,
    *,
    resume_job_id: UUID | str | None = None,
) -> ReactionJob:
    """Recompute every item of *item_type* in *workspace_id* (no cap)."""
    _set_tenant(ctx)
    ws_id = UUID(str(workspace_id))
    if not Workspace.objects.filter(id=ws_id).exists():
        raise NotFoundError(f"Workspace '{workspace_id}' not found")
    _require_workspace_write(ctx, ws_id)
    if item_type not in ARTIFACT_TYPE_MODELS:
        raise ValidationError(f"Unknown item type '{item_type}'")
    if resume_job_id is not None:
        with transaction.atomic():
            job = (
                ReactionJob.objects.select_for_update()
                .filter(id=UUID(str(resume_job_id)))
                .first()
            )
            if job is None:
                raise NotFoundError(f"Reaction job '{resume_job_id}' not found")
            if (
                job.kind != ReactionJob.Kind.WORKSPACE
                or job.workspace_id != ws_id
                or job.item_type != item_type
            ):
                raise ValidationError(
                    "Reaction job does not belong to this workspace/item type"
                )
            if job.status == ReactionJob.Status.RUNNING:
                raise ValidationError(
                    "Reaction job is running; it cannot be resumed"
                )
            if job.status != ReactionJob.Status.SUCCEEDED:
                job.status = ReactionJob.Status.QUEUED
                job.save(update_fields=["status", "modified_at"])
                _schedule_nudge(str(job.id), str(ctx.tenant_id))
            return job
    total = Artifact.objects.filter(
        workspace_id=ws_id, artifact_type=item_type
    ).count()
    job = ReactionJob.objects.create(
        tenant_id=ctx.tenant_id,
        rule=None,
        source_artifact=None,
        triggered_by_id=_trigger_user_id(ctx),
        status=ReactionJob.Status.QUEUED,
        kind=ReactionJob.Kind.WORKSPACE,
        workspace_id=ws_id,
        item_type=item_type,
        targets=[],
        total=total,
    )
    _schedule_nudge(str(job.id), str(ctx.tenant_id))
    return job


# ---------------------------------------------------------------------------
# Hook entry points (writes / transitions / links / delete)
# ---------------------------------------------------------------------------


def enqueue_after_write(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    changed: set[str],
    outcome: RuleOutcome,
) -> None:
    """Enqueue recompute_linked and aggregation jobs after a write."""
    if not _rules_enabled() or rules_suspended():
        return
    artifact = getattr(entity, "artifact", None)
    if artifact is None:
        return
    _set_tenant(ctx)
    if not _has_active_rules(ctx, artifact.workspace_id):
        return
    for recompute in outcome.recomputes:
        targets = _targets_for_action(
            recompute.action, artifact.id, artifact.workspace_id
        )
        if targets:
            _enqueue_job(
                ctx,
                recompute.rule,
                artifact.id,
                targets,
                workspace_id=artifact.workspace_id,
                item_type=recompute.rule.item_type,
            )
    changed_fields = set(changed) | set(outcome.changes)
    for rule, targets in _aggregation_jobs(
        ctx, artifact.workspace_id, artifact.id, changed_fields=changed_fields
    ):
        _enqueue_job(
            ctx,
            rule,
            artifact.id,
            targets,
            workspace_id=artifact.workspace_id,
            item_type=rule.item_type,
        )


def enqueue_after_transition(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    from_state: str,
    to_state: str,
) -> None:
    """Enqueue aggregation jobs when an item's state changes (incl. outdate)."""
    if not _rules_enabled() or rules_suspended():
        return
    artifact = getattr(entity, "artifact", None)
    if artifact is None:
        return
    _set_tenant(ctx)
    if not _has_active_rules(ctx, artifact.workspace_id):
        return
    outdated = LifecycleStatus.OUTDATED.value in (str(from_state), str(to_state))
    for rule, targets in _aggregation_jobs(
        ctx,
        artifact.workspace_id,
        artifact.id,
        changed_fields=None if outdated else {"status"},
        all_fields=outdated,
    ):
        _enqueue_job(
            ctx,
            rule,
            artifact.id,
            targets,
            workspace_id=artifact.workspace_id,
            item_type=rule.item_type,
        )


def _as_uuid(value: Any) -> UUID | None:
    """*value* as a UUID, or ``None`` when it cannot address a row.

    Unit tests hand entity doubles (``MagicMock``) into the delete hooks. Such
    a value is not a persisted row; querying with it would raise inside
    Django's UUID coercion instead of letting the hook run no rules, which is
    the ruling for an item without a backing artifact.
    """
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            return None
    return None


def on_before_delete(ctx: AuthContext, artifact_id: UUID) -> None:
    """Enqueue linked recomputations before the artifact (and its links) go."""
    if not _rules_enabled() or rules_suspended():
        return
    artifact_uuid = _as_uuid(artifact_id)
    if artifact_uuid is None:
        return  # no backing artifact: no rules
    _set_tenant(ctx)
    artifact = Artifact.objects.filter(id=artifact_uuid).first()
    if artifact is None:
        return
    if not _has_active_rules(ctx, artifact.workspace_id):
        return
    for rule, targets in _aggregation_jobs(
        ctx, artifact.workspace_id, artifact.id, all_fields=True
    ):
        _enqueue_job(
            ctx,
            rule,
            artifact.id,
            targets,
            workspace_id=artifact.workspace_id,
            item_type=rule.item_type,
        )


def on_links_changed(
    tenant_id: UUID | None,
    changes: list[dict[str, Any]],
    actor_id: UUID | None,
) -> None:
    """Recompute linked aggregations after link create/update/delete."""
    if not tenant_id or not changes:
        return
    if not _rules_enabled() or rules_suspended():
        return
    ctx = _context_for_hook(UUID(str(tenant_id)), actor_id)
    _set_tenant(ctx)
    if not ReactionRule.objects.filter(active=True).exists():
        return
    endpoint_ids: set[UUID] = set()
    for change in changes:
        for key in ("source_id", "target_id"):
            value = change.get(key)
            if value is not None:
                endpoint_ids.add(UUID(str(value)))
    if not endpoint_ids:
        return
    artifacts = {
        str(row["id"]): row
        for row in Artifact.objects.filter(id__in=endpoint_ids).values(
            "id", "artifact_type", "workspace_id", "lifecycle_status"
        )
    }
    grouped: dict[UUID, list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]] = {}
    for change in changes:
        source = artifacts.get(str(change.get("source_id")))
        target = artifacts.get(str(change.get("target_id")))
        if source is None or target is None:
            continue
        if source["workspace_id"] is None or source["workspace_id"] != target["workspace_id"]:
            continue
        grouped.setdefault(source["workspace_id"], []).append((change, source, target))
    for workspace_id, rows in grouped.items():
        if not _has_active_rules(ctx, workspace_id):
            continue
        rules = _workspace_rules(ctx, workspace_id)
        for rule in rules:
            if rule.trigger.get("kind") != "attributes_changed":
                continue
            if not any(
                isinstance(action, dict) and action.get("type") == "set_value"
                for action in (rule.actions or [])
            ):
                continue
            reads = _rule_linked_reads(rule)
            if not reads:
                continue
            for change, source, target in rows:
                link_types = {
                    value
                    for value in (
                        change.get("link_type"),
                        change.get("old_link_type"),
                    )
                    if value
                }
                for link_type, direction, _attribute in reads:
                    if link_type not in link_types:
                        continue
                    if direction == "incoming":
                        own, linked = target, source
                    else:
                        own, linked = source, target
                    if rule.item_type != own["artifact_type"]:
                        continue
                    _enqueue_job(
                        ctx,
                        rule,
                        linked["id"],
                        {str(own["id"])},
                        workspace_id=workspace_id,
                        item_type=rule.item_type,
                    )


def _recover_stale_running(seconds: int) -> int:
    """Requeue running jobs that have been untouched for *seconds*."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=max(0, seconds))
    return ReactionJob.objects.filter(
        status=ReactionJob.Status.RUNNING, modified_at__lte=cutoff
    ).update(status=ReactionJob.Status.QUEUED, modified_at=now)


def sweep_queued_jobs() -> int:
    """Dispatch queued jobs to Celery workers across tenants (beat task)."""
    stale_seconds = int(
        getattr(
            settings,
            "REACTION_RULES_RUNNING_STALE_SECONDS",
            DEFAULT_RUNNING_STALE_SECONDS,
        )
    )
    dispatched = 0
    for tenant_id in Tenant.objects.values_list("id", flat=True).iterator():
        try:
            with tenant_scoped(tenant_id):
                _recover_stale_running(stale_seconds)
                job_ids = list(
                    ReactionJob.objects.filter(status=ReactionJob.Status.QUEUED)
                    .order_by("created_at")
                    .values_list("id", flat=True)
                )
                for job_id in job_ids:
                    try:
                        current_app.send_task(
                            "application.run_reaction_job",
                            args=[str(job_id), str(tenant_id)],
                        )
                        dispatched += 1
                    except Exception:
                        logger.exception(
                            "Could not dispatch reaction job %s", job_id
                        )
        except Exception:
            logger.exception("Reaction job sweep failed for tenant %s", tenant_id)
    return dispatched


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _run(job_uuid: UUID) -> None:
    with transaction.atomic():
        job = ReactionJob.objects.select_for_update().filter(id=job_uuid).first()
        if job is None or job.status != ReactionJob.Status.QUEUED:
            return
        job.status = ReactionJob.Status.RUNNING
        job.save(update_fields=["status", "modified_at"])
    try:
        ctx = _context_for_job(job)
        if job.kind == ReactionJob.Kind.WORKSPACE:
            _run_workspace(ctx, job)
        else:
            _run_linked(ctx, job)
    except Exception as exc:
        if job.kind == ReactionJob.Kind.WORKSPACE:
            _requeue_if_running(job)
        else:
            _fail_if_running(job, exc)
        raise


def _fresh_status(job_id: UUID) -> str | None:
    return (
        ReactionJob.objects.filter(id=job_id)
        .values_list("status", flat=True)
        .first()
    )


def _persist_fields(job: ReactionJob, field_names: list[str]) -> None:
    """Persist progress fields without touching the workflow status column."""
    values = {name: getattr(job, name) for name in field_names}
    values["modified_at"] = timezone.now()
    ReactionJob.objects.filter(id=job.id).update(**values)


def _requeue_if_running(job: ReactionJob) -> bool:
    updated = ReactionJob.objects.filter(
        id=job.id, status=ReactionJob.Status.RUNNING
    ).update(
        status=ReactionJob.Status.QUEUED,
        total=job.total,
        changed=job.changed,
        skipped=job.skipped,
        failed_count=job.failed_count,
        errors=job.errors or [],
        loop_detected=job.loop_detected,
        resume_cursor=job.resume_cursor,
        targets=job.targets or [],
        modified_at=timezone.now(),
    )
    if updated:
        job.status = ReactionJob.Status.QUEUED
        return True
    job.refresh_from_db()
    return False


def _fail_if_running(job: ReactionJob, exc: Exception) -> None:
    error = {"code": RUN_JOB_FAILED_CODE, "detail": str(exc)}
    with transaction.atomic():
        current = (
            ReactionJob.objects.select_for_update().filter(id=job.id).first()
        )
        if current is None or current.status != ReactionJob.Status.RUNNING:
            job.refresh_from_db()
            return
        current.status = ReactionJob.Status.FAILED
        current.failed_count += 1
        current.errors = [*(current.errors or []), error]
        current.save(
            update_fields=["status", "failed_count", "errors", "modified_at"]
        )
        job.status = current.status
        job.failed_count = current.failed_count
        job.errors = current.errors


def _continue_workspace(job: ReactionJob) -> bool:
    updated = ReactionJob.objects.filter(
        id=job.id, status=ReactionJob.Status.RUNNING
    ).update(
        status=ReactionJob.Status.QUEUED,
        total=job.total,
        changed=job.changed,
        skipped=job.skipped,
        failed_count=job.failed_count,
        errors=job.errors or [],
        loop_detected=job.loop_detected,
        resume_cursor=job.resume_cursor,
        targets=job.targets or [],
        modified_at=timezone.now(),
    )
    if updated:
        job.status = ReactionJob.Status.QUEUED
        _schedule_nudge(str(job.id), str(job.tenant_id))
        return True
    job.refresh_from_db()
    return False


def _mark_cancelled(job: ReactionJob, field_names: list[str] | None = None) -> None:
    names = field_names or []
    values = {name: getattr(job, name) for name in names}
    updated = ReactionJob.objects.filter(
        id=job.id,
        status__in=[ReactionJob.Status.RUNNING, ReactionJob.Status.QUEUED],
    ).update(status=ReactionJob.Status.CANCELLED, **values, modified_at=timezone.now())
    if updated:
        job.status = ReactionJob.Status.CANCELLED
    else:
        job.refresh_from_db()


def _rule_is_active(job: ReactionJob) -> bool:
    if job.rule_id is None:
        return False
    return ReactionRule.objects.filter(
        id=job.rule_id, active=True
    ).exists()


def _run_workspace(ctx: AuthContext, job: ReactionJob) -> None:
    """Process one block of at most ``BLOCK_SIZE`` items, then continue."""
    block_size = _block_size()
    retry_mode = bool(job.targets)
    remaining_targets: list[str] = []
    if retry_mode:
        all_targets = [str(target) for target in (job.targets or [])]
        selected = all_targets[:block_size]
        remaining_targets = all_targets[block_size:]
        block_ids = [UUID(value) for value in selected]
    else:
        cursor = job.resume_cursor or None
        rows = Artifact.objects.filter(
            workspace_id=job.workspace_id, artifact_type=job.item_type
        )
        if cursor:
            rows = rows.filter(id__gt=UUID(cursor))
        block_ids = list(
            rows.order_by("id").values_list("id", flat=True)[:block_size]
        )
    processed: list[UUID] = []
    try:
        for artifact_id in block_ids:
            if _fresh_status(job.id) == ReactionJob.Status.CANCELLED:
                if retry_mode:
                    job.targets = [
                        str(value) for value in block_ids[len(processed) :]
                    ] + remaining_targets
                elif processed:
                    job.resume_cursor = str(processed[-1])
                _persist_fields(
                    job,
                    [
                        "resume_cursor",
                        "targets",
                        "changed",
                        "skipped",
                        "failed_count",
                        "errors",
                        "loop_detected",
                    ],
                )
                return
            result = _process_item_with_retries(
                ctx, job, artifact_id, path=(), chain=False
            )
            _apply_result_to_job(job, result)
            processed.append(artifact_id)
    except Exception:
        if retry_mode:
            job.targets = [
                str(value) for value in block_ids[len(processed) :]
            ] + remaining_targets
        elif processed:
            job.resume_cursor = str(processed[-1])
        raise
    if _fresh_status(job.id) == ReactionJob.Status.CANCELLED:
        if retry_mode:
            job.targets = [
                str(value) for value in block_ids[len(processed) :]
            ] + remaining_targets
        elif processed:
            job.resume_cursor = str(processed[-1])
        _persist_fields(
            job,
            [
                "resume_cursor",
                "targets",
                "changed",
                "skipped",
                "failed_count",
                "errors",
                "loop_detected",
            ],
        )
        return
    if retry_mode:
        job.targets = list(remaining_targets)
        if job.targets:
            _continue_workspace(job)
        else:
            _finalize_job(job)
        return
    if processed:
        job.resume_cursor = str(processed[-1])
    has_more = bool(processed) and Artifact.objects.filter(
        workspace_id=job.workspace_id,
        artifact_type=job.item_type,
        id__gt=processed[-1],
    ).exists()
    if has_more:
        _continue_workspace(job)
    else:
        _finalize_job(job)


def _run_linked(ctx: AuthContext, job: ReactionJob) -> None:
    if job.rule_id is None:
        _mark_cancelled(job)
        return
    rule = ReactionRule.objects.filter(id=job.rule_id).first()
    if rule is None or not rule.active:
        _mark_cancelled(job)
        return
    initial = [str(target) for target in (job.targets or [])]
    if not initial and job.source_artifact_id is not None and job.workspace_id is not None:
        targets: set[str] = set()
        for action in _recompute_actions(rule):
            targets |= _targets_for_action(
                action, job.source_artifact_id, job.workspace_id
            )
        if _rule_linked_reads(rule):
            targets |= _targets_for_linked_reads(
                rule, job.source_artifact_id, job.workspace_id, all_fields=True
            )
        initial = sorted(targets)
    initial_path: tuple[tuple[str, str], ...] = ()
    if (
        job.source_artifact_id is not None
        and _recompute_actions(rule)
    ):
        initial_path = ((str(job.source_artifact_id), str(rule.id)),)
    worklist: deque[tuple[str, tuple[tuple[str, str], ...]]] = deque(
        (target, initial_path) for target in initial
    )
    if not job.total:
        job.total = len(worklist)
    cascade_limit = _cascade_limit()
    processed = 0
    truncated = False
    while worklist:
        if _fresh_status(job.id) == ReactionJob.Status.CANCELLED:
            _mark_cancelled(
                job,
                [
                    "total",
                    "changed",
                    "skipped",
                    "failed_count",
                    "errors",
                    "loop_detected",
                ],
            )
            return
        if not _rule_is_active(job):
            _mark_cancelled(
                job,
                [
                    "total",
                    "changed",
                    "skipped",
                    "failed_count",
                    "errors",
                    "loop_detected",
                ],
            )
            return
        if processed >= cascade_limit:
            truncated = True
            break
        artifact_id, path = worklist.popleft()
        if len(path) > MAX_CHAIN_DEPTH:
            continue
        processed += 1
        result = _process_item_with_retries(
            ctx, job, UUID(artifact_id), path=path, chain=True
        )
        _apply_result_to_job(job, result)
        if result.loop_detected:
            job.loop_detected = True
            break
        if result.failed or result.skipped or result.outcome is None:
            continue
        next_path = path + tuple(
            (artifact_id, str(applied.id)) for applied in result.applied_rules
        )
        for recompute in result.recomputes:
            targets = _targets_for_action(
                recompute.action,
                UUID(artifact_id),
                result.workspace_id or job.workspace_id,
            )
            for target in targets:
                worklist.append((target, next_path))
        changed_fields = set(result.outcome.changes.keys())
        if changed_fields and (result.workspace_id or job.workspace_id):
            workspace_id = result.workspace_id or job.workspace_id
            for _rule, targets in _aggregation_jobs(
                ctx,
                workspace_id,
                UUID(artifact_id),
                changed_fields=changed_fields,
            ):
                for target in targets:
                    worklist.append((target, next_path))
        job.total = max(job.total, processed + len(worklist))
    if truncated:
        job.errors = [
            *(job.errors or []),
            {
                "code": CASCADE_LIMIT_CODE,
                "detail": (
                    f"Reaction chain stopped after {cascade_limit} items"
                ),
            },
        ]
    _finalize_job(job, truncated=truncated)


def _finalize_job(job: ReactionJob, *, truncated: bool = False) -> None:
    if truncated or job.failed_count > 0:
        if job.failed_count > 0 and job.changed == 0 and job.skipped == 0 and not truncated:
            final_status = ReactionJob.Status.FAILED
        else:
            final_status = ReactionJob.Status.PARTIAL
    else:
        final_status = ReactionJob.Status.SUCCEEDED
    updated = ReactionJob.objects.filter(
        id=job.id, status=ReactionJob.Status.RUNNING
    ).update(
        status=final_status,
        total=job.total,
        changed=job.changed,
        skipped=job.skipped,
        failed_count=job.failed_count,
        errors=job.errors or [],
        loop_detected=job.loop_detected,
        resume_cursor=job.resume_cursor,
        targets=job.targets or [],
        modified_at=timezone.now(),
    )
    if updated:
        job.status = final_status
    else:
        job.refresh_from_db()


def _apply_result_to_job(job: ReactionJob, result: _ItemResult) -> None:
    job.changed += result.changed
    job.skipped += result.skipped
    job.failed_count += result.failed
    if result.error is not None:
        job.errors = [*(job.errors or []), result.error]
    if result.loop_detected:
        job.loop_detected = True


def _process_item_with_retries(
    ctx: AuthContext,
    job: ReactionJob,
    artifact_id: UUID,
    *,
    path: tuple[tuple[str, str], ...],
    chain: bool,
) -> _ItemResult:
    for attempt in range(MAX_VERSION_RETRIES + 1):
        try:
            return _process_item_once(
                ctx, job, artifact_id, path=path, chain=chain
            )
        except _LoopDetected as loop:
            _write_loop_protocol(ctx, loop)
            return _ItemResult(loop_detected=True, applied_rules=[loop.rule])
        except VersionConflict as exc:
            if attempt >= MAX_VERSION_RETRIES:
                return _ItemResult(
                    failed=1,
                    error={
                        "artifact_id": str(artifact_id),
                        "code": "RULE_VERSION_CONFLICT",
                        "detail": str(exc),
                    },
                )
            continue
        except Exception as exc:
            logger.exception(
                "Reaction job %s failed for artifact %s", job.id, artifact_id
            )
            return _ItemResult(
                failed=1,
                error={
                    "artifact_id": str(artifact_id),
                    "code": "RULE_JOB_ITEM_FAILED",
                    "detail": str(exc),
                },
            )
    return _ItemResult(failed=1)  # pragma: no cover - loop always returns


def _rule_key_for_job(job: ReactionJob) -> str:
    if job.rule_id is not None:
        key = (
            ReactionRule.objects.filter(id=job.rule_id)
            .values_list("key", flat=True)
            .first()
        )
        if key:
            return key
    return RECOMPUTE_RULE_KEY


def _load_entity_locked(artifact: Artifact, item_type: str) -> Any:
    if item_type in ARTIFACT_TYPE_MODELS:
        model = model_for(item_type)
        entity = (
            model.objects.select_for_update(of=("self",))
            .filter(artifact_id=artifact.id)
            .first()
        )
        if entity is not None:
            entity.artifact = artifact
            return entity
    return SimpleNamespace(
        id=artifact.id, artifact=artifact, version=None, _meta=Artifact._meta
    )


def _may_have_released_state(workspace_id: UUID | None, item_type: str) -> bool:
    """Whether *item_type* has any ``freeze_on_enter`` state in this workspace.

    Exact and fail-closed: an unreadable definition answers ``True`` so the
    per-item :func:`is_released` lookup (which fails closed itself) runs.
    """
    if workspace_id is None:
        return True
    try:
        from workflow.services import get_workflow_json

        workflow_json = get_workflow_json(workspace_id, item_type)
    except Exception:  # noqa: BLE001 — fail closed
        return True
    meta = workflow_json.get("state_meta") or {}
    return any(
        isinstance(entry, dict) and entry.get("freeze_on_enter")
        for entry in meta.values()
    )


_REAL_IS_RELEASED = is_released


def _current_is_released():
    """The freeze seam, honouring a patch on any of the three modules."""
    if is_released is not _REAL_IS_RELEASED:
        return is_released
    if artifact_freeze.is_released is not _REAL_IS_RELEASED:
        return artifact_freeze.is_released
    if engine_module.is_released is not _REAL_IS_RELEASED:
        return engine_module.is_released
    return is_released


def _release_mode(
    job: ReactionJob, workspace_id: UUID | None, item_type: str
) -> str:
    """``always`` calls is_released per item; ``never`` skips the lookup.

    A monkeypatched ``is_released`` always runs, so tests and callers that
    replace the freeze seam keep their behaviour.
    """
    cache = getattr(job, "_release_modes", None)
    if cache is None:
        cache = {}
        job._release_modes = cache
    key = (str(workspace_id), item_type)
    if key not in cache:
        if _current_is_released() is not _REAL_IS_RELEASED or _may_have_released_state(workspace_id, item_type):
            cache[key] = "always"
        else:
            cache[key] = "never"
    return cache[key]


def _process_item_once(
    ctx: AuthContext,
    job: ReactionJob,
    artifact_id: UUID,
    *,
    path: tuple[tuple[str, str], ...],
    chain: bool,
) -> _ItemResult:
    with transaction.atomic():
        artifact = (
            Artifact.objects.select_for_update().filter(id=artifact_id).first()
        )
        if artifact is None or artifact.tenant_id != ctx.tenant_id:
            return _ItemResult(skipped=1)
        if artifact.lifecycle_status == LifecycleStatus.OUTDATED:
            return _ItemResult(skipped=1)
        workspace_id = artifact.workspace_id
        item_type = artifact.artifact_type
        mode = _release_mode(job, workspace_id, item_type)
        released = None
        if mode == "always":
            try:
                released = _current_is_released()(artifact)
            except ArtifactFreezeLookupError:
                return _ItemResult(
                    skipped=1,
                    error={
                        "artifact_id": str(artifact_id),
                        "code": "RULE_FREEZE_LOOKUP_FAILED",
                        "detail": "The release state could not be read; item skipped",
                    },
                )
        if released is not None:
            CommentService().create_system_comment(
                artifact.id,
                RECOMPUTE_COMMENT,
                _rule_key_for_job(job),
                ctx,
            )
            return _ItemResult(skipped=1)
        entity = _load_entity_locked(artifact, item_type)
        outcome = apply_recompute(
            ctx, entity, item_type, writable=True if mode == "never" else None
        )
        if chain:
            for rule in outcome.applied:
                if (str(artifact_id), str(rule.id)) in path:
                    raise _LoopDetected(
                        artifact_id,
                        getattr(entity, "id", artifact_id),
                        item_type,
                        rule,
                        workspace_id=artifact.workspace_id,
                    )
        _persist_outcome(ctx, entity, artifact, outcome)
        return _ItemResult(
            changed=1 if outcome.changes else 0,
            outcome=outcome,
            applied_rules=list(outcome.applied),
            recomputes=list(outcome.recomputes),
            workspace_id=workspace_id,
            item_type=item_type,
        )


def _persist_outcome(
    ctx: AuthContext, entity: Any, artifact: Artifact, outcome: RuleOutcome
) -> None:
    """Save a recomputation's changes, compare-and-swap on the entity version."""
    on_artifact: dict[str, Any] = {}
    columns: dict[str, Any] = {}
    extended: dict[str, Any] = {}
    for name, value in outcome.changes.items():
        if name in outcome.extended:
            extended[name] = value
        elif name in ARTIFACT_SYSTEM_FIELD_NAMES:
            on_artifact[name] = value
        else:
            columns[name] = value
    if extended:
        on_artifact["custom_fields"] = {
            **coerce_custom_fields(artifact.custom_fields),
            **extended,
        }
    if outcome.manual_overrides is not None:
        on_artifact["manual_overrides"] = outcome.manual_overrides
    if on_artifact:
        expected_artifact_version = getattr(artifact, "version", None)
        if expected_artifact_version is not None:
            updated = Artifact.objects.filter(
                pk=artifact.pk, version=expected_artifact_version
            ).update(
                version=expected_artifact_version + 1,
                **on_artifact,
                modified_at=timezone.now(),
            )
            if updated != 1:
                raise VersionConflict(
                    f"Stale version for Artifact {artifact.pk}: "
                    f"expected {expected_artifact_version}"
                )
            artifact.version = expected_artifact_version + 1
        else:
            Artifact.objects.filter(pk=artifact.pk).update(
                **on_artifact, modified_at=timezone.now()
            )
        for name, value in on_artifact.items():
            setattr(artifact, name, value)
    if columns:
        if isinstance(entity, Model):
            model = type(entity)
            update_fields = dict(columns)
            field_names = {field.name for field in model._meta.concrete_fields}
            if "modified_at" in field_names and "modified_at" not in update_fields:
                update_fields["modified_at"] = timezone.now()
            if "updated_at" in field_names and "updated_at" not in update_fields:
                update_fields["updated_at"] = timezone.now()
            expected = getattr(entity, "version", None)
            if expected is not None and "version" in field_names:
                updated = model.objects.filter(
                    pk=entity.pk, version=expected
                ).update(version=expected + 1, **update_fields)
                if updated != 1:
                    raise VersionConflict(
                        f"Stale version for {type(entity).__name__} {entity.pk}: "
                        f"expected {expected}"
                    )
                entity.version = expected + 1
            else:
                model.objects.filter(pk=entity.pk).update(**update_fields)
        for name, value in columns.items():
            setattr(entity, name, value)
    if outcome.changes:
        refresh_head_revision(artifact.id, ctx, fields=columns)
    for comment in outcome.comments:
        CommentService().create_system_comment(
            artifact.id, comment, comment.rule_key, ctx
        )


def _write_loop_protocol(ctx: AuthContext, loop: _LoopDetected) -> None:
    context = {
        "workspace_id": (
            str(loop.workspace_id) if loop.workspace_id is not None else None
        ),
        "artifact_id": str(loop.artifact_id) if loop.artifact_id else None,
        "item_id": str(loop.entity_id) if loop.entity_id else None,
    }
    line = {
        "rule": loop.rule.name,
        "rule_id": str(loop.rule.id),
        "code": LOOP_PROTOCOL_CODE,
        "detail": "Reaction rule loop detected",
        **context,
    }
    # A minimal ctx (a local test double) may not carry an actor type.
    actor_type = getattr(ctx, "actor_type", None)
    get_writer().write(
        AuditableOperationOccurred(
            actor=str(ctx.user_id),
            actor_type=actor_type if actor_type in ("user", "agent") else "user",
            op="update",
            entity_type=loop.item_type,
            entity_id=loop.entity_id,
            version=None,
            details={"reaction_rules": [line], **context},
            ctx={},
        )
    )


__all__ = [
    "cancel",
    "cancel_for_rule",
    "enqueue",
    "enqueue_after_transition",
    "enqueue_after_write",
    "on_before_delete",
    "on_links_changed",
    "recompute_workspace",
    "retry_failed",
    "run",
    "sweep_queued_jobs",
]
