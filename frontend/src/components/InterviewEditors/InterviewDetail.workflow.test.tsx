/**
 * ARCH-L1-001 ReactFrontend — InterviewDetail: workflow lifecycle surface.
 *
 * Issue #2592: the interview's lifecycle was only reachable as a side effect of
 * "formalize"/"abandon" — `interview_default` had states nobody could set, and
 * the detail pane showed a badge with no way to move it. The detail pane now
 * renders `<WorkflowStatusEditor/>` fed by
 * `GET /api/v1/interviews/{id}/transitions/`, so these tests pin the wire
 * contract that surface depends on:
 *
 *   * the editor renders for a session and reports the ENGINE state (not the
 *     row's mirrored value) via `data-status`,
 *   * every `allowed_transitions` entry is offered as a menu item,
 *   * selecting one POSTs to the same `.../transitions/` route the generic
 *     entity ViewSets use — no interview-specific transition endpoint.
 *
 * Mocked one level below the component, at `api/client`, exactly like
 * `InterviewDetail.test.tsx`: the real `workflowTransitionsApi` wrapper and the
 * real `WorkflowStatusEditor` run, so a path or payload drift cannot pass here.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import "../../i18n/index";

vi.mock("../../api/client", () => ({
  extractErrorMessage: vi.fn().mockReturnValue("Error"),
  apiClient: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
  getAllPages: vi.fn().mockResolvedValue([]),
}));

import { apiClient } from "../../api/client";
import type { InterviewState } from "../../api/interviews";
import { InterviewDetail } from "./InterviewDetail";

const SESSION_ID = "11111111-1111-4111-8111-111111111111";

/** Literal `GET /interviews/{id}/state/` body for a single-kind session. */
const SINGLE_STATE = {
  id: SESSION_ID,
  status: "in_progress",
  session_kind: "single",
  phase: "elicitation",
  collected_fields: {},
  missing_fields: [{ name: "title", type: "text", choices: null }],
  grounding_snapshot: {},
  transcript: [],
  transcript_summary: "",
} as unknown as InterviewState;

/**
 * Literal `GET /interviews/{id}/transitions/` body — the `interview_default`
 * graph (`workflow/definition_store.py::_interview_transitions`): both edges are
 * editor self-service, so neither demands a change reason or a signature.
 */
const TRANSITIONS = {
  current_state: "in_progress",
  version: 1,
  states: ["in_progress", "completed", "abandoned"],
  allowed_transitions: [
    { target_state: "completed", requires_change_reason: false, signature_gate: false },
    { target_state: "abandoned", requires_change_reason: false, signature_gate: false },
  ],
  proposed_by: null,
};

function renderDetail(state: InterviewState) {
  return render(
    <MemoryRouter>
      <InterviewDetail interview={state} onChanged={vi.fn()} />
    </MemoryRouter>
  );
}

describe("InterviewDetail — workflow transitions (#2592)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(apiClient.get).mockImplementation((async (url: string) => {
      if (url.endsWith("/transitions/")) return TRANSITIONS as never;
      // Everything else the pane polls (the multi proposal readout).
      return { proposal: null } as never;
    }) as never);
    vi.mocked(apiClient.post).mockResolvedValue({} as never);
  });

  it("renders the workflow status editor for the session", async () => {
    renderDetail(SINGLE_STATE);

    expect(await screen.findByTestId("interview-workflow-status")).toBeInTheDocument();
    // The engine's state, published as the machine value so this assertion is
    // locale-independent (the visible label is translated).
    await waitFor(() =>
      expect(screen.getByTestId("workflow-current-status")).toHaveAttribute(
        "data-status",
        "in_progress"
      )
    );
    expect(apiClient.get).toHaveBeenCalledWith(`/interviews/${SESSION_ID}/transitions/`);
  });

  it("offers every allowed transition and posts the selected one", async () => {
    const user = userEvent.setup();
    renderDetail(SINGLE_STATE);

    await screen.findByTestId("interview-workflow-status");
    await user.click(await screen.findByTestId("workflow-transition-trigger"));

    expect(screen.getByTestId("workflow-transition-option-completed")).toBeInTheDocument();
    expect(screen.getByTestId("workflow-transition-option-abandoned")).toBeInTheDocument();

    await user.click(screen.getByTestId("workflow-transition-option-completed"));

    // Same route and body the generic entity ViewSets use — the engine's gates
    // run server-side, so no interview-specific payload is involved.
    expect(apiClient.post).toHaveBeenCalledWith(`/interviews/${SESSION_ID}/transitions/`, {
      target_state: "completed",
      change_reason: "",
      credential: "",
    });
  });
});
