/**
 * Issue #2216 — focus-mode shell affordances.
 *
 * The state machine itself is covered by `useFocusMode.test.ts`; here we pin
 * the user-facing contract of the mounted root:
 *
 *   - `F` enters, `Escape` leaves, the floating chip leaves;
 *   - the shortcut is inert in editable fields, with modifiers and inside an
 *     open modal dialog (no shortcut theft);
 *   - focus is handed to `<main>` when the header that owned it disappears,
 *     and when the exit chip unmounts;
 *   - the polite live region changes its text on both edges (announcement).
 */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => {
  const messages: Record<string, string> = {
    "focusMode.entered":
      "Fokusmodus an — Kopf- und Fußzeile ausgeblendet. Escape beendet den Fokusmodus.",
    "focusMode.exited": "Fokusmodus aus — Kopf- und Fußzeile wieder sichtbar.",
    "focusMode.exit": "Fokusmodus beenden",
    "focusMode.exitHint": "Fokusmodus beenden (Esc)",
    "focusMode.enter": "Fokusmodus",
    "focusMode.enterHint": "Kopf- und Fußzeile ausblenden (F)",
  };
  return {
    useTranslation: () => ({
      t: (key: string): string => messages[key] ?? key,
    }),
  };
});

import { FocusModeRoot } from "./FocusModeRoot";
import { getFocusMode, setFocusMode } from "../../../hooks/useFocusMode";

let main: HTMLElement;
let header: HTMLElement;
let headerButton: HTMLButtonElement;

beforeEach(() => {
  setFocusMode(false);

  main = document.createElement("main");
  main.id = "main-content";
  main.tabIndex = -1;
  document.body.appendChild(main);

  header = document.createElement("div");
  header.setAttribute("data-region", "page-header");
  headerButton = document.createElement("button");
  headerButton.type = "button";
  headerButton.textContent = "header action";
  header.appendChild(headerButton);
  document.body.appendChild(header);
});

afterEach(() => {
  main.remove();
  header.remove();
});

function pressF(target: Element | Document = document): void {
  fireEvent.keyDown(target, { key: "f" });
}

describe("FocusModeRoot", () => {
  it("enters with F and leaves with Escape", () => {
    render(<FocusModeRoot />);

    expect(screen.queryByTestId("focus-mode-exit")).not.toBeInTheDocument();

    pressF(document);
    expect(getFocusMode()).toBe(true);
    expect(screen.getByTestId("focus-mode-exit")).toBeVisible();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(getFocusMode()).toBe(false);
    expect(screen.queryByTestId("focus-mode-exit")).not.toBeInTheDocument();
  });

  it("leaves when the floating chip is activated and rescues focus to main", () => {
    render(<FocusModeRoot />);
    pressF(document);
    const chip = screen.getByTestId("focus-mode-exit");
    chip.focus();

    fireEvent.click(chip);

    expect(getFocusMode()).toBe(false);
    expect(document.activeElement).toBe(main);
  });

  it("is inert while typing in an input or textarea", () => {
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    document.body.append(input, textarea);
    render(<FocusModeRoot />);

    pressF(input);
    expect(getFocusMode()).toBe(false);

    pressF(textarea);
    expect(getFocusMode()).toBe(false);

    input.remove();
    textarea.remove();
  });

  it("is inert with Ctrl/Cmd/Alt held (browser find survives)", () => {
    render(<FocusModeRoot />);

    fireEvent.keyDown(document, { key: "f", ctrlKey: true });
    fireEvent.keyDown(document, { key: "f", metaKey: true });
    fireEvent.keyDown(document, { key: "f", altKey: true });
    expect(getFocusMode()).toBe(false);
  });

  it("is inert while a modal dialog is open", () => {
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    render(<FocusModeRoot />);

    pressF(document);
    expect(getFocusMode()).toBe(false);

    dialog.remove();
  });

  it("does not fire Escape-to-exit while a modal dialog is open", () => {
    setFocusMode(true);
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    document.body.appendChild(dialog);
    render(<FocusModeRoot />);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(getFocusMode()).toBe(true);

    dialog.remove();
  });

  it("hands focus to main when the header that owned it disappears", () => {
    render(<FocusModeRoot />);
    headerButton.focus();
    expect(document.activeElement).toBe(headerButton);

    pressF(document);

    expect(getFocusMode()).toBe(true);
    expect(document.activeElement).toBe(main);
  });

  it("leaves focus untouched when it was already in the content", () => {
    const contentButton = document.createElement("button");
    contentButton.type = "button";
    contentButton.textContent = "content";
    document.body.appendChild(contentButton);
    render(<FocusModeRoot />);
    contentButton.focus();

    pressF(document);
    expect(getFocusMode()).toBe(true);
    expect(document.activeElement).toBe(contentButton);

    fireEvent.keyDown(document, { key: "Escape" });
    expect(document.activeElement).toBe(contentButton);

    contentButton.remove();
  });

  it("announces entering and leaving through the polite live region", () => {
    render(<FocusModeRoot />);
    const region = screen.getByTestId("focus-mode-announcement");
    expect(region).toHaveAttribute("aria-live", "polite");
    expect(region).toHaveTextContent("");

    act(() => {
      pressF(document);
    });
    expect(region).toHaveTextContent("Fokusmodus an");
    expect(region).toHaveTextContent("Escape");

    act(() => {
      fireEvent.keyDown(document, { key: "Escape" });
    });
    expect(region).toHaveTextContent("Fokusmodus aus");
  });
});
