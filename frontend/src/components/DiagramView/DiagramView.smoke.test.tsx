/**
 * Smoke tests for DiagramView container (REQ-050 decomposition, REQ-053 coverage).
 *
 * req_id: REQ-053, REQ-L2-DS-001, REQ-050
 *
 * Verifies:
 *   - DiagramView renders without crashing when diagram list is empty
 *   - DiagramView shows loading indicator while data is in-flight
 *   - DiagramView shows diagram list after data resolves
 *   - "New" create button is present and toggles the create form
 *   - Empty state message appears when no diagrams exist
 *
 * Uses MemoryRouter (useParams + useNavigate) and QueryClientProvider
 * (useDiagramList — TanStack Query) as test infrastructure.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import React from "react";

// ---------------------------------------------------------------------------
// Module mocks (must precede component import)
// ---------------------------------------------------------------------------

vi.mock("../../api/diagrams");
vi.mock("../../context/WorkspaceContext");
vi.mock("react-i18next", () => {
  // `t(key, fallback)` (string) and `t(key, { count, ... })` (interpolation
  // options, e.g. PageHeader's summary) must both resolve to a renderable
  // string — passing the raw options object through as a React child would
  // crash the render.
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});
// Stub the whole detail presenter: this file is about the container's list /
// header / create-form wiring, and the detail pane has its own test file
// (DiagramDetailView.test.tsx). Since the E2-D4 preview change it no longer
// mounts the Fabric canvas editor, so the stub is scoping, not a jsdom
// workaround.
vi.mock("./DiagramDetailView", () => ({
  DiagramDetailView: ({ diagramId }: { diagramId: string }) =>
    React.createElement("div", { "data-testid": "diagram-detail-stub" }, diagramId),
}));
vi.mock("./DiagramCreateForm", () => ({
  DiagramCreateForm: ({ onCreated }: { onCreated: (id: string) => void }) =>
    React.createElement(
      "form",
      {
        "data-testid": "create-diagram-form",
        onSubmit: (e: React.FormEvent) => {
          e.preventDefault();
          onCreated("new-diagram-id");
        },
      },
      React.createElement("input", {
        "data-testid": "diagram-name-input",
        name: "name",
        placeholder: "Diagram name",
      }),
      React.createElement("button", { type: "submit" }, "Create")
    ),
}));

import * as diagramsModule from "../../api/diagrams";
import * as workspaceContext from "../../context/WorkspaceContext";

import DiagramView from "./DiagramView";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const MOCK_WORKSPACE = { id: "ws-diag-001", name: "System Design WS", preset: "standard" };

const MOCK_DIAGRAMS = [
  {
    id: "diag-001",
    workspace_id: "ws-diag-001",
    name: "System Context Diagram (C4 Level 1)",
    diagram_type: "context",
    payload_format: "mermaid",
    created_at: "2026-02-01T10:00:00Z",
    updated_at: "2026-02-01T10:00:00Z",
  },
  {
    id: "diag-002",
    workspace_id: "ws-diag-001",
    name: "Navigation Subsystem State Machine",
    diagram_type: "flow",
    payload_format: "mermaid",
    created_at: "2026-02-05T14:30:00Z",
    updated_at: "2026-02-07T09:00:00Z",
  },
];

// ---------------------------------------------------------------------------
// Render helper
// ---------------------------------------------------------------------------

const renderDiagramView = (route = "/diagrams") => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/diagrams" element={<DiagramView />} />
          <Route path="/diagrams/:id" element={<DiagramView />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
};

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("DiagramView (REQ-053 smoke tests)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: MOCK_WORKSPACE,
    } as any);
  });

  it("[REQ-053] shows loading indicator while diagram list is in-flight", () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockReturnValue(new Promise(() => {}));

    renderDiagramView();

    expect(screen.getByRole("status")).toBeInTheDocument();
  });

  it("[REQ-053] renders without crashing when diagram list is empty", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({ results: [] } as any);

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByTestId("diagrams-empty")).toBeInTheDocument();
    });
  });

  it("[REQ-053] renders diagram names after list resolves", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({
      results: MOCK_DIAGRAMS,
    } as any);

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByText("System Context Diagram (C4 Level 1)")).toBeInTheDocument();
    });
    expect(screen.getByText("Navigation Subsystem State Machine")).toBeInTheDocument();
  });

  it("surfaces a diagram-list query failure instead of swallowing it (M-338)", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockRejectedValue(new Error("boom"));

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByTestId("diagrams-list-error")).toBeInTheDocument();
    });
  });

  it("does not render a permanent loading state when no workspace is active (M-338)", () => {
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: null,
    } as unknown as ReturnType<typeof workspaceContext.useWorkspace>);

    renderDiagramView();

    // No query can run without a workspace, so claiming "loading" forever
    // hides the real state (nothing to show) from the user.
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("[#2218] a route id mounts the detail pane, not the create dialog", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({
      results: MOCK_DIAGRAMS,
    } as any);

    renderDiagramView("/diagrams/diag-001");

    await waitFor(() => {
      expect(screen.getByTestId("diagram-detail-stub")).toHaveTextContent("diag-001");
    });
    // Regression (#2218 follow-up): the detail branch used to read
    // `showCreate || id`, so a selected or deep-linked diagram rendered the
    // create dialog instead of <DiagramDetailView> — the detail pane and its
    // inspector shell never mounted (waterkettle Phase 4d).
    expect(screen.queryByTestId("create-diagram-form")).not.toBeInTheDocument();
  });

  it("[REQ-053] shows create-diagram button and opens create form on click", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({ results: [] } as any);
    const user = userEvent.setup();

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByTestId("create-diagram-btn")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("create-diagram-btn"));
    expect(screen.getByTestId("create-diagram-form")).toBeInTheDocument();
  });

  it("[REQ-053][Task 5.1] diagram count is shown in the always-visible PageHeader summary", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({
      results: MOCK_DIAGRAMS,
    } as any);

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByTestId("page-header-count")).toBeInTheDocument();
    });
  });

  it("[REQ-053][#797] labels the create action '+ New Diagram' in header and empty state alike", async () => {
    // #797: with an empty list the header CTA and the empty-state CTA are on
    // screen at the same time, and used to read "+ New Diagram" and
    // "New Diagram" — the same action under two labels. Both carry the
    // gesture marker now (`prefixWithPlus` on the same `diagrams.create` key).
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({ results: [] } as any);

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getByTestId("diagrams-empty")).toBeInTheDocument();
    });

    expect(screen.getByTestId("create-diagram-btn")).toHaveTextContent("+ New Diagram");
    expect(screen.getByTestId("diagram-list-empty-create")).toHaveTextContent("+ New Diagram");
  });

  it("[Task 5.1] renders exactly one <h1> and a ListToolbar with search input", async () => {
    vi.mocked(diagramsModule.diagramsApi.list).mockResolvedValue({
      results: MOCK_DIAGRAMS,
    } as any);

    renderDiagramView();

    await waitFor(() => {
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    });
    expect(screen.getByTestId("diagram-list-search-input")).toBeInTheDocument();
  });
});
