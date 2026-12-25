import { describe, expect, it, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement, type ReactNode } from "react";

import type { Milestone } from "../api/milestones";

vi.mock("../api/milestones", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/milestones")>();
  return { ...actual, milestonesApi: { ...actual.milestonesApi, list: vi.fn() } };
});

import { milestonesApi } from "../api/milestones";
import { useMilestonesList } from "./milestones";

function makeMilestone(id: string): Milestone {
  return {
    id,
    workspace_id: "ws-1",
    name: id,
    review_type: "PDR",
    target_date: "2026-12-01",
    status: "planned",
    baseline_id: null,
    audit_snapshot: null,
    version: 1,
    created_at: "2026-10-01T09:00:00Z",
    updated_at: null,
  };
}

function wrapper({ children }: { children: ReactNode }): ReactNode {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return createElement(QueryClientProvider, { client }, children);
}

describe("useMilestonesList", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("M-1010: follows pagination and returns milestones from every page", async () => {
    vi.mocked(milestonesApi.list)
      .mockResolvedValueOnce({
        count: 2,
        next: "https://api.example/milestones/?page=2",
        previous: null,
        results: [makeMilestone("ms-1")],
      })
      .mockResolvedValueOnce({
        count: 2,
        next: null,
        previous: "https://api.example/milestones/?page=1",
        results: [makeMilestone("ms-2")],
      });

    const { result } = renderHook(() => useMilestonesList("ws-1"), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.map((milestone) => milestone.id)).toEqual(["ms-1", "ms-2"]);
    expect(milestonesApi.list).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 1 });
    expect(milestonesApi.list).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 2 });
  });
});
