/**
 * AttributeCreateDialog (Task 3, spec section 4.1).
 *
 * Creates one `kind: "extended"` attribute via `create_global`/
 * `create_workspace` (Task 1/2's new endpoints) — always an immediate API
 * call, not a locally-buffered edit like the rest of `AttributeEditorPage`'s
 * meta-property changes. The options field is intentionally minimal (a
 * comma-separated value list, each entry reused as `value`/`label_de`/
 * `label_en`) — just enough to satisfy `schema.py`'s "enum/multi-enum
 * requires a non-empty options list" rule; the real options editor is Task 6.
 */

import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import type { AttributeType, NewAttributeInput } from "../../api/attribute-definitions";
import { Dialog } from "../shared/Dialog";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import editorStyles from "./AttributeEditor.module.css";
import styles from "./AttributeCreateDialog.module.css";

const ATTRIBUTE_TYPES: readonly AttributeType[] = [
  "text",
  "textarea",
  "number",
  "boolean",
  "enum",
  "multi-enum",
  "date",
  "reference",
  "user",
  "actor",
  "widget",
];

const ENUM_TYPES: ReadonlySet<AttributeType> = new Set(["enum", "multi-enum"]);

const NAME_RE = /^[a-z][a-z0-9_]*$/;

export interface AttributeCreateDialogProps {
  scope: "global" | "workspace";
  /** Pre-filled from the section the "+" button was clicked in. */
  section: string;
  /** Client-side collision pre-check — the server re-validates regardless. */
  existingNames: string[];
  onCreate: (attribute: NewAttributeInput) => Promise<void>;
  onClose: () => void;
}

export function AttributeCreateDialog({
  scope,
  section,
  existingNames,
  onCreate,
  onClose,
}: AttributeCreateDialogProps): JSX.Element {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [type, setType] = useState<AttributeType>("text");
  const [required, setRequired] = useState(false);
  const [sectionValue, setSectionValue] = useState(section);
  const [optionsInput, setOptionsInput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // The submit button lives in the Dialog footer, outside the <form>, so it
  // references the form by id (M-222).
  const formId = useId();

  const handleSubmit = async (): Promise<void> => {
    setError(null);
    const trimmedName = name.trim();
    if (!NAME_RE.test(trimmedName)) {
      setError(t("attributes.create.errorInvalidName"));
      return;
    }
    if (existingNames.includes(trimmedName)) {
      setError(t("attributes.create.errorNameExists"));
      return;
    }

    let options: NewAttributeInput["options"];
    if (ENUM_TYPES.has(type)) {
      const values = optionsInput
        .split(",")
        .map((value) => value.trim())
        .filter(Boolean);
      if (values.length === 0) {
        setError(t("attributes.create.errorOptionsRequired"));
        return;
      }
      options = values.map((value) => ({ value, label_de: value, label_en: value }));
    }

    const trimmedSection = sectionValue.trim() || section;
    setSubmitting(true);
    try {
      await onCreate({
        name: trimmedName,
        type,
        required,
        section: trimmedSection,
        ...(options ? { options } : {}),
      });
      onClose();
    } catch (exc: unknown) {
      // M-221: classify before showing anything, so a transport failure never
      // leaks "TypeError: Failed to fetch" into the alert.
      setError(toUserErrorMessage(exc, t));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      title={t("attributes.create.title")}
      onClose={onClose}
      testId="attribute-create-dialog"
      closeOnBackdropClick={!submitting}
      dismissible={!submitting}
      footer={
        <>
          {/* issue #954: these had no class at all, so they fell back to the
              browser default button box — a different height and radius from
              every other create dialog. Same canonical classes as the
              User/Requirement/Workspace create dialogs. */}
          <button
            type="button"
            className="btn-secondary"
            data-testid="attribute-create-dialog-cancel"
            onClick={onClose}
            disabled={submitting}
          >
            {t("actions.cancel")}
          </button>
          <button
            type="submit"
            form={formId}
            className="btn-primary"
            data-testid="attribute-create-dialog-submit"
            disabled={submitting}
          >
            {t("actions.create")}
          </button>
        </>
      }
    >
      {/* M-222: a real <form>, so Enter in any field submits like the button
          does instead of doing nothing. */}
      <form
        id={formId}
        className={styles.form}
        data-testid="attribute-create-dialog-form"
        onSubmit={(event) => {
          event.preventDefault();
          void handleSubmit();
        }}
      >
        {scope === "workspace" ? (
          <p className={styles.hint} data-testid="attribute-create-dialog-workspace-hint">
            {t("attributes.create.workspaceOnlyHint")}
          </p>
        ) : null}

        {error ? (
          <div
            className={editorStyles.error}
            role="alert"
            data-testid="attribute-create-dialog-error"
          >
            {error}
          </div>
        ) : null}

        <label className={editorStyles.field}>
          <span>{t("attributes.create.name")}</span>
          <input
            className={editorStyles.control}
            type="text"
            data-testid="attribute-create-dialog-name"
            value={name}
            autoFocus
            onChange={(event) => setName(event.target.value)}
          />
        </label>

        <label className={editorStyles.field}>
          <span>{t("attributes.create.type")}</span>
          <select
            className={editorStyles.control}
            data-testid="attribute-create-dialog-type"
            value={type}
            onChange={(event) => setType(event.target.value as AttributeType)}
          >
            {ATTRIBUTE_TYPES.map((option) => (
              <option key={option} value={option}>
                {t(`attributes.types.${option}`, { defaultValue: option })}
              </option>
            ))}
          </select>
        </label>

        {ENUM_TYPES.has(type) ? (
          <label className={editorStyles.field}>
            <span>{t("attributes.create.options")}</span>
            <input
              className={editorStyles.control}
              type="text"
              data-testid="attribute-create-dialog-options"
              value={optionsInput}
              placeholder={t("attributes.create.optionsPlaceholder")}
              onChange={(event) => setOptionsInput(event.target.value)}
            />
          </label>
        ) : null}

        <label className={editorStyles.field}>
          <span>{t("attributes.required")}</span>
          <input
            type="checkbox"
            data-testid="attribute-create-dialog-required"
            checked={required}
            onChange={(event) => setRequired(event.target.checked)}
          />
        </label>

        <label className={editorStyles.field}>
          <span>{t("attributes.section")}</span>
          <input
            className={editorStyles.control}
            type="text"
            data-testid="attribute-create-dialog-section"
            value={sectionValue}
            onChange={(event) => setSectionValue(event.target.value)}
          />
        </label>
      </form>
    </Dialog>
  );
}
