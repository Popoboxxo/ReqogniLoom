import { describe, expect, it } from "vitest";

import type { FilterCapabilityField } from "../../../api/filters";
import {
  analyzeFilterContext,
  applyFilterSuggestion,
  buildFilterSuggestions,
} from "./filter-intellisense";

const FIELDS: FilterCapabilityField[] = [
  { name: "title", type: "text", kind: "core", operators: ["==", "!=", "contains"] },
  {
    name: "status",
    type: "enum",
    kind: "core",
    operators: ["==", "!=", "in"],
    values: [
      { value: "draft", label: "draft" },
      { value: "proposed", label: "proposed" },
    ],
  },
  {
    name: "owner",
    type: "actor",
    kind: "core",
    operators: ["==", "!=", "in"],
    values: [
      { value: "me", label: "me", id: "a-1", aliases: [] },
      {
        value: "Alice Anderson",
        label: "Alice Anderson",
        id: "a-1",
        aliases: ["alice", "alice@example.com"],
      },
    ],
  },
  { name: "level", type: "number", kind: "pseudo", operators: ["==", "<", ">"] },
  { name: "allocated", type: "boolean", kind: "pseudo", operators: ["==", "!="] },
];

function suggest(text: string, caret = text.length) {
  const context = analyzeFilterContext(text, caret, FIELDS);
  return {
    context,
    values: buildFilterSuggestions(context, FIELDS).map((entry) => entry.value),
  };
}

describe("analyzeFilterContext", () => {
  it("offers fields on an empty expression (no trigger character needed)", () => {
    const { context, values } = suggest("");
    expect(context.kind).toBe("field");
    expect(values).toContain("title");
    expect(values).toContain("contains");
  });

  it("filters the field list by what has been typed", () => {
    const { context, values } = suggest("sta");
    expect(context.kind).toBe("field");
    expect(context.prefix).toBe("sta");
    // Names match on a substring, so the `startsWith()` predicate is a hit too;
    // the prefix match is ranked first.
    expect(values).toEqual(["status", "startsWith"]);
  });

  it("offers the field's operators right after the field name", () => {
    const { context, values } = suggest("status ");
    expect(context.kind).toBe("operator");
    expect(context.field?.name).toBe("status");
    expect(values).toEqual(["==", "!=", "in"]);
  });

  it("offers operators while one is half-typed", () => {
    const { context, values } = suggest("status =");
    expect(context.kind).toBe("operator");
    expect(values).toEqual(["=="]);
  });

  it("offers the field's values after a complete operator", () => {
    const { context, values } = suggest("status == ");
    expect(context.kind).toBe("value");
    expect(context.field?.name).toBe("status");
    expect(values).toEqual(["draft", "proposed"]);
  });

  it("offers values inside an open string literal and filters by the prefix", () => {
    const { context, values } = suggest('status == "pro');
    expect(context.kind).toBe("value");
    expect(context.quote).toBe('"');
    expect(values).toEqual(["proposed"]);
  });

  it("offers the actor set including 'me' for a user field", () => {
    const { values } = suggest('owner == "');
    expect(values).toEqual(["me", "Alice Anderson"]);
  });

  it("matches an actor by a published alias (username / e-mail)", () => {
    // The server accepts the username and the e-mail, so the completion has to
    // find the entry by them too — otherwise an accepted spelling is invisible.
    expect(suggest('owner == "alice@ex').values).toEqual(["Alice Anderson"]);
    expect(suggest('owner == "alic').values).toEqual(["Alice Anderson"]);
  });

  it("offers values inside an in-list", () => {
    const { context, values } = suggest('status in ["draft", ');
    expect(context.kind).toBe("value");
    expect(values).toEqual(["draft", "proposed"]);
  });

  it("offers the field as the first argument of a predicate call", () => {
    const { context, values } = suggest("contains(sta");
    expect(context.kind).toBe("field");
    expect(values).toEqual(["status", "startsWith"]);
  });

  it("resolves the field from a predicate call's first argument (quoted)", () => {
    // Regression: the field used to resolve to undefined inside the call, so
    // the popup was empty for every `contains(<field>, "…` caret.
    const { context, values } = suggest('contains(status, "');
    expect(context.kind).toBe("value");
    expect(context.field?.name).toBe("status");
    expect(values).toEqual(["draft", "proposed"]);
  });

  it("resolves the field from a predicate call's first argument (unquoted)", () => {
    const { context, values } = suggest("contains(status, dra");
    expect(context.kind).toBe("value");
    expect(context.field?.name).toBe("status");
    expect(values).toEqual(["draft"]);
  });

  it("resolves the actor set inside a predicate call", () => {
    const { context, values } = suggest('startsWith(owner, "');
    expect(context.field?.name).toBe("owner");
    expect(values).toEqual(["me", "Alice Anderson"]);
  });

  it("does not let a closed call leak its field into the next term", () => {
    const { context, values } = suggest('contains(title, "x") && stat');
    expect(context.kind).toBe("field");
    expect(values).toEqual(["status"]);
  });

  it("keeps a comparison after a closed call bound to its own field", () => {
    const { context } = suggest('contains(title, "x") && status == "');
    expect(context.kind).toBe("value");
    expect(context.field?.name).toBe("status");
  });

  it("offers fields again after a boolean connective", () => {
    const { context, values } = suggest('status == "draft" && ow');
    expect(context.kind).toBe("field");
    expect(values).toEqual(["owner"]);
  });

  it("falls back to true/false for a boolean field without server values", () => {
    const { values } = suggest("allocated == ");
    expect(values).toEqual(["true", "false"]);
  });

  it("offers nothing for a field the capability document does not know", () => {
    const { values } = suggest("nope == ");
    expect(values).toEqual([]);
  });
});

describe("applyFilterSuggestion", () => {
  it("inserts a field name and a trailing space", () => {
    const context = analyzeFilterContext("sta", 3, FIELDS);
    const [suggestion] = buildFilterSuggestions(context, FIELDS);
    expect(applyFilterSuggestion("sta", context, suggestion)).toEqual({
      text: "status ",
      caret: 7,
    });
  });

  it("opens the bracket for 'in' without a trailing space", () => {
    const context = analyzeFilterContext("status ", 7, FIELDS);
    const suggestion = buildFilterSuggestions(context, FIELDS).find(
      (entry) => entry.value === "in"
    )!;
    expect(applyFilterSuggestion("status ", context, suggestion).text).toBe(
      "status in ["
    );
  });

  it("quotes a string value and leaves the caret after the closing quote", () => {
    const context = analyzeFilterContext("status == ", 10, FIELDS);
    const [suggestion] = buildFilterSuggestions(context, FIELDS);
    expect(applyFilterSuggestion("status == ", context, suggestion)).toEqual({
      text: 'status == "draft"',
      caret: 17,
    });
  });

  it("replaces an open literal instead of nesting quotes", () => {
    const text = 'status == "pro"';
    const context = analyzeFilterContext(text, 14, FIELDS);
    const [suggestion] = buildFilterSuggestions(context, FIELDS);
    expect(applyFilterSuggestion(text, context, suggestion).text).toBe(
      'status == "proposed"'
    );
  });

  it("escapes a quote inside a value instead of ending the literal", () => {
    const fields: FilterCapabilityField[] = [
      {
        name: "title",
        type: "text",
        kind: "core",
        operators: ["=="],
        values: [{ value: 'He said "hi"', label: 'He said "hi"' }],
      },
    ];
    const context = analyzeFilterContext("title == ", 9, fields);
    const [suggestion] = buildFilterSuggestions(context, fields);
    expect(applyFilterSuggestion("title == ", context, suggestion).text).toBe(
      'title == "He said \\"hi\\""'
    );
  });

  it("does not quote a number literal", () => {
    const numeric: FilterCapabilityField = {
      name: "level",
      type: "number",
      kind: "pseudo",
      operators: ["=="],
      values: [{ value: "2", label: "2" }],
    };
    const fields = [numeric];
    const context = analyzeFilterContext("level == ", 9, fields);
    const [suggestion] = buildFilterSuggestions(context, fields);
    expect(applyFilterSuggestion("level == ", context, suggestion).text).toBe(
      "level == 2"
    );
  });
});
