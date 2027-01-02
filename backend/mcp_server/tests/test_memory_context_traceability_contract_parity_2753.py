"""MCP contract parity for memory/context/traceability (#2753).

Structural parity check: the discovery contract exposed by ``memory.overview``
must cover the memory/context/traceability tools and declare required/one_of/
aliases/modes consistently with published schemas. This complements #2731's
handler-level alias tests with a reusable schema/contract parity guard.
"""
from __future__ import annotations

from mcp_server.tools.admin import AdminToolGroup
from mcp_server.tools.cross_cutting_schemas import _TOOL_SCHEMAS as CROSS_SCHEMAS
from mcp_server.tools.memory import MEMORY_CONTEXT_TOOL_CONTRACTS, MemoryToolGroup

MEMORY_TOOLS = {
    "memory.ask",
    "memory.query",
    "memory.digest",
    "memory.session_summaries",
    "memory.projection",
    "memory.overview",
}
CONTEXT_TOOLS = {"context.query", "context.related", "context.change_impact"}
TRACEABILITY_TOOLS = {"traceability.query"}
EXTRA_CONTRACT_TOOLS = {"workspace.context_graph_settings"}


def _all_schemas() -> dict[str, dict]:
    schemas = {tool["name"]: tool for tool in MemoryToolGroup().get_tool_schemas()}
    schemas.update({schema["name"]: schema for schema in CROSS_SCHEMAS})
    for schema in AdminToolGroup._TOOL_SCHEMAS:
        schemas.setdefault(schema["name"], schema)
    return schemas


def test_tool_contracts_cover_memory_context_traceability():
    names = set(MEMORY_CONTEXT_TOOL_CONTRACTS)
    assert MEMORY_TOOLS <= names
    assert CONTEXT_TOOLS <= names
    assert TRACEABILITY_TOOLS <= names
    assert EXTRA_CONTRACT_TOOLS <= names


def test_tool_contract_entries_have_required_shape():
    for name, contract in MEMORY_CONTEXT_TOOL_CONTRACTS.items():
        assert isinstance(name, str) and name
        assert isinstance(contract.get("required"), list)
        assert isinstance(contract.get("required_one_of"), list)
        assert isinstance(contract.get("aliases"), dict)
        assert isinstance(contract.get("modes"), list)
        assert contract["modes"], f"{name} must document supported modes"
        assert isinstance(contract.get("notes"), str) and contract["notes"]
        # Aliases must be declared as canonical -> [alias,...]
        for canonical, aliases in contract["aliases"].items():
            assert isinstance(canonical, str)
            assert isinstance(aliases, list)
            assert aliases
            assert all(isinstance(alias, str) and alias for alias in aliases)


def test_declared_aliases_and_required_one_of_are_in_schema_properties():
    schemas = _all_schemas()
    for name, contract in MEMORY_CONTEXT_TOOL_CONTRACTS.items():
        assert name in schemas, f"contract names unknown tool {name}"
        schema = schemas[name]["inputSchema"]
        props = schema.get("properties", {})
        for canonical, aliases in contract["aliases"].items():
            assert canonical in props, f"{name}: canonical {canonical} missing from schema"
            for alias in aliases:
                assert alias in props, f"{name}: alias {alias} missing from schema"
        for group in contract["required_one_of"]:
            assert isinstance(group, list) and group
            for key in group:
                assert key in props, f"{name}: required_one_of key {key} missing from schema"


def test_overview_schema_advertises_tool_contracts_discovery():
    schemas = _all_schemas()
    overview = schemas["memory.overview"]
    assert "tool_contracts" in overview["description"]
    # Discovery contract itself is served by memory.overview handler (pinned by #2731 test).
    assert MEMORY_CONTEXT_TOOL_CONTRACTS["memory.overview"]["modes"] == ["System-Admin"]


def test_traceability_and_context_contracts_have_no_phantom_modes():
    # Contract names only documented modes; no unsupported transport mode is advertised.
    for name in TRACEABILITY_TOOLS | CONTEXT_TOOLS:
        contract = MEMORY_CONTEXT_TOOL_CONTRACTS[name]
        assert all(isinstance(mode, str) and mode for mode in contract["modes"])
        # No "mode" field invented in contract; modes are descriptive strings.
        assert "mode_values" not in contract
