/**
 * #2224: the free-text filter input with typed, positioned parse errors and
 * IntelliSense-style completion.
 *
 * The component owns *drafting* only: it validates the text through
 * `POST /filters/validate/` while the user types and commits a clean expression
 * to the caller (Enter or blur). The list endpoint re-validates and compiles it
 * server-side, so a stale validation can never bypass the allow-list.
 *
 * Completion (this is the part #2477 asked for): the vocabulary comes from
 * `GET /filters/capabilities/` — fields, the operators each field allows, and
 * value suggestions (workflow states, enum options, booleans and the workspace
 * actor set, so `owner == "me"` can be completed instead of guessed). The
 * caret position decides which of the three is offered
 * (`filter-intellisense.ts`); nothing is parsed twice and nothing is invented
 * client-side.
 *
 * Accessibility: the input is an ARIA 1.2 combobox over a listbox — the popup
 * is reachable with ArrowUp/ArrowDown, accepted with Enter/Tab, dismissed with
 * Escape, and `aria-activedescendant` moves the screen-reader focus without
 * moving the DOM focus out of the input. `Ctrl`/`Cmd`+`Space` opens the popup
 * on demand, so completion does not depend on having typed a trigger character.
 *
 * Degradation: a failed validation or capability request is not a reason to
 * block the user — the draft stays committable, completion simply goes quiet,
 * and the server still answers with the structured 400 if the expression really
 * is invalid.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { filtersApi, type FilterCapabilityField, type FilterIssue } from "../../../api/filters";
import {
  analyzeFilterContext,
  applyFilterSuggestion,
  buildFilterSuggestions,
  type FilterSuggestion,
} from "./filter-intellisense";
import styles from "./FilterExpressionField.module.css";

export interface FilterExpressionFieldProps {
  workspaceId: string | null;
  /** The committed expression (owned by the container). */
  value: string;
  onCommit: (expression: string) => void;
  testIdPrefix: string;
  /**
   * Artifact type whose capability document drives validation and completion.
   *
   * Required on purpose: a default would silently validate a TestCase filter
   * against the Requirement field set, and the wrong-but-plausible answer is
   * harder to notice than a missing prop.
   */
  itemType: string;
}

const DEBOUNCE_MS = 350;

export function FilterExpressionField({
  workspaceId,
  value,
  onCommit,
  testIdPrefix,
  itemType,
}: FilterExpressionFieldProps): JSX.Element {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(value);
  const [issues, setIssues] = useState<FilterIssue[]>([]);
  const [fields, setFields] = useState<FilterCapabilityField[]>([]);
  const [caret, setCaret] = useState(value.length);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const committed = useRef(value);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listboxId = `${testIdPrefix}-filter-suggestions`;

  // Keep the draft in sync when the container resets/restores the filter
  // (workspace switch, chip removal). A user's own in-progress draft is kept
  // because the container only changes `value` on a commit/reset.
  useEffect(() => {
    if (value !== committed.current) {
      committed.current = value;
      setDraft(value);
      setCaret(value.length);
    }
  }, [value]);

  // One capability read per workspace/type. The document is small, cacheable
  // and the single source of the completion vocabulary.
  useEffect(() => {
    if (!workspaceId) {
      setFields([]);
      return;
    }
    let cancelled = false;
    filtersApi
      .capabilities(workspaceId, itemType)
      .then((caps) => {
        if (!cancelled) setFields(caps.fields ?? []);
      })
      .catch(() => {
        // Completion is a convenience; the field stays usable without it.
        if (!cancelled) setFields([]);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, itemType]);

  useEffect(() => {
    const trimmed = draft.trim();
    if (!workspaceId || !trimmed) {
      setIssues([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      filtersApi
        .validate(workspaceId, trimmed, itemType)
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
  }, [draft, workspaceId, itemType]);

  const context = useMemo(() => analyzeFilterContext(draft, caret, fields), [draft, caret, fields]);
  const suggestions = useMemo(() => buildFilterSuggestions(context, fields), [context, fields]);

  useEffect(() => {
    setActiveIndex(0);
  }, [context.kind, context.prefix, context.field?.name]);

  const visible = open && suggestions.length > 0;

  const syncCaret = useCallback(() => {
    const element = inputRef.current;
    if (element) setCaret(element.selectionStart ?? element.value.length);
  }, []);

  const accept = useCallback(
    (suggestion: FilterSuggestion) => {
      const next = applyFilterSuggestion(draft, context, suggestion);
      setDraft(next.text);
      setCaret(next.caret);
      setOpen(true);
      window.requestAnimationFrame(() => {
        const element = inputRef.current;
        if (element) {
          element.focus();
          element.setSelectionRange(next.caret, next.caret);
        }
      });
    },
    [context, draft]
  );

  const commit = useCallback(() => {
    if (issues.length > 0) return;
    const next = draft.trim();
    committed.current = next;
    onCommit(next);
  }, [draft, issues.length, onCommit]);

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLInputElement>) => {
      if (event.key === " " && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        syncCaret();
        setOpen(true);
        return;
      }
      if (visible) {
        if (event.key === "ArrowDown") {
          event.preventDefault();
          setActiveIndex((index) => (index + 1) % suggestions.length);
          return;
        }
        if (event.key === "ArrowUp") {
          event.preventDefault();
          setActiveIndex((index) => (index - 1 + suggestions.length) % suggestions.length);
          return;
        }
        if (event.key === "Enter" || event.key === "Tab") {
          event.preventDefault();
          accept(suggestions[activeIndex] ?? suggestions[0]);
          return;
        }
        if (event.key === "Escape") {
          event.preventDefault();
          setOpen(false);
          return;
        }
      }
      if (event.key === "Enter") {
        event.preventDefault();
        commit();
        return;
      }
      if (event.key === "Escape") {
        setDraft(committed.current);
        setCaret(committed.current.length);
        setIssues([]);
      }
    },
    [accept, activeIndex, commit, suggestions, syncCaret, visible]
  );

  const firstIssue = issues[0];
  const activeOptionId = visible ? `${listboxId}-${activeIndex}` : undefined;
  // #2108: `<prefix>-filter-*` is the list toolbar's *control* namespace — the
  // touch-target sweep measures every match against the 44x44 floor. The static
  // completion hint is a description, not a control, so it is named outside that
  // namespace instead of being padded to a touch target it never receives.
  const hintId = `${testIdPrefix}-expression-hint`;
  const describedBy = [firstIssue ? `${testIdPrefix}-filter-error` : null, hintId]
    .filter(Boolean)
    .join(" ");

  return (
    <div className={styles.container}>
      <div className={styles.inputWrap}>
        <input
          ref={inputRef}
          type="text"
          className={styles.input}
          data-testid={`${testIdPrefix}-filter-expression`}
          role="combobox"
          aria-label={t("editor.filterExpressionLabel")}
          aria-invalid={firstIssue ? true : undefined}
          aria-describedby={describedBy}
          aria-expanded={visible}
          aria-controls={listboxId}
          aria-autocomplete="list"
          aria-activedescendant={activeOptionId}
          placeholder={t("editor.filterExpressionPlaceholder")}
          value={draft}
          onChange={(event) => {
            setDraft(event.target.value);
            setCaret(event.target.selectionStart ?? event.target.value.length);
            setOpen(true);
          }}
          onClick={syncCaret}
          onKeyUp={syncCaret}
          onKeyDown={onKeyDown}
          onBlur={() => {
            // The mousedown handler on an option prevents blur, so a click on a
            // suggestion never commits a half-typed token.
            setOpen(false);
            commit();
          }}
          spellCheck={false}
          autoComplete="off"
        />
        {visible ? (
          <ul
            role="listbox"
            id={listboxId}
            aria-label={t("editor.filterSuggestionsLabel")}
            data-testid={`${testIdPrefix}-filter-suggestions`}
            className={styles.listbox}
          >
            {suggestions.map((suggestion, index) => (
              <li
                key={`${suggestion.kind}-${suggestion.value}`}
                role="option"
                id={`${listboxId}-${index}`}
                aria-selected={index === activeIndex}
                data-testid={`${testIdPrefix}-filter-suggestion-${suggestion.value}`}
                className={
                  index === activeIndex ? `${styles.option} ${styles.optionActive}` : styles.option
                }
                onMouseDown={(event) => {
                  event.preventDefault();
                  accept(suggestion);
                }}
                onMouseEnter={() => setActiveIndex(index)}
              >
                <span className={styles.optionLabel}>{suggestion.label}</span>
                {suggestion.detail ? (
                  <span className={styles.optionDetail}>{suggestion.detail}</span>
                ) : null}
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      <p id={hintId} data-testid={hintId} className={styles.hint}>
        {t("editor.filterSuggestionsHint")}
      </p>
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
