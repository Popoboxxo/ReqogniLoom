/**
 * #2116 — no raw enum value reaches the DOM on the screens the beta.8 audit
 * measured.
 *
 * These are RENDER tests, not registry tests: they mount the components that
 * actually draw the values (the definition-driven `EnumSelect` used by the
 * requirement detail form, the shared `StatusBadge` used by the artifact head,
 * and the requirement list row) and assert the visible text for every value
 * the issue enumerates. `utils/enumLabels.test.ts` separately proves that every
 * registry entry resolves in both locale files; this file proves the render
 * sites actually use it.
 */
import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { resolveLocaleKey } from "./i18n-test-helpers";

// German UI: resolve against `de.json` exactly as the product does, and never
// fall back to a call-site literal (a wrong key then surfaces as the key).
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const resolved = resolveLocaleKey(key) ?? key;
      if (!options) return resolved;
      return Object.entries(options).reduce(
        (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
        resolved
      );
    },
    i18n: { language: "de" },
  }),
}));

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ roles: ["admin"] }),
}));

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-a" },
    isLoadingWorkspace: false,
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-a" },
    isLoadingWorkspace: false,
  }),
}));

vi.mock("../components/shared/WorkspaceTree/useWorkspaceLocks", () => ({
  useWorkspaceLocks: () => ({}),
}));

import type { AttributeSpec } from "../api/attribute-definitions";
import { EnumSelect } from "../components/shared/ArtifactForm/fields";
import { StatusBadge } from "../components/shared/StatusBadge";
import { RequirementList } from "../components/RequirementEditors/RequirementList";
import type { Requirement } from "../types";
import {
  registeredEnumValues,
  type EnumDomain,
} from "../utils/enumLabels";

function enumSpec(
  name: string,
  options: AttributeSpec["options"]
): AttributeSpec {
  return {
    name,
    kind: "core",
    type: "enum",
    widget_key: null,
    fields: [],
    options,
    required: false,
    visible: true,
    locked: false,
    editable: true,
    section: "classification",
    order: 0,
    label: { de: "Feld", en: "Field" },
    help_text: { de: "", en: "" },
    default: null,
    validation: {},
    ai_elicit: false,
    export: false,
    audience: "basic",
  };
}

/** The width of the rendered <select>'s selected option label. */
function selectedLabel(testId: string): string {
  const select = screen.getByTestId(testId) as HTMLSelectElement;
  return select.selectedOptions[0]?.textContent ?? "";
}

describe("#2116 — EnumSelect renders translated labels, never raw values", () => {
  /** One render per registered value of a definition-driven domain. */
  const DOMAINS: EnumDomain[] = ["category", "level", "level_source"];

  it.each(DOMAINS)("renders every %s value as its DE label", (domain) => {
    for (const value of registeredEnumValues(domain)) {
      const { unmount } = render(
        <EnumSelect
          attribute={enumSpec(domain, [
            { value, label_de: value, label_en: value },
          ])}
          value={value}
          onChange={vi.fn()}
          disabled
          testId={`field-${domain}`}
        />
      );
      const label = selectedLabel(`field-${domain}`);
      expect(label, `${domain}:${value} rendered raw`).not.toBe(value);
      expect(label.length).toBeGreaterThan(0);
      unmount();
    }
  });

  it("labels a numeric level value instead of 'Unbekannter Wert: 1'", () => {
    // The API sends `level: 1` (number) while the definition's option values
    // are strings — the exact mismatch the issue measured.
    render(
      <EnumSelect
        attribute={enumSpec("level", [
          { value: "1", label_de: "L1 System", label_en: "L1 System" },
        ])}
        value={1 as unknown as string}
        onChange={vi.fn()}
        disabled
        testId="field-level"
      />
    );
    expect(selectedLabel("field-level")).toBe("L1 System");
    expect(screen.queryByText(/Unbekannter Wert/)).not.toBeInTheDocument();
  });

  it("labels a level_source value the definition does not offer", () => {
    // #2116: the published definition only carried `derived`/`manual`, so
    // `derived_allocation` rendered "Unbekannter Wert: derived_allocation".
    render(
      <EnumSelect
        attribute={enumSpec("level_source", [
          {
            value: "derived",
            label_de: "Derived from hierarchy",
            label_en: "Derived from hierarchy",
          },
        ])}
        value="derived_allocation"
        onChange={vi.fn()}
        disabled
        testId="field-level-source"
      />
    );
    expect(selectedLabel("field-level-source")).toBe("abgeleitet (Allokation)");
    expect(screen.queryByText(/Unbekannter Wert/)).not.toBeInTheDocument();
  });

  it("labels the category options instead of the raw wire values", () => {
    render(
      <EnumSelect
        attribute={enumSpec(
          "category",
          [
            { value: "functional", label_de: "functional", label_en: "functional" },
            {
              value: "non-functional",
              label_de: "non-functional",
              label_en: "non-functional",
            },
          ]
        )}
        value="functional"
        onChange={vi.fn()}
        disabled
        testId="field-category"
      />
    );
    expect(screen.getByRole("option", { name: "Funktional" })).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Nicht-funktional" })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: "functional" })
    ).not.toBeInTheDocument();
  });
});

describe("#2116 — StatusBadge renders translated statuses", () => {
  it("labels every workflow status in German", () => {
    for (const value of registeredEnumValues("workflow_status")) {
      const { unmount } = render(<StatusBadge status={value} testId="status" />);
      const text = screen.getByTestId("status").textContent ?? "";
      expect(text, `${value} rendered raw`).not.toBe(value);
      expect(text.length).toBeGreaterThan(0);
      unmount();
    }
  });

  it("renders the four statuses the audit measured", () => {
    const cases: Array<[string, string]> = [
      ["draft", "Entwurf"],
      ["in_review", "In Prüfung"],
      ["in_progress", "In Bearbeitung"],
      ["open", "Offen"],
    ];
    for (const [raw, label] of cases) {
      const { unmount } = render(<StatusBadge status={raw} testId="status" />);
      expect(screen.getByTestId("status")).toHaveTextContent(label);
      unmount();
    }
  });

  it("keeps a Goal's German state working (aliased onto the same keys)", () => {
    render(<StatusBadge status="Freigegeben" testId="status" />);
    expect(screen.getByTestId("status")).toHaveTextContent("Freigegeben");
  });

  it("exposes the raw state as data-status next to the localized label", () => {
    // #2116 follow-up: E2E specs must be able to prove *which* state a badge
    // shows without pinning the localized text to a slug or to one language.
    render(<StatusBadge status="in_review" testId="status" />);
    const badge = screen.getByTestId("status");
    expect(badge).toHaveAttribute("data-status", "in_review");
    expect(badge).toHaveTextContent("In Prüfung");
  });
});

describe("#2116 — requirement list row", () => {
  function makeRequirement(overrides: Partial<Requirement> = {}): Requirement {
    return {
      id: "req-1",
      workspace_id: "ws-a",
      title: "First requirement",
      description: "",
      category: "Functional",
      status: "draft",
      version: 1,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
      ...overrides,
    } as Requirement;
  }

  function renderList(requirements: Requirement[]): void {
    render(
      <RequirementList
        requirements={requirements}
        onSelect={vi.fn()}
        onDelete={vi.fn()}
        onCreateNew={vi.fn()}
        allocation="all"
        onAllocationChange={vi.fn()}
        level="all"
        onLevelChange={vi.fn()}
      />
    );
  }

  it("translates the category and the status of a row", () => {
    // `category: "Functional"` is the exact legacy value that produced
    // `Missing translation key "categories.Functional"` (#2116).
    renderList([makeRequirement()]);

    const attrs = screen.getByTestId("req-row-req-1-attributes");
    expect(attrs).toHaveTextContent("Funktional");
    expect(attrs).not.toHaveTextContent("Functional");
    expect(screen.getByTestId("req-row-req-1-status")).toHaveTextContent("Entwurf");
    expect(screen.getByTestId("req-row-req-1-status")).not.toHaveTextContent("draft");
  });

  it("translates the status filter options", () => {
    renderList([makeRequirement()]);
    const filter = screen.getByTestId("req-list-filter-status") as HTMLSelectElement;
    const labels = [...filter.options].map((option) => option.textContent);
    expect(labels).toContain("Entwurf");
    expect(labels).not.toContain("Draft");
  });
});
