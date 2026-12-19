/**
 * ARCH-L1-001 ReactFrontend — ArchitectureEditors unit test.
 *
 * leaf_id: COMP-RF-004 (ArchitectureEditors)
 * req_id:  REQ-L2-RF-004 (Architecture-Editor),
 *          REQ-L3-RF004-001 (CRUD — all fields visible and editable),
 *          REQ-L3-RF004-002 (Markdown-Description-Editing)
 *
 * Acceptance criterion (REQ-L2-RF-004 AC):
 *   Unit-Test: Render ArchitectureEditor with Mock-ArchitectureElement →
 *   alle Felder sichtbar und editierbar.
 *
 * REST mocked: architectureApi.list, architectureApi.update, tracelinksApi.listForArtifact
 */

import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import "../i18n/index";
import { i18n } from "../i18n/index";

// ---------------------------------------------------------------------------
// Mock API modules
// ---------------------------------------------------------------------------

vi.mock("../api/client", async (importActual) => ({
  ...(await importActual<typeof import("../api/client")>()),
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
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
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock("../api/architecture", () => ({
  architectureApi: {
    list: vi.fn(),
    listAll: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    get: vi.fn(),
    reparent: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
  },
}));

vi.mock("../api/artifacts", () => ({
  artifactsApi: {
    move: vi.fn(),
  },
}));

vi.mock("../api/tracelinks", () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi.fn(),
    create: vi.fn(),
    delete: vi.fn(),
    // The footer's chain hook composes the chain from two neighbourhood
    // queries (UI concept ch. 5). Empty results are the correct fixture
    // here: this spec is about the editor fields, not about the chain.
    impact: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/traceability", () => ({
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/requirements", () => ({
  requirementsApi: {
    list: vi.fn().mockResolvedValue({ results: [], count: 0 }),
    listAll: vi.fn().mockResolvedValue([]),
    get: vi.fn(),
  },
}));

// #1763: comments are keyed on the backing Artifact UUID. Stubbing the module
// keeps that request observable instead of letting it fall through to the
// shared apiClient mock.
vi.mock("../api/comments", () => ({
  commentsApi: {
    list: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    resolve: vi.fn(),
    remove: vi.fn(),
  },
}));

// #1762/M3: the route mounts the tabbed InspectorShell. The stub keeps the
// mount contract observable (both id spaces, the `inert` bracket's
// `coveredRef`, the spine jump, only the documented props) and renders the
// REAL CommentPanel when `renderRealComments` is set, so the comments request
// URL stays assertable.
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

// Task 23 (traceability-semantik): CreateTraceLinkDialog (mounted inside
// TraceLinkPanel, which this tree pulls in transitively) now reads the
// link-type catalog via useLinkTypes() — needs a provider-free mock here,
// same as every other non-dialog-focused test that renders it incidentally.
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

// Task 24 (attribute-definition): ArchitectureEditors now renders
// ArchitectureArtifactForm, which resolves its field set from the
// attribute-definition API instead of hardcoding fields. Without this mock
// the generic `apiClient.get` stub above resolves to `{}` (no `.attributes`),
// so the form renders zero fields — every test below that looks for a form
// field would fail for a reason unrelated to what it is testing. Shape
// mirrors a real bootstrapped ArchitectureElement definition
// (`introspect_core_attributes`, live-verified via the Task 24 implementer
// report).
vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getWorkspace: vi.fn() },
}));

vi.mock("../api/workflow-transitions", () => ({
  workflowTransitionsApi: { getTransitions: vi.fn(), transition: vi.fn() },
}));

// #2225: the Status filter's option set comes from the workspace's live
// workflow definition, not from a hardcoded lifecycle list.
vi.mock("../api/workflows", () => ({
  workflowsApi: {
    getDefinition: vi.fn().mockResolvedValue({
      item_type: "ArchitectureElement",
      preset: "architecture_default",
      initial_state: "draft",
      initialized: true,
      states: ["draft", "in_review", "approved", "released", "deprecated"],
      transitions: [],
    }),
    getGraph: vi.fn(),
  },
}));

// Must import AFTER vi.mock
import ArchitectureEditors from "../components/ArchitectureEditors/ArchitectureEditors";
import { architectureApi } from "../api/architecture";
import { artifactsApi } from "../api/artifacts";
import { tracelinksApi } from "../api/tracelinks";
import { traceabilityApi } from "../api/traceability";
import { setTraceFooterVisible } from "../hooks/useTraceFooterVisible";
import { requirementsApi } from "../api/requirements";
import { commentsApi } from "../api/comments";
import { attributeDefinitionsApi } from "../api/attribute-definitions";
import { workflowTransitionsApi } from "../api/workflow-transitions";
import { AuthProvider } from "../context/AuthContext";
import { WorkspaceProvider } from "../context/WorkspaceContext";
import { ThemeProvider } from "../context/ThemeContext";
import type { ArchitectureElement } from "../types";

// jsdom in this test runtime does not provide window.localStorage (Node's
// --localstorage-file experimental flag is not set), which ThemeProvider
// (now a WorkspaceProvider dependency, #568 phase 1) reads synchronously on
// mount. Polyfill a minimal in-memory implementation so it does not throw.
function installLocalStorageStub(): void {
  const store = new Map<string, string>();
  Object.defineProperty(window, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
  });
}
installLocalStorageStub();

beforeEach(() => {
  vi.mocked(workflowTransitionsApi.getTransitions).mockResolvedValue({
    current_state: "approved",
    states: ["approved", "deprecated"],
    allowed_transitions: [
      { target_state: "deprecated", requires_change_reason: false, signature_gate: false },
    ],
    proposed_by: null,
  });
});

// ---------------------------------------------------------------------------
// Mock data
// ---------------------------------------------------------------------------

const MOCK_ELEMENT = {
  id: "arch-001",
  workspace_id: "ws-001",
  title: "AuthService",
  description: "## Auth\nHandles authentication.",
  element_type: "component",
  // DoD 2: the artifact head shows identity + workflow status. `uid` is the
  // readable identity; `status` is the workflow state the serializer mixin
  // projects (Epic #934 WS1).
  uid: "ARCH-001",
  status: "Entwurf",
  level: 1,
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

// Task 24: minimal-but-realistic ArchitectureElement attribute definition
// (subset of `introspect_core_attributes("ArchitectureElement", "standard")`,
// live-verified) — just enough for ArchitectureArtifactForm to render the
// fields these tests assert on.
function archAttr(over: Record<string, unknown>) {
  return {
    kind: "core",
    widget_key: null,
    fields: [],
    options: [],
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "general",
    order: 1,
    label: { de: "", en: "" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: true,
    audience: "basic",
    ...over,
  };
}
const ARCH_DEFINITION = {
  item_type: "ArchitectureElement",
  preset: "standard",
  is_customized: false,
  version: 1,
  attributes: [
    archAttr({ name: "title", type: "text", required: true, order: 1 }),
    archAttr({ name: "element_type", type: "text", order: 2 }),
  ],
};

// ---------------------------------------------------------------------------
// Render helper
// ---------------------------------------------------------------------------

function renderEditor(elementId?: string): ReturnType<typeof render> {
  sessionStorage.setItem("reqflow_token", "test-token");

  const path = elementId ? `/architecture/${elementId}` : "/architecture";

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <Routes>
                <Route path="/architecture" element={<ArchitectureEditors />} />
                <Route path="/architecture/:id" element={<ArchitectureEditors />} />
              </Routes>
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("ArchitectureEditors (COMP-RF-004 / REQ-L2-RF-004)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    // Default mock implementations
    vi.mocked(architectureApi.list).mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [MOCK_ELEMENT],
    });

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [MOCK_ELEMENT],
      count: 1,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([MOCK_ELEMENT] as any);

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
    });
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);

    vi.mocked(architectureApi.get).mockResolvedValue(MOCK_ELEMENT);
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue(ARCH_DEFINITION as any);

    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("renders element list with mock element", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByText("AuthService")).toBeInTheDocument();
    });
  });

  it("renders all editable fields when element is selected (REQ-L3-RF004-001 AC)", async () => {
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      // Title field
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
      // Element-type autocomplete input (REQ-006 / D5: free text, not a fixed dropdown)
      expect(screen.getByTestId("artifact-field-element_type")).toBeInTheDocument();
      // Save button
      expect(screen.getByTestId("artifact-form-save")).toBeInTheDocument();
      // Deprecate button
      expect(screen.getByTestId("artifact-form-deprecate")).toBeInTheDocument();
    });

    // Title field should display mock element title
    const titleInput = screen.getByTestId("artifact-field-title") as HTMLInputElement;
    expect(titleInput.value).toBe("AuthService");

    // Element type should be set to "component"
    const typeInput = screen.getByTestId("artifact-field-element_type") as HTMLInputElement;
    expect(typeInput.value).toBe("component");
  });

  it("can change element type via free-text autocomplete (REQ-006 / D5 — Type-Auswahl)", async () => {
    const user = userEvent.setup();
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-element_type")).toBeInTheDocument();
    });

    const typeInput = screen.getByTestId("artifact-field-element_type") as HTMLInputElement;
    await user.clear(typeInput);
    await user.type(typeInput, "subsystem");
    expect(typeInput.value).toBe("subsystem");
  });

  it("allows entering a brand-new element type not present in the workspace (REQ-006 / D5)", async () => {
    const user = userEvent.setup();
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-element_type")).toBeInTheDocument();
    });

    const typeInput = screen.getByTestId("artifact-field-element_type") as HTMLInputElement;
    await user.clear(typeInput);
    await user.type(typeInput, "Actor");
    expect(typeInput.value).toBe("Actor");
  });

  it("calls architectureApi.update on save (REQ-L3-RF004-001 — Update)", async () => {
    const user = userEvent.setup();

    vi.mocked(architectureApi.update).mockResolvedValue({
      ...MOCK_ELEMENT,
      title: "AuthService Updated",
    });

    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });

    const titleInput = screen.getByTestId("artifact-field-title");
    await user.clear(titleInput);
    await user.type(titleInput, "AuthService Updated");

    const saveBtn = screen.getByTestId("artifact-form-save");
    await user.click(saveBtn);

    await waitFor(() => {
      expect(architectureApi.update).toHaveBeenCalledWith(
        MOCK_ELEMENT.id,
        expect.objectContaining({ title: "AuthService Updated" })
      );
    });
  });

  it("shows the deprecate confirmation dialog before marking outdated (ADR-L3-RF-008)", async () => {
    const user = userEvent.setup();
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-form-deprecate")).toBeInTheDocument();
    });

    await user.click(screen.getByTestId("artifact-form-deprecate"));

    // Dialog should appear
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByTestId("artifact-form-deprecate-confirm")).toBeInTheDocument();
  });

  // #1762/M3: the route moved from SplitView's legacy contract (left/right
  // panels + drag divider) to the concept contract (`list`/`detail`/`spine`).
  // The approved contract has no divider; the spine is its own flex zone.
  it("uses the concept split layout with the trace footer as a sibling (M3, DoD 6)", async () => {
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-divider")).not.toBeInTheDocument();
    // The 250 px list floor from M3-3 (the detail floor is 448 px and is
    // applied by the same `minWidths` pair).
    expect(screen.getByTestId("splitview-list")).toHaveStyle({ minWidth: "250px" });
    expect(screen.getByTestId("splitview-detail")).toHaveStyle({ minWidth: "448px" });
  });

  // -------------------------------------------------------------------------
  // #1762/M3 — the tabbed inspector replaces the stacked sidebar on this route
  // -------------------------------------------------------------------------

  it("mounts InspectorShell with both id spaces and only the documented props", async () => {
    const ELEMENT = { ...MOCK_ELEMENT, artifact_id: "art-arch-001" };
    vi.mocked(architectureApi.listAll).mockResolvedValue([ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(ELEMENT as any);

    renderEditor(ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });

    expect(screen.getAllByTestId("artifact-inspector")).toHaveLength(1);
    expect(inspectorProbe.lastShell).toMatchObject({
      kind: "architecture",
      entityId: ELEMENT.id,
      artifactPk: ELEMENT.artifact_id,
      hasCoveredRef: true,
      hasOnShowInSpine: true,
    });
    // The tabbed shell derives its tab matrix from `kind`, so the removed
    // route-level trace switch must not reappear as a prop.
    expect(inspectorProbe.lastShell?.unknownProps).toEqual([]);
  });

  it("passes artifactPk=null when the element publishes no backing Artifact UUID", async () => {
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });
    expect(inspectorProbe.lastShell?.artifactPk).toBeNull();
  });

  it("shows the artifact id and workflow status in the detail head (DoD 2)", async () => {
    renderEditor(MOCK_ELEMENT.id);

    const head = await screen.findByTestId("arch-artifact-head");
    expect(head).toHaveTextContent(MOCK_ELEMENT.uid);
    expect(screen.getByTestId("arch-detail-status")).toHaveTextContent(MOCK_ELEMENT.status);
  });

  // -------------------------------------------------------------------------
  // #1763 — inspector comments are keyed on the backing Artifact UUID
  // -------------------------------------------------------------------------

  it("hands the backing Artifact UUID to the comments API, not the element id (#1763)", async () => {
    const ELEMENT = {
      ...MOCK_ELEMENT,
      id: "arch-entity-77",
      artifact_id: "art-arch-77",
    };
    vi.mocked(architectureApi.listAll).mockResolvedValue([ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(ELEMENT as any);

    // The shell's comments tab fetches on activation; the probe renders the
    // real CommentPanel for the duration of this test, so the request URL is
    // observable without driving the tab strip.
    inspectorProbe.renderRealComments = true;
    try {
      renderEditor(ELEMENT.id);

      await waitFor(() => expect(commentsApi.list).toHaveBeenCalledWith("art-arch-77"));
      // The entity id must never reach the comments route — that swap was the
      // 404 this test pins.
      expect(commentsApi.list).not.toHaveBeenCalledWith("arch-entity-77");
    } finally {
      inspectorProbe.renderRealComments = false;
    }
  });

  // ---------------------------------------------------------------------
  // Task 4.4 — Virtualisierung überall (REQ-091)
  // ---------------------------------------------------------------------
  describe("virtualization (Task 4.4)", () => {
    // jsdom does not run layout, so the WorkspaceTree scroll container's
    // intrinsic box size is always 0 and @tanstack/react-virtual would
    // compute an empty visible range. Patch a realistic container size (same
    // technique as workspace-tree.test.tsx's "real container size" block) so
    // the assertions exercise an actual windowed render. Both `offset*` and
    // `client*` are stubbed: virtual-core changed its measurement source to
    // `clientWidth`/`clientHeight` in 3.19.
    let offsetHeightSpy: ReturnType<typeof vi.spyOn>;
    let offsetWidthSpy: ReturnType<typeof vi.spyOn>;
    let clientHeightSpy: ReturnType<typeof vi.spyOn>;
    let clientWidthSpy: ReturnType<typeof vi.spyOn>;

    beforeEach(() => {
      offsetHeightSpy = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(340);
      offsetWidthSpy = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(800);
      clientHeightSpy = vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(340);
      clientWidthSpy = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(800);
    });

    afterEach(() => {
      offsetHeightSpy.mockRestore();
      offsetWidthSpy.mockRestore();
      clientHeightSpy.mockRestore();
      clientWidthSpy.mockRestore();
    });

    it("mounts far fewer DOM tree rows than elements when the list is large (500 elements)", async () => {
      const LARGE_ELEMENTS = Array.from({ length: 500 }, (_, i) => ({
        ...MOCK_ELEMENT,
        id: `arch-${i}`,
        title: `Element ${i}`,
      }));
      vi.mocked(architectureApi.listAll).mockResolvedValue(LARGE_ELEMENTS as any);

      renderEditor();

      await waitFor(() => {
        expect(screen.getByTestId("arch-tree")).toBeInTheDocument();
      });

      // The WorkspaceTree windows the 500 rows down to a small on-screen
      // subset instead of mounting one DOM row per element.
      await waitFor(() => {
        const rows = screen.queryAllByRole("treeitem");
        expect(rows.length).toBeGreaterThan(0);
        expect(rows.length).toBeLessThan(LARGE_ELEMENTS.length);
      });

      // The last element is far outside the initial window.
      expect(screen.queryByTestId("arch-tree-node-arch-499")).not.toBeInTheDocument();
    });
  });
});

// ---------------------------------------------------------------------------
// GitHub #340 — same swallow-the-rejection defect as RequirementEditors
// ---------------------------------------------------------------------------

describe("ArchitectureEditors — server validation errors are visible (#340)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [MOCK_ELEMENT],
      count: 1,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([MOCK_ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(MOCK_ELEMENT as any);
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("renders the server's rejection reason when a create is refused", async () => {
    vi.mocked(architectureApi.create).mockRejectedValueOnce({
      error: {
        code: "VALIDATION_ERROR",
        message: "Validation failed.",
        details: [
          {
            field: "title",
            errors: [
              "contains disallowed content: HTML markup is not permitted in free-text fields.",
            ],
          },
        ],
      },
    });
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-arch-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-arch-btn"));
    await user.type(screen.getByTestId("arch-new-title-input"), "<script>alert(1)</script>");
    await user.click(screen.getByTestId("arch-new-save-btn"));

    const alert = await screen.findByTestId("arch-action-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("HTML markup is not permitted in free-text fields.");
  });
});

/**
 * BUG-11 (Systemaudit 2026-08-18, §4, Mittel) — the quick create form only
 * had a title input; `description` is an ordinary architectureApi.create()
 * field the backend already accepts but had no editor here.
 */
describe("ArchitectureEditors — create form has a description field (BUG-11)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [MOCK_ELEMENT],
      count: 1,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([MOCK_ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(MOCK_ELEMENT as any);
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("sends the typed description alongside the title on create", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce({
      ...MOCK_ELEMENT,
      id: "arch-new",
    } as any);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-arch-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-arch-btn"));
    await user.type(screen.getByTestId("arch-new-title-input"), "New Element");
    await user.type(screen.getByTestId("arch-new-description-input"), "Some description");
    await user.click(screen.getByTestId("arch-new-save-btn"));

    await waitFor(() =>
      expect(architectureApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "New Element",
          description: "Some description",
        })
      )
    );
  });
});

// ---------------------------------------------------------------------------
// GitHub #2353 — the create dialog offers element_type and an optional parent
// ---------------------------------------------------------------------------

describe("ArchitectureEditors — create dialog type and parent (#2353)", () => {
  const CHILD_ELEMENT = {
    ...MOCK_ELEMENT,
    id: "arch-002",
    title: "TokenStore",
    uid: "ARCH-002",
    parent_id: "arch-001",
    level: 2,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [MOCK_ELEMENT, CHILD_ELEMENT] as unknown as ArchitectureElement[],
      count: 2,
      next: null,
      previous: null,
    });
    vi.mocked(architectureApi.listAll).mockResolvedValue([
      MOCK_ELEMENT,
      CHILD_ELEMENT,
    ] as unknown as ArchitectureElement[]);
    vi.mocked(architectureApi.get).mockResolvedValue(
      MOCK_ELEMENT as unknown as ArchitectureElement
    );
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
      next: null,
      previous: null,
    });
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  async function openCreateDialog(): Promise<void> {
    renderEditor();
    await waitFor(() => expect(screen.getByTestId("create-arch-btn")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("create-arch-btn"));
  }

  it("sends the chosen element type and parent to architectureApi.create", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce({
      ...MOCK_ELEMENT,
      id: "arch-new",
    } as unknown as ArchitectureElement);
    const user = userEvent.setup();
    await openCreateDialog();

    await user.selectOptions(screen.getByTestId("arch-new-type-select"), "function");
    await user.selectOptions(screen.getByTestId("arch-new-parent-select"), "arch-002");
    await user.type(screen.getByTestId("arch-new-title-input"), "New function");
    await user.click(screen.getByTestId("arch-new-save-btn"));

    await waitFor(() =>
      expect(architectureApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          element_type: "function",
          parent_id: "arch-002",
        })
      )
    );
  });

  it("keeps the old defaults when nothing is chosen: component, no parent_id", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce({
      ...MOCK_ELEMENT,
      id: "arch-new",
    } as unknown as ArchitectureElement);
    const user = userEvent.setup();
    await openCreateDialog();

    expect(screen.getByTestId("arch-new-type-select")).toHaveValue("component");
    expect(screen.getByTestId("arch-new-parent-select")).toHaveValue("");

    await user.type(screen.getByTestId("arch-new-title-input"), "New element");
    await user.click(screen.getByTestId("arch-new-save-btn"));

    await waitFor(() => expect(architectureApi.create).toHaveBeenCalled());
    const payload = vi.mocked(architectureApi.create).mock.calls[0]![0];
    expect(payload.element_type).toBe("component");
    expect(payload.parent_id).toBeUndefined();
  });

  it("lists the workspace elements in the parent picker and filters them", async () => {
    const user = userEvent.setup();
    await openCreateDialog();

    const select = screen.getByTestId("arch-new-parent-select");
    expect(within(select).getByRole("option", { name: /AuthService/ })).toBeInTheDocument();
    expect(within(select).getByRole("option", { name: /TokenStore/ })).toBeInTheDocument();

    await user.type(screen.getByTestId("arch-new-parent-filter"), "token");

    expect(within(select).queryByRole("option", { name: /AuthService/ })).not.toBeInTheDocument();
    expect(within(select).getByRole("option", { name: /TokenStore/ })).toBeInTheDocument();
  });

  it("resets type and parent when the dialog is reopened", async () => {
    const user = userEvent.setup();
    await openCreateDialog();

    await user.selectOptions(screen.getByTestId("arch-new-type-select"), "function");
    await user.selectOptions(screen.getByTestId("arch-new-parent-select"), "arch-002");
    await user.click(screen.getByTestId("arch-new-cancel-btn"));

    fireEvent.click(screen.getByTestId("create-arch-btn"));

    expect(screen.getByTestId("arch-new-type-select")).toHaveValue("component");
    expect(screen.getByTestId("arch-new-parent-select")).toHaveValue("");
  });

  it("lets the tree's '+ child' parent win over the dialog's selection", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce({
      ...MOCK_ELEMENT,
      id: "arch-new",
    } as unknown as ArchitectureElement);
    const user = userEvent.setup();
    await openCreateDialog();

    await user.selectOptions(screen.getByTestId("arch-new-parent-select"), "arch-002");
    fireEvent.click(await screen.findByTestId("arch-tree-add-child-arch-001"));

    await waitFor(() =>
      expect(architectureApi.create).toHaveBeenCalledWith(
        expect.objectContaining({ parent_id: "arch-001" })
      )
    );
  });
});

// ---------------------------------------------------------------------------
// Drag & drop reparenting of the decomposition hierarchy.
//
// Reinstated by user decision 2026-08-15, reversing the "won't do" note that
// had sat on the tree since 2026-07-13. The tree itself only reports the drop;
// the PATCH and the error handling live here, sharing the list-level error
// banner with create/delete (#340).
// ---------------------------------------------------------------------------

describe("ArchitectureEditors — drag & drop reparenting", () => {
  const ROOT_ELEMENT = { ...MOCK_ELEMENT, id: "arch-001", title: "AuthService" };
  const SECOND_ELEMENT = {
    ...MOCK_ELEMENT,
    id: "arch-002",
    title: "TokenStore",
    parent_id: null,
  };

  /** Minimal DataTransfer stand-in — jsdom ships none. */
  function makeDataTransfer(): {
    setData: (format: string, value: string) => void;
    getData: (format: string) => string;
    dropEffect: string;
    effectAllowed: string;
  } {
    const store: Record<string, string> = {};
    return {
      setData: (format, value) => {
        store[format] = value;
      },
      getData: (format) => store[format] ?? "",
      dropEffect: "",
      effectAllowed: "",
    };
  }

  async function dragElementOnto(fromId: string, toId: string): Promise<void> {
    const from = await screen.findByTestId(`arch-tree-node-${fromId}`);
    const to = await screen.findByTestId(`arch-tree-node-${toId}`);
    const dataTransfer = makeDataTransfer();
    fireEvent.dragStart(from, { dataTransfer });
    fireEvent.dragOver(to, { dataTransfer });
    fireEvent.drop(to, { dataTransfer });
  }

  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [ROOT_ELEMENT, SECOND_ELEMENT],
      count: 2,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([ROOT_ELEMENT, SECOND_ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(ROOT_ELEMENT as any);
    vi.mocked(artifactsApi.move).mockResolvedValue(SECOND_ELEMENT as any);
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("PATCHes the new parent when an element is dropped onto another", async () => {
    renderEditor();

    await dragElementOnto("arch-002", "arch-001");

    await waitFor(() =>
      expect(artifactsApi.move).toHaveBeenCalledWith("arch-002", {
        parent_id: "arch-001",
      })
    );
  });

  it("detaches an element to root level when dropped on the root dropzone", async () => {
    // A child element, so that a drop on the root zone is a real change.
    const CHILD = { ...MOCK_ELEMENT, id: "arch-003", title: "SessionCache", parent_id: "arch-001" };
    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [ROOT_ELEMENT, CHILD],
      count: 2,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([ROOT_ELEMENT, CHILD] as any);

    renderEditor();

    const child = await screen.findByTestId("arch-tree-node-arch-003");
    const dataTransfer = makeDataTransfer();
    fireEvent.dragStart(child, { dataTransfer });

    const dropzone = await screen.findByTestId("arch-tree-root-dropzone");
    fireEvent.dragOver(dropzone, { dataTransfer });
    fireEvent.drop(dropzone, { dataTransfer });

    await waitFor(() =>
      expect(artifactsApi.move).toHaveBeenCalledWith("arch-003", {
        parent_id: null,
      })
    );
  });

  it("shows the server's reason inline when the reparent is refused", async () => {
    // The backend owns the hierarchy invariant (cycles, depth); the tree
    // forwards such drops deliberately instead of second-guessing it.
    vi.mocked(artifactsApi.move).mockRejectedValueOnce({
      error: {
        code: "VALIDATION_ERROR",
        message: "Validation failed.",
        details: [
          {
            field: "parent_id",
            errors: ["would create a cycle in the architecture hierarchy."],
          },
        ],
      },
    });

    renderEditor();

    await dragElementOnto("arch-002", "arch-001");

    const alert = await screen.findByTestId("arch-action-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("would create a cycle in the architecture hierarchy.");
  });

  it("does not call the API when an element is dropped on itself", async () => {
    renderEditor();

    await dragElementOnto("arch-002", "arch-002");

    expect(artifactsApi.move).not.toHaveBeenCalled();
  });

  it("does not call the API when an element is dropped on its own descendant", async () => {
    // Matches what the edit form already prevents by filtering descendants out
    // of its parent dropdown. Server-side invariant I1 only runs at
    // Standard/Extended rigor, so a Minimal workspace would otherwise persist
    // the cycle and lose the subtree from the tree view.
    const CHILD = {
      ...MOCK_ELEMENT,
      id: "arch-003",
      title: "SessionCache",
      parent_id: "arch-001",
    };
    const GRANDCHILD = {
      ...MOCK_ELEMENT,
      id: "arch-004",
      title: "CacheEntry",
      parent_id: "arch-003",
    };
    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [ROOT_ELEMENT, CHILD, GRANDCHILD],
      count: 3,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([ROOT_ELEMENT, CHILD, GRANDCHILD] as any);

    renderEditor();

    // arch-003 is collapsed by default (only roots auto-expand).
    const toggle = await screen.findByTestId("arch-tree-toggle-arch-003");
    fireEvent.click(toggle);

    await dragElementOnto("arch-001", "arch-004");

    expect(artifactsApi.move).not.toHaveBeenCalled();
  });

  it("uses the unified + New Architecture Element trigger label instead of bare Erstellen", async () => {
    const previousLanguage = i18n.language;
    void i18n.changeLanguage("de");

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [],
      count: 0,
    } as any);

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("create-arch-btn")).toBeInTheDocument();
    });

    expect(screen.getByTestId("create-arch-btn")).toHaveTextContent("+ Neues Architekturelement");
    expect(screen.queryByText("Erstellen")).not.toBeInTheDocument();

    void i18n.changeLanguage(previousLanguage);
  });
});

/**
 * Issue #955 — the create dialog is modal (`aria-modal="true"`) yet carried no
 * accessible name, and its title input had neither an `id` nor an
 * `aria-label`/`label[for]`, leaving the field nameless for screen readers
 * (WCAG 4.1.2 / 3.3.2).
 *
 * The dialog name comes from the shared <Dialog> primitive (it wires the
 * `title` prop to `aria-labelledby`); this block pins the arch call site to a
 * translated title and to a real label association for the title field.
 */
describe("ArchitectureEditors — create dialog a11y (issue #955)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [MOCK_ELEMENT],
      count: 1,
    } as any);
    vi.mocked(architectureApi.listAll).mockResolvedValue([MOCK_ELEMENT] as any);
    vi.mocked(architectureApi.get).mockResolvedValue(MOCK_ELEMENT as any);
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  async function openCreateDialog(): Promise<void> {
    renderEditor();
    await waitFor(() => expect(screen.getByTestId("create-arch-btn")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("create-arch-btn"));
  }

  it("names the create dialog after its translated title", async () => {
    await openCreateDialog();

    expect(
      screen.getByRole("dialog", { name: i18n.t("arch.newElementTitle") })
    ).toBeInTheDocument();
  });

  it("associates the title label with the arch title input", async () => {
    await openCreateDialog();

    const input = screen.getByTestId("arch-new-title-input");
    expect(input).toHaveAttribute("id", "arch-new-title");
    expect(screen.getByLabelText(i18n.t("editor.title"))).toBe(input);
  });

  // #1732 (supersedes the #1595 decision): the Create button is no longer
  // disabled on an empty title. A click validates, the field is marked
  // invalid with a role="alert" message and receives focus.
  it("explains an empty title on click instead of disabling Create (#1732)", async () => {
    const user = userEvent.setup();
    await openCreateDialog();

    const input = screen.getByTestId("arch-new-title-input");
    const save = screen.getByTestId("arch-new-save-btn");
    expect(save).toBeEnabled();

    await user.click(save);

    const alert = await screen.findByTestId("arch-new-title-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent(i18n.t("validation.required"));
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAttribute("aria-describedby", "arch-new-title-error");
    expect(input).toHaveFocus();

    await user.type(input, "Neues Element");

    expect(screen.queryByTestId("arch-new-title-error")).not.toBeInTheDocument();
    expect(input).not.toHaveAttribute("aria-invalid");
    expect(save).toBeEnabled();
  });
});

describe("ArchitectureEditors — include_deleted reveals outdated elements (D6)", () => {
  const OUTDATED_ELEMENT = {
    ...MOCK_ELEMENT,
    id: "arch-outdated-1",
    title: "Retired element",
    lifecycle_status: "outdated",
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(architectureApi.listAll).mockImplementation(
      async (_ws: string, includeDeleted?: boolean) =>
        (includeDeleted ? [MOCK_ELEMENT, OUTDATED_ELEMENT] : [MOCK_ELEMENT]) as any
    );
    vi.mocked(architectureApi.get).mockResolvedValue(MOCK_ELEMENT as any);
    vi.mocked(requirementsApi.list).mockResolvedValue({ results: [], count: 0 } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    } as any);
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue(ARCH_DEFINITION as any);
  });

  it("reveals and badges the outdated element only after the toggle is on", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId(`arch-tree-node-${MOCK_ELEMENT.id}`)).toBeInTheDocument();
    });
    expect(screen.queryByTestId("arch-tree-node-arch-outdated-1")).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByTestId("arch-list-include-deleted"));

    await waitFor(() => {
      // #2225: the third argument is the workflow-status filter (none here, so
      // `undefined`); the soft-delete switch stays the second, independent axis.
      expect(architectureApi.listAll).toHaveBeenCalledWith(expect.any(String), true, undefined);
    });
    await waitFor(() => {
      expect(screen.getByTestId("arch-tree-node-arch-outdated-1")).toBeInTheDocument();
    });
    expect(screen.getByTestId("arch-tree-outdated-arch-outdated-1")).toBeInTheDocument();
  });

  it("#2225 filters by the workflow status (server-side), not by the outdated flag", async () => {
    renderEditor();

    // The option set is the workspace's workflow definition (draft …
    // deprecated) — not the lifecycle values active/outdated the control used
    // to offer.
    const select = await screen.findByTestId("arch-filter-status");
    await waitFor(() => {
      expect(within(select).getByRole("option", { name: /approved/i })).toBeInTheDocument();
    });
    expect(within(select).queryByRole("option", { name: /veraltet|outdated/i })).toBeNull();

    const user = userEvent.setup();
    await user.selectOptions(select, "approved");

    await waitFor(() => {
      // Status travels as its own `?status=` argument; the soft-delete flag
      // (second argument) stays untouched.
      expect(architectureApi.listAll).toHaveBeenCalledWith(expect.any(String), false, "approved");
    });
    expect(screen.getByTestId("arch-list-include-deleted")).not.toBeChecked();
  });
});

// Task 5 (Schnitt 2b): the derivation chain moved into the footer. Pin one
// footer as a SplitView sibling, an empty spine slot, zero chain RPCs while
// hidden, and the D2b status quo (footer + inspector both show link views).
describe("ArchitectureEditors — Task 5 trace footer host migration", () => {
  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "architecture"].join(".");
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
      renderEditor(MOCK_ELEMENT.id);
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
      expect(separator).toHaveAttribute("aria-valuenow", "424");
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
    renderEditor(MOCK_ELEMENT.id);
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
    renderEditor(MOCK_ELEMENT.id);
    await screen.findByTestId("splitview-detail");

    expect(screen.queryByTestId("trace-footer")).not.toBeInTheDocument();
    expect(tracelinksApi.impact).not.toHaveBeenCalled();
    expect(traceabilityApi.resolve).not.toHaveBeenCalled();
  });

  it("footer ON + inspector ON -> both link views are visible (D2b)", async () => {
    setTraceFooterVisible(true);
    renderEditor(MOCK_ELEMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });
  });
});

// ---------------------------------------------------------------------------
// Audit #2519 M-1427 — the placeholder workspace id must never reach a
// workspace-scoped panel: it is only the "not resolved yet" sentinel.
// ---------------------------------------------------------------------------

describe("ArchitectureEditors — placeholder workspace id (M-1427)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    const element = MOCK_ELEMENT as unknown as ArchitectureElement;
    vi.mocked(architectureApi.list).mockResolvedValue({
      results: [element],
      count: 1,
      next: null,
      previous: null,
    });
    vi.mocked(architectureApi.listAll).mockResolvedValue([element]);
    vi.mocked(architectureApi.get).mockResolvedValue(element);
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [],
      count: 0,
      next: null,
      previous: null,
    });
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("queries the trace panel with the element's real workspace id, not the placeholder", async () => {
    renderEditor(MOCK_ELEMENT.id);

    // The panel (not the detail query, which also lists links for the active
    // workspace) must receive the element's server-issued workspace id while
    // the shell still holds the placeholder. Before the fix it received the
    // placeholder, so this assertion is the regression.
    await waitFor(() =>
      expect(tracelinksApi.listForArtifact).toHaveBeenCalledWith(
        MOCK_ELEMENT.workspace_id,
        MOCK_ELEMENT.id
      )
    );
  });
});
