/**
 * Unit tests for useDashboardData (Issue #2131 — single aggregate request).
 *
 * req_id: REQ-119, REQ-049, REQ-L2-RF-002, REQ-L3-RF002-001
 *
 * The hook used to fan out one ``requirementsApi.listAll(ws.id)`` request PER
 * workspace via ``useQueries`` — 77 requests on a tenant with 77 workspaces.
 * It now issues exactly ONE ``workspacesApi.overview()`` request and attaches
 * each workspace's KPIs from that single response.
 *
 * Verifies:
 *   - exactly one overview request regardless of workspace count (no N+1)
 *   - no per-workspace requirementsAPI list is issued
 *   - each workspace row is enriched with its own numbers from the response
 *   - isLoading while the (workspace bootstrap or overview) request is in flight
 *   - empty tenant returns no rows and zeroed totals, no NaN
 *   - a failed overview request surfaces as a page-level error
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import { useDashboardData, EMPTY_OVERVIEW_TOTALS } from "./useDashboardData";
import { i18n } from "../../i18n/index";
import type { WorkspaceState } from "../../context/WorkspaceContext";
import type { Workspace, WorkspaceOverview } from "../../types";

vi.mock("../../api/workspaces");
vi.mock("../../api/requirements");
vi.mock("../../context/WorkspaceContext");
vi.mock("../../context/AuthContext");

import * as workspacesModule from "../../api/workspaces";
import * as requirementsModule from "../../api/requirements";
import * as workspaceContext from "../../context/WorkspaceContext";
import * as authContext from "../../context/AuthContext";

const WORKSPACES: Workspace[] = Array.from({ length: 5 }, (_, i) => ({
  id: `ws-${i}`,
  name: `Workspace ${i}`,
  preset: "standard",
  terminology_profile: "se_mode",
  language: "en",
  theme: "default",
  is_active: true,
  closed_at: null,
  closed_by: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}));

const OVERVIEW: WorkspaceOverview = {
  workspaces: WORKSPACES.map((ws, i) => ({
    workspace_id: ws.id,
    name: ws.name,
    open_requirements: i + 1,
    open_issues: i + 10,
    change_requests_awaiting_approval: i,
    last_activity_at: null,
  })),
  totals: {
    workspaces: 5,
    open_requirements: 15,
    open_issues: 60,
    change_requests_awaiting_approval: 10,
    active_workspaces_30d: 0,
  },
};

function createWrapper(queryClient: QueryClient) {
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

const noop = (): void => undefined;

/**
 * Builds a fully typed `WorkspaceState` mock. `useDashboardData` consumes only
 * `workspaces`, `activeWorkspace` and `isLoadingWorkspace`, but the hook's
 * return type requires the whole surface — enumerating it here keeps the test
 * type-checked instead of widening the mock to `any`.
 */
function workspaceState(overrides: Partial<WorkspaceState> = {}): WorkspaceState {
  return {
    activeWorkspace: null,
    workspaces: [],
    isLoadingWorkspace: false,
    setActiveWorkspace: noop,
    isFeatureVisible: () => true,
    terminologyLabel: (key: string) => key,
    reloadWorkspaces: async () => undefined,
    userOverrides: null,
    hideAllOptional: false,
    setFeatureVisible: async () => undefined,
    setHideAllOptional: async () => undefined,
    resetFeatureOverride: async () => undefined,
    isFeatureOverridden: () => false,
    markLanguageOverrideActive: noop,
    clearLanguageOverride: noop,
    ...overrides,
  };
}

function newQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

describe("useDashboardData (Issue #2131)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue(
      workspaceState({ workspaces: WORKSPACES, activeWorkspace: WORKSPACES[0] })
    );
    vi.mocked(authContext.useAuth).mockReturnValue({
      tenantId: "tenant-a",
    } as unknown as ReturnType<typeof authContext.useAuth>);
  });

  afterEach(() => {
    void i18n.changeLanguage("en");
  });

  it("issues exactly ONE overview request for five workspaces (no N+1)", async () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockResolvedValue(OVERVIEW);

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(workspacesModule.workspacesApi.overview).toHaveBeenCalledTimes(1);
    expect(requirementsModule.requirementsApi.listAll).not.toHaveBeenCalled();
  });

  it("enriches each workspace with its own numbers from the single response", async () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockResolvedValue(OVERVIEW);

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.workspaces).toHaveLength(5);
    expect(result.current.workspaces[0].open_requirements).toBe(1);
    expect(result.current.workspaces[0].open_issues).toBe(10);
    expect(result.current.workspaces[4].open_requirements).toBe(5);
    expect(result.current.workspaces[4].open_issues).toBe(14);
    expect(result.current.totals.open_requirements).toBe(15);
    expect(result.current.error).toBeNull();
  });

  it("is loading while the overview request is in flight", () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockReturnValue(new Promise(() => {}));

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    expect(result.current.isLoading).toBe(true);
    expect(result.current.workspaces).toEqual([]);
  });

  it("returns no rows and zeroed totals for an empty tenant", async () => {
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue(workspaceState());
    vi.mocked(workspacesModule.workspacesApi.overview).mockResolvedValue({
      workspaces: [],
      totals: { ...EMPTY_OVERVIEW_TOTALS },
    });

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.workspaces).toEqual([]);
    expect(result.current.totals).toEqual(EMPTY_OVERVIEW_TOTALS);
  });

  it("surfaces a failed overview request as a page-level error", async () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockRejectedValue(
      new Error("overview down")
    );

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.error).toBeTruthy();
  });

  // M-1430: a failed overview must not erase the workspace list, which comes
  // from WorkspaceContext and does not depend on the overview request.
  it("keeps the workspace list when the overview request fails", async () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockRejectedValue(
      new Error("overview down")
    );

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(result.current.error).toBeTruthy();
    expect(result.current.workspaces).toHaveLength(WORKSPACES.length);
    expect(result.current.workspaces.map((ws) => ws.name)).toEqual(WORKSPACES.map((ws) => ws.name));
  });

  // M-1431: the error message is part of the i18n UI, not a hardcoded
  // English string.
  it("localises the overview error message", async () => {
    await i18n.changeLanguage("de");
    vi.mocked(workspacesModule.workspacesApi.overview).mockRejectedValue(
      new Error("overview down")
    );

    const { result } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.error).toBe("Workspace-Übersicht konnte nicht geladen werden.");
  });

  // M-1432: the tenant-wide overview is cached per tenant, so switching
  // tenants in the same SPA session cannot serve the previous tenant's KPIs.
  it("scopes the overview cache key by tenant", async () => {
    vi.mocked(workspacesModule.workspacesApi.overview).mockResolvedValue(OVERVIEW);

    const { result, rerender } = renderHook(() => useDashboardData(), {
      wrapper: createWrapper(newQueryClient()),
    });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(workspacesModule.workspacesApi.overview).toHaveBeenCalledTimes(1);

    vi.mocked(authContext.useAuth).mockReturnValue({
      tenantId: "tenant-b",
    } as unknown as ReturnType<typeof authContext.useAuth>);
    rerender();

    await waitFor(() => expect(workspacesModule.workspacesApi.overview).toHaveBeenCalledTimes(2));
  });
});
