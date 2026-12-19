/**
 * useTestCaseData — stale-response guards (#2518/H-147).
 *
 * The hook keeps one monotonic request token per data source (list, detail).
 * Only the newest request may write state: a slow answer for the previous
 * selection or workspace used to land last and overwrite the newer one.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";

import { useTestCaseData } from "./useTestCaseData";

vi.mock("../../api/testcases");
vi.mock("../../context/WorkspaceContext");

import * as testcasesModule from "../../api/testcases";
import * as workspaceContext from "../../context/WorkspaceContext";
import type { TestCase } from "../../api/testcases";

const WORKSPACE = { id: "ws-tc-001", name: "Workspace", preset: "standard" };
const TC_A = { id: "tc-a", title: "A" } as unknown as TestCase;
const TC_B = { id: "tc-b", title: "B" } as unknown as TestCase;

describe("useTestCaseData stale-response guards (#2518/H-147)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
      activeWorkspace: WORKSPACE,
      isLoadingWorkspace: false,
    } as never);
    vi.mocked(testcasesModule.testcasesApi.listAll).mockResolvedValue([]);
  });

  it("ignores a slow detail response for a previous selection", async () => {
    let resolveFirst!: (value: TestCase) => void;
    vi.mocked(testcasesModule.testcasesApi.get)
      .mockImplementationOnce(
        () =>
          new Promise<TestCase>((resolve) => {
            resolveFirst = resolve;
          })
      )
      .mockResolvedValueOnce(TC_B);

    const { result, rerender } = renderHook(({ id }: { id: string }) => useTestCaseData(id), {
      initialProps: { id: "tc-a" },
    });

    rerender({ id: "tc-b" });
    await waitFor(() => expect(result.current.item?.id).toBe("tc-b"));

    // The answer for the previous selection arrives last and must be dropped.
    await act(async () => {
      resolveFirst(TC_A);
    });
    expect(result.current.item?.id).toBe("tc-b");
  });

  it("ignores a stale list page after the workspace changed", async () => {
    const WS1 = { id: "ws-1", name: "one", preset: "standard" };
    const WS2 = { id: "ws-2", name: "two", preset: "standard" };
    let resolveWalk!: (rows: TestCase[]) => void;
    vi.mocked(testcasesModule.testcasesApi.listAll)
      .mockImplementationOnce((_workspaceId, _includeDeleted, onPage) => {
        onPage?.([TC_A]);
        return new Promise<TestCase[]>((resolve) => {
          resolveWalk = resolve;
        });
      })
      .mockResolvedValueOnce([TC_B]);

    const { result, rerender } = renderHook(
      ({ ws }: { ws: object }) => {
        vi.mocked(workspaceContext.useWorkspace).mockReturnValue({
          activeWorkspace: ws,
          isLoadingWorkspace: false,
        } as never);
        return useTestCaseData();
      },
      { initialProps: { ws: WS1 } }
    );

    await waitFor(() => expect(result.current.items[0]?.id).toBe("tc-a"));

    rerender({ ws: WS2 });
    await waitFor(() => expect(result.current.items[0]?.id).toBe("tc-b"));

    // The old workspace's walk finishes late: its page must not repaint.
    await act(async () => {
      resolveWalk([TC_A]);
    });
    expect(result.current.items[0]?.id).toBe("tc-b");
  });
});
