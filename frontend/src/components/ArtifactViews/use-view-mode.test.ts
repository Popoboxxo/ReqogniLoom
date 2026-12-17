/**
 * useViewMode preference write (H-37, issue #2518).
 *
 * Every artifact page's view mode lives in ONE user preference list
 * (`ui.view_mode.by_item_type`), and the PATCH replaces that whole list. The
 * hook therefore has to merge into the freshest server copy at write time: the
 * snapshot a render closed over can be empty (the preference read has not
 * answered yet) or stale (another page or tab wrote in between), and merging
 * into either one silently deletes the other item types' modes.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  preferenceValuesApi,
  type PreferenceEffective,
  type PreferenceLevel,
} from "../../api/preference-values";
import { PREFERENCE_KEYS } from "../../constants/preferenceKeys";
import { getViewModesForItemType } from "./registry";
import { parseViewModeAssignments } from "./storage";
import { useViewMode } from "./use-view-mode";

vi.mock("../../api/preference-values");

const KEY = PREFERENCE_KEYS.viewModeByItemType;

function effective(assignments: string[]): PreferenceEffective {
  return {
    workspace_id: "ws-1",
    values: { [KEY]: { value: assignments, source: "user" } },
  };
}

function level(assignments: string[]): PreferenceLevel {
  return { scope: "user", workspace_id: null, values: { [KEY]: assignments } };
}

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(
      QueryClientProvider,
      { client },
      createElement(MemoryRouter, { initialEntries: ["/requirements"] }, children)
    );
}

function renderUseViewMode() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return renderHook(
    () =>
      useViewMode({
        itemType: "Requirement",
        workspaceId: "ws-1",
        modes: getViewModesForItemType("Requirement"),
      }),
    { wrapper: wrapperFor(client) }
  );
}

describe("useViewMode preference write (H-37)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    vi.mocked(preferenceValuesApi.patchLevel).mockResolvedValue(level([]));
  });

  it("merges into the freshest server list instead of the stale snapshot", async () => {
    // This render's snapshot is stale: another page has since stored Risk's
    // mode on the server. The snapshot only carries Requirement's entry.
    vi.mocked(preferenceValuesApi.effective).mockResolvedValue(
      effective(["Requirement@ws-1=grid"])
    );
    vi.mocked(preferenceValuesApi.getLevel).mockResolvedValue(
      level(["Requirement@ws-1=grid", "Risk@ws-1=grid"])
    );

    const { result } = renderUseViewMode();
    // The snapshot really arrived before we write (the hook adopted its mode).
    await waitFor(() => expect(result.current.activeModeId).toBe("grid"));

    act(() => result.current.selectMode("explorer"));

    await waitFor(() => expect(preferenceValuesApi.patchLevel).toHaveBeenCalledTimes(1));
    const [, values] = vi.mocked(preferenceValuesApi.patchLevel).mock.calls[0]!;
    const assignments = parseViewModeAssignments(values[KEY]);
    expect(assignments.get("Requirement@ws-1")).toBe("explorer");
    expect(assignments.get("Risk@ws-1")).toBe("grid");
  });

  it("does not overwrite the stored list while the preference read is pending", async () => {
    // First paint: the effective read has not answered, so the hook's snapshot
    // is the empty fallback.
    vi.mocked(preferenceValuesApi.effective).mockReturnValue(
      new Promise<PreferenceEffective>(() => undefined)
    );
    vi.mocked(preferenceValuesApi.getLevel).mockResolvedValue(level(["Risk@ws-1=grid"]));

    const { result } = renderUseViewMode();

    act(() => result.current.selectMode("grid"));

    await waitFor(() => expect(preferenceValuesApi.patchLevel).toHaveBeenCalledTimes(1));
    const [, values] = vi.mocked(preferenceValuesApi.patchLevel).mock.calls[0]!;
    const assignments = parseViewModeAssignments(values[KEY]);
    expect(assignments.get("Requirement@ws-1")).toBe("grid");
    expect(assignments.get("Risk@ws-1")).toBe("grid");
  });

  it("leaves the stored list untouched when the fresh read fails", async () => {
    vi.mocked(preferenceValuesApi.effective).mockResolvedValue(
      effective(["Requirement@ws-1=grid"])
    );
    vi.mocked(preferenceValuesApi.getLevel).mockRejectedValue(new Error("offline"));

    const { result } = renderUseViewMode();
    await waitFor(() => expect(result.current.activeModeId).toBe("grid"));

    act(() => result.current.selectMode("explorer"));
    // Flush the rejected read's microtasks before asserting "no write".
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(preferenceValuesApi.patchLevel).not.toHaveBeenCalled();
  });
});
