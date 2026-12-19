/**
 * TestRuns data hook — error-surfacing regressions.
 *
 * req_id: REQ-L2-AS-030 (Test-Run-Protokollierung)
 *
 * H-52: `loadError` was built from a narrow `{ error: { message } }` cast, so
 * every other thrown shape (DRF's `{detail}`, a transport `TypeError`, a bare
 * string) produced `null` and a failed list load rendered exactly like an
 * empty database. The hook now routes through the shared extractor.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import type { ReactNode } from "react";

vi.mock("../../api/test-runs");
vi.mock("../../api/testcases");
vi.mock("../../context/WorkspaceContext");

import { testRunsApi } from "../../api/test-runs";
import { testcasesApi } from "../../api/testcases";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useTestRunsData } from "./useTestRunsData";

/** Fresh QueryClient per render: no cache bleed, no retry delays. */
function makeWrapper(): ({
  children,
}: {
  children: ReactNode;
}) => ReturnType<typeof createElement> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return ({ children }) => createElement(QueryClientProvider, { client: queryClient }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useWorkspace).mockReturnValue({
    activeWorkspace: { id: "ws-1", name: "WS" },
    isLoadingWorkspace: false,
  } as never);
  vi.mocked(testRunsApi.listAll).mockResolvedValue([]);
  vi.mocked(testcasesApi.listAll).mockResolvedValue([]);
});

describe("useTestRunsData / loadError (H-52)", () => {
  it("surfaces a DRF `{detail}` rejection instead of rendering like an empty list", async () => {
    vi.mocked(testRunsApi.listAll).mockRejectedValue({ detail: "Not found." });

    const { result } = renderHook(() => useTestRunsData(null, false), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.loadError).toBe("Not found."));
    expect(result.current.items).toEqual([]);
  });

  it("surfaces a transport failure that carries no structured body", async () => {
    vi.mocked(testRunsApi.listAll).mockRejectedValue(new TypeError("Failed to fetch"));

    const { result } = renderHook(() => useTestRunsData(null, false), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.loadError).toBe("Failed to fetch"));
  });

  it("still surfaces the canonical `{ error: { message } }` envelope", async () => {
    vi.mocked(testRunsApi.listAll).mockRejectedValue({
      error: { code: "SERVER_ERROR", message: "internal server error" },
    });

    const { result } = renderHook(() => useTestRunsData(null, false), { wrapper: makeWrapper() });

    await waitFor(() => expect(result.current.loadError).toBe("internal server error"));
  });
});
