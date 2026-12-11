/**
 * #2331 / #424 — useCoverageSummary unit test.
 *
 * One fetch feeds both the coverage traffic light and the pending-AI-review
 * note, so the hook owns the contract: summary on success, a re-query when the
 * raw view is toggled, and a silent fail-open otherwise.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

import type { RequirementCoverageReport } from "../api/requirements";
import { useCoverageSummary } from "../components/TraceabilityView/useCoverageSummary";

const coverageReport = vi.fn();
vi.mock("../api/requirements", () => ({
  requirementsApi: {
    coverageReport: (...args: unknown[]) => coverageReport(...args),
  },
}));

function report(pending = 1): RequirementCoverageReport {
  return {
    summary: {
      total: 4,
      covered: 2,
      percentage: 50.0,
      pending_ai_review: pending,
      target_ratio: 0.8,
      status_light: "warn",
      uncovered_requirement_ids: ["req-3", "req-4"],
    },
    requirements: [],
  };
}

describe("useCoverageSummary (#2331)", () => {
  beforeEach(() => {
    coverageReport.mockReset();
  });

  it("loads the summary for the workspace with the review filter off", async () => {
    coverageReport.mockResolvedValue(report());

    const { result } = renderHook(() => useCoverageSummary("ws-1"));

    await waitFor(() => expect(result.current.summary?.status_light).toBe("warn"));
    expect(result.current.summary?.target_ratio).toBe(0.8);
    expect(coverageReport).toHaveBeenCalledWith("ws-1", { includeUnreviewedAi: false });
  });

  it("re-queries the raw view when the opt-in is toggled", async () => {
    coverageReport.mockResolvedValue(report());

    const { result } = renderHook(() => useCoverageSummary("ws-1"));
    await waitFor(() => expect(result.current.summary).not.toBeNull());

    act(() => result.current.setIncludeUnreviewedAi(true));

    await waitFor(() =>
      expect(coverageReport).toHaveBeenLastCalledWith("ws-1", { includeUnreviewedAi: true })
    );
  });

  it("fails open when the coverage report errors", async () => {
    coverageReport.mockRejectedValue(new Error("503"));

    const { result } = renderHook(() => useCoverageSummary("ws-1"));

    await waitFor(() => expect(coverageReport).toHaveBeenCalled());
    expect(result.current.summary).toBeNull();
  });

  it("does not query without an active workspace", () => {
    const { result } = renderHook(() => useCoverageSummary(undefined));

    expect(coverageReport).not.toHaveBeenCalled();
    expect(result.current.summary).toBeNull();
  });
});
