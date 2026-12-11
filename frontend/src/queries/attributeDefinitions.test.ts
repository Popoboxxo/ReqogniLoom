/**
 * Issue #2344 — the attribute definition/schema reads are cached per
 * (workspace, item type) with a staleTime instead of being re-requested on
 * every artifact open.
 *
 * The API module is mocked, so the assertions are about the cache wrapper:
 * how many times the mocked request runs for repeated / concurrent / distinct
 * reads, and that a failure is not cached as an answer.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const { getWorkspace, getSchema } = vi.hoisted(() => ({
  getWorkspace: vi.fn(),
  getSchema: vi.fn(),
}));

vi.mock("../api/attribute-definitions", () => ({
  attributeDefinitionsApi: {
    getWorkspace: (...args: unknown[]) => getWorkspace(...args),
    getSchema: (...args: unknown[]) => getSchema(...args),
  },
}));

import { fetchAttributeDefinition, fetchAttributeSchema } from "./attributeDefinitions";
import { queryClient } from "./queryClient";

const DEFINITION = {
  item_type: "Requirement",
  preset: "standard",
  is_customized: false,
  version: 1,
  attributes: [],
  origins: {},
  sections: [],
};

describe("attribute definition caching (#2344)", () => {
  beforeEach(() => {
    queryClient.clear();
    getWorkspace.mockReset().mockResolvedValue(DEFINITION);
    getSchema.mockReset().mockResolvedValue([]);
  });

  it("serves a repeated definition read from the cache", async () => {
    await fetchAttributeDefinition("ws-1", "Requirement");
    await fetchAttributeDefinition("ws-1", "Requirement");

    expect(getWorkspace).toHaveBeenCalledTimes(1);
    expect(getWorkspace).toHaveBeenCalledWith("ws-1", "Requirement");
  });

  it("deduplicates concurrent definition reads into one request", async () => {
    await Promise.all([
      fetchAttributeDefinition("ws-1", "Requirement"),
      fetchAttributeDefinition("ws-1", "Requirement"),
    ]);

    expect(getWorkspace).toHaveBeenCalledTimes(1);
  });

  it("keeps a different item type on its own cache entry", async () => {
    await fetchAttributeDefinition("ws-1", "Requirement");
    await fetchAttributeDefinition("ws-1", "Risk");

    expect(getWorkspace).toHaveBeenCalledTimes(2);
  });

  it("keeps a different workspace on its own cache entry", async () => {
    await fetchAttributeDefinition("ws-1", "Requirement");
    await fetchAttributeDefinition("ws-2", "Requirement");

    expect(getWorkspace).toHaveBeenCalledTimes(2);
  });

  it("caches the schema per workspace and item type", async () => {
    await fetchAttributeSchema("ws-1", "Requirement");
    await fetchAttributeSchema("ws-1", "Requirement");
    await fetchAttributeSchema("ws-1", "Risk");

    expect(getSchema).toHaveBeenCalledTimes(2);
  });

  it("does not cache a failed read", async () => {
    getWorkspace.mockRejectedValueOnce(new Error("boom")).mockResolvedValueOnce(DEFINITION);

    await expect(fetchAttributeDefinition("ws-1", "Requirement")).rejects.toThrow("boom");
    await fetchAttributeDefinition("ws-1", "Requirement");

    expect(getWorkspace).toHaveBeenCalledTimes(2);
  });
});
