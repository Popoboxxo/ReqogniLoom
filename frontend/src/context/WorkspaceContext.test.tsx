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
import { MemoryRouter } from "react-router-dom";
import { AuthProvider, useAuth } from "./AuthContext";
import { DEFAULT_WORKSPACE, WorkspaceProvider, useWorkspace } from "./WorkspaceContext";
import { LinkTypeProvider } from "./LinkTypeContext";
import { NavigationShell } from "../components/NavigationShell/NavigationShell";
import { i18n } from "../i18n/index";
import { workspacesApi } from "../api/workspaces";
import { PLACEHOLDER_WORKSPACE_ID } from "../utils/workspaceId";
import type { Workspace } from "../types";

// #2341: the no-workspace-access gate lives in the real NavigationShell, but
// its heavy children are irrelevant here and only slow the suite down. Stub
// them exactly like NavigationShell.boundary.test.tsx does.
vi.mock("../components/NavigationShell/SidebarNavigation", () => ({
  SidebarNavigation: () => <div data-testid="sidebar-stub" />,
}));
vi.mock("../components/NavigationShell/BannerStack", () => ({
  BannerStack: () => null,
}));
vi.mock("../components/InterviewWidget/InterviewWidget", () => ({
  InterviewWidget: () => null,
}));
vi.mock("../components/DashboardViews/DashboardViews", () => ({
  default: () => <div data-testid="dashboard-stub" />,
}));
vi.mock("../components/UserProfileSettings/UserProfileSettings", () => ({
  default: () => <div data-testid="profile-stub" />,
}));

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

/**
 * #2341: a persisted id is only a CANDIDATE. It is adopted only when the
 * loaded list contains it, and the selection rules prefer a readable active
 * workspace over a persisted closed one. An empty list clears both tiers;
 * a failed load touches neither state nor storage.
 */
describe("WorkspaceContext / #2341 persisted-id validation", () => {
  it("overwrites both storage tiers when the persisted id is not in the list", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-deleted");
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-1");
    expect(sessionStorage.getItem("reqflow_workspace_id")).toBe("ws-1");
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBe("ws-1");
  });

  it("prefers a readable active workspace over a persisted closed one", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-closed");
    stubWorkspaceApi([
      makeWorkspace("ws-active"),
      { ...makeWorkspace("ws-closed"), is_active: false },
    ]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-active");
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBe("ws-active");
  });

  it("keeps a persisted closed workspace when it is the only readable one", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-closed");
    stubWorkspaceApi([{ ...makeWorkspace("ws-closed"), is_active: false }]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("1"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-closed");
  });

  it("falls back to the placeholder and clears both tiers on an empty list", async () => {
    sessionStorage.setItem("reqflow_workspace_id", "ws-gone");
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-gone");
    stubWorkspaceApi([]);

    renderProvider();

    // Wait for the load to settle (the storage clear is its observable marker;
    // active-id alone is already the placeholder before the request resolves).
    await waitFor(() => expect(sessionStorage.getItem("reqflow_workspace_id")).toBeNull());
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBeNull();
    expect(screen.getByTestId("active-id").textContent).toBe(DEFAULT_WORKSPACE.id);
    expect(DEFAULT_WORKSPACE.id).toBe(PLACEHOLDER_WORKSPACE_ID);
  });

  it("returns to the placeholder on logout but keeps both tiers for the next login", async () => {
    stubWorkspaceApi([makeWorkspace("ws-1")]);

    renderProvider();

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("1"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-1");

    fireEvent.click(screen.getByTestId("logout"));

    await waitFor(() =>
      expect(screen.getByTestId("active-id").textContent).toBe(PLACEHOLDER_WORKSPACE_ID)
    );
    // Deliberately NOT deleted: the next login revalidates them against the list.
    expect(sessionStorage.getItem("reqflow_workspace_id")).toBe("ws-1");
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBe("ws-1");
  });
});

/** Harness exposing the manual reload path (the empty state's Retry button). */
function ReloadHarness(): JSX.Element {
  const { workspaces, activeWorkspace, reloadWorkspaces } = useWorkspace();
  return (
    <div>
      <div data-testid="count">{workspaces.length}</div>
      <div data-testid="active-id">{activeWorkspace?.id ?? "none"}</div>
      <button type="button" data-testid="reload" onClick={() => void reloadWorkspaces()}>
        reload
      </button>
    </div>
  );
}

describe("WorkspaceContext / #2341 failed reload", () => {
  it("keeps the loaded list, the selection and both storage tiers on a failed reload", async () => {
    window.localStorage.setItem("reqflow_workspace_id_last", "ws-2");
    stubWorkspaceApi([makeWorkspace("ws-1"), makeWorkspace("ws-2")]);

    render(
      <AuthProvider>
        <WorkspaceProvider>
          <ReloadHarness />
        </WorkspaceProvider>
      </AuthProvider>
    );

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
    expect(screen.getByTestId("active-id").textContent).toBe("ws-2");

    // Deterministic failure: the reload's promise is rejected only once the
    // click has issued it, so the assertions below run after the state apply.
    let rejectReload!: (error: Error) => void;
    const reloadPromise = new Promise<Workspace[]>((_resolve, reject) => {
      rejectReload = reject;
    });
    const listAllSpy = vi.spyOn(workspacesApi, "listAll").mockReturnValueOnce(reloadPromise);
    fireEvent.click(screen.getByTestId("reload"));
    await waitFor(() => expect(listAllSpy).toHaveBeenCalledTimes(1));
    await act(async () => {
      rejectReload(new Error("network down"));
      await reloadPromise.catch(() => undefined);
    });

    // Nothing was cleared or replaced by the failure.
    expect(screen.getByTestId("count").textContent).toBe("2");
    expect(screen.getByTestId("active-id").textContent).toBe("ws-2");
    expect(sessionStorage.getItem("reqflow_workspace_id")).toBe("ws-2");
    expect(window.localStorage.getItem("reqflow_workspace_id_last")).toBe("ws-2");
  });
});

// ---------------------------------------------------------------------------
// #2341: the shell renders an explicit no-access state instead of the route
// tree once loading settles on the placeholder id, and never issues a
// workspace-scoped request with that unvalidated id.
// ---------------------------------------------------------------------------

function stubShellApi(list: Workspace[]): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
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
    if (url.includes("/link-types/")) {
      return { ok: true, status: 200, json: async () => [] } as unknown as Response;
    }
    return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderShell(path = "/"): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <WorkspaceProvider>
          <LinkTypeProvider>
            <NavigationShell />
          </LinkTypeProvider>
        </WorkspaceProvider>
      </AuthProvider>
    </MemoryRouter>
  );
}

/** URLs of all requests issued with the placeholder (unvalidated) id. */
function placeholderRequests(fetchMock: ReturnType<typeof vi.fn>): string[] {
  return fetchMock.mock.calls
    .map(([input]) => String(input))
    .filter((url) => url.includes(PLACEHOLDER_WORKSPACE_ID));
}

describe("WorkspaceContext / #2341 no readable workspace shell state", () => {
  it("shows the empty state instead of the routes when the list is empty", async () => {
    stubShellApi([]);

    renderShell();

    // Ready + empty -> "nothing to show", NOT the network-error copy. Waited
    // for by text: the no-access element also renders for one frame between
    // the auth restore and the workspace load, and only the settled copy
    // proves the list was actually loaded.
    expect(await screen.findByText(i18n.t("dashboard.empty"))).toBeInTheDocument();
    expect(screen.getByTestId("no-workspace-access")).toBeInTheDocument();
    expect(screen.queryByText(i18n.t("login.networkError"))).not.toBeInTheDocument();
    expect(screen.queryByTestId("dashboard-stub")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: i18n.t("actions.retry") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: i18n.t("nav.logout") })).toBeInTheDocument();
    // The sidebar stays mounted.
    expect(screen.getByTestId("sidebar-stub")).toBeInTheDocument();
  });

  it("shows the network-error copy when the workspace load fails", async () => {
    const fetchMock = stubShellApi([]);
    vi.spyOn(workspacesApi, "listAll").mockRejectedValueOnce(new Error("network down"));

    renderShell();

    expect(await screen.findByTestId("no-workspace-access")).toBeInTheDocument();
    expect(screen.getByText(i18n.t("login.networkError"))).toBeInTheDocument();
    expect(screen.queryByText(i18n.t("dashboard.empty"))).not.toBeInTheDocument();
    expect(placeholderRequests(fetchMock)).toEqual([]);
  });

  it("keeps the empty state visible while a retry is in flight", async () => {
    stubShellApi([]);

    renderShell();

    await screen.findByText(i18n.t("dashboard.empty"));

    // Retry: the list request stays pending. The empty state must NOT flip
    // back to the route tree against the placeholder id in the meantime.
    let resolveRetry!: (value: Workspace[]) => void;
    const retryPromise = new Promise<Workspace[]>((resolve) => {
      resolveRetry = resolve;
    });
    const listAllSpy = vi.spyOn(workspacesApi, "listAll").mockReturnValueOnce(retryPromise);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("actions.retry") }));
    await waitFor(() => expect(listAllSpy).toHaveBeenCalledTimes(1));

    expect(screen.getByTestId("no-workspace-access")).toBeInTheDocument();
    expect(screen.getByText(i18n.t("dashboard.empty"))).toBeInTheDocument();
    expect(screen.queryByTestId("dashboard-stub")).not.toBeInTheDocument();

    await act(async () => {
      resolveRetry([makeWorkspace("ws-1")]);
      await retryPromise;
    });

    expect(await screen.findByTestId("dashboard-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("no-workspace-access")).not.toBeInTheDocument();
  });

  it("never requests the placeholder id (link types, banners, preferences)", async () => {
    const fetchMock = stubShellApi([]);

    renderShell();

    await screen.findByTestId("no-workspace-access");
    expect(placeholderRequests(fetchMock)).toEqual([]);
  });

  it("keeps /profile reachable without a readable workspace", async () => {
    stubShellApi([]);

    renderShell("/profile");

    expect(await screen.findByTestId("profile-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("no-workspace-access")).not.toBeInTheDocument();
  });

  it("keeps /profile/ (trailing slash) reachable too", async () => {
    stubShellApi([]);

    renderShell("/profile/");

    expect(await screen.findByTestId("profile-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("no-workspace-access")).not.toBeInTheDocument();
  });
});
