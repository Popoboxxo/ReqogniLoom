"""Spec §4.5 / AC-24 — explicit ChangeRequest change-impact markers.

Covers the ``TransitionDefinitionDTO`` marker fields, the provisioning
defaults of the ``ccb_approval`` preset, the write-side invariant (exactly one
``change_impact_gate`` and one ``change_set_freeze``; ``change_impact_refresh``
may repeat), the fail-closed read and the ``0028`` backfill migration.

The gate logic itself (S5.2b) and ``CHANGE_SET_FROZEN`` enforcement are out of
scope here: this module only proves that a valid marker configuration is
produced, preserved and enforced at the definition boundary.
"""
from __future__ import annotations

import copy
import importlib
import uuid
from unittest.mock import patch

import pytest
from django.apps import apps as django_apps

from workflow.definition_store import (
    PRESET_SCHEMAS,
    TransitionDefinitionDTO,
    WorkflowDefinitionError,
    WorkflowDefinitionStore,
    _dto_from_orm,
    inject_default_change_impact_markers,
    validate_change_impact_markers,
)
from workflow.global_definition_store import GlobalWorkflowDefinitionStore
from workflow.models import GlobalWorkflowDefinition, WorkflowEngineDefinition

pytestmark = pytest.mark.django_db(transaction=True)

_GATE = "workflow.definition_store.get_workflow_configurability"
_ITEM_TYPE = "ChangeRequest"
_PRESET = "ccb_approval"

_GATE_EDGE = ("draft", "submitted")
_REFRESH_EDGES = {("under_review", "approved"), ("approved", "implemented")}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _tenant_id() -> uuid.UUID:
    from persistence.models import Tenant

    t = Tenant.objects.filter(slug="change-impact-marker-tenant").first()
    if t is None:
        t = Tenant.objects.create(
            name="Change Impact Marker Tenant",
            slug="change-impact-marker-tenant",
        )
    return t.id


def _ws(tenant_id: uuid.UUID) -> str:
    from persistence.tests.factories import make_workspace_id

    return str(make_workspace_id(tenant_id))


def _ccb_json() -> dict:
    return copy.deepcopy(PRESET_SCHEMAS[_PRESET])


def _strip_markers(workflow_json: dict) -> dict:
    data = copy.deepcopy(workflow_json)
    for t in data["transitions"]:
        for flag in (
            "change_impact_gate",
            "change_impact_refresh",
            "change_set_freeze",
        ):
            t.pop(flag, None)
    return data


def _edge(workflow_json: dict, source: str, target: str) -> dict:
    return next(
        t
        for t in workflow_json["transitions"]
        if t["from_state"] == source and t["to_state"] == target
    )


def _make_workspace_def(tenant_id: uuid.UUID, ws: str, workflow_json: dict) -> None:
    WorkflowEngineDefinition.unscoped.create(
        tenant_id=tenant_id,
        workspace_id=ws,
        item_type=_ITEM_TYPE,
        preset=_PRESET,
        workflow_json=workflow_json,
        is_custom=False,
    )


class _Base:
    def setup_method(self) -> None:
        from persistence.tenancy import TenantContext

        self.tenant_id = _tenant_id()
        TenantContext.set_tenant(self.tenant_id)
        self.ws = _ws(self.tenant_id)
        self.store = WorkflowDefinitionStore()
        _make_workspace_def(self.tenant_id, self.ws, _ccb_json())

    def teardown_method(self) -> None:
        from persistence.tenancy import TenantContext

        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# DTO / parser round-trip
# ---------------------------------------------------------------------------


def test_dto_marker_fields_default_false() -> None:
    dto = TransitionDefinitionDTO(
        from_state="a", to_state="b", allowed_roles=("admin",)
    )
    assert dto.change_impact_gate is False
    assert dto.change_impact_refresh is False
    assert dto.change_set_freeze is False


class TestRoundTrip(_Base):
    def test_flags_survive_dict_to_dto_to_json_to_dto(self) -> None:
        record = WorkflowEngineDefinition.objects.get(
            workspace_id=self.ws, item_type=_ITEM_TYPE
        )
        parsed = _dto_from_orm(record)
        gate = parsed.get_transition(*_GATE_EDGE)
        assert gate is not None
        assert gate.change_impact_gate is True
        assert gate.change_set_freeze is True
        assert gate.change_impact_refresh is False

        # JSON -> DTO again: re-serialise the parsed DTO and rebuild a record.
        rebuilt = {
            "states": list(parsed.states),
            "transitions": [
                {
                    "from_state": t.from_state,
                    "to_state": t.to_state,
                    "allowed_roles": list(t.allowed_roles),
                    "requires_change_reason": t.requires_change_reason,
                    "signature_gate": t.signature_gate,
                    "change_impact_gate": t.change_impact_gate,
                    "change_impact_refresh": t.change_impact_refresh,
                    "change_set_freeze": t.change_set_freeze,
                }
                for t in parsed.transitions
            ],
        }
        ws2 = _ws(self.tenant_id)
        _make_workspace_def(self.tenant_id, ws2, rebuilt)
        reparsed = self.store.get_definition(ws2, _ITEM_TYPE)
        assert reparsed.transitions == parsed.transitions

    def test_granular_edit_preserves_the_markers(self) -> None:
        with patch(_GATE, return_value="full"):
            dto = self.store.add_state(self.ws, _ITEM_TYPE, "archived")
        gate = dto.get_transition(*_GATE_EDGE)
        assert gate is not None
        assert gate.change_impact_gate is True
        assert gate.change_set_freeze is True


# ---------------------------------------------------------------------------
# Provisioning defaults
# ---------------------------------------------------------------------------


class TestProvisioningDefaults:
    def test_ccb_preset_has_exactly_one_gate_and_freeze(self) -> None:
        schema = PRESET_SCHEMAS[_PRESET]
        gate_edges = [
            (t["from_state"], t["to_state"])
            for t in schema["transitions"]
            if t.get("change_impact_gate")
        ]
        freeze_edges = [
            (t["from_state"], t["to_state"])
            for t in schema["transitions"]
            if t.get("change_set_freeze")
        ]
        refresh_edges = {
            (t["from_state"], t["to_state"])
            for t in schema["transitions"]
            if t.get("change_impact_refresh")
        }
        assert gate_edges == [_GATE_EDGE]
        assert freeze_edges == [_GATE_EDGE]
        assert refresh_edges == _REFRESH_EDGES

    def test_workspace_provisioning_inherits_the_markers(self) -> None:
        from persistence.tenancy import TenantContext

        tenant_id = _tenant_id()
        TenantContext.set_tenant(tenant_id)
        try:
            ws = _ws(tenant_id)
            dto = WorkflowDefinitionStore().create_workspace_default_workflow(
                ws, _PRESET, _ITEM_TYPE, tenant_id=tenant_id
            )
        finally:
            TenantContext.clear_tenant()

        gate_edges = [
            (t.from_state, t.to_state) for t in dto.transitions if t.change_impact_gate
        ]
        freeze_edges = [
            (t.from_state, t.to_state) for t in dto.transitions if t.change_set_freeze
        ]
        refresh_edges = {
            (t.from_state, t.to_state)
            for t in dto.transitions
            if t.change_impact_refresh
        }
        assert gate_edges == [_GATE_EDGE]
        assert freeze_edges == [_GATE_EDGE]
        assert refresh_edges == _REFRESH_EDGES


# ---------------------------------------------------------------------------
# Write-side invariant (workspace store)
# ---------------------------------------------------------------------------


class TestWorkspaceWriteInvariant(_Base):
    def _graph(self) -> tuple[list[str], list[dict]]:
        schema = _ccb_json()
        return list(schema["states"]), [dict(t) for t in schema["transitions"]]

    def _assert_rejected(self, mutate) -> None:
        states, transitions = self._graph()
        mutate(states, transitions)
        with patch(_GATE, return_value="full"):
            with pytest.raises(WorkflowDefinitionError):
                self.store.validate_and_persist_custom(
                    self.ws, _ITEM_TYPE, states, transitions
                )

    def test_validate_and_persist_rejects_zero_gate(self) -> None:
        def mutate(states, transitions):
            _edge({"transitions": transitions}, *_GATE_EDGE)[
                "change_impact_gate"
            ] = False

        self._assert_rejected(mutate)

    def test_validate_and_persist_rejects_two_gates(self) -> None:
        def mutate(states, transitions):
            _edge({"transitions": transitions}, "submitted", "under_review")[
                "change_impact_gate"
            ] = True

        self._assert_rejected(mutate)

    def test_validate_and_persist_rejects_zero_freeze(self) -> None:
        def mutate(states, transitions):
            _edge({"transitions": transitions}, *_GATE_EDGE)[
                "change_set_freeze"
            ] = False

        self._assert_rejected(mutate)

    def test_validate_and_persist_rejects_two_freezes(self) -> None:
        def mutate(states, transitions):
            _edge({"transitions": transitions}, "submitted", "under_review")[
                "change_set_freeze"
            ] = True

        self._assert_rejected(mutate)

    def test_add_transition_rejects_second_gate(self) -> None:
        with patch(_GATE, return_value="full"):
            with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
                self.store.add_transition(
                    self.ws,
                    _ITEM_TYPE,
                    "draft",
                    "under_review",
                    change_impact_gate=True,
                )

    def test_update_transition_rejects_clearing_the_gate(self) -> None:
        with patch(_GATE, return_value="full"):
            with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
                self.store.update_transition(
                    self.ws, _ITEM_TYPE, *_GATE_EDGE, change_impact_gate=False
                )

    def test_update_transition_rejects_second_freeze(self) -> None:
        with patch(_GATE, return_value="full"):
            with pytest.raises(WorkflowDefinitionError, match="change_set_freeze"):
                self.store.update_transition(
                    self.ws,
                    _ITEM_TYPE,
                    "submitted",
                    "under_review",
                    change_set_freeze=True,
                )

    def test_delete_transition_rejects_removing_the_gate_edge(self) -> None:
        with patch(_GATE, return_value="full"):
            with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
                self.store.delete_transition(self.ws, _ITEM_TYPE, *_GATE_EDGE)


# ---------------------------------------------------------------------------
# Write-side invariant (global-default store)
# ---------------------------------------------------------------------------


class TestGlobalWriteInvariant:
    def setup_method(self) -> None:
        from persistence.tenancy import TenantContext

        self.tenant_id = _tenant_id()
        TenantContext.set_tenant(self.tenant_id)
        GlobalWorkflowDefinition.unscoped.create(
            tenant_id=self.tenant_id,
            item_type=_ITEM_TYPE,
            preset=_PRESET,
            workflow_json=_ccb_json(),
        )
        self.store = GlobalWorkflowDefinitionStore()

    def teardown_method(self) -> None:
        from persistence.tenancy import TenantContext

        TenantContext.clear_tenant()

    def test_add_global_transition_rejects_second_gate(self) -> None:
        with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
            self.store.add_transition(
                self.tenant_id,
                _ITEM_TYPE,
                _PRESET,
                "draft",
                "under_review",
                change_impact_gate=True,
            )

    def test_update_global_transition_rejects_zero_freeze(self) -> None:
        with pytest.raises(WorkflowDefinitionError, match="change_set_freeze"):
            self.store.update_transition(
                self.tenant_id,
                _ITEM_TYPE,
                _PRESET,
                *_GATE_EDGE,
                change_set_freeze=False,
            )

    def test_delete_global_transition_rejects_removing_the_gate_edge(self) -> None:
        with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
            self.store.delete_transition(
                self.tenant_id, _ITEM_TYPE, _PRESET, *_GATE_EDGE
            )


# ---------------------------------------------------------------------------
# Read-side fail-closed
# ---------------------------------------------------------------------------


class TestReadFailClosed(_Base):
    def test_zero_markers_raises(self) -> None:
        ws = _ws(self.tenant_id)
        _make_workspace_def(self.tenant_id, ws, _strip_markers(_ccb_json()))
        with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
            self.store.get_definition(ws, _ITEM_TYPE)

    def test_two_gate_markers_raises(self) -> None:
        data = _ccb_json()
        _edge(data, "submitted", "under_review")["change_impact_gate"] = True
        ws = _ws(self.tenant_id)
        _make_workspace_def(self.tenant_id, ws, data)
        with pytest.raises(WorkflowDefinitionError, match="change_impact_gate"):
            self.store.get_definition(ws, _ITEM_TYPE)

    def test_non_change_request_definition_is_unaffected(self) -> None:
        ws = _ws(self.tenant_id)
        WorkflowEngineDefinition.unscoped.create(
            tenant_id=self.tenant_id,
            workspace_id=ws,
            item_type="Requirement",
            preset="extended",
            workflow_json=PRESET_SCHEMAS["extended"],
            is_custom=False,
        )
        dto = self.store.get_definition(ws, "Requirement")
        assert dto.transitions
        assert all(not t.change_impact_gate for t in dto.transitions)
        assert all(not t.change_set_freeze for t in dto.transitions)


def test_helper_ignores_a_definition_without_transitions() -> None:
    # The editor's empty/partial graph (initialize + add_state) is not gated.
    validate_change_impact_markers(_ITEM_TYPE, [])


def test_helper_accepts_refresh_without_gate_flag() -> None:
    validate_change_impact_markers(
        _ITEM_TYPE,
        [
            {"from_state": "a", "to_state": "b", "change_impact_gate": True,
             "change_set_freeze": True},
            {"from_state": "b", "to_state": "c", "change_impact_refresh": True},
        ],
    )


# ---------------------------------------------------------------------------
# 0028 backfill migration
# ---------------------------------------------------------------------------

_MIGRATION = "workflow.migrations.0028_backfill_change_impact_markers"


def _migration_module():
    return importlib.import_module(_MIGRATION)


class TestBackfillMigration:
    def _seed(self) -> tuple[str, str]:
        """Create one pre-migration ChangeRequest + one untouched definition."""
        tenant_id = _tenant_id()
        from persistence.tenancy import TenantContext

        TenantContext.set_tenant(tenant_id)
        try:
            cr_ws = _ws(tenant_id)
            other_ws = _ws(tenant_id)
            _make_workspace_def(tenant_id, cr_ws, _strip_markers(_ccb_json()))
            WorkflowEngineDefinition.unscoped.create(
                tenant_id=tenant_id,
                workspace_id=other_ws,
                item_type="Requirement",
                preset="extended",
                workflow_json=PRESET_SCHEMAS["extended"],
                is_custom=False,
            )
            GlobalWorkflowDefinition.unscoped.create(
                tenant_id=tenant_id,
                item_type=_ITEM_TYPE,
                preset=_PRESET,
                workflow_json=_strip_markers(_ccb_json()),
            )
        finally:
            TenantContext.clear_tenant()
        return cr_ws, other_ws

    def _read(self, ws: str) -> dict:
        return WorkflowEngineDefinition.unscoped.get(
            workspace_id=ws, item_type=_ITEM_TYPE
        ).workflow_json

    def test_forward_marks_the_expected_edges(self) -> None:
        cr_ws, _ = self._seed()
        module = _migration_module()
        module.forwards(django_apps, None)

        data = self._read(cr_ws)
        gate = _edge(data, *_GATE_EDGE)
        assert gate["change_impact_gate"] is True
        assert gate["change_set_freeze"] is True
        for edge in _REFRESH_EDGES:
            assert _edge(data, *edge)["change_impact_refresh"] is True
        # No other edge is marked.
        assert [
            (t["from_state"], t["to_state"])
            for t in data["transitions"]
            if t.get("change_impact_gate")
        ] == [_GATE_EDGE]

        global_row = GlobalWorkflowDefinition.unscoped.get(
            item_type=_ITEM_TYPE, preset=_PRESET
        )
        g_gate = _edge(global_row.workflow_json, *_GATE_EDGE)
        assert g_gate["change_impact_gate"] is True
        assert g_gate["change_set_freeze"] is True

    def test_forward_is_idempotent(self) -> None:
        cr_ws, _ = self._seed()
        module = _migration_module()
        module.forwards(django_apps, None)
        first = self._read(cr_ws)
        module.forwards(django_apps, None)
        assert self._read(cr_ws) == first

    def test_reverse_clears_the_flags(self) -> None:
        cr_ws, _ = self._seed()
        module = _migration_module()
        module.forwards(django_apps, None)
        module.backwards(django_apps, None)

        data = self._read(cr_ws)
        for t in data["transitions"]:
            assert not t.get("change_impact_gate", False)
            assert not t.get("change_impact_refresh", False)
            assert not t.get("change_set_freeze", False)

    def test_non_change_request_definition_untouched(self) -> None:
        _, other_ws = self._seed()
        before = WorkflowEngineDefinition.unscoped.get(
            workspace_id=other_ws, item_type="Requirement"
        ).workflow_json
        module = _migration_module()
        module.forwards(django_apps, None)
        after = WorkflowEngineDefinition.unscoped.get(
            workspace_id=other_ws, item_type="Requirement"
        ).workflow_json
        assert after == before


# ---------------------------------------------------------------------------
# Generic-preset provisioning
# ---------------------------------------------------------------------------


class TestGenericPresetInjection:
    """A ChangeRequest provisioned from a generic preset gets the defaults.

    ``create_default_workflow(..., item_type="ChangeRequest", preset="extended")``
    is a legitimate configuration: the invariant is item-type-bound, not
    preset-bound, so the resolved graph must carry the markers whatever preset
    it came from.
    """

    @staticmethod
    def _extended_graph() -> dict:
        return copy.deepcopy(PRESET_SCHEMAS["extended"])

    @staticmethod
    def _marked_edges(workflow_json: dict, flag: str) -> list[tuple[str, str]]:
        return [
            (t["from_state"], t["to_state"])
            for t in workflow_json["transitions"]
            if t.get(flag)
        ]

    def test_extended_graph_gets_gate_freeze_and_refresh(self) -> None:
        marked = inject_default_change_impact_markers(
            _ITEM_TYPE, self._extended_graph()
        )

        assert self._marked_edges(marked, "change_impact_gate") == [
            ("draft", "in_review")
        ]
        assert self._marked_edges(marked, "change_set_freeze") == [
            ("draft", "in_review")
        ]
        assert set(self._marked_edges(marked, "change_impact_refresh")) == {
            ("in_review", "approved"),
            ("approved", "implemented"),
        }
        # The injected graph satisfies the same invariant the validator owns.
        validate_change_impact_markers(_ITEM_TYPE, marked["transitions"])

    def test_already_marked_graph_is_returned_unchanged(self) -> None:
        ccb = _ccb_json()
        assert inject_default_change_impact_markers(_ITEM_TYPE, ccb) == ccb

    def test_other_item_types_are_untouched(self) -> None:
        graph = self._extended_graph()
        assert inject_default_change_impact_markers("Requirement", graph) == graph

    def test_input_is_never_mutated(self) -> None:
        graph = self._extended_graph()
        before = copy.deepcopy(graph)
        inject_default_change_impact_markers(_ITEM_TYPE, graph)
        assert graph == before
