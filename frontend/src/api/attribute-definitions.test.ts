/**
 * M-1586 — a reorder conflict must expose the server's current definition.
 *
 * The 409 body is `{error, current}`, but `apiClient` throws a typed
 * `ApiRequestError` that keeps only the envelope fields. Without this the
 * documented `error.current` rebase path in `use-attribute-definition-draft`
 * was dead code.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";

const mockPost = vi.fn();
const mockGet = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

import { ApiRequestError } from "./errors";
import { attributeDefinitionsApi, type AttributeReorderConflict } from "./attribute-definitions";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";
const CURRENT = {
  item_type: "Requirement",
  preset: "standard",
  is_customized: true,
  version: 7,
  attributes: [],
  origins: {},
  sections: [],
};

function conflict(): ApiRequestError {
  return new ApiRequestError({
    status: 409,
    code: "CONFLICT",
    message: "version mismatch",
  });
}

describe("attributeDefinitionsApi reorder conflicts (M-1586)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockResolvedValue(CURRENT);
  });

  it("attaches the current definition to a workspace 409", async () => {
    const failure = conflict();
    mockPost.mockRejectedValue(failure);

    const rejection = await attributeDefinitionsApi
      .reorderWorkspace(WORKSPACE, "Requirement", { name: "title", section: "Base", version: 3 })
      .catch((exc: unknown) => exc);

    expect(rejection).toBe(failure);
    expect((rejection as AttributeReorderConflict).current).toEqual(CURRENT);
    expect(mockGet).toHaveBeenCalledWith(
      `/workspaces/${WORKSPACE}/attribute-definitions/Requirement/`
    );
  });

  it("attaches the current definition to a global 409", async () => {
    mockPost.mockRejectedValue(conflict());

    const rejection = await attributeDefinitionsApi
      .reorderGlobal("Requirement", "standard", { name: "title", section: "Base" })
      .catch((exc: unknown) => exc);

    expect((rejection as AttributeReorderConflict).current).toEqual(CURRENT);
    expect(mockGet).toHaveBeenCalledWith("/attribute-defaults/Requirement/standard/");
  });

  it("keeps the original conflict when the rebase read fails", async () => {
    const failure = conflict();
    mockPost.mockRejectedValue(failure);
    mockGet.mockRejectedValue(new Error("offline"));

    const rejection = await attributeDefinitionsApi
      .reorderWorkspace(WORKSPACE, "Requirement", { name: "title", section: "Base" })
      .catch((exc: unknown) => exc);

    expect(rejection).toBe(failure);
    expect((rejection as AttributeReorderConflict).current).toBeUndefined();
  });

  it("does not read the definition for a non-409 failure", async () => {
    const failure = new ApiRequestError({ status: 400, message: "invalid" });
    mockPost.mockRejectedValue(failure);

    await expect(
      attributeDefinitionsApi.reorderWorkspace(WORKSPACE, "Requirement", {
        name: "title",
        section: "Base",
      })
    ).rejects.toBe(failure);
    expect(mockGet).not.toHaveBeenCalled();
  });
});
