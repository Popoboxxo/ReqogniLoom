/**
 * NeedsEditors — split-view editor for stakeholder needs.
 *
 * leaf_id: COMP-RF-003 (split-view editors)
 * req_id:  REQ-L1-095 (ArtifactInspector adoption — 10 artifact types),
 *          REQ-L2-RF-034 (ArtifactInspector shell — tabbed since #1762)
 *
 * Layout: SplitView (left = NeedList, detail = NeedArtifactForm) with the
 * horizontal TraceSpineFooter as its sibling. When a detail is selected, the
 * detail pane becomes a flex container that hosts both the editor and the tabbed `InspectorShell`
 * (#1762/M2: Version / Diff / Links / Kommentare). The inspector is hidden
 * when the user is browsing the list (no detail).
 *
 * Task 23 (rollout wave 2c): migrated the editor itself onto the
 * definition-driven `NeedArtifactForm` (`ArtifactForm`, spec section 6.2).
 * `DeriveRequirementsPanel`/`TraceLinkPanel`/the manual-derive form are not
 * attributes and now live here as siblings of the form (scope boundary
 * shared with the ADR/ArchitectureElement waves) — moved up verbatim from
 * the deleted `NeedForm.tsx`, which owned them before. `attributeVisibility`
 * (the legacy attribute-visibility prop chain) is dropped entirely:
 * `NeedForm` was its only consumer, and field visibility now comes from the
 * resolved attribute definition like every other migrated type.
 */
import React, { useCallback, useMemo, useRef, useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { useInterviewStartCta } from "../shared/useInterviewStartCta";
import { IncludeDeletedToggle } from "../shared/IncludeDeletedToggle/IncludeDeletedToggle";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { NeedList } from "./NeedList";
import { NeedArtifactForm } from "./NeedArtifactForm";
import { CustomFieldsEditor } from "../shared/CustomFieldsEditor";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { TraceLinkPanel } from "../shared/TraceLinkPanel";
import { AiActionSection, type AiActionDescriptor } from "../shared/AiActions";
import { DeriveRequirementsPanel } from "./DeriveRequirementsPanel";
import { DeriveRequirementForm } from "../shared/DeriveRequirementForm";
import { TraceSpineFooter } from "../shared/TraceSpine";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { useTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import { useTreeWidth } from "../../hooks/useTreeWidth";
import { useEntityReset } from "../../hooks/use-entity-reset";
import { useFormDirty } from "../../hooks/use-form-dirty";
import { useNeedData } from "./useNeedData";
import { useManualDerive } from "./use-manual-derive";
import { useNeedCreate } from "./use-need-create";
import { useNeedDerive } from "./use-need-derive";
import { useWorkspace } from "../../context/WorkspaceContext";
import styles from "./NeedsEditors.module.css";

export default function NeedsEditors(): JSX.Element {
  const { t } = useTranslation();
  const { id: selectedId } = useParams<{ id?: string }>();
  const navigate = useNavigate();
  const { activeWorkspace, workspaces } = useWorkspace();
  // Shared with the other artifact routes so the CTA cannot drift.
  const interviewCta = useInterviewStartCta("StakeholderNeed");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const { needs, need, isLoading, error, refresh } = useNeedData(selectedId, includeDeleted);
  // BUG-11: description/category are ordinary create() fields (#598 S2 — own
  // module; the dialog markup still lives in NeedList).
  const {
    showCreate,
    newTitle,
    newDescription,
    newCategory,
    createError,
    createFieldErrors,
    isCreating,
    setShowCreate,
    setNewTitle,
    setNewDescription,
    setNewCategory,
    handleCreateNew,
    openCreate,
    createFormRef,
    createTriggerRef,
  } = useNeedCreate({
    workspaceId: activeWorkspace?.id,
    hasWorkspaces: workspaces.length > 0,
    refresh,
    navigate,
    t,
  });

  // Systemaudit 2026-08-27 UI-06: does the currently-open form have unsaved
  // local edits? Reported by NeedArtifactForm via onDirtyChange.
  // `pendingSelectId` holds a tree-node click that arrived while dirty, so
  // it can be confirmed or discarded instead of silently overwriting the
  // open edit — mirrors RequirementEditors' issue #672 handling.
  const [formDirty, setFormDirty] = useState(false);
  const [pendingSelectId, setPendingSelectId] = useState<string | null>(null);

  // R-1 (Task 23 fix round): custom_fields is a free-form JSON blob the
  // definition-driven NeedArtifactForm cannot render (no `kind: "extended"`
  // attribute exists for StakeholderNeed), so the CustomFieldsEditor lives
  // here as a sibling — same scope boundary as DeriveRequirementsPanel/
  // TraceLinkPanel below. Reset on need switch, not on every refetch of the
  // same need (useEntityReset), matching changeReason's own reset in
  // NeedArtifactForm.
  const [customFieldsDraft, setCustomFieldsDraft] = useState<Record<string, unknown>>({});
  // N-1 (Task 23 fix round 3): customFieldsDraft must feed the same dirty
  // gate `formDirty` does, or editing only a custom field and switching to
  // another need silently discards the edit with no unsaved-changes dialog
  // — the CustomFieldsEditor is a sibling of NeedArtifactForm, not wired
  // into its own useFormDirty/onDirtyChange at all. Value-diff against
  // need.custom_fields (not a non-empty check), same primitive S-2 already
  // uses inside NeedArtifactForm for changeReason.
  const { isDirty: customFieldsDirty, markClean: markCustomFieldsClean } = useFormDirty(
    customFieldsDraft,
    need?.custom_fields ?? {}
  );
  const isFormDirty = formDirty || customFieldsDirty;
  useEntityReset(need?.id ?? "__none__", () => {
    const baseline = need?.custom_fields ?? {};
    setCustomFieldsDraft(baseline);
    markCustomFieldsClean(baseline);
  });

  // Manual "Ableiten": create a Requirement derived from this need, with an
  // optional architecture allocation (SE: Req --derives-from--> Need,
  // Req --allocated-to--> ArchitectureElement). Moved up from the deleted
  // NeedForm.tsx (Task 23) — not an attribute, stays a sibling of the form.
  const {
    showDeriveForm,
    deriveTitle,
    deriveArchId,
    isManualDeriving,
    deriveError,
    archElements,
    openDeriveForm,
    closeDeriveForm,
    setDeriveTitle,
    setDeriveArchId,
    handleManualDerive,
  } = useManualDerive({ need, t, refresh, navigate });

  // AI-assisted derive (REQ-L2-AI-001/002) — own module (#598 S2).
  const {
    isDeriving,
    derivationStatus,
    derivationIsError,
    derivedDrafts,
    handleDerive,
    discardDrafts,
    markAccepted,
  } = useNeedDerive({ need, t });

  /**
   * Issue #1092: the route's AI-action set, in one list. The trigger itself
   * used to be a prop of `TraceLinkPanel` and rendered in that panel's header
   * row; it now sits in the single `<AiActionSection>` below, next to every
   * other AI action on the route, carrying the same flat icon.
   *
   * Empty while no need is selected — `<AiActionSection>` renders nothing for
   * an empty list, so there is no AI region on a context that cannot act.
   */
  const aiActions = useMemo<AiActionDescriptor[]>(() => {
    if (!need) return [];
    return [
      {
        label: t("actions.deriveAi", "KI-Ableitung"),
        busyLabel: t("actions.derivingAi", "KI-Ableitung läuft…"),
        hint: t(
          "actions.deriveAiHint",
          "Die KI erzeugt Entwürfe zur Prüfung – gespeichert wird erst nach deiner Bestätigung"
        ),
        onClick: () => void handleDerive(),
        disabled: isDeriving,
        testId: "need-ai-derive-btn",
      },
    ];
  }, [need, t, handleDerive, isDeriving]);

  const handleDraftsAccepted = (count: number) => {
    markAccepted(count);
    // Task 23: the old `onNeedsChanged` prop was never passed (dead) — a
    // refresh after an accepted derive never ran. The real `refresh()` does.
    refresh();
  };

  // ch. 12.1 — always-visible summary: total plus the number already
  // approved, which is the figure a reviewer actually asks for.
  const needsSummary = React.useMemo(() => {
    const approved = needs.filter((n) => (n.status ?? "").toLowerCase() === "approved").length;
    return [
      t("needs.summary", { count: needs.length, defaultValue: `${needs.length}` }),
      t("needs.approvedSuffix", {
        count: approved,
        defaultValue: `${approved} approved`,
      }),
    ].join(" · ");
  }, [needs, t]);

  const handleSaved = () => {
    // F-2 (Task 23 fix round 4): a save that touched customFieldsDraft left
    // customFieldsDirty stuck `true` forever — markCustomFieldsClean was only
    // ever called from useEntityReset/confirmPendingSelect, never after a
    // successful save, so the very next need-switch showed a false
    // unsaved-changes dialog. Re-anchor the baseline to the just-saved
    // draft, mirroring how NeedArtifactForm's own formDirty/changeReason
    // halves already clear on save.
    markCustomFieldsClean(customFieldsDraft);
    refresh();
  };

  const handleDeleted = () => {
    navigate("/needs");
    refresh();
  };

  /**
   * Systemaudit 2026-08-27 UI-06: mirrors RequirementEditors'
   * `selectRequirement` (issue #672) — a tree-row click used to call
   * `navigate()` directly, which swaps the URL (and therefore the `need`
   * prop the open form is bound to) immediately, discarding any unsaved
   * edit with no warning. Unsaved edits now gate the navigation behind a
   * confirmation instead.
   */
  const selectNeed = useCallback(
    (id: string): void => {
      if (isFormDirty && id !== selectedId) {
        setPendingSelectId(id);
        return;
      }
      navigate(`/needs/${id}`);
    },
    [isFormDirty, navigate, selectedId]
  );

  const confirmPendingSelect = useCallback((): void => {
    if (!pendingSelectId) return;
    const target = pendingSelectId;
    setPendingSelectId(null);
    setFormDirty(false);
    // Discarding: re-anchor the custom-fields baseline to whatever is
    // currently drafted so isFormDirty drops immediately, not just once the
    // target need's own useEntityReset callback fires after navigation.
    markCustomFieldsClean(customFieldsDraft);
    navigate(`/needs/${target}`);
  }, [pendingSelectId, navigate, customFieldsDraft, markCustomFieldsClean]);

  // Task 5 (Schnitt 2b): the derivation chain now lives inside the footer,
  // so this host only decides *whether* it is mounted (and no longer fires
  // chain RPCs on its own).
  const [traceFooterVisible] = useTraceFooterVisible();
  // Task 9 / ADR-030: per-module persisted tree width (min matches minWidths[0]).
  const { treeWidth, defaultTreeWidth, setTreeWidth } = useTreeWidth("needs", { min: 320 });

  // #1762 (M2, mirrors M1): the inspector's programmatic focus targets live in
  // the route, not in the shell — the shell must not know the detail area's DOM
  // (it only receives `coveredRef` for the `inert` bracket).
  const detailScrollRef = useRef<HTMLDivElement | null>(null);

  const focusInspectorHeading = useCallback((): void => {
    document.getElementById("inspector-heading")?.focus();
  }, []);

  // Spec §2.3 rule 1: the Links tab's summary line jumps into the spine. The
  // spine is a separate flex zone now, so this is the one place that knows its
  // first station.
  const focusSpine = useCallback((): void => {
    document.querySelector<HTMLElement>('[data-testid="trace-footer-station"]')?.focus();
  }, []);

  // Page-level loading / error states — only gate the full view on the
  // initial load (no data yet). Once the list is populated, keep it visible
  // while the detail pane reloads (UI standards §1.4).
  if (isLoading && needs.length === 0) {
    return (
      <p role="status" className={styles.loadingStatus}>
        {t("loading", "Laden...")}
      </p>
    );
  }

  if (error && needs.length === 0) {
    return (
      <div role="alert" className={styles.errorContainer}>
        <p className={styles.errorText}>{error.message}</p>
        <button className="btn-secondary" onClick={refresh} data-testid="need-reload-btn">
          {t("actions.retry")}
        </button>
      </div>
    );
  }

  return (
    <>
      {pendingSelectId && (
        <ConfirmDialog
          title={t("editor.unsavedChangesTitle")}
          message={t("editor.unsavedChangesMessage")}
          confirmLabel={t("editor.discardChanges")}
          onConfirm={confirmPendingSelect}
          onCancel={() => setPendingSelectId(null)}
          testId="need-unsaved-changes-dialog"
        />
      )}
      {/* #2215: the page column — header + split region, exactly the height
          the shell content area offers (styles/global.css). */}
      <div className="editor-page-shell">
        {/* Page header — issue #172 / #315: this page previously had no
            heading at all and buried "+ New" under the filter row (and then
            in the list's ListToolbar); now matches the Architecture/Glossary/
            Adr/Risk/Issue/TestCase pattern (title + summary + primary action
            in the PageHeader per UI_KONZEPT.md §12.2). */}
        <PageHeader
          title={t("nav.needs")}
          // ch. 12.1: the summary is always visible — it answers "how many do
          // we have?" and makes a silently truncated list noticeable. It
          // replaces the counter that only appeared under an active filter.
          summary={needsSummary}
          primaryAction={{
            label: t("needs.newNeed"),
            prefixWithPlus: true,
            // #678: distinct accessible name from the empty-state's own
            // "create" action and the create form's submit button — all three
            // can be present in the DOM at once (empty list + open form), and
            // sharing the visible "Neuer Bedarf"/"New Need" wording made them
            // ambiguous to a11y trees and getByRole queries.
            ariaLabel: t("needs.openCreateFormLabel", "Bedarf-Formular öffnen"),
            onClick: openCreate,
            disabled: showCreate,
            testId: "create-need-btn",
            triggerRef: createTriggerRef,
          }}
          // #797: the guided-interview start is a second *create path*, not a
          // variant of the primary one — as a visible secondary button it made
          // this route show two create buttons where Glossary/ICD/Diagram show
          // one. Secondary actions belong in the overflow menu (ch. 12.1), so
          // it moved there: same action, same `interview-start-cta` testid,
          // exactly one visible create CTA per route.
          overflowActions={[interviewCta]}
        />
        {/* #2215: shared editor grid — pane row + auto footer row. */}
        <div className="editor-split-host">
          <SplitView
            moduleType="needs"
            detailOwnScroll
            treeWidth={treeWidth}
            onTreeWidthChange={setTreeWidth}
            defaultTreeWidth={defaultTreeWidth}
            list={
              <div>
                <NeedList
                  needs={needs}
                  lifecycle={
                    <IncludeDeletedToggle
                      checked={includeDeleted}
                      onChange={setIncludeDeleted}
                      testIdPrefix="need-list"
                    />
                  }
                  selectedId={selectedId}
                  showCreateForm={showCreate}
                  setShowCreateForm={setShowCreate}
                  newTitle={newTitle}
                  setNewTitle={setNewTitle}
                  workspaceId={activeWorkspace?.id ?? null}
                  newDescription={newDescription}
                  setNewDescription={setNewDescription}
                  newCategory={newCategory}
                  setNewCategory={setNewCategory}
                  onSubmitCreate={handleCreateNew}
                  createError={createError}
                  createFieldErrors={createFieldErrors}
                  isCreating={isCreating}
                  onCreateClick={openCreate}
                  createFormRef={createFormRef}
                  createTriggerRef={createTriggerRef}
                  onSelect={selectNeed}
                />
              </div>
            }
            detail={
              need ? (
                <div className={styles.rightPane}>
                  <div className={styles.detailScroll} ref={detailScrollRef}>
                    {/* Spec §5.1 #1: the skip link is the first focusable element of
                    the detail area and the only way into the inspector that does
                    not require walking the form first (#1762 M2). */}
                    {need && (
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
                    {/* DoD 2 (#1762/M2): identity and workflow status have exactly one
                    place — the artifact head of the route, never the inspector
                    (spec §2.2). */}
                    {need && (
                      <div className={styles.artifactHead} data-testid="need-artifact-head">
                        <ArtifactId
                          value={need.uid}
                          fallback={need.id.slice(0, 8)}
                          testId="need-detail-id"
                        />
                        <StatusBadge status={need.status} testId="need-detail-status" />
                      </div>
                    )}
                    {need && (
                      <>
                        <NeedArtifactForm
                          need={need}
                          onSaved={handleSaved}
                          onDeleted={handleDeleted}
                          onDirtyChange={setFormDirty}
                          customFields={customFieldsDraft}
                        />
                        {/* R-1: sibling of the definition-driven form, not inside it
                        — see NeedArtifactForm's docstring for why. */}
                        <div className={styles.customFieldsSection}>
                          <h3 className={styles.customFieldsSectionHeading}>
                            {t("customFields.section")}
                          </h3>
                          <CustomFieldsEditor
                            key={need.id}
                            value={need.custom_fields}
                            onChange={setCustomFieldsDraft}
                          />
                        </div>
                      </>
                    )}

                    {need && (
                      <TraceLinkPanel
                        workspaceId={need.workspace_id}
                        artifactId={need.artifact_id}
                      />
                    )}
                    {/* Issue #1092: the AI derive action's new, single home on this
                    route. `need-ai-derive-btn` is the only AI trigger here, but it
                    shares the icon, the button variant and the "no section without
                    capability" rule with the Requirements and Architecture routes. */}
                    <AiActionSection
                      title={t("aiActions.heading")}
                      hint={t("aiActions.hint")}
                      actions={aiActions}
                    />
                    {derivationStatus && (
                      <div
                        role={derivationIsError ? "alert" : "status"}
                        data-testid="need-derive-status"
                        className={
                          styles.deriveStatus +
                          (derivationIsError ? " " + styles.deriveStatusError : "")
                        }
                      >
                        {derivationStatus}
                      </div>
                    )}
                    {need && derivedDrafts && (
                      <div className={styles.deriveDraftsSection}>
                        <DeriveRequirementsPanel
                          needId={need.id}
                          drafts={derivedDrafts}
                          onAccepted={handleDraftsAccepted}
                          onDiscard={discardDrafts}
                        />
                      </div>
                    )}

                    {/* Manual derive: Requirement from this need + optional
                    architecture allocation — same flow as in the requirements
                    mask. */}
                    {need && (
                      <div className="detail-action-zone">
                        <DeriveRequirementForm
                          isOpen={showDeriveForm}
                          onOpen={openDeriveForm}
                          onCancel={closeDeriveForm}
                          onSubmit={(e) => {
                            e.preventDefault();
                            void handleManualDerive();
                          }}
                          title={deriveTitle}
                          onTitleChange={setDeriveTitle}
                          architectureElements={archElements}
                          architectureElementId={deriveArchId}
                          onArchitectureElementChange={setDeriveArchId}
                          isSubmitting={isManualDeriving}
                          error={deriveError}
                          testIdPrefix="need"
                        />
                      </div>
                    )}
                  </div>
                  {/* Inspector — REQ-L1-095, REQ-L2-RF-034 (detail only). The tabbed
                  shell owns the trace-link read surface; `TraceLinkPanel` above
                  stays the create/delete CRUD surface (#1762/M2). */}
                  {need &&
                    (() => {
                      const needCurrentVersion: VersionRef = {
                        version: need.version,
                        label: `v${need.version}`,
                        createdAt: null,
                        baselineIds: [],
                      };
                      return (
                        <InspectorShell
                          kind="stakeholderNeed"
                          entityId={need.id}
                          artifactPk={need.artifact_id ?? null}
                          currentVersion={needCurrentVersion}
                          coveredRef={detailScrollRef}
                          onShowInSpine={traceFooterVisible ? focusSpine : undefined}
                        />
                      );
                    })()}
                </div>
              ) : null
            }
            ratio={[40, 60]}
            minWidths={[320, 448]}
          />
          {traceFooterVisible && need && (
            <TraceSpineFooter
              artifact={{
                artifactId: need.artifact_id,
                id: need.id,
                artifactType: "StakeholderNeed",
                level: null,
              }}
              onOpenArtifact={(_artifact, entry) => {
                if (entry) navigate(getArtifactRoute(entry.entityType, entry.entityId));
              }}
            />
          )}
        </div>
      </div>
    </>
  );
}
