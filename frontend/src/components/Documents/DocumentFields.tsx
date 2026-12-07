/**
 * DocumentFields — the five shared fields of the document create and edit forms
 * (frontend code-health plan P2, A2).
 *
 * HONEST SCOPE — derived from the two real call sites, not from the plan text
 * -------------------------------------------------------------------------
 * `Documents` (create dialog, inside `<EditorPageShell>`) and `DocumentForm`
 * (edit form) each carried the *same* five controls, verified line by line
 * before extraction:
 *
 *   - the title `<input type="text" maxLength={255} required>`,
 *   - the kind `<select>` over the seven document kinds,
 *   - the `docDate` `<input type="date">`,
 *   - the description `<textarea rows={3} maxLength={20000}>`,
 *   - the body `<MarkdownField>`.
 *
 * `required` / `maxLength` / `rows` are properties of the fields themselves and
 * moved WITH them, values unchanged.
 *
 * What deliberately stays in the hosts:
 *   - `DocumentForm` keeps its sixth field (the change reason and its block), the
 *     freeze banner, the form header and the save/cancel actions, its six
 *     `useState` holders, and the payload diffing (`payload` memo,
 *     `hasChanges`). Only the five presentational fields are shared here.
 *   - `Documents` keeps `CreateFormState` / `EMPTY_CREATE_FORM`, `submitCreate`,
 *     `closeCreate`, the `<EditorPageShell>` chrome and the delete dialog.
 *
 * Prop deviation from the plan sketch
 * -----------------------------------
 * `artifactId` was ADDED. `<MarkdownField>` uses the backing artifact id for its
 * glossary-reference affordance, and the edit form already passed
 * `document.artifact_id`. Without the prop the body field would lose that
 * affordance in the edit form. No existing component prop changed —
 * `MarkdownField` already declares `artifactId?: string | null`.
 *
 * Freeze contract (F-1 / F-2) and pinned selectors
 * -----------------------------------------------
 * A field named in `frozenFields` is disabled; the host is the one that drops it
 * from the PATCH. `docDate` is deliberately NOT freeze-gated, because F-2 keeps
 * `doc_date` editable on a released document. `id` and `data-testid` are the
 * same string (`${idPrefix}-<field>`) so the pinned unit/e2e selectors stay
 * byte-identical to the pre-extraction markup.
 */

import type { RefObject } from "react";
import { useTranslation } from "react-i18next";

import { MarkdownField } from "../shared/MarkdownField/MarkdownField";
import type { DocumentKind } from "../../types";
import { DOCUMENT_KIND_OPTIONS } from "./document-kinds";
import styles from "./Documents.module.css";

export interface DocumentFieldsValue {
  title: string;
  kind: DocumentKind;
  docDate: string;
  description: string;
  body: string;
}

export interface DocumentFieldsProps {
  value: DocumentFieldsValue;
  onChange: (patch: Partial<DocumentFieldsValue>) => void;
  /** "document-create" | "document-edit" — drives BOTH id and data-testid. */
  idPrefix: string;
  /** F-1 freeze of the edit form; empty/omitted = editable. */
  frozenFields?: ReadonlySet<string>;
  disabled?: boolean;
  titleInputRef?: RefObject<HTMLInputElement | null>;
  /** NEW vs. the plan sketch: `MarkdownField` needs the artifact id for its
   *  glossary reference. The create form omits it (null); the edit form passes
   *  it through. */
  artifactId?: string | null;
}

/** Shared no-freeze default — one instance, never re-allocated per render. */
const NO_FROZEN_FIELDS: ReadonlySet<string> = new Set();

export function DocumentFields({
  value,
  onChange,
  idPrefix,
  frozenFields = NO_FROZEN_FIELDS,
  disabled = false,
  titleInputRef,
  artifactId = null,
}: DocumentFieldsProps): JSX.Element {
  const { t } = useTranslation();

  const id = (field: string): string => `${idPrefix}-${field}`;

  return (
    <>
      <div className={styles.field}>
        <label className={styles.label} htmlFor={id("title")}>
          {t("documents.fieldTitle")}
        </label>
        <input
          ref={titleInputRef}
          id={id("title")}
          data-testid={id("title")}
          className={styles.input}
          type="text"
          value={value.title}
          maxLength={255}
          required
          disabled={disabled || frozenFields.has("title")}
          onChange={(event) => onChange({ title: event.target.value })}
        />
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={id("kind")}>
          {t("documents.fieldKind")}
        </label>
        <select
          id={id("kind")}
          data-testid={id("kind")}
          className={styles.select}
          value={value.kind}
          disabled={disabled || frozenFields.has("kind")}
          onChange={(event) => onChange({ kind: event.target.value as DocumentKind })}
        >
          {DOCUMENT_KIND_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {t(option.labelKey)}
            </option>
          ))}
        </select>
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={id("date")}>
          {t("documents.fieldDate")}
        </label>
        <input
          id={id("date")}
          data-testid={id("date")}
          className={styles.input}
          type="date"
          value={value.docDate}
          disabled={disabled}
          onChange={(event) => onChange({ docDate: event.target.value })}
        />
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={id("description")}>
          {t("documents.fieldDescription")}
        </label>
        <textarea
          id={id("description")}
          data-testid={id("description")}
          className={styles.textarea}
          value={value.description}
          rows={3}
          maxLength={20000}
          disabled={disabled || frozenFields.has("description")}
          onChange={(event) => onChange({ description: event.target.value })}
        />
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor={id("body")}>
          {t("documents.fieldBody")}
        </label>
        <MarkdownField
          id={id("body")}
          value={value.body}
          onChange={(next) => onChange({ body: next })}
          disabled={disabled || frozenFields.has("body")}
          artifactId={artifactId ?? null}
        />
      </div>
    </>
  );
}

DocumentFields.displayName = "DocumentFields";
