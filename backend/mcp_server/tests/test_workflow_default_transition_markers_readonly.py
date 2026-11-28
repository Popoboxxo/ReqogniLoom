"""MCP ``workflow_default`` — the three transition markers are REST-only writes.

``change_impact_gate``, ``change_impact_refresh`` and ``change_set_freeze`` are
part of the transition's *stored* rule metadata, so they must be visible on the
MCP **read** payload (``workflow_default.get`` / the graph the REST view renders
from the same helper). They are deliberately **not** writable over MCP: the REST
serializers (``rest_api/global_default_views.py``) declare them, the MCP
transition tools do not, and the handlers never read them out of ``params``.

Pinned here:

1. the read graph carries all three markers per transition;
2. neither ``workflow_default.add_transition`` nor
   ``workflow_default.update_transition`` declares them in its published
   ``inputSchema`` (nor in ``required``) — the transport contract;
3. dispatching either write tool with the markers in ``params`` does not store
   them (the value is inert, not applied).
"""
from __future__ import annotations

from typing import Any

import pytest

from mcp_server.tool_registry import ToolRegistry

pytestmark = pytest.mark.django_db

#: Markers that exist only on the REST write path.
MARKERS = ("change_impact_gate", "change_impact_refresh", "change_set_freeze")

_ITEM_TYPE = "Document"
_PRESET = "ccb_approval"

_WRITE_TOOLS = (
    "workflow_default.add_transition",
    "workflow_default.update_transition",
)


def _dispatch(tool: str, params: dict[str, Any], api_key: str):
    return ToolRegistry().dispatch_request(tool_name=tool, params=params, api_key=api_key)


def _call(tool: str, params: dict[str, Any], api_key: str) -> dict[str, Any]:
    result = _dispatch(tool, params, api_key)
    assert result.success, f"{tool} failed: {result.error_code}: {result.message}"
    return result.data["workflow_default"]


def _base() -> dict[str, Any]:
    return {"item_type": _ITEM_TYPE, "preset": _PRESET}


def _as_params(value: bool) -> dict[str, Any]:
    """The three markers as write parameters (they must be ignored)."""
    return {marker: value for marker in MARKERS}


def _seeded_states(api_key: str) -> None:
    """Initialize the pair and create the two states ``draft`` and ``review``."""
    _call("workflow_default.initialize", _base(), api_key)
    _call("workflow_default.add_state", {**_base(), "name": "draft"}, api_key)
    _call("workflow_default.add_state", {**_base(), "name": "review"}, api_key)


def _seeded_graph(api_key: str) -> dict[str, Any]:
    """Initialize the pair and create one ``draft -> review`` edge."""
    _seeded_states(api_key)
    return _call(
        "workflow_default.add_transition",
        {**_base(), "from_state": "draft", "to_state": "review"},
        api_key,
    )


def test_the_read_graph_carries_every_transition_marker(
    e2e_api_key_admin: str, e2e_userrole_admin
) -> None:
    api_key = e2e_api_key_admin
    _seeded_graph(api_key)

    graph = _call("workflow_default.get", _base(), api_key)
    assert len(graph["transitions"]) == 1
    transition = graph["transitions"][0]
    for marker in MARKERS:
        assert transition[marker] is False, (
            f"workflow_default.get must expose {marker!r} on every transition"
        )


@pytest.mark.parametrize("tool", _WRITE_TOOLS)
def test_the_transition_write_schemas_do_not_declare_the_markers(tool: str) -> None:
    from mcp_server.management.commands.export_tool_manifest import build_manifest

    published = {row["name"]: row for row in build_manifest()["tools"]}[tool]
    input_schema = published.get("inputSchema") or {}
    properties = input_schema.get("properties") or {}
    for marker in MARKERS:
        assert marker not in properties, (
            f"{tool} must not accept {marker!r} — it is a REST-only write"
        )
    assert not (set(input_schema.get("required") or []) & set(MARKERS))


@pytest.mark.parametrize("tool", _WRITE_TOOLS)
def test_the_transition_write_tools_never_store_the_markers(
    tool: str, e2e_api_key_admin: str, e2e_userrole_admin
) -> None:
    """A marker in ``params`` is inert: it is either refused or dropped.

    Unknown parameters are tolerated by the dispatcher as a whole (the strict
    :func:`mcp_server.tools.base.reject_unknown_params` guard is opt-in), so
    today the call succeeds and the value never reaches the store. Should the
    group adopt strict validation later, the call must fail as
    ``VALIDATION_ERROR`` instead — either way the stored flags stay False.
    """
    api_key = e2e_api_key_admin
    _seeded_states(api_key)
    edge = {"from_state": "draft", "to_state": "review"}
    if tool == "workflow_default.update_transition":
        _call("workflow_default.add_transition", {**_base(), **edge}, api_key)

    result = _dispatch(tool, {**_base(), **edge, **_as_params(True)}, api_key)
    if not result.success:
        assert result.error_code == "VALIDATION_ERROR", result.message

    graph = _call("workflow_default.get", _base(), api_key)
    transitions = graph["transitions"]
    if tool == "workflow_default.update_transition" or result.success:
        assert len(transitions) == 1
    for transition in transitions:
        for marker in MARKERS:
            assert transition[marker] is False, (
                f"{tool} must not write {marker!r}; it is REST-only"
            )
