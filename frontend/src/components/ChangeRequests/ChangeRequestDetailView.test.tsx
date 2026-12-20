/**
 * Plan S6.5 / S6.4 — ChangeRequestDetailView.
 *
 * Pins the *response→state* mapping and the role matrix, because both are
 * contracts an approver acts on:
 *
 *   - `latest_analysis` pending / running / failed / completed+stale select
 *     visibly different regions (`cr-impact-state-*`), and `failed` names the
 *     run's own reason instead of a generic apology;
 *   - a 404 (which the server also returns for a foreign workspace, spec §4.7
 *     AC-22) renders `not-found` — **never** `forbidden`, so the page cannot be
 *     used as an existence oracle;
 *   - a 403 renders `forbidden`;
 *   - write controls are disabled **with a reason that names the missing role**
 *     (viewer vs approver) and, on top, the fact that the analysis write
 *     endpoint is not exposed yet;
 *   - the addendum refuses to save without the audited justification.
 *
 * i18n is stubbed with the key echo (+ `{{placeholder}}` interpolation) so the
 * assertions read the key that was used, not a translated string.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown): string => {
      if (typeof opts === "string") return opts;
      if (opts && typeof opts === "object") {
        const o = opts as Record<string, unknown>;
        if (typeof o.code === "string") return `${key}:${o.code}`;
        if (typeof o.reason === "string") return `${key}:${o.reason}`;
        if (typeof o.covered !== "undefined") return `${key}:${o.covered}/${o.total}`;
        if (typeof o.shown !== "undefined") return `${key}:${o.shown}/${o.total}`;
        if (typeof o.count === "number") return `${key}:${o.count}`;
        if (typeof o.index !== "undefined") return `${key}:${o.index}`;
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
    setFindingDisposition: vi.fn(),
    setChainDisposition: vi.fn(),
    adoptFinding: vi.fn(),
    waiveTruncatedImpact: vi.fn(),
  },
}));

const auth = vi.hoisted(() => ({
  roles: ["editor"] as string[],
  userId: "user-1" as string | null,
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
  ImpactFinding,
  ImpactLatestAnalysis,
} from "../../api/change-requests";
import { ApiRequestError } from "../../api/errors";
import { ForbiddenError } from "../../api/errors";
import { ChangeRequestDetailView } from "./ChangeRequestDetailView";

const CR_ID = "cr-1";
const api = vi.mocked(changeRequestsApi);

function makeAnalysis(over: Partial<ImpactLatestAnalysis> = {}): ImpactLatestAnalysis {
  return {
    id: "run-1",
    status: "completed",
    finished_at: "2026-11-28T10:00:00Z",
    algorithm_version: "v1",
    truncated: false,
    llm_used: false,
    stale: false,
    ...over,
  };
}

function makeDetail(over: Partial<ChangeRequest> = {}): ChangeRequest {
  return {
    id: CR_ID,
    workspace_id: "ws-1",
    title: "Retire legacy export",
    status: "submitted",
    version: 3,
    impact_summary: "3 requirements, 1 architecture element, 2 test cases.",
    summary_run_id: "run-1",
    impact_source: "analysis",
    impact_generated_at: "2026-11-28T10:00:05Z",
    impact_assessment: "",
    impact_override_reason: "",
    change_reason: "Regulatory cleanup",
    requestor_id: "user-2",
    baseline_id: null,
    ...over,
  };
}

function makeContext(over: Partial<ChangeRequestImpactContext> = {}): ChangeRequestImpactContext {
  const finding: ImpactFinding = {
    id: "finding-row-1",
    artifact_id: "finding-1",
    entity_id: "entity-2",
    entity_type: "TestCase",
    uid: "TC-12",
    title: "Export test",
    hop_distance: 1,
    weight: 0.9,
    severity: "blocking",
    origin: "deterministic",
    via_link_types: ["verifies"],
    chains: [],
    disposition: "open",
    effective_disposition: "open",
    version: 1,
    gate_open: true,
    inherited_from_run_id: null,
    rationale: "",
  };
  return {
    contract_version: 1,
    change_request: {
      id: CR_ID,
      title: "Retire legacy export",
      status: "submitted",
      change_reason: "Regulatory cleanup",
      impact_source: "analysis",
      baseline_id: null,
    },
    affected_items: [
      {
        artifact_id: "a-1",
        entity_id: "e-1",
        entity_type: "Requirement",
        uid: "REQ-L1-007",
        title: "Export must be CSV",
        status: "approved",
        lock_version: 4,
        revision: 3,
        change_action: "modify",
        version_before: 3,
        version_after: null,
        state_before: null,
        state_after: null,
        removed_reason: null,
      },
    ],
    policy: {
      effective: { "change_impact.trigger": "manual", "change_impact.max_depth": 4 },
      source: { "change_impact.trigger": "workspace", "change_impact.max_depth": "default" },
    },
    latest_analysis: makeAnalysis(),
    findings: [finding],
    findings_count: 1,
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
    coverage: { requirements_affected: 1, covered: 1, uncovered: 0, uncovered_ids: [] },
    test_evidence: {
      linked_test_cases: 2,
      last_run_status: "passed",
      aggregation: "latest_completed_run",
    },
    audit_findings: [],
    baseline: null,
    warnings: [],
    ...over,
  };
}

function renderView(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={[`/change-requests/${CR_ID}`]}>
      <Routes>
        <Route path="/change-requests/:id" element={<ChangeRequestDetailView />} />
      </Routes>
    </MemoryRouter>
  );
}

async function prime(
  context: ChangeRequestImpactContext,
  detail: ChangeRequest = makeDetail()
): Promise<void> {
  api.get.mockResolvedValue(detail);
  api.getImpactContext.mockResolvedValue(context);
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.roles = ["editor"];
  auth.userId = "user-1";
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("ChangeRequestDetailView — run states", () => {
  it("renders the pending state of a queued analysis", async () => {
    await prime(makeContext({ latest_analysis: makeAnalysis({ status: "pending" }) }));
    renderView();

    expect(await screen.findByTestId("cr-impact-state-pending")).toBeInTheDocument();
    expect(screen.queryByTestId("cr-impact-state-completed")).toBeNull();
  });

  it("renders the running state with a refresh affordance", async () => {
    await prime(makeContext({ latest_analysis: makeAnalysis({ status: "running" }) }));
    renderView();

    expect(await screen.findByTestId("cr-impact-state-running")).toBeInTheDocument();
    expect(screen.getByTestId("cr-impact-refresh")).toBeEnabled();
  });

  it("renders the stale state and offers a restart", async () => {
    await prime(makeContext({ latest_analysis: makeAnalysis({ stale: true }) }));
    renderView();

    expect(await screen.findByTestId("cr-impact-state-stale")).toBeInTheDocument();
    expect(screen.getByTestId("cr-impact-analyze")).toHaveTextContent("changeRequests.run.restart");
  });

  it("renders the failed state with the run's own reason", async () => {
    await prime(makeContext({ latest_analysis: makeAnalysis({ status: "failed" }) }));
    api.getImpactRun.mockResolvedValue({
      id: "run-1",
      error: "graph traversal exceeded the node cap",
    } as never);
    renderView();

    const failed = await screen.findByTestId("cr-impact-run-failed");
    await waitFor(() => expect(failed).toHaveTextContent("graph traversal exceeded the node cap"));
  });
});

describe("ChangeRequestDetailView — read fences", () => {
  it("maps a 404 (also returned for a foreign workspace) to not-found, never forbidden", async () => {
    const notFound = new ApiRequestError({ status: 404, code: "NOT_FOUND" });
    api.get.mockRejectedValue(notFound);
    api.getImpactContext.mockRejectedValue(notFound);
    renderView();

    expect(await screen.findByTestId("change-request-not-found")).toBeInTheDocument();
    expect(screen.queryByTestId("change-request-forbidden")).toBeNull();
  });

  /*
   * Issue #2299 — the old not-found branch rendered <EmptyState>, whose title
   * is a <p>: an unknown id produced a page with zero headings. The route IS
   * the whole screen, so the state has to own the single <h1>.
   */
  it("test_2299_change_request_detail_unknown_id_renders_h1", async () => {
    const notFound = new ApiRequestError({ status: 404, code: "NOT_FOUND" });
    api.get.mockRejectedValue(notFound);
    api.getImpactContext.mockRejectedValue(notFound);
    const { container } = renderView();

    expect(await screen.findByTestId("artifact-not-found-page")).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "changeRequests.notFoundTitle",
      })
    ).toBeInTheDocument();
    expect(screen.getByTestId("artifact-not-found-back")).toHaveAttribute("href", "/reviews");
  });

  it("maps a 403 to forbidden", async () => {
    api.get.mockRejectedValue(new ForbiddenError());
    api.getImpactContext.mockRejectedValue(new ForbiddenError());
    renderView();

    expect(await screen.findByTestId("change-request-forbidden")).toBeInTheDocument();
  });
});

describe("ChangeRequestDetailView — role matrix", () => {
  it("viewer: write controls are absent and name the missing role", async () => {
    auth.roles = ["viewer"];
    await prime(makeContext());
    renderView();

    await screen.findByTestId("change-request-detail");
    // No write affordance is rendered at all for a viewer...
    expect(screen.queryByTestId("cr-impact-finding-dispose-toggle")).toBeNull();
    expect(screen.queryByTestId("cr-impact-adopt-finding")).toBeNull();
    // ...and the reason names the role instead of hiding the capability.
    expect(screen.getByTestId("cr-impact-dispose-reason")).toHaveTextContent(
      "changeRequests.gate.dispose"
    );
    expect(screen.getByTestId("cr-impact-adopt-reason")).toHaveTextContent(
      "changeRequests.gate.adopt"
    );
    expect(screen.getByTestId("cr-impact-analyze-reason")).toHaveTextContent(
      "changeRequests.gate.analyze"
    );
  });

  it("editor: adopt is enabled, disposition stays approver-only, analysis unwired", async () => {
    auth.roles = ["editor"];
    await prime(makeContext());
    renderView();

    await screen.findByTestId("change-request-detail");
    expect(screen.getByTestId("cr-impact-adopt-finding")).toBeEnabled();
    expect(screen.queryByTestId("cr-impact-finding-dispose-toggle")).toBeNull();
    expect(screen.getByTestId("cr-impact-dispose-reason")).toHaveTextContent(
      "changeRequests.gate.dispose"
    );
    expect(screen.getByTestId("cr-impact-analyze-reason")).toHaveTextContent(
      "changeRequests.gate.analyzeUnwired"
    );
  });

  it("approver: disposition is enabled, adopt stays editor-only", async () => {
    auth.roles = ["approver"];
    await prime(makeContext());
    renderView();

    await screen.findByTestId("change-request-detail");
    expect(screen.getByTestId("cr-impact-finding-dispose-toggle")).toBeEnabled();
    expect(screen.queryByTestId("cr-impact-adopt-finding")).toBeNull();
    expect(screen.getByTestId("cr-impact-adopt-reason")).toHaveTextContent(
      "changeRequests.gate.adopt"
    );
    expect(screen.getByTestId("cr-impact-force-reason")).toHaveTextContent(
      "changeRequests.gate.analyzeUnwired"
    );
  });

  it("editor: force names the approver role", async () => {
    auth.roles = ["editor"];
    await prime(makeContext());
    renderView();

    await screen.findByTestId("change-request-detail");
    expect(screen.getByTestId("cr-impact-force-reason")).toHaveTextContent(
      "changeRequests.gate.force"
    );
  });

  it("warns when the requestor is the current user", async () => {
    auth.userId = "user-2";
    await prime(makeContext());
    renderView();

    expect(await screen.findByTestId("change-request-self-approval-hint")).toBeInTheDocument();
  });
});

describe("ChangeRequestDetailView — dispositions and adoption (S5.6)", () => {
  it("saves an accepted finding disposition and refetches", async () => {
    const user = userEvent.setup();
    auth.roles = ["approver"];
    await prime(makeContext());
    api.setFindingDisposition.mockResolvedValue({} as never);
    renderView();

    await user.click(await screen.findByTestId("cr-impact-finding-dispose-toggle"));
    await user.selectOptions(
      screen.getByTestId("cr-impact-finding-disposition-select"),
      "accepted"
    );
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));

    await waitFor(() =>
      expect(api.setFindingDisposition).toHaveBeenCalledWith(CR_ID, "finding-row-1", {
        disposition: "accepted",
        note: "",
        expected_version: 1,
      })
    );
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    expect(await screen.findByTestId("cr-impact-status-region")).toHaveTextContent(
      "changeRequests.findings.dispositionSaved"
    );
  });

  it("requires a note for mitigated and does not call the API", async () => {
    const user = userEvent.setup();
    auth.roles = ["approver"];
    await prime(makeContext());
    renderView();

    await user.click(await screen.findByTestId("cr-impact-finding-dispose-toggle"));
    await user.selectOptions(
      screen.getByTestId("cr-impact-finding-disposition-select"),
      "mitigated"
    );
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));

    expect(await screen.findByTestId("cr-impact-write-validation")).toHaveTextContent(
      "changeRequests.findings.noteRequired"
    );
    expect(api.setFindingDisposition).not.toHaveBeenCalled();
  });

  it("maps a 412 stale If-Match to its own copy (not CONFLICT)", async () => {
    const user = userEvent.setup();
    auth.roles = ["approver"];
    await prime(makeContext());
    api.setFindingDisposition.mockRejectedValue(
      new ApiRequestError({ status: 412, code: "PRECONDITION_FAILED" })
    );
    renderView();

    await user.click(await screen.findByTestId("cr-impact-finding-dispose-toggle"));
    await user.selectOptions(
      screen.getByTestId("cr-impact-finding-disposition-select"),
      "accepted"
    );
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));

    const alert = await screen.findByTestId("cr-impact-write-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("changeRequests.errors.PRECONDITION_FAILED");
  });

  it("maps a 409 CONFLICT to the conflict copy", async () => {
    const user = userEvent.setup();
    auth.roles = ["approver"];
    await prime(makeContext());
    api.setFindingDisposition.mockRejectedValue(
      new ApiRequestError({ status: 409, code: "CONFLICT" })
    );
    renderView();

    await user.click(await screen.findByTestId("cr-impact-finding-dispose-toggle"));
    await user.selectOptions(
      screen.getByTestId("cr-impact-finding-disposition-select"),
      "accepted"
    );
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));

    expect(await screen.findByTestId("cr-impact-write-error")).toHaveTextContent(
      "changeRequests.errors.CONFLICT"
    );
  });

  it("adopts after a confirm and reports the idempotent 200", async () => {
    const user = userEvent.setup();
    auth.roles = ["editor"];
    await prime(makeContext());
    api.adoptFinding.mockResolvedValue({ created: false } as never);
    renderView();

    await user.click(await screen.findByTestId("cr-impact-adopt-finding"));
    expect(await screen.findByTestId("cr-impact-adopt-confirm")).toBeInTheDocument();
    await user.click(screen.getByTestId("cr-impact-adopt-confirm-confirm"));

    await waitFor(() => expect(api.adoptFinding).toHaveBeenCalledWith(CR_ID, "finding-row-1", 3));
    expect(await screen.findByTestId("cr-impact-status-region")).toHaveTextContent(
      "changeRequests.findings.adoptAlready"
    );
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  });

  it("clears a chain override back to inherit (disposition: null)", async () => {
    const user = userEvent.setup();
    auth.roles = ["approver"];
    const chain = {
      id: "chain-row-1",
      path_hash: "hash-1",
      weight: 0.9,
      path: [
        {
          artifact_id: "hop-1",
          uid: "REQ-L1-007",
          title: "Export must be CSV",
          link_type: "verifies",
          direction: "incoming",
          suspect: false,
          weight: 1,
        },
      ],
      disposition: "accepted" as const,
      effective_disposition: "accepted" as const,
      version: 4,
      inherited_from_run_id: null,
    };
    await prime(
      makeContext({
        findings: [
          {
            id: "finding-row-1",
            artifact_id: "finding-1",
            entity_id: "entity-2",
            entity_type: "TestCase",
            uid: "TC-12",
            title: "Export test",
            hop_distance: 1,
            weight: 0.9,
            severity: "blocking",
            origin: "deterministic",
            via_link_types: ["verifies"],
            chains: [chain],
            disposition: "open",
            effective_disposition: "open",
            version: 1,
            gate_open: true,
            inherited_from_run_id: null,
            rationale: "",
          },
        ],
      })
    );
    api.setChainDisposition.mockResolvedValue({} as never);
    renderView();

    await user.click(await screen.findByTestId("cr-impact-chain-toggle"));
    await user.click(screen.getByTestId("cr-impact-chain-dispose-toggle"));
    // "inherit" is the default option for an override that is being cleared.
    await user.selectOptions(screen.getByTestId("cr-impact-chain-disposition-select"), "inherit");
    await user.click(screen.getByTestId("cr-impact-chain-disposition-save"));

    await waitFor(() =>
      expect(api.setChainDisposition).toHaveBeenCalledWith(CR_ID, "chain-row-1", {
        disposition: null,
        note: "",
        expected_version: 4,
      })
    );
  });
});

describe("ChangeRequestDetailView — audit regressions (M-1594…M-1597)", () => {
  // M-1594 + M-1596: an action refetch races the route's own reload. A late
  // response for CR A must neither overwrite CR B's view nor announce the
  // refresh as successful.
  it("a superseded action refetch neither overwrites the new CR nor announces success", async () => {
    const user = userEvent.setup();
    const detailA = makeDetail({ title: "CR A" });
    const detailB = makeDetail({ id: "cr-2", title: "CR B" });
    const contextB = makeContext({
      change_request: { ...makeContext().change_request, id: "cr-2", title: "CR B" },
    });
    let resolveRefresh!: (value: ChangeRequest) => void;
    const refreshPromise = new Promise<ChangeRequest>((resolve) => {
      resolveRefresh = resolve;
    });
    api.get
      .mockResolvedValueOnce(detailA)
      .mockReturnValueOnce(refreshPromise)
      .mockResolvedValue(detailB);
    api.getImpactContext
      .mockResolvedValueOnce(makeContext())
      .mockResolvedValueOnce(makeContext())
      .mockResolvedValue(contextB);

    render(
      <MemoryRouter initialEntries={[`/change-requests/${CR_ID}`]}>
        <Link to="/change-requests/cr-2" data-testid="goto-cr-2">
          B
        </Link>
        <Routes>
          <Route path="/change-requests/:id" element={<ChangeRequestDetailView />} />
        </Routes>
      </MemoryRouter>
    );

    await screen.findByTestId("change-request-detail");
    expect(screen.getByTestId("change-request-header")).toHaveTextContent("CR A");

    // Hold A's refresh open, then navigate to B while it is still in flight.
    await user.click(screen.getByTestId("cr-impact-refresh"));
    await user.click(screen.getByTestId("goto-cr-2"));
    await waitFor(() =>
      expect(screen.getByTestId("change-request-header")).toHaveTextContent("CR B")
    );

    await act(async () => {
      resolveRefresh(detailA);
      await refreshPromise;
    });

    // The late A payload must not overwrite B's header ...
    expect(screen.getByTestId("change-request-header")).toHaveTextContent("CR B");
    // ... and the superseded refresh must not announce a success it never had.
    expect(screen.queryByTestId("cr-impact-status-region")).toBeNull();
  });

  // M-1595: the workflow status is a machine value; it must never reach the
  // DOM untranslated (i18n is stubbed with the key echo in this file).
  it("renders the workflow status through its translated label", async () => {
    await prime(makeContext());
    renderView();

    const status = await screen.findByTestId("change-request-status");
    expect(status).toHaveTextContent("workflowStatus.submitted");
    expect(status).not.toHaveTextContent(/^submitted$/);
    expect(screen.getByTestId("change-request-header")).toHaveTextContent(
      "workflowStatus.submitted"
    );
    // The raw machine value stays on the same element as a
    // locale-independent contract (E2E asserts it instead of the label).
    expect(status).toHaveAttribute("data-status", "submitted");
  });

  it("keeps data-status raw while the badge shows the translated label", async () => {
    await prime(
      makeContext({
        change_request: { ...makeContext().change_request, status: "under_review" },
      })
    );
    renderView();

    const status = await screen.findByTestId("change-request-status");
    // Machine value: exactly the wire token, never the label.
    expect(status).toHaveAttribute("data-status", "under_review");
    // Visible text: the translated label (key echo under this stub).
    expect(status).toHaveTextContent("workflowStatus.underReview");
    expect(status).not.toHaveTextContent("under_review");
  });

  // M-1597: after an action the focus must land on the affected section
  // heading, not stay on the (re-rendered) trigger.
  it("moves focus to the run heading after a successful refresh", async () => {
    const user = userEvent.setup();
    await prime(makeContext({ latest_analysis: makeAnalysis({ status: "running" }) }));
    renderView();

    await user.click(await screen.findByTestId("cr-impact-refresh"));

    await waitFor(() => expect(document.getElementById("cr-impact-run-heading")).toHaveFocus());
    expect(await screen.findByTestId("cr-impact-status-region")).toHaveTextContent(
      "changeRequests.run.refreshed"
    );
  });
});

describe("ChangeRequestDetailView — addendum", () => {
  it("refuses to save without the audited reason", async () => {
    const user = userEvent.setup();
    await prime(makeContext());
    renderView();

    await user.click(await screen.findByTestId("change-request-addendum-toggle"));
    await user.click(screen.getByTestId("change-request-addendum-save"));

    expect(screen.getByTestId("change-request-addendum-error")).toHaveTextContent(
      "changeRequests.summary.reasonRequired"
    );
    expect(api.updateAddendum).not.toHaveBeenCalled();
  });

  it("saves the addendum and announces it", async () => {
    const user = userEvent.setup();
    await prime(makeContext());
    api.updateAddendum.mockResolvedValue(
      makeDetail({
        impact_assessment: "Manual note",
        impact_override_reason: "Reviewed with the CCB",
        impact_source: "hybrid",
      })
    );
    renderView();

    await user.click(await screen.findByTestId("change-request-addendum-toggle"));
    await user.type(screen.getByTestId("change-request-addendum-input"), "Manual note");
    await user.type(screen.getByTestId("change-request-addendum-reason"), "Reviewed with the CCB");
    await user.click(screen.getByTestId("change-request-addendum-save"));

    await waitFor(() =>
      expect(api.updateAddendum).toHaveBeenCalledWith(CR_ID, {
        impact_assessment: "Manual note",
        impact_override_reason: "Reviewed with the CCB",
      })
    );
    const status = await screen.findByTestId("cr-impact-status-region");
    expect(status).toHaveAttribute("role", "status");
    expect(status).toHaveTextContent("changeRequests.summary.saved");
    const summary = screen.getByTestId("change-request-summary");
    expect(within(summary).getByTestId("change-request-provenance")).toBeInTheDocument();
  });

  it("hides the edit affordance for a viewer but says why", async () => {
    auth.roles = ["viewer"];
    await prime(makeContext());
    renderView();

    expect(await screen.findByTestId("change-request-addendum-readonly")).toHaveTextContent(
      "changeRequests.summary.readOnly"
    );
    expect(screen.queryByTestId("change-request-addendum-toggle")).toBeNull();
  });
});
