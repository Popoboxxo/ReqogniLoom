"""Epic #934 WS1 — MCP tool group for ICD (``icd.*``).

Drives the real ``ToolRegistry.dispatch_request`` stack (API-key auth -> RBAC ->
workspace gate -> tool group -> ``icd.services``) against a real DB, covering:

* ``icd.create`` / ``icd.read`` round-trip incl. ``custom_fields``
  (REQ-L2-AS-037 — the extended map lives on the backing Artifact);
* ``icd.update`` merge semantics for the extended map;
* ``icd.query`` listing;
* the shared attribute-definition gate rejecting an out-of-rule extended value;
* RBAC parity: a Viewer may read but not write.

The fixtures come from ``mcp_server.tests.conftest`` (real Tenant/Workspace/
UserRole/ApiKey wiring), so no collaborator is mocked.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import pytest
from django.core.management import call_command

from attribute_definitions.global_definition_store import GlobalAttributeDefinitionStore
from attribute_definitions.schema import PRESETS, stored_attributes
from mcp_server.protocol_handler import ProtocolHandler
from mcp_server.tool_registry import ToolRegistry

pytestmark = pytest.mark.django_db


def _dispatch(tool_name: str, params: dict[str, Any], api_key: str):
    """Run one dispatch through a fully real (unmocked) ToolRegistry."""
    return ToolRegistry().dispatch_request(
        tool_name=tool_name, params=params, api_key=api_key
    )


def _dispatch_jsonrpc(
    method: str, params: dict[str, Any], api_key: str
) -> dict[str, Any]:
    """Dispatch a *direct* method through the real ProtocolHandler chain.

    Deliberately not the ``tools/call`` surface: tool failures there arrive as
    a successful JSON-RPC response with ``isError`` (REQ-086 / F8.2), which
    hides the numeric code. Direct-method dispatch keeps the legacy
    JSON-RPC-error contract, so the frame carries the code produced by the
    production seam (``ProtocolHandler -> ToolRegistry -> execute_tool ->
    map_tool_exception``) — the only shape that proves the mapping ran rather
    than being handed a pre-wrapped ToolResult.
    """
    handler = ProtocolHandler(tool_registry=ToolRegistry())
    body = json.dumps(
        {"jsonrpc": "2.0", "method": method, "id": 2313, "params": params}
    ).encode()
    return handler.handle_http_request(
        body=body, headers={"HTTP_AUTHORIZATION": f"Bearer {api_key}"}
    )


def _create_architecture_pair(workspace_id: str, api_key: str) -> tuple[str, str]:
    """Create two ArchitectureElements (root + child) for use as ICD endpoints."""
    root = _dispatch(
        "architecture.create",
        {
            "workspace_id": workspace_id,
            "title": "icd-root",
            "element_type": "block",
        },
        api_key,
    )
    assert root.success is True, root.message
    root_id = root.data["architecture_element"]["id"]

    child = _dispatch(
        "architecture.create",
        {
            "workspace_id": workspace_id,
            "title": "icd-child",
            "element_type": "block",
            "parent_id": root_id,
        },
        api_key,
    )
    assert child.success is True, child.message
    return root_id, child.data["architecture_element"]["id"]


def _create_icd(
    workspace_id: str,
    api_key: str,
    *,
    custom_fields: dict[str, Any] | None = None,
):
    source_id, target_id = _create_architecture_pair(workspace_id, api_key)
    params: dict[str, Any] = {
        "workspace_id": workspace_id,
        "name": "contract-matrix-icd",
        "source_element_id": source_id,
        "target_element_id": target_id,
    }
    if custom_fields is not None:
        params["custom_fields"] = custom_fields
    return _dispatch("icd.create", params, api_key)


def _inject_icd_probe(tenant_id: Any) -> None:
    """Add a validated ``ws0_probe`` extended attribute to every Icd definition.

    Mirrors ``test_transport_contract_matrix._inject_probe_attribute`` for the
    single item type this suite exercises, so an out-of-rule value has a rule to
    violate.
    """
    store = GlobalAttributeDefinitionStore()
    probe = {
        "name": "ws0_probe",
        "kind": "extended",
        "type": "text",
        "label": {"de": "WS1 Vertragsprobe", "en": "WS1 contract probe"},
        "validation": {"length": 64},
        "order": 9999,
    }
    for preset in PRESETS:
        row = store.get(tenant_id, "Icd", preset)
        assert row is not None, f"bootstrap produced no Icd/{preset} definition"
        attributes = stored_attributes(row.definition_json)
        if any(a["name"] == "ws0_probe" for a in attributes):
            continue
        attributes.append(dict(probe))
        store.update(tenant_id, "Icd", preset, attributes)


def test_icd_create_and_read_round_trip_custom_fields(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    created = _create_icd(
        str(e2e_workspace.id),
        e2e_api_key_member,
        custom_fields={"ws0_probe": "probe-value"},
    )
    assert created.success is True, created.message
    icd_id = created.data["icd"]["id"]
    assert created.data["icd"]["custom_fields"] == {"ws0_probe": "probe-value"}

    read = _dispatch("icd.read", {"id": icd_id}, e2e_api_key_member)
    assert read.success is True, read.message
    assert read.data["icd"]["custom_fields"] == {"ws0_probe": "probe-value"}
    assert read.data["icd"]["workspace_id"] == str(e2e_workspace.id)


def test_icd_update_replaces_custom_fields_and_round_trips(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    created = _create_icd(
        str(e2e_workspace.id),
        e2e_api_key_member,
        custom_fields={"ws0_probe": "before"},
    )
    assert created.success is True, created.message
    icd_id = created.data["icd"]["id"]

    updated = _dispatch(
        "icd.update",
        {
            "id": icd_id,
            "semantic_description": "updated contract",
            "custom_fields": {"ws0_probe": "after"},
        },
        e2e_api_key_member,
    )
    assert updated.success is True, updated.message
    assert updated.data["icd"]["custom_fields"] == {"ws0_probe": "after"}

    read = _dispatch("icd.read", {"id": icd_id}, e2e_api_key_member)
    assert read.success is True, read.message
    assert read.data["icd"]["custom_fields"] == {"ws0_probe": "after"}
    assert read.data["icd"]["semantic_description"] == "updated contract"


def test_icd_update_with_priority_succeeds_and_persists(
    e2e_tenant, e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#1986: priority is an Artifact system field, never an IcdUpdateDTO kwarg."""
    call_command("bootstrap_attribute_definitions", tenant=str(e2e_tenant.id))
    created = _create_icd(str(e2e_workspace.id), e2e_api_key_member)
    assert created.success is True, created.message
    icd_id = created.data["icd"]["id"]

    updated = _dispatch(
        "icd.update", {"id": icd_id, "priority": "high"}, e2e_api_key_member
    )
    assert updated.success is True, updated.message
    assert updated.data["icd"]["priority"] == "high"

    read = _dispatch("icd.read", {"id": icd_id}, e2e_api_key_member)
    assert read.success is True, read.message
    assert read.data["icd"]["priority"] == "high"


def test_icd_create_with_ancestor_target_is_a_validation_error(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#1986: a child -> ancestor 'decomposes' pair must not be INTERNAL_ERROR."""
    root_id, child_id = _create_architecture_pair(
        str(e2e_workspace.id), e2e_api_key_member
    )
    forward = _dispatch(
        "icd.create",
        {
            "workspace_id": str(e2e_workspace.id),
            "name": "forward-icd",
            "source_element_id": root_id,
            "target_element_id": child_id,
        },
        e2e_api_key_member,
    )
    assert forward.success is True, forward.message

    reverse = _dispatch(
        "icd.create",
        {
            "workspace_id": str(e2e_workspace.id),
            "name": "reverse-icd",
            "source_element_id": child_id,
            "target_element_id": root_id,
        },
        e2e_api_key_member,
    )
    assert reverse.success is False
    assert reverse.error_code == "VALIDATION_ERROR"
    assert "cycle" in reverse.message.lower() or "ancestor" in reverse.message.lower()


def test_icd_query_lists_workspace_icds(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    created = _create_icd(str(e2e_workspace.id), e2e_api_key_member)
    assert created.success is True, created.message

    listed = _dispatch(
        "icd.query", {"workspace_id": str(e2e_workspace.id)}, e2e_api_key_member
    )
    assert listed.success is True, listed.message
    ids = {row["id"] for row in listed.data["icds"]}
    assert created.data["icd"]["id"] in ids
    assert listed.data["count"] == len(listed.data["icds"])


def test_icd_create_rejects_out_of_rule_extended_value(
    e2e_tenant, e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    call_command("bootstrap_attribute_definitions", tenant=str(e2e_tenant.id))
    _inject_icd_probe(e2e_tenant.id)

    rejected = _create_icd(
        str(e2e_workspace.id),
        e2e_api_key_member,
        custom_fields={"ws0_probe": "x" * 200},
    )
    assert rejected.success is False
    assert rejected.error_code == "VALIDATION_ERROR"


def test_icd_free_text_interface_type_is_accepted_on_create_and_update(
    e2e_tenant, e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#2438: ``interface_type`` is free text (128), not the legacy enum.

    The definition is bootstrapped on purpose: its ``interface_type`` entry was
    derived from the model's ``IcdType`` choices, which is exactly why MCP
    rejected ``"CAN, LIN, FlexRay"`` while REST accepted it.
    """
    call_command("bootstrap_attribute_definitions", tenant=str(e2e_tenant.id))
    source_id, target_id = _create_architecture_pair(
        str(e2e_workspace.id), e2e_api_key_member
    )

    created = _dispatch(
        "icd.create",
        {
            "workspace_id": str(e2e_workspace.id),
            "name": "free-text-icd",
            "source_element_id": source_id,
            "target_element_id": target_id,
            "interface_type": "CAN, LIN, FlexRay",
        },
        e2e_api_key_member,
    )
    assert created.success is True, created.message
    icd_id = created.data["icd"]["id"]
    assert created.data["icd"]["interface_type"] == "CAN, LIN, FlexRay"

    updated = _dispatch(
        "icd.update",
        {"id": icd_id, "interface_type": "KNX-Bus (TP), Schaltausgänge 230 V"},
        e2e_api_key_member,
    )
    assert updated.success is True, updated.message
    assert (
        updated.data["icd"]["interface_type"]
        == "KNX-Bus (TP), Schaltausgänge 230 V"
    )


def test_icd_read_allowed_and_write_denied_for_viewer(
    e2e_workspace,
    e2e_userrole_member,
    e2e_userrole_viewer,
    e2e_api_key_member,
    e2e_api_key_viewer,
) -> None:
    created = _create_icd(str(e2e_workspace.id), e2e_api_key_member)
    assert created.success is True, created.message
    icd_id = created.data["icd"]["id"]

    read = _dispatch("icd.read", {"id": icd_id}, e2e_api_key_viewer)
    assert read.success is True, read.message

    denied = _dispatch(
        "icd.update",
        {"id": icd_id, "semantic_description": "viewer write attempt"},
        e2e_api_key_viewer,
    )
    assert denied.success is False
    assert denied.error_code == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# #2313: duplicate element pair is CONFLICT (-32011), not INTERNAL_ERROR
# ---------------------------------------------------------------------------


def test_icd_create_duplicate_pair_maps_to_conflict(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#2313: a second ICD for the same pair yields -32011, never -32603.

    Exercises the pre-check raise site (``icd_manager.create_icd`` -> duplicate
    lookup). ``IcdConflictError`` is neither a ``ValueError`` nor a
    ``ValidationError``, so it escapes the handler's local except-list and
    reaches the central ``map_tool_exception`` seam — exactly the path the
    worktree fix repairs.
    """
    source_id, target_id = _create_architecture_pair(
        str(e2e_workspace.id), e2e_api_key_member
    )
    params = {
        "workspace_id": str(e2e_workspace.id),
        "name": "duplicate-pair-icd",
        "source_element_id": source_id,
        "target_element_id": target_id,
    }
    first = _dispatch("icd.create", params, e2e_api_key_member)
    assert first.success is True, first.message

    response = _dispatch_jsonrpc(
        "icd.create", {**params, "name": "duplicate-pair-icd-again"}, e2e_api_key_member
    )
    assert "result" not in response
    assert response["error"]["code"] == -32011
    assert response["error"]["code"] != -32603


def test_icd_create_unknown_element_does_not_become_conflict(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#2313 negative control: an unknown endpoint is still -32602.

    Proves the new branch was not widened into the validation path: only
    ``IcdConflictError`` maps to CONFLICT, while a missing ArchitectureElement
    keeps its existing VALIDATION_ERROR answer.
    """
    source_id, _ = _create_architecture_pair(
        str(e2e_workspace.id), e2e_api_key_member
    )
    response = _dispatch_jsonrpc(
        "icd.create",
        {
            "workspace_id": str(e2e_workspace.id),
            "name": "unknown-target-icd",
            "source_element_id": source_id,
            "target_element_id": str(uuid4()),
        },
        e2e_api_key_member,
    )
    assert "result" not in response
    assert response["error"]["code"] == -32602
    assert response["error"]["code"] != -32011


def test_icd_read_unknown_id_stays_not_found(
    e2e_workspace, e2e_userrole_member, e2e_api_key_member
) -> None:
    """#2313 negative control: an unknown ICD id is still -32004 / NOT_FOUND."""
    response = _dispatch_jsonrpc(
        "icd.read", {"id": str(uuid4())}, e2e_api_key_member
    )
    assert "result" not in response
    assert response["error"]["code"] == -32004
    assert response["error"]["code"] != -32011
