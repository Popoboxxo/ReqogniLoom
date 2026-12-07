"""Wave-2 REST⇄MCP write parity (#2233).

Twenty-two write capabilities that REST published had no agent-reachable MCP
tool (or, for ``document.projection_status``, were smuggled through a
READ-classified tool). This module pins the three halves that keep them honest:

* **Surface** — every new name is live in the registry, classified write, and
  appears in ``TOOL_REST_TWINS`` (so the write ratchet can claim it);
* **Scoping** — every id-addressed write declares its ``_TOOL_TARGETS`` entry,
  every tenant-wide one is justified in ``TENANT_SCOPED_WRITE_TOOLS``;
* **Fence** — a caller with a role only in its own workspace is refused for a
  foreign target, and the tool handler never runs (the service can therefore
  never have been called).

The fence tests patch ``resolve_owning_workspace_id`` so the dispatcher resolves
a foreign workspace for the named id; no fixture rows are needed and the
assertion is exactly the one that matters: the handler is unreachable.
"""
from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import pytest

from mcp_server.management.commands.export_tool_manifest import build_manifest
from mcp_server.tests.entity_surface_matrix import TOOL_REST_TWINS
from mcp_server.tool_registry import ToolRegistry, _READ_ONLY_TOOL_NAMES
from mcp_server.workspace_scope import (
    TENANT_SCOPED_WRITE_TOOLS,
    _TOOL_TARGETS,
)

pytestmark = pytest.mark.django_db

#: tool -> (module, class, handler method, params, expected target entry).
ID_TARGETED: dict[str, tuple[str, str, str, dict[str, Any], tuple[str, str]]] = {
    "adr.supersede": (
        "mcp_server.tools.generic",
        "GenericCrudToolGroup",
        "_handle_supersede",
        {"id": str(uuid.uuid4()), "superseded_by_id": str(uuid.uuid4())},
        ("id", "adr"),
    ),
    "architecture.release": (
        "mcp_server.tools.architecture",
        "ArchitectureToolGroup",
        "_handle_release",
        {"element_id": str(uuid.uuid4()), "change_reason": "release"},
        ("element_id", "architecture"),
    ),
    "artifact.delete": (
        "mcp_server.tools.artifact_lifecycle",
        "ArtifactLifecycleHandlers",
        "_handle_artifact_delete",
        {"artifact_id": str(uuid.uuid4())},
        ("artifact_id", "artifact"),
    ),
    "artifact.update": (
        "mcp_server.tools.artifact_lifecycle",
        "ArtifactLifecycleHandlers",
        "_handle_artifact_update",
        {"artifact_id": str(uuid.uuid4()), "custom_fields": {}},
        ("artifact_id", "artifact"),
    ),
    "comment.delete": (
        "mcp_server.tools.comment",
        "CommentToolGroup",
        "_handle_delete",
        {"id": str(uuid.uuid4())},
        ("id", "comment"),
    ),
    "diagram.canvas_strokes": (
        "mcp_server.tools.diagram",
        "DiagramToolGroup",
        "_handle_canvas_strokes",
        {"id": str(uuid.uuid4()), "strokes": []},
        ("id", "diagram"),
    ),
    "document.confirm_projection": (
        "mcp_server.tools.document",
        "DocumentToolGroup",
        "_handle_confirm_projection",
        {"id": str(uuid.uuid4()), "sha256": "a" * 64},
        ("id", "document"),
    ),
    "icd.outdate": (
        "mcp_server.tools.icd",
        "IcdToolGroup",
        "_handle_outdate",
        {"id": str(uuid.uuid4())},
        ("id", "icd"),
    ),
    "icd.parameter_create": (
        "mcp_server.tools.icd",
        "IcdToolGroup",
        "_handle_parameter_create",
        {"id": str(uuid.uuid4()), "name": "p"},
        ("id", "icd"),
    ),
    "icd.parameter_delete": (
        "mcp_server.tools.icd",
        "IcdToolGroup",
        "_handle_parameter_delete",
        {"id": str(uuid.uuid4()), "parameter_id": str(uuid.uuid4())},
        ("id", "icd"),
    ),
    "icd.parameter_update": (
        "mcp_server.tools.icd",
        "IcdToolGroup",
        "_handle_parameter_update",
        {"id": str(uuid.uuid4()), "parameter_id": str(uuid.uuid4()), "unit": "V"},
        ("id", "icd"),
    ),
    "icd.reactivate": (
        "mcp_server.tools.icd",
        "IcdToolGroup",
        "_handle_reactivate",
        {"id": str(uuid.uuid4())},
        ("id", "icd"),
    ),
    "milestone.delete": (
        "mcp_server.tools.milestones",
        "MilestoneToolGroup",
        "_handle_delete",
        {"id": str(uuid.uuid4())},
        ("id", "milestone"),
    ),
    "requirement.release": (
        "mcp_server.tools.requirements",
        "RequirementsToolGroup",
        "_handle_release",
        {"requirement_id": str(uuid.uuid4()), "change_reason": "release"},
        ("requirement_id", "requirement"),
    ),
    "test.run_update": (
        "mcp_server.tools.tests",
        "McpTestToolGroup",
        "_handle_run_update",
        {"run_id": str(uuid.uuid4()), "name": "renamed"},
        ("run_id", "test_run"),
    ),
    "traceability.delete_link": (
        "mcp_server.tools.cross_cutting",
        "CrossCuttingToolGroup",
        "_handle_traceability_delete_link",
        {"id": str(uuid.uuid4())},
        ("id", "trace_link"),
    ),
}

#: Writes with no workspace object at all (service/Policy decides the scope).
TENANT_SCOPED: dict[str, set[str]] = {
    "memory.entry_update": {"memory.entry_update"},
    "prompt_template.delete": {"prompt_template.delete"},
    "prompt_template.reset": {"prompt_template.reset"},
    "prompt_template.slot_delete": {"prompt_template.slot_delete"},
}

#: Everything this wave adds, one place so the counts are explicit.
NEW_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "adr.supersede",
        "architecture.release",
        "artifact.create",
        "artifact.delete",
        "artifact.update",
        "comment.delete",
        "diagram.canvas_strokes",
        "document.confirm_projection",
        "icd.outdate",
        "icd.parameter_create",
        "icd.parameter_delete",
        "icd.parameter_update",
        "icd.reactivate",
        "memory.entry_update",
        "milestone.delete",
        "prompt_template.delete",
        "prompt_template.reset",
        "prompt_template.slot_delete",
        "requirement.release",
        "test.run_update",
        "traceability.bulk_create_link",
        "traceability.delete_link",
    }
)


@pytest.fixture(autouse=True)
def _roles(e2e_userrole_admin, e2e_userrole_member, e2e_userrole_viewer):
    return None


def _live() -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in build_manifest()["tools"]}


# ---------------------------------------------------------------------------
# Surface
# ---------------------------------------------------------------------------


def test_every_new_tool_is_live_and_write_classified() -> None:
    live = _live()
    missing = sorted(NEW_WRITE_TOOLS - set(live))
    assert not missing, f"new wave-2 tools are not published: {missing}"
    not_write = sorted(
        name for name in NEW_WRITE_TOOLS if not live[name]["is_write"]
    )
    assert not not_write, f"new wave-2 tools must be writes: {not_write}"
    assert not (NEW_WRITE_TOOLS & _READ_ONLY_TOOL_NAMES)


def test_every_new_tool_has_a_rest_twin() -> None:
    missing = sorted(
        name
        for name in NEW_WRITE_TOOLS
        if not TOOL_REST_TWINS.get(name)
    )
    assert not missing, (
        f"tools without a TOOL_REST_TWINS entry: {missing} — the write ratchet "
        "cannot claim their route"
    )


def test_no_projection_tool_is_read_and_write_at_once() -> None:
    """The #2233 finding: a read tool must not mutate.

    ``document.projection_status`` was read-classified but called
    ``service.confirm`` whenever a ``confirm`` argument was present. The
    capability now has its own write tool; the read tool keeps no ``confirm``
    property at all.
    """
    live = _live()
    assert not live["document.projection_status"]["is_write"]
    assert live["document.confirm_projection"]["is_write"]
    properties = live["document.projection_status"]["inputSchema"]["properties"]
    assert "confirm" not in properties


# ---------------------------------------------------------------------------
# Scoping declarations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(ID_TARGETED))
def test_id_targeted_write_declares_its_scope_target(tool: str) -> None:
    expected = ID_TARGETED[tool][4]
    assert _TOOL_TARGETS.get(tool) is not None, (
        f"{tool} names its target by id but has no _TOOL_TARGETS entry; the "
        "gate would fall back to the caller's tenant-wide role union"
    )
    assert expected in _TOOL_TARGETS[tool], (
        f"{tool} resolves {_TOOL_TARGETS[tool]!r}, expected {expected!r}"
    )


@pytest.mark.parametrize("tool", sorted(TENANT_SCOPED))
def test_tenant_scoped_write_is_justified(tool: str) -> None:
    assert tool in TENANT_SCOPED_WRITE_TOOLS, (
        f"{tool} has no workspace_id and no target object, so it must be "
        "declared in TENANT_SCOPED_WRITE_TOOLS with a reason"
    )


# ---------------------------------------------------------------------------
# Foreign-workspace fence — the handler is never reached
# ---------------------------------------------------------------------------


def _foreign_workspace_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.mark.parametrize("tool", sorted(ID_TARGETED))
def test_foreign_workspace_denied_and_handler_not_called(
    tool: str,
    e2e_tenant,
    e2e_workspace,
    e2e_api_key_member: str,
) -> None:
    """A member of workspace A cannot act on a target in workspace B.

    ``resolve_owning_workspace_id`` is patched to return a workspace the
    caller holds no role in, so the dispatcher's RBAC gate must refuse before
    the tool group's handler runs. Patching the handler itself is what proves
    the service path was never entered.
    """
    module_name, class_name, handler_name, params, _target = ID_TARGETED[tool]
    module = __import__(module_name, fromlist=[class_name])
    group_class = getattr(module, class_name)

    foreign_id = _foreign_workspace_id()
    with patch(
        "mcp_server.workspace_scope.resolve_owning_workspace_id",
        return_value=foreign_id,
    ), patch.object(
        group_class, handler_name, autospec=True
    ) as handler:
        result = ToolRegistry().dispatch_request(
            tool_name=tool, params=params, api_key=e2e_api_key_member
        )

    assert not result.success, f"{tool} accepted a foreign-workspace target"
    assert result.error_code in {"PERMISSION_DENIED", "NOT_FOUND"}, (
        f"{tool} answered {result.error_code}: {result.message}"
    )
    assert not handler.called, (
        f"{tool}'s handler ran although the workspace fence should have "
        "refused the call"
    )
