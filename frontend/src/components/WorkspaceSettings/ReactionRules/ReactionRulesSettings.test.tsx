/**
 * Tasks 13/14 — scope panels: workspace vs tenant rule filtering, create with
 * the right workspace_id, matrix-change save offering "Regeln jetzt
 * nachrechnen" with a working action.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { reactionRulesApi, type ReactionJob, type ReactionRule } from "../../../api/reaction-rules";
import type { PaginatedResponse } from "../../../types";
import { ReactionRulesSettings } from "./ReactionRulesSettings";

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

const CAPABILITIES = {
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
  },
  functions: ["sum"],
  link_types: {},
};

const EMPTY_REPORT = {
  errors: [],
  cycle: null,
  cycle_path: null,
  workspace_issues: [],
};

function rule(overrides: Partial<ReactionRule> = {}): ReactionRule {
  return {
    id: "rule-1",
    workspace_id: "ws-1",
    key: "rule-one",
    name: "Rule one",
    item_type: "Requirement",
    active: true,
    order: 100,
    trigger: { kind: "attributes_changed", fields: ["title"] },
    condition: "",
    actions: [{ type: "warn", text: "hello" }],
    matrices: {},
    error: "",
    version: 1,
    created_at: null,
    modified_at: null,
    ...overrides,
  };
}

function job(overrides: Partial<ReactionJob> = {}): ReactionJob {
  return {
    id: "job-1",
    rule_id: "rule-1",
    rule_name: "Rule one",
    source_artifact_id: null,
    triggered_by_id: null,
    status: "queued",
    kind: "workspace",
    workspace_id: "ws-1",
    item_type: "Requirement",
    total: 3,
    changed: 0,
    skipped: 0,
    failed_count: 0,
    errors: [],
    loop_detected: false,
    resume_cursor: "",
    created_at: null,
    modified_at: null,
    ...overrides,
  };
}

describe("ReactionRulesSettings (Tasks 13 + 14)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reactionRulesApi.validate).mockResolvedValue(EMPTY_REPORT);
    vi.mocked(reactionRulesApi.capabilities).mockResolvedValue(CAPABILITIES);
    vi.mocked(reactionRulesApi.listJobs).mockResolvedValue(page<ReactionJob>([]));
    vi.mocked(reactionRulesApi.listLog).mockResolvedValue(page([]));
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue(job());
  });

  it("lists workspace rules, creates one with workspace_id and offers a working recompute", async () => {
    const ownRule = rule();
    const otherWorkspaceRule = rule({
      id: "rule-2",
      workspace_id: "ws-2",
      key: "other",
      name: "Other workspace rule",
    });
    const tenantRule = rule({
      id: "rule-tenant",
      workspace_id: null,
      key: "shared",
      name: "Tenant rule",
    });
    vi.mocked(reactionRulesApi.list).mockResolvedValue(
      page([ownRule, otherWorkspaceRule, tenantRule])
    );
    const created = rule({
      id: "rule-new",
      key: "new-key",
      name: "New rule",
      actions: [{ type: "warn", text: "warn text" }],
    });
    vi.mocked(reactionRulesApi.create).mockResolvedValue(created);

    const user = userEvent.setup();
    render(
      <ReactionRulesSettings scope="workspace" workspaceId="ws-1" capabilitiesWorkspaceId="ws-1" />
    );

    expect(await screen.findByTestId("reaction-rule-row-rule-1")).toBeInTheDocument();
    expect(screen.queryByTestId("reaction-rule-row-rule-2")).not.toBeInTheDocument();
    expect(screen.queryByTestId("reaction-rule-row-rule-tenant")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(reactionRulesApi.listJobs).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 1 })
    );
    await waitFor(() =>
      expect(reactionRulesApi.listLog).toHaveBeenCalledWith({ workspace_id: "ws-1", page: 1 })
    );

    await user.click(screen.getByTestId("reaction-rule-new"));
    await user.type(screen.getByTestId("reaction-rule-key"), "new-key");
    await user.type(screen.getByTestId("reaction-rule-name"), "New rule");
    await user.type(screen.getByTestId("reaction-rule-trigger-fields"), "title");
    await user.type(screen.getByTestId("reaction-rule-action-text-0"), "warn text");
    await user.click(screen.getByTestId("reaction-rule-save"));

    await waitFor(() => expect(reactionRulesApi.create).toHaveBeenCalledTimes(1));
    const payload = vi.mocked(reactionRulesApi.create).mock.calls[0][0];
    expect(payload).toMatchObject({
      workspace_id: "ws-1",
      key: "new-key",
      name: "New rule",
      item_type: "Requirement",
      active: true,
      order: 100,
      trigger: { kind: "attributes_changed", fields: ["title"] },
    });
    expect(payload.actions).toEqual([{ type: "warn", text: "warn text" }]);

    const offer = await screen.findByTestId("recompute-offer");
    expect(offer).toHaveTextContent("Regeln jetzt nachrechnen");
    await user.click(screen.getByTestId("recompute-offer-button"));
    await waitFor(() =>
      expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
        workspace_id: "ws-1",
        item_type: "Requirement",
      })
    );
  });

  it("offers recompute after a matrix change is saved and runs it", async () => {
    const existing = rule({ matrices: { risk: { low: { high: "medium" } } } });
    vi.mocked(reactionRulesApi.list).mockResolvedValue(page([existing]));
    const updated = rule({
      matrices: { risk: { low: { high: "critical" } } },
      version: 2,
    });
    vi.mocked(reactionRulesApi.update).mockResolvedValue(updated);

    const user = userEvent.setup();
    render(
      <ReactionRulesSettings scope="workspace" workspaceId="ws-1" capabilitiesWorkspaceId="ws-1" />
    );

    await user.click(await screen.findByTestId("reaction-rule-row-rule-1"));
    const cell = await screen.findByTestId("reaction-rule-matrix-cell-0-0-0");
    fireEvent.change(cell, { target: { value: "critical" } });
    await user.click(screen.getByTestId("reaction-rule-save"));

    await waitFor(() => expect(reactionRulesApi.update).toHaveBeenCalledTimes(1));
    expect(vi.mocked(reactionRulesApi.update).mock.calls[0][1].matrices).toEqual({
      risk: { low: { high: "critical" } },
    });
    expect(await screen.findByTestId("recompute-offer")).toBeInTheDocument();
    await user.click(screen.getByTestId("recompute-offer-button"));
    await waitFor(() =>
      expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
        workspace_id: "ws-1",
        item_type: "Requirement",
      })
    );
  });

  it("lists tenant-wide rules only in the tenant scope and creates with workspace_id null", async () => {
    const tenantRule = rule({
      id: "rule-tenant",
      workspace_id: null,
      key: "shared",
      name: "Tenant rule",
    });
    const wsRule = rule({ id: "rule-ws", workspace_id: "ws-1" });
    vi.mocked(reactionRulesApi.list).mockResolvedValue(page([tenantRule, wsRule]));
    vi.mocked(reactionRulesApi.create).mockResolvedValue(
      rule({ id: "rule-new", workspace_id: null, key: "tenant-new", name: "Tenant new" })
    );

    const user = userEvent.setup();
    render(
      <ReactionRulesSettings scope="tenant" workspaceId={null} capabilitiesWorkspaceId="ws-1" />
    );

    expect(await screen.findByTestId("reaction-rule-row-rule-tenant")).toBeInTheDocument();
    expect(screen.queryByTestId("reaction-rule-row-rule-ws")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("reaction-rule-new"));
    await user.type(screen.getByTestId("reaction-rule-key"), "tenant-new");
    await user.type(screen.getByTestId("reaction-rule-name"), "Tenant new");
    await user.type(screen.getByTestId("reaction-rule-trigger-fields"), "title");
    await user.click(screen.getByTestId("reaction-rule-save"));

    await waitFor(() => expect(reactionRulesApi.create).toHaveBeenCalledTimes(1));
    expect(vi.mocked(reactionRulesApi.create).mock.calls[0][0]).toMatchObject({
      workspace_id: null,
      key: "tenant-new",
      name: "Tenant new",
    });
  });

  it("asks before switching rules while the editor has unsaved changes", async () => {
    const first = rule();
    const second = rule({ id: "rule-2", key: "rule-two", name: "Rule two" });
    vi.mocked(reactionRulesApi.list).mockResolvedValue(page([first, second]));

    const user = userEvent.setup();
    render(
      <ReactionRulesSettings scope="workspace" workspaceId="ws-1" capabilitiesWorkspaceId="ws-1" />
    );

    await user.click(await screen.findByTestId("reaction-rule-row-rule-1"));
    const nameInput = await screen.findByTestId("reaction-rule-name");
    await user.clear(nameInput);
    await user.type(nameInput, "changed name");

    await user.click(screen.getByTestId("reaction-rule-row-rule-2"));
    expect(await screen.findByTestId("reaction-rule-discard-confirm")).toBeInTheDocument();
    // Cancelling keeps the edited draft and the current selection.
    await user.click(screen.getByTestId("reaction-rule-discard-confirm-cancel"));
    expect(screen.queryByTestId("reaction-rule-discard-confirm")).not.toBeInTheDocument();
    expect(screen.getByTestId("reaction-rule-name")).toHaveValue("changed name");

    // Confirming discards the draft and loads the other rule.
    await user.click(screen.getByTestId("reaction-rule-row-rule-2"));
    await user.click(await screen.findByTestId("reaction-rule-discard-confirm-confirm"));
    await waitFor(() => expect(screen.getByTestId("reaction-rule-name")).toHaveValue("Rule two"));
  });

  it("asks before opening a new rule while the editor has unsaved changes", async () => {
    vi.mocked(reactionRulesApi.list).mockResolvedValue(page([rule()]));

    const user = userEvent.setup();
    render(
      <ReactionRulesSettings scope="workspace" workspaceId="ws-1" capabilitiesWorkspaceId="ws-1" />
    );

    await user.click(await screen.findByTestId("reaction-rule-row-rule-1"));
    await user.type(await screen.findByTestId("reaction-rule-name"), " more");
    await user.click(screen.getByTestId("reaction-rule-new"));

    expect(await screen.findByTestId("reaction-rule-discard-confirm")).toBeInTheDocument();
    await user.click(screen.getByTestId("reaction-rule-discard-confirm-confirm"));
    await waitFor(() => expect(screen.getByTestId("reaction-rule-key")).toHaveValue(""));
  });
});
