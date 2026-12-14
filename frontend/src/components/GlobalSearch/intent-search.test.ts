/**
 * intent-search (#2477) — a parsed intent resolved through existing endpoints.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020, REQ-L3-SEARCH-001..009
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { requirementsApi } from "../../api/requirements";
import { searchApi } from "../../api/search";
import { resolveIntentSearch } from "./intent-search";
import { parseSearchIntent } from "./search-intent";

vi.mock("../../api/requirements", () => ({
  requirementsApi: { listAll: vi.fn(), coverageReport: vi.fn() },
}));

vi.mock("../../api/search", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/search")>();
  return { ...actual, searchApi: { search: vi.fn() } };
});

const WS = "ws-1";
const OPTIONS = { minScore: 0.4, showAll: false, displayLimit: 10 };

function requirement(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    workspace_id: WS,
    title: `Title ${id}`,
    description: "",
    status: "Entwurf",
    ...overrides,
  };
}

function hit(id: string, artifactType: string, status?: string) {
  return {
    id,
    artifact_type: artifactType,
    title: `Hit ${id}`,
    description: "",
    relevance_score: 0.9,
    workspace_id: WS,
    status,
  };
}

function searchResponse(results: unknown[]) {
  return {
    results,
    total_count: results.length,
    page: 1,
    limit: 50,
    query: "q",
    mode: "hybrid",
    mode_used: "hybrid",
  };
}

describe("resolveIntentSearch (#2477)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("answers a requirement-only sentence from the real requirement list, not similarity", async () => {
    vi.mocked(requirementsApi.listAll).mockResolvedValue([
      requirement("r1"),
      requirement("r2", { status: "Freigegeben" }),
      requirement("r3"),
    ] as never);
    vi.mocked(requirementsApi.coverageReport).mockResolvedValue({
      summary: { uncovered_requirement_ids: ["r1", "r3"] },
      requirements: [],
    } as never);

    const result = await resolveIntentSearch(
      parseSearchIntent("offene Anforderungen ohne Testfall"),
      "offene Anforderungen ohne Testfall",
      WS,
      OPTIONS
    );

    expect(requirementsApi.listAll).toHaveBeenCalledWith(WS, {});
    expect(requirementsApi.coverageReport).toHaveBeenCalledWith(WS);
    expect(searchApi.search).not.toHaveBeenCalled();
    expect(result.hits.map((h) => h.id)).toEqual(["r1", "r3"]);
    expect(result.total).toBe(2);
  });

  it("passes 'ohne Architektur' to the list endpoint as allocated=false", async () => {
    vi.mocked(requirementsApi.listAll).mockResolvedValue([] as never);

    await resolveIntentSearch(
      parseSearchIntent("Anforderungen ohne Architektur"),
      "Anforderungen ohne Architektur",
      WS,
      OPTIONS
    );

    expect(requirementsApi.listAll).toHaveBeenCalledWith(WS, { allocated: false });
  });

  it("matches free text against title and description client-side", async () => {
    vi.mocked(requirementsApi.listAll).mockResolvedValue([
      requirement("r1", { title: "Login" }),
      requirement("r2", { description: "the login form validates" }),
      requirement("r3", { title: "Export" }),
    ] as never);

    const result = await resolveIntentSearch(
      parseSearchIntent("Anforderung Login"),
      "Anforderung Login",
      WS,
      OPTIONS
    );

    expect(result.hits.map((h) => h.id)).toEqual(["r1", "r2"]);
  });

  it("sends only documented type filters and post-filters the rest", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(
      searchResponse([hit("a", "Risk", "Entwurf"), hit("b", "Requirement", "Entwurf")]) as never
    );

    const result = await resolveIntentSearch(parseSearchIntent("Risiko"), "Risiko", WS, OPTIONS);

    // Risk is not in the endpoint's documented type filter → no `type` param.
    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.type).toBeUndefined();
    // Structured filter → no similarity floor, wider candidate window.
    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.minScore).toBe(0);
    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.limit).toBe(50);
    expect(result.hits.map((h) => h.id)).toEqual(["a"]);
  });

  it("keeps the similarity floor for a plain text query", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(searchResponse([]) as never);

    await resolveIntentSearch(parseSearchIntent("JSON Felder"), "JSON Felder", WS, OPTIONS);

    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.minScore).toBe(0.4);
    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.limit).toBe(10);
  });

  it("forwards a supported type filter to the search endpoint", async () => {
    vi.mocked(searchApi.search).mockResolvedValue(searchResponse([]) as never);

    await resolveIntentSearch(
      parseSearchIntent("Testfall für Anforderungen"),
      "Testfall für Anforderungen",
      WS,
      OPTIONS
    );

    expect(vi.mocked(searchApi.search).mock.calls[0][2]?.type).toEqual(["Requirement", "TestCase"]);
  });
});
