/**
 * DiagramDetailView — preview instead of inline edit (Phase 6 / decision E2-D4).
 *
 * req_id: REQ-L2-DS-001, REQ-L1-057, REQ-L2-DS-006
 *
 * Three behaviours the decision hinges on:
 *   - canvas diagrams show the SERVER-RENDERED SVG export read-only; the
 *     editable Fabric surface must NOT be mounted in the overview pane;
 *   - the primary action navigates to the matching fullscreen editor route
 *     (D3) instead of turning the pane into a form;
 *   - formats with no fullscreen editor (plantuml/json) keep their inline
 *     source editor — dropping it would remove the only way to edit them.
 *
 * `useDiagramDetail` is mocked rather than the REST layer: this file is about
 * what the presenter renders for a given detail row, and the query wiring is
 * already covered by the DiagramView smoke tests.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { DiagramDetail } from "../../types";
import type { DiagramDetailData } from "./useDiagramData";
import type { GraphCanvasProps } from "../DiagramGraphEditor/GraphCanvas";

vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

// The canvas editor must never be reached from this pane; if a regression
// mounts it again, this stub makes it visible instead of silently working.
vi.mock("../canvas/CanvasEditor", () => ({
  CanvasEditor: () => <div data-testid="canvas-editor-mounted" />,
}));
vi.mock("../shared/ArtifactInspector", () => ({
  // #1762/M7: the tabbed shell replaced the stacked sidebar; the presenter
  // test only needs to know the mount exists.
  InspectorShell: () => <aside data-testid="inspector-shell-stub" />,
}));
vi.mock("../WorkflowStatusEditor", () => ({
  WorkflowStatusEditor: () => <div data-testid="workflow-status-editor" />,
}));

// GH-353 Task 9: Mock GraphCanvas for read-only node_graph preview tests.
// Captures the full props object to enable assertions on read-only mode.
//
// C1 (final review): typed as GraphCanvasProps (imported from the real
// module) instead of `any` — the previous `any` typing let a regression
// (DiagramDetailView passing raw domain GraphNode[]/GraphEdge[] instead of
// GraphFlowNode[]/GraphFlowEdge[]) through this test undetected, since
// `props.nodes.length` works identically on both shapes. Rendering
// `props.nodes[i].data.node.label` below only compiles/works for the correct
// React-Flow-shaped props, and throws instead of silently passing if the
// wrong shape is ever passed again.
vi.mock("../DiagramGraphEditor/GraphCanvas", () => ({
  GraphCanvas: (props: GraphCanvasProps) => (
    <div
      data-testid="graph-canvas-readonly"
      data-editmode={String(props.editMode)}
      data-elementsselectable={String(props.elementsSelectable)}
    >
      Nodes: {props.nodes.length}, Edges: {props.edges.length}
      {props.nodes.map((n) => (
        <span key={n.id} data-testid={`node-label-${n.id}`}>
          {n.data.node.label}
        </span>
      ))}
    </div>
  ),
}));

const useDiagramDetailMock = vi.fn();
vi.mock("./useDiagramData", () => ({
  useDiagramDetail: (id: string) => useDiagramDetailMock(id),
}));

// M-1259: mermaid rendering is async; a never-resolving render keeps the
// in-flight state observable. This is the only module-level mock needed for
// the loading-state regression test.
vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    render: vi.fn(() => new Promise(() => {})),
  },
}));

import { DiagramDetailView } from "./DiagramDetailView";

const DIAGRAM_ID = "diag-001";

function detailRow(over: Partial<DiagramDetail>): DiagramDetail {
  return {
    id: DIAGRAM_ID,
    name: "Power Distribution",
    diagram_type: "block",
    description: "",
    current_version: null,
    created_at: "2026-02-01T10:00:00Z",
    version_count: 1,
    payload_format: "mermaid",
    content: "graph TD\n A --> B",
    version_number: 3,
    ...over,
  } as DiagramDetail;
}

function hookResult(over: Partial<DiagramDetailData>): DiagramDetailData {
  return {
    detail: detailRow({}),
    isLoading: false,
    canvasSvg: undefined,
    isCanvasLoading: false,
    saveContent: vi.fn(),
    deleteDiagram: vi.fn(),
    isSaving: false,
    saveError: null,
    resetSaveError: vi.fn(),
    ...over,
  };
}

function LocationProbe(): JSX.Element {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}</div>;
}

const detailTree = (): JSX.Element => (
  <MemoryRouter initialEntries={[`/diagrams/${DIAGRAM_ID}`]}>
    <LocationProbe />
    <Routes>
      <Route
        path="/diagrams/:id"
        element={<DiagramDetailView diagramId={DIAGRAM_ID} onBack={vi.fn()} onChanged={vi.fn()} />}
      />
      <Route path="/diagrams/:id/canvas" element={<div>canvas route</div>} />
      <Route path="/diagrams/:id/mermaid" element={<div>mermaid route</div>} />
    </Routes>
  </MemoryRouter>
);

const renderDetail = () => render(detailTree());

describe("DiagramDetailView preview (E2-D4)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders the server-rendered SVG for a canvas diagram, without mounting the editor", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "canvas_stroke", content: null }),
        canvasSvg: '<svg data-testid="server-svg"><rect /></svg>',
      })
    );

    renderDetail();

    expect(screen.getByTestId("diagram-canvas-svg")).toBeInTheDocument();
    expect(screen.getByTestId("diagram-canvas-svg").querySelector("svg")).not.toBeNull();
    expect(screen.queryByTestId("canvas-editor-mounted")).not.toBeInTheDocument();
  });

  it("falls back to an empty-canvas hint when the export carries no SVG", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "canvas_stroke", content: null }),
        canvasSvg: undefined,
      })
    );

    renderDetail();

    expect(screen.getByText("This canvas is still empty.")).toBeInTheDocument();
    expect(screen.queryByTestId("diagram-canvas-svg")).not.toBeInTheDocument();
  });

  it("navigates a canvas diagram to the fullscreen canvas route", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({ detail: detailRow({ payload_format: "canvas_stroke" }) })
    );

    renderDetail();
    fireEvent.click(screen.getByTestId("diagram-open-editor-btn"));

    expect(screen.getByTestId("location")).toHaveTextContent(`/diagrams/${DIAGRAM_ID}/canvas`);
  });

  it("navigates a mermaid diagram to the fullscreen mermaid route instead of editing inline", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({ detail: detailRow({ payload_format: "mermaid" }) })
    );

    renderDetail();
    // No inline "Edit Source" affordance for a format that owns an editor.
    expect(screen.queryByTestId("diagram-edit-btn")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("diagram-open-editor-btn"));

    expect(screen.getByTestId("location")).toHaveTextContent(`/diagrams/${DIAGRAM_ID}/mermaid`);
  });

  it("keeps the inline source editor for formats with no fullscreen editor", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "plantuml", content: "@startuml\n@enduml" }),
      })
    );

    renderDetail();

    expect(screen.queryByTestId("diagram-open-editor-btn")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("diagram-edit-btn"));
    expect(screen.getByTestId("diagram-source-textarea")).toBeInTheDocument();
  });

  // GH-353 Task 9: node_graph diagrams show read-only React Flow preview
  it("navigates a node_graph diagram to the fullscreen graph route", async () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({
          payload_format: "node_graph",
          content: JSON.stringify({
            schema_version: 1,
            nodes: [{ id: "n1", type: "box", label: "Start", position: { x: 0, y: 0 } }],
            edges: [],
          }),
        }),
      })
    );

    renderDetail();
    // No inline "Edit Source" affordance for a format that owns an editor.
    expect(screen.queryByTestId("diagram-edit-btn")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("diagram-open-editor-btn"));

    expect(screen.getByTestId("location")).toHaveTextContent(`/diagrams/${DIAGRAM_ID}/graph`);
  });

  it("renders the read-only React Flow preview for a node_graph diagram", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({
          payload_format: "node_graph",
          content: JSON.stringify({
            schema_version: 1,
            nodes: [
              { id: "n1", type: "box", label: "Start", position: { x: 0, y: 0 } },
              { id: "n2", type: "box", label: "End", position: { x: 100, y: 100 } },
            ],
            edges: [
              {
                id: "e1",
                source: "n1",
                target: "n2",
                type: "flow",
              },
            ],
          }),
        }),
      })
    );

    renderDetail();

    // Verify that the read-only React Flow canvas is rendered, not raw JSON
    const canvasElement = screen.getByTestId("graph-canvas-readonly");
    expect(canvasElement).toBeInTheDocument();
    expect(screen.getByText(/Nodes: 2, Edges: 1/)).toBeInTheDocument();
    // Verify that the raw JSON preview is NOT rendered
    expect(screen.queryByTestId("diagram-source-preview")).not.toBeInTheDocument();

    // GH-353 Task 9: Assert read-only props are passed (catch regressions like
    // accidentally flipping editMode={true} or dropping elementsSelectable={false})
    expect(canvasElement.getAttribute("data-editmode")).toBe("false");
    expect(canvasElement.getAttribute("data-elementsselectable")).toBe("false");

    // C1 (final review) regression guard: GraphCanvas must receive React-Flow
    // -shaped nodes (data.node.label) — raw domain GraphNode[] objects carry
    // `label` directly, not under `.data.node`, so this assertion (and the
    // typed GraphCanvasProps mock above) fails loudly instead of silently
    // passing if DiagramDetailView ever again hands GraphCanvas the raw
    // NodeGraphPayload.nodes/edges instead of payloadToFlowNodes/Edges(...).
    expect(screen.getByTestId("node-label-n1")).toHaveTextContent("Start");
    expect(screen.getByTestId("node-label-n2")).toHaveTextContent("End");
  });

  it("shows an error message when node_graph content is invalid JSON", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({
          payload_format: "node_graph",
          content: "{ invalid json",
        }),
      })
    );

    renderDetail();

    expect(screen.getByTestId("diagram-node-graph-error")).toBeInTheDocument();
    // Error message varies by JS engine; just check it's present and mentions JSON
    const errorText = screen.getByTestId("diagram-node-graph-error").textContent;
    expect(errorText).toMatch(/JSON|Unexpected|Expected/);
  });

  it("shows an error message when node_graph content is syntactically valid JSON but the wrong shape (I4, final review)", () => {
    // Regression guard: the old inline JSON.parse only caught syntax errors,
    // not a valid-JSON-wrong-shape payload (e.g. missing 'nodes'/'edges') —
    // that would have reached GraphCanvas with an undefined nodes/edges
    // array instead of surfacing a clear error here.
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({
          payload_format: "node_graph",
          content: JSON.stringify({ schema_version: 1 }),
        }),
      })
    );

    renderDetail();

    expect(screen.getByTestId("diagram-node-graph-error")).toBeInTheDocument();
    expect(screen.queryByTestId("graph-canvas-readonly")).not.toBeInTheDocument();
  });
  it("shows a rendering status instead of the empty-source hint while mermaid renders (M-1259)", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "mermaid", content: "graph TD\n A --> B" }),
      })
    );

    renderDetail();

    expect(screen.getByTestId("diagram-visual-loading")).toBeInTheDocument();
    // The source is non-empty; it is merely still rendering.
    expect(screen.queryByText("(no source)")).not.toBeInTheDocument();
  });

  it("shows a visible error when deleting a diagram fails (M-1258)", async () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "plantuml" }),
        deleteDiagram: vi.fn().mockRejectedValue(new Error("boom")),
      })
    );

    renderDetail();
    fireEvent.click(screen.getByTestId("diagram-delete-btn"));
    fireEvent.click(screen.getByTestId("diagram-delete-confirm-confirm"));

    expect(await screen.findByTestId("diagram-delete-error")).toBeInTheDocument();
  });
});

describe("DiagramDetailView — source draft vs. background refetch (H-146)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("keeps unsaved source edits when the detail row refetches in the background", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({ payload_format: "plantuml", content: "@startuml\nA -> B\n@enduml" }),
      })
    );
    const view = renderDetail();

    fireEvent.click(screen.getByTestId("diagram-edit-btn"));
    const unsaved = "@startuml\nA -> C 'unsaved edit\n@enduml";
    fireEvent.change(screen.getByTestId("diagram-source-textarea"), {
      target: { value: unsaved },
    });

    // A background refetch hands the presenter a NEW detail object for the
    // same diagram (new version, same server content). It used to overwrite
    // the draft on every such refetch.
    useDiagramDetailMock.mockReturnValue(
      hookResult({
        detail: detailRow({
          payload_format: "plantuml",
          content: "@startuml\nA -> B\n@enduml",
          version_number: 4,
        }),
      })
    );
    view.rerender(detailTree());

    expect(screen.getByTestId("diagram-source-textarea")).toHaveValue(unsaved);
  });

  it("still reseeds from a refetched row while the user is not editing", () => {
    useDiagramDetailMock.mockReturnValue(
      hookResult({ detail: detailRow({ payload_format: "plantuml", content: "old source" }) })
    );
    const view = renderDetail();

    useDiagramDetailMock.mockReturnValue(
      hookResult({ detail: detailRow({ payload_format: "plantuml", content: "fresh source" }) })
    );
    view.rerender(detailTree());

    fireEvent.click(screen.getByTestId("diagram-edit-btn"));
    expect(screen.getByTestId("diagram-source-textarea")).toHaveValue("fresh source");
  });
});

describe("DiagramDetailView — unknown id (issue #2299)", () => {
  /*
   * The pane used to be a bare <p>{t("diagrams.notFound")}</p>: no heading at
   * all once the list/shell heading was out of the detail pane's subtree.
   * `/diagrams/:id` is a split view whose PageHeader owns the screen's single
   * <h1>, so the pane must contribute a heading at level 2 — and must not add
   * a second h1 of its own.
   */
  it("test_2299_diagram_detail_unknown_id_renders_headed_pane_without_h1", () => {
    useDiagramDetailMock.mockReturnValue(hookResult({ detail: null, isLoading: false }));

    const { container } = renderDetail();

    expect(screen.getByTestId("artifact-not-found")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "artifactNotFound.title",
      })
    ).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(0);
    expect(screen.getByTestId("artifact-not-found-back")).toHaveAttribute("href", "/diagrams");
  });
});
