/**
 * ARCH-L1-001 ReactFrontend — glossary reference tokens (#2268).
 *
 * The canonical, stored form of a glossary reference is the token text:
 *
 *   [[glossary:<uuid>]]            head-bound reference
 *   [[glossary:<uuid>@<revision>]] version-pinned reference
 *
 * #2268 renders these tokens as readable inline chips in the editor and the
 * preview. The token is never rewritten by the renderer: these pure helpers
 * only *read* it (offsets + identity) so a chip can be displayed and, in an
 * editable field, removed as one unit — the stored value keeps its shape, so
 * round-trips, diffs and exports stay stable.
 *
 * Kept dependency-free on purpose: the parser is the one place both the
 * editor strip and the preview renderer agree on what a token is.
 */

/** One token occurrence inside a text value. */
export interface ParsedGlossaryReference {
  /** Exact stored token text, e.g. `[[glossary:…@7]]`. */
  readonly raw: string;
  /** Offset of the opening `[[`. */
  readonly start: number;
  /** Offset just past the closing `]]`. */
  readonly end: number;
  /** Term identity (as written; compare via {@link referenceKey}). */
  readonly globalUuid: string;
  /** Pinned revision, or `null` when the token pins the head. */
  readonly revision: number | null;
}

const UUID_PATTERN =
  "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

/** `[[glossary:<uuid>]]` / `[[glossary:<uuid>@<revision>]]` (global). */
export const GLOSSARY_REFERENCE_PATTERN = new RegExp(
  `\\[\\[\\s*glossary:(${UUID_PATTERN})(?:@(\\d+))?\\s*\\]\\]`,
  "g"
);

/**
 * Non-global twin used only for presence checks. `RegExp.prototype.test` on a
 * `g`-flagged regex advances `lastIndex` between calls, which would make the
 * check alternate between true/false across renders.
 */
export const GLOSSARY_REFERENCE_PRESENCE = new RegExp(
  `\\[\\[\\s*glossary:${UUID_PATTERN}(?:@\\d+)?\\s*\\]\\]`
);

/**
 * Lookup key shared by the token parser and the resolver payload.
 *
 * The UUID is lower-cased because the API serialises a UUID in canonical
 * lower-case, while a hand-typed token may carry upper-case hex digits — both
 * must resolve to the same chip.
 */
export function referenceKey(
  globalUuid: string,
  revision: number | null
): string {
  return `${globalUuid.trim().toLowerCase()}@${revision ?? ""}`;
}

/** Parse every glossary token in `text`, in document order. */
export function parseGlossaryReferences(
  text: string | null | undefined
): ParsedGlossaryReference[] {
  if (!text) return [];
  // Fresh regex per call: a shared `g`-flagged instance keeps `lastIndex`
  // between callers and would skip tokens on a second parse.
  const pattern = new RegExp(GLOSSARY_REFERENCE_PATTERN.source, "g");
  const references: ParsedGlossaryReference[] = [];
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    references.push({
      raw: match[0],
      start: match.index,
      end: match.index + match[0].length,
      globalUuid: match[1],
      revision: match[2] === undefined ? null : Number(match[2]),
    });
  }
  return references;
}

/**
 * Remove exactly one token occurrence from `text`, leaving every other
 * character untouched. Out-of-range offsets degrade to "no change" instead of
 * throwing — a stale chip must never crash the editor.
 */
export function removeGlossaryReference(
  text: string,
  reference: Pick<ParsedGlossaryReference, "start" | "end">
): string {
  const { start, end } = reference;
  if (start < 0 || end > text.length || end <= start) return text;
  return `${text.slice(0, start)}${text.slice(end)}`;
}
