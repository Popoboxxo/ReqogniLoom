/**
 * ARCH-L1-001 ReactFrontend — IssueEditors Task 2.3 concept remodel test.
 *
 * Mirrors AdrEditors.test.tsx (Task 2.1) and RiskEditors.test.tsx (Task 2.2):
 * PageHeader / ArtifactRow / Dialog / EmptyState conventions, plus the
 * Task 2.3-specific relocation of the "Neue Verknüpfung" ("new link") button
 * out of IssueEditors and into TraceLinkPanel's own header.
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

vi.mock("../api/client", () => ({
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
  getAllPages: vi.fn().mockResolvedValue([]),
  extractErrorMessage: vi.fn().mockReturnValue("Error"),
  setAuthToken: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
  apiClient: {
    get: vi.fn((path?: string) =>
      Promise.resolve(
        path === "/auth/me/"
          ? {
              user: {
                id: "u-1",
                username: "tester",
                email: "t@x.test",
                first_name: "",
                last_name: "",
                is_active: true,
                tenant_id: "t-1",
                roles: ["admin"],
              },
              tenant_id: "t-1",
              roles: ["admin"],
            }
          : {}
      )
    ),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}));

// vi.hoisted so this is available inside the hoisted vi.mock factories below.
const { ISSUE } = vi.hoisted(() => ({
  ISSUE: {
    id: "issue-001",
    workspace_id: "ws-001",
    title: "Login fails on retry",
    description: "Retrying login after a token refresh throws a 500.",
    severity: "high" as const,
    category: "defect" as const,
    status: "open" as const,
    tags: [],
    version: 1,
    // #1762/M2: identity (head) + the backing Artifact id (comments tab).
    uid: "ISSUE-1",
    artifact_id: "art-issue-001",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
}));

vi.mock("../api/issues", () => ({
  issuesApi: {
    list: vi.fn().mockResolvedValue({ results: [ISSUE], count: 1, next: null, previous: null }),
    listAll: vi.fn().mockResolvedValue([ISSUE]),
    get: vi.fn().mockResolvedValue(ISSUE),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
  },
}));

vi.mock("../api/tracelinks", () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi
      .fn()
      .mockResolvedValue({ count: 0, next: null, previous: null, results: [] }),
    create: vi.fn(),
    delete: vi.fn(),
    // Task 3.3: the chain hook calls impact() on mount (now inside the footer).
    impact: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/traceability", () => ({
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/artifacts", () => ({
  artifactsApi: {
    get: vi.fn(),
  },
}));

// Isolate from the ArtifactInspector's own data fetching, but keep the mount
// contract observable (#1762/M2): the stub records the two id spaces the shell
// receives and — when `renderRealComments` is set — renders the REAL
// CommentPanel so the comments request URL becomes assertable.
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
  const actual = await importActual<typeof import("../components/shared/ArtifactInspector")>();
  const { CommentPanel } = await import("../components/shared/ArtifactInspector/CommentPanel");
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
            ].includes(key)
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

// Provide a fixed active workspace instead of the real fetch-driven provider.
vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
    isLoadingWorkspace: false,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-001", name: "WS" },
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
import IssueEditors from "../components/IssueEditors/IssueEditors";
import { tracelinksApi } from "../api/tracelinks";
import { traceabilityApi } from "../api/traceability";
import { setTraceFooterVisible } from "../hooks/useTraceFooterVisible";
import { issuesApi } from "../api/issues";
import { commentsApi } from "../api/comments";

function renderEditor(initialPath = `/issues/${ISSUE.id}`): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route path="/issues" element={<IssueEditors />} />
          <Route path="/issues/:id" element={<IssueEditors />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("IssueEditors Task 2.3 concept remodel (PageHeader / ArtifactRow / Dialog / EmptyState)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as any);
    vi.mocked(issuesApi.list).mockResolvedValue({
      results: [ISSUE],
      count: 1,
      next: null,
      previous: null,
    });
    vi.mocked(issuesApi.listAll).mockResolvedValue([ISSUE]);
    vi.mocked(issuesApi.get).mockResolvedValue(ISSUE);
  });

  it("renders exactly one <h1> with an always-visible summary (12.1)", async () => {
    renderEditor("/issues");

    await waitFor(() => {
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    });
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Issues");
    // Summary is visible without any active search/filter.
    expect(screen.getByTestId("page-header-count")).toHaveTextContent("1 issue");
  });

  it("moves the primary create action into the PageHeader, named after the result", async () => {
    renderEditor("/issues");
    await waitFor(() => {
      expect(screen.getByTestId("page-header")).toBeInTheDocument();
    });
    const createButton = screen.getByTestId("create-issue-btn");
    expect(screen.getByTestId("page-header")).toContainElement(createButton);
    expect(createButton).toHaveTextContent("New Issue");
    // No inline create form in the list anymore — creation only happens
    // through the Dialog, not yet open.
    expect(screen.queryByTestId("issue-new-title-input")).not.toBeInTheDocument();
  });

  it("renders each issue as an ArtifactRow with id, status and title", async () => {
    renderEditor("/issues");
    await waitFor(() => {
      expect(screen.getByTestId(`issue-row-${ISSUE.id}`)).toBeInTheDocument();
    });
    const row = screen.getByTestId(`issue-row-${ISSUE.id}`);
    expect(row).toHaveTextContent(ISSUE.title);
    // GH-1881: the machine value is ``open``; the row renders the human label.
    expect(screen.getByTestId(`issue-row-${ISSUE.id}-status`)).toHaveTextContent("Open");
  });

  it("shows the empty variant with a create action when there are no issues at all", async () => {
    vi.mocked(issuesApi.listAll).mockResolvedValue([]);
    renderEditor("/issues");

    await waitFor(() => {
      expect(screen.getByTestId("issue-list-empty")).toBeInTheDocument();
    });
    expect(screen.getByTestId("issue-list-empty-create")).toBeInTheDocument();
    expect(screen.queryByTestId("issue-list-no-match")).not.toBeInTheDocument();
  });

  it("shows the no-match variant with only a reset-filters action when the filter matches nothing", async () => {
    renderEditor("/issues");
    await waitFor(() => {
      expect(screen.getByTestId(`issue-row-${ISSUE.id}`)).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.type(screen.getByTestId("issue-list-search-input"), "no such issue title");

    await waitFor(() => {
      expect(screen.getByTestId("issue-list-no-match")).toBeInTheDocument();
    });
    expect(screen.getByTestId("issue-list-no-match-reset-filters")).toBeInTheDocument();
    expect(screen.queryByTestId("issue-list-empty")).not.toBeInTheDocument();
  });

  it("opens the create dialog from the header action, titled after the button label, and creates via shared/Dialog", async () => {
    vi.mocked(issuesApi.create).mockResolvedValue({ ...ISSUE, id: "issue-new-1" });
    renderEditor("/issues");

    await waitFor(() => {
      expect(screen.getByTestId("create-issue-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-issue-btn"));

    const dialog = await screen.findByTestId("issue-create-dialog");
    expect(dialog).toHaveAttribute("role", "dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    // Dialog title repeats the button's label (ch. 12.8).
    expect(screen.getByRole("heading", { name: "New Issue" })).toBeInTheDocument();

    await user.type(
      screen.getByTestId("issue-new-title-input"),
      "Session cookie not cleared on logout"
    );
    await user.click(screen.getByTestId("issue-new-save-btn"));

    await waitFor(() => {
      expect(issuesApi.create).toHaveBeenCalledWith({
        workspace_id: "ws-001",
        title: "Session cookie not cleared on logout",
      });
    });
  });

  /**
   * BUG-11 (Systemaudit 2026-08-18, §4, Mittel) — description/category are
   * ordinary issuesApi.create() fields the backend already accepts but had
   * no editor in this dialog.
   */
  it("sends the typed description and category alongside the title on create (BUG-11)", async () => {
    vi.mocked(issuesApi.create).mockResolvedValue({ ...ISSUE, id: "issue-new-2" });
    renderEditor("/issues");

    await waitFor(() => {
      expect(screen.getByTestId("create-issue-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-issue-btn"));
    await screen.findByTestId("issue-create-dialog");

    await user.type(screen.getByTestId("issue-new-title-input"), "Session cookie not cleared");
    await user.type(
      screen.getByTestId("issue-new-description-input"),
      "Repro: logout, inspect cookies"
    );
    await user.selectOptions(screen.getByTestId("issue-new-category-select"), "defect");
    await user.click(screen.getByTestId("issue-new-save-btn"));

    await waitFor(() => {
      expect(issuesApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "Session cookie not cleared",
          description: "Repro: logout, inspect cookies",
          category: "defect",
        })
      );
    });
  });

  it("relocates the trace-link creation action into TraceLinkPanel's own header, not a freestanding button under the form (Task 2.3)", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByText("Trace Links")).toBeInTheDocument();
    });

    // The old freestanding "Neue Verknüpfung" button no longer exists.
    expect(screen.queryByTestId("issue-create-link-button")).not.toBeInTheDocument();
    // TraceLinkPanel owns the new-link action in its own header instead.
    expect(screen.getByTestId("trace-link-panel-open-dialog")).toBeInTheDocument();
  });

  it("uses the unified + New Issue trigger label instead of bare Erstellen", async () => {
    const previousLanguage = i18n.language;
    void i18n.changeLanguage("de");

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("create-issue-btn")).toBeInTheDocument();
    });

    expect(screen.getByTestId("create-issue-btn")).toHaveTextContent("+ Neues Problem");
    expect(screen.queryByText("Erstellen")).not.toBeInTheDocument();

    void i18n.changeLanguage(previousLanguage);
  });
});

// ---------------------------------------------------------------------------
// #1762 / M2 — the tabbed inspector replaces the stacked sidebar on this route
// ---------------------------------------------------------------------------

describe("IssueEditors — inspector shell mount (#1762 M2)", () => {
  it("mounts InspectorShell with both id spaces and only the documented props", async () => {
    renderEditor(`/issues/${ISSUE.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });

    expect(screen.getAllByTestId("artifact-inspector")).toHaveLength(1);
    expect(inspectorProbe.lastShell).toMatchObject({
      kind: "issue",
      entityId: ISSUE.id,
      artifactPk: ISSUE.artifact_id,
      hasCoveredRef: true,
      hasOnShowInSpine: true,
    });
    expect(inspectorProbe.lastShell?.unknownProps).toEqual([]);
  });

  it("requests comments for the backing Artifact UUID, never the entity id", async () => {
    inspectorProbe.renderRealComments = true;
    try {
      renderEditor(`/issues/${ISSUE.id}`);

      await waitFor(() => expect(commentsApi.list).toHaveBeenCalledWith(ISSUE.artifact_id));
      expect(commentsApi.list).not.toHaveBeenCalledWith(ISSUE.id);
    } finally {
      inspectorProbe.renderRealComments = false;
    }
  });

  it("shows the artifact id and workflow status in the detail head (DoD 2)", async () => {
    renderEditor(`/issues/${ISSUE.id}`);

    const head = await screen.findByTestId("issue-artifact-head");
    expect(head).toHaveTextContent(ISSUE.uid);
    // #2116: the badge renders the translated label, never the raw API value.
    const statusBadge = screen.getByTestId("issue-detail-status");
    expect(statusBadge).toHaveTextContent(getWorkflowStatusLabel(ISSUE.status, i18n.t));
    expect(statusBadge).not.toHaveTextContent(ISSUE.status);
  });

  it("uses the concept split layout with the trace footer as a sibling (DoD 6)", async () => {
    renderEditor(`/issues/${ISSUE.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-divider")).not.toBeInTheDocument();
  });
});

describe("IssueEditors — include_deleted reveals outdated issues (D6)", () => {
  const OUTDATED_ISSUE = {
    ...ISSUE,
    id: "issue-outdated-1",
    title: "Retired issue",
    status: "wontfix",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as any);
    vi.mocked(issuesApi.get).mockResolvedValue(ISSUE);
    vi.mocked(issuesApi.listAll).mockImplementation(
      async (_ws: string, includeDeleted?: boolean) =>
        (includeDeleted ? [ISSUE, OUTDATED_ISSUE] : [ISSUE]) as never
    );
  });

  it("reveals and badges the outdated issue only after the toggle is on", async () => {
    renderEditor("/issues");

    await waitFor(() => {
      expect(screen.getByTestId(`issue-row-${ISSUE.id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("issue-row-issue-outdated-1")).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByTestId("issue-list-include-deleted"));

    await waitFor(() => {
      expect(issuesApi.listAll).toHaveBeenCalledWith("ws-001", true, expect.any(Function));
    });
    await waitFor(() => {
      expect(screen.getByTestId("issue-row-issue-outdated-1")).toBeInTheDocument();
    });
    expect(screen.getByTestId("issue-row-issue-outdated-1-outdated")).toBeInTheDocument();
  });
});

// Task 5 (Schnitt 2b): the derivation chain moved into the footer. Pin one
// footer as a SplitView sibling, an empty spine slot, zero chain RPCs while
// hidden, and the D2b status quo (footer + inspector both show link views).
describe("IssueEditors — Task 5 trace footer host migration", () => {
  const selectedPath = `/issues/${ISSUE.id}`;

  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "issues"].join(".");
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
    expect(
      ["splitview-list", "splitview-detail", "splitview-spine"].some(
        (id) => footer.closest(`[data-testid="${id}"]`) !== null
      )
    ).toBe(false);
    expect(footer.parentElement?.querySelector('[data-testid="splitview-list"]')).not.toBeNull();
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
