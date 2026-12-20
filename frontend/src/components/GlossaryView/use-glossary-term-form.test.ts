/**
 * useGlossaryTermForm — #M-389 (in-flight save guard) and #M-390 (stale field
 * errors surviving close/reopen).
 */
import { act, renderHook } from "@testing-library/react";
import type { TFunction } from "i18next";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";

import { glossaryApi } from "../../api/glossary";
import type { GlossaryTerm } from "../../types";
import { useGlossaryTermForm } from "./use-glossary-term-form";

vi.mock("../../api/glossary", () => ({
  glossaryApi: { create: vi.fn(), update: vi.fn() },
}));

const t = ((key: string, second?: unknown): string =>
  typeof second === "string" ? second : key) as unknown as TFunction;

const SAVED: GlossaryTerm = {
  id: "term-1",
  global_uuid: "artifact-term-1",
  workspace_id: "ws-1",
  term: "Begriff",
  definition: "Definition",
  synonyms: [],
};

function setup() {
  const reloadTerms = vi.fn();
  const onSelect = vi.fn();
  const { result } = renderHook(() =>
    useGlossaryTermForm({ workspaceId: "ws-1", t, reloadTerms, onSelect })
  );
  return { result, reloadTerms, onSelect };
}

const submitEvent = { preventDefault: vi.fn() } as unknown as React.FormEvent;

beforeEach(() => {
  vi.clearAllMocks();
});

describe("useGlossaryTermForm", () => {
  it("ignores a second submit while the first save is still in flight (#M-389)", async () => {
    let resolveSave: (value: GlossaryTerm) => void = () => {};
    (glossaryApi.create as Mock).mockImplementation(
      () =>
        new Promise<GlossaryTerm>((resolve) => {
          resolveSave = resolve;
        })
    );
    const { result } = setup();
    act(() => {
      result.current.updateFormField("term", "Begriff");
      result.current.updateFormField("definition", "Definition");
    });

    let firstSave: Promise<void> = Promise.resolve();
    act(() => {
      firstSave = result.current.handleSubmit(submitEvent);
    });
    expect(result.current.isSubmitting).toBe(true);

    // Same event-loop turn, stale `isSubmitting` state: the ref guard must win.
    await act(async () => {
      await result.current.handleSubmit(submitEvent);
    });
    expect(glossaryApi.create).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveSave(SAVED);
      await firstSave;
    });
    expect(result.current.isSubmitting).toBe(false);
  });

  it("clears field errors on close so they cannot reappear on reopen (#M-390)", async () => {
    const { result } = setup();

    // Empty required fields -> local field errors on the two fields.
    await act(async () => {
      await result.current.handleSubmit(submitEvent);
    });
    expect(Object.keys(result.current.formFieldErrors)).toEqual(
      expect.arrayContaining(["term", "definition"])
    );

    act(() => {
      result.current.closeForm();
    });
    expect(result.current.formFieldErrors).toEqual({});

    act(() => {
      result.current.openCreateForm();
    });
    expect(result.current.formFieldErrors).toEqual({});
  });
});
