/**
 * Git prompt libraries — system administration surface (issue #2265 follow-up).
 *
 * Prompt sources used to be configurable only through PROMPT_SOURCE_*
 * environment variables, so attaching a prompt library needed shell access and
 * a redeploy and nothing about it was visible in the product. This section
 * manages them as data: add/edit/remove a library, test the connection, browse
 * the prompts it offers and import one into the built-in editor.
 *
 * Contract notes that shape the UI:
 *  - `ref` must be a tag or a commit SHA; the backend refuses a branch name,
 *    so the field is labelled accordingly rather than validated twice.
 *  - the access token is write-only: it is never returned, only
 *    `auth_token_is_set` is. An empty value therefore means "leave unchanged"
 *    on edit, and the explicit clear button sends an empty string.
 *  - while no enabled library exists the deployment's environment
 *    configuration applies; that state is rendered instead of being implied by
 *    an empty table.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  promptSourcesApi,
  type PromptLibraryBody,
  type PromptLibraryEntry,
  type PromptSource,
  type PromptSourceEnvFallback,
  type PromptSourceTestResult,
} from "../../api/prompt-sources";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import styles from "./PromptSourcesSection.module.css";

export interface PromptSourcesSectionProps {
  /** Reports staged (unsaved) edits so the tab shell can guard a switch. */
  onDirtyChange?: (dirty: boolean) => void;
}

interface DraftState {
  label: string;
  repo_url: string;
  ref: string;
  path: string;
  auth_token: string;
  priority: string;
  is_enabled: boolean;
}

const EMPTY_DRAFT: DraftState = {
  label: "",
  repo_url: "",
  ref: "",
  path: "slots/",
  auth_token: "",
  priority: "100",
  is_enabled: true,
};

function draftFromSource(source: PromptSource): DraftState {
  return {
    label: source.label,
    repo_url: source.repo_url,
    ref: source.ref,
    path: source.path,
    // Never prefilled: the token is write-only and an empty value means
    // "leave the stored one untouched".
    auth_token: "",
    priority: String(source.priority),
    is_enabled: source.is_enabled,
  };
}

export function PromptSourcesSection({ onDirtyChange }: PromptSourcesSectionProps): JSX.Element {
  const { t } = useTranslation();
  const [sources, setSources] = useState<PromptSource[]>([]);
  const [envFallback, setEnvFallback] = useState<PromptSourceEnvFallback | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState<DraftState>(EMPTY_DRAFT);
  const [isFormOpen, setIsFormOpen] = useState(false);
  const [pendingDelete, setPendingDelete] = useState<PromptSource | null>(null);
  const [testResults, setTestResults] = useState<Record<string, PromptSourceTestResult>>({});
  const [libraryFor, setLibraryFor] = useState<string | null>(null);
  const [library, setLibrary] = useState<PromptLibraryEntry[]>([]);
  const [preview, setPreview] = useState<PromptLibraryBody | null>(null);

  /** "<ref> (<sha12>)" of the source whose library is open, if known. */
  const libraryOrigin = useMemo((): string => {
    if (!libraryFor) return "";
    const row = sources.find((entry) => entry.id === libraryFor);
    if (!row) return "";
    const sha = testResults[libraryFor]?.sha || row.last_resolved_sha || "";
    return sha ? `${row.ref} (${sha.slice(0, 12)})` : row.ref;
  }, [libraryFor, sources, testResults]);

  const reload = useCallback(async (): Promise<void> => {
    setLoadError(null);
    try {
      const result = await promptSourcesApi.list();
      setSources(result.sources);
      setEnvFallback(result.env_fallback);
    } catch (err) {
      console.error("PromptSourcesSection: failed to load sources", err);
      setLoadError(toUserErrorMessage(err, t, t("systemSettings.promptSources.loadError")));
    }
  }, [t]);

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    onDirtyChange?.(isFormOpen);
  }, [isFormOpen, onDirtyChange]);

  const closeForm = (): void => {
    setIsFormOpen(false);
    setEditingId(null);
    setDraft(EMPTY_DRAFT);
  };

  const openCreate = (): void => {
    setActionError(null);
    setNotice(null);
    setEditingId(null);
    setDraft(EMPTY_DRAFT);
    setIsFormOpen(true);
  };

  const openEdit = (source: PromptSource): void => {
    setActionError(null);
    setNotice(null);
    setEditingId(source.id);
    setDraft(draftFromSource(source));
    setIsFormOpen(true);
  };

  const submit = async (): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    setNotice(null);
    const payload = {
      label: draft.label.trim(),
      repo_url: draft.repo_url.trim(),
      ref: draft.ref.trim(),
      path: draft.path.trim() || "slots/",
      priority: Number(draft.priority) || 0,
      is_enabled: draft.is_enabled,
      // Omit on edit when left blank, so the stored token survives a rename.
      ...(draft.auth_token || editingId === null ? { auth_token: draft.auth_token } : {}),
    };
    try {
      if (editingId === null) {
        await promptSourcesApi.create(payload);
      } else {
        await promptSourcesApi.update(editingId, payload);
      }
      closeForm();
      setNotice(t("actions.saved"));
      await reload();
    } catch (err) {
      console.error("PromptSourcesSection: failed to save source", err);
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.saveError")));
    } finally {
      setIsBusy(false);
    }
  };

  const clearToken = async (source: PromptSource): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    try {
      await promptSourcesApi.update(source.id, { auth_token: "" });
      await reload();
    } catch (err) {
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.saveError")));
    } finally {
      setIsBusy(false);
    }
  };

  const runTest = async (source: PromptSource): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      const result = await promptSourcesApi.test(source.id);
      setTestResults((previous) => ({ ...previous, [source.id]: result }));
      await reload();
    } catch (err) {
      console.error("PromptSourcesSection: connection test failed", err);
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.testError")));
    } finally {
      setIsBusy(false);
    }
  };

  const openLibrary = async (source: PromptSource): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    setPreview(null);
    try {
      const listing = await promptSourcesApi.listPrompts(source.id);
      setLibrary(listing.prompts);
      setLibraryFor(source.id);
    } catch (err) {
      console.error("PromptSourcesSection: failed to list library prompts", err);
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.libraryError")));
    } finally {
      setIsBusy(false);
    }
  };

  const showPreview = async (sourceId: string, slot: string): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    try {
      setPreview(await promptSourcesApi.readPrompt(sourceId, slot));
    } catch (err) {
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.libraryError")));
    } finally {
      setIsBusy(false);
    }
  };

  const importPrompt = async (sourceId: string, slot: string): Promise<void> => {
    setIsBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      const result = await promptSourcesApi.importPrompt(sourceId, slot);
      const provenance = result?.imported_from;
      const origin = provenance
        ? `${provenance.ref ?? ""}${provenance.sha ? ` (${provenance.sha.slice(0, 12)})` : ""}`
        : "";
      // The findings are advisory: the import already succeeded. They are
      // appended to the success notice rather than raised as an error.
      const findings = result?.findings ?? [];
      const blocking = findings.filter((entry) => entry.severity === "error");
      setNotice(
        [
          t("systemSettings.promptSources.imported", { slot }),
          origin ? t("systemSettings.promptSources.importedFrom", { origin }) : "",
          findings.length > 0
            ? t("systemSettings.promptSources.importFindings", {
                count: findings.length,
                errors: blocking.length,
              })
            : "",
        ]
          .filter(Boolean)
          .join(" ")
      );
    } catch (err) {
      console.error("PromptSourcesSection: failed to import prompt", err);
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.importError")));
    } finally {
      setIsBusy(false);
    }
  };

  const doDelete = async (): Promise<void> => {
    if (!pendingDelete) return;
    setIsBusy(true);
    setActionError(null);
    try {
      await promptSourcesApi.remove(pendingDelete.id);
      if (libraryFor === pendingDelete.id) {
        setLibraryFor(null);
        setLibrary([]);
      }
      setPendingDelete(null);
      await reload();
    } catch (err) {
      console.error("PromptSourcesSection: failed to delete source", err);
      setActionError(toUserErrorMessage(err, t, t("systemSettings.promptSources.saveError")));
    } finally {
      setIsBusy(false);
    }
  };

  if (loadError) {
    return (
      <section className={styles.section} data-testid="prompt-sources-section">
        <h2>{t("systemSettings.promptSources.heading")}</h2>
        <p role="alert" className={styles.error} data-testid="prompt-sources-error">
          {loadError}
        </p>
        <button
          type="button"
          className="btn-secondary"
          data-testid="prompt-sources-retry"
          onClick={() => void reload()}
        >
          {t("actions.retry")}
        </button>
      </section>
    );
  }

  return (
    <section className={styles.section} data-testid="prompt-sources-section">
      <h2>{t("systemSettings.promptSources.heading")}</h2>
      <p className={styles.hint}>{t("systemSettings.promptSources.hint")}</p>

      {envFallback && (
        <p className={styles.envNotice} role="status" data-testid="prompt-sources-env">
          {envFallback.is_active
            ? t("systemSettings.promptSources.envActive", { mode: envFallback.mode })
            : t("systemSettings.promptSources.envInactive", { mode: envFallback.mode })}
          {envFallback.error ? ` ${envFallback.error}` : ""}
        </p>
      )}

      {/* #2106: a six-column table cannot fit 390px; the established
          pattern is to let the table itself be the scrolling sub-region
          instead of widening <main> (see MismatchReviewTable). */}
      <div className={styles.tableScroll}>
        <table className={styles.table} data-testid="prompt-sources-table">
          <caption className="sr-only">{t("systemSettings.promptSources.tableCaption")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("systemSettings.promptSources.colLabel")}</th>
              <th scope="col">{t("systemSettings.promptSources.colRepo")}</th>
              <th scope="col">{t("systemSettings.promptSources.colRef")}</th>
              <th scope="col">{t("systemSettings.promptSources.colPriority")}</th>
              <th scope="col">{t("systemSettings.promptSources.colStatus")}</th>
              <th scope="col">{t("systemSettings.promptSources.colActions")}</th>
            </tr>
          </thead>
          <tbody>
            {sources.length === 0 && (
              <tr>
                <td colSpan={6} data-testid="prompt-sources-empty">
                  {t("systemSettings.promptSources.empty")}
                </td>
              </tr>
            )}
            {sources.map((source) => {
              const result = testResults[source.id];
              const ok = result ? result.ok : source.last_check_ok;
              return (
                <tr key={source.id} data-testid={`prompt-source-row-${source.id}`}>
                  <td>
                    {source.label}
                    {!source.is_enabled && <> · {t("systemSettings.promptSources.disabled")}</>}
                  </td>
                  <td className={styles.repoCell}>{source.repo_url}</td>
                  <td>
                    {source.ref}
                    {source.last_resolved_sha ? (
                      <>
                        <br />
                        <code>{source.last_resolved_sha.slice(0, 12)}</code>
                      </>
                    ) : null}
                  </td>
                  <td>{source.priority}</td>
                  <td>
                    <span
                      className={ok === false ? styles.statusFail : styles.statusOk}
                      data-testid={`prompt-source-status-${source.id}`}
                    >
                      {ok === null || ok === undefined
                        ? t("systemSettings.promptSources.statusUnknown")
                        : ok
                          ? t("systemSettings.promptSources.statusOk")
                          : t("systemSettings.promptSources.statusFail")}
                    </span>
                    {source.auth_token_is_set && (
                      <>
                        {" · "}
                        {t("systemSettings.promptSources.tokenSet")}
                      </>
                    )}
                    {(result?.message || source.last_check_message) && (
                      <div className={styles.hint}>
                        {result?.message || source.last_check_message}
                      </div>
                    )}
                  </td>
                  <td>
                    <div className={styles.rowActions}>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={isBusy}
                        data-testid={`prompt-source-test-${source.id}`}
                        onClick={() => void runTest(source)}
                      >
                        {t("systemSettings.promptSources.test")}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={isBusy}
                        data-testid={`prompt-source-browse-${source.id}`}
                        onClick={() => void openLibrary(source)}
                      >
                        {t("systemSettings.promptSources.browse")}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={isBusy}
                        data-testid={`prompt-source-edit-${source.id}`}
                        onClick={() => openEdit(source)}
                      >
                        {t("actions.edit")}
                      </button>
                      {source.auth_token_is_set && (
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={isBusy}
                          data-testid={`prompt-source-clear-token-${source.id}`}
                          onClick={() => void clearToken(source)}
                        >
                          {t("systemSettings.promptSources.clearToken")}
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-danger"
                        disabled={isBusy}
                        data-testid={`prompt-source-delete-${source.id}`}
                        onClick={() => setPendingDelete(source)}
                      >
                        {t("actions.delete")}
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {actionError && (
        <p role="alert" className={styles.error} data-testid="prompt-sources-action-error">
          {actionError}
        </p>
      )}
      {notice && !actionError && (
        <p role="status" className={styles.notice} data-testid="prompt-sources-notice">
          {notice}
        </p>
      )}

      {isFormOpen ? (
        <form
          className={styles.form}
          data-testid="prompt-source-form"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldLabel")}
            <input
              type="text"
              required
              value={draft.label}
              data-testid="prompt-source-field-label"
              onChange={(e) => setDraft({ ...draft, label: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldRepo")}
            <input
              type="url"
              required
              placeholder="https://git.example.com/prompts.git"
              value={draft.repo_url}
              data-testid="prompt-source-field-repo"
              onChange={(e) => setDraft({ ...draft, repo_url: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldRef")}
            <input
              type="text"
              required
              placeholder="v1.4.2"
              value={draft.ref}
              data-testid="prompt-source-field-ref"
              onChange={(e) => setDraft({ ...draft, ref: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldPath")}
            <input
              type="text"
              value={draft.path}
              data-testid="prompt-source-field-path"
              onChange={(e) => setDraft({ ...draft, path: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldToken")}
            <input
              type="password"
              autoComplete="new-password"
              placeholder={
                editingId === null
                  ? t("systemSettings.promptSources.tokenOptional")
                  : t("systemSettings.promptSources.tokenUnchanged")
              }
              value={draft.auth_token}
              data-testid="prompt-source-field-token"
              onChange={(e) => setDraft({ ...draft, auth_token: e.target.value })}
            />
          </label>
          <label className={styles.field}>
            {t("systemSettings.promptSources.fieldPriority")}
            <input
              type="number"
              value={draft.priority}
              data-testid="prompt-source-field-priority"
              onChange={(e) => setDraft({ ...draft, priority: e.target.value })}
            />
          </label>
          <label className={styles.checkboxField}>
            <input
              type="checkbox"
              checked={draft.is_enabled}
              data-testid="prompt-source-field-enabled"
              onChange={(e) => setDraft({ ...draft, is_enabled: e.target.checked })}
            />
            {t("systemSettings.promptSources.fieldEnabled")}
          </label>
          <div className={styles.actions}>
            <button
              type="submit"
              className="btn-primary"
              disabled={isBusy}
              data-testid="prompt-source-save"
            >
              {t("actions.save")}
            </button>
            <button
              type="button"
              className="btn-secondary"
              disabled={isBusy}
              data-testid="prompt-source-cancel"
              onClick={closeForm}
            >
              {t("actions.cancel")}
            </button>
          </div>
        </form>
      ) : (
        <div className={styles.actions}>
          <button
            type="button"
            className="btn-primary"
            disabled={isBusy}
            data-testid="prompt-source-add"
            onClick={openCreate}
          >
            {t("systemSettings.promptSources.add")}
          </button>
        </div>
      )}

      {libraryFor && (
        <div className={styles.library} data-testid="prompt-source-library">
          <h3>{t("systemSettings.promptSources.libraryHeading")}</h3>
          {/* Provenance before the import, not only after it: an import is a
              fork, so the admin must see which pin the body comes from while
              deciding. */}
          {libraryOrigin && (
            <p className={styles.hint} data-testid="prompt-source-library-origin">
              {t("systemSettings.promptSources.libraryOrigin", {
                origin: libraryOrigin,
              })}
            </p>
          )}
          {library.length === 0 ? (
            <p className={styles.hint} data-testid="prompt-source-library-empty">
              {t("systemSettings.promptSources.libraryEmpty")}
            </p>
          ) : (
            <ul className={styles.libraryList}>
              {library.map((entry) => (
                <li key={entry.name} className={styles.libraryItem}>
                  <span>{entry.name}</span>
                  <span className={styles.rowActions}>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={isBusy}
                      data-testid={`prompt-library-preview-${entry.name}`}
                      onClick={() => void showPreview(libraryFor, entry.name)}
                    >
                      {t("systemSettings.promptSources.preview")}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={isBusy}
                      data-testid={`prompt-library-import-${entry.name}`}
                      onClick={() => void importPrompt(libraryFor, entry.name)}
                    >
                      {t("systemSettings.promptSources.import")}
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {preview && (
            <div className={styles.library}>
              <h4>
                {preview.name} · <code>{preview.provenance.label}</code>
              </h4>
              <pre className={styles.preview} data-testid="prompt-library-preview-body">
                {preview.content}
              </pre>
            </div>
          )}
          <div className={styles.actions}>
            <button
              type="button"
              className="btn-secondary"
              data-testid="prompt-source-library-close"
              onClick={() => {
                setLibraryFor(null);
                setLibrary([]);
                setPreview(null);
              }}
            >
              {t("common.close")}
            </button>
          </div>
        </div>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title={t("systemSettings.promptSources.deleteConfirmTitle")}
          message={t("systemSettings.promptSources.deleteConfirmBody", {
            label: pendingDelete.label,
          })}
          confirmLabel={t("actions.delete")}
          onConfirm={() => void doDelete()}
          onCancel={() => setPendingDelete(null)}
          testId="prompt-source-delete-confirm"
        />
      )}
    </section>
  );
}
