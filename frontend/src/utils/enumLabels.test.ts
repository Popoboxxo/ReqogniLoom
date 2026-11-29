/**
 * `utils/enumLabels.ts` — the single enum-value -> label registry (issue #2116).
 *
 * These tests pin the two properties the fix depends on:
 *
 *   1. COMPLETENESS — every value the issue enumerates resolves to a real key
 *      that exists in BOTH locale files. A registry entry pointing at a
 *      non-existent key would silently re-introduce the raw value (i18next
 *      returns the key itself), so the key is resolved against `de.json` /
 *      `en.json` directly, not against a mocked `t`.
 *   2. FAIL-LOUD — an unmapped value produces exactly one development warning
 *      per `domain:value` and is rendered unchanged (never re-spelled).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";

import de from "../i18n/locales/de.json";
import en from "../i18n/locales/en.json";
import {
  enumDomainForAttribute,
  enumLabel,
  enumLabelOrNull,
  humanizeEnumValue,
  isKnownEnumValue,
  normalizeEnumValue,
  registeredEnumValues,
  resetUnknownEnumValueReports,
  type EnumDomain,
} from "./enumLabels";

/** Resolve a dot-separated key against a loaded locale object. */
function lookup(locale: unknown, key: string): string | undefined {
  let current: unknown = locale;
  for (const part of key.split(".")) {
    if (typeof current !== "object" || current === null) return undefined;
    current = (current as Record<string, unknown>)[part];
  }
  return typeof current === "string" ? current : undefined;
}

/**
 * A `t` that behaves like the German UI — real key resolution — but marks a
 * key that exists in NEITHER locale file with a sentinel, so a typo in the
 * registry (a key that only *looks* right) fails the completeness test instead
 * of silently rendering "workflowStatus.draft" in the product.
 */
function strictT(locale: unknown): TFunction {
  return ((key: string) => {
    const resolved = lookup(locale, key);
    return resolved ?? `<<missing:${key}>>`;
  }) as unknown as TFunction;
}

/** A `t` that behaves like the German UI: real key resolution, no fallbacks. */
const deT = strictT(de);
/** Same, for English. */
const enT = strictT(en);

const DOMAINS: EnumDomain[] = [
  "category",
  "level",
  "level_source",
  "requirement_type",
  "verification_method",
  "workflow_status",
];

describe("enumLabels — registry completeness (#2116)", () => {
  it.each(DOMAINS)("resolves every registered %s value in DE and EN", (domain) => {
    const values = registeredEnumValues(domain);
    expect(values.length).toBeGreaterThan(0);
    for (const value of values) {
      const german = enumLabel(deT, domain, value);
      const english = enumLabel(enT, domain, value);
      // A registry entry pointing at a key that exists in neither locale file
      // resolves to the sentinel above; a raw value would mean the value is
      // not actually registered.
      expect(german, `${domain}:${value} has no de.json entry`).not.toContain(
        "<<missing:"
      );
      expect(english, `${domain}:${value} has no en.json entry`).not.toContain(
        "<<missing:"
      );
      expect(german).not.toBe(value);
    }
  });

  it("covers every value the issue measured", () => {
    // Ist-Verhalten of #2116, one assertion per leaked token.
    expect(enumLabel(deT, "workflow_status", "draft")).toBe("Entwurf");
    expect(enumLabel(deT, "workflow_status", "Draft")).toBe("Entwurf");
    expect(enumLabel(deT, "workflow_status", "in_review")).toBe("In Prüfung");
    expect(enumLabel(deT, "workflow_status", "In Review")).toBe("In Prüfung");
    expect(enumLabel(deT, "workflow_status", "in_progress")).toBe("In Bearbeitung");
    expect(enumLabel(deT, "workflow_status", "open")).toBe("Offen");
    expect(enumLabel(deT, "level_source", "derived_allocation")).toBe(
      "abgeleitet (Allokation)"
    );
    expect(enumLabel(deT, "level_source", "derived")).toBe("abgeleitet");
    expect(enumLabel(deT, "level_source", "manual")).toBe("manuell");
    expect(enumLabel(deT, "level", 1)).toBe("L1 System");
    expect(enumLabel(deT, "category", "Functional")).toBe("Funktional");
    expect(enumLabel(deT, "category", "non-functional")).toBe("Nicht-funktional");
  });

  it("keeps the English labels byte-identical to the pre-#2116 rendering", () => {
    // An `en` workspace must not change: these are the strings
    // `getWorkflowStatusLabel` produced before this registry existed.
    expect(enumLabel(enT, "workflow_status", "draft")).toBe("Draft");
    expect(enumLabel(enT, "workflow_status", "in_review")).toBe("In Review");
    expect(enumLabel(enT, "workflow_status", "in_progress")).toBe("In Progress");
    expect(enumLabel(enT, "workflow_status", "wontfix")).toBe("Won't Fix");
    expect(enumLabel(enT, "level", 3)).toBe("L3 Component");
  });

  it("maps an attribute name onto its domain", () => {
    expect(enumDomainForAttribute("level")).toBe("level");
    expect(enumDomainForAttribute("level_source")).toBe("level_source");
    expect(enumDomainForAttribute("category")).toBe("category");
    expect(enumDomainForAttribute("type")).toBe("requirement_type");
    expect(enumDomainForAttribute("verification_method")).toBe("verification_method");
    // An attribute without a registry keeps its definition-supplied options.
    expect(enumDomainForAttribute("difficulty")).toBeNull();
  });
});

describe("enumLabels — value normalisation (#2116)", () => {
  it("treats a JSON number and its string option value as the same value", () => {
    // `Requirement.level` is a number on the wire while the definition's
    // option values are strings; #2116 rendered "Unbekannter Wert: 1".
    expect(normalizeEnumValue(1)).toBe("1");
    expect(normalizeEnumValue("1")).toBe("1");
    expect(enumLabel(deT, "level", 1)).toBe(enumLabel(deT, "level", "1"));
    expect(isKnownEnumValue("level", 1)).toBe(true);
  });

  it("treats empty values as 'not set' instead of an unknown member", () => {
    expect(normalizeEnumValue(null)).toBeNull();
    expect(normalizeEnumValue(undefined)).toBeNull();
    expect(normalizeEnumValue("   ")).toBeNull();
    expect(enumLabel(deT, "level", "")).toBe("");
    expect(enumLabelOrNull(deT, "level", null)).toBeNull();
  });

  it("humanizes a machine token in one place", () => {
    expect(humanizeEnumValue("derived_allocation")).toBe("Derived Allocation");
    expect(humanizeEnumValue("in review")).toBe("In Review");
  });
});

describe("enumLabels — fail-loud guard for unknown values (#2116)", () => {
  let warn: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    resetUnknownEnumValueReports();
    warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  });

  afterEach(() => {
    warn.mockRestore();
  });

  it("warns once per unknown value and renders it unchanged", () => {
    expect(enumLabel(deT, "workflow_status", "workspace_custom_state")).toBe(
      "workspace_custom_state"
    );
    expect(enumLabel(deT, "workflow_status", "workspace_custom_state")).toBe(
      "workspace_custom_state"
    );
    expect(warn).toHaveBeenCalledTimes(1);
    expect(String(warn.mock.calls[0]?.[0])).toContain("workspace_custom_state");
  });

  it("does not warn for a registered value", () => {
    expect(enumLabel(deT, "category", "functional")).toBe("Funktional");
    expect(warn).not.toHaveBeenCalled();
  });

  it("reports null instead of a label for an unknown value", () => {
    expect(enumLabelOrNull(deT, "level_source", "nope")).toBeNull();
    expect(warn).not.toHaveBeenCalled();
  });
});
