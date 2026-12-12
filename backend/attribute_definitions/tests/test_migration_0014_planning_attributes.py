"""Unit guards for the #2330 data migration ``0014_requirement_planning_attributes``.

The full forwards pass runs through the real ``MigrationExecutor`` in a fresh
test DB with no tenants, so its merge helpers are exercised here instead: the
migration is the only delivery path for *existing* definitions (the bootstrap
command leaves existing rows alone), and a bug in it would silently duplicate
or overwrite an admin's field.
"""
from __future__ import annotations

from importlib import import_module

_mig = import_module(
    "attribute_definitions.migrations.0014_requirement_planning_attributes"
)


def test_merge_attributes_is_additive_and_idempotent() -> None:
    definition = {"attributes": [{"name": "title"}]}
    wanted = [{"name": "due_date"}, {"name": "budget_eur"}]

    assert _mig._merge_attributes(definition, wanted) is True
    assert [a["name"] for a in definition["attributes"]] == [
        "title",
        "due_date",
        "budget_eur",
    ]
    # A second run changes nothing (the migration must be replay-safe after a
    # rollback + re-apply through the executor).
    assert _mig._merge_attributes(definition, wanted) is False


def test_merge_attributes_keeps_an_existing_admin_field() -> None:
    """A name the admin already defined wins; the migration never retypes it."""
    definition = {"attributes": [{"name": "due_date", "kind": "text"}]}

    assert _mig._merge_attributes(
        definition, [{"name": "due_date", "kind": "date"}]
    ) is False
    assert definition["attributes"] == [{"name": "due_date", "kind": "text"}]


def test_merge_attributes_tolerates_a_broken_payload() -> None:
    for payload in (None, {}, {"attributes": "nope"}):
        assert _mig._merge_attributes(payload, [{"name": "due_date"}]) is False
    # A hand-edited list mixing junk with real entries is tolerated: the junk
    # entries are kept verbatim and the missing attribute is appended.
    definition = {"attributes": [None, 1]}
    assert _mig._merge_attributes(definition, [{"name": "due_date"}]) is True
    assert definition["attributes"] == [None, 1, {"name": "due_date"}]


def test_ensure_section_appends_once_and_only_to_a_stored_list() -> None:
    definition = {"attributes": [], "sections": [{"name": "content", "order": 0}]}

    assert _mig._ensure_section(definition) is True
    assert definition["sections"][-1] == {
        "name": "planning",
        "order": 1,
        "visible": True,
        "layout": "full",
    }
    assert _mig._ensure_section(definition) is False
    # No stored section list -> consumers materialize it from the attributes.
    assert _mig._ensure_section({"attributes": []}) is False
