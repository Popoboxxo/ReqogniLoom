/**
 * Task 13 — rule editor: capabilities-backed suggestions (fields incl.
 * extended attributes, functions, link types), cycle/workspace hints, matrix
 * editing, the reader-visibility hint and stored rule errors.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  reactionRulesApi,
  type ReactionCapabilities,
  type ReactionRule,
  type ReactionRuleValidationReport,
} from "../../../api/reaction-rules";
import { RuleEditor, type RuleEditorProps } from "./RuleEditor";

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

const CAPABILITIES: ReactionCapabilities = {
  item_type: "Requirement",
  fields: {
    title: {
      type: "text",
      kind: "core",
      visible: true,
      editable: true,
      options: [],
      multiple: false,
      allow_external: false,
    },
    custom_score: {
      type: "number",
      kind: "extended",
      visible: true,
      editable: true,
      options: [],
      multiple: false,
      allow_external: false,
    },
  },
  functions: ["sum", "if"],
  link_types: { "derives-from": ["incoming"], verifies: ["outgoing"] },
};

const EMPTY_REPORT: ReactionRuleValidationReport = {
  errors: [],
  cycle: null,
  cycle_path: null,
  workspace_issues: [],
};

const BASE_RULE: ReactionRule = {
  id: "rule-1",
  workspace_id: "ws-1",
  key: "sum-rule",
  name: "Sum rule",
  item_type: "Requirement",
  active: true,
  order: 100,
  trigger: { kind: "attributes_changed", fields: ["title"] },
  condition: "",
  actions: [{ type: "warn", text: "hello" }],
  matrices: {},
  error: "",
  version: 1,
};

function renderEditor(
  rule: ReactionRule | null = null,
  overrides: Partial<RuleEditorProps> = {}
): { onSaved: ReturnType<typeof vi.fn>; onDeleted: ReturnType<typeof vi.fn> } {
  const onSaved = vi.fn();
  const onDeleted = vi.fn();
  render(
    <RuleEditor
      scope="workspace"
      workspaceId="ws-1"
      capabilitiesWorkspaceId="ws-1"
      rule={rule}
      canEdit
      onSaved={onSaved}
      onDeleted={onDeleted}
      {...overrides}
    />
  );
  return { onSaved, onDeleted };
}

describe("RuleEditor (Task 13)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reactionRulesApi.capabilities).mockResolvedValue(CAPABILITIES);
    vi.mocked(reactionRulesApi.validate).mockResolvedValue(EMPTY_REPORT);
  });

  it("offers fields (incl. extended attributes), functions and link types as combobox suggestions", async () => {
    const user = userEvent.setup();
    renderEditor(null);
    await waitFor(() =>
      expect(reactionRulesApi.capabilities).toHaveBeenCalledWith("ws-1", "Requirement")
    );

    const input = screen.getByTestId("reaction-rule-condition-expression");
    expect(input).toHaveAttribute("role", "combobox");
    expect(input).toHaveAttribute("aria-autocomplete", "list");

    await user.type(input, "cust");
    const fieldSuggestion = await screen.findByTestId(
      "reaction-rule-condition-suggestion-field-custom_score"
    );
    expect(fieldSuggestion).toHaveTextContent("custom_score");
    expect(fieldSuggestion).toHaveTextContent("extended");

    await user.clear(input);
    await user.type(input, "su");
    const functionSuggestion = await screen.findByTestId(
      "reaction-rule-condition-suggestion-function-sum"
    );
    expect(functionSuggestion).toHaveTextContent("sum()");

    await user.clear(input);
    await user.type(input, "deriv");
    const linkSuggestion = await screen.findByTestId(
      "reaction-rule-condition-suggestion-link_type-derives-from"
    );
    expect(linkSuggestion).toHaveTextContent("derives-from");

    // Accepting with Enter replaces the typed token with the suggestion.
    await user.clear(input);
    await user.type(input, "su");
    await user.keyboard("{Enter}");
    expect(input).toHaveValue("sum(");
  });

  it("shows the reader-visibility hint and a stored rule error", async () => {
    renderEditor({ ...BASE_RULE, error: "Unknown field 'gone'" });

    expect(screen.getByTestId("reaction-rule-visibility-hint")).toHaveTextContent(
      "Ergebnis sieht jeder Leser des Ziel-Items"
    );
    expect(screen.getByTestId("reaction-rule-stored-error")).toHaveTextContent(
      "Unknown field 'gone'"
    );
    await waitFor(() => expect(reactionRulesApi.capabilities).toHaveBeenCalled());
  });

  it("shows cycle errors from the validate report and refuses to save", async () => {
    vi.mocked(reactionRulesApi.validate).mockResolvedValue({
      errors: [{ code: "RULE_CYCLE", message: "Rules form a cycle: a → b → a" }],
      cycle: [
        ["Requirement", "a"],
        ["Requirement", "b"],
        ["Requirement", "a"],
      ],
      cycle_path: "a → b → a",
      workspace_issues: [],
    });
    renderEditor(BASE_RULE);

    fireEvent.click(screen.getByTestId("reaction-rule-save"));

    const cycleError = await screen.findByTestId("reaction-rule-cycle-error");
    expect(cycleError).toHaveTextContent("a → b → a");
    expect(screen.getByTestId("reaction-rule-validation-errors")).toHaveTextContent("RULE_CYCLE");
    expect(reactionRulesApi.update).not.toHaveBeenCalled();
    expect(reactionRulesApi.create).not.toHaveBeenCalled();
  });

  it("shows cycle details from a save error envelope", async () => {
    vi.mocked(reactionRulesApi.validate).mockResolvedValue(EMPTY_REPORT);
    vi.mocked(reactionRulesApi.create).mockRejectedValue({
      status: 400,
      code: "RULE_CYCLE",
      message: "Rules form a cycle",
      error: {
        code: "RULE_CYCLE",
        message: "Rules form a cycle",
        details: {
          cycle: [
            ["Risk", "a"],
            ["Risk", "b"],
            ["Risk", "a"],
          ],
          cycle_path: "Risk.a → Risk.b → Risk.a",
        },
      },
    });
    renderEditor(null);

    fireEvent.click(screen.getByTestId("reaction-rule-save"));

    const cycleError = await screen.findByTestId("reaction-rule-cycle-error");
    expect(cycleError).toHaveTextContent("Risk.a → Risk.b → Risk.a");
    expect(reactionRulesApi.create).toHaveBeenCalledTimes(1);
  });

  it("shows workspace_issues from validation visibly", async () => {
    vi.mocked(reactionRulesApi.validate).mockResolvedValue({
      errors: [],
      cycle: null,
      cycle_path: null,
      workspace_issues: [{ workspace_id: "ws-2", workspace_name: "Ziel-WS", state: "ghost-state" }],
    });
    renderEditor(BASE_RULE);

    fireEvent.click(screen.getByTestId("reaction-rule-check"));

    const issues = await screen.findByTestId("reaction-rule-workspace-issues");
    expect(issues).toHaveTextContent("Ziel-WS");
    expect(issues).toHaveTextContent("ghost-state");
    expect(reactionRulesApi.update).not.toHaveBeenCalled();
  });

  it("edits a matrix cell and saves the matrices payload", async () => {
    const rule: ReactionRule = {
      ...BASE_RULE,
      matrices: { risk: { low: { high: "medium" } } },
    };
    vi.mocked(reactionRulesApi.update).mockImplementation(async (id, payload) => ({
      ...rule,
      ...payload,
      id,
      version: 2,
      created_at: null,
      modified_at: null,
      error: "",
    }));
    const { onSaved } = renderEditor(rule);

    const cell = await screen.findByTestId("reaction-rule-matrix-cell-0-0-0");
    fireEvent.change(cell, { target: { value: "critical" } });
    fireEvent.click(screen.getByTestId("reaction-rule-save"));

    await waitFor(() => expect(reactionRulesApi.update).toHaveBeenCalledTimes(1));
    const [, payload] = vi.mocked(reactionRulesApi.update).mock.calls[0];
    expect(payload.matrices).toEqual({ risk: { low: { high: "critical" } } });
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });
});
