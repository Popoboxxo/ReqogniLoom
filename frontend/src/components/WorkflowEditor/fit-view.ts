/**
 * Issue #2111 — the canvas' fit computation.
 *
 * The workflow canvas has two distinct framing intents, and they must not share
 * one zoom floor:
 *
 *  - **readable** — the view a user lands on (mount, graph change). Interactive
 *    targets must stay at their full CSS size here, so the zoom never drops
 *    below {@link MIN_CANVAS_ZOOM} (WCAG 2.2 SC 2.5.8; see `layout.ts`).
 *  - **overview** — the explicit "fit to view" action (toolbar button,
 *    Ctrl/Cmd+Shift+F). The user asks for *all* states at once, so this one may
 *    zoom out below the readable floor, down to {@link FIT_MIN_ZOOM}.
 *
 * Before #2111 both used `fitView({ padding: 0.2 })` while the React Flow
 * instance pinned `minZoom` to the readable floor. For a tall graph that needs
 * e.g. zoom 0.44 the library correctly computed 0.44, then the instance floor
 * clamped it back to 1 — the viewport did not move at all, so the button looked
 * dead and 5 of 9 states stayed outside the canvas.
 */

import { getViewportForBounds, type Rect, type Viewport } from "@xyflow/react";
import { FIT_VIEW_PADDING } from "../../constants/xyflow";
import { MIN_CANVAS_ZOOM, NODE_HEIGHT, NODE_WIDTH } from "./layout";

/**
 * A padding value React Flow accepts: pixels as a number, or a string with a
 * unit (`%` is resolved against the viewport, `px` is absolute).
 */
export type FitPadding = number | `${number}%` | `${number}px`;

/** Padding React Flow reserves on each side of the graph, viewport-relative
 *  (see {@link FIT_VIEW_PADDING}): the v13 equivalent of the historical
 *  `fitView({ padding: 0.2 })` fraction. */
export const FIT_PADDING: FitPadding = FIT_VIEW_PADDING;

/**
 * Absolute zoom floor for an *explicit* overview fit.
 *
 * Chosen so the extended preset (9 states, ~480x1212 flow px) still frames in
 * the narrowest canvas the editor actually produces (a 768px tablet viewport
 * leaves ~248x704 device px for the canvas: 248/480 = 0.52, 704/1212 = 0.58,
 * so ~0.52 fits; 390px phones stack the layout and give the canvas the full
 * width). 0.2 is a safety net for pathological graphs, not the common case —
 * an ordinary fit lands well above it.
 */
export const FIT_MIN_ZOOM = 0.2;

/** Upper bound handed to the fit computation; matches the canvas `maxZoom`. */
export const FIT_MAX_ZOOM = 2;

/**
 * How the canvas is currently framed.
 *
 * Tracked so a container resize can re-apply the framing the user chose: the
 * readable landing view must not be silently replaced by an overview (which
 * would shrink every target), and an overview must not leave the graph
 * half-clipped after the canvas changed size.
 */
export type ViewMode = "readable" | "overview";

/** The zoom floor a given framing intent is allowed to use. */
export function fitMinZoomFor(mode: ViewMode): number {
  return mode === "overview" ? FIT_MIN_ZOOM : MIN_CANVAS_ZOOM;
}

/**
 * Tolerance for the zoom values React Flow reports from a live viewport: its
 * own `clamp`/tween maths leaves float residue (`0.9999999`), which must not
 * read as "below the floor".
 */
export const ZOOM_FLOOR_EPSILON = 1e-3;

/**
 * Issue #2111 (review) — should the "too small to read" notice be shown for a
 * *live* viewport zoom?
 *
 * The React Flow instance floor has to stay at {@link FIT_MIN_ZOOM}, otherwise
 * `setViewport` clamps the explicit overview fit back to the readable floor and
 * the "fit to view" button becomes a no-op again (that was the #2111 defect).
 * The readable floor is therefore no longer guaranteed by the instance; it is
 * guaranteed for the landing framing by {@link planFitViewport} and here, at
 * the gesture boundary: a user-initiated move that lands below
 * {@link MIN_CANVAS_ZOOM} is reported instead of being left silent.
 *
 * `programmatic` suppresses the notice for a move the canvas itself started —
 * the overview fit deliberately goes below the readable floor, so warning about
 * it would be wrong.
 */
export function shouldShowZoomFloorNotice(zoom: number, programmatic: boolean): boolean {
  return !programmatic && zoom < MIN_CANVAS_ZOOM - ZOOM_FLOOR_EPSILON;
}

/** The subset of React Flow's `FitViewOptions` this canvas uses. */
export interface CanvasFitViewOptions {
  padding: FitPadding;
  duration: number;
  minZoom: number;
  maxZoom: number;
}

/** The `fitView` options for a framing intent (fallback path, see the canvas). */
export function fitViewOptionsFor(mode: ViewMode, duration = 300): CanvasFitViewOptions {
  return {
    padding: FIT_PADDING,
    duration,
    minZoom: fitMinZoomFor(mode),
    maxZoom: FIT_MAX_ZOOM,
  };
}

export interface FitPlan extends Viewport {
  /** The zoom the bounds need to fit exactly; `0` for empty bounds. */
  requiredZoom: number;
  /**
   * True when the planned zoom is small enough for the bounds to be fully
   * visible. False when a floor clamped it up (the graph is bigger than the
   * canvas even at that floor) — which is what the canvas reports to the user.
   * A clamp by `maxZoom` is *not* a failure: the graph is then simply smaller
   * than the viewport.
   */
  fits: boolean;
}

/**
 * Zoom at which `bounds` exactly fills the viewport at `padding`, ignoring any
 * clamp. Returned by {@link planFitViewport} so callers (and tests) can compare
 * the framing an intent achieves against the framing the graph needs.
 */
export function requiredZoom(
  bounds: Rect,
  width: number,
  height: number,
  padding: FitPadding = FIT_PADDING
): number {
  if (bounds.width <= 0 || bounds.height <= 0 || width <= 0 || height <= 0) {
    return 0;
  }
  // `getViewportForBounds` is the single source of truth for React Flow's
  // padding maths (`parsePaddings`); asking it with an unclamped range yields
  // exactly the "fit everything" zoom, so no second implementation of the
  // padding formula can drift from the library's.
  return getViewportForBounds(bounds, width, height, 0, Number.MAX_SAFE_INTEGER, padding).zoom;
}

/**
 * Bounding box of the rendered state nodes, in flow coordinates.
 *
 * Deliberately derived from the positions the canvas actually renders (the
 * persisted layout included) plus the nominal node box — see
 * {@link NODE_WIDTH}. React Flow's `getNodesBounds` cannot be used here: the
 * objects returned by `getNodes()` carry `measured: null` in this version, so
 * the library would compute a bounds from zero-size boxes and under-report both
 * dimensions by one node box (measured on the seeded workflow: 430x656 instead
 * of 590x719 flow px — which is exactly why the previous fit left nodes
 * outside the canvas).
 */
export function boundsOfNodes(
  nodes: readonly { position: { x: number; y: number } }[],
  nodeWidth: number = NODE_WIDTH,
  nodeHeight: number = NODE_HEIGHT
): Rect {
  if (nodes.length === 0) return { x: 0, y: 0, width: 0, height: 0 };
  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const node of nodes) {
    minX = Math.min(minX, node.position.x);
    minY = Math.min(minY, node.position.y);
    maxX = Math.max(maxX, node.position.x + nodeWidth);
    maxY = Math.max(maxY, node.position.y + nodeHeight);
  }
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

export interface FitPlanOptions {
  padding?: FitPadding;
  minZoom?: number;
  maxZoom?: number;
}

/**
 * Compute the viewport that frames `bounds` inside a `width`x`height` viewport.
 *
 * Pure and jsdom-testable: the returned `{ x, y, zoom }` is fed straight into
 * React Flow's `setViewport`, so the numbers asserted in the unit tests are the
 * numbers the browser applies.
 */
export function planFitViewport(
  bounds: Rect,
  width: number,
  height: number,
  options: FitPlanOptions = {}
): FitPlan {
  const { padding = FIT_PADDING, minZoom = 0, maxZoom = FIT_MAX_ZOOM } = options;
  const needed = requiredZoom(bounds, width, height, padding);
  if (needed === 0) {
    return { x: 0, y: 0, zoom: 1, requiredZoom: 0, fits: true };
  }
  const viewport = getViewportForBounds(bounds, width, height, minZoom, maxZoom, padding);
  // Tolerance covers float rounding in `getViewportForBounds` (it floors the
  // padding to whole pixels). A zoom *above* the required one clips the graph,
  // so the comparison is `<=`: clamping by `minZoom`/`maxZoom` in either
  // direction is visible in the result.
  return {
    ...viewport,
    requiredZoom: needed,
    fits: viewport.zoom <= needed + 1e-6,
  };
}
