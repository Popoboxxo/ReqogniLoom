# Reaktionsregeln: Schreibweg-Inventar

Stand: Plan Task 6. Massgeblich ist die Test-Fixture
`backend/rest_api/tests/reaction_rules_write_paths.py`; der Vertragstest
`test_reaction_rules_write_contract.py` findet Schreiber per AST-Scan und
scheitert bei nicht gelisteten oder veralteten Eintraegen.

## Regelergebnisse speichern

Alle angeschlossenen Pfade nutzen denselben Mechanismus
(`application/reaction_rules/writes.py`, Speichern in `runner.py`):

1. `rule_write()` klammert den Schreibvorgang: eine Transaktion; die Regeln
   laufen einmal je Item am Ende des aeussersten Blocks. Verschachtelte Bloecke
   gehoeren zum aeusseren.
2. `note_write(ctx, item, typ, vorher, gesendet)` meldet einen gespeicherten
   Write. Ausserhalb eines Blocks tut es nichts.
3. Der Runner speichert `outcome.changes` auf Spalte bzw.
   `artifact.custom_fields` (nicht ueber `ArtifactAttributeGateway.write`, das
   `editable="automation"` ablehnt), `manual_overrides` und Kommentare. Die vom
   Write angelegte Revision wird ergaenzt, keine zweite angelegt.

Ein neuer Typ (Task 7): Service-Methoden mit `@rule_write()` und `note_write`
versehen, REST-/MCP-Handler in `with rule_write(sent=sent_names(...))` setzen
(Service-Aufruf **und** Systemfelder; Fehler erst ausserhalb des Blocks in eine
Antwort umwandeln, sonst wird committet), `before_delete` in den Loeschpfad,
Probes in `reaction_rules_probes.py` eintragen.

## Angeschlossen (Task 6-7)

| Schreiber | Task | So landen Regelergebnisse |
|---|---|---|
| `application/artifact_fields_update::update_artifact_fields` | Task 6 | seam block around typed service and gateway write; one run at its end |
| `application/artifact_service::ArtifactService.create_artifact` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/artifact_service::ArtifactService.update_artifact` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/requirement_service::RequirementService.create_requirement` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/requirement_service::RequirementService._persist_requirement_update` | Task 6 | part of update_requirement, one run |
| `application/requirement_service::RequirementService._apply_custom_fields_update` | Task 6 | part of update_requirement, one run |
| `application/requirement_service::RequirementService._apply_parent_update` | Task 6 | part of update_requirement, one run |
| `application/requirement_service::RequirementService.set_acceptance_criteria` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/requirement_service::RequirementService.update_acceptance_criterion` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/requirement_service::RequirementService.set_manual_level` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/risk_service::RiskService.create_risk` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `application/risk_service::RiskService.update_risk` | Task 6 | `@rule_write` + `note_write`; one run at the end of the outermost `rule_write` block |
| `rest_api/views_common::BaseEntityViewSet._apply_artifact_system_fields` | Task 6 | system-field write is noted; the caller's block covers it and the service write |
| `mcp_server/tools/system_fields::apply_system_fields` | Task 6 | system-field write is noted; the caller's block covers it and the service write |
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
| Import runs no rules (spec 4.1/4.6); 'recompute now' job instead. | `application/import_service::_create_entity_pair`, `application/import_service::ImportService._update_rows`, `application/import_service::ImportService._reconcile_not_in_source`, `application/reqif_import_service::ReqifImportService._apply_artifact_external_identity`, `application/reqif_import_service::ReqifImportService._apply_hierarchy.walk`, `application/reqif_import_service::ReqifImportService._apply_spec_object_values`, `application/reqif_import_service::ReqifImportService._create_spec_object`, `application/reqif_import_service::ReqifImportService._ensure_relation_link`, `application/reqif_import_service::ReqifImportService._resolve_spec_object_target`, `application/reqif_import_service::ReqifImportService._upsert_spec_object`, `application/workspace_snapshot_service::WorkspaceSnapshotService._copy_extra_relations`, `application/workspace_snapshot_service::WorkspaceSnapshotService._import_into_target`, `application/workspace_snapshot_service::WorkspaceSnapshotService._reconcile_absent_rows`, `application/workspace_snapshot_service::WorkspaceSnapshotService._target_values`, `application/workspace_snapshot_service::WorkspaceSnapshotService._update_row` |
| Attribute migration runs no rules (spec 4.1/4.6). | `application/attribute_migration_service::AttributeMigrationService._persist`, `application/attribute_migration_service::AttributeMigrationService._restore_definition_snapshot`, `application/attribute_migration_service::AttributeMigrationService._restore_snapshot` |
| Baseline rollback restores recorded values verbatim (spec 4.1). It also calls connected services (`_restore_item`, `_reactivate_if_outdated`, `_recreate_links`); `rules_off()` keeps them silent, tested by `test_apply_runs_no_reaction_rules`. | `application/baseline_rollback_service::BaselineRollbackService._write_hull_fields` |
| Operator seed, backfill or repair command; not a user write. | `application/management/commands/audit_orphan_artifacts::Command.handle`, `application/management/commands/migrate_se_docs::Command._apply_parents`, `application/management/commands/repair_architecture_cycles::Command.handle`, `application/management/commands/repair_risk_severity_attribute::Command._apply_artifact`, `auth_tenancy/management/commands/seed_toothbrush::_create_stakeholder_needs`, `auth_tenancy/management/commands/seed_toothbrush::_flush_acceptance_criteria_items`, `auth_tenancy/management/commands/seed_toothbrush::_write_system_fields_bulk`, `auth_tenancy/management/commands/seed_toothbrush::backfill_se_attributes`, `persistence/management/commands/check_artifact_backing::Command._backfill`, `persistence/testcase_type_normalization::normalize_testcase_artifact_types`, `persistence/testcase_type_normalization::restore_testcase_artifact_type_tags`, `persistence/artifact_backing::ensure_artifact`, `application/embedding_backfill::embed_rows`, `icd/management/commands/repair_icd_contract_lists::Command._repair`, `link_types/migration_ops::migrate_copy_of_links` |
| Tree position only (parent, sort key); no defined attribute value. | `application/artifact_service::ArtifactService.move`, `application/artifact_service::assign_sort_keys_in_order`, `application/artifact_service::ensure_sibling_keys` |
| System-maintained bookkeeping, not a client-editable attribute. | `application/requirement_service::RequirementService._generate_and_store_embedding`, `application/change_impact_disposition_service::ChangeImpactDispositionService.adopt_finding`, `application/change_impact_disposition_service::ChangeImpactDispositionService.waive_truncated_impact`, `application/change_impact_summary::generate_summary`, `application/change_request_service::ChangeRequestService._link_baseline_if_enabled`, `application/change_request_service::ChangeRequestService.set_affected_items`, `application/document_projection_service::DocumentProjectionService.adopt`, `application/document_projection_service::DocumentProjectionService.confirm`, `application/release_service::ReleaseService._stamp_release`, `application/tier_compute::recompute_workspace_tiers`, `application/tier_ladder_service::TierLadderService.replace`, `application/trace_link_service::TraceLinkService._flag_suspect_artifacts`, `application/trace_link_service::TraceLinkService.allocate`, `application/trace_link_service::TraceLinkService.deallocate`, `application/work_item_service::WorkItemService._bump_version` |
| Workflow state write; rules run through the transition hook (Task 8). | `application/change_request_service::ChangeRequestService.transition_status`, `application/document_service::DocumentService.transition_status`, `application/work_item_service::WorkItemService.transition`, `workflow/services::_set_lifecycle_status` |
| Soft delete of the lifecycle; covered by the delete cells. | `application/work_item_service::WorkItemService.delete_work_item`, `icd/services::delete_icd` |
| Lifecycle restore; no contract cell exists for reactivate yet. The hook and its cell belong to Task 8. | `application/work_item_service::WorkItemService.restore_work_item` |
| Saves what the rules decided; running them again would recurse. | `application/reaction_rules/runner::_store` |
| Saves a row that is not a rule item type (the scan matches names). | `application/group_service::GroupService.create`, `application/interview_session_service::InterviewSessionMixin._start_single_session`, `application/settings_service::_LlmSettingsOps.update`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.ensure_sections`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.reinitialize`, `attribute_definitions/global_definition_store::GlobalAttributeDefinitionStore.update`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.ensure_sections`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.reset`, `attribute_definitions/workspace_definition_store::WorkspaceAttributeDefinitionStore.update`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.flip_enforcement`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.patch_global`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.patch_workspace`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.replace_global`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.replace_workspace`, `auth_tenancy/services/permission_definition::PermissionDefinitionService.reset_workspace`, `icd/icd_parameter_service::IcdParameterService._record_parameter_change`, `workflow/definition_store::WorkflowDefinitionStore.validate_and_persist_custom`, `workflow/global_definition_store::GlobalWorkflowDefinitionStore._persist` |

## Indirekte Pfade (keine eigene Persistenz)

| Pfad | Abdeckung |
|---|---|
| REST- und MCP-Create/Update, `ArtifactViewSet` | ueber Service bzw. Seam |
| `capture_update`, Suggestion-Apply, Interview-Formalisierung | ueber typisierte Services / `update_artifact_fields` |
| AI-Ableitung, Architecture-Decompose, Requirement-Derive/-Decompose | ueber typisierte Create-Services |
| `bulk_update_service` (Update) | ueber typisierte Services; ein `block` laesst nur dieses Item aus (200 mit `errors`; 409, wenn nichts geschrieben wurde). Jeder andere Fehler rollt weiter alles zurueck |
| `bulk_transition`, Transition-Endpunkte, MCP `artifact.transition`, Review-Tools | `workflow.services` Hook (Task 8) |
| Workspace-Clone / Snapshot / Transfer | Ausnahme Import (Snapshot-Writer oben) |

## Loeschpfade (Task 6: Requirement, Risk, generisch; Task 7: Rest)

Der Scan erkennt Loeschen nicht; die `delete`-Zellen des Vertragstests decken es ab.
Jeder Pfad ruft `writes.before_delete(ctx, artifact_id)`, solange die Links noch
bestehen. Task 9 registriert dort den Neuberechnungs-Job
(`register_delete_hook`); bis dahin tut der Aufruf nichts.
`ArtifactService.delete_artifact`, `delete_requirement`, `delete_risk`,
`delete_adr`, `delete_architecture_element`, `delete_change_request`,
`delete_document`, `GlossaryService.delete`, `delete_issue`,
`StakeholderNeedService.delete`, `delete_test_plan`, `delete_test_case`,
`delete_work_item`, `diagram.services.delete_diagram`, `icd.services.delete_icd`.

## Offen fuer Task 8

- `reactivate`: Hook und Vertragszelle.
- Warnungen aus `RuleOutcome.warnings` in die Antwort (`warnings`); der Runner
  verwirft sie noch.
- Zum Abschluss `assert not PENDING_TASKS` im Vertragstest. Bis dahin erzwingt
  nichts, dass die Liste leer wird.

## Grenzen des Scans

Namensbasiert: `.save()` auf bekannten Variablennamen, `objects`-Writes auf
Artefakt-Modellen, Gateway-`write`, `custom_fields`-Zuweisung. Ein `.save()`
auf einer anders benannten Variable faellt nicht auf. Bekannte blinde Flecken stehen in `BLIND_SPOTS`
der Fixture; der Test prueft nur, dass es diese Funktionen noch gibt. Neue
Aufrufer der Systemfeld-Helfer muessen in `SYSTEM_FIELD_CALLERS` stehen.
