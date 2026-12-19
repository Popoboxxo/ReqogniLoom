/**
 * Requirement Bundle Export API — non-JSON (markdown/csv) error path.
 *
 * `apiClient.get` always parses JSON, so the text formats go through a raw
 * `fetch()`. That path used to throw a plain `Error`, losing the HTTP status
 * and the backend's stable error code (M-1085): callers could only tell a 403
 * from a 500 by parsing the message. These tests pin that the typed
 * `ApiRequestError` now carries both.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { requirementBundleApi } from "./requirementBundle";
import { ApiRequestError } from "./errors";

const ELEMENT = "22222222-2222-2222-2222-222222222222";

function errorResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("requirementBundleApi.exportRaw (text formats)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("keeps HTTP status and error code on the thrown error (M-1085)", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        errorResponse(403, {
          error: { code: "PERMISSION_DENIED", message: "No access to this element." },
        })
      )
    );

    const failure = requirementBundleApi.exportRaw(ELEMENT, {
      filter_mode: "all",
      output_format: "markdown",
    });

    await expect(failure).rejects.toBeInstanceOf(ApiRequestError);
    await expect(failure).rejects.toMatchObject({
      status: 403,
      code: "PERMISSION_DENIED",
      message: "No access to this element.",
    });
  });

  it("falls back to the default message for a non-JSON error body", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("gateway down", { status: 502 }))
    );

    await expect(
      requirementBundleApi.exportRaw(ELEMENT, {
        filter_mode: "all",
        output_format: "csv",
      })
    ).rejects.toMatchObject({
      status: 502,
      message: "Bundle export failed (HTTP 502)",
    });
  });

  it("returns the raw text body on success", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("# Bundle", {
          status: 200,
          headers: { "Content-Type": "text/markdown" },
        })
      )
    );

    await expect(
      requirementBundleApi.exportRaw(ELEMENT, {
        filter_mode: "all",
        output_format: "markdown",
      })
    ).resolves.toEqual({ format: "markdown", content: "# Bundle" });
  });
});
