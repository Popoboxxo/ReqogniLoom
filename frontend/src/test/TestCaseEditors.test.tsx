/**
 * ARCH-L1-001 ReactFrontend — TestCaseEditors Task 2.4 concept remodel test.
 *
 * Mirrors AdrEditors.test.tsx (Task 2.1), RiskEditors.test.tsx (Task 2.2) and
 * IssueEditors.test.tsx (Task 2.3): PageHeader / ArtifactRow / Dialog /
 * EmptyState conventions.
 *
 * Plan C T-C3-1 (ENT-C1 = B): the TestCase detail area renders the shared
 * TraceLinkPanel exactly like Risk/ADR/Issue/Need do — only the detail area
 * gains the list, so the SUPERSEDED note above ("does not render a
 * TraceLinkPanel") no longer applies. The inspector is the tabbed shell
 * (#1762) and needs no route switch for its Links tab.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import "../i18n/index";
import { i18n } from "../i18n/index";

// ---------------------------------------------------------------------------
// Mock API modules (must precede component import)
// ---------------------------------------------------------------------------

vi.mock("../api/client", () => ({
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
  getAllPages: vi.fn().mockResolvedValue([]),
  // #2354: requirementsApi.listAll() walks the pages through this helper.
  getAllPagesWithCount: vi.fn().mockResolvedValue({ count: 0, results: [] }),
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
const { TEST_CASE } = vi.hoisted(() => ({
  TEST_CASE: {
    id: "tc-001",
    workspace_id: "ws-001",
    title: "Login succeeds with valid credentials",
    description: "Verifies the happy-path login flow.",
    status: "draft" as const,
    version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
}));

vi.mock("../api/testcases", () => ({
  testcasesApi: {
    list: vi.fn().mockResolvedValue({ results: [TEST_CASE], count: 1, next: null, previous: null }),
    listAll: vi.fn().mockResolvedValue([TEST_CASE]),
    get: vi.fn().mockResolvedValue(TEST_CASE),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    review: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
  },
}));

// T-C3-1: the detail area now renders the shared TraceLinkPanel, which loads
// its links from tracelinksApi (same module boundary as RiskEditors.test.tsx).
vi.mock("../api/tracelinks", () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi
      .fn()
      .mockResolvedValue({ count: 0, next: null, previous: null, results: [] }),
    create: vi.fn(),
    delete: vi.fn(),
    // Task 3.3: <TraceSpine>'s useDerivationChain calls impact() on mount.
    impact: vi.fn().mockResolvedValue([]),
  },
}));

// #414: TraceLinkPanel resolves a link endpoint (an Artifact id) to its
// domain entity before building the row label/route. traceability.ts also
// re-exports RESOLVE_BATCH_LIMIT, which artifactRefs imports — vitest raises
// on a missing export from a mocked module.
vi.mock("../api/traceability", () => ({
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
    impact: vi.fn().mockResolvedValue([]),
  },
  RESOLVE_BATCH_LIMIT: 200,
}));

// Task 23: CreateTraceLinkDialog (mounted inside TraceLinkPanel, which this
// tree pulls in transitively) reads the link-type catalog via useLinkTypes()
// — needs a provider-free mock here, same as Risk/Adr/Issue editor tests.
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
// Referentially stable across renders (real WorkspaceContext holds this in
// useState, which React guarantees is stable) — useTestCaseData's loadList
// depends on the `activeWorkspace` object identity, and a mock that hands
// out a fresh literal per call would spin it into a render loop that never
// resolves, unlike the react-query-backed Adr/Risk/Issue data hooks.
const ACTIVE_WORKSPACE = { id: "ws-001", name: "WS" };
vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: ACTIVE_WORKSPACE, isLoadingWorkspace: false }),
  useOptionalWorkspace: () => ({ activeWorkspace: ACTIVE_WORKSPACE, isLoadingWorkspace: false }),
  WorkspaceProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Must import AFTER vi.mock
import TestCaseEditors from "../components/TestCaseEditors/TestCaseEditors";
import { testcasesApi } from "../api/testcases";
import { commentsApi } from "../api/comments";
import { tracelinksApi } from "../api/tracelinks";
import { traceabilityApi } from "../api/traceability";
import { setTraceFooterVisible } from "../hooks/useTraceFooterVisible";
import { apiClient, getAllPagesWithCount } from "../api/client";
import { getWorkflowStatusLabel } from "../utils/workflowStatus";

// #2354: requirement options for the create dialog's link picker.
const REQUIREMENT_INVALID_PASSWORD = {
  id: "req-001",
  workspace_id: "ws-001",
  title: "Login must reject invalid passwords",
  description: "The login endpoint rejects wrong credentials.",
  category: "functional",
  status: "approved",
  version: 1,
  uid: "REQ-L1-001",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};
const REQUIREMENT_AUDIT_LOG = {
  ...REQUIREMENT_INVALID_PASSWORD,
  id: "req-002",
  uid: "REQ-L1-002",
  title: "Every change is written to the audit log",
};

function renderEditor(initialPath = `/testcases/${TEST_CASE.id}`): ReturnType<typeof render> {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route path="/testcases" element={<TestCaseEditors />} />
          <Route path="/testcases/:id" element={<TestCaseEditors />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("TestCaseEditors Task 2.4 concept remodel (PageHeader / ArtifactRow / Dialog / EmptyState)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(testcasesApi.list).mockResolvedValue({
      results: [TEST_CASE],
      count: 1,
      next: null,
      previous: null,
    });
    vi.mocked(testcasesApi.listAll).mockResolvedValue([TEST_CASE]);
    vi.mocked(testcasesApi.get).mockResolvedValue(TEST_CASE);
    // #2354: the create dialog loads requirement options; default to an empty
    // workspace so unrelated tests are not coupled to that list.
    vi.mocked(getAllPagesWithCount).mockResolvedValue({ count: 0, results: [] } as never);
  });

  afterEach(() => {
    // #2354: don't leak a per-test (e.g. rejected) requirement-list mock into
    // the following describes.
    vi.mocked(getAllPagesWithCount).mockResolvedValue({ count: 0, results: [] } as never);
  });

  it("renders exactly one <h1> with an always-visible summary (12.1)", async () => {
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    });
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Test Cases");
    // Summary is visible without any active search/filter.
    expect(screen.getByTestId("page-header-count")).toHaveTextContent("1 test case");
  });

  it("moves the primary create action into the PageHeader, named after the result", async () => {
    renderEditor("/testcases");
    await waitFor(() => {
      expect(screen.getByTestId("page-header")).toBeInTheDocument();
    });
    const createButton = screen.getByTestId("create-tc-btn");
    expect(screen.getByTestId("page-header")).toContainElement(createButton);
    expect(createButton).toHaveTextContent("New Test Case");
    // No inline create form in the list anymore — creation only happens
    // through the Dialog, not yet open.
    expect(screen.queryByTestId("tc-new-title-input")).not.toBeInTheDocument();
  });

  it("renders each test case as an ArtifactRow with id, status and title", async () => {
    renderEditor("/testcases");
    await waitFor(() => {
      expect(screen.getByTestId(`tc-row-${TEST_CASE.id}`)).toBeInTheDocument();
    });
    const row = screen.getByTestId(`tc-row-${TEST_CASE.id}`);
    expect(row).toHaveTextContent(TEST_CASE.title);
    // GH-453: the API value is lowercase ("draft"); the badge renders the
    // human-readable label ("Draft"). See utils/workflowStatus.
    expect(screen.getByTestId(`tc-row-${TEST_CASE.id}-status`)).toHaveTextContent(
      getWorkflowStatusLabel(TEST_CASE.status)
    );
  });

  it("shows the empty variant with a create action when there are no test cases at all", async () => {
    vi.mocked(testcasesApi.listAll).mockResolvedValue([]);
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("tc-list-empty")).toBeInTheDocument();
    });
    expect(screen.getByTestId("tc-list-empty-create")).toBeInTheDocument();
    expect(screen.queryByTestId("tc-list-no-match")).not.toBeInTheDocument();
  });

  it("shows the no-match variant with only a reset-filters action when the filter matches nothing", async () => {
    renderEditor("/testcases");
    await waitFor(() => {
      expect(screen.getByTestId(`tc-row-${TEST_CASE.id}`)).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.type(screen.getByTestId("tc-list-search-input"), "no such test case title");

    await waitFor(() => {
      expect(screen.getByTestId("tc-list-no-match")).toBeInTheDocument();
    });
    expect(screen.getByTestId("tc-list-no-match-reset-filters")).toBeInTheDocument();
    expect(screen.queryByTestId("tc-list-empty")).not.toBeInTheDocument();
  });

  it("opens the create dialog from the header action, titled after the button label, and creates via shared/Dialog", async () => {
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-1" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));

    const dialog = await screen.findByTestId("tc-create-dialog");
    expect(dialog).toHaveAttribute("role", "dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    // #873: the create form is the shared portal <Dialog>, not the removed
    // inline accordion — it portals into document.body and the focus trap
    // lands inside the panel (here on the title field via initialFocusRef).
    expect(screen.getByTestId("tc-create-dialog-overlay").parentElement).toBe(document.body);
    expect(dialog.contains(document.activeElement)).toBe(true);
    // Dialog title repeats the button's label (ch. 12.8).
    expect(screen.getByRole("heading", { name: "New Test Case" })).toBeInTheDocument();

    await user.type(screen.getByTestId("tc-new-title-input"), "Login fails with invalid password");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      expect(testcasesApi.create).toHaveBeenCalledWith({
        workspace_id: "ws-001",
        title: "Login fails with invalid password",
        // #953: the dialog preselects the documented default, so an untouched
        // form no longer stores test_type = null.
        test_type: "unit",
      });
    });
  });

  /**
   * BUG-11 (Systemaudit 2026-08-18, §4, Mittel) — `description` is an
   * ordinary testcasesApi.create() field the backend already accepts but
   * had no editor in this dialog.
   */
  it("sends the typed description alongside the title on create (BUG-11)", async () => {
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-2" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    await user.type(screen.getByTestId("tc-new-title-input"), "Login fails");
    await user.type(screen.getByTestId("tc-new-description-input"), "Steps to reproduce...");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      expect(testcasesApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "Login fails",
          description: "Steps to reproduce...",
        })
      );
    });
  });

  /**
   * #953: the create dialog must preselect the documented default
   * (REST/MCP schema: "Test type (default 'Unit')" -> canonical `unit`), so a
   * user who never touches the select no longer stores `test_type = null` —
   * which made the traceability coverage surface report "kein Test" for a
   * requirement that did have a `verifies` link.
   */
  it("preselects the documented unit default in the create dialog (#953)", async () => {
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-default" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    const select = screen.getByTestId("tc-new-test-type-select") as HTMLSelectElement;
    expect(select.value).toBe("unit");

    await user.type(screen.getByTestId("tc-new-title-input"), "Login default");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      expect(testcasesApi.create).toHaveBeenCalledWith(
        expect.objectContaining({ test_type: "unit" })
      );
    });
  });

  it("keeps 'Not specified' as an explicit choice that omits test_type (#953)", async () => {
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-none" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    await user.type(screen.getByTestId("tc-new-title-input"), "Login unspecified");
    await user.selectOptions(screen.getByTestId("tc-new-test-type-select"), "");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      const payload = vi.mocked(testcasesApi.create).mock.calls[0][0] as Record<string, unknown>;
      expect(payload.title).toBe("Login unspecified");
      expect(payload).not.toHaveProperty("test_type");
    });
  });

  /**
   * #864: real `TestCase.test_type` column is now part of the create contract
   * and the primary create dialog exposes a select for it.
   */
  it("sends the selected test_type on create (#864)", async () => {
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-3" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    await user.type(screen.getByTestId("tc-new-title-input"), "Login fails");
    await user.selectOptions(screen.getByTestId("tc-new-test-type-select"), "system");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      expect(testcasesApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "Login fails",
          test_type: "system",
        })
      );
    });
  });

  /**
   * #2354: "Testfall-Dialog hat kein Feld für die verknüpfte Anforderung
   * (10/10 Testfälle ohne Bezug)". The backend create contract already accepts
   * `linked_requirement_id` and creates the `verifies` TraceLink; the dialog
   * had no control for it. This pins the selection -> payload path.
   */
  it("sends the selected linked requirement id on create (#2354)", async () => {
    vi.mocked(getAllPagesWithCount).mockResolvedValue({
      count: 2,
      results: [REQUIREMENT_INVALID_PASSWORD, REQUIREMENT_AUDIT_LOG],
    } as never);
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-linked" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    await user.type(screen.getByTestId("tc-new-title-input"), "Login rejects invalid password");
    const requirementInput = screen.getByTestId("tc-new-requirement-input");
    await waitFor(() => expect(requirementInput).toBeEnabled());
    await user.click(requirementInput);
    // Only the matching requirement stays offered once the query narrows.
    await user.type(requirementInput, "invalid");
    expect(
      screen.queryByTestId(`tc-new-requirement-option-${REQUIREMENT_AUDIT_LOG.id}`)
    ).toBeNull();
    await user.click(
      await screen.findByTestId(`tc-new-requirement-option-${REQUIREMENT_INVALID_PASSWORD.id}`)
    );

    expect(screen.getByTestId("tc-new-requirement-selected")).toHaveTextContent("REQ-L1-001");

    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      expect(testcasesApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "Login rejects invalid password",
          linked_requirement_id: REQUIREMENT_INVALID_PASSWORD.id,
        })
      );
    });
  });

  it("omits linked_requirement_id when no requirement is selected (#2354)", async () => {
    vi.mocked(getAllPagesWithCount).mockResolvedValue({
      count: 1,
      results: [REQUIREMENT_INVALID_PASSWORD],
    } as never);
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-unlinked" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");
    await waitFor(() => expect(screen.getByTestId("tc-new-requirement-input")).toBeEnabled());

    await user.type(screen.getByTestId("tc-new-title-input"), "Login without requirement");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      const payload = vi.mocked(testcasesApi.create).mock.calls[0][0] as Record<string, unknown>;
      expect(payload.title).toBe("Login without requirement");
      expect(payload).not.toHaveProperty("linked_requirement_id");
    });
  });

  it("resets the linked requirement when the create dialog is reopened (#2354)", async () => {
    vi.mocked(getAllPagesWithCount).mockResolvedValue({
      count: 1,
      results: [REQUIREMENT_INVALID_PASSWORD],
    } as never);
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");
    await waitFor(() => expect(screen.getByTestId("tc-new-requirement-input")).toBeEnabled());
    await user.click(screen.getByTestId("tc-new-requirement-input"));
    await user.click(
      await screen.findByTestId(`tc-new-requirement-option-${REQUIREMENT_INVALID_PASSWORD.id}`)
    );
    expect(screen.getByTestId("tc-new-requirement-selected")).toBeInTheDocument();

    await user.click(screen.getByTestId("tc-create-cancel-btn"));
    await waitFor(() => {
      expect(screen.queryByTestId("tc-create-dialog")).not.toBeInTheDocument();
    });

    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");
    await waitFor(() => expect(screen.getByTestId("tc-new-requirement-input")).toBeEnabled());
    expect(screen.queryByTestId("tc-new-requirement-selected")).not.toBeInTheDocument();
  });

  // Review finding on PR #2386: the active-index reset effect was keyed on
  // [query, open], so the ArrowDown that opened the popup (setOpen(true) +
  // setActiveIndex(0) in one event) was immediately undone by the effect's
  // post-commit run - a second press was needed before row 0 was highlighted.
  it("highlights the first option on the first ArrowDown after the popup was closed (#2386)", async () => {
    vi.mocked(getAllPagesWithCount).mockResolvedValue({
      count: 2,
      results: [REQUIREMENT_INVALID_PASSWORD, REQUIREMENT_AUDIT_LOG],
    } as never);
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");
    const requirementInput = screen.getByTestId("tc-new-requirement-input");
    await waitFor(() => expect(requirementInput).toBeEnabled());

    await user.click(requirementInput);
    expect(requirementInput).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Escape}");
    expect(requirementInput).toHaveAttribute("aria-expanded", "false");

    // The first press after the close must already activate the first row.
    await user.keyboard("{ArrowDown}");
    await waitFor(() =>
      expect(requirementInput).toHaveAttribute(
        "aria-activedescendant",
        `tc-new-requirement-listbox-option-${REQUIREMENT_INVALID_PASSWORD.id}`
      )
    );
  });

  it("keeps the create dialog usable when the requirement list fails to load (#2354)", async () => {
    vi.mocked(getAllPagesWithCount).mockRejectedValue(new Error("requirements down") as never);
    vi.mocked(testcasesApi.create).mockResolvedValue({ ...TEST_CASE, id: "tc-new-degraded" });
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.click(screen.getByTestId("create-tc-btn"));
    await screen.findByTestId("tc-create-dialog");

    expect(await screen.findByTestId("tc-new-requirement-load-error")).toBeInTheDocument();
    expect(screen.getByTestId("tc-new-requirement-input")).toBeDisabled();

    // The rest of the dialog still works: creating without a link succeeds.
    await user.type(screen.getByTestId("tc-new-title-input"), "Login degraded");
    await user.click(screen.getByTestId("tc-new-save-btn"));

    await waitFor(() => {
      const payload = vi.mocked(testcasesApi.create).mock.calls[0][0] as Record<string, unknown>;
      expect(payload.title).toBe("Login degraded");
      expect(payload).not.toHaveProperty("linked_requirement_id");
    });
  });

  it("uses the unified + New Test Case trigger label instead of bare Erstellen", async () => {
    const previousLanguage = i18n.language;
    void i18n.changeLanguage("de");

    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId("create-tc-btn")).toBeInTheDocument();
    });

    expect(screen.getByTestId("create-tc-btn")).toHaveTextContent("+ Neuer Testfall");
    expect(screen.queryByText("Erstellen")).not.toBeInTheDocument();

    void i18n.changeLanguage(previousLanguage);
  });

  // #424 / #402: provenance + scenario markers come from the list payload —
  // no extra per-row request.
  it("renders the AI / unreviewed / off-nominal badges on the row (#424, #402)", async () => {
    const aiCase = {
      ...TEST_CASE,
      origin: "ai_generated" as const,
      reviewed: false,
      scenario_kind: "off_nominal" as const,
    };
    vi.mocked(testcasesApi.listAll).mockResolvedValue([aiCase]);

    renderEditor("/testcases");

    expect(await screen.findByTestId(`tc-row-ai-badge-${TEST_CASE.id}`)).toBeInTheDocument();
    expect(screen.getByTestId(`tc-row-unreviewed-badge-${TEST_CASE.id}`)).toBeInTheDocument();
    expect(screen.getByTestId(`tc-row-offnominal-badge-${TEST_CASE.id}`)).toBeInTheDocument();
  });

  it("leaves legacy and manual rows unbadged (#424 grandfathering)", async () => {
    vi.mocked(testcasesApi.listAll).mockResolvedValue([
      { ...TEST_CASE, origin: "unknown" as const, reviewed: false },
    ]);

    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId(`tc-row-${TEST_CASE.id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId(`tc-row-ai-badge-${TEST_CASE.id}`)).toBeNull();
    expect(screen.queryByTestId(`tc-row-unreviewed-badge-${TEST_CASE.id}`)).toBeNull();
    expect(screen.queryByTestId(`tc-row-offnominal-badge-${TEST_CASE.id}`)).toBeNull();
  });

  // #399 / D7: the drift badge lives in the editor header (one membership
  // lookup for the open artifact), never in the list rows.
  it("renders the baseline drift badge + CR shortcut in the editor header (#399)", async () => {
    vi.mocked(apiClient.get).mockImplementation((path?: string) => {
      if (path === "/auth/me/") {
        return Promise.resolve({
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
        });
      }
      if (path?.includes("/baseline-membership/")) {
        return Promise.resolve({
          artifact_id: TEST_CASE.id,
          drifted: true,
          memberships: [
            {
              baseline_id: "b-1",
              baseline_name: "Release 1.8",
              scope: "project",
              baselined_at: "2026-09-01T10:00:00Z",
              baselined_version: 3,
              current_version: 4,
              drifted: true,
              drift_known: true,
            },
          ],
        });
      }
      return Promise.resolve({});
    });

    renderEditor(`/testcases/${TEST_CASE.id}`);

    expect(await screen.findByTestId("baseline-drift-badge")).toBeInTheDocument();
    expect(screen.getByTestId("raise-cr-from-drift")).toBeInTheDocument();
  });

  // #399 (MAJOR-1): the membership lookup and the CR shortcut must key on the
  // BACKING Artifact id, never on the TestCase entity pk. The get-mock matches
  // the *exact* path on purpose: a `path.includes("/baseline-membership/")`
  // branch would answer for either id and hide precisely this bug.
  it("binds the drift lookup and CR prefill to artifact_id, not the entity pk (#399)", async () => {
    const ARTIFACT_ID = "art-tc-001";
    const withArtifact = { ...TEST_CASE, artifact_id: ARTIFACT_ID };
    vi.mocked(testcasesApi.listAll).mockResolvedValue([withArtifact]);
    vi.mocked(testcasesApi.get).mockResolvedValue(withArtifact);

    const membershipPath = `/artifacts/${ARTIFACT_ID}/baseline-membership/`;
    const entityPath = `/artifacts/${TEST_CASE.id}/baseline-membership/`;
    const requestedPaths: string[] = [];

    vi.mocked(apiClient.get).mockImplementation((path?: string) => {
      requestedPaths.push(String(path));
      if (path === "/auth/me/") {
        return Promise.resolve({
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
        });
      }
      if (path === membershipPath) {
        return Promise.resolve({
          artifact_id: ARTIFACT_ID,
          drifted: true,
          memberships: [
            {
              baseline_id: "b-1",
              baseline_name: "Release 1.8",
              scope: "project",
              baselined_at: "2026-09-01T10:00:00Z",
              baselined_version: 3,
              current_version: 4,
              drifted: true,
              drift_known: true,
            },
          ],
        });
      }
      return Promise.resolve({});
    });

    renderEditor(`/testcases/${TEST_CASE.id}`);

    expect(await screen.findByTestId("baseline-drift-badge")).toBeInTheDocument();
    expect(requestedPaths).toContain(membershipPath);
    expect(requestedPaths).not.toContain(entityPath);

    await userEvent.click(screen.getByTestId("raise-cr-from-drift"));

    expect(apiClient.post).toHaveBeenCalledWith(
      "/change-requests/",
      expect.objectContaining({ affected_item_ids: [ARTIFACT_ID] })
    );
  });
});

// ---------------------------------------------------------------------------
// #1762 / M2 — the tabbed inspector replaces the stacked sidebar on this route
// ---------------------------------------------------------------------------

describe("TestCaseEditors — inspector shell mount (#1762 M2)", () => {
  // The shared fixture deliberately has no `artifact_id` (the T-C3-1 suite
  // pins the "no artifact id ⇒ entity id fallback" half of the same contract),
  // so the M2 assertions use an explicit payload with both ids.
  const TC_WITH_ARTIFACT = {
    ...TEST_CASE,
    uid: "TC-1",
    artifact_id: "art-tc-001",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(testcasesApi.list).mockResolvedValue({
      results: [TC_WITH_ARTIFACT],
      count: 1,
      next: null,
      previous: null,
    } as any);
    vi.mocked(testcasesApi.listAll).mockResolvedValue([TC_WITH_ARTIFACT] as any);
    vi.mocked(testcasesApi.get).mockResolvedValue(TC_WITH_ARTIFACT as any);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as any);
  });

  it("mounts InspectorShell with both id spaces and only the documented props", async () => {
    renderEditor(`/testcases/${TEST_CASE.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });

    expect(screen.getAllByTestId("artifact-inspector")).toHaveLength(1);
    expect(inspectorProbe.lastShell).toMatchObject({
      kind: "testCase",
      entityId: TEST_CASE.id,
      artifactPk: TC_WITH_ARTIFACT.artifact_id,
      hasCoveredRef: true,
      hasOnShowInSpine: true,
    });
    expect(inspectorProbe.lastShell?.unknownProps).toEqual([]);
  });

  it("requests comments for the backing Artifact UUID, never the entity id", async () => {
    inspectorProbe.renderRealComments = true;
    try {
      renderEditor(`/testcases/${TEST_CASE.id}`);

      await waitFor(() =>
        expect(commentsApi.list).toHaveBeenCalledWith(TC_WITH_ARTIFACT.artifact_id)
      );
      expect(commentsApi.list).not.toHaveBeenCalledWith(TEST_CASE.id);
    } finally {
      inspectorProbe.renderRealComments = false;
    }
  });

  it("shows the artifact id and workflow status in the detail head (DoD 2)", async () => {
    renderEditor(`/testcases/${TEST_CASE.id}`);

    const head = await screen.findByTestId("tc-artifact-head");
    expect(head).toHaveTextContent(TC_WITH_ARTIFACT.uid);
    // #2116: the badge renders the translated label, never the raw API value.
    const statusBadge = screen.getByTestId("tc-detail-status");
    expect(statusBadge).toHaveTextContent(getWorkflowStatusLabel(TEST_CASE.status, i18n.t));
    expect(statusBadge).not.toHaveTextContent(TEST_CASE.status);
  });

  it("uses the concept split layout with the trace footer as a sibling (DoD 6)", async () => {
    renderEditor(`/testcases/${TEST_CASE.id}`);

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-divider")).not.toBeInTheDocument();
  });
});

describe("TestCaseEditors — include_deleted reveals outdated test cases (D6)", () => {
  const OUTDATED_TC = {
    ...TEST_CASE,
    id: "tc-outdated-1",
    title: "Retired test case",
    status: "Deprecated",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(testcasesApi.get).mockResolvedValue(TEST_CASE as never);
    vi.mocked(testcasesApi.listAll).mockImplementation(
      async (_ws: string, includeDeleted?: boolean) =>
        (includeDeleted ? [TEST_CASE, OUTDATED_TC] : [TEST_CASE]) as never
    );
  });

  it("reveals and badges the outdated test case only after the toggle is on", async () => {
    renderEditor("/testcases");

    await waitFor(() => {
      expect(screen.getByTestId(`tc-row-${TEST_CASE.id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("tc-row-tc-outdated-1")).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByTestId("tc-list-include-deleted"));

    await waitFor(() => {
      // #2514: the list walk reports every arriving page through the third
      // argument, so the assertion pins the first two and allows the callback.
      expect(testcasesApi.listAll).toHaveBeenCalledWith("ws-001", true, expect.any(Function));
    });
    await waitFor(() => {
      expect(screen.getByTestId("tc-row-tc-outdated-1")).toBeInTheDocument();
    });
    expect(screen.getByTestId("tc-row-tc-outdated-1-outdated")).toBeInTheDocument();
  });
});

/**
 * Plan C T-C3-1 (PR-C10, ENT-C1 = B): the TestCase detail area gets the shared
 * TraceLinkPanel — same guard and prop shape as `RiskEditors.tsx`
 * (`{item && activeWorkspace && <TraceLinkPanel … />}`), placed before the form
 * as the task prescribes (Risk/ADR render it after theirs). The inspector's
 * Links tab is derived from `kind`; these tests pin the detail-area list.
 */
describe("TestCaseEditors — trace-link list in the detail area (T-C3-1)", () => {
  const REQ_ARTIFACT_ID = "req-artifact-777";
  const VERIFIES_LINK_ID = "tc-verifies-link-1";
  const VERIFIES_LINK = {
    id: VERIFIES_LINK_ID,
    source_id: TEST_CASE.id,
    target_id: REQ_ARTIFACT_ID,
    link_type: "verifies",
    version: 1,
    created_at: "2026-01-01T00:00:00Z",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(testcasesApi.list).mockResolvedValue({
      results: [TEST_CASE],
      count: 1,
      next: null,
      previous: null,
    });
    vi.mocked(testcasesApi.listAll).mockResolvedValue([TEST_CASE]);
    vi.mocked(testcasesApi.get).mockResolvedValue(TEST_CASE);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [VERIFIES_LINK],
    } as never);
  });

  it("renders the verifies link with its type label and a delete affordance", async () => {
    renderEditor(`/testcases/${TEST_CASE.id}`);

    // The 'verifies' link-type badge is visible …
    expect(await screen.findByTestId("trace-type-verifies")).toBeInTheDocument();
    // … and carries the per-link delete affordance.
    expect(screen.getByTestId(`trace-link-delete-${VERIFIES_LINK_ID}`)).toBeInTheDocument();

    // Queried for the open test case on the workspace from the context.
    expect(tracelinksApi.listForArtifact).toHaveBeenCalledWith("ws-001", TEST_CASE.id);
  });

  // #399 lesson, same trap one level up: trace links live in the Artifact id
  // space, so once the read path exposes `artifact_id` it — not the TestCase
  // entity pk — must be the id the panel queries with, or the list is silently
  // empty for exactly the artifacts that carry one.
  it("queries trace links with the backing artifact_id when the payload has one", async () => {
    const ARTIFACT_ID = "art-tc-001";
    const withArtifact = { ...TEST_CASE, artifact_id: ARTIFACT_ID };
    vi.mocked(testcasesApi.listAll).mockResolvedValue([withArtifact]);
    vi.mocked(testcasesApi.get).mockResolvedValue(withArtifact);

    renderEditor(`/testcases/${TEST_CASE.id}`);

    await waitFor(() => {
      expect(tracelinksApi.listForArtifact).toHaveBeenCalledWith("ws-001", ARTIFACT_ID);
    });
    expect(tracelinksApi.listForArtifact).not.toHaveBeenCalledWith("ws-001", TEST_CASE.id);
  });
});

// Task 5 (Schnitt 2b): the derivation chain moved into the footer. Pin one
// footer as a SplitView sibling, an empty spine slot, zero chain RPCs while
// hidden, and the D2b status quo (footer + inspector both show link views).
describe("TestCaseEditors — Task 5 trace footer host migration", () => {
  const selectedPath = `/testcases/${TEST_CASE.id}`;

  beforeEach(() => {
    // The preceding describe left `listForArtifact` returning a link, which
    // makes TraceLinkPanel call `traceabilityApi.resolve` via artifactRefs —
    // independent of the footer. Reset to "no links" so the zero-RPC
    // assertion isolates the chain hook (which lives inside the footer).
    vi.clearAllMocks();
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as never);
  });
  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "testcases"].join(".");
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
