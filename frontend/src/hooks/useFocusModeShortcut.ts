/**
 * Issue #2216 — the focus-mode keyboard contract and focus hand-off.
 *
 * Split out of the visual component so the rules are testable without a
 * browser:
 *
 *   - `F` (no Ctrl/Cmd/Alt) toggles focus mode, but never while the user is
 *     typing in an input/textarea/select/contenteditable and never while a
 *     MODAL dialog is open (the issue's "no shortcut theft" rule). Blocking
 *     the modifiers keeps the browser's own `Ctrl/Cmd+F` find intact.
 *   - `Escape` leaves focus mode when it is on, unless a modal dialog is open
 *     (then Escape belongs to that dialog).
 *   - Entering moves focus to `<main>` only when it currently sits inside the
 *     chrome that is about to disappear. A focus in the content is untouched,
 *     so reading position and scroll position survive.
 *   - Leaving moves focus to `<main>` only when the disappearing exit chip
 *     owned it; otherwise focus stays where the user left it.
 *
 * The actual hiding is CSS (`AppShell.module.css`), which removes the hidden
 * regions from the tab order and the accessibility tree without unmounting the
 * footer — `useDerivationChain` never refetches.
 */

import { useEffect } from "react";

import { FOCUS_MODE_SHORTCUT, getFocusMode, setFocusMode } from "./useFocusMode";

/** Elements whose keydown must keep its native meaning (typing). */
const EDITABLE_SELECTOR = ["input", "textarea", "select"].join(",");

/** A modal dialog owns Escape and every bare key while it is open. */
const MODAL_SELECTOR = '[role="dialog"][aria-modal="true"]';

/** The chrome regions focus mode hides (see `PageHeader` / `TraceSpineFooter`). */
const HIDDEN_REGION_SELECTOR = '[data-region="page-header"], [data-region="page-footer"]';

/** `data-testid` of the floating exit affordance. */
export const FOCUS_MODE_EXIT_TESTID = "focus-mode-exit";

function isModalOpen(): boolean {
  return typeof document !== "undefined" && document.querySelector(MODAL_SELECTOR) !== null;
}

/** True when the element is a text-entry target or inside an open modal. */
export function isFocusModeShortcutBlocked(target: EventTarget | null): boolean {
  if (typeof document === "undefined") return true;
  if (!(target instanceof Element)) return isModalOpen();
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  if (target.closest(EDITABLE_SELECTOR)) return true;
  if (target.closest(MODAL_SELECTOR)) return true;
  return isModalOpen();
}

/** True for the bare `F` chord (modifiers excluded so browser find survives). */
export function isFocusModeToggleEvent(event: KeyboardEvent): boolean {
  return (
    (event.key === FOCUS_MODE_SHORTCUT ||
      event.key === FOCUS_MODE_SHORTCUT.toUpperCase() ||
      // Physical key, so a non-Latin layout still matches.
      event.code === "KeyF") &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    // Shift+F is not the bare chord either; without this it would toggle
    // because `event.key` is the uppercase "F" the check above accepts.
    !event.shiftKey
  );
}

/** Focus the shell's main landmark; it carries `tabIndex={-1}` for exactly this. */
export function focusMainContent(): void {
  if (typeof document === "undefined") return;
  const main = document.getElementById("main-content");
  if (main instanceof HTMLElement) {
    main.focus();
    return;
  }
  if (document.body instanceof HTMLElement) document.body.focus();
}

function activeElement(): HTMLElement | null {
  if (typeof document === "undefined") return null;
  const active = document.activeElement;
  return active instanceof HTMLElement ? active : null;
}

/** Enter focus mode, handing focus to `<main>` if the chrome currently owns it. */
export function enterFocusMode(): void {
  const active = activeElement();
  if (active?.closest(HIDDEN_REGION_SELECTOR)) focusMainContent();
  setFocusMode(true);
}

/** Leave focus mode, rescuing focus from the disappearing exit chip. */
export function exitFocusMode(): void {
  const active = activeElement();
  if (active?.closest(`[data-testid="${FOCUS_MODE_EXIT_TESTID}"]`)) {
    focusMainContent();
  }
  setFocusMode(false);
}

/** Toggle with the same focus hand-off on both edges. */
export function toggleFocusModeWithFocus(): void {
  if (getFocusMode()) exitFocusMode();
  else enterFocusMode();
}

/**
 * Document-level `F` / `Escape` wiring. Mounted ONCE by `<FocusModeRoot>`;
 * having a second instance would toggle twice per keypress.
 */
export function useFocusModeShortcut(): void {
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent): void {
      if (event.defaultPrevented || event.isComposing) return;

      if (event.key === "Escape") {
        if (!getFocusMode() || isModalOpen()) return;
        exitFocusMode();
        return;
      }

      if (!isFocusModeToggleEvent(event) || event.repeat) return;
      if (isFocusModeShortcutBlocked(event.target)) return;

      // Swallow the key: a bare `F` must not land in a page's type-ahead or
      // trigger a browser quick-find while it is acting as the shortcut.
      event.preventDefault();
      toggleFocusModeWithFocus();
    }

    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, []);
}
