"""Model-field -> attribute-name aliases shared across attribute consumers.

Django names a ForeignKey by its field name (``parent``), while the attribute
definition and the transport contract serve the raw id under the field's
attname (``parent_id``). Keeping the mapping here lets the bootstrap
introspector and the reaction-rule write path agree without one importing the
other's command module.
"""
from __future__ import annotations

#: Model field name -> introspected/wire attribute name.
WIDGET_FIELD_ALIASES: dict[str, dict[str, str]] = {
    "TestCase": {"steps": "steps_data"},
    "Risk": {"owner_user": "owner_user_id"},
    "ArchitectureElement": {"parent": "parent_id"},
}

#: Item types whose only alias is a widget-internal form key, not a payload
#: attribute (the TestCase widget attribute itself is ``steps``).
_WIDGET_INTERNAL_ONLY: frozenset[str] = frozenset({"TestCase"})

#: Aliases that name a real attribute of the artifact payload / rule language.
ATTRIBUTE_FIELD_ALIASES: dict[str, dict[str, str]] = {
    item_type: dict(aliases)
    for item_type, aliases in WIDGET_FIELD_ALIASES.items()
    if item_type not in _WIDGET_INTERNAL_ONLY
}

__all__ = ["ATTRIBUTE_FIELD_ALIASES", "WIDGET_FIELD_ALIASES"]
