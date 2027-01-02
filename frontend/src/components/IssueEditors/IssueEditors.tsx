import { useCallback, useRef, useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { useInterviewStartCta } from "../shared/useInterviewStartCta";
import { IncludeDeletedToggle } from "../shared/IncludeDeletedToggle/IncludeDeletedToggle";
import { EditorPageShell } from "../shared/EditorPageShell";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { FormField } from "../shared/FormField";
import { fieldErrorsFromException } from "../shared/ArtifactForm/field-errors";
import { useFieldContract } from "../../hooks/useFieldContract";
import { extractApiErrorMessage } from "../../api/client";
import { IssueList } from "./IssueList";
import { IssueArtifactForm } from "./IssueArtifactForm";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { TraceLinkPanel } from "../shared/TraceLinkPanel";
import { TraceSpineFooter } from "../shared/TraceSpine";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { useTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import { useTreeWidth } from "../../hooks/useTreeWidth";
import { useIssueData } from "./useIssueData";
import { useWorkspace } from "../../context/WorkspaceContext";
import { issuesApi } from "../../api/issues";
import { CATEGORY_OPTIONS } from "./IssueArtifactForm";
// F-04 (code review, 2026-08-19): shared create-form field styles (see
// frontend/src/components/shared/FieldHints.module.css header comment) —
// keeping them in one shared place instead of duplicating them per component.
import fieldHints from "../shared/FieldHints.module.css";
import { DuplicateCandidatesPanel } from "../RequirementEditors/DuplicateCandidatesPanel";
import styles from "./IssueEditors.module.css";

export default function IssueEditors(): JSX.Element {
  const { t } = useTranslation();
  const { id: selectedId } = useParams<{ id?: string }>();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  // Shared with the other artifact routes so the CTA cannot drift.
  const interviewCta = useInterviewStartCta("Issue");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const { items, item, isLoading, error, notFound, refresh } = useIssueData(
    selectedId,
    includeDeleted
  );
  const [showCreateDialog, setShowCreateDialog] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  // BUG-11 (Systemaudit 2026-08-18, §4): description/category are ordinary
  // issuesApi.create() fields the backend already accepts — they had no
  // editor in this create dialog.
  const [newDescription, setNewDescription] = useState("");
  const [newCategory, setNewCategory] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  // GitHub #1392 (second half): a 400 names the offending field
  // (`details[].field`) — that message belongs next to the control, not
  // only in the dialog's generic banner.
  const [createFieldErrors, setCreateFieldErrors] = useState<Record<string, string[]>>({});
  const [isCreating, setIsCreating] = useState(false);
  const titleInputRef = useRef<HTMLInputElement>(null);
  // GitHub #1393/#1392: `required` and `maxLength` come from the
  // workspace's own configuration (create-form definition first, the
  // attribute definition as the documented fallback) — never from a
  // constant in this file.
  const { field } = useFieldContract("Issue", { enabled: showCreateDialog });

  // 12.1/14.2: named after the result ("New Issue"), not the gesture ("+ New");
  // also the dialog title, matching ch. 12.8 ("dialog title repeats the
  // label of the button that opened it").
  const newIssueLabel = t("issues.newIssue", "New Issue");

  const openCreateDialog = useCallback((): void => {
    setCreateError(null);
    setCreateFieldErrors({});
    setNewTitle("");
    setNewDescription("");
    setNewCategory("");
    setShowCreateDialog(true);
  }, []);

  const closeCreateDialog = useCallback((): void => {
    setShowCreateDialog(false);
    setCreateError(null);
    setCreateFieldErrors({});
  }, []);

  const handleCreateNew = async (): Promise<void> => {
    // FR-U5-01: the same-tick submit guard for the button and the `Ctrl`/`Cmd`+`S`
    // chord now lives in the shared `EditorPageShell` this page renders.
    if (!activeWorkspace) return;
    if (!newTitle.trim()) return;
    setCreateError(null);
    setCreateFieldErrors({});
    setIsCreating(true);
    try {
      const resp = await issuesApi.create({
        workspace_id: activeWorkspace.id,
        title: newTitle.trim(),
        // BUG-11: only send what was actually typed.
        ...(newDescription.trim() ? { description: newDescription.trim() } : {}),
        ...(newCategory ? { category: newCategory } : {}),
      });
      setNewTitle("");
      setNewDescription("");
      setNewCategory("");
      setShowCreateDialog(false);
      refresh();
      navigate(`/issues/${resp.id}`);
    } catch (e) {
      console.error(e);
      const msg = extractApiErrorMessage(e) ?? t("issues.createFailed");
      // The banner keeps the overall reason (a failure with no field
      // detail must stay visible); the per-field half renders under the
      // control that was named.
      setCreateError(msg);
      setCreateFieldErrors(fieldErrorsFromException(e, msg));
    } finally {
      setIsCreating(false);
    }
  };

  const handleSaved = () => {
    refresh();
  };
  const handleDeleted = () => {
    navigate("/issues");
    refresh();
  };

  // Task 5 (Schnitt 2b): the derivation chain now lives inside the footer,
  // so this host only decides *whether* it is mounted (and no longer fires
  // chain RPCs on its own).
  const [traceFooterVisible] = useTraceFooterVisible();
  // Task 9 / ADR-030: per-module persisted tree width (min matches minWidths[0]).
  const { treeWidth, defaultTreeWidth, setTreeWidth } = useTreeWidth("issues", { min: 320 });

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
  // initial load (no data yet), keeping the list visible on detail reloads.
  if (isLoading && items.length === 0) {
    return (
      <p role="status" className={styles.loadingStatus}>
        {t("loading", "Laden...")}
      </p>
    );
  }

  if (error && items.length === 0 && !notFound) {
    return (
      <div role="alert" className={styles.errorContainer}>
        <p className={styles.errorText}>{error.message}</p>
        <button className="btn-secondary" onClick={refresh} data-testid="issue-reload-btn">
          {t("actions.retry")}
        </button>
      </div>
    );
  }

  return (
    <div data-testid="issues-page" className={styles.page}>
      {/* 12.1: exactly one <h1>, always-visible summary, one primary action. */}
      <PageHeader
        title={t("nav.issues")}
        summary={t("issues.summary", { count: items.length })}
        primaryAction={{
          label: newIssueLabel,
          prefixWithPlus: true,
          onClick: openCreateDialog,
          testId: "create-issue-btn",
        }}
        // #797: the guided-interview start is a second *create path*, not a
        // variant of the primary one — as a visible secondary button it made
        // this route show two create buttons where Glossary/ICD/Diagram show
        // one. Secondary actions belong in the overflow menu (ch. 12.1), so
        // it moved there: same action, same `interview-start-cta` testid,
        // exactly one visible create CTA per route.
        overflowActions={[interviewCta]}
      />

      {/* #2215: shared editor grid — pane row + auto footer row (styles/global.css). */}
      <div className="editor-split-host">
        <SplitView
          moduleType="issues"
          detailOwnScroll
          treeWidth={treeWidth}
          onTreeWidthChange={setTreeWidth}
          defaultTreeWidth={defaultTreeWidth}
          list={
            <div>
              <IssueList
                lifecycle={
                  <IncludeDeletedToggle
                    checked={includeDeleted}
                    onChange={setIncludeDeleted}
                    testIdPrefix="issue-list"
                  />
                }
                items={items}
                selectedId={selectedId}
                onSelect={(id) => navigate(`/issues/${id}`)}
                onCreateNew={openCreateDialog}
                workspaceId={activeWorkspace?.id ?? null}
              />
            </div>
          }
          detail={
            item ? (
              <div className={styles.rightPane}>
                <div className={styles.detailScroll} ref={detailScrollRef}>
                  {/* Spec §5.1 #1: the skip link is the first focusable element
                    of the detail area (#1762 M2). */}
                  {item && (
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
                  {/* DoD 2 (#1762/M2): identity + workflow status live in the
                    artifact head of the route, never in the inspector
                    (spec §2.2). */}
                  {item && (
                    <div className={styles.artifactHead} data-testid="issue-artifact-head">
                      <ArtifactId
                        value={item.uid}
                        fallback={item.id.slice(0, 8)}
                        testId="issue-detail-id"
                      />
                      <StatusBadge status={item.status} testId="issue-detail-status" />
                    </div>
                  )}
                  {/* DEVIATION from the plan brief (same class as RiskEditors,
                    Task 19): `IssueArtifactForm` takes a non-nullable
                    `issue: Issue` (unlike the deleted `IssueForm`, which
                    accepted `issue: Issue | null` and rendered the "select an
                    issue" placeholder itself). `item` here is `Issue | null`
                    (no row selected yet), so that null-guard moves to this
                    call site instead of being lost. */}
                  {item && (
                    <IssueArtifactForm
                      issue={item}
                      onSaved={handleSaved}
                      onDeleted={handleDeleted}
                    />
                  )}
                  {/* Task 2.3: the "Neue Verknüpfung" button used to float under
                    the form as an inline-styled one-off, wired to its own
                    CreateTraceLinkDialog instance. TraceLinkPanel already
                    owns a "new link" action in its own header (same as
                    AdrEditors/RiskEditors), so relocating here both fixes the
                    placement and removes the duplicate dialog wiring
                    IssueEditors used to carry on its own. TraceLinkPanel
                    stays as the CRUD surface alongside the read-only Spine
                    above (Task 3.3 decision). */}
                  {item && activeWorkspace && (
                    <TraceLinkPanel workspaceId={activeWorkspace.id} artifactId={item.id} />
                  )}
                </div>
                {item &&
                  (() => {
                    const ver: VersionRef = {
                      version: item.version,
                      label: `v${item.version}`,
                      createdAt: null,
                      baselineIds: [],
                    };
                    // #1762 (M2): same split as AdrEditors — `item.id` for
                    // versions/diff, `item.artifact_id` for the comments route
                    // (#1763 publishes it).
                    return (
                      <InspectorShell
                        kind="issue"
                        entityId={item.id}
                        artifactPk={item.artifact_id ?? null}
                        currentVersion={ver}
                        coveredRef={detailScrollRef}
                        onShowInSpine={traceFooterVisible ? focusSpine : undefined}
                      />
                    );
                  })()}
              </div>
            ) : notFound ? (
              // FE-04 (G5.2): a 404 deep link is a terminal state, not an
              // empty selection.
              <div className={styles.rightPane}>
                <ArtifactNotFound backTo="/issues" />
              </div>
            ) : null
          }
          ratio={[40, 60]}
          minWidths={[320, 448]}
        />
        {traceFooterVisible && item && (
          <TraceSpineFooter
            artifact={{
              artifactId: item.artifact_id,
              id: item.id,
              artifactType: "Issue",
              level: null,
            }}
            onOpenArtifact={(_artifact, entry) => {
              if (entry) navigate(getArtifactRoute(entry.entityType, entry.entityId));
            }}
          />
        )}
      </div>

      <EditorPageShell
        open={showCreateDialog}
        title={newIssueLabel}
        testId="issue-create-dialog"
        formId="issue-create-form"
        initialFocusRef={titleInputRef}
        onClose={closeCreateDialog}
        onSubmit={handleCreateNew}
        isSaving={isCreating}
        canSave={newTitle.trim().length > 0}
        // #1595: the blocked Create button points at the field hint
        // rendered below, so the disabled state is explainable.
        saveHintId={newTitle.trim().length === 0 ? "issue-new-title-hint" : undefined}
        cancelTestId="issue-create-cancel-btn"
        saveTestId="issue-new-save-btn"
        error={createError}
        errorClassName={styles.createError}
      >
        {/* #1393: required marker from the server contract; #1392: `maxLength`
            from the same definition (the column's own 255-character bound). */}
        <FormField
          htmlFor="issue-new-title"
          label={t("editor.title", "Title")}
          required={field("title").required}
          hint={
            newTitle.trim().length === 0
              ? t("editor.titleRequired", "Titel ist erforderlich.")
              : null
          }
          error={createFieldErrors.title?.join(", ")}
          labelClassName={styles.createLabel}
        >
          <input
            ref={titleInputRef}
            id="issue-new-title"
            data-testid="issue-new-title-input"
            type="text"
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder={t("issues.titlePlaceholder", "z. B. Login schlägt bei aktivem SSO fehl")}
            className={styles.createInput}
            {...field("title").controlProps}
          />
        </FormField>

        {/* BUG-11: description/category — ordinary issuesApi.create()
            fields the backend already accepts, previously missing
            here. */}
        <FormField
          htmlFor="issue-new-description"
          label={t("editor.description", "Description")}
          required={field("description").required}
          error={createFieldErrors.description?.join(", ")}
          labelClassName={fieldHints.createLabel}
        >
          <textarea
            id="issue-new-description"
            data-testid="issue-new-description-input"
            value={newDescription}
            onChange={(e) => setNewDescription(e.target.value)}
            rows={3}
            className={fieldHints.createInput}
            {...field("description").controlProps}
          />
        </FormField>

        <DuplicateCandidatesPanel
          workspaceId={activeWorkspace?.id ?? null}
          title={newTitle}
          description={newDescription}
          artifactType="Issue"
        />

        <FormField
          htmlFor="issue-new-category"
          label={t("editor.category", "Category")}
          required={field("category").required}
          error={createFieldErrors.category?.join(", ")}
          labelClassName={fieldHints.createLabel}
        >
          <select
            id="issue-new-category"
            data-testid="issue-new-category-select"
            value={newCategory}
            onChange={(e) => setNewCategory(e.target.value)}
            className={fieldHints.createInput}
            {...field("category").selectProps}
          >
            <option value="">{t("editor.categoryPlaceholder", "Select")} --</option>
            {CATEGORY_OPTIONS.map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
            ))}
          </select>
        </FormField>
      </EditorPageShell>
    </div>
  );
}
