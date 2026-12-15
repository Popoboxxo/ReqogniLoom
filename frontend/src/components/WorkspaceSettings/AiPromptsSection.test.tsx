/**
 * Tests for AiPromptsSection (REQ-L2-PT-001, issue #119).
 *
 * Verifies the data wiring the old section lacked:
 * - every slot the backend reports gets an editor, including the four that
 *   were previously reachable only via MCP
 * - the workspace scope shows the effective value and saves an override
 * - resetting a workspace override deletes it (falls back to the global value)
 * - the global scope is a separate surface (issue #1968): no switcher here,
 *   mounting with scope="global" edits the tenant-wide default instead
 * - a 403 latches read-only mode with a clear message and disabled controls
 */

import { describe, it, expect, beforeEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

/**
 * #2263: the prompt body is a CodeMirror `contenteditable` now, not a
 * `<textarea>`. Its document text is the rendered content; setting it goes
 * through real keyboard input so the controlled value path is exercised.
 */
function editorText(testId: string): string {
  return screen.getByTestId(testId).textContent ?? "";
}

async function setEditorText(testId: string, next: string): Promise<void> {
  const editor = screen.getByTestId(testId);
  editor.focus();
  await userEvent.keyboard("{Control>}a{/Control}");
  await userEvent.keyboard("{Backspace}");
  if (next) await userEvent.type(editor, next, { delay: null });
}
import { AiPromptsSection } from "./AiPromptsSection";
import * as promptTemplatesModule from "../../api/prompt-templates";
import type { PromptSlotState } from "../../api/prompt-templates";
import * as promptVariablesModule from "../../api/prompt-variables";

vi.mock("../../api/prompt-templates", async () => {
  const actual = await vi.importActual<typeof promptTemplatesModule>("../../api/prompt-templates");
  return {
    ...actual,
    promptTemplatesApi: {
      listSlots: vi.fn(),
      saveSlot: vi.fn(),
      clearSlot: vi.fn(),
    },
  };
});
vi.mock("../../api/prompt-variables", () => ({
  promptVariablesApi: {
    list: vi.fn().mockResolvedValue({ variables: [], count: 0, workspace_id: null }),
    save: vi.fn(),
    clear: vi.fn(),
  },
}));
vi.mock("react-i18next", () => {
  // `t(key)` → key, `t(key, "fallback")` → fallback. #2263 added calls whose
  // second argument is an interpolation object: those resolve to the key here,
  // matching the "no locale files in unit tests" convention. The #2347 source
  // badge gets a tiny dictionary so its assertions read like the UI copy.
  const messages: Record<string, string> = {
    "settings.promptTemplates.source.label": "Effective source",
    "settings.promptTemplates.source.gitPinned": "Git-pinned",
    "settings.promptTemplates.source.local": "Local",
    "settings.promptTemplates.source.unknown": "Unknown source",
    // #2506: the inherited-origin line and the "overrides:" hint next to the
    // origin badge. Interpolated so the assertions read like the UI copy.
    "settings.promptTemplates.source.inherited": "Geerbt von: {{label}}",
    "settings.promptTemplates.origin.overrides": "überschreibt: {{inherited}}",
  };
  const t = (_key: string, second?: unknown): string => {
    if (typeof second === "string") return second;
    const template = messages[_key];
    if (typeof second === "object" && second !== null && template) {
      return template.replace(/\{\{(\w+)\}\}/g, (_match, name: string) =>
        String((second as Record<string, unknown>)[name] ?? "")
      );
    }
    return template ?? _key;
  };
  return { useTranslation: () => ({ t }) };
});

const WORKSPACE_ID = "11111111-1111-1111-1111-111111111111";

function slot(name: string, overrides: Partial<PromptSlotState> = {}): PromptSlotState {
  return {
    name,
    factory_default: `factory ${name}`,
    global_content: null,
    global_version: null,
    workspace_content: null,
    workspace_version: null,
    has_workspace_override: false,
    effective_content: `factory ${name}`,
    effective_scope: "factory",
    data_variables: [],
    config_variables: [],
    unknown_placeholders: [],
    ...overrides,
  };
}

const ALL_SLOT_NAMES = [
  "need_to_sysreq",
  "sysreq_to_arch_assign",
  "sysreq_decompose_next_level",
  "goal_aggregate",
  "testcase_derive",
  "architecture_to_risk",
  "workspace_to_glossary",
  "decision_to_adr",
];

const SLOTS: PromptSlotState[] = [
  slot("need_to_sysreq", {
    global_content: "global need",
    global_version: 2,
    workspace_content: "ws need",
    workspace_version: 1,
    has_workspace_override: true,
    effective_content: "ws need",
    effective_scope: "workspace",
  }),
  ...ALL_SLOT_NAMES.filter((n) => n !== "need_to_sysreq").map((n) => slot(n)),
];

const api = promptTemplatesModule.promptTemplatesApi;

describe("AiPromptsSection (issue #119)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: SLOTS,
      count: SLOTS.length,
      workspace_id: WORKSPACE_ID,
    });
    vi.mocked(api.saveSlot).mockImplementation(async (name, content) =>
      slot(name, {
        workspace_content: content,
        workspace_version: 1,
        has_workspace_override: true,
        effective_content: content,
        effective_scope: "workspace",
      })
    );
    vi.mocked(api.clearSlot).mockImplementation(async (name) =>
      slot(name, {
        global_content: "global need",
        global_version: 2,
        effective_content: "global need",
        effective_scope: "global",
      })
    );
  });

  it("renders an editor for every slot the backend reports", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-need_to_sysreq-input");

    // #2263: the section survived the async slot load and the CodeMirror
    // editors it mounts — the E2E failure was a routing drop, not a render
    // throw, so this pins the post-load state explicitly.
    expect(screen.getByTestId("prompt-template-section")).toBeInTheDocument();
    for (const name of ALL_SLOT_NAMES) {
      expect(screen.getByTestId(`prompt-${name}-input`)).toBeInTheDocument();
    }
  });

  it("keeps the editor usable when the variable catalog fetch fails", async () => {
    // The variable catalog only feeds the supplementary per-slot variable
    // table (Task 17) — a failure there (endpoint gap, permission issue,
    // transient 500) must never take down the core, already-productive
    // prompt editor, which worked off a single `listSlots` fetch before
    // this feature existed.
    vi.mocked(promptVariablesModule.promptVariablesApi.list).mockRejectedValueOnce(
      new Error("variables endpoint unavailable")
    );

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    const input = await screen.findByTestId("prompt-need_to_sysreq-input");
    expect(input.textContent).toBe("ws need");
    expect(screen.queryByTestId("prompt-template-error")).not.toBeInTheDocument();

    // Save/reset still work — the core flow is unaffected.
    await userEvent.click(screen.getByTestId("prompt-need_to_sysreq-reset"));
    await waitFor(() => expect(api.clearSlot).toHaveBeenCalledWith("need_to_sysreq", WORKSPACE_ID));
  });

  it("loads the slots scoped to the active workspace", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await waitFor(() => expect(api.listSlots).toHaveBeenCalledWith(WORKSPACE_ID));
  });

  it("shows the workspace override as the effective value and flags its origin", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    const input = await screen.findByTestId("prompt-need_to_sysreq-input");

    expect(input.textContent).toBe("ws need");
    expect(screen.getByTestId("prompt-need_to_sysreq-origin")).toHaveTextContent(
      "Workspace-Override"
    );
  });

  it("falls back to the global default for slots without an override", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    const input = await screen.findByTestId("prompt-testcase_derive-input");

    expect(input.textContent).toBe("factory testcase_derive");
    expect(screen.getByTestId("prompt-testcase_derive-origin")).toHaveTextContent(
      "Werkseinstellung"
    );
  });

  it("saves an edit as a workspace-scoped override", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-testcase_derive-input");
    await setEditorText("prompt-testcase_derive-input", "tuned");
    await userEvent.click(screen.getByTestId("prompt-testcase_derive-save"));

    await waitFor(() =>
      expect(api.saveSlot).toHaveBeenCalledWith("testcase_derive", "tuned", WORKSPACE_ID)
    );
  });

  it("deletes the workspace override on reset", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    const resetBtn = await screen.findByTestId("prompt-need_to_sysreq-reset");
    await userEvent.click(resetBtn);

    await waitFor(() => expect(api.clearSlot).toHaveBeenCalledWith("need_to_sysreq", WORKSPACE_ID));
    await waitFor(() => expect(editorText("prompt-need_to_sysreq-input")).toBe("global need"));
  });

  it("disables reset for a slot that has nothing to clear at this scope", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-testcase_derive-reset");

    expect(screen.getByTestId("prompt-testcase_derive-reset")).toBeDisabled();
    expect(screen.getByTestId("prompt-need_to_sysreq-reset")).toBeEnabled();
  });

  it("writes the tenant-global default when mounted on the global surface", async () => {
    // Issue #1968: the system-settings tab mounts this component with
    // scope="global" and no workspace id — there is no runtime switcher.
    render(<AiPromptsSection scope="global" />);
    await screen.findByTestId("prompt-need_to_sysreq-input");

    // The global scope shows the tenant-wide row, not the workspace override.
    expect(editorText("prompt-need_to_sysreq-input")).toBe("global need");

    await userEvent.click(screen.getByTestId("prompt-need_to_sysreq-save"));
    await waitFor(() =>
      expect(api.saveSlot).toHaveBeenCalledWith("need_to_sysreq", "global need", null)
    );
  });

  it("does not expose a global scope switcher in workspace settings (#1968)", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-need_to_sysreq-input");

    expect(screen.queryByTestId("prompt-scope-select")).not.toBeInTheDocument();
    // The inline default was removed (i18n-parity ratchet); the mocked t()
    // therefore resolves the locale key itself.
    expect(screen.getByTestId("prompt-template-scope-note")).toHaveTextContent(
      "settings.promptTemplates.scopeWorkspaceNote"
    );
  });

  it("disables every control with a clear message on RBAC denial (#1968)", async () => {
    api.saveSlot.mockRejectedValueOnce({ status: 403, message: "Forbidden" });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await userEvent.click(await screen.findByTestId("prompt-need_to_sysreq-save"));

    expect(await screen.findByTestId("prompt-template-readonly")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-need_to_sysreq-input")).toHaveAttribute(
      "contenteditable",
      "false"
    );
    expect(screen.getByTestId("prompt-need_to_sysreq-save")).toBeDisabled();
    expect(screen.getByTestId("prompt-need_to_sysreq-reset")).toBeDisabled();

    // No further writes are attempted once the denial is latched.
    const callsAfterDenial = api.saveSlot.mock.calls.length;
    fireEvent.click(screen.getByTestId("prompt-testcase_derive-save"));
    expect(api.saveSlot).toHaveBeenCalledTimes(callsAfterDenial);
  });

  it("honours canEdit={false} without any failed request (#1968)", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} canEdit={false} />);
    await screen.findByTestId("prompt-need_to_sysreq-input");

    expect(screen.getByTestId("prompt-template-readonly")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-need_to_sysreq-save")).toBeDisabled();
    expect(api.saveSlot).not.toHaveBeenCalled();
  });
});

describe("AiPromptsSection — inherited origin (#2506)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: SLOTS,
      count: SLOTS.length,
      workspace_id: WORKSPACE_ID,
    });
  });

  it("shows the inherited line and origin-inherited text for a workspace override", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-need_to_sysreq-input");

    // global_content is present -> the override is inherited from the
    // tenant-global row, named next to the origin badge and on the badge.
    expect(screen.getByTestId("prompt-need_to_sysreq-origin-inherited")).toHaveTextContent(
      "überschreibt: Globaler Standard"
    );
    expect(screen.getByTestId("prompt-need_to_sysreq-inherited")).toHaveTextContent(
      "Geerbt von: Globaler Standard"
    );
  });

  it("shows neither for a slot without a workspace override", async () => {
    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);
    await screen.findByTestId("prompt-testcase_derive-input");

    expect(screen.queryByTestId("prompt-testcase_derive-origin-inherited")).toBeNull();
    expect(screen.queryByTestId("prompt-testcase_derive-inherited")).toBeNull();
  });
});

describe("AiPromptsSection — interview slots (Spec 3 §7)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("generates a label for interview.protocol.<Type> slots without a hardcoded entry", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [slot("interview.protocol.Requirement")],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    expect(await screen.findByText(/Interview: Requirement/i)).toBeInTheDocument();
  });

  it("shows the interview-specific placeholder hint block distinct from the derivation one", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [slot("interview.chat_turn")],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    expect(await screen.findByText(/transcript_json/i)).toBeInTheDocument();
  });
});

describe("AiPromptsSection — effective prompt source (#2347)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders the git-pinned source with ref and short sha from the API payload", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [
        slot("need_to_sysreq", {
          effective_content: "git pinned need",
          effective_scope: "git-pinned",
          source_kind: "git-pinned",
          source_ref: "v1.4.2",
          source_sha: "abc1234def5678",
          source_path: "prompts/need_to_sysreq.md",
          source_label: "git@v1.4.2",
        }),
      ],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    const badge = await screen.findByTestId("prompt-need_to_sysreq-provenance");
    expect(badge).toHaveTextContent("Effective source");
    expect(badge).toHaveTextContent("Git-pinned");
    expect(badge).toHaveTextContent("v1.4.2");
    expect(badge).toHaveTextContent("@ abc1234");
    expect(badge).toHaveAttribute("data-source-kind", "git-pinned");
  });

  it("renders the local source path", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [
        slot("need_to_sysreq", {
          effective_content: "local need",
          effective_scope: "local",
          source_kind: "local",
          source_path: "/opt/prompts/need_to_sysreq.md",
          source_label: "local:/opt/prompts",
        }),
      ],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    const badge = await screen.findByTestId("prompt-need_to_sysreq-provenance");
    expect(badge).toHaveTextContent("Local");
    expect(badge).toHaveTextContent("/opt/prompts/need_to_sysreq.md");
  });

  it("degrades an unknown source kind gracefully", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [slot("need_to_sysreq", { source_kind: "s3-bucket" })],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    const badge = await screen.findByTestId("prompt-need_to_sysreq-provenance");
    expect(badge).toHaveTextContent("Unknown source");
    expect(badge).toHaveTextContent("s3-bucket");
    expect(badge).toHaveAttribute("data-source-kind", "s3-bucket");
  });

  it("renders no provenance badge when the server omits the source fields", async () => {
    vi.mocked(api.listSlots).mockResolvedValue({
      slots: [slot("need_to_sysreq")],
      count: 1,
      workspace_id: WORKSPACE_ID,
    });

    render(<AiPromptsSection workspaceId={WORKSPACE_ID} />);

    await screen.findByTestId("prompt-need_to_sysreq-input");
    expect(screen.queryByTestId("prompt-need_to_sysreq-provenance")).toBeNull();
  });
});
