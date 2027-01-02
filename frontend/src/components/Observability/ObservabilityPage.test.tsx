import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { ObservabilityPage } from "./ObservabilityPage";
import { observabilityApi } from "../../api/observability";
import { memoryApi } from "../../api/memory";
import { searchApi } from "../../api/search";
import { traceabilityApi } from "../../api/traceability";
import { tracelinksApi } from "../../api/tracelinks";

const mockNavigate = vi.fn();

vi.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", name: "Acme" } }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: unknown) => {
      if (typeof options === "string") return options;
      if (options && typeof options === "object") {
        const opts = options as Record<string, unknown>;
        if (typeof opts.defaultValue === "string") return opts.defaultValue;
      }
      return key;
    },
  }),
}));

vi.mock("../../api/observability", () => ({
  observabilityApi: {
    getWorkspaceSummary: vi.fn(),
    getWorkspaceContextGraphEdges: vi.fn(),
    getArtifactContext: vi.fn(),
  },
}));

vi.mock("../../api/memory", () => ({
  memoryApi: { listWorkspaceEntries: vi.fn() },
}));

vi.mock("../../api/search", () => ({
  searchApi: { search: vi.fn() },
}));

vi.mock("../../api/traceability", () => ({
  traceabilityApi: { impact: vi.fn() },
}));

vi.mock("../../api/tracelinks", () => ({
  tracelinksApi: { listAll: vi.fn() },
}));

const summary = {
  workspace_id: "ws-1",
  generated_at: "2026-10-20T10:00:00Z",
  context_graph: {
    available: true,
    enabled: true,
    stale: false,
    node_count: 2,
    edge_count: 1,
    last_projected_at: "2026-10-20T09:59:00Z",
    last_refresh_at: "2026-10-20T09:59:00Z",
    last_error: "",
    enabled_generators: ["glossary"],
  },
  memory: { available: true, total_entries: 1, by_scope: { workspace: 1 }, by_level: { unknown: 1 }, last_entry_at: "2026-10-20T09:00:00Z" },
  derivation: { available: false, limited: true, reason: "admin_only" },
  trace: { available: true, total_links: 1, by_link_type: { verifies: 1 } },
  warnings: [{ code: "DERIVATION_ADMIN_ONLY", message: "Derivation/index health is visible to system admins only." }],
};

describe("ObservabilityPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(observabilityApi.getWorkspaceSummary).mockResolvedValue(summary as never);
    vi.mocked(observabilityApi.getWorkspaceContextGraphEdges).mockResolvedValue({
      workspace_id: "ws-1",
      edges: [{
        id: "e1", source_id: "a1", target_id: "a2", source_title: "Req A", source_type: "Requirement",
        target_title: "TC B", target_type: "TestCase", edge_kind: "related", origin: "derived-glossary",
        confidence: 1, evidence: {}, generator: "glossary-v1", generated_at: "2026-10-20T09:59:00Z",
      }],
      count: 1, total: 1, truncated: false, generated_at: "2026-10-20T10:00:00Z",
    } as never);
    vi.mocked(tracelinksApi.listAll).mockResolvedValue([{ id: "l1", source_id: "a2", target_id: "a1", link_type: "verifies" }] as never);
    vi.mocked(memoryApi.listWorkspaceEntries).mockResolvedValue({
      items: [{ entry_id: "m1", content: "Decision", scope: "workspace", workspace_id: "ws-1", created_at: "2026-10-20T09:00:00Z", memory_level: "explicit", degraded: false, backend: "pgvector", user_id: null, artifact_id: null, entity_type: "", contributor_user_id: null, source_event_id: null, source_session_id: null, confidence: 1, language: "de", superseded_by: null }],
      total: 1, page: 1, page_size: 50, backend: "pgvector", degraded: false,
    } as never);
    vi.mocked(searchApi.search).mockResolvedValue({
      results: [{ id: "a1", artifact_type: "Requirement", title: "Req A", description: "", relevance_score: 0.9, workspace_id: "ws-1", explain: { semantic: { score: 0.9 } } }],
      total_count: 1, page: 1, limit: 10, query: "Req", partial_index: false, index_complete: true, degraded: false, mode_used: "hybrid", min_score_applied: 0,
    } as never);
    vi.mocked(observabilityApi.getArtifactContext).mockResolvedValue({
      artifact: { artifact_id: "a1", artifact_type: "Requirement", workspace_id: "ws-1" },
      upstream: [], downstream: [{ artifact_id: "a2", artifact_type: "TestCase", title: "TC B", uid: null, link_type: "verifies", depth: 1 }],
      semantic: [], open_risks: [], open_issues: [], stale: false, generated_at: "2026-10-20T10:00:00Z", truncated: false,
    } as never);
    vi.mocked(traceabilityApi.impact).mockResolvedValue([
      { artifact_id: "a2", artifact_type: "TestCase", title: "TC B", uid: null, link_type: "verifies", depth: 1, path: ["a1", "a2"] },
    ] as never);
  });

  it("renders summary freshness and graph data", async () => {
    render(<ObservabilityPage />);
    expect(await screen.findByTestId("observability-page")).toBeInTheDocument();
    expect(await screen.findByTestId("observability-freshness")).toHaveTextContent("Aktuell");
    expect(await screen.findByTestId("observability-warning-count")).toHaveTextContent("1");
    expect(await screen.findByTestId("observability-graph-panel")).toBeInTheDocument();
    expect(await screen.findByTestId("observability-graph-soft-edges")).toHaveTextContent("Req A");
    expect(screen.getByTestId("observability-graph-hard-edges")).toHaveTextContent("verifies");
  });

  it("shows search explain breakdown", async () => {
    const user = userEvent.setup();
    render(<ObservabilityPage />);
    await screen.findByTestId("observability-page");
    await user.click(screen.getByTestId("observability-tab-search"));
    await user.type(screen.getByTestId("observability-search-input"), "Req");
    await user.click(screen.getByTestId("observability-search-run"));
    expect(await screen.findByTestId("observability-search-meta")).toHaveTextContent("healthy");
    expect(await screen.findByTestId("observability-search-explain-a1")).toHaveTextContent("semantic");
  });

  it("shows derivation board with admin-only state", async () => {
    const user = userEvent.setup();
    render(<ObservabilityPage />);
    await screen.findByTestId("observability-page");
    await user.click(screen.getByTestId("observability-tab-derivation"));
    expect(await screen.findByTestId("observability-derivation-panel")).toBeInTheDocument();
    expect(screen.getByTestId("observability-derivation-availability")).toHaveTextContent("Nur für System-Admins sichtbar");
  });

  it("loads artifact context radar on selection", async () => {
    const user = userEvent.setup();
    render(<ObservabilityPage />);
    await screen.findByTestId("observability-page");
    await user.click(screen.getByTestId("observability-tab-radar"));
    await user.type(screen.getByTestId("observability-radar-search-input"), "Req");
    await user.click(screen.getByTestId("observability-radar-search-btn"));
    const select = await screen.findByTestId("observability-radar-select-a1");
    await user.click(select);
    await waitFor(() => expect(observabilityApi.getArtifactContext).toHaveBeenCalled());
    expect(await screen.findByTestId("observability-radar-context")).toHaveTextContent("TC B");
  });

  it("ignores stale summary responses when a newer refresh resolves first", async () => {
    const user = userEvent.setup();
    let resolveFirst!: (v: unknown) => void;
    const first = new Promise((resolve) => {
      resolveFirst = resolve;
    });
    const fresh = { ...summary, generated_at: "2026-10-20T12:00:00Z" };
    const stale = { ...summary, generated_at: "2026-10-20T01:00:00Z" };
    vi.mocked(observabilityApi.getWorkspaceSummary)
      .mockImplementationOnce(() => first as never)
      .mockResolvedValueOnce(fresh as never);

    render(<ObservabilityPage />);
    await screen.findByTestId("observability-page");

    await user.click(screen.getByTestId("observability-refresh"));
    const freshTs = new Date(fresh.generated_at).toLocaleString();
    await waitFor(() => {
      expect(screen.getByTestId("observability-generated-at")).toHaveTextContent(freshTs);
    });

    resolveFirst(stale);
    const staleTs = new Date(stale.generated_at).toLocaleString();
    await waitFor(() => {
      expect(screen.getByTestId("observability-generated-at")).toHaveTextContent(freshTs);
      expect(screen.getByTestId("observability-generated-at")).not.toHaveTextContent(staleTs);
    });
  });
});
