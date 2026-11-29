/**
 * WorkspaceContext regressions — FE-002 (logout race) and R2F-005
 * (unknown backend preset).
 *
 * FE-002: the bootstrap effect used a `cancelled` flag but the dead-code
 * `if (cancelled) return` sat *after* `await reloadWorkspaces()` — by then
 * `reloadWorkspaces` had already written `workspaces`/`activeWorkspace`.
 * Logging out while the `/workspaces/` request was in flight let the late
 * response repopulate a logged-out provider. The fix applies state only
 * while the effect is live.
 *
 * R2F-005: `normalizePreset` used to cast arbitrary backend strings to
 * `WorkspacePreset`; an unknown value such as `"ultra"` then made
 * `PRESET_VISIBILITY[preset][feature]` throw. The fix adds a real guard and
 * falls back to `"standard"`.
 */
import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuth } from "./AuthContext";
import {
  DEFAULT_WORKSPACE,
  WorkspaceProvider,
  useWorkspace,
} from "./WorkspaceContext";
import { workspacesApi } from "../api/workspaces";
import type { Workspace } from "../types";

function installLocalStorageStub(): void {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
  });
}

function makeWorkspace(id: string, preset: Workspace["preset"] = "standard"): Workspace {
  return {
    id,
    name: `WS ${id}`,
    preset,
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

function authenticatedFetch(): Response {
  return {
    ok: true,
    status: 200,
    json: async () => ({
      user: {
        id: "u-1",
        username: "tester",
        email: "t@x",
        first_name: "",
        last_name: "",
        is_active: true,
        tenant_id: null,
        roles: ["admin"],
      },
      tenant_id: null,
      roles: ["admin"],
    }),
  } as unknown as Response;
}

function StateHarness(): JSX.Element {
  const { logout } = useAuth();
  const { workspaces, activeWorkspace, isFeatureVisible } = useWorkspace();
  return (
    <div>
      <button type="button" data-testid="logout" onClick={logout}>
        logout
      </button>
      <div data-testid="count">{workspaces.length}</div>
      <div data-testid="active-id">{activeWorkspace?.id ?? "none"}</div>
      <div data-testid="visible">{isFeatureVisible("baselines") ? "visible" : "hidden"}</div>
    </div>
  );
}

function renderProvider(): void {
  render(
    <AuthProvider>
      <WorkspaceProvider>
        <StateHarness />
      </WorkspaceProvider>
    </AuthProvider>
  );
}

/** Harness that also exposes an explicit workspace switch (setActiveWorkspace). */
function SwitchHarness({ targetId }: { targetId: string }): JSX.Element {
  const { logout } = useAuth();
  const { workspaces, activeWorkspace, setActiveWorkspace } = useWorkspace();
  return (
    <div>
      <button type="button" data-testid="logout" onClick={logout}>
        logout
      </button>
      <div data-testid="count">{workspaces.length}</div>
      <div data-testid="active-id">{activeWorkspace?.id ?? "none"}</div>
      <button
        type="button"
        data-testid="switch"
        onClick={() => {
          const ws = workspaces.find((w) => w.id === targetId);
          if (ws) setActiveWorkspace(ws);
        }}
      >
        switch
      </button>
    </div>
  );
}

function renderSwitchProvider(targetId: string): void {
  render(
    <AuthProvider>
      <WorkspaceProvider>
        <SwitchHarness targetId={targetId} />
      </WorkspaceProvider>
    </AuthProvider>
  );
}

/** Answer `/auth/me/` and a single-page `/workspaces/` list. */
function stubWorkspaceApi(list: Workspace[]): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/auth/me/")) return authenticatedFetch();
      if (url.includes("/workspaces/")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            count: list.length,
            next: null,
            previous: null,
            results: list,
          }),
        } as unknown as Response;
      }
      return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
    })
  );
}

beforeEach(() => {
  sessionStorage.clear();
  vi.clearAllMocks();
  installLocalStorageStub();
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("WorkspaceContext / FE-002 logout race", () => {
  it("does not repopulate state when the workspace request resolves after logout", async () => {
    let resolveList!: (value: Workspace[]) => void;
    const deferred = new Promise<Workspace[]>((resolve) => {
      resolveList = resolve;
    });
    const listAllSpy = vi.spyOn(workspacesApi, "listAll").mockReturnValue(deferred);

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).includes("/auth/me/")) return authenticatedFetch();
        return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
      })
    );

    renderProvider();

    // Wait until the bootstrap effect actually issued the (still pending)
    // /workspaces/ request — this is the window the bug raced against.
    await waitFor(() => expect(listAllSpy).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("count").textContent).toBe("0");

    // Log out while the request is in flight.
    fireEvent.click(screen.getByTestId("logout"));
    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("0"));

    // Now let the stale response land. It must NOT repopulate the provider.
    await act(async () => {
      resolveList([makeWorkspace("ws-1")]);
      await deferred;
    });

    expect(screen.getByTestId("count").textContent).toBe("0");
    expect(screen.getByTestId("active-id").textContent).toBe(DEFAULT_WORKSPACE.id);
  });
});

describe("WorkspaceContext / R2F-005 unknown preset", () => {
  it("normalizes an unknown backend preset to 'standard' without throwing", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/auth/me/")) return authenticatedFetch();
        if (url.includes("/workspaces/")) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              count: 1,
              next: null,
              previous: null,
              results: [{ ...makeWorkspace("ws-ultra"), preset: "ultra" }],
            }),
          } as unknown as Response;
        }
        return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
      })
    );

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("1"));
    // "standard" hides global_baselines but shows baselines; an unknown
    // preset used to make PRESET_VISIBILITY[preset][feature] throw.
    expect(screen.getByTestId("visible").textContent).toBe("visible");
  });
});

/**
 * #2118 (audit finding S3-02): the active workspace was remembered in
 * sessionStorage only, so every new tab and every browser restart bootstrapped
 * into the *first* workspace of the list. The fix adds localStorage as a
 * second, longer-lived tier resolved strictly BEHIND sessionStorage:
 *
 *   1. sessionStorage["reqflow_workspace_id"]      — explicit per-tab choice and
 *      the E2E bootstrap hook (e2e/helpers/auth.ts → setWorkspaceId);
 *   2. localStorage["reqflow_workspace_id_last"]   — cross-tab/session memory;
 *   3. the first workspace of the loaded list.
 *
 * A persisted id that is no longer in the list (deleted workspace, lost
 * access) must degrade to case 3 — never to an empty selection or a crash.
 */
describe("WorkspaceContext / #2118 workspace persistence", () => {
  it("prefers sessionStorage over localStorage (explicit tab selection wins)", async () => {
    sessionStorage.setItem("reqflow_workspace_id", "ws-2");
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-1");
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-2");
  });

  it("falls back to localStorage when the tab has no session selection (#2118 fix)", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-2");
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-2");
  });

  it("starts on the first workspace when neither tier has a value", async () => {
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-1");
  });

  it("falls back to the first workspace when the persisted id is not in the list", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-deleted");
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-1");
  });

  it("persists an explicit switch into both storage tiers", async () => {
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderSwitchProvider("ws-2");

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-1");

    fireEvent.click(screen.getByTestId("switch"));

    expect(screen.getByTestId("active-id").textContent).toBe("ws-2");
    expect(sessionStorage.getItem("reqflow_workspace_id")).toBe("ws-2");
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBe("ws-2");
  });
});
