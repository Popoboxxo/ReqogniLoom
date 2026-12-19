/**
 * useAttributeConfirmations option removal (H-136, issue #2518).
 *
 * Removing an option is a LOCAL patch on the page's draft, so it must be
 * computed from the draft's current state inside the state updater. The
 * attribute handed in at render time can already be a stale copy (another edit
 * moved the option list on); filtering that copy would silently discard the
 * newer edits.
 */

import { act, renderHook } from "@testing-library/react";
import type { Dispatch, SetStateAction } from "react";
import { describe, expect, it } from "vitest";

import type { AttributeOption, AttributeSpec } from "../../api/attribute-definitions";
import { useAttributeConfirmations } from "./use-attribute-confirmations";

function option(value: string): AttributeOption {
  return { value, label_de: value, label_en: value };
}

function attribute(overrides: Partial<AttributeSpec> & Pick<AttributeSpec, "name">): AttributeSpec {
  return {
    kind: "extended",
    type: "enum",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "General",
    order: 1000,
    label: { de: "", en: "" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: true,
    audience: "basic",
    ...overrides,
  };
}

/** A `setAttributes` stand-in over live state, readable afterwards. */
function liveAttributes(initial: AttributeSpec[]): {
  setAttributes: Dispatch<SetStateAction<AttributeSpec[]>>;
  read: () => AttributeSpec[];
} {
  let state = initial;
  return {
    setAttributes: (update) => {
      state = typeof update === "function" ? update(state) : update;
    },
    read: () => state,
  };
}

function renderConfirmations(options: {
  selectedAttribute: AttributeSpec;
  setAttributes: Dispatch<SetStateAction<AttributeSpec[]>>;
}) {
  return renderHook(() =>
    useAttributeConfirmations({
      workspaceId: undefined,
      isGlobal: true,
      itemType: "Requirement",
      preset: "standard",
      selectedAttribute: options.selectedAttribute,
      setAttributes: options.setAttributes,
      reload: () => Promise.resolve(),
      onError: () => undefined,
    })
  );
}

describe("useAttributeConfirmations option removal (H-136)", () => {
  it("filters the current options, not the copy captured at render time", () => {
    const staleSelected = attribute({
      name: "status",
      options: [option("open"), option("closed"), option("blocked")],
    });
    // The page state moved on after that copy was captured: "archived" was
    // added and "blocked" already removed.
    const { setAttributes, read } = liveAttributes([
      attribute({
        name: "status",
        options: [option("open"), option("closed"), option("archived")],
      }),
    ]);

    const { result } = renderConfirmations({ selectedAttribute: staleSelected, setAttributes });

    act(() => result.current.requestRemoveOption("closed"));
    act(() => result.current.confirmRemoveOption());

    expect(read()[0]!.options.map((entry) => entry.value)).toEqual(["open", "archived"]);
    expect(result.current.removeOptionTarget).toBeNull();
  });

  it("removes the requested option from the current attribute", () => {
    const selected = attribute({ name: "status", options: [option("open"), option("closed")] });
    const { setAttributes, read } = liveAttributes([selected]);

    const { result } = renderConfirmations({ selectedAttribute: selected, setAttributes });

    act(() => result.current.requestRemoveOption("closed"));
    act(() => result.current.confirmRemoveOption());

    expect(read()[0]!.options.map((entry) => entry.value)).toEqual(["open"]);
  });

  it("keeps the list untouched when the attribute no longer exists", () => {
    const selected = attribute({ name: "status", options: [option("open")] });
    const current = [attribute({ name: "priority", options: [option("high")] })];
    const { setAttributes, read } = liveAttributes(current);

    const { result } = renderConfirmations({ selectedAttribute: selected, setAttributes });

    act(() => result.current.requestRemoveOption("open"));
    act(() => result.current.confirmRemoveOption());

    expect(read()[0]!.options.map((entry) => entry.value)).toEqual(["high"]);
  });
});
