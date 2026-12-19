/**
 * Co-located tests for the API-key wrapper.
 *
 * M-336: the listing endpoint paginates. The wrapper used to request page 1
 * with `page_size=100` and throw the paginator's `next` link away, so a user
 * with more than 100 keys saw a silently truncated list.
 */

import { afterEach, describe, expect, it, vi } from "vitest";

import { apiKeysApi, type ApiKeyMetadata } from "./api-keys";

function key(id: string): ApiKeyMetadata {
  return {
    id,
    name: `key-${id}`,
    created_at: null,
    last_used_at: null,
    revoked: false,
  };
}

/** Success response mock; `text()` is what the client reads the body with. */
function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    headers: { get: () => null },
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("apiKeysApi.list", () => {
  it("follows the paginator's next link instead of truncating at 100 keys (M-336)", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        jsonResponse({
          count: 3,
          next: "http://backend:8001/api/v1/api-keys/?page=2&page_size=100",
          previous: null,
          results: [key("k1"), key("k2")],
        })
      )
      .mockResolvedValueOnce(
        jsonResponse({
          count: 3,
          next: null,
          previous: "http://backend:8001/api/v1/api-keys/?page_size=100",
          results: [key("k3")],
        })
      );

    const keys = await apiKeysApi.list();

    expect(keys.map((entry) => entry.id)).toEqual(["k1", "k2", "k3"]);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    expect(String(fetchSpy.mock.calls[0][0])).toContain("/api-keys/?page_size=100");
    // next is an absolute backend URL; the client strips it to the API path.
    expect(String(fetchSpy.mock.calls[1][0])).toBe("/api/v1/api-keys/?page=2&page_size=100");
  });

  it("passes a bare array through (older backend in the deprecation window)", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(jsonResponse([key("k1")]));

    await expect(apiKeysApi.list()).resolves.toEqual([key("k1")]);
  });

  it("stops when the next link repeats an already fetched page", async () => {
    const page = (results: ApiKeyMetadata[]) =>
      jsonResponse({
        count: 2,
        next: "/api/v1/api-keys/?page=1&page_size=100",
        previous: null,
        results,
      });
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(page([key("k1")]))
      .mockResolvedValueOnce(page([key("k2")]));

    const keys = await apiKeysApi.list();

    expect(keys.map((entry) => entry.id)).toEqual(["k1", "k2"]);
    expect(fetchSpy).toHaveBeenCalledTimes(2);
  });
});
