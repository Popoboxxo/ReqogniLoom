/**
 * Task 14 — RuleLog: protocol entries incl. attribute changes and errors.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { reactionRulesApi, type ReactionRuleLogEntry } from "../../../api/reaction-rules";
import type { PaginatedResponse } from "../../../types";
import { RuleLog } from "./RuleLog";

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

function page<T>(results: T[]): PaginatedResponse<T> {
  return {
    count: results.length,
    next: null,
    previous: null,
    page_size: 25,
    max_page_size: 100,
    results,
  };
}

const ENTRIES: ReactionRuleLogEntry[] = [
  {
    rule: "Severity rule",
    rule_id: "rule-1",
    item_type: "Risk",
    item_id: "item-1",
    timestamp: "2026-12-22T10:00:00Z",
    actor: "system",
    attribute: "severity",
    old: "low",
    new: "high",
    code: null,
    detail: null,
    workspace_id: "ws-1",
  },
  {
    rule: "Severity rule",
    rule_id: "rule-1",
    item_type: "Risk",
    item_id: "item-2",
    timestamp: "2026-12-22T10:01:00Z",
    actor: "system",
    attribute: null,
    old: null,
    new: null,
    code: "RULE_BUDGET_EXCEEDED",
    detail: "too many linked rows",
    workspace_id: "ws-1",
  },
  {
    rule: "Other rule",
    rule_id: "rule-2",
    item_type: "Requirement",
    item_id: "item-3",
    timestamp: "2026-12-22T10:02:00Z",
    actor: "system",
    attribute: "title",
    old: "a",
    new: "b",
    workspace_id: "ws-1",
  },
];

describe("RuleLog (Task 14)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reactionRulesApi.listLog).mockResolvedValue(page(ENTRIES));
  });

  it("shows rule protocol changes and errors and refreshes", async () => {
    const user = userEvent.setup();
    render(<RuleLog workspaceId="ws-1" ruleIds={["rule-1"]} />);

    const first = await screen.findByTestId("rule-log-row-0");
    expect(first).toHaveTextContent("Severity rule");
    expect(first).toHaveTextContent("Risk");
    expect(first).toHaveTextContent("item-1");
    expect(screen.getByTestId("rule-log-change-0")).toHaveTextContent("severity: low → high");

    const second = screen.getByTestId("rule-log-row-1");
    expect(second).toHaveTextContent("RULE_BUDGET_EXCEEDED");
    expect(second).toHaveTextContent("too many linked rows");
    expect(screen.getByTestId("rule-log-detail-1")).toHaveTextContent("RULE_BUDGET_EXCEEDED");

    // Filtered to rule-1: the entry of rule-2 stays hidden.
    expect(screen.queryByText("Other rule")).not.toBeInTheDocument();
    expect(screen.queryByTestId("rule-log-row-2")).not.toBeInTheDocument();

    expect(reactionRulesApi.listLog).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 1 });
    await user.click(screen.getByTestId("rule-log-refresh"));
    await waitFor(() => expect(reactionRulesApi.listLog).toHaveBeenCalledTimes(2));
  });

  it("treats an active empty rule filter as zero rows, not as no filter", async () => {
    const { rerender } = render(<RuleLog ruleIds={["rule-1"]} />);
    await screen.findByTestId("rule-log-row-0");
    expect(reactionRulesApi.listLog).toHaveBeenCalledTimes(1);

    // Reload is triggered by the [] sentinel and clears the previous rows
    // instead of falling back to the unfiltered tenant-wide list.
    rerender(<RuleLog ruleIds={[]} />);
    await waitFor(() => expect(screen.queryByTestId("rule-log-table")).not.toBeInTheDocument());
    expect(screen.getByTestId("rule-log-empty")).toBeInTheDocument();
    expect(reactionRulesApi.listLog).toHaveBeenCalledTimes(1);
  });

  it("walks every page so matching rows beyond page 1 are not dropped", async () => {
    vi.mocked(reactionRulesApi.listLog).mockImplementation(async (params) => {
      if (params?.page === 2) return page([ENTRIES[0]]);
      return { ...page([ENTRIES[2]]), next: "/api/v1/reaction-rules/log/?page=2" };
    });

    render(<RuleLog workspaceId="ws-1" ruleIds={["rule-1"]} />);

    const row = await screen.findByTestId("rule-log-row-0");
    expect(row).toHaveTextContent("Severity rule");
    expect(screen.queryByText("Other rule")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(reactionRulesApi.listLog).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 2 })
    );
  });
});
