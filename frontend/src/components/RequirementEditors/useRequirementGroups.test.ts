/**
 * useRequirementGroups (H-44) — reorder anchors must resolve.
 *
 * `reorderMember` translates a tree move (`afterRequirementId`, a requirement
 * entity id) into the membership TraceLink id the group API expects. When the
 * anchor cannot be resolved the API's omitted-`after_id` branch inserts the
 * member FIRST, so forwarding `undefined` silently moved it to the wrong
 * position. The hook must reject instead, and the caller (the tree) surfaces
 * that rejection and rolls its optimistic order back.
 *
 * The groups API is mocked at the module boundary, mirroring the hook's own
 * import surface.
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

vi.mock("../../api/groups", () => ({
  groupsApi: {
    create: vi.fn(),
    addMember: vi.fn(),
    removeMember: vi.fn(),
    moveMember: vi.fn(),
  },
  loadGroupsWithMembers: vi.fn(),
}));

import { groupsApi, loadGroupsWithMembers, type GroupWithMembers } from "../../api/groups";
import type { Requirement } from "../../types";
import { useRequirementGroups } from "./useRequirementGroups";

const WS = "ws-1";

const GROUP: GroupWithMembers = {
  id: "g1",
  workspace_id: WS,
  title: "Login group",
  description: "",
  members: [
    { trace_link_id: "tl-a", requirement_artifact_id: "art-a", sort_key: "a" },
    { trace_link_id: "tl-b", requirement_artifact_id: "art-b", sort_key: "b" },
  ],
};

/** Only the fields the hook's id translation reads; the rest is the domain shape. */
function makeRequirement(id: string, artifactId: string, title: string): Requirement {
  return { id, artifact_id: artifactId, title, uid: title.toUpperCase() } as unknown as Requirement;
}

const REQ_A = makeRequirement("req-a", "art-a", "A");
const REQ_B = makeRequirement("req-b", "art-b", "B");

const loadMock = vi.mocked(loadGroupsWithMembers);
const moveMock = vi.mocked(groupsApi.moveMember);

async function renderLoadedHook() {
  const rendered = renderHook(() => useRequirementGroups(WS, [REQ_A, REQ_B]));
  await waitFor(() => expect(rendered.result.current.groups).toEqual([GROUP]));
  return rendered;
}

describe("useRequirementGroups.reorderMember (H-44)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    loadMock.mockResolvedValue([GROUP]);
    moveMock.mockResolvedValue({ trace_link_id: "tl-b", sort_key: "c" });
  });

  it("rejects instead of silently inserting first when the anchor has no membership link", async () => {
    const { result } = await renderLoadedHook();

    await expect(result.current.reorderMember("g1", "req-b", "req-unknown")).rejects.toThrow(
      /not a resolvable member/
    );

    // The dangerous part was the call itself: omitted after_id means "first".
    expect(moveMock).not.toHaveBeenCalled();
  });

  it("forwards the anchor's membership link when it resolves", async () => {
    const { result } = await renderLoadedHook();

    await act(async () => {
      await result.current.reorderMember("g1", "req-b", "req-a");
    });

    expect(moveMock).toHaveBeenCalledWith("g1", "req-b", "tl-a");
  });

  it("appends behind the last remaining member when no anchor is given", async () => {
    const { result } = await renderLoadedHook();

    await act(async () => {
      await result.current.reorderMember("g1", "req-a");
    });

    // `undefined` is the move contract for "append": the hook must translate it
    // to the last remaining member's link, never pass it through raw.
    expect(moveMock).toHaveBeenCalledWith("g1", "req-a", "tl-b");
  });

  it("keeps null as the explicit insert-first anchor", async () => {
    const { result } = await renderLoadedHook();

    await act(async () => {
      await result.current.reorderMember("g1", "req-b", null);
    });

    expect(moveMock).toHaveBeenCalledWith("g1", "req-b", undefined);
  });
});
