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
import { describe, expect, it, vi } from "vitest";

import type { AttributeOption, AttributeSpec } from "../../api/attribute-definitions";
import { attributeDefinitionsApi } from "../../api/attribute-definitions";
import "../../i18n";
import { useAttributeConfirmations } from "./use-attribute-confirmations";

vi.mock("../../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getUsageCount: vi.fn() },
}));

/** A promise whose resolution the test drives. */
function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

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
  selectedAttribute: AttributeSpec | null;
  setAttributes: Dispatch<SetStateAction<AttributeSpec[]>>;
  workspaceId?: string;
  onError?: (message: string) => void;
}) {
  return renderHook(() =>
    useAttributeConfirmations({
      workspaceId: options.workspaceId,
      isGlobal: false,
      itemType: "Requirement",
      preset: "standard",
      selectedAttribute: options.selectedAttribute,
      setAttributes: options.setAttributes,
      reload: () => Promise.resolve(),
      onError: options.onError ?? (() => undefined),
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

describe("useAttributeConfirmations usage probe (M-1182, M-1183)", () => {
  it("ignores the late usage answer of a superseded delete target", async () => {
    const first = deferred<number>();
    const second = deferred<number>();
    vi.mocked(attributeDefinitionsApi.getUsageCount)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const setAttributes = vi.fn() as unknown as Dispatch<SetStateAction<AttributeSpec[]>>;
    const { result } = renderConfirmations({
      selectedAttribute: null,
      setAttributes,
      workspaceId: "ws-1",
    });

    act(() => result.current.requestDeleteAttribute("title"));
    act(() => result.current.requestDeleteAttribute("owner"));
    await act(async () => second.resolve(7));
    expect(result.current.deleteUsageCount).toBe(7);

    // The first probe resolves late: it must not overwrite the current target.
    await act(async () => first.resolve(3));
    expect(result.current.deleteUsageCount).toBe(7);
    expect(result.current.deleteTarget).toBe("owner");
  });

  it("reports a failed usage probe instead of pretending zero usages", async () => {
    vi.mocked(attributeDefinitionsApi.getUsageCount).mockRejectedValueOnce(
      new Error("usage unavailable")
    );
    const onError = vi.fn();
    const { result } = renderConfirmations({
      selectedAttribute: null,
      setAttributes: vi.fn() as unknown as Dispatch<SetStateAction<AttributeSpec[]>>,
      workspaceId: "ws-1",
      onError,
    });

    await act(async () => result.current.requestDeleteAttribute("title"));

    // The failure is surfaced (localised), and no dialog claims "0 usages".
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0]![0]).not.toBe("");
    expect(result.current.deleteTarget).toBeNull();
    expect(result.current.deleteUsageCount).toBeNull();
  });
});
