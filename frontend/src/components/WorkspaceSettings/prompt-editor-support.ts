/**
 * ARCH-L1-001 ReactFrontend — pure support for the prompt editor (#2263).
 *
 * Everything that can be reasoned about without a browser lives here, so the
 * rules are unit-testable in isolation and the React/CodeMirror component stays
 * a thin wiring layer:
 *
 *  - placeholder scanning (`{name}`, same pattern the backend renderer uses);
 *  - the completion source, restricted to the **allowed** names of one slot
 *    (`data_variables ∪ config_variables`). It answers on a `{`, on a bare word
 *    typed without any brace, and on an explicit request (Ctrl-Space) with an
 *    empty prefix — see `promptCompletionSource`;
 *  - local stage-1 rules (empty body, unbalanced/foreign delimiters, duplicate
 *    and unknown placeholders, size ceiling) as language-neutral issues;
 *  - mapping of the backend's stage-1 findings (#2264) to editor ranges.
 *
 * The local rules deliberately mirror only the deterministic subset the browser
 * can decide alone. The backend remains the authority for the contract
 * heuristic and for registry knowledge the client does not hold; those findings
 * are mapped back with their server message.
 */

import type { Completion, CompletionSource } from "@codemirror/autocomplete";

import type { PromptValidationFinding } from "../../api/prompt-templates";

/**
 * `{name}` exactly as `application.prompt_resolver.PLACEHOLDER_PATTERN` reads
 * it. Keeping the two in sync is what makes "unknown placeholder" agree between
 * the editor's live marker and the server's save-time warning.
 */
const PLACEHOLDER_SOURCE = "\\{([A-Za-z_][A-Za-z0-9_.]*)\\}";

/** Same ceiling as `prompt_validation_service.MAX_PROMPT_LENGTH`. */
export const MAX_PROMPT_LENGTH = 8_000;

/** One `{name}` occurrence with its document offsets. */
export interface PromptPlaceholder {
  name: string;
  from: number;
  to: number;
}

/** Language-neutral local finding; the component renders the message. */
export interface PromptIssue {
  code: "empty" | "tooLong" | "unknown" | "duplicate" | "unbalanced";
  severity: "error" | "warning";
  from: number;
  to: number;
  /** Placeholder name the issue is about, when it is name-specific. */
  variable?: string;
}

/** Metadata shown in the completion popup and the chip tooltips. */
export interface PromptVariableMeta {
  name: string;
  varType?: string;
  description?: string;
}

/** Scan every valid `{name}` occurrence in document order. */
export function findPlaceholders(content: string): PromptPlaceholder[] {
  const pattern = new RegExp(PLACEHOLDER_SOURCE, "g");
  const out: PromptPlaceholder[] = [];
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(content)) !== null) {
    out.push({ name: match[1], from: match.index, to: match.index + match[0].length });
  }
  return out;
}

/**
 * Delimiter styles the backend flags as `PROMPT_UNBALANCED`: a different
 * templating dialect, or whitespace inside the braces.
 */
const FOREIGN_DELIMITERS: readonly RegExp[] = [
  /\{\{[^{}\n]*\}\}/g,
  /\$\{[A-Za-z_][A-Za-z0-9_.]*\}/g,
  /%\([A-Za-z_][A-Za-z0-9_.]*\)s/g,
  /\{\s+[A-Za-z_][A-Za-z0-9_.]*\s*\}/g,
  /\{\s*[A-Za-z_][A-Za-z0-9_.]*\s+\}/g,
];

/**
 * Deterministic local stage-1 issues.
 *
 * `allowed` is the union of the slot's data and config variables — the only
 * names that can ever be filled for this slot, and therefore the only names the
 * editor offers or accepts.
 */
export function localPromptIssues(content: string, allowed: ReadonlySet<string>): PromptIssue[] {
  const issues: PromptIssue[] = [];
  const length = content.length;

  if (!content.trim()) {
    issues.push({ code: "empty", severity: "error", from: 0, to: length });
    // An empty body has nothing else to report; the backend returns early too.
    return issues;
  }

  if (length > MAX_PROMPT_LENGTH) {
    issues.push({ code: "tooLong", severity: "warning", from: 0, to: length });
  }

  const placeholders = findPlaceholders(content);
  const seen = new Map<string, number>();
  for (const placeholder of placeholders) {
    const count = (seen.get(placeholder.name) ?? 0) + 1;
    seen.set(placeholder.name, count);
    if (count > 1) {
      // Mark the repeat, not the first occurrence — that is where the author
      // has to decide which one stays.
      issues.push({
        code: "duplicate",
        severity: "warning",
        from: placeholder.from,
        to: placeholder.to,
        variable: placeholder.name,
      });
    }
    if (!allowed.has(placeholder.name)) {
      issues.push({
        code: "unknown",
        severity: "error",
        from: placeholder.from,
        to: placeholder.to,
        variable: placeholder.name,
      });
    }
  }

  // Every brace that is not part of a valid placeholder or a recognised foreign
  // delimiter is unbalanced.
  const covered: Array<[number, number]> = placeholders.map((p) => [p.from, p.to]);
  const addUnbalanced = (from: number, to: number): void => {
    if (issues.some((i) => i.code === "unbalanced" && i.from === from && i.to === to)) {
      return;
    }
    issues.push({ code: "unbalanced", severity: "error", from, to });
  };
  for (const pattern of FOREIGN_DELIMITERS) {
    pattern.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = pattern.exec(content)) !== null) {
      covered.push([match.index, match.index + match[0].length]);
      addUnbalanced(match.index, match.index + match[0].length);
    }
  }
  const isCovered = (index: number): boolean =>
    covered.some(([from, to]) => index >= from && index < to);
  for (let index = 0; index < length; index += 1) {
    const char = content[index];
    if ((char === "{" || char === "}") && !isCovered(index)) {
      addUnbalanced(index, index + 1);
    }
  }

  return issues;
}

/** Codes the local rules already cover; remote duplicates are dropped. */
export const LOCALLY_COVERED: ReadonlySet<string> = new Set([
  "PROMPT_UNKNOWN_VAR",
  "PROMPT_SLOT_VAR_MISMATCH",
  "PROMPT_HARDOFF_VIOLATION",
  "PROMPT_UNBALANCED",
  "PROMPT_MISSING_REQUIRED",
  "PROMPT_DUPLICATE_VAR",
  "PROMPT_TOO_LONG",
]);

/** A backend finding resolved to a document range. */
export interface RemotePromptFinding {
  code: string;
  severity: "error" | "warning";
  message: string;
  from: number;
  to: number;
}

/**
 * Keep only findings the client cannot decide alone, resolved to ranges.
 *
 * A finding that names a `variable` points at its first occurrence; one that
 * carries a `position` uses it; a document-level finding spans the whole body.
 *
 * `locallyCovered` is a parameter because the local rules are only authoritative
 * while the slot actually declares its variables. For a slot that declares none
 * (a name introduced at runtime via MCP) the editor has no contract to check
 * against and deliberately suppresses its own "unknown placeholder" rule — in
 * that mode the caller passes an empty set so the *server's* finding is shown
 * instead of being dropped as a duplicate of a rule that never ran.
 */
export function remotePromptFindings(
  findings: readonly PromptValidationFinding[],
  content: string,
  locallyCovered: ReadonlySet<string> = LOCALLY_COVERED
): RemotePromptFinding[] {
  const placeholders = findPlaceholders(content);
  const out: RemotePromptFinding[] = [];
  for (const finding of findings) {
    if (locallyCovered.has(finding.code)) continue;
    let from = 0;
    let to = content.length;
    if (typeof finding.position === "number" && finding.position >= 0) {
      from = Math.min(finding.position, content.length);
      to = Math.min(from + 1, content.length);
    } else if (finding.variable) {
      const hit = placeholders.find((p) => p.name === finding.variable);
      if (hit) {
        from = hit.from;
        to = hit.to;
      }
    }
    out.push({
      code: finding.code,
      severity: finding.severity === "error" ? "error" : "warning",
      message: finding.message,
      from,
      to,
    });
  }
  return out;
}

/** Names the editor offers when the slot itself declares nothing (see below). */
export function placeholderFallbackNames(content: string): string[] {
  return Array.from(new Set(findPlaceholders(content).map((placeholder) => placeholder.name)));
}

/** A word the author is typing without any brace, e.g. `need_ti`. */
const BARE_WORD = /[A-Za-z_][A-Za-z0-9_.]*$/;
/** A placeholder being typed, from its opening brace: `{`, `{need_ti`. */
const OPEN_PLACEHOLDER = /\{[A-Za-z0-9_.]*$/;

/**
 * True when `typed` is a prefix of `name` or of one of its `.`/`_` segments.
 *
 * CodeMirror's own filter is a fuzzy subsequence match, which would offer
 * `test_header` for the prose word "the". Pre-filtering on a real prefix (whole
 * name or any segment, so `title` still finds `need_title`) is what keeps the
 * popup from appearing over ordinary prose while still behaving like an IDE.
 */
function prefixMatches(name: string, typed: string): boolean {
  if (!typed) return true;
  const lowered = name.toLowerCase();
  if (lowered.startsWith(typed)) return true;
  return lowered.split(/[._]/).some((segment) => segment.startsWith(typed));
}

/**
 * Variable completion for one slot — only its allowed names are ever offered.
 *
 * Three entry points, because "IntelliSense while typing" must not require the
 * author to know that a placeholder starts with a brace (#2263 shipped with the
 * brace as the *only* trigger, so plain typing suggested nothing at all):
 *
 *  1. **after `{`** — `{`, `{need_ti`: the popup lists the slot's variables and
 *     keeps filtering inside the same placeholder;
 *  2. **on a bare word** — `need_ti` with no brace typed: the matching names are
 *     offered and the accepted option *replaces the word* with `{need_title}`,
 *     so the braces are never typed by hand;
 *  3. **explicitly (Ctrl-Space)** — anywhere, including an empty document: the
 *     full list is shown. A deliberate request never answers with nothing.
 *
 * `apply` always inserts the full `{name}` over the typed fragment, so a
 * half-typed name can never survive a selection.
 */
export function promptCompletionSource(variables: readonly PromptVariableMeta[]): CompletionSource {
  const build = (braced: boolean): Completion[] =>
    variables.map((variable) => ({
      // The label is what CodeMirror filters on: inside a placeholder the typed
      // text still carries the brace, on a bare word it does not.
      label: braced ? `{${variable.name}}` : variable.name,
      type: "variable",
      detail: variable.varType,
      info: variable.description,
      apply: `{${variable.name}}`,
    }));
  const bracedOptions = build(true);
  const bareOptions = build(false);

  return (context) => {
    const open = context.matchBefore(OPEN_PLACEHOLDER);
    if (open) {
      return {
        from: open.from,
        options: bracedOptions,
        // Continue filtering while the user types inside the same placeholder.
        validFor: /^\{[A-Za-z0-9_.]*\}?$/,
      };
    }

    const word = context.matchBefore(BARE_WORD);
    if (word && word.to > word.from) {
      const typed = (word.text ?? "").toLowerCase();
      const matching = bareOptions.filter((option) => prefixMatches(option.label, typed));
      if (matching.length > 0) {
        return {
          from: word.from,
          options: matching,
          // Stays valid while the word grows; CodeMirror narrows locally and
          // closes the popup once nothing matches any more.
          validFor: /^[A-Za-z0-9_.]*$/,
        };
      }
      // An explicit request over a non-matching word still answers: offer the
      // whole list at the cursor rather than silently doing nothing.
      if (!context.explicit) return null;
    }

    if (!context.explicit) return null;
    return { from: context.pos, options: bareOptions, validFor: /^[A-Za-z0-9_.]*$/ };
  };
}
