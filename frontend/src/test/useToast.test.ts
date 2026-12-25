import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useToast } from "../components/shared/Toast/useToast";

/**
 * A11Y-10: the toast must be pausable while hovered/focused (WCAG 2.2.1) and
 * still dismiss on its own afterwards. These are timer semantics, so this is
 * the one place that exercises them without a component.
 */
describe("useToast pause/resume (A11Y-10)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the remaining time across a pause and resumes it", () => {
    const { result } = renderHook(() => useToast(1000));

    act(() => result.current.show("saved"));
    act(() => {
      vi.advanceTimersByTime(400);
    });

    act(() => result.current.pause());
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(result.current.message).toBe("saved");

    act(() => result.current.resume());
    act(() => {
      vi.advanceTimersByTime(599);
    });
    expect(result.current.message).toBe("saved");
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.message).toBeNull();
  });

  it("M-142: reference-counts overlapping pauses until every pause resumed", () => {
    const { result } = renderHook(() => useToast(1000));

    act(() => result.current.show("saved"));
    act(() => {
      vi.advanceTimersByTime(400);
    });

    act(() => result.current.pause());
    act(() => result.current.pause());
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    // One resume (e.g. mouse leave while focus remains) must keep it paused.
    act(() => result.current.resume());
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(result.current.message).toBe("saved");

    act(() => result.current.resume());
    act(() => {
      vi.advanceTimersByTime(599);
    });
    expect(result.current.message).toBe("saved");
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.message).toBeNull();
  });

  it("clear hides immediately and cancels the pending timer", () => {
    const { result } = renderHook(() => useToast(1000));

    act(() => result.current.show("saved"));
    act(() => result.current.clear());
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    expect(result.current.message).toBeNull();
  });
});
