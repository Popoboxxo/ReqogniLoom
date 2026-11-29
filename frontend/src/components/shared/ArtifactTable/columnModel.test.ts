/**
 * #2116 — `formatCell` is the table's single value renderer.
 *
 * The requirement table used to print the raw wire value of every column
 * except status ("Functional", "SyReq", "1", "derived_type"), so the same
 * artifact read correctly in the list, correctly in the form and raw in the
 * table view. These tests pin the table to the shared registry — and pin the
 * fallback order (registry -> definition option label -> raw) that keeps an
 * attribute NAME shared by two vocabularies (`category`) from mislabelling.
 */
import { describe, expect, it } from "vitest";
import type { TFunction } from "i18next";

import de from "../../../i18n/locales/de.json";
import en from "../../../i18n/locales/en.json";
import { formatCell } from "./columnModel";
import type { TableColumn } from "./columnModel";

function lookup(locale: unknown, key: string): string | undefined {
  let current: unknown = locale;
  for (const part of key.split(".")) {
    if (typeof current !== "object" || current === null) return undefined;
    current = (current as Record<string, unknown>)[part];
  }
  return typeof current === "string" ? current : undefined;
}

const deT = ((key: string) => lookup(de, key) ?? key) as unknown as TFunction;
const enT = ((key: string) => lookup(en, key) ?? key) as unknown as TFunction;

function column(over: Partial<TableColumn> = {}): TableColumn {
  return {
    name: "level",
    type: "enum",
    kind: "core",
    label: "Ebene",
    editable: false,
    filterable: true,
    sortable: true,
    inlineEditable: false,
    ...over,
  };
}

describe("formatCell (#2116)", () => {
  it("renders the shared registry label for every leaked column", () => {
    expect(formatCell(column({ name: "level" }), 1, deT, "de")).toBe("L1 System");
    expect(
      formatCell(column({ name: "level_source" }), "derived_type", deT, "de")
    ).toBe("abgeleitet (Typ)");
    expect(formatCell(column({ name: "type" }), "SyReq", deT, "de")).toBe(
      "System-Anforderung (SyReq)"
    );
    expect(
      formatCell(column({ name: "verification_method" }), "Analysis", deT, "de")
    ).toBe("Analyse");
  });

  it("resolves a registry-known attribute even when the definition types it as text", () => {
    // `Requirement.category` is a free CharField, so an older workspace
    // definition types the column `text` (issue #889) — the value is still a
    // member of the category vocabulary and must not be shown raw.
    const category = column({ name: "category", type: "text" });
    expect(formatCell(category, "Functional", deT, "de")).toBe("Funktional");
    expect(formatCell(category, "non-functional", enT, "en")).toBe("Non-Functional");
  });

  it("falls back to the definition's option label for another vocabulary", () => {
    // Same attribute NAME, different vocabulary: an Issue's category is
    // defect/improvement/... — a registry miss must use the definition label,
    // not the raw token and not the Requirement's list.
    const issueCategory = column({
      name: "category",
      type: "enum",
      options: [
        { value: "defect", label_de: "Defekt", label_en: "Defect" },
      ],
    });
    expect(formatCell(issueCategory, "defect", deT, "de")).toBe("Defekt");
    expect(formatCell(issueCategory, "defect", enT, "en")).toBe("Defect");
  });

  it("leaves a genuinely unknown value untouched", () => {
    const unknown = column({ name: "difficulty", type: "enum" });
    expect(formatCell(unknown, "unheard-of", deT, "de")).toBe("unheard-of");
  });

  it("keeps non-enum rendering unchanged", () => {
    const title = column({ name: "title", type: "text" });
    expect(formatCell(title, "Requirement A", deT, "de")).toBe("Requirement A");
    expect(formatCell(title, null, deT, "de")).toBe("");
    expect(formatCell(title, true, deT, "de")).toBe("true");
  });
});
