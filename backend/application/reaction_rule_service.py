"""Administration of reaction rules (SPEC-reaction-rules 6.2).

Gates: tenant-wide rules need ``is_tenant_admin``; workspace rules need the
``admin`` role in exactly that workspace. ``effective_rules`` is the engine's
read path and is deliberately ungated (a rule applies to every writer).

req_id: REQ-L2-AS-021
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from django.conf import settings
from django.utils import timezone

from application.attribute_definition_service import AttributeDefinitionService
from application.base import ServiceBase
from application.filter_ast import FILTER_LIMIT_EXCEEDED, FilterError
from application.reaction_rules.capabilities import (
    RuleCapabilities,
    build_rule_capabilities,
    fallback_attributes,
)
from application.reaction_rules.expression import MAX_AGGREGATIONS, parse_expression
from application.reaction_rules.graph import (
    find_cycle,
    linked_types,
    rule_edges,
    set_targets,
)
from attribute_definitions.global_definition_store import (
    AttributeDefinitionNotFound,
    GlobalAttributeDefinitionStore,
)
from auth_tenancy.admin_gates import is_tenant_admin
from auth_tenancy.context import AuthContext
from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR
from auth_tenancy.services.authorization import AuthorizationService
from link_types.builtin import BUILTIN_LINK_TYPES
from link_types.catalog import resolve_catalog
from link_types.global_store import GlobalLinkTypeDefinitionStore
from persistence.advisory_locks import acquire_tenant_advisory_lock
from persistence.artifact_backing import (
    ARTIFACT_TYPE_MODELS,
    model_for,
    resolve_backing_artifact_id,
)
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from persistence.models import Artifact, ReactionJob, ReactionRule, Workspace
from persistence.transactions import atomic_transaction
from workflow.services import get_workflow_json

_FIELDS = (
    "workspace_id",
    "key",
    "name",
    "item_type",
    "active",
    "order",
    "trigger",
    "condition",
    "actions",
    "matrices",
)
_TEXT_ACTIONS = ("warn", "block", "add_comment")
_COMPUTING_ACTIONS = ("set_value", "recompute_linked")
_ENTITY = "ReactionRule"

logger = logging.getLogger(__name__)


class RuleValidationError(ValidationError):
    """A rule was refused; ``code`` is stable for transports."""

    def __init__(
        self, code: str, message: str, cycle: list[tuple[str, str]] | None = None
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.cycle = cycle


@dataclass
class ValidationReport:
    errors: list[dict[str, str]] = field(default_factory=list)
    cycle: list[tuple[str, str]] | None = None
    workspace_issues: list[dict[str, str]] = field(default_factory=list)


def _invalid(message: str) -> RuleValidationError:
    return RuleValidationError("RULE_INVALID", message)


def _effective(rows: list[ReactionRule], workspace_id: UUID | None) -> list[ReactionRule]:
    """Workspace rules replace tenant-wide ones of the same key (even inactive)."""
    own = [r for r in rows if workspace_id and r.workspace_id == workspace_id]
    keys = {r.key for r in own}
    shared = [r for r in rows if r.workspace_id is None and r.key not in keys]
    return sorted(
        (r for r in shared + own if r.active), key=lambda r: (r.order, r.key)
    )


def _path(cycle: list[tuple[str, str]]) -> str:
    single = len({item_type for item_type, _ in cycle}) == 1
    return " → ".join(f if single else f"{t}.{f}" for t, f in cycle)


def _uuid(value: Any, name: str) -> UUID:
    try:
        return UUID(str(value))
    except ValueError:
        raise _invalid(f"'{name}' must be a UUID") from None


def _lock(ctx: AuthContext) -> None:
    """Serialise rule writes of a tenant until the transaction ends."""
    acquire_tenant_advisory_lock(ctx.tenant_id, namespace="reaction-rules")


def _check_shape(rule: ReactionRule) -> None:
    """Structural checks that need no database."""
    for name in ("key", "name"):
        value = getattr(rule, name)
        if not isinstance(value, str) or not value.strip():
            raise _invalid(f"'{name}' is required")
        limit = ReactionRule._meta.get_field(name).max_length
        if len(value) > limit:
            raise _invalid(f"'{name}' is longer than {limit} characters")
    if type(rule.order) is not int or not -(2**31) <= rule.order < 2**31:
        raise _invalid("'order' must be a 32-bit integer")
    if not isinstance(rule.active, bool):
        raise _invalid("'active' must be true or false")
    if not isinstance(rule.item_type, str) or rule.item_type not in ARTIFACT_TYPE_MODELS:
        raise _invalid(f"Unknown item type '{rule.item_type}'")
    if not isinstance(rule.condition, str):
        raise _invalid("'condition' must be text")
    trigger = rule.trigger if isinstance(rule.trigger, dict) else {}
    kind = trigger.get("kind")
    required = (
        {"attributes_changed": "fields", "transition": "to"}.get(kind)
        if isinstance(kind, str)
        else None
    )
    if required is None:
        raise _invalid("Trigger kind must be 'attributes_changed' or 'transition'")
    for name in (required, "from"):
        values = trigger.get(name, [])
        if not isinstance(values, list) or not all(
            isinstance(v, str) and v for v in values
        ):
            raise _invalid(f"Trigger '{name}' must be a list of names")
    if not trigger.get(required):
        raise _invalid(f"Trigger '{required}' must not be empty")
    if not isinstance(rule.actions, list) or not rule.actions:
        raise _invalid("At least one action is required")
    for action in rule.actions:
        action_type = action.get("type") if isinstance(action, dict) else None
        if action_type in _TEXT_ACTIONS:
            needed = ("text",)
        elif action_type == "set_value":
            needed = ("attribute", "expression")
        elif action_type == "recompute_linked":
            needed = ("link_type", "direction", "item_type")
        else:
            raise _invalid(f"Unknown action '{action_type}'")
        for name in needed:
            if not isinstance(action.get(name), str) or not action[name]:
                raise _invalid(f"Action '{action_type}' needs '{name}'")
        if kind == "transition" and action_type in _COMPUTING_ACTIONS:
            raise RuleValidationError(
                "RULE_ACTION_NOT_ALLOWED",
                f"'{action_type}' is not allowed on a transition trigger",
            )
    targets = set_targets(rule)
    if len(targets) != len(set(targets)):
        raise RuleValidationError(
            "RULE_DUPLICATE_TARGET", "The rule sets an attribute twice"
        )
    matrices = rule.matrices
    if not isinstance(matrices, dict) or not all(
        isinstance(rows, dict) and all(isinstance(c, dict) for c in rows.values())
        for rows in matrices.values()
    ):
        raise _invalid("'matrices' must be name -> row -> column -> value")


class ReactionRuleService(ServiceBase):
    """Create, change, list and validate reaction rules."""

    # ---------- gates ----------

    @staticmethod
    def _workspace_roles(ctx: AuthContext, workspace_id: UUID) -> tuple[str, ...]:
        """Roles of the caller in exactly this workspace (never the union)."""
        fence = ctx.api_key_workspace_ids
        if fence and str(workspace_id) not in fence:
            return ()
        if ctx.workspace_id == workspace_id:
            return ctx.active_roles
        return AuthorizationService().active_roles_for(
            user_id=ctx.user_id, workspace_id=workspace_id
        )

    def _require_write(self, ctx: AuthContext, workspace_id: UUID | None) -> None:
        if workspace_id is None:
            # A workspace-fenced API key never reaches tenant-wide state.
            if ctx.api_key_workspace_ids or not is_tenant_admin(ctx):
                raise PermissionDeniedError(
                    "Tenant-wide reaction rules require a tenant administrator."
                )
            return
        if ROLE_ADMIN not in self._workspace_roles(ctx, workspace_id):
            raise PermissionDeniedError(
                "Reaction rules require the admin role in this workspace."
            )
        if not Workspace.objects.filter(id=workspace_id).exists():
            raise NotFoundError(f"Workspace '{workspace_id}' not found")

    # ---------- read ----------

    def _readable_workspace(self, ctx: AuthContext, workspace_id: UUID) -> bool:
        """Whether the caller may read rules/jobs of exactly this workspace."""
        fence = ctx.api_key_workspace_ids
        if fence and str(workspace_id) not in fence:
            return False
        if is_tenant_admin(ctx):
            return True
        readers = {ROLE_ADMIN, ROLE_EDITOR}
        return bool(readers & set(self._workspace_roles(ctx, workspace_id)))

    def _readable_workspace_ids(self, ctx: AuthContext) -> list[UUID]:
        return [
            ws
            for ws in Workspace.objects.values_list("id", flat=True)
            if self._readable_workspace(ctx, ws)
        ]

    def _require_read(self, ctx: AuthContext) -> list[UUID]:
        readable = self._readable_workspace_ids(ctx)
        if not readable and not (
            is_tenant_admin(ctx) and not ctx.api_key_workspace_ids
        ):
            raise PermissionDeniedError("Admin or editor role required.")
        return readable

    def _require_read_rule(self, ctx: AuthContext, rule: ReactionRule) -> None:
        if rule.workspace_id is not None:
            if not self._readable_workspace(ctx, rule.workspace_id):
                raise PermissionDeniedError("Admin or editor role required.")
            return
        readable = self._readable_workspace_ids(ctx)
        if not readable and not (
            is_tenant_admin(ctx) and not ctx.api_key_workspace_ids
        ):
            raise PermissionDeniedError("Admin or editor role required.")

    def list(
        self,
        ctx: AuthContext,
        *,
        workspace_id: UUID | None = None,
        item_type: str | None = None,
    ) -> list[ReactionRule]:
        """Tenant-wide rules plus those of the readable workspace(s)."""
        self._set_tenant_context(ctx)
        if workspace_id is not None:
            if not Workspace.objects.filter(id=workspace_id).exists():
                raise NotFoundError(f"Workspace '{workspace_id}' not found")
            if not self._readable_workspace(ctx, workspace_id):
                raise PermissionDeniedError("Admin or editor role required.")
            workspace_ids = [workspace_id]
        else:
            workspace_ids = self._require_read(ctx)
        rows = ReactionRule.objects.all()
        if item_type:
            rows = rows.filter(item_type=item_type)
        return [
            r for r in rows if r.workspace_id is None or r.workspace_id in workspace_ids
        ]

    def get(self, ctx: AuthContext, rule_id: UUID | str) -> ReactionRule:
        """Fetch one rule if the caller may read its scope."""
        self._set_tenant_context(ctx)
        rule = self._get(rule_id)
        self._require_read_rule(ctx, rule)
        return rule

    def effective_rules(
        self, ctx: AuthContext, workspace_id: UUID, item_type: str
    ) -> list[ReactionRule]:
        """Active rules that apply to *item_type* in the workspace, in order."""
        self._set_tenant_context(ctx)
        # Override first, type second: the same view the graph check has.
        return [
            r
            for r in self.effective_rules_for_workspace(ctx, workspace_id)
            if r.item_type == item_type
        ]

    def effective_rules_for_workspace(
        self, ctx: AuthContext, workspace_id: UUID
    ) -> list[ReactionRule]:
        """Active rules of every item type in *workspace_id* (engine-internal)."""
        self._set_tenant_context(ctx)
        return _effective([*ReactionRule.objects.all()], workspace_id)

    # ---------- write ----------

    @atomic_transaction
    def create(self, ctx: AuthContext, **fields: Any) -> ReactionRule:
        self._set_tenant_context(ctx)
        rule = self._apply(ReactionRule(tenant_id=ctx.tenant_id), fields)
        self._require_write(ctx, rule.workspace_id)
        self._check(ctx, rule)
        rule.created_by_id = rule.modified_by_id = ctx.user_id
        rule.save()
        self._audit(ctx=ctx, operation="create", entity_type=_ENTITY, entity_id=rule.id)
        return rule

    @atomic_transaction
    def update(self, ctx: AuthContext, rule_id: UUID, **fields: Any) -> ReactionRule:
        self._set_tenant_context(ctx)
        _lock(ctx)
        rule = self._get(rule_id)
        self._require_write(ctx, rule.workspace_id)
        previous = (rule.workspace_id, rule.key)
        self._apply(rule, fields)
        if rule.workspace_id != previous[0]:
            self._require_write(ctx, rule.workspace_id)
        # Deactivating only removes a rule, so it cannot create a conflict and
        # must work for a rule whose references are gone.
        if not (set(fields) == {"active"} and rule.active is False):
            self._check(ctx, rule, previous=previous)
            rule.error = ""
        rule.version += 1
        rule.modified_by_id = ctx.user_id
        rule.save(force_update=True)
        if rule.active is False:
            self._cancel_queued_jobs(rule.id)
        self._audit(ctx=ctx, operation="update", entity_type=_ENTITY, entity_id=rule.id)
        return rule

    @atomic_transaction
    def delete(self, ctx: AuthContext, rule_id: UUID) -> None:
        self._set_tenant_context(ctx)
        _lock(ctx)
        rule = self._get(rule_id)
        self._require_write(ctx, rule.workspace_id)
        # Removing an override re-exposes the tenant-wide rule of the same key.
        if rule.workspace_id is not None:
            rows = [r for r in ReactionRule.objects.all() if r.id != rule.id]
            focus = {
                r.id for r in rows if r.workspace_id is None and r.key == rule.key
            }
            if focus:
                self._check_graph(ctx, rows, [rule.workspace_id], focus)
        entity_id = rule.id
        self._cancel_queued_jobs(entity_id)
        rule.delete()
        self._audit(
            ctx=ctx, operation="delete", entity_type=_ENTITY, entity_id=entity_id
        )

    def validate(self, ctx: AuthContext, payload: dict[str, Any]) -> ValidationReport:
        """Dry check of a rule; ``payload["rule_id"]`` validates an update."""
        self._set_tenant_context(ctx)
        fields = dict(payload)
        rule_id = fields.pop("rule_id", None)
        report = ValidationReport()
        try:
            previous = None
            if rule_id:
                rule = self._get(rule_id)
                self._require_write(ctx, rule.workspace_id)
                previous = (rule.workspace_id, rule.key)
            else:
                rule = ReactionRule(tenant_id=ctx.tenant_id)
            self._apply(rule, fields)
            self._require_write(ctx, rule.workspace_id)
            self._check(ctx, rule, previous=previous)
        except RuleValidationError as exc:
            report.errors.append({"code": exc.code, "message": exc.message})
            report.cycle = exc.cycle
        else:
            report.workspace_issues = self._workspace_issues(rule)
        return report

    def revalidate_for_attribute(
        self, ctx: AuthContext, item_type: str, attribute: str
    ) -> list[ReactionRule]:
        """Re-check active rules that reference *attribute* (SPEC 4.8 / 6.2).

        Called by the attribute-definition and attribute-migration services
        after a rename, hide, delete, retype or migration. Affected rules get
        an ``error`` naming the missing reference; a rule whose reference is
        valid again has that stale error cleared. Fail-open: a broken rule or
        lookup never aborts the caller's attribute change.
        """
        affected: list[ReactionRule] = []
        try:
            self._set_tenant_context(ctx)
            if not isinstance(item_type, str) or not isinstance(attribute, str):
                return []
            rules = [rule for rule in ReactionRule.objects.all() if rule.active]
            if not rules:
                return []
            capabilities: dict[tuple[str, UUID | None], RuleCapabilities] = {}

            def caps_for(
                item_type: str, workspace_id: UUID | None
            ) -> RuleCapabilities:
                key = (item_type, workspace_id)
                if key not in capabilities:
                    capabilities[key] = self._capabilities(
                        ctx, item_type, workspace_id
                    )
                return capabilities[key]

            touched: list[ReactionRule] = []
            for rule in rules:
                try:
                    if not self._references_attribute(
                        ctx, rule, item_type, attribute, caps_for
                    ):
                        continue
                except Exception:  # noqa: BLE001 — fail open per rule
                    logger.exception(
                        "Reaction rule %s could not be checked for %s.%s",
                        rule.id,
                        item_type,
                        attribute,
                    )
                    continue
                affected.append(rule)
                try:
                    problem = self._reference_problem(
                        ctx, rule, attribute, caps_for
                    )
                except Exception:  # noqa: BLE001 — fail open per rule
                    logger.exception(
                        "Reaction rule %s could not be revalidated", rule.id
                    )
                    continue
                if problem:
                    if rule.error != problem:
                        rule.error = problem
                        touched.append(rule)
                elif rule.error and attribute in rule.error:
                    rule.error = ""
                    touched.append(rule)
            if touched:
                ReactionRule.objects.bulk_update(touched, ["error"])
        except Exception:  # noqa: BLE001 — never abort the attribute change
            logger.exception(
                "Reaction rules could not be revalidated for %s.%s",
                item_type,
                attribute,
            )
            return affected
        return affected

    # ---------- read surfaces (REST / MCP, SPEC 6.7) ----------

    @staticmethod
    def rule_payload(rule: ReactionRule) -> dict[str, Any]:
        return {
            "id": str(rule.id),
            "workspace_id": str(rule.workspace_id) if rule.workspace_id else None,
            "key": rule.key,
            "name": rule.name,
            "item_type": rule.item_type,
            "active": bool(rule.active),
            "order": rule.order,
            "trigger": rule.trigger,
            "condition": rule.condition,
            "actions": rule.actions,
            "matrices": rule.matrices,
            "error": rule.error,
            "version": rule.version,
            "created_at": (
                rule.created_at.isoformat() if getattr(rule, "created_at", None) else None
            ),
            "modified_at": (
                rule.modified_at.isoformat()
                if getattr(rule, "modified_at", None)
                else None
            ),
        }

    @staticmethod
    def job_payload(job: ReactionJob) -> dict[str, Any]:
        rule = getattr(job, "rule", None) if job.rule_id else None
        return {
            "id": str(job.id),
            "rule_id": str(job.rule_id) if job.rule_id else None,
            "rule_name": rule.name if rule is not None else None,
            "source_artifact_id": (
                str(job.source_artifact_id) if job.source_artifact_id else None
            ),
            "triggered_by_id": (
                str(job.triggered_by_id) if job.triggered_by_id else None
            ),
            "status": job.status,
            "kind": job.kind,
            "workspace_id": str(job.workspace_id) if job.workspace_id else None,
            "item_type": job.item_type,
            "total": job.total,
            "changed": job.changed,
            "skipped": job.skipped,
            "failed_count": job.failed_count,
            "errors": job.errors,
            "loop_detected": bool(job.loop_detected),
            "resume_cursor": job.resume_cursor,
            "created_at": (
                job.created_at.isoformat() if getattr(job, "created_at", None) else None
            ),
            "modified_at": (
                job.modified_at.isoformat()
                if getattr(job, "modified_at", None)
                else None
            ),
        }

    def capabilities(
        self, ctx: AuthContext, workspace_id: UUID | str, item_type: str
    ) -> dict[str, Any]:
        """Fields, functions and usable link types for one workspace/type."""
        self._set_tenant_context(ctx)
        ws = _uuid(workspace_id, "workspace_id")
        if not Workspace.objects.filter(id=ws).exists():
            raise NotFoundError(f"Workspace '{workspace_id}' not found")
        if not self._readable_workspace(ctx, ws):
            raise PermissionDeniedError("Admin or editor role required.")
        if not isinstance(item_type, str) or item_type not in ARTIFACT_TYPE_MODELS:
            raise ValidationError(f"Unknown item type '{item_type}'")
        caps = self._capabilities(ctx, item_type, ws)
        return {
            "item_type": item_type,
            "fields": {name: dict(spec) for name, spec in caps.fields.items()},
            "functions": list(caps.functions),
            "link_types": {
                key: list(directions)
                for key, directions in caps.link_types.items()
            },
        }

    def dry_run(
        self,
        ctx: AuthContext,
        rule_id: UUID | str,
        item_id: UUID | str,
        *,
        to_state: str | None = None,
    ) -> dict[str, Any]:
        """Evaluate ONLY the requested rule for one item without persisting."""
        self._set_tenant_context(ctx)
        rule = self._get(rule_id)
        self._require_read_rule(ctx, rule)
        identifier = _uuid(item_id, "item_id")
        artifact = Artifact.objects.filter(id=identifier).first()
        if artifact is None:
            backing_id = resolve_backing_artifact_id(identifier)
            if backing_id is not None:
                artifact = Artifact.objects.filter(id=backing_id).first()
        if artifact is None:
            raise NotFoundError(f"Item '{item_id}' not found")
        if not self._readable_workspace(ctx, artifact.workspace_id):
            raise PermissionDeniedError("Admin or editor role required.")
        from auth_tenancy.services.item_permission import ItemPermissionService

        decision = ItemPermissionService().check_permission(
            user_id=ctx.user_id,
            workspace_id=artifact.workspace_id,
            artifact_id=artifact.id,
        )
        if decision.has_explicit_rule and not decision.is_allowed:
            raise NotFoundError(f"Item '{item_id}' not found")
        item_type = artifact.artifact_type
        if item_type not in ARTIFACT_TYPE_MODELS:
            raise ValidationError(f"Unknown item type '{item_type}'")
        if rule.item_type != item_type:
            raise ValidationError(
                f"Rule '{rule.key}' targets '{rule.item_type}', item is '{item_type}'"
            )
        if (
            rule.workspace_id is not None
            and rule.workspace_id != artifact.workspace_id
        ):
            raise ValidationError(
                f"Rule '{rule.key}' belongs to another workspace"
            )
        entity = (
            model_for(item_type)
            .objects.select_related("artifact")
            .filter(artifact_id=artifact.id)
            .first()
        )
        if entity is None:
            entity = SimpleNamespace(
                id=artifact.id, artifact=artifact, version=None, _meta=Artifact._meta
            )
        # Package import (not ``...engine``) keeps the module-import graph free
        # of the service <-> engine cycle (tests/test_architecture_contracts.py).
        from application.reaction_rules import engine as engine_module

        def empty_outcome() -> dict[str, Any]:
            return self._outcome_payload(engine_module.RuleOutcome())

        trigger = rule.trigger if isinstance(rule.trigger, dict) else {}
        kind = trigger.get("kind")
        if kind == "transition":
            from workflow import state_reader

            sources = list(trigger.get("from") or [""])
            targets = list(trigger.get("to") or [""])
            if to_state is not None:
                if to_state not in targets:
                    raise ValidationError(
                        f"Unknown target state '{to_state}' for rule '{rule.key}'"
                    )
                selected = [to_state]
                wrap = False
            else:
                selected = targets
                wrap = True
            if not rule.active:
                return empty_outcome()
            from_state = (
                state_reader.current_state(item_type, entity.id) or sources[0]
            )

            def run_state(state: str) -> dict[str, Any]:
                try:
                    outcome = engine_module.apply_on_transition(
                        ctx,
                        entity,
                        item_type,
                        from_state,
                        state,
                        dry_run=True,
                        only_rule_id=rule.id,
                    )
                except engine_module.RuleBlocked as exc:
                    blocked = {"rule_name": exc.rule_name, "detail": exc.detail}
                    return self._outcome_payload(
                        engine_module.RuleOutcome(), blocked=blocked
                    )
                return self._outcome_payload(outcome)

            if not wrap:
                return run_state(selected[0])
            return {
                "to_states": list(targets),
                "outcomes": {state: run_state(state) for state in targets},
            }
        if to_state is not None:
            raise ValidationError("Rule is not a transition rule")
        if not rule.active:
            return empty_outcome()
        changed = set(trigger.get("fields") or [])
        try:
            outcome = engine_module.apply_on_write(
                ctx,
                entity,
                item_type,
                changed,
                set(),
                dry_run=True,
                only_rule_id=rule.id,
            )
        except engine_module.RuleBlocked as exc:
            blocked = {"rule_name": exc.rule_name, "detail": exc.detail}
            return self._outcome_payload(
                engine_module.RuleOutcome(), blocked=blocked
            )
        return self._outcome_payload(outcome)

    @staticmethod
    def _outcome_payload(
        outcome: Any, *, blocked: dict[str, str] | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "changes": dict(outcome.changes),
            "warnings": [
                {"code": warning.code, "detail": warning.detail, "rule": warning.rule}
                for warning in outcome.warnings
            ],
            "comments": [str(comment) for comment in outcome.comments],
        }
        if outcome.manual_overrides is not None:
            payload["manual_overrides"] = list(outcome.manual_overrides)
        if blocked is not None:
            payload["blocked"] = blocked
            payload["warnings"].append(
                {
                    "code": "RULE_BLOCKED",
                    "detail": blocked["detail"],
                    "rule": blocked["rule_name"],
                }
            )
        return payload

    def jobs(
        self,
        ctx: AuthContext,
        *,
        workspace_id: UUID | None = None,
        rule_id: UUID | None = None,
        status: str | None = None,
    ) -> list[ReactionJob]:
        """Reaction jobs of the workspaces the caller may read."""
        self._set_tenant_context(ctx)
        if workspace_id is not None:
            if not Workspace.objects.filter(id=workspace_id).exists():
                raise NotFoundError(f"Workspace '{workspace_id}' not found")
            if not self._readable_workspace(ctx, workspace_id):
                raise PermissionDeniedError("Admin or editor role required.")
            readable_ids = {workspace_id}
        else:
            readable_ids = set(self._require_read(ctx))
        if status is not None and status not in ReactionJob.Status.values:
            raise ValidationError(f"Unknown job status '{status}'")
        rows = ReactionJob.objects.select_related("rule", "source_artifact").order_by(
            "-created_at"
        )
        if rule_id is not None:
            rows = rows.filter(rule_id=rule_id)
        if status is not None:
            rows = rows.filter(status=status)
        tenant_admin = bool(is_tenant_admin(ctx)) and not ctx.api_key_workspace_ids
        result: list[ReactionJob] = []
        for job in rows:
            # A job of a tenant-wide rule follows the tenant-admin boundary.
            if (
                job.rule_id
                and job.rule is not None
                and job.rule.workspace_id is None
                and not tenant_admin
            ):
                continue
            jw = self._job_workspace_id(job)
            if jw is not None:
                if jw not in readable_ids:
                    continue
            elif not tenant_admin:
                continue
            result.append(job)
        return result

    @staticmethod
    def _job_workspace_id(job: ReactionJob) -> UUID | None:
        if job.workspace_id is not None:
            return job.workspace_id
        if job.source_artifact_id and job.source_artifact is not None:
            return job.source_artifact.workspace_id
        if job.rule_id and job.rule is not None:
            return job.rule.workspace_id
        return None

    def _require_job_write(self, ctx: AuthContext, job: ReactionJob) -> None:
        rule = job.rule if job.rule_id else None
        if rule is not None and rule.workspace_id is None:
            self._require_write(ctx, None)
            return
        if rule is not None and rule.workspace_id is not None:
            self._require_write(ctx, rule.workspace_id)
            return
        workspace_id = self._job_workspace_id(job)
        self._require_write(ctx, workspace_id)

    def job_retry(self, ctx: AuthContext, job_id: UUID | str) -> ReactionJob:
        self._set_tenant_context(ctx)
        job = self._get_job(job_id)
        self._require_job_write(ctx, job)
        from application.reaction_rules import jobs as job_module

        return job_module.retry_failed(ctx, job.id)

    def job_cancel(self, ctx: AuthContext, job_id: UUID | str) -> ReactionJob:
        self._set_tenant_context(ctx)
        job = self._get_job(job_id)
        self._require_job_write(ctx, job)
        from application.reaction_rules import jobs as job_module

        return job_module.cancel(ctx, job.id)

    @staticmethod
    def _get_job(job_id: UUID | str) -> ReactionJob:
        job = (
            ReactionJob.objects.select_related("rule", "source_artifact")
            .filter(id=_uuid(job_id, "job_id"))
            .first()
        )
        if job is None:
            raise NotFoundError(f"Reaction job '{job_id}' not found")
        return job

    def recompute(
        self,
        ctx: AuthContext,
        workspace_id: UUID | str,
        item_type: str,
        *,
        resume_job_id: UUID | str | None = None,
    ) -> ReactionJob:
        self._set_tenant_context(ctx)
        ws = _uuid(workspace_id, "workspace_id")
        if not Workspace.objects.filter(id=ws).exists():
            raise NotFoundError(f"Workspace '{workspace_id}' not found")
        self._require_write(ctx, ws)
        if not isinstance(item_type, str) or item_type not in ARTIFACT_TYPE_MODELS:
            raise ValidationError(f"Unknown item type '{item_type}'")
        from application.reaction_rules import jobs as job_module

        return job_module.recompute_workspace(
            ctx, ws, item_type, resume_job_id=resume_job_id
        )

    @staticmethod
    def _protocol_uuid(value: Any) -> UUID | None:
        if value in (None, ""):
            return None
        try:
            return UUID(str(value))
        except (ValueError, TypeError, AttributeError):
            return None

    def _protocol_context(
        self, entry: Any, line: dict[str, Any], details: dict[str, Any]
    ) -> tuple[UUID, UUID | None] | None:
        """Resolve the entry's recorded workspace and artifact, fail closed."""
        raw_workspace = line.get("workspace_id") or details.get("workspace_id")
        workspace_id = self._protocol_uuid(raw_workspace)
        if raw_workspace not in (None, "") and workspace_id is None:
            return None
        raw_artifact = line.get("artifact_id") or details.get("artifact_id")
        artifact_id = self._protocol_uuid(raw_artifact)
        if raw_artifact not in (None, "") and artifact_id is None:
            return None  # a malformed recorded artifact is unverifiable
        artifact = None
        if artifact_id is not None:
            artifact = Artifact.objects.filter(id=artifact_id).first()
            if artifact is not None:
                if workspace_id is None:
                    workspace_id = artifact.workspace_id
                elif artifact.workspace_id != workspace_id:
                    return None
                artifact_id = artifact.id
        if workspace_id is None:
            entity_id = self._protocol_uuid(getattr(entry, "entity_id", None))
            entity_type = getattr(entry, "entity_type", None)
            if entity_id is not None and entity_type in ARTIFACT_TYPE_MODELS:
                try:
                    entity = (
                        model_for(entity_type)
                        .objects.select_related("artifact")
                        .filter(id=entity_id)
                        .first()
                    )
                except Exception:  # noqa: BLE001 — fail closed below
                    entity = None
                artifact_obj = getattr(entity, "artifact", None) if entity else None
                if artifact_obj is not None:
                    artifact = artifact_obj
                    artifact_id = artifact.id
                    workspace_id = artifact.workspace_id
            if workspace_id is None and entity_id is not None:
                artifact = Artifact.objects.filter(id=entity_id).first()
                if artifact is not None:
                    artifact_id = artifact.id
                    workspace_id = artifact.workspace_id
        if workspace_id is None:
            return None
        if not Workspace.objects.filter(id=workspace_id).exists():
            return None
        return workspace_id, artifact_id

    def log(
        self,
        ctx: AuthContext,
        *,
        workspace_id: UUID | None = None,
        rule_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """The rule protocol flattened from the audit log, scoped to the caller."""
        self._set_tenant_context(ctx)
        if workspace_id is not None:
            if not Workspace.objects.filter(id=workspace_id).exists():
                raise NotFoundError(f"Workspace '{workspace_id}' not found")
            if not self._readable_workspace(ctx, workspace_id):
                raise PermissionDeniedError("Admin or editor role required.")
            readable_ids = {workspace_id}
        else:
            readable_ids = set(self._require_read(ctx))
        from audit.models import AuditEntry
        from auth_tenancy.services.item_permission import ItemPermissionService

        entries = list(
            AuditEntry.objects.filter(details__has_key="reaction_rules").order_by(
                "-timestamp"
            )[:2000]
        )
        item_permissions = ItemPermissionService()
        results: list[dict[str, Any]] = []
        for entry in entries:
            details = entry.details if isinstance(entry.details, dict) else {}
            lines = details.get("reaction_rules") or []
            if not isinstance(lines, list):
                continue
            for line in lines:
                if not isinstance(line, dict):
                    continue
                identifier = self._protocol_uuid(line.get("rule_id"))
                if rule_id is not None and identifier != rule_id:
                    continue
                context = self._protocol_context(entry, line, details)
                if context is None:
                    continue  # fail closed: workspace cannot be verified
                line_workspace, artifact_id = context
                if line_workspace not in readable_ids:
                    continue
                if workspace_id is not None and line_workspace != workspace_id:
                    continue
                decision = item_permissions.check_permission(
                    user_id=ctx.user_id,
                    workspace_id=line_workspace,
                    artifact_id=artifact_id,
                )
                if decision.has_explicit_rule and not decision.is_allowed:
                    continue
                row = dict(line)
                row.update(
                    {
                        "rule_id": str(identifier) if identifier else None,
                        "workspace_id": str(line_workspace),
                        "item_type": entry.entity_type,
                        "item_id": str(entry.entity_id),
                        "timestamp": (
                            entry.timestamp.isoformat()
                            if entry.timestamp is not None
                            else None
                        ),
                        "actor": entry.actor,
                    }
                )
                if artifact_id is not None:
                    row["artifact_id"] = str(artifact_id)
                results.append(row)
        return results

    # ---------- internals ----------

    def _references_attribute(
        self,
        ctx: AuthContext,
        rule: ReactionRule,
        item_type: str,
        attribute: str,
        caps_for: Any,
    ) -> bool:
        """Whether *rule* reads or sets *attribute* on *item_type* (directly or via a link)."""
        return item_type in self._attribute_read_types(ctx, rule, attribute, caps_for)

    def _attribute_read_types(
        self,
        ctx: AuthContext,
        rule: ReactionRule,
        attribute: str,
        caps_for: Any,
    ) -> dict[str, None]:
        """Item types whose *attribute* the rule reads or writes, in reference order.

        The rule's own type covers trigger fields, ``set_value`` targets and
        bare field reads; every type reachable over a ``linked(...)`` read that
        names *attribute* is added as well. A ``dict`` is used as an ordered set
        (``None`` values), so the first problem found is deterministic.
        """
        owners: dict[str, None] = {}
        trigger = rule.trigger if isinstance(rule.trigger, dict) else {}
        actions = rule.actions if isinstance(rule.actions, list) else []
        if trigger.get("kind") == "attributes_changed":
            fields = trigger.get("fields")
            if isinstance(fields, list) and attribute in fields:
                owners[rule.item_type] = None
        for action in actions:
            if (
                isinstance(action, dict)
                and action.get("type") == "set_value"
                and action.get("attribute") == attribute
            ):
                owners[rule.item_type] = None
        capabilities = caps_for(rule.item_type, rule.workspace_id)
        # Include the queried name so a rule that still reads a just-removed
        # attribute parses and can be identified as affected.
        known_fields = set(capabilities.fields) | {attribute}
        texts: list[Any] = [rule.condition]
        texts += [
            action.get("expression")
            for action in actions
            if isinstance(action, dict) and action.get("type") == "set_value"
        ]
        catalog: dict[str, Any] | None = None
        for text in texts:
            if not isinstance(text, str) or not text:
                continue
            try:
                expression = parse_expression(text, known_fields)
            except FilterError:
                continue
            if attribute in expression.reads:
                owners[rule.item_type] = None
            for link_type, direction, field in expression.linked_reads:
                if field != attribute:
                    continue
                if catalog is None:
                    catalog = self._catalog(ctx, rule.workspace_id)
                for target in linked_types(
                    catalog, link_type, direction, rule.item_type
                ):
                    owners[target] = None
        return owners

    def _reference_problem(
        self,
        ctx: AuthContext,
        rule: ReactionRule,
        attribute: str,
        caps_for: Any,
    ) -> str | None:
        """The error text if *rule* no longer resolves *attribute*, else None.

        Checks every type the rule reads the attribute from, not just its own:
        a ``linked(...)`` read of a hidden attribute on the linked type is as
        broken as a hidden own field, and answering ``None`` for it would let
        the caller clear a still-valid error.
        """
        try:
            self._check_references(ctx, rule)
        except RuleValidationError as exc:
            return exc.message if attribute in exc.message else None
        for owner_type in self._attribute_read_types(ctx, rule, attribute, caps_for):
            capabilities = caps_for(owner_type, rule.workspace_id)
            field = capabilities.fields.get(attribute)
            if field is None:
                continue
            if self._attribute_hidden(
                ctx, rule, owner_type, attribute, bool(field.get("visible", True))
            ):
                return f"Attribute '{owner_type}.{attribute}' is hidden"
        return None

    def _attribute_hidden(
        self,
        ctx: AuthContext,
        rule: ReactionRule,
        item_type: str,
        attribute: str,
        visible_in_capabilities: bool,
    ) -> bool:
        """Whether *attribute* is hidden in every scope *rule* applies to."""
        if rule.workspace_id is not None:
            return not visible_in_capabilities
        seen = False
        service = AttributeDefinitionService()
        for workspace_id in Workspace.objects.values_list("id", flat=True):
            try:
                attributes = service.resolve(ctx, item_type, workspace_id)[
                    "attributes"
                ]
            except Exception:  # noqa: BLE001 — fail open: not hidden
                return False
            entry = next(
                (
                    current
                    for current in attributes
                    if current.get("name") == attribute
                ),
                None,
            )
            if entry is None:
                continue
            seen = True
            if entry.get("visible", True) is not False:
                return False
        return seen

    @staticmethod
    def _cancel_queued_jobs(rule_id: UUID) -> None:
        """Cancel waiting reaction jobs of a deleted or deactivated rule."""
        ReactionJob.objects.filter(
            rule_id=rule_id, status=ReactionJob.Status.QUEUED
        ).update(status=ReactionJob.Status.CANCELLED, modified_at=timezone.now())

    @staticmethod
    def _get(rule_id: UUID) -> ReactionRule:
        rule = ReactionRule.objects.filter(id=_uuid(rule_id, "rule_id")).first()
        if rule is None:
            raise NotFoundError(f"Reaction rule '{rule_id}' not found")
        return rule

    @staticmethod
    def _apply(rule: ReactionRule, fields: dict[str, Any]) -> ReactionRule:
        unknown = set(fields) - set(_FIELDS)
        if unknown:
            raise _invalid(f"Unknown fields: {', '.join(sorted(unknown))}")
        for name, value in fields.items():
            if name == "workspace_id" and value is not None:
                value = _uuid(value, name)
            setattr(rule, name, value)
        return rule

    def _check(
        self,
        ctx: AuthContext,
        rule: ReactionRule,
        previous: tuple[UUID | None, str] | None = None,
    ) -> None:
        """Raise :class:`RuleValidationError` if *rule* must not be stored."""
        _check_shape(rule)
        _lock(ctx)
        rows = [r for r in ReactionRule.objects.all() if r.id != rule.id]
        if any(
            r.key == rule.key and r.workspace_id == rule.workspace_id for r in rows
        ):
            raise RuleValidationError(
                "RULE_DUPLICATE_KEY", f"A rule with key '{rule.key}' already exists"
            )
        self._check_references(ctx, rule)

        focus = {rule.id}
        scopes = {rule.workspace_id}
        if previous and previous != (rule.workspace_id, rule.key):
            old_workspace, old_key = previous
            focus |= {
                r.id for r in rows if r.workspace_id is None and r.key == old_key
            }
            scopes.add(old_workspace)
        if None in scopes:
            scopes |= set(Workspace.objects.values_list("id", flat=True))
        self._check_graph(ctx, [*rows, rule], list(scopes), focus)

    def _check_graph(
        self,
        ctx: AuthContext,
        rows: list[ReactionRule],
        scopes: list[UUID | None],
        focus: set[UUID],
    ) -> None:
        """Unique ``set_value`` targets and no cycle in every affected scope."""
        for workspace_id in scopes:
            rules = _effective(rows, workspace_id)
            if not focus & {r.id for r in rules}:
                continue
            setters: dict[tuple[str, str], ReactionRule] = {}
            for rule in rules:
                for attribute in set_targets(rule):
                    other = setters.setdefault((rule.item_type, attribute), rule)
                    if other is not rule and focus & {other.id, rule.id}:
                        raise RuleValidationError(
                            "RULE_DUPLICATE_TARGET",
                            f"'{rule.item_type}.{attribute}' is already set by "
                            f"rule '{other.key if rule.id in focus else rule.key}'",
                        )
            cycle = find_cycle(rule_edges(rules, self._catalog(ctx, workspace_id)))
            if cycle:
                raise RuleValidationError(
                    "RULE_CYCLE", f"Rules form a cycle: {_path(cycle)}", cycle
                )

    @staticmethod
    def _catalog(ctx: AuthContext, workspace_id: UUID | None) -> dict[str, Any]:
        if workspace_id is not None:
            # An unprovisioned workspace has no rows yet.
            return resolve_catalog(workspace_id) or BUILTIN_LINK_TYPES
        rows = GlobalLinkTypeDefinitionStore().list(ctx.tenant_id)
        return {**BUILTIN_LINK_TYPES, **{r.key: r.definition_json for r in rows}}

    def _capabilities(
        self, ctx: AuthContext, item_type: str, workspace_id: UUID | None
    ) -> RuleCapabilities:
        """Capabilities of a workspace, or their union for tenant-wide rules."""
        service = AttributeDefinitionService()
        attributes: list[dict[str, Any]] = []
        if workspace_id is None:
            rows = GlobalAttributeDefinitionStore().list(
                ctx.tenant_id, item_type=item_type
            )
            for row in rows:
                attributes += (row.definition_json or {}).get("attributes", [])
            workspace_ids = [*Workspace.objects.values_list("id", flat=True)]
        else:
            workspace_ids = [workspace_id]
        for current in workspace_ids:
            try:
                attributes += service.resolve(ctx, item_type, current)["attributes"]
            except AttributeDefinitionNotFound:
                continue
        if not attributes:
            attributes = fallback_attributes(item_type)
        catalog = dict(self._catalog(ctx, workspace_id))
        if workspace_id is None:
            for current in workspace_ids:
                catalog.update(resolve_catalog(current))
        return build_rule_capabilities(item_type, attributes, catalog)

    def _check_references(self, ctx: AuthContext, rule: ReactionRule) -> None:
        """Fields, link types and the per-rule aggregation budget."""
        capabilities = self._capabilities(ctx, rule.item_type, rule.workspace_id)
        catalog = self._catalog(ctx, rule.workspace_id)

        def unknown_field(name: str, item_type: str) -> RuleValidationError:
            return RuleValidationError(
                "RULE_UNKNOWN_FIELD", f"Unknown field '{item_type}.{name}'"
            )

        def check_link(link_type: str, direction: str) -> None:
            if direction not in capabilities.link_types.get(link_type, ()):
                raise RuleValidationError(
                    "RULE_UNKNOWN_LINK_TYPE",
                    f"Link type '{link_type}' is not usable {direction} "
                    f"for {rule.item_type}",
                )

        targets = set_targets(rule)
        for name in [*rule.trigger.get("fields", []), *targets]:
            if name not in capabilities.fields:
                raise unknown_field(name, rule.item_type)
        for name in targets:
            if capabilities.fields[name].get("editable") in ("system", "workflow"):
                raise _invalid(f"'{name}' is managed by the server")

        aggregations = 0
        texts = [rule.condition] + [
            a["expression"] for a in rule.actions if a["type"] == "set_value"
        ]
        for text in filter(None, texts):
            try:
                expression = parse_expression(text, capabilities.fields)
            except FilterError as exc:
                issue = exc.issues[0]
                code = (
                    "RULE_UNKNOWN_FIELD"
                    if issue.code == "FILTER_UNKNOWN_FIELD"
                    else issue.code
                )
                raise RuleValidationError(code, issue.message) from exc
            aggregations += expression.aggregations
            for link_type, direction, attribute in expression.linked_reads:
                check_link(link_type, direction)
                if attribute is None:
                    continue
                reachable = linked_types(catalog, link_type, direction, rule.item_type)
                if not any(
                    attribute
                    in self._capabilities(ctx, target, rule.workspace_id).fields
                    for target in reachable
                    if target in ARTIFACT_TYPE_MODELS
                ):
                    raise unknown_field(attribute, f"linked({link_type})")
        limit = getattr(settings, "REACTION_RULES_MAX_AGGREGATIONS", MAX_AGGREGATIONS)
        if aggregations > limit:
            raise RuleValidationError(
                FILTER_LIMIT_EXCEEDED, f"Rule has more than {limit} aggregations"
            )
        for action in rule.actions:
            if action["type"] == "recompute_linked":
                check_link(action["link_type"], action["direction"])
                if action["item_type"] not in linked_types(
                    catalog, action["link_type"], action["direction"], rule.item_type
                ):
                    raise _invalid(
                        f"'{action['item_type']}' is not reachable over "
                        f"'{action['link_type']}'"
                    )

    @staticmethod
    def _workspace_issues(rule: ReactionRule) -> list[dict[str, str]]:
        """Transition states a workspace does not know (spec 4.8)."""
        if rule.trigger["kind"] != "transition":
            return []
        wanted = [*rule.trigger["to"], *rule.trigger.get("from", [])]
        workspaces = Workspace.objects.all()
        if rule.workspace_id is not None:
            workspaces = workspaces.filter(id=rule.workspace_id)
        issues = []
        for workspace in workspaces.order_by("name"):
            known = get_workflow_json(workspace.id, rule.item_type).get("states", [])
            issues += [
                {
                    "workspace_id": str(workspace.id),
                    "workspace_name": workspace.name,
                    "state": state,
                }
                for state in dict.fromkeys(wanted)
                if state not in known
            ]
        return issues
