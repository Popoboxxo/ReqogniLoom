/**
 * Completion engine for the filter expression field (#2224 follow-up).
 *
 * Pure functions, no React and no network: the component owns the UI, this
 * module owns "what may stand at the caret". Keeping it separate is what makes
 * the behaviour unit-testable without a DOM and keeps the component free of
 * parsing logic.
 *
 * The three completion contexts mirror the grammar of the `cel@1` dialect:
 *
 *   `<field> <operator> <value>`   /   `<field> in [<value>, ...]`
 *   `contains(<field>, "<value>")`
 *
 * so at any caret exactly one of *field*, *operator* or *value* is expected.
 * The field/operator/value vocabulary is never guessed — it is the capability
 * document `GET /api/v1/filters/capabilities/` returns, which is derived from
 * the workspace's attribute definition. A suggestion is therefore always a
 * token the server will accept.
 */
import type { FilterCapabilityField, FilterValueSuggestion } from "../../../api/filters";

/** Which vocabulary the caret expects. */
export type FilterSuggestionKind = "field" | "operator" | "value" | "function";

/** One completion entry offered in the popup. */
export interface FilterSuggestion {
  kind: FilterSuggestionKind;
  /** Raw token (unquoted), used as the React key and for tests. */
  value: string;
  /** Other spellings that match this entry (an actor's username/e-mail). */
  aliases?: string[];
  /** Text shown as the primary label. */
  label: string;
  /** Secondary text (type, operator list, actor id, …). */
  detail?: string;
  /** Exact text that replaces the range `[start, end)`. */
  insert: string;
}

/** Where the caret is and what it expects. */
export interface FilterCompletionContext {
  kind: FilterSuggestionKind | "none";
  /** Already-typed part of the token (unquoted). */
  prefix: string;
  /** Replace range start (0-based, inclusive). */
  start: number;
  /** Replace range end (0-based, exclusive). */
  end: number;
  /** The field the value/operator belongs to, when known. */
  field?: FilterCapabilityField;
  /** Set when the caret sits inside a string literal. */
  quote?: string;
}

/** String predicates the dialect allows (mirrors `_PREDICATES` server-side). */
export const FILTER_FUNCTIONS: readonly string[] = [
  "contains",
  "startsWith",
  "endsWith",
  "matches",
];

/** Value types whose literal is a quoted string in the expression. */
const QUOTED_TYPES = new Set([
  "text",
  "textarea",
  "enum",
  "multi-enum",
  "date",
  "reference",
  "user",
  "actor",
]);

const COMPLETE_OPERATOR = /(==|!=|<=|>=|<|>)\s*$/;
const PARTIAL_OPERATOR = /([=!<>]+)$/;
const WORD_CHAR = /[A-Za-z0-9_@.+-]/;
const FIELD_BEFORE = /([A-Za-z_][A-Za-z0-9_]*)\s*(?:==|!=|<=|>=|<|>|\bin\b)[^()]*$/;
/**
 * `contains(<field>, …` — the caret sits in the *value* argument of a
 * predicate call, so the field is the call's first argument. Captures it;
 * `[^()]*$` keeps the match inside the current argument list.
 */
const FUNCTION_VALUE_FIELD =
  /\b(?:contains|startsWith|endsWith|matches)\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,[^()]*$/;
/** A caret that follows `&&`, `||`, `(`, `!`, `not` or the very start. */
const FIELD_POSITION = /(^|[(!]|&&|\|\||\bnot\b|\band\b|\bor\b)\s*$/;

function fieldByName(
  fields: readonly FilterCapabilityField[],
  name: string | undefined
): FilterCapabilityField | undefined {
  if (!name) return undefined;
  return fields.find((entry) => entry.name === name);
}

/**
 * Return the field name a value at `index` belongs to, if any.
 *
 * Two shapes carry a value: a comparison (`owner == …`, `status in [… `) and
 * the second argument of a predicate call (`contains(title, … `). Both have to
 * be recognised — a caret in `contains(title, "` that resolved to no field
 * produced an empty popup.
 */
function fieldNameBefore(text: string, index: number): string | undefined {
  const slice = text.slice(0, index);
  const comparison = FIELD_BEFORE.exec(slice);
  if (comparison) return comparison[1];
  const call = FUNCTION_VALUE_FIELD.exec(slice);
  return call ? call[1] : undefined;
}

/**
 * Return the open string literal the caret sits in, or `null`.
 *
 * Scans once from the start so an escaped quote (`\"`) inside a literal cannot
 * be mistaken for its terminator.
 */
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

/**
 * Classify the caret position inside `text`.
 *
 * Returns `kind: "none"` when nothing sensible can be offered (for example
 * right after a closed string literal), so the caller simply keeps the popup
 * shut instead of showing an arbitrary list.
 */
export function analyzeFilterContext(
  text: string,
  caret: number,
  fields: readonly FilterCapabilityField[]
): FilterCompletionContext {
  const position = Math.max(0, Math.min(caret, text.length));
  const open = openStringAt(text, position);

  if (open) {
    // Inside a literal: the value of the field named before the literal —
    // either side of a comparison or the first argument of a predicate call.
    const fieldName = fieldNameBefore(text, open.start);
    // A closing quote right at the caret is replaced too, so accepting a
    // suggestion never leaves `"draft""`.
    const end = text[position] === open.quote ? position + 1 : position;
    return {
      kind: "value",
      prefix: text.slice(open.start + 1, position),
      start: open.start,
      end,
      field: fieldByName(fields, fieldName),
      quote: open.quote,
    };
  }

  const upto = text.slice(0, position);

  // A complete comparison operator immediately before the caret expects a value.
  if (COMPLETE_OPERATOR.test(upto)) {
    return {
      kind: "value",
      prefix: "",
      start: position,
      end: position,
      field: fieldByName(fields, fieldNameBefore(text, position)),
    };
  }

  // Current word under the caret.
  let start = position;
  while (start > 0 && WORD_CHAR.test(text[start - 1])) start -= 1;
  let end = position;
  while (end < text.length && WORD_CHAR.test(text[end])) end += 1;
  const prefix = text.slice(start, position);
  const before = text.slice(0, start).trimEnd();

  // `=`/`!`/`<` typed but not yet a complete operator.
  const partial = PARTIAL_OPERATOR.exec(upto);
  if (partial && prefix === "") {
    const opStart = position - partial[1].length;
    return {
      kind: "operator",
      prefix: partial[1],
      start: opStart,
      end: position,
      field: fieldByName(fields, fieldNameBefore(text, opStart) ?? wordBefore(text, opStart)),
    };
  }

  // Inside an `in [...]` list or after the comma of a predicate call: a value.
  // `fieldNameBefore` resolves both shapes, so an unquoted `contains(title, dra`
  // completes the same way the quoted form does.
  if (/[[,]$/.test(before)) {
    return {
      kind: "value",
      prefix,
      start,
      end,
      field: fieldByName(fields, fieldNameBefore(text, start)),
    };
  }

  // Directly after a field name: the operator.
  const previousWord = wordBefore(text, start);
  const previousField = fieldByName(fields, previousWord);
  if (previousField && prefix === "" && start > 0) {
    return { kind: "operator", prefix: "", start, end, field: previousField };
  }

  // Start of a term (or continuing to type a field name).
  if (prefix !== "" || FIELD_POSITION.test(`${before} `) || before === "") {
    return { kind: "field", prefix, start, end };
  }
  return { kind: "none", prefix, start: position, end: position };
}

/** Return the identifier immediately before `index`, ignoring whitespace. */
function wordBefore(text: string, index: number): string | undefined {
  const match = /([A-Za-z_][A-Za-z0-9_]*)\s*$/.exec(text.slice(0, index));
  return match ? match[1] : undefined;
}

/**
 * Does `candidate` match what the user typed?
 *
 * Names and values match on a substring (typing `own` finds `owner`, typing
 * `alice` finds `Alice Anderson`), but an **operator** must match from the
 * start: `=` is the beginning of `==`, not a fuzzy hit on `!=`, and offering
 * `!=` for a typed `=` would insert the negation of what was asked for.
 */
function matchesPrefix(candidate: string, prefix: string, exactStart: boolean): boolean {
  if (!prefix) return true;
  const needle = prefix.toLowerCase();
  const hay = candidate.toLowerCase();
  return exactStart ? hay.startsWith(needle) : hay.includes(needle);
}

function rank(candidate: string, prefix: string): number {
  if (!prefix) return 1;
  return candidate.toLowerCase().startsWith(prefix.toLowerCase()) ? 0 : 1;
}

function quoteLiteral(value: string, quote: string): string {
  // `split`/`join` rather than `new RegExp(quote, "g")`: the quote character
  // reaches this from data, and building a pattern out of data is how a stray
  // metacharacter turns into a wrong (or catastrophic) regex. `replaceAll`
  // would read better but is ES2021 and this project targets ES2020.
  const escaped = value.split("\\").join("\\\\").split(quote).join(`\\${quote}`);
  return `${quote}${escaped}${quote}`;
}

function valueInsert(
  suggestion: FilterValueSuggestion,
  context: FilterCompletionContext
): string {
  const quote = context.quote ?? '"';
  const type = context.field?.type ?? "text";
  if (context.quote) return quoteLiteral(suggestion.value, context.quote);
  if (type === "boolean" || type === "number") return suggestion.value;
  return QUOTED_TYPES.has(type) ? quoteLiteral(suggestion.value, quote) : suggestion.value;
}

const BOOLEAN_VALUES: FilterValueSuggestion[] = [
  { value: "true", label: "true" },
  { value: "false", label: "false" },
];

/**
 * Build the suggestion list for `context`.
 *
 * `limit` bounds the rendered list — a workspace may advertise up to 200 actors
 * and a 200-row popup is not a completion, it is a second list.
 */
export function buildFilterSuggestions(
  context: FilterCompletionContext,
  fields: readonly FilterCapabilityField[],
  limit = 12
): FilterSuggestion[] {
  if (context.kind === "none") return [];

  let candidates: FilterSuggestion[];

  if (context.kind === "field") {
    candidates = [
      ...fields.map((field) => ({
        kind: "field" as const,
        value: field.name,
        label: field.name,
        detail: field.type,
        insert: field.name,
      })),
      ...FILTER_FUNCTIONS.map((name) => ({
        kind: "function" as const,
        value: name,
        label: `${name}()`,
        detail: "fn",
        insert: `${name}(`,
      })),
    ];
  } else if (context.kind === "operator") {
    const operators = context.field?.operators ?? [];
    candidates = operators
      .filter((operator) => !FILTER_FUNCTIONS.includes(operator))
      .map((operator) => ({
        kind: "operator" as const,
        value: operator,
        label: operator,
        detail: context.field?.name,
        insert: operator === "in" ? "in [" : operator,
      }));
  } else {
    const field = context.field;
    const values =
      field?.values && field.values.length > 0
        ? field.values
        : field?.type === "boolean"
          ? BOOLEAN_VALUES
          : [];
    candidates = values.map((entry) => ({
      kind: "value" as const,
      value: entry.value,
      // An actor also answers to its username and e-mail; matching on those
      // lets `owner == "ali` find `Alice Anderson` by address, which is what
      // the server accepts too.
      aliases: entry.aliases ?? [],
      label: entry.label || entry.value,
      detail: field?.name,
      insert: valueInsert(entry, context),
    }));
  }

  const exactStart = context.kind === "operator";
  return candidates
    .filter((entry) =>
      [entry.value, ...(entry.aliases ?? [])].some((candidate) =>
        matchesPrefix(candidate, context.prefix, exactStart)
      )
    )
    .sort((a, b) => rank(a.value, context.prefix) - rank(b.value, context.prefix))
    .slice(0, limit);
}

/** Result of accepting a suggestion: the new text and where the caret lands. */
export interface FilterCompletionResult {
  text: string;
  caret: number;
}

/**
 * Apply `suggestion` to `text` at `context`.
 *
 * A trailing space is appended after a field or an operator so the next
 * completion context is reached without an extra keystroke; a value is left
 * flush so a list can be continued with `,`.
 */
export function applyFilterSuggestion(
  text: string,
  context: FilterCompletionContext,
  suggestion: FilterSuggestion
): FilterCompletionResult {
  const suffix =
    suggestion.kind === "field" || suggestion.kind === "operator"
      ? suggestion.insert.endsWith("(") || suggestion.insert.endsWith("[")
        ? ""
        : " "
      : "";
  const inserted = `${suggestion.insert}${suffix}`;
  const next = `${text.slice(0, context.start)}${inserted}${text.slice(context.end)}`;
  return { text: next, caret: context.start + inserted.length };
}
