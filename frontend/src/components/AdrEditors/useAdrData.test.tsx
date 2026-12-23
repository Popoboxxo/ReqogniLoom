/**
 * Unit tests for useAdrData (REQ-049 TanStack Query migration).
 *
 * req_id: REQ-049, REQ-053
 *
 * Verifies:
 *   - isLoading=true initially while the list query is in-flight
 *   - items populated after list query resolves
 *   - item populated after detail query resolves (selectedId provided)
 *   - error property set when list query rejects
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor, act } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import { useAdrData, adrKeys } from "./useAdrData";
import { ApiRequestError } from "../../api/errors";
import type { Adr, WriteResponse } from "../../types";

// ---------------------------------------------------------------------------
// Module mocks (hoisted by vitest)
// ---------------------------------------------------------------------------

vi.mock("../../api/adrs");
vi.mock("../../context/WorkspaceContext");

import * as adrsModule from "../../api/adrs";
import * as workspaceContext from "../../context/WorkspaceContext";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const MOCK_WORKSPACE = { id: "ws-adr-001", name: "Systems Engineering WS", preset: "standard" };

const MOCK_ADR: Adr = {
  id: "adr-001",
  workspace_id: "ws-adr-001",
  title: "Adopt event sourcing for domain commands",
  description: "Use an append-only event log as the system of record.",
  context: "High write throughput and full audit trail required.",
  consequences: "Replay complexity; eventual consistency in read models.",
  status: "Approved",
  version: 1,
  created_at: "2026-01-10T09:00:00Z",
  updated_at: "2026-01-10T09:00:00Z",
};

// ---------------------------------------------------------------------------
// Wrapper factory — fresh QueryClient per test to avoid cross-test cache
// ---------------------------------------------------------------------------

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
};

// Same wrapper, but hands the QueryClient back so a test can inspect what the
// hook actually wrote into the cache instead of only what it re-rendered.
const createWrapperWithClient = () => {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return { queryClient, wrapper };
};

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("useAdrData (REQ-049)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: MOCK_WORKSPACE,
    } as any);
  });

  it("[REQ-049] returns isLoading=true initially while list query is in-flight", () => {
    // Never-resolving promise keeps the query pending
    vi.mocked(adrsModule.adrsApi.listAll).mockReturnValue(new Promise(() => {}));

    const { result } = renderHook(() => useAdrData(), { wrapper: createWrapper() });

    expect(result.current.isLoading).toBe(true);
    expect(result.current.items).toEqual([]);
  });

  it("[REQ-049] populates items after list query resolves", async () => {
    vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([MOCK_ADR] as any);

    const { result } = renderHook(() => useAdrData(), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.items).toHaveLength(1);
    expect(result.current.items[0].id).toBe("adr-001");
    expect(result.current.items[0].title).toBe("Adopt event sourcing for domain commands");
  });

  it("[REQ-049] populates item after detail query resolves when selectedId is provided", async () => {
    vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([MOCK_ADR] as any);
    vi.mocked(adrsModule.adrsApi.get).mockResolvedValue(MOCK_ADR as any);

    const { result } = renderHook(() => useAdrData("adr-001"), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.item).not.toBeNull());
    expect(result.current.item?.id).toBe("adr-001");
    expect(result.current.item?.status).toBe("Approved");
  });

  it("[REQ-049] surfaces list error via error property", async () => {
    vi.mocked(adrsModule.adrsApi.listAll).mockRejectedValue({
      error: { message: "Forbidden: missing workspace access" },
    });

    const { result } = renderHook(() => useAdrData(), { wrapper: createWrapper() });

    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error?.message).toBe("Forbidden: missing workspace access");
    expect(result.current.isLoading).toBe(false);
  });

  it(
    "[UI-LOW-3] refresh(updated) writes the fresh entity into the detail " +
      "cache synchronously, without waiting for a refetch",
    async () => {
      vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([MOCK_ADR] as any);
      vi.mocked(adrsModule.adrsApi.get).mockResolvedValue(MOCK_ADR as any);

      const { result } = renderHook(() => useAdrData("adr-001"), { wrapper: createWrapper() });
      await waitFor(() => expect(result.current.item?.status).toBe("Approved"));

      // A subsequent GET would still return the stale status — proving the
      // update below did not come from a background refetch landing.
      const superseded = { ...MOCK_ADR, status: "Superseded", version: 2 };

      // `adrsApi.get` never resolves again below — this proves the update
      // comes from the synchronous `setQueryData` write, not a refetch
      // landing (react-query's cache-subscriber notification is a
      // microtask, hence `waitFor` instead of a same-tick assertion, but no
      // real "network" time passes for it).
      vi.mocked(adrsModule.adrsApi.get).mockReturnValue(new Promise(() => {}));

      act(() => {
        result.current.refresh(superseded as any);
      });

      await waitFor(() => expect(result.current.item?.status).toBe("Superseded"));
    }
  );

  it("[REQ-049] returns empty items when no workspace is active", () => {
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: null,
    } as any);
    vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([] as any);

    const { result } = renderHook(() => useAdrData(), { wrapper: createWrapper() });

    // query is disabled — isLoading stays false, items stays empty
    expect(result.current.isLoading).toBe(false);
    expect(result.current.items).toEqual([]);
  });

  it("[FE-04] flags notFound when the detail request answers 404", async () => {
    vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([] as any);
    vi.mocked(adrsModule.adrsApi.get).mockRejectedValue(
      new ApiRequestError({ status: 404, message: "Not found" })
    );

    const { result } = renderHook(() => useAdrData("missing-adr"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => expect(result.current.notFound).toBe(true));
  });

  // M-1180 regression: the detail cache key is workspace-scoped, like the
  // list key, so a workspace switch can never answer a route id from the
  // previous workspace's cache.
  it("[M-1180] scopes the detail cache key by workspace", () => {
    expect(adrKeys.detail("ws-a", "adr-001")).not.toEqual(adrKeys.detail("ws-b", "adr-001"));
    expect(adrKeys.detail("ws-a", "adr-001")).toEqual(["adrs", "detail", "ws-a", "adr-001"]);
  });

  // M-1181 regression: `refresh` is passed to child hooks/effects, so its
  // identity must survive re-renders that change nothing it depends on.
  it("[M-1181] keeps refresh identity stable across re-renders", () => {
    vi.mocked(adrsModule.adrsApi.listAll).mockReturnValue(new Promise(() => {}));

    const { result, rerender } = renderHook(() => useAdrData(), { wrapper: createWrapper() });
    const first = result.current.refresh;
    rerender();
    expect(result.current.refresh).toBe(first);
  });

  // Task 15 deferred minor: the cache strip in `refresh` had no direct test.
  // SPEC-reaction-rules 6.4: the caller hands over the RAW write response,
  // whose additive `warnings` envelope is not part of the entity. Caching it
  // would re-seed it into the form on the next artifact switch and send it
  // back on the following PATCH.
  it(
    "[SPEC-reaction-rules 6.4] refresh(updated) strips the write-only " +
      "warnings envelope from the detail cache",
    async () => {
      vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([MOCK_ADR]);
      vi.mocked(adrsModule.adrsApi.get).mockResolvedValue(MOCK_ADR);

      const { queryClient, wrapper } = createWrapperWithClient();
      const detailKey = adrKeys.detail(MOCK_WORKSPACE.id, MOCK_ADR.id);
      const { result } = renderHook(() => useAdrData(MOCK_ADR.id), { wrapper });
      await waitFor(() => expect(result.current.item?.status).toBe("Approved"));
      expect(queryClient.getQueryData<any>(detailKey)).not.toHaveProperty("warnings");

      // No further network answer: whatever lands in the cache below comes
      // from the synchronous `setQueryData` write, not from a refetch.
      vi.mocked(adrsModule.adrsApi.get).mockReturnValue(new Promise(() => {}));

      const writeResponse: WriteResponse<Adr> = {
        ...MOCK_ADR,
        status: "Superseded",
        version: 2,
        warnings: [{ code: "GATE_SKIPPED", detail: "Approval gate was skipped", rule: null }],
      };

      act(() => {
        result.current.refresh(writeResponse);
      });

      await waitFor(() =>
        expect(queryClient.getQueryData<any>(detailKey)?.status).toBe("Superseded")
      );
      expect(queryClient.getQueryData<any>(detailKey)).not.toHaveProperty("warnings");
      expect(result.current.item).not.toHaveProperty("warnings");
    }
  );

  // The other half of the strip: it removes only the envelope. Every genuine
  // field of the fresh entity is kept, and a field the server no longer
  // delivers does not survive from the previous cache entry.
  it(
    "[SPEC-reaction-rules 6.4] refresh(updated) keeps delivered fields and " +
      "drops stale ones from the detail cache",
    async () => {
      vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue([MOCK_ADR]);
      vi.mocked(adrsModule.adrsApi.get).mockResolvedValue(MOCK_ADR);

      const { queryClient, wrapper } = createWrapperWithClient();
      const detailKey = adrKeys.detail(MOCK_WORKSPACE.id, MOCK_ADR.id);
      const { result } = renderHook(() => useAdrData(MOCK_ADR.id), { wrapper });
      await waitFor(() => expect(result.current.item?.consequences).toBe(MOCK_ADR.consequences));

      vi.mocked(adrsModule.adrsApi.get).mockReturnValue(new Promise(() => {}));

      // The server no longer delivers `consequences`. Removing it from the
      // typed entity (Reflect, because a required Adr field cannot be
      // `delete`d) simulates that slimmer response: the cache must replace
      // the entry instead of merging the stale field back in.
      const updated: Adr = { ...MOCK_ADR, status: "Superseded", version: 2 };
      Reflect.deleteProperty(updated, "consequences");

      act(() => {
        result.current.refresh(updated);
      });

      await waitFor(() =>
        expect(queryClient.getQueryData<any>(detailKey)?.status).toBe("Superseded")
      );
      const cached = queryClient.getQueryData<any>(detailKey);
      expect(cached.title).toBe(MOCK_ADR.title);
      expect(cached.context).toBe(MOCK_ADR.context);
      expect(cached).not.toHaveProperty("consequences");
    }
  );
});
