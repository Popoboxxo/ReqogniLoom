/**
 * GlossaryView — regression tests for two MEDIUM audit findings (#2519):
 *
 *   - M-393: `loadTerms` had no stale guard (an old workspace's response could
 *     overwrite the new one) and every reload flashed the loading state.
 *   - M-394: selecting another row while the edit form was open left the form
 *     and the inspector describing different terms.
 *
 * Heavy children (inspector, workflow editor, trace-link dialog) are stubbed;
 * the list, the form and the real hooks stay in the render.
 */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { GlossaryTerm } from "../../types";
import { glossaryApi } from "../../api/glossary";
import GlossaryView from "./GlossaryView";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, second?: unknown): string =>
      typeof second === "string" ? second : key,
  }),
}));

let activeWorkspace: { id: string; name: string } = { id: "w1", name: "WS1" };
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace, workspaces: [], isLoadingWorkspace: false }),
  useOptionalWorkspace: () => ({
    activeWorkspace,
    workspaces: [],
    isLoadingWorkspace: false,
  }),
}));

vi.mock("../../api/glossary");
vi.mock("../../hooks/useHasRole", () => ({ useHasRole: () => () => true }));
vi.mock("../shared/ArtifactInspector", () => ({ InspectorShell: () => null }));
vi.mock("../WorkflowStatusEditor", () => ({ WorkflowStatusEditor: () => null }));
vi.mock("../shared/CreateTraceLinkDialog/create-trace-link-dialog", () => ({
  CreateTraceLinkDialog: () => null,
}));

const TERM_A: GlossaryTerm = {
  id: "a",
  global_uuid: "artifact-a",
  workspace_id: "w1",
  term: "Term A",
  definition: "Definition A",
  synonyms: [],
};
const TERM_B: GlossaryTerm = {
  id: "b",
  global_uuid: "artifact-b",
  workspace_id: "w1",
  term: "Term B",
  definition: "Definition B",
  synonyms: [],
};

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

describe("GlossaryView", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    activeWorkspace = { id: "w1", name: "WS1" };
  });

  it("drops a stale list response after a workspace switch (M-393)", async () => {
    const firstLoad = deferred<GlossaryTerm[]>();
    const secondLoad = deferred<GlossaryTerm[]>();
    vi.mocked(glossaryApi.list).mockImplementation((workspaceId: string) =>
      workspaceId === "w1" ? firstLoad.promise : secondLoad.promise
    );

    const { rerender } = render(<GlossaryView />);
    activeWorkspace = { id: "w2", name: "WS2" };
    rerender(<GlossaryView />);

    await act(async () => secondLoad.resolve([{ ...TERM_B, workspace_id: "w2" }]));
    expect(await screen.findByText("Term B")).toBeInTheDocument();

    // The old workspace's response arrives last and must be discarded.
    await act(async () => firstLoad.resolve([TERM_A]));
    expect(screen.queryByText("Term A")).toBeNull();
    expect(screen.getByText("Term B")).toBeInTheDocument();
  });

  it("keeps the list visible while a reload runs instead of flashing loading (M-393)", async () => {
    const reload = deferred<GlossaryTerm[]>();
    vi.mocked(glossaryApi.list)
      .mockResolvedValueOnce([TERM_A])
      .mockReturnValueOnce(reload.promise);
    vi.mocked(glossaryApi.delete).mockResolvedValue(undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<GlossaryView />);
    await screen.findByTestId("glossary-row-a");

    fireEvent.click(screen.getByTestId("glossary-delete-a"));
    await waitFor(() => expect(glossaryApi.list).toHaveBeenCalledTimes(2));

    // Reload in flight: neither the loading state nor the old rows disappear.
    expect(screen.queryByTestId("glossary-loading")).toBeNull();
    expect(screen.getByTestId("glossary-row-a")).toBeInTheDocument();

    await act(async () => reload.resolve([TERM_B]));
    expect(await screen.findByTestId("glossary-row-b")).toBeInTheDocument();
  });

  it("closes the edit form when another row is selected (M-394)", async () => {
    vi.mocked(glossaryApi.list).mockResolvedValue([TERM_A, TERM_B]);

    render(<GlossaryView />);
    await screen.findByTestId("glossary-row-a");

    fireEvent.click(screen.getByTestId("glossary-row-a"));
    fireEvent.click(screen.getByTestId("glossary-edit-a"));
    expect(screen.getByText("glossary.editTerm")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("glossary-row-b"));

    // Form and selection now agree on term B: the edit form is gone.
    expect(screen.queryByText("glossary.editTerm")).toBeNull();
  });
});
