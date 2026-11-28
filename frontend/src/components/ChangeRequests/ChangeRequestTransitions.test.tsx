/**
 * Plan S6.11 / S6.12 — CCB workflow transitions in the CR detail view.
 *
 * Pins the contract an approver acts on:
 *
 *   - the allowed moves come from `GET .../transitions/` (never a hardcoded
 *     state table) and are rendered as buttons;
 *   - a move whose `requires_change_reason` is true (per-transition OR the
 *     workspace's extended-preset policy, folded server-side, REQ-169) refuses
 *     to post without a reason;
 *   - a successful post refetches BOTH the detail/context read and the
 *     transitions (the new state has a different allowed set) and announces
 *     the result;
 *   - a 409 `CHANGE_IMPACT_MISSING` renders the mapped copy in a `role="alert"`
 *     and moves focus to the section that explains it (the run panel);
 *   - the SoD hint appears when the requestor is the current user;
 *   - a caller without editor/approver sees no action buttons and gets the
 *     missing-role explanation instead of a silent empty block.
 *
 * i18n is stubbed with the key echo, so assertions read the key that was used.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown): string => {
      if (typeof opts === "string") return opts;
      if (opts && typeof opts === "object") {
        const o = opts as Record<string, unknown>;
        if (typeof o.state === "string") return `${key}:${o.state}`;
        if (typeof o.code === "string") return `${key}:${o.code}`;
      }
      return key;
    },
    i18n: { language: "de" },
  }),
}));

vi.mock("../../api/change-requests", () => ({
  changeRequestsApi: {
    create: vi.fn(),
    get: vi.fn(),
    getImpactContext: vi.fn(),
    getImpactFindings: vi.fn(),
    getImpactRun: vi.fn(),
    updateAddendum: vi.fn(),
    getTransitions: vi.fn(),
    postTransition: vi.fn(),
  },
}));

const auth = vi.hoisted(() => ({
  roles: ["approver"] as string[],
  userId: "user-2" as string | null,
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    roles: auth.roles,
    user: auth.userId ? { id: auth.userId } : null,
  }),
}));

import { changeRequestsApi } from "../../api/change-requests";
import type {
  ChangeRequest,
  ChangeRequestImpactContext,
} from "../../api/change-requests";
import { ApiRequestError } from "../../api/errors";
import { ChangeRequestDetailView } from "./ChangeRequestDetailView";

const CR_ID = "cr-1";
const api = vi.mocked(changeRequestsApi);

function makeDetail(over: Partial<ChangeRequest> = {}): ChangeRequest {
  return {
    id: CR_ID,
    workspace_id: "ws-1",
    title: "Retire legacy export",
    status: "draft",
    version: 3,
    change_reason: "Regulatory cleanup",
    requestor_id: "user-2",
    ...over,
  };
}

function makeContext(): ChangeRequestImpactContext {
  return {
    contract_version: 1,
    change_request: {
      id: CR_ID,
      title: "Retire legacy export",
      status: "draft",
      change_reason: "Regulatory cleanup",
      impact_source: "none",
      baseline_id: null,
    },
    affected_items: [],
    policy: { effective: {}, source: {} },
    latest_analysis: null,
    findings: [],
    findings_count: 0,
    findings_page: 1,
    findings_page_size: 25,
    findings_truncated: false,
    graph_truncated: false,
    impact_stats: {
      count_by_type: {},
      blocking_count: 0,
      max_weight: 0,
      fan_out_max: 0,
      unlinked_change_set_items: 0,
    },
    coverage: { requirements_affected: 0, covered: 0, uncovered: 0, uncovered_ids: [] },
    test_evidence: { linked_test_cases: 0, last_run_status: null, aggregation: "none" },
    audit_findings: [],
    baseline: null,
    warnings: [],
  };
}

const TRANSITIONS = {
  current_state: "draft",
  states: ["draft", "submitted", "under_review", "approved", "rejected", "implemented"],
  allowed_transitions: [
    { target_state: "submitted", requires_change_reason: true, signature_gate: false },
  ],
  proposed_by: null,
  version: 7,
};

function renderView(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[`/change-requests/${CR_ID}`]}>
      <Routes>
        <Route path="/change-requests/:id" element={<ChangeRequestDetailView />} />
      </Routes>
    </MemoryRouter>,
  );
}

async function prime(
  transitions: unknown = TRANSITIONS,
  detail: ChangeRequest = makeDetail(),
): Promise<void> {
  api.get.mockResolvedValue(detail);
  api.getImpactContext.mockResolvedValue(makeContext());
  api.getTransitions.mockResolvedValue(transitions as never);
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.roles = ["approver"];
  auth.userId = "user-2";
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ChangeRequestDetailView — CCB transitions (S6.11)", () => {
  it("renders the allowed moves from the transitions response", async () => {
    await prime();
    renderView();

    expect(
      await screen.findByTestId("change-request-transition-submitted"),
    ).toBeEnabled();
    expect(screen.getByTestId("change-request-transitions")).toBeInTheDocument();
  });

  it("refuses a reason-gated move without a reason", async () => {
    const user = userEvent.setup();
    await prime();
    renderView();

    await user.click(await screen.findByTestId("change-request-transition-submitted"));
    // The reason composer opens instead of posting immediately.
    expect(screen.getByTestId("change-request-transition-reason")).toBeInTheDocument();
    expect(api.postTransition).not.toHaveBeenCalled();

    await user.click(screen.getByTestId("change-request-transition-confirm"));

    expect(screen.getByTestId("change-request-transition-reason-error")).toHaveTextContent(
      "changeRequests.transitions.reasonRequired",
    );
    expect(api.postTransition).not.toHaveBeenCalled();
  });

  it("posts with the typed reason, the workflow revision, and refetches", async () => {
    const user = userEvent.setup();
    await prime();
    api.postTransition.mockResolvedValue({
      id: "w-1",
      previous_state: "draft",
      new_state: "submitted",
    } as never);
    renderView();

    await user.click(await screen.findByTestId("change-request-transition-submitted"));
    await user.type(
      screen.getByTestId("change-request-transition-reason-input"),
      "Ready for CCB",
    );
    await user.click(screen.getByTestId("change-request-transition-confirm"));

    await waitFor(() =>
      expect(api.postTransition).toHaveBeenCalledWith(
        CR_ID,
        "submitted",
        "Ready for CCB",
        7,
      ),
    );
    // Both halves are refetched: the state changed and so did the allowed set.
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(api.getTransitions).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("change-request-transition-status")).toHaveTextContent(
      "changeRequests.transitions.done",
    );
  });

  it("posts a reason-free move immediately", async () => {
    const user = userEvent.setup();
    await prime({
      ...TRANSITIONS,
      current_state: "under_review",
      allowed_transitions: [
        { target_state: "approved", requires_change_reason: false, signature_gate: false },
      ],
    });
    api.postTransition.mockResolvedValue({
      id: "w-1",
      previous_state: "under_review",
      new_state: "approved",
    } as never);
    renderView();

    await user.click(await screen.findByTestId("change-request-transition-approved"));

    await waitFor(() =>
      expect(api.postTransition).toHaveBeenCalledWith(CR_ID, "approved", "", 7),
    );
  });

  it("maps a 409 CHANGE_IMPACT_MISSING to its copy and focuses the run anchor", async () => {
    const user = userEvent.setup();
    await prime();
    api.postTransition.mockRejectedValue(
      new ApiRequestError({ status: 409, code: "CHANGE_IMPACT_MISSING" }),
    );
    renderView();

    await user.click(await screen.findByTestId("change-request-transition-submitted"));
    await user.type(screen.getByTestId("change-request-transition-reason-input"), "submit");
    await user.click(screen.getByTestId("change-request-transition-confirm"));

    const alert = await screen.findByTestId("change-request-transition-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("changeRequests.errors.CHANGE_IMPACT_MISSING");
    await waitFor(() =>
      expect(document.getElementById("cr-impact-run-heading")).toHaveFocus(),
    );
  });

  it("keeps the SoD hint when the requestor is the current user", async () => {
    auth.userId = "user-2";
    await prime();
    renderView();

    expect(
      await screen.findByTestId("change-request-self-approval-hint"),
    ).toBeInTheDocument();
  });

  it("shows the missing-role reason instead of action buttons for a viewer", async () => {
    auth.roles = ["viewer"];
    await prime({ ...TRANSITIONS, current_state: "draft", allowed_transitions: [] });
    renderView();

    expect(
      await screen.findByTestId("change-request-transitions-none"),
    ).toHaveTextContent("changeRequests.gate.transition");
    expect(screen.queryByTestId("change-request-transition-submitted")).toBeNull();
  });

  it("degrades to an unavailable note when the transitions read fails", async () => {
    api.get.mockResolvedValue(makeDetail());
    api.getImpactContext.mockResolvedValue(makeContext());
    api.getTransitions.mockRejectedValue(new ApiRequestError({ status: 500 }));
    renderView();

    expect(
      await screen.findByTestId("change-request-transitions-unavailable"),
    ).toHaveTextContent("changeRequests.transitions.unavailable");
  });
});
