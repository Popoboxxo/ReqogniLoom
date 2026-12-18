/**
 * Issue #2111 — the workflow canvas' fit computation.
 *
 * Reported symptom (beta.8, extended preset, 9 states): pressing "An Ansicht
 * anpassen" left the transform matrix unchanged (`matrix(1,0,0,1,102.5,-266)`
 * before AND after) and 5 of 9 states outside the canvas.
 *
 * Cause: the canvas called `fitView({ padding: 0.2 })` while the React Flow
 * instance pinned `minZoom` to the readable floor (1, WCAG 2.2 SC 2.5.8). The
 * library computed the correct zoom (≈0.46 for this graph) and then the floor
 * clamped it back to 1 — a no-op on a viewport that is smaller than the graph.
 *
 * These tests pin the fix at its two halves:
 *   1. the *math*: an overview plan frames the whole graph in the canvas sizes
 *      the editor actually produces (1440, 768, 390 viewport width);
 *   2. the *wiring*: the canvas computes its viewport from that plan, and the
 *      landing view still honours the readable floor.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { WorkflowState, WorkflowTransition } from "../api/workflows";
import {
  FIT_MAX_ZOOM,
  FIT_MIN_ZOOM,
  FIT_PADDING,
  boundsOfNodes,
  fitMinZoomFor,
  fitViewOptionsFor,
  planFitViewport,
  requiredZoom,
} from "../components/WorkflowEditor/fit-view";
import {
  MIN_CANVAS_ZOOM,
  NODE_HEIGHT,
  NODE_WIDTH,
  layoutWorkflow,
} from "../components/WorkflowEditor/layout";
import { FIT_VIEW_PADDING_PERCENT } from "../constants/xyflow";

const SRC = join(__dirname, "..");

/** Padding React Flow reserves on ONE side, in px: a `%` string resolves
 *  against the viewport axis (v13 semantics). */
function padPx(viewport: number): number {
  return Math.floor((viewport * FIT_VIEW_PADDING_PERCENT) / 100);
}

// ---------------------------------------------------------------------------
// Fixtures — the seeded extended Requirement workflow (the issue's graph).
// ---------------------------------------------------------------------------

const EXTENDED_STATES = [
  "draft",
  "proposed",
  "in_review",
  "approved",
  "implemented",
  "verified",
  "released",
  "deprecated",
  "rejected",
];
const EXTENDED_PAIRS: ReadonlyArray<readonly [string, string]> = [
  ["draft", "in_review"],
  ["in_review", "approved"],
  ["approved", "deprecated"],
  ["in_review", "draft"],
  ["approved", "implemented"],
  ["implemented", "verified"],
  ["verified", "released"],
  ["approved", "released"],
  ["released", "deprecated"],
  ["verified", "deprecated"],
  ["proposed", "draft"],
  ["proposed", "rejected"],
];

function extendedGraph(): { nodes: ReturnType<typeof layoutWorkflow>["nodes"] } {
  const outgoing: Record<string, number> = {};
  const incoming: Record<string, number> = {};
  for (const [, to] of EXTENDED_PAIRS) incoming[to] = (incoming[to] ?? 0) + 1;
  for (const [from] of EXTENDED_PAIRS) outgoing[from] = (outgoing[from] ?? 0) + 1;
  const states: WorkflowState[] = EXTENDED_STATES.map((name, index) => ({
    id: name,
    name,
    type: index === 0 ? "initial" : "active",
    outgoingCount: outgoing[name] ?? 0,
    incomingCount: incoming[name] ?? 0,
    isInitial: index === 0,
  }));
  const transitions: WorkflowTransition[] = EXTENDED_PAIRS.map(([from, to]) => ({
    id: `${from}__${to}`,
    name: `${from} -> ${to}`,
    from_state: from,
    to_state: to,
    change_reason_required: false,
    signature_gate: false,
  }));
  return layoutWorkflow(states, transitions);
}

/**
 * Canvas sizes measured on the running editor (device px, `#2111` audit):
 *  - 1440x900 viewport → global-defaults editor canvas 652x667
 *  - 768x900 viewport → 200x617 (entity panel + inspector still side by side)
 *  - 390x844 viewport → 342x320 (stacked layout, canvas has the remainder)
 */
const CANVASES: ReadonlyArray<readonly [string, number, number]> = [
  ["1440x900", 652, 667],
  ["768x900", 200, 617],
  ["390x844", 342, 320],
];

// ---------------------------------------------------------------------------
// 1. Overview fit frames the whole graph.
// ---------------------------------------------------------------------------

describe("workflow canvas fit — overview frames every state (#2111)", () => {
  const bounds = boundsOfNodes(extendedGraph().nodes);

  it("measures the graph in flow px including the node box", () => {
    // React Flow's own `getNodesBounds` under-reported this graph by one node
    // box (430x656 instead of the real 480x1212) because the objects returned
    // by `getNodes()` carry `measured: null`; that is why the old fit left
    // nodes outside. `boundsOfNodes` derives the box from the nominal size.
    expect(bounds.width).toBeGreaterThan(400);
    expect(bounds.height).toBeGreaterThan(1200);
  });

  it.each(CANVASES)("frames 9 states with padding in a %s canvas", (_label, width, height) => {
    const plan = planFitViewport(bounds, width, height, {
      padding: FIT_PADDING,
      minZoom: fitMinZoomFor("overview"),
    });
    expect(plan.fits).toBe(true);
    expect(plan.zoom).toBeLessThan(MIN_CANVAS_ZOOM);
    expect(plan.zoom).toBeGreaterThanOrEqual(FIT_MIN_ZOOM);
    // The real assertion: after applying the plan, no node escapes the
    // canvas — this is the geometric equivalent of the reported
    // "5 of 9 states outside".
    expect(bounds.width * plan.zoom).toBeLessThanOrEqual(width);
    expect(bounds.height * plan.zoom).toBeLessThanOrEqual(height);
    // …and it is a padded frame, not a tight one: the framed graph never
    // crosses the padded edge on either axis (v13 resolves the padding to px
    // per side, so the limit is the viewport minus two side paddings).
    expect(bounds.width * plan.zoom).toBeLessThanOrEqual(width - 2 * padPx(width) + 1e-6);
    expect(bounds.height * plan.zoom).toBeLessThanOrEqual(height - 2 * padPx(height) + 1e-6);
    // The padding is actually reserved, not zero.
    expect(padPx(width)).toBeGreaterThan(0);
    expect(padPx(height)).toBeGreaterThan(0);
  });

  it("is centred on the graph, not pinned to the top-left corner", () => {
    const [width, height] = [652, 667];
    const plan = planFitViewport(bounds, width, height);
    const centreX = plan.x + (bounds.x + bounds.width / 2) * plan.zoom;
    const centreY = plan.y + (bounds.y + bounds.height / 2) * plan.zoom;
    expect(centreX).toBeCloseTo(width / 2, 0);
    expect(centreY).toBeCloseTo(height / 2, 0);
  });

  it("never zooms past the canvas' own maxZoom for a tiny graph", () => {
    const tiny = boundsOfNodes([{ position: { x: 0, y: 0 } }]);
    const plan = planFitViewport(tiny, 1920, 1200, { maxZoom: FIT_MAX_ZOOM });
    expect(plan.zoom).toBeLessThanOrEqual(FIT_MAX_ZOOM);
    expect(plan.fits).toBe(true);
  });
});

// ---------------------------------------------------------------------------
// 2. The two framing intents keep separate zoom floors.
// ---------------------------------------------------------------------------

describe("workflow canvas fit — readable landing vs overview (#2111)", () => {
  const bounds = boundsOfNodes(extendedGraph().nodes);

  it("keeps the landing framing at the WCAG target-size floor", () => {
    // MIN_CANVAS_ZOOM (1) is what keeps a 24px CSS target >= 24 rendered px
    // (axe `target-size`, see layout.ts). The landing view must not go below.
    expect(fitMinZoomFor("readable")).toBe(MIN_CANVAS_ZOOM);
    const landing = planFitViewport(bounds, 200, 617, {
      padding: FIT_PADDING,
      minZoom: fitMinZoomFor("readable"),
    });
    expect(landing.zoom).toBe(MIN_CANVAS_ZOOM);
    // Documented trade-off: at the readable floor this graph does NOT fit in a
    // 617px-tall canvas — the overview is one click away, and the initial view
    // stays usable instead of shrinking every target to ~11px.
    expect(landing.fits).toBe(false);
  });

  it("allows the overview to go below the readable floor, but not below its own", () => {
    expect(FIT_MIN_ZOOM).toBeLessThan(MIN_CANVAS_ZOOM);
    expect(fitMinZoomFor("overview")).toBe(FIT_MIN_ZOOM);
    // A pathological canvas is still clamped, and the plan says so — that is
    // what drives the "cannot frame" notice instead of a dead-looking button.
    const cramped = planFitViewport(bounds, 60, 60, {
      minZoom: fitMinZoomFor("overview"),
    });
    expect(cramped.zoom).toBe(FIT_MIN_ZOOM);
    expect(cramped.fits).toBe(false);
  });

  it("exposes the floor per intent to `fitView` for the fallback path", () => {
    expect(fitViewOptionsFor("readable", 0)).toEqual({
      padding: FIT_PADDING,
      duration: 0,
      minZoom: MIN_CANVAS_ZOOM,
      maxZoom: FIT_MAX_ZOOM,
    });
    expect(fitViewOptionsFor("overview", 250).minZoom).toBe(FIT_MIN_ZOOM);
  });
});

// ---------------------------------------------------------------------------
// 3. Bounds helper.
// ---------------------------------------------------------------------------

describe("boundsOfNodes", () => {
  it("includes each node's full box", () => {
    const bounds = boundsOfNodes([{ position: { x: 0, y: 0 } }, { position: { x: 300, y: 200 } }]);
    expect(bounds).toEqual({
      x: 0,
      y: 0,
      width: 300 + NODE_WIDTH,
      height: 200 + NODE_HEIGHT,
    });
  });

  it("returns an empty rect for no nodes (no NaN, no infinite zoom)", () => {
    expect(boundsOfNodes([])).toEqual({ x: 0, y: 0, width: 0, height: 0 });
    expect(requiredZoom(boundsOfNodes([]), 700, 600)).toBe(0);
    expect(planFitViewport(boundsOfNodes([]), 700, 600)).toEqual({
      x: 0,
      y: 0,
      zoom: 1,
      requiredZoom: 0,
      fits: true,
    });
  });
});

// ---------------------------------------------------------------------------
// 4. Wiring — the canvas must use the plan, and must re-fit on resize.
// ---------------------------------------------------------------------------

describe("WorkflowCanvas fit wiring (#2111)", () => {
  const canvasSrc = readFileSync(
    join(SRC, "components/WorkflowEditor/WorkflowCanvas.tsx"),
    "utf-8"
  );
  const toolbarSrc = readFileSync(
    join(SRC, "components/WorkflowEditor/CanvasToolbar.tsx"),
    "utf-8"
  );

  it("computes the viewport from the plan instead of a bare `fitView`", () => {
    expect(canvasSrc).toContain("planFitViewport(");
    expect(canvasSrc).toContain("boundsOfNodes(nodesRef.current)");
    expect(canvasSrc).toContain("setViewport(");
  });

  it("uses the overview floor for the explicit fit action", () => {
    expect(canvasSrc).toContain('applyFit("overview"');
    expect(canvasSrc).toContain('applyFit("readable"');
  });

  it("re-fits when the canvas container resizes", () => {
    expect(canvasSrc).toContain("new ResizeObserver");
    expect(canvasSrc).toContain("viewModeRef.current");
  });

  it("no longer hard-codes the no-op fit options on the toolbar", () => {
    // The old handler was `fitView({ padding: 0.2, duration: 300 })` and was
    // clamped by the instance floor; the toolbar now delegates to the canvas.
    expect(toolbarSrc).not.toContain("fitView({");
    expect(toolbarSrc).toContain("onFit");
  });
});
