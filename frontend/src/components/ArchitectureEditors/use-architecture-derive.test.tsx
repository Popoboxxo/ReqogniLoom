/**
 * Unit tests for useArchitectureDerive (#598 S2).
 *
 * Audit #2519:
 *   M-199 — a double submit must create only one requirement (in-flight ref
 *           guard, because state is stale within one tick).
 *   M-200 — a failed allocation link must not leave the created requirement
 *           orphaned silently: best-effort rollback, and the message says
 *           whether it worked.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import type { TFunction } from "i18next";

import { useArchitectureDerive } from "./use-architecture-derive";
import { requirementsApi } from "../../api/requirements";
import { tracelinksApi } from "../../api/tracelinks";
import type { ArchitectureElement, Requirement } from "../../types";

vi.mock("../../api/requirements");
vi.mock("../../api/tracelinks");

const ELEMENT = {
  id: "arch-1",
  workspace_id: "ws-1",
  title: "AuthService",
} as unknown as ArchitectureElement;

// Mirrors the real i18n contract: the key, or its default value when given.
const t = ((key: string, options?: Record<string, unknown>) =>
  (options?.defaultValue as string | undefined) ?? key) as unknown as TFunction;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function setup() {
  const navigate = vi.fn();
  const hook = renderHook(() =>
    useArchitectureDerive({ element: ELEMENT, workspaceId: "ws-1", t, navigate })
  );
  return { navigate, hook };
}

describe("useArchitectureDerive", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("ignores a second derive while the first is still in flight (M-199)", async () => {
    const create = deferred<Requirement>();
    vi.mocked(requirementsApi.create).mockReturnValue(create.promise);
    vi.mocked(tracelinksApi.create).mockResolvedValue({} as never);
    const { navigate, hook } = setup();
    act(() => hook.result.current.setDeriveTitle("New requirement"));

    await act(async () => {
      const first = hook.result.current.handleDeriveRequirement();
      // Same tick, before React re-renders with isDeriving=true.
      const second = hook.result.current.handleDeriveRequirement();
      create.resolve({ id: "req-1" } as Requirement);
      await Promise.all([first, second]);
    });

    expect(requirementsApi.create).toHaveBeenCalledTimes(1);
    expect(tracelinksApi.create).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("rolls back the created requirement when the allocation link fails (M-200)", async () => {
    vi.mocked(requirementsApi.create).mockResolvedValue({ id: "req-1" } as Requirement);
    vi.mocked(tracelinksApi.create).mockRejectedValue({
      error: { message: "link boom" },
    });
    vi.mocked(requirementsApi.delete).mockResolvedValue(undefined);
    const { navigate, hook } = setup();
    act(() => hook.result.current.setDeriveTitle("New requirement"));

    await act(async () => {
      await hook.result.current.handleDeriveRequirement();
    });

    expect(requirementsApi.delete).toHaveBeenCalledWith("req-1", expect.any(String));
    expect(hook.result.current.deriveError).toContain("link boom");
    expect(hook.result.current.deriveError).toContain("rolled back");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("names the orphan id when the rollback itself fails (M-200)", async () => {
    vi.mocked(requirementsApi.create).mockResolvedValue({ id: "req-1" } as Requirement);
    vi.mocked(tracelinksApi.create).mockRejectedValue({
      error: { message: "link boom" },
    });
    vi.mocked(requirementsApi.delete).mockRejectedValue(new Error("delete boom"));
    const { hook } = setup();
    act(() => hook.result.current.setDeriveTitle("New requirement"));

    await act(async () => {
      await hook.result.current.handleDeriveRequirement();
    });

    expect(hook.result.current.deriveError).toContain("link boom");
    expect(hook.result.current.deriveError).toContain("req-1");
  });
});
