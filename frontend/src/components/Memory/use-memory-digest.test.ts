/**
 * use-memory-digest workspace guard (#2518/H-68).
 *
 * The digest is workspace-bound: a request captures its workspace and a
 * monotonic token at call time, and an answer that no longer matches is
 * dropped instead of painting into the workspace the hook renders now.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { TFunction } from "i18next";

import { useMemoryDigest } from "./use-memory-digest";

vi.mock("../../api/memory", () => ({
  memoryApi: {
    getWorkspaceDigest: vi.fn(),
  },
}));

import { memoryApi, type MemoryDigest } from "../../api/memory";

const t = ((key: string, fallback?: string) => fallback ?? key) as unknown as TFunction;

function digest(overrides: Partial<MemoryDigest> = {}): MemoryDigest {
  return {
    digest: "Consolidated facts",
    generated_at: "2026-08-20T10:00:00Z",
    backend: "pgvector",
    degraded: false,
    ...overrides,
  };
}

const DIGEST_WS1 = digest({ digest: "facts of ws-1" });
const DIGEST_WS2 = digest({ digest: "facts of ws-2" });

describe("useMemoryDigest workspace guard (#2518/H-68)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("drops a digest answer that lands after the workspace switched", async () => {
    let resolveWs1!: (value: MemoryDigest) => void;
    vi.mocked(memoryApi.getWorkspaceDigest).mockImplementationOnce(
      () =>
        new Promise<MemoryDigest>((resolve) => {
          resolveWs1 = resolve;
        })
    );

    const { result, rerender } = renderHook(({ ws }: { ws: string }) => useMemoryDigest(ws, t), {
      initialProps: { ws: "ws-1" },
    });

    act(() => {
      result.current.loadDigest();
    });
    expect(memoryApi.getWorkspaceDigest).toHaveBeenCalledWith("ws-1");

    rerender({ ws: "ws-2" });
    // The workspace switch cleared the workspace-bound digest.
    expect(result.current.digest).toBeNull();

    // The ws-1 answer arrives after the switch and must not paint.
    await act(async () => {
      resolveWs1(DIGEST_WS1);
    });

    expect(result.current.digest).toBeNull();
    expect(result.current.isDigestLoading).toBe(false);
  });

  it("paints the digest of the current workspace", async () => {
    vi.mocked(memoryApi.getWorkspaceDigest).mockResolvedValue(DIGEST_WS2);

    const { result } = renderHook(() => useMemoryDigest("ws-2", t));

    act(() => {
      result.current.loadDigest();
    });

    await waitFor(() => expect(result.current.digest).toEqual(DIGEST_WS2));
    expect(memoryApi.getWorkspaceDigest).toHaveBeenCalledWith("ws-2");
  });

  it("drops a stale answer when the digest is re-requested in the same workspace", async () => {
    const resolvers: Array<(value: MemoryDigest) => void> = [];
    vi.mocked(memoryApi.getWorkspaceDigest).mockImplementation(
      () =>
        new Promise<MemoryDigest>((resolve) => {
          resolvers.push(resolve);
        })
    );

    const { result } = renderHook(() => useMemoryDigest("ws-1", t));

    act(() => {
      result.current.loadDigest();
    });
    act(() => {
      result.current.loadDigest();
    });
    expect(resolvers).toHaveLength(2);

    await act(async () => {
      resolvers[1](DIGEST_WS2);
    });
    await act(async () => {
      resolvers[0](DIGEST_WS1);
    });

    expect(result.current.digest).toEqual(DIGEST_WS2);
  });
});
