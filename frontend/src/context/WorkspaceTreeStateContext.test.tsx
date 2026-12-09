/**
 * WorkspaceTreeStateProvider — workspace-scoped tree-state store (#665/#2341).
 *
 * The provider used to be keyed on the active workspace id by its parent
 * (`App.tsx`), so every id change remounted the whole shell below it. That was
 * harmless while the id was stable from the first paint, but the #2341
 * bootstrap starts on a placeholder id and swaps in the validated one after
 * `GET /workspaces/` resolves — the remount then dropped in-flight UI state
 * (a typed global-search query, its debounce timer, the open popup).
 *
 * These tests pin the replacement contract: a workspace change clears the
 * stored tree state, but it must NOT remount the children.
 */

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { useEffect } from "react";
import {
  WorkspaceTreeStateProvider,
  useWorkspaceTreeState,
} from "./WorkspaceTreeStateContext";

/** Counts mounts so a remount (instead of a reset) is detectable. */
const mounts = vi.fn();

function TreeConsumer({ stateKey }: { stateKey: string }): JSX.Element {
  const { getExpanded, setExpanded } = useWorkspaceTreeState();
  useEffect(() => {
    mounts();
  }, []);
  const expanded = getExpanded(stateKey) ?? [];
  return (
    <button type="button" data-testid="toggle" onClick={() => setExpanded(stateKey, ["node-1"])}>
      {expanded.join(",")}
    </button>
  );
}

describe("WorkspaceTreeStateProvider", () => {
  it("remembers expand state across child re-mounts of the same workspace", () => {
    mounts.mockClear();
    const { rerender } = render(
      <WorkspaceTreeStateProvider workspaceId="ws-a">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    fireEvent.click(screen.getByTestId("toggle"));
    expect(screen.getByTestId("toggle")).toHaveTextContent("node-1");

    // Unrelated re-render: same workspace, the memory stays.
    rerender(
      <WorkspaceTreeStateProvider workspaceId="ws-a">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    expect(screen.getByTestId("toggle")).toHaveTextContent("node-1");
  });

  it("clears the remembered state when the workspace id changes", () => {
    const { rerender } = render(
      <WorkspaceTreeStateProvider workspaceId="ws-a">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    fireEvent.click(screen.getByTestId("toggle"));
    expect(screen.getByTestId("toggle")).toHaveTextContent("node-1");

    rerender(
      <WorkspaceTreeStateProvider workspaceId="ws-b">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    expect(screen.getByTestId("toggle")).toBeEmptyDOMElement();
  });

  it("does not remount the children when the workspace id changes (#2341)", () => {
    mounts.mockClear();
    const { rerender } = render(
      <WorkspaceTreeStateProvider workspaceId="placeholder">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    expect(mounts).toHaveBeenCalledTimes(1);

    rerender(
      <WorkspaceTreeStateProvider workspaceId="validated-workspace">
        <TreeConsumer stateKey="requirements" />
      </WorkspaceTreeStateProvider>
    );
    // Same component instance: the reset must come from state, not from a key.
    expect(mounts).toHaveBeenCalledTimes(1);
  });
});
