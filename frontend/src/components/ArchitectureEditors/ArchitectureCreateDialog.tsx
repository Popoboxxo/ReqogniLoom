/**
 * ARCH-L1-001 ReactFrontend — ArchitectureCreateDialog (Presenter).
 *
 * leaf_id: COMP-RF-004 (ArchitectureEditors)
 * req_id:  REQ-L2-RF-004 (Architecture-Editor),
 *          REQ-L3-RF004-001 (CRUD-Operationen — Create/Read/Update/Delete)
 *
 * Extracted verbatim from `ArchitectureEditors.tsx` (option P1 of the
 * component-size review): the create dialog's markup used to be an inline JSX
 * block inside the route's `listPanel`, which made the route file the only
 * place where the dialog's field wiring could be read. The route keeps the
 * decision ("is the dialog open?") and everything that owns state; this
 * component owns the markup and nothing else.
 *
 * No behaviour change:
 *   - the shared `<Dialog>` primitive is the same element, same props, same
 *     test id — the route still renders `{showCreateForm && …}`, so mount and
 *     unmount timing is unchanged (the primitive portals into `document.body`,
 *     so its position in the route's JSX never defined the DOM position),
 *   - every control keeps its id, `data-testid`, label, placeholder, i18n key
 *     and order,
 *   - `field` arrives as a prop and is NOT re-resolved here: the contract comes
 *     from the route's single `useFieldContract("ArchitectureElement")` call, so
 *     the fetch still happens exactly when the dialog opens and the binding
 *     keeps the identity the hook documents as stable,
 *   - the two focus refs are forwarded (#1278/F-08): `initialFocusRef` is the
 *     title input (the pre-Dialog `autoFocus` UX) and `triggerRef` is the
 *     `create-arch-btn` that is disabled while the dialog is open, so the focus
 *     trap can return focus to it on close.
 */

import type { RefObject } from "react";
import type { TFunction } from "i18next";

import { Dialog } from "../shared/Dialog";
import { FormField } from "../shared/FormField";
import { SAVE_SHORTCUT_ARIA } from "../../hooks/useSaveShortcut";
import type { UseFieldContractResult } from "../../hooks/useFieldContract";
import type { ArchitectureElement, ElementType } from "../../types";
import { buildParentOptionLabel, ELEMENT_TYPE_OPTIONS } from "./architecture-editors.logic";
import styles from "./ArchitectureEditors.module.css";
// F-04 (code review, 2026-08-19): shared create-form field styles.
import fieldHints from "../shared/FieldHints.module.css";
import { DuplicateCandidatesPanel } from "../RequirementEditors/DuplicateCandidatesPanel";

export interface ArchitectureCreateDialogProps {
  /** The route's translator — the dialog owns no text of its own. */
  t: TFunction;
  /**
   * Close the dialog (`Dialog.onClose` + the Cancel button). Wired to the
   * route's `handleCancelCreate`, which also resets the create fields.
   */
  onCancel: () => void;
  /**
   * Form submit (the Create button and the `Ctrl`/`Cmd`+`S` chord, which the
   * route's `useSaveShortcut` registers against `formRef`). Wired to the
   * route's `handleInlineCreate`.
   */
  onSubmit: () => void;
  /** The route's `createFormRef` — the shortcut hook's container. */
  formRef: RefObject<HTMLFormElement | null>;
  /** F-08: keeps the title input as the first focus target on open. */
  initialFocusRef: RefObject<HTMLInputElement | null>;
  /** #1278: `create-arch-btn`, blurred by its own `disabled` while open. */
  triggerRef: RefObject<HTMLButtonElement | null>;
  /**
   * The resolved field contract — passed in, never re-resolved here (see the
   * module docstring). `field("title")` drives the required marker *and* the
   * `maxLength` of the title control.
   */
  field: UseFieldContractResult["field"];
  /** #1732: the click-time required message, read by field name. */
  requiredErrors: Record<string, string>;
  /** #1732: drop one click-time message as soon as the user types. */
  clearError: (name?: string) => void;
  /** #340/#1392: the server's `details[].field` messages, read by field name. */
  createFieldErrors: Record<string, string[]>;
  newTitle: string;
  onNewTitleChange: (value: string) => void;
  newDescription: string;
  onNewDescriptionChange: (value: string) => void;
  /** GitHub #2353: sent as `element_type` (defaults to "component"). */
  newElementType: ElementType;
  onNewElementTypeChange: (value: ElementType) => void;
  /** GitHub #2353: narrows `parentOptions` only — never part of the payload. */
  parentFilter: string;
  onParentFilterChange: (value: string) => void;
  /** GitHub #2353: sent as `parent_id` when the tree path passes none. */
  selectedParentId: string | null;
  onSelectedParentIdChange: (value: string | null) => void;
  /** GitHub #2353: the page's already-loaded elements, in tree order. */
  parentOptions: readonly ArchitectureElement[];
  isCreating: boolean;
  workspaceId?: string | null;
}

export function ArchitectureCreateDialog({
  t,
  onCancel,
  onSubmit,
  formRef,
  initialFocusRef,
  triggerRef,
  field,
  requiredErrors,
  clearError,
  createFieldErrors,
  newTitle,
  onNewTitleChange,
  newDescription,
  onNewDescriptionChange,
  newElementType,
  onNewElementTypeChange,
  parentFilter,
  onParentFilterChange,
  selectedParentId,
  onSelectedParentIdChange,
  parentOptions,
  isCreating,
  workspaceId,
}: ArchitectureCreateDialogProps): JSX.Element {
  return (
    <Dialog
      title={t("arch.newElementTitle")}
      onClose={onCancel}
      initialFocusRef={initialFocusRef}
      triggerRef={triggerRef}
      testId="arch-new-dialog"
    >
      <form
        ref={formRef}
        // Native `required` on the controls (via `field(...).controlProps`)
        // carries the `:required` semantics; `noValidate` keeps the browser
        // bubble from pre-empting the app's own `details[].field` error flow.
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
        className={styles.createForm}
      >
        {/* #955: the input carried no id/name/aria-label and this label had
          no `htmlFor`, so the field had no accessible name — only a
          placeholder. Mirrors the description field's `htmlFor`/`id` pair
          right below. */}
        {/* #1393: required marker + #1392: `maxLength` from the server
          contract (`ArchitectureElement.title` is 500 characters). */}
        <FormField
          htmlFor="arch-new-title"
          label={t("editor.title", "Title")}
          required={field("title").required}
          // #1732: the empty-title refusal is a click-time message at the
          // field (role="alert" via FormField), not a disabled button with
          // a standing hint.
          error={requiredErrors.title ?? createFieldErrors.title?.join(", ")}
          labelClassName={styles.createTitleLabel}
        >
          <input
            id="arch-new-title"
            data-testid="arch-new-title-input"
            ref={initialFocusRef}
            type="text"
            value={newTitle}
            onChange={(e) => {
              onNewTitleChange(e.target.value);
              clearError("title");
            }}
            placeholder={t("arch.newElementTitle")}
            className={styles.createTitleInput}
            {...field("title").controlProps}
          />
        </FormField>
        {/* BUG-11: description — an ordinary architectureApi.create() field
          the backend already accepts, previously missing here. */}
        <FormField
          htmlFor="arch-new-description"
          label={t("editor.description")}
          required={field("description").required}
          error={createFieldErrors.description?.join(", ")}
          labelClassName={fieldHints.createLabelInline}
        >
          <textarea
            id="arch-new-description"
            data-testid="arch-new-description-input"
            value={newDescription}
            onChange={(e) => onNewDescriptionChange(e.target.value)}
            rows={3}
            className={fieldHints.createInput}
            {...field("description").controlProps}
          />
        </FormField>

        <DuplicateCandidatesPanel
          workspaceId={workspaceId ?? null}
          title={newTitle}
          description={newDescription}
          artifactType="ArchitectureElement"
        />

        {/* GitHub #2353: the dialog used to hardcode `element_type:
          "component"` and had no parent picker, so `function` elements
          (the only type that accepts a Requirement trace link, #2349)
          were unreachable from the UI. Both fields are optional; the
          defaults reproduce the old payload exactly. */}
        <FormField
          htmlFor="arch-new-type"
          label={t("arch.elementType")}
          required={false}
          labelClassName={fieldHints.createLabelInline}
        >
          <select
            id="arch-new-type"
            data-testid="arch-new-type-select"
            value={newElementType}
            onChange={(e) => onNewElementTypeChange(e.target.value as ElementType)}
            className={fieldHints.createInput}
          >
            {ELEMENT_TYPE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {t(option.labelKey)}
              </option>
            ))}
          </select>
        </FormField>
        {/* Filter first: the workspace may hold many elements, and a native
          select alone is only usable for short lists. */}
        <FormField
          htmlFor="arch-new-parent-filter"
          label={t("arch.parentFilter")}
          required={false}
          labelClassName={fieldHints.createLabelInline}
        >
          <input
            id="arch-new-parent-filter"
            data-testid="arch-new-parent-filter"
            type="text"
            value={parentFilter}
            onChange={(e) => onParentFilterChange(e.target.value)}
            // A filter is not a submit control: Enter here must not create
            // the element from a half-typed dialog.
            onKeyDown={(e) => {
              if (e.key === "Enter") e.preventDefault();
            }}
            placeholder={t("arch.parentFilterPlaceholder")}
            className={fieldHints.createInput}
          />
        </FormField>
        <FormField
          htmlFor="arch-new-parent"
          label={t("arch.parentElement")}
          required={false}
          labelClassName={fieldHints.createLabelInline}
        >
          <select
            id="arch-new-parent"
            data-testid="arch-new-parent-select"
            value={selectedParentId ?? ""}
            onChange={(e) => onSelectedParentIdChange(e.target.value || null)}
            className={fieldHints.createInput}
          >
            <option value="">{t("arch.noParent")}</option>
            {parentOptions.map((el) => (
              <option key={el.id} value={el.id}>
                {buildParentOptionLabel(el)}
              </option>
            ))}
          </select>
        </FormField>

        <div className={styles.createActions}>
          {/* issue #719: shared btn-secondary/btn-primary pair, same as the
            Adr/Risk/Issue/TestCase/Requirement create dialogs. The inline
            styles this replaces had no disabled treatment at all, so the
            submit button looked enabled while `!newTitle.trim()` blocked
            it. */}
          <button
            data-testid="arch-new-cancel-btn"
            type="button"
            className="btn-secondary"
            onClick={onCancel}
          >
            {t("actions.cancel", "Cancel")}
          </button>
          <button
            data-testid="arch-new-save-btn"
            type="submit"
            className="btn-primary"
            disabled={isCreating}
            aria-keyshortcuts={SAVE_SHORTCUT_ARIA}
            title={t("artifactForm.saveShortcutHint", "Speichern (Strg/Cmd+S)")}
          >
            {isCreating ? t("actions.saving", "Saving...") : t("actions.create", "Erstellen")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
