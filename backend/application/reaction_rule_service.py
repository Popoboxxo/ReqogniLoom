"""Administration of reaction rules (SPEC-reaction-rules 6.2).

Gates: tenant-wide rules need ``is_tenant_admin``; workspace rules need the
``admin`` role in exactly that workspace. ``effective_rules`` is the engine's
read path and is deliberately ungated (a rule applies to every writer).

req_id: REQ-L2-AS-021
"""
from __future__ import annotations

from dataclasses import dataclass, field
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
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from persistence.models import ReactionJob, ReactionRule, Workspace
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

    def list(
        self,
        ctx: AuthContext,
        *,
        workspace_id: UUID | None = None,
        item_type: str | None = None,
    ) -> list[ReactionRule]:
        """Tenant-wide rules plus those of the readable workspace(s)."""
        self._set_tenant_context(ctx)
        readers = {ROLE_ADMIN, ROLE_EDITOR}
        tenant_admin = is_tenant_admin(ctx)
        fence = ctx.api_key_workspace_ids

        def readable(ws: UUID) -> bool:
            if fence and str(ws) not in fence:
                return False
            return tenant_admin or bool(readers & set(self._workspace_roles(ctx, ws)))

        if workspace_id is not None:
            if not readable(workspace_id):
                raise PermissionDeniedError("Admin or editor role required.")
            workspace_ids = [workspace_id]
        else:
            if not tenant_admin and not any(ctx.has_role(r) for r in readers):
                raise PermissionDeniedError("Admin or editor role required.")
            workspace_ids = [
                ws
                for ws in Workspace.objects.values_list("id", flat=True)
                if readable(ws)
            ]
        rows = ReactionRule.objects.all()
        if item_type:
            rows = rows.filter(item_type=item_type)
        return [
            r for r in rows if r.workspace_id is None or r.workspace_id in workspace_ids
        ]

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

    # ---------- internals ----------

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
