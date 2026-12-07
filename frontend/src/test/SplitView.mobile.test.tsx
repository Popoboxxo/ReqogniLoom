/**
 * Mobile split-view state machine (plan M5, REQ-209).
 *
 * The regression this guards: one boolean used to mean both "mobile" and
 * "which pane", so opening a detail on a phone rendered the desktop
 * two-column layout, and the tabs were hardcoded English. The single concept
 * contract (list/detail/spine) owns the one back step; the state machine now
 * lives in the extracted `useSplitViewMobileState` hook.
 *
 * PR #1888 adds the mobile entry rule: a phone starts in the list pane by
 * default, so routes that do not select an artifact still show their rows at
 * mount. Issue #2101 refines it: when the ROUTE selects an artifact
 * (`detailKey`, e.g. a `/requirements/<id>` deep link), the detail pane opens
 * instead — while `goBack` keeps the list even though the key is unchanged.
 *
 * The former legacy-contract cases (`leftPanel` / `rightPanel` /
 * `responsiveMode`) were removed in UI-001 / S3.2 WP-1 together with the
 * legacy render path.
 */
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SplitView } from "../components/SplitView/SplitView";
import { useSplitViewMobileState } from "../components/SplitView/useSplitViewMobileState";

// A tiny realistic dictionary: the production `fallbackLng` is `en`, so the
// German label must come from the key, not from a hardcoded t() fallback.
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => {
      const labels: Record<string, string> = {
        "splitView.back": "Zurück zur Liste",
      };
      return labels[key] ?? fallback ?? key;
    },
  }),
}));

const conceptList = (
  <div role="treeitem" aria-selected={false} data-testid="concept-row">
    Zeile
  </div>
);

describe("SplitView mobile — concept contract", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "matchMedia",
      vi.fn(() => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
    );
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 390 });
  });

  it("starts in the list pane with a detail provided, and offers a back step after a row click", () => {
    render(
      <SplitView list={conceptList} detail={<div data-testid="concept-detail">Detail</div>} />
    );
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");
    expect(screen.queryByTestId("splitview-back")).toBeNull();

    fireEvent.click(screen.getByTestId("concept-row"));
    expect(screen.getByTestId("splitview-back")).toBeTruthy();
    expect(screen.getByTestId("splitview-list").style.display).toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");

    fireEvent.click(screen.getByTestId("splitview-back"));
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");
    expect(screen.queryByTestId("splitview-back")).toBeNull();
  });

  it("reopens the detail when a row is clicked after going back", () => {
    render(
      <SplitView list={conceptList} detail={<div data-testid="concept-detail">Detail</div>} />
    );
    fireEvent.click(screen.getByTestId("concept-row"));
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");
    fireEvent.click(screen.getByTestId("splitview-back"));
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");
    fireEvent.click(screen.getByTestId("concept-row"));
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-back")).toBeTruthy();
  });

  it("never opens the detail from a toolbar/view-toggle control", () => {
    render(
      <SplitView
        list={
          <>
            <button type="button" aria-pressed={false} data-testid="fake-toggle">
              List
            </button>
            {conceptList}
          </>
        }
        detail={<div data-testid="concept-detail">Detail</div>}
      />
    );
    fireEvent.click(screen.getByTestId("fake-toggle"));
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    fireEvent.click(screen.getByTestId("concept-row"));
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");
  });

  it("has no back affordance at desktop width", () => {
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1440,
    });
    render(<SplitView list={conceptList} detail={<div>Detail</div>} />);
    expect(screen.queryByTestId("splitview-back")).toBeNull();
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
  });

  it("uses the translated back label, not a hardcoded English tab", () => {
    render(<SplitView list={conceptList} detail={<div>Detail</div>} />);
    fireEvent.click(screen.getByTestId("concept-row"));
    expect(screen.getByTestId("splitview-back").textContent).toContain("Zurück zur Liste");
  });

  it("keeps the tree-width divider inert in the mobile zone", () => {
    const { container } = render(
      <SplitView list={conceptList} detail={<div data-testid="concept-detail">Detail</div>} />
    );
    expect(screen.queryByTestId("tree-width-separator")).toBeNull();
    expect(container.querySelector('[role="separator"]')).toBeNull();
    expect(screen.getByTestId("splitview-list")).toHaveStyle({ flex: "1 1 100%" });
  });

  it("does not apply treeWidth to the stacked panes", () => {
    render(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        treeWidth={520}
        moduleType="requirements"
      />
    );
    const list = screen.getByTestId("splitview-list");
    expect(list.style.flex).toBe("1 1 100%");
    expect(list.style.minWidth).toBe("");
    expect(screen.queryByTestId("tree-width-separator")).toBeNull();
  });

  it("keeps the list pane (and its scroll position) mounted across back", () => {
    render(
      <SplitView list={conceptList} detail={<div data-testid="concept-detail">Detail</div>} />
    );
    const list = screen.getByTestId("splitview-list");
    list.scrollTop = 123;

    fireEvent.click(screen.getByTestId("concept-row"));
    fireEvent.click(screen.getByTestId("splitview-back"));

    expect(screen.getByTestId("splitview-list")).toBe(list);
    expect(list.scrollTop).toBe(123);
  });

  // Issue #2101: a direct deep link (`/requirements/<id>`) must land on the
  // detail pane, not the list. `detailKey` is the route identity — the same
  // `mobilePane` machine owns the open step, only its entry value changes.
  it("opens the detail pane for a route-selected artifact at mobile width", () => {
    render(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        detailKey="req-deep-link"
      />
    );

    expect(screen.getByTestId("splitview-list").style.display).toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-back")).toBeTruthy();
    // Focus follows the visible pane: the single back control is focused.
    expect(document.activeElement?.getAttribute("data-testid")).toBe("splitview-back");
  });

  it("does not reopen the detail after back while the route key is unchanged", () => {
    const { rerender } = render(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        detailKey="req-deep-link"
      />
    );

    fireEvent.click(screen.getByTestId("splitview-back"));
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");

    // A parent re-render supplies a new inline detail identity with the same
    // selection: the back step must survive it.
    rerender(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail v2</div>}
        detailKey="req-deep-link"
      />
    );
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");
  });

  it("follows a route key change back to the list and to another artifact", () => {
    const { rerender } = render(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        detailKey="req-1"
      />
    );
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");

    // Browser back / navigation to the index route: the key drops to null.
    rerender(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        detailKey={null}
      />
    );
    expect(screen.getByTestId("splitview-list").style.display).not.toBe("none");
    expect(screen.getByTestId("splitview-detail").style.display).toBe("none");

    // A new route selection opens the detail again.
    rerender(
      <SplitView
        list={conceptList}
        detail={<div data-testid="concept-detail">Detail</div>}
        detailKey="req-2"
      />
    );
    expect(screen.getByTestId("splitview-detail").style.display).not.toBe("none");
  });
});

describe("useSplitViewMobileState — extracted state machine", () => {
  beforeEach(() => {
    Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 390 });
  });

  it("reports the mobile zone and only flips the pane on a genuine row action", () => {
    const detail = <div>Detail</div>;
    const { result } = renderHook(() => useSplitViewMobileState(detail));

    expect(result.current.zone).toBe("mobile");
    expect(result.current.mobilePane).toBe("list");
    expect(result.current.isMobileReplace).toBe(false);

    act(() => result.current.goBack());
    expect(result.current.mobilePane).toBe("list");
  });

  it("follows a resize into the desktop zone", () => {
    const { result } = renderHook(() => useSplitViewMobileState(null));
    expect(result.current.zone).toBe("mobile");

    act(() => {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        writable: true,
        value: 1440,
      });
      window.dispatchEvent(new Event("resize"));
    });
    expect(result.current.zone).toBe("desktop");
  });

  it("starts on the detail for a route-selected artifact and stays on the list after back", () => {
    const detail = <div>Detail</div>;
    const { result, rerender } = renderHook(
      ({ detailKey }: { detailKey: string | null }) =>
        useSplitViewMobileState(detail, { detailKey }),
      { initialProps: { detailKey: "req-1" } }
    );

    expect(result.current.mobilePane).toBe("detail");
    expect(result.current.isMobileReplace).toBe(true);

    act(() => result.current.goBack());
    expect(result.current.mobilePane).toBe("list");

    // Same key on the next render (a new detail identity) must not reopen it.
    rerender({ detailKey: "req-1" });
    expect(result.current.mobilePane).toBe("list");

    // A different route selection opens it again.
    rerender({ detailKey: "req-2" });
    expect(result.current.mobilePane).toBe("detail");
  });

  // Issue #2101 follow-up: the route key and the detail node arrive in
  // separate renders (the parent fetches the artifact). A key change while
  // `detail` is still absent must not be swallowed — the pane opens when the
  // node appears.
  it("opens the detail when the route key arrives before the detail node", () => {
    const { result, rerender } = renderHook(
      ({ detailKey, showDetail }: { detailKey: string | null; showDetail: boolean }) =>
        useSplitViewMobileState(showDetail ? <div>Detail</div> : null, {
          detailKey,
        }),
      { initialProps: { detailKey: null as string | null, showDetail: false } }
    );

    expect(result.current.mobilePane).toBe("list");

    // Selection changes, but the parent's detail node is not there yet.
    rerender({ detailKey: "req-1", showDetail: false });
    expect(result.current.mobilePane).toBe("list");
    expect(result.current.isMobileReplace).toBe(false);

    // The node appears on the next render: the deferred open fires.
    rerender({ detailKey: "req-1", showDetail: true });
    expect(result.current.mobilePane).toBe("detail");
    expect(result.current.isMobileReplace).toBe(true);
  });
});
