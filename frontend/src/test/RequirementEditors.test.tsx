/**
 * ARCH-L1-001 ReactFrontend — RequirementEditors unit test.
 *
 * leaf_id: COMP-RF-003 (RequirementEditors)
 * req_id:  REQ-L2-RF-003 (Requirements-Editor with Inline-Editing and Markdown),
 *          REQ-L3-RF003-001 (Inline-Editing — Title, Description, Category),
 *          REQ-L3-RF003-002 (Workflow-State-Anzeige + Transition),
 *          REQ-L3-RF003-003 (TraceabilityPanel),
 *          REQ-L1-040 (Resizable split-pane divider, analog ArchitectureEditors)
 *
 * Acceptance criterion (REQ-L2-RF-003 AC):
 *   Unit-Test: Render RequirementEditor with Mock-Requirement →
 *   alle Felder sichtbar und editierbar.
 *
 * REST mocked: requirementsApi.list, requirementsApi.update, tracelinksApi.listForArtifact
 */

import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
// Task 25: RequirementEditors now renders RequirementArtifactForm, whose
// FieldShell reads `i18n.language` directly (`helpText()`, FieldShell.tsx) —
// without the real i18next singleton initialised, `language` is `undefined`
// and `.startsWith()` throws. Same import ArchitectureEditors.test.tsx
// already relies on (Task 24).
import { i18n } from "../i18n/index";

// ---------------------------------------------------------------------------
// Mock API modules
// ---------------------------------------------------------------------------

// R2/T1 (systemaudit 2026-09-02): mutable so individual tests can simulate a
// non-editor session (see the role-gate describe block below) without
// re-declaring this whole apiClient mock — mirrors the `nextListResult`
// pattern in SidebarNavigation.test.tsx.
let mockAuthRoles: string[] = ["admin"];

vi.mock("../api/client", async (importActual) => ({
  ...(await importActual<typeof import("../api/client")>()),
  getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
  extractErrorMessage: vi.fn().mockReturnValue("Error"),
  // #340: NOT stubbed on purpose — the create/delete handlers under test must
  // be exercised against the real extraction logic, so a test that shows the
  // server's own message really proves the envelope is read correctly.
  setAuthToken: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
  apiClient: {
    get: vi.fn((path?: string) => {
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
            roles: mockAuthRoles,
          },
          tenant_id: "t-1",
          roles: mockAuthRoles,
        });
      }
      // I3 role tests mount the real WorkflowStatusEditor, which reads the
      // transitions endpoint through this same client. Every other path keeps
      // the empty-object default.
      if (path?.endsWith("/transitions/")) {
        return Promise.resolve({
          current_state: "draft",
          states: ["draft", "approved"],
          allowed_transitions: [
            { target_state: "approved", requires_change_reason: false, signature_gate: false },
          ],
          proposed_by: null,
        });
      }
      return Promise.resolve({});
    }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock("../api/requirements", () => ({
  requirementsApi: {
    list: vi.fn(),
    listAll: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    get: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
    // REQ-143: workflow transitions endpoint mocks (RequirementForm loads these).
    getTransitions: vi.fn().mockResolvedValue({
      current_state: "approved",
      states: ["draft", "approved", "deprecated"],
      allowed_transitions: [],
    }),
    transition: vi.fn().mockResolvedValue({}),
    // REQ-008: AI decompose endpoint mock
    aiDecomposeNextLevel: vi.fn().mockResolvedValue({
      drafts: [],
      parent_requirement_id: "req-001",
    }),
    // #1368: the accept half of the Draft/Accept flow (the confirm step of
    // the shared AI review dialog).
    acceptAiDecomposition: vi.fn().mockResolvedValue({
      count: 0,
      created: [],
      proposal: { is_proposal: true },
    }),
  },
}));

vi.mock("../api/tracelinks", () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi.fn(),
    create: vi.fn(),
    delete: vi.fn(),
    // Task 3.3: <TraceSpine>'s useDerivationChain calls impact() on mount —
    // without a mock this throws synchronously and gets swallowed into the
    // hook's own error state, stealing the extractErrorMessage() mock queue
    // from unrelated save-error assertions below.
    impact: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/traceability", () => ({
  // #2344: traceability.ts also re-exports RESOLVE_BATCH_LIMIT, which
  // artifactRefs imports — vitest raises on a missing export from a mocked module.
  RESOLVE_BATCH_LIMIT: 200,
  traceabilityApi: {
    resolve: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    list: vi.fn(),
    downloadPdfReport: vi.fn(),
  },
}));

vi.mock("../api/testcases", () => ({
  testcasesApi: {
    list: vi.fn(),
  },
}));

// Task 25: RequirementEditors now renders RequirementArtifactForm, which
// resolves its field set from the attribute-definition API — see the
// identical mock/rationale in ArchitectureEditors.test.tsx (Task 24).
// `getWorkspace`'s resolved value is set once in the shared `beforeEach`
// below via `REQ_DEFINITION`; `vi.clearAllMocks()` clears call history, not
// the implementation, so this one setup covers every describe block in the
// file.
vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: { getWorkspace: vi.fn() },
}));

// RFC #1002 PR D: RequirementEditors now mounts <ArtifactMemoryPanel>, which
// fetches artifact-scoped memory on mount. Stub the client so the panel
// renders its empty state instead of hitting the shared apiClient mock.
//
// #1763: partial mock — `MemoryAskPanel` (rendered by ArtifactMemoryPanel)
// imports the real `MEMORY_REASONING_LEVELS` constant, so replacing the whole
// module with only `memoryApi` crashed the editor tree as soon as a fixture
// carried an `artifact_id`.
vi.mock("../api/memory", async (importActual) => {
  const actual = await importActual<typeof import("../api/memory")>();
  return {
    ...actual,
    memoryApi: {
      listArtifactMemory: vi.fn().mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 25,
        backend: "pgvector",
        degraded: false,
      }),
      createArtifactMemory: vi.fn(),
      forgetEntry: vi.fn(),
    },
  };
});

// Issue #926: ReqTraceLinkPanel now mounts the shared CreateTraceLinkDialog
// (REQ-005) instead of the legacy inline form; that dialog reads the link-type
// catalog via useLinkTypes(), so this tree needs the provider-free mock every
// other test rendering TraceLinkPanel/CreateTraceLinkDialog already uses.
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

// Stub the shared ArtifactInspector so the shell is countable.
// Preserves the rest of the barrel (VersionPanel, types, ...) via importActual
// and replaces the shell with a marker: `InspectorShell` (the tabbed shell
// this route mounts since #1762/M1 — the stacked sidebar is gone since M8).
// This lets the test assert that the Inspector is rendered exactly ONCE at
// container level (REQ-TBD: remove duplicate ArtifactInspector rendering).
//
// #1763: the stub also records the two id spaces the editor passes in, and —
// when `inspectorProbe.renderRealComments` is set — renders the REAL
// CommentPanel with exactly those props.
const inspectorProbe = vi.hoisted(() => ({
  renderRealComments: false,
  lastShell: undefined as
    | {
        kind?: string;
        entityId?: string | number;
        artifactPk?: string | null;
        hasCoveredRef?: boolean;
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
    }) => {
      inspectorProbe.lastShell = {
        kind: props.kind,
        entityId: props.entityId,
        artifactPk: props.artifactPk,
        hasCoveredRef: props.coveredRef !== undefined,
      };
      return inspectorProbe.renderRealComments ? (
        <CommentPanel kind={props.kind} artifactId={props.artifactPk ?? undefined} />
      ) : (
        <div data-testid="artifact-inspector" />
      );
    },
  };
});

// Must import AFTER vi.mock
import RequirementEditors from "../components/RequirementEditors/RequirementEditors";
import { requirementsApi } from "../api/requirements";
import { commentsApi } from "../api/comments";
import { tracelinksApi } from "../api/tracelinks";
import { traceabilityApi } from "../api/traceability";
import { setTraceFooterVisible } from "../hooks/useTraceFooterVisible";
import { testcasesApi } from "../api/testcases";
import { workspacesApi } from "../api/workspaces";
import { attributeDefinitionsApi } from "../api/attribute-definitions";
import { AuthProvider } from "../context/AuthContext";
import { WorkspaceProvider } from "../context/WorkspaceContext";
import { ThemeProvider } from "../context/ThemeContext";
import { getWorkflowStatusLabel } from "../utils/workflowStatus";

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

// ---------------------------------------------------------------------------
// Mock data
// ---------------------------------------------------------------------------

const MOCK_REQUIREMENT = {
  id: "req-001",
  workspace_id: "ws-001",
  title: "User Authentication",
  description: "## Auth\nSystem shall authenticate users.",
  category: "functional",
  status: "approved",
  change_reason: "",
  version: 1,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

// Task 25: minimal attribute definition — just enough for
// RequirementArtifactForm to render the `title` field these tests assert on
// (the load-signal / save-button / field-error interactions below only ever
// touch `title`), same minimal-fixture convention ArchitectureEditors.test.tsx
// uses (Task 24).
function reqAttr(over: Record<string, unknown>) {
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
const REQ_DEFINITION = {
  item_type: "Requirement",
  preset: "standard",
  is_customized: false,
  version: 1,
  attributes: [
    reqAttr({ name: "title", type: "text", required: true, order: 1 }),
    // BUG-11 regression guard: the create dialog must offer description and
    // category exactly like the edit form does (definition-driven). category
    // stays `text` here on purpose — the introspected column has no choices,
    // so the enum promotion is the adapter's REQUIREMENT_ATTRIBUTE_OVERRIDES
    // job; this fixture exercises exactly that override path.
    reqAttr({ name: "description", type: "textarea", order: 2 }),
    reqAttr({ name: "category", type: "text", order: 3 }),
  ],
};

// ---------------------------------------------------------------------------
// Render helper
// ---------------------------------------------------------------------------

function renderEditor(requirementId?: string): ReturnType<typeof render> {
  sessionStorage.setItem("reqflow_token", "test-token");

  const path = requirementId ? `/requirements/${requirementId}` : "/requirements";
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
                <Route path="/requirements" element={<RequirementEditors />} />
                <Route path="/requirements/:id" element={<RequirementEditors />} />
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

// R2/T1: file-wide default so every pre-existing describe block below (none
// of which touch mockAuthRoles) keeps running as an editor/admin session —
// only the role-gate block further down overrides it, per-test.
//
// Task 25: also the one place `attributeDefinitionsApi.getWorkspace`'s
// resolved value is set — `vi.clearAllMocks()` (used by every nested
// `beforeEach` below) clears call history, not the mock implementation, so
// this single file-wide default covers every describe block without each one
// needing its own copy.
beforeEach(() => {
  mockAuthRoles = ["admin"];
  vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue(REQ_DEFINITION as any);
});

describe("RequirementEditors (COMP-RF-003 / REQ-L2-RF-003)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    // Default mock implementations
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);

    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);

    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });

    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  // -------------------------------------------------------------------------
  // REQ-L1-040 — Resizable split-pane divider tests
  // -------------------------------------------------------------------------

  // #1762 (M1-11): the requirements route moved from SplitView's legacy
  // contract (drag-resizable divider) to the concept contract
  // (`list`/`detail`/`spine`, fixed ratio). That is the trade the approved
  // inspector plan makes: the spine gets its own slot and stops scrolling with
  // the form, and the divider gives way to the fixed 40/60 ratio of
  // UI_KONZEPT ch. 12.6. Documented in the M1 report as a REQ-L1-040
  // consequence.
  it("renders the concept split layout with the trace footer as a sibling (#1762 M1-11)", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("splitview-spine")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-divider")).not.toBeInTheDocument();
  });

  // Issue #2344: opening one requirement fanned out into one detail GET per
  // linked artifact, because resolveArtifactRefs fetched each target's title
  // separately. The resolve answer now carries the label, so the link target
  // must cost no requirement detail request at all.
  it("labels a linked artifact without a detail request per link (#2344)", async () => {
    const LINKED_ARTIFACT_ID = "linked-artifact-2344";
    const LINKED_ENTITY_ID = "linked-entity-2344";
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 1,
      next: null,
      previous: null,
      results: [
        {
          id: "link-2344",
          // One endpoint is echoed back in the queried id space (#512), the
          // other is a real Artifact id.
          source_id: MOCK_REQUIREMENT.id,
          target_id: LINKED_ARTIFACT_ID,
          link_type: "verifies",
          version: 1,
          created_at: "2026-01-01T00:00:00Z",
        },
      ],
    } as any);
    vi.mocked(traceabilityApi.resolve).mockResolvedValue([
      {
        artifact_id: LINKED_ARTIFACT_ID,
        resolved: true,
        entity_type: "TestCase",
        entity_id: LINKED_ENTITY_ID,
        title: "Linked Test",
        uid: "TC-2344",
      },
    ] as any);

    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => expect(traceabilityApi.resolve).toHaveBeenCalled());
    // Exactly one detail GET: the requirement the view opened. None for the
    // linked artifact's entity id.
    expect(requirementsApi.get).toHaveBeenCalledTimes(1);
    expect(requirementsApi.get).toHaveBeenCalledWith(MOCK_REQUIREMENT.id);
    expect(requirementsApi.get).not.toHaveBeenCalledWith(LINKED_ENTITY_ID);
  });

  // #2142: a deep link with an in-flight detail fetch must not be rendered as
  // "select a requirement from the list". That placeholder is reserved for the
  // no-id route; on `/requirements/<id>` it hid a loading (or stalled) detail
  // behind a message that means the opposite.
  it("shows a loading state, not the select placeholder, for a deep link (#2142)", async () => {
    vi.mocked(requirementsApi.get).mockReturnValue(
      new Promise(() => {
        /* never resolves: the detail stays in flight */
      }) as never
    );
    renderEditor(MOCK_REQUIREMENT.id);

    expect(await screen.findByTestId("requirement-detail-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("requirement-select-placeholder")).not.toBeInTheDocument();
  });

  it("renders no detail pane when no requirement id is selected (#2218)", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("splitview-list")).toBeInTheDocument();
    });
    // The old placeholder pane reserved 60 % of the page for nothing; the
    // tree now owns the full width and no detail node exists at all.
    expect(screen.queryByTestId("requirement-select-placeholder")).not.toBeInTheDocument();
    expect(screen.queryByTestId("splitview-detail")).not.toBeInTheDocument();
    expect(screen.queryByTestId("requirement-detail-loading")).not.toBeInTheDocument();
    expect(screen.getByTestId("splitview-list").style.flex).toBe("1 1 100%");
  });

  // #1762 (M1) DoD 2: identity and workflow status live in the artifact head
  // of the route — the inspector never repeats them (spec §2.2).
  it("shows the artifact id and workflow status in the detail head (#1762 DoD 2)", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    const head = await screen.findByTestId("requirement-artifact-head");
    expect(within(head).getByTestId("requirement-detail-id")).toBeInTheDocument();
    // #2116: the head badge renders the translated label, never the raw
    // API value (the German UI showed a bare "draft" before this fix).
    const statusBadge = within(head).getByTestId("requirement-detail-status");
    expect(statusBadge).toHaveTextContent(getWorkflowStatusLabel(MOCK_REQUIREMENT.status, i18n.t));
    expect(statusBadge).not.toHaveTextContent(MOCK_REQUIREMENT.status);
  });

  // -------------------------------------------------------------------------
  // REQ-TBD — ArtifactInspector must render exactly ONCE
  //
  // Regression guard: RequirementEditors (container) AND RequirementForm
  // (detail form) both used to render the shared inspector, producing two
  // inspector bars side by side in the requirements mask. The inspector must
  // live at the container level only.
  // -------------------------------------------------------------------------

  // -------------------------------------------------------------------------
  // REQ-008 — AI-derive button in Anforderungen view
  // -------------------------------------------------------------------------

  it("renders the AI-derive action (KI-Ableitung) in RequirementEditors (REQ-008)", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });

    // AI-derive button must be present in the ReqTraceLinkPanel header
    expect(screen.getByTestId("req-ai-derive-btn")).toBeInTheDocument();
  });

  // Issue #311: zero drafts used to render the *success* message — both
  // branches of the status ternary were literally identical, so "the AI
  // returned nothing" was indistinguishable from "derivation worked".
  // #1368: the drafts now open the shared review dialog, so an empty answer is
  // its explicit empty state there — and there is still no success message.
  it("reports an empty AI derivation as a problem, not as success (issue #311)", async () => {
    const user = userEvent.setup();
    vi.mocked(requirementsApi.aiDecomposeNextLevel).mockResolvedValue({
      drafts: [],
      parent_requirement_id: MOCK_REQUIREMENT.id,
      note: "The LLM returned an empty list.",
    });
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("req-ai-derive-btn")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("req-ai-derive-btn"));

    expect(await screen.findByTestId("req-derive-drafts-empty")).toBeInTheDocument();
    // Nothing claims a save: no status region, and both save actions are off.
    expect(screen.queryByTestId("req-ai-derive-status")).not.toBeInTheDocument();
    expect(screen.getByTestId("req-derive-drafts-confirm")).toBeDisabled();
  });

  it("renders a non-empty AI derivation as reviewable drafts, not as a save (issue #311/#1368)", async () => {
    const user = userEvent.setup();
    vi.mocked(requirementsApi.aiDecomposeNextLevel).mockResolvedValue({
      drafts: [
        {
          title: "Child requirement",
          description: "d",
          rationale: "r",
          suggested_arch_element_id: null,
        },
      ],
      parent_requirement_id: MOCK_REQUIREMENT.id,
    });
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("req-ai-derive-btn")).toBeInTheDocument();
    });
    await user.click(screen.getByTestId("req-ai-derive-btn"));

    // The draft is on screen; the preview alone must not report a save.
    expect(await screen.findByTestId("req-derive-drafts-title-0")).toHaveTextContent(
      "Child requirement"
    );
    expect(screen.queryByTestId("req-ai-derive-status")).not.toBeInTheDocument();
    expect(requirementsApi.acceptAiDecomposition).not.toHaveBeenCalled();
  });

  it("renders the AI actions in ONE section, each with the shared flat icon", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });

    // Issue #1092: exactly one AI region, not one button per panel header.
    const sections = screen.getAllByTestId("ai-actions-section");
    expect(sections).toHaveLength(1);
    const aiSection = sections[0];

    // Both AI actions live in it, with their test ids unchanged (#1091 keeps
    // `derive-testcase-dialog`; E2E relies on these two).
    const derive = within(aiSection).getByTestId("req-ai-derive-btn");
    const deriveTestcase = within(aiSection).getByTestId("req-derive-testcase-btn");
    expect(derive).toBeInTheDocument();
    expect(deriveTestcase).toBeInTheDocument();

    // Same icon on both, and no `✨` emoji left in the AI region.
    for (const button of [derive, deriveTestcase]) {
      const icon = button.querySelector("svg.lucide-sparkles");
      expect(icon).not.toBeNull();
      expect(icon).toHaveAttribute("stroke", "currentColor");
      expect(icon).toHaveAttribute("width", "16");
      expect(button.textContent).not.toContain("✨");
    }

    // …and neither of them is a primary action any more: the route keeps
    // exactly one (`create-req-btn`), which is the #797 contract.
    expect(derive).toHaveClass("btn-secondary");
    expect(deriveTestcase).toHaveClass("btn-secondary");
    expect(derive).not.toHaveClass("btn-primary");
  });

  it("keeps the AI actions out of the trace-link panel header", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });

    // The trigger used to be a prop of ReqTraceLinkPanel and render in that
    // panel's header row. The panel is now trace-links only.
    const panel = screen.getByTestId("req-tracelink-panel");
    expect(within(panel).queryByTestId("req-ai-derive-btn")).not.toBeInTheDocument();
  });

  it("renders the ArtifactInspector exactly once — no duplicate inspector (REQ-TBD)", async () => {
    renderEditor(MOCK_REQUIREMENT.id);

    // Wait until the detail form has loaded the requirement (title field).
    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });

    // Exactly one Inspector instance — not zero (missing), not two (duplicate).
    expect(screen.getAllByTestId("artifact-inspector")).toHaveLength(1);
  });

  // -------------------------------------------------------------------------
  // #1763 — inspector comments are keyed on the backing Artifact UUID
  // -------------------------------------------------------------------------

  it("hands the backing Artifact UUID to the comments API, not the Requirement id (#1763)", async () => {
    const REQ = {
      ...MOCK_REQUIREMENT,
      id: "req-entity-77",
      artifact_id: "art-req-77",
    };
    vi.mocked(requirementsApi.list).mockResolvedValue({ results: [REQ], count: 1 } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([REQ] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(REQ as any);
    // Render the real CommentPanel inside the stub → the assertion below sees
    // the actual API call, not just the prop.
    inspectorProbe.renderRealComments = true;

    try {
      renderEditor(REQ.id);

      await waitFor(() => expect(commentsApi.list).toHaveBeenCalledWith("art-req-77"));
      // The entity id must never reach the comments route — that swap was the
      // 404 this test pins.
      expect(commentsApi.list).not.toHaveBeenCalledWith("req-entity-77");
      // #1762: the tabbed shell receives the two id spaces separately —
      // `entityId` for version/diff/links, `artifactPk` for comments.
      expect(inspectorProbe.lastShell?.entityId).toBe("req-entity-77");
      expect(inspectorProbe.lastShell?.artifactPk).toBe("art-req-77");
    } finally {
      inspectorProbe.renderRealComments = false;
    }
  });

  // -------------------------------------------------------------------------
  // REQ-009 — Validation error messages on save failure
  // -------------------------------------------------------------------------

  it("shows field-specific error message on save failure instead of generic fallback (REQ-009)", async () => {
    // Task 25: RequirementArtifactForm routes a rejected save through
    // ArtifactForm's own `fieldErrorsFromException`, which prefers the
    // structured `error.details` array over the flattened `message` — the
    // per-field message therefore renders WITHOUT the "Title: " prefix, next
    // to the field itself (`FieldShell`'s own `role="alert"` span), not as a
    // page-level banner. `extractErrorMessage` is not exercised here since
    // `details` alone already yields a non-empty field-error map.
    const fieldErrorText = "This field may not be blank.";
    vi.mocked(requirementsApi.update).mockRejectedValueOnce({
      error: {
        code: "VALIDATION_ERROR",
        message: "Validation failed.",
        details: [{ field: "title", errors: [fieldErrorText] }],
      },
    });

    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-form-save")).toBeInTheDocument();
    });

    await userEvent.click(screen.getByTestId("artifact-form-save"));

    await waitFor(() => {
      // #1762: the inspector owns a permanently mounted `role="alert"` live
      // region (spec §5.3), so the field error is one alert among several.
      // The assertion is therefore on the message, scoped to an alert node.
      const message = screen.getByText(fieldErrorText);
      expect(message.closest('[role="alert"]')).not.toBeNull();
    });
  });
});

// ---------------------------------------------------------------------------
// Task 3.1 — ArtifactRow list rows + EmptyState empty/no-match distinction
// ---------------------------------------------------------------------------

describe("RequirementEditors Task 3.1 (ArtifactRow / EmptyState)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);

    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });

    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("renders each requirement as an ArtifactRow with id, status and title", async () => {
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument();
    });
    const row = screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`);
    expect(row).toHaveTextContent(MOCK_REQUIREMENT.title);
    // GH-453: the badge renders the human-readable *label*, not the raw API
    // value — `status="approved"` shows as "Approved". The raw value stays the
    // filter/compare key (see utils/workflowStatus).
    expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}-status`)).toHaveTextContent(
      getWorkflowStatusLabel(MOCK_REQUIREMENT.status)
    );
  });

  it("shows the SE attributes and a clear type label on the row (issues #804/#807)", async () => {
    const seRequirement = {
      ...MOCK_REQUIREMENT,
      type: "SyReq" as const,
      level: 1 as const,
      verification_method: "Test" as const,
      complexity_fibonacci: 5,
    };
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [seRequirement],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([seRequirement] as any);

    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId(`req-row-${seRequirement.id}`)).toBeInTheDocument();
    });

    // Issue #804: the row exposes the SE classification the list payload
    // already carries — category, V-model level, verification and complexity.
    const attrs = screen.getByTestId(`req-row-${seRequirement.id}-attributes`);
    expect(attrs).toHaveTextContent(i18n.t("editor.category"));
    expect(attrs).toHaveTextContent(i18n.t("editor.level"));
    expect(attrs).toHaveTextContent("L1 System");
    expect(attrs).toHaveTextContent(i18n.t("editor.verificationMethod"));
    expect(attrs).toHaveTextContent(i18n.t("editor.complexityFibonacci"));
    expect(attrs).toHaveTextContent("5");

    // Issue #807: the type badge reads the evident short label ("System")
    // instead of the cryptic "SR" abbreviation; the spelled-out type stays as
    // the native tooltip.
    const levelBadge = screen.getByTestId(`req-row-${seRequirement.id}-level`);
    expect(levelBadge).toHaveTextContent("System");
    expect(levelBadge).not.toHaveTextContent("SR");
    expect(levelBadge.getAttribute("title")).toContain(i18n.t("reqType.SyReq"));

    // Issue #807: the short id is a clearly-labelled secondary reference.
    expect(screen.getByTestId(`req-row-${seRequirement.id}-id`)).toHaveTextContent(
      seRequirement.id
    );
    expect(
      within(screen.getByTestId(`req-row-${seRequirement.id}`)).getByText(
        i18n.t("artifactId.shortLabel")
      )
    ).toBeInTheDocument();
  });

  it("shows the empty variant with a create action when there are no requirements at all", async () => {
    vi.mocked(requirementsApi.list).mockResolvedValue({ results: [], count: 0 } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([]);
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId("req-list-empty")).toBeInTheDocument();
    });
    expect(screen.getByTestId("req-list-empty-create")).toBeInTheDocument();
    expect(screen.queryByTestId("req-list-no-match")).not.toBeInTheDocument();
  });

  it("shows the no-match variant with only a reset-filters action when the filter matches nothing", async () => {
    renderEditor();
    await waitFor(() => {
      expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument();
    });

    const user = userEvent.setup();
    await user.type(screen.getByTestId("req-list-search-input"), "no such requirement title");

    await waitFor(() => {
      expect(screen.getByTestId("req-list-no-match")).toBeInTheDocument();
    });
    expect(screen.getByTestId("req-list-no-match-reset-filters")).toBeInTheDocument();
    expect(screen.queryByTestId("req-list-empty")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// GitHub #339 / #340 — the UI must never swallow a server rejection
//
// Both issues share one root cause: the list-level write handlers in
// RequirementEditors caught their rejection into `console.error` and had no
// UI surface at all, so a rejected create/delete was indistinguishable from a
// no-op. Every sibling artifact container (Need/Risk/TestCase/Adr/Issue)
// already rendered a `createError`; Requirements was the one that did not.
// ---------------------------------------------------------------------------

describe("RequirementEditors — server validation errors are visible (#339/#340)", () => {
  /** The exact 400 body the free-text guard produces for markup in a title. */
  const XSS_REJECTION = {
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
  };

  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("renders the server's rejection reason when a create is refused", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("Unavailable"));
    vi.mocked(requirementsApi.create).mockRejectedValueOnce(XSS_REJECTION);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    // Definition failed to load → the minimal fallback dialog renders.
    await screen.findByTestId("create-req-form");
    await user.type(screen.getByTestId("req-new-title-input"), "<script>alert(1)</script>");
    await user.click(screen.getByTestId("req-new-save-btn"));

    const alert = await screen.findByTestId("req-create-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("HTML markup is not permitted in free-text fields.");
  });

  it("keeps the create form (and the typed title) open after a refused create", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("Unavailable"));
    vi.mocked(requirementsApi.create).mockRejectedValueOnce(XSS_REJECTION);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("create-req-form");
    await user.type(screen.getByTestId("req-new-title-input"), "<b>x</b>");
    await user.click(screen.getByTestId("req-new-save-btn"));

    await screen.findByTestId("req-create-error");
    // Nothing was lost: the user can correct the title in place.
    expect(screen.getByTestId("req-new-title-input")).toHaveValue("<b>x</b>");
  });

  it("clears the create error once the user starts correcting the title", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("Unavailable"));
    vi.mocked(requirementsApi.create).mockRejectedValueOnce(XSS_REJECTION);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("create-req-form");
    await user.type(screen.getByTestId("req-new-title-input"), "<b>x</b>");
    await user.click(screen.getByTestId("req-new-save-btn"));
    await screen.findByTestId("req-create-error");

    await user.type(screen.getByTestId("req-new-title-input"), "y");

    await waitFor(() => expect(screen.queryByTestId("req-create-error")).not.toBeInTheDocument());
  });

  it("falls back to localised copy when the rejection carries no message", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("Unavailable"));
    vi.mocked(requirementsApi.create).mockRejectedValueOnce({ weird: true });
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("create-req-form");
    await user.type(screen.getByTestId("req-new-title-input"), "Fine title");
    await user.click(screen.getByTestId("req-new-save-btn"));

    const alert = await screen.findByTestId("req-create-error");
    // Never an "[object Object]" dump — the container's own i18n key wins.
    expect(alert.textContent).not.toContain("object Object");
    expect(alert.textContent?.trim().length).toBeGreaterThan(0);
  });

  // -----------------------------------------------------------------------
  // BUG-02 (SYSTEMAUDIT_2026-08-18 §4): the create dialog accepted an empty
  // title. The form used to silently substitute the placeholder copy
  // ("New Requirement" / "Neue Anforderung") for a blank/whitespace-only
  // input and submit that — no error, no block, no way for the user to tell
  // their (missing) input was ignored. Title is a required field; the form
  // must refuse to submit instead of quietly inventing content.
  // -----------------------------------------------------------------------

  it("explains an empty title on click instead of disabling Create (#1732)", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));

    // #583 create path: the dialog exposes the legacy automation selectors
    // (req-new-title-input / req-new-save-btn) on the definition-driven form.
    const save = screen.getByTestId("req-new-save-btn");
    // #1732 supersedes the BUG-02 "disabled" decision: the button is reachable
    // and the refusal is explained where it happens.
    expect(save).toBeEnabled();

    await user.click(save);

    expect(await screen.findByRole("alert")).toHaveTextContent(/required|erforderlich/i);
    expect(screen.getByTestId("req-new-title-input")).toHaveAttribute("aria-invalid", "true");
    expect(requirementsApi.create).not.toHaveBeenCalled();
  });

  it("never creates from a whitespace-only title and explains it (BUG-02/#1732)", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");
    await user.type(screen.getByTestId("req-new-title-input"), "   ");

    // Submitting the form directly (the chord path) must be refused too, with
    // the same field-level explanation — not a silent no-op.
    const form = screen.getByTestId("artifact-form-create");
    fireEvent.submit(form);
    expect(requirementsApi.create).not.toHaveBeenCalled();
    expect(await screen.findByRole("alert")).toHaveTextContent(/required|erforderlich/i);
  });

  it("enables the save button once a non-blank title is typed and creates with the typed title verbatim (BUG-02)", async () => {
    vi.mocked(requirementsApi.create).mockResolvedValueOnce({
      ...MOCK_REQUIREMENT,
      id: "req-002",
      title: "Real title",
    } as any);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");
    // #1732: the action is always reachable; only the in-flight state
    // disables it.
    expect(screen.getByTestId("req-new-save-btn")).toBeEnabled();

    await user.type(screen.getByTestId("req-new-title-input"), "Real title");

    await user.click(screen.getByTestId("req-new-save-btn"));

    await waitFor(() => {
      expect(requirementsApi.create).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Real title" })
      );
    });
  });

  // #1732 (supersedes #1595): Requirement creates through the
  // definition-driven ArtifactForm. The submit stays active; a click reports
  // the still-empty required title at the control (role="alert" + aria wiring)
  // and moves focus there.
  //
  // #2109 (S2-04): the summary hint no longer renders on a pristine dialog —
  // it was the pre-emptive `statusHint` the issue measured while `alerts` and
  // `aria-invalid` were still 0. It now joins the field messages only after a
  // blur or a submit, so both channels describe the same state.
  it("reports the empty required title at the field on click (#1732, #2109)", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");

    const input = screen.getByTestId("req-new-title-input");
    const save = screen.getByTestId("req-new-save-btn");

    expect(save).toBeEnabled();
    // Nothing is announced before the user acts: no summary, no alert, and the
    // control is not marked invalid.
    expect(screen.queryByTestId("artifact-form-create-hint")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(input).toHaveAttribute("aria-invalid", "false");

    await user.click(save);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/required|erforderlich/i);
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAttribute(
      "aria-describedby",
      expect.stringContaining("req-new-title-input-error")
    );
    expect(input).toHaveFocus();
    // The submit is what asks for the verdict, so the summary names it now.
    const hint = screen.getByTestId("artifact-form-create-hint");
    expect(hint).toHaveAttribute("role", "status");
    expect(hint.textContent?.trim().length).toBeGreaterThan(0);

    await user.type(input, "Ein Titel");

    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByTestId("artifact-form-create-hint")).not.toBeInTheDocument();
    expect(input).toHaveAttribute("aria-invalid", "false");
    expect(save).toBeEnabled();
  });

  // #2109: the same dialog, the blur half — leaving the empty title is enough
  // to get its message; typing (which keeps the field quiet) is not.
  it("reports the empty required title after the field is blurred (#2109)", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");

    const input = screen.getByTestId("req-new-title-input");
    await user.click(input);
    await user.type(input, " ");
    // Mid-typing, still empty: nothing announced.
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByTestId("artifact-form-create-hint")).toBeNull();

    await user.tab();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/required|erforderlich/i);
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("artifact-form-create-hint")).toHaveAttribute("role", "status");
  });

  it("surfaces a refused list-level action in the page banner", async () => {
    // The PDF export is the reachable list-level action on this page (the
    // list's own delete confirmation is currently unreachable — its
    // `setConfirmDeleteId` has no caller, tracked separately). It used to
    // fail with a console.error and no download, i.e. invisibly.
    vi.mocked(workspacesApi.downloadPdfReport).mockRejectedValueOnce({
      error: {
        code: "PERMISSION_DENIED",
        message: "You do not have permission to perform this action.",
        details: [],
      },
    });
    const user = userEvent.setup();
    renderEditor();

    // UI-consistency P1: the PDF export is a rare action and now lives in the
    // page header's overflow menu (same as Architecture's export/decompose
    // entries), so it has to be opened before the item exists in the DOM.
    await waitFor(() => expect(screen.getByTestId("page-header-overflow-trigger")).toBeEnabled());
    await user.click(screen.getByTestId("page-header-overflow-trigger"));

    await waitFor(() => expect(screen.getByTestId("export-pdf-btn")).toBeEnabled());
    await user.click(screen.getByTestId("export-pdf-btn"));

    const alert = await screen.findByTestId("req-action-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("You do not have permission to perform this action.");
  });
});

// ---------------------------------------------------------------------------
// GitHub #811 — a rejected delete must not look like a successful one
//
// RequirementList's confirm dialog used to call `onDelete` and close itself
// unconditionally in the same tick, without waiting for the (async) result.
// A server rejection (e.g. the extended preset's mandatory `change_reason`
// on delete) therefore closed the dialog and left the row in place with no
// visible sign anything had gone wrong beyond a message the dialog-close
// covered up. This suite reproduces the exact rejection from the issue and
// proves the dialog now stays open, the requirement stays in the list, and
// the failure is visible.
// ---------------------------------------------------------------------------

describe("RequirementEditors — delete flow surfaces server rejections (#811)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("keeps the dialog open, shows the server error, and leaves the requirement listed on a rejected delete", async () => {
    vi.mocked(requirementsApi.delete).mockRejectedValueOnce({
      error: {
        code: "VALIDATION_ERROR",
        message: "change_reason is required by preset policy.",
      },
    });
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() =>
      expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument()
    );

    await user.click(screen.getByTestId(`req-row-delete-${MOCK_REQUIREMENT.id}`));
    await waitFor(() => expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument());

    await user.click(screen.getByTestId("req-confirm-delete-btn"));

    const alert = await screen.findByTestId("req-action-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("change_reason is required by preset policy.");

    // The dialog must NOT have closed itself just because onDelete settled.
    expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument();
    // No optimistic removal: the requirement is still in the list.
    expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument();
  });

  it("closes the dialog and clears the row on a successful delete (control case)", async () => {
    vi.mocked(requirementsApi.delete).mockResolvedValueOnce(undefined);
    vi.mocked(requirementsApi.list)
      .mockResolvedValueOnce({
        results: [MOCK_REQUIREMENT],
        count: 1,
      } as any)
      .mockResolvedValue({ results: [], count: 0 } as any);
    vi.mocked(requirementsApi.listAll)
      .mockResolvedValueOnce([MOCK_REQUIREMENT] as any)
      .mockResolvedValue([]);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() =>
      expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument()
    );

    await user.click(screen.getByTestId(`req-row-delete-${MOCK_REQUIREMENT.id}`));
    await waitFor(() => expect(screen.getByTestId("req-delete-dialog")).toBeInTheDocument());
    await user.click(screen.getByTestId("req-confirm-delete-btn"));

    await waitFor(() => expect(screen.queryByTestId("req-delete-dialog")).not.toBeInTheDocument());
    expect(requirementsApi.delete).toHaveBeenCalledWith(MOCK_REQUIREMENT.id, undefined);
  });
});

/**
 * BUG-11 (Systemaudit 2026-08-18, §4, Mittel) — the create-requirement form
 * only ever had a title input; `description` and `category` are ordinary
 * `requirementsApi.create()` fields (backend already accepts them) but had
 * no editor at all, so every requirement started life with an empty
 * description and no category, forcing an immediate follow-up edit.
 */
describe("RequirementEditors — create form has description/category fields (BUG-11)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("sends the typed description and category alongside the title on create", async () => {
    vi.mocked(requirementsApi.create).mockResolvedValueOnce({
      ...MOCK_REQUIREMENT,
      id: "req-new",
    } as any);
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");

    await user.type(screen.getByTestId("req-new-title-input"), "New Req");
    await user.type(screen.getByTestId("artifact-field-description"), "Some description");
    await user.selectOptions(screen.getByTestId("artifact-field-category"), "functional");
    await user.click(screen.getByTestId("req-new-save-btn"));

    await waitFor(() =>
      expect(requirementsApi.create).toHaveBeenCalledWith(
        expect.objectContaining({
          title: "New Req",
          description: "Some description",
          category: "functional",
        })
      )
    );
  });

  // -------------------------------------------------------------------------
  // GAP #583 item 3 — the create dialog must be definition-driven, not a
  // hand-written second renderer:
  //   1. `kind: "extended"` attributes render and submit under `custom_fields`
  //      (ArtifactForm's own read/write split, payload contract rule 3).
  //   2. `editable: false` attributes (e.g. `uid`) render no editable input —
  //      they are filtered from the create form entirely, because a create
  //      payload must never carry them (`payload.ts` keeps them for create,
  //      but the UI contract is: server-owned identity fields are not user
  //      input).
  //   3. Required-at-create comes from the definition (`required` + no
  //      default): an empty required field disables Save.
  // -------------------------------------------------------------------------

  describe("definition-driven create dialog (#583)", () => {
    function extendedDefinition(): void {
      vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
        item_type: "Requirement",
        preset: "standard",
        is_customized: false,
        version: 1,
        attributes: [
          reqAttr({ name: "title", type: "text", required: true, order: 1 }),
          reqAttr({ name: "description", type: "textarea", order: 2 }),
          reqAttr({
            name: "category",
            type: "enum",
            order: 3,
            options: [{ value: "functional", label_de: "Funktional", label_en: "Functional" }],
          }),
          // The #583 core case: a tenant-added extended attribute.
          reqAttr({
            name: "sap_id",
            kind: "extended",
            type: "text",
            section: "custom",
            order: 4,
          }),
          // The read-only identity field the bootstrap marks editable=false.
          reqAttr({
            name: "uid",
            section: "identification",
            order: 5,
            editable: false,
            audience: "expert",
          }),
        ],
        origins: {},
        sections: [
          { name: "general", order: 0, visible: true, layout: "full" },
          { name: "custom", order: 1, visible: true, layout: "full" },
          { name: "identification", order: 2, visible: true, layout: "full" },
        ],
      } as never);
    }

    it("renders extended attributes and submits them under custom_fields", async () => {
      extendedDefinition();
      vi.mocked(requirementsApi.create).mockResolvedValueOnce({
        ...MOCK_REQUIREMENT,
        id: "req-new",
      } as any);
      const user = userEvent.setup();
      renderEditor();

      await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
      await user.click(screen.getByTestId("create-req-btn"));
      await screen.findByTestId("artifact-form-create");

      // The extended attribute renders like any other definition field.
      expect(screen.getByTestId("artifact-field-sap_id")).toBeInTheDocument();

      await user.type(screen.getByTestId("req-new-title-input"), "New Req");
      await user.type(screen.getByTestId("artifact-field-sap_id"), "SAP-4711");
      await user.click(screen.getByTestId("req-new-save-btn"));

      await waitFor(() =>
        expect(requirementsApi.create).toHaveBeenCalledWith(
          expect.objectContaining({
            title: "New Req",
            custom_fields: { sap_id: "SAP-4711" },
          })
        )
      );
    });

    it("exposes the legacy create automation selectors on the definition-driven path (testid contract)", async () => {
      extendedDefinition();
      const user = userEvent.setup();
      renderEditor();

      await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
      await user.click(screen.getByTestId("create-req-btn"));
      await screen.findByTestId("artifact-form-create");

      // E2E drives the create dialog through req-new-title-input /
      // req-new-save-btn (wk-helpers.createRequirement et al.) — these must
      // exist on the definition-driven path, not only on the fallback.
      const title = screen.getByTestId("req-new-title-input");
      expect(title.tagName).toBe("INPUT");
      await user.type(title, "Contract title");
      const save = screen.getByTestId("req-new-save-btn");
      expect(save).toBeEnabled();
      // Other fields keep their generic ids (only title/save are contract).
      expect(screen.getByTestId("artifact-field-description")).toBeInTheDocument();
      // The definition path must not ALSO render the legacy fallback form.
      expect(screen.queryByTestId("create-req-form")).not.toBeInTheDocument();
    });

    it("does not render an editable:false field as an input", async () => {
      extendedDefinition();
      const user = userEvent.setup();
      renderEditor();

      await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
      await user.click(screen.getByTestId("create-req-btn"));
      await screen.findByTestId("artifact-form-create");

      // The identity field is definition-locked; a create payload must not
      // offer an editable control for it.
      expect(screen.queryByTestId("artifact-field-uid")).not.toBeInTheDocument();
    });

    it("names every missing required field on click and clears them as they are filled (#1732)", async () => {
      extendedDefinition();
      const user = userEvent.setup();
      renderEditor();

      await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
      await user.click(screen.getByTestId("create-req-btn"));
      await screen.findByTestId("artifact-form-create");

      const save = screen.getByTestId("req-new-save-btn");
      // The action is reachable in every state; the click is what reports.
      expect(save).toBeEnabled();

      await user.click(save);
      const alerts = await screen.findAllByRole("alert");
      expect(alerts.length).toBeGreaterThan(0);

      await user.type(screen.getByTestId("req-new-title-input"), "Only title");

      // Typing the value clears that field's message; others stay until filled.
      expect(screen.queryByTestId("req-new-title-input-error")).not.toBeInTheDocument();
    });

    it("falls back to the minimal dialog when the definition fails to load", async () => {
      vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValue(new Error("Network down"));
      const user = userEvent.setup();
      renderEditor();

      await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
      await user.click(screen.getByTestId("create-req-btn"));

      // The load error is announced, and the legacy minimal dialog renders.
      const loadError = await screen.findByTestId("artifact-form-load-error");
      expect(loadError).toHaveAttribute("role", "alert");
      expect(screen.getByTestId("create-req-form")).toBeInTheDocument();
      // The minimal dialog has exactly the three legacy fields — no
      // definition-driven sections/fields anywhere in the dialog.
      expect(screen.getByTestId("req-new-title-input")).toBeInTheDocument();
      expect(screen.getByTestId("req-new-description-input")).toBeInTheDocument();
      expect(screen.getByTestId("req-new-category-select")).toBeInTheDocument();
      expect(screen.queryByTestId("artifact-form-create")).not.toBeInTheDocument();
    });
  });
});

// ---------------------------------------------------------------------------
// GitHub #800 — focus trap / Tab order in the create dialog
//
// Root cause: the title input carried both `autoFocus` (native, queued-task
// timing per the HTML autofocus processing model) and the Dialog's
// `initialFocusRef` (synchronous, runs in a passive effect) — two competing
// focus-management mechanisms on the same element that could resolve in
// either order. In real-browser QA this misdirected initial focus onto the
// description field, and the Dialog's close button being first in DOM order
// put a destructive, unconfirmed action in the middle of the keyboard Tab
// flow. Fixed by removing the redundant `autoFocus` (RequirementEditors.tsx)
// and excluding the close button from the Tab cycle via `tabIndex={-1}`
// (shared Dialog.tsx, so all five create dialogs benefit).
// ---------------------------------------------------------------------------

describe("RequirementEditors — create dialog focus order (#800)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("focuses the title field — not the description — right after opening", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");

    expect(document.activeElement).toBe(screen.getByTestId("req-new-title-input"));
  });

  it("tabs through the form fields before ever reaching the close button", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));
    await screen.findByTestId("artifact-form-create");

    // Title has a value from the moment the dialog opens onward, so Save
    // becomes reachable as a real (non-disabled) Tab stop too — type it
    // first to exercise the *full* field order, not a truncated one.
    await user.type(screen.getByTestId("req-new-title-input"), "New Req");
    expect(document.activeElement).toBe(screen.getByTestId("req-new-title-input"));

    await user.tab();
    expect(document.activeElement).toBe(screen.getByTestId("artifact-field-description"));

    await user.tab();
    expect(document.activeElement).toBe(screen.getByTestId("artifact-field-category"));

    await user.tab();
    expect(document.activeElement).toBe(screen.getByTestId("artifact-form-cancel"));

    await user.tab();
    expect(document.activeElement).toBe(screen.getByTestId("req-new-save-btn"));

    // Issue #800: the ×-close button must never be a Tab stop — Tab from
    // the last field wraps straight back to the first one, not through ×.
    await user.tab();
    expect(document.activeElement).toBe(screen.getByTestId("req-new-title-input"));
    expect(document.activeElement).not.toBe(screen.getByTestId("req-new-dialog-close"));
  });
});

// ---------------------------------------------------------------------------
// R2/T1 (systemaudit 2026-09-02): role-gated write controls
//
// A live audit found that a "viewer" role saw the "Testfall generieren"
// trigger and the "KI-Ableitung" button (REQ-008) here — only the server
// rejected the actual write. Both must be genuinely absent from the DOM for
// a viewer, not merely disabled ("nicht gerendert, nicht nur deaktiviert").
// Since #1092 both live in one `<AiActionSection>`, so the section itself
// must be gone for a viewer, not just empty.
// Save/Delete/Status-ändern (owned by RequirementForm/RequirementList) are
// covered by their own colocated role-gate tests.
// ---------------------------------------------------------------------------

describe("RequirementEditors — role-gated write controls (R2/T1)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);

    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });

    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("does not render 'Testfall generieren' or the Ableiten button for a viewer", async () => {
    mockAuthRoles = ["viewer"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("req-derive-testcase-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("req-ai-derive-btn")).not.toBeInTheDocument();
    // #1092: the whole AI region is absent for a role without the capability
    // — not rendered as an empty box.
    expect(screen.queryByTestId("ai-actions-section")).not.toBeInTheDocument();
  });

  it("renders 'Testfall generieren' and the Ableiten button for an editor", async () => {
    mockAuthRoles = ["editor"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.getByTestId("req-derive-testcase-btn")).toBeInTheDocument();
    expect(screen.getByTestId("req-ai-derive-btn")).toBeInTheDocument();
    expect(screen.getByTestId("ai-actions-section")).toBeInTheDocument();
  });

  // Final review: the route's PageHeader primary action ("New Requirement")
  // was the last ungated create trigger on this route.
  it("does not render the 'New Requirement' primary action for a viewer", async () => {
    mockAuthRoles = ["viewer"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("create-req-btn")).not.toBeInTheDocument();
  });

  it("renders the 'New Requirement' primary action for an editor", async () => {
    mockAuthRoles = ["editor"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("create-req-btn")).toBeInTheDocument();
    });
  });

  // #2602: the detail form and the sibling custom-fields editor are write
  // surfaces too. A viewer saw them fully editable with an active Save button;
  // the click then ended in a silent dead-end. Both are now locked for a
  // viewer and stay editable for a write role.
  it("locks the requirement detail form for a viewer (#2602)", async () => {
    mockAuthRoles = ["viewer"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.getByTestId("artifact-field-title")).toBeDisabled();
    expect(screen.queryByTestId("artifact-form-save")).not.toBeInTheDocument();
    expect(screen.getByTestId("custom-field-add")).toBeDisabled();
  });

  it("keeps the requirement detail form editable for an editor (#2602)", async () => {
    mockAuthRoles = ["editor"];
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.getByTestId("artifact-field-title")).toBeEnabled();
    expect(screen.getByTestId("artifact-form-save")).toBeEnabled();
    expect(screen.getByTestId("custom-field-add")).toBeEnabled();
  });

  // I3: approver-only is a read-only DATA role but a workflow role. The
  // embedded status editor used to be disabled together with the rest of the
  // read-mode form, so the transition menu vanished for exactly the role whose
  // job is approving. The fields stay locked; the lifecycle menu must not.
  it("keeps the workflow transition menu for an approver while the fields are locked (I3)", async () => {
    mockAuthRoles = ["approver"];
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      ...REQ_DEFINITION,
      attributes: [
        ...REQ_DEFINITION.attributes,
        reqAttr({
          name: "status",
          type: "enum",
          editable: "workflow",
          section: "classification",
          order: -100,
        }),
      ],
    } as never);
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.getByTestId("artifact-field-title")).toBeDisabled();
    expect(await screen.findByTestId("workflow-transition-trigger")).toBeInTheDocument();
  });

  it("still gives a viewer no workflow transition menu (I3)", async () => {
    mockAuthRoles = ["viewer"];
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockResolvedValue({
      ...REQ_DEFINITION,
      attributes: [
        ...REQ_DEFINITION.attributes,
        reqAttr({
          name: "status",
          type: "enum",
          editable: "workflow",
          section: "classification",
          order: -100,
        }),
      ],
    } as never);
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("artifact-field-title")).toBeInTheDocument();
    });
    expect(screen.getByTestId("artifact-field-title")).toBeDisabled();
    // The read-only badge still renders; the menu does not.
    expect(await screen.findByTestId("workflow-status-editor")).toBeInTheDocument();
    expect(screen.queryByTestId("workflow-transition-trigger")).not.toBeInTheDocument();
  });
});

/**
 * Issue #955 — the requirement create dialog is modal (`aria-modal="true"`)
 * but was measured with `aria-label: null`. The shared <Dialog> primitive
 * derives the accessible name from its `title` prop via `aria-labelledby`,
 * so the call site has to pass a real, translated title.
 */
describe("RequirementEditors — create dialog accessible name (issue #955)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();

    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [MOCK_REQUIREMENT],
      count: 1,
    } as any);
    vi.mocked(requirementsApi.listAll).mockResolvedValue([MOCK_REQUIREMENT] as any);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  it("exposes the create dialog under its translated title", async () => {
    const user = userEvent.setup();
    renderEditor();

    await waitFor(() => expect(screen.getByTestId("create-req-btn")).toBeInTheDocument());
    await user.click(screen.getByTestId("create-req-btn"));

    expect(screen.getByTestId("req-new-dialog")).toHaveAccessibleName(
      /new requirement|neue anforderung/i
    );
  });
});

// Task 5 (Schnitt 2b): the derivation chain moved into the footer. Pin one
// footer as a SplitView sibling, an empty spine slot, zero chain RPCs while
// hidden, and the D2b status quo (footer + inspector both show link views).
describe("RequirementEditors — Task 5 trace footer host migration", () => {
  afterEach(() => {
    setTraceFooterVisible(true);
  });

  it("Task 9: moduleType + treeWidth/onTreeWidthChange/defaultTreeWidth reach SplitView", async () => {
    const storageKey = ["reqflow", "splitview", "treeWidth", "v2", "requirements"].join(".");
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
      renderEditor(MOCK_REQUIREMENT.id);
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
    renderEditor(MOCK_REQUIREMENT.id);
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
    renderEditor(MOCK_REQUIREMENT.id);
    await screen.findByTestId("splitview-detail");

    expect(screen.queryByTestId("trace-footer")).not.toBeInTheDocument();
    expect(tracelinksApi.impact).not.toHaveBeenCalled();
    expect(traceabilityApi.resolve).not.toHaveBeenCalled();
  });

  it("footer ON + inspector ON -> both link views are visible (D2b)", async () => {
    setTraceFooterVisible(true);
    renderEditor(MOCK_REQUIREMENT.id);

    await waitFor(() => {
      expect(screen.getByTestId("trace-footer")).toBeInTheDocument();
      expect(screen.getByTestId("artifact-inspector")).toBeInTheDocument();
    });
  });
});

// ---------------------------------------------------------------------------
// GitHub #2115 — clicking the row content must open the detail, exactly like
// clicking the tree node does. S2-10: `req-row-<id>` was a dead hit area; only
// `req-list-tree-node-<id>` navigated.
// ---------------------------------------------------------------------------
describe("RequirementEditors — row click opens the detail (#2115)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    // A readable uid is part of the fixture so the row's identity line — and
    // the copy control inside it — are both rendered (a legacy row without a
    // uid shows the opaque prefix and offers nothing to copy).
    const requirement = { ...MOCK_REQUIREMENT, uid: "REQ-001" };
    vi.mocked(requirementsApi.list).mockResolvedValue({
      results: [requirement],
      count: 1,
      next: null,
      previous: null,
    });
    vi.mocked(requirementsApi.listAll).mockResolvedValue([requirement]);
    vi.mocked(requirementsApi.get).mockResolvedValue(MOCK_REQUIREMENT);
    vi.mocked(tracelinksApi.listForArtifact).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
    vi.mocked(testcasesApi.list).mockResolvedValue({
      count: 0,
      next: null,
      previous: null,
      results: [],
    });
  });

  function RouteProbe(): JSX.Element {
    const { id } = useParams<{ id: string }>();
    return <div data-testid="route-probe">{id}</div>;
  }

  function renderWithProbe(): void {
    sessionStorage.setItem("reqflow_token", "test-token");
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/requirements"]}>
          <AuthProvider>
            <ThemeProvider>
              <WorkspaceProvider>
                <Routes>
                  <Route path="/requirements" element={<RequirementEditors />} />
                  <Route path="/requirements/:id" element={<RouteProbe />} />
                </Routes>
              </WorkspaceProvider>
            </ThemeProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );
  }

  it("navigates to the detail route when the row body is clicked", async () => {
    renderWithProbe();
    const row = await screen.findByTestId(`req-row-${MOCK_REQUIREMENT.id}`);

    fireEvent.click(row);

    await waitFor(() => {
      expect(screen.getByTestId("route-probe")).toHaveTextContent(MOCK_REQUIREMENT.id);
    });
  });

  it("navigates when the row's identifier line is clicked (dead zone, #2115)", async () => {
    // The real-browser defect: a pointer click on the row's identifier line
    // (where the row's geometric centre sits at phone/narrow widths) hit a
    // wrapper span that stopped propagation, so neither the row nor the tree
    // node ever saw it. The whole row body is one hit area now; only the copy
    // control itself stays standalone.
    renderWithProbe();
    await screen.findByTestId(`req-row-${MOCK_REQUIREMENT.id}`);
    const user = userEvent.setup();

    await user.click(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}-id`));

    await waitFor(() => {
      expect(screen.getByTestId("route-probe")).toHaveTextContent(MOCK_REQUIREMENT.id);
    });
  });

  it("does not navigate when the row's copy control is clicked", async () => {
    // Copying must stay standalone: it neither selects the row nor opens its
    // detail.
    renderWithProbe();
    await screen.findByTestId(`req-row-${MOCK_REQUIREMENT.id}`);
    const user = userEvent.setup();

    await user.click(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}-id-copy`));

    expect(screen.queryByTestId("route-probe")).not.toBeInTheDocument();
    expect(screen.getByTestId(`req-row-${MOCK_REQUIREMENT.id}`)).toBeInTheDocument();
  });
});
