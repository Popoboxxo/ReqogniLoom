/**
 * Issue #2234 — unsaved-changes guard for the settings surfaces.
 *
 * `/settings` (and `/system-settings`) mix autosaving controls with explicit
 * "Save" buttons. Leaving a page with a staged draft used to drop it without
 * any warning. `SystemSettings` already confirmed a *tab* switch; this hook
 * adds the two remaining exit paths:
 *
 *   1. tab close / reload  → the browser's native `beforeunload` prompt,
 *      registered only while dirty so clean flows stay untouched;
 *   2. in-app navigation   → a capture-phase click listener on internal
 *      `<a href>` links. The click is prevented and the host renders its own
 *      <ConfirmDialog>; confirming calls `confirmNavigation()` which runs the
 *      real `navigate()`.
 *
 * Why not React Router's `useBlocker`? It calls `useDataRouterContext` and
 * throws unless the tree is mounted under a data router; `App.tsx` mounts a
 * plain `<BrowserRouter>` (see the same note in
 * `DiagramGraphEditor/useGraphAutosave.ts`). Converting the whole app to
 * `createBrowserRouter` is far outside this fix. The click interception covers
 * every in-app link (sidebar, header, in-page links); a programmatic
 * navigation in the host page must go through `guardedNavigate`.
 *
 * Known limit: the browser's Back/Forward buttons cannot be intercepted with a
 * plain BrowserRouter. `beforeunload` still covers reload/tab-close, and the
 * tab-switch guard covers the other loss path.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

export interface UnsavedChangesGuard {
  /** Same-origin path a guarded click/navigation wants to reach, or null. */
  pendingNavigation: string | null;
  /** Run the pending navigation (host renders a ConfirmDialog around this). */
  confirmNavigation: () => void;
  /** Drop the pending navigation and stay on the page. */
  cancelNavigation: () => void;
  /** Route programmatic navigation through the same dirty check. */
  guardedNavigate: (to: string) => void;
}

/** Click targets that must never be treated as an app navigation. */
function shouldSkipAnchor(anchor: HTMLAnchorElement): boolean {
  if (anchor.hasAttribute("download")) return true;
  if (anchor.dataset.unsavedGuard === "ignore") return true;
  if (anchor.target && anchor.target !== "_self") return true;
  return false;
}

export function useUnsavedChangesGuard(isDirty: boolean): UnsavedChangesGuard {
  const navigate = useNavigate();
  const [pendingNavigation, setPendingNavigation] = useState<string | null>(null);
  // The listener is registered once; a ref keeps the current dirty flag
  // readable without re-binding on every keystroke.
  const dirtyRef = useRef(isDirty);
  dirtyRef.current = isDirty;

  useEffect(() => {
    if (!isDirty) return undefined;

    function handleBeforeUnload(event: BeforeUnloadEvent): void {
      event.preventDefault();
      // Legacy browsers key off `returnValue`; every current browser renders
      // its own copy and ignores the string.
      event.returnValue = "";
    }

    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  useEffect(() => {
    function handleClick(event: MouseEvent): void {
      if (!dirtyRef.current || event.defaultPrevented) return;
      // Only a plain left click navigates in place.
      if (event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

      const target = event.target;
      if (!(target instanceof Element)) return;
      const anchor = target.closest("a[href]");
      if (!(anchor instanceof HTMLAnchorElement)) return;
      if (shouldSkipAnchor(anchor)) return;

      let url: URL;
      try {
        url = new URL(anchor.href, window.location.href);
      } catch {
        return;
      }
      if (url.origin !== window.location.origin) return;
      // A same-page anchor is not an exit — let the browser handle it.
      if (
        url.pathname === window.location.pathname &&
        url.search === window.location.search
      ) {
        return;
      }

      event.preventDefault();
      event.stopPropagation();
      setPendingNavigation(`${url.pathname}${url.search}${url.hash}`);
    }

    document.addEventListener("click", handleClick, true);
    return () => document.removeEventListener("click", handleClick, true);
  }, []);

  const confirmNavigation = useCallback((): void => {
    if (pendingNavigation === null) return;
    const destination = pendingNavigation;
    setPendingNavigation(null);
    navigate(destination);
  }, [navigate, pendingNavigation]);

  const cancelNavigation = useCallback((): void => {
    setPendingNavigation(null);
  }, []);

  const guardedNavigate = useCallback(
    (to: string): void => {
      if (dirtyRef.current) {
        setPendingNavigation(to);
        return;
      }
      navigate(to);
    },
    [navigate],
  );

  return {
    pendingNavigation,
    confirmNavigation,
    cancelNavigation,
    guardedNavigate,
  };
}
