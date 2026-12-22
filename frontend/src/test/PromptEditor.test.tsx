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
  placeholderFallbackNames,
  promptCompletionSource,
  remotePromptFindings,
} from "../components/WorkspaceSettings/prompt-editor-support";
import type { PromptValidationResult } from "../api/prompt-templates";

const validateMock = vi.fn();
const signals: AbortSignal[] = [];

vi.mock("../api/prompt-templates", async () => {
  const actual =
    await vi.importActual<typeof import("../api/prompt-templates")>("../api/prompt-templates");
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
    "settings.promptEditor.lint.duplicate": "Placeholder {{name}} appears more than once.",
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

/** The live completion popup, wherever CodeMirror parented it. */
function completionPopup(): HTMLElement | null {
  return document.querySelector<HTMLElement>(".cm-tooltip-autocomplete");
}

/** Labels currently offered in the popup, in render order. */
function completionLabels(): string[] {
  return Array.from(document.querySelectorAll(".cm-tooltip-autocomplete .cm-completionLabel")).map(
    (node) => node.textContent ?? ""
  );
}

/** A minimal completion context: the source only reads these three members. */
function completionContext(
  text: string,
  options: { explicit?: boolean; pos?: number } = {}
): Parameters<ReturnType<typeof promptCompletionSource>>[0] {
  const pos = options.pos ?? text.length;
  const before = text.slice(0, pos);
  return {
    pos,
    explicit: options.explicit ?? false,
    matchBefore: (pattern: RegExp) => {
      const match = before.match(pattern);
      if (!match || match.index === undefined) return null;
      return { from: match.index, to: pos, text: match[0] };
    },
  } as unknown as Parameters<ReturnType<typeof promptCompletionSource>>[0];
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
    // Inside a placeholder the typed text carries the brace, so the labels must
    // too — otherwise CodeMirror's own filter never matches.
    const result = await source(completionContext("{"));
    expect(result).not.toBeNull();
    expect(result?.options.map((option) => option.label)).toEqual(["{need_title}", "{n}"]);
    expect(result?.options.map((option) => option.apply)).toEqual(["{need_title}", "{n}"]);
  });

  /**
   * The regression this file exists to pin (#2263 shipped `{` as the *only*
   * trigger, which is what "no IntelliSense while typing" meant): a bare word
   * must suggest the matching variables and insert the braces itself.
   */
  it("offers matching variables for a bare word typed without a brace", async () => {
    const source = promptCompletionSource([{ name: "need_title" }, { name: "n" }]);
    const result = await source(completionContext("Use need"));
    expect(result).not.toBeNull();
    // Offered as the bare name (what the author typed), applied with braces.
    expect(result?.options.map((option) => option.label)).toEqual(["need_title"]);
    expect(result?.options[0].apply).toBe("{need_title}");
    // Replaces the typed word rather than appending after it.
    expect(result?.from).toBe(4);
  });

  it("matches a segment of a dotted/underscored name", async () => {
    const source = promptCompletionSource([{ name: "need_title" }]);
    const result = await source(completionContext("title"));
    expect(result?.options.map((option) => option.label)).toEqual(["need_title"]);
  });

  it("stays silent on prose that only fuzzy-matches a variable", async () => {
    // CodeMirror's own filter is a subsequence match and would offer
    // `test_header` for "the"; the prefix pre-filter is what keeps the popup
    // out of ordinary prose.
    const source = promptCompletionSource([{ name: "test_header" }]);
    expect(await source(completionContext("the"))).toBeNull();
  });

  it("answers an explicit request (Ctrl-Space) with the full list", async () => {
    const source = promptCompletionSource([{ name: "need_title" }, { name: "n" }]);
    const empty = await source(completionContext("", { explicit: true }));
    expect(empty?.options.map((option) => option.label)).toEqual(["need_title", "n"]);
    // Even over a word that matches nothing: offered at the cursor, so the
    // non-matching word is kept instead of being silently replaced.
    const prose = await source(completionContext("zzz", { explicit: true }));
    expect(prose?.from).toBe(3);
    expect(prose?.options).toHaveLength(2);
  });

  it("does not open unprompted on an empty document", async () => {
    expect(await promptCompletionSource([{ name: "n" }])(completionContext(""))).toBeNull();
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

  it("passes server findings through when no local rule covered them", () => {
    // Fallback mode (a slot that declares nothing): the local unknown rule is
    // suppressed, so the server's finding must not be dropped as a duplicate.
    const mapped = remotePromptFindings(
      [{ code: "PROMPT_UNKNOWN_VAR", severity: "error", message: "unknown", variable: "nope" }],
      "{nope} hello",
      new Set<string>()
    );
    expect(mapped.map((finding) => finding.code)).toEqual(["PROMPT_UNKNOWN_VAR"]);
    expect(mapped[0].from).toBe(0);
    expect(mapped[0].to).toBe(6);
  });

  it("derives fallback names from the placeholders a body already uses", () => {
    expect(placeholderFallbackNames("{a} {b} {a}")).toEqual(["a", "b"]);
    expect(placeholderFallbackNames("no placeholders")).toEqual([]);
  });
});

describe("prompt editor — wired", () => {
  it("inserts an allowed variable at the cursor from a chip", async () => {
    render(<Harness initial="" />);
    await userEvent.click(screen.getByTestId("prompt-slot-var-need_title"));
    expect(screen.getByTestId("prompt-slot-input").textContent).toBe("{need_title}");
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

  it("opens the completion popup while typing a bare word", async () => {
    render(<Harness />);
    const input = screen.getByTestId("prompt-slot-input");
    input.focus();
    await userEvent.type(input, "need", { delay: null });

    await waitFor(() => expect(completionPopup()).not.toBeNull(), { timeout: 3000 });
    expect(completionLabels()).toContain("need_title");
  });

  it("renders the popup outside the clipping editor frame", async () => {
    render(<Harness />);
    const input = screen.getByTestId("prompt-slot-input");
    input.focus();
    await userEvent.type(input, "need", { delay: null });

    await waitFor(() => expect(completionPopup()).not.toBeNull(), { timeout: 3000 });
    // `CodeEditor.module.css .host` sets `overflow: hidden`, which clipped the
    // popup while CodeMirror parented it inside `.cm-editor`. It must now hang
    // off the body instead (#2263 follow-up).
    const host = screen.getByTestId("prompt-slot-input-editor");
    expect(host.contains(completionPopup())).toBe(false);
    expect(completionPopup()?.closest("body")).toBe(document.body);
  });

  it("opens the popup on Ctrl-Space in an empty body", async () => {
    render(<Harness />);
    const input = screen.getByTestId("prompt-slot-input");
    input.focus();
    await userEvent.keyboard("{Control>} {/Control}");

    await waitFor(() => expect(completionPopup()).not.toBeNull(), { timeout: 3000 });
    expect(completionLabels()).toEqual(expect.arrayContaining(["need_title", "n"]));
  });

  it("falls back to the body's own placeholders when the slot declares none", async () => {
    render(<Harness initial="Hello {custom_var}" allowed={[]} />);
    // The chip row is still populated — not an empty, unexplained surface.
    expect(screen.getByTestId("prompt-slot-var-custom_var")).toBeInTheDocument();
    // …and the suppressed local rule means no bogus "unknown placeholder".
    expect(screen.queryByTestId("prompt-slot-lint")).toBeNull();
  });

  it("explains an editor that has no variables at all", () => {
    render(<Harness initial="plain text" allowed={[]} />);
    expect(screen.getByTestId("prompt-slot-variables-empty")).toBeInTheDocument();
  });

  it("describes the completion shortcut for assistive technology", () => {
    render(<Harness />);
    const input = screen.getByTestId("prompt-slot-input");
    expect(input).toHaveAttribute("aria-keyshortcuts", "Control+Space");
    expect(input).toHaveAttribute("aria-describedby", "prompt-slot-completion-hint");
    expect(screen.getByTestId("prompt-slot-completion-hint")).toBeInTheDocument();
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
    await waitFor(() => expect(signals.some((signal) => signal.aborted)).toBe(true), {
      timeout: 3000,
    });
  });
});
