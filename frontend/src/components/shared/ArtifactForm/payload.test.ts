/**
 * Payload contract for `editable === "automation"` (SPEC-reaction-rules 6.4).
 *
 * `backend/attribute_definitions/field_validation.py::validate_values`
 * refuses a client-supplied value for a server-derived attribute on create AND
 * on update:
 *
 *   "is derived automatically and cannot be set by a client; leave it out of
 *    the payload and read the computed value back"
 *
 * Unlike `editable === false` (update-only rejection, create exempt so a
 * `required` + frozen attribute stays satisfiable), automation is rejected in
 * BOTH modes because the server always computes the value. The form renderer
 * must therefore omit it from every payload it builds.
 */

import { describe, expect, it } from "vitest";

import type { AttributeSpec } from "../../../api/attribute-definitions";
import {
  stripNonEditableCustomFields,
  stripNonEditableValues,
  withSaveWarnings,
  withoutWriteWarnings,
} from "./payload";

function spec(over: Partial<AttributeSpec>): AttributeSpec {
  return {
    name: "title",
    kind: "core",
    type: "text",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "general",
    order: 0,
    label: { de: "Titel", en: "Title" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: false,
    audience: "basic",
    ...over,
  };
}

describe("stripNonEditableValues automation contract", () => {
  const attrs: AttributeSpec[] = [
    spec({ name: "title" }),
    spec({ name: "severity", editable: "automation" }),
    spec({ name: "score", kind: "extended", editable: "automation" }),
    spec({ name: "frozen", editable: false }),
  ];

  it("omits automation values (core and extended) on update", () => {
    const out = stripNonEditableValues(
      {
        title: "T",
        severity: "high",
        frozen: "x",
        custom_fields: { score: 3, kept: "y" },
      },
      attrs,
      "update"
    );
    expect(out).toEqual({ title: "T", custom_fields: { kept: "y" } });
  });

  it("omits automation values (core and extended) on create too", () => {
    // The create exemption exists for `editable: false` only; an automation
    // value is rejected in both modes.
    const out = stripNonEditableValues(
      {
        title: "T",
        severity: "high",
        frozen: "x",
        custom_fields: { score: 3, kept: "y" },
      },
      attrs,
      "create"
    );
    expect(out).toEqual({ title: "T", frozen: "x", custom_fields: { kept: "y" } });
  });

  it("returns the same object when nothing is stripped", () => {
    const values = { title: "T" };
    expect(stripNonEditableValues(values, [spec({ name: "title" })], "create")).toBe(values);
  });
});

describe("stripNonEditableCustomFields", () => {
  const attrs: AttributeSpec[] = [
    spec({ name: "severity", kind: "extended", editable: "automation" }),
    spec({ name: "frozen", kind: "extended", editable: false }),
    spec({ name: "note", kind: "extended" }),
    // A core attribute of the same name is not a custom_fields member: the
    // sibling draft must keep a key the definition declares at the top level.
    spec({ name: "title" }),
  ];

  it("drops extended automation values from the draft and keeps ordinary ones", () => {
    const out = stripNonEditableCustomFields(
      { severity: "high", note: "kept", title: "T" },
      attrs,
      "update"
    );
    expect(out).toEqual({ note: "kept", title: "T" });
  });

  it("also drops update-mode non-editable extended values", () => {
    expect(stripNonEditableCustomFields({ frozen: "x", note: "kept" }, attrs, "update")).toEqual({
      note: "kept",
    });
    // Create keeps editable:false (same exemption as stripNonEditableValues).
    expect(stripNonEditableCustomFields({ frozen: "x" }, attrs, "create")).toEqual({
      frozen: "x",
    });
  });

  it("returns an empty map for a missing draft and the same object when nothing matches", () => {
    expect(stripNonEditableCustomFields(undefined, attrs, "update")).toEqual({});
    const draft = { note: "kept" };
    expect(stripNonEditableCustomFields(draft, attrs, "update")).toBe(draft);
  });
});

describe("withoutWriteWarnings", () => {
  it("removes the write-only warnings envelope without mutating the input", () => {
    const entity = { title: "T", warnings: [{ code: "RULE_WARNING", detail: "d", rule: "r" }] };
    const out = withoutWriteWarnings(entity);
    expect(out).toEqual({ title: "T" });
    expect("warnings" in out).toBe(false);
    expect(entity.warnings).toHaveLength(1);
  });

  it("returns the same object when there is no envelope", () => {
    const entity = { title: "T" };
    expect(withoutWriteWarnings(entity)).toBe(entity);
  });
});

describe("withSaveWarnings", () => {
  it("re-attaches a non-empty write-response envelope to the values", () => {
    const warnings = [{ code: "RULE_WARNING", detail: "Budget fehlt", rule: "Kostenregel" }];
    expect(withSaveWarnings({ title: "T" }, { warnings })).toEqual({ title: "T", warnings });
  });

  it("returns the values unchanged for an absent or empty envelope", () => {
    const values = { title: "T" };
    expect(withSaveWarnings(values, {})).toBe(values);
    expect(withSaveWarnings(values, { warnings: [] })).toBe(values);
  });
});
