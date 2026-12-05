/**
 * useRouteFocus — A11Y-07 route-change focus hand-over (regression, PR #2207).
 *
 * The shell announces a SPA navigation and moves focus into `<main>`. The bug
 * this file pins: the hand-over ran unconditionally, so selecting a row in a
 * master-detail view — the requirement tree selects by navigating to
 * `/requirements/:id`, i.e. a state change of the *same* view — moved focus
 * from the just-activated `<li role="treeitem">` to `<main>`. The row kept
 * `tabindex="0"`/`aria-selected`, but `document.activeElement` was `<main>`,
 * so the following Alt+ArrowUp/Down (sibling reorder, WCAG 2.1.1 / 2.5.7) was
 * keyed into the landmark instead of reaching the tree's `<ul>` handler.
 * `e2e/tests/tree-reorder.spec.ts` failed 3/3 in shard 3 on exactly that.
 */

import { render, screen, waitFor } from "@testing-library/react";
import { useRef } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { useRouteFocus } from "./use-route-focus";

/**
 * Minimal shell: a control *outside* `<main>` (the sidebar case) and a
 * focusable tree row *inside* it — the two shapes the rule distinguishes.
 * `pathname` stands in for `useLocation().pathname`; re-rendering with a new
 * value is the navigation.
 */
function Harness({ pathname }: { pathname: string }): JSX.Element {
  const mainRef = useRef<HTMLElement>(null);
  const announcement = useRouteFocus(mainRef, pathname, "Requirements");
  return (
    <>
      <a href="/traceability" data-testid="sidebar-link">
        Traceability
      </a>
      <main ref={mainRef} tabIndex={-1} data-testid="main">
        <p aria-live="polite" aria-atomic="true" data-testid="route-announcer">
          {announcement}
        </p>
        <ul role="tree">
          <li role="treeitem" aria-selected="false" tabIndex={0} data-testid="tree-row">
            REQ-1
          </li>
        </ul>
      </main>
    </>
  );
}

function setup(pathname: string) {
  const view = render(
    <MemoryRouter initialEntries={[pathname]}>
      <Harness pathname={pathname} />
    </MemoryRouter>,
  );
  const navigateTo = (target: string): void => {
    view.rerender(
      <MemoryRouter initialEntries={[pathname]}>
        <Harness pathname={target} />
      </MemoryRouter>,
    );
  };
  return { ...view, navigateTo };
}

describe("useRouteFocus", () => {
  it("keeps focus on a tree row when the content itself navigates (regression)", async () => {
    const { navigateTo } = setup("/requirements");
    const row = screen.getByTestId("tree-row");
    row.focus();
    expect(row).toHaveFocus();

    // Selecting a row navigates to the sibling detail route — same view.
    navigateTo("/requirements/abc");

    await waitFor(() => {
      expect(screen.getByTestId("route-announcer")).toHaveTextContent("Requirements");
    });
    expect(row).toHaveFocus();
    expect(screen.getByTestId("main")).not.toHaveFocus();
  });

  it("moves focus into <main> when the navigation came from outside the content", async () => {
    const { navigateTo } = setup("/requirements");
    const sidebarLink = screen.getByTestId("sidebar-link");
    sidebarLink.focus();
    expect(sidebarLink).toHaveFocus();

    navigateTo("/traceability");

    await waitFor(() => expect(screen.getByTestId("main")).toHaveFocus());
  });

  it("does not announce or move focus on the first mount", () => {
    setup("/requirements");

    expect(screen.getByTestId("route-announcer")).toBeEmptyDOMElement();
    expect(screen.getByTestId("main")).not.toHaveFocus();
  });
});
