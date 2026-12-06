/**
 * #2224: the free-text filter input with typed, positioned parse errors.
 *
 * The component owns *drafting* only: it validates the text through
 * `POST /filters/validate/` while the user types and commits a clean expression
 * to the caller (Enter or blur). The list endpoint re-validates and compiles it
 * server-side, so a stale validation can never bypass the allow-list.
 *
 * Degradation: a failed validation request is not a reason to block the user —
 * the draft stays committable and the server still answers with the structured
 * 400 if it really is invalid.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { filtersApi, type FilterIssue } from "../../../api/filters";
import styles from "./FilterExpressionField.module.css";

export interface FilterExpressionFieldProps {
  workspaceId: string | null;
  /** The committed expression (owned by the container). */
  value: string;
  onCommit: (expression: string) => void;
  testIdPrefix: string;
}

const DEBOUNCE_MS = 350;

export function FilterExpressionField({
  workspaceId,
  value,
  onCommit,
  testIdPrefix,
}: FilterExpressionFieldProps): JSX.Element {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(value);
  const [issues, setIssues] = useState<FilterIssue[]>([]);
  const committed = useRef(value);

  // Keep the draft in sync when the container resets/restores the filter
  // (workspace switch, chip removal). A user's own in-progress draft is kept
  // because the container only changes `value` on a commit/reset.
  useEffect(() => {
    if (value !== committed.current) {
      committed.current = value;
      setDraft(value);
    }
  }, [value]);

  useEffect(() => {
    const trimmed = draft.trim();
    if (!workspaceId || !trimmed) {
      setIssues([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      filtersApi
        .validate(workspaceId, trimmed)
        .then((result) => {
          if (!cancelled) setIssues(result.valid ? [] : result.issues);
        })
        .catch(() => {
          // Validation is advisory; the list endpoint is the authority.
          if (!cancelled) setIssues([]);
        });
    }, DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [draft, workspaceId]);

  const commit = useCallback(() => {
    if (issues.length > 0) return;
    const next = draft.trim();
    committed.current = next;
    onCommit(next);
  }, [draft, issues.length, onCommit]);

  const firstIssue = issues[0];
  return (
    <div className={styles.container}>
      <input
        type="text"
        className={styles.input}
        data-testid={`${testIdPrefix}-filter-expression`}
        aria-label={t("editor.filterExpressionLabel")}
        aria-invalid={firstIssue ? true : undefined}
        aria-describedby={firstIssue ? `${testIdPrefix}-filter-error` : undefined}
        placeholder={t("editor.filterExpressionPlaceholder")}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            commit();
          }
          if (event.key === "Escape") {
            setDraft(committed.current);
            setIssues([]);
          }
        }}
        onBlur={commit}
        spellCheck={false}
        autoComplete="off"
      />
      {firstIssue ? (
        <p
          role="alert"
          id={`${testIdPrefix}-filter-error`}
          data-testid={`${testIdPrefix}-filter-error`}
          className={styles.error}
        >
          {firstIssue.message}{" "}
          {t("editor.filterErrorPosition", {
            position: firstIssue.position + 1,
          })}
        </p>
      ) : null}
    </div>
  );
}

FilterExpressionField.displayName = "FilterExpressionField";
