/**
 * S0.1 condition 2 / V.5 (spec D4-O5) — the one-time "trees is the new default"
 * notice.
 *
 * `trees` became the default without being written as a `view` parameter, so a
 * URL without one silently changes the renderer. The notice explains that to an
 * existing user exactly once: it is shown only on the implicit default, never
 * on an explicit `view`, and dismissing it persists
 * `ui.connection_view.trees_notice_seen` at the user level. These tests pin the
 * four contracts that matter — show, stay hidden on an explicit view, stay
 * hidden when already acknowledged (including "no flash before the read
 * resolves"), and dismiss (hide immediately + write `true`, even if the write
 * fails).
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  type RenderResult,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import de from "../../i18n/locales/de.json";

import type { AllocationRow } from "../../api/allocation-view";
import { allocationViewApi } from "../../api/allocation-view";
import {
  connectionViewsApi,
  loadFiltersExpanded,
  loadShowEdges,
  loadTreesNoticeSeen,
  saveFiltersExpanded,
  saveShowEdges,
  saveTreesNoticeSeen,
} from "../../api/connection-views";
import { loadGroupsWithMembers } from "../../api/groups";
import { preferenceValuesApi } from "../../api/preference-values";
import { ConnectionView } from "./ConnectionView";

vi.mock("react-i18next", () => {
  function lookup(key: string): string | undefined {
    const value = key
      .split(".")
      .reduce<unknown>(
        (node, segment) =>
          node && typeof node === "object"
            ? (node as Record<string, unknown>)[segment]
            : undefined,
        de
      );
    return typeof value === "string" ? value : undefined;
  }
  return {
    useTranslation: () => ({
      t: (key: string, options?: Record<string, unknown>) => {
        const template = lookup(key) ?? key;
        if (!options) return template;
        return Object.entries(options).reduce(
          (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
          template
        );
      },
    }),
  };
});

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ roles: ["editor"] }),
}));

vi.mock("@xyflow/react", async () =>
  (await import("../../test/xyflow-stub")).createXyflowStub()
);

vi.mock("../../api/preference-values", () => ({
  preferenceValuesApi: {
    effective: vi.fn(),
    patchLevel: vi.fn(),
    getLevel: vi.fn(),
  },
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "T", preset: "standard" },
  }),
}));

vi.mock("../../api/allocation-view", () => ({
  allocationViewApi: {
    view: vi.fn(),
    tiers: vi.fn(),
    bulkAllocate: vi.fn(),
    deallocate: vi.fn(),
    suggestArchitecture: vi.fn(),
  },
}));

vi.mock("../../api/groups", () => ({
  loadGroupsWithMembers: vi.fn(),
  groupsApi: {
    list: vi.fn(),
    create: vi.fn(),
    members: vi.fn(),
    addMember: vi.fn(),
    removeMember: vi.fn(),
    moveMember: vi.fn(),
  },
}));

vi.mock("../../api/connection-views", () => ({
  connectionViewsApi: {
    load: vi.fn(),
    save: vi.fn(),
  },
  loadFiltersExpanded: vi.fn(),
  saveFiltersExpanded: vi.fn(),
  loadShowEdges: vi.fn(),
  saveShowEdges: vi.fn(),
  loadTreesNoticeSeen: vi.fn(),
  saveTreesNoticeSeen: vi.fn(),
}));

function requirement(overrides: Partial<AllocationRow>): AllocationRow {
  return {
    kind: "requirement",
    id: "r1",
    artifact_id: "art-r1",
    parent_id: null,
    sort_key: "a",
    title: "Bremsen",
    state: "draft",
    tier_key: null,
    tier_name: null,
    level: 1,
    type: "SyReq",
    category: "functional",
    allocated_to: null,
    allocation_trace_link_id: null,
    element_id: null,
    allocation_intent: "unassigned",
    locked: null,
    findings: [],
    group: null,
    ...overrides,
  };
}

function element(id: string, title: string): AllocationRow {
  return requirement({
    kind: "element",
    id,
    artifact_id: `art-${id}`,
    title,
    state: null,
    level: null,
    type: "component",
    category: null,
    allocation_intent: null,
  });
}

const RESPONSE = {
  results: [
    requirement({ id: "r1", title: "Bremsen" }),
    element("e1", "Bremse"),
  ],
  meta: {
    total: 2,
    unallocated: 1,
    locked: 0,
    findings: 0,
    page_size: 500,
    offset: 0,
  },
};

function renderView(initialPath = "/connections"): RenderResult {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <ConnectionView />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(allocationViewApi.view).mockResolvedValue(RESPONSE);
  vi.mocked(allocationViewApi.tiers).mockResolvedValue({
    workspace_id: "ws-1",
    tiers: [],
  });
  vi.mocked(allocationViewApi.bulkAllocate).mockResolvedValue({
    allocated: [],
  });
  vi.mocked(allocationViewApi.deallocate).mockResolvedValue(undefined);
  vi.mocked(connectionViewsApi.load).mockResolvedValue([]);
  vi.mocked(connectionViewsApi.save).mockResolvedValue(undefined);
  vi.mocked(loadGroupsWithMembers).mockResolvedValue([]);
  vi.mocked(loadFiltersExpanded).mockResolvedValue(false);
  vi.mocked(saveFiltersExpanded).mockResolvedValue(undefined);
  vi.mocked(loadShowEdges).mockResolvedValue(true);
  vi.mocked(saveShowEdges).mockResolvedValue(undefined);
  // Default of this suite: the notice is *not* acknowledged yet, so each test
  // opts in to "already seen" by overriding this.
  vi.mocked(loadTreesNoticeSeen).mockResolvedValue(false);
  vi.mocked(saveTreesNoticeSeen).mockResolvedValue(undefined);
  vi.mocked(preferenceValuesApi.effective).mockResolvedValue({
    workspace_id: "ws-1",
    values: {},
  });
});

describe("ConnectionView — one-time trees default notice (S0.1/V.5)", () => {
  it("shows the notice on the implicit default when it was never acknowledged", async () => {
    renderView();

    const notice = await screen.findByTestId("trees-default-notice");
    expect(notice).toBeInTheDocument();
    expect(loadTreesNoticeSeen).toHaveBeenCalledWith();
    // DE copy from the locale file, not a hardcoded string in the component.
    expect(notice).toHaveTextContent(
      "Neu: Bäume — die bisherige Ansicht findest du unter Architektur."
    );
  });

  it("renders nothing while the preference read is still unresolved", async () => {
    let resolveRead: (seen: boolean) => void = () => {};
    vi.mocked(loadTreesNoticeSeen).mockReturnValue(
      new Promise<boolean>((resolve) => {
        resolveRead = resolve;
      })
    );

    renderView();
    // The effect has run, but the promise has not settled: no flash.
    await act(async () => {});
    expect(screen.queryByTestId("trees-default-notice")).toBeNull();

    await act(async () => {
      resolveRead(false);
    });
    expect(await screen.findByTestId("trees-default-notice")).toBeVisible();
  });

  it("shows no notice for an explicit view parameter (architecture)", async () => {
    renderView("/connections?view=architecture");

    await waitFor(() => expect(loadTreesNoticeSeen).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("trees-default-notice")).toBeNull();
  });

  it("shows no notice when the default view is set explicitly", async () => {
    // The plan keeps the default implicit: `?view=trees` is an explicit choice,
    // so a user who bookmarked it must not be told about a default change.
    renderView("/connections?view=trees");

    await waitFor(() => expect(loadTreesNoticeSeen).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("trees-default-notice")).toBeNull();
  });

  it("shows no notice when the acknowledgement was already stored", async () => {
    vi.mocked(loadTreesNoticeSeen).mockResolvedValue(true);
    renderView();

    await waitFor(() => expect(loadTreesNoticeSeen).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByTestId("trees-default-notice")).toBeNull();
  });

  it("dismissing hides the notice immediately and persists `true`", async () => {
    renderView();
    await screen.findByTestId("trees-default-notice");

    fireEvent.click(screen.getByTestId("trees-default-notice-dismiss"));

    expect(screen.queryByTestId("trees-default-notice")).toBeNull();
    await waitFor(() =>
      expect(saveTreesNoticeSeen).toHaveBeenCalledWith(true)
    );
  });

  it("keeps the notice dismissed when the write fails, and reports it", async () => {
    vi.mocked(saveTreesNoticeSeen).mockRejectedValue(
      new Error("preference store unavailable")
    );
    renderView();
    await screen.findByTestId("trees-default-notice");

    fireEvent.click(screen.getByTestId("trees-default-notice-dismiss"));

    // Local state is authoritative: a failed write must not re-show the notice
    // in this session, and the view keeps working.
    expect(screen.queryByTestId("trees-default-notice")).toBeNull();
    expect(
      await screen.findByTestId("trees-default-notice-error")
    ).toHaveTextContent("preference store unavailable");
    expect(screen.getByTestId("connection-view")).toBeInTheDocument();
  });
});
