/**
 * BaselinesView header action placement (#1405 R1-04).
 *
 * req_id: REQ-L1-018, REQ-L2-RF-030
 *
 * The create action used to live behind the PageHeader overflow menu, so
 * "Neue Baseline" was only reachable after opening "⋯" even though it is the
 * page's single create action. It now renders as a visible secondary header
 * action — present and clickable without any menu interaction — while staying
 * deliberately non-primary (the compare action owns that slot's sibling).
 *
 * Uses QueryClientProvider (useBaselinesData — TanStack Query) and the same
 * module-boundary mocks as BaselinesView.container.test.tsx.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

vi.mock("../../api/baselines");
vi.mock("../../api/artifacts");
// Plan B B6-T2: the mounted MilestoneList reads its own list; this suite only
// pins the page header, so the milestone query resolves empty.
vi.mock("../../api/milestones");
vi.mock("../../context/WorkspaceContext");
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ roles: ["admin"] }),
}));
vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

import * as baselinesModule from "../../api/baselines";
import * as artifactsModule from "../../api/artifacts";
import * as milestonesModule from "../../api/milestones";
import * as workspaceContext from "../../context/WorkspaceContext";

import BaselinesView from "./BaselinesView";

const MOCK_WORKSPACE = { id: "ws-bl-header", name: "Header WS", preset: "standard" };

const renderBaselinesView = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <BaselinesView />
    </QueryClientProvider>,
  );
};

describe("BaselinesView page header (#1405 R1-04)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: MOCK_WORKSPACE,
    } as any);
    vi.mocked(artifactsModule.artifactsApi.list).mockResolvedValue({
      results: [],
    } as any);
    vi.mocked(baselinesModule.baselinesApi.list).mockResolvedValue({
      results: [],
    } as any);
    vi.mocked(milestonesModule.milestonesApi.list).mockResolvedValue({
      results: [],
    } as any);
  });

  // Issue #2124: the page-level loading and error branches used to replace the
  // whole page, header included, so /baselines had no <h1> in those states.
  it("renders exactly one <h1> while the list is loading (#2124)", () => {
    vi.mocked(baselinesModule.baselinesApi.list).mockReturnValue(new Promise<never>(() => {}));

    renderBaselinesView();

    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent("nav.baselines");
  });

  it("renders exactly one <h1> when the list request failed (#2124)", async () => {
    vi.mocked(baselinesModule.baselinesApi.list).mockRejectedValue({ error: { message: "boom" } });

    renderBaselinesView();

    await screen.findByRole("alert");
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent("nav.baselines");
  });

  it("shows the create action without opening the overflow menu", async () => {
    renderBaselinesView();

    // No menu interaction at all: the trigger is either absent (no overflow
    // actions left) or must stay closed.
    expect(screen.queryByTestId("page-header-overflow-menu")).not.toBeInTheDocument();

    const createBtn = await screen.findByTestId("create-baseline-btn");
    expect(createBtn).toBeVisible();
    // Secondary, not primary: it renders in the header's secondary row.
    expect(createBtn).toHaveClass("btn-secondary");
  });
});
