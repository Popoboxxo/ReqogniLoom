/**
 * #1087: the hand-written Requirement create fallback.
 *
 * `ArtifactForm` renders this only when the attribute definition could not be
 * loaded (or carries no attributes) — and in exactly that branch the shared
 * renderer disables its own `useSaveShortcut`, because there is no
 * definition-driven save path to drive. The fallback therefore has to own the
 * chord itself, through the same `useSaveShortcut`, so `Ctrl`/`Cmd`+`S` still
 * saves here instead of opening the browser's "Save page as…" over the draft.
 *
 * A standalone component rather than a hook call on `RequirementEditors`: the
 * registry in `useSaveShortcut` grants the chord to the most recently mounted
 * form, and child effects run before parent effects. A parent-level hook would
 * register *after* the definition-driven `ArtifactForm` create dialog and
 * wrongly win over it; mounted inside the fallback subtree, this one registers
 * only when the fallback actually renders.
 */

import { useCallback, useContext, useRef } from "react";
import { useTranslation } from "react-i18next";

import { SAVE_SHORTCUT_ARIA, useSaveShortcut } from "../../hooks/useSaveShortcut";
import { REQ_CATEGORIES } from "../../types";
import { enumLabel } from "../../utils/enumLabels";
import { FormField } from "../shared/FormField";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import fieldHints from "../shared/FieldHints.module.css";
import styles from "./RequirementEditors.module.css";
import { DuplicateCandidatesPanel } from "./DuplicateCandidatesPanel";
import { WorkspaceContext } from "../../context/WorkspaceContext";

/**
 * #1393: the title contract for the fallback path.
 *
 * This component renders precisely when the attribute definition could NOT be
 * resolved, so `useFieldContract` has no server source to read here — but
 * `title` is unconditionally required by the create service, and the column's
 * own bound is statically known: `Requirement.title` is
 * `CharField(max_length=500)` (`backend/persistence/models.py`), the same
 * number `bootstrap_attribute_definitions._length_validation` publishes as
 * `validation.length` on the definition-driven path. Kept as a local constant
 * rather than a second hook call so the failure path issues no extra request.
 */
const FALLBACK_TITLE_CONTRACT = { required: true, maxLength: 500 } as const;

export interface RequirementCreateFallbackFormProps {
  title: string;
  description: string;
  category: string;
  createError: string | null;
  isCreating: boolean;
  onTitleChange: (value: string) => void;
  onDescriptionChange: (value: string) => void;
  onCategoryChange: (value: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
  focusTitle: (input: HTMLInputElement | null) => void;
}

export function RequirementCreateFallbackForm({
  title,
  description,
  category,
  createError,
  isCreating,
  onTitleChange,
  onDescriptionChange,
  onCategoryChange,
  onSubmit,
  onCancel,
  focusTitle,
}: RequirementCreateFallbackFormProps): JSX.Element {
  const { t } = useTranslation();
  const workspaceId = useContext(WorkspaceContext)?.activeWorkspace?.id;
  // #1100 follow-up: the form owns the shortcut, so the hook can tell a covered
  // surface from the interaction context (see useSaveShortcut).
  const formRef = useRef<HTMLFormElement>(null);
  // #1732: the click and the chord share one validation path. An empty title
  // is explained at the field and focused, not hidden behind a disabled button.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
  } = useRequiredValidation();
  const submit = useCallback((): void => {
    const fields = [{ name: "title", value: title, inputId: "new-req-title" }];
    const invalid = validate(fields);
    if (invalid.length > 0) {
      focusFirstInvalid(fields, invalid);
      return;
    }
    onSubmit();
  }, [title, validate, focusFirstInvalid, onSubmit]);
  // This component only exists while the modal is open, so the shortcut is
  // unconditionally enabled; `isSaving` still swallows a held-down chord.
  useSaveShortcut({
    onSave: submit,
    enabled: true,
    isSaving: isCreating,
    containerRef: formRef,
    // #1732: the chord validates like the click, so it must not be gated on
    // the title (that would swallow the explanation).
    canSave: true,
  });

  return (
    <form
      ref={formRef}
      data-testid="create-req-form"
      // Issue #1393: the title control now carries a native `required` flag;
      // `noValidate` keeps the browser's bubble from pre-empting the app's own
      // error flow (the same contract `ArtifactForm` uses).
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className={styles.createForm}
    >
      {/* #1393: marker + native/ARIA required on the one field that is
          unconditionally mandatory, even on the degraded path with no
          definition. */}
      <FormField
        htmlFor="new-req-title"
        label={t("editor.title")}
        required={FALLBACK_TITLE_CONTRACT.required}
        error={requiredErrors.title}
        labelClassName={styles.createLabel}
      >
        <input
          id="new-req-title"
          data-testid="req-new-title-input"
          ref={focusTitle}
          type="text"
          value={title}
          onChange={(e) => {
            onTitleChange(e.target.value);
            clearError("title");
          }}
          disabled={isCreating}
          placeholder={t("editor.newRequirementTitle")}
          className={styles.createInput}
          required
          aria-required="true"
          maxLength={FALLBACK_TITLE_CONTRACT.maxLength}
        />
      </FormField>

      {/* BUG-11: description/category — ordinary create() fields the backend
          already accepts, previously missing from this form. */}
      <label htmlFor="new-req-description" className={fieldHints.createLabelInline}>
        {t("editor.description")}
      </label>
      <textarea
        id="new-req-description"
        data-testid="req-new-description-input"
        value={description}
        onChange={(e) => onDescriptionChange(e.target.value)}
        disabled={isCreating}
        rows={3}
        className={fieldHints.createInput}
      />

      <label htmlFor="new-req-category" className={fieldHints.createLabelInline}>
        {t("editor.category")}
      </label>
      <select
        id="new-req-category"
        data-testid="req-new-category-select"
        value={category}
        onChange={(e) => onCategoryChange(e.target.value)}
        disabled={isCreating}
        className={fieldHints.createInput}
      >
        <option value="">{t("editor.categoryPlaceholder")} --</option>
        {REQ_CATEGORIES.map((cat) => (
          <option key={cat} value={cat}>
            {/* #2116: the create dialog rendered the raw wire value. */}
            {enumLabel(t, "category", cat)}
          </option>
        ))}
      </select>

      <DuplicateCandidatesPanel
        workspaceId={workspaceId}
        title={title}
        description={description}
        artifactType="Requirement"
      />

      {/* #340: the server's own reason (e.g. "contains disallowed content:
          HTML markup is not permitted in free-text fields") belongs directly
          under the field that produced it — see
          docs/architecture/UI_STYLE_GUIDE.md §5.2. */}
      {createError && (
        <p role="alert" data-testid="req-create-error" className={styles.formError}>
          {createError}
        </p>
      )}
      <div className={styles.formActions}>
        {/* issue #719: the create dialog uses the shared
            btn-secondary/btn-primary pair and the "Erstellen" verb like the
            other create dialogs. */}
        <button
          data-testid="req-new-cancel-btn"
          type="button"
          className="btn-secondary"
          onClick={onCancel}
          disabled={isCreating}
        >
          {t("actions.cancel")}
        </button>
        <button
          data-testid="req-new-save-btn"
          type="submit"
          className="btn-primary"
          // BUG-02 / #1732: the title stays required, but the refusal is
          // explained on click (field-level role="alert" + focus) instead of a
          // silent disabled state.
          disabled={isCreating}
          aria-keyshortcuts={SAVE_SHORTCUT_ARIA}
          title={t("artifactForm.saveShortcutHint", "Speichern (Strg/Cmd+S)")}
        >
          {isCreating ? t("actions.saving") : t("actions.create", "Erstellen")}
        </button>
      </div>
    </form>
  );
}
