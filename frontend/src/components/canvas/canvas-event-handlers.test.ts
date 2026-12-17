/**
 * canvas-event-handlers undo ordering (H-170, issue #2518).
 *
 * The history stores the state to restore, so every snapshot must be taken
 * BEFORE the mutation it reverts. These tests register the real handlers on a
 * tiny fake canvas and record how many objects existed when pushUndo ran.
 */

import { describe, expect, it, vi } from "vitest";

import type { CanvasTool } from "../../types";
import {
  registerCanvasHandlers,
  type CanvasHandlerContext,
  type CanvasLiveRefs,
} from "./canvas-event-handlers";

interface FakeData {
  id?: string;
  type?: string;
  [key: string]: unknown;
}

class FakeObject {
  left = 0;
  top = 0;
  width = 20;
  height = 20;
  data?: FakeData;

  constructor(props: Record<string, unknown> = {}) {
    Object.assign(this, props);
  }
  set(props: Record<string, unknown>): this {
    Object.assign(this, props);
    return this;
  }
  setCoords(): void {}
  getBoundingRect(): { left: number; top: number; width: number; height: number } {
    return { left: this.left, top: this.top, width: this.width, height: this.height };
  }
  enterEditing(): void {}
  selectAll(): void {}
}

class FakeLine extends FakeObject {
  constructor(points: number[] = [], props: Record<string, unknown> = {}) {
    super(props);
    Object.assign(this, { x1: points[0], y1: points[1], x2: points[2], y2: points[3] });
  }
}

class FakeTextbox extends FakeObject {
  constructor(_text: string, props: Record<string, unknown> = {}) {
    super(props);
  }
}

const fabric = {
  Line: FakeLine,
  Triangle: class extends FakeObject {},
  Rect: class extends FakeObject {},
  Ellipse: class extends FakeObject {},
  Textbox: FakeTextbox,
};

type EventHandler = (opt?: unknown) => void;

class FakeCanvas {
  objects: FakeObject[] = [];
  handlers: Record<string, EventHandler[]> = {};
  pointer = { x: 0, y: 0 };
  target: FakeObject | null = null;
  active: FakeObject | null = null;

  on(event: string, handler: EventHandler): void {
    (this.handlers[event] ||= []).push(handler);
  }
  off(event: string, handler: EventHandler): void {
    this.handlers[event] = (this.handlers[event] ?? []).filter((h) => h !== handler);
  }
  add(obj: FakeObject): void {
    this.objects.push(obj);
  }
  remove(obj: FakeObject): void {
    this.objects = this.objects.filter((o) => o !== obj);
  }
  getObjects(): FakeObject[] {
    return this.objects;
  }
  getPointer(_event: unknown): { x: number; y: number } {
    return this.pointer;
  }
  findTarget(_event: unknown): FakeObject | null {
    return this.target;
  }
  setActiveObject(obj: FakeObject): void {
    this.active = obj;
  }
  discardActiveObject(): void {
    this.active = null;
  }
  renderAll(): void {}
  toJSON(propertiesToInclude?: string[]): { objects: Array<Record<string, unknown>> } {
    return {
      objects: this.objects.map((o) => ({
        left: o.left,
        ...(propertiesToInclude?.includes("data") ? { data: o.data } : {}),
      })),
    };
  }
  trigger(event: string, opt?: unknown): void {
    for (const handler of this.handlers[event] ?? []) handler(opt);
  }
}

function ref<T>(value: T): { current: T } {
  return { current: value };
}

function setup() {
  const canvas = new FakeCanvas();
  const pushCounts: number[] = [];
  const pushedSnapshots: Array<string | undefined> = [];
  const pushUndo = vi.fn((snapshot?: string) => {
    pushCounts.push(canvas.objects.length);
    pushedSnapshots.push(snapshot);
  });
  const markDirty = vi.fn();
  const live: CanvasLiveRefs = {
    tool: ref<CanvasTool>("select"),
    color: ref("#111111"),
    fill: ref("transparent"),
    lineStyle: ref("solid"),
    strokeWidth: ref(2),
    snap: ref(false),
    drawing: ref(null),
    connectorDrag: ref(null),
    highlight: ref(null),
    pan: ref(null),
  };
  const ctx: CanvasHandlerContext = {
    canvas,
    fabric,
    t: (key: string) => key,
    live,
    style: { highlightColor: "#4f6ef7", controlStyle: {}, nodeShadow: () => undefined },
    pushUndo,
    markDirty,
    setZoom: vi.fn(),
    setActiveTool: vi.fn(),
    updateGrid: vi.fn(),
  };
  registerCanvasHandlers(ctx);
  return { canvas, live, pushUndo, pushCounts, pushedSnapshots, markDirty };
}

describe("canvas-event-handlers undo ordering (H-170)", () => {
  it("snapshots before a connector is added", () => {
    const h = setup();
    const source = new FakeObject({ data: { id: "A", type: "rect" } });
    const target = new FakeObject({ left: 100, top: 100, data: { id: "B", type: "rect" } });
    h.canvas.objects.push(source, target);
    h.live.tool.current = "connector";

    h.canvas.target = source;
    h.canvas.trigger("mouse:down", { e: {} });
    h.canvas.target = target;
    h.canvas.trigger("mouse:up", { e: {} });

    expect(h.canvas.objects.filter((o) => o.data?.type === "connector")).toHaveLength(1);
    // Both anchors existed when the snapshot was taken; the connector did not.
    expect(h.pushCounts).toEqual([2]);
  });

  it("snapshots before a shape is added (mouse:down, not mouse:up)", () => {
    const h = setup();
    h.live.tool.current = "rect";

    h.canvas.pointer = { x: 10, y: 10 };
    h.canvas.trigger("mouse:down", { e: {} });
    h.canvas.pointer = { x: 60, y: 40 };
    h.canvas.trigger("mouse:move", { e: {} });
    h.canvas.trigger("mouse:up", { e: {} });

    expect(h.canvas.objects).toHaveLength(1);
    expect(h.pushCounts).toEqual([0]);
  });

  it("snapshots before a textbox is added", () => {
    const h = setup();
    h.live.tool.current = "text";

    h.canvas.trigger("mouse:down", { e: {} });

    expect(h.canvas.objects).toHaveLength(1);
    expect(h.pushCounts).toEqual([0]);
  });

  it("snapshots before Fabric adds a free-hand path", () => {
    const h = setup();

    h.canvas.trigger("before:path:created", { path: new FakeObject() });
    // Fabric adds the path between the two events.
    h.canvas.add(new FakeObject());
    h.canvas.trigger("path:created", { path: new FakeObject() });

    expect(h.pushCounts).toEqual([0]);
  });

  it("pushes the pre-transform state when a transform completes", () => {
    const h = setup();
    const shape = new FakeObject({ left: 0, data: { id: "A", type: "rect" } });
    h.canvas.objects.push(shape);

    h.canvas.trigger("before:transform", { transform: {} });
    shape.set({ left: 50 });
    h.canvas.trigger("object:modified", { target: shape });

    expect(h.pushUndo).toHaveBeenCalledTimes(1);
    expect(JSON.parse(h.pushedSnapshots[0] ?? "null")).toEqual({
      objects: [{ left: 0, data: { id: "A", type: "rect" } }],
    });
  });

  it("does not snapshot a selection click that never transforms anything", () => {
    const h = setup();
    h.canvas.objects.push(new FakeObject({ data: { id: "A" } }));

    h.canvas.trigger("before:transform", { transform: {} });

    expect(h.pushUndo).not.toHaveBeenCalled();
  });

  it("snapshots before a label is added on double-click", () => {
    const h = setup();
    const shape = new FakeObject({
      left: 0,
      top: 0,
      width: 100,
      height: 60,
      data: { id: "S1", type: "rect" },
    });
    h.canvas.objects.push(shape);

    h.canvas.trigger("mouse:dblclick", { target: shape });

    expect(h.canvas.objects.filter((o) => o.data?.type === "label")).toHaveLength(1);
    // Only the shape existed when the snapshot was taken.
    expect(h.pushCounts).toEqual([1]);
  });

  it("does not push a second snapshot when text editing ends", () => {
    const h = setup();

    h.canvas.trigger("editing:exited");

    expect(h.pushUndo).not.toHaveBeenCalled();
    expect(h.markDirty).toHaveBeenCalled();
  });
});
