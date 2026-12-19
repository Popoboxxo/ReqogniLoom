/**
 * M-242/M-243/M-244 regression tests for the ICD API wrapper.
 *
 * - M-244: the version timeline must not stamp past versions with the
 *   current version's timestamp (unknown is `null`, not a copy).
 * - M-243: a failed tracelink fetch must propagate instead of looking like
 *   "this ICD has no links".
 * - M-242: touching links are classified into upstream and downstream
 *   buckets instead of everything landing in `upstream`.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGet = vi.fn();
const mockTracelinksList = vi.fn();

vi.mock("./client", () => ({
  apiClient: { get: (...a: unknown[]) => mockGet(...a) },
  getAllPages: vi.fn(),
  getList: vi.fn(),
}));

vi.mock("./tracelinks", () => ({
  tracelinksApi: { list: (...a: unknown[]) => mockTracelinksList(...a) },
}));

import { icdsApi, type IcdDetail } from "./icds";

const WS = "11111111-1111-1111-1111-111111111111";
const SRC = "22222222-2222-2222-2222-222222222222";
const TGT = "33333333-3333-3333-3333-333333333333";
const ICD = "44444444-4444-4444-4444-444444444444";

function detail(overrides: Partial<IcdDetail> = {}): IcdDetail {
  return {
    id: ICD,
    name: "ICD",
    workspace_id: WS,
    source_element_id: SRC,
    target_element_id: TGT,
    current_version: null,
    created_at: "2026-01-03T00:00:00Z",
    version: 3,
    direction: "unidirectional",
    interface_type: null,
    semantic_description: null,
    preconditions: [],
    postconditions: [],
    invariants: [],
    ...overrides,
  };
}

describe("icdsApi.getVersionTimeline (M-244)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("reports unknown timestamps for past versions instead of the current one", async () => {
    mockGet.mockResolvedValue(detail());

    const timeline = await icdsApi.getVersionTimeline(ICD);

    expect(timeline.map((e) => e.version_number)).toEqual([1, 2, 3]);
    expect(timeline.map((e) => e.is_current)).toEqual([false, false, true]);
    expect(timeline[0].created_at).toBeNull();
    expect(timeline[1].created_at).toBeNull();
    expect(timeline[2].created_at).toBe("2026-01-03T00:00:00Z");
  });

  it("keeps the current entry's timestamp unknown when the backend omits it", async () => {
    mockGet.mockResolvedValue(detail({ created_at: null, version: 1 }));

    const [entry] = await icdsApi.getVersionTimeline(ICD);

    expect(entry.created_at).toBeNull();
  });
});

describe("icdsApi.getTraceability (M-242/M-243)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("classifies touching links into upstream and downstream buckets", async () => {
    mockGet.mockResolvedValue(detail());
    mockTracelinksList.mockResolvedValue({
      count: 4,
      results: [
        { id: "in", source_id: "aaaa", target_id: SRC, link_type: "derives-from" },
        { id: "out", source_id: TGT, target_id: "bbbb", link_type: "satisfies" },
        { id: "internal", source_id: SRC, target_id: TGT, link_type: "depends-on" },
        { id: "unrelated", source_id: "cccc", target_id: "dddd", link_type: "verifies" },
      ],
    });

    const result = await icdsApi.getTraceability(ICD);

    // Incoming to an endpoint -> upstream; outgoing from an endpoint ->
    // downstream; a link between the two endpoints is both; unrelated links
    // appear in neither.
    expect(result.upstream_links.map((l) => l.id)).toEqual(["in", "internal"]);
    expect(result.downstream_links.map((l) => l.id)).toEqual(["out", "internal"]);
  });

  it("propagates a tracelink fetch failure instead of reporting no links", async () => {
    mockGet.mockResolvedValue(detail());
    mockTracelinksList.mockRejectedValue(new Error("tracelinks down"));

    await expect(icdsApi.getTraceability(ICD)).rejects.toThrow("tracelinks down");
  });

  it("tolerates a malformed tracelink page without inventing links", async () => {
    mockGet.mockResolvedValue(detail());
    mockTracelinksList.mockResolvedValue(undefined);

    const result = await icdsApi.getTraceability(ICD);

    expect(result.upstream_links).toEqual([]);
    expect(result.downstream_links).toEqual([]);
  });
});
