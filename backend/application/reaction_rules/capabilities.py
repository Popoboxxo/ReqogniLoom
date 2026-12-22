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
            "options": attribute.get("options") or [],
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
