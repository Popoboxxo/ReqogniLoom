/**
 * AUD-047: `isNotFoundError` has exactly one implementation, and it reads the
 * 404 structurally so the typed error, the plain envelope and test doubles all
 * answer the same.
 */
import { describe, expect, it } from "vitest";

import { ApiRequestError, isNotFoundError } from "./errors";

describe("isNotFoundError", () => {
  it("accepts the typed error and the plain envelope", () => {
    expect(isNotFoundError(new ApiRequestError({ status: 404 }))).toBe(true);
    expect(isNotFoundError({ status: 404 })).toBe(true);
    expect(isNotFoundError({ error: { status: 404 } })).toBe(true);
  });

  it("rejects other statuses and non-objects", () => {
    expect(isNotFoundError(new ApiRequestError({ status: 403 }))).toBe(false);
    expect(isNotFoundError({ status: 500 })).toBe(false);
    expect(isNotFoundError(null)).toBe(false);
    expect(isNotFoundError(undefined)).toBe(false);
    expect(isNotFoundError("404")).toBe(false);
  });
});
