/**
 * P3 Task 3.2 — connection view shell.
 *
 * Verifies that filters are URL state, that switching the renderer preserves
 * them, that a reloaded URL restores them, and that saved views create/apply
 * through the preference-backed saved-view API.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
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
  type SavedConnectionView,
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
          node && typeof node === "object" ? (node as Record<string, unknown>)[segment] : undefined,
        de
      );
    return typeof value === "string" ? value : undefined;
  }
  return {
    useTranslation: () => ({
      i18n: { language: "de", resolvedLanguage: "de" },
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

vi.mock("@xyflow/react", async () => (await import("../../test/xyflow-stub")).createXyflowStub());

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

// P6 Task 6.3: the connection view loads group membership for the `group`
// filter and the card's group field. These tests do not exercise groups, so
// the read answers an empty list; the filter itself is covered by
// `groups-filter.test.tsx`.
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
  // V.4: the "Weitere Filter" popover state is a user preference.
  loadFiltersExpanded: vi.fn(),
  saveFiltersExpanded: vi.fn(),
  loadShowEdges: vi.fn(),
  saveShowEdges: vi.fn(),
  // S0.1/V.5: the one-time trees-default acknowledgement.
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
    // Distinct artifact ids: the tree de-duplicates by Artifact id, and two
    // requirements never share one.
    requirement({
      id: "r2",
      title: "Lenken",
      sort_key: "b",
      artifact_id: "art-r2",
    }),
    element("e1", "Bremse"),
    element("e2", "Lenkung"),
  ],
  meta: { total: 4, unallocated: 2, locked: 0, findings: 0, page_size: 500, offset: 0 },
};

function fakeDataTransfer(): {
  setData: (key: string, value: string) => void;
  getData: (key: string) => string;
  effectAllowed: string;
} {
  const store: Record<string, string> = {};
  return {
    setData: (key: string, value: string) => {
      store[key] = value;
    },
    getData: (key: string) => store[key] ?? "",
    effectAllowed: "",
  };
}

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

/**
 * V.4: the free filters and the saved views live in the "Weitere Filter"
 * popover. Let the preference read settle first, then expand it — clicking
 * before the read resolves could be undone by the async `false`.
 */
async function openMoreFilters(): Promise<void> {
  await waitFor(() => expect(loadFiltersExpanded).toHaveBeenCalled());
  fireEvent.click(screen.getByTestId("filter-more-toggle"));
  await screen.findByTestId("filter-more");
}

beforeEach(() => {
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
  vi.mocked(loadGroupsWithMembers).mockResolvedValue([]);
  vi.mocked(connectionViewsApi.save).mockResolvedValue(undefined);
  vi.mocked(loadFiltersExpanded).mockResolvedValue(false);
  vi.mocked(saveFiltersExpanded).mockResolvedValue(undefined);
  // V.5: the edge overlay switch is a user preference (default on).
  vi.mocked(loadShowEdges).mockResolvedValue(true);
  vi.mocked(saveShowEdges).mockResolvedValue(undefined);
  // S0.1/V.5: the notice is already acknowledged in this suite, so its banner
  // does not sit between the assertions and the elements they address.
  vi.mocked(loadTreesNoticeSeen).mockResolvedValue(true);
  vi.mocked(saveTreesNoticeSeen).mockResolvedValue(undefined);
  vi.mocked(preferenceValuesApi.effective).mockResolvedValue({
    workspace_id: "ws-1",
    values: {},
  });
});

describe("ConnectionView — filters are URL state", () => {
  it("pushes a changed filter into the request query", async () => {
    renderView();
    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "bremse" },
    });

    await waitFor(() =>
      expect(allocationViewApi.view).toHaveBeenLastCalledWith(
        "ws-1",
        expect.objectContaining({ q: "bremse" })
      )
    );
  });

  it("keeps the filters when the renderer is switched", async () => {
    renderView();
    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "bremse" },
    });
    fireEvent.click(screen.getByTestId("quick-unallocated"));

    fireEvent.click(screen.getByTestId("view-switch-matrix"));

    expect(await screen.findByTestId("matrix-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("filter-q")).toHaveValue("bremse");
    expect(screen.getByTestId("quick-unallocated")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("view-switch-matrix")).toHaveAttribute("aria-pressed", "true");
    expect(allocationViewApi.view).toHaveBeenLastCalledWith(
      "ws-1",
      expect.objectContaining({ q: "bremse", allocated: false })
    );
  });

  it("offers the card graph as the fifth renderer and keeps the filters", async () => {
    renderView();
    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "bremse" },
    });

    fireEvent.click(screen.getByTestId("view-switch-graph"));

    expect(await screen.findByTestId("allocation-graph")).toBeInTheDocument();
    expect(screen.getByTestId("view-switch-graph")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("filter-q")).toHaveValue("bremse");
    expect(allocationViewApi.view).toHaveBeenLastCalledWith(
      "ws-1",
      expect.objectContaining({ q: "bremse" })
    );
  });

  it("restores filters and the renderer from the URL on load", async () => {
    renderView("/connections?q=bremse&allocated=false&view=two-column");

    expect(await screen.findByTestId("two-column-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("filter-q")).toHaveValue("bremse");
    expect(screen.getByTestId("quick-unallocated")).toHaveAttribute("aria-pressed", "true");
  });

  it("renders the counters from the read object's meta", async () => {
    renderView();
    await waitFor(() => expect(screen.getByTestId("counter-total")).toHaveTextContent("4"));
    expect(screen.getByTestId("counter-unallocated")).toHaveTextContent("2");
    expect(screen.getByTestId("counter-locked")).toHaveTextContent("0");
    expect(screen.getByTestId("counter-findings")).toHaveTextContent("0");
  });
});

describe("ConnectionView — default mode, alias and the edge switch (V.5)", () => {
  it("default_mode_matches_decision", async () => {
    renderView();

    // S0 = option (a): a URL without `view` opens the two trees.
    expect(await screen.findByTestId("allocation-trees-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("view-switch-trees")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("view-switch-architecture")).toHaveAttribute("aria-pressed", "false");

    // V.4: the assistant is presentational — the tree checkboxes are the one
    // selection, the action bar only reads it.
    expect(screen.getByTestId("assistant-selection-count")).toHaveTextContent("0 ausgewählt");
    expect(screen.queryByTestId("assistant-check-r1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("assistant-row-r1")).not.toBeInTheDocument();
  });

  it("tree_alias_opens_architecture", async () => {
    // Saved views written before V.5 carry `view=tree`.
    renderView("/connections?view=tree");

    expect(await screen.findByTestId("tree-renderer")).toBeInTheDocument();
    expect(screen.queryByTestId("allocation-trees-renderer")).not.toBeInTheDocument();
    expect(screen.getByTestId("view-switch-architecture")).toHaveAttribute("aria-pressed", "true");
  });

  it("five_switch_entries", async () => {
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    for (const mode of ["trees", "architecture", "two-column", "matrix", "graph"]) {
      expect(screen.getByTestId(`view-switch-${mode}`)).toBeInTheDocument();
    }
    // The pre-V.5 test id is gone — `tree` is not a mode any more.
    expect(screen.queryByTestId("view-switch-tree")).not.toBeInTheDocument();

    const group = screen.getByRole("group", { name: "Ansicht wechseln" });
    expect(within(group).getAllByRole("button")).toHaveLength(5);
  });

  it("show_edges_preference_persists_across_mode_switch", async () => {
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    const toggle = await screen.findByTestId("connection-view-show-edges");
    await waitFor(() => expect(toggle).toBeChecked());

    fireEvent.click(toggle);
    await waitFor(() => expect(saveShowEdges).toHaveBeenCalledWith(false));
    expect(toggle).not.toBeChecked();

    // Switch away and back: the state is page state and was persisted, so the
    // switch comes back off instead of resetting to the default.
    fireEvent.click(screen.getByTestId("view-switch-matrix"));
    await screen.findByTestId("matrix-renderer");
    fireEvent.click(screen.getByTestId("view-switch-trees"));
    await screen.findByTestId("allocation-trees-renderer");

    expect(screen.getByTestId("connection-view-show-edges")).not.toBeChecked();
    expect(saveShowEdges).toHaveBeenCalledTimes(1);
  });

  it("show_edges_off_hides_overlay_keeps_target_text", async () => {
    vi.mocked(allocationViewApi.view).mockResolvedValue({
      ...RESPONSE,
      results: [
        requirement({
          id: "r1",
          title: "Bremsen",
          allocated_to: "art-e1",
          element_id: "e1",
          allocation_trace_link_id: "link-1",
        }),
        element("e1", "Bremse"),
        element("e2", "Lenkung"),
      ],
    });
    vi.mocked(loadShowEdges).mockResolvedValue(false);

    renderView();
    expect(await screen.findByTestId("allocation-trees-renderer")).toBeInTheDocument();

    // Spec §5.8.13: no overlay …
    await waitFor(() => expect(screen.queryByTestId("allocation-edges")).not.toBeInTheDocument());
    // … but the target text on the row stays.
    expect(screen.getByTestId("alloc-target-r1")).toHaveTextContent("Bremse");
  });

  it("show_edges_write_survives_a_reload", async () => {
    // CI regression (E2E shard 1, connection-trees.spec.ts §5.8.13): the switch
    // flipped locally, the PATCH was still in flight, and an immediate reload
    // aborted it — the reload then painted the *old* value. The write path is
    // keepalive (`preference-values.ts`) so the request outlives the document;
    // this test drives the same sequence at unit level: click, unload while the
    // write is open, let it land, mount again with the store holding `false`.
    let persisted = true;
    let settleWrite: (() => void) | null = null;
    vi.mocked(loadShowEdges).mockImplementation(async () => persisted);
    vi.mocked(saveShowEdges).mockImplementation(
      (value: boolean) =>
        new Promise<void>((resolve) => {
          settleWrite = () => {
            persisted = value;
            resolve();
          };
        })
    );

    const first = renderView();
    const toggle = await screen.findByTestId("connection-view-show-edges");
    await waitFor(() => expect(toggle).toBeChecked());

    fireEvent.click(toggle);
    await waitFor(() => expect(saveShowEdges).toHaveBeenCalledWith(false));
    await waitFor(() => expect(settleWrite).not.toBeNull());

    // The reload: the document that issued the write is gone, the request is
    // not — it lands afterwards and the store keeps the new value.
    first.unmount();
    settleWrite!();
    await Promise.resolve();

    renderView();
    const reloaded = await screen.findByTestId("connection-view-show-edges");
    await waitFor(() => expect(reloaded).not.toBeChecked());
  });

  it("toggle_while_write_in_flight_keeps_the_last_click", async () => {
    // Two clicks faster than the network must not produce two racing PATCHes:
    // the second value waits for the first request, so the store cannot end up
    // with the *older* of the two (no out-of-order result).
    const writes: Array<{ value: boolean; settle: () => void }> = [];
    vi.mocked(saveShowEdges).mockImplementation(
      (value: boolean) =>
        new Promise<void>((resolve) => {
          writes.push({ value, settle: resolve });
        })
    );

    renderView();
    const toggle = await screen.findByTestId("connection-view-show-edges");
    await waitFor(() => expect(toggle).toBeChecked());

    fireEvent.click(toggle); // off — request 1 on the wire
    await waitFor(() => expect(writes).toHaveLength(1));
    fireEvent.click(toggle); // on again — queued, not sent
    expect(toggle).toBeChecked();
    expect(writes).toHaveLength(1);

    writes[0].settle();
    await waitFor(() => expect(writes).toHaveLength(2));
    // The last click wins, and it only started after the first one settled.
    expect(writes.map((write) => write.value)).toEqual([false, true]);
    writes[1].settle();

    // A failed predecessor must not flip the switch the user just set.
    await waitFor(() => expect(screen.getByTestId("connection-view-show-edges")).toBeChecked());
  });

  it("saved_view_with_old_params_still_works", async () => {
    // A saved view is a URL snapshot; `view=tree` still opens `Architektur`.
    renderView("/connections?q=bremse&allocated=false&view=tree");

    expect(await screen.findByTestId("tree-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("view-switch-architecture")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("filter-q")).toHaveValue("bremse");
    expect(screen.getByTestId("quick-unallocated")).toHaveAttribute("aria-pressed", "true");
  });
});

describe("ConnectionView — writes go through the atomic bulk endpoint", () => {
  it("allocates a dragged requirement via POST /trace-links/bulk/", async () => {
    // `Architektur` is a mode of its own since V.5, so the flow opts in.
    renderView("/connections?view=architecture");
    await screen.findByTestId("tree-renderer");

    const dataTransfer = fakeDataTransfer();
    fireEvent.dragStart(screen.getByTestId("req-row-r1"), { dataTransfer });
    fireEvent.drop(screen.getByTestId("element-node-e2"), { dataTransfer });

    await waitFor(() =>
      expect(allocationViewApi.bulkAllocate).toHaveBeenCalledWith([
        { requirement_id: "r1", element_id: "e2" },
      ])
    );
  });
});

describe("ConnectionView — saved views", () => {
  it("creates a saved view from the current filters and reapplies it", async () => {
    renderView();
    await openMoreFilters();

    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "bremse" },
    });
    fireEvent.change(screen.getByTestId("saved-view-name"), {
      target: { value: "Meine Sicht" },
    });
    fireEvent.click(screen.getByTestId("saved-view-save"));

    await waitFor(() => expect(connectionViewsApi.save).toHaveBeenCalled());
    const saved = vi.mocked(connectionViewsApi.save).mock.calls[0][0];
    expect(saved).toHaveLength(1);
    expect(saved[0].name).toBe("Meine Sicht");
    expect(saved[0].params.q).toBe("bremse");

    // Clear the filter, then re-apply the saved view.
    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "" },
    });
    await waitFor(() => expect(screen.getByTestId("filter-q")).toHaveValue(""));

    fireEvent.click(await screen.findByText("Meine Sicht"));
    await waitFor(() => expect(screen.getByTestId("filter-q")).toHaveValue("bremse"));
  });

  it("surfaces a rejected save instead of swallowing it", async () => {
    vi.mocked(connectionViewsApi.save).mockRejectedValue(new Error("preference store unavailable"));
    renderView();
    await openMoreFilters();

    fireEvent.change(screen.getByTestId("saved-view-name"), {
      target: { value: "Meine Sicht" },
    });
    fireEvent.click(screen.getByTestId("saved-view-save"));

    const alert = await screen.findByTestId("connection-view-saved-views-error");
    expect(alert).toHaveTextContent("preference store unavailable");
  });

  it("does not let the initial load revive a view deleted while it was in flight (M-1598)", async () => {
    let resolveLoad!: (views: SavedConnectionView[]) => void;
    vi.mocked(connectionViewsApi.load).mockReturnValue(
      new Promise<SavedConnectionView[]>((resolve) => {
        resolveLoad = resolve;
      })
    );
    renderView();
    await openMoreFilters();

    // Save one view before the initial load resolves, then delete it again.
    fireEvent.change(screen.getByTestId("saved-view-name"), {
      target: { value: "Zwischensicht" },
    });
    fireEvent.click(screen.getByTestId("saved-view-save"));
    const item = (await screen.findByText("Zwischensicht")).closest("li") as HTMLElement;
    fireEvent.click(within(item).getAllByRole("button")[1]);

    // The stale response still carries the deleted view.
    await act(async () => {
      resolveLoad([{ id: "stale", name: "Alte Sicht", params: {} }]);
    });

    await waitFor(() => expect(connectionViewsApi.save).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Alte Sicht")).not.toBeInTheDocument();
  });

  it("keeps an applied saved view when the renderer switches in the same commit window (H-197)", async () => {
    vi.mocked(connectionViewsApi.load).mockResolvedValue([
      { id: "v1", name: "Meine Sicht", params: { q: "bremse" } },
    ]);
    renderView();
    await openMoreFilters();

    // One commit window: apply the saved view, then switch the renderer. The
    // switch must build on the applied URL, not on the pre-apply one.
    act(() => {
      screen.getByTestId("saved-view-apply-v1").click();
      screen.getByTestId("view-switch-matrix").click();
    });

    expect(await screen.findByTestId("matrix-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("filter-q")).toHaveValue("bremse");
    await waitFor(() =>
      expect(allocationViewApi.view).toHaveBeenLastCalledWith(
        "ws-1",
        expect.objectContaining({ q: "bremse" })
      )
    );
  });
});

describe("ConnectionView — action bar and filter row (V.4)", () => {
  it("assistant_has_no_list", async () => {
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    // The bar is present, the second requirement list is not.
    expect(screen.getByTestId("allocation-assistant")).toBeInTheDocument();
    expect(screen.queryByTestId("assistant-row-r1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("assistant-check-r1")).not.toBeInTheDocument();
  });

  it("action_bar_visible_without_selection", async () => {
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    expect(screen.getByTestId("assistant-selection-count")).toHaveTextContent("0 ausgewählt");
    expect(screen.getByTestId("assistant-allocate")).toBeDisabled();
    expect(screen.getByTestId("assistant-suggest")).toBeEnabled();
  });

  it("select_all_counts_visible_unlocked_only", async () => {
    vi.mocked(allocationViewApi.view).mockResolvedValue({
      ...RESPONSE,
      results: [
        ...RESPONSE.results,
        requirement({
          id: "r3",
          title: "Gesperrt",
          sort_key: "c",
          artifact_id: "art-r3",
          locked: "Freigegeben",
        }),
      ],
    });
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    fireEvent.click(screen.getByTestId("assistant-select-all"));

    // r3 is frozen: the visible selection is the two unlocked rows.
    expect(screen.getByTestId("assistant-selection-count")).toHaveTextContent("2 ausgewählt");
  });

  it("filter_more_state_follows_preference", async () => {
    vi.mocked(loadFiltersExpanded).mockResolvedValue(true);
    renderView();

    // The stored preference opens the row without a click.
    expect(await screen.findByTestId("filter-more")).toBeInTheDocument();
    expect(screen.getByTestId("filter-more-toggle")).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(screen.getByTestId("filter-more-toggle"));

    await waitFor(() => expect(screen.queryByTestId("filter-more")).not.toBeInTheDocument());
    expect(saveFiltersExpanded).toHaveBeenCalledWith(false);
  });

  it("filters_expanded_survives_reload", async () => {
    vi.mocked(loadFiltersExpanded).mockResolvedValue(true);
    renderView();

    // A reload restores the row from the preference, not from the URL.
    expect(await screen.findByTestId("filter-more")).toBeInTheDocument();
    expect(loadFiltersExpanded).toHaveBeenCalled();
  });

  it("failed_preference_write_keeps_popover_open", async () => {
    vi.mocked(saveFiltersExpanded).mockRejectedValue(new Error("preference store unavailable"));
    renderView();
    await waitFor(() => expect(loadFiltersExpanded).toHaveBeenCalled());

    fireEvent.click(screen.getByTestId("filter-more-toggle"));

    expect(await screen.findByTestId("filter-more")).toBeInTheDocument();
    expect(await screen.findByTestId("filter-more-error")).toHaveTextContent(
      "preference store unavailable"
    );
  });

  it("unallocated_block_is_gone_and_marker_exists", async () => {
    renderView();
    await screen.findByTestId("allocation-trees-renderer");

    // The counted block is gone — the number lives in the header counter.
    expect(screen.queryByTestId("unallocated-block")).not.toBeInTheDocument();
    expect(screen.queryByTestId("unallocated-count")).not.toBeInTheDocument();
    expect(screen.getByTestId("counter-unallocated")).toHaveTextContent("2");

    // The state is now a row marker.
    expect(screen.getByTestId("unallocated-marker-r1")).toBeInTheDocument();
    expect(screen.getByTestId("unallocated-marker-r2")).toBeInTheDocument();
  });

  it("url_still_carries_filter_values", async () => {
    vi.mocked(allocationViewApi.tiers).mockResolvedValue({
      workspace_id: "ws-1",
      tiers: [
        {
          tier_key: "L1",
          name: { de: "System", en: "System" },
          position: 1,
          rule: "",
          from_end: null,
          level: 1,
        },
      ],
    });
    renderView();
    await openMoreFilters();

    fireEvent.change(screen.getByTestId("filter-q"), {
      target: { value: "bremse" },
    });
    fireEvent.change(screen.getByTestId("filter-tier"), {
      target: { value: "L1" },
    });

    await waitFor(() =>
      expect(allocationViewApi.view).toHaveBeenCalledWith(
        "ws-1",
        expect.objectContaining({
          q: "bremse",
          tier: "L1",
          kind: "requirement",
        })
      )
    );
    // Expanding the popover is a preference, not a filter: the URL keeps the
    // values (and gains nothing for the popover).
    expect(screen.getByTestId("filter-more")).toBeInTheDocument();
  });
});

/**
 * GH-2155 — a filter clear must survive a write that lands in the same commit
 * window.
 *
 * Reported from the E2E flow (`e2e/tests/connection-view.spec.ts`): after the
 * bulk allocation the user clears the "Nicht allokiert" chip and immediately
 * switches to the matrix. The chip came back *active* and the matrix rendered 0
 * rows although the read object was correct — 3 GETs, bulk POST 201.
 *
 * Cause: `setSearchParams`'s functional updater receives the *rendered* search
 * params (react-router 7.18.5), while the router commits navigation state in a
 * `startTransition`. A write that lands before the previous write has committed
 * is therefore computed from the pre-write URL and resurrects the filter the
 * user just cleared.
 */
describe("ConnectionView — filter writes never overwrite newer intent (#2155)", () => {
  it("keeps a cleared quick filter cleared when the renderer switch races the clear", async () => {
    // Query-aware read: the "Nicht allokiert" read is empty (the bulk
    // allocation exhausted it), the unfiltered read returns both rows. A stale
    // `allocated=false` therefore looks exactly like the E2E failure: an empty
    // matrix instead of the refetched rows.
    vi.mocked(allocationViewApi.view).mockImplementation(
      // `view`'s second parameter is defaulted (`query: AllocationViewQuery = {}`),
      // so `Parameters<typeof view>` makes it optional and a mock implementation
      // sees `AllocationViewQuery | undefined`. Restate the default here instead
      // of narrowing the body: every real call site relies on that default.
      async (_workspaceId, query = {}) => {
        if (query.kind === "element") {
          return {
            ...RESPONSE,
            results: [element("e1", "Bremse"), element("e2", "Lenkung")],
          };
        }
        const requirements =
          query.allocated === false
            ? []
            : [
                requirement({ id: "r1", title: "Bremsen" }),
                requirement({
                  id: "r2",
                  title: "Lenken",
                  sort_key: "b",
                  artifact_id: "art-r2",
                }),
              ];
        return {
          ...RESPONSE,
          results: requirements,
          meta: {
            ...RESPONSE.meta,
            total: requirements.length,
            unallocated: 0,
          },
        };
      }
    );

    renderView("/connections?allocated=false&view=trees");
    await waitFor(() =>
      expect(allocationViewApi.view).toHaveBeenCalledWith(
        "ws-1",
        expect.objectContaining({ kind: "requirement", allocated: false })
      )
    );
    expect(screen.getByTestId("quick-unallocated")).toHaveAttribute("aria-pressed", "true");

    // One commit window: clear the chip, then switch the renderer. The second
    // handler closes over the pre-clear URL unless the write path owns the
    // newest intent itself.
    act(() => {
      screen.getByTestId("quick-unallocated").click();
      screen.getByTestId("view-switch-matrix").click();
    });

    expect(await screen.findByTestId("matrix-renderer")).toBeInTheDocument();
    expect(screen.getByTestId("quick-unallocated")).toHaveAttribute("aria-pressed", "false");

    const requirementReads = vi
      .mocked(allocationViewApi.view)
      .mock.calls.filter(([, query]) => query?.kind === "requirement");
    const lastRequirementRead = requirementReads[requirementReads.length - 1]?.[1];
    if (lastRequirementRead === undefined) {
      // Both a guard and an assertion: without a requirement read the rest of
      // this test would silently pass on an empty call log.
      throw new Error("no requirement read was issued by the connection view");
    }
    expect(lastRequirementRead.allocated).toBeUndefined();

    // The matrix renders the refetched, unfiltered rows.
    expect(await screen.findByTestId("matrix-row-r1")).toBeInTheDocument();
    expect(screen.getByTestId("matrix-row-r2")).toBeInTheDocument();
  });
});
