# Reaktionsregeln: Schreibweg-Inventar

Stand: Plan Task 5. Massgeblich ist die Test-Fixture
`backend/rest_api/tests/reaction_rules_write_paths.py`; der Vertragstest
`test_reaction_rules_write_contract.py` findet Schreiber per AST-Scan und
scheitert bei nicht gelisteten oder veralteten Eintraegen.

## Regelergebnisse speichern

`ArtifactAttributeGateway.write` verweigert bzw. ueberspringt Attribute mit
`editable="automation"`. Alle angeschlossenen Pfade brauchen deshalb einen
gemeinsamen Regel-Schreiber (Task 6): `outcome.changes` auf Spalte bzw.
`artifact.custom_fields` setzen, ohne Editable-Pruefung. Zusaetzlich in
derselben Transaktion: `outcome.manual_overrides` am `Artifact` speichern,
Kommentare ueber `create_system_comment`, verschachtelte Schreibwege in
`single_run(artifact_id)`.

## Angeschlossen (Task 6-7)

| Schreiber | Task | So landen Regelergebnisse |
|---|---|---|
| `application/artifact_fields_update::update_artifact_fields` | Task 6 | C: seam; run once after the gateway write (see open point 2) |
| `application/artifact_service::ArtifactService.create_artifact` | Task 6 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/artifact_service::ArtifactService.update_artifact` | Task 6 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/requirement_service::RequirementService.create_requirement` | Task 6 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/requirement_service::RequirementService._persist_requirement_update` | Task 6 | A: part of update_requirement, one run |
| `application/requirement_service::RequirementService._apply_custom_fields_update` | Task 6 | A: part of update_requirement, one run |
| `application/requirement_service::RequirementService._apply_parent_update` | Task 6 | A: part of update_requirement, one run |
| `application/requirement_service::RequirementService.set_acceptance_criteria` | Task 6 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/requirement_service::RequirementService.update_acceptance_criterion` | Task 6 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/requirement_service::RequirementService.set_manual_level` | Task 6 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/risk_service::RiskService.create_risk` | Task 6 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/risk_service::RiskService.update_risk` | Task 6 | A: apply_on_write after field assignment, before the service saves; same version |
| `rest_api/views_common::BaseEntityViewSet._apply_artifact_system_fields` | Task 6 | C: hull write outside the typed service; own engine run with the hull names, one transaction with the service write |
| `mcp_server/tools/system_fields::apply_system_fields` | Task 6 | C: hull write outside the typed service; own engine run with the hull names, one transaction with the service write |
| `application/adr_service::AdrService.create_adr` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/adr_service::AdrService.update_adr` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/architecture_service::ArchitectureService.create_architecture_element` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/architecture_service::ArchitectureService.update_architecture_element` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/change_request_service::ChangeRequestService.create_change_request` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/change_request_service::ChangeRequestService.update_change_request` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/document_service::DocumentService.create_document` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/document_service::DocumentService.update_document` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/glossary_service::GlossaryService.create` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/glossary_service::GlossaryService.update` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/goal_service::GoalService.create_version` | Task 7 | B: apply_on_write on the new version; carry manual_overrides over |
| `application/interview_artifact_adapters::_stakeholder_need` | Task 7 | C: hull write outside the typed service; own engine run with the hull names, one transaction with the service write |
| `application/issue_service::IssueService.create_issue` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/issue_service::IssueService.update_issue` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/issue_service::IssueService.assign_issue` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/main_goal_service::MainGoalService._insert_with_next_sequence` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/stakeholder_need_service::StakeholderNeedService.create` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/stakeholder_need_service::StakeholderNeedService.update` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/test_plan_service::TestPlanService.create_test_plan` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/test_plan_service::TestPlanService.update_test_plan` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/test_service::TestService.create_test_case` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/test_service::TestService.update_test_case` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/test_service::TestService.update_test_status` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/test_service::TestService.mark_reviewed` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/work_item_service::WorkItemService.create_work_item` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `application/work_item_service::WorkItemService.update_work_item` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `application/work_item_service::WorkItemService.set_progress` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `diagram/manager::DiagramManager.create_diagram` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `diagram/manager::DiagramManager.update_diagram` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `icd/icd_manager::IcdManager.create_icd` | Task 7 | B: apply_on_write after insert, same transaction; rule writer saves, no extra version |
| `icd/icd_manager::IcdManager.update_icd` | Task 7 | A: apply_on_write after field assignment, before the service saves; same version |
| `icd/icd_manager::_apply_custom_fields` | Task 7 | A: part of IcdManager create/update, one run |

## Ausnahmen

| Begruendung | Schreiber |
|---|---|
| Import runs no rules (spec 4.1/4.6); 'recompute now' job instead. | `application/import_service::_create_entity_pair`, `application/import_service::ImportService._update_rows`, `application/import_service::ImportService._reconcile_not_in_source`, `application/reqif_import_service::ReqifImportService._apply_artifact_external_identity`, `application/reqif_import_service::ReqifImportService._create_spec_object`, `application/reqif_import_service::ReqifImportService._ensure_relation_link`, `application/reqif_import_service::ReqifImportService._resolve_spec_object_target`, `application/reqif_import_service::ReqifImportService._upsert_spec_object`, `application/workspace_snapshot_service::WorkspaceSnapshotService._copy_extra_relations`, `application/workspace_snapshot_service::WorkspaceSnapshotService._import_into_target`, `application/workspace_snapshot_service::WorkspaceSnapshotService._reconcile_absent_rows`, `application/workspace_snapshot_service::WorkspaceSnapshotService._target_values`, `application/workspace_snapshot_service::WorkspaceSnapshotService._update_row` |
| Attribute migration runs no rules (spec 4.1/4.6). | `application/attribute_migration_service::AttributeMigrationService._persist`, `application/attribute_migration_service::AttributeMigrationService._restore_definition_snapshot`, `application/attribute_migration_service::AttributeMigrationService._restore_snapshot` |
| Baseline rollback restores recorded values verbatim (spec 4.1). | `application/baseline_rollback_service::BaselineRollbackService._write_hull_fields` |
| Operator seed, backfill or repair command; not a user write. | `application/management/commands/migrate_se_docs::Command._apply_parents`, `application/management/commands/repair_architecture_cycles::Command.handle`, `application/management/commands/repair_risk_severity_attribute::Command._apply_artifact`, `auth_tenancy/management/commands/seed_toothbrush::_create_stakeholder_needs`, `auth_tenancy/management/commands/seed_toothbrush::_flush_acceptance_criteria_items`, `auth_tenancy/management/commands/seed_toothbrush::_write_system_fields_bulk`, `auth_tenancy/management/commands/seed_toothbrush::backfill_se_attributes`, `persistence/management/commands/check_artifact_backing::Command._backfill`, `persistence/testcase_type_normalization::normalize_testcase_artifact_types`, `persistence/testcase_type_normalization::restore_testcase_artifact_type_tags`, `persistence/artifact_backing::ensure_artifact`, `application/embedding_backfill::embed_rows`, `icd/management/commands/repair_icd_contract_lists::Command._repair`, `link_types/migration_ops::migrate_copy_of_links` |
| Tree position only (parent, sort key); no defined attribute value. | `application/artifact_service::ArtifactService.move`, `application/artifact_service::assign_sort_keys_in_order`, `application/artifact_service::ensure_sibling_keys` |
| System-maintained bookkeeping, not a client-editable attribute. | `application/requirement_service::RequirementService._generate_and_store_embedding`, `application/change_impact_disposition_service::ChangeImpactDispositionService.adopt_finding`, `application/change_impact_disposition_service::ChangeImpactDispositionService.waive_truncated_impact`, `application/change_impact_summary::generate_summary`, `application/change_request_service::ChangeRequestService._link_baseline_if_enabled`, `application/change_request_service::ChangeRequestService.set_affected_items`, `application/document_projection_service::DocumentProjectionService.adopt`, `application/document_projection_service::DocumentProjectionService.confirm`, `application/release_service::ReleaseService._stamp_release`, `application/tier_compute::recompute_workspace_tiers`, `application/tier_ladder_service::TierLadderService.replace`, `application/trace_link_service::TraceLinkService._flag_suspect_artifacts`, `application/trace_link_service::TraceLinkService.allocate`, `application/trace_link_service::TraceLinkService.deallocate`, `application/work_item_service::WorkItemService._bump_version` |
| Workflow state write; rules run through the transition hook (Task 8). | `application/change_request_service::ChangeRequestService.transition_status`, `application/document_service::DocumentService.transition_status`, `application/work_item_service::WorkItemService.transition`, `workflow/services::_set_lifecycle_status` |
| Soft delete or restore of the lifecycle; covered by the delete cells. | `application/work_item_service::WorkItemService.delete_work_item`, `application/work_item_service::WorkItemService.restore_work_item`, `icd/services::delete_icd` |
| Saves a row that is not a rule item type (the scan matches names). | `application/group_service::GroupService.create`, `application/interview_session_service::InterviewSessionMixin._start_single_session`, `application/settings_service::_LlmSettingsOps.update`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.ensure_sections`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.reinitialize`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.update`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.ensure_sections`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.reset`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.update`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.flip_enforcement`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.patch_global`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.patch_workspace`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.replace_global`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.replace_workspace`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.reset_workspace`, `icd/icd_parameter_service::IcdParameterService._record_parameter_change`, `workflow/definition_store::WorkflowDefinitionStore.validate_and_persist_custom`, `workflow/global_definition_store::GlobalWorkflowDefinitionStore._persist` |

## Indirekte Pfade (keine eigene Persistenz)

| Pfad | Abdeckung |
|---|---|
| REST- und MCP-Create/Update, `ArtifactViewSet` | ueber Service bzw. Seam |
| `capture_update`, Suggestion-Apply, Interview-Formalisierung | ueber typisierte Services / `update_artifact_fields` |
| AI-Ableitung, Architecture-Decompose, Requirement-Derive/-Decompose | ueber typisierte Create-Services |
| `bulk_update_service` (Update) | ueber Seam bzw. typisierte Services; `block` trifft nur das Item |
| `bulk_transition`, Transition-Endpunkte, MCP `artifact.transition`, Review-Tools | `workflow.services` Hook (Task 8) |
| Workspace-Clone / Snapshot / Transfer | Ausnahme Import (Snapshot-Writer oben) |

## Loeschpfade (Task 6: Requirement, Risk, generisch; Task 7: Rest)

Der Scan erkennt Loeschen nicht; die `delete`-Zellen des Vertragstests decken es ab.
`ArtifactService.delete_artifact`, `delete_requirement`, `delete_risk`,
`delete_adr`, `delete_architecture_element`, `delete_change_request`,
`delete_document`, `GlossaryService.delete`, `delete_issue`,
`StakeholderNeedService.delete`, `delete_test_plan`, `delete_test_case`,
`delete_work_item`, `diagram.services.delete_diagram`, `icd.services.delete_icd`.

## Offene Punkte fuer Task 6

1. `ATOMIC_REQUESTS` ist aus. Pfad-C-Schreiber laufen nach dem Service-Write;
   ein `block` dort laesst sonst den ersten Write stehen. Gemeinsame
   Transaktion noetig.
2. `single_run` laesst den ersten Lauf gewinnen. Ruft ein Seam erst den
   typisierten Service und schreibt danach Hull-/Extended-Werte, sieht der
   einzige Lauf diese Werte nicht. Der aeussere Pfad braucht den Lauf nach dem
   letzten Write (Engine oder Aufrufreihenfolge anpassen).

## Grenzen des Scans

Namensbasiert: `.save()` auf bekannten Variablennamen, `objects`-Writes auf
Artefakt-Modellen, Gateway-`write`, `custom_fields`-Zuweisung. Ein `.save()`
auf einer anders benannten Variable faellt nicht auf.
