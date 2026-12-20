/**
 * Parsing/validation for an imported attribute-definition document
 * (Task 11, spec section 6).
 *
 * The file picker used to `JSON.parse(...) as AttributeDefinitionDocument`:
 * syntactically valid JSON of any shape passed as a definition, and a
 * document exported for another item type was silently imported into the
 * current one. The parse result is a discriminated union so the page can
 * distinguish "not a definition at all" from "a definition of another type"
 * and show the matching message.
 */

import type {
  AttributeDefinitionDocument,
  AttributeItemType,
} from "../../api/attribute-definitions";

export type AttributeImportParseResult =
  | { kind: "ok"; document: AttributeDefinitionDocument }
  | { kind: "mismatch"; actualItemType: string; expectedItemType: AttributeItemType }
  | { kind: "invalid" };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Shallow shape check: every attribute entry carries the fields the editor
 * reads before the server validates the full definition. */
function isAttributeLike(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value.name === "string" &&
    typeof value.type === "string" &&
    typeof value.section === "string"
  );
}

function isSectionLike(value: unknown): boolean {
  return isRecord(value) && typeof value.name === "string";
}

/**
 * Parse `raw` (the file's text) and validate it against the item type the
 * editor is currently showing.
 *
 * `invalid` covers unparsable JSON and a structurally wrong document;
 * `mismatch` is a well-formed definition exported for a different item type.
 */
export function parseAttributeDefinitionDocument(
  raw: string,
  expectedItemType: AttributeItemType
): AttributeImportParseResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return { kind: "invalid" };
  }
  if (!isRecord(parsed) || typeof parsed.item_type !== "string") {
    return { kind: "invalid" };
  }
  if (
    !Array.isArray(parsed.attributes) ||
    !parsed.attributes.every(isAttributeLike) ||
    !Array.isArray(parsed.sections) ||
    !parsed.sections.every(isSectionLike)
  ) {
    return { kind: "invalid" };
  }
  if (parsed.item_type !== expectedItemType) {
    return {
      kind: "mismatch",
      actualItemType: parsed.item_type,
      expectedItemType,
    };
  }
  return { kind: "ok", document: parsed as unknown as AttributeDefinitionDocument };
}
