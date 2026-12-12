"""Issue #2329 -- the ``test_plan_default`` workflow schema and provisioning.

Pins the test-strategy artifact's lifecycle: the same review/approve/archive
shape as ``document_default``, the freeze-on-approval signal, the archived
state's outdated equivalence and the registry/seed-migration wiring.
"""
from __future__ import annotations

from workflow.definition_store import PRESET_SCHEMAS, get_state_meta
from workflow.item_types import WORKFLOW_ITEM_TYPE_PRESETS, WORKFLOW_ITEM_TYPES

_SCHEMA = PRESET_SCHEMAS["test_plan_default"]


def test_test_plan_is_registered_with_its_own_preset():
    assert WORKFLOW_ITEM_TYPE_PRESETS["TestPlan"] == "test_plan_default"
    assert ("TestPlan", "test_plan_default") in WORKFLOW_ITEM_TYPES


def test_the_initial_state_is_entwurf():
    """``states[0]`` is the initial state the engine seeds new plans into."""
    assert _SCHEMA["states"][0] == "Entwurf"


def test_the_lifecycle_reaches_approval_and_archive():
    declared = set(_SCHEMA["states"])
    edges = {
        (transition["from_state"], transition["to_state"])
        for transition in _SCHEMA["transitions"]
    }
    assert ("Entwurf", "In Prüfung") in edges
    assert ("In Prüfung", "Freigegeben") in edges
    assert ("Freigegeben", "Archiviert") in edges
    # Every edge points at a declared state.
    for source, target in edges:
        assert source in declared
        assert target in declared


def test_approval_is_detected_via_freeze_on_enter():
    assert get_state_meta(_SCHEMA, "Freigegeben")["freeze_on_enter"] is True


def test_archived_is_the_outdated_equivalent():
    assert get_state_meta(_SCHEMA, "Archiviert")["is_outdated_equivalent"] is True


def test_the_seed_migration_names_a_known_type():
    from importlib import import_module

    module = import_module(
        "workflow.migrations.0029_seed_test_plan_workflow_definitions"
    )
    assert module._ITEM_TYPE == "TestPlan"
    assert module._PRESET == WORKFLOW_ITEM_TYPE_PRESETS["TestPlan"]
