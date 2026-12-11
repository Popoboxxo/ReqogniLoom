/**
 * Session cache of the workspace list (issue #2342).
 *
 * Pins the contract the workspace bootstrap relies on:
 *   - a fresh entry is served without a network round trip;
 *   - an expired, future-dated or corrupt entry degrades to "nothing cached"
 *     (the bootstrap then simply fetches);
 *   - the cache survives a provider remount (the "next page load" of one tab),
 *     which is exactly the refetch the issue measured on every navigation.
 */

import { describe, it, expect, beforeEach } from "vitest";

import type { Workspace } from "../types";
import {
  WORKSPACE_LIST_CACHE_KEY,
  WORKSPACE_LIST_STALE_TIME_MS,
  clearWorkspaceListCache,
  readWorkspaceListCache,
  writeWorkspaceListCache,
} from "./workspaceListCache";

function workspace(id: string, name = id): Workspace {
  return {
    id,
    name,
    preset: "standard",
    terminology_profile: "se_mode",
    language: "en",
    theme: "dark",
    is_active: true,
    closed_at: null,
    closed_by: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
}

describe("workspaceListCache (#2342)", () => {
  beforeEach(() => {
    clearWorkspaceListCache();
    sessionStorage.clear();
  });

  it("returns null when nothing was cached", () => {
    expect(readWorkspaceListCache()).toBeNull();
  });

  it("round-trips a written list within the stale time", () => {
    const list = [workspace("ws-1"), workspace("ws-2")];

    writeWorkspaceListCache(list, 1_000);

    expect(readWorkspaceListCache(1_000 + WORKSPACE_LIST_STALE_TIME_MS)).toEqual(list);
  });

  it("serves the entry after a remount, i.e. without a fresh write", () => {
    // A new page load has no in-memory mirror; only sessionStorage survives.
    writeWorkspaceListCache([workspace("ws-1")], 1_000);
    clearWorkspaceListCacheMemoryOnly();

    expect(readWorkspaceListCache(2_000)).toEqual([workspace("ws-1")]);
  });

  it("expires the entry after the stale time", () => {
    writeWorkspaceListCache([workspace("ws-1")], 1_000);

    expect(readWorkspaceListCache(1_000 + WORKSPACE_LIST_STALE_TIME_MS + 1)).toBeNull();
  });

  it("treats a future-dated entry as stale instead of trusting it forever", () => {
    writeWorkspaceListCache([workspace("ws-1")], 10_000);

    expect(readWorkspaceListCache(1_000)).toBeNull();
  });

  it("ignores a corrupt persisted payload", () => {
    sessionStorage.setItem(WORKSPACE_LIST_CACHE_KEY, "{not json");

    expect(readWorkspaceListCache()).toBeNull();
  });

  it("ignores a payload with the wrong shape", () => {
    sessionStorage.setItem(WORKSPACE_LIST_CACHE_KEY, JSON.stringify({ workspaces: [] }));

    expect(readWorkspaceListCache()).toBeNull();
  });

  it("clear drops the persisted entry", () => {
    writeWorkspaceListCache([workspace("ws-1")], 1_000);

    clearWorkspaceListCache();

    expect(sessionStorage.getItem(WORKSPACE_LIST_CACHE_KEY)).toBeNull();
    expect(readWorkspaceListCache(1_001)).toBeNull();
  });
});

/**
 * Drop only the in-memory mirror, keeping sessionStorage: simulates the next
 * page load of the same tab (a fresh JS context with the same tab storage).
 * Re-importing the module is not possible without `vi.resetModules`, and the
 * module's memory is the only state that must not leak between the two reads.
 */
function clearWorkspaceListCacheMemoryOnly(): void {
  // `clearWorkspaceListCache` removes both; restore the persisted entry right
  // after so only the memory is gone.
  const persisted = sessionStorage.getItem(WORKSPACE_LIST_CACHE_KEY);
  clearWorkspaceListCache();
  if (persisted !== null) sessionStorage.setItem(WORKSPACE_LIST_CACHE_KEY, persisted);
}
