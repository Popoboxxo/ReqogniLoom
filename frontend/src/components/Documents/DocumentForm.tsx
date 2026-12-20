/**
 * ARCH-L1-001 ReactFrontend — Document editor (Plan F F2-T8).
 *
 * Uses the existing `<MarkdownField>` for the body (Plan C C2) instead of a
 * second markdown editor. Freeze is a first-class editor state: fields named
 * in `frozen_fields` are disabled and omitted from the PATCH, because the
 * service rejects *any* write that touches a frozen field with
 * `409 FIELD_FROZEN` — even when the value is unchanged. `doc_date` stays
 * editable while frozen (F-2).
 */

import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import type { Document, DocumentKind } from "../../types";
import type { DocumentUpdatePayload } from "../../api/documents";
import { DocumentFields, type DocumentFieldsValue } from "./DocumentFields";
import styles from "./Documents.module.css";

export interface DocumentFormProps {
  document: Document;
  isSaving: boolean;
  error: string | null;
  onSave: (payload: DocumentUpdatePayload) => void;
  onCancel: () => void;
}

export function DocumentForm({
  document,
  isSaving,
  error,
  onSave,
  onCancel,
}: DocumentFormProps): JSX.Element {
  const { t } = useTranslation();
  const frozenFields = useMemo(
    () => new Set(document.frozen_fields ?? []),
    [document.frozen_fields]
  );

  const [title, setTitle] = useState(document.title);
  const [kind, setKind] = useState<DocumentKind>(document.kind);
  const [docDate, setDocDate] = useState(document.doc_date ?? "");
  const [description, setDescription] = useState(document.description);
  const [body, setBody] = useState(document.body);
  const [changeReason, setChangeReason] = useState("");

  // M-337: the document can change under the form (background refetch after
  // another writer saved). Re-seed the fields when the source content actually
  // changes, so the form never edits a stale base; a refetch with identical
  // content leaves the draft untouched.
  useEffect(() => {
    setTitle(document.title);
    setKind(document.kind);
    setDocDate(document.doc_date ?? "");
    setDescription(document.description);
    setBody(document.body);
    setChangeReason("");
  }, [
    document.id,
    document.title,
    document.kind,
    document.description,
    document.body,
    document.doc_date,
  ]);

  const titleFrozen = frozenFields.has("title");
  const kindFrozen = frozenFields.has("kind");
  const descriptionFrozen = frozenFields.has("description");
  const bodyFrozen = frozenFields.has("body");

  const payload = useMemo((): DocumentUpdatePayload => {
    const next: DocumentUpdatePayload = {};
    if (!titleFrozen && title !== document.title) next.title = title;
    if (!kindFrozen && kind !== document.kind) next.kind = kind;
    if (!descriptionFrozen && description !== document.description) {
      next.description = description;
    }
    if (!bodyFrozen && body !== document.body) next.body = body;
    if (docDate !== (document.doc_date ?? "")) {
      next.doc_date = docDate || null;
    }
    if (changeReason.trim()) next.change_reason = changeReason.trim();
    return next;
  }, [
    body,
    bodyFrozen,
    changeReason,
    description,
    descriptionFrozen,
    docDate,
    document.body,
    document.description,
    document.doc_date,
    document.kind,
    document.title,
    kind,
    kindFrozen,
    title,
    titleFrozen,
  ]);

  // M-342: a change reason alone is not a change -- it annotates one, so it
  // must never enable Save or produce a reason-only PATCH.
  const hasFieldChanges = Object.keys(payload).some((key) => key !== "change_reason");
  const hasChanges = hasFieldChanges && title.trim().length > 0;

  /** Report one field patch from `<DocumentFields>` into its own state holder. */
  const handleFieldsChange = (patch: Partial<DocumentFieldsValue>): void => {
    if (patch.title !== undefined) setTitle(patch.title);
    if (patch.kind !== undefined) setKind(patch.kind);
    if (patch.docDate !== undefined) setDocDate(patch.docDate);
    if (patch.description !== undefined) setDescription(patch.description);
    if (patch.body !== undefined) setBody(patch.body);
  };

  const submit = (event: React.FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    if (!hasChanges || isSaving) return;
    onSave(payload);
  };

  return (
    <form className={styles.form} data-testid="document-form" onSubmit={submit}>
      <div className={styles.formHeader}>
        <h2 className={styles.detailTitle}>{t("documents.editTitle")}</h2>
      </div>

      {frozenFields.size > 0 && (
        <div role="note" className={styles.freezeBanner}>
          <strong>{t("documents.frozenTitle")}</strong>
          <p>{t("documents.frozenEditHint")}</p>
        </div>
      )}

      <DocumentFields
        idPrefix="document-edit"
        frozenFields={frozenFields}
        disabled={isSaving}
        artifactId={document.artifact_id ?? null}
        value={{ title, kind, docDate, description, body }}
        onChange={handleFieldsChange}
      />

      <div className={styles.field}>
        <label className={styles.label} htmlFor="document-edit-change-reason">
          {t("documents.fieldChangeReason")}
        </label>
        <input
          id="document-edit-change-reason"
          data-testid="document-edit-change-reason"
          className={styles.input}
          type="text"
          value={changeReason}
          maxLength={2000}
          disabled={isSaving}
          onChange={(event) => setChangeReason(event.target.value)}
        />
      </div>

      {error && (
        <p role="alert" className={styles.error} data-testid="document-form-error">
          {error}
        </p>
      )}

      <div className={styles.actions}>
        <button
          type="submit"
          className="btn-primary"
          data-testid="document-save"
          disabled={!hasChanges || isSaving}
        >
          {isSaving ? t("documents.saving") : t("documents.save")}
        </button>
        <button
          type="button"
          className="btn-secondary"
          data-testid="document-cancel"
          onClick={onCancel}
          disabled={isSaving}
        >
          {t("documents.cancel")}
        </button>
      </div>
    </form>
  );
}

DocumentForm.displayName = "DocumentForm";
