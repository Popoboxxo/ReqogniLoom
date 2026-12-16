/**
 * Smoke tests for ReviewsView (REQ-144 Review/Approval UI).
 *
 * req_id: REQ-144
 *
 * Verifies:
 *   - Loading state while the review queue is in-flight
 *   - Review list renders titles for requirements returned by the
 *     `?status=in_review` filtered list endpoint
 *   - Empty state when no requirement is in_review
 *   - Selecting a requirement loads its allowed transitions and enables
 *     Approve/Reject only when the corresponding move is allowed
 *   - Approve calls the transition mutation with the resolved target state
 *   - A missing-role (403) error on Approve surfaces via role="alert"
 *   - A required change_reason blocks the transition client-side
 *
 * Uses QueryClientProvider (useReviewsData — TanStack Query). No routing
 * required (ReviewsView does not use useParams/useNavigate).
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";

// ---------------------------------------------------------------------------
// Module mocks (must precede component import)
// ---------------------------------------------------------------------------

vi.mock("../../api/requirements");
vi.mock("../../context/WorkspaceContext");
vi.mock("../../api/workflow-transitions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/workflow-transitions")>();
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
// Stub the aggregate count wrapper (#1193): unmocked it calls the real axios
// client, which makes an unwanted network request in jsdom. A bare vi.fn()
// leaves the badge hidden, which is irrelevant to these tests.
vi.mock("../../api/reviews", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/reviews")>();
  return { ...actual, reviewsApi: { listPendingCount: vi.fn() } };
});
vi.mock("react-i18next", async () => {
  // Plan C / T-C4-3 asserts on real copy (the typed empty-state prompt), so
  // translation now mirrors i18next's real resolution order: a key present in
  // the English bundle wins over the call's inline default, and the default is
  // only used when the key is absent (e.g. `reviews.type.goal`).
  const en = (await import("../../i18n/locales/en.json")).default as Record<string, unknown>;
  const lookup = (key: string): unknown =>
    key
      .split(".")
      .reduce<unknown>(
        (node, part) =>
          node !== null && typeof node === "object"
            ? (node as Record<string, unknown>)[part]
            : undefined,
        en
      );
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string => {
    const options = typeof fallbackOrOptions === "object" ? fallbackOrOptions : undefined;
    const template = lookup(key);
    if (typeof template !== "string") {
      return typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
    }
    return template.replace(/\{\{(\w+)\}\}/g, (match, name: string) =>
      options?.[name] === undefined ? match : String(options[name])
    );
  };
  return { useTranslation: () => ({ t }) };
});

import * as requirementsModule from "../../api/requirements";
import * as workspaceContext from "../../context/WorkspaceContext";
import { workflowTransitionsApi, type WorkflowArtifactType } from "../../api/workflow-transitions";
import { ForbiddenError } from "../../api/errors";

import ReviewsView from "./ReviewsView";
import { DIFF_KIND } from "./ReviewDetailPane";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const MOCK_WORKSPACE = { id: "ws-rev-001", name: "Review WS", preset: "extended" };

const MOCK_REQUIREMENTS = [
  {
    id: "req-001",
    workspace_id: "ws-rev-001",
    title: "Brake-by-wire latency budget",
    description: "The system shall...",
    category: "functional",
    status: "in_review",
    version: 2,
    uid: "SyReq-001",
    created_at: "2026-06-01T00:00:00Z",
    updated_at: "2026-06-02T00:00:00Z",
  },
  {
    id: "req-002",
    workspace_id: "ws-rev-001",
    title: "Sensor fusion accuracy",
    description: "The system shall...",
    category: "functional",
    status: "in_review",
    version: 1,
    uid: "SyReq-002",
    created_at: "2026-06-01T00:00:00Z",
    updated_at: "2026-06-02T00:00:00Z",
  },
];

const TRANSITIONS_APPROVE_AND_REJECT = {
  current_state: "in_review",
  states: ["draft", "in_review", "approved", "deprecated"],
  allowed_transitions: [
    { target_state: "approved", requires_change_reason: true, signature_gate: false },
    { target_state: "draft", requires_change_reason: true, signature_gate: false },
  ],
};

// ---------------------------------------------------------------------------
// Render helper
// ---------------------------------------------------------------------------

const renderReviewsView = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ReviewsView />
    </QueryClientProvider>
  );
};

describe("ReviewsView (REQ-144 smoke tests)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: MOCK_WORKSPACE,
    } as any);
  });

  it("[REQ-144] shows loading status while the review queue is in-flight", () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockReturnValue(new Promise(() => {}));

    renderReviewsView();

    expect(screen.getByRole("status")).toBeInTheDocument();
  });

  it("[REQ-144] renders requirement titles after the list resolves", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    expect(screen.getByText("Sensor fusion accuracy")).toBeInTheDocument();

    // Verifies the status filter was actually passed through to the API.
    expect(requirementsModule.requirementsApi.list).toHaveBeenCalledWith("ws-rev-001", "in_review");
  });

  it("[REQ-144] renders empty state when nothing is in_review", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as any);

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByTestId("reviews-empty")).toBeInTheDocument();
    });
  });

  it("[REQ-144] selecting a requirement loads transitions and enables Approve/Reject", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue(
      TRANSITIONS_APPROVE_AND_REJECT as any
    );
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));

    await waitFor(() => {
      expect(screen.getByTestId("review-approve-btn")).not.toBeDisabled();
    });
    expect(screen.getByTestId("review-reject-btn")).not.toBeDisabled();
  });

  it("[REQ-144] Approve is disabled when the caller lacks the approver role (transition absent)", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    // Only the reject move (in_review -> draft) is allowed for this caller.
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue({
      current_state: "in_review",
      states: ["draft", "in_review", "approved", "deprecated"],
      allowed_transitions: [
        { target_state: "draft", requires_change_reason: true, signature_gate: false },
      ],
    } as any);
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));

    await waitFor(() => {
      expect(screen.getByTestId("review-reject-btn")).not.toBeDisabled();
    });
    expect(screen.getByTestId("review-approve-btn")).toBeDisabled();
  });

  it("[REQ-144] blocks Approve client-side when change_reason is required but empty", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue(
      TRANSITIONS_APPROVE_AND_REJECT as any
    );
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));
    await waitFor(() => {
      expect(screen.getByTestId("review-approve-btn")).not.toBeDisabled();
    });

    await user.click(screen.getByTestId("review-approve-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("review-action-error")).toBeInTheDocument();
    });
    expect(requirementsModule.requirementsApi.transition).not.toHaveBeenCalled();
  });

  it("[REQ-144] surfaces a 403 ForbiddenError from Approve as an inline alert", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue(
      TRANSITIONS_APPROVE_AND_REJECT as any
    );
    vi.mocked(requirementsModule.requirementsApi.transition).mockRejectedValue(
      new ForbiddenError("Missing approver role")
    );
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));
    await waitFor(() => {
      expect(screen.getByTestId("review-approve-btn")).not.toBeDisabled();
    });

    await user.type(screen.getByTestId("review-change-reason-input"), "Looks good");
    await user.click(screen.getByTestId("review-approve-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("review-action-error")).toHaveTextContent("Missing approver role");
    });
  });

  it("[REQ-144] Approve opens the signature dialog when the transition has signature_gate", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue({
      current_state: "in_review",
      states: ["draft", "in_review", "approved", "deprecated"],
      allowed_transitions: [
        { target_state: "approved", requires_change_reason: true, signature_gate: true },
        { target_state: "draft", requires_change_reason: true, signature_gate: false },
      ],
    } as any);
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));
    await waitFor(() => {
      expect(screen.getByTestId("review-approve-btn")).not.toBeDisabled();
    });

    await user.click(screen.getByTestId("review-approve-btn"));

    // The gated transition must NOT be posted directly — it waits for the
    // signature dialog to collect a credential first.
    expect(requirementsModule.requirementsApi.transition).not.toHaveBeenCalled();
    expect(screen.getByTestId("signature-dialog")).toBeInTheDocument();
  });

  it("[REQ-144] confirming the signature dialog posts the transition with the credential", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue({
      current_state: "in_review",
      states: ["draft", "in_review", "approved", "deprecated"],
      allowed_transitions: [
        { target_state: "approved", requires_change_reason: false, signature_gate: true },
        { target_state: "draft", requires_change_reason: true, signature_gate: false },
      ],
    } as any);
    vi.mocked(requirementsModule.requirementsApi.transition).mockResolvedValue({
      id: "req-001",
      previous_state: "in_review",
      new_state: "approved",
      requirement: MOCK_REQUIREMENTS[0],
    } as any);
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));
    await waitFor(() => {
      expect(screen.getByTestId("review-approve-btn")).not.toBeDisabled();
    });
    await user.click(screen.getByTestId("review-approve-btn"));

    await user.type(screen.getByTestId("signature-dialog-credential-input"), "s3cr3t");
    await user.click(screen.getByTestId("signature-dialog-submit"));

    await waitFor(() => {
      expect(requirementsModule.requirementsApi.transition).toHaveBeenCalledWith(
        "req-001",
        "approved",
        "",
        "s3cr3t"
      );
    });
    await waitFor(() => {
      expect(screen.queryByTestId("signature-dialog")).not.toBeInTheDocument();
    });
  });

  it("[REQ-144] renders the workflow history in the History tab", async () => {
    vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
      count: 2,
      next: null,
      previous: null,
      results: MOCK_REQUIREMENTS,
    } as any);
    vi.mocked(requirementsModule.requirementsApi.getTransitions).mockResolvedValue(
      TRANSITIONS_APPROVE_AND_REJECT as any
    );
    vi.mocked(requirementsModule.requirementsApi.getWorkflowHistory).mockResolvedValue([
      {
        id: "hist-1",
        from_state: "draft",
        to_state: "in_review",
        actor: "alice",
        change_reason: "ready for review",
        transitioned_at: "2026-06-01T10:00:00Z",
        sealed: false,
      },
    ] as any);
    const user = userEvent.setup();

    renderReviewsView();

    await waitFor(() => {
      expect(screen.getByText("Brake-by-wire latency budget")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("review-list-item-req-001"));
    await user.click(screen.getByTestId("review-detail-tab-history"));

    await waitFor(() => {
      expect(screen.getByTestId("review-history-entry-hist-1")).toBeInTheDocument();
    });
    expect(screen.getByText("draft → in_review")).toBeInTheDocument();
  });

  // Issue #372: Goal/MainGoal were missing from the Reviews UI's type filter
  // entirely, so their 30 pending items never loaded even though the
  // backend (review.list_pending / WorkflowItemState) tracks them fine.
  describe("[#372] Goal/MainGoal type filter", () => {
    it("offers Goal and Main Goal as selectable review types", async () => {
      vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
        count: 0,
        next: null,
        previous: null,
        results: [],
      } as any);

      renderReviewsView();

      await waitFor(() => {
        expect(screen.getByTestId("reviews-type-select")).toBeInTheDocument();
      });
      expect(screen.getByRole("option", { name: "Goal" })).toBeInTheDocument();
      expect(screen.getByRole("option", { name: "Main Goal" })).toBeInTheDocument();
    });

    it("loads pending Goal items from /goals/ filtered by the Entwurf state, not in_review", async () => {
      vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
        count: 0,
        next: null,
        previous: null,
        results: [],
      } as any);
      vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue([
        { id: "goal-001", title: "Reduce onboarding time", version: 1 },
      ] as any);
      const user = userEvent.setup();

      renderReviewsView();

      await waitFor(() => {
        expect(screen.getByTestId("reviews-type-select")).toBeInTheDocument();
      });
      await user.selectOptions(screen.getByTestId("reviews-type-select"), "goal");

      await waitFor(() => {
        expect(screen.getByText("Reduce onboarding time")).toBeInTheDocument();
      });
      expect(workflowTransitionsApi.listByStatus).toHaveBeenCalledWith(
        "goal",
        "ws-rev-001",
        "Entwurf"
      );
    });

    it("loads pending MainGoal items from /main-goals/ filtered by the Entwurf state", async () => {
      vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
        count: 0,
        next: null,
        previous: null,
        results: [],
      } as any);
      vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue([
        { id: "mgoal-001", title: "Unified onboarding vision", version: 1 },
      ] as any);
      const user = userEvent.setup();

      renderReviewsView();

      await waitFor(() => {
        expect(screen.getByTestId("reviews-type-select")).toBeInTheDocument();
      });
      await user.selectOptions(screen.getByTestId("reviews-type-select"), "main-goal");

      await waitFor(() => {
        expect(screen.getByText("Unified onboarding vision")).toBeInTheDocument();
      });
      expect(workflowTransitionsApi.listByStatus).toHaveBeenCalledWith(
        "main-goal",
        "ws-rev-001",
        "Entwurf"
      );
    });
  });

  // Plan C / T-C4-3: the detail pane's empty prompt hardcoded "Anforderung…"
  // (German) / "a requirement" (English) for every entity type, so an ADR
  // queue asked the user to pick a requirement.
  describe("[#2218] empty detail pane", () => {
    it("renders no detail pane at all before a row is selected", async () => {
      vi.mocked(requirementsModule.requirementsApi.list).mockResolvedValue({
        count: 0,
        next: null,
        previous: null,
        results: [],
      } as any);
      vi.mocked(workflowTransitionsApi.listByStatus).mockResolvedValue([] as any);

      renderReviewsView();

      await waitFor(() => {
        expect(screen.getByTestId("reviews-type-select")).toBeInTheDocument();
      });

      // The old typed placeholder ("select an ADR…") is gone by design: the
      // queue now runs at full width until a row is chosen.
      expect(screen.queryByTestId("review-detail-empty")).not.toBeInTheDocument();
      expect(document.querySelector('[data-testid="splitview-detail"]')).toBeNull();
    });
  });
});

// Independent reference list of every `WorkflowArtifactType`. Typing the map
// as `Record<WorkflowArtifactType, true>` makes TypeScript fail the test
// typecheck when a member is added to the union without updating this list.
const WORKFLOW_ARTIFACT_TYPES: Record<WorkflowArtifactType, true> = {
  requirement: true,
  need: true,
  adr: true,
  "test-case": true,
  risk: true,
  issue: true,
  architecture: true,
  icd: true,
  glossary: true,
  diagram: true,
  goal: true,
  "main-goal": true,
  "change-request": true,
  "test-plan": true,
};

describe("ReviewDetailPane DIFF_KIND exhaustiveness", () => {
  const allTypes = Object.keys(WORKFLOW_ARTIFACT_TYPES) as WorkflowArtifactType[];

  it("maps every workflow artifact type (no missing or extra keys)", () => {
    expect(Object.keys(DIFF_KIND).sort()).toEqual([...allTypes].sort());
  });

  it("has an explicit entry for every type (null, never undefined)", () => {
    for (const type of allTypes) {
      expect(Object.prototype.hasOwnProperty.call(DIFF_KIND, type)).toBe(true);
      expect(DIFF_KIND[type]).not.toBeUndefined();
    }
  });

  it("marks change-request and test-plan explicitly as null (no diff contract)", () => {
    expect(DIFF_KIND["change-request"]).toBeNull();
    expect(DIFF_KIND["test-plan"]).toBeNull();
  });

  it("keeps the existing non-diff type mappings unchanged", () => {
    expect(DIFF_KIND.requirement).toBe("requirement");
    expect(DIFF_KIND.need).toBe("stakeholderNeed");
    expect(DIFF_KIND.adr).toBe("adr");
    expect(DIFF_KIND["test-case"]).toBe("testCase");
    expect(DIFF_KIND.risk).toBe("risk");
    expect(DIFF_KIND.issue).toBe("issue");
    expect(DIFF_KIND.architecture).toBe("architecture");
    expect(DIFF_KIND.icd).toBe("icd");
    expect(DIFF_KIND.glossary).toBe("glossary");
    expect(DIFF_KIND.diagram).toBe("diagram");
    expect(DIFF_KIND.goal).toBe("goal");
    expect(DIFF_KIND["main-goal"]).toBe("mainGoal");
  });
});
