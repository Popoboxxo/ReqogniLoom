/**
 * REQ-176/REQ-177 — WorkflowCanvas: the React Flow viewport.
 *
 * Phase 1 rendered the graph read-only. Phase 2 (REQ-177) adds edit-mode
 * interactions when ``editMode`` is on: drag-from-handle to create a transition
 * (onConnect → Add Transition dialog), double-click a node to rename inline,
 * double-click empty canvas to add a state at the cursor, Delete/Backspace to
 * remove the selection (with confirmation, handled by the page), and node drag
 * with client-side position persistence. Read-only rendering is untouched when
 * ``editMode`` is false.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  Background,
  BackgroundVariant,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeMouseHandler,
  type EdgeTypes,
  type Node,
  type NodeMouseHandler,
  type NodeTypes,
  type Viewport,
} from "@xyflow/react";
import { AlertCircle, Pencil, Workflow } from "lucide-react";
import type { WorkflowEntityType, WorkflowGraph } from "../../api/workflows";
import {
  layoutWorkflow,
  resolveEdgeLabelOffsets,
} from "./layout";
import {
  FIT_MAX_ZOOM,
  FIT_PADDING,
  boundsOfNodes,
  fitMinZoomFor,
  fitViewOptionsFor,
  planFitViewport,
  shouldShowZoomFloorNotice,
  ZOOM_FLOOR_EPSILON,
  type ViewMode,
} from "./fit-view";
import type { StateFlowNode, TransitionFlowEdge } from "./layout";
import { StateNode } from "./StateNode";
import { TransitionEdge } from "./TransitionEdge";
import { CanvasToolbar } from "./CanvasToolbar";
import { loadPositions, savePositions, type PositionMap } from "./layout-store";
import type { Selection } from "./constants";
import styles from "./WorkflowEditor.module.css";

// Defined once at module scope — React Flow warns on unstable type maps.
const NODE_TYPES: NodeTypes = { stateNode: StateNode };
const EDGE_TYPES: EdgeTypes = { transition: TransitionEdge };

interface WorkflowCanvasProps {
  graph: WorkflowGraph | null;
  entityType: WorkflowEntityType;
  workspaceId: string | undefined;
  isLoading: boolean;
  error: Error | null;
  selection: Selection;
  onSelect: (selection: Selection) => void;
  onCopyMermaid: () => void;
  editMode: boolean;
  onConnectStates: (fromState: string, toState: string) => void;
  onRenameState: (oldName: string, newName: string) => void;
  onDeleteSelection: () => void;
  onAddStateRequest: () => void;
  onInitialize: () => void;
  initializing: boolean;
}

interface CanvasInnerProps extends WorkflowCanvasProps {
  graph: WorkflowGraph;
}

function CanvasInner({
  graph,
  entityType,
  workspaceId,
  selection,
  onSelect,
  onCopyMermaid,
  editMode,
  onConnectStates,
  onRenameState,
  onDeleteSelection,
  onAddStateRequest,
}: CanvasInnerProps): JSX.Element {
  const { t } = useTranslation();
  const { setViewport } = useReactFlow();
  const [gridVisible, setGridVisible] = useState(true);
  const [helpOpen, setHelpOpen] = useState(false);
  const [overviewClamped, setOverviewClamped] = useState(false);
  // Issue #2111 (review): the instance floor is FIT_MIN_ZOOM so that
  // `setViewport` can apply an explicit overview plan below MIN_CANVAS_ZOOM.
  // That means a wheel/pinch gesture can reach the same depth, so the readable
  // floor is enforced here at the gesture boundary instead.
  const [subFloorZoom, setSubFloorZoom] = useState(false);
  const helpPanelRef = useRef<HTMLDivElement | null>(null);
  const helpTriggerRef = useRef<HTMLElement | null>(null);
  // A programmatic fit (`setViewport`, possibly animated) emits the same
  // `onMove` events as a user gesture, and the overview intent is *allowed* to
  // land below the readable floor — so its own moves are suppressed. A deadline
  // is used rather than a boolean because the tween's move stream outlives the
  // call and an unflagged boolean would swallow the user's next gesture.
  const programmaticMoveUntilRef = useRef(0);
  // Zoom the canvas itself last applied. A pan (or any move) that does not
  // change it is still showing the frame the user asked for, so it is not a
  // gesture *zoom* and must not be reported.
  const appliedZoomRef = useRef<number | null>(null);

  // Issue #2111 — which framing the user is currently looking at. A container
  // resize re-applies *this* framing (see the ResizeObserver below) instead of
  // silently snapping back to the readable landing view: after stacking the
  // layout at a narrow viewport an overview would otherwise leave the graph
  // half-clipped again, which is the exact symptom the issue reports.
  const viewModeRef = useRef<ViewMode>("readable");
  const wrapRef = useRef<HTMLDivElement | null>(null);

  // WCAG 4.1.2 — move focus into the (non-modal) help panel when it opens and
  // restore it to the toggle button on close, so keyboard/screen-reader users
  // reach the disclosed content and Escape returns them where they started.
  useEffect(() => {
    if (helpOpen) {
      helpTriggerRef.current = document.activeElement as HTMLElement | null;
      helpPanelRef.current?.focus();
    } else {
      helpTriggerRef.current?.focus?.();
    }
  }, [helpOpen]);

  // Persisted, hand-arranged node positions (client-side; see layout-store).
  const [positions, setPositions] = useState<PositionMap>(() =>
    workspaceId ? loadPositions(workspaceId, entityType) : {}
  );
  useEffect(() => {
    setPositions(workspaceId ? loadPositions(workspaceId, entityType) : {});
  }, [workspaceId, entityType]);

  // Positioned base graph — recomputed only when the state machine changes.
  const base = useMemo(
    () => layoutWorkflow(graph.states, graph.transitions),
    [graph.states, graph.transitions]
  );

  // Apply selection + edit affordances + stored positions to each node.
  const nodes: StateFlowNode[] = useMemo(
    () =>
      base.nodes.map((n) => ({
        ...n,
        position: positions[n.id] ?? n.position,
        draggable: editMode,
        selected: selection.kind === "state" && selection.id === n.id,
        data: { ...n.data, editMode, onRename: onRenameState },
      })),
    [base.nodes, selection, positions, editMode, onRenameState]
  );

  // The fit reads the current positions without making every selection change
  // re-create `applyFit` (which would re-fit on each click).
  const nodesRef = useRef(nodes);
  nodesRef.current = nodes;

  const edges: TransitionFlowEdge[] = useMemo(() => {
    const selected = base.edges.map((e) => ({
      ...e,
      selected: selection.kind === "transition" && selection.id === e.id,
    }));
    // Run on the FINAL node positions (persisted layouts included) so every
    // label target keeps its 24px clearance from its neighbours and from the
    // state node boxes — axe's `target-size` spacing exception (layout.ts).
    const offsets = resolveEdgeLabelOffsets(selected, nodes);
    return selected.map((e) => ({
      ...e,
      data: { ...e.data!, labelOffset: offsets.get(e.id) ?? { x: 0, y: 0 } },
    }));
  }, [base.edges, selection, nodes]);

  // Issue #2111 — framing is computed here instead of delegating blindly to
  // `fitView`: the React Flow instance's own fit is clamped by the instance
  // `minZoom`, and on a tall graph the clamp made "fit to view" a no-op. The
  // two intents therefore carry their own zoom floor (fit-view.ts) and the
  // viewport is applied from an explicit plan, which keeps the numbers
  // unit-testable.
  const applyFit = useCallback(
    (mode: ViewMode, duration = 300): void => {
      viewModeRef.current = mode;
      // The framing the canvas itself applies is intentional, whatever its
      // zoom: never leave a "gesture zoomed too far" notice standing.
      setSubFloorZoom(false);
      const el = wrapRef.current;
      if (!el) return;
      const { width, height } = el.getBoundingClientRect();
      if (width <= 0 || height <= 0) return;
      const plan = planFitViewport(
        boundsOfNodes(nodesRef.current),
        width,
        height,
        { padding: FIT_PADDING, minZoom: fitMinZoomFor(mode) }
      );
      setOverviewClamped(mode === "overview" && !plan.fits);
      // Suppress the gesture notice for this fit's own move stream (the tween
      // keeps emitting `onMove` after the call returns).
      programmaticMoveUntilRef.current = Date.now() + duration + 150;
      appliedZoomRef.current = plan.zoom;
      void setViewport({ x: plan.x, y: plan.y, zoom: plan.zoom }, { duration });
    },
    [setViewport]
  );

  /**
   * Issue #2111 (review) — the readable floor for user gestures.
   *
   * `minZoom` on the instance is FIT_MIN_ZOOM (required for the explicit
   * overview fit), so wheel/pinch can zoom below MIN_CANVAS_ZOOM, where a 24px
   * CSS target renders at ~5px. Instead of silently accepting that, surface the
   * existing live-region notice while the live zoom is sub-floor — and clear it
   * again as soon as the zoom returns to the readable range.
   */
  const handleViewportMove = useCallback(
    (_event: MouseEvent | TouchEvent | null, viewport: Viewport): void => {
      const applied = appliedZoomRef.current;
      // `applied !== null && equal` = the frame the canvas applied itself (a
      // deliberate overview the user may now be panning); not a zoom gesture.
      const untouchedFit =
        applied !== null && Math.abs(viewport.zoom - applied) < ZOOM_FLOOR_EPSILON;
      setSubFloorZoom(
        shouldShowZoomFloorNotice(
          viewport.zoom,
          Date.now() < programmaticMoveUntilRef.current || untouchedFit
        )
      );
    },
    []
  );

  // Re-fit whenever the machine (node set) changes — at the readable floor, so
  // the landing view keeps every target >=24 rendered px (axe `target-size`).
  // Applied without animation: the ReactFlow `fitView` prop already framed the
  // first paint, so this only replaces it with the exact same (plan-based)
  // numbers — a 300ms tween here read as a visible nudge.
  useEffect(() => {
    const id = window.setTimeout(() => applyFit("readable", 0), 50);
    return () => window.clearTimeout(id);
  }, [base.nodes, applyFit]);

  // Issue #2111 — the canvas size is not stable: the inspector can be
  // collapsed, the window resized, and below 640px the layout stacks. Without
  // this the previous framing went stale and the graph was clipped or off
  // screen with no way back except pressing fit again.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let timer: number | null = null;
    let lastWidth = el.clientWidth;
    let lastHeight = el.clientHeight;
    const observer = new ResizeObserver(() => {
      const width = el.clientWidth;
      const height = el.clientHeight;
      if (width === lastWidth && height === lastHeight) return;
      lastWidth = width;
      lastHeight = height;
      if (timer !== null) window.clearTimeout(timer);
      // Debounced: a drag-resize fires continuously, and each fit animates.
      timer = window.setTimeout(() => {
        timer = null;
        applyFit(viewModeRef.current, 0);
      }, 120);
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [applyFit]);

  const handleFitToView = useCallback((): void => {
    applyFit("overview", 300);
  }, [applyFit]);

  const handleNodeClick = useCallback<NodeMouseHandler<Node>>(
    (_e, node) => onSelect({ kind: "state", id: node.id }),
    [onSelect]
  );

  const handleEdgeClick = useCallback<EdgeMouseHandler<Edge>>(
    (_e, edge) => onSelect({ kind: "transition", id: edge.id }),
    [onSelect]
  );

  const handlePaneClick = useCallback(() => {
    onSelect({ kind: "none" });
    setHelpOpen(false);
  }, [onSelect]);

  const handleConnect = useCallback(
    (c: Connection) => {
      if (c.source && c.target) onConnectStates(c.source, c.target);
    },
    [onConnectStates]
  );

  const handleNodeDragStop = useCallback(
    (_e: MouseEvent | TouchEvent, node: StateFlowNode) => {
      if (!workspaceId) return;
      setPositions((prev) => {
        const next = { ...prev, [node.id]: { x: node.position.x, y: node.position.y } };
        savePositions(workspaceId, entityType, next);
        return next;
      });
    },
    [workspaceId, entityType]
  );

  // Double-click on the empty pane → add state. Attached as a native listener
  // (not a JSX handler on the wrapper) so the container stays non-interactive.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    function onDblClick(e: MouseEvent): void {
      if (!editMode) return;
      const target = e.target as HTMLElement;
      // Only the empty pane triggers add-state; node double-clicks rename.
      if (target.classList.contains("react-flow__pane")) onAddStateRequest();
    }
    el.addEventListener("dblclick", onDblClick);
    return () => el.removeEventListener("dblclick", onDblClick);
  }, [editMode, onAddStateRequest]);

  // Keyboard shortcuts scoped to this page (design brief §9).
  useEffect(() => {
    function onKey(e: KeyboardEvent): void {
      const tag = (e.target as HTMLElement | null)?.tagName;
      const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      if (e.key === "Escape") {
        onSelect({ kind: "none" });
        setHelpOpen(false);
      } else if (
        editMode &&
        !typing &&
        (e.key === "Delete" || e.key === "Backspace") &&
        selection.kind !== "none"
      ) {
        e.preventDefault();
        onDeleteSelection();
      } else if (
        (e.ctrlKey || e.metaKey) &&
        e.shiftKey &&
        (e.key === "F" || e.key === "f")
      ) {
        e.preventDefault();
        applyFit("overview", 300);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [applyFit, onSelect, editMode, selection, onDeleteSelection]);

  const isEmpty = graph.states.length === 0;
  const fitNotice: "fit" | "zoom" | null = overviewClamped
    ? "fit"
    : subFloorZoom
      ? "zoom"
      : null;

  return (
    <div className={styles.canvasWrap} data-testid="workflow-canvas" ref={wrapRef}>
      <ReactFlow
        className={styles.flow}
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        onNodeClick={handleNodeClick}
        onEdgeClick={handleEdgeClick}
        onPaneClick={handlePaneClick}
        onConnect={handleConnect}
        onNodeDragStop={handleNodeDragStop}
        onMove={handleViewportMove}
        onMoveEnd={handleViewportMove}
        fitView
        // Issue #2111: the landing framing is the *readable* one — it must
        // never drop below MIN_CANVAS_ZOOM, because axe measures the initial
        // view and the 24px CSS floors on .edgeLabel/.stateNode are flow px
        // (see layout.ts). The explicit fit action uses the overview floor.
        fitViewOptions={fitViewOptionsFor("readable", 0)}
        // WCAG 2.2 SC 2.5.8: the 24px CSS floors on .edgeLabel/.stateNode are
        // flow pixels — React Flow's viewport scale(z) shrinks them on screen.
        // The landing view therefore stays at/above MIN_CANVAS_ZOOM; the
        // instance-wide floor allows the explicit overview fit below it
        // (issue #2111 — a floor equal to the landing zoom made "fit to
        // view" a no-op on tall graphs, because `setViewport` clamps to this
        // same value). Because the instance floor is now low, a gesture can
        // reach it too — `onMove`/`onMoveEnd` report that (handleViewportMove)
        // instead of letting the graph shrink silently.
        minZoom={fitMinZoomFor("overview")}
        maxZoom={FIT_MAX_ZOOM}
        nodesDraggable={editMode}
        nodesConnectable={editMode}
        elementsSelectable
        deleteKeyCode={null}
        zoomOnDoubleClick={!editMode}
        proOptions={{ hideAttribution: true }}
      >
        {gridVisible && (
          <Background
            variant={BackgroundVariant.Dots}
            gap={20}
            size={1}
            color="var(--color-border)"
          />
        )}
      </ReactFlow>

      <CanvasToolbar
        gridVisible={gridVisible}
        onToggleGrid={() => setGridVisible((v) => !v)}
        onCopyMermaid={onCopyMermaid}
        onToggleHelp={() => setHelpOpen((v) => !v)}
        onFit={handleFitToView}
        fitClamped={overviewClamped}
        helpOpen={helpOpen}
        disabled={isEmpty}
      />

      {editMode && !isEmpty && (
        <div className={styles.editHint} data-testid="workflow-edit-hint">
          <Pencil size={12} aria-hidden="true" />
          {t("workflow.canvas.editHint")}
        </div>
      )}

      {/* Issue #2111: two distinct "this view is not usable" conditions share
          one live region — the explicit fit could not frame the graph even at
          its own floor ("fit"), and a user gesture zoomed below the readable
          floor ("zoom"). Announcing them separately would double-render the
          same testid; `data-reason` lets a test tell them apart. */}
      {fitNotice !== null && (
        <div
          className={styles.fitClampedNotice}
          role="status"
          data-testid="workflow-fit-clamped"
          data-reason={fitNotice}
        >
          {t(
            fitNotice === "zoom"
              ? "workflow.canvas.zoomTooSmall"
              : "workflow.canvas.fitClamped"
          )}
        </div>
      )}

      {helpOpen && (
        <div
          id="workflow-canvas-help-panel"
          className={`${styles.overlay} ${styles.overlayInteractive}`}
          role="region"
          aria-label={t("workflow.canvas.helpTitle")}
          tabIndex={-1}
          ref={helpPanelRef}
        >
          <div className={styles.overlayTitle}>{t("workflow.canvas.helpTitle")}</div>
          <div className={styles.overlayText}>{t("workflow.canvas.helpText")}</div>
        </div>
      )}
    </div>
  );
}

export function WorkflowCanvas(props: WorkflowCanvasProps): JSX.Element {
  const { t } = useTranslation();
  const { graph, isLoading, error, editMode, onInitialize, initializing } = props;

  if (isLoading) {
    return (
      <div className={styles.canvasWrap} data-testid="workflow-canvas-loading">
        <div className={styles.overlay} role="status">
          <div className={styles.spinner} aria-hidden="true" />
          <div className={styles.overlayText}>{t("workflow.canvas.loading")}</div>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className={styles.canvasWrap} data-testid="workflow-canvas-error">
        <div className={styles.overlay} role="alert">
          <AlertCircle size={40} className={styles.overlayIcon} aria-hidden="true" />
          <div className={styles.overlayTitle}>{t("workflow.canvas.loadErrorTitle")}</div>
          <div className={styles.overlayText}>{error.message}</div>
        </div>
      </div>
    );
  }

  if (!graph) {
    return (
      <div className={styles.canvasWrap} data-testid="workflow-canvas-empty">
        <div className={styles.overlay} role="status">
          <Workflow size={48} className={styles.overlayIcon} aria-hidden="true" />
          <div className={styles.overlayText}>{t("workflow.canvas.selectEntityType")}</div>
        </div>
      </div>
    );
  }

  // No workflow configured (or no states) — offer initialization in edit mode.
  if (graph.states.length === 0) {
    return (
      <div className={styles.canvasWrap} data-testid="workflow-canvas-noworkflow">
        <div
          className={`${styles.overlay} ${editMode ? styles.overlayInteractive : ""}`}
          role="status"
        >
          <Workflow size={48} className={styles.overlayIcon} aria-hidden="true" />
          <div className={styles.overlayTitle}>{t("workflow.canvas.noWorkflowTitle")}</div>
          <div className={styles.overlayText}>
            {t("workflow.canvas.noWorkflowText")}
          </div>
          {editMode && (
            <button
              type="button"
              className={`btn-primary ${styles.initializeButton}`}
              onClick={onInitialize}
              disabled={initializing}
              data-testid="workflow-initialize-button"
            >
              <Workflow size={16} aria-hidden="true" />
              {initializing
                ? t("workflow.canvas.initializing")
                : t("workflow.canvas.initializeWorkflow")}
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <ReactFlowProvider>
      <CanvasInner {...props} graph={graph} />
    </ReactFlowProvider>
  );
}
