/**
 * Plan S6.14 / O2 — ChangeRequests in the reviews queue.
 *
 * There is deliberately no separate CR list: the reviews queue is the entry
 * point. This test pins the three facts that make that work:
 *
 *   1. `change-request` is a selectable queue type;
 *   2. the queue queries the CCB *decidable* state (`under_review`), not the
 *      generic `in_review` literal;
 *   3. the detail pane's Approve/Reject resolve to the CCB decision targets
 *      (`approved` / `rejected`) through `REVIEW_ACTION_CONFIG`.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("../../api/requirements");
vi.mock("../../context/WorkspaceContext");
vi.mock("../../api/workflow-transitions", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../api/workflow-transitions")>();
  return {
    ...actual,
    workflowTransitionsApi: {
      listByStatus: vi.fn(),
      getTransitions: vi.fn(),
      transition: vi.fn(),
      getWorkflowHistory: vi.fn(),
      diff: vi.fn(),
      versions: vi.fn(),
    },
  };
});
vi.mock("../../api/reviews", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/reviews")>();
  return {
    ...actual,
    reviewsApi: { listPendingCount: vi.fn() },
  };
});
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

import * as workspaceContext from "../../context/WorkspaceContext";
import { workflowTransitionsApi } from "../../api/workflow-transitions";
import { reviewsApi } from "../../api/reviews";
import ReviewsView from "./ReviewsView";

const WS = { id: "ws-cr-001", name: "CR queue WS", preset: "extended" };

const CR_ROW = {
  id: "cr-1",
  uid: "CR-001",
  title: "Retire legacy export",
  description: "Drops the export endpoint.",
  version: 2,
};

const CR_TRANSITIONS = {
  current_state: "under_review",
  states: ["draft", "submitted", "under_review", "approved", "rejected", "implemented"],
  allowed_transitions: [
    { target_state: "approved", requires_change_reason: true, signature_gate: false },
    { target_state: "rejected", requires_change_reason: true, signature_gate: false },
  ],
  proposed_by: null,
};

const renderView = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ReviewsView />
    </QueryClientProvider>,
  );
};

describe("ReviewsView — ChangeRequests queue (S6.14)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: WS,
    } as never);
    vi.mocked(reviewsApi.listPendingCount).mockResolvedValue(0);
    vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue(
      [] as never,
    );
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue(
      CR_TRANSITIONS as never,
    );
    vi.mocked(workflowTransitionsApi.getWorkflowHistory).mockResolvedValue(
      [] as never,
    );
  });

  it("offers change-request as its own queue type and lists under_review CRs", async () => {
    const user = userEvent.setup();
    vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue([
      CR_ROW,
    ] as never);

    renderView();

    const select = screen.getByTestId("reviews-type-select");
    expect(
      Array.from(select.querySelectorAll("option")).map((o) => o.value),
    ).toContain("change-request");

    await user.selectOptions(select, "change-request");

    await waitFor(() =>
      expect(workflowTransitionsApi.listByStatus).toHaveBeenCalledWith(
        "change-request",
        WS.id,
        "under_review",
      ),
    );
    expect(await screen.findByText("Retire legacy export")).toBeInTheDocument();
  });

  it("resolves Approve/Reject to the CCB decision targets", async () => {
    const user = userEvent.setup();
    vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue([
      CR_ROW,
    ] as never);
    vi.mocked(workflowTransitionsApi.transition).mockResolvedValue({
      id: "w-1",
      previous_state: "under_review",
      new_state: "approved",
    } as never);

    renderView();

    await user.selectOptions(screen.getByTestId("reviews-type-select"), "change-request");
    await user.click(await screen.findByText("Retire legacy export"));

    const approve = await screen.findByTestId("review-approve-btn");
    expect(approve).toBeEnabled();
    expect(screen.getByTestId("review-reject-btn")).toBeEnabled();

    await user.type(
      screen.getByTestId("review-change-reason-input"),
      "CCB approved",
    );
    await user.click(approve);

    await waitFor(() =>
      expect(workflowTransitionsApi.transition).toHaveBeenCalledWith(
        "change-request",
        "cr-1",
        "approved",
        "CCB approved",
        undefined,
      ),
    );
  });
});
