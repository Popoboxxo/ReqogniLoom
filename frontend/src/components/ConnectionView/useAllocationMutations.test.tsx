/**
 * M-613: the allocation write path must refresh the cache before it resolves
 * and must hand out memoised callbacks across re-renders.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

vi.mock("../../api/allocation-view", () => ({
  allocationViewApi: {
    bulkAllocate: vi.fn(),
    deallocate: vi.fn(),
  },
}));

import { allocationViewApi } from "../../api/allocation-view";
import { useAllocationMutations } from "./useAllocationMutations";

function setup(): {
  queryClient: QueryClient;
  wrapper: (props: { children: ReactNode }) => JSX.Element;
} {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  };
}

describe("useAllocationMutations", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("keeps the returned callbacks stable across re-renders (M-613)", () => {
    const { wrapper } = setup();
    const { result, rerender } = renderHook(() => useAllocationMutations(), { wrapper });

    const first = result.current;
    rerender();

    expect(result.current.allocate).toBe(first.allocate);
    expect(result.current.allocateBulk).toBe(first.allocateBulk);
    expect(result.current.deallocate).toBe(first.deallocate);
  });

  it("refreshes the allocation cache before the mutation resolves (M-613)", async () => {
    const { queryClient, wrapper } = setup();
    let releaseInvalidate!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseInvalidate = resolve;
    });
    const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockReturnValue(gate);
    vi.mocked(allocationViewApi.bulkAllocate).mockResolvedValue({ allocated: [] } as never);

    const { result } = renderHook(() => useAllocationMutations(), { wrapper });

    let settled = false;
    const pending = result.current.allocate("r1", "e1").then(() => {
      settled = true;
    });

    await vi.waitFor(() => expect(invalidate).toHaveBeenCalled());
    // The refetch is still gated: the write must not report success yet.
    expect(settled).toBe(false);

    await act(async () => {
      releaseInvalidate();
      await pending;
    });
    expect(settled).toBe(true);
  });
});
