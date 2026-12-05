/**
 * Issue #2216 — focus-mode state machine.
 *
 * Pins the two contracts that matter beyond "toggles a boolean":
 *
 *   1. focus mode is TEMPORARY: it lives only in module memory and never
 *      writes localStorage, so a reload starts with it off;
 *   2. it is ORTHOGONAL to the persisted trace-footer preference: entering and
 *      leaving never mutates `useTraceFooterVisible`, and leaving restores
 *      exactly the prior footer state (shown or hidden).
 */

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getFocusMode,
  setFocusMode,
  toggleFocusMode,
  useFocusMode,
} from "./useFocusMode";
import {
  getTraceFooterVisible,
  setTraceFooterVisible,
  TRACE_FOOTER_VISIBLE_DEFAULT,
  useTraceFooterVisible,
} from "./useTraceFooterVisible";

beforeEach(() => {
  // Both stores are module singletons; reset them between tests.
  setFocusMode(false);
  setTraceFooterVisible(TRACE_FOOTER_VISIBLE_DEFAULT);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useFocusMode", () => {
  it("starts off", () => {
    const { result } = renderHook(() => useFocusMode());
    expect(result.current.focusMode).toBe(false);
    expect(getFocusMode()).toBe(false);
  });

  it("toggles on and back off", () => {
    const { result } = renderHook(() => useFocusMode());

    act(() => {
      result.current.toggle();
    });
    expect(result.current.focusMode).toBe(true);
    expect(getFocusMode()).toBe(true);

    act(() => {
      result.current.toggle();
    });
    expect(result.current.focusMode).toBe(false);
    expect(getFocusMode()).toBe(false);
  });

  it("shares one snapshot between every mounted consumer", () => {
    const first = renderHook(() => useFocusMode());
    const second = renderHook(() => useFocusMode());

    act(() => {
      first.result.current.enter();
    });

    expect(first.result.current.focusMode).toBe(true);
    expect(second.result.current.focusMode).toBe(true);
  });

  it("keeps a hidden trace footer hidden across enter → exit", () => {
    setTraceFooterVisible(false);
    const focus = renderHook(() => useFocusMode());
    const footer = renderHook(() => useTraceFooterVisible());

    act(() => focus.result.current.toggle());
    expect(focus.result.current.focusMode).toBe(true);
    // Entering must not reveal the footer as a side effect.
    expect(footer.result.current[0]).toBe(false);

    act(() => focus.result.current.exit());
    expect(focus.result.current.focusMode).toBe(false);
    // Exiting restores exactly the prior state: still hidden.
    expect(footer.result.current[0]).toBe(false);
    expect(getTraceFooterVisible()).toBe(false);
  });

  it("leaves a visible trace footer visible across enter → exit", () => {
    setTraceFooterVisible(true);
    const focus = renderHook(() => useFocusMode());
    const footer = renderHook(() => useTraceFooterVisible());

    act(() => focus.result.current.enter());
    expect(focus.result.current.focusMode).toBe(true);
    expect(footer.result.current[0]).toBe(true);

    act(() => focus.result.current.exit());
    expect(focus.result.current.focusMode).toBe(false);
    expect(footer.result.current[0]).toBe(true);
  });

  it("never writes to localStorage (temporary by definition)", () => {
    const setItem = vi.spyOn(window.localStorage, "setItem");

    act(() => {
      toggleFocusMode();
      toggleFocusMode();
      setFocusMode(true);
      setFocusMode(false);
    });

    expect(setItem).not.toHaveBeenCalled();
  });

  it("does not notify on a no-op set", () => {
    const renders = vi.fn();
    renderHook(() => {
      renders();
      return useFocusMode();
    });
    const before = renders.mock.calls.length;

    act(() => {
      setFocusMode(false); // already off
    });

    expect(renders.mock.calls.length).toBe(before);
    expect(getFocusMode()).toBe(false);
  });
});
