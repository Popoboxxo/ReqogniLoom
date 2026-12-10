/**
 * AUD-045 (docs/audit/2026-12/2026-12-09-code-api-best-practice-consistency-audit.md)
 * — `tracelinksApi.listForArtifact` must walk every page of `/tracelinks/`.
 *
 * The backend paginates the endpoint (`PAGE_SIZE` = 25) and every consumer
 * treats the returned `results` as the complete link set of one artifact. A
 * first-page-only read therefore rendered an incomplete trace panel, an
 * incomplete upstream/downstream split, an incomplete impact expansion and a
 * possibly missed ADR successor.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

import { tracelinksApi, TRACELINK_PAGE_SIZE } from "./tracelinks";
import type { TraceLink } from "../types";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";
const ARTIFACT = "22222222-2222-2222-2222-222222222222";

function link(n: number): TraceLink {
  return {
    id: `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`,
    source_id: `source-${n}`,
    target_id: `target-${n}`,
    link_type: "derives-from",
    version: 1,
    created_at: "2026-12-09T00:00:00Z",
  };
}

interface Page {
  count: number;
  next: string | null;
  previous: string | null;
  results: TraceLink[];
}

function page(results: TraceLink[], next: string | null, count = results.length): Page {
  return { count, next, previous: null, results };
}

function response(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    json: async () => body,
    headers: { get: () => null },
  } as unknown as Response;
}

describe("tracelinksApi.listForArtifact (AUD-045)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("walks all pages and returns every link in order", async () => {
    const pages = [page([link(1), link(2)], "/tracelinks/?page=2", 3), page([link(3)], null, 3)];
    let call = 0;
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => response(pages[call++]));

    const result = await tracelinksApi.listForArtifact(WORKSPACE, ARTIFACT);

    expect(result.results.map((l) => l.id)).toEqual([link(1).id, link(2).id, link(3).id]);
    expect(result.count).toBe(3);
    expect(result.next).toBeNull();
    expect(result.previous).toBeNull();
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    // The walk asks for the endpoint's maximum page size on the first page.
    expect(String(fetchSpy.mock.calls[0][0])).toContain(`page_size=${TRACELINK_PAGE_SIZE}`);
  });

  it("keeps a single-page response unchanged", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(response(page([link(1)], null, 1)));

    const result = await tracelinksApi.listForArtifact(WORKSPACE, ARTIFACT);

    expect(result.results).toEqual([link(1)]);
    expect(result.count).toBe(1);
    expect(result.next).toBeNull();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it("stops when `next` repeats an already fetched URL", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const repeat = "/tracelinks/?page=2";
    const pages = [page([link(1)], repeat, 2), page([link(2)], repeat, 2)];
    let call = 0;
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => response(pages[call++]));

    const result = await tracelinksApi.listForArtifact(WORKSPACE, ARTIFACT);

    expect(result.results.map((l) => l.id)).toEqual([link(1).id, link(2).id]);
    // First page + one `next` fetch; the repeated URL is never fetched again.
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0][0]).toContain("repeats an already fetched URL");
    warn.mockRestore();
  });
});
