/**
 * ARCH-L1-001 ReactFrontend — workspace switcher keyboard + filter contract.
 *
 * leaf_id: COMP-RF-001 (NavigationShell / sidebar workspace switcher)
 * req_id:  REQ-L2-RF-012 (Workspace-Konfigurations-UI + Workspace-Switcher),
 *          issue #2102
 *
 * Issue #2102: a tenant with 77 workspaces had an unusable switcher — no
 * filter field, no arrow-key navigation, no Escape, no focus return. The
 * reducer surfaces pinned here are exactly the four that were missing:
 *
 *   1. typing filters by name (case-insensitive substring) and an empty
 *      match set is announced ("Keine Treffer"), not silently blank;
 *   2. ArrowDown/ArrowUp move the active option (`aria-activedescendant` on
 *      the filter input, focus stays in the input), Enter selects it;
 *   3. Escape closes the popup and returns focus to the trigger
 *      (`data-testid="workspace-switcher"`);
 *   4. selecting a workspace writes it to the user-level Q1 preference
 *      `ui.workspace.recent_ids`, which drives the "Zuletzt verwendet" group.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { AuthProvider } from "../context/AuthContext";
import { WorkspaceProvider } from "../context/WorkspaceContext";
import { ThemeProvider } from "../context/ThemeContext";
import { SidebarNavigation } from "../components/NavigationShell/SidebarNavigation";
import type { Workspace } from "../types";

vi.mock("../api/themePalettes");

vi.mock("../api/preferences", () => ({
  preferencesApi: {
    get: vi.fn(async () => null),
    update: vi.fn(async () => ({})),
  },
  OPTIONAL_FEATURES: ["adr", "risk", "issue", "diagrams", "icds", "metrics"] as const,
}));

// Issue #2103 moved the global search into `components/GlobalSearch`, which
// imports more of this module than the sidebar itself does. `importOriginal`
// keeps the real exports and only stubs the HTTP call — the same shape the
// neighbouring SidebarNavigation test uses, so neither file has to track the
// module's constant surface by hand.
vi.mock("../api/search", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/search")>();
  return {
    ...actual,
    searchApi: {
      search: vi.fn(async () => ({
        results: [],
        total_count: 0,
        page: 1,
        limit: 10,
        query: "",
      })),
    },
  };
});

vi.mock("../api/version", () => ({
  versionApi: {
    getVersion: vi.fn(async () => ({ app_version: "0.0.0", commit_short: "abc" })),
  },
}));

function makeWorkspace(id: string, name: string): Workspace {
  return {
    id,
    name,
    preset: "standard",
    terminology_profile: "se_mode",
    language: "en",
    is_active: true,
    closed_at: null,
    closed_by: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  } as Workspace;
}

// Server order is what the switcher renders for the non-recent rows, so the
// fixtures pin it (ArrowDown from index 0 must land on "Beta Service").
const WORKSPACES = [
  makeWorkspace("ws-alpha", "Alpha Platform"),
  makeWorkspace("ws-beta", "Beta Service"),
  makeWorkspace("ws-gamma", "Gamma Suite"),
  makeWorkspace("ws-delta", "Delta Ops"),
];

vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    list: vi.fn(async () => ({
      count: 4,
      next: null,
      previous: null,
      results: WORKSPACES,
    })),
    listAll: vi.fn(async () => WORKSPACES),
    create: vi.fn(),
    update: vi.fn(),
    setPreset: vi.fn(),
    closeWorkspace: vi.fn(),
    reactivateWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
  },
}));

function jsonResponse(status: number, body: unknown): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    json: async () => body,
  } as unknown as Response;
}

interface RecordedRequest {
  url: string;
  method: string;
  body: unknown;
}

let requests: RecordedRequest[] = [];
/** Effective preference values the stub answers with (server-side state). */
let effectiveValues: Record<string, unknown> = {};

/**
 * Auth + Q1 preference routes. A PATCH's values are folded into
 * `effectiveValues`, mirroring the real server where a write invalidates the
 * effective read (so the recents group must survive the refetch).
 */
function installFetchRouter(): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      const body =
        typeof init?.body === "string" ? (JSON.parse(init.body) as unknown) : null;
      requests.push({ url, method, body });

      if (url.includes("/preference-values/")) {
        if (method === "PATCH") {
          const values =
            (body as { values?: Record<string, unknown> } | null)?.values ?? {};
          for (const [key, value] of Object.entries(values)) {
            if (value === null) delete effectiveValues[key];
            else effectiveValues[key] = value;
          }
          return jsonResponse(200, {
            scope: "user",
            workspace_id: null,
            values: effectiveValues,
          });
        }
        return jsonResponse(200, {
          workspace_id: null,
          values: Object.fromEntries(
            Object.entries(effectiveValues).map(([key, value]) => [
              key,
              { value, source: "user" },
            ])
          ),
        });
      }

      return jsonResponse(200, {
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
      });
    })
  );
}

function renderSidebar(): void {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/"]}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <SidebarNavigation />
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

// jsdom in this test runtime does not provide window.localStorage (ThemeProvider
// reads it synchronously on mount) — same stub as SidebarNavigation.test.tsx.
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

function recentPatches(): RecordedRequest[] {
  return requests.filter(
    (request) =>
      request.method === "PATCH" &&
      request.url.includes("/users/me/preference-values/")
  );
}

/** Opens the switcher and returns the filter input. */
async function openSwitcher(): Promise<HTMLInputElement> {
  const trigger = await screen.findByTestId("workspace-switcher");
  fireEvent.click(trigger);
  return (await screen.findByTestId("workspace-switcher-filter")) as HTMLInputElement;
}

function optionNames(): string[] {
  return screen
    .queryAllByTestId("workspace-switcher-option")
    .map((node) => node.getAttribute("data-workspace-name") ?? "");
}

beforeEach(() => {
  vi.clearAllMocks();
  installLocalStorageStub();
  sessionStorage.clear();
  requests = [];
  effectiveValues = {};
  installFetchRouter();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("WorkspaceSwitcher — filter (issue #2102)", () => {
  it("narrows the options to a case-insensitive name substring", async () => {
    renderSidebar();
    const filter = await openSwitcher();

    expect(optionNames()).toEqual([
      "Alpha Platform",
      "Beta Service",
      "Gamma Suite",
      "Delta Ops",
    ]);

    fireEvent.change(filter, { target: { value: "SUI" } });

    await waitFor(() => expect(optionNames()).toEqual(["Gamma Suite"]));
    expect(filter).toHaveFocus();
  });

  it("announces an empty result set instead of rendering a silent blank list", async () => {
    renderSidebar();
    const filter = await openSwitcher();

    fireEvent.change(filter, { target: { value: "zzz-no-such-workspace" } });

    expect(await screen.findByTestId("workspace-switcher-no-results")).toHaveTextContent(
      /Keine Treffer|No matches/
    );
    expect(optionNames()).toEqual([]);
  });
});

describe("WorkspaceSwitcher — keyboard (issue #2102)", () => {
  it("moves the active option with ArrowDown while focus stays in the filter", async () => {
    renderSidebar();
    const filter = await openSwitcher();
    const listbox = screen.getByTestId("workspace-switcher-listbox");

    // First option is active on open.
    expect(filter).toHaveAttribute(
      "aria-activedescendant",
      within(listbox).getAllByTestId("workspace-switcher-option")[0].id
    );

    fireEvent.keyDown(filter, { key: "ArrowDown" });

    await waitFor(() =>
      expect(filter).toHaveAttribute(
        "aria-activedescendant",
        within(listbox).getAllByTestId("workspace-switcher-option")[1].id
      )
    );
    // The input never loses focus while arrowing — that is what keeps typing
    // and the filter consistent with the highlighted row.
    expect(filter).toHaveFocus();
  });

  it("selects the arrow-highlighted workspace on Enter and closes the popup", async () => {
    renderSidebar();
    const trigger = await screen.findByTestId("workspace-switcher");
    const filter = await openSwitcher();

    fireEvent.keyDown(filter, { key: "ArrowDown" });
    fireEvent.keyDown(filter, { key: "Enter" });

    // "Beta Service" is the second row in server order.
    await waitFor(() => expect(trigger).toHaveTextContent("Beta Service"));
    expect(screen.queryByTestId("workspace-switcher-popover")).toBeNull();
    expect(trigger).toHaveFocus();

    // The pick is recorded as the newest recent, at user level.
    await waitFor(() => expect(recentPatches().length).toBeGreaterThan(0));
    expect(recentPatches()[0].body).toEqual({
      values: { "ui.workspace.recent_ids": ["ws-beta"] },
    });
  });

  it("closes on Escape and returns focus to the trigger", async () => {
    renderSidebar();
    const trigger = await screen.findByTestId("workspace-switcher");
    const filter = await openSwitcher();
    expect(filter).toHaveFocus();

    fireEvent.keyDown(filter, { key: "Escape" });

    await waitFor(() => expect(screen.queryByTestId("workspace-switcher-popover")).toBeNull());
    expect(trigger).toHaveFocus();
  });

  it("ArrowUp at the first row does not wrap out of range", async () => {
    renderSidebar();
    const filter = await openSwitcher();
    const listbox = screen.getByTestId("workspace-switcher-listbox");

    fireEvent.keyDown(filter, { key: "ArrowUp" });

    expect(filter).toHaveAttribute(
      "aria-activedescendant",
      within(listbox).getAllByTestId("workspace-switcher-option")[0].id
    );
  });
});

describe("WorkspaceSwitcher — recents (issue #2102)", () => {
  it("renders the persisted recents as a group above the rest", async () => {
    effectiveValues = { "ui.workspace.recent_ids": ["ws-gamma"] };
    renderSidebar();
    await openSwitcher();
    await waitFor(() => expect(screen.queryByTestId("workspace-switcher-recent-heading")).not.toBeNull());

    expect(screen.getByTestId("workspace-switcher-recent-heading")).toHaveTextContent(
      /Zuletzt verwendet|Recently used/
    );
    // Recent first, then the remaining workspaces — each exactly once.
    expect(optionNames()).toEqual([
      "Gamma Suite",
      "Alpha Platform",
      "Beta Service",
      "Delta Ops",
    ]);
  });
});
