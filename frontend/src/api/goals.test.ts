import { describe, expect, it, vi, beforeEach } from "vitest";

import { getAllPages } from "./client";
import { goalsApi } from "./goals";
import type { Goal } from "../types";

// M-249: the Goal list is read through the central `getAllPages` walker so
// page 2+ is not silently dropped. Stub the walker and assert the delegation.
vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return {
    ...actual,
    getAllPages: vi.fn(),
  };
});

const goal: Goal = {
  id: "g-1",
  workspace_id: "ws-1",
  lineage_id: "lin-1",
  sequence_number: 1,
  title: "Ship the release",
  description: "",
  status: "Entwurf",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

describe("goalsApi.list", () => {
  beforeEach(() => vi.clearAllMocks());

  it("walks every page of the workspace's Goals", async () => {
    vi.mocked(getAllPages).mockResolvedValue([goal]);
    await expect(goalsApi.list("ws-1")).resolves.toEqual([goal]);
    expect(getAllPages).toHaveBeenCalledWith("/goals/", { workspace_id: "ws-1" });
  });
});
