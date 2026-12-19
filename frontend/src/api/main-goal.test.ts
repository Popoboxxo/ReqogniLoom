import { describe, expect, it, vi, beforeEach } from "vitest";

import { apiClient } from "./client";
import { mainGoalApi } from "./main-goal";
import type { MainGoal } from "../types";

vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return {
    ...actual,
    apiClient: {
      get: vi.fn(),
      post: vi.fn(),
    },
  };
});

const MAIN_GOAL: MainGoal = {
  id: "mg-1",
  workspace_id: "ws-1",
  sequence_number: 3,
  content: "Be the reference implementation",
  source: "manual",
  status: "Freigegeben",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

describe("mainGoalApi.current", () => {
  beforeEach(() => vi.clearAllMocks());

  it("returns the approved MainGoal unchanged", async () => {
    vi.mocked(apiClient.get).mockResolvedValue(MAIN_GOAL);
    await expect(mainGoalApi.current("ws-1")).resolves.toEqual(MAIN_GOAL);
    expect(apiClient.get).toHaveBeenCalledWith("/main-goals/current/?workspace_id=ws-1");
  });

  it("normalizes an empty body (no approved goal yet) to null (M-1018)", async () => {
    // `apiClient` maps a zero-length 2xx body to `undefined`; the documented
    // return contract is `MainGoal | null`, never `undefined`.
    vi.mocked(apiClient.get).mockResolvedValue(undefined as never);
    await expect(mainGoalApi.current("ws-1")).resolves.toBeNull();
  });
});
