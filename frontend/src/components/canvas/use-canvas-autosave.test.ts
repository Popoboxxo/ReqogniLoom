/**
 * use-canvas-autosave in-flight edit guard (H-123, issue #2518).
 *
 * A save may only clear the dirty flag for the snapshot it actually persisted.
 * An edit made while the POST is in flight is newer than the request, so the
 * canvas has to stay dirty and be saved again.
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { useCanvasAutosave } from "./use-canvas-autosave";
import type { CanvasStrokeResponse } from "../../types";

vi.mock("../../api/diagrams", () => ({
  diagramsApi: { saveCanvasStrokes: vi.fn() },
}));

import { diagramsApi } from "../../api/diagrams";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

const response: CanvasStrokeResponse = {
  diagram_id: "d1",
  strokes: [],
  width: 800,
  height: 600,
  svg: "<svg></svg>",
  version_number: 1,
};

const canvas = {
  width: 800,
  height: 600,
  getObjects: () => [] as object[],
  toJSON: (_propertiesToInclude?: string[]) => ({ objects: [] }),
};

function renderAutosave() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: queryClient }, children);
  return renderHook(
    () =>
      useCanvasAutosave({
        canvasRef: { current: canvas },
        diagramId: "d1",
        queryClient,
        enabled: false,
      }),
    { wrapper }
  );
}

describe("useCanvasAutosave in-flight edit guard (H-123)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("keeps the canvas dirty when an edit happens while the save is in flight", async () => {
    const pending = deferred<CanvasStrokeResponse>();
    vi.mocked(diagramsApi.saveCanvasStrokes).mockReturnValueOnce(pending.promise);

    const { result } = renderAutosave();
    act(() => result.current.markDirty());

    let save!: Promise<void>;
    act(() => {
      save = result.current.performAutoSave();
    });

    // The user edits while the POST is still in flight.
    act(() => result.current.markDirty());

    await act(async () => {
      pending.resolve(response);
      await save;
    });

    // The in-flight edit was never part of the saved snapshot.
    expect(result.current.isDirty).toBe(true);
    expect(result.current.saveStatus).toBe("idle");
  });

  it("persists the newer edit with the next save", async () => {
    const pending = deferred<CanvasStrokeResponse>();
    vi.mocked(diagramsApi.saveCanvasStrokes)
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce(response);

    const { result } = renderAutosave();
    act(() => result.current.markDirty());

    let save!: Promise<void>;
    act(() => {
      save = result.current.performAutoSave();
    });
    act(() => result.current.markDirty());
    await act(async () => {
      pending.resolve(response);
      await save;
    });

    await act(async () => {
      await result.current.performAutoSave();
    });

    expect(diagramsApi.saveCanvasStrokes).toHaveBeenCalledTimes(2);
  });

  it("clears the dirty flag when nothing changed during the save", async () => {
    const pending = deferred<CanvasStrokeResponse>();
    vi.mocked(diagramsApi.saveCanvasStrokes).mockReturnValueOnce(pending.promise);

    const { result } = renderAutosave();
    act(() => result.current.markDirty());

    let save!: Promise<void>;
    act(() => {
      save = result.current.performAutoSave();
    });
    await act(async () => {
      pending.resolve(response);
      await save;
    });

    expect(result.current.isDirty).toBe(false);
    expect(result.current.saveStatus).toBe("saved");
  });
});
