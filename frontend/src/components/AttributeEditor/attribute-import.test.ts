/**
 * attribute-import.test.ts — an imported definition is validated, not cast
 * (M-691).
 */

import { describe, it, expect } from "vitest";

import { parseAttributeDefinitionDocument } from "./attribute-import";

const ATTRIBUTE = {
  name: "category",
  type: "text",
  section: "general",
};

const DOCUMENT = {
  schema_version: 1,
  item_type: "Requirement",
  attributes: [ATTRIBUTE],
  sections: [{ name: "general", order: 0, visible: true, layout: "full" }],
};

describe("parseAttributeDefinitionDocument", () => {
  it("accepts a definition of the current item type", () => {
    const result = parseAttributeDefinitionDocument(JSON.stringify(DOCUMENT), "Requirement");
    expect(result.kind).toBe("ok");
    if (result.kind === "ok") {
      expect(result.document.attributes[0]!.name).toBe("category");
    }
  });

  it("reports a definition exported for another item type instead of importing it", () => {
    const result = parseAttributeDefinitionDocument(JSON.stringify(DOCUMENT), "Risk");
    expect(result).toEqual({
      kind: "mismatch",
      actualItemType: "Requirement",
      expectedItemType: "Risk",
    });
  });

  it("rejects unparsable JSON", () => {
    expect(parseAttributeDefinitionDocument("{not json", "Requirement")).toEqual({
      kind: "invalid",
    });
  });

  it("rejects JSON that is not an attribute definition", () => {
    expect(parseAttributeDefinitionDocument(JSON.stringify({ foo: "bar" }), "Requirement")).toEqual(
      { kind: "invalid" }
    );
    expect(
      parseAttributeDefinitionDocument(
        JSON.stringify({ ...DOCUMENT, attributes: [{ nope: true }] }),
        "Requirement"
      )
    ).toEqual({ kind: "invalid" });
    expect(parseAttributeDefinitionDocument(JSON.stringify([1, 2, 3]), "Requirement")).toEqual({
      kind: "invalid",
    });
  });
});
