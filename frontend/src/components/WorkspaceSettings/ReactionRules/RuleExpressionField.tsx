/**
 * Expression input for reaction rules (SPEC 5/8).
 *
 * Follows the shared FilterExpressionField combobox pattern: ARIA 1.2
 * combobox over a listbox, ArrowUp/ArrowDown navigation, Enter/Tab accepts,
 * Escape dismisses, Ctrl/Cmd+Space opens on demand, and
 * `aria-activedescendant` tracks the active option. Suggestions are built
 * purely from the reaction capabilities document (fields incl. extended
 * attributes, functions, link types, matrix names), never from filter
 * dialect capabilities.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import type { ReactionCapabilities } from "../../../api/reaction-rules";
import {
  analyzeReactionContext,
  applyReactionSuggestion,
  buildReactionSuggestions,
  type ReactionSuggestion,
} from "./reaction-intellisense";
import styles from "./ReactionRules.module.css";

export interface RuleExpressionFieldProps {
  value: string;
  onChange: (value: string) => void;
  capabilities: ReactionCapabilities | null;
  matrices?: readonly string[];
  testIdPrefix: string;
  label: string;
  placeholder?: string;
  inputId?: string;
  disabled?: boolean;
}

export function RuleExpressionField({
  value,
  onChange,
  capabilities,
  matrices = [],
  testIdPrefix,
  label,
  placeholder,
  inputId,
  disabled = false,
}: RuleExpressionFieldProps): JSX.Element {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(value);
  const [caret, setCaret] = useState(value.length);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const emitted = useRef(value);
  const listboxId = `${testIdPrefix}-suggestions`;

  useEffect(() => {
    if (value !== emitted.current) {
      emitted.current = value;
      setDraft(value);
      setCaret(value.length);
    }
  }, [value]);

  const context = useMemo(() => analyzeReactionContext(draft, caret), [draft, caret]);
  const suggestions = useMemo(
    () => buildReactionSuggestions(context, capabilities, matrices),
    [context, capabilities, matrices]
  );

  useEffect(() => {
    setActiveIndex(0);
  }, [context.kind, context.prefix]);

  const visible = open && suggestions.length > 0;

  const update = useCallback(
    (next: string, nextCaret: number) => {
      setDraft(next);
      setCaret(nextCaret);
      emitted.current = next;
      onChange(next);
    },
    [onChange]
  );

  const accept = useCallback(
    (suggestion: ReactionSuggestion | undefined) => {
      if (!suggestion) return;
      const result = applyReactionSuggestion(draft, context, suggestion);
      update(result.text, result.caret);
      setOpen(true);
      window.requestAnimationFrame(() => {
        const element = inputRef.current;
        if (element) {
          element.focus();
          element.setSelectionRange(result.caret, result.caret);
        }
      });
    },
    [context, draft, update]
  );

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLInputElement>) => {
      if (event.key === " " && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        const element = inputRef.current;
        if (element) setCaret(element.selectionStart ?? element.value.length);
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
      if (event.key === "Escape") {
        setOpen(false);
      }
      if (event.key === "Enter") {
        event.preventDefault();
      }
    },
    [accept, activeIndex, suggestions, visible]
  );

  const activeOptionId = visible ? `${listboxId}-${activeIndex}` : undefined;
  const hintId = `${testIdPrefix}-hint`;

  return (
    <div className={styles.expressionField}>
      <div className={styles.expressionWrap}>
        <input
          ref={inputRef}
          id={inputId}
          type="text"
          className={`field-input ${styles.expressionInput}`}
          data-testid={`${testIdPrefix}-expression`}
          role="combobox"
          aria-label={label}
          aria-expanded={visible}
          aria-controls={listboxId}
          aria-autocomplete="list"
          aria-activedescendant={activeOptionId}
          aria-describedby={hintId}
          placeholder={placeholder ?? t("reactionRules.expressionPlaceholder")}
          value={draft}
          disabled={disabled}
          onChange={(event) => {
            const next = event.target.value;
            const nextCaret = event.target.selectionStart ?? next.length;
            update(next, nextCaret);
            setOpen(true);
          }}
          onSelect={(event) => {
            setCaret(event.currentTarget.selectionStart ?? event.currentTarget.value.length);
          }}
          onKeyUp={(event) => {
            setCaret(event.currentTarget.selectionStart ?? event.currentTarget.value.length);
          }}
          onKeyDown={onKeyDown}
          onBlur={() => setOpen(false)}
          spellCheck={false}
          autoComplete="off"
        />
        {visible ? (
          <ul
            role="listbox"
            id={listboxId}
            aria-label={t("reactionRules.suggestionsLabel")}
            data-testid={`${testIdPrefix}-suggestions`}
            className={styles.listbox}
          >
            {suggestions.map((suggestion, index) => (
              <li key={`${suggestion.kind}-${suggestion.value}`} role="presentation">
                <button
                  type="button"
                  role="option"
                  id={`${listboxId}-${index}`}
                  aria-selected={index === activeIndex}
                  data-testid={`${testIdPrefix}-suggestion-${suggestion.kind}-${suggestion.value}`}
                  className={`btn-ghost ${styles.optionRow} ${
                    index === activeIndex ? styles.optionRowActive : ""
                  }`}
                  tabIndex={-1}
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
                </button>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      <p id={hintId} data-testid={hintId} className={styles.hint}>
        {t("reactionRules.expressionsHint")}
      </p>
    </div>
  );
}

RuleExpressionField.displayName = "RuleExpressionField";
