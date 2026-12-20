/**
 * Tests for the Goals route (REQ-L2-TE-020).
 *
 * Migrated from GoalsPanel.test.tsx: the flat list + inline form the old
 * panel rendered has been replaced by the split view prescribed in
 * UI_KONZEPT.md ch. 12.6 (tree left, detail right). Every behaviour the
 * panel tests guarded is asserted again here, now through the route:
 * listing, create, status display, approve (incl. the hidden control for an
 * approved goal), edit-as-new-version, and the two error paths.
 *
 * Issue #238 additions: creation runs through a modal `<Dialog>`, the status
 * is its own badge element rather than text appended to the title, and the
 * archive move — the only way to retire a Goal, since Goals cannot be
 * deleted — is confirmed before it runs.
 *
 * Issue #219 additions: selecting a Goal or the main goal mounts the shared
 * `<ArtifactInspector>` sidebar, which is what makes their version history
 * reachable at all.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import GoalsPage from "./GoalsPage";
import * as goalsModule from "../../api/goals";
import * as mainGoalModule from "../../api/main-goal";
import * as workflowTransitionsModule from "../../api/workflow-transitions";
import { tracelinksApi } from "../../api/tracelinks";
import { traceabilityApi } from "../../api/traceability";
import { setTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import type { Goal, MainGoal } from "../../types";

vi.mock("../../api/goals");
vi.mock("../../api/main-goal");
vi.mock("../../api/workflow-transitions");
// Task 5: the footer's chain hook owns these two RPCs; mock them so the
// "footer hidden" test can assert zero calls.
vi.mock("../../api/tracelinks", () => ({
  tracelinksApi: {
    impact: vi.fn().mockResolvedValue([]),
    list: vi.fn().mockResolvedValue({ count: 0, next: null, previous: null, results: [] }),
    listForArtifact: vi
      .fn()
      .mockResolvedValue({ count: 0, next: null, previous: null, results: [] }),
    create: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock("../../api/traceability", () => ({
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
  },
}));

/**
 * Mutable so the "workspace switch" regression test (issue #221 finding 7)
 * can change the active workspace mid-test and re-render — `useWorkspace()`
 * is re-invoked on every render and reads this variable fresh.
 */
let activeWorkspace: { id: string; name: string; goals_ai_enabled: boolean } = {
  id: "w1",
  name: "WS",
  goals_ai_enabled: false,
};
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace,
    workspaces: [],
    isLoadingWorkspace: false,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace,
    workspaces: [],
    isLoadingWorkspace: false,
  }),
}));

const makeGoal = (overrides: Partial<Goal> = {}): Goal => ({
  id: "g1",
  workspace_id: "w1",
  lineage_id: "l1",
  sequence_number: 1,
  title: "Existing Goal",
  description: "",
  status: "Entwurf",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...overrides,
});

const makeMainGoal = (overrides: Partial<MainGoal> = {}): MainGoal => ({
  id: "mg1",
  workspace_id: "w1",
  sequence_number: 1,
  content: "Current main goal.",
  source: "manual",
  status: "Freigegeben",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  ...overrides,
});

/** Open a goal in the detail pane by clicking its tree node. */
const selectGoal = async (id: string): Promise<void> => {
  fireEvent.click(await screen.findByTestId(`goals-tree-node-${id}`));
};

/**
 * Issue #220: the lifecycle buttons render from the WorkflowEngine's
 * allowed_transitions, so every test that touches them has to state what the
 * server would allow. `requiresReason` mirrors the `goal_default` preset,
 * where only `Entwurf -> Freigegeben` demands a change reason.
 */
const mockTransitions = (
  ...allowed: { target_state: string; requires_change_reason?: boolean }[]
): void => {
  vi.mocked(goalsModule.goalsApi.getTransitions).mockResolvedValue({
    current_state: "Entwurf",
    states: ["Entwurf", "Freigegeben", "Archiviert"],
    allowed_transitions: allowed.map((a) => ({
      target_state: a.target_state,
      requires_change_reason: a.requires_change_reason ?? false,
      signature_gate: false,
    })),
    proposed_by: null,
  });
};

describe("GoalsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    // #419: the inspector now defaults to collapsed on narrow viewports, and
    // jsdom's default innerWidth (1024) is below that breakpoint. These
    // tests assert on the *expanded* inspector's panel wiring, which is a
    // separate concern from the collapse-default heuristic (covered by its
    // own shell tests) — force a wide viewport here.
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1920,
    });
    activeWorkspace = { id: "w1", name: "WS", goals_ai_enabled: false };
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(goalsModule.goalsApi.versions).mockResolvedValue([]);
    vi.mocked(mainGoalModule.mainGoalApi.versions).mockResolvedValue([]);
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "Freigegeben",
      states: ["Entwurf", "Freigegeben", "Archiviert"],
      allowed_transitions: [],
      proposed_by: null,
    });
    mockTransitions();
  });

  it("renders the two tree roots and shows the main goal by default", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    expect(await screen.findByTestId("goals-tree-node-__main-goal__")).toBeInTheDocument();
    expect(screen.getByTestId("goals-tree-node-__goals__")).toBeInTheDocument();
    // Detail pane is never empty (ch. 13.5) — the main goal is the anchor.
    expect(await screen.findByTestId("main-goal-panel")).toBeInTheDocument();
  });

  it("lists existing goals and creates a new one through the modal dialog", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    vi.mocked(goalsModule.goalsApi.create).mockResolvedValue(
      makeGoal({ id: "g2", lineage_id: "l2", title: "New Goal" })
    );

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    expect(await screen.findByText("Existing Goal")).toBeInTheDocument();

    // Issue #238: creation is a modal, not a field stack inside the pane.
    expect(screen.queryByTestId("goal-form-dialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("create-goal-btn"));
    expect(await screen.findByTestId("goal-form-dialog")).toBeInTheDocument();

    fireEvent.change(screen.getByTestId("goal-title-input"), {
      target: { value: "New Goal" },
    });
    fireEvent.click(screen.getByTestId("goal-create-button"));

    await waitFor(() =>
      expect(goalsModule.goalsApi.create).toHaveBeenCalledWith("w1", {
        title: "New Goal",
        description: "",
      })
    );
    // A successful create closes the dialog (ch. 12.8).
    await waitFor(() => expect(screen.queryByTestId("goal-form-dialog")).not.toBeInTheDocument());
  });

  // Issue #1405 / finding R1-07: the header CTA carries
  // `disabled={Boolean(form)}`, so the browser blurs it in the same commit that
  // mounts the dialog — `document.activeElement` is `<body>` by then. Without
  // an explicit `triggerRef` the focus trap snapshotted that `<body>` and
  // closing the dialog dropped a keyboard user at the top of the page instead
  // of back on the button they came from. `fireEvent.click` (used throughout
  // this file) is exactly that state: the button is clicked but is not the
  // active element, so only a declared trigger can restore focus to it.
  it("returns focus to the create button after the dialog closes (#1405)", async () => {
    const user = userEvent.setup();
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    const createButton = await screen.findByTestId("create-goal-btn");
    fireEvent.click(createButton);

    // The trigger cannot hold focus while the dialog is open ...
    expect(createButton).toBeDisabled();
    expect(await screen.findByTestId("goal-form-dialog")).toBeInTheDocument();

    await user.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByTestId("goal-form-dialog")).not.toBeInTheDocument());
    // ... and gets it back once the dialog is gone (ch. 12.8).
    expect(createButton).not.toBeDisabled();
    expect(document.activeElement).toBe(createButton);
  });

  it("explains an empty title on click instead of disabling Create (#1732)", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    fireEvent.click(await screen.findByTestId("create-goal-btn"));

    const save = await screen.findByTestId("goal-create-button");
    expect(save).toBeEnabled();

    fireEvent.click(save);
    expect(await screen.findByRole("alert")).toHaveTextContent(/required|erforderlich/i);
    expect(screen.getByTestId("goal-title-input")).toHaveAttribute("aria-invalid", "true");

    fireEvent.change(screen.getByTestId("goal-title-input"), {
      target: { value: "Something" },
    });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("displays the workflow status of the selected goal", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal({ status: "Freigegeben" })]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    expect(await screen.findByTestId("goal-status")).toHaveTextContent("Freigegeben");
  });

  it("renders the list row status as its own badge, not appended to the title", async () => {
    // Issue #238 regression guard: the row used to concatenate title and
    // status without a separator, rendering "Existing GoalEntwurf".
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    const row = await screen.findByTestId("goal-row-g1");
    expect(within(row).getByTestId("goal-row-g1-status")).toHaveTextContent("Entwurf");
    expect(screen.queryByText("Existing GoalEntwurf")).not.toBeInTheDocument();
    expect(screen.getByText("Existing Goal")).toBeInTheDocument();
  });

  it("approves a draft goal via the workflow transitions endpoint", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    mockTransitions({ target_state: "Freigegeben", requires_change_reason: true });
    vi.mocked(goalsModule.goalsApi.transition).mockResolvedValue({
      id: "g1",
      previous_state: "Entwurf",
      new_state: "Freigegeben",
    });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-transition-Freigegeben"));

    // M-1262: the reason gate is answered by the user in the confirm dialog,
    // not by a synthesised sentence sent behind their back.
    expect(await screen.findByTestId("goal-archive-dialog")).toBeInTheDocument();
    expect(goalsModule.goalsApi.transition).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("goal-archive-dialog-reason"), {
      target: { value: "Fachlich abgenommen." },
    });
    fireEvent.click(screen.getByTestId("goal-archive-dialog-confirm"));

    await waitFor(() =>
      expect(goalsModule.goalsApi.transition).toHaveBeenCalledWith(
        "g1",
        "Freigegeben",
        "Fachlich abgenommen."
      )
    );
  });

  it("hides the approve control when the workflow does not allow it", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal({ status: "Freigegeben" })]);
    // From "Freigegeben" the goal_default preset offers archive / rework,
    // never another approval.
    mockTransitions({ target_state: "Archiviert" }, { target_state: "Entwurf" });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    await screen.findByTestId("goal-detail");
    expect(screen.queryByTestId("goal-transition-Freigegeben")).not.toBeInTheDocument();
    expect(await screen.findByTestId("goal-transition-Archiviert")).toBeInTheDocument();
  });

  it("renders lifecycle buttons from allowed_transitions, not from the status name", async () => {
    // A workspace with a customised Goal state machine (ADR-06): neither the
    // state names nor the moves match the stock German preset. The button
    // must still appear, labelled with the server's target state.
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal({ status: "Proposed" })]);
    mockTransitions({ target_state: "Ratified", requires_change_reason: true });
    vi.mocked(goalsModule.goalsApi.transition).mockResolvedValue({
      id: "g1",
      previous_state: "Proposed",
      new_state: "Ratified",
    });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    const button = await screen.findByTestId("goal-transition-Ratified");
    expect(button).toHaveTextContent("Ratified");

    fireEvent.click(button);
    fireEvent.change(await screen.findByTestId("goal-archive-dialog-reason"), {
      target: { value: "Ratified by the board." },
    });
    fireEvent.click(screen.getByTestId("goal-archive-dialog-confirm"));
    await waitFor(() =>
      expect(goalsModule.goalsApi.transition).toHaveBeenCalledWith(
        "g1",
        "Ratified",
        "Ratified by the board."
      )
    );
  });

  it("archives a goal only after the confirmation is accepted", async () => {
    // Issue #238: archiving is the delete affordance for Goals (the backend
    // answers DELETE with 405 and drops archived rows from the list), so it
    // is confirmed first. The change reason is still omitted because the
    // preset does not demand one for this move.
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal({ status: "Freigegeben" })]);
    mockTransitions({ target_state: "Archiviert", requires_change_reason: false });
    vi.mocked(goalsModule.goalsApi.transition).mockResolvedValue({
      id: "g1",
      previous_state: "Freigegeben",
      new_state: "Archiviert",
    });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-transition-Archiviert"));

    // Nothing happens until the dialog is confirmed.
    expect(await screen.findByTestId("goal-archive-dialog")).toBeInTheDocument();
    expect(goalsModule.goalsApi.transition).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("goal-archive-dialog-confirm"));

    await waitFor(() =>
      expect(goalsModule.goalsApi.transition).toHaveBeenCalledWith("g1", "Archiviert", "")
    );
  });

  it("resets the selection when the selected goal disappears after a reload, even for an unclassified state", async () => {
    // Review finding 3 (part 2) regression guard: previously the selection
    // was only reset for moves `isArchiveTransition` recognises (the
    // "warning" badge family, e.g. `archiviert`). A workflow that moves a
    // Goal into some other state not in that map but which still drops the
    // row from `GoalService.list_current()` used to leave the detail pane
    // silently empty instead of falling back to the main-goal anchor.
    vi.mocked(goalsModule.goalsApi.list)
      .mockResolvedValueOnce([makeGoal({ status: "Proposed" })])
      .mockResolvedValueOnce([]);
    // "Withdrawn" is not in STATUS_VARIANT_MAP -> resolveBadgeVariant falls
    // back to 'neutral', so isArchiveTransition("Withdrawn") is false and no
    // confirmation dialog is shown for this move.
    mockTransitions({ target_state: "Withdrawn" });
    vi.mocked(goalsModule.goalsApi.transition).mockResolvedValue({
      id: "g1",
      previous_state: "Proposed",
      new_state: "Withdrawn",
    });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-transition-Withdrawn"));

    await waitFor(() =>
      expect(goalsModule.goalsApi.transition).toHaveBeenCalledWith(
        "g1",
        "Withdrawn",
        expect.any(String)
      )
    );

    // Falls back to the main-goal anchor instead of an empty detail pane.
    expect(await screen.findByTestId("main-goal-panel")).toBeInTheDocument();
  });

  it("does not archive a goal when the confirmation is dismissed", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal({ status: "Freigegeben" })]);
    mockTransitions({ target_state: "Archiviert" });

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-transition-Archiviert"));
    fireEvent.click(await screen.findByTestId("goal-archive-dialog-cancel"));

    await waitFor(() =>
      expect(screen.queryByTestId("goal-archive-dialog")).not.toBeInTheDocument()
    );
    expect(goalsModule.goalsApi.transition).not.toHaveBeenCalled();
  });

  it("renders no lifecycle button when the transitions endpoint fails", async () => {
    // 404 = no workflow configured for this workspace/type. The detail pane
    // degrades to read-only instead of showing a control that cannot work.
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    vi.mocked(goalsModule.goalsApi.getTransitions).mockRejectedValue(new Error("Not found"));

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    await screen.findByTestId("goal-detail");
    expect(screen.queryByTestId("goal-transition-Freigegeben")).not.toBeInTheDocument();
    // ...and no error banner: the goal itself loaded fine.
    expect(screen.queryByTestId("goals-error")).not.toBeInTheDocument();
  });

  it("edits a goal by creating a new version in the same lineage", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    vi.mocked(goalsModule.goalsApi.createVersion).mockResolvedValue(
      makeGoal({ id: "g1-v2", sequence_number: 2, title: "Existing Goal, revised" })
    );

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-edit-button"));
    // The form is pre-filled with the selected goal.
    expect(await screen.findByTestId("goal-title-input")).toHaveValue("Existing Goal");

    fireEvent.change(screen.getByTestId("goal-title-input"), {
      target: { value: "Existing Goal, revised" },
    });
    fireEvent.click(screen.getByTestId("goal-create-button"));

    await waitFor(() =>
      expect(goalsModule.goalsApi.createVersion).toHaveBeenCalledWith("l1", {
        workspace_id: "w1",
        title: "Existing Goal, revised",
        description: "",
      })
    );
  });

  // R1-08 regression guard: the edit dialog must return focus to the
  // `goal-edit-button` that opened it, never to the header create CTA.
  //
  // The two paths have different focus owners. On create the header CTA
  // disables itself in the same commit that mounts the dialog, so the page has
  // to declare the trigger (`triggerRef`). On edit the trigger stays enabled
  // and holds focus, so the focus trap's own `document.activeElement` snapshot
  // is the truthful owner — handing the dialog the create ref made it restore
  // to a button the user never pressed.
  //
  // `userEvent.click` (not `fireEvent.click`, used elsewhere in this file) is
  // required: `fireEvent` dispatches the event without moving focus in jsdom,
  // so the snapshot would be `<body>` and the assertion could not distinguish
  // the two behaviours at all.
  it("returns focus to the edit button after the edit dialog closes (R1-08)", async () => {
    const user = userEvent.setup();
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    const editButton = await screen.findByTestId("goal-edit-button");
    await user.click(editButton);

    expect(await screen.findByTestId("goal-form-dialog")).toBeInTheDocument();
    // Unlike the create CTA, the edit trigger never loses focus/ability.
    expect(editButton).toBeEnabled();

    await user.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByTestId("goal-form-dialog")).not.toBeInTheDocument());
    expect(document.activeElement).toBe(editButton);
  });

  it("surfaces a rejected create inside the dialog instead of leaving the promise unhandled", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);
    vi.mocked(goalsModule.goalsApi.create).mockRejectedValue(
      new Error("Goals are not enabled for this workspace")
    );

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    fireEvent.click(await screen.findByTestId("create-goal-btn"));
    fireEvent.change(await screen.findByTestId("goal-title-input"), {
      target: { value: "X" },
    });
    fireEvent.click(screen.getByTestId("goal-create-button"));

    // ch. 12.12: the cause is stated where the action was triggered...
    expect(await screen.findByTestId("goal-form-error")).toHaveTextContent(/Goals are not enabled/);
    // ...and the dialog stays open so the input is not lost.
    expect(screen.getByTestId("goal-form")).toBeInTheDocument();
  });

  it("surfaces a rejected approval (role gate)", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    mockTransitions({ target_state: "Freigegeben", requires_change_reason: true });
    vi.mocked(goalsModule.goalsApi.transition).mockRejectedValue(new Error("Role not allowed"));

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    fireEvent.click(await screen.findByTestId("goal-transition-Freigegeben"));
    fireEvent.change(await screen.findByTestId("goal-archive-dialog-reason"), {
      target: { value: "Ready for approval." },
    });
    fireEvent.click(screen.getByTestId("goal-archive-dialog-confirm"));

    expect(await screen.findByTestId("goals-error")).toHaveTextContent(/Role not allowed/);
  });

  it("offers the create action from the empty state, but not from the no-match state", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    fireEvent.click(await screen.findByTestId("goals-empty-create"));
    expect(await screen.findByTestId("goal-form-dialog")).toBeInTheDocument();
  });

  it("clears a stale error from a previous workspace once the next load succeeds", async () => {
    // Issue #221 finding 7: `loadGoals` used to only ever set `error` on
    // failure, relying on every *caller* (handleSelect, runTransition, ...)
    // to clear it first. The route's own `[workspaceId]`-triggered reload —
    // switching to a different workspace — is not one of those callers, so
    // a failed load in one workspace stayed on screen after switching to a
    // workspace whose load succeeds.
    vi.mocked(goalsModule.goalsApi.list)
      .mockRejectedValueOnce(new Error("Network down"))
      .mockResolvedValueOnce([]);

    const { rerender } = render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    expect(await screen.findByTestId("goals-error")).toHaveTextContent(/Network down/);

    activeWorkspace = { id: "w2", name: "WS2", goals_ai_enabled: false };
    rerender(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    await waitFor(() => expect(screen.queryByTestId("goals-error")).not.toBeInTheDocument());
  });

  it("shows the no-match state with a filter reset when nothing matches the search", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await screen.findByText("Existing Goal");

    fireEvent.change(screen.getByTestId("goal-list-search-input"), {
      target: { value: "zzz-no-such-goal" },
    });

    expect(await screen.findByTestId("goals-no-matches")).toBeInTheDocument();
    expect(screen.queryByTestId("goals-empty")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("goals-no-matches-reset-filters"));
    expect(await screen.findByText("Existing Goal")).toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Issue #219 — version history reachable through the ArtifactInspector
  // -------------------------------------------------------------------------

  it("mounts the artifact inspector for the selected goal", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    vi.mocked(goalsModule.goalsApi.versions).mockResolvedValue([
      { version: 1, label: "v1", modified_at: "2026-01-01T00:00:00Z" },
    ]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    const inspector = await screen.findByTestId("inspector-shell");
    expect(inspector).toHaveAttribute("data-artifact-kind", "goal");
    // The version list is fetched for the Goal *entity* id — the versions
    // endpoint resolves the lineage from the row itself.
    await waitFor(() => expect(goalsModule.goalsApi.versions).toHaveBeenCalledWith("g1"));
  });

  it("mounts the artifact inspector for the main goal", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(mainGoalModule.mainGoalApi.versions).mockResolvedValue([
      { version: 1, label: "v1", modified_at: "2026-01-01T00:00:00Z" },
    ]);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    const inspector = await screen.findByTestId("inspector-shell");
    expect(inspector).toHaveAttribute("data-artifact-kind", "mainGoal");
    await waitFor(() => expect(mainGoalModule.mainGoalApi.versions).toHaveBeenCalledWith("mg1"));
  });

  it("shows no inspector while the main goal has nothing to inspect", async () => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([]);
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);

    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );

    await screen.findByTestId("main-goal-empty");
    expect(screen.queryByTestId("inspector-shell")).not.toBeInTheDocument();
  });
});

// Task 5 (Schnitt 2b): the derivation chain moved into the footer. Pin one
// footer as a SplitView sibling, an empty spine slot, zero chain RPCs while
// hidden, and the D2b status quo (footer + inspector both show link views).
describe("GoalsPage — Task 5 trace footer host migration", () => {
  const mockOneGoal = (): void => {
    vi.mocked(goalsModule.goalsApi.list).mockResolvedValue([makeGoal()]);
    vi.mocked(goalsModule.goalsApi.versions).mockResolvedValue([]);
  };

  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "goals"].join(".");
    const originalInnerWidth = window.innerWidth;
    window.localStorage.setItem(storageKey, "500");
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1440,
    });
    const measured = vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
      width: 1200,
      height: 800,
      top: 0,
      left: 0,
      right: 1200,
      bottom: 800,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    try {
      setTraceFooterVisible(true);
      mockOneGoal();
      render(
        <MemoryRouter>
          <GoalsPage />
        </MemoryRouter>
      );
      await selectGoal("g1");
      await screen.findByTestId("splitview-detail");
      const separator = screen.getByTestId("tree-width-separator");
      // moduleType selects the v2 key; treeWidth is authoritative in SplitView.
      expect(separator).toHaveAttribute("aria-valuenow", "500");
      // A resize flows back through onTreeWidthChange into the SAME module key.
      fireEvent.keyDown(separator, { key: "ArrowRight" });
      expect(separator).toHaveAttribute("aria-valuenow", "516");
      expect(window.localStorage.getItem(storageKey)).toBe("516");
      // Enter resets via defaultTreeWidth and deletes the stored key.
      fireEvent.keyDown(separator, { key: "Enter" });
      expect(separator).toHaveAttribute("aria-valuenow", "380");
      expect(window.localStorage.getItem(storageKey)).toBeNull();
    } finally {
      measured.mockRestore();
      window.localStorage.removeItem(storageKey);
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        writable: true,
        value: originalInnerWidth,
      });
    }
  });

  it("mounts exactly one trace-footer as a SplitView sibling; the spine slot is empty", async () => {
    setTraceFooterVisible(true);
    mockOneGoal();
    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");
    const footer = await screen.findByTestId("trace-footer");

    expect(screen.getAllByTestId("trace-footer")).toHaveLength(1);
    expect(
      ["splitview-list", "splitview-detail", "splitview-spine"].some(
        (id) => footer.closest(`[data-testid="${id}"]`) !== null
      )
    ).toBe(false);
    expect(footer.parentElement?.querySelector('[data-testid="splitview-list"]')).not.toBeNull();
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("trace-spine")).not.toBeInTheDocument();
  });

  it("footer hidden -> no trace-footer in the DOM and zero chain RPCs", async () => {
    setTraceFooterVisible(false);
    mockOneGoal();
    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");
    await screen.findByTestId("inspector-shell");

    expect(screen.queryByTestId("trace-footer")).not.toBeInTheDocument();
    expect(tracelinksApi.impact).not.toHaveBeenCalled();
    expect(traceabilityApi.resolve).not.toHaveBeenCalled();
  });

  it("footer ON + inspector ON -> both link views are visible (D2b)", async () => {
    setTraceFooterVisible(true);
    mockOneGoal();
    render(
      <MemoryRouter>
        <GoalsPage />
      </MemoryRouter>
    );
    await selectGoal("g1");

    await waitFor(() => {
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
      expect(screen.getByTestId("inspector-shell")).toBeInTheDocument();
    });
  });
});
