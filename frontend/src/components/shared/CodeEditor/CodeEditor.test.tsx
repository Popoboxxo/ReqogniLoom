/**
 * Co-located tests for the shared CodeMirror host (#2267).
 *
 * These pin the *controlled contract* — the part `MarkdownPreview` and the
 * prompt editor rely on and cannot see from the outside:
 *
 *  - typing reaches `onChange` and stays in the document;
 *  - a parent re-render that still carries the previous value never rolls the
 *    document back (no lost keystrokes, no caret jump);
 *  - a genuinely external value replaces the document;
 *  - read-only/disabled remove editability;
 *  - the accessible name comes from the caller's `<label htmlFor>`.
 */

import { useState } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { CodeEditor } from "./CodeEditor";

function Controlled({ initial = "" }: { initial?: string }): JSX.Element {
  const [value, setValue] = useState(initial);
  return (
    <>
      <label htmlFor="field">Beschreibung</label>
      <CodeEditor
        id="field"
        value={value}
        onChange={setValue}
        testId="field-input"
      />
      <output data-testid="echo">{value}</output>
    </>
  );
}

describe("CodeEditor (#2267)", () => {
  it("emits typing through onChange and keeps the document", async () => {
    render(<Controlled />);
    const input = screen.getByTestId("field-input");
    input.focus();
    await userEvent.type(input, "hello world", { delay: null });

    expect(input.textContent).toBe("hello world");
    expect(screen.getByTestId("echo").textContent).toBe("hello world");
  });

  it("does not revert to a stale value while the parent catches up", async () => {
    // A render that still holds the previous value must not overwrite what the
    // user just typed — the classic "one keystroke behind" controlled bug.
    const { rerender } = render(
      <CodeEditor value="" onChange={() => {}} testId="stale-input" />
    );
    const input = screen.getByTestId("stale-input");
    input.focus();
    await userEvent.type(input, "ab", { delay: null });
    rerender(<CodeEditor value="a" onChange={() => {}} testId="stale-input" />);
    expect(input.textContent).toBe("ab");
  });

  it("applies an external value and keeps the document in sync", () => {
    const onChange = vi.fn();
    const { rerender } = render(
      <CodeEditor value="first" onChange={onChange} testId="ext-input" />
    );
    const input = screen.getByTestId("ext-input");
    expect(input.textContent).toBe("first");

    rerender(<CodeEditor value="second" onChange={onChange} testId="ext-input" />);
    expect(input.textContent).toBe("second");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("marks the contenteditable read-only and non-editable when disabled", () => {
    render(<CodeEditor value="locked" onChange={() => {}} disabled testId="ro" />);
    const input = screen.getByTestId("ro");
    expect(input).toHaveAttribute("contenteditable", "false");
    expect(input).toHaveAttribute("aria-disabled", "true");
  });

  it("takes its accessible name from the caller's label", async () => {
    render(<Controlled initial="x" />);
    await waitFor(() =>
      expect(screen.getByTestId("field-input")).toHaveAttribute(
        "aria-labelledby",
        "field-label"
      )
    );
    expect(screen.getByRole("textbox")).toBe(screen.getByTestId("field-input"));
    expect(screen.getByRole("textbox")).toHaveAttribute(
      "aria-multiline",
      "true"
    );
  });
});
