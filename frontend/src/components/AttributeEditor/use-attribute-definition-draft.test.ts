/**
 * useAttributeDefinitionDraft regressions for the MEDIUM audit findings
 * (issue #2519): M-1184 (stale definition across a scope switch) and M-1185
 * (reorder rollback discarding concurrent edits).
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  attributeDefinitionsApi,
  type AttributeSpec,
} from "../../api/attribute-definitions";
import "../../i18n";
import type { ToastController } from "../shared/Toast/useToast";
import { useAttributeDefinitionDraft } from "./use-attribute-definition-draft";

vi.mock("../../api/attribute-definitions", () => ({
  attributeDefinitionsApi: {
    getWorkspace: vi.fn(),
    reorderWorkspace: vi.fn(),
    putWorkspace: vi.fn(),
  },
}));

function attribute(name: string, order: number, section = "General"): AttributeSpec {
  return {
    kind: "extended",
    name,
    type: "text",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section,
    order,
    label: { de: name, en: name },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: true,
    audience: "basic",
  };
}

function definition(attributes: AttributeSpec[], version: number) {
  return {
    item_type: "Requirement" as const,
    preset: "standard" as const,
    is_customized: false,
    version,
    attributes,
    origins: {},
    sections: [],
  };
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

const toast = { show: vi.fn(), clear: vi.fn() } as unknown as ToastController;

function renderDraft(workspaceId: string) {
  return renderHook(
    ({ id }: { id: string }) =>
      useAttributeDefinitionDraft({
        workspaceId: id,
        isGlobal: false,
        itemType: "Requirement",
        preset: "standard",
        toast,
      }),
    { initialProps: { id: workspaceId } }
  );
}

describe("useAttributeDefinitionDraft scope switch (M-1184)", () => {
  it("drops the previous workspace's definition while the new one is in flight", async () => {
    const second = deferred<ReturnType<typeof definition>>();
    vi.mocked(attributeDefinitionsApi.getWorkspace)
      .mockResolvedValueOnce(definition([attribute("title", 0)], 1))
      .mockReturnValueOnce(second.promise);

    const { result, rerender } = renderDraft("ws-1");
    await waitFor(() => expect(result.current.attributes).toHaveLength(1));
    expect(result.current.version).toBe(1);

    rerender({ id: "ws-2" });

    // The ws-2 request is still pending: nothing of ws-1 may stay editable.
    await waitFor(() => expect(result.current.attributes).toEqual([]));
    expect(result.current.version).toBeUndefined();
    expect(result.current.isDirty).toBe(false);

    await act(async () => second.resolve(definition([attribute("owner", 0)], 2)));
    expect(result.current.attributes.map((a) => a.name)).toEqual(["owner"]);
    expect(result.current.version).toBe(2);
  });
});

describe("useAttributeDefinitionDraft reorder rollback (M-1185)", () => {
  it("keeps a concurrent edit when the reorder fails", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue(
      definition([attribute("a", 0), attribute("b", 1000)], 1)
    );
    let rejectReorder!: (reason: unknown) => void;
    const reorderPromise = new Promise<never>((_resolve, reject) => {
      rejectReorder = reject;
    });
    vi.mocked(attributeDefinitionsApi.reorderWorkspace).mockReturnValueOnce(reorderPromise);

    const { result } = renderDraft("ws-1");
    await waitFor(() => expect(result.current.attributes).toHaveLength(2));

    act(() => result.current.moveAttribute("b", "General", 0));
    // A concurrent edit lands while the reorder request is in flight.
    act(() =>
      result.current.setAttributes((current) =>
        current.map((entry) =>
          entry.name === "a" ? { ...entry, label: { de: "neu", en: "new" } } : entry
        )
      )
    );

    await act(async () => {
      rejectReorder(new Error("boom"));
      await reorderPromise.catch(() => undefined);
    });

    // The rollback must not restore the pre-move snapshot over the newer edit.
    expect(result.current.attributes.find((entry) => entry.name === "a")?.label.de).toBe("neu");
    expect(result.current.error).not.toBeNull();
  });
});
