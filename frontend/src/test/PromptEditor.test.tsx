/**
 * Prompt editor (#2263): allowed-variable completion, variable chips and live
 * stage-1 lint on top of the shared CodeMirror host.
 *
 * The pure rules are tested directly (no DOM), the wiring through the editor
 * with a controlled harness. The backend stage-1 endpoint is mocked: what is
 * pinned here is the *contract* — only allowed names are offered/inserted, an
 * unknown placeholder is marked before saving, and a superseded validation
 * request is aborted instead of overwriting the current state.
 */

import { useState } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  localPromptIssues,
  MAX_PROMPT_LENGTH,
  promptCompletionSource,
  remotePromptFindings,
} from "../components/WorkspaceSettings/prompt-editor-support";
import type { PromptValidationResult } from "../api/prompt-templates";

const validateMock = vi.fn();
const signals: AbortSignal[] = [];

vi.mock("../api/prompt-templates", async () => {
  const actual = await vi.importActual<
    typeof import("../api/prompt-templates")
  >("../api/prompt-templates");
  return {
    ...actual,
    promptTemplatesApi: {
      ...actual.promptTemplatesApi,
      validateSlot: (...args: unknown[]) => validateMock(...args),
    },
  };
});

vi.mock("react-i18next", () => {
  // The prompt linter's messages interpolate the placeholder name; the value
  // carries the braces (`{nope}`) because i18next cannot interpolate a
  // `{{{name}}}` template. Keeping a tiny template table lets the wired test
  // assert the final sentence instead of the raw key.
  const TEMPLATES: Record<string, string> = {
    "settings.promptEditor.lint.unknown": "Unknown placeholder: {{name}}.",
    "settings.promptEditor.lint.duplicate":
      "Placeholder {{name}} appears more than once.",
  };
  const t = (key: string, second?: unknown): string => {
    if (typeof second === "string") return second;
    const template = TEMPLATES[key] ?? key;
    if (!second || typeof second !== "object") return template;
    return template.replace(/\{\{(\w+)\}\}/g, (_match, name: string) =>
      String((second as Record<string, unknown>)[name] ?? "")
    );
  };
  return { useTranslation: () => ({ t }) };
});

import { PromptEditor } from "../components/WorkspaceSettings/PromptEditor";

function emptyResult(): PromptValidationResult {
  return {
    slot: "slot",
    content: "",
    source: "provided",
    valid: true,
    findings: [],
    counts: {},
    placeholders: [],
    data_variables: [],
    config_variables: [],
    unknown_placeholders: [],
    hard_off: false,
  };
}

function Harness({
  initial = "",
  allowed = ["need_title", "n"],
}: {
  initial?: string;
  allowed?: string[];
}): JSX.Element {
  const [value, setValue] = useState(initial);
  return (
    <>
      <label htmlFor="prompt-slot" id="prompt-slot-label">
        Slot
      </label>
      <PromptEditor
        slotName="slot"
        value={value}
        onChange={setValue}
        allowedVariables={allowed}
        ariaLabelledBy="prompt-slot-label"
      />
    </>
  );
}

beforeEach(() => {
  validateMock.mockReset();
  signals.length = 0;
  validateMock.mockImplementation(
    (_name: string, content: string, _ws: string | null, signal?: AbortSignal) => {
      if (signal) signals.push(signal);
      return Promise.resolve({ ...emptyResult(), content });
    }
  );
});

describe("prompt editor — pure rules", () => {
  it("offers only the allowed variables as completion options", async () => {
    const source = promptCompletionSource([
      { name: "need_title", varType: "str", description: "Titel" },
      { name: "n" },
    ]);
    const context = {
      pos: 2,
      explicit: false,
      matchBefore: () => ({ from: 0, to: 2 }),
    };
    // The source only reads `matchBefore`/`explicit`; a full EditorState is not
    // needed to pin the option contract.
    const result = await source(
      context as unknown as Parameters<typeof source>[0]
    );
    expect(result).not.toBeNull();
    expect(result?.options.map((option) => option.label)).toEqual([
      "{need_title}",
      "{n}",
    ]);
  });

  it("does not offer completion without a brace", async () => {
    expect(
      await promptCompletionSource([])(
        { matchBefore: () => null } as unknown as Parameters<
          ReturnType<typeof promptCompletionSource>
        >[0]
      )
    ).toBeNull();
  });

  it("marks unknown, duplicate and unbalanced placeholders", () => {
    const allowed = new Set(["need_title"]);
    const issues = localPromptIssues("{need_title}{need_title}{nope} {{x}}", allowed);
    const codes = issues.map((issue) => issue.code);
    expect(codes).toContain("duplicate");
    expect(codes).toContain("unknown");
    expect(codes).toContain("unbalanced");
    const unknown = issues.find((issue) => issue.code === "unknown");
    expect(unknown?.variable).toBe("nope");
  });

  it("flags an empty body and an oversized body", () => {
    expect(localPromptIssues("   ", new Set()).map((i) => i.code)).toEqual(["empty"]);
    const issues = localPromptIssues("x".repeat(MAX_PROMPT_LENGTH + 1), new Set());
    expect(issues.map((i) => i.code)).toContain("tooLong");
  });

  it("keeps only backend findings the client cannot decide alone", () => {
    const mapped = remotePromptFindings(
      [
        {
          code: "PROMPT_UNKNOWN_VAR",
          severity: "error",
          message: "unknown",
          variable: "nope",
        },
        {
          code: "PROMPT_CONTRACT_MISSING",
          severity: "warning",
          message: "no role statement",
        },
      ],
      "{nope} hello"
    );
    expect(mapped).toHaveLength(1);
    expect(mapped[0].code).toBe("PROMPT_CONTRACT_MISSING");
  });
});

describe("prompt editor — wired", () => {
  it("inserts an allowed variable at the cursor from a chip", async () => {
    render(<Harness initial="" />);
    await userEvent.click(screen.getByTestId("prompt-slot-var-need_title"));
    expect(screen.getByTestId("prompt-slot-input").textContent).toBe(
      "{need_title}"
    );
  });

  it("marks an unknown placeholder before saving", async () => {
    render(<Harness initial="{nope}" />);
    const summary = await screen.findByTestId("prompt-slot-lint");
    // The message names the placeholder as the author writes it (`{nope}`),
    // not the raw i18n placeholder text.
    expect(summary).toHaveTextContent("Unknown placeholder: {nope}.");
  });

  it("renders one chip per allowed variable and disables them read-only", () => {
    render(
      <>
        <label htmlFor="prompt-slot" id="prompt-slot-label">
          Slot
        </label>
        <PromptEditor
          slotName="slot"
          value=""
          onChange={() => {}}
          allowedVariables={["a", "b"]}
          ariaLabelledBy="prompt-slot-label"
          disabled
        />
      </>
    );
    expect(screen.getByTestId("prompt-slot-var-a")).toBeDisabled();
    expect(screen.getByTestId("prompt-slot-var-b")).toBeDisabled();
  });

  it("aborts a superseded backend validation instead of applying it", async () => {
    // Hold every request open: a newer change must abort the old one.
    validateMock.mockImplementation(
      (_name: string, _content: string, _ws: string | null, signal?: AbortSignal) => {
        if (signal) signals.push(signal);
        return new Promise<PromptValidationResult>(() => {});
      }
    );
    render(<Harness initial="{need_title}" />);

    const input = screen.getByTestId("prompt-slot-input");
    input.focus();
    await userEvent.type(input, " abc", { delay: null });

    // First debounced run (700 ms) fires, then a second change supersedes it.
    await waitFor(() => expect(signals.length).toBeGreaterThan(0), {
      timeout: 3000,
    });
    await userEvent.type(input, " def", { delay: null });
    await waitFor(
      () => expect(signals.some((signal) => signal.aborted)).toBe(true),
      { timeout: 3000 }
    );
  });
});
