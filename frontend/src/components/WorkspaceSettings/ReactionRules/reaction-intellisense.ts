/**
 * Completion engine for the reaction-rule expression editor (SPEC 5/8).
 *
 * Pure functions, no React and no network. The vocabulary comes exclusively
 * from `GET /reaction-rules/capabilities/` (which includes hidden and extended
 * attributes, unlike the filter dialect's capability builder), so every
 * suggestion is a token the server's expression parser accepts.
 *
 * Contexts:
 *   - general token: fields, functions and link types are offered. Fields and
 *     functions insert a bare identifier; a link type inserts a ready
 *     `linked("key", "direction")` call so the user only appends `.field`.
 *   - inside `linked("…")`: link-type keys.
 *   - inside `linked("key", "…")`: usable directions of that link type.
 *   - inside `matrix("…", …)`: configured matrix names.
 */

import type { ReactionCapabilities } from "../../../api/reaction-rules";

export type ReactionSuggestionKind = "field" | "function" | "link_type" | "direction" | "matrix";

export interface ReactionSuggestion {
  kind: ReactionSuggestionKind;
  /** Raw token used as key and in tests. */
  value: string;
  label: string;
  detail?: string;
  /** Exact text inserted over `[start, end)`. */
  insert: string;
}

export interface ReactionCompletionContext {
  kind: ReactionSuggestionKind | "none";
  prefix: string;
  start: number;
  end: number;
  /** Set when the caret sits inside a string literal. */
  quote?: string;
}

const LINK_TYPE_CALL = /linked\s*\(\s*$/;
const LINK_DIRECTION_CALL = /linked\s*\(\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*,\s*$/;
const MATRIX_CALL = /matrix\s*\(\s*$/;
const WORD_CHAR = /[A-Za-z0-9_]/;
const LINK_KEY_IN_CALL = /linked\s*\(\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)')\s*,\s*$/;

function openStringAt(text: string, caret: number): { quote: string; start: number } | null {
  let quote: string | null = null;
  let start = -1;
  for (let index = 0; index < caret; index += 1) {
    const char = text[index];
    if (char === "\\") {
      index += 1;
      continue;
    }
    if (quote !== null) {
      if (char === quote) {
        quote = null;
        start = -1;
      }
      continue;
    }
    if (char === '"' || char === "'") {
      quote = char;
      start = index;
    }
  }
  return quote === null ? null : { quote, start };
}

/** Classify the caret position inside `text`. */
export function analyzeReactionContext(text: string, caret: number): ReactionCompletionContext {
  const position = Math.max(0, Math.min(caret, text.length));
  const open = openStringAt(text, position);

  if (open) {
    const before = text.slice(0, open.start);
    const end = text[position] === open.quote ? position + 1 : position;
    const base = {
      prefix: text.slice(open.start + 1, position),
      start: open.start,
      end,
      quote: open.quote,
    };
    if (LINK_TYPE_CALL.test(before)) return { ...base, kind: "link_type" };
    if (LINK_DIRECTION_CALL.test(before)) return { ...base, kind: "direction" };
    if (MATRIX_CALL.test(before)) return { ...base, kind: "matrix" };
    return { ...base, kind: "none" };
  }

  let start = position;
  while (start > 0 && WORD_CHAR.test(text[start - 1])) start -= 1;
  let end = position;
  while (end < text.length && WORD_CHAR.test(text[end])) end += 1;
  const before = text.slice(0, start);

  const base = {
    prefix: text.slice(start, position),
    start,
    end,
  };
  if (LINK_TYPE_CALL.test(before)) return { ...base, kind: "link_type" };
  if (LINK_DIRECTION_CALL.test(before)) return { ...base, kind: "direction" };
  if (MATRIX_CALL.test(before)) return { ...base, kind: "matrix" };
  return { ...base, kind: "field" };
}

function matchesPrefix(candidate: string, prefix: string): boolean {
  if (!prefix) return true;
  const needle = prefix.toLowerCase();
  return candidate.toLowerCase().includes(needle);
}

function rank(candidate: string, prefix: string): number {
  if (!prefix) return 1;
  return candidate.toLowerCase().startsWith(prefix.toLowerCase()) ? 0 : 1;
}

function quoted(value: string, context: ReactionCompletionContext): string {
  return context.quote ? value : `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

function linkTypeSuggestion(
  key: string,
  directions: string[],
  context: ReactionCompletionContext
): ReactionSuggestion {
  if (context.quote) {
    return {
      kind: "link_type",
      value: key,
      label: key,
      detail: directions.length > 0 ? directions.join(", ") : undefined,
      insert: key,
    };
  }
  return {
    kind: "link_type",
    value: key,
    label: key,
    detail: directions.length > 0 ? directions.join(", ") : undefined,
    insert: `linked("${key}", "${directions[0] ?? "outgoing"}")`,
  };
}

export function buildReactionSuggestions(
  context: ReactionCompletionContext,
  capabilities: ReactionCapabilities | null,
  matrices: readonly string[] = [],
  limit = 24
): ReactionSuggestion[] {
  if (context.kind === "none" || !capabilities) return [];

  let candidates: ReactionSuggestion[];

  if (context.kind === "link_type") {
    candidates = Object.entries(capabilities.link_types ?? {}).map(([key, directions]) =>
      linkTypeSuggestion(key, directions, context)
    );
  } else if (context.kind === "direction") {
    candidates = ["outgoing", "incoming"].map((direction) => ({
      kind: "direction" as const,
      value: direction,
      label: direction,
      insert: quoted(direction, context),
    }));
  } else if (context.kind === "matrix") {
    candidates = matrices.map((name) => ({
      kind: "matrix" as const,
      value: name,
      label: name,
      insert: quoted(name, context),
    }));
  } else {
    const fields = Object.entries(capabilities.fields ?? {}).map(([name, field]) => ({
      kind: "field" as const,
      value: name,
      label: name,
      detail: `${field.kind} · ${field.type}`,
      insert: name,
    }));
    const functions = (capabilities.functions ?? []).map((name) => ({
      kind: "function" as const,
      value: name,
      label: `${name}()`,
      detail: "function",
      insert: `${name}(`,
    }));
    const linkTypes = Object.entries(capabilities.link_types ?? {}).map(([key, directions]) =>
      linkTypeSuggestion(key, directions, context)
    );
    candidates = [...fields, ...functions, ...linkTypes];
  }

  return candidates
    .filter((entry) => matchesPrefix(entry.value, context.prefix))
    .sort(
      (a, b) =>
        rank(a.value, context.prefix) - rank(b.value, context.prefix) ||
        a.value.localeCompare(b.value)
    )
    .slice(0, limit);
}

export interface ReactionCompletionResult {
  text: string;
  caret: number;
}

/** Apply `suggestion` to `text` at `context`. */
export function applyReactionSuggestion(
  text: string,
  context: ReactionCompletionContext,
  suggestion: ReactionSuggestion
): ReactionCompletionResult {
  let suffix = "";
  if (!context.quote && suggestion.kind === "field") suffix = " ";
  const inserted = `${suggestion.insert}${suffix}`;
  const next = `${text.slice(0, context.start)}${inserted}${text.slice(context.end)}`;
  return { text: next, caret: context.start + inserted.length };
}

/** Resolve the link type key currently being navigated in a `linked(…)` call. */
export function linkedKeyBefore(text: string, caret: number): string | null {
  const match = LINK_KEY_IN_CALL.exec(text.slice(0, caret));
  if (!match) return null;
  return match[1] ?? match[2] ?? null;
}
