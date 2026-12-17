/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor (COMP-RF-005 Canvas).
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id: REQ-L1-056 (Free-Hand Canvas), REQ-L2-DS-006 (CanvasEditor)
 *
 * Architecture-modelling canvas editor built on Fabric.js v6.
 * Features:
 * - Select/move tool (default), pen, eraser
 * - Shape tools: rounded rectangle, ellipse, text (styled nodes with shadow)
 * - Drag-to-connect trace tool: press on a source node, drag a live preview,
 *   release on the target node (REQ-L2-CV-004); edge-clipped arrow connectors
 * - Node labels: double-click a shape to add/edit a centered label
 * - Dot-grid background with snap-to-grid (toggleable)
 * - Zoom (Ctrl+Scroll, toolbar buttons, fit-to-content) and pan (Alt/middle drag)
 * - Stroke + fill color, stroke width, solid/dashed connector style
 * - Undo/Redo (Ctrl+Z / Ctrl+Y), Delete with connector/label cascade
 * - Auto-Save 5s via PUT /canvas-strokes/ when dirty
 *
 * Interfaces:
 *   IF-L1-058 (input): Push stroke data backend
 *   IF-L1-060 (output): Receive stroke data + SVG backend
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import type { CanvasStroke, CanvasTool, FabricCanvasJson } from "../../types";
import styles from "../../styles/components/CanvasEditor.module.css";
import { useCanvasToolSettings, type LineStyle } from "./use-canvas-tool-settings";
import { loadStrokesToCanvas } from "./canvas-geometry";
import { deleteCanvasObjects } from "./canvas-object-delete";
import { applyZoomTo, fitToContent } from "./canvas-zoom";
import {
  registerCanvasHandlers,
  type ConnectorDragState,
  type DrawingState,
  type HighlightState,
} from "./canvas-event-handlers";
import { useCanvasAutosave } from "./use-canvas-autosave";
import { useCanvasUndoRedo } from "./use-canvas-undo-redo";
import { CanvasStatusBar } from "./CanvasStatusBar";
import { CanvasToolbar } from "./CanvasToolbar";
import { DesktopOnlyHint } from "../shared/DesktopOnlyHint/DesktopOnlyHint";

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

/** Visual dot-grid spacing at zoom 1 (kept in sync with the CSS default). */
const VISUAL_GRID = 20;
// Theming phase 2, checkpoint 2: investigated migrating this (and the
// TOOLBAR_COLORS/FILL_COLORS palettes / CONTROL_STYLE below) onto
// var(--color-*) tokens, per the checkpoint's plan. NOT done — every one of
// these values is consumed by Fabric.js, which sets them as Canvas 2D
// `fillStyle`/`strokeStyle`. The Canvas 2D API does not resolve CSS custom
// properties (a `var(...)` string is simply an invalid color to
// `ctx.fillStyle`/`ctx.strokeStyle`, silently ignored), so replacing these
// with var() references would break the actual canvas rendering — not a pure
// refactor. TOOLBAR_COLORS/FILL_COLORS are also read by the DOM swatch buttons'
// inline background style (where var() would work fine on its own) and by the
// `<input type="color" value={color}>` picker (which requires a literal
// `#rrggbb` string per the HTML spec and rejects anything else, including
// var()) — a three-way consumer split where every value needs to stay a
// concrete hex string. Left as raw hex; see the checkpoint-2 report.
const HIGHLIGHT_COLOR = "#4f6ef7";

const TOOLBAR_COLORS = [
  "#1f2937", // slate (default stroke)
  "#e53e3e", // red
  "#38a169", // green
  "#4f6ef7", // blue (primary)
  "#d69e2e", // yellow
  "#805ad5", // purple
];

const FILL_COLORS = [
  "transparent",
  "#ffffff",
  "#eef2ff", // indigo tint
  "#ecfdf5", // green tint
  "#fff7ed", // orange tint
  "#fef2f2", // red tint
];

/** Selection handle styling applied to every user-created object. */
const CONTROL_STYLE = {
  cornerColor: "#ffffff",
  cornerStrokeColor: HIGHLIGHT_COLOR,
  borderColor: HIGHLIGHT_COLOR,
  cornerSize: 8,
  transparentCorners: false,
  borderScaleFactor: 1.5,
};

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

export interface CanvasEditorProps {
  diagramId: string;
  initialStrokes?: CanvasStroke[];
  /**
   * Pre-loaded Fabric.js serialization (REQ-L2-CV-005). When present and it
   * contains an `objects` array it takes precedence over `initialStrokes` and
   * is restored via canvas.loadFromJSON(). Falls back to stroke replay for the
   * legacy stroke-array format.
   */
  initialCanvasJson?: FabricCanvasJson;
  onAutoSave?: (strokes: CanvasStroke[]) => void;
}

// ---------------------------------------------------------------------------
// Internal types for Fabric.js (dynamically imported)
// ---------------------------------------------------------------------------

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type FabricCanvas = any;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyObj = Record<string, any>;

// ---------------------------------------------------------------------------
// CanvasEditor component
// ---------------------------------------------------------------------------

export function CanvasEditor({
  diagramId,
  initialStrokes,
  initialCanvasJson,
  onAutoSave,
}: CanvasEditorProps): JSX.Element {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const fabricRef = useRef<FabricCanvas>(null);
  const resizeObserverRef = useRef<ResizeObserver | null>(null);

  const {
    activeTool,
    setActiveTool,
    color,
    setColor,
    fillColor,
    setFillColor,
    lineStyle,
    setLineStyle,
    strokeWidth,
    setStrokeWidth,
    snapEnabled,
    setSnapEnabled,
  } = useCanvasToolSettings();
  const [zoom, setZoom] = useState(1);
  const [isInitialized, setIsInitialized] = useState(false);

  // Live-value refs so canvas event handlers (bound once at init) always read
  // the current tool/color/width without being re-bound on every change.
  const activeToolRef = useRef<CanvasTool>(activeTool);
  const colorRef = useRef(color);
  const fillRef = useRef(fillColor);
  const lineStyleRef = useRef<LineStyle>(lineStyle);
  const widthRef = useRef(strokeWidth);
  const snapRef = useRef(snapEnabled);
  // Transient interaction state (shape drag origin, live connector drag, pan).
  const drawingRef = useRef<DrawingState | null>(null);
  const connectorDragRef = useRef<ConnectorDragState | null>(null);
  const highlightRef = useRef<HighlightState | null>(null);
  const panRef = useRef<{ x: number; y: number } | null>(null);
  // Set while canvas.loadFromJSON() replays objects programmatically so that
  // add-driven snapshots (REQ-L2-CV-005) are suppressed during restores.
  const isLoadingRef = useRef(false);

  useEffect(() => {
    activeToolRef.current = activeTool;
  }, [activeTool]);
  useEffect(() => {
    colorRef.current = color;
  }, [color]);
  useEffect(() => {
    fillRef.current = fillColor;
  }, [fillColor]);
  useEffect(() => {
    lineStyleRef.current = lineStyle;
  }, [lineStyle]);
  useEffect(() => {
    widthRef.current = strokeWidth;
  }, [strokeWidth]);
  useEffect(() => {
    snapRef.current = snapEnabled;
  }, [snapEnabled]);

  // -----------------------------------------------------------------------
  // Grid background sync (dot grid follows viewport pan/zoom)
  // -----------------------------------------------------------------------

  const updateGridBackground = useCallback((canvas: FabricCanvas): void => {
    const wrapper = wrapperRef.current;
    if (!wrapper) return;
    const vt = (canvas.viewportTransform as number[] | undefined) ?? [1, 0, 0, 1, 0, 0];
    const size = VISUAL_GRID * (vt[0] || 1);
    wrapper.style.backgroundSize = `${size}px ${size}px`;
    wrapper.style.backgroundPosition = `${vt[4]}px ${vt[5]}px`;
  }, []);

  // -----------------------------------------------------------------------
  // Auto-Save (IF-L1-058)
  // -----------------------------------------------------------------------

  // Owns isDirty, saveStatus, the 2s status reset (FE-04), the 5s interval and
  // the beforeunload guard (FE-05). `markDirty` is stable, so the once-bound
  // Fabric handlers can capture it.
  const { isDirty, markDirty, saveStatus, performAutoSave } = useCanvasAutosave({
    canvasRef: fabricRef,
    diagramId,
    onAutoSave,
    queryClient,
    enabled: isInitialized,
  });

  // -----------------------------------------------------------------------
  // Undo / Redo
  // -----------------------------------------------------------------------

  // `push` keeps the empty-dependency identity the thirteen once-bound Fabric
  // handlers captured at init; `undo`/`redo` are ref/setter-only callbacks.
  const {
    push: pushUndoState,
    undo: handleUndo,
    redo: handleRedo,
    canUndo,
    canRedo,
  } = useCanvasUndoRedo({ canvasRef: fabricRef, markDirty });

  // -----------------------------------------------------------------------
  // Zoom controls
  // -----------------------------------------------------------------------

  const applyZoom = useCallback(
    (nextZoom: number, centerX?: number, centerY?: number): void => {
      const canvas = fabricRef.current;
      if (!canvas) return;
      const z = applyZoomTo(canvas, nextZoom, centerX, centerY, updateGridBackground);
      if (z !== null) setZoom(z);
    },
    [updateGridBackground]
  );

  const handleZoomIn = useCallback((): void => applyZoom(zoom * 1.25), [applyZoom, zoom]);
  const handleZoomOut = useCallback((): void => applyZoom(zoom / 1.25), [applyZoom, zoom]);

  /** Fit all content into the viewport with padding; reset to 100% when empty. */
  const handleZoomFit = useCallback((): void => {
    const canvas = fabricRef.current;
    if (!canvas) return;
    const z = fitToContent(canvas, updateGridBackground);
    if (z !== null) setZoom(z);
  }, [updateGridBackground]);

  // -----------------------------------------------------------------------
  // Deletion (REQ-L2-CV-001..004)
  // -----------------------------------------------------------------------

  /**
   * Remove the current selection plus any connectors/arrowheads/labels anchored
   * to it (cascade lives in `canvas-object-delete.ts`), then mark the document
   * dirty.
   */
  const deleteActiveObjects = useCallback(
    (canvas: FabricCanvas): void => {
      if (deleteCanvasObjects(canvas, pushUndoState)) markDirty();
    },
    [pushUndoState, markDirty]
  );

  // -----------------------------------------------------------------------
  // Fabric.js initialization
  // -----------------------------------------------------------------------

  useEffect(() => {
    let cancelled = false;
    // Captured from initCanvas so the effect cleanup can unbind exactly the
    // handlers that were registered (and only those).
    let unbindHandlers: (() => void) | null = null;

    async function initCanvas(): Promise<void> {
      if (!canvasRef.current || fabricRef.current) return;

      const fabric = await import("fabric");
      if (cancelled || !canvasRef.current) return;

      const parent = canvasRef.current.parentElement;
      const width = parent?.clientWidth ?? 800;
      const height = parent?.clientHeight ?? 600;

      const canvas = new fabric.Canvas(canvasRef.current, {
        width,
        height,
        // Transparent so the CSS dot grid on the wrapper shows through.
        backgroundColor: "",
        isDrawingMode: false,
        selection: true,
        preserveObjectStacking: true,
        selectionColor: "rgba(79, 110, 247, 0.08)",
        selectionBorderColor: HIGHLIGHT_COLOR,
        selectionLineWidth: 1,
      });

      // Configure drawing brush
      canvas.freeDrawingBrush = new fabric.PencilBrush(canvas);
      canvas.freeDrawingBrush.color = color;
      canvas.freeDrawingBrush.width = strokeWidth;

      // Node shadow — subtle elevation for shape nodes; optional for mocks.
      const nodeShadow = (): unknown =>
        typeof fabric.Shadow === "function"
          ? new fabric.Shadow({ color: "rgba(15, 23, 42, 0.12)", blur: 8, offsetX: 0, offsetY: 2 })
          : undefined;

      // All thirteen Fabric event handlers (REQ-L2-CV-001..005). Registered once
      // per canvas; the live-value refs above keep them valid without re-binding.
      unbindHandlers = registerCanvasHandlers({
        canvas,
        fabric,
        t,
        live: {
          tool: activeToolRef,
          color: colorRef,
          fill: fillRef,
          lineStyle: lineStyleRef,
          strokeWidth: widthRef,
          snap: snapRef,
          drawing: drawingRef,
          connectorDrag: connectorDragRef,
          highlight: highlightRef,
          pan: panRef,
        },
        style: {
          highlightColor: HIGHLIGHT_COLOR,
          controlStyle: CONTROL_STYLE,
          nodeShadow,
        },
        // H-170: the handlers pass a pre-captured snapshot (taken before the
        // mutation) when they have one; otherwise the current canvas is stored.
        pushUndo: (snapshot?: string) => pushUndoState(canvas, snapshot),
        markDirty,
        setZoom,
        setActiveTool,
        updateGrid: updateGridBackground,
      });

      fabricRef.current = canvas;
      updateGridBackground(canvas);

      // Restore prior canvas state (REQ-L2-CV-005). Full Fabric serialization
      // takes precedence over the legacy stroke-replay path.
      if (initialCanvasJson && Array.isArray(initialCanvasJson.objects)) {
        isLoadingRef.current = true;
        const result = canvas.loadFromJSON(initialCanvasJson, () => {
          canvas.renderAll();
        });
        Promise.resolve(result).then(() => {
          // Legacy saves carry an opaque white background — clear it so the
          // dot grid stays visible after a restore.
          canvas.backgroundColor = "";
          canvas.renderAll();
          isLoadingRef.current = false;
        });
      } else if (initialStrokes && initialStrokes.length > 0) {
        loadStrokesToCanvas(canvas, fabric, initialStrokes);
      }

      // Handle resize
      resizeObserverRef.current = new ResizeObserver(() => {
        if (!fabricRef.current || !parent) return;
        fabricRef.current.setDimensions({
          width: parent.clientWidth,
          height: parent.clientHeight,
        });
        fabricRef.current.renderAll();
      });
      if (parent) resizeObserverRef.current.observe(parent);

      setIsInitialized(true);
    }

    void initCanvas();

    return () => {
      cancelled = true;
      // Unbind before dispose so the handlers are removed from the live canvas;
      // the returned unbind is idempotent and removes each pair exactly once.
      unbindHandlers?.();
      unbindHandlers = null;
      resizeObserverRef.current?.disconnect();
      resizeObserverRef.current = null;
      fabricRef.current?.dispose();
      fabricRef.current = null;
    };
    // Canvas construction must run once per diagram: this effect disposes and
    // rebuilds the entire Fabric instance, so listing live editor values
    // (`color`, `strokeWidth`, `t`) would tear the canvas down on every picker
    // or language change. Live brush settings are re-applied by the
    // tool-switch effect below; `initialCanvasJson`/`initialStrokes` are
    // mount-time restore inputs by contract; `pushUndoState`, `markDirty`,
    // `setZoom`, `setActiveTool` and `updateGridBackground` are helpers invoked
    // only from the canvas listeners registered here (`setZoom`/`setActiveTool`
    // are stable state setters, the rest have a stable identity, so the captured
    // instance is never stale).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [diagramId]);

  // -----------------------------------------------------------------------
  // Tool switching
  // -----------------------------------------------------------------------

  useEffect(() => {
    const canvas = fabricRef.current;
    if (!canvas) return;

    // Leaving the connector tool: restore selectability captured on entry.
    if (activeTool !== "connector") {
      for (const obj of (canvas.getObjects?.() ?? []) as AnyObj[]) {
        if (obj.__wasSelectable !== undefined) {
          obj.selectable = obj.__wasSelectable;
          delete obj.__wasSelectable;
        }
      }
    }

    switch (activeTool) {
      case "pen": {
        canvas.isDrawingMode = true;
        canvas.selection = false;
        canvas.defaultCursor = "crosshair";
        if (canvas.freeDrawingBrush) {
          canvas.freeDrawingBrush.color = color;
          canvas.freeDrawingBrush.width = strokeWidth;
          canvas.freeDrawingBrush.globalCompositeOperation = "source-over";
        }
        break;
      }
      case "select": {
        canvas.isDrawingMode = false;
        canvas.selection = true;
        canvas.defaultCursor = "default";
        break;
      }
      case "eraser": {
        canvas.isDrawingMode = true;
        canvas.selection = false;
        canvas.defaultCursor = "crosshair";
        if (canvas.freeDrawingBrush) {
          canvas.freeDrawingBrush.color = color;
          canvas.freeDrawingBrush.width = strokeWidth * 3;
          canvas.freeDrawingBrush.globalCompositeOperation = "destination-out";
        }
        break;
      }
      // Shape / text / connector tools (REQ-L2-CV-001..004): disable free-draw
      // so mouse events reach the custom handlers. Reset any pending state.
      case "rect":
      case "ellipse":
      case "text":
      case "connector": {
        canvas.isDrawingMode = false;
        canvas.selection = false;
        canvas.defaultCursor = "crosshair";
        drawingRef.current = null;
        if (activeTool === "connector") {
          // Nodes must stay evented (hit-testable as anchors) but not
          // draggable, otherwise pressing on the source starts a move
          // instead of a trace gesture.
          for (const obj of (canvas.getObjects?.() ?? []) as AnyObj[]) {
            const data = obj.data as { type?: string } | undefined;
            if (data?.type === "arrowHead" || data?.type === "connectorPreview") continue;
            if (obj.__wasSelectable === undefined) obj.__wasSelectable = obj.selectable;
            obj.selectable = false;
          }
          canvas.discardActiveObject?.();
        } else if (connectorDragRef.current) {
          canvas.remove?.(connectorDragRef.current.line);
          connectorDragRef.current = null;
        }
        break;
      }
    }
    canvas.renderAll?.();
  }, [activeTool, color, strokeWidth]);

  // -----------------------------------------------------------------------
  // Keyboard shortcuts
  // -----------------------------------------------------------------------

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent): void => {
      // Delete / Backspace removes the selection (REQ-L2-CV-001..004). Skipped
      // while a text box is in edit mode so keys reach the text input, and
      // skipped when the event actually originates from an unrelated
      // input/textarea/contentEditable element outside the canvas (same
      // target-check pattern as DiagramGraphEditor/GraphCanvas.tsx) so typing
      // elsewhere on the page doesn't delete the current canvas selection.
      if (e.key === "Delete" || e.key === "Backspace") {
        const target = e.target as HTMLElement | null;
        const tag = target?.tagName;
        const typing =
          tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || !!target?.isContentEditable;
        if (typing) return;
        const canvas = fabricRef.current;
        if (!canvas) return;
        const active = canvas.getActiveObject?.();
        if (active?.isEditing) return;
        if ((canvas.getActiveObjects?.() ?? []).length > 0) {
          e.preventDefault();
          deleteActiveObjects(canvas);
        }
        return;
      }

      // Escape cancels an in-flight trace gesture or shape drag.
      if (e.key === "Escape") {
        const canvas = fabricRef.current;
        if (!canvas) return;
        if (connectorDragRef.current) {
          canvas.remove?.(connectorDragRef.current.line);
          connectorDragRef.current = null;
          canvas.renderAll?.();
        }
        if (drawingRef.current) {
          canvas.remove?.(drawingRef.current.obj);
          drawingRef.current = null;
          canvas.renderAll?.();
        }
        return;
      }

      if (!e.ctrlKey && !e.metaKey) return;
      if (e.key === "z" && !e.shiftKey) {
        e.preventDefault();
        handleUndo();
      } else if (e.key === "y" || (e.key === "z" && e.shiftKey)) {
        e.preventDefault();
        handleRedo();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [handleUndo, handleRedo, deleteActiveObjects]);

  // -----------------------------------------------------------------------
  // Render
  // -----------------------------------------------------------------------

  return (
    <div className={styles.container} data-testid="canvas-editor">
      <DesktopOnlyHint feature="Canvas" /> {/* Toolbar */}
      <CanvasToolbar
        activeTool={activeTool}
        setActiveTool={setActiveTool}
        strokeColors={TOOLBAR_COLORS}
        color={color}
        setColor={setColor}
        fillColors={FILL_COLORS}
        fillColor={fillColor}
        setFillColor={setFillColor}
        lineStyle={lineStyle}
        setLineStyle={setLineStyle}
        strokeWidth={strokeWidth}
        setStrokeWidth={setStrokeWidth}
        snapEnabled={snapEnabled}
        setSnapEnabled={setSnapEnabled}
        zoom={zoom}
        onZoomIn={handleZoomIn}
        onZoomOut={handleZoomOut}
        onZoomFit={handleZoomFit}
        onUndo={handleUndo}
        onRedo={handleRedo}
        canUndo={canUndo}
        canRedo={canRedo}
        isDirty={isDirty}
        saveStatus={saveStatus}
        onSave={() => void performAutoSave()}
      />
      {/* Canvas area */}
      <div className={styles.canvasWrapper} ref={wrapperRef} data-testid="canvas-wrapper">
        <canvas ref={canvasRef} data-testid="canvas-element" />
        {!isInitialized && (
          <div className={styles.emptyState}>{t("canvas.loading", "Loading canvas...")}</div>
        )}
      </div>
      {/* Status bar */}
      <CanvasStatusBar activeTool={activeTool} isDirty={isDirty} saveStatus={saveStatus} />
    </div>
  );
}
