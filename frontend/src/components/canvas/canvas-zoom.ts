/**
 * ARCH-L1-001 ReactFrontend — CanvasEditor zoom helpers.
 *
 * leaf_id: COMP-RF-005 (CanvasEditor)
 * req_id:  REQ-L2-DS-006, REQ-050 (pure-helper extraction)
 *
 * Extracted verbatim from CanvasEditor's former `applyZoom`, `handleZoomFit`
 * and the trailing `clampZoom` helper. Pure functions on the Canvas instance:
 * they mutate the viewport, paint, and return the zoom that the caller must
 * publish into React state. Grid sync is injected so the DOM wrapper stays the
 * component's responsibility.
 */

import { boundingRect, zoomViewportAt } from "./canvas-geometry";

export const MIN_ZOOM = 0.25;
export const MAX_ZOOM = 4;

/** Minimum object bounding-box padding used when fitting content (px). */
const FIT_PADDING = 48;

export interface ZoomCanvasLike {
  width?: number;
  height?: number;
  viewportTransform?: unknown;
  getObjects: () => Array<Record<string, unknown>>;
  setViewportTransform?: (viewportTransform: number[]) => unknown;
  renderAll: () => unknown;
}

/** Clamp a requested zoom factor to the editor's supported range. */
export function clampZoom(z: number): number {
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));
}

/**
 * Apply a clamped zoom around a screen-space center point and repaint.
 *
 * `centerX`/`centerY` are required but nullable so they keep their position
 * before `updateGrid`; the caller passes `undefined` to centre on the canvas.
 *
 * @returns the applied zoom, or `null` when the canvas is not ready (the caller
 *          then leaves the published zoom untouched).
 */
export function applyZoomTo<C extends ZoomCanvasLike>(
  canvas: C,
  nextZoom: number,
  centerX: number | undefined,
  centerY: number | undefined,
  updateGrid: (canvas: C) => void
): number | null {
  if (!canvas || !Array.isArray(canvas.viewportTransform)) return null;
  const z = clampZoom(nextZoom);
  const cx = centerX ?? (canvas.width as number) / 2;
  const cy = centerY ?? (canvas.height as number) / 2;
  zoomViewportAt(canvas, z, cx, cy);
  updateGrid(canvas);
  canvas.renderAll();
  return z;
}

/**
 * Fit all content into the viewport with padding; reset to 100% when empty.
 *
 * @returns the applied zoom, or `null` when the canvas is not ready.
 */
export function fitToContent<C extends ZoomCanvasLike>(
  canvas: C,
  updateGrid: (canvas: C) => void
): number | null {
  if (!canvas || !Array.isArray(canvas.viewportTransform)) return null;

  const objects = canvas.getObjects().filter(
    (o) => (o.data as { type?: string } | undefined)?.type !== "connectorPreview"
  );
  const cw = (canvas.width as number) || 800;
  const ch = (canvas.height as number) || 600;

  if (objects.length === 0) {
    canvas.setViewportTransform?.([1, 0, 0, 1, 0, 0]);
    updateGrid(canvas);
    canvas.renderAll();
    return 1;
  }

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const obj of objects) {
    const br = boundingRect(obj);
    minX = Math.min(minX, br.left);
    minY = Math.min(minY, br.top);
    maxX = Math.max(maxX, br.left + br.width);
    maxY = Math.max(maxY, br.top + br.height);
  }
  const bw = Math.max(maxX - minX, 1);
  const bh = Math.max(maxY - minY, 1);
  const z = clampZoom(
    Math.min((cw - FIT_PADDING * 2) / bw, (ch - FIT_PADDING * 2) / bh, 1.5)
  );
  const vt = [z, 0, 0, z, cw / 2 - (minX + bw / 2) * z, ch / 2 - (minY + bh / 2) * z];
  canvas.setViewportTransform?.(vt);
  updateGrid(canvas);
  canvas.renderAll();
  return z;
}
