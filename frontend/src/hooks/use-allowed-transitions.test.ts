/**
 * AUD-049: a failed transitions read must stay distinguishable from a
 * genuinely terminal artifact. The hook therefore exposes the raw error and a
 * loading flag instead of collapsing every rejection into `[]`.
 */
import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/workflow-transitions", () => ({
  workflowTransitionsApi: { getTransitions: vi.fn() },
}));

import { workflowTransitionsApi } from "../api/workflow-transitions";
import { useAllowedTransitions } from "./use-allowed-transitions";

const TRANSITION = {
  target_state: "approved",
  requires_change_reason: false,
  signature_gate: false,
};

describe("useAllowedTransitions", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("exposes the transitions on success", async () => {
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
      current_state: "draft",
      states: ["draft", "approved"],
      allowed_transitions: [TRANSITION],
      proposed_by: null,
    });

    const { result } = renderHook(() => useAllowedTransitions("requirement", "r-1"));

    await waitFor(() => expect(result.current.transitions).toEqual([TRANSITION]));
    expect(result.current.error).toBeNull();
    expect(result.current.isLoading).toBe(false);
  });

  it("surfaces a rejected read instead of reporting 'no transitions'", async () => {
    const forbidden = Object.assign(new Error("Forbidden"), { status: 403 });
    vi.mocked(workflowTransitionsApi.getTransitions).mockRejectedValue(forbidden);

    const { result } = renderHook(() => useAllowedTransitions("requirement", "r-1"));

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.transitions).toEqual([]);
    expect(result.current.error).toBe(forbidden);
  });

  it("M-158: clears the previous artifact's transitions while the next one loads", async () => {
    vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValueOnce({
      current_state: "draft",
      states: ["draft", "approved"],
      allowed_transitions: [TRANSITION],
      proposed_by: null,
    });

    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useAllowedTransitions("requirement", id),
      { initialProps: { id: "r-1" } }
    );
    await waitFor(() => expect(result.current.transitions).toEqual([TRANSITION]));

    let resolveSecond: (value: unknown) => void = () => {};
    vi.mocked(workflowTransitionsApi.getTransitions).mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSecond = resolve;
        }) as never
    );

    rerender({ id: "r-2" });
    await waitFor(() => expect(result.current.isLoading).toBe(true));
    expect(result.current.transitions).toEqual([]);

    resolveSecond({
      current_state: "draft",
      states: ["draft"],
      allowed_transitions: [],
      proposed_by: null,
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
  });

  it("does not call the API and reports no error without an artifact", () => {
    const { result } = renderHook(() => useAllowedTransitions(undefined, null));

    expect(workflowTransitionsApi.getTransitions).not.toHaveBeenCalled();
    expect(result.current).toEqual({ transitions: [], error: null, isLoading: false });
  });
});
