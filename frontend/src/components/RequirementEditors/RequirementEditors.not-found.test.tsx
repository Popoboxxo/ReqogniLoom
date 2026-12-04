/**
 * G5.2 (#1405 R1-06) — a detail request that answers HTTP 404 must render the
 * shared `artifact-not-found` state, not the generic editor error banner.
 *
 * The distinction matters: "reload" is the wrong affordance for a deleted or
 * unknown id — retrying can never succeed — and rendering the empty editor
 * placeholder made a 404 look like "nothing selected yet". Every other
 * failure (here: 500) keeps the page-level banner, and that contrast is what
 * this suite pins: the 404 test also asserts the banner is *absent*, the 500
 * test asserts `artifact-not-found` is absent.
 *
 * Mock setup mirrors `RequirementEditors.groups.test.tsx`: the real page
 * renders inside its providers, the API modules are stubbed, and the detail
 * read is rejected with a typed `ApiRequestError` so the hook's real
 * `getApiErrorMeta` status mapping is exercised (only `extractErrorMessage`
 * is stubbed).
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";

vi.mock("react-i18next", async (importActual) => {
  const actual = await importActual<typeof import("react-i18next")>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string, fallback?: string) =>
        resolveLocaleKey(key) ?? fallback ?? key,
      i18n: { language: "de", t: (key: string) => resolveLocaleKey(key) ?? key },
      ready: true,
    }),
  };
});

vi.mock("../../api/client", async (importActual) => {
  const actual = await importActual<typeof import("../../api/client")>();
  return {
    ...actual,
    getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
    extractErrorMessage: vi.fn().mockReturnValue("Error"),
    setAuthToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    apiClient: {
      get: vi.fn((path?: string) =>
        Promise.resolve(
          path === "/auth/me/"
            ? {
                user: {
                  id: "u-1",
                  username: "tester",
                  email: "t@x.test",
                  first_name: "",
                  last_name: "",
                  is_active: true,
                  tenant_id: "t-1",
                  roles: ["editor"],
                },
                tenant_id: "t-1",
                roles: ["editor"],
              }
            : {},
        ),
      ),
      post: vi.fn().mockResolvedValue({}),
      put: vi.fn().mockResolvedValue({}),
      patch: vi.fn().mockResolvedValue({}),
      delete: vi.fn().mockResolvedValue({}),
    },
  };
});

vi.mock("../../api/requirements", () => ({
  requirementsApi: {
    list: vi.fn(),
    listAll: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    get: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
    getTransitions: vi.fn().mockResolvedValue({
      current_state: "draft",
      states: ["draft"],
      allowed_transitions: [],
    }),
    transition: vi.fn().mockResolvedValue({}),
    aiDecomposeNextLevel: vi
      .fn()
      .mockResolvedValue({ drafts: [], parent_requirement_id: "req-1" }),
  },
}));

vi.mock("../../api/tracelinks", () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi.fn().mockResolvedValue({ results: [] }),
    create: vi.fn(),
    delete: vi.fn(),
    impact: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../../api/traceability", () => ({
  traceabilityApi: { resolve: vi.fn().mockResolvedValue([]) },
}));

vi.mock("../../api/workspaces", () => ({
  workspacesApi: { list: vi.fn(), downloadPdfReport: vi.fn() },
}));

vi.mock("../../api/testcases", () => ({
  testcasesApi: { list: vi.fn().mockResolvedValue({ results: [], count: 0 }) },
}));

vi.mock("../../api/groups", () => ({
  loadGroupsWithMembers: vi.fn().mockResolvedValue([]),
  groupsApi: {
    list: vi.fn(),
    create: vi.fn(),
    members: vi.fn(),
    addMember: vi.fn(),
    removeMember: vi.fn(),
    moveMember: vi.fn(),
  },
}));

// Must be imported AFTER the vi.mock calls.
import RequirementEditors from "./RequirementEditors";
import { requirementsApi } from "../../api/requirements";
import { ApiRequestError } from "../../api/errors";
import { AuthProvider } from "../../context/AuthContext";
import { WorkspaceProvider } from "../../context/WorkspaceContext";
import { ThemeProvider } from "../../context/ThemeContext";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";

// jsdom in this test runtime does not provide window.localStorage, which
// ThemeProvider (a WorkspaceProvider dependency) reads synchronously on mount.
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
installLocalStorageStub();

const REQUIREMENT = {
  id: "req-1",
  workspace_id: "ws-001",
  artifact_id: "art-req-1",
  title: "Brake pressure",
  description: "",
  category: "functional",
  status: "draft",
  change_reason: "",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

function renderDeepLink(): ReturnType<typeof render> {
  sessionStorage.setItem("reqflow_token", "test-token");
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/requirements/req-1"]}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <Routes>
                <Route path="/requirements/:id" element={<RequirementEditors />} />
              </Routes>
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("RequirementEditors — unknown requirement id (G5.2)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    vi.mocked(requirementsApi.listAll).mockResolvedValue([REQUIREMENT]);
  });

  it("renders artifact-not-found for a 404 instead of the error banner", async () => {
    vi.mocked(requirementsApi.get).mockRejectedValue(
      new ApiRequestError({ status: 404, code: "NOT_FOUND" }),
    );

    renderDeepLink();

    const notFound = await screen.findByTestId("artifact-not-found");
    expect(notFound).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "Element nicht gefunden",
      }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("artifact-not-found-back")).toHaveAttribute(
      "href",
      "/requirements",
    );
    // The generic banner offered "Reload" — a 404 must not.
    expect(
      screen.queryByTestId("requirements-reload-btn"),
    ).not.toBeInTheDocument();
    // The list stays usable; only the detail pane names the missing artifact.
    expect(screen.getByTestId("req-list-toolbar")).toBeInTheDocument();
  });

  it("keeps the error banner for a 500 and renders no artifact-not-found", async () => {
    vi.mocked(requirementsApi.get).mockRejectedValue(
      new ApiRequestError({ status: 500, message: "boom" }),
    );

    renderDeepLink();

    await waitFor(() => {
      expect(screen.getByTestId("requirements-reload-btn")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("artifact-not-found")).not.toBeInTheDocument();
  });
});
