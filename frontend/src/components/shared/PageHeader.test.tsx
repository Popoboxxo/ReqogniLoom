/**
 * Tests for PageHeader (UI concept ch. 12.1, issues #718 / #2216 / #2348).
 *
 * Verifies:
 * - exactly one <h1> is always rendered
 * - the h1 uses the standard --font-size-3xl token (not a route-local override)
 * - the (empty) actions row is not rendered at all on a compact header when no
 *   action is given — regression test for #718: an unconditionally-rendered
 *   empty flex item could wrap onto its own line in a narrow parent, adding
 *   dead header height to routes with no header actions
 * - the actions row renders when at least one action is given
 * - #2348: the focus-mode toggle is a visible, pointer-reachable control on
 *   EVERY page-level header (even one without any other action), names the
 *   shortcut, toggles both ways (click / Escape) and never persists state;
 *   compact headers stay untouched and the overflow menu is not duplicated
 */

import { afterEach, describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { PageHeader } from "./PageHeader";
import { FocusModeRoot } from "./FocusMode/FocusModeRoot";
import { getFocusMode, setFocusMode } from "../../hooks/useFocusMode";

vi.mock("react-i18next", () => {
  const t = (_key: string, fallback?: string): string => fallback ?? _key;
  return { useTranslation: () => ({ t }) };
});

afterEach(() => {
  // The focus-mode store is module-level on purpose (memory-only); reset it so
  // one test cannot leak its state into the next.
  setFocusMode(false);
});

describe("PageHeader (#718)", () => {
  it("renders exactly one h1 at the standard --font-size-3xl token", () => {
    render(<PageHeader title="Requirements" />);
    const headings = screen.getAllByRole("heading", { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent("Requirements");
    // getComputedStyle does not resolve a var() (empty since jsdom 31), so the
    // exact token is asserted on the inline style instead.
    expect(headings[0].style.getPropertyValue("font-size")).toBe("var(--font-size-3xl)");
    // Issue #2216: the shell hides this root in focus mode by region marker.
    expect(screen.getByTestId("page-header")).toHaveAttribute("data-region", "page-header");
  });

  it("renders no actions row on a compact header when no action is given (#718 regression)", () => {
    render(<PageHeader title="Audit" summary="No findings" density="compact" />);
    // The header must contain nothing besides the title/summary block on the
    // in-panel density: an empty second flex child used to survive in the DOM
    // and could wrap onto its own line, adding ~8px of dead height in narrow
    // layouts.
    const header = screen.getByTestId("page-header");
    expect(header.children).toHaveLength(1);
  });

  it("renders the actions row when a primary action is given", () => {
    render(
      <PageHeader
        title="Requirements"
        primaryAction={{ label: "New requirement", onClick: () => {} }}
      />
    );
    const header = screen.getByTestId("page-header");
    expect(header.children).toHaveLength(2);
    expect(screen.getByTestId("page-header-primary-action")).toHaveTextContent("New requirement");
  });
});

describe("PageHeader focus-mode entry (#2348)", () => {
  it("is visible and reachable on a page header without any other overflow action", () => {
    setFocusMode(false);
    render(<PageHeader title="Requirements" />);

    // The actions row exists only because of the toggle: no primary action,
    // no secondary action, no overflow menu on this header.
    expect(screen.queryByTestId("page-header-overflow-trigger")).not.toBeInTheDocument();
    const toggle = screen.getByTestId("page-header-focus-mode");
    expect(toggle).toBeVisible();
    expect(toggle.tagName).toBe("BUTTON");
    expect(toggle).toHaveClass("btn-icon");
  });

  it("names the shortcut in its accessible name and tooltip", () => {
    setFocusMode(false);
    render(<PageHeader title="Requirements" />);
    const toggle = screen.getByTestId("page-header-focus-mode");

    // The i18n test double returns the key; the real de/en values are
    // "Fokusmodus (F)" / "Focus mode (F)".
    expect(toggle).toHaveAccessibleName("focusMode.enter");
    expect(toggle).toHaveAttribute("title", "focusMode.enter");
    expect(toggle).toHaveAttribute("aria-keyshortcuts", "F");
  });

  it("toggles focus mode on click and exits via Escape", () => {
    setFocusMode(false);
    // FocusModeRoot owns the document-level Escape contract; PageHeader owns
    // the pointer entry. Together they must round-trip.
    render(
      <>
        <FocusModeRoot />
        <PageHeader title="Requirements" />
      </>
    );
    const toggle = screen.getByTestId("page-header-focus-mode");

    fireEvent.click(toggle);
    expect(getFocusMode()).toBe(true);
    expect(toggle).toHaveAccessibleName("focusMode.exit");
    expect(toggle).toHaveAttribute("aria-keyshortcuts", "Escape");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(getFocusMode()).toBe(false);
    expect(toggle).toHaveAccessibleName("focusMode.enter");
  });

  it("never persists focus mode to localStorage or sessionStorage", () => {
    setFocusMode(false);
    localStorage.clear();
    sessionStorage.clear();
    render(<PageHeader title="Requirements" />);

    fireEvent.click(screen.getByTestId("page-header-focus-mode"));
    expect(getFocusMode()).toBe(true);

    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("stays out of compact in-panel headers", () => {
    render(<PageHeader title="Panel" density="compact" />);
    expect(screen.queryByTestId("page-header-focus-mode")).not.toBeInTheDocument();
  });

  it("does not duplicate the toggle inside an existing overflow menu", () => {
    render(
      <PageHeader title="Requirements" overflowActions={[{ label: "Export", onClick: () => {} }]} />
    );
    fireEvent.click(screen.getByTestId("page-header-overflow-trigger"));
    const menu = screen.getByTestId("page-header-overflow-menu");
    expect(within(menu).getByText("Export")).toBeInTheDocument();
    expect(within(menu).queryByTestId("page-header-focus-mode")).not.toBeInTheDocument();
  });
});
