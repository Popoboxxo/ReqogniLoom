/**
 * P5 Task 5.2 — first-load gate for the allocation-graph card fields.
 *
 * The graph is a direct-linkable route, so it can mount while the caller's
 * workspace id is still the placeholder (isLoadingWorkspace is already
 * false during auth restore — FR-01). The preference-backed load must not fire
 * against the fake id, and must start normally once a real id arrives.
 *
 * M-294: the gate keys on the `workspaceId` argument (the id the load uses),
 * never on the workspace-context id.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PLACEHOLDER_WORKSPACE_ID } from "../../utils/workspaceId";
import { cardFieldsApi, type CardFieldConfigMap } from "./cardFields";
import { useCardFields } from "./useCardFields";

const PLACEHOLDER_ID = PLACEHOLDER_WORKSPACE_ID;
const REAL_ID = "ws-real";

vi.mock("./cardFields", () => ({
  cardFieldsApi: { load: vi.fn() },
  defaultCardFieldConfigMap: () => ({}),
}));

describe("useCardFields — workspace identity gate", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(cardFieldsApi.load).mockResolvedValue({} as CardFieldConfigMap);
  });

  it("does not load against the placeholder", async () => {
    renderHook(() => useCardFields(PLACEHOLDER_ID));

    await act(async () => {});
    expect(cardFieldsApi.load).not.toHaveBeenCalled();
  });

  it("loads with the real id as soon as the caller passes it", async () => {
    const { rerender } = renderHook(({ id }: { id: string }) => useCardFields(id), {
      initialProps: { id: PLACEHOLDER_ID },
    });

    await act(async () => {});
    expect(cardFieldsApi.load).not.toHaveBeenCalled();

    rerender({ id: REAL_ID });

    await waitFor(() => expect(cardFieldsApi.load).toHaveBeenCalledWith(REAL_ID));
    expect(cardFieldsApi.load).not.toHaveBeenCalledWith(PLACEHOLDER_ID);
  });

  it("stops loading when the id falls back to the placeholder", async () => {
    const { rerender } = renderHook(({ id }: { id: string }) => useCardFields(id), {
      initialProps: { id: REAL_ID },
    });

    await waitFor(() => expect(cardFieldsApi.load).toHaveBeenCalledWith(REAL_ID));

    vi.mocked(cardFieldsApi.load).mockClear();
    rerender({ id: PLACEHOLDER_ID });

    await act(async () => {});
    expect(cardFieldsApi.load).not.toHaveBeenCalled();
  });
});
