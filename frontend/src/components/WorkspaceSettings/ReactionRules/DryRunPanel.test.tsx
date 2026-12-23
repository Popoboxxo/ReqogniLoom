/**
 * Task 14 — DryRunPanel: shows changes/warnings/comments/manual_overrides/
 * blocked and per-target-state outcomes, states visibly that nothing is saved
 * and never calls create/update.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { reactionRulesApi, type ReactionRule } from "../../../api/reaction-rules";
import { DryRunPanel } from "./DryRunPanel";

vi.mock("react-i18next", async () => {
  const { testTranslation } = await import("./test-i18n");
  return {
    useTranslation: () => ({ t: testTranslation, i18n: { language: "de" } }),
  };
});

vi.mock("../../../api/reaction-rules", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../api/reaction-rules")>();
  return {
    ...actual,
    reactionRulesApi: {
      list: vi.fn(),
      get: vi.fn(),
      create: vi.fn(),
      update: vi.fn(),
      remove: vi.fn(),
      validate: vi.fn(),
      dryRun: vi.fn(),
      listJobs: vi.fn(),
      retryJob: vi.fn(),
      cancelJob: vi.fn(),
      recompute: vi.fn(),
      listLog: vi.fn(),
      capabilities: vi.fn(),
    },
  };
});

const RULE: ReactionRule = {
  id: "rule-1",
  workspace_id: "ws-1",
  key: "set-title",
  name: "Set title",
  item_type: "Requirement",
  active: true,
  order: 100,
  trigger: { kind: "attributes_changed", fields: ["description"] },
  condition: "",
  actions: [{ type: "set_value", attribute: "title", expression: '"computed"' }],
  matrices: {},
  error: "",
  version: 1,
};

const TRANSITION_RULE: ReactionRule = {
  ...RULE,
  id: "rule-2",
  key: "transition-warn",
  name: "Transition warn",
  trigger: { kind: "transition", from: ["draft"], to: ["approved", "rejected"] },
  actions: [{ type: "warn", text: "moved" }],
};

describe("DryRunPanel (Task 14)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows changes, warnings, comments, manual overrides and blocked without saving", async () => {
    vi.mocked(reactionRulesApi.dryRun).mockResolvedValue({
      changes: { title: "computed" },
      warnings: [{ code: "RULE_WARN", detail: "Careful", rule: "Set title" }],
      comments: ["Rule comment"],
      manual_overrides: ["severity"],
    });
    const user = userEvent.setup();
    render(<DryRunPanel rule={RULE} />);

    expect(screen.getByTestId("dry-run-no-save-notice")).toHaveTextContent(
      "Probelauf: Es wird nichts gespeichert."
    );

    await user.type(screen.getByTestId("dry-run-item-id"), "item-123");
    await user.click(screen.getByTestId("dry-run-run"));

    expect(await screen.findByTestId("dry-run-change-title")).toHaveTextContent("computed");
    expect(screen.getByTestId("dry-run-warning-0")).toHaveTextContent("Careful");
    expect(screen.getByTestId("dry-run-comment-0")).toHaveTextContent("Rule comment");
    expect(screen.getByTestId("dry-run-manual-override-0")).toHaveTextContent("severity");
    expect(reactionRulesApi.dryRun).toHaveBeenCalledWith("rule-1", { item_id: "item-123" });
    expect(reactionRulesApi.create).not.toHaveBeenCalled();
    expect(reactionRulesApi.update).not.toHaveBeenCalled();
    expect(reactionRulesApi.validate).not.toHaveBeenCalled();
  });

  it("shows a blocked outcome and requires an item id", async () => {
    const user = userEvent.setup();
    render(<DryRunPanel rule={RULE} />);

    await user.click(screen.getByTestId("dry-run-run"));
    expect(screen.getByTestId("dry-run-error")).toHaveTextContent("Item-UUID");
    expect(reactionRulesApi.dryRun).not.toHaveBeenCalled();

    vi.mocked(reactionRulesApi.dryRun).mockResolvedValue({
      changes: {},
      warnings: [{ code: "RULE_BLOCKED", detail: "no changes allowed", rule: "Blocker" }],
      comments: [],
      blocked: { rule_name: "Blocker", detail: "no changes allowed" },
    });
    await user.type(screen.getByTestId("dry-run-item-id"), "item-123");
    await user.click(screen.getByTestId("dry-run-run"));

    expect(await screen.findByTestId("dry-run-blocked")).toHaveTextContent("Blocker");
    expect(screen.getByTestId("dry-run-blocked")).toHaveTextContent("no changes allowed");
    expect(screen.getByTestId("dry-run-changes")).toHaveTextContent("Keine Änderungen");
  });

  it("renders every target state outcome for a transition rule and passes to_state when chosen", async () => {
    vi.mocked(reactionRulesApi.dryRun).mockResolvedValue({
      to_states: ["approved", "rejected"],
      outcomes: {
        approved: {
          changes: { status: "approved" },
          warnings: [{ code: "RULE_WARN", detail: "approved warn", rule: "Transition warn" }],
          comments: [],
        },
        rejected: {
          changes: {},
          warnings: [{ code: "RULE_WARN", detail: "rejected warn", rule: "Transition warn" }],
          comments: [],
        },
      },
    });
    const user = userEvent.setup();
    render(<DryRunPanel rule={TRANSITION_RULE} />);

    await user.type(screen.getByTestId("dry-run-item-id"), "item-123");
    await user.click(screen.getByTestId("dry-run-run"));

    expect(await screen.findByTestId("dry-run-outcome-approved")).toBeInTheDocument();
    expect(screen.getByTestId("dry-run-outcome-approved-change-status")).toHaveTextContent(
      "approved"
    );
    expect(screen.getByTestId("dry-run-outcome-rejected-warning-0")).toHaveTextContent(
      "rejected warn"
    );
    expect(reactionRulesApi.dryRun).toHaveBeenCalledWith("rule-2", { item_id: "item-123" });

    await user.selectOptions(screen.getByTestId("dry-run-to-state"), "approved");
    await user.click(screen.getByTestId("dry-run-run"));
    await waitFor(() =>
      expect(reactionRulesApi.dryRun).toHaveBeenLastCalledWith("rule-2", {
        item_id: "item-123",
        to_state: "approved",
      })
    );
  });
});
