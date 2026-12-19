/**
 * M-1084: preferencesApi.get decides "no preference row yet" on the HTTP
 * status (404), not on an error-code string.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGet = vi.fn();

vi.mock("./client", () => ({
  apiClient: { get: (...args: unknown[]) => mockGet(...args), patch: vi.fn() },
}));

import { ApiRequestError } from "./errors";
import { preferencesApi } from "./preferences";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

describe("preferencesApi.get", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns null on a 404 (no preference row yet)", async () => {
    mockGet.mockRejectedValueOnce(
      new ApiRequestError({ status: 404, code: "NOT_FOUND", message: "Not found" })
    );
    await expect(preferencesApi.get(WORKSPACE)).resolves.toBeNull();
  });

  it("rethrows a non-404 error even when its code reads NOT_FOUND", async () => {
    const serverError = new ApiRequestError({
      status: 500,
      code: "NOT_FOUND",
      message: "boom",
    });
    mockGet.mockRejectedValueOnce(serverError);
    await expect(preferencesApi.get(WORKSPACE)).rejects.toBe(serverError);
  });

  it("parses the sparse override map and the master flag", async () => {
    mockGet.mockResolvedValueOnce({
      id: "p1",
      user_id: "u1",
      workspace_id: WORKSPACE,
      optional_artifact_visibility: { adr: true, risk: false, _hide_all_optional: true },
    });
    await expect(preferencesApi.get(WORKSPACE)).resolves.toEqual({
      overrides: { adr: true, risk: false },
      hideAllOptional: true,
    });
  });
});
