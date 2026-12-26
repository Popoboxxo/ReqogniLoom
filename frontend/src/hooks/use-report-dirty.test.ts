import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useReportDirty } from "./use-report-dirty";

describe("useReportDirty", () => {
  it("reports the current dirty value", () => {
    const onChange = vi.fn();
    renderHook(({ dirty }) => useReportDirty(dirty, onChange), {
      initialProps: { dirty: true },
    });
    expect(onChange).toHaveBeenLastCalledWith(true);
  });

  it("M-161: clears the host flag on unmount", () => {
    const onChange = vi.fn();
    const { unmount } = renderHook(() => useReportDirty(true, onChange));
    expect(onChange).toHaveBeenLastCalledWith(true);
    unmount();
    expect(onChange).toHaveBeenLastCalledWith(false);
  });
});
