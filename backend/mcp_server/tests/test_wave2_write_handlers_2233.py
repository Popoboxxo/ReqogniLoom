"""Happy-path handler tests for the wave-2 write tools (#2233).

Each family gets one direct ``BaseToolGroup.execute_tool`` call with the
underlying Layer-2 callable patched, so the test proves the handler's contract
(required parameters, the service it delegates to, the response envelope)
without a database. The dispatcher/fence half lives in
``test_wave2_write_parity_2233.py``.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from auth_tenancy.context import AuthContext, AuthMethod

pytestmark = pytest.mark.django_db


def _ctx(roles=("editor",), actor_type="user") -> AuthContext:
    return AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=roles,
        auth_method=AuthMethod.BEARER_TOKEN,
        actor_type=actor_type,
    )


def _admin_ctx() -> AuthContext:
    return _ctx(roles=("admin",))


def _run(group, tool_name: str, params: dict, ctx: AuthContext | None = None):
    return group.execute_tool(
        tool_name, params, ctx or _ctx(), api_key="reqlo_test"
    )


# ---------------------------------------------------------------------------
# ICD — soft delete/restore and the structured parameters
# ---------------------------------------------------------------------------


def test_icd_outdate_delegates_to_delete_icd() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    ctx = _ctx()
    icd_id = uuid.uuid4()
    with patch("mcp_server.tools.icd.delete_icd") as delete_icd:
        result = _run(
            IcdToolGroup(),
            "icd.outdate",
            {"id": str(icd_id), "change_reason": "obsolete"},
            ctx,
        )

    assert result.success, result.message
    delete_icd.assert_called_once_with(
        icd_id, ctx.tenant_id, ctx=ctx, change_reason="obsolete"
    )
    assert result.data["status"] == "outdated"


def test_icd_reactivate_returns_the_restored_icd() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    icd_id = uuid.uuid4()
    with patch("mcp_server.tools.icd.reactivate_icd") as reactivate, patch(
        "mcp_server.tools.icd._icd_to_dict", return_value={"id": str(icd_id)}
    ):
        result = _run(IcdToolGroup(), "icd.reactivate", {"id": str(icd_id)})

    assert result.success, result.message
    reactivate.assert_called_once()
    assert result.data["icd"]["id"] == str(icd_id)


def test_icd_parameter_create_forwards_the_validated_payload() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    icd_id = uuid.uuid4()
    parameter = SimpleNamespace(id=uuid.uuid4())
    with patch(
        "mcp_server.tools.icd.create_icd_parameter", return_value=parameter
    ) as create, patch(
        "mcp_server.tools.icd._parameter_to_dict", return_value={"id": "p"}
    ):
        result = _run(
            IcdToolGroup(),
            "icd.parameter_create",
            {
                "id": str(icd_id),
                "name": "voltage",
                "data_type": "float",
                "direction": "input",
                "min_value": "0",
                "max_value": "60",
            },
        )

    assert result.success, result.message
    dto = create.call_args.args[0]
    assert dto.icd_id == icd_id
    assert dto.name == "voltage"
    assert str(dto.max_value) == "60"


def test_icd_parameter_create_rejects_an_unknown_enum() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    result = _run(
        IcdToolGroup(),
        "icd.parameter_create",
        {"id": str(uuid.uuid4()), "name": "p", "data_type": "quantum"},
    )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


def test_icd_parameter_update_requires_membership_on_the_named_icd() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    icd_id = uuid.uuid4()
    parameter_id = uuid.uuid4()
    foreign_id = uuid.uuid4()
    with patch(
        "mcp_server.tools.icd.list_icd_parameters",
        return_value=[SimpleNamespace(id=foreign_id)],
    ):
        result = _run(
            IcdToolGroup(),
            "icd.parameter_update",
            {"id": str(icd_id), "parameter_id": str(parameter_id), "unit": "V"},
        )

    assert not result.success
    assert result.error_code == "NOT_FOUND"


def test_icd_parameter_update_delegates_when_the_pair_is_consistent() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    icd_id = uuid.uuid4()
    parameter_id = uuid.uuid4()
    with patch(
        "mcp_server.tools.icd.list_icd_parameters",
        return_value=[SimpleNamespace(id=parameter_id)],
    ), patch(
        "mcp_server.tools.icd.update_icd_parameter",
        return_value=SimpleNamespace(id=parameter_id),
    ) as update, patch(
        "mcp_server.tools.icd._parameter_to_dict", return_value={"id": "p"}
    ):
        result = _run(
            IcdToolGroup(),
            "icd.parameter_update",
            {"id": str(icd_id), "parameter_id": str(parameter_id), "unit": "V"},
        )

    assert result.success, result.message
    assert update.call_args.args[0] == parameter_id


def test_icd_parameter_delete_delegates_after_the_membership_check() -> None:
    from mcp_server.tools.icd import IcdToolGroup

    icd_id = uuid.uuid4()
    parameter_id = uuid.uuid4()
    with patch(
        "mcp_server.tools.icd.list_icd_parameters",
        return_value=[SimpleNamespace(id=parameter_id)],
    ), patch("mcp_server.tools.icd.delete_icd_parameter") as delete:
        result = _run(
            IcdToolGroup(),
            "icd.parameter_delete",
            {"id": str(icd_id), "parameter_id": str(parameter_id)},
        )

    assert result.success, result.message
    delete.assert_called_once()
    assert delete.call_args.args[0] == parameter_id
    assert delete.call_args.kwargs["tenant_id"] is not None


# ---------------------------------------------------------------------------
# document.confirm_projection — the split-out write
# ---------------------------------------------------------------------------


def test_confirm_projection_calls_the_service() -> None:
    from mcp_server.tools.document import DocumentToolGroup

    ctx = _ctx()
    document_id = uuid.uuid4()
    with patch(
        "application.document_projection_service.DocumentProjectionService"
    ) as service:
        result = _run(
            DocumentToolGroup(),
            "document.confirm_projection",
            {"id": str(document_id), "sha256": "a" * 64},
            ctx,
        )

    assert result.success, result.message
    service.return_value.confirm.assert_called_once_with(
        document_id, "a" * 64, ctx
    )
    assert result.data == {"id": str(document_id), "confirmed": True}


def test_projection_status_rejects_the_removed_confirm_argument() -> None:
    from mcp_server.tools.document import DocumentToolGroup

    result = _run(
        DocumentToolGroup(),
        "document.projection_status",
        {
            "workspace_id": str(uuid.uuid4()),
            "files": {},
            "confirm": {"document_id": str(uuid.uuid4()), "sha256": "a" * 64},
        },
    )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# One-tool families
# ---------------------------------------------------------------------------


def test_comment_delete_delegates_to_the_service() -> None:
    from mcp_server.tools.comment import CommentToolGroup

    ctx = _ctx()
    comment_id = uuid.uuid4()
    with patch("mcp_server.tools.comment.CommentService") as service:
        result = _run(CommentToolGroup(), "comment.delete", {"id": str(comment_id)}, ctx)

    assert result.success, result.message
    service.return_value.delete_comment.assert_called_once_with(comment_id, ctx)


def test_milestone_delete_calls_the_service() -> None:
    from mcp_server.tools.milestones import MilestoneToolGroup

    ctx = _ctx()
    milestone_id = uuid.uuid4()
    with patch("mcp_server.tools.milestones.MilestoneService") as service:
        result = _run(
            MilestoneToolGroup(),
            "milestone.delete",
            {"id": str(milestone_id), "expected_version": 2},
            ctx,
        )

    assert result.success, result.message
    service.return_value.delete.assert_called_once_with(
        milestone_id, ctx, change_reason=None, expected_version=2
    )


def test_memory_entry_update_returns_the_new_entry() -> None:
    from mcp_server.tools.memory import MemoryToolGroup

    with patch("mcp_server.tools.memory.MemoryEntryService") as service:
        service.return_value.update.return_value = {"entry_id": "new"}
        result = _run(
            MemoryToolGroup(),
            "memory.entry_update",
            {"entry_id": "entry-1", "content": "corrected"},
        )

    assert result.success, result.message
    assert result.data["entry_id"] == "new"


def test_adr_supersede_delegates_with_the_successor() -> None:
    from application.adr_service import AdrService
    from mcp_server.tools.generic import GenericCrudToolGroup

    ctx = _ctx()
    adr_id = uuid.uuid4()
    successor_id = uuid.uuid4()
    group = GenericCrudToolGroup("adr", AdrService)
    with patch.object(
        AdrService, "transition_status", return_value=SimpleNamespace(id=adr_id)
    ) as transition, patch.object(group, "_to_dict", return_value={"id": str(adr_id)}):
        result = _run(
            group,
            "adr.supersede",
            {
                "id": str(adr_id),
                "superseded_by_id": str(successor_id),
                "change_reason": "replaced",
            },
            ctx,
        )

    assert result.success, result.message
    kwargs = transition.call_args.kwargs
    assert kwargs["superseded_by_id"] == successor_id
    assert transition.call_args.args[1] == "Superseded"
    assert result.data["superseded_by_id"] == str(successor_id)


def test_test_run_update_forwards_only_the_metadata_fields() -> None:
    from application.test_run_service import TestRunService, _UNSET
    from mcp_server.tools.tests import McpTestToolGroup

    run_id = uuid.uuid4()
    group = McpTestToolGroup()
    with patch.object(
        TestRunService, "update_test_run", return_value=SimpleNamespace(id=run_id)
    ) as update, patch(
        "mcp_server.tools.tests._test_run_to_dict", return_value={"id": str(run_id)}
    ):
        result = _run(
            group, "test.run_update", {"run_id": str(run_id), "name": "renamed"}
        )

    assert result.success, result.message
    assert update.call_args.kwargs["name"] == "renamed"
    assert update.call_args.kwargs["tested_artifact_version"] is _UNSET


def test_test_run_update_clears_tested_artifact_version_with_null() -> None:
    """M-2114: explicit null must clear the field, not be treated as omitted."""
    from application.test_run_service import TestRunService
    from mcp_server.tools.tests import McpTestToolGroup

    run_id = uuid.uuid4()
    group = McpTestToolGroup()
    with patch.object(
        TestRunService, "update_test_run", return_value=SimpleNamespace(id=run_id)
    ) as update, patch(
        "mcp_server.tools.tests._test_run_to_dict", return_value={"id": str(run_id)}
    ):
        result = _run(
            group,
            "test.run_update",
            {"run_id": str(run_id), "tested_artifact_version": None},
        )

    assert result.success, result.message
    assert update.call_args.kwargs["tested_artifact_version"] is None


def test_test_run_update_rejects_an_empty_patch() -> None:
    from mcp_server.tools.tests import McpTestToolGroup

    result = _run(
        McpTestToolGroup(), "test.run_update", {"run_id": str(uuid.uuid4())}
    )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# Prompt templates — reset and scoped clear
# ---------------------------------------------------------------------------


def test_prompt_template_reset_calls_the_settings_service() -> None:
    from mcp_server.tools.prompt_template import PromptTemplateToolGroup

    with patch("mcp_server.tools.prompt_template.SettingsService") as service:
        service.return_value.is_valid_prompt_slot.return_value = True
        service.return_value.reset_prompt_template.return_value = SimpleNamespace(
            need_to_sysreq="factory"
        )
        result = _run(
            PromptTemplateToolGroup(),
            "prompt_template.reset",
            {"slot": "need_to_sysreq"},
            _admin_ctx(),
        )

    assert result.success, result.message
    service.return_value.reset_prompt_template.assert_called_once()


def test_prompt_template_reset_rejects_an_unknown_slot() -> None:
    from mcp_server.tools.prompt_template import PromptTemplateToolGroup

    with patch("mcp_server.tools.prompt_template.SettingsService") as service:
        service.return_value.is_valid_prompt_slot.return_value = False
        result = _run(
            PromptTemplateToolGroup(),
            "prompt_template.reset",
            {"slot": "nope"},
            _admin_ctx(),
        )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


def test_prompt_template_slot_delete_clears_the_scope() -> None:
    from mcp_server.tools.prompt_template import PromptTemplateToolGroup

    with patch("mcp_server.tools.prompt_template.SettingsService") as service:
        service.return_value.clear_prompt_slot.return_value = {
            "effective_content": "factory"
        }
        result = _run(
            PromptTemplateToolGroup(),
            "prompt_template.slot_delete",
            {"name": "need_to_sysreq"},
            _admin_ctx(),
        )

    assert result.success, result.message
    assert result.data["deleted"] is True


def test_prompt_template_delete_is_an_alias_of_slot_delete() -> None:
    from mcp_server.tools.prompt_template import PromptTemplateToolGroup

    with patch("mcp_server.tools.prompt_template.SettingsService") as service:
        service.return_value.clear_prompt_slot.return_value = {}
        result = _run(
            PromptTemplateToolGroup(),
            "prompt_template.delete",
            {"name": "need_to_sysreq"},
            _admin_ctx(),
        )

    assert result.success, result.message
    service.return_value.clear_prompt_slot.assert_called_once()


# ---------------------------------------------------------------------------
# Release cascade
# ---------------------------------------------------------------------------


def test_requirement_release_delegates_to_the_release_service() -> None:
    from mcp_server.tools.requirements import RequirementsToolGroup

    requirement_id = uuid.uuid4()
    with patch(
        "mcp_server.tools.requirements.ReleaseService"
    ) as service:
        service.return_value.release_requirement.return_value = {
            "requirement_id": str(requirement_id),
            "released": True,
        }
        result = _run(
            RequirementsToolGroup(),
            "requirement.release",
            {"requirement_id": str(requirement_id), "change_reason": "GA"},
        )

    assert result.success, result.message
    assert result.data["release"]["released"] is True


def test_architecture_release_delegates_to_the_release_service() -> None:
    from mcp_server.tools.architecture import ArchitectureToolGroup

    element_id = uuid.uuid4()
    with patch(
        "mcp_server.tools.architecture.ReleaseService"
    ) as service:
        service.return_value.release_element.return_value = {
            "element_id": str(element_id),
            "elements_released": 1,
        }
        result = _run(
            ArchitectureToolGroup(),
            "architecture.release",
            {"element_id": str(element_id), "change_reason": "GA"},
        )

    assert result.success, result.message
    assert result.data["release"]["elements_released"] == 1


# ---------------------------------------------------------------------------
# Trace links — bulk create + delete
# ---------------------------------------------------------------------------


def test_traceability_bulk_create_link_is_all_or_nothing_per_item() -> None:
    from application.services import TraceLinkService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    ctx = _ctx()
    workspace_id = uuid.uuid4()
    requirement_id = uuid.uuid4()
    element_id = uuid.uuid4()
    group = CrossCuttingToolGroup()
    with patch(
        "application.workspace_lookup.resolve_owning_workspace_id",
        return_value=workspace_id,
    ), patch.object(
        TraceLinkService, "allocate", return_value=SimpleNamespace(id=uuid.uuid4())
    ) as allocate:
        result = _run(
            group,
            "traceability.bulk_create_link",
            {
                "workspace_id": str(workspace_id),
                "items": [
                    {
                        "requirement_id": str(requirement_id),
                        "element_id": str(element_id),
                    }
                ],
            },
            ctx,
        )

    assert result.success, result.message
    allocate.assert_called_once()
    assert result.data["count"] == 1


def test_traceability_bulk_create_link_refuses_a_cross_workspace_item() -> None:
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id = uuid.uuid4()
    with patch(
        "application.workspace_lookup.resolve_owning_workspace_id",
        return_value=uuid.uuid4(),
    ):
        result = _run(
            CrossCuttingToolGroup(),
            "traceability.bulk_create_link",
            {
                "workspace_id": str(workspace_id),
                "items": [
                    {
                        "requirement_id": str(uuid.uuid4()),
                        "element_id": str(uuid.uuid4()),
                    }
                ],
            },
        )

    assert not result.success
    assert result.error_code == "VALIDATION_ERROR"


def test_traceability_delete_link_reports_the_anchor_count() -> None:
    from application.services import TraceLinkService
    from application.base import AnchorsPresentError
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    link_id = uuid.uuid4()
    group = CrossCuttingToolGroup()
    with patch.object(
        TraceLinkService,
        "delete_trace_link",
        side_effect=AnchorsPresentError("anchors", 3),
    ):
        result = _run(
            group, "traceability.delete_link", {"id": str(link_id)}
        )

    assert not result.success
    assert result.error_code == "CONFLICT"
    assert result.details["count"] == 3


# ---------------------------------------------------------------------------
# Diagram canvas strokes
# ---------------------------------------------------------------------------


def test_canvas_strokes_persists_and_returns_the_export() -> None:
    from mcp_server.tools.diagram import DiagramToolGroup

    diagram_id = uuid.uuid4()
    group = DiagramToolGroup()
    with patch(
        "mcp_server.tools.diagram.get_diagram_header"
    ), patch(
        "mcp_server.tools.diagram.resolve_tenant",
        return_value=MagicMock(),
    ), patch(
        "mcp_server.tools.diagram.resolve_user",
        return_value=MagicMock(),
    ), patch(
        "mcp_server.tools.diagram.canvas_auto_save",
        return_value=SimpleNamespace(id=diagram_id),
    ) as save, patch(
        "mcp_server.tools.diagram.get_canvas_diagram",
        return_value=SimpleNamespace(
            diagram_id=diagram_id,
            stroke_data={"strokes": [{"type": "pen"}], "width": 800, "height": 600},
            svg="<svg/>",
            version=SimpleNamespace(version_number=2),
            canvas_json=None,
        ),
    ):
        result = _run(
            group,
            "diagram.canvas_strokes",
            {"id": str(diagram_id), "strokes": [{"type": "pen"}]},
        )

    assert result.success, result.message
    assert save.call_args.kwargs["diagram_id"] == diagram_id
    assert result.data["version_number"] == 2


# ---------------------------------------------------------------------------
# Generic artifact CRUD
# ---------------------------------------------------------------------------


def _artifact_stub() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        artifact_type="generic",
        parent_id=None,
        sort_key="a0",
        custom_fields={},
        version=1,
        created_at=None,
        modified_at=None,
    )


def test_artifact_create_delegates_to_the_service() -> None:
    from application.services import ArtifactService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    workspace_id = uuid.uuid4()
    with patch.object(
        ArtifactService, "create_artifact", return_value=_artifact_stub()
    ) as create:
        result = _run(
            CrossCuttingToolGroup(),
            "artifact.create",
            {"workspace_id": str(workspace_id)},
        )

    assert result.success, result.message
    assert create.call_args.kwargs["workspace_id"] == workspace_id


def test_artifact_update_delegates_to_the_service() -> None:
    from application.services import ArtifactService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    artifact_id = uuid.uuid4()
    with patch.object(
        ArtifactService, "update_artifact", return_value=_artifact_stub()
    ) as update:
        result = _run(
            CrossCuttingToolGroup(),
            "artifact.update",
            {"artifact_id": str(artifact_id), "custom_fields": {"k": "v"}},
        )

    assert result.success, result.message
    assert update.call_args.kwargs["artifact_id"] == artifact_id
    assert update.call_args.kwargs["custom_fields"] == {"k": "v"}


def test_artifact_delete_delegates_and_maps_the_agent_guard() -> None:
    from application.services import ArtifactService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup
    from workflow.services import WorkflowTransitionError
    from workflow.transition_validator import EC_AGENT_SELF_CONFIRM

    artifact_id = uuid.uuid4()
    group = CrossCuttingToolGroup()
    guarded = WorkflowTransitionError(
        EC_AGENT_SELF_CONFIRM, "agents may not discard their own proposal"
    )
    with patch.object(ArtifactService, "delete_artifact", side_effect=guarded):
        result = _run(
            group, "artifact.delete", {"artifact_id": str(artifact_id)}
        )

    assert not result.success
    assert result.error_code == "PERMISSION_DENIED"


def test_artifact_delete_succeeds_for_a_normal_delete() -> None:
    from application.services import ArtifactService
    from mcp_server.tools.cross_cutting import CrossCuttingToolGroup

    artifact_id = uuid.uuid4()
    with patch.object(ArtifactService, "delete_artifact", return_value=None):
        result = _run(
            CrossCuttingToolGroup(), "artifact.delete", {"artifact_id": str(artifact_id)}
        )

    assert result.success, result.message
    assert result.data["deleted"] is True
