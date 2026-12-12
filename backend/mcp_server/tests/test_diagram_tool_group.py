"""
Real-DB tests for DiagramToolGroup (Phase 1 Task 5).

Covers registration in ToolRegistry plus a create -> outdate -> query ->
reactivate round-trip. Diagram has no denormalized status mirror field
(REQ-066/REQ-173) — soft-delete state lives only in WorkflowItemState, so
these tests assert against that table directly, mirroring
test_own_tool_groups_lifecycle.py's pattern for the other "own" tool groups.

leaf_id : COMP-DS-001 (DiagramManager), COMP-MC-002 (ToolRegistry)
req_id  : REQ-L2-DS-001, REQ-L3-DM-001..004, REQ-066, REQ-173
"""
from __future__ import annotations

import json

import pytest

from auth_tenancy.context import AuthContext
from mcp_server.tool_registry import ToolRegistry
from mcp_server.tools.diagram import DiagramToolGroup
from persistence.tenancy import TenantContext
from workflow.models import WorkflowItemState
from workflow.services import create_default_workflow

pytestmark = pytest.mark.django_db

VALID_JSON_BLOCK = '{"nodes": [{"id": "A", "label": "Block A"}]}'
VALID_JSON_BLOCK_V2 = '{"nodes": [{"id": "A", "label": "Block A v2"}]}'
MERMAID_SOURCE = "graph TD\n  A[Start] --> B[End]"
MERMAID_SOURCE_V2 = "graph TD\n  A[Start] --> B[Done]"
CANVAS_STROKES = '{"strokes": [{"type": "rect", "x": 1, "y": 2, "width": 10, "height": 20}]}'
CANVAS_STROKES_V2 = '{"strokes": [{"type": "rect", "x": 5, "y": 6, "width": 30, "height": 40}]}'


def _make_tenant_workspace_ctx(name: str):
    """Create a Tenant + User + Workspace + AuthContext triple for *name*."""
    from persistence.models import Tenant, User, Workspace

    tenant = Tenant.objects.create(name=name, slug=name)
    user = User.objects.create(
        username=f"{name}-user", email=f"{name}@example.com", tenant=tenant
    )
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name=f"{name}-ws")
    finally:
        TenantContext.clear_tenant()
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name=name,
    )
    return tenant, workspace, ctx


def _ensure_workflow(tenant, workspace, preset: str, item_type: str) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset=preset,
            item_type=item_type,
            tenant_id=tenant.id,
        )
    finally:
        TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


class TestDiagramToolGroupRegistration:
    def test_diagram_tools_registered_in_registry(self):
        registry = ToolRegistry()
        registry._ensure_groups()

        group, error = registry._router.route("diagram.create")
        assert error is None
        assert isinstance(group, DiagramToolGroup)

    def test_write_tools_require_write_role(self):
        registry = ToolRegistry()
        assert registry._is_write_tool("diagram.create") is True
        assert registry._is_write_tool("diagram.update") is True
        assert registry._is_write_tool("diagram.outdate") is True
        assert registry._is_write_tool("diagram.delete") is True
        assert registry._is_write_tool("diagram.reactivate") is True
        assert registry._is_write_tool("diagram.get") is False
        assert registry._is_write_tool("diagram.query") is False

    def test_diagram_schemas_exposed(self):
        group = DiagramToolGroup()
        names = {schema["name"] for schema in group.get_tool_schemas()}
        assert names == {
            "diagram.create",
            "diagram.get",
            "diagram.update",
            "diagram.query",
            "diagram.outdate",
            "diagram.delete",
            "diagram.reactivate",
            "diagram.canvas_strokes",
        }

    def test_payload_format_is_enum_in_create_schema(self):
        """Task 5: payload_format must be JSON-Schema enum, not free text."""
        group = DiagramToolGroup()
        schemas = group.get_tool_schemas()
        create_schema = next(s for s in schemas if s["name"] == "diagram.create")

        payload_format_schema = create_schema["inputSchema"]["properties"]["payload_format"]
        assert "enum" in payload_format_schema
        assert isinstance(payload_format_schema["enum"], list)

        # Should include all formats including node_graph (Task 5)
        enum_values = set(payload_format_schema["enum"])
        expected = {"mermaid", "plantuml", "json", "canvas_stroke", "node_graph"}
        assert expected == enum_values

    def test_payload_format_is_enum_in_update_schema(self):
        """Task 5: payload_format in update must also be enum."""
        group = DiagramToolGroup()
        schemas = group.get_tool_schemas()
        update_schema = next(s for s in schemas if s["name"] == "diagram.update")

        payload_format_schema = update_schema["inputSchema"]["properties"]["payload_format"]
        assert "enum" in payload_format_schema
        assert isinstance(payload_format_schema["enum"], list)

        # Should include all formats including node_graph (Task 5)
        enum_values = set(payload_format_schema["enum"])
        expected = {"mermaid", "plantuml", "json", "canvas_stroke", "node_graph"}
        assert expected == enum_values


# ---------------------------------------------------------------------------
# Tool-group-level RBAC (Systemaudit #102)
# ---------------------------------------------------------------------------


class TestDiagramToolGroupWritePermission:
    """diagram/services.py takes no AuthContext and checks nothing itself, so
    DiagramToolGroup must gate write handlers directly (defense-in-depth
    alongside the registry-level fail-closed default from Systemaudit #99).
    """

    def test_create_denied_for_viewer(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-viewer-c")
        viewer_ctx = AuthContext(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            active_roles=("viewer",),
            auth_method="test",
            api_key_id=None,
            tenant_name=ctx.tenant_name,
        )
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Block Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=viewer_ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"

    def test_update_denied_for_viewer(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-viewer-u")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Block Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            diagram_id = create_result.data["diagram"]["id"]

            viewer_ctx = AuthContext(
                user_id=ctx.user_id,
                tenant_id=ctx.tenant_id,
                active_roles=("viewer",),
                auth_method="test",
                api_key_id=None,
                tenant_name=ctx.tenant_name,
            )
            result = group._handle_update(
                params={
                    "id": diagram_id,
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK_V2,
                },
                auth_context=viewer_ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "PERMISSION_DENIED"


# ---------------------------------------------------------------------------
# CRUD + lifecycle round-trip
# ---------------------------------------------------------------------------


class TestDiagramToolGroupCrud:
    def test_create_get_update_roundtrip(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-crud")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Block Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert create_result.success is True
            diagram_id = create_result.data["diagram"]["id"]
            assert create_result.data["diagram"]["workspace_id"] == str(workspace.id)

            get_result = group._handle_get(
                params={"id": diagram_id}, auth_context=ctx, api_key="reqlo_x"
            )
            assert get_result.success is True
            assert get_result.data["diagram"]["content"] == VALID_JSON_BLOCK
            assert get_result.data["diagram"]["version_number"] == 1

            update_result = group._handle_update(
                params={
                    "id": diagram_id,
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK_V2,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert update_result.success is True
            assert update_result.data["diagram"]["version_number"] == 2
            assert update_result.data["diagram"]["content"] == VALID_JSON_BLOCK_V2
        finally:
            TenantContext.clear_tenant()

    # Issue #2233 gap 4 (diagram write path): the REST sub-resource routes
    # (mermaid-source PUT, canvas-strokes POST/PUT) are reachable over MCP
    # through diagram.create/diagram.update + payload_format. This pins the two
    # payload families an agent needs — Mermaid source and canvas strokes — not
    # just the structured-JSON case in the round-trip above.
    def test_mermaid_and_canvas_write_paths(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-payloads")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            mermaid = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Mermaid source",
                    "diagram_type": "mermaid",
                    "payload_format": "mermaid",
                    "content": MERMAID_SOURCE,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert mermaid.success is True, mermaid.message
            mermaid_id = mermaid.data["diagram"]["id"]

            canvas = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Canvas strokes",
                    "diagram_type": "canvas",
                    "payload_format": "canvas_stroke",
                    "content": CANVAS_STROKES,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert canvas.success is True, canvas.message
            canvas_id = canvas.data["diagram"]["id"]

            # The Mermaid *source* update path (REST PUT .../mermaid-source/)
            # is diagram.update with payload_format=mermaid.
            updated = group._handle_update(
                params={
                    "id": mermaid_id,
                    "payload_format": "mermaid",
                    "content": MERMAID_SOURCE_V2,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert updated.success is True, updated.message
            assert updated.data["diagram"]["version_number"] == 2
            assert updated.data["diagram"]["content"] == MERMAID_SOURCE_V2

            # The canvas auto-save path (REST POST/PUT .../canvas-strokes/) is
            # diagram.update with payload_format=canvas_stroke.
            strokes = group._handle_update(
                params={
                    "id": canvas_id,
                    "payload_format": "canvas_stroke",
                    "content": CANVAS_STROKES_V2,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert strokes.success is True, strokes.message
            assert strokes.data["diagram"]["version_number"] == 2

            read_back = group._handle_get(
                params={"id": canvas_id}, auth_context=ctx, api_key="reqlo_x"
            )
            assert read_back.data["diagram"]["content"] == CANVAS_STROKES_V2
        finally:
            TenantContext.clear_tenant()

    def test_create_invalid_payload_returns_validation_error(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-invalid")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Bad Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": "not valid json {{{",
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "VALIDATION_ERROR"

    def test_get_not_found_returns_error(self):
        tenant, _, ctx = _make_tenant_workspace_ctx("diag-mcp-notfound")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            result = group._handle_get(
                params={"id": "00000000-0000-0000-0000-000000009999"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "NOT_FOUND"


# ---------------------------------------------------------------------------
# GH-353 Task 6: diagram.get(export_format="svg")
# ---------------------------------------------------------------------------

VALID_NODE_GRAPH_CONTENT = (
    '{"schema_version": 1, "nodes": [{"id": "n-1", "type": "box", '
    '"label": "Auth Service", "position": {"x": 0, "y": 0}}], "edges": []}'
)


class TestDiagramToolGroupExportSvg:
    def test_export_format_svg_on_node_graph_returns_svg(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-ok")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Node Graph Diagram",
                    "diagram_type": "block",
                    "payload_format": "node_graph",
                    "content": VALID_NODE_GRAPH_CONTENT,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert create_result.success is True
            diagram_id = create_result.data["diagram"]["id"]

            get_result = group._handle_get(
                params={"id": diagram_id, "export_format": "svg"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is True
        assert get_result.data["diagram"]["export_format"] == "svg"
        svg = get_result.data["diagram"]["svg"]
        assert svg.startswith("<svg")
        assert svg.rstrip().endswith("</svg>")
        assert "Auth Service" in svg

    def test_export_format_svg_on_mermaid_returns_400_not_500(self):
        """Done-when criterion: a non-node_graph diagram + export_format='svg'
        returns 400 VALIDATION_ERROR, never a 500/uncaught exception."""
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-wrong-fmt")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Mermaid Diagram",
                    "diagram_type": "flow",
                    "payload_format": "mermaid",
                    "content": "flowchart TD\n  A-->B",
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert create_result.success is True
            diagram_id = create_result.data["diagram"]["id"]

            get_result = group._handle_get(
                params={"id": diagram_id, "export_format": "svg"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is False
        assert get_result.error_code == "VALIDATION_ERROR"

    def test_export_format_svg_on_json_payload_format_returns_validation_error(self):
        """Same as mermaid above, but for the plain 'json' payload_format —
        every non-node_graph format must be rejected the same way."""
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-json")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "JSON Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert create_result.success is True
            diagram_id = create_result.data["diagram"]["id"]

            get_result = group._handle_get(
                params={"id": diagram_id, "export_format": "svg"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is False
        assert get_result.error_code == "VALIDATION_ERROR"

    def test_export_format_unsupported_value_returns_validation_error(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-badval")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Node Graph Diagram",
                    "diagram_type": "block",
                    "payload_format": "node_graph",
                    "content": VALID_NODE_GRAPH_CONTENT,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            diagram_id = create_result.data["diagram"]["id"]

            get_result = group._handle_get(
                params={"id": diagram_id, "export_format": "pdf"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is False
        assert get_result.error_code == "VALIDATION_ERROR"

    def test_export_format_omitted_returns_canonical_json_as_before(self):
        """No export_format => default behaviour (canonical JSON content),
        unchanged from before this task."""
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-default")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Node Graph Diagram",
                    "diagram_type": "block",
                    "payload_format": "node_graph",
                    "content": VALID_NODE_GRAPH_CONTENT,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            diagram_id = create_result.data["diagram"]["id"]

            get_result = group._handle_get(
                params={"id": diagram_id},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is True
        # Content may be re-serialised (key order/formatting) on persistence,
        # so compare parsed JSON rather than the raw string.
        assert json.loads(get_result.data["diagram"]["content"]) == json.loads(
            VALID_NODE_GRAPH_CONTENT
        )
        assert "svg" not in get_result.data["diagram"]

    def test_export_format_svg_on_hostile_node_graph_returns_validation_error(self):
        """A node_graph payload that somehow bypassed validate_node_graph
        (unknown node type) must surface as VALIDATION_ERROR, not a 500."""
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-svg-hostile")
        group = DiagramToolGroup()

        hostile_content = (
            '{"schema_version": 1, "nodes": [{"id": "n-1", "type": "box", '
            '"label": "A", "position": {"x": 0, "y": 0}}], "edges": []}'
        )

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Node Graph Diagram",
                    "diagram_type": "block",
                    "payload_format": "node_graph",
                    "content": hostile_content,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            diagram_id = create_result.data["diagram"]["id"]

            # Mutate the persisted payload directly to smuggle an unknown
            # node type past validate_node_graph (write path validates on
            # create/update, so this simulates a bypass — e.g. a future
            # write path or manual DB edit — reaching the render path).
            # Task 28c-2: the current payload lives on the Diagram row itself.
            from diagram.models import Diagram

            diagram = Diagram.objects.get(id=diagram_id)
            diagram.payload = diagram.payload.replace('"box"', '"hexagon"')
            diagram.save(update_fields=["payload"])

            get_result = group._handle_get(
                params={"id": diagram_id, "export_format": "svg"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert get_result.success is False
        assert get_result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Codeberg #353 Task 3 / #392 regression: diagram.create + target_id must
# persist a real 'references' TraceLink end-to-end (nothing mocked)
# ---------------------------------------------------------------------------


class TestDiagramCreateTargetIdTraceLink:
    def test_create_with_target_id_persists_references_tracelink(self):
        """#392: diagram.create(target_id=...) always raised SourceNotFoundError
        deep inside TraceLinkManager.create, because a bare Diagram UUID is not
        a valid Artifact row (TraceLinkManager looks endpoints up via
        Artifact.unscoped.get(pk=...)). This proves the fix end-to-end through
        the real MCP handler, real DiagramManager, real TraceabilityConnector
        and a real persisted TraceLink row — nothing here is mocked, unlike
        TestDiagramToolGroupCrud (which never sets target_id) or
        diagram/tests/test_traceability_connector.py's
        TestCreateDocumentLinkWithManagerIntegration (which mocks
        create_trace_link).
        """
        from diagram.models import Diagram
        from persistence.models import Artifact, TraceLink

        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-392")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            target_artifact = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="requirement"
            )

            result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Diagram with target_id",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                    "target_id": str(target_artifact.id),
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert result.success is True
            diagram_id = result.data["diagram"]["id"]

            diagram = Diagram.objects.get(id=diagram_id)
            assert diagram.artifact_id is not None

            link = TraceLink.objects.get(
                source_id=diagram.artifact_id,
                target_id=target_artifact.id,
                link_type="references",
            )
            assert link.source_id == diagram.artifact_id
            assert link.target_id == target_artifact.id
        finally:
            TenantContext.clear_tenant()


class TestDiagramToolGroupLifecycle:
    def test_outdate_then_reactivate_roundtrip(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-lifecycle")
        _ensure_workflow(tenant, workspace, "diagram_default", "Diagram")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            create_result = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Lifecycle Diagram",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="reqlo_x",
            )
            diagram_id = create_result.data["diagram"]["id"]

            outdate_result = group._handle_outdate(
                params={"id": diagram_id, "reason": "obsolete"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
            assert outdate_result.success is True
            assert outdate_result.data == {"id": diagram_id, "status": "outdated"}

            state = WorkflowItemState.objects.get(
                item_id=diagram_id, item_type="Diagram"
            )
            # Phase 4 (D-3): the tool payload above still reports "outdated"
            # (the MCP wire contract is unchanged), but the soft-delete is now
            # the Artifact flag — the workflow state is deliberately preserved.
            assert state.current_state != "outdated"

            reactivate_result = group._handle_reactivate(
                params={"id": diagram_id}, auth_context=ctx, api_key="reqlo_x"
            )
            assert reactivate_result.success is True
            assert reactivate_result.data["id"] == diagram_id
            assert reactivate_result.data["status"] != "outdated"
        finally:
            TenantContext.clear_tenant()

    def test_outdate_not_found_returns_error(self):
        tenant, _, ctx = _make_tenant_workspace_ctx("diag-mcp-outdate-notfound")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            result = group._handle_outdate(
                params={"id": "00000000-0000-0000-0000-000000009999"},
                auth_context=ctx,
                api_key="reqlo_x",
            )
        finally:
            TenantContext.clear_tenant()

        assert result.success is False
        assert result.error_code == "NOT_FOUND"

    def test_query_include_deleted_filters(self):
        tenant, workspace, ctx = _make_tenant_workspace_ctx("diag-mcp-query")
        _ensure_workflow(tenant, workspace, "diagram_default", "Diagram")
        group = DiagramToolGroup()

        TenantContext.set_tenant(tenant.id)
        try:
            kept = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Kept",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="x",
            ).data["diagram"]["id"]
            deleted = group._handle_create(
                params={
                    "workspace_id": str(workspace.id),
                    "name": "Deleted",
                    "diagram_type": "block",
                    "payload_format": "json",
                    "content": VALID_JSON_BLOCK,
                },
                auth_context=ctx,
                api_key="x",
            ).data["diagram"]["id"]

            group._handle_outdate(
                params={"id": deleted}, auth_context=ctx, api_key="x"
            )

            result = group._handle_query(
                params={"workspace_id": str(workspace.id)},
                auth_context=ctx,
                api_key="x",
            )
            ids = {d["id"] for d in result.data["diagrams"]}
            assert kept in ids
            assert deleted not in ids

            result_incl = group._handle_query(
                params={"workspace_id": str(workspace.id), "include_deleted": True},
                auth_context=ctx,
                api_key="x",
            )
            ids_incl = {d["id"] for d in result_incl.data["diagrams"]}
            assert deleted in ids_incl

            # AUD-035: ``include_outdated`` is the canonical key and re-shows
            # the outdated diagram too.
            result_canonical = group._handle_query(
                params={"workspace_id": str(workspace.id), "include_outdated": True},
                auth_context=ctx,
                api_key="x",
            )
            ids_canonical = {d["id"] for d in result_canonical.data["diagrams"]}
            assert deleted in ids_canonical

            # Precedence: an explicit canonical False wins over the legacy True.
            result_precedence = group._handle_query(
                params={
                    "workspace_id": str(workspace.id),
                    "include_outdated": False,
                    "include_deleted": True,
                },
                auth_context=ctx,
                api_key="x",
            )
            ids_precedence = {d["id"] for d in result_precedence.data["diagrams"]}
            assert deleted not in ids_precedence
        finally:
            TenantContext.clear_tenant()


# ---------------------------------------------------------------------------
# Schema validation (Issue #369)
# ---------------------------------------------------------------------------


def test_diagram_create_schema_publishes_diagram_type_enum():
    """#369: diagram.create's `diagram_type` field must document its valid
    values (enum). Valid values are from DiagramType enum: block, flow, context,
    canvas, mermaid."""
    group = DiagramToolGroup()
    schema = next(
        s for s in group.get_tool_schemas() if s["name"] == "diagram.create"
    )["inputSchema"]

    diagram_type_field = schema["properties"]["diagram_type"]
    assert "enum" in diagram_type_field, (
        "diagram_type missing 'enum' field in schema"
    )
    assert diagram_type_field["enum"] == ["block", "canvas", "context", "flow", "mermaid"]


__all__: list[str] = []
