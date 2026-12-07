/**
 * ARCH-L1-001 ReactFrontend — root route naming regression (#2117, variant A).
 *
 * leaf_id: COMP-RF-002 (DashboardViews)
 * req_id:  REQ-L3-RF002-001 (Workspace-Kartenliste mit Metriken),
 *          REQ-L3-RF002-003 (Navigation von Dashboard zu Workspace-Detail)
 *
 * Issue #2117 (S3-01): the route `/` is a *workspace selector* — it lists
 * every workspace of the tenant as a card and a click on a card switches the
 * active workspace and navigates to `/requirements`. It does not aggregate
 * project status or activity across workspaces, so the labels "Übersicht" /
 * "Dashboard" promised a project overview the page never delivered.
 *
 * Variant A (the scope of #2117) does not build that overview: the promise
 * itself was split off into #2131, and only the *name* is made honest here —
 * "Workspace-Auswahl" (DE) / "Workspace selection" (EN). The feature-flag key
 * (`dashboard`), the route, the component/file names and the REQ annotations
 * are deliberately unchanged, so the traceability of the three implemented
 * L3 requirements above stays intact.
 *
 * Both surfaces that name this page are covered, in both languages:
 *   1. the sidebar nav link to `/` (`SidebarNavigation` → `nav.dashboard`), and
 *   2. the page's own `<h1>` (`DashboardViews` → `PageHeader` → `nav.dashboard`).
 *
 * A guard assertion on the raw locale files prevents the old wording from
 * silently coming back.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { AuthProvider } from "../context/AuthContext";
import { WorkspaceProvider } from "../context/WorkspaceContext";
import { ThemeProvider } from "../context/ThemeContext";
import { SidebarNavigation } from "../components/NavigationShell/SidebarNavigation";
import DashboardViews from "../components/DashboardViews/DashboardViews";
import { i18n } from "../i18n/index";
import de from "../i18n/locales/de.json";
import en from "../i18n/locales/en.json";
import type { Workspace } from "../types";

vi.mock("../api/preferences", () => ({
  preferencesApi: {
    get: vi.fn(async () => null),
    update: vi.fn(async () => ({})),
  },
  OPTIONAL_FEATURES: ["adr", "risk", "issue", "diagrams", "icds", "metrics"] as const,
}));

// Issue #2103: the sidebar's global search owns its own HTTP surface; only the
// call is stubbed here, the module's constants stay real.
vi.mock("../api/search", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/search")>();
  return {
    ...actual,
    searchApi: {
      search: vi.fn(async () => ({ results: [], total_count: 0, page: 1, limit: 10, query: "" })),
    },
  };
});

vi.mock("../api/version", () => ({
  versionApi: { getVersion: vi.fn(async () => ({ app_version: "0.0.0", commit_short: "abc" })) },
}));

// `useDashboardData` augments every workspace with its requirement metrics via
// `GET /api/v1/requirements/?workspace_id=…`; an empty list keeps the page on
// its real rendering path (cards + header) without a network round-trip.
vi.mock("../api/requirements", () => ({
  requirementsApi: {
    list: vi.fn(async () => ({ count: 0, next: null, previous: null, results: [] })),
    listAll: vi.fn(async () => []),
  },
}));

let nextListResult: unknown = { count: 0, next: null, previous: null, results: [] };

vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    list: vi.fn(async () => nextListResult),
    listAll: vi.fn(async () => (nextListResult as { results?: unknown[] }).results ?? []),
    create: vi.fn(),
    update: vi.fn(async (_id: string, data: Record<string, unknown>) => data),
    setPreset: vi.fn(),
    closeWorkspace: vi.fn(),
    reactivateWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
  },
}));

function setListWorkspace(language: "de" | "en"): void {
  const ws: Partial<Workspace> = {
    id: "ws-test",
    name: "Test",
    preset: "standard",
    terminology_profile: "se_mode",
    language,
    is_active: true,
    closed_at: null,
    closed_by: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
  nextListResult = { count: 1, next: null, previous: null, results: [ws] };
}

function stubAuthFetch(): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        ({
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
        }) as unknown as Response
    )
  );
}

// jsdom does not provide window.localStorage in this test runtime and
// ThemeProvider reads it synchronously on mount.
function installLocalStorageStub(): void {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => void store.clear(),
    },
  });
}

/** Mount the sidebar plus the `/` page inside every provider they need. */
function renderRootRoute(): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/"]}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <SidebarNavigation />
              <DashboardViews />
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

const EXPECTED_LABEL: Record<"de" | "en", string> = {
  de: "Workspace-Auswahl",
  en: "Workspace selection",
};

const OLD_LABELS: Record<"de" | "en", string> = {
  de: "Übersicht",
  en: "Dashboard",
};

describe("Root route is named as the workspace selector it is (#2117)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    installLocalStorageStub();
    sessionStorage.clear();
    stubAuthFetch();
  });

  afterEach(() => {
    // testing-library unmounts automatically; only the shared i18n singleton
    // has to be reset so the next file starts on the browser-default locale.
    void i18n.changeLanguage("en");
  });

  it.each(["de", "en"] as const)(
    "[%s] nav link to / and the page h1 render the honest name",
    async (language) => {
      setListWorkspace(language);
      renderRootRoute();

      await waitFor(() => {
        expect(i18n.language).toBe(language);
      });

      const expected = EXPECTED_LABEL[language];
      const old = OLD_LABELS[language];

      // Surface 1 — the sidebar link that leads to `/`.
      const navLink = await screen.findByRole("link", { name: expected });
      expect(navLink).toHaveAttribute("href", "/");

      // Surface 2 — the page's own title.
      const heading = screen.getByRole("heading", { level: 1 });
      expect(heading).toHaveTextContent(expected);

      // Neither surface may still advertise the old promise.
      expect(screen.queryByRole("link", { name: old })).not.toBeInTheDocument();
      expect(heading.textContent).not.toContain(old);
    }
  );

  it("keeps both locale files on the honest wording (guard against silent rollback)", () => {
    expect(de.nav.dashboard).toBe(EXPECTED_LABEL.de);
    expect(en.nav.dashboard).toBe(EXPECTED_LABEL.en);

    // Case-insensitive: "Übersicht"/"Dashboard" must not reappear in any
    // spelling (e.g. "dashboard"/"uebersicht") for this key.
    expect(de.nav.dashboard.toLowerCase()).not.toContain("übersicht");
    expect(de.nav.dashboard.toLowerCase()).not.toContain("uebersicht");
    expect(en.nav.dashboard.toLowerCase()).not.toContain("dashboard");
  });

  it("leaves the sidebar section label `overview` untouched — it names the group, not the page", () => {
    expect(de.nav.groupOverview).toBe("Allgemein");
    expect(en.nav.groupOverview).toBe("Overview");
  });
});
