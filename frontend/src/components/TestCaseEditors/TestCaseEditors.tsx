import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { useInterviewStartCta } from "../shared/useInterviewStartCta";
import { IncludeDeletedToggle } from "../shared/IncludeDeletedToggle/IncludeDeletedToggle";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { DuplicateCandidatesPanel } from "../RequirementEditors/DuplicateCandidatesPanel";
import { EditorPageShell } from "../shared/EditorPageShell";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { FormField } from "../shared/FormField";
import { fieldErrorsFromException } from "../shared/ArtifactForm/field-errors";
import { useFieldContract } from "../../hooks/useFieldContract";
import { extractApiErrorMessage } from "../../api/client";
import { TestCaseList } from "./TestCaseList";
import { TestCaseArtifactForm } from "./TestCaseArtifactForm";
import { CustomFieldsEditor } from "../shared/CustomFieldsEditor";
import { BaselineDriftBadge } from "../shared/BaselineDriftBadge/BaselineDriftBadge";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { TraceSpineFooter } from "../shared/TraceSpine";
import { TraceLinkPanel } from "../shared/TraceLinkPanel";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { useTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import { useTreeWidth } from "../../hooks/useTreeWidth";
import { useTestCaseData } from "./useTestCaseData";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useEntityReset } from "../../hooks/use-entity-reset";
import { useFormDirty } from "../../hooks/use-form-dirty";
import { testcasesApi, type TestCaseType } from "../../api/testcases";
import { requirementsApi } from "../../api/requirements";
import type { Requirement } from "../../types";
import { RequirementPicker } from "./RequirementPicker";
// F-04 (code review, 2026-08-19): shared create-form field styles (see
// frontend/src/components/shared/FieldHints.module.css header comment) —
// keeping them in one shared place instead of duplicating them per component.
import fieldHints from "../shared/FieldHints.module.css";
import styles from "./TestCaseEditors.module.css";

/**
 * #864: the real `TestCase.test_type` values (mirror of backend
 * `TestCaseType`). The create form offers them explicitly; the empty string
 * stands for "not specified" (backend column left NULL).
 */
const TEST_TYPE_OPTIONS: readonly TestCaseType[] = [
  "system",
  "integration",
  "unit",
  "inspection",
  "analysis",
  "demonstration",
];

/**
 * #953: the documented create default (REST/MCP schema: "Test type (default
 * 'Unit')", canonical column value `unit`). The dialog preselects it so an
 * untouched form no longer stores `test_type = null` — which used to make the
 * traceability coverage surface look like the requirement had no test at all.
 * The user can still pick "Not specified" explicitly.
 */
const DEFAULT_TEST_TYPE: TestCaseType = "unit";

export default function TestCaseEditors(): JSX.Element {
  const { t } = useTranslation();
  const { id: selectedId } = useParams<{ id?: string }>();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  // Shared with the other artifact routes so the CTA cannot drift.
  const interviewCta = useInterviewStartCta("TestCase");
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const { items, item, isLoading, error, notFound, refresh } = useTestCaseData(
    selectedId,
    includeDeleted
  );
  const [showCreateDialog, setShowCreateDialog] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  // BUG-11 (Systemaudit 2026-08-18, §4): `description` is an ordinary
  // testcasesApi.create() field the backend already accepts — it had no
  // editor in this create dialog.
  const [newDescription, setNewDescription] = useState("");
  // #864: real `TestCase.test_type` column. #953: preselected to the
  // documented default; empty string = "Not specified" (column left NULL).
  const [newTestType, setNewTestType] = useState<TestCaseType | "">(DEFAULT_TEST_TYPE);
  // #2354: the backend's create contract already accepts
  // `linked_requirement_id` (it creates the `verifies` TraceLink), but the
  // dialog had no control for it, so UI-created test cases were born without
  // a requirement reference. "" = no selection -> the key is omitted.
  const [newLinkedRequirementId, setNewLinkedRequirementId] = useState("");
  const [requirementOptions, setRequirementOptions] = useState<Requirement[]>([]);
  const [requirementOptionsState, setRequirementOptionsState] = useState<
    "idle" | "loading" | "ready" | "error"
  >("idle");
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
  const { field } = useFieldContract("TestCase", { enabled: showCreateDialog });

  // #2354: load the workspace's requirements for the create dialog's link
  // picker. A failure never blocks the dialog: the picker goes disabled with a
  // visible reason and the test case can still be created without a link.
  useEffect(() => {
    if (!showCreateDialog || !activeWorkspace) return;
    let cancelled = false;
    setRequirementOptionsState("loading");
    setRequirementOptions([]);
    requirementsApi
      .listAll(activeWorkspace.id)
      .then((rows) => {
        if (cancelled) return;
        setRequirementOptions(rows);
        setRequirementOptionsState("ready");
      })
      .catch((err: unknown) => {
        console.error(err);
        if (cancelled) return;
        setRequirementOptions([]);
        setRequirementOptionsState("error");
      });
    return () => {
      cancelled = true;
    };
  }, [showCreateDialog, activeWorkspace]);

  // Systemaudit 2026-08-27 UI-07: does the currently-open TestCaseForm have
  // unsaved local edits? Reported by the form itself via onDirtyChange.
  // `pendingSelectId` holds a list-row click that arrived while dirty, so it
  // can be confirmed or discarded instead of silently overwriting the open
  // edit — mirrors RequirementEditors' issue #672 handling.
  const [formDirty, setFormDirty] = useState(false);
  const [pendingSelectId, setPendingSelectId] = useState<string | null>(null);

  // Task 22: custom_fields is a free-form JSON blob the definition-driven
  // TestCaseArtifactForm cannot render (no `kind: "extended"` attribute
  // exists for TestCase), so the CustomFieldsEditor lives here as a sibling
  // — same scope boundary as NeedsEditors' customFieldsDraft (Task 23).
  // Reset on test-case switch, not on every refetch of the same one.
  const [customFieldsDraft, setCustomFieldsDraft] = useState<Record<string, unknown>>({});
  // customFieldsDraft must feed the same dirty gate isFormDirty does, or
  // editing only a custom field and switching to another test case silently
  // discards the edit with no unsaved-changes dialog — the CustomFieldsEditor
  // is a sibling of TestCaseArtifactForm, not wired into its own
  // useFormDirty/onDirtyChange at all.
  const { isDirty: customFieldsDirty, markClean: markCustomFieldsClean } = useFormDirty(
    customFieldsDraft,
    item?.custom_fields ?? {}
  );
  useEntityReset(item?.id ?? "__none__", () => {
    const baseline = item?.custom_fields ?? {};
    setCustomFieldsDraft(baseline);
    markCustomFieldsClean(baseline);
  });
  const isFormDirty = formDirty || customFieldsDirty;

  // 12.1/14.2: named after the result ("New Test Case"), not the gesture
  // ("+ New"); also the dialog title, matching ch. 12.8 ("dialog title
  // repeats the label of the button that opened it").
  const newTestCaseLabel = t("testcases.newTestCase", "New Test Case");

  const openCreateDialog = useCallback((): void => {
    setCreateError(null);
    setCreateFieldErrors({});
    setNewTitle("");
    setNewDescription("");
    // #953: every newly opened dialog starts on the documented default again.
    setNewTestType(DEFAULT_TEST_TYPE);
    // #2354: a reopened dialog must not inherit the previous link.
    setNewLinkedRequirementId("");
    setShowCreateDialog(true);
  }, []);

  // Stable identity is required here, not just tidiness: <Dialog>'s focus
  // trap re-runs its setup effect whenever `onClose` changes identity
  // (useFocusTrap depends on it to keep `onEscape` current), which
  // re-focuses the dialog's first element on every call. An inline arrow
  // here would recreate on every keystroke in the title input below and
  // fight the user for focus after each character.
  const closeCreateDialog = useCallback((): void => {
    setShowCreateDialog(false);
    setCreateError(null);
    setCreateFieldErrors({});
    setNewLinkedRequirementId("");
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
      const resp = await testcasesApi.create({
        workspace_id: activeWorkspace.id,
        title: newTitle.trim(),
        // BUG-11: only send what was actually typed.
        ...(newDescription.trim() ? { description: newDescription.trim() } : {}),
        // #864: only send the real test_type column when a type was chosen.
        ...(newTestType ? { test_type: newTestType } : {}),
        // #2354: only when a requirement was picked; the backend then creates
        // the `verifies` TraceLink in the same transaction.
        ...(newLinkedRequirementId ? { linked_requirement_id: newLinkedRequirementId } : {}),
      });
      setNewTitle("");
      setNewDescription("");
      setNewTestType("");
      setNewLinkedRequirementId("");
      setShowCreateDialog(false);
      refresh();
      navigate(`/testcases/${resp.id}`);
    } catch (e) {
      console.error(e);
      const msg = extractApiErrorMessage(e) ?? t("testcases.createFailed");
      // The banner keeps the overall reason (a failure with no field
      // detail must stay visible); the per-field half renders under the
      // control that was named.
      setCreateError(msg);
      setCreateFieldErrors(fieldErrorsFromException(e, msg));
    } finally {
      setIsCreating(false);
    }
  };

  // F-2 (Task 23 fix round 4, reintroduced here — see NeedsEditors'
  // handleSaved for the original fix): a save that touched
  // customFieldsDraft left customFieldsDirty stuck `true` forever without
  // this — markCustomFieldsClean was only ever called from
  // useEntityReset/confirmPendingSelect, never after a successful save, so
  // the very next test-case switch showed a false unsaved-changes dialog.
  const handleSaved = () => {
    markCustomFieldsClean(customFieldsDraft);
    refresh();
  };
  const handleDeleted = () => {
    navigate("/testcases");
    refresh();
  };

  /**
   * Systemaudit 2026-08-27 UI-07: mirrors RequirementEditors'
   * `selectRequirement` (issue #672) — a list-row click used to call
   * `navigate()` directly, which swaps the URL (and therefore the
   * `testCase` prop the open TestCaseForm is bound to) immediately,
   * discarding any unsaved edit with no warning. Unsaved edits now gate the
   * navigation behind a confirmation instead.
   */
  const selectTestCase = useCallback(
    (id: string): void => {
      if (isFormDirty && id !== selectedId) {
        setPendingSelectId(id);
        return;
      }
      navigate(`/testcases/${id}`);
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
    // target test case's own useEntityReset callback fires after navigation.
    markCustomFieldsClean(customFieldsDraft);
    navigate(`/testcases/${target}`);
  }, [pendingSelectId, navigate, customFieldsDraft, markCustomFieldsClean]);

  // Task 5 (Schnitt 2b): the derivation chain now lives inside the footer,
  // so this host only decides *whether* it is mounted (and no longer fires
  // chain RPCs on its own). Test cases are not their own station type in the
  // derivation-chain model — they attach to whatever they verify.
  const [traceFooterVisible] = useTraceFooterVisible();
  // Task 9 / ADR-030: per-module persisted tree width (min matches minWidths[0]).
  const { treeWidth, defaultTreeWidth, setTreeWidth } = useTreeWidth("testcases", { min: 320 });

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
        <button className="btn-secondary" onClick={refresh} data-testid="testcase-reload-btn">
          {t("actions.retry")}
        </button>
      </div>
    );
  }

  return (
    <div data-testid="testcases-page" className={styles.page}>
      {pendingSelectId && (
        <ConfirmDialog
          title={t("editor.unsavedChangesTitle")}
          message={t("editor.unsavedChangesMessage")}
          confirmLabel={t("editor.discardChanges")}
          onConfirm={confirmPendingSelect}
          onCancel={() => setPendingSelectId(null)}
          testId="tc-unsaved-changes-dialog"
        />
      )}
      {/* 12.1: exactly one <h1>, always-visible summary, one primary action —
          replaces the bare "+ New" button that used to live inside
          TestCaseList (issue: the create action sat in the list toolbar, in
          violation of 12.2). */}
      <PageHeader
        title={t("nav.testCases")}
        summary={t("testcases.summary", { count: items.length })}
        primaryAction={{
          label: newTestCaseLabel,
          prefixWithPlus: true,
          onClick: openCreateDialog,
          testId: "create-tc-btn",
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
          moduleType="testcases"
          detailOwnScroll
          treeWidth={treeWidth}
          onTreeWidthChange={setTreeWidth}
          defaultTreeWidth={defaultTreeWidth}
          list={
            <div>
              <TestCaseList
                lifecycle={
                  <IncludeDeletedToggle
                    checked={includeDeleted}
                    onChange={setIncludeDeleted}
                    testIdPrefix="tc-list"
                  />
                }
                items={items}
                selectedId={selectedId}
                onSelect={selectTestCase}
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
                    <div className={styles.artifactHead} data-testid="tc-artifact-head">
                      <ArtifactId
                        value={item.uid}
                        fallback={item.id.slice(0, 8)}
                        testId="tc-detail-id"
                      />
                      <StatusBadge status={item.status} testId="tc-detail-status" />
                    </div>
                  )}
                  {/* #399 (D7): drift badge + CR shortcut live in the editor
                    header only — never in the list rows (N+1). Bound to the
                    BACKING Artifact id (`artifact_id`): the membership
                    endpoint and `affected_item_ids` key on artifacts, not on
                    the TestCase entity pk. */}
                  {item && activeWorkspace && (
                    <BaselineDriftBadge
                      artifactId={item.artifact_id ?? item.id}
                      workspaceId={activeWorkspace.id}
                      artifactTitle={item.title}
                      summary={item.baseline_drift}
                    />
                  )}
                  {/* Plan C T-C3-1 (PR-C10, ENT-C1 = B): the test case detail area
                    gets the same trace-link CRUD list as Risk/ADR/Issue/Need —
                    the read-only trace footer cannot delete a link, and the
                    inspector's Links tab is a
                    read surface (one CRUD surface per screen). Bound to the
                    BACKING Artifact id (`artifact_id ?? id`): trace links live
                    in the Artifact id space, exactly like the drift badge right
                    above. Placed before the form as the task prescribes
                    (Risk/ADR/Issue/Need render theirs after it), but after the
                    drift badge so that artifact-level warning keeps its place
                    under the spine. */}
                  {item && activeWorkspace && (
                    <TraceLinkPanel
                      workspaceId={activeWorkspace.id}
                      artifactId={item.artifact_id ?? item.id}
                    />
                  )}
                  {/* DEVIATION from the plan brief (same class as Risk/Issue/
                    StakeholderNeed, Tasks 19/20/23): `TestCaseArtifactForm`
                    takes a non-nullable `testCase: TestCase` (unlike the
                    deleted `TestCaseForm`, which accepted `testCase:
                    TestCase | null` and rendered the "select a test case"
                    placeholder itself). `item` here is `TestCase | null` (no
                    row selected yet), so that null-guard moves to this call
                    site instead of being lost. */}
                  {item && (
                    <>
                      {activeWorkspace && (
                        <DuplicateCandidatesPanel
                          workspaceId={activeWorkspace.id}
                          title={item.title ?? ""}
                          description={item.description ?? ""}
                          artifactType="TestCase"
                          artifactId={item.id}
                          excludeArtifactId={item.id}
                        />
                      )}
                      <TestCaseArtifactForm
                        testCase={item}
                        onSaved={handleSaved}
                        onDeleted={handleDeleted}
                        onDirtyChange={setFormDirty}
                        customFields={customFieldsDraft}
                        onReviewed={refresh}
                      />
                      {/* Sibling of the definition-driven form, not inside it
                        — see TestCaseArtifactForm's docstring for why. */}
                      <div className={styles.customFieldsSection}>
                        <h3 className={styles.customFieldsSectionHeading}>
                          {t("customFields.section")}
                        </h3>
                        <CustomFieldsEditor
                          key={item.id}
                          value={item.custom_fields}
                          onChange={setCustomFieldsDraft}
                        />
                      </div>
                    </>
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
                    // #1762 (M2): `item.id` = TestCase entity id (versions/diff),
                    // `item.artifact_id` = backing Artifact (comments).
                    return (
                      <InspectorShell
                        kind="testCase"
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
                <ArtifactNotFound backTo="/testcases" />
              </div>
            ) : null
          }
          ratio={[40, 60]}
          minWidths={[320, 448]}
        />
        {traceFooterVisible && item && (
          <TraceSpineFooter
            artifact={{
              // Preserve the pre-migration behavior: the chain was keyed on the
              // TestCase entity pk, not the (now exposed) artifact_id.
              artifactId: item.id,
              id: item.id,
              artifactType: "TestCase",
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
        title={newTestCaseLabel}
        testId="tc-create-dialog"
        formId="tc-create-form"
        // The dialog's own focusable-order default would land on the close
        // (×) button, not the title field — same as CreateWorkspaceModal,
        // point the trap at the field the user actually wants to type into.
        initialFocusRef={titleInputRef}
        onClose={closeCreateDialog}
        onSubmit={handleCreateNew}
        isSaving={isCreating}
        canSave={newTitle.trim().length > 0}
        // #1595: the blocked Create button points at the field hint
        // rendered below, so the disabled state is explainable.
        saveHintId={newTitle.trim().length === 0 ? "tc-new-title-hint" : undefined}
        cancelTestId="tc-create-cancel-btn"
        saveTestId="tc-new-save-btn"
        error={createError}
        errorClassName={styles.createError}
      >
        {/* #1393: required marker from the server contract; #1392: `maxLength`
            from the same definition (`TestCase.title` is 500 characters). */}
        <FormField
          htmlFor="tc-new-title"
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
            id="tc-new-title"
            data-testid="tc-new-title-input"
            type="text"
            value={newTitle}
            onChange={(e) => setNewTitle(e.target.value)}
            placeholder={t("testcases.titlePlaceholder")}
            className={styles.createInput}
            {...field("title").controlProps}
          />
        </FormField>

        {/* BUG-11: description — an ordinary testcasesApi.create() field
            the backend already accepts, previously missing here. */}
        <FormField
          htmlFor="tc-new-description"
          label={t("editor.description", "Description")}
          required={field("description").required}
          error={createFieldErrors.description?.join(", ")}
          labelClassName={fieldHints.createLabel}
        >
          <textarea
            id="tc-new-description"
            data-testid="tc-new-description-input"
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
          artifactType="TestCase"
        />

        {/* #864: real `TestCase.test_type` column — the create contract
            accepts it. #953: preselected to the documented default
            (`unit`); "Not specified" remains an explicit user choice that
            leaves the column NULL. */}
        <FormField
          htmlFor="tc-new-test-type"
          label={t("testcases.testType.label", "Test Type")}
          required={field("test_type").required}
          error={createFieldErrors.test_type?.join(", ")}
          labelClassName={fieldHints.createLabel}
        >
          <select
            id="tc-new-test-type"
            data-testid="tc-new-test-type-select"
            value={newTestType}
            onChange={(e) => setNewTestType(e.target.value as TestCaseType | "")}
            className={fieldHints.createInput}
            {...field("test_type").selectProps}
          >
            <option value="">{t("testcases.testType.none", "Not specified")}</option>
            {TEST_TYPE_OPTIONS.map((type) => (
              <option key={type} value={type}>
                {t(`testcases.testType.${type}`, type)}
              </option>
            ))}
          </select>
        </FormField>

        {/* #2354: the create contract's `linked_requirement_id` had no
            control here, so every UI-created test case landed without a
            `verifies` link. Optional: an empty picker omits the key. */}
        <FormField
          htmlFor="tc-new-requirement"
          label={t("testcases.linkedRequirement.label")}
          required={false}
          error={createFieldErrors.linked_requirement_id?.join(", ")}
          labelClassName={fieldHints.createLabel}
        >
          <RequirementPicker
            id="tc-new-requirement"
            testId="tc-new-requirement"
            requirements={requirementOptions}
            value={newLinkedRequirementId}
            onChange={setNewLinkedRequirementId}
            loading={requirementOptionsState === "idle" || requirementOptionsState === "loading"}
            loadFailed={requirementOptionsState === "error"}
          />
        </FormField>
      </EditorPageShell>
    </div>
  );
}
