/**
 * M-1264 — a failed transitions lookup must not look like "no moves".
 *
 * 403/404 are expected refusals (no workflow configured, no permission) and
 * degrade to a read-only pane. A network error or a 5xx is a real failure and
 * is stated with a retry, instead of being swallowed by one bare catch.
 */
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GoalDetail } from "./GoalDetail";
import { goalsApi } from "../../api/goals";
import type { Goal } from "../../types";
import type { WorkflowTransitionsResponse } from "../../api/workflow-transitions";

vi.mock("../../api/goals", () => ({
  goalsApi: { getTransitions: vi.fn() },
}));

const getTransitions = vi.mocked(goalsApi.getTransitions);

const goal: Goal = {
  id: "g1",
  workspace_id: "w1",
  lineage_id: "l1",
  sequence_number: 1,
  title: "Ziel A",
  description: "",
  status: "Entwurf",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

function apiError(status: number): Error {
  return Object.assign(new Error(`HTTP ${status}`), { status });
}

function transitions(targetState: string): WorkflowTransitionsResponse {
  return {
    current_state: "Entwurf",
    states: ["Entwurf", targetState],
    allowed_transitions: [
      { target_state: targetState, requires_change_reason: false, signature_gate: false },
    ],
    proposed_by: null,
  };
}

function renderDetail() {
  render(<GoalDetail goal={goal} onEdit={vi.fn()} onTransition={vi.fn()} />);
}

describe("GoalDetail transition lookup errors (M-1264)", () => {
  beforeEach(() => {
    getTransitions.mockReset();
  });

  it("states an unexpected failure instead of pretending there are no moves", async () => {
    getTransitions.mockRejectedValueOnce(apiError(500));
    renderDetail();

    expect(await screen.findByTestId("goal-transitions-error")).toBeInTheDocument();
  });

  it("retries the lookup from the error hint", async () => {
    const user = userEvent.setup();
    getTransitions
      .mockRejectedValueOnce(apiError(500))
      .mockResolvedValueOnce(transitions("Freigegeben"));
    renderDetail();

    await user.click(await screen.findByTestId("goal-transitions-retry"));

    expect(await screen.findByTestId("goal-transition-Freigegeben")).toBeInTheDocument();
    expect(screen.queryByTestId("goal-transitions-error")).not.toBeInTheDocument();
  });

  it("keeps an expected 403 refusal quiet (read-only pane)", async () => {
    getTransitions.mockRejectedValueOnce(apiError(403));
    renderDetail();

    await waitFor(() => expect(getTransitions).toHaveBeenCalledTimes(1));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("goal-transitions-error")).not.toBeInTheDocument();
  });

  it("keeps an expected 404 refusal quiet (no workflow configured)", async () => {
    getTransitions.mockRejectedValueOnce(apiError(404));
    renderDetail();

    await waitFor(() => expect(getTransitions).toHaveBeenCalledTimes(1));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("goal-transitions-error")).not.toBeInTheDocument();
  });
});
