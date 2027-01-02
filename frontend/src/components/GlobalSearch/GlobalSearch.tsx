/**
 * ARCH-L1-001 ReactFrontend — Global artifact search (sidebar entry point).
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020 (Full-text search), REQ-L3-SEARCH-001..009
 *
 * Why this is its own component
 * -----------------------------
 * Issue #2103 turned this from "a debounced input that renders whatever came
 * back" into a real search surface: a relevance floor, a fallback note, an
 * empty state and the ARIA combobox keyboard contract. That is a self-contained
 * unit, so it lives in its own file with its own styles instead of growing
 * inside the navigation component.
 *
 * Relevance floor (#2103)
 * -----------------------
 * `relevance_score` is a *relative* rank, so a nonsense query still returned a
 * full page of weak matches (80 hits for a random token — a result wall that
 * reads as "search finds everything"). The request therefore carries
 * `DEFAULT_SEARCH_MIN_SCORE` by default; the popup states the floor implicitly
 * by offering "show all results", which re-runs the same query with
 * `min_score=0`. The backend default stays 0 — this is a UI default, and the
 * toggle keeps every hit reachable.
 *
 * Fallback note (#2103)
 * ---------------------
 * The response says which pass actually served it (`mode` vs `mode_used`,
 * `degraded_reason`). When a semantic leg was lost the popup renders one small
 * muted line naming what ran, so "keyword results that look semantic" cannot
 * be mistaken for the real thing.
 *
 * Natural-language filters (#2477)
 * ---------------------------------
 * The sentence is parsed by `search-intent.ts` before the request: named
 * artifact types, workflow status words, "ohne Testfall" and "ohne
 * Architektur" become explicit filters, and the leftover words stay the query.
 * Every interpretation is rendered as a removable chip, so a wrong guess is
 * visible and correctable rather than hidden behind a similarity list. A
 * Requirement-only sentence is answered from `GET /requirements/` (a real
 * filter endpoint) plus the coverage report instead of similarity search.
 * While typing, `suggestFor` offers the same vocabulary as options in this
 * listbox (they share the keyboard contract above).
 *
 * Keyboard contract (#2103, APG "combobox with listbox popup" — same pattern as
 * `shared/CreateTraceLinkDialog/link-type-listbox.tsx`)
 * ---------------------------------------------------
 *   ArrowDown / ArrowUp — open the popup when closed, then move the active row
 *                         (clamped, no wrap-around);
 *   Home / End          — jump to the first / last row while open;
 *   Enter               — open the active hit, or run the search immediately
 *                         when no row is active (the pre-#2103 behaviour, so
 *                         "type + Enter" still searches);
 *   Escape              — close the popup and clear the active descendant;
 *   Tab                 — close and let the browser move focus onward.
 *
 * Focus never leaves the input: rows are `tabIndex={-1}` buttons that suppress
 * the mousedown focus shift, and the active row is reported only through
 * `aria-activedescendant`, exactly as the link-type listbox does.
 */

import React, { useCallback, useEffect, useId, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useWorkspace } from "../../context/WorkspaceContext";
import { isPlaceholderWorkspaceId } from "../../utils/workspaceId";
import {
  DEFAULT_SEARCH_MIN_SCORE,
  MAX_SEARCH_QUERY_LENGTH,
  type SearchFallback,
  type SearchHit,
} from "../../api/search";
import {
  applySuggestionToQuery,
  parseSearchIntent,
  suggestFor,
  suggestionPhrase,
  type SearchSuggestion,
} from "./search-intent";
import { resolveIntentSearch } from "./intent-search";
import styles from "./GlobalSearch.module.css";

/** Page size of the suggestion popup (the dropdown shows this many rows). */
const SEARCH_RESULT_LIMIT = 10;

/** Debounce between the last keystroke and the request. */
const SEARCH_DEBOUNCE_MS = 300;

/** Route a hit opens. Unknown types fall back to the requirements editor. */
function routeForHit(hit: SearchHit): string {
  switch (hit.artifact_type) {
    case "ArchitectureElement":
      return `/architecture/${hit.id}`;
    case "Adr":
      return `/adrs/${hit.id}`;
    case "Risk":
      return `/risks/${hit.id}`;
    case "Issue":
      return `/issues/${hit.id}`;
    case "TestCase":
      return `/testcases/${hit.id}`;
    case "StakeholderNeed":
      return `/needs/${hit.id}`;
    case "Requirement":
    default:
      return `/requirements/${hit.id}`;
  }
}

export interface GlobalSearchProps {
  /**
   * Relevance floor in [0, 1]; `0` disables filtering. Exposed so a test (and a
   * future per-user setting) can drive the same surface without a rebuild.
   */
  defaultMinScore?: number;
}

/**
 * Stable id of the visible "query is capped" hint.
 *
 * Deliberately a constant rather than `useId`: it is the id the input's
 * `aria-describedby` and the E2E/unit assertions already name, and only one
 * global search is ever mounted (the sidebar).
 */
const LIMIT_HINT_ID = "global-search-limit-hint";

export function GlobalSearch({
  defaultMinScore = DEFAULT_SEARCH_MIN_SCORE,
}: GlobalSearchProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();

  const reactId = useId();
  const listboxId = `${reactId}-listbox`;
  const optionId = (index: number): string => `${listboxId}-option-${index}`;

  const [query, setQuery] = React.useState<string>("");
  // Issue #1971: set when the input bound actually clipped what the user
  // typed/pasted, so the truncation is visible instead of silent.
  const [truncated, setTruncated] = React.useState<boolean>(false);
  const [hits, setHits] = React.useState<SearchHit[]>([]);
  const [isSearching, setIsSearching] = React.useState<boolean>(false);
  const [failed, setFailed] = React.useState<boolean>(false);
  const [isOpen, setIsOpen] = React.useState<boolean>(false);
  /** Index of the visually active row, or null when none is active. */
  const [activeIndex, setActiveIndex] = React.useState<number | null>(null);
  /** "Show all results" — turns the relevance floor off for this query. */
  const [showAll, setShowAll] = React.useState<boolean>(false);
  const [fallback, setFallback] = React.useState<SearchFallback | null>(null);
  /** Rows matching the intent before the display cap (filtered searches). */
  const [total, setTotal] = React.useState<number>(0);
  /** #2750: server indicated threshold filtered out all reliable hits. */
  const [noReliableMatch, setNoReliableMatch] = React.useState<boolean>(false);
  /** #2750: effective server relevance floor (when known). */
  const [minScoreApplied, setMinScoreApplied] = React.useState<number | null>(null);
  /** #2750: Qdrant index coverage incomplete. */
  const [partialIndex, setPartialIndex] = React.useState<boolean>(false);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Monotonic request id: a slow earlier response must never overwrite the
  // hits of a newer query (the debounce only bounds the request rate).
  const requestSeqRef = useRef<number>(0);

  const workspaceId = activeWorkspace?.id ?? null;
  // #2341: until `GET /workspaces/` validated the persisted id, the active
  // workspace is the fixed placeholder. Searching it would only query a
  // workspace the user cannot see (zero hits), so the search below waits for a
  // real id instead of firing against the placeholder.
  const hasValidatedWorkspace = workspaceId !== null && !isPlaceholderWorkspaceId(workspaceId);
  // #2477: the UI language picks DE/EN suggestion phrases; the parser itself
  // understands both.
  const language = i18n?.language ?? "de";
  const intent = React.useMemo(() => parseSearchIntent(query), [query]);
  const suggestions = React.useMemo(() => suggestFor(query, language), [query, language]);

  const clearDebounce = useCallback((): void => {
    if (debounceRef.current) {
      clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
  }, []);

  const reset = useCallback((): void => {
    setHits([]);
    setFailed(false);
    setFallback(null);
    setTotal(0);
    setNoReliableMatch(false);
    setMinScoreApplied(null);
    setPartialIndex(false);
    setActiveIndex(null);
    setIsOpen(false);
  }, []);

  const runSearch = useCallback(
    (rawQuery: string, options: { showAll: boolean }): void => {
      const trimmed = rawQuery.trim();
      if (!hasValidatedWorkspace || !trimmed) {
        setIsSearching(false);
        reset();
        return;
      }
      const seq = ++requestSeqRef.current;
      setIsSearching(true);
      setFailed(false);
      resolveIntentSearch(parseSearchIntent(trimmed), trimmed, workspaceId, {
        minScore: defaultMinScore,
        showAll: options.showAll,
        displayLimit: SEARCH_RESULT_LIMIT,
      })
        .then((result) => {
          if (seq !== requestSeqRef.current) return;
          setHits(result.hits);
          setTotal(result.total);
          setFallback(result.fallback);
          setNoReliableMatch(result.noReliableMatch);
          setMinScoreApplied(result.minScoreApplied);
          setPartialIndex(result.partialIndex);
          // No auto-selection: Enter must keep meaning "search now" until the
          // user explicitly moves into the list with ArrowDown.
          setActiveIndex(null);
          setIsOpen(true);
        })
        .catch(() => {
          if (seq !== requestSeqRef.current) return;
          setHits([]);
          setTotal(0);
          setFallback(null);
          setNoReliableMatch(false);
          setMinScoreApplied(null);
          setPartialIndex(false);
          setActiveIndex(null);
          setFailed(true);
          setIsOpen(true);
        })
        .finally(() => {
          if (seq === requestSeqRef.current) setIsSearching(false);
        });
    },
    [defaultMinScore, hasValidatedWorkspace, reset, workspaceId]
  );

  // #2341: replay a query that was typed while the workspace was still the
  // placeholder. The search above deliberately skipped it; without this the
  // input would keep the text but never show an answer until the user types
  // again. Runs only on a workspace-id change, so ordinary typing is not
  // re-searched by it.
  const lastWorkspaceIdRef = useRef<string | null>(workspaceId);
  useEffect(() => {
    const previous = lastWorkspaceIdRef.current;
    lastWorkspaceIdRef.current = workspaceId;
    if (previous === workspaceId) return;
    // The debounce scheduled by handleChange captures the runSearch closure of
    // ITS render. A timer armed while the placeholder was active would fire
    // after the replay below and, still seeing hasValidatedWorkspace=false,
    // reset() away the replayed hits. Cancel it before replaying or resetting.
    clearDebounce();
    if (!hasValidatedWorkspace) {
      reset();
      return;
    }
    if (query.trim()) runSearch(query, { showAll });
  }, [workspaceId, hasValidatedWorkspace, query, showAll, runSearch, reset, clearDebounce]);

  // Close on outside click.
  useEffect(() => {
    if (!isOpen) return;
    const handler = (event: MouseEvent): void => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false);
        setActiveIndex(null);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [isOpen]);

  // Never leave a pending request/timer behind on unmount.
  useEffect(
    () => () => {
      clearDebounce();
      requestSeqRef.current += 1;
    },
    [clearDebounce]
  );

  const close = (): void => {
    setIsOpen(false);
    setActiveIndex(null);
  };

  const commit = (hit: SearchHit): void => {
    close();
    setQuery("");
    setTruncated(false);
    setHits([]);
    setTotal(0);
    setFallback(null);
    navigate(routeForHit(hit));
  };

  const handleChange = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const raw = event.target.value;
    // The input already carries maxLength (so ordinary typing stops at the
    // bound). Clipping here as well covers paste and programmatic changes,
    // and raises a visible hint instead of dropping characters silently.
    const value = raw.slice(0, MAX_SEARCH_QUERY_LENGTH);
    setTruncated(raw.length > MAX_SEARCH_QUERY_LENGTH);
    setQuery(value);
    clearDebounce();
    if (!value.trim()) {
      setIsSearching(false);
      reset();
      return;
    }
    // #2477: suggestions are derived synchronously from the query, so the
    // popup can open before the debounced search answers.
    if (suggestFor(value, language).length > 0) setIsOpen(true);
    debounceRef.current = setTimeout(() => runSearch(value, { showAll }), SEARCH_DEBOUNCE_MS);
  };

  const toggleShowAll = (): void => {
    const next = !showAll;
    setShowAll(next);
    clearDebounce();
    runSearch(query, { showAll: next });
  };

  // #2477: suggestions and hits share ONE listbox (APG combobox), so the
  // keyboard contract (active descendant, Home/End, Enter) needs no second
  // widget. Suggestion rows come first: they are the correction the user is
  // most likely to want before reading results.
  type PopupOption =
    { kind: "suggestion"; suggestion: SearchSuggestion } | { kind: "hit"; hit: SearchHit };
  // Hits first: ArrowDown from "nothing active" must land on the first real
  // result (the documented #2103 behaviour and what the E2E pin asserts);
  // suggestions stay reachable below them and by click.
  const options: PopupOption[] = [
    ...hits.map((hit): PopupOption => ({ kind: "hit", hit })),
    ...suggestions.map((suggestion): PopupOption => ({ kind: "suggestion", suggestion })),
  ];

  const moveActive = (direction: 1 | -1, from: number | null): void => {
    if (options.length === 0) {
      setActiveIndex(null);
      return;
    }
    if (from === null) {
      setActiveIndex(direction === 1 ? 0 : options.length - 1);
      return;
    }
    const next = from + direction;
    setActiveIndex(Math.min(Math.max(next, 0), options.length - 1));
  };

  /** Apply a suggestion: toggle its phrase and search the new query at once. */
  const applySuggestion = (suggestion: SearchSuggestion): void => {
    const next = applySuggestionToQuery(query, suggestionPhrase(suggestion, language));
    setQuery(next);
    setActiveIndex(null);
    clearDebounce();
    runSearch(next, { showAll });
  };

  /** Remove one recognised filter by cutting its exact span out of the query. */
  const removeMatch = (start: number, end: number): void => {
    const next = `${query.slice(0, start)} ${query.slice(end)}`.replace(/\s+/g, " ").trim();
    setQuery(next);
    setActiveIndex(null);
    clearDebounce();
    runSearch(next, { showAll });
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>): void => {
    switch (event.key) {
      case "ArrowDown": {
        event.preventDefault();
        if (!isOpen) {
          // Nothing typed yet: there is no list to open (an empty popup with
          // an empty-state row would be noise).
          if (!query.trim()) return;
          setIsOpen(true);
          moveActive(1, null);
          return;
        }
        moveActive(1, activeIndex);
        return;
      }
      case "ArrowUp": {
        event.preventDefault();
        if (!isOpen) {
          if (!query.trim()) return;
          setIsOpen(true);
          moveActive(-1, null);
          return;
        }
        moveActive(-1, activeIndex);
        return;
      }
      case "Home": {
        if (!isOpen || options.length === 0) return;
        event.preventDefault();
        setActiveIndex(0);
        return;
      }
      case "End": {
        if (!isOpen || options.length === 0) return;
        event.preventDefault();
        setActiveIndex(options.length - 1);
        return;
      }
      case "Enter": {
        const active = activeIndex !== null ? options[activeIndex] : undefined;
        if (isOpen && active) {
          event.preventDefault();
          if (active.kind === "suggestion") applySuggestion(active.suggestion);
          else commit(active.hit);
          return;
        }
        // No explicit selection: keep the pre-#2103 behaviour and search now.
        event.preventDefault();
        clearDebounce();
        runSearch(query, { showAll });
        return;
      }
      case "Escape": {
        if (!isOpen) return;
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      case "Tab": {
        // Documented contract above: Tab closes the popup and lets the browser
        // move focus onward — deliberately no `preventDefault`.
        if (!isOpen) return;
        close();
        return;
      }
      default:
    }
  };

  const showLimitHint = truncated || query.length >= MAX_SEARCH_QUERY_LENGTH;
  const trimmedQuery = query.trim();
  const hasHits = hits.length > 0;
  const effectiveMinScore = minScoreApplied ?? (showAll ? 0 : defaultMinScore);

  const fallbackNote = ((): string | null => {
    switch (fallback?.kind) {
      case "keyword_only":
        return t("nav.searchModeKeywordOnly");
      case "backend_fallback":
        return t("nav.searchModeBackendFallback");
      case "partial_semantic":
        return t("nav.searchModePartial");
      default:
        return null;
    }
  })();

  return (
    <div ref={containerRef} className={styles.searchWrapper}>
      <input
        type="search"
        // Issue #666: this is the project-wide search, so the label names its
        // scope ("all artifacts") instead of the generic "Suchen..." that was
        // indistinguishable from the section's own list filter right below.
        placeholder={t("nav.searchPlaceholder")}
        aria-label={t("nav.searchPlaceholder")}
        data-testid="global-search"
        // Issue #2103: APG combobox contract. `aria-controls` always names the
        // popup element, which stays in the DOM (`hidden` while collapsed) so
        // the reference is never dangling.
        role="combobox"
        aria-expanded={isOpen}
        aria-controls={listboxId}
        aria-autocomplete="list"
        aria-activedescendant={isOpen && activeIndex !== null ? optionId(activeIndex) : undefined}
        aria-describedby={showLimitHint ? LIMIT_HINT_ID : undefined}
        value={query}
        maxLength={MAX_SEARCH_QUERY_LENGTH}
        onChange={handleChange}
        onKeyDown={handleKeyDown}
        onFocus={() => {
          if (trimmedQuery) setIsOpen(true);
        }}
        className={styles.searchInput}
        autoComplete="off"
      />
      {/* Show the hint both when a paste was clipped and when ordinary
          typing reaches the bound (maxLength stops further input). */}
      {showLimitHint && (
        <p
          id={LIMIT_HINT_ID}
          role="status"
          data-testid="global-search-limit-hint"
          className={styles.hintNote}
        >
          {t("nav.searchLimitHint", { max: MAX_SEARCH_QUERY_LENGTH })}
        </p>
      )}
      <div className={styles.popup} hidden={!isOpen}>
        {/* Status rows live OUTSIDE the listbox: a listbox may only own
            options (`aria-required-children`), and these are text, not
            choices. They stay siblings of the list instead. */}
        {isOpen && isSearching && (
          <div role="status" data-testid="global-search-searching" className={styles.statusRow}>
            {t("nav.searching", "Suche läuft...")}
          </div>
        )}
        {isOpen && !isSearching && failed && (
          <div role="status" data-testid="global-search-error" className={styles.statusRow}>
            {t("nav.searchFailed")}
          </div>
        )}
        {/* Issue #2103: zero hits is a state of its own — distinct from
            "no query yet" (nothing is rendered then) and from an error. */}
        {isOpen && !isSearching && !failed && !hasHits && suggestions.length === 0 && (
          <div role="status" data-testid="global-search-empty" className={styles.statusRow}>
            {noReliableMatch && !showAll
              ? t("nav.searchNoReliableMatch", {
                  query: trimmedQuery,
                  minScore: effectiveMinScore,
                  defaultValue:
                    'Keine zuverlässigen Treffer für "{{query}}" (Schwelle {{minScore}}).',
                })
              : t("nav.searchNoResults", { query: trimmedQuery })}
          </div>
        )}
        {isOpen && !isSearching && !failed && !hasHits && noReliableMatch && !showAll && (
          <div className={styles.statusRow}>
            <button
              type="button"
              className="btn-ghost"
              data-testid="global-search-show-all"
              onClick={toggleShowAll}
            >
              {t("nav.searchShowAll", { defaultValue: "Alle Ergebnisse anzeigen (Schwelle aus)" })}
            </button>
          </div>
        )}
        {isOpen && showAll && !isSearching && (
          <div className={styles.statusRow}>
            <button
              type="button"
              className="btn-ghost"
              data-testid="global-search-apply-threshold"
              onClick={toggleShowAll}
            >
              {t("nav.searchApplyThreshold", {
                minScore: defaultMinScore,
                defaultValue: "Schwelle anwenden ({{minScore}})",
              })}
            </button>
          </div>
        )}
        {isOpen && partialIndex && (
          <div role="status" data-testid="global-search-partial-index" className={styles.statusRow}>
            {t("nav.searchPartialIndex", {
              defaultValue: "Index unvollständig: Suchergebnisse können lückenhaft sein.",
            })}
          </div>
        )}
        {/* #2477: what the sentence was interpreted as. Every chip is a
            button that removes its own span from the query, so the
            interpretation is visible and correctable instead of hidden
            behind a similarity list. */}
        {isOpen && intent.matches.length > 0 && (
          <div
            className={styles.statusRow}
            data-testid="global-search-filters"
            role="group"
            aria-label={t("nav.searchFilters", "Erkannte Filter")}
          >
            {intent.matches.map((match) => (
              <button
                key={`${match.kind}-${match.value}-${match.start}`}
                type="button"
                data-testid="global-search-filter-chip"
                className="btn-ghost"
                onClick={() => removeMatch(match.start, match.end)}
                title={t("nav.searchFilterRemove", "Filter entfernen")}
              >
                {match.phrase} ×
              </button>
            ))}
          </div>
        )}
        {isOpen && !isSearching && total > hits.length && (
          <div
            className={styles.statusRow}
            data-testid="global-search-filtered-count"
            role="status"
          >
            {t("nav.searchFilteredCount", {
              shown: hits.length,
              total,
              defaultValue: "{{shown}} von {{total}} Treffern angezeigt",
            })}
          </div>
        )}
        {/* The listbox element always exists (so `aria-controls` is never a
            dangling reference) but its rows are only rendered once this query
            has a response — otherwise a hidden, never-announced list would
            carry stale rows from a previous query. */}
        <ul
          id={listboxId}
          role="listbox"
          aria-label={t("nav.searchResults")}
          className={styles.list}
        >
          {isOpen &&
            !isSearching &&
            options.map((option, index) =>
              option.kind === "suggestion" ? (
                <SearchOption
                  key={`suggestion-${option.suggestion.id}`}
                  testId="global-search-suggestion"
                  optionId={optionId(index)}
                  active={index === activeIndex}
                  onClick={() => applySuggestion(option.suggestion)}
                  onMouseEnter={() => setActiveIndex(index)}
                >
                  <span className={styles.resultTitle}>
                    {suggestionPhrase(option.suggestion, language)}
                  </span>
                  <span className={styles.resultType}>
                    {t("nav.searchSuggestionBadge", "Filter")}
                  </span>
                </SearchOption>
              ) : (
                <SearchOption
                  key={option.hit.id}
                  testId="global-search-result"
                  optionId={optionId(index)}
                  active={index === activeIndex}
                  onClick={() => commit(option.hit)}
                  onMouseEnter={() => setActiveIndex(index)}
                >
                  <span className={styles.resultTitle} title={option.hit.title}>
                    {option.hit.title}
                  </span>
                  <span className={styles.resultType}>{option.hit.artifact_type}</span>
                </SearchOption>
              )
            )}
        </ul>
        {isOpen && fallbackNote !== null && !isSearching && (
          <p data-testid="global-search-mode-note" className={styles.modeNote}>
            {fallbackNote}
          </p>
        )}
        {isOpen && !isSearching && (
          <button
            type="button"
            data-testid="global-search-toggle-floor"
            className={`btn-ghost ${styles.floorToggle}`}
            onClick={toggleShowAll}
          >
            {showAll ? t("nav.searchShowRelevantOnly") : t("nav.searchShowAll")}
          </button>
        )}
      </div>
    </div>
  );
}

interface SearchOptionProps {
  /** Literal testid: the E2E drift guard (#1113) reads it statically. */
  testId: string;
  optionId: string;
  active: boolean;
  onClick: () => void;
  onMouseEnter: () => void;
  children: React.ReactNode;
}

/**
 * One listbox option. Keeping the button markup here lets both rows pass a
 * literal `testId` (a ternary in `data-testid` would be invisible to the
 * static E2E drift guard).
 */
function SearchOption({
  testId,
  optionId,
  active,
  onClick,
  onMouseEnter,
  children,
}: SearchOptionProps): JSX.Element {
  return (
    <li role="presentation">
      <button
        type="button"
        role="option"
        id={optionId}
        aria-selected={active}
        tabIndex={-1}
        data-testid={testId}
        onClick={onClick}
        onMouseEnter={onMouseEnter}
        // Keyboard focus stays in the input; a mousedown must not move it
        // into the popup.
        onMouseDown={(event) => event.preventDefault()}
        className={`btn-ghost ${styles.resultButton} ${active ? styles.resultButtonActive : ""}`}
      >
        {children}
      </button>
    </li>
  );
}
