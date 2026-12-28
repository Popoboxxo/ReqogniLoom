"""Writer inventory for reaction rules (SPEC-reaction-rules 4.1, AC-09).

Every production function that persists artifact data is listed here exactly
once: in :data:`CONNECTED` (it has to run the rules) or in :data:`EXCEPTIONS`
(it does not, with the reason). ``test_reaction_rules_write_contract.py`` fails
on an unlisted or stale entry. How each path stores rule results is recorded in
``docs/superpowers/plans/2026-12-22-reaktionsregeln-write-path-inventory.md``.

Pattern: ``mcp_server.tests.entity_surface_matrix.REST_ONLY_BY_DESIGN``.
"""

from __future__ import annotations

#: Tasks that have not connected their paths yet. A task removes its own line;
#: its strict xfail parametrizations then have to pass.
PENDING_TASKS: frozenset[str] = frozenset()


def _each(module: str, *qualnames: str) -> tuple[str, ...]:
    return tuple(f"{module}.py::{name}" for name in qualnames)


#: writer -> plan task that connects it.
CONNECTED: dict[str, str] = {
    **dict.fromkeys(
        (
            *_each("application/artifact_fields_update", "update_artifact_fields"),
            *_each(
                "application/artifact_service",
                "ArtifactService.create_artifact",
                "ArtifactService.update_artifact",
            ),
            *_each(
                "application/requirement_service",
                "RequirementService.create_requirement",
                "RequirementService._persist_requirement_update",
                "RequirementService._apply_custom_fields_update",
                "RequirementService._apply_parent_update",
                "RequirementService.set_acceptance_criteria",
                "RequirementService.update_acceptance_criterion",
                "RequirementService.set_manual_level",
            ),
            *_each(
                "application/risk_service",
                "RiskService.create_risk",
                "RiskService.update_risk",
            ),
            *_each(
                "rest_api/views_common",
                "BaseEntityViewSet._apply_artifact_system_fields",
            ),
            *_each("mcp_server/tools/system_fields", "apply_system_fields"),
        ),
        "Task 6",
    ),
    **dict.fromkeys(
        (
            *_each(
                "application/adr_service",
                "AdrService.create_adr",
                "AdrService.update_adr",
            ),
            *_each(
                "application/architecture_service",
                "ArchitectureService.create_architecture_element",
                "ArchitectureService.update_architecture_element",
            ),
            *_each(
                "application/change_request_service",
                "ChangeRequestService.create_change_request",
                "ChangeRequestService.update_change_request",
            ),
            *_each(
                "application/document_service",
                "DocumentService.create_document",
                "DocumentService.update_document",
            ),
            *_each(
                "application/glossary_service",
                "GlossaryService.create",
                "GlossaryService.update",
            ),
            *_each("application/goal_service", "GoalService.create_version"),
            *_each(
                "application/interview_artifact_adapters",
                "_stakeholder_need",
            ),
            *_each(
                "application/issue_service",
                "IssueService.create_issue",
                "IssueService.update_issue",
                "IssueService.assign_issue",
            ),
            *_each(
                "application/main_goal_service",
                "MainGoalService._insert_with_next_sequence",
            ),
            *_each(
                "application/stakeholder_need_service",
                "StakeholderNeedService.create",
                "StakeholderNeedService.update",
            ),
            *_each(
                "application/test_plan_service",
                "TestPlanService.create_test_plan",
                "TestPlanService.update_test_plan",
            ),
            *_each(
                "application/test_service",
                "TestService.create_test_case",
                "TestService.update_test_case",
                "TestService.update_test_status",
                "TestService.mark_reviewed",
            ),
            *_each(
                "application/work_item_service",
                "WorkItemService.create_work_item",
                "WorkItemService.update_work_item",
                "WorkItemService.set_progress",
            ),
            *_each(
                "diagram/manager",
                "DiagramManager.create_diagram",
                "DiagramManager.update_diagram",
            ),
            *_each(
                "icd/icd_manager",
                "IcdManager.create_icd",
                "IcdManager.update_icd",
                "_apply_custom_fields",
            ),
        ),
        "Task 7",
    ),
    # The workflow transition hook (transition/outdate/reactivate) is the one
    # seam these paths run through; restore_work_item calls reactivate.
    **dict.fromkeys(
        _each("application/work_item_service", "WorkItemService.restore_work_item"),
        "Task 8",
    ),
}

_IMPORT = "Import runs no rules (spec 4.1/4.6); 'recompute now' job instead."
_MIGRATION = "Attribute migration runs no rules (spec 4.1/4.6)."
_MAINTENANCE = "Operator seed, backfill or repair command; not a user write."
_STRUCTURE = "Tree position only (parent, sort key); no defined attribute value."
_DERIVED = "System-maintained bookkeeping, not a client-editable attribute."
_WORKFLOW = "Workflow state write; rules run through the transition hook (Task 8)."
_DELETE = "Soft delete of the lifecycle; covered by the delete cells."
_RULES = "Saves what the rules decided; running them again would recurse."
_NOT_ARTIFACT = "Saves a row that is not a rule item type (the scan matches names)."


#: (reason, writers that run no rules of their own for that reason)
_EXCEPTION_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        _IMPORT,
        (
            *_each(
                "application/import_service",
                "_create_entity_pair",
                "ImportService._update_rows",
                "ImportService._reconcile_not_in_source",
            ),
            *_each(
                "application/reqif_import_service",
                "ReqifImportService._apply_artifact_external_identity",
                "ReqifImportService._apply_hierarchy.walk",
                "ReqifImportService._apply_spec_object_values",
                "ReqifImportService._create_spec_object",
                "ReqifImportService._ensure_relation_link",
                "ReqifImportService._resolve_spec_object_target",
                "ReqifImportService._upsert_spec_object",
            ),
            *_each(
                "application/workspace_snapshot_service",
                "WorkspaceSnapshotService._copy_extra_relations",
                "WorkspaceSnapshotService._import_into_target",
                "WorkspaceSnapshotService._reconcile_absent_rows",
                "WorkspaceSnapshotService._target_values",
                "WorkspaceSnapshotService._update_row",
            ),
        ),
    ),
    (
        _MIGRATION,
        _each(
            "application/attribute_migration_service",
            "AttributeMigrationService._persist",
            "AttributeMigrationService._restore_definition_snapshot",
            "AttributeMigrationService._restore_snapshot",
        ),
    ),
    (
        # It also calls connected services; ``writes.rules_off`` keeps those silent.
        "Baseline rollback restores recorded values verbatim (spec 4.1).",
        _each(
            "application/baseline_rollback_service",
            "BaselineRollbackService._write_hull_fields",
            # #1707 follow-up: the manual-override marker of a restored Risk
            # severity is re-derived here, inside the same suspended
            # ``_restore_item`` transaction -- it is restoration bookkeeping,
            # not a client write.
            "BaselineRollbackService._sync_risk_severity_override",
        ),
    ),
    (
        _MAINTENANCE,
        (
            *_each(
                "application/management/commands/audit_orphan_artifacts",
                "Command.handle",
            ),
            *_each(
                "application/management/commands/migrate_se_docs",
                "Command._apply_parents",
            ),
            *_each(
                "application/management/commands/repair_architecture_cycles",
                "Command.handle",
            ),
            *_each(
                "application/management/commands/repair_risk_severity_attribute",
                "Command._apply_artifact",
            ),
            *_each(
                "auth_tenancy/management/commands/seed_toothbrush",
                "_create_stakeholder_needs",
                "_flush_acceptance_criteria_items",
                "_write_system_fields_bulk",
                "backfill_se_attributes",
            ),
            *_each(
                "persistence/management/commands/check_artifact_backing",
                "Command._backfill",
            ),
            *_each(
                "persistence/testcase_type_normalization",
                "normalize_testcase_artifact_types",
                "restore_testcase_artifact_type_tags",
            ),
            *_each("persistence/artifact_backing", "ensure_artifact"),
            *_each("application/embedding_backfill", "embed_rows"),
            *_each("icd/management/commands/repair_icd_contract_lists", "Command._repair"),
            *_each("link_types/migration_ops", "migrate_copy_of_links"),
        ),
    ),
    (
        _STRUCTURE,
        _each(
            "application/artifact_service",
            "ArtifactService.move",
            "assign_sort_keys_in_order",
            "ensure_sibling_keys",
            # Computes or rebalances sibling sort keys; only tree position is written.
            "append_sort_key",
        ),
    ),
    (
        _DERIVED,
        (
            *_each(
                "application/requirement_service",
                "RequirementService._generate_and_store_embedding",
            ),
            *_each(
                "application/change_impact_disposition_service",
                "ChangeImpactDispositionService.adopt_finding",
                "ChangeImpactDispositionService.waive_truncated_impact",
            ),
            *_each("application/change_impact_summary", "generate_summary"),
            *_each(
                "application/change_request_service",
                "ChangeRequestService._link_baseline_if_enabled",
                "ChangeRequestService.set_affected_items",
                # CCB impact-row metadata; the detected write is the CR version bump.
                "ChangeRequestService.update_affected_item",
            ),
            *_each(
                "application/document_projection_service",
                "DocumentProjectionService.adopt",
                "DocumentProjectionService.confirm",
            ),
            *_each("application/release_service", "ReleaseService._stamp_release"),
            *_each("application/tier_compute", "recompute_workspace_tiers"),
            *_each("application/tier_ladder_service", "TierLadderService.replace"),
            *_each(
                "application/trace_link_service",
                "TraceLinkService._flag_suspect_artifacts",
                "TraceLinkService.allocate",
                "TraceLinkService.deallocate",
            ),
            *_each("application/work_item_service", "WorkItemService._bump_version"),
        ),
    ),
    (
        _WORKFLOW,
        (
            *_each(
                "application/change_request_service",
                "ChangeRequestService.transition_status",
            ),
            *_each("application/document_service", "DocumentService.transition_status"),
            *_each("application/work_item_service", "WorkItemService.transition"),
            *_each("workflow/services", "_set_lifecycle_status"),
        ),
    ),
    (
        _DELETE,
        (
            *_each(
                "application/work_item_service",
                "WorkItemService.delete_work_item",
            ),
            *_each("icd/services", "delete_icd"),
        ),
    ),
    (
        _RULES,
        _each(
            "application/reaction_rules/runner",
            "_store",
        )
        + _each("application/reaction_rules/jobs", "_persist_outcome"),
    ),
    (
        _NOT_ARTIFACT,
        (
            *_each("application/group_service", "GroupService.create"),
            *_each("application/reaction_rules/jobs", "_enqueue_job"),
            *_each(
                "application/interview_session_service",
                "InterviewSessionMixin._start_single_session",
            ),
            *_each("application/settings_service", "_LlmSettingsOps.update"),
            *_each(
                "attribute_definitions/global_definition_store",
                "GlobalAttributeDefinitionStore.ensure_sections",
                "GlobalAttributeDefinitionStore.reinitialize",
                "GlobalAttributeDefinitionStore.update",
            ),
            *_each(
                "attribute_definitions/workspace_definition_store",
                "WorkspaceAttributeDefinitionStore.ensure_sections",
                "WorkspaceAttributeDefinitionStore.reset",
                "WorkspaceAttributeDefinitionStore.update",
            ),
            *_each(
                "auth_tenancy/services/permission_definition",
                "PermissionDefinitionService.flip_enforcement",
                "PermissionDefinitionService.patch_global",
                "PermissionDefinitionService.patch_workspace",
                "PermissionDefinitionService.replace_global",
                "PermissionDefinitionService.replace_workspace",
                "PermissionDefinitionService.reset_workspace",
            ),
            *_each(
                "icd/icd_parameter_service",
                "IcdParameterService._record_parameter_change",
            ),
            *_each(
                "workflow/definition_store",
                "WorkflowDefinitionStore.validate_and_persist_custom",
            ),
            *_each(
                "workflow/global_definition_store",
                "GlobalWorkflowDefinitionStore._persist",
            ),
        ),
    ),
)

#: writer -> why it runs no rules of its own.
EXCEPTIONS: dict[str, str] = {
    writer: reason for reason, writers in _EXCEPTION_GROUPS for writer in writers
}

#: Exceptions the scan cannot recognise; it only checks that they still exist.
BLIND_SPOTS: frozenset[str] = frozenset(
    {
        # Assigns to ``entity``; the caller saves it.
        "application/reqif_import_service.py::ReqifImportService._apply_spec_object_values",
        # ``orphans.update(...)`` on a queryset variable.
        "application/management/commands/audit_orphan_artifacts.py::Command.handle",
    }
)

#: Management commands whose manager calls legitimately have no ``AuthContext``
#: (operator maintenance; the command sets only the tenant context per row).
#: Every other command caller must pass ``ctx``.
COMMAND_CTX_EXCEPTIONS: frozenset[str] = frozenset(
    {
        "diagram/management/commands/convert_canvas_to_node_graph.py",
    }
)

#: Transport function (``module::Class.method``) -> task that puts its service
#: call and the system-field write into one ``rule_write`` block.
SYSTEM_FIELD_CALLERS: dict[str, str] = {
    "mcp_server/tools/architecture.py::ArchitectureToolGroup._handle_create": "Task 7",
    "mcp_server/tools/architecture.py::ArchitectureToolGroup._handle_update": "Task 7",
    "mcp_server/tools/generic.py::GenericCrudToolGroup._handle_create": "Task 6",
    "mcp_server/tools/generic.py::GenericCrudToolGroup._handle_update": "Task 6",
    "mcp_server/tools/goals.py::GoalToolGroup._handle_create": "Task 7",
    "mcp_server/tools/goals.py::GoalToolGroup._handle_create_version": "Task 7",
    "mcp_server/tools/goals.py::GoalToolGroup._handle_update": "Task 7",
    "mcp_server/tools/icd.py::IcdToolGroup._handle_create": "Task 7",
    "mcp_server/tools/icd.py::IcdToolGroup._handle_update": "Task 7",
    "mcp_server/tools/needs.py::StakeholderNeedsToolGroup._handle_create": "Task 7",
    "mcp_server/tools/needs.py::StakeholderNeedsToolGroup._handle_update": "Task 7",
    "mcp_server/tools/requirements.py::RequirementsToolGroup._handle_create": "Task 6",
    "mcp_server/tools/requirements.py::RequirementsToolGroup._handle_update": "Task 6",
    "mcp_server/tools/tests.py::McpTestToolGroup._handle_create": "Task 7",
    "mcp_server/tools/tests.py::McpTestToolGroup._handle_update": "Task 7",
    "rest_api/icd_views.py::IcdViewSet.create": "Task 7",
    "rest_api/icd_views.py::IcdViewSet.partial_update": "Task 7",
    "rest_api/views_catalog.py::GlossaryTermViewSet.create": "Task 7",
    "rest_api/views_catalog.py::GlossaryTermViewSet.partial_update": "Task 7",
    "rest_api/views_entity_core.py::ArchitectureElementViewSet.create": "Task 7",
    "rest_api/views_entity_core.py::ArchitectureElementViewSet.partial_update": "Task 7",
    "rest_api/views_entity_core.py::RequirementViewSet.create": "Task 6",
    "rest_api/views_entity_core.py::RequirementViewSet.partial_update": "Task 6",
    "rest_api/views_entity_core.py::StakeholderNeedViewSet.create": "Task 7",
    "rest_api/views_entity_core.py::StakeholderNeedViewSet.partial_update": "Task 7",
    "rest_api/views_entity_core.py::TestCaseViewSet.create": "Task 7",
    "rest_api/views_entity_core.py::TestCaseViewSet.partial_update": "Task 7",
    "rest_api/views_governance.py::AdrViewSet.create": "Task 7",
    "rest_api/views_governance.py::AdrViewSet.partial_update": "Task 7",
    "rest_api/views_governance.py::ChangeRequestViewSet.create": "Task 7",
    "rest_api/views_governance.py::ChangeRequestViewSet.partial_update": "Task 7",
    "rest_api/views_governance.py::GoalViewSet.create": "Task 7",
    "rest_api/views_governance.py::IssueViewSet.create": "Task 7",
    "rest_api/views_governance.py::IssueViewSet.partial_update": "Task 7",
    "rest_api/views_governance.py::RiskViewSet.create": "Task 6",
    "rest_api/views_governance.py::RiskViewSet.partial_update": "Task 6",
    "rest_api/views_governance.py::TestPlanViewSet.create": "Task 7",
    "rest_api/views_governance.py::TestPlanViewSet.partial_update": "Task 7",
}
