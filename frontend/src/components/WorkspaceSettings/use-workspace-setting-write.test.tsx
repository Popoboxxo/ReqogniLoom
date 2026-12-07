/**
 * ARCH-L1-001 ReactFrontend — useWorkspaceSettingWrite unit test
 * (code-health plan P4).
 *
 * Pins what the seven call sites rely on: the status flags are reset before the
 * request, the reload runs inside the same failure scope, a rejection is mapped
 * to the API message (or `String(err)`), and `isSaving` only moves when the
 * caller asked for it (the rename field).
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useWorkspaceSettingWrite } from "./use-workspace-setting-write";

// No default parameter: `setup(undefined)` must reach the hook's
// `if (!workspaceId)` guard, and a default would silently substitute "ws-1".
function setup(workspaceId: string | undefined) {
  const reload = vi.fn().mockResolvedValue(undefined);
  const hook = renderHook(() => useWorkspaceSettingWrite(workspaceId, reload));
  return { ...hook, reload };
}

describe("useWorkspaceSettingWrite", () => {
  it("runs the request, reloads the workspace and reports success", async () => {
    const { result, reload } = setup("ws-1");
    const request = vi.fn().mockResolvedValue({ ok: true });

    let outcome: boolean | undefined;
    await act(async () => {
      outcome = await result.current.run(request);
    });

    expect(request).toHaveBeenCalledTimes(1);
    expect(reload).toHaveBeenCalledWith("ws-1");
    expect(outcome).toBe(true);
    expect(result.current.savedOk).toBe(true);
    expect(result.current.saveError).toBeNull();
  });

  it("maps an API rejection onto saveError and reports failure", async () => {
    const { result } = setup("ws-1");
    const request = vi
      .fn()
      .mockRejectedValue({ error: { message: "nope" } });

    let outcome: boolean | undefined;
    await act(async () => {
      outcome = await result.current.run(request);
    });

    expect(outcome).toBe(false);
    expect(result.current.saveError).toBe("nope");
    expect(result.current.savedOk).toBe(false);
  });

  it("falls back to String(err) when the rejection carries no message", async () => {
    const { result } = setup("ws-1");

    await act(async () => {
      await result.current.run(() => Promise.reject(new Error("plain")));
    });

    expect(result.current.saveError).toBe("Error: plain");
  });

  it("also catches a failing reload (both syntax variants did)", async () => {
    const reload = vi.fn().mockRejectedValue({ error: { message: "reload boom" } });
    const { result } = renderHook(() => useWorkspaceSettingWrite("ws-1", reload));

    let outcome: boolean | undefined;
    await act(async () => {
      outcome = await result.current.run(() => Promise.resolve(undefined));
    });

    expect(outcome).toBe(false);
    expect(result.current.savedOk).toBe(false);
    expect(result.current.saveError).toBe("reload boom");
  });

  it("resets the success banner without clearing a save error", async () => {
    const { result } = setup("ws-1");
    await act(async () => {
      await result.current.run(() => Promise.resolve(undefined));
    });
    expect(result.current.savedOk).toBe(true);

    act(() => result.current.resetSaved());

    expect(result.current.savedOk).toBe(false);
    expect(result.current.saveError).toBeNull();
  });

  it("only toggles isSaving when the caller asks for it", async () => {
    const { result } = setup("ws-1");
    const flags: boolean[] = [];
    let release: (() => void) | undefined;
    const request = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          flags.push(result.current.isSaving);
          release = () => resolve();
        })
    );

    let pending: Promise<boolean> | undefined = undefined;
    act(() => {
      pending = result.current.run(request);
    });
    // Without `trackSaving` the rename button must stay enabled while an
    // unrelated write is in flight.
    expect(result.current.isSaving).toBe(false);

    await act(async () => {
      release?.();
      await pending;
    });
    expect(result.current.isSaving).toBe(false);
    expect(flags).toEqual([false]);
  });

  it("tracks isSaving around the request when asked (the rename field)", async () => {
    const { result } = setup("ws-1");

    let pending: Promise<boolean> | undefined = undefined;
    act(() => {
      pending = result.current.run(() => Promise.resolve(undefined), {
        trackSaving: true,
      });
    });
    expect(result.current.isSaving).toBe(true);

    await act(async () => {
      await pending;
    });
    expect(result.current.isSaving).toBe(false);
  });

  it("clears isSaving after a rejected tracked request too", async () => {
    const { result } = setup("ws-1");

    await act(async () => {
      await result.current.run(() => Promise.reject({ error: { message: "x" } }), {
        trackSaving: true,
      });
    });

    await waitFor(() => expect(result.current.isSaving).toBe(false));
    expect(result.current.saveError).toBe("x");
  });

  it("does nothing without a workspace id", async () => {
    const { result, reload } = setup(undefined);
    const request = vi.fn().mockResolvedValue(undefined);

    let outcome: boolean | undefined;
    await act(async () => {
      outcome = await result.current.run(request);
    });

    expect(outcome).toBe(false);
    expect(request).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });
});
