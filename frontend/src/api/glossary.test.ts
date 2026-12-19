/**
 * Glossary API — update must never move a term between workspaces.
 *
 * `workspace_id` is create-only, but the create and update flows share one
 * payload object, so it can reach `update` at runtime even though the update
 * payload type omits it. The wrapper strips it before the PATCH.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const mockPatch = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    get: vi.fn(),
    post: vi.fn(),
    patch: (...args: unknown[]) => mockPatch(...args),
    delete: vi.fn(),
  },
  getAllPages: vi.fn(),
}));

import { glossaryApi, type GlossaryTermUpdatePayload } from "./glossary";

describe("glossaryApi.update", () => {
  beforeEach(() => mockPatch.mockReset());

  it("never forwards workspace_id to the PATCH", async () => {
    mockPatch.mockResolvedValue({ id: "t1" });
    const payload = { workspace_id: "w2", definition: "neu" } as GlossaryTermUpdatePayload & {
      workspace_id: string;
    };

    await glossaryApi.update("t1", payload);

    expect(mockPatch).toHaveBeenCalledWith("/glossary/t1/", { definition: "neu" });
  });

  it("forwards the remaining fields unchanged", async () => {
    mockPatch.mockResolvedValue({ id: "t1" });

    await glossaryApi.update("t1", { term: "Begriff", synonyms: ["A"] });

    expect(mockPatch).toHaveBeenCalledWith("/glossary/t1/", { term: "Begriff", synonyms: ["A"] });
  });
});
