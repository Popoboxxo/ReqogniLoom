import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";

import { apiClient } from "./client";
import { loadGroupsWithMembers, type GroupMember, type RequirementGroup } from "./groups";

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

const GROUP_OK: RequirementGroup = {
  id: "grp-ok",
  workspace_id: "ws-1",
  title: "Chassis",
  description: "",
};
const GROUP_BROKEN: RequirementGroup = {
  id: "grp-broken",
  workspace_id: "ws-1",
  title: "Drivetrain",
  description: "",
};
const MEMBER: GroupMember = {
  trace_link_id: "tl-1",
  requirement_artifact_id: "art-1",
  sort_key: "a",
};

describe("loadGroupsWithMembers", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(console, "warn").mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it("keeps every other group when one group's membership fails (M-247)", async () => {
    vi.mocked(apiClient.get).mockImplementation((path: string) => {
      if (path.startsWith("/groups/?workspace_id=")) {
        return Promise.resolve({ results: [GROUP_OK, GROUP_BROKEN] }) as never;
      }
      if (path === `/groups/${GROUP_OK.id}/members/`) {
        return Promise.resolve({ members: [MEMBER] }) as never;
      }
      return Promise.reject(new Error("500")) as never;
    });

    const result = await loadGroupsWithMembers("ws-1");

    expect(result).toHaveLength(2);
    expect(result[0]).toEqual({ ...GROUP_OK, members: [MEMBER] });
    expect(result[1]).toEqual({ ...GROUP_BROKEN, members: [] });
    expect(console.warn).toHaveBeenCalled();
  });

  it("loads every group's ordered membership when nothing fails", async () => {
    vi.mocked(apiClient.get).mockImplementation((path: string) => {
      if (path.startsWith("/groups/?workspace_id=")) {
        return Promise.resolve({ results: [GROUP_OK, GROUP_BROKEN] }) as never;
      }
      return Promise.resolve({ members: [MEMBER] }) as never;
    });

    const result = await loadGroupsWithMembers("ws-1");

    expect(result.map((group) => group.members)).toEqual([[MEMBER], [MEMBER]]);
    expect(console.warn).not.toHaveBeenCalled();
  });
});
