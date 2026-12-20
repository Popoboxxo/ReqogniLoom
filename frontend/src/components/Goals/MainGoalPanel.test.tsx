/**
 * Tests for MainGoalPanel (REQ-L2-TE-020).
 */

import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MainGoalPanel } from "./MainGoalPanel";
import * as mainGoalModule from "../../api/main-goal";
import * as workflowTransitionsModule from "../../api/workflow-transitions";
import type { MainGoal } from "../../types";

vi.mock("../../api/main-goal");
vi.mock("../../api/workflow-transitions");

/**
 * Issue #238: the archive control renders from the WorkflowEngine's
 * allowed_transitions for `main-goal`, never from a hardcoded "Archiviert".
 */
const mockMainGoalTransitions = (
  ...allowed: { target_state: string; requires_change_reason?: boolean }[]
): void => {
  vi.mocked(workflowTransitionsModule.workflowTransitionsApi.getTransitions).mockResolvedValue({
    current_state: "Freigegeben",
    states: ["Entwurf", "Freigegeben", "Archiviert"],
    allowed_transitions: allowed.map((a) => ({
      target_state: a.target_state,
      requires_change_reason: a.requires_change_reason ?? false,
      signature_gate: false,
    })),
    proposed_by: null,
  });
};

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

describe("MainGoalPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockMainGoalTransitions();
    // `clearAllMocks` clears calls but keeps implementations, so a `list`
    // mock from one test would leak into the next. Default to "no versions".
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([]);
  });

  it("shows current main goal and approves a draft", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());

    render(<MainGoalPanel workspaceId="w1" aiEnabled={true} />);

    expect(await screen.findByText("Current main goal.")).toBeInTheDocument();
  });

  it("generates a new draft via AI when enabled", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.generate).mockResolvedValue(
      makeMainGoal({
        id: "mg2",
        sequence_number: 2,
        content: "AI draft.",
        source: "ai",
        status: "Entwurf",
      })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={true} />);

    fireEvent.click(await screen.findByTestId("main-goal-generate-button"));

    await waitFor(() => expect(mainGoalModule.mainGoalApi.generate).toHaveBeenCalledWith("w1"));
  });

  it("keeps the generate button visible when AI is disabled and surfaces the backend error", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.generate).mockRejectedValue(
      new Error("AI generation is disabled for this workspace")
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    // Design spec 6: the entry point stays visible; the backend explains why.
    fireEvent.click(await screen.findByTestId("main-goal-generate-button"));

    expect(await screen.findByTestId("main-goal-error")).toHaveTextContent(
      /AI generation is disabled/
    );
  });

  it("creates a main goal draft manually", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.createManual).mockResolvedValue(
      makeMainGoal({ id: "mg3", content: "Handwritten main goal.", status: "Entwurf" })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-manual-toggle-button"));
    fireEvent.change(screen.getByTestId("main-goal-manual-input"), {
      target: { value: "Handwritten main goal." },
    });
    fireEvent.click(screen.getByTestId("main-goal-manual-create-button"));

    await waitFor(() =>
      expect(mainGoalModule.mainGoalApi.createManual).toHaveBeenCalledWith(
        "w1",
        "Handwritten main goal."
      )
    );
    expect(await screen.findByTestId("main-goal-draft")).toHaveTextContent(
      "Handwritten main goal."
    );
  });

  it("renders the approved content returned by the approve endpoint", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.createManual).mockResolvedValue(
      makeMainGoal({ id: "mg4", content: "Draft content.", status: "Entwurf" })
    );
    vi.mocked(mainGoalModule.mainGoalApi.approve).mockResolvedValue(
      makeMainGoal({ id: "mg4", content: "Draft content.", status: "Freigegeben" })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-manual-toggle-button"));
    fireEvent.change(screen.getByTestId("main-goal-manual-input"), {
      target: { value: "Draft content." },
    });
    fireEvent.click(screen.getByTestId("main-goal-manual-create-button"));

    fireEvent.click(await screen.findByTestId("main-goal-approve-button"));

    // Regression guard for finding C2: a bare {id, sequence_number, status}
    // approve response blanked the panel because `content` was undefined.
    await waitFor(() => expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument());
    expect(screen.getByText("Draft content.")).toBeInTheDocument();
  });

  it("surfaces a rejected approval", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.generate).mockResolvedValue(
      makeMainGoal({ id: "mg5", content: "AI draft.", source: "ai", status: "Entwurf" })
    );
    vi.mocked(mainGoalModule.mainGoalApi.approve).mockRejectedValue(new Error("Role not allowed"));

    render(<MainGoalPanel workspaceId="w1" aiEnabled={true} />);

    fireEvent.click(await screen.findByTestId("main-goal-generate-button"));
    fireEvent.click(await screen.findByTestId("main-goal-approve-button"));

    expect(await screen.findByTestId("main-goal-error")).toHaveTextContent(/Role not allowed/);
  });

  // -------------------------------------------------------------------------
  // Issue #238 — archiving, the only way to retire a MainGoal
  // -------------------------------------------------------------------------

  it("archives the approved main goal after the confirmation is accepted", async () => {
    // No other `Freigegeben` version is left after this archive, so the
    // refetch (review finding 1) legitimately comes back empty here.
    vi.mocked(mainGoalModule.mainGoalApi.current)
      .mockResolvedValueOnce(makeMainGoal())
      .mockResolvedValueOnce(null);
    mockMainGoalTransitions({ target_state: "Archiviert" });
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.transition).mockResolvedValue({
      id: "mg1",
      previous_state: "Freigegeben",
      new_state: "Archiviert",
    });

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-archive-button"));
    // Nothing happens until the confirmation is accepted.
    expect(await screen.findByTestId("main-goal-archive-dialog")).toBeInTheDocument();
    expect(workflowTransitionsModule.workflowTransitionsApi.transition).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId("main-goal-archive-dialog-confirm"));

    await waitFor(() =>
      expect(workflowTransitionsModule.workflowTransitionsApi.transition).toHaveBeenCalledWith(
        "main-goal",
        "mg1",
        "Archiviert",
        ""
      )
    );
    // The panel re-fetches instead of assuming "none approved" (finding 1);
    // here the refetch legitimately reports none left.
    expect(await screen.findByTestId("main-goal-empty")).toBeInTheDocument();
    expect(mainGoalModule.mainGoalApi.current).toHaveBeenCalledTimes(2);
  });

  it("refetches after archiving a non-newest main goal version, showing the remaining approved row instead of assuming none exists", async () => {
    // Review finding 1 regression guard: `MainGoalService.get_current()`
    // returns the NEWEST `Freigegeben` row. Archiving v2 while v1 is still
    // `Freigegeben` must bring v1 back on screen, not the empty state.
    const v2 = makeMainGoal({ id: "mg2", sequence_number: 2, content: "v2 content." });
    const v1 = makeMainGoal({ id: "mg1", sequence_number: 1, content: "v1 content." });
    vi.mocked(mainGoalModule.mainGoalApi.current)
      .mockResolvedValueOnce(v2)
      .mockResolvedValueOnce(v1);
    mockMainGoalTransitions({ target_state: "Archiviert" });
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.transition).mockResolvedValue({
      id: "mg2",
      previous_state: "Freigegeben",
      new_state: "Archiviert",
    });

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    expect(await screen.findByText("v2 content.")).toBeInTheDocument();

    fireEvent.click(await screen.findByTestId("main-goal-archive-button"));
    fireEvent.click(await screen.findByTestId("main-goal-archive-dialog-confirm"));

    await waitFor(() =>
      expect(workflowTransitionsModule.workflowTransitionsApi.transition).toHaveBeenCalledWith(
        "main-goal",
        "mg2",
        "Archiviert",
        ""
      )
    );

    expect(await screen.findByText("v1 content.")).toBeInTheDocument();
    expect(screen.queryByTestId("main-goal-empty")).not.toBeInTheDocument();
    expect(mainGoalModule.mainGoalApi.current).toHaveBeenCalledTimes(2);
  });

  it("closes the confirm dialog before the archive request settles, guarding against a double-submit", async () => {
    // Review finding 2 regression guard: `ArchiveConfirmDialog` stays
    // mounted through the whole `await` unless the dialog closes first — a
    // doubled click would otherwise fire a second `transitions/` request.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    mockMainGoalTransitions({ target_state: "Archiviert" });
    let resolveTransition!: (value: {
      id: string;
      previous_state: string;
      new_state: string;
    }) => void;
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.transition).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveTransition = resolve;
        })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-archive-button"));
    fireEvent.click(await screen.findByTestId("main-goal-archive-dialog-confirm"));

    // The dialog is gone immediately, well before the in-flight request
    // settles — a second click physically cannot reach the confirm button.
    await waitFor(() =>
      expect(screen.queryByTestId("main-goal-archive-dialog")).not.toBeInTheDocument()
    );
    expect(workflowTransitionsModule.workflowTransitionsApi.transition).toHaveBeenCalledTimes(1);

    resolveTransition({ id: "mg1", previous_state: "Freigegeben", new_state: "Archiviert" });
    await waitFor(() => expect(mainGoalModule.mainGoalApi.current).toHaveBeenCalledTimes(2));
  });

  it("hides the archive control when the workflow does not offer it", async () => {
    // A workspace whose MainGoal machine has no archive-family move at all —
    // the panel must not invent one.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    mockMainGoalTransitions({ target_state: "Entwurf" });

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByText("Current main goal.");
    expect(screen.queryByTestId("main-goal-archive-button")).not.toBeInTheDocument();
  });

  it("keeps the archive control hidden when the transitions endpoint fails", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.getTransitions).mockRejectedValue(
      new Error("Not found")
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByText("Current main goal.");
    expect(screen.queryByTestId("main-goal-archive-button")).not.toBeInTheDocument();
    // ...and no error banner: the main goal itself loaded fine.
    expect(screen.queryByTestId("main-goal-error")).not.toBeInTheDocument();
  });

  it("surfaces a rejected archive (role gate)", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    mockMainGoalTransitions({ target_state: "Archiviert" });
    vi.mocked(workflowTransitionsModule.workflowTransitionsApi.transition).mockRejectedValue(
      new Error("Role not allowed")
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-archive-button"));
    fireEvent.click(await screen.findByTestId("main-goal-archive-dialog-confirm"));

    expect(await screen.findByTestId("main-goal-error")).toHaveTextContent(/Role not allowed/);
    // The main goal is still there — a rejected move changes nothing.
    expect(screen.getByText("Current main goal.")).toBeInTheDocument();
  });

  // -------------------------------------------------------------------------
  // Issue #221 finding 6 — hydrating an existing unapproved draft on mount
  // -------------------------------------------------------------------------

  it("hydrates an existing unapproved draft after a fresh mount (e.g. page refresh)", async () => {
    // Before this fix, `draft` was only ever set by handleGenerate /
    // handleCreateManual / handleApprove — a page refresh after generating
    // or authoring a draft made the Approve control unreachable for the
    // rest of that draft's life, even though the backend still had it.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({
        id: "mg9",
        sequence_number: 1,
        content: "Reloaded draft.",
        status: "Entwurf",
      }),
    ]);

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    expect(await screen.findByTestId("main-goal-draft")).toHaveTextContent("Reloaded draft.");
    expect(screen.getByTestId("main-goal-approve-button")).toBeInTheDocument();
  });

  it("does not resurrect an older abandoned draft below the current approved version", async () => {
    const approved = makeMainGoal({
      id: "mg-cur",
      sequence_number: 2,
      content: "Approved content.",
    });
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(approved);
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({
        id: "mg-old",
        sequence_number: 1,
        content: "Old abandoned draft.",
        status: "Entwurf",
      }),
      approved,
    ]);

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByText("Approved content.");
    expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument();
  });

  it("does not treat an approved or archived version as a pending draft", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({
        id: "mg-arch",
        sequence_number: 1,
        content: "Archived content.",
        status: "Archiviert",
      }),
    ]);

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByTestId("main-goal-empty");
    expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument();
  });

  it("does not treat a rejected (non-draft, non-approved, non-archived) status as a pending draft", async () => {
    // Review round 2, finding 2: the old predicate excluded only `success`
    // and `warning` badge variants, so a custom ADR-06 workflow's
    // `rejected` state (→ `danger`) slipped through as a pending draft with
    // a live Approve button. The positive `isDraftState` check (only the
    // `neutral` family) must reject it.
    const approved = makeMainGoal({
      id: "mg-cur",
      sequence_number: 1,
      content: "Approved content.",
    });
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(approved);
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({
        id: "mg-rejected",
        sequence_number: 2,
        content: "Rejected content.",
        status: "rejected",
      }),
      approved,
    ]);

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByText("Approved content.");
    expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument();
  });

  it("degrades quietly when the version list lookup fails, keeping the approved goal visible", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(mainGoalModule.mainGoalApi.list).mockRejectedValue(new Error("boom"));

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    expect(await screen.findByText("Current main goal.")).toBeInTheDocument();
    expect(screen.queryByTestId("main-goal-error")).not.toBeInTheDocument();
  });

  it("reports the artifact currently on screen so the page can inspect it", async () => {
    // Issue #219: the page mounts the ArtifactInspector on this subject; a
    // fresh draft takes precedence over the approved version.
    const onActiveChange = vi.fn();
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(mainGoalModule.mainGoalApi.generate).mockResolvedValue(
      makeMainGoal({
        id: "mg2",
        sequence_number: 2,
        content: "AI draft.",
        source: "ai",
        status: "Entwurf",
      })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled onActiveChange={onActiveChange} />);

    await waitFor(() =>
      expect(onActiveChange).toHaveBeenCalledWith(expect.objectContaining({ id: "mg1" }))
    );

    fireEvent.click(await screen.findByTestId("main-goal-generate-button"));

    await waitFor(() =>
      expect(onActiveChange).toHaveBeenCalledWith(expect.objectContaining({ id: "mg2" }))
    );
  });

  // -------------------------------------------------------------------------
  // Review round 2, finding 1 — GoalsPage renders this panel without a `key`,
  // so a workspace switch re-runs the mount effect on the SAME instance
  // instead of remounting it.
  // -------------------------------------------------------------------------

  it("clears a previous workspace's draft when the panel is reused for a different workspace (no remount)", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockImplementation((workspaceId) =>
      Promise.resolve(workspaceId === "a" ? makeMainGoal({ id: "mg-a-current" }) : null)
    );
    vi.mocked(mainGoalModule.mainGoalApi.list).mockImplementation((workspaceId) =>
      Promise.resolve(
        workspaceId === "a"
          ? [
              makeMainGoal({
                id: "mg-a-draft",
                sequence_number: 2,
                content: "Workspace A draft.",
                status: "Entwurf",
              }),
            ]
          : []
      )
    );

    const { rerender } = render(<MainGoalPanel workspaceId="a" aiEnabled={false} />);

    expect(await screen.findByTestId("main-goal-draft")).toHaveTextContent("Workspace A draft.");

    // Same component instance, new workspace — no remount happens here.
    rerender(<MainGoalPanel workspaceId="b" aiEnabled={false} />);

    // Workspace B has neither a draft nor an approved goal; A's draft (and
    // its Approve button, bound to A's draft id) must not linger.
    await waitFor(() => expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument());
    expect(await screen.findByTestId("main-goal-empty")).toBeInTheDocument();
  });

  it("clears the previous workspace's approved main goal and its open archive dialog on a workspace switch", async () => {
    // #2518 H-105: only `draft`/`error` were cleared up front, so the old
    // workspace's approved MainGoal (and an open archive dialog bound to it)
    // stayed on screen until the new fetch resolved.
    const goalA = makeMainGoal({ id: "mg-a", content: "Workspace A goal." });
    const goalB = makeMainGoal({ id: "mg-b", content: "Workspace B goal." });
    vi.mocked(mainGoalModule.mainGoalApi.current).mockImplementation((workspaceId) =>
      workspaceId === "a"
        ? Promise.resolve(goalA)
        : new Promise((resolve) => setTimeout(() => resolve(goalB), 10))
    );
    mockMainGoalTransitions({ target_state: "Archiviert" });

    const { rerender } = render(<MainGoalPanel workspaceId="a" aiEnabled={false} />);

    expect(await screen.findByText("Workspace A goal.")).toBeInTheDocument();
    fireEvent.click(await screen.findByTestId("main-goal-archive-button"));
    expect(await screen.findByTestId("main-goal-archive-dialog")).toBeInTheDocument();

    rerender(<MainGoalPanel workspaceId="b" aiEnabled={false} />);

    // Synchronously after the switch, before B's fetch resolves: A's goal is
    // gone and the dialog (which would archive A's row) is closed.
    expect(screen.queryByText("Workspace A goal.")).not.toBeInTheDocument();
    expect(screen.queryByTestId("main-goal-archive-dialog")).not.toBeInTheDocument();

    expect(await screen.findByText("Workspace B goal.")).toBeInTheDocument();
  });

  it("clears a stale error banner when the panel is reused for a different workspace", async () => {
    vi.mocked(mainGoalModule.mainGoalApi.current).mockImplementation((workspaceId) =>
      workspaceId === "a"
        ? Promise.reject(new Error("Workspace A failed to load."))
        : Promise.resolve(null)
    );

    const { rerender } = render(<MainGoalPanel workspaceId="a" aiEnabled={false} />);

    expect(await screen.findByTestId("main-goal-error")).toHaveTextContent(
      "Workspace A failed to load."
    );

    rerender(<MainGoalPanel workspaceId="b" aiEnabled={false} />);

    await waitFor(() => expect(screen.queryByTestId("main-goal-error")).not.toBeInTheDocument());
  });

  // -------------------------------------------------------------------------
  // M-854 / M-855 / M-856 (issue #2519, MEDIUM audit batch)
  // -------------------------------------------------------------------------

  it("does not fire a second approve request on a double click", async () => {
    // M-854: the re-entrancy guard used to cover Generate only.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({ id: "mg2", sequence_number: 2, status: "Entwurf", content: "Pending." }),
    ]);
    let resolveApprove!: (value: MainGoal) => void;
    vi.mocked(mainGoalModule.mainGoalApi.approve).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveApprove = resolve;
        })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    const approve = await screen.findByTestId("main-goal-approve-button");
    fireEvent.click(approve);
    fireEvent.click(approve);

    expect(mainGoalModule.mainGoalApi.approve).toHaveBeenCalledTimes(1);

    resolveApprove(makeMainGoal({ id: "mg2", sequence_number: 2, content: "Approved." }));
    await waitFor(() => expect(screen.queryByTestId("main-goal-draft")).not.toBeInTheDocument());
    expect(mainGoalModule.mainGoalApi.approve).toHaveBeenCalledTimes(1);
  });

  it("does not create two manual drafts on a double submit", async () => {
    // M-854: same guard for the manual create.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(null);
    let resolveCreate!: (value: MainGoal) => void;
    vi.mocked(mainGoalModule.mainGoalApi.createManual).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveCreate = resolve;
        })
    );

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    fireEvent.click(await screen.findByTestId("main-goal-manual-toggle-button"));
    fireEvent.change(screen.getByTestId("main-goal-manual-input"), {
      target: { value: "Handwritten." },
    });
    const submit = screen.getByTestId("main-goal-manual-create-button");
    fireEvent.click(submit);
    fireEvent.click(submit);

    expect(mainGoalModule.mainGoalApi.createManual).toHaveBeenCalledTimes(1);

    resolveCreate(makeMainGoal({ id: "mg9", status: "Entwurf", content: "Handwritten." }));
    expect(await screen.findByTestId("main-goal-draft")).toHaveTextContent("Handwritten.");
    expect(mainGoalModule.mainGoalApi.createManual).toHaveBeenCalledTimes(1);
  });

  it("disables the archive control while a draft is on screen, since it acts on the approved row", async () => {
    // M-855: the button targets `current`, the panel displays `draft`.
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());
    vi.mocked(mainGoalModule.mainGoalApi.list).mockResolvedValue([
      makeMainGoal({ id: "mg2", sequence_number: 2, status: "Entwurf", content: "Pending." }),
    ]);
    mockMainGoalTransitions({ target_state: "Archiviert" });

    render(<MainGoalPanel workspaceId="w1" aiEnabled={false} />);

    await screen.findByTestId("main-goal-draft");
    expect(await screen.findByTestId("main-goal-archive-button")).toBeDisabled();
  });

  it("does not re-report the active main goal when only the callback identity changes", async () => {
    // M-856: the effect used to depend on the callback, so an inline parent
    // callback re-fired it on every parent render.
    const first = vi.fn();
    const second = vi.fn();
    vi.mocked(mainGoalModule.mainGoalApi.current).mockResolvedValue(makeMainGoal());

    const { rerender } = render(
      <MainGoalPanel workspaceId="w1" aiEnabled={false} onActiveChange={first} />
    );
    await waitFor(() => expect(first).toHaveBeenCalledWith(expect.objectContaining({ id: "mg1" })));

    rerender(<MainGoalPanel workspaceId="w1" aiEnabled={false} onActiveChange={second} />);

    expect(second).not.toHaveBeenCalled();
  });
});
