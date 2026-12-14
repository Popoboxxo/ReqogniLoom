/**
 * ARCH-L1-001 ReactFrontend — natural-language filter intent for GlobalSearch.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020 (Full-text search), REQ-L3-SEARCH-001..009
 *
 * Issue #2477: the sidebar search sent the raw sentence to `/api/v1/search/`,
 * which is a similarity search — "offene Anforderungen ohne Testfall" returned
 * thematically similar artifacts instead of the set "open and without a test".
 * This module is the layer in front of that request: it recognises the
 * vocabulary a user actually types (types, workflow status, "ohne Testfall",
 * "ohne Architektur") and leaves the rest as free text.
 *
 * Deliberately heuristic, not an NLP service:
 *   - it only maps a closed vocabulary of words/phrases (DE and EN);
 *   - every interpretation is shown back to the user as a removable chip, so a
 *     wrong guess is visible and correctable instead of hidden;
 *   - status aliases are *substring* matches against the workflow state the
 *     server reports, because states are workspace-configurable and cannot be
 *     enumerated client-side.
 */

/** Artifact types the parser can name (the search hit vocabulary). */
export type IntentArtifactType =
  "Requirement" | "ArchitectureElement" | "TestCase" | "Adr" | "Risk" | "Issue" | "StakeholderNeed";

export type IntentMatchKind = "type" | "status" | "uncovered" | "unallocated";

/** One recognised fragment of the query, with its exact span. */
export interface IntentMatch {
  kind: IntentMatchKind;
  /** Artifact type, status alias key, or `uncovered`/`unallocated`. */
  value: string;
  /** The text the user typed for it (shown verbatim on the chip). */
  phrase: string;
  start: number;
  end: number;
}

export interface SearchIntent {
  matches: IntentMatch[];
  /** Named artifact types (deduplicated, in first-seen order). */
  types: IntentArtifactType[];
  /** Named status aliases (see {@link STATUS_ALIASES}). */
  statuses: string[];
  /** "ohne Testfall" was named. */
  uncoveredOnly: boolean;
  /** "ohne Architektur" was named. */
  unallocatedOnly: boolean;
  /** What remains once the recognised phrases are removed. */
  freeText: string;
}

/** Status alias → how it is matched against the server-reported state. */
export interface StatusAlias {
  /** Lowercased substrings that count as a match. */
  include?: string[];
  /** Lowercased substrings that count as "not this alias". */
  exclude?: string[];
}

/**
 * Terminal workflow states, shared by the "offen"/"open" alias. Matched as
 * substrings so a workspace's own state names ("Freigegeben", "Archiviert",
 * "Abgelaufen") are covered without hardcoding every preset.
 */
const TERMINAL_STATUSES = [
  "freigegeben",
  "approved",
  "archiviert",
  "archived",
  "abgelehnt",
  "rejected",
  "outdated",
  "abgelaufen",
  "superseded",
  "erledigt",
  "closed",
  "wontfix",
  "won't",
  "done",
];

export const STATUS_ALIASES: Record<string, StatusAlias> = {
  open: { exclude: TERMINAL_STATUSES },
  draft: { include: ["entwurf", "draft"] },
  review: { include: ["prüfung", "pruefung", "review"] },
  approved: { include: ["freigegeben", "approved"] },
  rejected: { include: ["abgelehnt", "rejected"] },
  archived: { include: ["archiviert", "archived"] },
};

/**
 * Does a server-reported status satisfy one of the named aliases?
 *
 * A hit without a status cannot *prove* an include-filter, so it is dropped
 * there; an exclude-filter ("offen") keeps it, because nothing says it is
 * terminal. Documented rather than silent: the chips show what was applied.
 */
export function matchesStatusAlias(status: string | undefined, aliases: string[]): boolean {
  if (aliases.length === 0) return true;
  const value = (status ?? "").toLowerCase();
  return aliases.some((alias) => {
    const rule = STATUS_ALIASES[alias];
    if (!rule) return true;
    if (rule.include) {
      return value !== "" && rule.include.some((token) => value.includes(token));
    }
    if (rule.exclude) {
      return !rule.exclude.some((token) => value.includes(token));
    }
    return true;
  });
}

/** One phrase the parser knows, with the words the user may type for it. */
interface PhraseRule {
  kind: IntentMatchKind;
  value: string;
  /** Longest phrases are tried first so "change request" beats "request". */
  patterns: string[];
}

const TYPE_WORDS: Record<IntentArtifactType, string[]> = {
  Requirement: ["requirements", "requirement", "anforderungen", "anforderung", "reqs", "req"],
  Risk: ["risks", "risk", "risiken", "risiko"],
  TestCase: ["testfälle", "testfaelle", "testfall", "testcases", "testcase"],
  ArchitectureElement: [
    "architecture elements",
    "architecture element",
    "architekturelemente",
    "architekturelement",
    "architecture",
    "architektur",
    "components",
    "component",
    "komponenten",
    "komponente",
  ],
  Adr: ["adrs", "adr", "entscheidungen", "entscheidung", "decisions", "decision"],
  Issue: ["issues", "issue", "bugs", "bug", "fehler"],
  StakeholderNeed: ["stakeholder needs", "stakeholder need", "bedarfe", "bedarf", "needs", "need"],
};

const STATUS_WORDS: Record<string, string[]> = {
  open: ["offene", "offenen", "offen", "open"],
  draft: ["entwurf", "draft"],
  review: ["in prüfung", "in pruefung", "in review", "prüfung", "pruefung", "review"],
  approved: ["freigegeben", "approved"],
  rejected: ["abgelehnt", "rejected"],
  archived: ["archiviert", "archived"],
};

const QUALIFIER_WORDS: { uncovered: string[]; unallocated: string[] } = {
  uncovered: [
    "ohne testfall",
    "ohne testfälle",
    "ohne testfaelle",
    "without test case",
    "without test cases",
    "untested",
    "ungetestet",
  ],
  unallocated: [
    "ohne architektur",
    "ohne architekturelement",
    "without architecture",
    "unallocated",
    "nicht zugeordnet",
  ],
};

function buildRules(): PhraseRule[] {
  const rules: PhraseRule[] = [];
  for (const [type, words] of Object.entries(TYPE_WORDS)) {
    rules.push({ kind: "type", value: type, patterns: words });
  }
  for (const [alias, words] of Object.entries(STATUS_WORDS)) {
    rules.push({ kind: "status", value: alias, patterns: words });
  }
  rules.push({ kind: "uncovered", value: "uncovered", patterns: QUALIFIER_WORDS.uncovered });
  rules.push({ kind: "unallocated", value: "unallocated", patterns: QUALIFIER_WORDS.unallocated });
  // Longest pattern first: "in prüfung" before "prüfung", "testfall" before "test".
  return rules.sort((a, b) => {
    const longestA = Math.max(...a.patterns.map((p) => p.length));
    const longestB = Math.max(...b.patterns.map((p) => p.length));
    return longestB - longestA;
  });
}

const RULES: PhraseRule[] = buildRules();

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Parse a free-text query into recognised filters plus the remaining text.
 *
 * Every match is removed from `freeText` together with its surrounding
 * whitespace. Matching is whole-word (Unicode-aware via the `u` flag and an
 * explicit letter class) and case-insensitive.
 */
export function parseSearchIntent(query: string): SearchIntent {
  const consumed: Array<[number, number]> = [];
  const matches: IntentMatch[] = [];
  const types: IntentArtifactType[] = [];
  const statuses: string[] = [];
  let uncoveredOnly = false;
  let unallocatedOnly = false;

  for (const rule of RULES) {
    for (const pattern of rule.patterns) {
      const re = new RegExp(`(?<![\\p{L}\\p{N}])${escapeRegExp(pattern)}(?![\\p{L}\\p{N}])`, "giu");
      let found: RegExpExecArray | null;
      while ((found = re.exec(query)) !== null) {
        const start = found.index;
        const end = start + found[0].length;
        if (consumed.some(([a, b]) => start < b && end > a)) continue;
        consumed.push([start, end]);
        matches.push({
          kind: rule.kind,
          value: rule.value,
          phrase: query.slice(start, end),
          start,
          end,
        });
        if (rule.kind === "type" && !types.includes(rule.value as IntentArtifactType)) {
          types.push(rule.value as IntentArtifactType);
        }
        if (rule.kind === "status" && !statuses.includes(rule.value)) {
          statuses.push(rule.value);
        }
        if (rule.kind === "uncovered") uncoveredOnly = true;
        if (rule.kind === "unallocated") unallocatedOnly = true;
      }
    }
  }

  matches.sort((a, b) => a.start - b.start);
  let freeText = query;
  for (const [start, end] of [...consumed].sort((a, b) => b[0] - a[0])) {
    freeText = freeText.slice(0, start) + " " + freeText.slice(end);
  }
  return {
    matches,
    types,
    statuses,
    uncoveredOnly,
    unallocatedOnly,
    freeText: freeText.replace(/\s+/g, " ").trim(),
  };
}

// ---------------------------------------------------------------------------
// Suggestions (#2477: "Vorschlagsliste beim Tippen")
// ---------------------------------------------------------------------------

export interface SearchSuggestion {
  id: string;
  kind: IntentMatchKind;
  /** German and English spelling of the phrase that gets inserted. */
  de: string;
  en: string;
}

/**
 * The vocabulary offered while typing. Kept next to the parser rules so a
 * suggestion never inserts a phrase the parser would not recognise.
 */
export const SEARCH_SUGGESTIONS: SearchSuggestion[] = [
  { id: "type-requirement", kind: "type", de: "Anforderung", en: "requirement" },
  { id: "type-risk", kind: "type", de: "Risiko", en: "risk" },
  { id: "type-testcase", kind: "type", de: "Testfall", en: "test case" },
  { id: "type-architecture", kind: "type", de: "Architektur", en: "architecture" },
  { id: "type-adr", kind: "type", de: "ADR", en: "ADR" },
  { id: "type-issue", kind: "type", de: "Issue", en: "issue" },
  { id: "type-need", kind: "type", de: "Bedarf", en: "stakeholder need" },
  { id: "status-open", kind: "status", de: "offen", en: "open" },
  { id: "status-review", kind: "status", de: "in Prüfung", en: "in review" },
  { id: "status-approved", kind: "status", de: "freigegeben", en: "approved" },
  { id: "status-archived", kind: "status", de: "archiviert", en: "archived" },
  { id: "uncovered", kind: "uncovered", de: "ohne Testfall", en: "without test case" },
  { id: "unallocated", kind: "unallocated", de: "ohne Architektur", en: "without architecture" },
];

/** The phrase to insert for a suggestion in the given UI language. */
export function suggestionPhrase(suggestion: SearchSuggestion, language: string): string {
  return language.toLowerCase().startsWith("en") ? suggestion.en : suggestion.de;
}

/**
 * Suggestions for the current query.
 *
 * The last typed word is what the user is still forming, so a phrase is
 * offered when it shares that word as a prefix (in either direction) and is
 * not already present in the query. Empty query → no suggestions.
 */
export function suggestFor(query: string, language: string, limit = 6): SearchSuggestion[] {
  const trimmed = query.trim();
  if (!trimmed) return [];
  const words = trimmed.toLowerCase().split(/\s+/);
  const last = words[words.length - 1];
  const lowerQuery = trimmed.toLowerCase();
  // Is any trailing fragment of the query a prefix of the phrase? That covers a
  // half-typed last word ("Anford" → "Anforderung") and a half-typed multi-word
  // phrase ("without test" → "without test case").
  const extendsPhrase = (phrase: string): boolean => {
    for (let k = words.length; k >= 1; k -= 1) {
      if (phrase.startsWith(words.slice(-k).join(" "))) return true;
    }
    return false;
  };
  return SEARCH_SUGGESTIONS.filter((suggestion) => {
    const phrase = suggestionPhrase(suggestion, language).toLowerCase();
    if (lowerQuery.includes(phrase)) return false;
    // Prefix in either direction only: a loose substring match offered
    // "Architektur" for "hit" and pushed the real result row down.
    return extendsPhrase(phrase) || last.startsWith(phrase);
  }).slice(0, limit);
}

/**
 * Toggle a suggestion phrase in the query (the popup option's Enter/click
 * action): append it when absent, remove it when already present, so the same
 * row never inserts a duplicate filter.
 */
export function toggleSuggestionPhrase(query: string, phrase: string): string {
  const re = new RegExp(escapeRegExp(phrase), "i");
  if (re.test(query)) {
    return query.replace(re, " ").replace(/\s+/g, " ").trim();
  }
  return `${query.trim()} ${phrase}`.trim();
}

/**
 * Apply a suggestion to the query: replace the half-typed last word when the
 * phrase extends it ("offene Anford" + "Anforderung" → "offene Anforderung"),
 * otherwise toggle the phrase (see {@link toggleSuggestionPhrase}).
 */
export function applySuggestionToQuery(query: string, phrase: string): string {
  const trimmed = query.trimEnd();
  const words = trimmed.split(/\s+/);
  const last = words[words.length - 1] ?? "";
  if (last && phrase.toLowerCase().startsWith(last.toLowerCase())) {
    words[words.length - 1] = phrase;
    return words.join(" ");
  }
  return toggleSuggestionPhrase(trimmed, phrase);
}
