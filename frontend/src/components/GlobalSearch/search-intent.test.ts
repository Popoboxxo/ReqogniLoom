/**
 * search-intent (#2477) — natural-language filter parsing and suggestions.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L1-020, REQ-L3-SEARCH-001..009
 */
import { describe, expect, it } from "vitest";
import {
  applySuggestionToQuery,
  matchesStatusAlias,
  parseSearchIntent,
  suggestFor,
  toggleSuggestionPhrase,
} from "./search-intent";

describe("parseSearchIntent (#2477)", () => {
  it("reads type, status and 'ohne Testfall' out of a full sentence", () => {
    const intent = parseSearchIntent("offene Anforderungen ohne Testfall");

    expect(intent.types).toEqual(["Requirement"]);
    expect(intent.statuses).toEqual(["open"]);
    expect(intent.uncoveredOnly).toBe(true);
    expect(intent.freeText).toBe("");
  });

  it("keeps the unnamed remainder as free text", () => {
    const intent = parseSearchIntent("Risiko bei Datenverlust");

    expect(intent.types).toEqual(["Risk"]);
    expect(intent.freeText).toBe("bei Datenverlust");
  });

  it("recognises 'ohne Architektur' as the allocation filter", () => {
    expect(parseSearchIntent("Anforderungen ohne Architektur").unallocatedOnly).toBe(true);
  });

  it("matches the longest phrase once ('in Prüfung', not 'Prüfung')", () => {
    const intent = parseSearchIntent("in Prüfung");

    expect(intent.statuses).toEqual(["review"]);
    expect(intent.matches).toHaveLength(1);
    expect(intent.matches[0].phrase).toBe("in Prüfung");
  });

  it("does not read the noun inside 'ohne Testfall' as a TestCase type", () => {
    const intent = parseSearchIntent("ohne Testfall");

    expect(intent.types).toEqual([]);
    expect(intent.uncoveredOnly).toBe(true);
    expect(intent.matches.filter((m) => m.kind === "type")).toHaveLength(0);
  });

  it("leaves a query with no vocabulary untouched", () => {
    const intent = parseSearchIntent("JSON mit Feldern user action text");

    expect(intent.matches).toEqual([]);
    expect(intent.freeText).toBe("JSON mit Feldern user action text");
  });

  it("understands the English spellings too", () => {
    const intent = parseSearchIntent("open requirements without test case");

    expect(intent.types).toEqual(["Requirement"]);
    expect(intent.statuses).toEqual(["open"]);
    expect(intent.uncoveredOnly).toBe(true);
  });

  it("reports each match with its exact span", () => {
    const query = "Risiko offen";
    for (const match of parseSearchIntent(query).matches) {
      expect(query.slice(match.start, match.end)).toBe(match.phrase);
    }
  });
});

describe("matchesStatusAlias (#2477)", () => {
  it("treats 'offen' as every non-terminal state", () => {
    expect(matchesStatusAlias("Entwurf", ["open"])).toBe(true);
    expect(matchesStatusAlias("In Prüfung", ["open"])).toBe(true);
    expect(matchesStatusAlias("Freigegeben", ["open"])).toBe(false);
    expect(matchesStatusAlias("Archiviert", ["open"])).toBe(false);
  });

  it("keeps a hit without a status for an exclude alias, drops it for include", () => {
    expect(matchesStatusAlias(undefined, ["open"])).toBe(true);
    expect(matchesStatusAlias(undefined, ["approved"])).toBe(false);
  });

  it("matches include aliases case-insensitively", () => {
    expect(matchesStatusAlias("FREIGEGEBEN", ["approved"])).toBe(true);
    expect(matchesStatusAlias("entwurf", ["draft"])).toBe(true);
  });
});

describe("suggestFor (#2477)", () => {
  it("offers a phrase that extends the word being typed", () => {
    const ids = suggestFor("offene Anford", "de").map((s) => s.id);
    expect(ids).toContain("type-requirement");
  });

  it("offers nothing for an empty query", () => {
    expect(suggestFor("   ", "de")).toEqual([]);
  });

  it("does not re-offer a phrase already in the query", () => {
    const ids = suggestFor("Risiko", "de").map((s) => s.id);
    expect(ids).not.toContain("type-risk");
  });

  it("uses the English phrase for an English UI", () => {
    const suggestion = suggestFor("without test", "en").find((s) => s.id === "uncovered");
    expect(suggestion?.en).toBe("without test case");
  });
});

describe("query editing (#2477)", () => {
  it("toggles a phrase on and off", () => {
    const added = toggleSuggestionPhrase("Risiko", "ohne Testfall");
    expect(added).toBe("Risiko ohne Testfall");
    expect(toggleSuggestionPhrase(added, "ohne Testfall")).toBe("Risiko");
  });

  it("completes a half-typed word instead of appending it twice", () => {
    expect(applySuggestionToQuery("offene Anford", "Anforderung")).toBe("offene Anforderung");
  });
});
