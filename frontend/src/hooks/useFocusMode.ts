/**
 * Issue #2216 — focus mode (temporarily hide page header and trace footer).
 *
 * The state is deliberately **memory-only**: there is no localStorage key, no
 * server field and no cookie. That is the whole point of the feature — it is a
 * temporary reading aid, not a preference:
 *
 *   - a full reload starts with focus mode OFF (requirement 5),
 *   - in-app navigation keeps it ON (one module-level store, like
 *     `useTraceFooterVisible`, survives route mounts),
 *   - the user's persisted "show trace footer" preference is a DIFFERENT
 *     store (`useTraceFooterVisible`) and is never touched here.
 *
 * `useSyncExternalStore` gives every consumer (the shell root, the sidebar
 * toggle, the floating exit chip) one consistent snapshot mid-render.
 */

import { useCallback, useSyncExternalStore } from "react";

/** Bare key that toggles focus mode outside editable fields and dialogs. */
export const FOCUS_MODE_SHORTCUT = "f";

/** WAI-ARIA `aria-keyshortcuts` value for the toggle (WAI-ARIA 1.2). */
export const FOCUS_MODE_SHORTCUT_ARIA = "F";

/** WAI-ARIA `aria-keyshortcuts` value for leaving focus mode. */
export const FOCUS_MODE_EXIT_SHORTCUT_ARIA = "Escape";

let focusMode = false;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): boolean {
  return focusMode;
}

function getServerSnapshot(): boolean {
  return false;
}

/** Current value, readable outside React (keyboard handler, tests). */
export function getFocusMode(): boolean {
  return focusMode;
}

/**
 * Imperative setter. Idempotent: a no-op value does not notify, so a repeated
 * `Escape` cannot produce a second stale announcement.
 */
export function setFocusMode(next: boolean): void {
  if (focusMode === next) return;
  focusMode = next;
  notify();
}

/** Flip the current value (read at call time, never from a stale render). */
export function toggleFocusMode(): void {
  setFocusMode(!focusMode);
}

export interface FocusModeControls {
  focusMode: boolean;
  enter: () => void;
  exit: () => void;
  toggle: () => void;
}

/**
 * `{ focusMode, enter, exit, toggle }` with stable callbacks, so consumers can
 * safely put them in effect dependency lists.
 */
export function useFocusMode(): FocusModeControls {
  const focusModeActive = useSyncExternalStore(
    subscribe,
    getSnapshot,
    getServerSnapshot,
  );

  const enter = useCallback(() => setFocusMode(true), []);
  const exit = useCallback(() => setFocusMode(false), []);
  const toggle = useCallback(() => toggleFocusMode(), []);

  return { focusMode: focusModeActive, enter, exit, toggle };
}
