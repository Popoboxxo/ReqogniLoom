/**
 * Smoke tests for TraceabilityView (REQ-053 coverage).
 *
 * req_id: REQ-053, REQ-L2-RF-006
 *
 * Verifies:
 *   - TraceabilityView renders loading indicator while data is in-flight
 *   - TraceabilityView renders the view container after data resolves
 *   - TraceabilityView renders trace links grouped by type
 *   - "Add Link" button is present
 *   - Error state renders when the API call fails
 *
 * TraceabilityView does not use TanStack Query — it fires parallel fetch
 * calls inside useEffect. All API modules are mocked so no real network
 * calls are made. #425: endpoints now navigate via useNavigate(), mocked
 * below so tests don't need a real <Router>.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import React from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { Requirement, TraceLink } from "../../types";
import type { RequirementCoverageReport } from "../../api/requirements";

// ---------------------------------------------------------------------------
// Module mocks (must precede component import)
// ---------------------------------------------------------------------------

const { mockNavigate } = vi.hoisted(() => ({ mockNavigate: vi.fn() }));
const { mockResolveRefs } = vi.hoisted(() => ({ mockResolveRefs: vi.fn() }));

vi.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate,
}));

// #2342: the view resolves endpoint metadata through this helper (which
// chunks by the backend's RESOLVE_BATCH_LIMIT and degrades failed batches).
// Mocked at the boundary so the view test can assert *that* one batched
// call replaces the former entity-list walks without depending on the
// chunking constant (covered by artifactRefs.test.ts).
vi.mock("../../api/artifactRefs", () => ({
  resolveArtifactRefs: (...a: unknown[]) => mockResolveRefs(...a),
  resolveArtifactRef: (id: string) => mockResolveRefs([id]),
}));

vi.mock("../../api/tracelinks");
vi.mock("../../api/traceability");
vi.mock("../../api/requirements");
vi.mock("../../api/architecture");
vi.mock("../../api/artifacts");
vi.mock("../../api/testcases");
vi.mock("../../api/risks");
vi.mock("../../api/issues");
vi.mock("../../api/adrs");
vi.mock("../../api/stakeholder-need");
vi.mock("../../api/icds");
vi.mock("../../api/workspaces");
vi.mock("../../context/WorkspaceContext");
// Minimal i18next stand-in: honours the `t(key, defaultValue, options)`
// signature *including* `{{placeholder}}` interpolation, so tests can assert
// on rendered counts instead of on raw template strings.
vi.mock("react-i18next", () => {
  const interpolate = (template: string, opts?: Record<string, unknown>): string =>
    opts
      ? template.replace(/\{\{(\w+)\}\}/g, (match, name: string) =>
          opts[name] === undefined ? match : String(opts[name])
        )
      : template;
  const t = (key: string, second?: unknown, third?: unknown): string => {
    const fallback = typeof second === "string" ? second : undefined;
    const opts = (typeof second === "object" && second !== null ? second : third) as
      Record<string, unknown> | undefined;
    return interpolate(fallback ?? key, opts);
  };
  return { useTranslation: () => ({ t }) };
});
// Stub CreateTraceLinkDialog so it does not pull in more dependencies.
// #2104: the stub honours `isOpen`, so the view-level wiring test can assert
// that a closed dialog renders no body at all.
vi.mock("../shared/CreateTraceLinkDialog", () => ({
  CreateTraceLinkDialog: ({ isOpen }: { isOpen: boolean }) =>
    isOpen ? React.createElement("div", { "data-testid": "create-link-dialog-stub" }) : null,
}));

import * as tracelinksModule from "../../api/tracelinks";
import * as traceabilityModule from "../../api/traceability";
import * as requirementsModule from "../../api/requirements";
import * as archModule from "../../api/architecture";
import * as artifactsModule from "../../api/artifacts";
import * as testcasesModule from "../../api/testcases";
import * as risksModule from "../../api/risks";
import * as issuesModule from "../../api/issues";
import * as adrsModule from "../../api/adrs";
import * as needsModule from "../../api/stakeholder-need";
import * as icdsModule from "../../api/icds";
import * as workspaceContext from "../../context/WorkspaceContext";

import TraceabilityView, {
  TRACEABILITY_PAGE_SIZE,
  MAX_RENDERED_INTERACTIVE_ELEMENTS,
} from "./TraceabilityView";

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const MOCK_WORKSPACE = { id: "ws-trace-001", name: "Traceability WS", preset: "extended" };

const MOCK_LINKS = [
  {
    id: "tl-001",
    workspace_id: "ws-trace-001",
    source_id: "req-001",
    target_id: "arch-001",
    // Task 16 retired `implements` (merged into `allocated-to`); Task 23
    // shrank the frontend label fallback to the eight built-in types that
    // replaced it, so this fixture uses the still-valid successor.
    link_type: "allocated-to",
    created_at: "2026-01-15T08:00:00Z",
  },
  {
    id: "tl-002",
    workspace_id: "ws-trace-001",
    source_id: "req-001",
    target_id: "tc-001",
    link_type: "verifies",
    created_at: "2026-01-16T08:00:00Z",
  },
];

const EMPTY_PAGE = { results: [] };
// listAll()-backed APIs (issue C) return a plain array, not a paginated page.
const EMPTY_LIST: unknown[] = [];

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/**
 * Mock the progressive link walk (#2104).
 *
 * The view calls `tracelinksApi.listAllProgressively(workspaceId, onPage)`
 * and paints every page the callback reports. This helper mirrors that
 * contract: one page containing `rows`, then the merged array as return value.
 * `total` lets a test decouple the reported backend total from the rows
 * actually delivered (i.e. simulate "page 1 of 15 painted").
 */
function mockLinks(rows: TraceLink[], total: number = rows.length): void {
  // #2104: the view paints `listFirstPage` first, then the progressive walk.
  vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockResolvedValue({
    count: total,
    next: null,
    previous: null,
    results: rows.slice(0, 100),
  });
  vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockImplementation(
    async (_workspaceId, onPage) => {
      onPage?.(rows, { loaded: rows.length, total, page: 1 });
      return rows;
    }
  );
}

function setupDefaultMocks(): void {
  vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
    activeWorkspace: MOCK_WORKSPACE,
  } as any);
  mockLinks(EMPTY_LIST as any);
  mockResolveRefs.mockResolvedValue({});
  vi.mocked(requirementsModule.requirementsApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(archModule.architectureApi.list).mockResolvedValue(EMPTY_PAGE as any);
  vi.mocked(testcasesModule.testcasesApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(artifactsModule.artifactsApi.list).mockResolvedValue(EMPTY_PAGE as any);
  vi.mocked(risksModule.risksApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(issuesModule.issuesApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(adrsModule.adrsApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(needsModule.stakeholderNeedApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(icdsModule.icdsApi.listAll).mockResolvedValue(EMPTY_LIST as any);
  vi.mocked(traceabilityModule.traceabilityApi.cycles).mockResolvedValue({
    cycles: [],
    count: 0,
  } as any);
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("TraceabilityView (REQ-053 smoke tests)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
  });

  it("[REQ-053] shows loading indicator initially while fetching trace data", () => {
    // Make the primary list call never resolve so loading stays true
    vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockReturnValue(
      new Promise<never>(() => {})
    );
    vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockReturnValue(
      new Promise(() => {})
    );

    render(<TraceabilityView />);

    // The loading panel carries the status role; the Spinner inside adds its
    // own status live region (M-141), so pin the panel rather than a count.
    expect(screen.getByTestId("traceability-loading")).toHaveAttribute("role", "status");
  });

  it("[REQ-053] renders traceability-view container after data resolves", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-view")).toBeInTheDocument();
    });
    // Loading indicator gone after load
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("[REQ-053] renders Add TraceLink button when data has loaded", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    // Use the stable data-testid to avoid ambiguity with other buttons
    expect(screen.getByTestId("tracelink-create-btn")).toBeInTheDocument();
  });

  it("[REQ-053] renders links grouped by type after data resolves", async () => {
    mockLinks(MOCK_LINKS);
    vi.mocked(requirementsModule.requirementsApi.listAll).mockResolvedValue([
      { id: "req-001", title: "Navigation accuracy <= 1m CEP", workspace_id: "ws-trace-001" },
    ] as any);
    vi.mocked(archModule.architectureApi.list).mockResolvedValue({
      results: [{ id: "arch-001", title: "GPS Receiver Module", workspace_id: "ws-trace-001" }],
    } as any);

    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    // Both link types should appear as section headings (data-testid="tracelink-type")
    const linkTypeBadges = screen.getAllByTestId("tracelink-type");
    const linkTypeTexts = linkTypeBadges.map((el) => el.textContent ?? "");
    expect(linkTypeTexts.some((t) => /allocation/i.test(t))).toBe(true);
    expect(linkTypeTexts.some((t) => /verification/i.test(t))).toBe(true);
  });

  it("[REQ-053] renders error alert when API fetch fails with a non-404 error", async () => {
    vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockRejectedValue({
      error: { message: "internal server error" },
    });
    vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockRejectedValue({
      error: { message: "internal server error" },
    });

    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByRole("alert")).toBeInTheDocument();
    });
    expect(screen.getByText(/internal server error/i)).toBeInTheDocument();
  });

  it("[REQ-053] renders empty state gracefully when no links exist", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });
    expect(screen.getByTestId("traceability-view")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Issue #2124 — every state of the route carries exactly one <h1>
// ---------------------------------------------------------------------------

/**
 * `/traceability` was the one route of 28 without an <h1>: the loading and
 * error branches replaced the whole page (header included) instead of only
 * its body, so the heading outline lost its entry point for as long as the
 * trace-link walk ran. The settled page already rendered exactly one.
 *
 * The i18n stub in this file returns the *key* when no default value is
 * given, so `t("nav.traceability")` renders as "nav.traceability" — asserted
 * as a case-insensitive substring, which is all the level-1 contract needs.
 */
describe("TraceabilityView — one <h1> in every state (#2124)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
  });

  it("renders exactly one <h1> while the first page is still loading", () => {
    vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockReturnValue(
      new Promise<never>(() => {})
    );
    vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockReturnValue(
      new Promise(() => {})
    );

    render(<TraceabilityView />);

    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent(/traceability/i);
  });

  it("renders exactly one <h1> when the load failed", async () => {
    vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockRejectedValue({
      error: { message: "internal server error" },
    });
    vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockRejectedValue({
      error: { message: "internal server error" },
    });

    render(<TraceabilityView />);

    await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent(/traceability/i);
  });

  it("renders exactly one <h1> once the data has settled", async () => {
    render(<TraceabilityView />);

    await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });
});

// ---------------------------------------------------------------------------
// Issue #413 — readable endpoints + coverage
// ---------------------------------------------------------------------------

/**
 * Artifact ids differ from entity ids on purpose: that mismatch is the whole
 * bug. `req-001` is the Requirement id, `art-req-001` its backing Artifact —
 * and only the latter ever appears in a TraceLink.
 */
const COVERAGE_LINKS = [
  {
    id: "tl-100",
    source_id: "art-tc-001",
    source_title: "TC-1 Login smoke test",
    source_type: "TestCase",
    target_id: "art-req-001",
    target_title: "Login must be possible",
    target_type: "Requirement",
    link_type: "verifies",
    version: 1,
    created_at: "2026-02-01T08:00:00Z",
  },
  {
    id: "tl-101",
    source_id: "art-req-002",
    source_title: "Password rotation",
    source_type: "Requirement",
    target_id: "art-arch-001",
    target_title: "AuthModule",
    target_type: "ArchitectureElement",
    link_type: "allocated-to",
    version: 1,
    created_at: "2026-02-01T09:00:00Z",
  },
];

const COVERAGE_REQUIREMENTS = [
  {
    id: "req-001",
    artifact_id: "art-req-001",
    uid: "REQ-1",
    title: "Login must be possible",
    workspace_id: "ws-trace-001",
    // V6: the trace row reads the level off the requirement response.
    level: 2,
    tier_name: "System Requirement",
  },
  {
    id: "req-002",
    artifact_id: "art-req-002",
    uid: "REQ-2",
    title: "Password rotation",
    workspace_id: "ws-trace-001",
  },
];

/** #2331: the server summary the coverage panel renders target/ampel from. */
const COVERAGE_REPORT: RequirementCoverageReport = {
  summary: {
    total: 2,
    covered: 1,
    percentage: 50.0,
    pending_ai_review: 0,
    target_ratio: 0.8,
    status_light: "warn",
    uncovered_requirement_ids: ["req-002"],
  },
  requirements: [],
};

describe("TraceabilityView — readable endpoints and coverage (#413)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    mockLinks(COVERAGE_LINKS);
    vi.mocked(requirementsModule.requirementsApi.listAll).mockResolvedValue(
      COVERAGE_REQUIREMENTS as unknown as Requirement[]
    );
    vi.mocked(requirementsModule.requirementsApi.coverageReport).mockResolvedValue(COVERAGE_REPORT);
  });

  it("[#413] renders endpoint titles and artifact types instead of bare UUID pairs", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item").length).toBe(2);
    });

    // Section order groups by link_type (Task 23: the shared label map now
    // only orders the eight built-in types, not all legacy ones) — locate
    // the "verifies" link's endpoints by content rather than assuming a
    // fixed array index, so this stays correct regardless of that order.
    const sources = screen.getAllByTestId("tracelink-source");
    const targets = screen.getAllByTestId("tracelink-target");
    const verifiesIndex = sources.findIndex((el) =>
      el.textContent?.includes("TC-1 Login smoke test")
    );
    expect(verifiesIndex).toBeGreaterThanOrEqual(0);
    expect(targets[verifiesIndex]).toHaveTextContent("Login must be possible");
    // Artifact type badge accompanies each endpoint
    expect(screen.getAllByTestId("tracelink-source-type")[verifiesIndex]).toHaveTextContent(
      "TestCase"
    );
    expect(screen.getAllByTestId("tracelink-target-type")[verifiesIndex]).toHaveTextContent(
      "Requirement"
    );
  });

  it("[#425] endpoint entries are keyboard-operable buttons that open the right entity route", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item").length).toBe(2);
    });

    // Locate the "verifies" link's target by content (see comment above) —
    // link_type section order is not what this test is about.
    const targets = screen.getAllByTestId("tracelink-target");
    const target = targets.find((el) => el.textContent?.includes("Login must be possible"));
    expect(target).toBeDefined();
    // A real <button>, not inert text — reachable via Tab, operable via Enter/click.
    expect(target!.tagName).toBe("BUTTON");

    await user.click(target!);

    // target_id "art-req-001" (Artifact.id) resolves via COVERAGE_REQUIREMENTS
    // to Requirement.id "req-001" (#414's artifact-id vs entity-id gap) — the
    // route must use the entity id, not the artifact id.
    expect(mockNavigate).toHaveBeenCalledWith("/requirements/req-001");
  });

  // V6 (triage 2026-11-10 §V6): the V-Modell level was readable in the
  // requirement list only. The trace row now carries the same neutral badge,
  // fed by the requirement response the coverage surface already loads.
  it("[V6] shows the level badge on a requirement endpoint", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item").length).toBe(2);
    });

    const targets = screen.getAllByTestId("tracelink-target");
    const requirementTarget = targets.find((el) =>
      el.textContent?.includes("Login must be possible")
    );
    expect(requirementTarget).toBeDefined();

    const badge = within(requirementTarget!).getByTestId("tracelink-target-level");
    // Compact alias in the badge, the workspace ladder name as its tooltip —
    // the same pairing the requirement list uses (`reqTierPrefix` + title).
    expect(badge).toHaveTextContent("L2");
    expect(badge).toHaveAttribute("title", "System Requirement");
  });

  it("[#413] marks requirement endpoints as verified / not verified", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-coverage-badge").length).toBeGreaterThan(0);
    });

    const badges = screen.getAllByTestId("tracelink-coverage-badge");
    const covered = badges.map((b) => b.getAttribute("data-covered"));
    // req-001 is verified by TC-1, req-002 has no verifying test
    expect(covered).toContain("true");
    expect(covered).toContain("false");
  });

  it("[#413] summarises coverage over all requirements", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-coverage-summary")).toBeInTheDocument();
    });
    const summary = screen.getByTestId("traceability-coverage-summary").textContent ?? "";
    expect(summary).toContain("1");
    expect(summary).toContain("2");
  });

  it("[#2331] renders the target and traffic light next to the ratio", async () => {
    render(<TraceabilityView />);

    const badge = await screen.findByTestId("traceability-coverage-status");
    // The ampel is never colour-only: the verdict is text inside the badge.
    expect(badge).toHaveAttribute("data-status", "warn");
    expect(badge.textContent).toBeTruthy();

    const summary = screen.getByTestId("traceability-coverage-summary");
    // Target comes from the report (0.8 -> 80 %), not a duplicated constant.
    expect(summary).toHaveTextContent("traceability.coverageTarget");
    expect(summary).toHaveTextContent("traceability.coverageRatio");
  });

  it("[#413] 'not covered' filter lists requirements without a verifying test", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-uncovered-toggle")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("traceability-uncovered-toggle"));

    const items = await screen.findAllByTestId("uncovered-requirement-item");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent("Password rotation");
    // The covered requirement must not be listed
    expect(screen.queryByText(/Login must be possible/)).not.toBeInTheDocument();
  });

  it("[#413] counts a requirement without any trace link as uncovered", async () => {
    vi.mocked(requirementsModule.requirementsApi.listAll).mockResolvedValue([
      ...COVERAGE_REQUIREMENTS,
      {
        id: "req-003",
        artifact_id: "art-req-003",
        uid: "REQ-3",
        title: "Orphan requirement",
        workspace_id: "ws-trace-001",
      },
    ] as any);

    const user = userEvent.setup();
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-uncovered-toggle")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("traceability-uncovered-toggle"));

    const items = await screen.findAllByTestId("uncovered-requirement-item");
    expect(items.map((i) => i.textContent ?? "").join(" ")).toContain("Orphan requirement");
  });
});

// ---------------------------------------------------------------------------
// Task 10 (Schnitt 4a) — Impact on-demand drawer
// ---------------------------------------------------------------------------

const IMPACT_ARTIFACTS = [
  {
    id: "art-req-001",
    title: "Login must be possible",
    artifact_type: "Requirement",
    workspace_id: "ws-trace-001",
  },
];

describe("TraceabilityView — impact drawer (Task 10)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    vi.mocked(artifactsModule.artifactsApi.list).mockResolvedValue({
      results: IMPACT_ARTIFACTS,
    } as never);
  });

  it("[Task 10] no longer navigates to /impact via full-page reload (source-level)", () => {
    const source = readFileSync(resolve(__dirname, "TraceabilityView.tsx"), "utf-8");
    expect(source.match(/window\.location\.assign/g) ?? []).toHaveLength(0);
    expect(source).not.toMatch(/window\.location\s*\.\s*href\s*=/);
  });

  it("[Task 10] keeps the impact preset handoff contract unchanged", () => {
    const presetSource = readFileSync(
      resolve(__dirname, "..", "ImpactView", "impact-preset.ts"),
      "utf-8"
    );
    expect(presetSource).toContain("IMPACT_PRESET_STORAGE_KEY");
    expect(presetSource).toContain("interface ImpactPreset");
    expect(presetSource).toContain("artifactType");
  });

  it("[Task 10] the permanent impact column is gone from the split grid", () => {
    const source = readFileSync(resolve(__dirname, "TraceabilityView.tsx"), "utf-8");
    // The Impact panel is no longer passed as the SplitView `detail` slot.
    expect(source).not.toContain("detail={detailPanel}");
    expect(source).not.toContain("detailPanel = (");
    expect(source).toMatch(/<SplitView\s+list=\{listPanel\}\s*\/>/);
  });

  it("[Task 10] drawer is closed initially and opens only on the trigger click", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);
    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    expect(screen.queryByTestId("impact-drawer")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("impact-open-btn"));

    expect(screen.getByTestId("impact-drawer")).toBeInTheDocument();
    // The panel content moved into the drawer: no standing impact column.
    expect(screen.getByTestId("impact-panel")).toBeInTheDocument();
  });

  it("[Task 10] drawer opens with the correct impact data (auto-selected artifact)", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);
    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    await user.click(screen.getByTestId("impact-open-btn"));

    // The picker lives inside the drawer now; opening auto-selects the first
    // workspace artifact so the drawer always shows concrete impact data.
    expect(screen.getByTestId("impact-artifact-select")).toHaveValue(IMPACT_ARTIFACTS[0].id);
    const data = screen.getByTestId("impact-drawer-data");
    expect(data).toHaveTextContent("Requirement");
    expect(data).toHaveTextContent("art-req-001");
  });

  it("[Task 10] Escape closes the drawer and returns focus to the trigger", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);
    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    const trigger = screen.getByTestId("impact-open-btn");
    await user.click(trigger);
    expect(screen.getByTestId("impact-drawer")).toBeInTheDocument();

    await user.keyboard("{Escape}");

    await waitFor(() => {
      expect(screen.queryByTestId("impact-drawer")).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });

  it("[Task 10] drawer is a real modal with focus trap (aria-modal, Tab cycle)", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);
    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    await user.click(screen.getByTestId("impact-open-btn"));
    const drawer = screen.getByTestId("impact-drawer");
    expect(drawer).toHaveAttribute("role", "dialog");
    expect(drawer).toHaveAttribute("aria-modal", "true");

    for (let i = 0; i < 5; i += 1) {
      await user.tab();
      expect(drawer.contains(document.activeElement)).toBe(true);
    }
  });
});

// ---------------------------------------------------------------------------
// Issue #2104 — bounded rendering (pagination + DOM/button cap) and the
// "closed dialog renders nothing" contract of the create dialog.
// ---------------------------------------------------------------------------

/** `count` links spread over three link types, with distinct titles. */
function makeLinks(count: number) {
  const types = ["verifies", "allocated-to", "derives-from"];
  return Array.from({ length: count }, (_, i) => ({
    id: `tl-page-${i}`,
    workspace_id: "ws-trace-001",
    source_id: `art-src-${i}`,
    source_title: `Source ${i}`,
    source_type: "Requirement",
    target_id: `art-tgt-${i}`,
    target_title: `Target ${i}`,
    target_type: "ArchitectureElement",
    link_type: types[i % types.length],
    version: 1,
    created_at: "2026-03-01T08:00:00Z",
  }));
}

describe("TraceabilityView — bounded rendering (#2104)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
  });

  it("[#2104] renders at most one page of links, not the whole set", async () => {
    const links = makeLinks(TRACEABILITY_PAGE_SIZE * 3 + 7);
    mockLinks(links, links.length);

    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-list")).toBeInTheDocument();
    });

    // Only one page is mounted, even though 307 links were delivered.
    expect(screen.getAllByTestId("tracelink-item")).toHaveLength(TRACEABILITY_PAGE_SIZE);
    expect(screen.getByTestId("traceability-list")).toHaveAttribute(
      "data-rendered-rows",
      String(TRACEABILITY_PAGE_SIZE)
    );
  }, 30000);

  it("[#2104] never mounts more interactive elements than the documented cap", async () => {
    const links = makeLinks(TRACEABILITY_PAGE_SIZE * 4);
    mockLinks(links, links.length);

    const { container } = render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("traceability-list")).toBeInTheDocument();
    });

    const buttons = container.querySelectorAll(
      "button, a[href], input, select, textarea, [tabindex]:not([tabindex='-1'])"
    );
    // 4× the page size was delivered; the render must still be bounded.
    expect(screen.getAllByTestId("tracelink-item")).toHaveLength(TRACEABILITY_PAGE_SIZE);
    expect(buttons.length).toBeLessThanOrEqual(MAX_RENDERED_INTERACTIVE_ELEMENTS);
  }, 30000);

  it("[#2104] switching page replaces the rendered rows instead of appending", async () => {
    const user = userEvent.setup();
    const links = makeLinks(TRACEABILITY_PAGE_SIZE * 2);
    mockLinks(links, links.length);

    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getByTestId("tracelink-pagination")).toBeInTheDocument();
    });

    // Rows are grouped by link type, so assert on the rendered *set* rather
    // than on a fixed first row.
    const renderedText = (): string =>
      screen
        .getAllByTestId("tracelink-item")
        .map((el) => el.textContent ?? "")
        .join(" ");

    expect(renderedText()).toContain("Source 0(");
    expect(renderedText()).not.toContain(`Source ${TRACEABILITY_PAGE_SIZE}(`);

    await user.click(screen.getByTestId("tracelink-pagination-next"));

    await waitFor(() => {
      expect(screen.getByTestId("traceability-list")).toHaveAttribute("data-page", "2");
    });

    // Still exactly one page — replacement, not accumulation.
    expect(screen.getAllByTestId("tracelink-item")).toHaveLength(TRACEABILITY_PAGE_SIZE);
    const secondPageText = renderedText();
    expect(secondPageText).toContain(`Source ${TRACEABILITY_PAGE_SIZE}(`);
    expect(secondPageText).not.toContain("Source 0(");
    expect(screen.getByTestId("tracelink-pagination-status")).toHaveTextContent("Seite 2");

    // Back to page 1 restores the original rows.
    await user.click(screen.getByTestId("tracelink-pagination-prev"));
    await waitFor(() => {
      expect(screen.getByTestId("traceability-list")).toHaveAttribute("data-page", "1");
    });
    expect(renderedText()).toContain("Source 0(");
  }, 30000);

  it("[#2104] shows determinate progress while the background walk is running", async () => {
    // 3 links delivered, 30 reported, and the walk never settles: this is the
    // exact mid-flight state the progress bar exists for.
    const partial = makeLinks(3);
    vi.mocked(tracelinksModule.tracelinksApi.listFirstPage).mockResolvedValue({
      count: 30,
      next: null,
      previous: null,
      results: partial,
    });
    vi.mocked(tracelinksModule.tracelinksApi.listAllProgressively).mockImplementation(
      async (_workspaceId, onPage) => {
        onPage?.(partial, { loaded: partial.length, total: 30, page: 1 });
        return new Promise<never>(() => {});
      }
    );

    render(<TraceabilityView />);

    // Rows are already on screen while progress continues — not a blank screen.
    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item")).toHaveLength(3);
    });
    expect(screen.getByTestId("traceability-progress")).toBeInTheDocument();
    expect(screen.getByTestId("traceability-progress-count")).toHaveTextContent("3 / 30");
    const progressbar = screen.getByRole("progressbar");
    expect(progressbar).toHaveAttribute("aria-valuenow", "3");
    // A nameless progressbar is announced as "progress bar" only; the visible
    // label is what names it.
    expect(screen.getByRole("progressbar", { name: "Traceability wird geladen" })).toBe(
      progressbar
    );
  });

  it("[#2104] hides the progress bar once the walk completed", async () => {
    mockLinks(makeLinks(3), 3);

    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item")).toHaveLength(3);
    });
    expect(screen.queryByTestId("traceability-progress")).not.toBeInTheDocument();
  });

  it("[#2104] a closed create dialog renders no dialog body", async () => {
    const user = userEvent.setup();
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(screen.queryByRole("status")).not.toBeInTheDocument();
    });

    // Mounted with isOpen=false — the dialog body must not exist in the DOM.
    expect(screen.queryByTestId("create-link-dialog-stub")).not.toBeInTheDocument();

    // …and it appears only when the explicit create action opens it.
    await user.click(screen.getByTestId("tracelink-create-btn"));
    expect(await screen.findByTestId("create-link-dialog-stub")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// H-169 — a failed enrichment batch must settle the view instead of leaving
// it in `isEnriching` forever (and must not become an unhandled rejection).
// ---------------------------------------------------------------------------

describe("TraceabilityView — failed enrichment (H-169)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    mockLinks(makeLinks(2));
  });

  it("settles out of 'enriching' and keeps the painted rows when enrichment rejects", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.mocked(requirementsModule.requirementsApi.listAll).mockRejectedValue({
      error: { message: "enrichment exploded" },
    });

    render(<TraceabilityView />);

    // Rows were painted before enrichment ran …
    await waitFor(() => {
      expect(screen.getAllByTestId("tracelink-item").length).toBe(2);
    });
    // … and the list settles: `aria-busy` is cleared once enrichment failed.
    // Before the fix the rejection was unhandled and this stayed "true".
    await waitFor(() => {
      expect(screen.getByTestId("traceability-list")).not.toHaveAttribute("aria-busy", "true");
    });
    // The usable link list is kept instead of being replaced by an error page.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(consoleError).toHaveBeenCalled();
    consoleError.mockRestore();
  });
});

// ---------------------------------------------------------------------------
// Issue #2342 — request reduction on /traceability.
//
// The view used to enrich its rows by walking the complete entity lists of
// seven artifact types (testcases, risks, issues, adrs, needs, icds,
// architecture) on top of the requirement list. Every endpoint title/type is
// already in the link payload, and the entity id needed for navigation is
// resolved by ONE batched /traceability/resolve/ call over the ids that
// actually appear. These tests pin that contract so the fan-out cannot
// silently return.
// ---------------------------------------------------------------------------

describe("TraceabilityView — batched endpoint resolution (#2342)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    mockLinks(COVERAGE_LINKS);
    vi.mocked(requirementsModule.requirementsApi.listAll).mockResolvedValue(
      COVERAGE_REQUIREMENTS as unknown as Requirement[]
    );
  });

  it("resolves endpoint metadata once instead of walking every entity list", async () => {
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(mockResolveRefs).toHaveBeenCalledTimes(1);
    });

    // Exactly the distinct Artifact ids of the rendered links, in link order.
    expect(mockResolveRefs).toHaveBeenCalledWith([
      "art-tc-001",
      "art-req-001",
      "art-req-002",
      "art-arch-001",
    ]);

    // The seven former enrichment walks must not run.
    expect(testcasesModule.testcasesApi.listAll).not.toHaveBeenCalled();
    expect(risksModule.risksApi.listAll).not.toHaveBeenCalled();
    expect(issuesModule.issuesApi.listAll).not.toHaveBeenCalled();
    expect(adrsModule.adrsApi.listAll).not.toHaveBeenCalled();
    expect(needsModule.stakeholderNeedApi.listAll).not.toHaveBeenCalled();
    expect(icdsModule.icdsApi.listAll).not.toHaveBeenCalled();
    expect(archModule.architectureApi.list).not.toHaveBeenCalled();

    // What the view genuinely needs in full is still loaded: requirements
    // for the coverage surface, artifacts for the impact picker.
    expect(requirementsModule.requirementsApi.listAll).toHaveBeenCalledTimes(1);
    expect(artifactsModule.artifactsApi.list).toHaveBeenCalledTimes(1);
  });

  it("makes an endpoint of a non-list type navigable via its resolved route", async () => {
    const user = userEvent.setup();
    mockResolveRefs.mockResolvedValue({
      "art-tc-001": { title: "TC-1 Login smoke test", route: "/testcases/tc-entity-1" },
    });

    render(<TraceabilityView />);

    // Rows paint before enrichment settles; wait for the resolved route to be
    // applied (the endpoint becomes a button only then).
    const testCaseSource = await waitFor(() => {
      const el = screen
        .getAllByTestId("tracelink-source")
        .find((node) => node.textContent?.includes("TC-1 Login smoke test"));
      expect(el).toBeDefined();
      expect(el!.tagName).toBe("BUTTON");
      return el!;
    });

    await user.click(testCaseSource);

    expect(mockNavigate).toHaveBeenCalledWith("/testcases/tc-entity-1");
  });

  it("keeps an unresolved endpoint as inert text instead of a dead link", async () => {
    // Default resolve answer: nothing resolved → empty route map.
    render(<TraceabilityView />);

    await waitFor(() => {
      expect(mockResolveRefs).toHaveBeenCalled();
    });

    // Requirement endpoints still navigate through the requirement list…
    const requirementSource = await waitFor(() => {
      const el = screen
        .getAllByTestId("tracelink-source")
        .find((node) => node.textContent?.includes("Password rotation"));
      expect(el?.tagName).toBe("BUTTON");
      return el!;
    });
    expect(requirementSource.tagName).toBe("BUTTON");
    // …the TestCase endpoint has no route and must not pretend to have one.
    const testCaseSource = screen
      .getAllByTestId("tracelink-source")
      .find((node) => node.textContent?.includes("TC-1 Login smoke test"));
    expect(testCaseSource?.tagName).not.toBe("BUTTON");
  });
});
