/**
 * ARCH-L1-001 ReactFrontend — inline reference tokens (#2268, #2269).
 *
 * The canonical, stored form of an inline reference is the token text itself:
 *
 *   [[glossary:<uuid>]]             head-bound glossary reference   (#2268)
 *   [[glossary:<uuid>@<revision>]]  version-pinned glossary token    (#2268)
 *   [[art:<uuid>]]                  artifact reference               (#2269)
 *
 * #2268 rendered glossary tokens as readable chips in the editor and the
 * preview; #2269 extends the same mechanism to arbitrary artifacts (REQ, ARCH,
 * …). This module is the **one** token layer both kinds share: the patterns, the
 * offsets, the identity key and the atomic removal live here exactly once, so
 * "remove a reference" cannot drift between the two kinds.
 *
 * Two invariants hold for every kind:
 *
 *   1. The token is never rewritten by the renderer. These pure helpers only
 *      *read* it (offsets + identity) so a chip can be displayed and, in an
 *      editable field, removed as one unit — the stored value keeps its shape,
 *      so round-trips, diffs and exports stay stable.
 *   2. Identity lives in the token (the UUID), readability in the display. A
 *      `REQ-042` key is only unique per workspace; the UUID is not, so a
 *      document copied into another workspace still points at the same object.
 *      A bare-key token (`[[REQ-042]]`) is therefore *not* recognised: resolving
 *      it silently would be exactly the guess this design rules out.
 *
 * Kept dependency-free on purpose: the parsers are the place both the editor
 * strip and the preview renderer agree on what a token is.
 */

/** One token occurrence inside a text value. */
export interface ReferenceTokenBase {
  /** Exact stored token text, e.g. `[[art:…]]`. */
  readonly raw: string;
  /** Offset of the opening `[[`. */
  readonly start: number;
  /** Offset just past the closing `]]`. */
  readonly end: number;
}

/** A glossary reference occurrence. */
export interface ParsedGlossaryReference extends ReferenceTokenBase {
  readonly kind: "glossary";
  /** Term identity (as written; compare via {@link referenceKey}). */
  readonly globalUuid: string;
  /** Pinned revision, or `null` when the token pins the head. */
  readonly revision: number | null;
}

/** An artifact reference occurrence (`[[art:<uuid>]]`). */
export interface ParsedArtifactReference extends ReferenceTokenBase {
  readonly kind: "artifact";
  /** Backing Artifact id — globally unique, stable across renames. */
  readonly artifactId: string;
}

/** Discriminated union over every inline token kind, in document order. */
export type ParsedInlineReference =
  | ParsedGlossaryReference
  | ParsedArtifactReference;

const UUID_PATTERN =
  "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";

/** `[[glossary:<uuid>]]` / `[[glossary:<uuid>@<revision>]]` (global). */
const GLOSSARY_REFERENCE_SOURCE = `\\[\\[\\s*glossary:(${UUID_PATTERN})(?:@(\\d+))?\\s*\\]\\]`;

/** `[[art:<uuid>]]` (global). */
const ARTIFACT_REFERENCE_SOURCE = `\\[\\[\\s*art:(${UUID_PATTERN})\\s*\\]\\]`;

export const GLOSSARY_REFERENCE_PATTERN = new RegExp(
  GLOSSARY_REFERENCE_SOURCE,
  "g"
);

/**
 * Non-global twin used only for presence checks. `RegExp.prototype.test` on a
 * `g`-flagged regex advances `lastIndex` between calls, which would make the
 * check alternate between true/false across renders.
 */
export const GLOSSARY_REFERENCE_PRESENCE = new RegExp(
  GLOSSARY_REFERENCE_SOURCE
);

export const ARTIFACT_REFERENCE_PATTERN = new RegExp(
  ARTIFACT_REFERENCE_SOURCE,
  "g"
);

/** Non-global twin of {@link ARTIFACT_REFERENCE_PATTERN} for presence checks. */
export const ARTIFACT_REFERENCE_PRESENCE = new RegExp(
  ARTIFACT_REFERENCE_SOURCE
);

/**
 * The single scanner every token kind goes through.
 *
 * A fresh `g`-flagged regex is built per call: a shared instance keeps
 * `lastIndex` between callers and would skip tokens on a second parse.
 */
function scanReferenceTokens<R>(
  text: string | null | undefined,
  source: string,
  build: (match: RegExpExecArray) => R
): R[] {
  if (!text) return [];
  const pattern = new RegExp(source, "g");
  const references: R[] = [];
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    references.push(build(match));
  }
  return references;
}

/** Parse every glossary token in `text`, in document order. */
export function parseGlossaryReferences(
  text: string | null | undefined
): ParsedGlossaryReference[] {
  return scanReferenceTokens(text, GLOSSARY_REFERENCE_SOURCE, (match) => ({
    kind: "glossary" as const,
    raw: match[0],
    start: match.index,
    end: match.index + match[0].length,
    globalUuid: match[1],
    revision: match[2] === undefined ? null : Number(match[2]),
  }));
}

/** Parse every artifact token in `text`, in document order. */
export function parseArtifactReferences(
  text: string | null | undefined
): ParsedArtifactReference[] {
  return scanReferenceTokens(text, ARTIFACT_REFERENCE_SOURCE, (match) => ({
    kind: "artifact" as const,
    raw: match[0],
    start: match.index,
    end: match.index + match[0].length,
    artifactId: match[1],
  }));
}

/**
 * Parse every inline token of any kind, in document order.
 *
 * This is the entry point the editor chip strip uses: it renders one ordered
 * strip across both kinds. Each kind keeps its own projection in the union, so
 * callers `switch` on `kind` instead of guessing which id column is populated.
 */
export function parseInlineReferences(
  text: string | null | undefined
): ParsedInlineReference[] {
  return [
    ...parseGlossaryReferences(text),
    ...parseArtifactReferences(text),
  ].sort((a, b) => a.start - b.start);
}

/**
 * Lookup key shared by the glossary token parser and the resolver payload.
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

/**
 * Remove exactly one token occurrence from `text`, leaving every other
 * character untouched. Out-of-range offsets degrade to "no change" instead of
 * throwing — a stale chip must never crash the editor.
 *
 * Kind-agnostic by design: the offsets already identify the occurrence, so both
 * chip kinds — and any future consumer (#2263 prompt variables, document
 * references) — share this one implementation.
 */
export function removeReference(
  text: string,
  reference: Pick<ReferenceTokenBase, "start" | "end">
): string {
  const { start, end } = reference;
  if (start < 0 || end > text.length || end <= start) return text;
  return `${text.slice(0, start)}${text.slice(end)}`;
}
