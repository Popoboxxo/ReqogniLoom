/**
 * use-memory-browse stale-response guards (#2518/H-67).
 *
 * The hook keeps one monotonic request token for the entry list. Every call
 * that resets the list must invalidate the requests still in flight, otherwise
 * an older answer repaints rows that were just cleared.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import type { TFunction } from "i18next";

import { useMemoryBrowse } from "./use-memory-browse";

vi.mock("../../api/memory", () => ({
  memoryApi: {
    listWorkspaceEntries: vi.fn(),
    getSelfOverview: vi.fn(),
  },
}));

// Keep the real client; only the artifact-pagination helper is stubbed.
vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getAllPages: vi.fn() };
});

import * as client from "../../api/client";
import { memoryApi, type MemoryEntry, type MemoryEntryPage } from "../../api/memory";

const t = ((key: string, fallback?: string) => fallback ?? key) as unknown as TFunction;

function entry(overrides: Partial<MemoryEntry> = {}): MemoryEntry {
  return {
    entry_id: "entry-1",
    content: "Prefers dark mode",
    scope: "workspace",
    workspace_id: "ws-1",
    user_id: null,
    artifact_id: null,
    entity_type: "",
    contributor_user_id: null,
    source_event_id: null,
    source_session_id: null,
    confidence: 1,
    language: "de",
    created_at: "2026-08-20T10:00:00Z",
    superseded_by: null,
    backend: "pgvector",
    degraded: false,
    ...overrides,
  };
}

function page(overrides: Partial<MemoryEntryPage> = {}): MemoryEntryPage {
  return {
    items: [],
    total: 0,
    page: 1,
    page_size: 25,
    backend: "pgvector",
    degraded: false,
    ...overrides,
  };
}

describe("useMemoryBrowse stale-response guards (#2518/H-67)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(client.getAllPages).mockResolvedValue([]);
    vi.mocked(memoryApi.listWorkspaceEntries).mockResolvedValue(page());
  });

  it("drops an in-flight answer that lands after the artifact tab cleared the list", async () => {
    let resolveFirst!: (value: MemoryEntryPage) => void;
    vi.mocked(memoryApi.listWorkspaceEntries).mockImplementationOnce(
      () =>
        new Promise<MemoryEntryPage>((resolve) => {
          resolveFirst = resolve;
        })
    );

    const { result } = renderHook(() => useMemoryBrowse({ workspaceId: "ws-1", t }));

    // Artifact tab without a chosen artifact resets the list instead of
    // requesting an unscoped page.
    act(() => {
      result.current.setActiveTab("artifact");
    });
    expect(result.current.entries).toEqual([]);
    expect(result.current.hasLoaded).toBe(true);

    // The workspace request from before the reset finishes late.
    await act(async () => {
      resolveFirst(page({ items: [entry()], total: 1 }));
    });

    expect(result.current.entries).toEqual([]);
    expect(result.current.total).toBe(0);
  });

  it("keeps the newest response when an older request resolves last", async () => {
    const resolvers: Array<(value: MemoryEntryPage) => void> = [];
    vi.mocked(memoryApi.listWorkspaceEntries).mockImplementation(
      () =>
        new Promise<MemoryEntryPage>((resolve) => {
          resolvers.push(resolve);
        })
    );

    const { result } = renderHook(() => useMemoryBrowse({ workspaceId: "ws-1", t }));
    // One request is in flight from the mount effect; start a second one.
    act(() => {
      result.current.loadEntries(2);
    });
    expect(resolvers).toHaveLength(2);

    await act(async () => {
      resolvers[1](page({ items: [entry({ entry_id: "new" })], page: 2 }));
    });
    await act(async () => {
      resolvers[0](page({ items: [entry({ entry_id: "old" })], page: 1 }));
    });

    expect(result.current.entries.map((row) => row.entry_id)).toEqual(["new"]);
  });
});
