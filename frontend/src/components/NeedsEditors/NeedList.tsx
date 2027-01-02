/**
 * NeedList — left-panel navigation for stakeholder needs (REQ-003).
 *
 * Refactored to use the shared WorkspaceTree component for a consistent
 * compact tree-row style across all artifact views (REQ-003).
 *
 * Search + status filter + sort remain in ListToolbar; WorkspaceTree
 * receives the already-filtered list and renders it as compact tree rows.
 */
import { useMemo, useCallback, useRef, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { useNavigate } from "react-router-dom";
import { useArtifactList } from "../../hooks/useArtifactList";
import { useNeedListFilters, type NeedSortKey } from "./use-need-list-filters";
import { ListToolbar } from "../shared/ListToolbar";
import { EmptyState } from "../shared/EmptyState";
import { Dialog } from "../shared/Dialog";
import { FormField } from "../shared/FormField";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import { useFieldContract } from "../../hooks/useFieldContract";
import { SAVE_SHORTCUT_ARIA } from "../../hooks/useSaveShortcut";
import { getStatusBadgeStyle } from "../../utils/statusBadge";
import { WorkspaceTree } from "../shared/WorkspaceTree";
import type { WorkspaceTreeNode } from "../shared/WorkspaceTree";
import type { StakeholderNeed } from "../../types";
import {
  buildStatusFilterOptions,
  compareWorkflowStatus,
  getWorkflowStatusLabel,
} from "../../utils/workflowStatus";
import { isOutdatedState } from "../../utils/outdatedStates";
// F-04 (code review, 2026-08-19): shared create-form field styles (see
// frontend/src/components/shared/FieldHints.module.css header comment) —
// keeping them in one shared place instead of duplicating them per component.
import fieldHints from "../shared/FieldHints.module.css";
import { DuplicateCandidatesPanel } from "../RequirementEditors/DuplicateCandidatesPanel";
import styles from "./NeedList.module.css";

interface NeedListProps {
  needs: StakeholderNeed[];
  selectedId?: string;
  showCreateForm?: boolean;
  setShowCreateForm?: (show: boolean) => void;
  newTitle?: string;
  setNewTitle?: (val: string) => void;
  // BUG-11 (Systemaudit 2026-08-18, §4): description/category are ordinary
  // stakeholderNeedApi.create() fields the backend already accepts — they
  // had no editor in this create form.
  newDescription?: string;
  setNewDescription?: (val: string) => void;
  newCategory?: string;
  setNewCategory?: (val: string) => void;
  onSubmitCreate?: () => void;
  createError?: string | null;
  /** GitHub #1392: `details[].field` messages from the rejected create. */
  createFieldErrors?: Record<string, string[]>;
  /** #1100: a create is in flight — the submit control reflects it. */
  isCreating?: boolean;
  onCreateClick?: () => void;
  /**
   * #1100 follow-up: the create `<form>`, owned by NeedsEditors (which holds
   * the shortcut) but rendered here. Lets `useSaveShortcut` tell a covered
   * surface from the interaction context.
   */
  createFormRef?: RefObject<HTMLFormElement | null>;
  /**
   * #1278: ref to the PageHeader create button, forwarded to the dialog's
   * `triggerRef` — see NeedsEditors for why the disabled trigger cannot be
   * snapshotted via `document.activeElement`.
   */
  createTriggerRef?: RefObject<HTMLElement | null>;
  /**
   * UI-06 (Systemaudit 2026-08-27): optional select gate. When provided,
   * called instead of navigating directly — the parent (NeedsEditors) uses
   * it to intercept a row click while the open NeedForm has unsaved edits
   * (same pattern as RequirementEditors' selectRequirement). Falls back to
   * a direct `navigate()` when omitted, so existing callers/tests that don't
   * pass it keep working unchanged.
   */
  onSelect?: (id: string) => void;
  /** Issue #1257: the active workspace, so the tree can resolve the
   * configured display fields (`user > workspace > global`). */
  workspaceId?: string | null;
  /** #2222: optional "Show outdated" control rendered in the toolbar's
   * lifecycle slot (owned by the container, which holds the toggle state). */
  lifecycle?: React.ReactNode;
}

function sortNeeds(list: StakeholderNeed[], sortKey: NeedSortKey): StakeholderNeed[] {
  const sorted = [...list];
  switch (sortKey) {
    case "title":
      sorted.sort((a, b) => a.title.localeCompare(b.title));
      break;
    case "status":
      sorted.sort(
        (a, b) => compareWorkflowStatus(a.status, b.status) || a.title.localeCompare(b.title)
      );
      break;
    case "updated":
      sorted.sort((a, b) => {
        const d1 = a.updated_at || "";
        const d2 = b.updated_at || "";
        return d2.localeCompare(d1);
      });
      break;
    default:
      break;
  }
  return sorted;
}

/** Map a StakeholderNeed to a WorkspaceTreeNode (flat — no hierarchy). */
function needToNode(need: StakeholderNeed, t: TFunction): WorkspaceTreeNode {
  const style = getStatusBadgeStyle(need.status);
  return {
    id: need.id,
    name: need.title || "Untitled",
    // Issue #932: the readable local uid is searchable — show it in the row too.
    identifier: need.uid,
    parentId: null,
    outdated: isOutdatedState(need.status),
    badge: {
      text: getWorkflowStatusLabel(need.status, t),
      bg: style.background as string,
      color: style.color as string,
    },
  };
}

export function NeedList({
  needs,
  selectedId,
  showCreateForm,
  setShowCreateForm,
  newTitle,
  setNewTitle,
  newDescription,
  setNewDescription,
  newCategory,
  setNewCategory,
  onSubmitCreate,
  createError,
  createFieldErrors,
  isCreating,
  onCreateClick,
  createFormRef,
  createTriggerRef,
  onSelect,
  workspaceId,
  lifecycle,
}: NeedListProps): JSX.Element {
  const { t } = useTranslation();
  // GitHub #1393/#1392: required + `maxLength` from the workspace's own
  // configuration — `StakeholderNeed.title` is required and 500 characters.
  const { field } = useFieldContract("StakeholderNeed", {
    enabled: !!showCreateForm,
  });
  const creationErrors = createFieldErrors ?? {};
  const navigate = useNavigate();
  const {
    listSearch,
    setListSearch,
    statusFilter,
    setStatusFilter,
    sortKey,
    setSortKey,
    resetFilters,
  } = useNeedListFilters();
  // #802: the create form lives in the shared <Dialog> now, which moves the
  // initial focus itself (the dialog's first tabbable element would otherwise
  // be the close button) — so the title field is targeted explicitly instead
  // of relying on `autoFocus`.
  const newTitleInputRef = useRef<HTMLInputElement | null>(null);
  // #1732: the create submit validates on click and explains at the field; the
  // button is only disabled while a create is in flight.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
  } = useRequiredValidation();

  // Phase 3a (F-13): same derivation chain as every other editor list —
  // see useArtifactList. No `getKey`: this list renders through the tree's
  // own nodes (`needToNode` carries uid/badge) instead of a renderRow
  // hydration lookup, so no byId map is built (plan §3.6).
  const filter = useCallback(
    (need: StakeholderNeed, q: string) => {
      if (
        q &&
        !need.title.toLowerCase().includes(q) &&
        !(need.uid && need.uid.toLowerCase().includes(q))
      ) {
        return false;
      }
      if (statusFilter && need.status !== statusFilter) return false;
      return true;
    },
    [statusFilter]
  );

  const { visible: visibleNeeds, treeNodes } = useArtifactList({
    items: needs,
    query: listSearch,
    filter,
    sortItems: sortNeeds,
    sortKey,
    toNode: (need) => needToNode(need, t),
  });

  // GH-453: options are derived from the loaded items, so their values are
  // exactly what `need.status !== statusFilter` compares against — the shared
  // hardcoded list never matched StakeholderNeed's lowercase vocabulary.
  const statusOptions = useMemo(
    () => buildStatusFilterOptions(needs, statusFilter, t),
    [needs, statusFilter, t]
  );

  const hasActiveListControls = Boolean(listSearch || statusFilter);

  return (
    <div>
      <ListToolbar
        testIdPrefix="need-list"
        searchValue={listSearch}
        onSearchChange={setListSearch}
        searchPlaceholder={t("editor.searchPlaceholder", "Search needs...")}
        filters={[
          {
            id: "status",
            allLabel: t("editor.allStatuses", "All Statuses"),
            value: statusFilter,
            options: statusOptions,
            onChange: setStatusFilter,
          },
        ]}
        sortValue={sortKey}
        sortOptions={[
          { value: "default", label: t("editor.sortDefault", "Default") },
          { value: "title", label: t("editor.sortTitleAsc", "Title (A-Z)") },
          { value: "status", label: t("editor.sortStatus", "Status") },
          { value: "updated", label: t("editor.sortUpdatedDesc", "Recently Updated") },
        ]}
        onSortChange={(value) => setSortKey(value as NeedSortKey)}
        sortLabel={t("editor.sortLabel", "Sort by")}
        lifecycle={lifecycle}
        countLabel={
          hasActiveListControls
            ? t("editor.filteredCount", {
                shown: visibleNeeds.length,
                total: needs.length,
              })
            : String(needs.length)
        }
        // #315: the "Neuer Bedarf" primary action now lives in the
        // PageHeader (UI_KONZEPT.md §12.2), not in this list toolbar —
        // matches Adr/Risk/Issue/TestCase editors. `onCreateClick` is still
        // forwarded (below) for the empty-state's own create action.
      />

      {/* #802: the create flow runs through the shared <Dialog> primitive,
          exactly like the other five entity create flows (Requirement/ADR/
          Risk/Issue/TestCase) — real `role="dialog"` + overlay + focus trap +
          Escape-to-close, instead of an inline form wedged between the list
          toolbar and the tree (where the list's own search/filter controls
          shared one DOM scope with the form fields, see #802).
          Form markup, validation, i18n keys and data-testids are unchanged. */}
      {showCreateForm && setShowCreateForm && setNewTitle && onSubmitCreate && (
        <Dialog
          title={t("needs.newNeed", "Neuer Bedarf")}
          onClose={() => setShowCreateForm(false)}
          testId="need-new-dialog"
          initialFocusRef={newTitleInputRef}
          triggerRef={createTriggerRef}
        >
          <form
            data-testid="need-create-form"
            ref={createFormRef}
            // Native `required` on the controls (via `field(...).controlProps`)
            // carries the `:required` semantics; `noValidate` keeps the browser
            // bubble from pre-empting the app's own field-level error flow.
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              const fields = [{ name: "title", value: newTitle, inputId: "need-new-title" }];
              const invalid = validate(fields);
              if (invalid.length > 0) {
                focusFirstInvalid(fields, invalid);
                return;
              }
              onSubmitCreate();
            }}
          >
            <FormField
              htmlFor="need-new-title"
              label={t("editor.title", "Title")}
              required={field("title").required}
              // #1732: the empty-title refusal is a click-time message at the
              // field (role="alert" + aria wiring via FormField), replacing
              // the #1595 disabled button + standing hint.
              error={requiredErrors.title ?? creationErrors.title?.join(", ")}
              labelClassName={fieldHints.createLabel}
            >
              <input
                id="need-new-title"
                type="text"
                data-testid="need-new-title-input"
                ref={newTitleInputRef}
                value={newTitle}
                onChange={(e) => {
                  setNewTitle(e.target.value);
                  clearError("title");
                }}
                placeholder={t("editor.newNeedTitle")}
                className={fieldHints.createInput}
                {...field("title").controlProps}
              />
            </FormField>

            {/* BUG-11: description/category — ordinary
                stakeholderNeedApi.create() fields the backend already accepts,
                previously missing here. */}
            {setNewDescription && (
              <>
                {/* F-05 (code review, 2026-08-19): every other one of the 6
                    create-form fields added this round pairs label/input via
                    htmlFor/id — this one was the odd one out. */}
                <FormField
                  htmlFor="need-new-description"
                  label={t("editor.description", "Description")}
                  required={field("description").required}
                  error={creationErrors.description?.join(", ")}
                  labelClassName={fieldHints.createLabel}
                >
                  <textarea
                    id="need-new-description"
                    data-testid="need-new-description-input"
                    value={newDescription || ""}
                    onChange={(e) => setNewDescription(e.target.value)}
                    rows={3}
                    className={fieldHints.createInput}
                    {...field("description").controlProps}
                  />
                </FormField>
              </>
            )}
            <DuplicateCandidatesPanel
              workspaceId={workspaceId ?? null}
              title={newTitle || ""}
              description={newDescription || ""}
              artifactType="StakeholderNeed"
            />
            {setNewCategory && (
              <>
                <FormField
                  htmlFor="need-new-category"
                  label={t("editor.category", "Category")}
                  required={field("category").required}
                  error={creationErrors.category?.join(", ")}
                  labelClassName={fieldHints.createLabel}
                >
                  <input
                    id="need-new-category"
                    type="text"
                    data-testid="need-new-category-input"
                    value={newCategory || ""}
                    onChange={(e) => setNewCategory(e.target.value)}
                    className={fieldHints.createInput}
                    // N1 (#1392 regression): a text input must spread
                    // `controlProps` — `selectProps` deliberately omits
                    // `maxLength` (a `<select>` cannot carry one), so this
                    // field silently lost `StakeholderNeed.category`'s
                    // 64-character server cap. Sibling title/description above
                    // already use `controlProps`.
                    {...field("category").controlProps}
                  />
                </FormField>
              </>
            )}

            {/* BUG-08: the shared field-error styling (`fieldHints.fieldError`)
                instead of a per-component inline literal. */}
            {createError && (
              <p
                role="alert"
                data-testid="need-create-error"
                // `.fieldErrorBlock` restores the separation the UA <p> margin
                // used to give in this non-gap form (see FieldHints.module.css).
                className={`${fieldHints.fieldError} ${fieldHints.fieldErrorBlock}`}
              >
                {createError}
              </p>
            )}
            {/* The action row stays *inside* the <form>: the E2E specs submit
                via `form button[type="submit"]` (create-need-verification,
                needs-cross-boundary), which the Dialog `footer` slot would
                break by rendering the button outside the form element. */}
            <div className={styles.createActions}>
              <button
                type="button"
                data-testid="need-create-cancel-btn"
                onClick={() => setShowCreateForm(false)}
                className="btn-secondary"
              >
                {t("actions.cancel", "Cancel")}
              </button>
              <button
                type="submit"
                data-testid="need-create-submit-btn"
                // #678: distinct accessible name from the PageHeader's primary
                // action and the empty-state's create action — those two open
                // this form; this one submits it. All three can be visible at
                // once (empty list + open form), and "Create"/"Erstellen" is
                // generic enough to be worth disambiguating explicitly rather
                // than relying on translation strings staying different.
                aria-label={t("needs.submitCreateLabel", "Bedarf jetzt erstellen")}
                disabled={isCreating}
                className="btn-primary"
                // #1100: the submit button is reachable via `Ctrl`/`Cmd`+`S`
                // (wired in NeedsEditors) — advertise the binding here, the
                // same way ArtifactForm annotates its own save control.
                aria-keyshortcuts={SAVE_SHORTCUT_ARIA}
                title={t("artifactForm.saveShortcutHint", "Speichern (Strg/Cmd+S)")}
              >
                {isCreating ? t("actions.saving", "Saving...") : t("actions.create", "Erstellen")}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {/* #179: distinct empty vs. no-match states (ch. 13.3) instead of
          WorkspaceTree's built-in plain-text emptyLabel/noMatchesLabel —
          "there is nothing" wants a create action, "there is something,
          just not under this filter" must not offer one. */}
      {needs.length === 0 ? (
        <EmptyState
          variant="empty"
          testId="need-list-empty"
          title={t("needs.emptyTitle", "Noch keine Bedarfe")}
          description={t(
            "needs.emptyDescription",
            "Stakeholder-Bedarfe beschreiben, was Stakeholder brauchen und warum."
          )}
          actions={
            onCreateClick
              ? [
                  {
                    label: t("needs.newNeed"),
                    prefixWithPlus: true,
                    // #678: same visible wording as the PageHeader's primary
                    // action (both trigger the identical create flow), but a
                    // distinct accessible name — the two buttons coexist in
                    // the DOM whenever the list is empty.
                    ariaLabel: t("needs.emptyCreateLabel", "Ersten Bedarf anlegen"),
                    onClick: onCreateClick,
                    testId: "need-list-empty-create",
                  },
                ]
              : undefined
          }
        />
      ) : visibleNeeds.length === 0 ? (
        <EmptyState variant="no-match" testId="need-list-no-match" onResetFilters={resetFilters} />
      ) : (
        // Unified tree navigation — REQ-003
        // REQ-091: enable virtualization for this hot-path list (threshold 100).
        <WorkspaceTree
          data-testid="need-list-tree"
          nodes={treeNodes}
          selectedId={selectedId}
          onSelect={onSelect ?? ((id) => navigate(`/needs/${id}`))}
          showSearch={false}
          // Issue #1257: resolve the configured tree-display fields for needs.
          itemType="StakeholderNeed"
          workspaceId={workspaceId ?? null}
          virtualize
        />
      )}
    </div>
  );
}

NeedList.displayName = "NeedList";
