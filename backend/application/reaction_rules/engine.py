"""Reaction rule engine (SPEC-reaction-rules 4.1, 4.3, 4.5 and 6.3).

The engine decides, the caller persists: it returns a :class:`RuleOutcome` and
never writes the item or a comment. After a call, in the same transaction, the
caller

* writes ``changes`` (flat attribute name -> value, core and extended mixed),
* stores ``manual_overrides`` on the ``Artifact`` unless it is ``None``,
* hands each comment and its ``rule_key`` to
  ``CommentService.create_system_comment``.

What the engine does write, except in a dry run, is bookkeeping about the
rules: the protocol (an audit entry on the item) and ``ReactionRule.error``.

``recompute_linked`` actions belong to the jobs and are ignored here.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Final, Self
from uuid import UUID

from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, models, transaction

from application.artifact_attribute_gateway import (
    ARTIFACT_SYSTEM_FIELD_NAMES,
    ArtifactAttributeGateway,
)
from application.artifact_freeze import ArtifactFreezeLookupError, is_released
from application.attribute_definition_service import AttributeDefinitionService
from application.filter_ast import FilterError
from application.reaction_rule_service import ReactionRuleService
from application.reaction_rules.capabilities import fallback_attributes
from application.reaction_rules.expression import (
    MAX_LINKED_ROWS,
    EvaluationError,
    Expression,
    evaluate,
    parse_expression,
)
from application.reaction_rules.writes import (
    column_field,
    is_empty,
    rules_suspended,
    same_value,
)
from attribute_definitions.field_validation import (
    FieldValidationError,
    validate_values,
)
from attribute_definitions.global_definition_store import AttributeDefinitionNotFound
from audit.events import AuditableOperationOccurred
from audit.writer import get_writer
from auth_tenancy.context import AuthContext
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for
from persistence.custom_fields import coerce_custom_fields, validate_custom_fields
from persistence.errors import ValidationError
from persistence.free_text import find_free_text_violation
from persistence.models import LifecycleStatus, ReactionRule, TraceLink
from workflow import state_reader

logger = logging.getLogger(__name__)

RULE_BLOCKED: Final = "RULE_BLOCKED"
RULE_BUDGET_EXCEEDED: Final = "RULE_BUDGET_EXCEEDED"
RULE_EVALUATION_FAILED: Final = "RULE_EVALUATION_FAILED"
RULE_FREEZE_LOOKUP_FAILED: Final = "RULE_FREEZE_LOOKUP_FAILED"
RULE_INVALID: Final = "RULE_INVALID"
RULE_LOOKUP_FAILED: Final = "RULE_LOOKUP_FAILED"
RULE_NO_VALUE: Final = "RULE_NO_VALUE"
RULE_SKIPPED_OUTDATED: Final = "RULE_SKIPPED_OUTDATED"
RULE_SKIPPED_RELEASED: Final = "RULE_SKIPPED_RELEASED"
RULE_WARNING: Final = "RULE_WARNING"
RULES_DISABLED: Final = "RULES_DISABLED"

MAX_QUERIES: Final = 50
#: Kept back from the query budget for the protocol and the rule error marks.
_RESERVED_QUERIES: Final = 6

#: Tenants whose switched-off rules this process has already reported.
_reported_disabled: set[UUID] = set()


@dataclass
class RuleWarning:
    code: str
    detail: str
    rule: str | None


class RuleComment(str):
    """Comment text that knows the rule it comes from."""

    rule_key: str

    def __new__(cls, text: str, rule_key: str) -> Self:
        comment = super().__new__(cls, text)
        comment.rule_key = rule_key
        return comment


@dataclass
class RecomputeAction:
    """A ``recompute_linked`` action of a rule that applied (SPEC 4.4)."""

    rule: ReactionRule
    action: dict[str, Any]


@dataclass
class RuleOutcome:
    changes: dict[str, Any] = field(default_factory=dict)
    #: The names in ``changes`` that are stored in ``Artifact.custom_fields``.
    extended: set[str] = field(default_factory=set)
    warnings: list[RuleWarning] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)  # RuleComment instances
    #: New value of ``Artifact.manual_overrides``; ``None`` means unchanged.
    manual_overrides: list[str] | None = None
    #: ``recompute_linked`` actions that fired; the jobs enqueue the targets.
    recomputes: list[RecomputeAction] = field(default_factory=list)
    #: Rules that applied to the item (runtime loop detection, spec 4.2).
    applied: list[ReactionRule] = field(default_factory=list)


class RuleBlocked(ValidationError):
    """A ``block`` action refused the write."""

    code = RULE_BLOCKED

    def __init__(self, rule_name: str, detail: str) -> None:
        super().__init__(f"{rule_name}: {detail}")
        self.rule_name = rule_name
        self.detail = detail
        self.details = {"rule_name": rule_name}  # forwarded by REST and MCP


class _BudgetExceeded(EvaluationError):
    """The write used up its row or query budget."""


def apply_on_write(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    changed: set[str],
    explicit: set[str],
    *,
    dry_run: bool = False,
    only_rule_id: UUID | None = None,
) -> RuleOutcome:
    """Run the ``attributes_changed`` rules for a create or update.

    Args:
        entity: The item, already carrying its new values.
        changed: Names of attributes whose value differs from before.
        explicit: Names of attributes the client sent.

    Raises:
        RuleBlocked: a ``block`` rule applies (also in a dry run).
        FieldValidationError: the client changed a computed attribute that is
            not overridable to something else than its computed value.
    """
    run = _start(
        ctx, entity, item_type, "write", dry_run, only_rule_id=only_rule_id
    )
    return run.write(set(changed), set(explicit)) if run else RuleOutcome()


def apply_on_transition(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    from_state: str,
    to_state: str,
    *,
    dry_run: bool = False,
    only_rule_id: UUID | None = None,
) -> RuleOutcome:
    """Run the ``transition`` rules in their configured order.

    Raises:
        RuleBlocked: a ``block`` rule applies (also in a dry run).
    """
    run = _start(
        ctx,
        entity,
        item_type,
        "transition",
        dry_run,
        only_rule_id=only_rule_id,
    )
    return run.transition(from_state, to_state) if run else RuleOutcome()


def reset_override(ctx: AuthContext, entity: Any, attribute: str) -> RuleOutcome:
    """Return *attribute* to its computed value, with everything that follows.

    The override stays in place when no value can be computed right now. The
    caller checks the write permission, as for any other write.
    """
    artifact = entity.artifact
    item_type = artifact.artifact_type if artifact else type(entity).__name__
    run = _start(ctx, entity, item_type, "write", dry_run=False)
    return run.reset(attribute) if run else RuleOutcome()


def apply_recompute(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    *,
    writable: bool | None = None,
) -> RuleOutcome:
    """Recompute an item from its current state (jobs, spec 4.4).

    Runs every applicable ``set_value`` and ``recompute_linked`` rule, not only
    the ones whose trigger changed: a job recomputes an item because a linked
    neighbour changed. Text actions (warn/block/comment) are not run here.
    """
    run = _start(ctx, entity, item_type, "write", dry_run=False)
    return run.recompute(writable=writable) if run else RuleOutcome()


def rules_enabled(
    ctx: AuthContext, entity: Any, item_type: str, kind: str, *, dry_run: bool = False
) -> bool:
    """Whether REACTION_RULES_ENABLED is on; the first write that finds it off
    is reported in the log and on *entity*, once per tenant and process."""
    if getattr(settings, "REACTION_RULES_ENABLED", True):
        return True
    # A local test double may carry no tenant at all; that must not crash here.
    tenant_id = getattr(ctx, "tenant_id", None)
    if not dry_run and tenant_id not in _reported_disabled:
        _reported_disabled.add(tenant_id)
        logger.warning(
            "Reaction rules are switched off (REACTION_RULES_ENABLED); "
            "writes in tenant %s run without them",
            tenant_id,
        )
        line = {"rule": None, "code": RULES_DISABLED}
        _write_protocol(ctx, entity, item_type, kind, [line])
    return False


def _start(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    kind: str,
    dry_run: bool,
    *,
    only_rule_id: UUID | None = None,
) -> _Run | None:
    """Return the run, or ``None`` when the rules must not be evaluated."""
    if rules_suspended():
        return None
    if not rules_enabled(ctx, entity, item_type, kind, dry_run=dry_run):
        return None
    if entity.artifact is None:
        return None  # a legacy row: no workspace scope, links or overrides
    return _Run(ctx, entity, item_type, kind, dry_run, only_rule_id=only_rule_id)


def _write_protocol(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    kind: str,
    lines: list[dict[str, Any]],
) -> None:
    """Record what the rules did in the item's audit trail."""
    # Record the item/workspace context on every line so the protocol stays
    # verifiable after the rule is moved or deleted (SPEC 6.7).
    artifact = getattr(entity, "artifact", None)
    workspace_id = getattr(artifact, "workspace_id", None)
    artifact_id = getattr(artifact, "id", None)
    context = {
        "workspace_id": str(workspace_id) if workspace_id is not None else None,
        "artifact_id": str(artifact_id) if artifact_id is not None else None,
        "item_id": str(getattr(entity, "id", "")) or None,
    }
    decorated = [{**line, **context} for line in lines]
    # Not ``audit.services.log_write``: an MCP handler suppresses that for its
    # own duplicate entry, and this one is not a duplicate.
    # A minimal ctx (a local test double) may not carry an actor type; the
    # audit entry then falls back to the same default as an unknown value.
    actor_type = getattr(ctx, "actor_type", None)
    get_writer().write(
        AuditableOperationOccurred(
            actor=str(ctx.user_id),
            actor_type=actor_type if actor_type in ("user", "agent") else "user",
            op="transition" if kind == "transition" else "update",
            entity_type=item_type,
            entity_id=entity.id,
            version=getattr(entity, "version", None),
            details={"reaction_rules": decorated, **context},
            ctx={},
        )
    )


def _plain(value: Any) -> Any:
    """*value* in a form the JSON protocol can hold."""
    return value if isinstance(value, (str, int, float, type(None))) else str(value)


@dataclass
class _Parsed:
    """A rule with its parsed expressions, or the reason it cannot run."""

    rule: ReactionRule
    condition: Expression | None = None
    values: dict[str, Expression] = field(default_factory=dict)
    error: str = ""

    @property
    def triggers(self) -> set[str]:
        return set(self.rule.trigger.get("fields") or [])

    @property
    def needs(self) -> set[str]:
        """Attributes that must be final before this rule runs."""
        needs = self.triggers
        for expression in (self.condition, *self.values.values()):
            if expression is not None:
                needs |= expression.reads
        return needs


def _waits_for(index: int, blockers: list[set[int]]) -> set[int]:
    """The rule itself and every rule it waits for, directly or not."""
    found, stack = {index}, [index]
    while stack:
        new = blockers[stack.pop()] - found
        found |= new
        stack.extend(new)
    return found


def _in_dependency_order(
    rules: list[_Parsed], changed: set[str]
) -> Iterator[_Parsed]:
    """Yield setters before readers; otherwise the configured order.

    Rules can form a cycle through their triggers. It is entered at a rule that
    *changed* triggers, and only once nothing outside the cycle is pending
    before it; a rule that merely waits for the cycle comes after it. *changed*
    is read anew for every rule, so the caller may extend it meanwhile.
    """
    pending = list(rules)
    while pending:
        blockers = [
            {
                index
                for index, other in enumerate(pending)
                if other is not rule and rule.needs & other.values.keys()
            }
            for rule in pending
        ]
        # Fewest waits: a free rule, or one on a cycle that waits for nothing else.
        ranks = [
            (len(_waits_for(index, blockers)), not rule.triggers & changed, index)
            for index, rule in enumerate(pending)
        ]
        yield pending.pop(min(ranks)[2])


class _Values(Mapping[str, Any]):
    """Lazy view: only attributes an expression uses are read."""

    def __init__(self, names: Mapping[str, Any], read: Callable[[str], Any]) -> None:
        self._names = names
        self._read = read

    def __getitem__(self, name: str) -> Any:
        if name not in self._names:
            raise KeyError(name)
        return self._read(name)

    def __iter__(self) -> Iterator[str]:
        return iter(self._names)

    def __len__(self) -> int:
        return len(self._names)


class _Run:
    """One evaluation of the effective rules for one item."""

    def __init__(
        self,
        ctx: AuthContext,
        entity: Any,
        item_type: str,
        kind: str,
        dry_run: bool,
        *,
        only_rule_id: UUID | None = None,
    ) -> None:
        self.ctx = ctx
        self.entity = entity
        self.artifact = entity.artifact
        self.item_type = item_type
        self.kind = kind
        self.dry_run = dry_run
        self.only_rule_id = only_rule_id
        self.outcome = RuleOutcome()
        self.protocol: list[dict[str, Any]] = []
        self.attributes: dict[str, dict[str, Any]] = {}
        self.known: dict[str, Any] = {}  # values read or computed so far
        self.links: dict[tuple[str, str], list[tuple[UUID, str]]] = {}
        self.overrides: set[str] = set(self.artifact.manual_overrides or [])
        self.broken: list[ReactionRule] = []
        self.writable: bool | None = None  # None: not looked up yet
        self.queries = 0
        self.max_queries = getattr(settings, "REACTION_RULES_MAX_QUERIES", MAX_QUERIES)

    # ---------- entry points ----------

    def write(self, changed: set[str], explicit: set[str]) -> RuleOutcome:
        manual = changed & explicit
        with self._counted():
            for parsed in _in_dependency_order(self._load(), changed):
                self._run_write_rule(parsed, changed, manual)
        return self._finish()

    def reset(self, attribute: str) -> RuleOutcome:
        changed: set[str] = set()
        with self._counted():
            rules = self._load()
            setter = next((r for r in rules if attribute in r.values), None)
            done = True  # without a rule there is nothing to compute
            if setter is not None:
                rules.remove(setter)
                done = self._applies(setter) and self._set(setter, attribute, changed)
            for parsed in _in_dependency_order(rules, changed):
                self._run_write_rule(parsed, changed, set())
        failed = any(w.code == RULE_LOOKUP_FAILED for w in self.outcome.warnings)
        if done and not failed:
            self.overrides.discard(attribute)
        return self._finish()

    def transition(self, from_state: str, to_state: str) -> RuleOutcome:
        self.known["status"] = to_state
        with self._counted():
            for parsed in self._load():
                trigger = parsed.rule.trigger
                sources = trigger.get("from") or [from_state]
                if to_state not in trigger.get("to", []) or from_state not in sources:
                    continue
                if self._applies(parsed):
                    self._run_text_actions(parsed)
        return self._finish()

    def recompute(self, *, writable: bool | None = None) -> RuleOutcome:
        """Recompute all set values and linked recomputes from current state."""
        if writable is not None:
            self.writable = writable
        changed: set[str] = set()
        with self._counted():
            rules = self._load()
            for parsed in _in_dependency_order(rules, set()):
                if parsed.error:
                    self._applies(parsed)
                    continue
                has_work = bool(parsed.values) or any(
                    action.get("type") == "recompute_linked"
                    for action in parsed.rule.actions
                )
                if not has_work:
                    continue
                if not self._applies(parsed):
                    continue
                self.outcome.applied.append(parsed.rule)
                for name in parsed.values:
                    if not self._is_overridden(parsed, name):
                        self._set(parsed, name, changed)
                self._collect_recomputes(parsed)
        return self._finish()

    # ---------- loading ----------

    def _load(self) -> list[_Parsed]:
        """Effective rules of this trigger kind; a lookup failure fails open."""
        kind = "attributes_changed" if self.kind == "write" else "transition"
        try:
            # The savepoint keeps the caller's transaction usable on an error.
            with transaction.atomic():
                rules = [
                    rule
                    for rule in ReactionRuleService().effective_rules(
                        self.ctx, self.artifact.workspace_id, self.item_type
                    )
                    if rule.trigger.get("kind") == kind
                    and (
                        self.only_rule_id is None
                        or rule.id == self.only_rule_id
                    )
                ]
                if not rules:
                    return []
                try:
                    definition = AttributeDefinitionService().resolve(
                        self.ctx, self.item_type, self.artifact.workspace_id
                    )
                except AttributeDefinitionNotFound:
                    definition = {
                        "attributes": fallback_attributes(self.item_type)
                    }
        except Exception:
            logger.exception(
                "Reaction rules could not be read for artifact %s", self.artifact.id
            )
            self._warn(None, RULE_LOOKUP_FAILED, "Reaction rules could not be read")
            return []
        self.attributes = {a["name"]: a for a in definition["attributes"]}
        return [self._parse(rule) for rule in rules]

    def _parse(self, rule: ReactionRule) -> _Parsed:
        parsed = _Parsed(rule)
        try:
            trigger = rule.trigger if isinstance(rule.trigger, dict) else {}
            if trigger.get("kind") == "attributes_changed":
                fallback: set[str] | None = None
                for name in trigger.get("fields") or []:
                    if not isinstance(name, str) or name in self.attributes:
                        continue
                    if fallback is None:
                        fallback = {
                            attribute["name"]
                            for attribute in fallback_attributes(self.item_type)
                        }
                    if name not in fallback:
                        raise ValueError(f"Unknown field '{name}'")
            if rule.condition:
                parsed.condition = parse_expression(rule.condition, self.attributes)
            for action in rule.actions:
                if action["type"] == "set_value":
                    name = action["attribute"]
                    if name not in self.attributes:
                        raise ValueError(f"Unknown field '{name}'")
                    if self.attributes[name]["editable"] in ("system", "workflow"):
                        raise ValueError(f"'{name}' is managed by the server")
                    parsed.values[name] = parse_expression(
                        action["expression"], self.attributes
                    )
                elif action["type"] == "add_comment":
                    violation = find_free_text_violation(action["text"])
                    if violation:
                        raise ValueError(f"Comment text {violation}")
        except (FilterError, ValueError) as exc:
            parsed.error = str(exc)
        except (KeyError, TypeError, AttributeError) as exc:
            parsed.error = f"Malformed rule: {exc!r}"
        return parsed

    # ---------- rule execution ----------

    def _run_write_rule(
        self, parsed: _Parsed, changed: set[str], manual: set[str]
    ) -> None:
        # A computed attribute is guarded even if its trigger did not fire.
        guarded = manual & parsed.values.keys()
        triggered = bool(parsed.triggers & changed)
        # Lost or overwritten without the client asking for it, for example by
        # a full replace of custom_fields that did not list it: compute it anew.
        displaced = (changed & parsed.values.keys()) - manual
        if not triggered and not guarded and not displaced:
            return
        applies = self._applies(parsed)
        if parsed.error:
            return
        for name in parsed.values:
            if name in guarded:
                self._check_manual(parsed, name, applies)
            elif (
                (triggered or name in displaced)
                and applies
                and not self._is_overridden(parsed, name)
            ):
                self._set(parsed, name, changed)
        if triggered and applies:
            self._run_text_actions(parsed)
            self._collect_recomputes(parsed)

    def _collect_recomputes(self, parsed: _Parsed) -> None:
        for action in parsed.rule.actions:
            if action.get("type") == "recompute_linked":
                self.outcome.recomputes.append(
                    RecomputeAction(parsed.rule, action)
                )

    def _applies(self, parsed: _Parsed) -> bool:
        rule = parsed.rule
        if parsed.error:
            self._warn(rule, RULE_INVALID, parsed.error)
            # A tenant-wide rule may be fine in every other workspace.
            if rule.workspace_id is not None and rule.error != parsed.error:
                rule.error = parsed.error
                self.broken.append(rule)
            return False
        if parsed.condition is None:
            return True
        try:
            result = self._evaluate(rule, parsed.condition)
            if result is not None and not isinstance(result, bool):
                raise EvaluationError("The condition is neither true nor false")
        except EvaluationError as exc:
            self._warn_failure(rule, exc)
            return False
        return bool(result)

    def _run_text_actions(self, parsed: _Parsed) -> None:
        rule = parsed.rule
        for action in rule.actions:
            if action["type"] == "warn":
                self._warn(rule, RULE_WARNING, action["text"])
            elif action["type"] == "block":
                raise RuleBlocked(rule.name, action["text"])
            elif action["type"] == "add_comment":
                self.outcome.comments.append(RuleComment(action["text"], rule.key))
                self._log(rule, comment=action["text"])

    @staticmethod
    def _is_overridable(parsed: _Parsed, name: str) -> bool:
        return any(
            action.get("overridable") is True
            for action in parsed.rule.actions
            if action["type"] == "set_value" and action["attribute"] == name
        )

    def _is_overridden(self, parsed: _Parsed, name: str) -> bool:
        return name in self.overrides and self._is_overridable(parsed, name)

    def _check_manual(self, parsed: _Parsed, name: str, applies: bool) -> None:
        """A client changed *name*: keep it as an override or refuse it."""
        try:
            if applies and same_value(self._compute(parsed, name), self._read(name)):
                return
        except EvaluationError:
            pass  # nothing to compare with: treated as a differing value
        if self._is_overridable(parsed, name):
            self.overrides.add(name)
            return
        self._validate({**self.attributes[name], "editable": "automation"}, None)

    def _set(self, parsed: _Parsed, name: str, changed: set[str]) -> bool:
        """Compute *name*; return whether it now holds its computed value."""
        rule = parsed.rule
        try:
            value = self._compute(parsed, name)
            old = self._read(name)
        except EvaluationError as exc:
            self._warn_failure(rule, exc)
            return False
        if is_empty(value):
            self._warn(rule, RULE_NO_VALUE, f"'{name}' has no computed value")
        if same_value(value, old):
            return True
        if not self._is_writable(rule):
            return False
        self.known[name] = value
        self.outcome.changes[name] = value
        if self.attributes[name]["kind"] == "extended":
            self.outcome.extended.add(name)
        changed.add(name)
        self._log(rule, attribute=name, old=_plain(old), new=_plain(value))
        return True

    def _is_writable(self, rule: ReactionRule) -> bool:
        """Whether computed values may be written (fail closed, spec 4.3)."""
        if self.writable is None:
            if self.artifact.lifecycle_status == LifecycleStatus.OUTDATED:
                # The freeze lookup reports "outdated" instead of the real
                # state, so a released item would look writable.
                self.writable = False
                self._warn(
                    rule,
                    RULE_SKIPPED_OUTDATED,
                    "The item is outdated; computed values stay unchanged",
                )
                return False
            try:
                with transaction.atomic():
                    released = is_released(self.artifact)
            except ArtifactFreezeLookupError:
                self.writable = False
                self._warn(
                    rule,
                    RULE_FREEZE_LOOKUP_FAILED,
                    "The release state could not be read; no value was computed",
                )
            else:
                self.writable = released is None
                if released is not None:
                    self._warn(
                        rule,
                        RULE_SKIPPED_RELEASED,
                        f"The item is released ({released.state_name}); "
                        "computed values stay unchanged",
                    )
        return self.writable

    # ---------- values ----------

    def _evaluate(self, rule: ReactionRule, expression: Expression) -> Any:
        def linked(link_type: str, direction: str) -> list[Mapping[str, Any]]:
            names = {
                name
                for other_type, other_direction, name in expression.linked_reads
                if (other_type, other_direction) == (link_type, direction) and name
            }
            return self._linked(link_type, direction, names)

        return evaluate(
            expression, _Values(self.attributes, self._read), linked, rule.matrices
        )

    def _compute(self, parsed: _Parsed, name: str) -> Any:
        """The storable value of *name*; ``EvaluationError`` if there is none."""
        attribute = self.attributes[name]
        value = self._evaluate(parsed.rule, parsed.values[name])
        if isinstance(value, bool):
            if attribute["type"] != "boolean":
                raise EvaluationError(f"'{name}' does not hold true or false")
        elif isinstance(value, (int, float)):
            if attribute["type"] != "number":
                value = str(value)
        elif attribute["type"] == "number" and not is_empty(value):
            raise EvaluationError(f"'{name}' expects a number")
        try:
            self._validate({**attribute, "editable": True}, value)
            if attribute["kind"] == "extended":
                validate_custom_fields({name: value})
                return value
            return self._fit_column(name, value)
        except FieldValidationError as exc:
            raise EvaluationError(str(exc)) from exc
        except DjangoValidationError as exc:
            raise EvaluationError(f"{name}: {'; '.join(exc.messages)}") from exc

    @staticmethod
    def _validate(attribute: dict[str, Any], value: Any) -> None:
        """The shared validation, so errors look like on any other write."""
        payload = {attribute["name"]: value}
        if attribute["kind"] == "extended":
            payload = {"custom_fields": payload}
        validate_values([attribute], payload, {"__exists__": True})

    def _fit_column(self, name: str, value: Any) -> Any:
        """*value* as the model column takes it, so the save cannot fail."""
        holder = self.artifact if name in ARTIFACT_SYSTEM_FIELD_NAMES else self.entity
        try:
            column = column_field(holder, name)
        except FieldDoesNotExist:
            raise EvaluationError(f"'{name}' cannot be computed") from None
        null = column.null
        if column.is_relation:
            # Only a raw FK id attribute (e.g. ArchitectureElement.parent_id)
            # is a column of its own; the value follows the target field.
            if name != column.attname:
                raise EvaluationError(f"'{name}' cannot be computed")
            column = column.target_field
        if is_empty(value):
            if null:
                return None
            if isinstance(column, (models.CharField, models.TextField)):
                return ""
            raise EvaluationError(f"'{name}' must not be empty")
        fraction = isinstance(value, float) and not value.is_integer()
        if fraction and isinstance(column, models.IntegerField):
            # Django would silently cut the fraction off.
            raise EvaluationError(f"'{name}' expects a whole number")
        violation = find_free_text_violation(value) if isinstance(value, str) else None
        if violation:
            raise EvaluationError(f"'{name}' {violation}")
        value = column.to_python(value)
        column.run_validators(value)
        return value

    def _has_column(self, name: str) -> bool:
        holder = self.artifact if name in ARTIFACT_SYSTEM_FIELD_NAMES else self.entity
        try:
            column_field(holder, name)
        except FieldDoesNotExist:
            return False
        return True

    def _read(self, name: str) -> Any:
        if name not in self.known:
            attribute = self.attributes[name]
            if attribute["kind"] == "extended":
                value = coerce_custom_fields(self.artifact.custom_fields).get(name)
            elif attribute["editable"] == "workflow" and not self._has_column(name):
                # The synthetic workflow status has no model column; real
                # workflow-owned columns (e.g. WorkItem.approved_by) read their
                # stored value through the gateway.
                value = state_reader.current_state(self.item_type, self.entity.id)
            else:
                try:
                    value = ArtifactAttributeGateway()._read_core_value(
                        self.entity, attribute
                    )
                except AttributeError:
                    value = None  # a widget or a column this type lacks
            self.known[name] = value
        return self.known[name]

    def _linked(
        self, link_type: str, direction: str, names: set[str]
    ) -> list[Mapping[str, Any]]:
        """Values of the active items linked in the same workspace."""
        key = (link_type, direction)
        if key not in self.links:
            own, other = (
                ("source", "target") if direction == "outgoing" else ("target", "source")
            )
            limit = getattr(settings, "REACTION_RULES_MAX_LINKED_ROWS", MAX_LINKED_ROWS)
            rows = list(
                TraceLink.objects.filter(
                    **{
                        f"{own}_id": self.artifact.id,
                        "link_type": link_type,
                        f"{other}__workspace_id": self.artifact.workspace_id,
                    }
                )
                .exclude(**{f"{other}__lifecycle_status": LifecycleStatus.OUTDATED})
                .order_by()
                .values_list(f"{other}_id", f"{other}__artifact_type")[: limit + 1]
            )
            if len(rows) > limit:
                raise _BudgetExceeded(f"More than {limit} linked items")
            self.links[key] = rows
        rows = self.links[key]
        if not names:
            return [{} for _ in rows]
        by_type: dict[str, list[UUID]] = {}
        for artifact_id, item_type in rows:
            by_type.setdefault(item_type, []).append(artifact_id)
        return [
            values
            for item_type, artifact_ids in by_type.items()
            for values in self._linked_values(item_type, artifact_ids, names)
        ]

    @staticmethod
    def _linked_values(
        item_type: str, artifact_ids: list[UUID], names: set[str]
    ) -> list[Mapping[str, Any]]:
        if item_type not in ARTIFACT_TYPE_MODELS:
            return []
        model = model_for(item_type)
        columns: dict[str, str] = {}
        for name in names:
            if name in ARTIFACT_SYSTEM_FIELD_NAMES:
                columns[name] = f"artifact__{name}"
                continue
            try:
                column = column_field(model, name)
            except FieldDoesNotExist:
                continue
            if column.concrete and not column.many_to_many:
                columns[name] = column.attname
        rows = list(
            model.objects.filter(artifact_id__in=artifact_ids)
            .order_by()
            .values("id", "artifact__custom_fields", *columns.values())
        )
        states: dict[str, str] = {}
        if "status" in names - columns.keys():
            states = state_reader.current_states(item_type, [r["id"] for r in rows])
        return [
            {
                **coerce_custom_fields(row["artifact__custom_fields"]),
                "status": states.get(str(row["id"])),
                **{name: row[column] for name, column in columns.items()},
            }
            for row in rows
        ]

    # ---------- budget, warnings, protocol ----------

    @contextmanager
    def _counted(self) -> Iterator[None]:
        """Stop the evaluation before it exceeds the query budget."""

        def count(
            execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
        ) -> Any:
            # Savepoints are bookkeeping; refusing one would break the rollback.
            if "SAVEPOINT" not in str(sql)[:24]:
                if self.queries >= self.max_queries - _RESERVED_QUERIES:
                    raise _BudgetExceeded(f"More than {self.max_queries} queries")
                self.queries += 1
            return execute(sql, params, many, context)

        with connection.execute_wrapper(count):
            yield

    def _warn_failure(self, rule: ReactionRule, exc: EvaluationError) -> None:
        over_budget = isinstance(exc, _BudgetExceeded)
        code = RULE_BUDGET_EXCEEDED if over_budget else RULE_EVALUATION_FAILED
        self._warn(rule, code, str(exc))

    def _warn(self, rule: ReactionRule | None, code: str, detail: str) -> None:
        name = rule.name if rule else None
        self.outcome.warnings.append(RuleWarning(code, detail, name))
        self._log(rule, code=code, detail=detail)

    def _log(self, rule: ReactionRule | None, **line: Any) -> None:
        origin = {"rule": rule.name, "rule_id": str(rule.id)} if rule else {"rule": None}
        self.protocol.append({**origin, **line})

    def _finish(self) -> RuleOutcome:
        if self.overrides != set(self.artifact.manual_overrides or []):
            self.outcome.manual_overrides = sorted(self.overrides)
        if not self.dry_run:
            if self.broken:
                ReactionRule.objects.bulk_update(self.broken, ["error"])
            if self.protocol:
                _write_protocol(
                    self.ctx, self.entity, self.item_type, self.kind, self.protocol
                )
        return self.outcome


__all__ = [
    "RecomputeAction",
    "RuleBlocked",
    "RuleComment",
    "RuleOutcome",
    "RuleWarning",
    "apply_on_transition",
    "apply_on_write",
    "apply_recompute",
    "reset_override",
    "rules_enabled",
]
