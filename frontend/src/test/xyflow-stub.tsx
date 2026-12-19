/**
 * Test double for `@xyflow/react` (P5 graph tests).
 *
 * jsdom never measures nodes, so the real viewport cannot drive drag/connect
 * interactions deterministically. This stub renders the *registered node
 * components* exactly as React Flow would (so handle/marker assertions stay
 * real), renders one connect button per ordered node pair, and forwards
 * `onConnect`/`onNodeClick`. Tests opt in with:
 *
 *   vi.mock("@xyflow/react", async () =>
 *     (await import("../../test/xyflow-stub")).createXyflowStub()
 *   );
 *
 * It is a test helper but lives under `src/` so the dynamic import resolves
 * from the same module graph; it is never imported by production code.
 *
 * Issue #2111 — the stub also captures the *viewport* side: the props React
 * Flow would honour (`stubFlowProps`: `minZoom`, `maxZoom`, `fitViewOptions`,
 * `onMove`, `onMoveEnd`) and every `setViewport` call (`stubViewports`). A test
 * can therefore assert the framing numbers the canvas actually applies and can
 * replay the `onMove` stream a wheel/pinch gesture produces.
 */

import { createElement, type ReactNode } from "react";

interface StubNode {
  id: string;
  type?: string;
  data?: Record<string, unknown>;
}

interface StubEdge {
  id: string;
  source: string;
  target: string;
  className?: string;
}

interface StubConnection {
  source: string;
  target: string;
  sourceHandle?: string | null;
  targetHandle?: string | null;
}

interface StubNodeComponentProps {
  id: string;
  data?: Record<string, unknown>;
  selected?: boolean;
}

interface StubReactFlowProps {
  nodes?: StubNode[];
  edges?: StubEdge[];
  nodeTypes?: Record<string, (props: StubNodeComponentProps) => ReactNode>;
  onConnect?: (connection: StubConnection) => void;
  onNodeClick?: (event: unknown, node: StubNode) => void;
  onNodesChange?: (changes: StubNodeChangeset) => void;
  nodesConnectable?: boolean;
  children?: ReactNode;
  minZoom?: number;
  maxZoom?: number;
  fitViewOptions?: { minZoom?: number; padding?: number; duration?: number };
  onMove?: (event: unknown, viewport: StubViewport) => void;
  onMoveEnd?: (event: unknown, viewport: StubViewport) => void;
}

/** One React Flow node change as the stub forwards it. */
export interface StubNodeChange {
  type: string;
  id?: string;
  selected?: boolean;
}

/**
 * The surface `onNodesChange` receives since @xyflow/react 13: a
 * `NodeChangeset` (iterable, with `toArray()`), not a plain array. The stub
 * models only what the app reads, so a test builds one with
 * {@link nodeChangeset} instead of passing a bare array.
 */
export interface StubNodeChangeset {
  toArray(): StubNodeChange[];
}

/** Build a {@link StubNodeChangeset} from queued changes. */
export function nodeChangeset(changes: StubNodeChange[]): StubNodeChangeset {
  return { toArray: () => changes };
}

/** Low-level viewport shape (React Flow's `Viewport`). */
export interface StubViewport {
  x: number;
  y: number;
  zoom: number;
}

/** One recorded `setViewport` call (issue #2111 fit wiring). */
export interface StubViewportCall extends StubViewport {
  duration?: number;
}

/**
 * Viewport props the canvas handed to `<ReactFlow>` on the last render.
 *
 * The stub cannot measure anything, so the fit *numbers* are asserted through
 * {@link stubViewports}; this capture is for the props React Flow itself would
 * honour (`minZoom`, `fitViewOptions`) and for driving `onMove` from a test.
 */
export const stubFlowProps: {
  minZoom?: number;
  maxZoom?: number;
  fitViewOptions?: { minZoom?: number; padding?: number; duration?: number };
  onMove?: (event: unknown, viewport: StubViewport) => void;
  onMoveEnd?: (event: unknown, viewport: StubViewport) => void;
  onNodesChange?: (changes: StubNodeChangeset) => void;
} = {};

/** Every `setViewport` call the component made, oldest first. */
export const stubViewports: StubViewportCall[] = [];

/** Forget the captured props/viewports between tests. */
export function resetXyflowStub(): void {
  stubViewports.length = 0;
  for (const key of Object.keys(stubFlowProps) as Array<keyof typeof stubFlowProps>) {
    delete stubFlowProps[key];
  }
}

interface StubHandleProps {
  id?: string;
  type?: string;
  position?: string;
  isConnectable?: boolean;
  className?: string;
  "data-testid"?: string;
}

export function createXyflowStub(): Record<string, unknown> {
  const Position = {
    Top: "top",
    Bottom: "bottom",
    Left: "left",
    Right: "right",
  } as const;

  const MarkerType = {
    Arrow: "arrow",
    ArrowClosed: "arrowclosed",
  } as const;

  const BackgroundVariant = {
    Dots: "dots",
    Lines: "lines",
    Cross: "cross",
  } as const;

  function ReactFlow(props: StubReactFlowProps): ReactNode {
    const nodes = props.nodes ?? [];
    const edges = props.edges ?? [];
    const nodeTypes = props.nodeTypes ?? {};
    const connectable = props.nodesConnectable !== false;

    // Capture the props React Flow itself would honour, so a test can assert
    // them and can drive the same `onMove` stream a real gesture produces.
    stubFlowProps.minZoom = props.minZoom;
    stubFlowProps.maxZoom = props.maxZoom;
    stubFlowProps.fitViewOptions = props.fitViewOptions;
    stubFlowProps.onMove = props.onMove;
    stubFlowProps.onMoveEnd = props.onMoveEnd;
    stubFlowProps.onNodesChange = props.onNodesChange;

    return (
      <div data-testid="xyflow-stub" data-connectable={connectable ? "true" : "false"}>
        {nodes.map((node) => {
          const Component = node.type ? nodeTypes[node.type] : undefined;
          if (!Component) return null;
          return createElement(Component, {
            key: node.id,
            id: node.id,
            data: node.data,
            selected: false,
          });
        })}
        {edges.map((edge) => (
          <div
            key={edge.id}
            data-testid={`stub-edge-${edge.id}`}
            data-classname={edge.className ?? ""}
          />
        ))}
        {nodes.map((source) => (
          <button
            key={`select-${source.id}`}
            type="button"
            data-testid={`stub-select-${source.id}`}
            onClick={() => props.onNodeClick?.({}, source)}
          />
        ))}
        {connectable &&
          nodes.map((source) =>
            nodes.map((target) => (
              <button
                key={`connect-${source.id}-${target.id}`}
                type="button"
                data-testid={`stub-connect-${source.id}__${target.id}`}
                onClick={() =>
                  props.onConnect?.({
                    source: source.id,
                    target: target.id,
                    sourceHandle: null,
                    targetHandle: null,
                  })
                }
              />
            ))
          )}
        {props.children}
      </div>
    );
  }

  function ReactFlowProvider({ children }: { children?: ReactNode }): ReactNode {
    return <>{children}</>;
  }

  function Background(): ReactNode {
    return <div data-testid="xyflow-background" />;
  }

  function Controls(): ReactNode {
    return <div data-testid="xyflow-controls" />;
  }

  function MiniMap(): ReactNode {
    return <div data-testid="xyflow-minimap" />;
  }

  function Handle(props: StubHandleProps): ReactNode {
    return (
      <span
        data-testid={props["data-testid"]}
        data-handle-id={props.id}
        data-handle-type={props.type}
        data-handle-position={props.position}
        data-connectable={props.isConnectable === false ? "false" : "true"}
        className={props.className}
      />
    );
  }

  function useReactFlow(): Record<string, unknown> {
    return {
      fitView: () => undefined,
      zoomIn: () => undefined,
      zoomOut: () => undefined,
      // The canvas applies its fit through `setViewport` (issue #2111); record
      // the plan so a test asserts the numbers that were actually applied.
      setViewport: (viewport: StubViewport, options?: { duration?: number }): void => {
        stubViewports.push({
          x: viewport.x,
          y: viewport.y,
          zoom: viewport.zoom,
          duration: options?.duration,
        });
      },
    };
  }

  return {
    ReactFlow,
    ReactFlowProvider,
    Background,
    BackgroundVariant,
    Controls,
    MiniMap,
    Handle,
    Position,
    MarkerType,
    useReactFlow,
  };
}
