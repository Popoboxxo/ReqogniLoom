/**
 * GlossaryView (issues #180/#181/#179 — UI-Konzept rollout remainder).
 *
 * Migrated from a single-column ad-hoc layout to the shared SplitView /
 * ListToolbar / EmptyState pattern used by AdrEditors, RiskEditors,
 * IssueEditors, TestCaseEditors etc. (UI_KONZEPT.md).
 *
 * - Left panel: flat list of glossary terms (no hierarchy — a term has no
 *   parent/child relation), driven by ListToolbar (search + workspace/global
 *   filter).
 * - Right panel: the create/edit form (relocated, unchanged behavior) when
 *   open, otherwise the read-only detail of the selected term (definition,
 *   synonyms incl. C10 synonym-linking, abbreviation, usages via the trace
 *   link inspector).
 *
 * All prior functionality is preserved: workspace/global filtering, search
 * across term + definition, inline create/edit form, C9 trace-link creation
 * for an existing entry, and C10 synonym-linking (free-text synonym ->
 * existing entry, normalized via PATCH since GlossaryTerm has no dedicated
 * synonym-link field on the backend).
 *
 * Structure after the code-health decomposition (pure behavior refactor):
 * list/detail/form/synonym rendering lives in the sibling components
 * (GlossaryTermList, GlossaryDetailPanel, GlossaryTermForm,
 * GlossarySynonyms), the filter/sort/synonym-lookup logic in
 * glossary-view-shared.ts — this file keeps the state wiring and composition.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkspace } from "../../context/WorkspaceContext";
import { glossaryApi } from "../../api/glossary";
import type { GlossaryTerm, LinkType } from "../../types";
import { Link2 } from "lucide-react";
import { SplitView } from "../SplitView/SplitView";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { PageHeader } from "../shared/PageHeader";
import { ListToolbar } from "../shared/ListToolbar";
import { EmptyState } from "../shared/EmptyState";
import { CreateTraceLinkDialog } from "../shared/CreateTraceLinkDialog/create-trace-link-dialog";
import { Dialog } from "../shared/Dialog";
import { AiDerivationDialog } from "../shared/AiDerivationDialog";
import { useHasRole } from "../../hooks/useHasRole";
import { WorkflowStatusEditor } from "../WorkflowStatusEditor";
import styles from "./GlossaryView.module.css";
import { useGlossaryDerive } from "./use-glossary-derive";
import { useGlossaryFilters } from "./use-glossary-filters";
import { useGlossaryTermForm } from "./use-glossary-term-form";
import { useGlossarySynonymLink } from "./use-glossary-synonym-link";
import {
  GLOSSARY_LIFECYCLE_STATUSES,
  buildSynonymLinkIndex,
  filterTerms,
  sortTerms,
} from "./glossary-view-shared";
import type { FilterMode, SortKey } from "./glossary-view-shared";
import { GlossaryTermList } from "./GlossaryTermList";
import { GlossaryDetailPanel } from "./GlossaryDetailPanel";
import { GlossaryTermForm } from "./GlossaryTermForm";
import { GlossarySynonyms } from "./GlossarySynonyms";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

export default function GlossaryView(): JSX.Element {
  const { t } = useTranslation();
  const { activeWorkspace } = useWorkspace();
  // R2/T1-convention: the AI derivation is a write action, so a viewer must not
  // find its trigger in the DOM at all (the server enforces it anyway).
  const hasRole = useHasRole();
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<string | null>(null);
  const {
    searchTerm,
    setSearchTerm,
    filterMode,
    setFilterMode,
    statusFilter,
    setStatusFilter,
    sortKey,
    setSortKey,
    resetFilters,
  } = useGlossaryFilters();

  // Detail-pane selection (view mode) — independent from `editingId` (the
  // edit-form target), so selecting a row for viewing never surfaces the
  // C9 create-link button (that only ever appears while actively editing).
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // Form state (#598 S2 — own module); the term input keeps its focus ref.
  // #802: the create form now lives inside the shared <Dialog>, which moves the
  // initial focus itself — target the term field explicitly (the dialog's
  // first tabbable element is its close button otherwise).
  const termInputRef = useRef<HTMLInputElement | null>(null);

  // C9 (REQ-006): trace-link creation dialog for the selected glossary entry.
  const [showLinkDialog, setShowLinkDialog] = useState(false);

  // #1360 (W12c): the shared AI review dialog's state for the glossary
  // derivation (preview drafts, write bookkeeping, result message).

  // M-393: every load gets a monotonically increasing id. A response that no
  // longer belongs to the newest load (workspace switch, overlapping reload)
  // is dropped instead of overwriting fresher state, and a reload of the same
  // workspace keeps the visible list instead of flashing the loading state.
  const loadRequestId = useRef(0);

  const loadTerms = async (): Promise<void> => {
    if (!activeWorkspace) return;
    const requestId = ++loadRequestId.current;
    setLoadError(null);
    try {
      const data = await glossaryApi.list(activeWorkspace.id);
      if (requestId !== loadRequestId.current) return;
      setTerms(data);
    } catch (err) {
      if (requestId !== loadRequestId.current) return;
      console.error(err);
      setLoadError(toUserErrorMessage(err, t) || t("glossary.loadFailed"));
    } finally {
      if (requestId === loadRequestId.current) setLoading(false);
    }
  };

  useEffect(() => {
    // A workspace switch starts in the loading state; the cleanup below
    // invalidates whatever request is still in flight for the old workspace.
    setLoading(true);
    void loadTerms();
    return () => {
      loadRequestId.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeWorkspace?.id]);

  const {
    isFormOpen,
    editingId,
    formData,
    formError,
    formFieldErrors,
    isSubmitting,
    handleSubmit,
    handleEdit,
    openCreateForm,
    closeForm,
    resetForm,
    updateFormField,
  } = useGlossaryTermForm({
    workspaceId: activeWorkspace?.id,
    t,
    reloadTerms: loadTerms,
    onSelect: setSelectedId,
  });

  const {
    deriveOpen,
    deriveDrafts,
    deriveLoading,
    deriveLoadError,
    deriveSaving,
    deriveSubmitError,
    deriveStatus,
    openDeriveDialog,
    closeDeriveDialog,
    handleDeriveDecision,
  } = useGlossaryDerive({
    workspaceId: activeWorkspace?.id,
    t,
    reloadTerms: loadTerms,
  });

  // C10 (REQ-006): synonym linking (own module, #598 S2).
  const {
    linkingSynonym,
    synonymLinkQuery,
    setSynonymLinkQuery,
    toggleSynonymLinking,
    closeSynonymLinking,
    handleLinkSynonym,
  } = useGlossarySynonymLink({
    t,
    reloadTerms: loadTerms,
    onError: setRowError,
  });

  // C10 (REQ-006): case-insensitive term-text index backing
  // resolveSynonymLink — see glossary-view-shared.ts.
  const termsByName = useMemo(() => buildSynonymLinkIndex(terms), [terms]);

  const handleDelete = async (id: string) => {
    if (confirm(t("glossary.deleteConfirm"))) {
      try {
        setRowError(null);
        await glossaryApi.delete(id);
        if (selectedId === id) setSelectedId(null);
        if (editingId === id) {
          closeForm();
          resetForm();
        }
        loadTerms();
      } catch (err) {
        console.error("Failed to delete term", err);
        setRowError(toUserErrorMessage(err, t) || t("glossary.deleteFailed"));
      }
    }
  };

  const handleSelect = (term: GlossaryTerm) => {
    // M-394: the edit form owns the detail pane while it is open. Selecting a
    // different row closes it (discarding the draft) so the form and the
    // inspector always describe the same term.
    if (isFormOpen && editingId && editingId !== term.id) {
      closeForm();
      resetForm();
    }
    setSelectedId(term.id);
  };

  const filteredTerms = useMemo(
    () =>
      sortTerms(
        filterTerms(terms, {
          searchTerm,
          filterMode,
          statusFilter,
          workspaceId: activeWorkspace?.id,
        }),
        sortKey
      ),
    [terms, searchTerm, filterMode, statusFilter, sortKey, activeWorkspace?.id]
  );

  const hasActiveListControls = Boolean(searchTerm || filterMode !== "workspace" || statusFilter);

  // #1762/M5 (mirrors M1–M4): the inspector's programmatic focus targets live
  // in the route, not in the shell — the shell only receives `coveredRef` for
  // the `inert` bracket and never reads the detail area's DOM itself. Declared
  // before the workspace guard: hooks must run on every render.
  const detailScrollRef = useRef<HTMLDivElement | null>(null);

  const focusInspectorHeading = (): void => {
    document.getElementById("inspector-heading")?.focus();
  };

  if (!activeWorkspace)
    return <div className={styles.workspacePrompt}>{t("workspace.selectFirst")}</div>;

  const selectedTerm = selectedId ? terms.find((term) => term.id === selectedId) : null;

  // The version history/diff routes take the entity id (`GET
  // /glossary/<term.id>/versions/`); only the comments route takes the backing
  // Artifact UUID (D5) — `global_uuid` *is* that id (#1266/#1763).
  const inspectorVersion: VersionRef | undefined =
    selectedTerm && typeof selectedTerm.version === "number"
      ? {
          version: selectedTerm.version,
          label: `v${selectedTerm.version}`,
          createdAt: selectedTerm.updated_at ?? null,
          baselineIds: [],
        }
      : undefined;

  // ---------------------------------------------------------------------------
  // Left panel: flat list (no hierarchy — glossary terms have no parent/child).
  // ---------------------------------------------------------------------------
  const listPanel = (
    <div data-testid="glossary-list">
      {/* #1266: how version-bound references to these terms resolve. The
          per-field "raise to head" bulk action lives in the markdown editor
          (MarkdownPreview), where the write still goes through the artifact's
          own update path (audit/version snapshots intact). */}
      <p className={styles.referenceHint} data-testid="glossary-reference-hint">
        {activeWorkspace.glossary_reference_mode === "always_head"
          ? t("glossary.referenceHintAlwaysHead")
          : t("glossary.referenceHintPinned")}
      </p>
      <ListToolbar
        testIdPrefix="glossary-list"
        searchValue={searchTerm}
        onSearchChange={setSearchTerm}
        searchPlaceholder={t("glossary.searchPlaceholder")}
        filters={[
          {
            id: "mode",
            allLabel: t("glossary.all", "Alle"),
            value: filterMode,
            options: [
              { value: "workspace", label: t("glossary.workspace", "Workspace") },
              { value: "global", label: t("glossary.global", "Global") },
            ],
            onChange: (v) => setFilterMode(v as FilterMode),
          },
          {
            // GESAMTTEST_BERICHT_2026-08-21.md §6: status filter, matching
            // every sibling artifact list's ListToolbar.
            id: "status",
            allLabel: t("editor.allStatuses", "All Statuses"),
            value: statusFilter,
            options: GLOSSARY_LIFECYCLE_STATUSES.map((s) => ({
              value: s,
              label: t(`glossary.lifecycleStatus.${s}`, s),
            })),
            onChange: setStatusFilter,
          },
        ]}
        sortValue={sortKey}
        sortOptions={[
          { value: "default", label: t("editor.sortDefault", "Default") },
          { value: "term", label: t("editor.sortTitleAsc", "Title (A-Z)") },
          { value: "status", label: t("editor.sortStatus", "Status") },
          { value: "updated", label: t("editor.sortUpdatedDesc", "Recently Updated") },
        ]}
        onSortChange={(v) => setSortKey(v as SortKey)}
        sortLabel={t("editor.sortLabel", "Sort by")}
        countLabel={
          hasActiveListControls
            ? t("editor.filteredCount", { shown: filteredTerms.length, total: terms.length })
            : String(terms.length)
        }
      />

      {loadError && (
        <p role="alert" data-testid="glossary-load-error" className={styles.alert}>
          {loadError}
        </p>
      )}
      {rowError && (
        <p role="alert" data-testid="glossary-row-error" className={styles.alert}>
          {rowError}
        </p>
      )}

      {loading ? (
        <EmptyState variant="loading" testId="glossary-loading" label={t("glossary.loading")} />
      ) : terms.length === 0 ? (
        // ch. 13.3: "there is nothing" — offer the create action.
        <EmptyState
          variant="empty"
          testId="glossary-empty"
          title={t("glossary.emptyTitle", "Noch keine Begriffe")}
          description={t(
            "glossary.emptyDescription",
            "Glossarbegriffe halten Definitionen, Synonyme und Abkürzungen konsistent."
          )}
          actions={[
            {
              label: t("glossary.addTerm"),
              prefixWithPlus: true,
              onClick: openCreateForm,
              testId: "glossary-empty-create",
            },
          ]}
        />
      ) : filteredTerms.length === 0 ? (
        // ch. 13.3: "there is something, just not under this filter" — only a
        // filter/search reset, never a create action.
        <EmptyState variant="no-match" testId="glossary-no-match" onResetFilters={resetFilters} />
      ) : (
        <GlossaryTermList
          terms={filteredTerms}
          selectedId={selectedId}
          onSelect={handleSelect}
          onEdit={handleEdit}
          onDelete={handleDelete}
        />
      )}
    </div>
  );

  // ---------------------------------------------------------------------------
  // Right panel: create/edit form (relocated, unchanged behavior) OR
  // read-only detail (definition, synonyms, abbreviation, usages).
  //
  // #802: *creating* a term now happens in the shared <Dialog> primitive, like
  // every other artifact route's create action (Requirement/ADR/Risk/Issue/
  // TestCase) — same overlay, focus trap and Escape-to-close behaviour. Editing
  // an existing term keeps the in-pane form (the edit surface of the other
  // routes is their right-pane form too), which is why the fields below are
  // rendered from one shared markup source instead of being duplicated.
  // ---------------------------------------------------------------------------

  // #802: the create flow, rendered through the shared Dialog primitive. The
  // term field takes the initial focus explicitly — the trap's first tabbable
  // element would otherwise be the dialog's close button.
  const createDialog =
    isFormOpen && !editingId ? (
      <Dialog
        title={t("glossary.addTerm")}
        onClose={closeForm}
        testId="glossary-create-dialog"
        initialFocusRef={termInputRef}
      >
        <GlossaryTermForm
          formData={formData}
          editingId={editingId}
          errorMessage={formError}
          termInputRef={termInputRef}
          onSubmit={handleSubmit}
          onFieldChange={updateFormField}
          fieldErrors={formFieldErrors}
          isSubmitting={isSubmitting}
          onClose={closeForm}
        />
      </Dialog>
    ) : null;

  const detailPanel =
    isFormOpen && editingId ? (
      <GlossaryTermForm
        formData={formData}
        editingId={editingId}
        heading={t("glossary.editTerm")}
        errorMessage={formError}
        termInputRef={termInputRef}
        onSubmit={handleSubmit}
        onFieldChange={updateFormField}
        fieldErrors={formFieldErrors}
        isSubmitting={isSubmitting}
        onClose={closeForm}
      >
        {/* REQ-173: WorkflowEngine-driven status editor. Only for existing
          entries — a term being created has no artifact ID yet. Since #831 the
          Glossary API exposes `status` like every other artifact, so the
          freshly loaded value is passed as the pre-transitions badge fallback;
          the editor still resolves the authoritative state from the workflow
          endpoint. */}
        {editingId && (
          <div className={styles.marginBottom4}>
            <WorkflowStatusEditor
              artifactType="glossary"
              artifactId={editingId}
              currentStatus={terms.find((term) => term.id === editingId)?.status}
              onTransitionComplete={loadTerms}
            />
          </div>
        )}

        {/* C9 (REQ-006): trace-link creation for the entry being edited.
          Only available for existing entries (editingId set) — a term
          being created has no artifact ID yet to link from. */}
        {editingId && activeWorkspace && (
          <div className={styles.marginBottom4}>
            <button
              type="button"
              data-testid="glossary-create-link-button"
              onClick={() => setShowLinkDialog(true)}
              className="btn-secondary"
            >
              <Link2 size={16} />
              <span>{t("traceability.create", "Neue Verknüpfung")}</span>
            </button>
            <CreateTraceLinkDialog
              workspaceId={activeWorkspace.id}
              sourceId={editingId}
              isOpen={showLinkDialog}
              onClose={() => setShowLinkDialog(false)}
              onCreated={() => {
                setShowLinkDialog(false);
                loadTerms();
              }}
              allowedTypes={["requirement", "architecture", "testcase"]}
              defaultLinkType={(activeWorkspace.default_link_type as LinkType) || "derives-from"}
            />
          </div>
        )}
      </GlossaryTermForm>
    ) : selectedTerm ? (
      <GlossaryDetailPanel
        term={selectedTerm}
        onEdit={handleEdit}
        onDelete={handleDelete}
        synonyms={
          <GlossarySynonyms
            term={selectedTerm}
            terms={terms}
            synonymLinkIndex={termsByName}
            linkingSynonym={linkingSynonym}
            synonymLinkQuery={synonymLinkQuery}
            onToggleLinking={toggleSynonymLinking}
            onSynonymLinkQueryChange={setSynonymLinkQuery}
            onCancelLinking={closeSynonymLinking}
            onLinkSynonym={handleLinkSynonym}
            onEditLinked={handleEdit}
          />
        }
      />
    ) : (
      <EmptyState
        variant="empty"
        testId="glossary-select-prompt"
        title={t("glossary.selectTitle", "Kein Begriff ausgewählt")}
        description={t(
          "glossary.selectTerm",
          "Begriff aus der Liste auswählen, um Details anzuzeigen."
        )}
      />
    );

  const detailPane = (
    <div className={styles.detailPane}>
      <div className={styles.detailColumn} ref={detailScrollRef}>
        {/* Spec §5.1 #1: the skip link is the first focusable element of the
            detail area and the only way into the inspector that does not
            require walking the detail first (#1762 M5). */}
        {selectedTerm && (
          <a
            href="#inspector-heading"
            className={`btn-ghost ${styles.inspectorSkipLink}`}
            data-testid="inspector-skip-link"
            onClick={(event) => {
              event.preventDefault();
              focusInspectorHeading();
            }}
          >
            {t("sidebar.inspector.skipLink", "Direkt zum Inspektor")}
          </a>
        )}
        {detailPanel}
      </div>

      {/* #1762/M5: one shell as the right column, instead of the
          stacked sidebar that used to sit inside the detail block. Glossary has
          no derivation chain, so the Links tab lists every type as a row and
          the tab is labelled "Verwendungen" (spec §11 D8). */}
      {selectedTerm && (
        <InspectorShell
          kind="glossary"
          entityId={selectedTerm.id}
          artifactPk={selectedTerm.global_uuid ?? null}
          currentVersion={inspectorVersion}
          coveredRef={detailScrollRef}
        />
      )}
    </div>
  );

  return (
    <div data-testid="glossary-view" className={styles.viewRoot}>
      {/* No `secondaryActions` here on purpose: the interview CTA that the
          other artifact routes carry is deliberately absent, because a
          glossary term is not an interview-capable artifact type — see
          INTERVIEW_ARTIFACT_TYPES in constants/interviewArtifactTypes.ts,
          which lists the eight types the interview engine can produce and
          does not include glossary terms. This is a real gap in the header's
          action row, not an oversight; please do not "fix" it by adding a
          CTA that would navigate to a `?start=` value the engine rejects. */}
      <PageHeader
        title={t("nav.glossary", "Glossary")}
        summary={t("glossary.summary", { count: terms.length, defaultValue: "{{count}} Begriffe" })}
        primaryAction={{
          label: t("glossary.addTerm"),
          prefixWithPlus: true,
          onClick: openCreateForm,
          testId: "create-glossary-term-btn",
        }}
        // #1358/#1360: the derivation had no UI entry. Same overflow pattern
        // as Requirements' PDF export; editor-only (write action).
        overflowActions={
          hasRole("editor")
            ? [
                {
                  label: t("aiDerivation.glossaryAction"),
                  onClick: () => void openDeriveDialog(),
                  disabled: deriveLoading || !activeWorkspace,
                  testId: "glossary-derive-btn",
                },
              ]
            : []
        }
      />

      {deriveStatus && (
        <p role="status" data-testid="glossary-derive-status" className={styles.referenceHint}>
          {deriveStatus}
        </p>
      )}

      {deriveOpen && (
        <AiDerivationDialog
          open
          title={t("aiDerivation.glossaryDialogTitle")}
          sourceLabel={t("aiDerivation.glossarySource")}
          drafts={deriveDrafts}
          isLoading={deriveLoading}
          loadError={deriveLoadError}
          isSubmitting={deriveSaving}
          submitError={deriveSubmitError}
          onConfirm={() => void handleDeriveDecision(false)}
          onReviewLater={() => void handleDeriveDecision(true)}
          onDiscard={closeDeriveDialog}
          testIdPrefix="glossary-derive"
        />
      )}

      {/* #802: sibling of the SplitView — <Dialog> portals into document.body
          itself, so the create form is not clipped by either pane. */}
      {createDialog}

      <div className={styles.splitViewWrap}>
        {/* #2218: no term selected and no edit form → no detail pane; the
            glossary list takes the full content width. */}
        <SplitView
          list={listPanel}
          detail={(isFormOpen && editingId) || selectedTerm ? detailPane : null}
        />
      </div>
    </div>
  );
}
