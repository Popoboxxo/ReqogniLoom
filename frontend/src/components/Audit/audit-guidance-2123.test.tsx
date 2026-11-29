/**
 * audit-guidance-2123.test.tsx
 *
 * GitHub #2123 (beta.8 UI audit finding W3, "SE-Auditor: 48.797 Zeichen ohne
 * Führung"). The page rendered 48k characters of findings without telling the
 * reader what any of it meant or what to do next. This suite pins the guidance
 * obligations the fix introduced, one per reported gap:
 *
 *   G1  a finding's affected artifact is navigable (short handle, full id in
 *       the tooltip) — and, where no editor route exists, degrades to a plain
 *       non-interactive badge instead of a broken link/button;
 *   G2  every finding states what to do next, and the automatic branch's
 *       reason is visible text instead of a hover-only `title`;
 *   G3  the severity meaning (blocker vs. warning) is explained once;
 *   G4  the blocker count is the primary signal, not one pill among five;
 *   G5  the empty state names the next action instead of stopping at "no
 *       findings";
 *   G6  suppressing is visually the destructive path (danger outline), not a
 *       twin of Adopt/Modify.
 *
 * Read-only by design: the auditor is an advisory read path, so nothing here
 * asserts a new write action — only that the existing ones are explained.
 */

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { AuditDashboard } from "./audit-dashboard";
import { auditApi } from "../../api/audit";
import { artifactsApi } from "../../api/artifacts";
import { traceabilityApi } from "../../api/traceability";
import type { AuditFinding, AuditReport } from "../../api/audit";
import type { Artifact, PaginatedResponse } from "../../types";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    // Same resolution order as real i18next: a key that exists in de.json wins,
    // the caller's fallback is only used for a genuinely missing key.
    t: (
      key: string,
      fallback?: string | Record<string, unknown>,
      options?: Record<string, unknown>
    ) => {
      const optionsOnly = typeof fallback === "object" && fallback !== null;
      // Real i18next: a key that exists in the active locale wins; the inline
      // default is only a fallback for a missing key.
      const template = optionsOnly
        ? (resolveLocaleKey(key) ?? key)
        : (resolveLocaleKey(key) ?? fallback ?? key);
      const vars = optionsOnly ? fallback : options;
      if (!vars) return template;
      return Object.entries(vars).reduce(
        (acc, [k, v]) => acc.split(`{{${k}}}`).join(String(v)),
        template
      );
    },
  }),
}));

const mockNavigate = vi.fn();
vi.mock("react-router-dom", () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-2123", name: "Guidance Workspace", preset: "extended" },
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-2123", name: "Guidance Workspace", preset: "extended" },
  }),
}));

vi.mock("../../api/audit");
vi.mock("../../api/artifacts");
vi.mock("../../api/traceability");

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const REQ_ARTIFACT_ID = "11111111-1111-1111-1111-11111111ab8f";
const ARCH_ARTIFACT_ID = "33333333-3333-3333-3333-3333333333cd21";
const DANGLING_ARTIFACT_ID = "99999999-9999-9999-9999-999999999999";

const REQ_ENTITY_ID = "aaaaaaaa-1111-1111-1111-111111111111";
const ARCH_ENTITY_ID = "cccccccc-3333-3333-3333-333333333333";

/** One automatic finding (Adopt) and one manual finding (Modify). */
function report(overrides: Partial<AuditReport> = {}): AuditReport {
  const findings: AuditFinding[] = [
    {
      rule_id: "TRACE-P1",
      severity: "blocker",
      message: "Requirement REQ-1 has no derives-from link.",
      artifact_ids: [REQ_ARTIFACT_ID],
      scope: "project",
      scope_artifact_id: null,
      index: 0,
      finding_key: `TRACE-P1\x1f${REQ_ARTIFACT_ID}`,
      suppressed: false,
      suppressed_until: null,
      suppression_reason: null,
      suppression_id: null,
      remediation: {
        rule_id: "TRACE-P1",
        automatic: true,
        reason: "Exactly one plausible parent found; will create a derives-from link.",
        finding_artifact_ids: [REQ_ARTIFACT_ID],
        action_kind: "create_trace_link",
        params: {
          source_id: REQ_ARTIFACT_ID,
          target_id: "22222222-2222-2222-2222-222222222222",
          link_type: "derives-from",
        },
      },
    },
    {
      rule_id: "TRACE-P4",
      severity: "warning",
      message: "Architecture element ARCH-2 has a dangling parent.",
      artifact_ids: [ARCH_ARTIFACT_ID],
      scope: "project",
      scope_artifact_id: null,
      index: 1,
      finding_key: `TRACE-P4\x1f${ARCH_ARTIFACT_ID}`,
      suppressed: false,
      suppressed_until: null,
      suppression_reason: null,
      suppression_id: null,
      remediation: {
        rule_id: "TRACE-P4",
        automatic: false,
        reason: "A dangling parent cannot be invented automatically.",
        finding_artifact_ids: [ARCH_ARTIFACT_ID],
        action_kind: null,
        params: {},
      },
    },
  ];

  return {
    tier: "extended",
    scope: "project",
    scope_artifact_id: null,
    counts: { total: 2, blockers: 1, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
    page_counts: { total: 2, blockers: 1, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
    truncated: false,
    total_findings_available: 2,
    total_blockers_available: 1,
    total_effective_blockers: 1,
    total_warnings_available: 1,
    total_suppressed_available: 0,
    total_suppressed_blockers_available: 0,
    suppressed_filtered: 0,
    offset: 0,
    next_offset: null,
    findings,
    ...overrides,
  };
}

/** A finding whose only artifact has no backing domain row. */
function unresolvedReport(): AuditReport {
  return report({
    counts: { total: 1, blockers: 1, warnings: 0, suppressed: 0, suppressed_blockers: 0 },
    page_counts: { total: 1, blockers: 1, warnings: 0, suppressed: 0, suppressed_blockers: 0 },
    total_findings_available: 1,
    total_blockers_available: 1,
    total_warnings_available: 0,
    findings: [
      {
        rule_id: "TRACE-P7",
        severity: "blocker",
        message: "Trace link crosses the scope boundary.",
        artifact_ids: [DANGLING_ARTIFACT_ID],
        scope: "project",
        scope_artifact_id: null,
        index: 0,
        finding_key: `TRACE-P7\x1f${DANGLING_ARTIFACT_ID}`,
        suppressed: false,
        suppressed_until: null,
        suppression_reason: null,
        suppression_id: null,
        remediation: {
          rule_id: "TRACE-P7",
          automatic: false,
          reason: "No automatic remediation is available for TRACE-P7.",
          finding_artifact_ids: [DANGLING_ARTIFACT_ID],
          action_kind: null,
          params: {},
        },
      },
    ],
  });
}

/** The empty, consistent run — the state #2123 called out as instruction-less. */
function emptyReport(): AuditReport {
  return report({
    counts: { total: 0, blockers: 0, warnings: 0, suppressed: 0, suppressed_blockers: 0 },
    page_counts: { total: 0, blockers: 0, warnings: 0, suppressed: 0, suppressed_blockers: 0 },
    total_findings_available: 0,
    total_blockers_available: 0,
    total_effective_blockers: 0,
    total_warnings_available: 0,
    findings: [],
  });
}

const ARTIFACTS: PaginatedResponse<Artifact> = {
  count: 0,
  next: null,
  previous: null,
  results: [],
};

const RESOLVED = [
  {
    artifact_id: REQ_ARTIFACT_ID,
    entity_type: "Requirement",
    entity_id: REQ_ENTITY_ID,
    resolved: true,
  },
  {
    artifact_id: ARCH_ARTIFACT_ID,
    entity_type: "ArchitectureElement",
    entity_id: ARCH_ENTITY_ID,
    resolved: true,
  },
  {
    artifact_id: DANGLING_ARTIFACT_ID,
    entity_type: null,
    entity_id: null,
    resolved: false,
  },
];

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(auditApi.run).mockResolvedValue(report());
  vi.mocked(auditApi.rules).mockResolvedValue({ rules: [] });
  vi.mocked(auditApi.waivers).mockResolvedValue({
    waivers: [],
    counts: { active: 0, expired: 0 },
  });
  vi.mocked(artifactsApi.list).mockResolvedValue(ARTIFACTS);
  vi.mocked(traceabilityApi.resolve).mockResolvedValue(RESOLVED);
});

// ---------------------------------------------------------------------------
// G1 — navigable affected artifact
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — affected artifact is reachable", () => {
  it("renders a short handle with the full id as its tooltip and opens the artifact on click", async () => {
    render(<AuditDashboard />);

    // The handle mounts before the batch resolve answers, so wait for the
    // resolved (interactive) form — otherwise this would assert on the
    // degraded badge and pass for the wrong reason.
    // Re-query inside `waitFor`: the chip is a Badge until the resolve answers
    // and a <button> afterwards, and React replaces the node on that switch, so
    // a handle captured before it would keep pointing at the detached badge.
    const chipTestId = `audit-finding-artifact-1-${ARCH_ARTIFACT_ID}`;
    await waitFor(() => expect(screen.getByTestId(chipTestId).tagName).toBe("BUTTON"));
    const link = screen.getByTestId(chipTestId);

    // Short handle, not a full UUID (W3.1: UUIDs broke mid-token).
    expect(link.textContent).toBe("…cd21");
    // The full id is not lost — it is the tooltip and part of the accessible name.
    expect(link).toHaveAttribute("title", ARCH_ARTIFACT_ID);
    expect(link.getAttribute("aria-label")).toContain(ARCH_ARTIFACT_ID);

    fireEvent.click(link);
    expect(mockNavigate).toHaveBeenCalledWith(`/architecture/${ARCH_ENTITY_ID}`);
  });

  it("shortens a UUID embedded in the finding message and keeps the full id as its tooltip", async () => {
    const withUuid = report();
    withUuid.findings[0] = {
      ...withUuid.findings[0],
      message: `Root Requirement 'E2E' (${REQ_ARTIFACT_ID}) has no derives-from link.`,
    };
    vi.mocked(auditApi.run).mockResolvedValue(withUuid);

    render(<AuditDashboard />);

    const handle = await screen.findByTestId(
      `audit-finding-message-id-0-${REQ_ARTIFACT_ID}`
    );
    expect(handle.textContent).toBe("…ab8f");
    expect(handle).toHaveAttribute("title", REQ_ARTIFACT_ID);
    // The rest of the sentence is untouched.
    expect(screen.getByTestId("audit-finding-0").textContent).toContain(
      "Root Requirement 'E2E' (…ab8f) has no derives-from link."
    );
  });

  it("degrades to a non-interactive badge when the artifact has no editor", async () => {
    vi.mocked(auditApi.run).mockResolvedValue(unresolvedReport());

    render(<AuditDashboard />);

    // `audit-modify-reason-0` only appears once the finding is in its manual
    // branch, i.e. after the resolve answers have been applied.
    await screen.findByTestId("audit-modify-reason-0");

    const handle = await screen.findByTestId(
      `audit-finding-artifact-0-${DANGLING_ARTIFACT_ID}`
    );

    // No dead button, no broken link: the row explains itself instead.
    expect(handle.tagName).not.toBe("BUTTON");
    expect(handle.tagName).not.toBe("A");
    expect(handle).toHaveAttribute("title", expect.stringContaining(DANGLING_ARTIFACT_ID));
    expect(handle.textContent).toBe("…9999");
  });
});

// ---------------------------------------------------------------------------
// G2 — every finding says what to do next
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — finding-level next step", () => {
  it("states the next step and the visible reason for an automatic finding", async () => {
    render(<AuditDashboard />);

    const nextStep = await screen.findByTestId("audit-finding-next-step-0");
    expect(nextStep.textContent).toBe(resolveLocaleKey("audit.nextStepAutomatic"));

    // W3.2: the reason used to be a hover-only `title` on the Adopt button.
    const reason = screen.getByTestId("audit-finding-reason-0");
    expect(reason.textContent).toContain(
      "Exactly one plausible parent found; will create a derives-from link."
    );
  });

  it("states the manual next step and keeps the not-auto-fixable reason visible", async () => {
    render(<AuditDashboard />);

    const nextStep = await screen.findByTestId("audit-finding-next-step-1");
    expect(nextStep.textContent).toBe(resolveLocaleKey("audit.nextStepManual"));

    const reason = screen.getByTestId("audit-modify-reason-1");
    expect(reason.textContent).toContain(
      "A dangling parent cannot be invented automatically."
    );
  });

  it("does not render an automatic-reason block for a manual finding", async () => {
    render(<AuditDashboard />);

    await screen.findByTestId("audit-finding-1");
    expect(screen.queryByTestId("audit-finding-reason-1")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// G3 — severity is explained
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — severity meaning", () => {
  it("explains what a blocker and a warning each mean, plus what the actions do", async () => {
    render(<AuditDashboard />);

    const guidance = await screen.findByTestId("audit-guidance");
    expect(guidance.textContent).toContain(resolveLocaleKey("audit.guidance.blocker"));
    expect(guidance.textContent).toContain(resolveLocaleKey("audit.guidance.warning"));
    expect(guidance.textContent).toContain(resolveLocaleKey("audit.actionLegend"));
  });
});

// ---------------------------------------------------------------------------
// G4 — the blocker verdict is the primary signal
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — blocker verdict leads", () => {
  it("restates the blocker count as the page's primary statement", async () => {
    render(<AuditDashboard />);

    const summary = await screen.findByTestId("audit-blocker-summary");
    expect(summary.textContent).toContain("1");
    expect(summary.textContent).toContain(resolveLocaleKey("audit.blockerSummary"));
    expect(summary).toHaveAttribute("role", "status");
  });

  it("does not render the blocker headline for a warning-only run", async () => {
    vi.mocked(auditApi.run).mockResolvedValue(
      report({
        counts: { total: 1, blockers: 0, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
        page_counts: { total: 1, blockers: 0, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
        total_blockers_available: 0,
        total_effective_blockers: 0,
      })
    );

    render(<AuditDashboard />);

    await screen.findByTestId("audit-guidance");
    expect(screen.queryByTestId("audit-blocker-summary")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// G5 — the empty state instructs
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — empty state with a next step", () => {
  it("explains the result and offers a re-run action that actually re-runs the audit", async () => {
    vi.mocked(auditApi.run).mockResolvedValue(emptyReport());

    render(<AuditDashboard />);

    const empty = await screen.findByTestId("audit-empty");
    expect(empty.textContent).toContain(resolveLocaleKey("audit.empty.title"));
    expect(empty.textContent).toContain(resolveLocaleKey("audit.empty.description"));

    const rerun = screen.getByTestId("audit-empty-rerun");
    expect(rerun.textContent).toBe(resolveLocaleKey("audit.empty.action"));

    const callsBefore = vi.mocked(auditApi.run).mock.calls.length;
    fireEvent.click(rerun);
    await waitFor(() => {
      expect(vi.mocked(auditApi.run).mock.calls.length).toBeGreaterThan(callsBefore);
    });
  });

  it("offers a reset for a filter that hides every finding", async () => {
    vi.mocked(auditApi.run).mockResolvedValue(
      report({
        counts: { total: 1, blockers: 0, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
        page_counts: { total: 1, blockers: 0, warnings: 1, suppressed: 0, suppressed_blockers: 0 },
        findings: [report().findings[1]],
      })
    );

    render(<AuditDashboard />);
    await screen.findByTestId("audit-finding-1");

    fireEvent.change(screen.getByTestId("audit-severity-filter"), {
      target: { value: "blocker" },
    });

    await screen.findByTestId("audit-no-filter-match");
    fireEvent.click(screen.getByTestId("audit-reset-filters"));

    // The reset clears the filter, so the hidden row comes back.
    expect(await screen.findByTestId("audit-finding-1")).toBeInTheDocument();
    expect(screen.queryByTestId("audit-no-filter-match")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// G6 — suppressing reads as the destructive path
// ---------------------------------------------------------------------------

describe("SE-Auditor guidance (#2123) — suppression is the destructive action", () => {
  it("styles Waive as the danger outline and names its consequence", async () => {
    render(<AuditDashboard />);

    const waive = await screen.findByTestId("audit-waive-0");
    expect(waive.className).toContain("btn-danger");
    expect(waive.className).not.toContain("btn-secondary");
    expect(waive.getAttribute("aria-label")).toBe(
      resolveLocaleKey("audit.waiveAriaLabel")
    );
    expect(waive).toHaveAttribute("title", resolveLocaleKey("audit.waiveHint"));
  });
});
