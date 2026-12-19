/**
 * M-481: the PDF report goes through the central apiClient (same /api/v1
 * base, cookie credentials, typed errors) instead of a hand-rolled fetch.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiRequestError } from "./errors";
import { workspacesApi } from "./workspaces";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("workspacesApi.downloadPdfReport", () => {
  it("fetches the PDF through the client's /api/v1 base with cookie credentials", async () => {
    const pdf = new Blob(["%PDF-1.4"], { type: "application/pdf" });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      blob: async () => pdf,
    } as unknown as Response);

    await expect(workspacesApi.downloadPdfReport(WORKSPACE)).resolves.toBe(pdf);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [url, init] = fetchSpy.mock.calls[0];
    expect(url).toBe(`/api/v1/workspaces/${WORKSPACE}/reports/pdf/?layout=requirement_document`);
    expect(init?.credentials).toBe("same-origin");
  });

  it("encodes the layout parameter", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      blob: async () => new Blob([]),
    } as unknown as Response);

    await workspacesApi.downloadPdfReport(WORKSPACE, "traceability_matrix");
    expect(String(fetchSpy.mock.calls[0][0])).toContain("layout=traceability_matrix");
  });

  it("surfaces a backend error as the client's typed error", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ error: { code: "NOT_FOUND", message: "no such workspace" } }),
    } as unknown as Response);

    const error = await workspacesApi.downloadPdfReport(WORKSPACE).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiRequestError);
    expect((error as ApiRequestError).status).toBe(404);
    expect((error as ApiRequestError).message).toBe("no such workspace");
  });
});
