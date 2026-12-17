/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor undo/redo history.
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L2-DS-006, REQ-050 (state-hook extraction)
 *
 * Extracted verbatim from CanvasEditor's former `pushUndoState`, `handleUndo`
 * and `handleRedo`. The history lives in refs, so `push` keeps the empty
 * dependency list it had before the extraction and therefore keeps a stable
 * function identity for the lifetime of the editor.
 *
 * That stability is a hard requirement, not an optimisation: the thirteen Fabric
 * event handlers in `initCanvas` are bound once (effect deps `[diagramId]`) and
 * capture `push` at bind time, and the keyboard effect depends on
 * `deleteActiveObjects` -> `push`. All callbacks returned here must stay
 * referentially stable across renders — pass a stable `markDirty` too.
 */

import { useCallback, useRef, useState, type RefObject } from "react";
import { CANVAS_SNAPSHOT_PROPERTIES } from "./canvas-geometry";

/** Cap of the undo history; oldest snapshots are dropped first. */
export const MAX_UNDO_HISTORY = 50;

/** Minimal canvas surface undo/redo need. */
export interface UndoRedoCanvas {
  /**
   * Serialize the canvas. The custom `data` metadata (element ids, connector
   * anchors) only survives when it is passed as `propertiesToInclude`
   * (H-122/H-171) — see CANVAS_SNAPSHOT_PROPERTIES.
   */
  toJSON: (propertiesToInclude?: string[]) => unknown;
  loadFromJSON: (json: object) => Promise<unknown>;
  backgroundColor?: unknown;
  renderAll: () => unknown;
}

export interface UseCanvasUndoRedoOptions<C extends UndoRedoCanvas> {
  /** Live Fabric canvas ref (stable object; the instance is read per call). */
  canvasRef: RefObject<C | null>;
  /** Stable callback marking the document dirty after an undo/redo restore. */
  markDirty: () => void;
}

export interface CanvasUndoRedo {
  /**
   * Snapshot the canvas onto the undo stack and clear the redo stack.
   * A pre-captured `snapshot` (taken before an interaction started, e.g. on
   * `before:transform`) is stored as-is instead of serializing the current,
   * already-mutated canvas.
   */
  push: (canvas: UndoRedoCanvas, snapshot?: string) => void;
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;
}

export function useCanvasUndoRedo<C extends UndoRedoCanvas>({
  canvasRef,
  markDirty,
}: UseCanvasUndoRedoOptions<C>): CanvasUndoRedo {
  const undoStackRef = useRef<string[]>([]);
  const redoStackRef = useRef<string[]>([]);
  const [canUndo, setCanUndo] = useState(false);
  const [canRedo, setCanRedo] = useState(false);

  // Empty deps: only refs, the module constant and stable state setters are
  // closed over. Do not add render-scoped values (see the module docstring).
  const push = useCallback((canvas: UndoRedoCanvas, snapshot?: string): void => {
    // H-122/H-171: include the custom `data` metadata (element ids, connector
    // anchors) or a restored snapshot silently loses them.
    const json = snapshot ?? JSON.stringify(canvas.toJSON(CANVAS_SNAPSHOT_PROPERTIES));
    undoStackRef.current.push(json);
    if (undoStackRef.current.length > MAX_UNDO_HISTORY) {
      undoStackRef.current.shift();
    }
    redoStackRef.current = [];
    setCanUndo(true);
    setCanRedo(false);
  }, []);

  const undo = useCallback((): void => {
    const canvas = canvasRef.current;
    if (!canvas || undoStackRef.current.length === 0) return;

    redoStackRef.current.push(JSON.stringify(canvas.toJSON(CANVAS_SNAPSHOT_PROPERTIES)));

    const prevState = undoStackRef.current.pop();
    if (prevState) {
      canvas.loadFromJSON(JSON.parse(prevState)).then(() => {
        canvas.backgroundColor = "";
        canvas.renderAll();
      });
    }
    setCanUndo(undoStackRef.current.length > 0);
    setCanRedo(true);
    markDirty();
  }, [canvasRef, markDirty]);

  const redo = useCallback((): void => {
    const canvas = canvasRef.current;
    if (!canvas || redoStackRef.current.length === 0) return;

    undoStackRef.current.push(JSON.stringify(canvas.toJSON(CANVAS_SNAPSHOT_PROPERTIES)));

    const nextState = redoStackRef.current.pop();
    if (nextState) {
      canvas.loadFromJSON(JSON.parse(nextState)).then(() => {
        canvas.backgroundColor = "";
        canvas.renderAll();
      });
    }
    setCanUndo(true);
    setCanRedo(redoStackRef.current.length > 0);
    markDirty();
  }, [canvasRef, markDirty]);

  return { push, undo, redo, canUndo, canRedo };
}
