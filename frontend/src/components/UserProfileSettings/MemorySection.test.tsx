import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach } from "vitest";
import { MemorySection } from "./MemorySection";
import { memoryApi, type MemoryEntry } from "../../api/memory";
import { memoryMeSettingsApi, type MemorySelfServiceSettings } from "../../api/memory-me-settings";
import { memorySettingsApi, type MemorySettings } from "../../api/memory-settings";
// Real i18n singleton — assertions rely on rendered copy resolving.
import { i18n } from "../../i18n/index";
import { PLACEHOLDER_WORKSPACE_ID } from "../../utils/workspaceId";

vi.mock("../../api/memory", () => ({
  memoryApi: {
    getSelfOverview: vi.fn(),
    deleteSelfMemory: vi.fn(),
    forgetEntry: vi.fn(),
  },
}));

vi.mock("../../api/memory-me-settings", () => ({
  memoryMeSettingsApi: { get: vi.fn(), update: vi.fn() },
}));

vi.mock("../../api/memory-settings", () => ({
  memorySettingsApi: { get: vi.fn(), update: vi.fn() },
}));

// The slot catalogue comes from the workspace surface (the self-service
// payload carries no `available_slots`); the component reads the active
// workspace through the non-throwing context reader. The state is mutable so
// the bootstrap-order regression tests can start on the placeholder id and
// then deliver the real workspace.
const workspaceState = vi.hoisted(() => ({
  current: {
    activeWorkspace: { id: "ws-1" } as { id: string } | null,
    isLoadingWorkspace: false,
  },
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useOptionalWorkspace: () => workspaceState.current,
}));

function entry(id: string, content: string): MemoryEntry {
  return {
    entry_id: id,
    content,
    scope: "user",
    workspace_id: null,
    user_id: "user-1",
    artifact_id: null,
    entity_type: "",
    contributor_user_id: null,
    source_event_id: null,
    source_session_id: null,
    confidence: 1,
    language: "de",
    created_at: "2026-08-20T10:00:00Z",
    superseded_by: null,
    backend: "pgvector",
    degraded: false,
  };
}

const OVERVIEW_EMPTY = {
  entry_count: 0,
  last_updated_at: null,
  entries: [],
  total: 0,
  page: 1,
  page_size: 100,
  backend: "pgvector",
  degraded: false,
};

const OVERVIEW_TWO = {
  ...OVERVIEW_EMPTY,
  entry_count: 2,
  last_updated_at: "2026-08-20T10:00:00Z",
  entries: [entry("e1", "Prefers dark mode"), entry("e2", "Uses TypeScript")],
  total: 2,
};

/** Full current self-service payload (Plan A T-A1-4) with overrides. */
function meSettings(overrides: Partial<MemorySelfServiceSettings> = {}): MemorySelfServiceSettings {
  return {
    enabled: true,
    disabled_slots: [],
    effective: { workspace_id: "ws-1", opt_out_allowed: true },
    ...overrides,
  };
}

/** The workspace payload supplies `available_slots` (T-A1-3). */
const WORKSPACE_SLOTS: MemorySettings = {
  enabled: true,
  disabled_slots: [],
  allow_user_opt_out: true,
  effective_disabled_slots: [],
  available_slots: [
    { name: "bundle_compression", hard_off: true },
    { name: "testcase_derive", hard_off: false },
  ],
};

/**
 * The full derived catalogue: 22 consumer slots + 6 hard-off slots = 28
 * (`MEMORY_CONSUMER_SLOTS | MEMORY_HARD_OFF_SLOTS`, #2262). Used to prove no
 * raw slot name reaches the DOM as a visible label.
 */
const HARD_OFF_NAMES = [
  "artifact_summary",
  "artifact_type_summary",
  "bundle_compression",
  "interview.transcript_summary",
  "memory.extract",
  "search_summary",
] as const;

const CONSUMER_NAMES = [
  "architecture_decompose_tree",
  "architecture_to_risk",
  "audit.ai_review",
  "change_impact_annotate",
  "decision_to_adr",
  "goal_aggregate",
  "interview.chat_turn",
  "interview.grounding_rank",
  "interview.protocol.Adr",
  "interview.protocol.ArchitectureElement",
  "interview.protocol.Goal",
  "interview.protocol.Issue",
  "interview.protocol.Requirement",
  "interview.protocol.Risk",
  "interview.protocol.StakeholderNeed",
  "interview.protocol.TestCase",
  "interview.protocol.multi",
  "need_to_sysreq",
  "sysreq_decompose_next_level",
  "sysreq_to_arch_assign",
  "testcase_derive",
  "workspace_to_glossary",
] as const;

const FULL_WORKSPACE_SLOTS: MemorySettings = {
  enabled: true,
  disabled_slots: [],
  allow_user_opt_out: true,
  effective_disabled_slots: [],
  available_slots: [
    ...[...CONSUMER_NAMES].sort().map((name) => ({ name, hard_off: false })),
    ...[...HARD_OFF_NAMES].sort().map((name) => ({ name, hard_off: true })),
  ],
};

describe("MemorySection", () => {
  beforeEach(async () => {
    await i18n.changeLanguage("en");
    vi.clearAllMocks();
    workspaceState.current = {
      activeWorkspace: { id: "ws-1" },
      isLoadingWorkspace: false,
    };
    vi.mocked(memoryApi.getSelfOverview).mockResolvedValue({ ...OVERVIEW_TWO });
    vi.mocked(memoryApi.deleteSelfMemory).mockResolvedValue({ deleted: 2 });
    vi.mocked(memoryApi.forgetEntry).mockResolvedValue({ deleted: true });
    vi.mocked(memoryMeSettingsApi.get).mockResolvedValue(meSettings());
    vi.mocked(memoryMeSettingsApi.update).mockResolvedValue(meSettings({ enabled: false }));
    vi.mocked(memorySettingsApi.get).mockResolvedValue({ ...WORKSPACE_SLOTS });
  });

  it("shows the loading state, then resolves to the overview list", async () => {
    render(<MemorySection />);

    expect(screen.getByTestId("memory-self-service-loading")).toBeInTheDocument();

    expect(await screen.findByTestId("memory-self-service-count")).toHaveTextContent("2");
    expect(screen.queryByTestId("memory-self-service-loading")).not.toBeInTheDocument();
    expect(screen.getByTestId("memory-self-service-row-e1")).toBeInTheDocument();
  });

  it("zero-entries state: delete button disabled, empty message shown", async () => {
    vi.mocked(memoryApi.getSelfOverview).mockResolvedValue({ ...OVERVIEW_EMPTY });

    render(<MemorySection />);

    const btn = await screen.findByTestId("memory-self-service-delete-btn");
    expect(btn).toBeDisabled();
    expect(await screen.findByTestId("memory-self-service-empty")).toBeInTheDocument();
    expect(screen.getByTestId("memory-self-service-count")).toHaveTextContent("0");
  });

  it("non-zero entries: count, last-updated and rows render", async () => {
    render(<MemorySection />);

    expect(await screen.findByTestId("memory-self-service-count")).toHaveTextContent("2");
    const lastUpdated = screen.getByTestId("memory-self-service-last-updated");
    expect(lastUpdated.textContent).not.toBe("—");
    expect(screen.getByTestId("memory-self-service-list")).toBeInTheDocument();
    expect(screen.getByTestId("memory-self-service-row-e2")).toBeInTheDocument();
    expect(screen.getByTestId("memory-self-service-delete-btn")).not.toBeDisabled();
  });

  it("delete-all flow, confirmed: calls deleteSelfMemory and resets the UI to empty", async () => {
    const user = userEvent.setup();
    render(<MemorySection />);

    const btn = await screen.findByTestId("memory-self-service-delete-btn");
    await user.click(btn);
    await user.click(await screen.findByTestId("memory-self-service-delete-confirm-confirm"));

    await waitFor(() => {
      expect(memoryApi.deleteSelfMemory).toHaveBeenCalledTimes(1);
    });
    await waitFor(() => {
      expect(screen.getByTestId("memory-self-service-count")).toHaveTextContent("0");
    });
    expect(screen.getByTestId("memory-self-service-delete-btn")).toBeDisabled();
    expect(await screen.findByTestId("memory-self-service-empty")).toBeInTheDocument();
  });

  it("delete-all flow, cancelled: does not call deleteSelfMemory", async () => {
    const user = userEvent.setup();
    render(<MemorySection />);

    const btn = await screen.findByTestId("memory-self-service-delete-btn");
    await user.click(btn);
    await user.click(await screen.findByTestId("memory-self-service-delete-confirm-cancel"));

    expect(memoryApi.deleteSelfMemory).not.toHaveBeenCalled();
    expect(screen.getByTestId("memory-self-service-count")).toHaveTextContent("2");
  });

  it("forget single entry: confirms, calls forgetEntry and reloads", async () => {
    const user = userEvent.setup();
    render(<MemorySection />);

    await screen.findByTestId("memory-self-service-row-e1");
    vi.mocked(memoryApi.getSelfOverview).mockResolvedValue({ ...OVERVIEW_EMPTY });
    await user.click(screen.getByTestId("memory-self-service-forget-e1"));

    const dialog = await screen.findByTestId("memory-self-service-forget-confirm");
    await user.click(within(dialog).getByTestId("memory-self-service-forget-confirm-confirm"));

    await waitFor(() => {
      expect(memoryApi.forgetEntry).toHaveBeenCalledWith("e1");
    });
    await waitFor(() => {
      expect(screen.getByTestId("memory-self-service-count")).toHaveTextContent("0");
    });
    expect(screen.getByTestId("memory-self-service-empty")).toBeInTheDocument();
  });

  it("shows an error message when loading fails", async () => {
    vi.mocked(memoryApi.getSelfOverview).mockRejectedValue({
      error: { message: "boom" },
    });

    render(<MemorySection />);

    expect(await screen.findByTestId("memory-self-service-error")).toHaveTextContent("boom");
  });

  it("shows an error message when delete fails", async () => {
    vi.mocked(memoryApi.deleteSelfMemory).mockRejectedValue({
      error: { message: "delete failed" },
    });

    const user = userEvent.setup();
    render(<MemorySection />);

    const btn = await screen.findByTestId("memory-self-service-delete-btn");
    await user.click(btn);
    await user.click(await screen.findByTestId("memory-self-service-delete-confirm-confirm"));

    expect(await screen.findByTestId("memory-self-service-error")).toHaveTextContent(
      "delete failed"
    );
    // Failed delete must not silently reset the count to 0.
    expect(screen.getByTestId("memory-self-service-count")).toHaveTextContent("2");
  });

  // Plan A T-A1-7 (ENT-A7 = B): the workspace may forbid the personal
  // opt-out. The switch is still stored, so the only honest UI signal is the
  // `effective.opt_out_allowed === false` hint.
  it("shows the opt-out blocked hint when the workspace forbids opting out", async () => {
    vi.mocked(memoryMeSettingsApi.get).mockResolvedValue(
      meSettings({ effective: { workspace_id: "ws-1", opt_out_allowed: false } })
    );

    render(<MemorySection />);

    expect(await screen.findByTestId("memory-self-service-optout-blocked-hint")).toHaveTextContent(
      "Not honoured for workspace memory in this workspace — your personal memory stays off."
    );
    // The self-service payload is what the hint is read from: the workspace
    // id must be on the query.
    expect(memoryMeSettingsApi.get).toHaveBeenCalledWith("ws-1");
  });

  it("does not show the opt-out blocked hint when the workspace allows it", async () => {
    render(<MemorySection />);

    await screen.findByTestId("memory-self-service-enabled-toggle");
    expect(screen.queryByTestId("memory-self-service-optout-blocked-hint")).not.toBeInTheDocument();
  });

  it("the self-service toggle sends only {enabled: …} to the me endpoint", async () => {
    const user = userEvent.setup();
    render(<MemorySection />);

    const toggle = await screen.findByTestId("memory-self-service-enabled-toggle");
    expect(toggle).toBeChecked();

    await user.click(toggle);

    // Exact partial body: no `disabled_slots` key, no workspace id.
    await waitFor(() =>
      expect(memoryMeSettingsApi.update).toHaveBeenCalledWith({ enabled: false })
    );
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(memorySettingsApi.update).not.toHaveBeenCalled();
  });

  it("renders the self-service slot list and sends a partial disabled_slots PUT", async () => {
    const user = userEvent.setup();
    render(<MemorySection />);

    // #2262: a hard-off slot is no longer a disabled checkbox — it is a row in
    // the explained group and offers no control at all.
    expect(
      screen.queryByTestId("memory-self-service-slot-toggle-bundle-compression")
    ).not.toBeInTheDocument();
    expect(
      await screen.findByTestId("memory-self-service-hard-off-bundle-compression")
    ).toBeInTheDocument();

    const slot = await screen.findByTestId("memory-self-service-slot-toggle-testcase-derive");
    expect(slot).toBeChecked();
    await user.click(slot);

    await waitFor(() =>
      expect(memoryMeSettingsApi.update).toHaveBeenCalledWith({
        disabled_slots: ["testcase_derive"],
      })
    );
  });

  it("renders all 28 slots: 6 explained hard-off, no raw slot name as a label (#2262)", async () => {
    vi.mocked(memorySettingsApi.get).mockResolvedValue({ ...FULL_WORKSPACE_SLOTS });
    render(<MemorySection />);

    await screen.findByTestId("memory-self-service-hard-off");

    // 22 toggleable checkboxes + 6 explained rows = the full catalogue.
    expect(CONSUMER_NAMES.length + HARD_OFF_NAMES.length).toBe(28);
    expect(screen.getAllByTestId(/^memory-self-service-slot-toggle-/)).toHaveLength(
      CONSUMER_NAMES.length
    );
    expect(screen.getAllByTestId(/^memory-self-service-hard-off-/)).toHaveLength(
      HARD_OFF_NAMES.length
    );

    // Every label is translated: the raw slot name (the `t(key, slot.name)`
    // fallback) must never be the visible text — for consumers or hard-off
    // rows.
    for (const name of [...CONSUMER_NAMES, ...HARD_OFF_NAMES]) {
      expect(
        screen.queryByText(name),
        `raw slot name "${name}" rendered as visible text`
      ).not.toBeInTheDocument();
    }
  });

  // Issue B (same family as useNeedData): activeWorkspace starts as a truthy
  // placeholder UUID, so an unguarded read fires
  // /memory/me/settings/?workspace_id=00000000-... during bootstrap and the
  // backend correctly answers 404 (console noise on /profile).
  it("waits for the real workspace: no settings request with the placeholder id", async () => {
    workspaceState.current = {
      activeWorkspace: { id: PLACEHOLDER_WORKSPACE_ID },
      isLoadingWorkspace: true,
    };

    const { rerender } = render(<MemorySection />);

    // The overview read is workspace-independent: it proves the section mounted.
    await screen.findByTestId("memory-self-service-count");
    expect(memoryMeSettingsApi.get).not.toHaveBeenCalled();
    expect(memorySettingsApi.get).not.toHaveBeenCalled();

    workspaceState.current = { activeWorkspace: { id: "ws-1" }, isLoadingWorkspace: false };
    rerender(<MemorySection />);

    await waitFor(() => expect(memoryMeSettingsApi.get).toHaveBeenCalledTimes(1));
    expect(memoryMeSettingsApi.get).toHaveBeenCalledWith("ws-1");
    await waitFor(() => expect(memorySettingsApi.get).toHaveBeenCalledWith("ws-1"));
  });

  it("once bootstrap settles without a real workspace, reads the level without workspace_id", async () => {
    workspaceState.current = {
      activeWorkspace: { id: PLACEHOLDER_WORKSPACE_ID },
      isLoadingWorkspace: false,
    };

    render(<MemorySection />);

    await waitFor(() => expect(memoryMeSettingsApi.get).toHaveBeenCalledTimes(1));
    expect(memoryMeSettingsApi.get).toHaveBeenCalledWith(undefined);
    expect(memorySettingsApi.get).not.toHaveBeenCalled();
  });
});
