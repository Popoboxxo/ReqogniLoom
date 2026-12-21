"""Issue #2233 — generic ``artifact.*`` lifecycle tools (MCP surface).

Four UI/REST capabilities had no agent-reachable tool: read the allowed
workflow transitions, perform a single transition, read the history, and
list/diff revisions. This file pins the MCP surface of the five tools that
close them:

* ``artifact.transitions`` (read)  — REST twin ``GET .../transitions/``
* ``artifact.transition``  (write) — REST twin ``POST .../transitions/``
* ``artifact.history``     (read)  — REST twins ``.../workflow-history/`` and
  ``/requirements/{id}/history/``
* ``artifact.versions``    (read)  — REST twin ``GET .../versions/``
* ``artifact.diff``        (read)  — REST twin ``GET .../diff/``

The behaviour lives in ``application/artifact_lifecycle_service.py`` (which
delegates to the existing ``WorkflowFacade`` / ``ArtifactDiffService``); this
file drives the real ``ToolRegistry`` end to end (API key -> workspace gate ->
tool -> service -> facade) against real database rows. Nothing is mocked.

Tenancy: every tool in this file names its target by ``artifact_id`` and
declares no ``workspace_id``, so ``_TOOL_TARGETS`` must carry all five — the
last section proves the dispatcher denies a foreign-workspace artifact.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from mcp_server.management.commands.export_tool_manifest import _MANIFEST_SUFFIX
from mcp_server.tool_registry import ToolRegistry
from mcp_server.workspace_scope import _TOOL_TARGETS
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Artifact, Requirement, Workspace
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

# issue #2264: +3 prompt_template validation stages; #2233: +5 artifact
# lifecycle tools; the #2233 follow-ups: +2 workspace create/clone tools
# and +1 audit.remediate.
EXPECTED_TOOL_COUNT = 377  # 358 after #2233 wave 2; +8 #2214 wave 3; +9 #2334; +7 #2329; -6 AUD-043; -1 test_plan.delete retired by the generic group; +2 #2592 interview workflow tools

READ_TOOLS = (
    "artifact.transitions",
    "artifact.history",
    "artifact.versions",
    "artifact.diff",
)
WRITE_TOOL = "artifact.transition"
ALL_TOOLS = (*READ_TOOLS, WRITE_TOOL)

IN_REVIEW = "in_review"
APPROVED = "approved"


def _find_manifest_path() -> Path:
    for ancestor in Path(__file__).resolve().parents:
        candidate = ancestor / _MANIFEST_SUFFIX
        if candidate.is_file():
            return candidate
    raise AssertionError(f"could not find {_MANIFEST_SUFFIX} above {__file__}")


MANIFEST_PATH = _find_manifest_path()


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _workspace_workflows(e2e_tenant, e2e_workspace):
    """Provision the graphs the transitions need.

    Production provisions every workflow-tracked type per workspace
    (``provision_workflow_definitions``); the MCP conftest only creates the
    workspace, so the two types these tests touch are seeded here.
    """
    set_request_tenant(e2e_tenant.id)
    try:
        create_default_workflow(
            workspace_id=e2e_workspace.id,
            preset="extended",
            item_type="Requirement",
            tenant_id=e2e_tenant.id,
        )
        create_default_workflow(
            workspace_id=e2e_workspace.id,
            preset="adr_default",
            item_type="Adr",
            tenant_id=e2e_tenant.id,
        )
    finally:
        clear_request_tenant()


@pytest.fixture(autouse=True)
def _roles(e2e_userrole_member, e2e_userrole_viewer):
    """Materialise the role rows the API keys resolve against."""


def _dispatch(tool_name: str, params: dict[str, Any], api_key: str):
    return ToolRegistry().dispatch_request(
        tool_name=tool_name, params=params, api_key=api_key
    )


def _create_requirement(api_key: str, workspace_id: str, title: str) -> dict[str, Any]:
    created = _dispatch(
        "requirement.create",
        {
            "workspace_id": workspace_id,
            "title": title,
            "description": "System shall behave",
            "acceptance_criteria": "Given X, when Y, then Z",
            "verification_method": "Inspection",
        },
        api_key,
    )
    assert created.success is True, created.message
    return created.data["requirement"]


def _state_of(requirement_id: str) -> str:
    return WorkflowItemState.unscoped.get(
        item_id=requirement_id, item_type="Requirement"
    ).current_state


def _make_foreign_requirement(e2e_tenant, e2e_preset) -> Requirement:
    """Create workspace B (same tenant, no role for the e2e users) + a req."""
    set_request_tenant(e2e_tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=e2e_tenant, name="Lifecycle Foreign B", preset=e2e_preset
        )
        artifact = Artifact.objects.create(
            tenant=e2e_tenant,
            workspace=workspace,
            artifact_type="Requirement",
        )
        requirement = Requirement.objects.create(
            tenant=e2e_tenant,
            workspace=workspace,
            artifact=artifact,
            title="Secret lifecycle req",
            description="seeded by test_artifact_lifecycle_tools",
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="extended",
            item_type="Requirement",
            tenant_id=e2e_tenant.id,
        )
    finally:
        clear_request_tenant()
    return requirement


# ---------------------------------------------------------------------------
# Manifest / registry / allow-list
# ---------------------------------------------------------------------------


def test_manifest_contains_all_five_tools(manifest: dict[str, Any]) -> None:
    tools = {tool["name"]: tool for tool in manifest["tools"]}
    for name in ALL_TOOLS:
        assert name in tools, f"{name} missing from the committed manifest"

    for name in READ_TOOLS:
        assert tools[name]["is_write"] is False, name

    transition = tools[WRITE_TOOL]
    assert transition["is_write"] is True
    properties = transition["inputSchema"]["properties"]
    # The workspace is derived from the artifact id — a second, client-chosen
    # scope would let the role check and the written row disagree.
    assert "workspace_id" not in properties
    assert transition["inputSchema"]["required"] == ["artifact_id", "target_state"]


def test_tool_count_and_prefix_count(manifest: dict[str, Any]) -> None:
    assert manifest["tool_count"] == EXPECTED_TOOL_COUNT
    assert len(manifest["tools"]) == EXPECTED_TOOL_COUNT
    # The new tools join the existing ``artifact`` prefix: no new group.
    assert len({tool["prefix"] for tool in manifest["tools"]}) == 51
    # 6 pre-existing artifact.* tools + the 5 lifecycle tools.
    assert len([t for t in manifest["tools"] if t["prefix"] == "artifact"]) == 14


def test_registry_classifies_the_lifecycle_tools() -> None:
    registry = ToolRegistry()
    registry._ensure_groups()

    published = {entry["name"] for entry in registry.all_tool_schemas()}
    assert set(ALL_TOOLS) <= published

    for name in READ_TOOLS:
        assert registry._is_write_tool(name) is False, name
    assert registry._is_write_tool(WRITE_TOOL) is True


def test_read_only_baseline_lists_the_new_reads() -> None:
    """The frozen policy baseline must carry the four new read names (#2288)."""
    import mcp_server.tool_registry as registry_module

    for name in READ_TOOLS:
        assert name in registry_module._READ_ONLY_TOOL_NAMES
    assert WRITE_TOOL not in registry_module._READ_ONLY_TOOL_NAMES


def test_every_lifecycle_tool_is_workspace_fenced() -> None:
    """No lifecycle tool may be left unfenced (#2288/#2292 guard)."""
    for name in ALL_TOOLS:
        assert _TOOL_TARGETS.get(name) == (("artifact_id", "artifact"),), name


# ---------------------------------------------------------------------------
# Happy path — transitions read + write
# ---------------------------------------------------------------------------


def test_transitions_lists_allowed_targets(e2e_workspace, e2e_api_key_member) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Transitions read"
    )

    result = _dispatch(
        "artifact.transitions",
        {"artifact_id": requirement["artifact_id"]},
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    body = result.data
    assert body["artifact_id"] == requirement["artifact_id"]
    assert body["item_type"] == "Requirement"
    assert body["current_state"] == "draft"
    assert isinstance(body["version"], int)
    assert "draft" in body["states"]
    targets = {row["target_state"] for row in body["allowed_transitions"]}
    assert IN_REVIEW in targets
    entry = next(
        row for row in body["allowed_transitions"] if row["target_state"] == IN_REVIEW
    )
    # Extended preset mandates a change reason; the tool must report the
    # EFFECTIVE gate (REQ-169), not only the per-transition flag.
    assert entry["requires_change_reason"] is True
    json.dumps(body)


def test_transition_moves_the_artifact(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Transition write"
    )

    result = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": IN_REVIEW,
            "change_reason": "ready for review",
        },
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    body = result.data
    assert body["previous_state"] == "draft"
    assert body["new_state"] == IN_REVIEW
    assert body["item_type"] == "Requirement"
    assert isinstance(body["version"], int)
    assert _state_of(requirement["id"]) == IN_REVIEW
    json.dumps(body)


def test_transition_is_role_gated(e2e_workspace, e2e_api_key_member) -> None:
    """An editor may not approve — the facade's role gate answers 403."""
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Role gate"
    )
    first = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": IN_REVIEW,
            "change_reason": "into review",
        },
        e2e_api_key_member,
    )
    assert first.success is True, first.message

    refused = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": APPROVED,
            "change_reason": "self-approve",
        },
        e2e_api_key_member,
    )

    assert refused.success is False
    assert refused.error_code == "PERMISSION_DENIED"
    assert _state_of(requirement["id"]) == IN_REVIEW


def test_stale_expected_version_is_a_conflict(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Stale version"
    )
    current = _dispatch(
        "artifact.transitions",
        {"artifact_id": requirement["artifact_id"]},
        e2e_api_key_member,
    )
    assert current.success is True, current.message
    version = current.data["version"]

    moved = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": IN_REVIEW,
            "change_reason": "first move",
            "expected_version": version,
        },
        e2e_api_key_member,
    )
    assert moved.success is True, moved.message

    # The same revision is stale now: CR-08 makes that a 409, never a silent
    # overwrite of the concurrent winner.
    stale = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": "draft",
            "change_reason": "stale move",
            "expected_version": version,
        },
        e2e_api_key_member,
    )
    assert stale.success is False
    assert stale.error_code == "CONFLICT"


# ---------------------------------------------------------------------------
# Happy path — history / versions / diff
# ---------------------------------------------------------------------------


def test_workflow_history_shows_the_transition(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "History"
    )
    moved = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": IN_REVIEW,
            "change_reason": "history reason",
        },
        e2e_api_key_member,
    )
    assert moved.success is True, moved.message

    result = _dispatch(
        "artifact.history",
        {"artifact_id": requirement["artifact_id"]},
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    body = result.data
    assert body["source"] == "workflow"
    assert body["count"] >= 1
    newest = body["results"][-1]
    assert newest["to_state"] == IN_REVIEW
    assert newest["change_reason"] == "history reason"
    # Only the boolean is exposed, never the seal value itself.
    assert newest["sealed"] is False
    json.dumps(body)


def test_audit_history_is_paginated(e2e_workspace, e2e_api_key_member) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Audit history"
    )

    result = _dispatch(
        "artifact.history",
        {
            "artifact_id": requirement["artifact_id"],
            "source": "audit",
            "page": 1,
            "page_size": 10,
        },
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    body = result.data
    assert body["source"] == "audit"
    assert body["page"] == 1
    assert body["page_size"] == 10
    assert body["total"] >= 1
    assert {row["operation"] for row in body["results"]} <= {
        "create",
        "update",
        "delete",
        "transition",
    }


def test_versions_lists_the_creation_baseline(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Versions"
    )

    result = _dispatch(
        "artifact.versions",
        {"artifact_id": requirement["artifact_id"]},
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    body = result.data
    assert body["artifact_id"] == requirement["artifact_id"]
    assert body["count"] == len(body["versions"])
    assert body["versions"][0]["version"] == 0
    assert body["versions"][0]["is_creation_baseline"] is True


def test_diff_defaults_to_the_newest_revision(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Diff"
    )

    result = _dispatch(
        "artifact.diff",
        {"artifact_id": requirement["artifact_id"]},
        e2e_api_key_member,
    )

    assert result.success is True, result.message
    diff = result.data["diff"]
    assert diff["from_version"] == 0
    assert diff["to_version"] >= 1
    assert diff["entity_type"] == "Requirement"
    assert isinstance(diff["fields"], list)


def test_generic_tools_work_for_a_non_requirement_type(
    e2e_workspace, e2e_api_key_member
) -> None:
    """The lifecycle tools are generic, not Requirement-specific.

    An Adr is a different typed row with a different workflow preset; the same
    four reads must still resolve it through the artifact -> typed-row seam.
    """
    created = _dispatch(
        "adr.create",
        {
            "workspace_id": str(e2e_workspace.id),
            "title": "Adopt the generic lifecycle surface",
            "description": "One seam for all artifact types",
            "decision": "Reuse WorkflowFacade and ArtifactDiffService",
        },
        e2e_api_key_member,
    )
    assert created.success is True, created.message
    artifact_id = created.data["data"]["artifact_id"]
    assert artifact_id

    transitions = _dispatch(
        "artifact.transitions", {"artifact_id": artifact_id}, e2e_api_key_member
    )
    assert transitions.success is True, transitions.message
    assert transitions.data["item_type"] == "Adr"
    assert transitions.data["states"]

    versions = _dispatch(
        "artifact.versions", {"artifact_id": artifact_id}, e2e_api_key_member
    )
    assert versions.success is True, versions.message
    assert versions.data["item_type"] == "Adr"
    assert versions.data["versions"][0]["version"] == 0

    diff = _dispatch(
        "artifact.diff", {"artifact_id": artifact_id}, e2e_api_key_member
    )
    assert diff.success is True, diff.message
    assert diff.data["diff"]["entity_type"] == "Adr"


# ---------------------------------------------------------------------------
# Typed errors
# ---------------------------------------------------------------------------


def test_unknown_artifact_is_reported_without_confirming_existence(
    e2e_api_key_member,
) -> None:
    """Reads answer NOT_FOUND; the write fails closed with PERMISSION_DENIED.

    The write-classification rule (``workspace_scope``) denies a write whose
    target workspace cannot be resolved, so an unknown id never reaches the
    service on that path — deliberate fail-closed, not a leaked 404.
    """
    for name in ALL_TOOLS:
        params: dict[str, Any] = {"artifact_id": str(uuid4())}
        expected = "NOT_FOUND"
        if name == WRITE_TOOL:
            params["target_state"] = IN_REVIEW
            params["change_reason"] = "x"
            expected = "PERMISSION_DENIED"
        result = _dispatch(name, params, e2e_api_key_member)
        assert result.success is False, name
        assert result.error_code == expected, name


def test_item_type_mismatch_is_a_validation_error(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Type guard"
    )

    result = _dispatch(
        "artifact.transitions",
        {"artifact_id": requirement["artifact_id"], "item_type": "Adr"},
        e2e_api_key_member,
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_unknown_target_state_is_a_validation_error(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Bad target"
    )

    result = _dispatch(
        WRITE_TOOL,
        {
            "artifact_id": requirement["artifact_id"],
            "target_state": "no_such_state",
            "change_reason": "nope",
        },
        e2e_api_key_member,
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
    assert _state_of(requirement["id"]) == "draft"


def test_missing_change_reason_is_a_validation_error(
    e2e_workspace, e2e_api_key_member
) -> None:
    """The extended preset requires a reason; the engine enforces it."""
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "No reason"
    )

    result = _dispatch(
        WRITE_TOOL,
        {"artifact_id": requirement["artifact_id"], "target_state": IN_REVIEW},
        e2e_api_key_member,
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"
    assert _state_of(requirement["id"]) == "draft"


def test_unknown_history_source_is_a_validation_error(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Bad source"
    )

    result = _dispatch(
        "artifact.history",
        {"artifact_id": requirement["artifact_id"], "source": "bogus"},
        e2e_api_key_member,
    )

    assert result.success is False
    assert result.error_code == "VALIDATION_ERROR"


def test_non_integer_version_parameters_are_validation_errors(
    e2e_workspace, e2e_api_key_member
) -> None:
    requirement = _create_requirement(
        e2e_api_key_member, str(e2e_workspace.id), "Bad ints"
    )

    for name, params in (
        ("artifact.diff", {"from_version": "abc"}),
        ("artifact.history", {"source": "audit", "page": "abc"}),
        (
            WRITE_TOOL,
            {"target_state": IN_REVIEW, "expected_version": "abc"},
        ),
    ):
        payload = {"artifact_id": requirement["artifact_id"], **params}
        result = _dispatch(name, payload, e2e_api_key_member)
        assert result.success is False, (name, result.message)
        assert result.error_code == "VALIDATION_ERROR", name


# ---------------------------------------------------------------------------
# Tenancy — the dispatcher gate, not just the handler
# ---------------------------------------------------------------------------


def test_foreign_workspace_is_denied_for_every_lifecycle_tool(
    e2e_tenant, e2e_preset, e2e_api_key_viewer
) -> None:
    """A read must not serve workspace B; the write must not mutate it."""
    foreign = _make_foreign_requirement(e2e_tenant, e2e_preset)

    for name in ALL_TOOLS:
        params: dict[str, Any] = {"artifact_id": str(foreign.artifact_id)}
        if name == WRITE_TOOL:
            params["target_state"] = IN_REVIEW
            params["change_reason"] = "cross-workspace"
        result = _dispatch(name, params, e2e_api_key_viewer)
        assert result.success is False, name
        assert result.error_code == "PERMISSION_DENIED", name

    # The refused write left workspace B untouched.
    state = (
        WorkflowItemState.unscoped.filter(item_id=foreign.id)
        .values_list("current_state", flat=True)
        .first()
    )
    assert state != IN_REVIEW


def test_own_workspace_still_works_for_a_viewer(
    e2e_workspace, e2e_api_key_viewer
) -> None:
    """The gate denies cross-workspace reads, not reads in general."""
    # requirement.create is editor-gated, so seed the row directly; the point
    # under test is the READ gate for a Viewer on its own workspace.
    set_request_tenant(e2e_workspace.tenant_id)
    try:
        artifact = Artifact.objects.create(
            tenant=e2e_workspace.tenant,
            workspace=e2e_workspace,
            artifact_type="Requirement",
        )
        row = Requirement.objects.create(
            tenant=e2e_workspace.tenant,
            workspace=e2e_workspace,
            artifact=artifact,
            title="Viewer-readable",
            description="seeded",
        )
    finally:
        clear_request_tenant()

    result = _dispatch(
        "artifact.transitions",
        {"artifact_id": str(row.artifact_id)},
        e2e_api_key_viewer,
    )

    assert result.success is True, result.message
    assert result.data["item_type"] == "Requirement"
