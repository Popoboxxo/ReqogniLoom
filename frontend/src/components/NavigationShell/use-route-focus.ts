/**
 * A11Y-07 (2026-12-04 audit): SPA route-change announcement + focus hand-over.
 *
 * Extracted from `AppShell` because the rule it encodes is the whole point and
 * deserves its own test: a route change announces the new page and moves focus
 * into `<main>`, **unless the user's focus is already inside `<main>`**.
 *
 * Why the guard is not cosmetic (regression: e2e/tests/tree-reorder.spec.ts):
 * the requirement tree selects a row by navigating to `/requirements/:id`,
 * i.e. the *same* view with a detail id. Unconditionally calling
 * `main.focus()` then takes keyboard focus away from the `<li role="treeitem">`
 * the user just activated: the row keeps `tabindex="0"` and `aria-selected`,
 * but `document.activeElement` is `<main>`, so the keydown of the very next
 * shortcut (Alt+ArrowUp/Down to reorder a sibling, WCAG 2.1.1 / 2.5.7) never
 * reaches the tree's delegated handler on the `<ul role="tree">`. Worse, the
 * hand-over is asynchronous (it runs in a passive effect after the click
 * handler's `navigate()`), so it can land *after* the row was focused and after
 * the test already observed it — a race, not a deterministic failure.
 *
 * The hand-over is only meant for the case it was written for: the user
 * activated something *outside* the content area (a sidebar link, the route
 * history) and the next Tab should land in the new view instead of the
 * navigation. Focus inside `<main>` means exactly that: the request came from
 * the content, so the content keeps the focus.
 */
import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";

/**
 * Announce `pageTitle` and move focus into `mainRef`'s element on a pathname
 * change (never on the first mount).
 *
 * @param mainRef   the shell's `<main tabIndex={-1}>` landmark
 * @param pathname  `location.pathname` of the current route
 * @param pageTitle resolved, translated page title to announce
 * @returns the text for the polite live region (empty until the first change)
 */
export function useRouteFocus(
  mainRef: RefObject<HTMLElement | null>,
  pathname: string,
  pageTitle: string,
): string {
  const [announcement, setAnnouncement] = useState("");
  const previousPathRef = useRef(pathname);

  useEffect(() => {
    if (previousPathRef.current === pathname) return;
    previousPathRef.current = pathname;
    setAnnouncement(pageTitle);
    const main = mainRef.current;
    if (!main) return;
    const active = document.activeElement;
    // Focus already in the content area: the navigation was triggered from
    // inside it (row selection, in-view link). Leave focus where the user is.
    if (active !== null && main.contains(active)) return;
    main.focus();
  }, [mainRef, pathname, pageTitle]);

  return announcement;
}
