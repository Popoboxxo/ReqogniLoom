/**
 * #2341 shell loading gate.
 *
 * While the workspace bootstrap has not settled, the route tree must NOT
 * mount against the placeholder workspace id (interactions in that window are
 * discarded when the validated id arrives). Once it settles, the existing
 * behaviour stays: routes for a validated workspace, the no-access state for a
 * placeholder. `/profile` is user-scoped and stays exempt from both.
 */
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resolveLocaleKey } from "./i18n-test-helpers";
import { NavigationShell } from "../components/NavigationShell/NavigationShell";

const PLACEHOLDER_ID = "00000000-0000-0000-0000-000000000000";
const VALIDATED_ID = "11111111-2222-3333-4444-555555555555";

const workspaceMock = vi.hoisted(() => ({
  /** `null` = no WorkspaceProvider mounted (the boundary test's setup). */
  state: null as { activeWorkspace: { id: string } | null } | null,
  status: "idle" as "idle" | "loading" | "loaded" | "failed",
  reloadWorkspaces: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => resolveLocaleKey(key) ?? key,
    i18n: { language: "de" },
  }),
}));

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    isAuthenticated: true,
    status: "authenticated",
    user: { id: "1" },
    restore: { phase: "idle", failure: null, retry: () => undefined },
  }),
}));

vi.mock("../context/WorkspaceContext", () => ({
  useOptionalWorkspace: () => workspaceMock.state,
  useWorkspace: () => ({
    ...(workspaceMock.state ?? {}),
    reloadWorkspaces: workspaceMock.reloadWorkspaces,
  }),
  useWorkspaceBootstrapStatus: () => workspaceMock.status,
}));

// Keep the shell's other children inert so the assertions only see the gate.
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

function renderShell(path = "/"): void {
  render(
    <MemoryRouter initialEntries={[path]}>
      <NavigationShell />
    </MemoryRouter>
  );
}

describe("NavigationShell workspace bootstrap gate (#2341)", () => {
  beforeEach(() => {
    workspaceMock.state = { activeWorkspace: { id: PLACEHOLDER_ID } };
    workspaceMock.status = "loading";
    workspaceMock.reloadWorkspaces.mockClear();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders an accessible loading gate instead of the route tree while loading", () => {
    renderShell("/");

    const gate = screen.getByTestId("workspace-bootstrap-loading");
    expect(gate).toBeInTheDocument();
    expect(gate).toHaveAttribute("role", "status");
    expect(gate).toHaveAttribute("aria-busy", "true");
    expect(gate).toHaveTextContent(resolveLocaleKey("loading") ?? "loading");
    expect(screen.queryByTestId("dashboard-stub")).not.toBeInTheDocument();
    expect(screen.queryByTestId("no-workspace-access")).not.toBeInTheDocument();
  });

  it("renders the routes once the bootstrap settled on a validated workspace", async () => {
    workspaceMock.state = { activeWorkspace: { id: VALIDATED_ID } };
    workspaceMock.status = "loaded";

    renderShell("/");

    expect(await screen.findByTestId("dashboard-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-bootstrap-loading")).not.toBeInTheDocument();
    expect(screen.queryByTestId("no-workspace-access")).not.toBeInTheDocument();
  });

  it("keeps the no-access state for a settled placeholder workspace", () => {
    workspaceMock.status = "loaded";

    renderShell("/");

    expect(screen.getByTestId("no-workspace-access")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-bootstrap-loading")).not.toBeInTheDocument();
    expect(screen.queryByTestId("dashboard-stub")).not.toBeInTheDocument();
  });

  it("keeps the no-access state when the bootstrap failed", () => {
    workspaceMock.status = "failed";

    renderShell("/");

    expect(screen.getByTestId("no-workspace-access")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-bootstrap-loading")).not.toBeInTheDocument();
  });

  it("keeps /profile exempt from the gate while loading", async () => {
    renderShell("/profile");

    expect(await screen.findByTestId("profile-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-bootstrap-loading")).not.toBeInTheDocument();
  });

  it("does not gate without a WorkspaceProvider (boundary-test contract)", async () => {
    workspaceMock.state = null;
    // Even a 'loading' status must not gate when no provider is mounted: the
    // shell cannot know whether a bootstrap is actually running.
    workspaceMock.status = "loading";

    renderShell("/");

    expect(await screen.findByTestId("dashboard-stub")).toBeInTheDocument();
    expect(screen.queryByTestId("workspace-bootstrap-loading")).not.toBeInTheDocument();
  });
});
