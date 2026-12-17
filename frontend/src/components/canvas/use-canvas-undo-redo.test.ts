/**
 * use-canvas-undo-redo snapshot fidelity (H-122/H-171, issue #2518).
 *
 * The history stores Fabric serializations. Custom object metadata lives under
 * `data` (element ids, connector anchors) and Fabric only serializes it when it
 * is passed as `propertiesToInclude`; without that every undo/redo restore
 * silently strips the ids connectors and labels point at.
 */

import { describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";

import { useCanvasUndoRedo, type UndoRedoCanvas } from "./use-canvas-undo-redo";

interface SnapshotObject {
  id: string;
  data?: { id: string; type?: string };
}

type Snapshot = { objects: SnapshotObject[] };

interface MockCanvas extends UndoRedoCanvas {
  objects: SnapshotObject[];
  loaded: Snapshot | null;
}

function makeCanvas(objects: SnapshotObject[]): MockCanvas {
  const canvas: MockCanvas = {
    objects,
    loaded: null,
    // Mimics Fabric: `data` is dropped unless it is requested explicitly.
    toJSON: vi.fn((propertiesToInclude?: string[]) => ({
      objects: canvas.objects.map((o) =>
        propertiesToInclude?.includes("data") ? { ...o } : { id: o.id }
      ),
    })),
    loadFromJSON: vi.fn(async (json: object) => {
      canvas.loaded = json as Snapshot;
      canvas.objects = canvas.loaded.objects;
      return canvas;
    }),
    renderAll: vi.fn(),
  };
  return canvas;
}

function renderUndoRedo(canvas: MockCanvas) {
  const canvasRef = { current: canvas };
  const markDirty = vi.fn();
  const hook = renderHook(() => useCanvasUndoRedo({ canvasRef, markDirty }));
  return { ...hook, markDirty };
}

describe("useCanvasUndoRedo snapshot fidelity (H-122/H-171)", () => {
  it("serializes the custom data metadata when pushing a snapshot", () => {
    const canvas = makeCanvas([{ id: "A", data: { id: "A", type: "rect" } }]);
    const { result } = renderUndoRedo(canvas);

    act(() => result.current.push(canvas));

    expect(canvas.toJSON).toHaveBeenCalledWith(["data"]);
  });

  it("restores the data metadata on undo", () => {
    const anchor = { id: "A", data: { id: "A", type: "rect" } };
    const canvas = makeCanvas([anchor]);
    const { result } = renderUndoRedo(canvas);

    act(() => result.current.push(canvas));
    // The user changes the canvas after the snapshot was taken.
    canvas.objects = [{ id: "B" }];
    act(() => result.current.undo());

    expect(canvas.loaded?.objects).toEqual([anchor]);
  });

  it("keeps the data metadata in the redo snapshot", () => {
    const connector = { id: "B", data: { id: "B", type: "connector" } };
    const canvas = makeCanvas([{ id: "A" }]);
    const { result } = renderUndoRedo(canvas);

    act(() => result.current.push(canvas));
    canvas.objects = [connector];
    act(() => result.current.undo());

    act(() => result.current.redo());

    expect(canvas.loaded?.objects).toEqual([connector]);
  });
});
