/**
 * GlobalSearch — relevance floor, fallback note, empty state and the ARIA
 * combobox keyboard contract (issue #2103).
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020, REQ-L3-SEARCH-001..009
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { GlobalSearch } from "./GlobalSearch";
import { searchApi, DEFAULT_SEARCH_MIN_SCORE } from "../../api/search";
import { requirementsApi } from "../../api/requirements";
import type { SearchResponse } from "../../api/search";
import { PLACEHOLDER_WORKSPACE_ID } from "../../utils/workspaceId";

vi.mock("../../api/search", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/search")>();
  return {
    ...actual,
    searchApi: { search: vi.fn() },
  };
});

vi.mock("../../api/requirements", () => ({
  requirementsApi: { listAll: vi.fn(), coverageReport: vi.fn() },
}));

const workspaceState = vi.hoisted(() => ({ activeWorkspaceId: "ws-1" }));

vi.mock("../../context/WorkspaceContext", () => ({
  DEFAULT_WORKSPACE: { id: "00000000-0000-0000-0000-000000000000", name: "default" },
  useWorkspace: () => ({ activeWorkspace: { id: workspaceState.activeWorkspaceId, name: "WS" } }),
}));

const TRANSLATIONS: Record<string, string> = {
  "nav.searchPlaceholder": "Alle Artefakte durchsuchen …",
  "nav.searchResults": "Suchergebnisse",
  "nav.searchNoResults": "Keine Treffer für „{{query}}“.",
  "nav.searchFailed": "Suche fehlgeschlagen. Bitte erneut versuchen.",
  "nav.searchShowAll": "Alle Treffer anzeigen",
  "nav.searchShowRelevantOnly": "Nur relevante Treffer anzeigen",
  "nav.searchModeKeywordOnly": "Semantische Suche nicht verfügbar — Stichwortsuche.",
  "nav.searchModeBackendFallback": "Semantische Suche über pgvector (Qdrant nicht verfügbar).",
  "nav.searchModePartial": "Semantische Treffer unvollständig.",
  "nav.searchLimitHint": "Suchanfragen sind auf {{max}} Zeichen begrenzt.",
  "nav.searching": "Suche läuft...",
  "nav.searchSuggestionBadge": "Filter",
  "nav.searchFilters": "Erkannte Filter",
  "nav.searchFilterRemove": "Filter entfernen",
  "nav.searchFilteredCount": "{{shown}} von {{total}} Treffern angezeigt",
};

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, arg?: unknown): string => {
      const template = TRANSLATIONS[key];
      if (template === undefined) return typeof arg === "string" ? arg : key;
      if (arg !== null && typeof arg === "object") {
        return Object.entries(arg as Record<string, unknown>).reduce(
          (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
          template
        );
      }
      return template;
    },
  }),
}));

function hit(id: string, title: string, score = 0.8) {
  return {
    id,
    artifact_type: "Requirement" as const,
    title,
    description: "",
    relevance_score: score,
    workspace_id: "ws-1",
  };
}

function response(overrides: Partial<SearchResponse> = {}): SearchResponse {
  return {
    results: [],
    total_count: 0,
    page: 1,
    limit: 10,
    query: "zzz",
    mode: "hybrid",
    mode_used: "hybrid",
    ...overrides,
  };
}

function LocationProbe(): JSX.Element {
  const location = useLocation();
  return <span data-testid="current-path">{location.pathname}</span>;
}

function renderSearch(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <GlobalSearch />
      <LocationProbe />
    </MemoryRouter>
  );
}

async function typeQuery(value: string): Promise<HTMLInputElement> {
  const input = screen.getByTestId("global-search") as HTMLInputElement;
  fireEvent.change(input, { target: { value } });
  return input;
}

describe("GlobalSearch (#2103)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    workspaceState.activeWorkspaceId = "ws-1";
  });

  it("applies the default relevance floor and asks for no more than a page", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    await typeQuery("ZZZUNSINN-GLOBAL-1795819999");

    await waitFor(() =>
      expect(searchApi.search).toHaveBeenCalledWith("ZZZUNSINN-GLOBAL-1795819999", "ws-1", {
        limit: 10,
        minScore: DEFAULT_SEARCH_MIN_SCORE,
      })
    );
  });

  it("shows a distinct empty state for a nonsense query instead of a hit wall", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    expect(screen.queryByTestId("global-search-empty")).not.toBeInTheDocument();

    await typeQuery("ZZZUNSINN-GLOBAL-1795819999");

    const empty = await screen.findByTestId("global-search-empty");
    expect(empty).toHaveTextContent("ZZZUNSINN-GLOBAL-1795819999");
    expect(screen.queryAllByTestId("global-search-result")).toHaveLength(0);
  });

  it("offers 'show all results' and re-runs the query without a floor", async () => {
    vi.mocked(searchApi.search)
      .mockResolvedValueOnce(response())
      .mockResolvedValueOnce(response({ results: [hit("r1", "Weak hit", 0.02)], total_count: 1 }));
    renderSearch();

    await typeQuery("zzz");
    // Wait for the first response to be rendered: the toggle lives in the
    // popup, which only carries rows once this query has an answer.
    await screen.findByTestId("global-search-empty");
    const toggle = screen.getByTestId("global-search-toggle-floor");
    expect(toggle).toHaveTextContent("Alle Treffer anzeigen");

    fireEvent.click(toggle);

    await waitFor(() =>
      expect(searchApi.search).toHaveBeenLastCalledWith("zzz", "ws-1", {
        limit: 10,
        minScore: 0,
      })
    );
    expect(await screen.findByText("Weak hit")).toBeInTheDocument();
    expect(screen.getByTestId("global-search-toggle-floor")).toHaveTextContent(
      "Nur relevante Treffer anzeigen"
    );
  });

  it("renders the muted note naming the pass that served a degraded result", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({
        results: [hit("r1", "Keyword hit")],
        total_count: 1,
        mode: "hybrid",
        mode_used: "keyword",
      })
    );
    renderSearch();

    await typeQuery("zzz");

    const note = await screen.findByTestId("global-search-mode-note");
    expect(note).toHaveTextContent("Stichwortsuche");
  });

  it("reports no fallback note when the semantic pass served the request", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({ results: [hit("r1", "Hybrid hit")], total_count: 1 })
    );
    renderSearch();

    await typeQuery("zzz");
    await screen.findByText("Hybrid hit");

    expect(screen.queryByTestId("global-search-mode-note")).not.toBeInTheDocument();
  });

  it("exposes the ARIA combobox contract on the input", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    const input = screen.getByTestId("global-search");
    expect(input).toHaveAttribute("role", "combobox");
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(input).toHaveAttribute("aria-autocomplete", "list");
    // aria-controls must name a real element, even while collapsed.
    const controls = input.getAttribute("aria-controls");
    expect(controls).toBeTruthy();
    expect(document.getElementById(controls as string)).not.toBeNull();
    expect(document.getElementById(controls as string)).toHaveAttribute("role", "listbox");
  });

  it("moves the active row with ArrowDown/ArrowUp and opens it with Enter", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({
        results: [hit("11111111-1111-1111-1111-111111111111", "First hit")],
        total_count: 1,
      })
    );
    renderSearch();

    const input = await typeQuery("hit");
    await screen.findByText("First hit");

    // Nothing is active until the user moves into the list.
    expect(input).not.toHaveAttribute("aria-activedescendant");

    fireEvent.keyDown(input, { key: "ArrowDown" });
    const activeId = input.getAttribute("aria-activedescendant");
    expect(activeId).toBeTruthy();
    const active = document.getElementById(activeId as string);
    expect(active).toHaveAttribute("role", "option");
    expect(active).toHaveAttribute("aria-selected", "true");
    expect(active).toHaveTextContent("First hit");
    expect(input).toHaveAttribute("aria-expanded", "true");

    // ArrowUp clamps at the first row instead of wrapping out of range.
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(input.getAttribute("aria-activedescendant")).toBe(activeId);

    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() =>
      expect(screen.getByTestId("current-path")).toHaveTextContent(
        "/requirements/11111111-1111-1111-1111-111111111111"
      )
    );
  });

  it("Escape closes the list and clears the active descendant", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({ results: [hit("r1", "A hit")], total_count: 1 })
    );
    renderSearch();

    const input = await typeQuery("hit");
    await screen.findByText("A hit");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveAttribute("aria-activedescendant");

    fireEvent.keyDown(input, { key: "Escape" });

    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(input).not.toHaveAttribute("aria-activedescendant");
    expect(input).toHaveValue("hit");
    const listbox = document.getElementById(
      input.getAttribute("aria-controls") as string
    ) as HTMLElement;
    expect(listbox.closest("[hidden]")).not.toBeNull();
  });

  it("renders a failure state distinct from the empty state", async () => {
    vi.mocked(searchApi.search).mockRejectedValue(new Error("boom"));
    renderSearch();

    await typeQuery("zzz");

    const failure = await screen.findByTestId("global-search-error");
    expect(within(failure).queryByTestId("global-search-empty")).toBeNull();
    expect(failure).toHaveTextContent("Suche fehlgeschlagen");
  });

  it("Tab closes the popup without swallowing the key", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({ results: [hit("r1", "A hit")], total_count: 1 })
    );
    renderSearch();

    const input = await typeQuery("hit");
    await screen.findByText("A hit");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveAttribute("aria-activedescendant");

    // `fireEvent` returns false when a handler called preventDefault; Tab must
    // let focus move onward, so the event stays un-cancelled.
    const notCancelled = fireEvent.keyDown(input, { key: "Tab" });
    expect(notCancelled).toBe(true);
    expect(input).toHaveAttribute("aria-expanded", "false");
    expect(input).not.toHaveAttribute("aria-activedescendant");
  });

  it("keeps status rows outside the listbox so it only owns options", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    await typeQuery("zzz");
    const empty = await screen.findByTestId("global-search-empty");

    const listbox = screen.getByRole("listbox");
    expect(listbox.contains(empty)).toBe(false);
    // Every listbox child is a list item wrapping an option.
    for (const child of Array.from(listbox.children)) {
      expect(child.tagName).toBe("LI");
      expect(child.querySelector('[role="option"]')).not.toBeNull();
    }
  });

  // #2341: the workspace bootstrap starts on a placeholder id and only swaps
  // in the validated workspace after GET /workspaces/ resolves. Searching the
  // placeholder queried a workspace the user cannot see (always zero hits).
  it("does not search against the workspace bootstrap placeholder", async () => {
    workspaceState.activeWorkspaceId = PLACEHOLDER_WORKSPACE_ID;
    renderSearch();

    const input = await typeQuery("zzz");
    fireEvent.keyDown(input, { key: "Enter" });

    expect(searchApi.search).not.toHaveBeenCalled();
  });

  it("replays a query typed before the workspace was validated", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    workspaceState.activeWorkspaceId = PLACEHOLDER_WORKSPACE_ID;
    const { rerender } = renderSearch();

    const input = await typeQuery("zzz");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(searchApi.search).not.toHaveBeenCalled();

    workspaceState.activeWorkspaceId = "ws-1";
    rerender(
      <MemoryRouter initialEntries={["/"]}>
        <GlobalSearch />
        <LocationProbe />
      </MemoryRouter>
    );

    await waitFor(() =>
      expect(searchApi.search).toHaveBeenCalledWith("zzz", "ws-1", {
        limit: 10,
        minScore: DEFAULT_SEARCH_MIN_SCORE,
      })
    );
    // The stale placeholder-era debounce must be cancelled by the replay, not
    // fire a second (gated) search afterwards.
    expect(searchApi.search).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId("global-search-empty")).toBeInTheDocument();
  });

  it("cancels a placeholder-era debounce so it cannot clear the replayed hits", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    workspaceState.activeWorkspaceId = PLACEHOLDER_WORKSPACE_ID;
    const { rerender } = renderSearch();

    // No Enter: the 300 ms debounce stays armed with the placeholder closure.
    await typeQuery("zzz");

    workspaceState.activeWorkspaceId = "ws-1";
    rerender(
      <MemoryRouter initialEntries={["/"]}>
        <GlobalSearch />
        <LocationProbe />
      </MemoryRouter>
    );

    await waitFor(() => expect(searchApi.search).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId("global-search-empty")).toBeInTheDocument();

    // Past the original debounce window: had the stale timer survived, its
    // placeholder closure would reset() the popup away.
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(searchApi.search).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("global-search-empty")).toBeInTheDocument();
  });

  it("offers a filter suggestion while typing and applies it", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    await typeQuery("offene Risi");

    const suggestion = await screen.findByTestId("global-search-suggestion");
    expect(suggestion).toHaveTextContent("Risiko");

    fireEvent.click(suggestion);

    const input = screen.getByTestId("global-search") as HTMLInputElement;
    expect(input.value).toBe("offene Risiko");
    await waitFor(() =>
      expect(searchApi.search).toHaveBeenCalledWith("offene Risiko", "ws-1", expect.anything())
    );
  });

  it("shows the recognised filters as removable chips", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(response());
    renderSearch();

    await typeQuery("Risiko offen");

    const chips = await screen.findAllByTestId("global-search-filter-chip");
    expect(chips.map((chip) => chip.textContent)).toEqual(["Risiko ×", "offen ×"]);

    fireEvent.click(chips[0]);

    const input = screen.getByTestId("global-search") as HTMLInputElement;
    expect(input.value).toBe("offen");
    await waitFor(() =>
      expect(searchApi.search).toHaveBeenCalledWith("offen", "ws-1", expect.anything())
    );
  });

  it("answers a requirement-only sentence from the requirement list, not similarity", async () => {
    vi.mocked(requirementsApi.listAll).mockResolvedValue([
      {
        id: "11111111-1111-1111-1111-111111111111",
        workspace_id: "ws-1",
        title: "Begrüßung doppelt",
        description: "",
        status: "Entwurf",
      },
    ] as never);
    vi.mocked(requirementsApi.coverageReport).mockResolvedValue({
      summary: { uncovered_requirement_ids: ["11111111-1111-1111-1111-111111111111"] },
      requirements: [],
    } as never);
    renderSearch();

    await typeQuery("offene Anforderungen ohne Testfall");

    await waitFor(() => expect(requirementsApi.listAll).toHaveBeenCalledWith("ws-1", {}));
    expect(requirementsApi.coverageReport).toHaveBeenCalledWith("ws-1");
    expect(searchApi.search).not.toHaveBeenCalled();
    const results = await screen.findAllByTestId("global-search-result");
    expect(results).toHaveLength(1);
    expect(results[0]).toHaveTextContent("Begrüßung doppelt");
  });

  it("#2750 shows no-reliable-match state and allows showing all results", async () => {
    vi.mocked(searchApi.search)
      .mockResolvedValueOnce(
        response({
          results: [],
          total_count: 0,
          no_reliable_match: true,
          min_score_applied: 0.4,
          partial_index: false,
        })
      )
      .mockResolvedValueOnce(
        response({
          results: [hit("r1", "Weak hit", 0.02)],
          total_count: 1,
          no_reliable_match: false,
          min_score_applied: 0,
        })
      );
    renderSearch();

    await typeQuery("zzzzqqqq");
    expect(await screen.findByTestId("global-search-empty")).toBeInTheDocument();
    const showAll = await screen.findByTestId("global-search-show-all");
    fireEvent.click(showAll);

    expect(await screen.findByText("Weak hit")).toBeInTheDocument();
    expect(searchApi.search).toHaveBeenLastCalledWith("zzzzqqqq", "ws-1", {
      limit: 10,
      minScore: 0,
    });
  });

  it("#2750 shows partial-index coverage warning", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      response({
        results: [hit("r1", "Hit")],
        total_count: 1,
        partial_index: true,
      })
    );
    renderSearch();

    await typeQuery("login");
    expect(await screen.findByTestId("global-search-result")).toBeInTheDocument();
    expect(screen.getByTestId("global-search-partial-index")).toBeInTheDocument();
  });
});
