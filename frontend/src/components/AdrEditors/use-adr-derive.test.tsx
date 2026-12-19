/**
 * M-1179 (MEDIUM audit #2519): preview and write had no in-flight guard.
 * Two clicks within one tick both saw `loading === false` (state updates are
 * async) and fired two requests — two LLM calls for the preview, two
 * persisted ADRs for the write.
 */

import { act, renderHook } from "@testing-library/react";
import type { TFunction } from "i18next";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/adrs", () => ({
  adrsApi: {
    derivePreview: vi.fn(),
    deriveWrite: vi.fn(),
  },
}));

import { adrsApi, type AdrDerivePreview, type AdrDeriveReceipt } from "../../api/adrs";
import { useAdrDerive } from "./use-adr-derive";

const t = ((key: string) => key) as unknown as TFunction;

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

describe("useAdrDerive — in-flight guard (M-1179)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("fires one preview request for two calls in the same tick", async () => {
    const pending = deferred<AdrDerivePreview>();
    vi.mocked(adrsApi.derivePreview).mockReturnValue(pending.promise);
    const { result } = renderHook(() =>
      useAdrDerive({ workspaceId: "ws-1", t, refresh: vi.fn() })
    );

    act(() => result.current.setDeriveDecision("Use PostgreSQL"));

    await act(async () => {
      void result.current.handleDerivePreview();
      void result.current.handleDerivePreview();
      pending.resolve({ draft: { title: "Use PostgreSQL", description: "d" } });
    });

    expect(adrsApi.derivePreview).toHaveBeenCalledTimes(1);
  });

  it("fires one write request for two calls in the same tick", async () => {
    const pending = deferred<AdrDeriveReceipt>();
    vi.mocked(adrsApi.deriveWrite).mockReturnValue(pending.promise);
    const { result } = renderHook(() =>
      useAdrDerive({ workspaceId: "ws-1", t, refresh: vi.fn() })
    );

    act(() => result.current.setDeriveDecision("Use PostgreSQL"));

    await act(async () => {
      void result.current.handleDeriveDecision(false);
      void result.current.handleDeriveDecision(false);
      pending.resolve({
        written: { id: "adr-1", status: "proposed", proposal: { is_proposal: true } },
      });
    });

    expect(adrsApi.deriveWrite).toHaveBeenCalledTimes(1);
  });

  it("allows a new request once the previous one settled", async () => {
    vi.mocked(adrsApi.derivePreview).mockResolvedValue({
      draft: { title: "Use PostgreSQL", description: "d" },
    });
    const { result } = renderHook(() =>
      useAdrDerive({ workspaceId: "ws-1", t, refresh: vi.fn() })
    );

    act(() => result.current.setDeriveDecision("Use PostgreSQL"));

    await act(async () => {
      await result.current.handleDerivePreview();
    });
    await act(async () => {
      await result.current.handleDerivePreview();
    });

    expect(adrsApi.derivePreview).toHaveBeenCalledTimes(2);
  });
});
