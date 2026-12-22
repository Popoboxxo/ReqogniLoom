"""How a write path runs the reaction rules (SPEC-reaction-rules 4.1).

A service method that writes an item is wrapped in :func:`rule_write` and calls
:func:`note_write` once its values are saved::

    @atomic_transaction
    @rule_write()
    def update_risk(self, ...):
        before = attribute_values(risk)
        ...  # assign and save
        note_write(ctx, risk, "Risk", before, sent_names({...}))

The rules run once per item when the *outermost* ``rule_write`` ends, so they
see every value of the write, including those a transport saves after the typed
service (owner, reporter, priority). Everything is one transaction: a ``block``
leaves nothing saved.

The artifact services import this module, and the engine needs the services.
So this one imports neither; ``ApplicationConfig.ready`` registers the runner.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from django.core.exceptions import FieldDoesNotExist
from django.db import transaction
from django.db.models import Model

from application.artifact_attribute_gateway import ARTIFACT_SYSTEM_FIELD_NAMES
from application.sentinels import UNSET
from attribute_definitions.field_aliases import ATTRIBUTE_FIELD_ALIASES
from auth_tenancy.context import AuthContext
from persistence.custom_fields import coerce_custom_fields
from persistence.models import Artifact

#: Brings columns that follow from others in line with computed values. Gets the
#: item and the computed names, returns the names of the columns it changed.
Derive = Callable[[Any, set[str]], Iterable[str]]

#: Columns that move with every write; no change of an attribute.
_BOOKKEEPING = frozenset(
    {
        "id",
        "version",
        "artifact",
        "artifact_id",
        "tenant",
        "tenant_id",
        "workspace",
        "workspace_id",
        "created_at",
        "modified_at",
        "updated_at",
        "created_by",
        "created_by_id",
        "modified_by",
        "modified_by_id",
        "sequence_number",
    }
)

#: Model field name -> attribute-definition name, where the two differ.
#: Shared with the bootstrap introspector; Artifact system fields keep their
#: own names.
_COLUMN_ALIASES: dict[str, dict[str, str]] = ATTRIBUTE_FIELD_ALIASES

#: Payload names that write another attribute as well.
_ALSO_WRITES = {
    "level_override": "level",
    "acceptance_criteria_items": "acceptance_criteria",
}


@dataclass
class WrittenItem:
    """What one item's write has changed so far."""

    ctx: AuthContext
    item_type: str
    version_before: int | None
    derive: Derive | None = None
    changed: set[str] = field(default_factory=set)
    explicit: set[str] = field(default_factory=set)
    #: The revision this write has recorded, to be completed by the rules.
    revision: int | None = None
    #: Loaded instances of the item that have to show the computed values.
    instances: list[Model] = field(default_factory=list)


@dataclass
class _Scope:
    sent: set[str] | None
    items: dict[UUID, WrittenItem] = field(default_factory=dict)
    #: Artifact id -> the last revision this write has recorded.
    revisions: dict[UUID, int] = field(default_factory=dict)
    #: Artifact id -> its loaded instances, also those that changed nothing.
    instances: dict[UUID, list[Model]] = field(default_factory=dict)
    #: Run after the rules, see :func:`after_rules`.
    callbacks: list[Callable[[], None]] = field(default_factory=list)


#: Evaluates and stores the rules of one written item.
Runner = Callable[[UUID, WrittenItem], None]
DeleteHook = Callable[[AuthContext, UUID], None]

_runner: Runner | None = None
_delete_hook: DeleteHook | None = None
_scope: ContextVar[_Scope | None] = ContextVar("reaction_rules_scope", default=None)
_suspended: ContextVar[bool] = ContextVar("reaction_rules_suspended", default=False)


def register_runner(runner: Runner) -> None:
    """Set what runs the rules at the end of a write."""
    global _runner
    _runner = runner


def register_delete_hook(hook: DeleteHook) -> None:
    """Set what runs before an item is deleted (plan Task 9: the recompute job)."""
    global _delete_hook
    _delete_hook = hook


def before_delete(ctx: AuthContext, artifact_id: UUID | None) -> None:
    """Every delete path calls this while the links of the item still exist."""
    if _delete_hook is not None and artifact_id is not None and not rules_suspended():
        _delete_hook(ctx, artifact_id)


@contextmanager
def rules_off() -> Iterator[None]:
    """Run no rules within this block (the exceptions of spec 4.1).

    For a path that writes through connected services but has to store its
    values verbatim, such as the baseline rollback.
    """
    token = _suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(token)


def rules_suspended() -> bool:
    """Whether the caller is inside a :func:`rules_off` block."""
    return _suspended.get()


@contextmanager
def rule_write(*, sent: Iterable[str] | None = None) -> Iterator[None]:
    """One write: a transaction at whose end the rules run.

    A nested block belongs to the outer one. Also usable as a decorator.

    Args:
        sent: Names the client sent, see :func:`sent_names`. A transport knows
            them exactly; without it the names the services report count.

    Raises:
        RuleBlocked: a ``block`` rule refused the write.
        ValidationError: the client changed a computed attribute.
    """
    if _scope.get() is not None:
        yield
        return
    scope = _Scope(None if sent is None else set(sent))
    with transaction.atomic():
        token = _scope.set(scope)
        try:
            yield
        finally:
            _scope.reset(token)
        for artifact_id, written in scope.items.items():
            if scope.sent is not None:
                written.explicit = scope.sent
            written.revision = scope.revisions.get(artifact_id)
            written.instances = scope.instances[artifact_id]
            if _runner is None:
                raise RuntimeError("No reaction rule runner is registered")
            _runner(artifact_id, written)
        for callback in scope.callbacks:
            callback()


def after_rules(callback: Callable[[], None]) -> None:
    """Call *callback* once the rules of this write have run.

    For an answer that copies values out of an item, such as a dict.
    """
    scope = _scope.get()
    if scope is not None:
        scope.callbacks.append(callback)


def chosen_names(values: Mapping[str, Any], **defaults: Any) -> set[str]:
    """:func:`sent_names` for a service: an empty or default value was not chosen."""
    return sent_names(
        {
            name: value
            for name, value in values.items()
            if value is not UNSET
            and not is_empty(value)
            and not (name in defaults and value == defaults[name])
        }
    )


def sent_names(payload: Mapping[str, Any]) -> set[str]:
    """Attribute names in *payload*; extended ones are listed flat."""
    names = {name for name, value in payload.items() if value is not UNSET}
    names |= {_ALSO_WRITES[name] for name in names & _ALSO_WRITES.keys()}
    extended = payload.get("custom_fields")
    return names | set(extended) if isinstance(extended, Mapping) else names


def attribute_values(entity: Any, relations: Iterable[str] = ()) -> dict[str, Any]:
    """Current values of an item by attribute name, to compare after the write.

    Args:
        relations: Multi-value relations to include (one query each).
    """
    artifact = artifact_of(entity)
    values: dict[str, Any] = {}
    if not isinstance(entity, Model):
        # A DTO only shows the Artifact row behind it; a test double nothing.
        if isinstance(artifact, Artifact):
            values.update(coerce_custom_fields(artifact.custom_fields))
            values.update(_columns(artifact))
        return values
    if artifact is not None:
        values.update(coerce_custom_fields(artifact.custom_fields))
        # Owner, reporter, priority; the rest names no attribute and is harmless.
        values.update(_columns(artifact))
    values.update(_columns(entity))
    for relation in entity._meta.many_to_many:
        if relation.name in relations:
            manager = getattr(entity, relation.name)
            values[relation.name] = sorted(manager.values_list("pk", flat=True))
    return values


def note_write(
    ctx: AuthContext,
    entity: Any,
    item_type: str,
    before: Mapping[str, Any],
    explicit: Iterable[str],
    *,
    relations: Iterable[str] = (),
    derive: Derive | None = None,
) -> None:
    """Report a saved write, so that the rules run at the end of the block.

    Outside of :func:`rule_write` this does nothing: rules that ran after the
    first of two separate transactions could not block the write as a whole.

    Args:
        entity: The saved item. It receives the computed values as well.
        before: :func:`attribute_values` before the write, ``{}`` for a create.
        explicit: Names the client sent, as far as the caller knows them.
    """
    scope = _scope.get()
    if scope is None or rules_suspended():
        return
    artifact = artifact_of(entity)
    if not isinstance(artifact, Artifact):
        return  # a legacy row, which has no rules
    # Even if this call changed nothing: the caller may answer with *entity*.
    track_reload(entity)
    after = attribute_values(entity, relations)
    bookkeeping = _bookkeeping_names(entity, artifact)
    changed = {
        name
        for name in (before.keys() | after.keys()) - bookkeeping
        if not same_value(before.get(name), after.get(name))
    }
    if not changed:
        return
    written = scope.items.setdefault(
        artifact.id, WrittenItem(ctx, item_type, before.get("version"))
    )
    written.changed |= changed
    written.explicit |= set(explicit)
    written.derive = derive or written.derive


def track_reload(entity: Any) -> None:
    """Let this instance show the computed values if its item is written."""
    scope = _scope.get()
    artifact = artifact_of(entity)
    if scope is not None and isinstance(artifact, Artifact):
        scope.instances.setdefault(artifact.id, []).append(entity)


def note_revision(artifact_id: UUID, revision: int) -> None:
    """Remember a recorded revision; the rules complete it instead of adding one."""
    scope = _scope.get()
    if scope is not None:
        scope.revisions[artifact_id] = revision


def carried_values(
    previous: Artifact, custom_fields: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Artifact columns a new lineage version takes over from *previous*.

    A value set by hand stays manual, so it has to come along with its marker.
    Values the client gives for the new version win over the carried ones.
    """
    kept = coerce_custom_fields(previous.custom_fields)
    manual = previous.manual_overrides or []
    columns = {
        column.attname: getattr(previous, column.attname)
        for column in Artifact._meta.concrete_fields
        if column.name in (*ARTIFACT_SYSTEM_FIELD_NAMES, "manual_overrides")
    }
    columns["custom_fields"] = {
        **{name: kept[name] for name in manual if name in kept},
        **(custom_fields or {}),
    }
    return columns


def updated_names(
    omitted_as_none: Mapping[str, Any], **omitted_as_unset: Any
) -> set[str]:
    """:func:`sent_names` for a service update: a cleared value was sent too."""
    sent = {k: v for k, v in omitted_as_none.items() if v is not None}
    return sent_names({**sent, **omitted_as_unset})


def is_empty(value: Any) -> bool:
    """Whether *value* counts as "not filled in"."""
    return value is None or value in ("", [], {})


def same_value(left: Any, right: Any) -> bool:
    """Whether two attribute values are equal; all empty values are."""
    if is_empty(left) or is_empty(right):
        return is_empty(left) and is_empty(right)
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def _columns(row: Model) -> dict[str, Any]:
    aliases = _COLUMN_ALIASES.get(type(row).__name__, {})
    return {
        aliases.get(column.name, column.name): getattr(row, column.attname)
        for column in row._meta.concrete_fields
    }


def _column_attribute_names(model: type[Model]) -> set[str]:
    """Attribute names backed by real model columns of *model*."""
    aliases = _COLUMN_ALIASES.get(model.__name__, {})
    return {
        aliases.get(column.name, column.name)
        for column in model._meta.concrete_fields
    }


def _bookkeeping_names(entity: Any, artifact: Artifact) -> set[str]:
    """Bookkeeping names that are real columns here, not extended keys.

    ``attribute_values`` flattens ``custom_fields`` into the same mapping as
    model columns. A user-defined extended attribute may legitimately be named
    like another type's bookkeeping column (e.g. ``sequence_number``); only
    names backed by a column of *this* item are excluded from change tracking.
    """
    names = _column_attribute_names(Artifact)
    if isinstance(entity, Model):
        names |= _column_attribute_names(type(entity))
    return _BOOKKEEPING & names


def column_field(row: Any, name: str):
    """The model field behind attribute *name*, honouring field aliases.

    Accepts a Django model instance, a model class, or a lightweight holder
    carrying ``_meta`` (e.g. ``runner._load``'s SimpleNamespace fallback).
    Raises ``FieldDoesNotExist`` when there is no Django metadata at all.
    """
    meta = getattr(row, "_meta", None)
    if meta is None:
        meta = getattr(type(row), "_meta", None)
    if meta is None:
        raise FieldDoesNotExist(name)
    model = getattr(meta, "model", None)
    model_name = getattr(model, "__name__", None) or type(row).__name__
    aliases = _COLUMN_ALIASES.get(model_name, {})
    field_name = next(
        (field for field, alias in aliases.items() if alias == name), name
    )
    return meta.get_field(field_name)


def artifact_of(entity: Model) -> Artifact | None:
    """The backing Artifact of an item, or the Artifact itself."""
    return entity if isinstance(entity, Artifact) else getattr(entity, "artifact", None)


__all__ = [
    "WrittenItem",
    "after_rules",
    "chosen_names",
    "artifact_of",
    "attribute_values",
    "carried_values",
    "column_field",
    "before_delete",
    "is_empty",
    "note_revision",
    "note_write",
    "register_delete_hook",
    "register_runner",
    "rule_write",
    "rules_off",
    "rules_suspended",
    "same_value",
    "sent_names",
    "track_reload",
    "updated_names",
]
