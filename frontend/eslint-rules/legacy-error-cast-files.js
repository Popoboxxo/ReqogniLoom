/**
 * AUD-047 backlog: files that still carry an ad-hoc error-shape cast.
 *
 * Frozen so the new `local/no-legacy-error-cast` rule can be 'error'
 * project-wide without failing on pre-existing code. Never add a path here to
 * silence a NEW cast: migrate the file to `toUserErrorMessage(err, t)` (UI) or
 * `extractApiErrorMessage(err)` (non-UI) from
 * `src/utils/userErrorMessage.ts` and delete its line.
 *
 * The list only shrinks.
 */
export const LEGACY_ERROR_CAST_FILES = [
  "src/api/baselines.ts",
  "src/api/export.ts",
  "src/api/import.ts",
  "src/api/permission-defaults.ts",
  "src/api/preferences.ts",
  "src/api/quality.ts",
  "src/api/requirementBundle.ts",
  "src/api/table-views.ts",
  "src/api/workflows.test.ts",
  "src/components/AdrEditors/AdrSupersedePanel.tsx",
  "src/components/ArchitectureEditors/useArchitectureData.test.tsx",
  "src/components/BaselinesView/BaselineTagsEditor.tsx",
  "src/components/BaselinesView/use-baseline-compare.ts",
  "src/components/BaselinesView/useBaselinesData.ts",
  "src/components/DiagramGraphEditor/useGraphPayload.ts",
  "src/components/DiagramView/useDiagramData.ts",
  "src/components/Memory/memory-format.ts",
  "src/components/NavigationShell/CreateWorkspaceModal.tsx",
  "src/components/NeedsEditors/DeriveRequirementsPanel.tsx",
  "src/components/RequirementEditors/RequirementTreeNode.tsx",
  "src/components/TestRuns/TestRunDetailEditor.tsx",
  "src/components/TestRuns/TestRunResultEntryGrid.tsx",
  "src/components/TestRuns/useTestRunsData.ts",
  "src/components/UserProfileSettings/SecuritySection.tsx",
  "src/components/WorkspaceSettings/use-workspace-setting-write.ts",
  "src/components/shared/ArtifactForm/field-errors.ts",
  "src/components/shared/ArtifactTable/SavedViewBar.tsx",
  "src/components/shared/ArtifactTable/useTableViewState.ts",
  "src/components/shared/CreateTraceLinkDialog/create-trace-link-dialog.tsx",
];
