/**
 * F-06 (code review, 2026-08-19) — NeedList.test.tsx only covered the
 * presentational layer (props forwarded to setters); nothing proved that
 * `stakeholderNeedApi.create` actually receives `description`/`category` in
 * its payload — exactly the class of bug BUG-11's other six editor tests
 * (RequirementEditors/ArchitectureEditors/TestCaseEditors/RiskEditors/
 * IssueEditors/AdrEditors) were written to catch. This closes that gap at
 * the NeedsEditors integration level, where the API call actually happens.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import "../i18n/index";
import { i18n } from "../i18n/index";
import { getWorkflowStatusLabel } from "../utils/workflowStatus";

// ---------------------------------------------------------------------------
// Mock API modules (must precede component import)
// ---------------------------------------------------------------------------

const { NEED } = vi.hoisted(() => ({
  NEED: {
    id: "need-001",
    workspace_id: "ws-001",
    artifact_id: "art-001",
    uid: "SN-1",
    title: "As a user, I need SSO",
    description: "",
    category: "",
    status: "draft",
    version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
}));

vi.mock("../api/stakeholder-need", () => ({
  stakeholderNeedApi: {
    listAll: vi.fn().mockResolvedValue([NEED]),
    get: vi.fn().mockResolvedValue(NEED),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
  },
}));

vi.mock("../api/tracelinks", () => ({
  tracelinksApi: {
    impact: vi.fn().mockResolvedValue([]),
    // #1762/M2: the detail's TraceLinkPanel reads this once a need is open.
    listForArtifact: vi
      .fn()
      .mockResolvedValue({ count: 0, next: null, previous: null, results: [] }),
  },
}));

vi.mock("../api/traceability", () => ({
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
  },
}));

// #1762/M2 (reference mount): the route now mounts the tabbed shell. The stub
// keeps the mount contract observable (both id spaces, the `inert` bracket's
// `coveredRef`, the spine jump) and renders the REAL CommentPanel when
// `renderRealComments` is set, so the comments request URL is assertable.
const inspectorProbe = vi.hoisted(() => ({
  renderRealComments: false,
  lastShell: undefined as
    | {
        kind?: string;
        entityId?: string | number;
        artifactPk?: string | null;
        hasCoveredRef?: boolean;
        hasOnShowInSpine?: boolean;
        unknownProps?: string[];
      }
    | undefined,
}));

vi.mock("../api/comments", () => ({
  commentsApi: {
    list: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    resolve: vi.fn(),
    remove: vi.fn(),
  },
}));

vi.mock("../components/shared/ArtifactInspector", async (importActual) => {
  const actual =
    await importActual<typeof import("../components/shared/ArtifactInspector")>();
  const { CommentPanel } = await import(
    "../components/shared/ArtifactInspector/CommentPanel"
  );
  return {
    ...actual,
    InspectorShell: (props: {
      kind: import("../components/shared/ArtifactInspector").ArtifactKind;
      entityId: string | number;
      artifactPk: string | null;
      coveredRef?: unknown;
      onShowInSpine?: unknown;
    }) => {
      inspectorProbe.lastShell = {
        kind: props.kind,
        entityId: props.entityId,
        artifactPk: props.artifactPk,
        hasCoveredRef: props.coveredRef !== undefined,
        hasOnShowInSpine: props.onShowInSpine !== undefined,
        // #1762/M8: no prop outside the documented shell contract — a
        // removed route-level switch would show up here as an unknown key.
        unknownProps: Object.keys(props).filter(
          (key) =>
            ![
              "kind",
              "entityId",
              "artifactPk",
              "currentVersion",
              "initialTab",
              "coveredRef",
              "onShowInSpine",
            ].includes(key),
        ),
      };
      return inspectorProbe.renderRealComments ? (
        <CommentPanel kind={props.kind} artifactId={props.artifactPk ?? undefined} />
      ) : (
        <div data-testid="artifact-inspector" />
      );
    },
  };
});

// Fixed active workspace + a non-empty `workspaces` list — NeedsEditors
// guards create against the placeholder DEFAULT_WORKSPACE id via
// `workspaces.length === 0`.
vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
    workspaces: [{ id: "ws-001", name: "WS" }],
    isLoadingWorkspace: false,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
    workspaces: [{ id: "ws-001", name: "WS" }],
    isLoadingWorkspace: false,
  }),
  WorkspaceProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Task 23: CreateTraceLinkDialog (mounted inside TraceLinkPanel, which this
// tree pulls in transitively) now reads the link-type catalog via
// useLinkTypes() — needs a provider-free mock here, same as every other
// non-dialog-focused test that renders it incidentally.
vi.mock("../context/LinkTypeContext", () => ({
  useLinkTypes: () => ({
    linkTypes: [],
    isLoading: false,
    error: null,
    reload: vi.fn(),
    creatableLinkTypes: [],
    definitionFor: () => undefined,
    isAllowedPair: () => false,
    labelFor: (key: string) => key,
  }),
}));

// Must import AFTER vi.mock
import NeedsEditors from "../components/NeedsEditors/NeedsEditors";
import { stakeholderNeedApi } from "../api/stakeholder-need";
import { commentsApi } from "../api/comments";
import { tracelinksApi } from "../api/tracelinks";
import { traceabilityApi } from "../api/traceability";
import { setTraceFooterVisible } from "../hooks/useTraceFooterVisible";

function renderEditor(initialPath = "/needs"): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route path="/needs" element={<NeedsEditors />} />
          <Route path="/needs/:id" element={<NeedsEditors />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("NeedsEditors — create form sends description/category to the API (BUG-11 / F-06)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(stakeholderNeedApi.listAll).mockResolvedValue([NEED]);
    vi.mocked(stakeholderNeedApi.get).mockResolvedValue(NEED);
  });

  it("sends the typed description and category alongside the title on create", async () => {
    vi.mocked(stakeholderNeedApi.create).mockResolvedValueOnce({
      ...NEED,
      id: "need-new-1",
    });
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() =>
      expect(screen.getByTestId("create-need-btn")).toBeInTheDocument()
    );
    await user.click(screen.getByTestId("create-need-btn"));

    // NeedList's title input has no data-testid/id (pre-existing, out of
    // scope here — see F-05 for the two fields this changeset does own);
    // its placeholder falls back to the literal default (no
    // `editor.newNeedTitle` key exists in either locale) regardless of
    // active language, so it's a reliable, language-independent selector.
    const titleInput = await screen.findByPlaceholderText("e.g. As a user, I need...");
    await user.type(titleInput, "New Need");
    await user.type(
      screen.getByTestId("need-new-description-input"),
      "Some description"
    );
    await user.type(screen.getByTestId("need-new-category-input"), "security");

    // The submit button carries a distinct aria-label; use its test-id to
    // avoid ambiguity with the header trigger or interview CTA buttons.
    await user.click(screen.getByTestId("need-create-submit-btn"));

    await waitFor(() =>
      expect(stakeholderNeedApi.create).toHaveBeenCalledWith(
        "ws-001",
        expect.objectContaining({
          title: "New Need",
          description: "Some description",
          category: "security",
        })
      )
    );
  });

  // #1278: the create button is disabled while its dialog is open, so the
  // dialog cannot snapshot `document.activeElement` (the browser blurs a
  // trigger the moment it becomes unfocusable). Escape must return focus to
  // the button, not to `<body>`.
  it("returns focus to the create button after Escape closes the dialog (#1278)", async () => {
    const user = userEvent.setup();
    renderEditor();

    const trigger = await screen.findByTestId("create-need-btn");
    await user.click(trigger);
    expect(trigger).toBeDisabled();
    await screen.findByTestId("need-new-dialog");

    await user.keyboard("{Escape}");

    await waitFor(() =>
      expect(screen.queryByTestId("need-new-dialog")).not.toBeInTheDocument()
    );
    expect(trigger).not.toBeDisabled();
    expect(document.activeElement).toBe(trigger);
  });
});

// ---------------------------------------------------------------------------
// #1762 / M2 — reference mount: the tabbed inspector replaces the stacked sidebar
// ---------------------------------------------------------------------------

describe("NeedsEditors — inspector shell mount (#1762 M2)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(stakeholderNeedApi.listAll).mockResolvedValue([NEED] as never);
    vi.mocked(stakeholderNeedApi.get).mockResolvedValue(NEED as never);
  });

  it("mounts InspectorShell with both id spaces and only the documented props", async () => {
    renderEditor(`/needs/${NEED.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });

    expect(screen.getAllByTestId("artifact-inspector")).toHaveLength(1);
    expect(inspectorProbe.lastShell).toMatchObject({
      kind: "stakeholderNeed",
      entityId: NEED.id,
      artifactPk: NEED.artifact_id,
      hasCoveredRef: true,
      hasOnShowInSpine: true,
    });
    // The tabbed shell derives its tab matrix from `kind`, so the removed
    // route-level trace switch must not reappear as a prop.
    expect(inspectorProbe.lastShell?.unknownProps).toEqual([]);
  });

  it("requests comments for the backing Artifact UUID, never the entity id", async () => {
    inspectorProbe.renderRealComments = true;
    try {
      renderEditor(`/needs/${NEED.id}`);

      await waitFor(() => expect(commentsApi.list).toHaveBeenCalledWith(NEED.artifact_id));
      expect(commentsApi.list).not.toHaveBeenCalledWith(NEED.id);
    } finally {
      inspectorProbe.renderRealComments = false;
    }
  });

  it("shows the artifact id and workflow status in the detail head (DoD 2)", async () => {
    renderEditor(`/needs/${NEED.id}`);

    const head = await screen.findByTestId("need-artifact-head");
    expect(head).toHaveTextContent(NEED.uid);
    // #2116: the badge renders the translated label, never the raw API value.
    const statusBadge = screen.getByTestId("need-detail-status");
    expect(statusBadge).toHaveTextContent(getWorkflowStatusLabel(NEED.status, i18n.t));
    expect(statusBadge).not.toHaveTextContent(NEED.status);
  });

  it("uses the concept split layout with the trace footer as a sibling (DoD 6)", async () => {
    renderEditor(`/needs/${NEED.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-divider")).not.toBeInTheDocument();
  });
});

describe("NeedsEditors — include_deleted reveals outdated needs (D6)", () => {
  const OUTDATED_NEED = { ...NEED, id: "need-outdated-1", title: "Retired need", status: "deprecated" };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(stakeholderNeedApi.get).mockResolvedValue(NEED as never);
    vi.mocked(stakeholderNeedApi.listAll).mockImplementation(async (_ws: string, includeDeleted?: boolean) =>
      (includeDeleted ? [NEED, OUTDATED_NEED] : [NEED]) as never,
    );
  });

  it("reveals and badges the outdated need only after the toggle is on", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId(`need-list-tree-node-${NEED.id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("need-list-tree-node-need-outdated-1")).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByTestId("need-list-include-deleted"));

    await waitFor(() => {
      expect(stakeholderNeedApi.listAll).toHaveBeenCalledWith("ws-001", true);
    });
    await waitFor(() => {
      expect(screen.getByTestId("need-list-tree-node-need-outdated-1")).toBeInTheDocument();
    });
    expect(screen.getByTestId("need-list-tree-outdated-need-outdated-1")).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Task 5 (Schnitt 2b) — host migration. The derivation chain moved into the
// footer, so this pins: exactly one footer as a SplitView sibling, an empty
// spine slot, zero chain RPCs while hidden, and the D2b status quo (footer and
// inspector both show their link views).
// ---------------------------------------------------------------------------
describe("NeedsEditors — Task 5 trace footer host migration", () => {
  const selectedPath = `/needs/${NEED.id}`;

  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "needs"].join(".");
    const originalInnerWidth = window.innerWidth;
    window.localStorage.setItem(storageKey, "500");
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      writable: true,
      value: 1440,
    });
    const measured = vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
      width: 1200,
      height: 800,
      top: 0,
      left: 0,
      right: 1200,
      bottom: 800,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    try {
      setTraceFooterVisible(true);
      renderEditor(selectedPath);
      await screen.findByTestId("splitview-detail");
      const separator = screen.getByTestId("tree-width-separator");
      // moduleType selects the v2 key; treeWidth is authoritative in SplitView.
      expect(separator).toHaveAttribute("aria-valuenow", "500");
      // A resize flows back through onTreeWidthChange into the SAME module key.
      fireEvent.keyDown(separator, { key: "ArrowRight" });
      expect(separator).toHaveAttribute("aria-valuenow", "516");
      expect(window.localStorage.getItem(storageKey)).toBe("516");
      // Enter resets via defaultTreeWidth and deletes the stored key.
      fireEvent.keyDown(separator, { key: "Enter" });
      expect(separator).toHaveAttribute("aria-valuenow", "380");
      expect(window.localStorage.getItem(storageKey)).toBeNull();
    } finally {
      measured.mockRestore();
      window.localStorage.removeItem(storageKey);
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        writable: true,
        value: originalInnerWidth,
      });
    }
  });

  it("mounts exactly one trace-footer as a SplitView sibling; the spine slot is empty", async () => {
    setTraceFooterVisible(true);
    renderEditor(selectedPath);
    const footer = await screen.findByTestId("trace-footer");

    expect(screen.getAllByTestId("trace-footer")).toHaveLength(1);
    // Not nested in any SplitView pane — it is a sibling of the SplitView.
    expect(
      ["splitview-list", "splitview-detail", "splitview-spine"].some(
        (id) => footer.closest(`[data-testid="${id}"]`) !== null,
      ),
    ).toBe(false);
    expect(
      footer.parentElement?.querySelector('[data-testid="splitview-list"]'),
    ).not.toBeNull();
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("trace-spine")).not.toBeInTheDocument();
  });

  it("footer hidden -> no trace-footer in the DOM and zero chain RPCs", async () => {
    setTraceFooterVisible(false);
    renderEditor(selectedPath);
    await screen.findByTestId("splitview-detail");

    expect(screen.queryByTestId("trace-footer")).not.toBeInTheDocument();
    expect(tracelinksApi.impact).not.toHaveBeenCalled();
    expect(traceabilityApi.resolve).not.toHaveBeenCalled();
  });

  it("footer ON + inspector ON -> both link views are visible (D2b)", async () => {
    setTraceFooterVisible(true);
    renderEditor(selectedPath);

    await waitFor(() => {
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });
  });
});
