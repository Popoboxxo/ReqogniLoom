/**
 * Unit tests for SystemHealthDialog — build/commit version indicator.
 *
 * Verifies:
 *   - Renders nothing when isOpen is false
 *   - Fetches and displays app_version + commit_short once the version
 *     endpoint resolves (#74: the public endpoint only ever returns these
 *     two fields — no full commit hash or build timestamp)
 *   - Shows an "unavailable" marker (without crashing the dialog) when the
 *     version fetch fails, while the health snapshot still renders
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";

vi.mock("../../api/admin-ops");
vi.mock("../../api/version");
vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string => {
    if (typeof fallbackOrOptions === "string") return fallbackOrOptions;
    if (fallbackOrOptions && typeof fallbackOrOptions === "object") {
      const { defaultValue, ...vars } = fallbackOrOptions as Record<string, unknown> & {
        defaultValue?: string;
      };
      let out = defaultValue ?? key;
      for (const [k, v] of Object.entries(vars)) {
        out = out.replace(`{{${k}}}`, String(v));
      }
      return out;
    }
    return key;
  };
  return { useTranslation: () => ({ t }) };
});

import * as adminOpsModule from "../../api/admin-ops";
import * as versionModule from "../../api/version";
import { SystemHealthDialog } from "./SystemHealthDialog";

const mockSnapshot = {
  components: [{ name: "database", status: "ok" as const, detail: "reachable" }],
  recent_events: [],
};

describe("SystemHealthDialog — version indicator", () => {
  beforeEach(() => {
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue(mockSnapshot);
  });

  it("renders nothing when isOpen is false", () => {
    const { container } = render(<SystemHealthDialog isOpen={false} onClose={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("displays app_version and commit_short once resolved", async () => {
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "0.2.0",
      commit_short: "abcdef1",
    });

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId("system-health-version")).toHaveTextContent("abcdef1");
    });
    expect(screen.getByTestId("system-health-version")).toHaveTextContent("v0.2.0");
  });

  it("displays only commit_short when app_version is unknown", async () => {
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "unknown",
      commit_short: "abcdef1",
    });

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId("system-health-version")).toHaveTextContent("Version: abcdef1");
    });
    expect(screen.getByTestId("system-health-version")).not.toHaveTextContent("v0.2.0");
  });

  it("shows an unavailable marker without crashing when the version fetch fails", async () => {
    vi.mocked(versionModule.versionApi.getVersion).mockRejectedValue(new Error("network error"));

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId("system-health-version")).toHaveTextContent("Version: unavailable");
    });
    // Health snapshot (independent fetch) still renders normally.
    await waitFor(() => {
      expect(screen.getByTestId("system-health-components")).toBeInTheDocument();
    });
  });

  it("omits the version indicator entirely while the fetch is still pending", () => {
    vi.mocked(versionModule.versionApi.getVersion).mockReturnValue(
      new Promise(() => {
        // Never resolves within this test — asserts the pre-fetch state.
      })
    );

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    expect(screen.queryByTestId("system-health-version")).not.toBeInTheDocument();
  });
});

describe("SystemHealthDialog — 'unknown' status explanation (#706)", () => {
  it("shows an explanatory hint for a component with status 'unknown' (e.g. celery_beat)", async () => {
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue({
      components: [
        { name: "database", status: "ok" as const, detail: "reachable" },
        {
          name: "celery_beat",
          status: "unknown" as const,
          detail: "3 periodic task(s) configured (process liveness not verified)",
        },
      ],
      recent_events: [],
    });
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "unknown",
      commit_short: "abcdef1",
    });

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    const hint = await screen.findByTestId("system-health-unknown-hint-celery_beat");
    expect(hint).toHaveAttribute(
      "title",
      "This check cannot verify process liveness from this endpoint by design — it does not mean the component is down."
    );
    // Audit M-480: the hint is keyboard reachable and the explanation is
    // exposed as its accessible description, not only as a hover tooltip.
    expect(hint).toHaveAttribute("tabindex", "0");
    const describedBy = hint.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy ?? "")).toHaveTextContent(
      "This check cannot verify process liveness from this endpoint by design"
    );
  });

  it("does not render the 'unknown' hint for components with a definitive status", async () => {
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue({
      components: [{ name: "database", status: "ok" as const, detail: "reachable" }],
      recent_events: [],
    });
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "unknown",
      commit_short: "abcdef1",
    });

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    await waitFor(() => {
      expect(screen.getByTestId("system-health-components")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("system-health-unknown-hint-database")).not.toBeInTheDocument();
  });
});

/**
 * Issue #954 — the admin dialog footer buttons were hand-styled inline while
 * every entity dialog used the shared `.btn-*` classes. They now use the same
 * classes, so their height/radius come from the button metric tokens.
 */
describe("SystemHealthDialog — design-system buttons (issue #954)", () => {
  it("renders its footer buttons with the shared .btn-* classes", async () => {
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue(mockSnapshot);
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "1.0.0",
      commit_short: "abcdef1",
    });

    render(<SystemHealthDialog isOpen onClose={vi.fn()} />);

    const refresh = await screen.findByTestId("system-health-refresh");
    const done = screen.getByTestId("system-health-done");

    expect(refresh).toHaveClass("btn-secondary");
    expect(done).toHaveClass("btn-primary");
    expect(refresh.getAttribute("style")).toBeNull();
    expect(done.getAttribute("style")).toBeNull();
  });
});
