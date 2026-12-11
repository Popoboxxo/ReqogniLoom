/**
 * RequirementPicker (#2354) — the create-test-case dialog's "linked
 * requirement" field.
 *
 * The backend already accepts `linked_requirement_id` on TestCase create and
 * turns it into a `verifies` TraceLink (TestCaseSerializer /
 * TestCaseViewSet.create), and the frontend API type declares it
 * (api/testcases.ts) — but the create dialog had no control for it, so every
 * test case created through the UI was born without a requirement reference
 * ("10/10 Testfälle ohne Bezug").
 *
 * Shape: an editable combobox following the APG "Combobox with List
 * Autocomplete" pattern, same as ArtifactForm's ActorPicker:
 *   - the input carries `role="combobox"` + `aria-autocomplete="list"` +
 *     `aria-expanded` + `aria-controls` (always pointing at the listbox id);
 *   - the popup is a `role="listbox"` whose rows are `role="option"` with
 *     `aria-selected`;
 *   - focus never leaves the input: the visually active row is exposed via
 *     `aria-activedescendant` (rows carry tabIndex={-1} and suppress the
 *     mousedown focus shift).
 *
 * Keyboard contract:
 *   ArrowDown / ArrowUp — open when closed, then move the active row;
 *   Enter               — commit the active row while open;
 *   Escape              — close only the popup, never the enclosing dialog
 *                         (registered as a window capture listener so it runs
 *                         before the Dialog focus trap's document listener,
 *                         the same technique LinkTypeListbox documents);
 *   Tab                 — close and let the browser move focus onward.
 *
 * States: loading (list being fetched), load failed (control disabled with a
 * visible reason, the rest of the dialog keeps working), empty workspace (no
 * requirements at all), no matches for the query, and success. Every
 * interactive element carries a `data-testid`.
 */

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { useTranslation } from "react-i18next";
import { X } from "lucide-react";

import type { Requirement } from "../../types";
import fieldHints from "../shared/FieldHints.module.css";
import styles from "./TestCaseEditors.module.css";

/**
 * Upper bound on rendered rows: a workspace can hold hundreds of
 * requirements, and the dialog must stay responsive. The remaining count is
 * shown as a hint so the cap is never a silent truncation.
 */
const MAX_VISIBLE_OPTIONS = 50;

export interface RequirementPickerProps {
  /** DOM id of the input (the dialog label's `htmlFor` target). */
  id: string;
  /** Base `data-testid`; the input is `${testId}-input`, options `${testId}-option-<id>`. */
  testId: string;
  requirements: Requirement[];
  /** Selected requirement id, or "" for no selection. */
  value: string;
  onChange: (requirementId: string) => void;
  loading?: boolean;
  loadFailed?: boolean;
  /* Injected by the shared <FormField> (cloned onto this element). */
  "aria-describedby"?: string;
  "aria-invalid"?: boolean | "true" | "false";
}

/** `REQ-L1-007 – Title`, falling back to a short id when no uid is set. */
function requirementLabel(requirement: Requirement): string {
  const uid = requirement.uid ?? requirement.id.slice(0, 8);
  return `${uid} – ${requirement.title}`;
}

export function RequirementPicker(props: RequirementPickerProps): JSX.Element {
  const { t } = useTranslation();
  const {
    id,
    testId,
    requirements,
    value,
    onChange,
    loading = false,
    loadFailed = false,
    "aria-describedby": ariaDescribedBy,
    "aria-invalid": ariaInvalid,
  } = props;

  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);

  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listboxId = `${testId}-listbox`;
  const optionId = (requirementId: string): string => `${listboxId}-option-${requirementId}`;

  const unavailable = loading || loadFailed || requirements.length === 0;
  const selected = requirements.find((requirement) => requirement.id === value) ?? null;

  const matches = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    if (!needle) return requirements;
    return requirements.filter(
      (requirement) =>
        requirement.title.toLocaleLowerCase().includes(needle) ||
        (requirement.uid ?? "").toLocaleLowerCase().includes(needle) ||
        requirement.id.toLocaleLowerCase().includes(needle)
    );
  }, [requirements, query]);

  const visibleMatches = matches.slice(0, MAX_VISIBLE_OPTIONS);
  const activeRequirement = visibleMatches[activeIndex];

  // A new query starts without an active row.
  useEffect(() => {
    setActiveIndex(-1);
  }, [query]);

  // Closing clears the active row so the next open starts fresh. Deliberately
  // NOT reset when `open` turns true: ArrowDown/ArrowUp open the popup and set
  // the active row in the same event, and a reset after that commit discarded
  // the first key press (a second press was needed to highlight row 0).
  useEffect(() => {
    if (!open) setActiveIndex(-1);
  }, [open]);

  // Escape closes the popup only. The enclosing <Dialog> owns Escape through a
  // document capture listener; a window capture listener runs earlier and can
  // stop the event before it reaches the trap (see LinkTypeListbox's header).
  useEffect(() => {
    if (!open) return;
    const handleWindowKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      inputRef.current?.focus();
    };
    window.addEventListener("keydown", handleWindowKeyDown, true);
    return () => window.removeEventListener("keydown", handleWindowKeyDown, true);
  }, [open]);

  // Pointer outside the widget closes the popup without closing the dialog.
  useEffect(() => {
    if (!open) return;
    const handleDocumentMouseDown = (event: MouseEvent): void => {
      const target = event.target as Node | null;
      if (target && rootRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener("mousedown", handleDocumentMouseDown);
    return () => document.removeEventListener("mousedown", handleDocumentMouseDown);
  }, [open]);

  const select = (requirement: Requirement): void => {
    onChange(requirement.id);
    setQuery("");
    setOpen(false);
    setActiveIndex(-1);
  };

  const clear = (): void => {
    onChange("");
    setQuery("");
    setOpen(false);
    setActiveIndex(-1);
    inputRef.current?.focus();
  };

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>): void => {
    if (unavailable) return;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setOpen(true);
        setActiveIndex((current) =>
          visibleMatches.length ? (current + 1) % visibleMatches.length : -1
        );
        break;
      case "ArrowUp":
        event.preventDefault();
        setOpen(true);
        setActiveIndex((current) =>
          visibleMatches.length ? (current - 1 + visibleMatches.length) % visibleMatches.length : -1
        );
        break;
      case "Enter":
        if (open && activeRequirement) {
          event.preventDefault();
          select(activeRequirement);
        }
        break;
      case "Tab":
        setOpen(false);
        break;
      default:
        break;
    }
  };

  const placeholder = selected
    ? requirementLabel(selected)
    : t("testcases.linkedRequirement.searchPlaceholder");

  return (
    <div ref={rootRef} className={styles.requirementPickerRoot}>
      <div className={styles.requirementPickerRow}>
        <input
          id={id}
          ref={inputRef}
          data-testid={`${testId}-input`}
          className={fieldHints.createInput}
          type="text"
          role="combobox"
          aria-expanded={open}
          aria-controls={listboxId}
          aria-autocomplete="list"
          aria-activedescendant={
            open && activeRequirement ? optionId(activeRequirement.id) : undefined
          }
          aria-describedby={ariaDescribedBy}
          aria-invalid={ariaInvalid}
          autoComplete="off"
          placeholder={placeholder}
          value={query}
          disabled={unavailable}
          onChange={(event) => {
            setQuery(event.target.value);
            setOpen(true);
          }}
          onFocus={() => {
            if (!unavailable) setOpen(true);
          }}
          onKeyDown={handleKeyDown}
        />
        {selected ? (
          <button
            type="button"
            className={`btn-icon ${styles.requirementPickerClear}`}
            data-testid={`${testId}-clear`}
            aria-label={t("testcases.linkedRequirement.clear")}
            onClick={clear}
          >
            <X aria-hidden="true" size={14} />
          </button>
        ) : null}
      </div>

      {selected ? (
        <p className={styles.requirementPickerStatus} data-testid={`${testId}-selected`}>
          {t("testcases.linkedRequirement.selected", { label: requirementLabel(selected) })}
        </p>
      ) : null}
      {loading ? (
        <p className={styles.requirementPickerStatus} data-testid={`${testId}-loading`}>
          {t("testcases.linkedRequirement.loading")}
        </p>
      ) : null}
      {loadFailed ? (
        <p
          role="alert"
          className={styles.requirementPickerError}
          data-testid={`${testId}-load-error`}
        >
          {t("testcases.linkedRequirement.loadFailed")}
        </p>
      ) : null}
      {!loading && !loadFailed && requirements.length === 0 ? (
        <p className={styles.requirementPickerStatus} data-testid={`${testId}-empty`}>
          {t("testcases.linkedRequirement.empty")}
        </p>
      ) : null}

      {open && !unavailable ? (
        <ul
          id={listboxId}
          role="listbox"
          aria-label={t("testcases.linkedRequirement.label")}
          className={styles.requirementPickerListbox}
          data-testid={`${testId}-listbox`}
        >
          {visibleMatches.length === 0 ? (
            <li
              role="presentation"
              className={styles.requirementPickerStatusRow}
              data-testid={`${testId}-no-match`}
            >
              {t("testcases.linkedRequirement.noMatches", { query: query.trim() })}
            </li>
          ) : (
            visibleMatches.map((requirement, index) => (
              // eslint-disable-next-line jsx-a11y/click-events-have-key-events
              <li
                key={requirement.id}
                id={optionId(requirement.id)}
                role="option"
                aria-selected={requirement.id === value}
                data-testid={`${testId}-option-${requirement.id}`}
                data-value={requirement.id}
                tabIndex={-1}
                className={`btn-ghost ${
                  index === activeIndex
                    ? styles.requirementPickerOptionActive
                    : styles.requirementPickerOption
                }`}
                // Keep focus on the input: the Dialog focus trap would
                // otherwise yank it back to the dialog's first control.
                onMouseDown={(event) => event.preventDefault()}
                onMouseEnter={() => setActiveIndex(index)}
                onClick={() => select(requirement)}
              >
                <span className={styles.requirementPickerOptionUid}>
                  {requirement.uid ?? requirement.id.slice(0, 8)}
                </span>
                <span className={styles.requirementPickerOptionTitle}>{requirement.title}</span>
              </li>
            ))
          )}
          {matches.length > MAX_VISIBLE_OPTIONS ? (
            <li
              role="presentation"
              className={styles.requirementPickerStatusRow}
              data-testid={`${testId}-more`}
            >
              {t("testcases.linkedRequirement.more", {
                remaining: matches.length - MAX_VISIBLE_OPTIONS,
              })}
            </li>
          ) : null}
        </ul>
      ) : null}
    </div>
  );
}

RequirementPicker.displayName = "RequirementPicker";
