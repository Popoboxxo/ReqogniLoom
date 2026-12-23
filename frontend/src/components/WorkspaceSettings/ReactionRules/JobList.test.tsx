/**
 * Task 14 — JobList: status, counters, loop_detected, retry/cancel, progress,
 * "Regeln jetzt nachrechnen" and resume via resume_job_id.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { reactionRulesApi, type ReactionJob } from "../../../api/reaction-rules";
import type { PaginatedResponse } from "../../../types";
import { JobList } from "./JobList";

vi.mock("react-i18next", async () => {
  const { testTranslation } = await import("./test-i18n");
  return {
    useTranslation: () => ({ t: testTranslation, i18n: { language: "de" } }),
  };
});

vi.mock("../../../api/reaction-rules", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/reaction-rules")>();
  return {
    ...actual,
    reactionRulesApi: {
      list: vi.fn(),
      get: vi.fn(),
      create: vi.fn(),
      update: vi.fn(),
      remove: vi.fn(),
      validate: vi.fn(),
      dryRun: vi.fn(),
      listJobs: vi.fn(),
      retryJob: vi.fn(),
      cancelJob: vi.fn(),
      recompute: vi.fn(),
      listLog: vi.fn(),
      capabilities: vi.fn(),
    },
  };
});

function job(overrides: Partial<ReactionJob> = {}): ReactionJob {
  return {
    id: "job-1",
    rule_id: "rule-1",
    rule_name: "Rule one",
    source_artifact_id: null,
    triggered_by_id: null,
    status: "queued",
    kind: "rule",
    workspace_id: "ws-1",
    item_type: "Requirement",
    total: 0,
    changed: 0,
    skipped: 0,
    failed_count: 0,
    errors: [],
    loop_detected: false,
    resume_cursor: "",
    created_at: null,
    modified_at: null,
    ...overrides,
  };
}

function page<T>(results: T[]): PaginatedResponse<T> {
  return {
    count: results.length,
    next: null,
    previous: null,
    page_size: 25,
    max_page_size: 100,
    results,
  };
}

describe("JobList (Task 14)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reactionRulesApi.listJobs).mockResolvedValue(page<ReactionJob>([]));
  });

  it("renders status, counters, loop_detected, errors and retry/cancel actions", async () => {
    const failedJob = job({
      id: "job-retry",
      rule_name: "Severity rule",
      status: "failed",
      total: 10,
      changed: 4,
      skipped: 2,
      failed_count: 2,
      errors: [{ code: "RULE_BUDGET_EXCEEDED", detail: "too many rows" }],
      loop_detected: true,
    });
    const queuedJob = job({ id: "job-cancel", status: "queued", total: 5 });
    vi.mocked(reactionRulesApi.listJobs).mockResolvedValue(page([failedJob, queuedJob]));
    vi.mocked(reactionRulesApi.retryJob).mockResolvedValue({
      ...failedJob,
      status: "queued",
    });
    vi.mocked(reactionRulesApi.cancelJob).mockResolvedValue({
      ...queuedJob,
      status: "cancelled",
    });

    const user = userEvent.setup();
    render(
      <JobList filterWorkspaceId="ws-1" recomputeWorkspaceId="ws-1" defaultItemType="Requirement" />
    );

    const failedRow = await screen.findByTestId("reaction-job-row-job-retry");
    expect(failedRow).toHaveAttribute("data-status", "failed");
    expect(screen.getByTestId("job-status-job-retry")).toHaveTextContent("Fehlgeschlagen");
    expect(screen.getByTestId("job-total-job-retry")).toHaveTextContent("10");
    expect(screen.getByTestId("job-changed-job-retry")).toHaveTextContent("4");
    expect(screen.getByTestId("job-skipped-job-retry")).toHaveTextContent("2");
    expect(screen.getByTestId("job-failed-job-retry")).toHaveTextContent("2");
    expect(screen.getByTestId("job-loop-detected-job-retry")).toHaveTextContent("Schleife erkannt");
    expect(screen.getByTestId("job-errors-job-retry")).toHaveTextContent("too many rows");
    // Progress reflects changed + skipped + failed against the total.
    const progress = screen.getByTestId("job-progress-job-retry") as HTMLProgressElement;
    expect(progress.value).toBe(8);
    expect(progress.max).toBe(10);

    expect(screen.getByTestId("job-retry-job-retry")).toBeInTheDocument();
    expect(screen.queryByTestId("job-cancel-job-retry")).not.toBeInTheDocument();
    expect(screen.getByTestId("job-cancel-job-cancel")).toBeInTheDocument();
    expect(screen.queryByTestId("job-retry-job-cancel")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("job-retry-job-retry"));
    await waitFor(() => expect(reactionRulesApi.retryJob).toHaveBeenCalledWith("job-retry"));
    await waitFor(() =>
      expect(vi.mocked(reactionRulesApi.listJobs).mock.calls.length).toBeGreaterThan(1)
    );

    await user.click(screen.getByTestId("job-cancel-job-cancel"));
    await waitFor(() => expect(reactionRulesApi.cancelJob).toHaveBeenCalledWith("job-cancel"));
  });

  it("supports recompute with progress and resume using resume_job_id", async () => {
    const partialJob = job({
      id: "job-resume",
      kind: "workspace",
      rule_id: null,
      rule_name: null,
      status: "partial",
      total: 300,
      changed: 150,
      skipped: 5,
      failed_count: 1,
      resume_cursor: "cursor-abc",
    });
    vi.mocked(reactionRulesApi.listJobs).mockResolvedValue(page([partialJob]));
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue({
      ...partialJob,
      id: "job-queued",
      status: "queued",
    });

    const user = userEvent.setup();
    render(
      <JobList filterWorkspaceId="ws-1" recomputeWorkspaceId="ws-1" defaultItemType="Requirement" />
    );

    const progress = (await screen.findByTestId("job-progress-job-resume")) as HTMLProgressElement;
    expect(progress.value).toBe(156);
    expect(progress.max).toBe(300);
    expect(screen.getByTestId("job-progress-text-job-resume")).toHaveTextContent("156/300");

    await user.click(screen.getByTestId("job-resume-job-resume"));
    await waitFor(() =>
      expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
        workspace_id: "ws-1",
        item_type: "Requirement",
        resume_job_id: "job-resume",
      })
    );

    vi.mocked(reactionRulesApi.recompute).mockClear();
    await user.click(screen.getByTestId("recompute-now"));
    await waitFor(() =>
      expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
        workspace_id: "ws-1",
        item_type: "Requirement",
      })
    );
  });

  it("refreshes manually", async () => {
    const user = userEvent.setup();
    render(<JobList filterWorkspaceId="ws-1" recomputeWorkspaceId="ws-1" />);
    await waitFor(() => expect(reactionRulesApi.listJobs).toHaveBeenCalledTimes(1));
    await user.click(screen.getByTestId("jobs-refresh"));
    await waitFor(() => expect(reactionRulesApi.listJobs).toHaveBeenCalledTimes(2));
  });

  it("treats an active empty rule filter as zero jobs, not as no filter", async () => {
    render(<JobList ruleIds={[]} />);
    expect(await screen.findByTestId("reaction-jobs-empty")).toBeInTheDocument();
    expect(reactionRulesApi.listJobs).not.toHaveBeenCalled();
  });

  it("walks every page so matching jobs beyond page 1 are kept", async () => {
    const otherRuleJob = job({ id: "job-other", rule_id: "rule-2" });
    const matchingJob = job({ id: "job-match", rule_id: "rule-1" });
    vi.mocked(reactionRulesApi.listJobs).mockImplementation(async (params) => {
      if (params?.page === 2) return page([matchingJob]);
      return { ...page([otherRuleJob]), next: "/api/v1/reaction-rules/jobs/?page=2" };
    });

    render(<JobList filterWorkspaceId="ws-1" ruleIds={["rule-1"]} />);

    expect(await screen.findByTestId("reaction-job-row-job-match")).toBeInTheDocument();
    expect(screen.queryByTestId("reaction-job-row-job-other")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(reactionRulesApi.listJobs).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 2 })
    );
  });
});
