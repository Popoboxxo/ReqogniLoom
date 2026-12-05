/**
 * #2268 — pure glossary-token helpers.
 *
 * The renderer must never rewrite the stored value: the token stays the
 * canonical text, chips are presentation only. These tests pin the parse
 * offsets, the identity key (upper/lower-case UUID), and the atomic removal
 * that backs the chip's remove control.
 */
import { describe, expect, it } from "vitest";

import {
  GLOSSARY_REFERENCE_PRESENCE,
  parseGlossaryReferences,
  referenceKey,
  removeGlossaryReference,
} from "./glossary-references";

const UUID = "11111111-1111-1111-1111-111111111111";

describe("parseGlossaryReferences (#2268)", () => {
  it("parses a head-bound token and keeps its raw text", () => {
    const text = `see [[glossary:${UUID}]] here`;
    const [reference] = parseGlossaryReferences(text);

    expect(reference).toEqual({
      raw: `[[glossary:${UUID}]]`,
      start: 4,
      end: 4 + `[[glossary:${UUID}]]`.length,
      globalUuid: UUID,
      revision: null,
    });
    expect(text).toBe(`see [[glossary:${UUID}]] here`);
  });

  it("parses a version-pinned token", () => {
    const [reference] = parseGlossaryReferences(
      `[[glossary:${UUID}@7]]`
    );

    expect(reference.revision).toBe(7);
    expect(reference.raw).toBe(`[[glossary:${UUID}@7]]`);
  });

  it("returns every occurrence in document order, including duplicates", () => {
    const token = `[[glossary:${UUID}@1]]`;
    const references = parseGlossaryReferences(`${token} and ${token}`);

    expect(references).toHaveLength(2);
    expect(references[0].start).toBe(0);
    expect(references[1].start).toBe(token.length + " and ".length);
  });

  it("ignores malformed and unrelated brackets", () => {
    expect(
      parseGlossaryReferences("[[glossary:not-a-uuid]] [[REQ-042]] plain")
    ).toEqual([]);
  });

  it("exposes a non-global presence check", () => {
    const text = `[[glossary:${UUID}]]`;
    expect(GLOSSARY_REFERENCE_PRESENCE.test(text)).toBe(true);
    // A `g`-flagged regex would flip here because of `lastIndex`.
    expect(GLOSSARY_REFERENCE_PRESENCE.test(text)).toBe(true);
    expect(GLOSSARY_REFERENCE_PRESENCE.test("plain")).toBe(false);
  });
});

describe("referenceKey (#2268)", () => {
  it("normalises the UUID so hand-typed casing still matches the resolver", () => {
    expect(referenceKey(UUID.toUpperCase(), 3)).toBe(
      referenceKey(UUID.toLowerCase(), 3)
    );
  });

  it("distinguishes a head token from a pinned revision", () => {
    expect(referenceKey(UUID, null)).not.toBe(referenceKey(UUID, 1));
  });
});

describe("removeGlossaryReference (#2268)", () => {
  it("removes exactly one token occurrence and preserves the rest", () => {
    const text = `before [[glossary:${UUID}@2]] after`;
    const [reference] = parseGlossaryReferences(text);

    const next = removeGlossaryReference(text, reference);

    expect(next).toBe("before  after");
    // Round-trip: the value no longer carries a token, the surrounding text
    // is byte-for-byte unchanged.
    expect(parseGlossaryReferences(next)).toEqual([]);
  });

  it("only removes the addressed occurrence", () => {
    const token = `[[glossary:${UUID}@1]]`;
    const text = `${token} ${token}`;
    const [, second] = parseGlossaryReferences(text);

    expect(removeGlossaryReference(text, second)).toBe(`${token} `);
  });

  it("degrades to no change for stale offsets instead of throwing", () => {
    const text = "plain";
    expect(removeGlossaryReference(text, { start: 99, end: 120 })).toBe(text);
    expect(removeGlossaryReference(text, { start: 3, end: 3 })).toBe(text);
  });
});
