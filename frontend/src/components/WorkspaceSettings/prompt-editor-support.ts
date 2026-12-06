/**
 * ARCH-L1-001 ReactFrontend — pure support for the prompt editor (#2263).
 *
 * Everything that can be reasoned about without a browser lives here, so the
 * rules are unit-testable in isolation and the React/CodeMirror component stays
 * a thin wiring layer:
 *
 *  - placeholder scanning (`{name}`, same pattern the backend renderer uses);
 *  - the `{`-triggered completion source, restricted to the **allowed** names
 *    of one slot (`data_variables ∪ config_variables`);
 *  - local stage-1 rules (empty body, unbalanced/foreign delimiters, duplicate
 *    and unknown placeholders, size ceiling) as language-neutral issues;
 *  - mapping of the backend's stage-1 findings (#2264) to editor ranges.
 *
 * The local rules deliberately mirror only the deterministic subset the browser
 * can decide alone. The backend remains the authority for the contract
 * heuristic and for registry knowledge the client does not hold; those findings
 * are mapped back with their server message.
 */

import type { CompletionSource } from "@codemirror/autocomplete";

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
export function localPromptIssues(
  content: string,
  allowed: ReadonlySet<string>
): PromptIssue[] {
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
const LOCALLY_COVERED = new Set([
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
 */
export function remotePromptFindings(
  findings: readonly PromptValidationFinding[],
  content: string
): RemotePromptFinding[] {
  const placeholders = findPlaceholders(content);
  const out: RemotePromptFinding[] = [];
  for (const finding of findings) {
    if (LOCALLY_COVERED.has(finding.code)) continue;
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

/**
 * Completion for `{`/`{na…`: only the slot's allowed names are offered.
 *
 * `apply` inserts the full `{name}` and replaces the typed fragment, so a
 * half-typed name can never survive a selection.
 */
export function promptCompletionSource(
  variables: readonly PromptVariableMeta[]
): CompletionSource {
  const options = variables.map((variable) => ({
    label: `{${variable.name}}`,
    type: "variable",
    detail: variable.varType,
    info: variable.description,
    apply: `{${variable.name}}`,
  }));
  return (context) => {
    const word = context.matchBefore(/\{[A-Za-z0-9_.]*$/);
    if (!word) return null;
    if (word.from === word.to && !context.explicit) return null;
    return {
      from: word.from,
      options,
      // Continue filtering while the user types inside the same placeholder.
      validFor: /^\{[A-Za-z0-9_.]*\}?$/,
    };
  };
}
