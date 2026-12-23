"""What a rule expression may reference for one item type (spec 5, "Feldquelle").

Unlike :func:`application.filter_dialect.build_capabilities`, extended and
hidden attributes are included.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from application.reaction_rules.expression import DIRECTIONS, FUNCTIONS
from link_types.builtin import BUILTIN_LINK_TYPES

#: Artifact-level fields every artifact-backed type carries (spec 3).
_SYSTEM_FIELDS: dict[str, str] = {
    "owner": "actor",
    "reporter": "actor",
    "priority": "text",
    "stakeholder": "text",
}

#: Model columns that carry bookkeeping, never a client-set attribute.
_BOOKKEEPING_COLUMNS: frozenset[str] = frozenset(
    {
        "id",
        "tenant_id",
        "workspace_id",
        "artifact_id",
        "created_at",
        "modified_at",
        "updated_at",
        "created_by_id",
        "modified_by_id",
        "version",
    }
)

#: Server-owned columns per artifact type, non-editable ("system").
_SYSTEM_COLUMNS: dict[str, frozenset[str]] = {
    "Diagram": frozenset({"current_revision"}),
    "MainGoal": frozenset(
        {
            "sequence_number",
            "source",
            "generated_from_goal_ids",
            "created_by_name",
        }
    ),
    "WorkItem": frozenset({"uid", "last_activity_at", "last_actor"}),
}

#: Workflow-owned columns per artifact type, non-editable ("workflow").
_WORKFLOW_COLUMNS: dict[str, frozenset[str]] = {
    "WorkItem": frozenset({"approved_by", "approved_at"}),
}


def _column_type(field: Any, models: Any) -> str:
    """Rule attribute type of one Django model field."""
    if isinstance(field, models.BooleanField):
        return "boolean"
    if isinstance(
        field,
        (
            models.IntegerField,
            models.FloatField,
            models.DecimalField,
        ),
    ):
        return "number"
    if isinstance(field, (models.DateField, models.TimeField)):
        return "date"
    return "text"


def fallback_attributes(item_type: str) -> list[dict[str, Any]]:
    """Minimal attribute specs from the model columns (no definition row).

    Covers the artifact-backed types that have no bootstrapped attribute
    definition (Diagram, WorkItem, MainGoal, ...): their model columns plus the
    Artifact-level system fields. Bookkeeping columns stay present but
    non-editable ("system"), so a rule can never target them.
    """
    from django.db import models

    from attribute_definitions.field_aliases import ATTRIBUTE_FIELD_ALIASES
    from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for

    if item_type not in ARTIFACT_TYPE_MODELS:
        return []
    attributes: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(name: str, attribute_type: str, editable: bool | str = True) -> None:
        if name in seen:
            return
        seen.add(name)
        attributes.append(
            {
                "name": name,
                "kind": "core",
                "type": attribute_type,
                "visible": True,
                "editable": editable,
                "required": False,
                "section": "",
                "options": [],
                "validation": {},
                "multiple": False,
                "allow_external": False,
            }
        )

    add("status", "text", "workflow")
    for name, attribute_type in _SYSTEM_FIELDS.items():
        add(name, attribute_type)
    system = _SYSTEM_COLUMNS.get(item_type, frozenset())
    workflow = _WORKFLOW_COLUMNS.get(item_type, frozenset())
    aliases = ATTRIBUTE_FIELD_ALIASES.get(item_type, {})
    for field in model_for(item_type)._meta.concrete_fields:
        if field.name in _SYSTEM_FIELDS:
            continue
        aliased = field.name in aliases
        if (field.is_relation or field.many_to_many) and not aliased:
            continue
        name = aliases.get(field.name, field.name)
        if field.name in _BOOKKEEPING_COLUMNS or field.name in system:
            editable: bool | str = "system"
        elif field.name in workflow:
            editable = "workflow"
        else:
            editable = True
        attribute_type = (
            "reference"
            if field.is_relation
            else _column_type(field, models)
        )
        add(name, attribute_type, editable)
    return attributes


@dataclass(frozen=True)
class RuleCapabilities:
    """Fields, functions and link types (with usable directions) of a type."""

    item_type: str
    fields: Mapping[str, Mapping[str, Any]]
    functions: tuple[str, ...]
    link_types: Mapping[str, tuple[str, ...]]


def build_rule_capabilities(
    item_type: str,
    attributes: Sequence[Mapping[str, Any]],
    link_types: Mapping[str, Mapping[str, Any]] = BUILTIN_LINK_TYPES,
) -> RuleCapabilities:
    """Build capabilities from a resolved attribute definition.

    Args:
        attributes: ``definition["attributes"]`` of the resolved definition.
        link_types: the workspace catalog, ``key -> definition``.
    """
    fields = {
        str(attribute["name"]): {
            "type": attribute.get("type", ""),
            "kind": attribute.get("kind", "core"),
            "visible": attribute.get("visible", True),
            "editable": attribute.get("editable", True),
            "options": attribute.get("options") or [],
            "multiple": attribute.get("multiple", False),
            "allow_external": attribute.get("allow_external", False),
        }
        for attribute in attributes
        if attribute.get("name")
    }
    usable: dict[str, tuple[str, ...]] = {}
    for key, definition in link_types.items():
        if not definition.get("active", True):
            continue
        # outgoing: this type is the source; incoming: it is the target.
        directions = tuple(
            direction
            for direction, side in zip(DIRECTIONS, ("source_type", "target_type"))
            if any(
                pair[side].split(":")[0] in (item_type, "*")
                for pair in definition.get("allowed_pairs", [])
            )
        )
        if directions:
            usable[key] = directions
    return RuleCapabilities(item_type, fields, FUNCTIONS, usable)
