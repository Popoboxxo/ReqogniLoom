/**
 * ARCH-L1-001 ReactFrontend — RequirementEditors (COMP-RF-003)
 *
 * leaf_id: COMP-RF-003
 * req_id: REQ-L2-RF-003 (Requirements-Editor mit Inline-Editing und Markdown),
 * REQ-L3-RF003-001 (Inline-Editing — Title, Description, Category),
 * REQ-L3-RF003-002 (Workflow-State-Anzeige + Transition),
 * REQ-L3-RF003-003 (TraceabilityPanel),
 * REQ-L3-RF003-004 (Editor-Performance < 500ms),
 * REQ-L3-RF003-005 (Type-dependent mask rendering),
 * REQ-003 (skalierbare Listen-Toolbar — Suche/Filter/Sortierung)
 *
 * Interfaces implemented:
 * IF-RF-INT-001 ← NavigationShell activates
 * IF-RF-INT-002 ← I18nService via useTranslation
 * IF-RF-INT-003 ← artifact_id URL params
 * IF-RF-EXT-OUT-001 → GET/POST/PATCH/DELETE /api/v1/requirements/
 *
 * Refactored to use:
 * - SplitView component for resizable list/detail layout
 * - RequirementList (left panel) — searchable list with filtering
 * - RequirementArtifactForm (right panel, Task 25) — definition-driven
 *   `ArtifactForm` renderer (spec section 6.2). Field visibility/order comes
 *   from the resolved attribute definition; the legacy `EntityTypeProvider` /
 *   attribute-visibility prop chain is retired for this type, same as
 *   every other migrated rollout wave.
 */

import { useState, useCallback, useMemo, useRef } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  useRequirementData,
  type RequirementAllocationFilter,
  isRequirementAllocationFilter,
  requirementAllocationStorageKey,
  type RequirementLevelFilter,
  isRequirementLevelFilter,
  requirementLevelStorageKey,
} from "./useRequirementData";
import { useRequirementAiDerivation } from "./use-requirement-ai-derivation";
import { useRequirementDerive } from "./use-requirement-derive";
import { useRequirementCreateForm } from "./use-requirement-create-form";
import { useRequirementRouteActions } from "./use-requirement-route-actions";
import { useHasRole } from "../../hooks/useHasRole";
import { usePersistedListState } from "../../hooks/usePersistedListState";
import { usePreferenceValue } from "../../queries/preferences";
import { PREFERENCE_KEYS } from "../../constants/preferenceKeys";
import { useCreateRequirement } from "../../queries/requirements";
import { extractApiErrorMessage } from "../../api/client";
import { useWorkspace } from "../../context/WorkspaceContext";
import { PageHeader } from "../shared/PageHeader";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { useInterviewStartCta } from "../shared/useInterviewStartCta";
import { LifecycleStatusSelect } from "../shared/LifecycleStatusSelect/LifecycleStatusSelect";
import {
  isLifecycleStatus,
  lifecycleStatusStorageKey,
  type LifecycleStatus,
} from "../../utils/lifecycleStatus";
import { RequirementList } from "./RequirementList";
import {
  ArtifactViewHost,
  ViewModeSwitch,
  getViewModesForItemType,
  useViewMode,
} from "../ArtifactViews";
import {
  UnsavedChangesDialog,
  DeriveTestcaseDialog,
  RequirementAiDerivationDialog,
  RequirementGroupDialogs,
} from "./RequirementDialogs";
import { useRequirementGroups } from "./useRequirementGroups";
import {
  RequirementArtifactForm,
  REQUIREMENT_ATTRIBUTE_OVERRIDES,
} from "./RequirementArtifactForm";
import { ArtifactForm, type ArtifactFormValues } from "../shared/ArtifactForm";
import { ReqTraceLinkPanel } from "./ReqTraceLinkPanel";
import { DeriveRequirementForm } from "../shared/DeriveRequirementForm";
import { AiActionSection, type AiActionDescriptor } from "../shared/AiActions";
import { SimilarRequirementsPanel } from "./SimilarRequirementsPanel";
import { ArtifactMemoryPanel } from "../Memory/ArtifactMemoryPanel";
import { Dialog } from "../shared/Dialog";
import { CustomFieldsEditor } from "../shared/CustomFieldsEditor";
import { InspectorShell } from "../shared/ArtifactInspector";
import { TraceSpineFooter } from "../shared/TraceSpine";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { useTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import { useTreeWidth } from "../../hooks/useTreeWidth";
import { BaselineDriftBadge } from "../shared/BaselineDriftBadge/BaselineDriftBadge";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import styles from "./RequirementEditors.module.css";
import { RequirementCreateFallbackForm } from "./RequirementCreateFallbackForm";
import { buildAiActions } from "./requirement-editors.logic";
import { useRequirementInspector } from "./use-requirement-inspector";
import { useRequirementListActions } from "./use-requirement-list-actions";
import { useRequirementSelection } from "./use-requirement-selection";
import type { Requirement } from "../../types";

/** Shape returned by the create-payload builders (passed to `mutateAsync`). */
type CreatePayload = Record<string, unknown> & {
  workspace_id: string;
  title: string;
};

/**
 * Resolve the requirement a row action targets from the current list. Only the
 * id is kept in state (a refresh that removes the row must close the dialog
 * instead of leaving it pointed at a ghost), so this is a pure lookup.
 */
function resolveRequirement(
  requirements: Requirement[],
  id: string | null
): Requirement | undefined {
  if (!id) {
    return undefined;
  }
  return requirements.find((req) => req.id === id);
}

/**
 * Build the payload for the lightweight (non-definition) create form. Returns
 * null for a blank title so the caller can refuse the submit before any write;
 * optional fields are only sent when the user actually typed something, so an
 * empty string cannot clobber a server-side default.
 */
function buildCreatePayload(
  workspaceId: string,
  title: string,
  description: string,
  category: string
): CreatePayload | null {
  const trimmedTitle = title.trim();
  if (!trimmedTitle) {
    return null;
  }
  return {
    workspace_id: workspaceId,
    title: trimmedTitle,
    ...(description.trim() ? { description: description.trim() } : {}),
    ...(category ? { category } : {}),
  };
}

/**
 * Build the payload for the definition-driven ArtifactForm. Definition
 * validation (the required title) stays here so the caller reads as a
 * straight-line submit.
 */
function buildDefinitionCreatePayload(
  values: ArtifactFormValues,
  workspaceId: string,
  createFailedLabel: string
): CreatePayload {
  const title = typeof values.title === "string" ? values.title.trim() : "";
  if (!title) {
    throw new Error(createFailedLabel);
  }
  return {
    ...values,
    workspace_id: workspaceId,
    title,
  };
}

/**
 * RequirementEditors — main view with SplitView (list | detail)
 */
export default function RequirementEditors(): JSX.Element {
  const { t } = useTranslation();
  const { id: selectedId } = useParams<{ id?: string }>();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  // R2/T1 (systemaudit 2026-09-02): a viewer must not see the "Testfall
  // generieren" trigger or the "KI-Ableitung" button (REQ-008) — only the
  // server rejected those writes before. Both now live in the single
  // `<AiActionSection>` (issue #1092), whose action list this gate empties.
  // Shared with SidebarNavigation/RequirementForm/RequirementList via
  // useHasRole.
  const hasRole = useHasRole();
  // Shared with the other artifact routes so the CTA cannot drift.
  const interviewCta = useInterviewStartCta("Requirement");
  // REQ-219 (#2214): the view is a named mode from the registry, not a
  // boolean switch. `useViewMode` resolves the descriptor from the URL, the
  // per-user preference and the local cache; adding a mode needs no change
  // here — only a registry entry for `Requirement`.
  const requirementViewModes = useMemo(() => getViewModesForItemType("Requirement"), []);
  const viewMode = useViewMode({
    itemType: "Requirement",
    workspaceId: activeWorkspace?.id,
    modes: requirementViewModes,
  });
  const { activeMode } = viewMode;
  // #2212: `full` modes take the whole content width (`SplitView` with
  // `detail={null}`); only `split` modes build the list/detail panes. The
  // decision is the descriptor's, never a mode-ID `if` in this page.
  const isFullWidthMode = activeMode.layout === "full";
  // GH-443 → #2223: the soft-delete opt-in became its own axis. The control is
  // a three-value lifecycle select (active / all / outdated), persisted per
  // workspace; it drives `?lifecycle_status=` server-side.
  const [lifecycleStatus, setLifecycleStatus] = usePersistedListState<LifecycleStatus>(
    lifecycleStatusStorageKey(activeWorkspace?.id),
    "active",
    { validate: isLifecycleStatus }
  );
  // #2224: the committed textual filter expression (server-side `?filter=`).
  const [filterExpression, setFilterExpression] = usePersistedListState<string>(
    `reqlo:list-state:requirements:${activeWorkspace?.id ?? "no-workspace"}:filter`,
    ""
  );
  const showLifecycleControl = usePreferenceValue(PREFERENCE_KEYS.showLifecycleControl, true);
  const showResultCounts = usePreferenceValue(PREFERENCE_KEYS.showResultCounts, true);
  // #1668: allocation filter. It is a **server-side** filter (`?allocated=`),
  // so its state has to live here — next to the data hook — rather than inside
  // RequirementList, which only owns the client-side search/filter controls.
  // Persistence follows the same BUG-19 rule as the other list filters: keyed
  // per workspace, sessionStorage, so a round-trip through a detail view (or a
  // workspace switch) keeps each workspace's own selection.
  const [allocation, setAllocation] = usePersistedListState<RequirementAllocationFilter>(
    requirementAllocationStorageKey(activeWorkspace?.id),
    "all",
    { validate: isRequirementAllocationFilter }
  );
  // V6 (triage 2026-11-10): the level filter is server-side too (`?level=`), so
  // it lives next to the allocation filter and follows the same persistence
  // rule (per workspace, sessionStorage).
  const [level, setLevel] = usePersistedListState<RequirementLevelFilter>(
    requirementLevelStorageKey(activeWorkspace?.id),
    "all",
    { validate: isRequirementLevelFilter }
  );
  const { requirements, requirement, isLoading, error, notFound, refresh } = useRequirementData(
    selectedId,
    {
      lifecycleStatus,
      allocation,
      level,
      filter: filterExpression || undefined,
    }
  );

  // ---- Cohesion hooks (S3.2 WP-5) ----
  // The unsaved-changes guard (form + custom fields), the list-level writes
  // (reparent/delete + their shared error banner) and the trace-spine/inspector
  // focus contract each own one decision.
  const {
    setIsFormDirty,
    pendingSelectId,
    setPendingSelectId,
    customFieldsDraft,
    setCustomFieldsDraft,
    selectRequirement,
    confirmPendingSelect,
    handleSaved,
  } = useRequirementSelection({ selectedId, requirement, refresh });
  const { actionError, setActionError, handleReorder, handleDelete } = useRequirementListActions({
    requirements,
    workspaceId: activeWorkspace?.id,
    refresh,
    t,
  });

  // P6 Task 6.3: visual groups. Loaded here (not in RequirementList) so the
  // list itself stays free of group API state and its focused unit tests keep
  // rendering without mocks; viewers get the read-only pseudo-folders, editors
  // additionally get the manager dialog.
  const requirementGroups = useRequirementGroups(activeWorkspace?.id ?? null, requirements);
  // G1 (spec §4.1/§4.5.1): the group administration is a dialog now, not a
  // permanently mounted box. Closed by default — in the idle state nothing of
  // the manager is in the DOM, so the tree starts directly under the toolbar.
  const [isGroupManagerOpen, setIsGroupManagerOpen] = useState(false);
  // G2 (spec §4.5.3): the row action "Zu Gruppe hinzufügen…" opens a dialog for
  // exactly one requirement. Only the *id* is state — the requirement itself is
  // read from the current list, so a refresh that removes the row (filter,
  // delete) closes the dialog instead of leaving it pointed at a ghost.
  const [addToGroupId, setAddToGroupId] = useState<string | null>(null);
  const addToGroupRequirement = resolveRequirement(requirements, addToGroupId);

  const createRequirement = useCreateRequirement();

  // Create form state
  // BUG-11: `description`/`category` are ordinary create() fields the backend
  // accepts, so the inline form has editors for them (#598 S2 — own module).
  const {
    showCreateForm,
    newTitle,
    newDescription,
    newCategory,
    isCreating,
    createError,
    setNewTitle,
    setNewDescription,
    setNewCategory,
    setCreating,
    setCreateError,
    openCreateForm,
    toggleCreateForm,
    closeCreateForm,
  } = useRequirementCreateForm();
  const {
    isExportingPdf,
    showDeriveTestcasePanel,
    exportPdf,
    openDeriveTestcasePanel,
    closeDeriveTestcasePanel,
  } = useRequirementRouteActions({
    workspaceId: activeWorkspace?.id,
    t,
    onError: setActionError,
  });

  // PDF export state

  // REQ-008: AI-derive state for Anforderungen view (#598 S2 — own module).
  const {
    showAiDeriveDialog,
    aiDrafts,
    aiDraftLoadError,
    aiDraftSubmitError,
    isAiDeriving,
    isAiSaving,
    aiDeriveStatus,
    aiDeriveIsError,
    handleAiDerive,
    handleAiDraftDecision,
    closeAiDeriveDialog,
  } = useRequirementAiDerivation(requirement, t, refresh);

  // Issue #2110: the manual derive ("Ableiten") moved out of
  // `ReqTraceLinkPanel`'s tail into the detail toolbar below — the state lives
  // in the hook so the trigger can render far above the form while still
  // navigating to the derived requirement and refreshing this route's list.
  const requirementDerive = useRequirementDerive({
    requirementId: requirement?.id,
    workspaceId: activeWorkspace?.id,
    onDerived: refresh,
    t,
  });

  // SysEng 2.0 N5 (test.derive_from_requirement): AI TestCase-draft copilot

  // Split-view state for localStorage persistence

  /**
   * Persist a validated create payload and own the post-write flow. Keeping
   * the write, the error surface and the navigation in one named helper lets
   * the lightweight create entry point read as a straight-line payload build.
   * Only the fallback form uses this; the definition-driven form deliberately
   * lets rejections propagate to ArtifactForm's own field-error handling.
   */
  const submitCreate = useCallback(
    async (payload: CreatePayload): Promise<void> => {
      setCreating(true);
      setCreateError(null);
      try {
        const created = await createRequirement.mutateAsync(payload);
        closeCreateForm();
        navigate(`/requirements/${created.id}`);
      } catch (err: unknown) {
        // #340: the server rejects e.g. `<script>alert(1)</script>` as a title
        // with a 400 whose `error.details[0].errors[0]` names the offending
        // field. Swallowing that into console.error left the form open with no
        // visible reason, i.e. an apparent silent no-op. The form deliberately
        // stays open so the typed title is preserved and can be corrected.
        setCreateError(extractApiErrorMessage(err) ?? t("req.createFailed"));
      } finally {
        setCreating(false);
      }
    },
    [createRequirement, navigate, t, closeCreateForm, setCreating, setCreateError]
  );

  /**
   * Handle create new requirement.
   */
  const handleCreate = useCallback(async (): Promise<void> => {
    if (!activeWorkspace) return;
    // BUG-02 (SYSTEMAUDIT_2026-08-18 §4): title is a required field. This
    // used to silently substitute the placeholder copy for a blank/
    // whitespace-only input and submit that — refusing a blank title here only
    // protects against a direct form submit (e.g. pressing Enter) bypassing
    // the disabled save button.
    const payload = buildCreatePayload(activeWorkspace.id, newTitle, newDescription, newCategory);
    if (!payload) return;
    await submitCreate(payload);
  }, [activeWorkspace, newTitle, newDescription, newCategory, submitCreate]);

  /** ArtifactForm owns definition validation, nested values and save errors. */
  const handleDefinitionCreate = useCallback(
    async (values: ArtifactFormValues): Promise<void> => {
      if (!activeWorkspace) throw new Error(t("req.createFailed"));
      const created = await createRequirement.mutateAsync(
        buildDefinitionCreatePayload(values, activeWorkspace.id, t("req.createFailed"))
      );
      closeCreateForm();
      navigate(`/requirements/${created.id}`);
    },
    [activeWorkspace, createRequirement, navigate, t, closeCreateForm]
  );

  // F-08: Dialog's focus trap moves focus to the first focusable element in
  // the panel by default — that would be its own × close button, ahead of
  // the title input this form used to `autoFocus`. Pointing initialFocusRef
  // at the title input preserves the previous UX.
  //
  // Issue #800: the native `autoFocus` attribute used to stay on this input
  // *in addition* to `initialFocusRef` — two independent focus-management
  // mechanisms racing on the same element. The native attribute's focusing
  // steps run as a queued task (HTML autofocus processing model), not
  // synchronously during mount, so it could win *after* the focus trap's
  // effect already ran, and — observed in real-browser QA — misdirect
  // initial focus onto the description field instead. `initialFocusRef` is
  // now the single source of truth; `autoFocus` was removed from the input.
  const newTitleInputRef = useRef<HTMLInputElement | null>(null);
  const focusFallbackTitle = useCallback((input: HTMLInputElement | null): void => {
    newTitleInputRef.current = input;
    input?.focus();
  }, []);

  /**
   * Issue #1092: the route's complete AI-action set, in one list. Each entry
   * keeps its own label, hint and test id from before the move; the shared
   * `<AiActionSection>` adds the common AI icon and the button variant, so
   * adding a third AI action here is a data change, never another header
   * button.
   *
   * `canUseAi` is the existing workspace-role gate (R2/T1): a viewer gets an
   * empty list, and an empty list means the section is not rendered at all —
   * the triggers are genuinely absent from the DOM, not merely disabled.
   */
  const canUseAi = hasRole("editor");
  const aiActions = useMemo<AiActionDescriptor[]>(
    () => buildAiActions(canUseAi, t, handleAiDerive, isAiDeriving, openDeriveTestcasePanel),
    [canUseAi, t, handleAiDerive, isAiDeriving, openDeriveTestcasePanel]
  );

  const { currentVersion, detailScrollRef, focusInspectorHeading, focusSpine } =
    useRequirementInspector({ requirement });

  // Task 5 (Schnitt 2b): the derivation chain now lives inside the footer,
  // so this host only decides *whether* it is mounted (and no longer fires
  // chain RPCs on its own).
  const [traceFooterVisible] = useTraceFooterVisible();
  // Task 9 / ADR-030: per-module persisted tree width (min matches minWidths[0]).
  const { treeWidth, defaultTreeWidth, setTreeWidth } = useTreeWidth("requirements", { min: 320 });

  // ---- Page-level dialogs / footer ---------------------------------------
  // Each dialog owns a single visibility decision. Pulling them out of the
  // main return keeps the page shell readable as a high-level flow; they are
  // plain functions (no hooks, no new component nodes), so the rendered output
  // is byte-for-byte the same JSX as before the extraction.

  const renderTraceFooter = (): JSX.Element | null =>
    traceFooterVisible && requirement ? (
      <TraceSpineFooter
        artifact={{
          artifactId: requirement.artifact_id,
          id: requirement.id,
          artifactType: "Requirement",
          level: null,
        }}
        onOpenArtifact={(_artifact, entry) => {
          if (entry) navigate(getArtifactRoute(entry.entityType, entry.entityId));
        }}
      />
    ) : null;

  // Loading state
  if (isLoading) {
    return <p role="status">{t("loading")}</p>;
  }

  // Error state
  // G5.2: a 404 on the detail request is not an editor error — the detail pane
  // renders the shared <ArtifactNotFound> instead (a deleted/unknown id must
  // not look like a broken or empty editor). Every other failure keeps the
  // page-level banner.
  if (error && !notFound) {
    return (
      <div role="alert">
        <p className={styles.errorText}>{error}</p>
        <button data-testid="requirements-reload-btn" onClick={refresh} className="btn-secondary">
          {t("actions.reload")}
        </button>
      </div>
    );
  }

  /**
   * Left panel: Requirements list + toolbar
   */
  /**
   * Page header — lives at page level, above the SplitView, exactly like
   * every other artifact route (Adr/Risk/Issue/Needs/TestCase/Architecture).
   *
   * It used to be rendered INSIDE `leftPanel` with `density="compact"`, which
   * is the migration step UI concept ch. 6.1/17 step 3 left open. That made
   * Requirements the one route whose <h1> was 18px instead of 30px and whose
   * header was as narrow as the list panel (~520px) rather than the page
   * (~1160px) — the single most visible header divergence in the app.
   *
   * PDF export, CSV import and the guided-interview start move into
   * `overflowActions`: per this component's own contract they are rare
   * actions, and keeping them as visible buttons would leave Requirements
   * with secondary buttons where every other route has exactly one.
   *
   * #797: the interview CTA used to sit in `secondaryActions` "so it sits in
   * the same place on all seven routes" — but it never did: it was only ever
   * mounted by the seven interview-capable routes, so Requirements showed two
   * visible create buttons (`+ Neue Anforderung` next to it) while Glossary,
   * ICD, Test Runs and Diagrams showed one. It is a second *create path*, not
   * a variant of the primary one, so it belongs in the overflow menu with the
   * other secondary actions (ch. 12.1).
   */
  const pageHeader = (
    <PageHeader
      title={t("nav.requirements")}
      summary={t("requirements.summary", { count: requirements.length })}
      // REQ-219 (#2214): the mode switch is a page mode and lives in the page
      // header (issue: "Umschalter auf Seitenebene"), not in the list column.
      // It renders exactly the modes the registry offers for this context.
      viewToggle={
        <ViewModeSwitch
          modes={viewMode.availableModes}
          activeId={viewMode.activeModeId}
          onSelect={viewMode.selectMode}
          // Pre-#2214 test ids stay as aliases (migration plan §6).
          testId="req-view-toggle"
          testIds={{
            explorer: "req-view-toggle-list",
            grid: "req-view-toggle-table",
          }}
        />
      }
      // R2/T1: the route's primary create trigger is a write action — a
      // viewer must not find it in the DOM at all (same gate as Save/Delete/
      // Ableiten below and the list's create/delete triggers).
      primaryAction={
        hasRole("editor")
          ? {
              // Names the result, not the gesture (UI concept ch. 12.1 / 14.2,
              // GH-343): every other artifact route reads "New <Entity>".
              label: t("requirements.newRequirement"),
              prefixWithPlus: true,
              onClick: toggleCreateForm,
              testId: "create-req-btn",
            }
          : undefined
      }
      overflowActions={[
        interviewCta,
        {
          label: t("requirements.exportPdf", "PDF-Export"),
          onClick: () => void exportPdf(),
          disabled: isExportingPdf || requirements.length === 0,
          testId: "export-pdf-btn",
        },
        {
          label: t("requirements.importCsv", "CSV-Import"),
          onClick: () => navigate("/import"),
          disabled: !activeWorkspace,
          testId: "csv-import-toolbar-btn",
        },
      ]}
    />
  );

  /**
   * Left panel: Requirements list + toolbar
   */
  // #2212: the create dialog is page-owned (like every other route's create
  // surface). It used to live inside the list column, which table mode no
  // longer renders.
  const createRequirementDialog = showCreateForm ? (
    <Dialog
      title={t("requirements.newRequirement")}
      onClose={closeCreateForm}
      initialFocusRef={newTitleInputRef}
      testId="req-new-dialog"
      size="lg"
    >
      <ArtifactForm
        itemType="Requirement"
        artifactId={null}
        initialValues={{ title: "" }}
        attributeOverrides={REQUIREMENT_ATTRIBUTE_OVERRIDES}
        onSave={handleDefinitionCreate}
        onCancel={closeCreateForm}
        fieldTestIds={{ title: "req-new-title-input" }}
        saveTestId="req-new-save-btn"
        // #2168: the dialog owns its own root selector — an E2E assertion for
        // the detail editor must not be able to match this instance.
        testId="artifact-form-create"
        definitionFallback={
          <RequirementCreateFallbackForm
            title={newTitle}
            description={newDescription}
            category={newCategory}
            createError={createError}
            isCreating={isCreating}
            onTitleChange={setNewTitle}
            onDescriptionChange={setNewDescription}
            onCategoryChange={setNewCategory}
            onSubmit={() => void handleCreate()}
            onCancel={closeCreateForm}
            focusTitle={focusFallbackTitle}
          />
        }
      />
    </Dialog>
  ) : null;

  const leftPanel = (
    <div>
      {/*
        GH-443: DELETE is a soft-delete — the requirement survives with
        status="outdated" and the list endpoint hides it by default. Without
        this opt-in a deleted requirement would be unreachable from the UI and
        the list's status filter could never offer "outdated" at all, since its
        options are derived from the loaded items.
      */}
      {/* Requirement list */}
      <RequirementList
        requirements={requirements}
        lifecycle={
          // #2222/#2223: the lifecycle control lives in the toolbar's
          // lifecycle slot. It is the *only* control for the soft-delete axis;
          // the preference hides it, but never while a non-default value is
          // active (that would be an invisible filter).
          showLifecycleControl || lifecycleStatus !== "active" ? (
            <LifecycleStatusSelect
              value={lifecycleStatus}
              onChange={setLifecycleStatus}
              testIdPrefix="req-list"
            />
          ) : undefined
        }
        filterExpression={filterExpression}
        onFilterExpressionChange={setFilterExpression}
        showResultCounts={showResultCounts}
        selectedId={selectedId}
        onSelect={selectRequirement}
        onDelete={handleDelete}
        onReorder={handleReorder}
        // #1668: server-side allocation filter (drives the list query).
        allocation={allocation}
        onAllocationChange={setAllocation}
        // V6: server-side level filter (drives the list query, `?level=`).
        level={level}
        onLevelChange={setLevel}
        // P6 Task 6.3: groups as pseudo-folders in the requirement tree. Group
        // administration sits behind `req-list-groups-btn` (G1) — only an
        // editor gets the trigger, and the dialog it opens lives at page level
        // so the list column keeps its full height and width.
        groups={requirementGroups.treeGroups}
        onReorderGroupMember={requirementGroups.reorderMember}
        // G3 (spec §4.5.4/6): dragging a non-member onto a group folder adds
        // the membership through the same hook the group manager uses — no
        // second source, no extra request, and the hook reloads the group list
        // so the folder counter and the row marker update without a route
        // reload. A viewer gets none (spec §4.5.5).
        onAddGroupMember={hasRole("editor") ? requirementGroups.addMember : undefined}
        onManageGroups={hasRole("editor") ? () => setIsGroupManagerOpen(true) : undefined}
        // G2 (spec §4.5.3): the per-row "add to group" trigger; page-level
        // dialog below. A viewer gets no trigger at all (§4.5.5).
        onAddToGroup={hasRole("editor") ? setAddToGroupId : undefined}
        onCreateNew={openCreateForm}
      />
    </div>
  );

  /**
   * Right panel: Requirement detail form
   */
  const rightPanel = requirement ? (
    <div className={styles.rightPane}>
      <div className={styles.detailScroll} ref={detailScrollRef}>
        {/* Spec §5.1 #1: the skip link is the first focusable element of the
          detail area and the only way into the inspector that does not
          require walking the form first (U-14). */}
        {currentVersion && (
          <a
            href="#inspector-heading"
            className={`btn-ghost ${styles.inspectorSkipLink}`}
            data-testid="inspector-skip-link"
            onClick={(event) => {
              event.preventDefault();
              focusInspectorHeading();
            }}
          >
            {t("sidebar.inspector.skipLink", "Jump to the inspector")}
          </a>
        )}
        {/* DoD 2 (#1762/M1): identity and workflow status have exactly one
          place — the artifact head of the route, never the inspector
          (spec §2.2). Requirements had neither in its head until now. */}
        <div className={styles.artifactHead} data-testid="requirement-artifact-head">
          <ArtifactId
            value={requirement.uid}
            fallback={requirement.id.slice(0, 8)}
            testId="requirement-detail-id"
          />
          <StatusBadge status={requirement.status} testId="requirement-detail-status" />
        </div>

        {/* #399 (D7): drift badge + CR shortcut live in the editor header only.
          Bound to the BACKING Artifact id (`artifact_id`) — the
          baseline-membership endpoint keys on artifacts, not entity pks. */}
        {activeWorkspace && (
          <BaselineDriftBadge
            artifactId={requirement.artifact_id ?? requirement.id}
            workspaceId={activeWorkspace.id}
            artifactTitle={requirement.title}
            summary={requirement.baseline_drift}
          />
        )}

        {/* Issue #2110 (#1092's placement follow-up): the route's derive/AI
          actions live in the detail toolbar, directly under the artifact head.
          They used to sit at the very end of this scroll column — after the
          whole form, the custom fields and the trace-link panel — which put
          them at y≈3000 of a 3791px scroll at 1440x900 (the beta.8 finding
          measured y≈4660 on the extended demo workspace), i.e. only findable by
          scrolling three screens. Placement, not behaviour: the same triggers,
          labels, handlers and role gates, now where the pane opens. */}
        <div className={styles.detailActionBar} data-testid="requirement-action-bar">
          {canUseAi && (
            <div className="detail-action-zone">
              <DeriveRequirementForm
                isOpen={requirementDerive.isOpen}
                onOpen={requirementDerive.open}
                onCancel={requirementDerive.cancel}
                onSubmit={requirementDerive.submit}
                title={requirementDerive.title}
                onTitleChange={requirementDerive.setTitle}
                architectureElements={requirementDerive.architectureElements}
                architectureElementId={requirementDerive.architectureElementId}
                onArchitectureElementChange={requirementDerive.setArchitectureElementId}
                architectureRequired
                isSubmitting={requirementDerive.isSubmitting}
                error={requirementDerive.error}
                testIdPrefix="req"
              />
            </div>
          )}

          {/* Issue #1092: ONE AI section per route. Both AI actions used to render
            themselves where they happened to live — the derive action inside
            ReqTraceLinkPanel's header row, the test-case draft in a section of
            its own — so "the AI things on this page" had no single place.

            Context awareness: the array is empty for a viewer (R2/T1 — a viewer
            must not find these triggers in the DOM at all, not merely
            disabled), and `<AiActionSection>` renders nothing at all for an
            empty array. */}
          <AiActionSection
            title={t("aiActions.heading")}
            hint={t("aiActions.hint")}
            actions={aiActions}
          />

          {aiDeriveStatus && (
            <div
              role={aiDeriveIsError ? "alert" : "status"}
              data-testid="req-ai-derive-status"
              className={
                styles.deriveStatus + (aiDeriveIsError ? " " + styles.deriveStatusError : "")
              }
            >
              {aiDeriveStatus}
            </div>
          )}
        </div>
        <RequirementArtifactForm
          key={requirement.id}
          requirement={requirement}
          onSaved={handleSaved}
          onDeleted={() => {
            refresh();
            navigate("/requirements");
          }}
          onDirtyChange={setIsFormDirty}
          customFields={customFieldsDraft}
        />

        {/* Sibling of the definition-driven form, not inside it — see
          RequirementArtifactForm's docstring for why (REQ-L2-AS-037). */}
        <div className={styles.customFieldsSection}>
          <h3 className={styles.customFieldsSectionHeading}>{t("customFields.section")}</h3>
          <CustomFieldsEditor
            key={requirement.id}
            value={requirement.custom_fields}
            onChange={setCustomFieldsDraft}
          />
        </div>

        {/* TraceLink management (REQ-L2-RF-006) — restored after the SplitView
          refactor dropped this panel. The read-only trace view lives in the
          ArtifactInspector inside RequirementArtifactForm.
          Issue #1092: the AI-derive action moved OUT of this panel's header
          row into the single `<AiActionSection>` below; the panel is
          trace-links only now. */}
        {activeWorkspace && (
          <ReqTraceLinkPanel
            workspaceId={activeWorkspace.id}
            requirementId={requirement.id}
            requirements={requirements}
            onLinksChanged={refresh}
          />
        )}
        {/* Issue #2110: the AI section, its status line and the manual derive
          trigger moved into the detail toolbar at the top of this pane (see
          above), so they are on screen when the requirement opens. */}

        {/* REQ-L2-VS-004: semantic similarity search */}
        <SimilarRequirementsPanel
          requirementId={requirement.id}
          onSelect={(id) => navigate(`/requirements/${id}`)}
        />

        {/* RFC #1002 PR D: artifact-scoped memory ("Gedächtnis") for this
          requirement — list + create + forget, driven by the artifact memory
          endpoints. Bound to the BACKING Artifact id (`artifact_id`), not the
          Requirement row's own pk: `/artifacts/<id>/memory/` and
          `MemoryPolicy.resolve_artifact_workspace_id` both resolve an
          `Artifact` row, and the Requirement pk would 403 with
          "cannot read 'artifact'-scoped memory". */}
        {requirement.artifact_id && <ArtifactMemoryPanel artifactId={requirement.artifact_id} />}
      </div>
      {currentVersion && (
        <InspectorShell
          kind="requirement"
          entityId={requirement.id}
          artifactPk={requirement.artifact_id ?? null}
          currentVersion={currentVersion}
          coveredRef={detailScrollRef}
          onShowInSpine={traceFooterVisible ? focusSpine : undefined}
        />
      )}
    </div>
  ) : notFound ? (
    // G5.2: unknown/deleted id (HTTP 404). The list stays usable on the left;
    // the detail pane names the state instead of offering an endless retry.
    <ArtifactNotFound backTo="/requirements" />
  ) : selectedId ? (
    // #2142: a deep link is open but its detail is still in flight. Rendering
    // the "select from list" placeholder here made a loading (or stalled)
    // detail indistinguishable from "nothing selected" — the E2E report read
    // the pane as empty although the route id was bound, and no 404 existed
    // because no detail request had failed. Say what is actually happening.
    <p role="status" data-testid="requirement-detail-loading" className={styles.selectPlaceholder}>
      {t("loading")}
    </p>
  ) : /* #2218: with no route selection there is no detail pane at all — the
     list owns the full content width (SplitView ch. 6.2). A placeholder
     panel holding 60 % of the page was the reported waste. */
  null;

  return (
    <>
      <UnsavedChangesDialog
        pendingSelectId={pendingSelectId}
        onConfirm={confirmPendingSelect}
        onCancel={() => setPendingSelectId(null)}
      />
      <DeriveTestcaseDialog
        show={showDeriveTestcasePanel}
        requirement={requirement}
        workspaceId={activeWorkspace?.id}
        onClose={closeDeriveTestcasePanel}
      />
      <RequirementAiDerivationDialog
        show={showAiDeriveDialog}
        requirement={requirement}
        drafts={aiDrafts}
        isLoading={isAiDeriving}
        loadError={aiDraftLoadError}
        isSubmitting={isAiSaving}
        submitError={aiDraftSubmitError}
        onDecision={(drafts, parked) => void handleAiDraftDecision(drafts, parked)}
        onDiscard={closeAiDeriveDialog}
      />
      <RequirementGroupDialogs
        isManagerOpen={isGroupManagerOpen}
        hasEditorRole={hasRole("editor")}
        groups={requirementGroups}
        requirements={requirements}
        addToGroupRequirement={addToGroupRequirement}
        onManagerClose={() => setIsGroupManagerOpen(false)}
        onAddToGroupClose={() => setAddToGroupId(null)}
      />
      {createRequirementDialog}
      {/* Same page shell as RiskEditors/AdrEditors/IssueEditors: header at
          page level, SplitView filling the rest. */}
      <div
        data-testid="requirements-page"
        data-view-mode={viewMode.activeModeId}
        className={styles.page}
      >
        {pageHeader}

        {/* #340 / #2212: header-action failures (PDF export) and row-action
            failures (delete) belong to the page, not to the list column —
            table mode does not render the list column at all. */}
        {actionError && (
          <p role="alert" data-testid="req-action-error" className={styles.actionError}>
            {actionError}
          </p>
        )}

        <div className="editor-split-host">
          {/* Concept contract (§8 M1-11): the spine gets its own slot between
              list and detail, so it stops scrolling with the form (I-13).
              #2215: the host is the shared editor grid — one pane row plus
              one auto footer row — so the footer is inside the height chain
              on every editor route instead of a sibling below SplitView.

              #2212/#2218 → REQ-219 (#2214): the layout is the active mode's
              descriptor contract. `layout: "full"` renders `SplitView` with
              `detail={null}` (the mode owns the full content width); a
              selection in such a mode opens the detail as the overlay the
              descriptor's `selection` field names. `layout: "split"` keeps
              the 40/60 panes — and no selection hands the width to the list. */}
          <ArtifactViewHost
            itemType="Requirement"
            mode={activeMode}
            list={leftPanel}
            detail={rightPanel}
            detailKey={selectedId ?? null}
            moduleType="requirements"
            treeWidth={treeWidth}
            onTreeWidthChange={setTreeWidth}
            defaultTreeWidth={defaultTreeWidth}
            ratio={[40, 60]}
            minWidths={[320, 448]}
            onOpenRow={selectRequirement}
            onCloseOverlay={() => navigate("/requirements")}
            overlayTitle={requirement?.title}
          />
          {!isFullWidthMode && renderTraceFooter()}
        </div>
      </div>
    </>
  );
}
