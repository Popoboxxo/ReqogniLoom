/**
 * BaselinesPanels.test.tsx
 *
 * Unit tests for the captured-entries section of the baselines panels.
 *
 * Covers:
 *   - M-1591: a non-string state title (object, number) is never handed to
 *     React as a child; the label falls back instead of crashing the render.
 *   - M-1592: the trace-link fallback label goes through i18n instead of a
 *     hardcoded English "link".
 */
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { BaselineEntriesSection } from "./BaselinesPanels";
import type { BaselineDeltaEntry } from "../../api/baselines";
import { resolveLocaleKey } from "../../test/i18n-test-helpers";

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const template =
        resolveLocaleKey(key) ?? (options?.defaultValue as string | undefined) ?? key;
      return Object.entries(options ?? {}).reduce(
        (text, [name, value]) =>
          name === "defaultValue" ? text : text.replace(`{{${name}}}`, String(value)),
        template
      );
    },
  }),
}));

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const ITEM_ID = "bbbbbbbb-0000-0000-0000-000000000002";

function makeEntry(overrides: Partial<BaselineDeltaEntry> = {}): BaselineDeltaEntry {
  return {
    item_id: ITEM_ID,
    version: 1,
    entity_type: "requirement",
    state: null,
    ...overrides,
  };
}

function renderEntries(entries: BaselineDeltaEntry[]): void {
  render(<BaselineEntriesSection entries={entries} loading={false} error={null} />);
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("BaselineEntriesSection", () => {
  it("never renders a non-string state title as a React child", () => {
    renderEntries([makeEntry({ state: { title: { de: "Titel" }, term: 42 } })]);

    expect(screen.getByTestId("baseline-entry-item")).toHaveTextContent(`${ITEM_ID.slice(0, 8)}…`);
  });

  it("translates the trace-link fallback label", () => {
    renderEntries([makeEntry({ entity_type: "trace_link", state: { link_type: "verifies" } })]);

    expect(screen.getByTestId("baseline-entry-item")).toHaveTextContent("verifies-Verknüpfung");
  });

  it("falls back to the generic link type when link_type is not a string", () => {
    renderEntries([
      makeEntry({ entity_type: "trace_link", state: { link_type: { key: "verifies" } } }),
    ]);

    expect(screen.getByTestId("baseline-entry-item")).toHaveTextContent("trace-Verknüpfung");
  });

  it("prefers a string title over the trace-link fallback", () => {
    renderEntries([makeEntry({ entity_type: "trace_link", state: { title: "Login verifies" } })]);

    expect(screen.getByTestId("baseline-entry-item")).toHaveTextContent("Login verifies");
  });
});
