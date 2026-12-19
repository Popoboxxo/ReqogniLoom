/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor Fabric event handlers.
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L2-CV-001 (shapes), REQ-L2-CV-004 (connector anchoring/trace),
 *          REQ-L2-CV-005 (Fabric serialization restore), REQ-L2-DS-006,
 *          REQ-050 (Container/Presenter decomposition — handler extraction)
 *
 * Extracted verbatim from `CanvasEditor`'s former `initCanvas`. This module owns
 * the thirteen Fabric event registrations — `before:path:created`,
 * `path:created`, `before:transform`, `object:modified`, `mouse:down`,
 * `mouse:move`, `mouse:up`, `mouse:dblclick`, `text:changed`,
 * `editing:exited`, `object:moving`, `object:scaling`, `mouse:wheel` — plus the
 * interaction helpers only they use (grid snapping, connector construction,
 * attachment sync, drop-target highlighting).
 *
 * HANDLER IDENTITY IS PART OF THE CONTRACT. The callbacks are created once per
 * canvas initialisation and must never be re-created on render; the component
 * binds them from an effect whose only dependency is the diagram id. That is
 * only safe because every mutable editor value (tool, colour, fill, line style,
 * stroke width, snap) and every piece of transient interaction state (drag
 * origin, live connector drag, highlight, pan) arrives as a ref that the
 * handler reads at event time. Do not replace those refs with plain values.
 *
 * `registerCanvasHandlers` returns an idempotent unbind that removes exactly the
 * handlers it registered, exactly once.
 */

import type { MutableRefObject } from "react";

import type { CanvasTool } from "../../types";
import {
  boundingRect,
  getEdgePoint,
  makeObjectId,
  serializeCanvas,
  zoomViewportAt,
} from "./canvas-geometry";
import { clampZoom } from "./canvas-zoom";
import type { LineStyle } from "./use-canvas-tool-settings";

// ---------------------------------------------------------------------------
// Constants (consumed exclusively by the handlers below)
// ---------------------------------------------------------------------------

/** Logical snap resolution in scene units. */
const SNAP_GRID = 10;

const NODE_FONT = "'Inter', 'Segoe UI', system-ui, sans-serif";

// ---------------------------------------------------------------------------
// Fabric.js / component types (dynamically imported module stays untyped)
// ---------------------------------------------------------------------------

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyObj = Record<string, any>;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type FabricCanvas = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type FabricModule = any;
// Fabric handlers accept event payloads of different shapes; the registry only
// needs to store and return them verbatim.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyHandler = (opt: any) => void;

/** i18n translate function shape the handlers rely on. */
export type Translate = (key: string) => string;

/** Drag-draw anchor captured on `mouse:down` for the rect/ellipse tools. */
export interface DrawingState {
  obj: AnyObj;
  originX: number;
  originY: number;
}

/** Live drag-to-connect gesture: the source anchor plus its preview line. */
export interface ConnectorDragState {
  src: AnyObj;
  line: AnyObj;
}

/** Temporarily highlighted connector drop target and its original stroke. */
export interface HighlightState {
  obj: AnyObj;
  stroke: unknown;
}

/**
 * Live-value refs. The handlers dereference these per event, so changing a tool
 * or palette colour never requires re-binding — and, conversely, these refs must
 * stay refs.
 */
export interface CanvasLiveRefs {
  tool: MutableRefObject<CanvasTool>;
  color: MutableRefObject<string>;
  fill: MutableRefObject<string>;
  lineStyle: MutableRefObject<LineStyle>;
  strokeWidth: MutableRefObject<number>;
  snap: MutableRefObject<boolean>;
  drawing: MutableRefObject<DrawingState | null>;
  connectorDrag: MutableRefObject<ConnectorDragState | null>;
  highlight: MutableRefObject<HighlightState | null>;
  pan: MutableRefObject<{ x: number; y: number } | null>;
}

/**
 * Styling supplied by the owning component. The colour strings stay in
 * `CanvasEditor.tsx` on purpose: Fabric.js sets them as Canvas 2D
 * `fillStyle`/`strokeStyle`, which cannot resolve CSS custom properties, so
 * they are tracked there as a documented design-token exception.
 */
export interface CanvasStyleConfig {
  /** Accent for the drag preview line and the drop-target highlight. */
  highlightColor: string;
  /** Selection-handle styling applied to every user-created object. */
  controlStyle: Record<string, unknown>;
  /** Elevated node shadow, or `undefined` when the engine has no Shadow class. */
  nodeShadow: () => unknown;
}

export interface CanvasHandlerContext {
  /** The Fabric canvas instance being wired up. */
  canvas: FabricCanvas;
  /** The dynamically imported `fabric` module (object constructors). */
  fabric: FabricModule;
  /** Translate function captured at init time. */
  t: Translate;
  live: CanvasLiveRefs;
  style: CanvasStyleConfig;
  /**
   * Snapshot the canvas onto the undo stack (H-170: call it BEFORE mutating,
   * so one Undo reverts exactly that change). A pre-captured snapshot taken at
   * the start of an interaction is stored as-is.
   */
  pushUndo: (snapshot?: string) => void;
  /** Mark the document dirty (auto-save trigger). */
  markDirty: () => void;
  /** Publish a new zoom factor into editor state. */
  setZoom: (zoom: number) => void;
  /** Switch the active tool (the draw tools hand back to `select`). */
  setActiveTool: (tool: CanvasTool) => void;
  /** Re-sync the CSS dot-grid to the current viewport transform. */
  updateGrid: (canvas: FabricCanvas) => void;
}

/**
 * Register the thirteen Fabric event handlers on `ctx.canvas`.
 *
 * @returns an idempotent unbind; calling it removes each registered handler
 *          exactly once and further calls are no-ops.
 */
export function registerCanvasHandlers(ctx: CanvasHandlerContext): () => void {
  const {
    canvas,
    fabric,
    t,
    live,
    style,
    pushUndo,
    markDirty,
    setZoom,
    setActiveTool,
    updateGrid,
  } = ctx;

  // Every registration goes through `on` so the returned unbind can mirror the
  // exact (event, handler) pairs that were bound — never a subset, never twice.
  const bound: Array<{ event: string; handler: AnyHandler }> = [];
  function on(event: string, handler: AnyHandler): void {
    canvas.on(event, handler);
    bound.push({ event, handler });
  }

  /** Snap a scene coordinate to the grid when snapping is enabled. */
  function snap(v: number): number {
    return live.snap.current ? Math.round(v / SNAP_GRID) * SNAP_GRID : v;
  }

  /** Restore a temporarily highlighted connector target. */
  function clearHighlight(): void {
    const h = live.highlight.current;
    if (!h) return;
    h.obj.set({ stroke: h.stroke });
    live.highlight.current = null;
  }

  /** True when the object can serve as a connector anchor. */
  function isConnectable(obj: AnyObj | null | undefined): obj is AnyObj {
    if (!obj) return false;
    const data = obj.data as { id?: string; type?: string } | undefined;
    return Boolean(
      data?.id &&
      data.type !== "connector" &&
      data.type !== "label" &&
      data.type !== "connectorPreview"
    );
  }

  // -------------------------------------------------------------------
  // Shape / text / connector interaction (REQ-L2-CV-001..004)
  // -------------------------------------------------------------------

  /**
   * Create a connector (fabric.Line) with an arrowhead Triangle between two
   * anchor shapes (REQ-L2-CV-004). Endpoints are clipped to each shape's
   * bounding-box edge via getEdgePoint so the line starts/ends at the box
   * border instead of the center. Both carry linked `data` metadata so
   * object:moving and deletion can find them.
   */
  function createConnector(cv: FabricCanvas, src: AnyObj, tgt: AnyObj): void {
    const srcBR = boundingRect(src);
    const tgtBR = boundingRect(tgt);
    const srcCenter = { x: srcBR.left + srcBR.width / 2, y: srcBR.top + srcBR.height / 2 };
    const tgtCenter = { x: tgtBR.left + tgtBR.width / 2, y: tgtBR.top + tgtBR.height / 2 };
    // Clip endpoints to the bounding-box edges (REQ-L2-CV-004).
    const s = getEdgePoint(
      srcCenter.x,
      srcCenter.y,
      srcBR.width / 2,
      srcBR.height / 2,
      tgtCenter.x,
      tgtCenter.y
    );
    const tp = getEdgePoint(
      tgtCenter.x,
      tgtCenter.y,
      tgtBR.width / 2,
      tgtBR.height / 2,
      srcCenter.x,
      srcCenter.y
    );
    const lineId = makeObjectId();
    const srcData = src.data as { id?: string } | undefined;
    const tgtData = tgt.data as { id?: string } | undefined;

    const line = new fabric.Line([s.x, s.y, tp.x, tp.y], {
      stroke: live.color.current,
      strokeWidth: Math.max(1.5, live.strokeWidth.current),
      strokeLineCap: "round",
      strokeDashArray: live.lineStyle.current === "dashed" ? [8, 5] : undefined,
      selectable: true,
      evented: true,
      perPixelTargetFind: true,
      ...style.controlStyle,
      data: { type: "connector", id: lineId, fromId: srcData?.id, toId: tgtData?.id },
    });

    const angle = (Math.atan2(tp.y - s.y, tp.x - s.x) * 180) / Math.PI + 90;
    const head = new fabric.Triangle({
      left: tp.x,
      top: tp.y,
      width: 11,
      height: 13,
      fill: live.color.current,
      angle,
      originX: "center",
      originY: "center",
      selectable: false,
      evented: false,
      data: { type: "arrowHead", connectorId: lineId },
    });

    // H-170: snapshot BEFORE the connector exists, otherwise Undo restores the
    // state that already contains it.
    pushUndo();
    cv.add(line);
    cv.add(head);
    markDirty();
    cv.renderAll();
  }

  /**
   * Keep connectors, arrowheads and labels glued to their anchor shape
   * (REQ-L2-CV-004). Recomputes both line endpoints (clipped to each shape's
   * bounding-box edge via getEdgePoint), the arrowhead pose and the label
   * center from the live positions of the anchored shapes.
   */
  function syncAttachments(moved: AnyObj): void {
    const movedData = moved.data as { id?: string } | undefined;
    if (!movedData?.id) return;
    const movedId = movedData.id;
    const allObjects = canvas.getObjects() as AnyObj[];

    for (const obj of allObjects) {
      const data = obj.data as
        | { type?: string; id?: string; fromId?: string; toId?: string; labelFor?: string }
        | undefined;

      if (data?.type === "label" && data.labelFor === movedId) {
        const br = boundingRect(moved);
        obj.set({ left: br.left + br.width / 2, top: br.top + br.height / 2 });
        (obj.setCoords as () => void)();
        continue;
      }

      if (data?.type !== "connector") continue;
      const isFrom = data.fromId === movedId;
      const isTo = data.toId === movedId;
      if (!isFrom && !isTo) continue;

      // Resolve both anchored shapes; use the live-moved instance so its
      // current position is reflected before setCoords() commits.
      const findById = (id?: string): AnyObj | undefined => {
        if (!id) return undefined;
        if (movedId === id) return moved;
        return allObjects.find((o) => {
          const od = o.data as { id?: string } | undefined;
          return od?.id === id;
        });
      };
      const srcObj = findById(data.fromId);
      const tgtObj = findById(data.toId);
      if (!srcObj || !tgtObj) continue;

      const srcBR = boundingRect(srcObj);
      const tgtBR = boundingRect(tgtObj);
      const srcCenter = { x: srcBR.left + srcBR.width / 2, y: srcBR.top + srcBR.height / 2 };
      const tgtCenter = { x: tgtBR.left + tgtBR.width / 2, y: tgtBR.top + tgtBR.height / 2 };
      // Clip both endpoints to the bounding-box edges (REQ-L2-CV-004).
      const lineStart = getEdgePoint(
        srcCenter.x,
        srcCenter.y,
        srcBR.width / 2,
        srcBR.height / 2,
        tgtCenter.x,
        tgtCenter.y
      );
      const lineEnd = getEdgePoint(
        tgtCenter.x,
        tgtCenter.y,
        tgtBR.width / 2,
        tgtBR.height / 2,
        srcCenter.x,
        srcCenter.y
      );

      obj.set({ x1: lineStart.x, y1: lineStart.y, x2: lineEnd.x, y2: lineEnd.y });
      (obj.setCoords as () => void)();

      const head = allObjects.find((o) => {
        const hd = o.data as { type?: string; connectorId?: string } | undefined;
        return hd?.type === "arrowHead" && hd.connectorId === data.id;
      });
      if (head) {
        const angle =
          (Math.atan2(lineEnd.y - lineStart.y, lineEnd.x - lineStart.x) * 180) / Math.PI + 90;
        head.set({ left: lineEnd.x, top: lineEnd.y, angle });
        (head.setCoords as () => void)();
      }
    }
  }

  // -------------------------------------------------------------------
  // Registration
  // -------------------------------------------------------------------

  // H-170: `path:created` fires AFTER Fabric added the finished path, so a
  // snapshot there already contains it. `before:path:created` fires right
  // before the add (PencilBrush/CircleBrush/SprayBrush) and is the correct
  // pre-mutation point.
  on("before:path:created", () => pushUndo());
  on("path:created", () => markDirty());

  // H-170: `object:modified` only fires when a transform actually changed
  // something, but it fires too late for a snapshot. Capture the canvas on
  // `before:transform` (start of the gesture) and push it on completion, so a
  // plain selection click never pollutes the undo history.
  let pendingTransformSnapshot: string | null = null;
  on("before:transform", () => {
    pendingTransformSnapshot = serializeCanvas(canvas);
  });
  on("object:modified", () => {
    if (pendingTransformSnapshot !== null) {
      pushUndo(pendingTransformSnapshot);
      pendingTransformSnapshot = null;
    }
    markDirty();
  });

  /**
   * mouse:down — dispatch by active tool.
   * Alt/middle-button press starts panning regardless of tool.
   * rect/ellipse: begin a drag-draw (snapped). text: drop an editable
   * Textbox. connector: press on a source node to start a drag-to-connect
   * gesture with a live dashed preview line.
   */
  on("mouse:down", (opt: { e: Event; target?: unknown }) => {
    const evt = opt.e as MouseEvent | undefined;
    if (evt && (evt.altKey || (evt as MouseEvent).button === 1)) {
      live.pan.current = { x: evt.clientX, y: evt.clientY };
      return;
    }

    const tool = live.tool.current;
    if (tool !== "rect" && tool !== "ellipse" && tool !== "text" && tool !== "connector") {
      return;
    }
    const raw = canvas.getPointer(opt.e);
    const pointer = { x: snap(raw.x), y: snap(raw.y) };

    if (tool === "rect" || tool === "ellipse") {
      const common = {
        left: pointer.x,
        top: pointer.y,
        fill: live.fill.current,
        stroke: live.color.current,
        strokeWidth: live.strokeWidth.current,
        strokeUniform: true,
        shadow: style.nodeShadow(),
        selectable: false,
        evented: false,
        ...style.controlStyle,
        data: { id: makeObjectId(), type: tool },
      };
      const obj =
        tool === "rect"
          ? new fabric.Rect({ ...common, width: 0, height: 0, rx: 8, ry: 8 })
          : new fabric.Ellipse({ ...common, rx: 0, ry: 0 });
      // H-170: snapshot before the shape is added; `mouse:up` only finalizes it.
      pushUndo();
      canvas.add(obj);
      live.drawing.current = { obj, originX: pointer.x, originY: pointer.y };
      return;
    }

    if (tool === "text") {
      // H-170: snapshot before the textbox exists.
      pushUndo();
      const textbox = new fabric.Textbox(t("canvas.defaultText"), {
        left: pointer.x,
        top: pointer.y,
        width: 160,
        fontSize: 14,
        fontFamily: NODE_FONT,
        fill: live.color.current,
        editable: true,
        ...style.controlStyle,
        data: { id: makeObjectId(), type: "text" },
      });
      canvas.add(textbox);
      canvas.setActiveObject(textbox);
      textbox.enterEditing?.();
      textbox.selectAll?.();
      markDirty();
      canvas.renderAll();
      return;
    }

    // connector — drag-to-connect: press on a source node starts the trace.
    const target = canvas.findTarget?.(opt.e) ?? null;
    if (!isConnectable(target)) return;
    const srcBR = boundingRect(target);
    const cx = srcBR.left + srcBR.width / 2;
    const cy = srcBR.top + srcBR.height / 2;
    const start = getEdgePoint(cx, cy, srcBR.width / 2, srcBR.height / 2, raw.x, raw.y);
    const preview = new fabric.Line([start.x, start.y, raw.x, raw.y], {
      stroke: style.highlightColor,
      strokeWidth: 1.5,
      strokeDashArray: [6, 4],
      selectable: false,
      evented: false,
      data: { type: "connectorPreview" },
    });
    canvas.add(preview);
    live.connectorDrag.current = { src: target, line: preview };
  });

  /**
   * mouse:move — pan, live connector preview (with target highlight) or
   * live-resize of the shape currently being drawn.
   */
  on("mouse:move", (opt: { e: Event }) => {
    const evt = opt.e as MouseEvent | undefined;

    if (live.pan.current && evt) {
      const vt = canvas.viewportTransform as number[] | undefined;
      if (vt) {
        vt[4] += evt.clientX - live.pan.current.x;
        vt[5] += evt.clientY - live.pan.current.y;
        live.pan.current = { x: evt.clientX, y: evt.clientY };
        canvas.setViewportTransform?.(vt);
        updateGrid(canvas);
        canvas.renderAll();
      }
      return;
    }

    const drag = live.connectorDrag.current;
    if (drag) {
      const pointer = canvas.getPointer(opt.e);
      const srcBR = boundingRect(drag.src);
      const cx = srcBR.left + srcBR.width / 2;
      const cy = srcBR.top + srcBR.height / 2;
      const start = getEdgePoint(cx, cy, srcBR.width / 2, srcBR.height / 2, pointer.x, pointer.y);
      drag.line.set({ x1: start.x, y1: start.y, x2: pointer.x, y2: pointer.y });
      drag.line.setCoords?.();

      // Highlight the node currently under the cursor as a drop target.
      const over = canvas.findTarget?.(opt.e) ?? null;
      const validTarget = isConnectable(over) && over !== drag.src ? over : null;
      if (live.highlight.current && live.highlight.current.obj !== validTarget) {
        clearHighlight();
      }
      if (validTarget && !live.highlight.current) {
        live.highlight.current = { obj: validTarget, stroke: validTarget.stroke };
        validTarget.set({ stroke: style.highlightColor });
      }
      canvas.renderAll();
      return;
    }

    const drawing = live.drawing.current;
    if (!drawing) return;
    const tool = live.tool.current;
    if (tool !== "rect" && tool !== "ellipse") return;

    const raw = canvas.getPointer(opt.e);
    const px = snap(raw.x);
    const py = snap(raw.y);
    const left = Math.min(px, drawing.originX);
    const top = Math.min(py, drawing.originY);
    const width = Math.abs(px - drawing.originX);
    const height = Math.abs(py - drawing.originY);

    if (tool === "rect") {
      drawing.obj.set({ left, top, width, height });
    } else {
      drawing.obj.set({ left, top, rx: width / 2, ry: height / 2 });
    }
    drawing.obj.setCoords();
    canvas.renderAll();
  });

  /**
   * mouse:up — end panning, finalize a drag-to-connect gesture, or
   * finalize the drawn shape (then hand back to the select tool).
   */
  on("mouse:up", (opt: { e?: Event }) => {
    if (live.pan.current) {
      live.pan.current = null;
      return;
    }

    const drag = live.connectorDrag.current;
    if (drag) {
      live.connectorDrag.current = null;
      clearHighlight();
      canvas.remove(drag.line);
      const target = opt.e ? (canvas.findTarget?.(opt.e) ?? null) : null;
      if (isConnectable(target) && target !== drag.src) {
        createConnector(canvas, drag.src, target);
      } else {
        canvas.renderAll();
      }
      return;
    }

    const drawing = live.drawing.current;
    if (!drawing) return;
    live.drawing.current = null;
    drawing.obj.set({ selectable: true, evented: true });
    drawing.obj.setCoords();
    canvas.setActiveObject?.(drawing.obj);
    // H-170: the pre-add snapshot was pushed on mouse:down.
    markDirty();
    canvas.renderAll();
    // Hand back to select so the fresh node can be positioned immediately.
    setActiveTool("select");
  });

  /**
   * mouse:dblclick — re-enter editing on a text box, or add/edit the
   * centered label of a shape node.
   */
  on("mouse:dblclick", (opt: { target?: AnyObj }) => {
    const target = opt.target;
    const data = target?.data as { id?: string; type?: string } | undefined;
    if (!target || !data) return;

    if (data.type === "text" && typeof target.enterEditing === "function") {
      // H-170: snapshot before editing can change the text.
      pushUndo();
      (target.enterEditing as () => void)();
      canvas.renderAll();
      return;
    }

    if ((data.type === "rect" || data.type === "ellipse") && data.id) {
      const existing = (canvas.getObjects() as AnyObj[]).find((o) => {
        const od = o.data as { type?: string; labelFor?: string } | undefined;
        return od?.type === "label" && od.labelFor === data.id;
      });
      const br = boundingRect(target);
      let label = existing;
      // H-170: snapshot before the label is created or edited.
      pushUndo();
      if (!label) {
        label = new fabric.Textbox(t("canvas.defaultLabel"), {
          left: br.left + br.width / 2,
          top: br.top + br.height / 2,
          width: Math.max(60, br.width - 16),
          originX: "center",
          originY: "center",
          fontSize: 13,
          fontFamily: NODE_FONT,
          fontWeight: "600",
          textAlign: "center",
          fill: live.color.current,
          editable: true,
          selectable: false,
          evented: true,
          data: { id: makeObjectId(), type: "label", labelFor: data.id },
        }) as AnyObj;
        canvas.add(label);
      }
      canvas.setActiveObject?.(label);
      label.enterEditing?.();
      label.selectAll?.();
      markDirty();
      canvas.renderAll();
    }
  });

  on("text:changed", () => markDirty());
  on("editing:exited", () => {
    // H-170: the pre-edit snapshot is taken when editing starts (text tool /
    // mouse:dblclick); pushing here would store the already-edited state.
    markDirty();
  });

  on("object:moving", (opt: { target?: AnyObj }) => {
    const moved = opt.target;
    if (!moved) return;
    // Snap node position to the grid while dragging.
    if (live.snap.current && typeof moved.left === "number" && typeof moved.top === "number") {
      const movedData = moved.data as { type?: string } | undefined;
      if (
        movedData?.type === "rect" ||
        movedData?.type === "ellipse" ||
        movedData?.type === "text"
      ) {
        moved.set({
          left: Math.round(moved.left / SNAP_GRID) * SNAP_GRID,
          top: Math.round(moved.top / SNAP_GRID) * SNAP_GRID,
        });
      }
    }
    syncAttachments(moved);
    canvas.renderAll();
  });

  on("object:scaling", (opt: { target?: AnyObj }) => {
    if (!opt.target) return;
    syncAttachments(opt.target);
    canvas.renderAll();
  });

  /** Ctrl/Cmd+Scroll zooms around the cursor; plain scroll pans. */
  on("mouse:wheel", (opt: { e: WheelEvent }) => {
    const evt = opt.e;
    if (!evt) return;
    evt.preventDefault?.();
    evt.stopPropagation?.();
    const vt = canvas.viewportTransform as number[] | undefined;
    if (!vt) return;

    if (evt.ctrlKey || evt.metaKey) {
      const factor = Math.pow(0.999, evt.deltaY);
      const z = clampZoom((vt[0] || 1) * factor);
      zoomViewportAt(
        canvas,
        z,
        evt.offsetX ?? (canvas.width as number) / 2,
        evt.offsetY ?? (canvas.height as number) / 2
      );
      setZoom(z);
    } else {
      vt[4] -= evt.deltaX;
      vt[5] -= evt.deltaY;
      canvas.setViewportTransform?.(vt);
    }
    updateGrid(canvas);
    canvas.renderAll();
  });

  let unbound = false;
  return () => {
    if (unbound) return;
    unbound = true;
    for (const { event, handler } of bound) {
      canvas.off(event, handler);
    }
    bound.length = 0;
  };
}
