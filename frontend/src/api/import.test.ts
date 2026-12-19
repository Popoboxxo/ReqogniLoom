/**
 * M-1019: isReqifImportResult must validate every mandatory entity report,
 * not only `needs`, so a truncated 2xx body is not mistaken for a result.
 */
import { afterEach, describe, expect, it, vi } from "vitest";

import { importApi } from "./import";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

const REPORT = { created: 0, updated: 0, skipped: 0, failed: 0, errors: [], items: [] };

function file(): File {
  return new File(["<reqif/>"], "import.reqif", { type: "application/xml" });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("importApi.importReqif", () => {
  it("keeps a full v2 result envelope on a 207", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse(
        {
          success: true,
          dry_run: false,
          needs: REPORT,
          requirements: REPORT,
          relations: REPORT,
          warnings: ["one warning"],
        },
        207
      )
    );

    const result = await importApi.importReqif(WORKSPACE, file());
    expect(result.success).toBe(true);
    expect(result.warnings).toEqual(["one warning"]);
    expect(result.items).toEqual([]);
    expect(result.requirements).toEqual(REPORT);
  });

  it("rejects a truncated body that carries only some entity reports", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ success: true, needs: REPORT, requirements: REPORT })
    );

    await expect(importApi.importReqif(WORKSPACE, file())).rejects.toThrow(
      "ReqIF import failed (HTTP 200)"
    );
  });

  it("surfaces the backend message of a plain error envelope", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse({ error: { code: "VALIDATION_ERROR", message: "bad xml" } }, 400)
    );

    await expect(importApi.importReqif(WORKSPACE, file())).rejects.toThrow("bad xml");
  });
});
