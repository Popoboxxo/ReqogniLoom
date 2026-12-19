/**
 * M-1133: the query bound (MAX_SEARCH_QUERY_LENGTH) must never split a
 * surrogate pair when clipping an oversized query.
 */
import { describe, expect, it } from "vitest";

import { MAX_SEARCH_QUERY_LENGTH, truncateSearchQuery } from "./search";

const EMOJI = "\u{1F600}"; // 😀 — two UTF-16 code units

function hasLoneSurrogate(text: string): boolean {
  for (let i = 0; i < text.length; i += 1) {
    const unit = text.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = text.charCodeAt(i + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return true;
      i += 1;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) {
      return true;
    }
  }
  return false;
}

describe("truncateSearchQuery", () => {
  it("passes a normal query through unchanged", () => {
    expect(truncateSearchQuery("ASIL decomposition")).toBe("ASIL decomposition");
  });

  it("keeps a query of exactly the maximum length", () => {
    const exact = "a".repeat(MAX_SEARCH_QUERY_LENGTH);
    expect(truncateSearchQuery(exact)).toBe(exact);
  });

  it("clips an oversized ASCII query to the maximum", () => {
    expect(truncateSearchQuery("a".repeat(MAX_SEARCH_QUERY_LENGTH + 50))).toHaveLength(
      MAX_SEARCH_QUERY_LENGTH
    );
  });

  it("drops an astral character whole instead of keeping half a surrogate pair", () => {
    // The bound falls between the high and the low surrogate of the emoji.
    const query = "a".repeat(MAX_SEARCH_QUERY_LENGTH - 1) + EMOJI + "zz";
    const clipped = truncateSearchQuery(query);
    expect(clipped).toHaveLength(MAX_SEARCH_QUERY_LENGTH - 1);
    expect(hasLoneSurrogate(clipped)).toBe(false);
  });

  it("keeps a pair that ends exactly on the boundary", () => {
    const query = "a".repeat(MAX_SEARCH_QUERY_LENGTH - 2) + EMOJI + "zz";
    const clipped = truncateSearchQuery(query);
    expect(clipped).toHaveLength(MAX_SEARCH_QUERY_LENGTH);
    expect(clipped.endsWith(EMOJI)).toBe(true);
    expect(hasLoneSurrogate(clipped)).toBe(false);
  });
});
