"""Type-aware filter language for the artifact table (Tabellenansicht S1, Task 1.3).

A **pure Python API**: no HTTP, no request, no ``ctx``. The caller supplies the
attribute list it is allowed to expose (the resolved workspace definition, or
the built-in fallback of :mod:`application.table_query_service`), and this
module compiles the frozen wire documents into a Django ``Q`` and an
``order_by`` tuple:

    filters := {"<field>": <constraint> | [<constraint>, ...]}   (list = AND)
    constraint := {"op": <operator>, "value": ...}
    sort := [{"field": "<name>", "dir": "asc" | "desc"}]

``<operator>`` is one of the CEL-spelling operators advertised by
``GET /api/v1/filters/capabilities/`` (``==``, ``!=``, ``<``, ``<=``, ``>``,
``>=``, ``in``, ``contains``, ``startsWith``, ``endsWith``, ``matches``);
``isnull`` is additionally accepted as a universal null test with a boolean
value (``{"op": "isnull", "value": true}`` -> ``<path>__isnull``) on every
filterable attribute. It is deliberately NOT part of
:data:`FILTER_OPERATORS_BY_TYPE`: the capability document built from that
matrix is shared with the CEL dialect, which has no null literal, and
advertising an operator a dialect cannot parse is the issue #2328 class of
bug. The historical JSON spellings ``eq``, ``gte`` and ``lte`` remain accepted
as aliases so stored saved views and older clients keep working.

Design rules (spec §3.1, plan Task 1.3):

* **Never a silent ignore.** An unknown field, an operator the field's type does
  not allow, a wrong value type, an oversized ``in`` list — every one raises
  :class:`application.base.ValidationError` and the message names the field (and
  the operator, where applicable). A dropped constraint would answer 200 with
  rows the caller did not ask for.
* **Operators follow the attribute type** (:data:`FILTER_OPERATORS_BY_TYPE`),
  with one deliberate exception: an attribute whose definition says
  ``editable == "workflow"`` (``status``) is filterable with ``==``, ``!=`` and
  ``in`` regardless of its column type — filtering is a read, not a write.
* **Literal text.** ``contains`` compiles to ``icontains``, so ``%``, ``_`` and
  quotes are matched literally by the ORM's own escaping; nothing here builds
  SQL strings.
* **Only declared attributes are reachable.** A name that is not in the supplied
  attribute list is refused before any ORM path is derived, which is what keeps
  ``artifact__workspace__tenant`` and every other traversal out of the queryset.
* **``status`` is not a column.** It lives in ``WorkflowItemState``
  (Datenmodell-Konsolidierung Phase 1), so its ``in`` constraint materialises
  the workspace's entity ids, projects them through
  :func:`workflow.state_reader.current_states` (with the type's initial-state
  fallback) and filters ``id__in`` the matching ones — the same shortcut
  ``RequirementService.list_requirements(status=...)`` already documents.
* **Pseudo-fields** (plan O2): ``allocated``/``level`` exist for ``Requirement``
  only and delegate to :mod:`application.requirement_filters`, the same
  implementation behind ``?allocated=``/``?level=``.
* **Sorting** accepts concrete entity columns and ``priority`` (an artifact
  column); ``status``, actor fields, the pseudo-fields, ``criteria-list``/
  ``widget`` and extended attributes are refused. ``id`` is always appended as
  the tie-breaker: pagination over a non-unique sort key would otherwise repeat
  or skip rows. The symbolic key ``{"field": "tree", "dir": "asc"}`` expands to
  ``sort_key NULLS LAST, created_at, id`` (#1670 P1 is merged, so it works;
  ``desc`` is refused — a reversed sibling order is not a tree).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.core.exceptions import FieldDoesNotExist
from django.db.models import F, Q
from django.utils.dateparse import parse_date, parse_datetime

from application.base import ValidationError
from application.filter_ast import (
    FILTER_TYPE_MISMATCH,
    FILTER_UNKNOWN_FIELD,
    FILTER_UNKNOWN_OPERATOR,
    FILTER_UNKNOWN_VALUE,
    And,
    Call,
    Compare,
    FilterError,
    FilterIssue,
    FilterNode,
    InList,
    Not,
    Or,
)
from application.requirement_filters import allocated_q, level_q
from application.workspace_lookup import ENTITY_SPECS, import_entity_model

__all__ = [
    "FILTER_OPERATORS_BY_TYPE",
    "MAX_CONSTRAINTS_PER_FIELD",
    "MAX_IN_VALUES",
    "MAX_PATTERN_LENGTH",
    "MAX_SORT_TERMS",
    "OPERATOR_ORDER",
    "PSEUDO_FIELDS",
    "TABLE_ITEM_TYPES",
    "TREE_SORT_FIELD",
    "allowed_operators",
    "canonical_operator",
    "compile_filter_node",
    "compile_filters",
    "compile_sort",
    "filterable_field_names",
    "ordered_operators",
    "sortable_field_names",
]

#: ``item_type`` (the ``Artifact.artifact_type`` string) -> ``ENTITY_SPECS`` key.
#: Goal/MainGoal/Document are deliberately absent (plan O8: lineage versioning /
#: their own entity). ChangeRequest and TestPlan were added by the 2026-12-20
#: system audit: the table page had already shipped them
#: (``ArtifactTableView.tsx``), but the backend still rejected the type with
#: ``400 Unknown item_type``.
TABLE_ITEM_TYPES: dict[str, str] = {
    "Requirement": "requirement",
    "StakeholderNeed": "need",
    "ArchitectureElement": "architecture",
    "TestCase": "testcase",
    "Adr": "adr",
    "Risk": "risk",
    "Issue": "issue",
    "GlossaryTerm": "glossary",
    "ChangeRequest": "change_request",
    "TestPlan": "test_plan",
}

#: Operator table per attribute type (spec §3.1) in canonical CEL spelling.
#: This is the ONE source of truth: the capability document of
#: ``GET /api/v1/filters/capabilities/`` is derived from it
#: (:func:`application.filter_dialect.build_capabilities`), so an advertised
#: operator is by construction one this compiler accepts. ``criteria-list`` and
#: ``widget`` are absent on purpose: they have no ordering or containment
#: semantics, so they are neither filterable nor sortable.
FILTER_OPERATORS_BY_TYPE: dict[str, frozenset[str]] = {
    "text": frozenset(
        {"==", "!=", "in", "contains", "startsWith", "endsWith", "matches"}
    ),
    "textarea": frozenset(
        {"==", "!=", "in", "contains", "startsWith", "endsWith", "matches"}
    ),
    "enum": frozenset({"==", "!=", "in"}),
    "multi-enum": frozenset({"==", "!=", "in"}),
    "number": frozenset({"==", "!=", "<", "<=", ">", ">=", "in"}),
    "date": frozenset({"==", "!=", "<", "<=", ">", ">=", "in"}),
    "boolean": frozenset({"==", "!="}),
    "reference": frozenset({"==", "!=", "in"}),
    "user": frozenset({"==", "!=", "in"}),
    "actor": frozenset({"==", "!=", "in"}),
}

#: Stable order for operator lists in diagnostics and the capability document.
OPERATOR_ORDER: tuple[str, ...] = (
    "==",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "contains",
    "startsWith",
    "endsWith",
    "matches",
)

#: Historical JSON spellings kept as input aliases (stored saved views, older
#: clients). They normalise to the canonical CEL spelling above.
_OPERATOR_ALIASES: dict[str, str] = {
    "eq": "==",
    "gte": ">=",
    "lte": "<=",
}

#: Pseudo-fields: values the table can filter on that are not entity columns.
#: Only ``Requirement`` has any (plan O2).
PSEUDO_FIELDS: dict[str, dict[str, dict[str, Any]]] = {
    "Requirement": {
        "allocated": {
            "type": "boolean",
            "operators": frozenset({"==", "!="}),
        },
        "level": {
            "type": "number",
            "operators": frozenset({"==", "!=", "<", "<=", ">", ">="}),
            "minimum": 1,
            "maximum": 4,
        },
    }
}

#: Upper bound for a ``matches`` pattern. Django compiles it to a database-side
#: regex; a very long pattern is the cheap part of a regex denial-of-service, so
#: it is refused before the query is built. Shared with the CEL dialect.
MAX_PATTERN_LENGTH: int = 200

#: Upper bound for one ``in`` constraint. Larger lists are refused (400), not
#: truncated: a silently shortened list would drop rows the caller selected.
MAX_IN_VALUES: int = 200

#: Upper bound for a ``sort`` document.
MAX_SORT_TERMS: int = 5

#: Upper bound for the constraint list of one field (a range is 2).
MAX_CONSTRAINTS_PER_FIELD: int = 5

#: Symbolic sort key requesting the persistent sibling order.
TREE_SORT_FIELD = "tree"

#: Names that address storage, never content. Refused even when a definition
#: (or a hand-written payload) happens to carry one.
_STRUCTURAL_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "version",
        "artifact",
        "artifact_id",
        "workspace",
        "workspace_id",
        "tenant",
        "tenant_id",
        "parent",
        "parent_id",
        "sort_key",
        "lifecycle_status",
    }
)

#: System fields whose column lives on ``Artifact``, mapped to their ORM path.
_ARTIFACT_COLUMN_PATHS: dict[str, str] = {
    "owner": "artifact__owner_id",
    "reporter": "artifact__reporter_id",
    "priority": "artifact__priority",
}

_OPERATOR_LOOKUPS: dict[str, str] = {
    "<": "lt",
    "<=": "lte",
    ">": "gt",
    ">=": "gte",
}


# ---------------------------------------------------------------------------
# Attribute lookup
# ---------------------------------------------------------------------------


def _entity_model(item_type: str):
    entity_key = TABLE_ITEM_TYPES.get(item_type)
    if entity_key is None:
        known = ", ".join(sorted(TABLE_ITEM_TYPES))
        raise ValidationError(
            f"Unknown item_type {item_type!r}; expected one of {known}"
        )
    return import_entity_model(ENTITY_SPECS[entity_key].model_path)


def _attribute_by_name(
    attributes: Sequence[Mapping[str, Any]], name: str, item_type: str
) -> Mapping[str, Any]:
    for attribute in attributes:
        if attribute.get("name") == name:
            return attribute
    known = ", ".join(sorted(str(a.get("name")) for a in attributes))
    raise ValidationError(
        f"Unknown field '{name}' for item type '{item_type}'; "
        f"filterable fields are {known or '(none)'}"
    )


def ordered_operators(operators: Iterable[str]) -> tuple[str, ...]:
    """Return *operators* in :data:`OPERATOR_ORDER`, unknown ones sorted last."""
    known = set(operators)
    ordered = tuple(op for op in OPERATOR_ORDER if op in known)
    return ordered + tuple(sorted(known.difference(OPERATOR_ORDER)))


def canonical_operator(op: str) -> str:
    """Normalise a historical JSON spelling (``eq``/``gte``/``lte``) to CEL."""
    return _OPERATOR_ALIASES.get(op, op)


def allowed_operators(attribute: Mapping[str, Any]) -> frozenset[str]:
    """Return the operators *attribute* allows.

    A workflow-owned attribute (``editable == "workflow"``, i.e. ``status``)
    allows the three value operators ``==``, ``!=`` and ``in``: reading a state
    is not writing one.
    """
    if attribute.get("editable") == "workflow":
        return frozenset({"==", "!=", "in"})
    return FILTER_OPERATORS_BY_TYPE.get(str(attribute.get("type", "")), frozenset())


def reachable_operators(item_type: str, attribute: Mapping[str, Any]) -> frozenset[str]:
    """Return the allowed operators the JSON filter compiler can actually reach.

    :func:`allowed_operators` answers the type-level matrix; this narrows it to
    the operators whose ORM target exists. The capability document and
    :func:`filterable_field_names` advertise exactly this set, so they cannot
    promise a constraint :func:`compile_filters` rejects (issue #2328): the
    shared attribute definition lists e.g. ``uid`` for GlossaryTerm, but the
    model has no such column, and a predicate on a non-text target is refused
    too.
    """
    operators = allowed_operators(attribute)
    if not operators:
        return frozenset()
    name = str(attribute.get("name", ""))
    if name in PSEUDO_FIELDS.get(item_type, {}):
        return operators
    if attribute.get("editable") == "workflow":
        # ``status`` is projected through the workflow axis, not an ORM column:
        # compile_filters() routes it to _compile_workflow_constraint().
        return operators
    if str(attribute.get("kind", "core")) == "extended":
        return frozenset()
    model = _entity_model(item_type)
    value_type = str(attribute.get("type", "text"))
    reachable: set[str] = set()
    for op in operators:
        canonical = canonical_operator(op)
        try:
            _orm_path(
                model,
                name,
                attribute,
                allow_relation=canonical in ("==", "!=", "in"),
            )
        except ValidationError:
            continue
        if canonical in _PREDICATE_LOOKUPS:
            if value_type in ("text", "textarea"):
                reachable.add(op)
            continue
        if canonical not in ("==", "!=", "in") and value_type not in ("number", "date"):
            continue
        reachable.add(op)
    return frozenset(reachable)


def filterable_field_names(
    item_type: str, attributes: Sequence[Mapping[str, Any]]
) -> tuple[str, ...]:
    """Return every filterable name (attributes with a non-empty operator set)."""
    pseudo = PSEUDO_FIELDS.get(item_type, {})
    names = {
        str(attribute.get("name"))
        for attribute in attributes
        if reachable_operators(item_type, attribute)
    }
    return tuple(sorted(names | set(pseudo)))


def sortable_field_names(
    item_type: str, attributes: Sequence[Mapping[str, Any]]
) -> tuple[str, ...]:
    """Return every sortable name (diagnostics; mirrors :func:`compile_sort`)."""
    model = _entity_model(item_type)
    pseudo = PSEUDO_FIELDS.get(item_type, {})
    names = []
    for attribute in attributes:
        name = str(attribute.get("name"))
        if name in pseudo:
            continue
        try:
            _sort_path(model, name, attribute)
        except ValidationError:
            continue
        names.append(name)
    return tuple(sorted(names))


# ---------------------------------------------------------------------------
# Value coercion
# ---------------------------------------------------------------------------


def _as_text(field: str, value: Any, op: str = "contains") -> str:
    if not isinstance(value, str):
        raise ValidationError(
            f"Field '{field}': '{op}' expects a string value"
        )
    return value


def _as_number(field: str, value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(f"Field '{field}': expected a number, got {value!r}")
    return value


def _as_date(field: str, value: Any) -> date | datetime:
    parsed = None
    if isinstance(value, str):
        parsed = parse_datetime(value) or parse_date(value)
    if parsed is None:
        raise ValidationError(
            f"Field '{field}': expected an ISO-8601 date, got {value!r}"
        )
    return parsed


def _as_reference(field: str, value: Any) -> Any:
    """Accept a UUID string, a UUID, or an actor value object ``{"id": ...}``."""
    if isinstance(value, Mapping):
        value = value.get("id")
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            raise ValidationError(
                f"Field '{field}': expected a UUID reference, got a string"
            ) from None
    raise ValidationError(f"Field '{field}': expected a UUID reference")


def _coerce(
    field: str,
    value_type: str,
    value: Any,
    *,
    actor_resolver: Any | None = None,
) -> Any:
    if value_type == "number":
        return _as_number(field, value)
    if value_type == "date":
        return _as_date(field, value)
    if value_type == "boolean":
        if not isinstance(value, bool):
            raise ValidationError(
                f"Field '{field}': expected a boolean, got {value!r} "
                "(the string 'true' is not a boolean)"
            )
        return value
    if value_type in ("user", "actor") and actor_resolver is not None:
        # A hand-typed filter language must accept a *name*: the resolver maps
        # a display name / e-mail / username / 'me' to the Actor id and refuses
        # anything the workspace actor set does not contain (never a silent
        # ignore). Without a resolver the historical UUID-only behaviour stands,
        # so the pure-Python contract of this module is preserved.
        return actor_resolver.resolve(field, value)
    if value_type in ("reference", "user", "actor"):
        return _as_reference(field, value)
    if value_type in ("text", "textarea") and not isinstance(value, str):
        raise ValidationError(f"Field '{field}': expected a string, got {value!r}")
    return value


def _is_array_field(model: Any, name: str) -> bool:
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return field.get_internal_type() == "ArrayField"


# ---------------------------------------------------------------------------
# ORM path resolution
# ---------------------------------------------------------------------------


def _orm_path(
    model: Any, name: str, attribute: Mapping[str, Any], *, allow_relation: bool = False
) -> str:
    """Return the ORM path for filtering *name*, or raise ``ValidationError``.

    ``allow_relation`` is set only for the value operators (``==``/``!=``/
    ``in``) on a declared relation field (the multi-actor carriers
    ``Adr.deciders``/``Issue.assignee``): there the ORM path is the relation
    itself and the caller adds ``__in``. Predicates and range operators keep
    refusing relations, so ``icontains``/``gt`` can never reach a join.
    """
    if "__" in name or "." in name or name in _STRUCTURAL_FIELDS:
        raise ValidationError(f"Field '{name}' is not filterable")
    kind = str(attribute.get("kind", "core"))
    if kind == "extended":
        # Plan O6: extended attributes live in the flat custom_fields map; they
        # are not filterable in slice 1.
        raise ValidationError(f"Field '{name}' is not filterable yet")
    if name in _ARTIFACT_COLUMN_PATHS:
        return _ARTIFACT_COLUMN_PATHS[name]
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        raise ValidationError(f"Field '{name}' is not filterable yet") from None
    if field.is_relation:
        if allow_relation:
            return name
        raise ValidationError(f"Field '{name}' is not filterable yet")
    if not field.concrete:
        raise ValidationError(f"Field '{name}' is not filterable yet")
    return name


def _is_relation_field(model: Any, name: str) -> bool:
    try:
        return model._meta.get_field(name).is_relation
    except FieldDoesNotExist:
        return False


def _sort_path(model: Any, name: str, attribute: Mapping[str, Any]) -> str:
    """Return the ORM path for sorting *name*, or raise ``ValidationError``."""
    if attribute.get("editable") == "workflow":
        raise ValidationError(
            f"Field '{name}' is not sortable: the state lives in a separate "
            "table"
        )
    value_type = str(attribute.get("type", ""))
    if value_type in ("actor", "user", "criteria-list", "widget"):
        raise ValidationError(f"Field '{name}' is not sortable")
    if str(attribute.get("kind", "core")) == "extended":
        raise ValidationError(f"Field '{name}' is not sortable yet")
    if "__" in name or "." in name or name in _STRUCTURAL_FIELDS:
        raise ValidationError(f"Field '{name}' is not sortable")
    if name in _ARTIFACT_COLUMN_PATHS:
        return _ARTIFACT_COLUMN_PATHS[name]
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        raise ValidationError(f"Field '{name}' is not sortable yet") from None
    if not field.concrete or field.is_relation:
        raise ValidationError(f"Field '{name}' is not sortable yet")
    return name


# ---------------------------------------------------------------------------
# status projection
# ---------------------------------------------------------------------------


def _status_matching_ids(
    item_type: str,
    model: Any,
    workspace_id: UUID,
    values: Sequence[str],
    *,
    tenant_id: UUID,
) -> list[Any]:
    """Return the entity ids whose projected status is one of *values*."""
    from workflow import state_reader

    rows = model.objects.filter(**_workspace_lookup(model, workspace_id)).values("id")
    ids = [row["id"] for row in rows]
    states = state_reader.current_states(item_type, ids, tenant_id=tenant_id)
    try:
        fallback = (
            state_reader.initial_state(item_type)
            if item_type in state_reader.STATUS_TRACKED_ITEM_TYPES
            else None
        )
    except KeyError:  # pragma: no cover - guarded by the membership check
        fallback = None
    wanted = set(values)
    return [item_id for item_id in ids if (states.get(str(item_id)) or fallback) in wanted]


def _workspace_lookup(model: Any, workspace_id: UUID) -> dict[str, Any]:
    """Return the keyword for the model's owning-workspace column."""
    if _has_field(model, "workspace_id"):
        return {"workspace_id": workspace_id}
    return {"artifact__workspace_id": workspace_id}


def _has_field(model: Any, name: str) -> bool:
    try:
        model._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return True


# ---------------------------------------------------------------------------
# compile_filters
# ---------------------------------------------------------------------------


def compile_filters(
    item_type: str,
    attributes: Sequence[Mapping[str, Any]],
    filters: Mapping[str, Any] | None,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    """Compile the ``filters`` document into one ``Q`` (AND over all fields).

    Args:
        item_type: One of :data:`TABLE_ITEM_TYPES`.
        attributes: The attribute list the caller may expose (resolved
            definition, or the built-in fallback).
        filters: The wire document, or ``None``/``{}`` for "no filter".
        tenant_id: Tenant for the workaround lookups (``status`` link,
            ``allocated``).
        workspace_id: Workspace the rows are read from (``status`` projection).
        actor_resolver: Optional :class:`application.filter_values.
            ActorValueResolver`. When present, ``user``/``actor`` constraints
            accept a display name, an e-mail, a username or ``me`` in addition
            to an id; without it only an id is accepted (the historical
            behaviour, kept so this module stays callable without a database
            context).

    Raises:
        ValidationError: unknown item type/field, disallowed operator, wrong
            value type, more than :data:`MAX_IN_VALUES` values in one ``in`` or
            more than :data:`MAX_CONSTRAINTS_PER_FIELD` constraints.
    """
    model = _entity_model(item_type)
    if filters is None or filters == {}:
        return Q()
    if not isinstance(filters, Mapping):
        raise ValidationError("'filters' must be an object")

    pseudo = PSEUDO_FIELDS.get(item_type, {})
    combined = Q()
    for raw_name, constraint in filters.items():
        name = str(raw_name)
        constraints = (
            list(constraint) if isinstance(constraint, (list, tuple)) else [constraint]
        )
        if not constraints:
            raise ValidationError(
                f"Field '{name}': an empty constraint list is not allowed"
            )
        if len(constraints) > MAX_CONSTRAINTS_PER_FIELD:
            raise ValidationError(
                f"Field '{name}': at most {MAX_CONSTRAINTS_PER_FIELD} constraints "
                "per field"
            )
        for entry in constraints:
            if name in pseudo:
                combined &= _compile_pseudo_field(
                    item_type,
                    name,
                    entry,
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                )
            else:
                combined &= _compile_attribute_constraint(
                    item_type,
                    model,
                    attributes,
                    name,
                    entry,
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    actor_resolver=actor_resolver,
                )
    return combined


def _constraint_parts(field: str, constraint: Any) -> tuple[str, Any]:
    if not isinstance(constraint, Mapping):
        raise ValidationError(
            f"Field '{field}': a constraint must be an object with 'op' and 'value'"
        )
    op = constraint.get("op")
    if not isinstance(op, str):
        raise ValidationError(f"Field '{field}': constraint has no 'op'")
    if "value" not in constraint:
        raise ValidationError(f"Field '{field}': constraint has no 'value'")
    return op, constraint["value"]


def _compile_pseudo_field(
    item_type: str,
    name: str,
    constraint: Any,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
) -> Q:
    spec = PSEUDO_FIELDS[item_type][name]
    op, value = _constraint_parts(name, constraint)
    canonical = canonical_operator(op)
    if canonical == "isnull":
        # A pseudo-field is a computed projection (allocation graph, V-model
        # level), not a column: "is NULL" has no meaning there.
        raise ValidationError(
            f"Field '{name}': 'isnull' is not allowed on a pseudo-field"
        )
    operators: frozenset[str] = spec["operators"]
    if canonical not in operators:
        allowed = ", ".join(ordered_operators(operators))
        raise ValidationError(
            f"Field '{name}': operator '{op}' is not allowed; expected one of {allowed}"
        )
    if name == "allocated":
        allocated = _coerce(name, "boolean", value)
        q = allocated_q(allocated=bool(allocated), tenant_id=tenant_id)
        return q if canonical == "==" else ~q
    number = _coerce(name, "number", value)
    minimum = spec.get("minimum")
    maximum = spec.get("maximum")
    if isinstance(number, float) or not (
        (minimum is None or number >= minimum) and (maximum is None or number <= maximum)
    ):
        raise ValidationError(
            f"Field '{name}': expected an integer between {minimum} and {maximum}"
        )
    if canonical == "==":
        return level_q(int(number))
    if canonical == "!=":
        return ~level_q(int(number))
    return Q(**{f"level__{_OPERATOR_LOOKUPS[canonical]}": int(number)})


def _path_is_to_many(model: Any, path: str) -> bool:
    """True when *path* traverses a to-many relation (M2M or reverse FK)."""
    current = model
    for part in path.split("__"):
        try:
            field = current._meta.get_field(part)
        except FieldDoesNotExist:
            return False
        if field.many_to_many or field.one_to_many:
            return True
        if not field.is_relation:
            return False
        current = field.related_model
    return False


def _compile_isnull_constraint(
    model: Any,
    name: str,
    attribute: Mapping[str, Any],
    value: Any,
    *,
    tenant_id: UUID,
) -> Q:
    """``isnull``: require a real boolean, then emit ``<path>__isnull``.

    ``allow_relation=True`` on purpose: ``__isnull`` is valid on a relation
    (M2M) exactly like the value operators ``==``/``!=``/``in``. The value is
    checked before the path is derived, so ``"true"``/``1``/``null`` never
    reach the ORM.

    A **to-many** relation compiles to an existence subquery instead of the
    plain lookup: ``<path>__isnull=False`` is an INNER JOIN without DISTINCT,
    so a row with two related rows appears twice -- in the list and in the
    paginator count. ``Q(pk__in=...)`` is a semi-join that matches each row at
    most once, and no global ``.distinct()`` is added (it would change the
    semantics of operators like ``!=`` in consumers). The subquery is scoped by
    ``tenant_id`` explicitly so compilation stays independent of an armed
    ``TenantContext`` (the pure-Python contract of this module). Concrete
    columns and to-one relations keep the plain lookup.
    """
    if not isinstance(value, bool):
        raise ValidationError(
            f"Field '{name}': 'isnull' expects a boolean value (true or false), "
            f"got {value!r}"
        )
    path = _orm_path(model, name, attribute, allow_relation=True)
    if _path_is_to_many(model, path):
        related = model.unscoped.filter(
            tenant_id=tenant_id, **{f"{path}__isnull": False}
        ).values("pk")
        exists = Q(pk__in=related)
        return ~exists if value else exists
    return Q(**{f"{path}__isnull": value})


def _compile_attribute_constraint(
    item_type: str,
    model: Any,
    attributes: Sequence[Mapping[str, Any]],
    name: str,
    constraint: Any,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    """Compile one constraint on a declared attribute.

    ``isnull`` is handled first, before any type coercion: it is a universal
    null test (a boolean value compiling to ``<path>__isnull``) rather than an
    operator of the type matrix, so it is valid for any filterable attribute --
    relation paths included, where ``__isnull`` is a valid lookup (M2M). The
    workflow field is refused: its state is projected from another table and
    has no ORM column to test.
    """
    attribute = _attribute_by_name(attributes, name, item_type)
    operators = allowed_operators(attribute)
    if not operators:
        raise ValidationError(f"Field '{name}' is not filterable")
    op, value = _constraint_parts(name, constraint)
    canonical = canonical_operator(op)
    if canonical == "isnull":
        if attribute.get("editable") == "workflow":
            raise ValidationError(
                f"Field '{name}': 'isnull' is not allowed on the workflow "
                "field; its state lives in a separate table"
            )
        return _compile_isnull_constraint(
            model, name, attribute, value, tenant_id=tenant_id
        )
    if canonical not in operators:
        allowed = ", ".join(ordered_operators(operators))
        raise ValidationError(
            f"Field '{name}': operator '{op}' is not allowed for type "
            f"'{attribute.get('type')}'; expected one of {allowed}"
        )

    if attribute.get("editable") == "workflow":
        return _compile_workflow_constraint(
            item_type,
            model,
            name,
            canonical,
            value,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
        )

    path = _orm_path(
        model, name, attribute, allow_relation=canonical in ("==", "!=", "in")
    )
    value_type = str(attribute.get("type", "text"))

    if canonical in _PREDICATE_LOOKUPS:
        if value_type not in ("text", "textarea"):
            raise ValidationError(
                f"Field '{name}': '{op}' is only allowed on text fields"
            )
        text = _as_text(name, value, canonical)
        if canonical == "matches" and len(text) > MAX_PATTERN_LENGTH:
            raise ValidationError(
                f"Field '{name}': pattern is longer than {MAX_PATTERN_LENGTH} "
                "characters"
            )
        return Q(**{f"{path}__{_PREDICATE_LOOKUPS[canonical]}": text})

    if canonical == "in":
        if not isinstance(value, (list, tuple)):
            raise ValidationError(f"Field '{name}': 'in' expects a list of values")
        if len(value) > MAX_IN_VALUES:
            raise ValidationError(
                f"Field '{name}': 'in' accepts at most {MAX_IN_VALUES} values"
            )
        coerced = [
            _coerce(name, value_type, entry, actor_resolver=actor_resolver)
            for entry in value
        ]
        if _is_array_field(model, path):
            # A multi-valued column has no equality: "in" means "overlaps".
            return Q(**{f"{path}__overlap": coerced})
        return Q(**{f"{path}__in": coerced})

    if canonical == "==":
        coerced = _coerce(name, value_type, value, actor_resolver=actor_resolver)
        if _is_relation_field(model, path):
            return Q(**{f"{path}__in": [coerced]})
        return Q(**{path: coerced})
    if canonical == "!=":
        coerced = _coerce(name, value_type, value, actor_resolver=actor_resolver)
        if _is_relation_field(model, path):
            return ~Q(**{f"{path}__in": [coerced]})
        return ~Q(**{path: coerced})

    if value_type not in ("number", "date"):
        raise ValidationError(
            f"Field '{name}': '{op}' is only allowed on number/date fields"
        )
    return Q(
        **{
            f"{path}__{_OPERATOR_LOOKUPS[canonical]}": _coerce(
                name, value_type, value
            )
        }
    )


def _compile_workflow_constraint(
    item_type: str,
    model: Any,
    name: str,
    op: str,
    value: Any,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
) -> Q:
    """``status`` is not a column: project the matching entity ids instead."""
    values = _as_state_list(name, value if op == "in" else [value])
    matching = _status_matching_ids(
        item_type, model, workspace_id, values, tenant_id=tenant_id
    )
    return ~Q(id__in=matching) if op == "!=" else Q(id__in=matching)


def _as_state_list(name: str, value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(entry, str) for entry in value
    ):
        raise ValidationError(
            f"Field '{name}': expected a workflow state name or a list of them"
        )
    if len(value) > MAX_IN_VALUES:
        raise ValidationError(
            f"Field '{name}': at most {MAX_IN_VALUES} state values"
        )
    return list(value)


# ---------------------------------------------------------------------------
# compile_sort
# ---------------------------------------------------------------------------


def compile_sort(
    item_type: str,
    attributes: Sequence[Mapping[str, Any]],
    sort: Sequence[Mapping[str, Any]] | None,
) -> tuple[Any, ...]:
    """Compile the ``sort`` document into an ``order_by`` tuple.

    Returns an empty tuple when *sort* is absent, so the caller applies its own
    default order (one place to change). ``id`` is always appended as the
    tie-breaker unless the tree order already ends with it.
    """
    model = _entity_model(item_type)
    pseudo = PSEUDO_FIELDS.get(item_type, {})
    if sort is None or sort == []:
        return ()
    if not isinstance(sort, (list, tuple)):
        raise ValidationError("'sort' must be a list")
    if len(sort) > MAX_SORT_TERMS:
        raise ValidationError(f"'sort' accepts at most {MAX_SORT_TERMS} terms")

    terms: list[Any] = []
    for index, term in enumerate(sort):
        if not isinstance(term, Mapping):
            raise ValidationError("Each sort term must be an object")
        field = term.get("field")
        if not isinstance(field, str):
            raise ValidationError("Each sort term needs a string 'field'")
        direction = term.get("dir", "asc")
        if direction not in ("asc", "desc"):
            raise ValidationError(f"Field '{field}': 'dir' must be 'asc' or 'desc'")

        if field == TREE_SORT_FIELD:
            if index != 0:
                raise ValidationError(
                    "The 'tree' order must be the first sort term"
                )
            if direction == "desc":
                raise ValidationError("The 'tree' order only supports 'asc'")
            terms.extend(_tree_order())
            continue

        if field in pseudo:
            raise ValidationError(f"Field '{field}' is not sortable")
        attribute = _attribute_by_name(attributes, field, item_type)
        path = _sort_path(model, field, attribute)
        terms.append(f"-{path}" if direction == "desc" else path)

    last = terms[-1] if terms else None
    if not (isinstance(last, str) and last.lstrip("-") == "id"):
        terms.append("id")
    return tuple(terms)


def _tree_order() -> tuple[Any, ...]:
    """Persistent sibling order: ``sort_key NULLS LAST, created_at, id``."""
    return (
        F("artifact__sort_key").asc(nulls_last=True),
        "created_at",
        "id",
    )


# ---------------------------------------------------------------------------
# compile_filter_node — the dialect-neutral compiler (issue #2224)
# ---------------------------------------------------------------------------

#: Predicate function -> Django lookup (case-insensitive on purpose: a filter is
#: for finding rows, not for byte-exact text matching).
_PREDICATE_LOOKUPS: dict[str, str] = {
    "contains": "icontains",
    "startsWith": "istartswith",
    "endsWith": "iendswith",
    "matches": "iregex",
}

#: Values that name the lifecycle axis, never a workflow state (#2223).
_LIFECYCLE_STATE_NAMES = frozenset({"outdated", "archived", "deleted"})


def compile_filter_node(
    item_type: str,
    attributes: Sequence[Mapping[str, Any]],
    node: FilterNode,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    """Compile a dialect-neutral AST into one ``Q``.

    This is the **only** place a filter expression becomes an ORM predicate;
    dialects never see Django and views never see an AST. The field allow-list
    is the supplied *attributes* document (the resolved workspace definition),
    exactly like :func:`compile_filters` — an unknown/dotted/structural name is
    refused before an ORM path is derived.

    Raises:
        FilterError: ``FILTER_UNKNOWN_FIELD``/``FILTER_TYPE_MISMATCH``/
            ``FILTER_UNKNOWN_OPERATOR``/``FILTER_UNKNOWN_VALUE``, each carrying
            the AST node's source position.
    """
    model = _entity_model(item_type)
    return _compile_node(
        item_type,
        model,
        attributes,
        node,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        actor_resolver=actor_resolver,
    )


def _compile_node(
    item_type: str,
    model: Any,
    attributes: Sequence[Mapping[str, Any]],
    node: FilterNode,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    if isinstance(node, And):
        return _compile_node(
            item_type, model, attributes, node.left,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        ) & _compile_node(
            item_type, model, attributes, node.right,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        )
    if isinstance(node, Or):
        return _compile_node(
            item_type, model, attributes, node.left,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        ) | _compile_node(
            item_type, model, attributes, node.right,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        )
    if isinstance(node, Not):
        return ~_compile_node(
            item_type, model, attributes, node.operand,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        )
    if isinstance(node, Compare):
        return _compile_compare(
            item_type, model, attributes, node,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        )
    if isinstance(node, InList):
        return _compile_in(
            item_type, model, attributes, node,
            tenant_id=tenant_id, workspace_id=workspace_id,
            actor_resolver=actor_resolver,
        )
    if isinstance(node, Call):
        return _compile_call(item_type, model, attributes, node)
    # A closed AST: an unknown node type is a programming error, not caller
    # input. Converting it to a typed error keeps the "never a 500" promise.
    raise FilterError(
        FilterIssue(
            FILTER_UNKNOWN_OPERATOR,
            "Unsupported filter node",
            0,
        )
    )


def _value_error_code(exc: ValidationError) -> str:
    """Return the ``FILTER_*`` code a coercion failure should carry.

    A value that names nobody (the actor resolver's
    ``UnknownActorValueError``) is a *value* problem, not a type problem, and
    the editor branches on the code to offer the known values instead of a type
    hint. Everything else keeps the historical ``FILTER_TYPE_MISMATCH``.
    """
    code = getattr(exc, "filter_code", None)
    return str(code) if code else FILTER_TYPE_MISMATCH


def _unknown_field(name: str, position: int) -> FilterError:
    return FilterError(
        FilterIssue(
            FILTER_UNKNOWN_FIELD,
            f"Unknown field '{name}'",
            position,
            length=len(name),
        )
    )


def _field_parts(
    item_type: str,
    attributes: Sequence[Mapping[str, Any]],
    name: str,
    position: int,
) -> tuple[str, Mapping[str, Any]]:
    """Return ``(kind, spec)`` for *name*, or raise a positioned FilterError."""
    pseudo = PSEUDO_FIELDS.get(item_type, {})
    if name in pseudo:
        return "pseudo", pseudo[name]
    try:
        attribute = _attribute_by_name(attributes, name, item_type)
    except ValidationError:
        raise _unknown_field(name, position) from None
    if not allowed_operators(attribute):
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"Field '{name}' is not filterable",
                position,
                length=len(name),
            )
        )
    return "attribute", attribute


def _compile_compare(
    item_type: str,
    model: Any,
    attributes: Sequence[Mapping[str, Any]],
    node: Compare,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    kind, spec = _field_parts(item_type, attributes, node.field, node.position)
    if kind == "pseudo":
        return _compile_pseudo_compare(
            item_type, node, spec, tenant_id=tenant_id
        )
    attribute = spec
    if attribute.get("editable") == "workflow":
        return _compile_workflow_compare(
            item_type, model, node, tenant_id=tenant_id, workspace_id=workspace_id
        )

    path = _safe_path(
        model,
        node.field,
        attribute,
        node.position,
        allow_relation=node.op in ("==", "!="),
    )
    value_type = str(attribute.get("type", "text"))
    try:
        if node.op == "==":
            coerced = _coerce(
                node.field, value_type, node.value, actor_resolver=actor_resolver
            )
            if _is_relation_field(model, path):
                return Q(**{f"{path}__in": [coerced]})
            return Q(**{path: coerced})
        if node.op == "!=":
            coerced = _coerce(
                node.field, value_type, node.value, actor_resolver=actor_resolver
            )
            if _is_relation_field(model, path):
                return ~Q(**{f"{path}__in": [coerced]})
            return ~Q(**{path: coerced})
        lookup = _OPERATOR_LOOKUPS.get(node.op)
        if lookup is None:
            raise FilterError(
                FilterIssue(
                    FILTER_UNKNOWN_OPERATOR,
                    f"Operator '{node.op}' is not supported",
                    node.position,
                )
            )
        if value_type not in ("number", "date"):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Operator '{node.op}' is only allowed on number/date fields; "
                    f"'{node.field}' is {value_type}",
                    node.position,
                    length=len(node.field),
                )
            )
        return Q(**{f"{path}__{lookup}": _coerce(node.field, value_type, node.value)})
    except ValidationError as exc:
        raise FilterError(
            FilterIssue(_value_error_code(exc), str(exc), node.position)
        ) from None


def _compile_in(
    item_type: str,
    model: Any,
    attributes: Sequence[Mapping[str, Any]],
    node: InList,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    actor_resolver: Any | None = None,
) -> Q:
    kind, spec = _field_parts(item_type, attributes, node.field, node.position)
    if kind == "pseudo":
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"'in' is not supported on pseudo-field '{node.field}'",
                node.position,
            )
        )
    attribute = spec
    if attribute.get("editable") == "workflow":
        values = _state_values(node.field, node.values, node.position)
        ids = _status_matching_ids(
            item_type, model, workspace_id, values, tenant_id=tenant_id
        )
        return Q(id__in=ids)

    path = _safe_path(
        model, node.field, attribute, node.position, allow_relation=True
    )
    value_type = str(attribute.get("type", "text"))
    try:
        coerced = [
            _coerce(node.field, value_type, entry, actor_resolver=actor_resolver)
            for entry in node.values
        ]
    except ValidationError as exc:
        raise FilterError(
            FilterIssue(_value_error_code(exc), str(exc), node.position)
        ) from None
    if _is_array_field(model, path):
        return Q(**{f"{path}__overlap": coerced})
    return Q(**{f"{path}__in": coerced})


def _compile_workflow_compare(
    item_type: str,
    model: Any,
    node: Compare,
    *,
    tenant_id: UUID,
    workspace_id: UUID,
) -> Q:
    if node.op not in ("==", "!="):
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"Operator '{node.op}' is not allowed on the workflow field",
                node.position,
            )
        )
    values = _state_values(node.field, (node.value,), node.position)
    ids = _status_matching_ids(
        item_type, model, workspace_id, values, tenant_id=tenant_id
    )
    return Q(id__in=ids) if node.op == "==" else ~Q(id__in=ids)


def _state_values(
    field: str, values: Sequence[Any], position: int
) -> list[str]:
    if not all(isinstance(entry, str) for entry in values):
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"Field '{field}' expects workflow state names",
                position,
            )
        )
    lifecycle = sorted(set(values) & _LIFECYCLE_STATE_NAMES)
    if lifecycle:
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_VALUE,
                f"'{lifecycle[0]}' is a lifecycle state, not a workflow state. "
                "Use the lifecycle filter instead.",
                position,
            )
        )
    return list(values)


def _compile_pseudo_compare(
    item_type: str,
    node: Compare,
    spec: Mapping[str, Any],
    *,
    tenant_id: UUID,
) -> Q:
    name = node.field
    if name == "allocated":
        if node.op not in ("==", "!="):
            raise FilterError(
                FilterIssue(
                    FILTER_TYPE_MISMATCH,
                    f"Operator '{node.op}' is not allowed on '{name}'",
                    node.position,
                )
            )
        try:
            allocated = _coerce(name, "boolean", node.value)
        except ValidationError as exc:
            raise FilterError(
                FilterIssue(FILTER_TYPE_MISMATCH, str(exc), node.position)
            ) from None
        q = allocated_q(allocated=bool(allocated), tenant_id=tenant_id)
        return q if node.op == "==" else ~q

    # level
    if node.op == "in":
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                "'in' is not supported on pseudo-field 'level'",
                node.position,
            )
        )
    try:
        number = _coerce(name, "number", node.value)
    except ValidationError as exc:
        raise FilterError(
            FilterIssue(FILTER_TYPE_MISMATCH, str(exc), node.position)
        ) from None
    if isinstance(number, float) or not 1 <= number <= 4:
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_VALUE,
                "Field 'level' expects an integer between 1 and 4",
                node.position,
            )
        )
    if node.op == "==":
        return level_q(int(number))
    if node.op == "!=":
        return ~level_q(int(number))
    lookup = _OPERATOR_LOOKUPS.get(node.op)
    if lookup is None:  # pragma: no cover - parser restricts the operator set
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_OPERATOR,
                f"Operator '{node.op}' is not supported",
                node.position,
            )
        )
    return Q(**{f"level__{lookup}": int(number)})


def _compile_call(
    item_type: str,
    model: Any,
    attributes: Sequence[Mapping[str, Any]],
    node: Call,
) -> Q:
    lookup = _PREDICATE_LOOKUPS.get(node.name)
    if lookup is None:
        raise FilterError(
            FilterIssue(
                FILTER_UNKNOWN_OPERATOR,
                f"Unknown function '{node.name}'",
                node.position,
            )
        )
    _kind, attribute = _field_parts(item_type, attributes, node.field, node.position)
    if attribute.get("editable") == "workflow":
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"{node.name}() is not allowed on the workflow field",
                node.position,
            )
        )
    if str(attribute.get("type", "")) not in ("text", "textarea"):
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"{node.name}() is only allowed on text fields",
                node.position,
            )
        )
    if not node.args or not isinstance(node.args[0], str):
        raise FilterError(
            FilterIssue(
                FILTER_TYPE_MISMATCH,
                f"{node.name}() expects a string argument",
                node.position,
            )
        )
    path = _safe_path(model, node.field, attribute, node.position)
    return Q(**{f"{path}__{lookup}": node.args[0]})


def _safe_path(
    model: Any,
    name: str,
    attribute: Mapping[str, Any],
    position: int,
    *,
    allow_relation: bool = False,
) -> str:
    try:
        return _orm_path(model, name, attribute, allow_relation=allow_relation)
    except ValidationError as exc:
        raise FilterError(
            FilterIssue(FILTER_UNKNOWN_FIELD, str(exc), position, length=len(name))
        ) from None
