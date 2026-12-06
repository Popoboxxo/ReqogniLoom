/**
 * #2268 / #2269 — pure inline-reference token helpers.
 *
 * The renderer must never rewrite the stored value: the token stays the
 * canonical text, chips are presentation only. These tests pin the parse
 * offsets for both token kinds (glossary `[[glossary:<uuid>@<rev>]]`, artifact
 * `[[art:<uuid>]]`), the identity key (upper/lower-case UUID), the document
 * order of the combined parse, and the atomic removal that backs both chips'
 * remove controls — one implementation, so both kinds are covered by the same
 * guarantees.
 */
import { describe, expect, it } from "vitest";

import {
  ARTIFACT_REFERENCE_PATTERN,
  ARTIFACT_REFERENCE_PRESENCE,
  GLOSSARY_REFERENCE_PRESENCE,
  parseArtifactReferences,
  parseGlossaryReferences,
  parseInlineReferences,
  referenceKey,
  removeReference,
} from "./reference-tokens";

const UUID = "11111111-1111-1111-1111-111111111111";

describe("parseGlossaryReferences (#2268)", () => {
  it("parses a head-bound token and keeps its raw text", () => {
    const text = `see [[glossary:${UUID}]] here`;
    const [reference] = parseGlossaryReferences(text);

    expect(reference).toEqual({
      kind: "glossary",
      raw: `[[glossary:${UUID}]]`,
      start: 4,
      end: 4 + `[[glossary:${UUID}]]`.length,
      globalUuid: UUID,
      revision: null,
    });
    expect(text).toBe(`see [[glossary:${UUID}]] here`);
  });

  it("parses a version-pinned token", () => {
    const [reference] = parseGlossaryReferences(`[[glossary:${UUID}@7]]`);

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

describe("parseArtifactReferences (#2269)", () => {
  it("parses a token and keeps its raw text and offsets", () => {
    const text = `see [[art:${UUID}]] here`;
    const [reference] = parseArtifactReferences(text);

    expect(reference).toEqual({
      kind: "artifact",
      raw: `[[art:${UUID}]]`,
      start: 4,
      end: 4 + `[[art:${UUID}]]`.length,
      artifactId: UUID,
    });
    // The parser only reads: the stored value is byte-identical afterwards.
    expect(text).toBe(`see [[art:${UUID}]] here`);
  });

  it("keeps the UUID exactly as written, so identity survives a rename", () => {
    const [reference] = parseArtifactReferences(
      `[[art:${UUID.toUpperCase()}]]`
    );
    expect(reference.artifactId).toBe(UUID.toUpperCase());
  });

  it("does not confuse an artifact token with a glossary one", () => {
    expect(parseArtifactReferences(`[[glossary:${UUID}@2]]`)).toEqual([]);
    expect(parseGlossaryReferences(`[[art:${UUID}]]`)).toEqual([]);
  });

  it("ignores a bare key token — a key is not identity across workspaces", () => {
    // `[[REQ-042]]` is deliberately NOT an artifact token: it is only unique
    // per workspace, so storing it would silently rebind on a copy.
    expect(parseArtifactReferences("[[REQ-042]] [[ARCH-7]] plain")).toEqual([]);
  });

  it("exposes a non-global presence check", () => {
    const text = `[[art:${UUID}]]`;
    expect(ARTIFACT_REFERENCE_PRESENCE.test(text)).toBe(true);
    expect(ARTIFACT_REFERENCE_PRESENCE.test(text)).toBe(true);
    expect(ARTIFACT_REFERENCE_PRESENCE.test(`[[glossary:${UUID}]]`)).toBe(false);
  });

  it("keeps the exported global pattern usable with String.replace", () => {
    expect(
      `a [[art:${UUID}]] b`.replace(ARTIFACT_REFERENCE_PATTERN, "X")
    ).toBe("a X b");
  });
});

describe("parseInlineReferences (#2269)", () => {
  it("returns both kinds in document order, not grouped by kind", () => {
    const text = `[[art:${UUID}]] then [[glossary:${UUID}@3]]`;
    const references = parseInlineReferences(text);

    expect(references.map((reference) => reference.kind)).toEqual([
      "artifact",
      "glossary",
    ]);
    expect(references[0].start).toBe(0);
    expect(references[1].start).toBeGreaterThan(references[0].end);
  });

  it("discriminates the payload by kind", () => {
    const [artifact, glossary] = parseInlineReferences(
      `[[art:${UUID}]] [[glossary:${UUID}]]`
    );

    expect(artifact.kind === "artifact" && artifact.artifactId).toBe(UUID);
    expect(glossary.kind === "glossary" && glossary.globalUuid).toBe(UUID);
    expect(glossary.kind === "glossary" && glossary.revision).toBeNull();
  });

  it("returns nothing for text without tokens", () => {
    expect(parseInlineReferences("plain [[REQ-042]] text")).toEqual([]);
    expect(parseInlineReferences("")).toEqual([]);
    expect(parseInlineReferences(null)).toEqual([]);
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

describe("removeReference (#2268, #2269)", () => {
  it("removes exactly one glossary token occurrence and preserves the rest", () => {
    const text = `before [[glossary:${UUID}@2]] after`;
    const [reference] = parseGlossaryReferences(text);

    const next = removeReference(text, reference);

    expect(next).toBe("before  after");
    // Round-trip: the value no longer carries a token, the surrounding text
    // is byte-for-byte unchanged.
    expect(parseGlossaryReferences(next)).toEqual([]);
  });

  it("removes exactly one artifact token occurrence and preserves the rest", () => {
    const text = `before [[art:${UUID}]] after`;
    const [reference] = parseArtifactReferences(text);

    const next = removeReference(text, reference);

    expect(next).toBe("before  after");
    expect(parseArtifactReferences(next)).toEqual([]);
  });

  it("only removes the addressed occurrence", () => {
    const token = `[[art:${UUID}]]`;
    const text = `${token} ${token}`;
    const [, second] = parseArtifactReferences(text);

    expect(removeReference(text, second)).toBe(`${token} `);
  });

  it("removes the right token when both kinds are present", () => {
    const text = `[[art:${UUID}]] [[glossary:${UUID}@1]]`;
    const [artifact, glossary] = parseInlineReferences(text);

    expect(removeReference(text, artifact)).toBe(` [[glossary:${UUID}@1]]`);
    expect(removeReference(text, glossary)).toBe(`[[art:${UUID}]] `);
  });

  it("degrades to no change for stale offsets instead of throwing", () => {
    const text = "plain";
    expect(removeReference(text, { start: 99, end: 120 })).toBe(text);
    expect(removeReference(text, { start: 3, end: 3 })).toBe(text);
  });
});
