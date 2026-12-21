/**
 * WorkspaceAdminSection — a11y/heading regression tests.
 *
 * Issue #2579: the sandbox-name field (`#clone-workspace-name`) carried only a
 * placeholder, i.e. a hint that disappears as soon as the field has content —
 * no programmatic label, so a screen-reader user met an unlabelled text box.
 * The passing `getByLabelText` query is direct proof the association works.
 *
 * Issue #2583: the three cards this section renders are the top level under
 * `/system-settings`' single `<h1>`, so their titles are `<h2>` — an
 * `<h1>` → `<h3>` jump skips a level. Asserted at the DOM level (`level: 2`)
 * rather than by reading the source, so a future re-nesting is caught too.
 *
 * Deliberately does not render `BackupRestoreSection`: it is feature-flagged
 * (`isFeatureVisible`), and its own label behaviour is covered by its own
 * suite (`WorkspaceSettings/BackupRestoreSection.test.tsx`).
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import de from "../../i18n/locales/de.json";
import { WorkspaceAdminSection } from "./WorkspaceAdminSection";

function lookup(key: string): string | undefined {
  const value = key
    .split(".")
    .reduce<unknown>(
      (node, segment) =>
        typeof node === "object" && node !== null
          ? (node as Record<string, unknown>)[segment]
          : undefined,
      de as unknown
    );
  return typeof value === "string" ? value : undefined;
}

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => lookup(key) ?? key }),
}));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    // Declared inside the factory on purpose: a factory is hoisted above the
    // module body, so a top-level `const` it closes over would be in its TDZ
    // when the mocked module is first requested.
    activeWorkspace: {
      id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
      name: "Demo Workspace",
      is_active: true,
    },
    reloadWorkspaces: vi.fn(),
    // Feature-flagged children stay off: `BackupRestoreSection` would fetch.
    isFeatureVisible: () => false,
  }),
}));

vi.mock("../../api/workspaces", () => ({
  workspacesApi: {
    closeWorkspace: vi.fn(),
    reactivateWorkspace: vi.fn(),
    deleteWorkspace: vi.fn(),
    clone: vi.fn(),
  },
}));

function renderSection(): void {
  render(
    <MemoryRouter>
      <WorkspaceAdminSection />
    </MemoryRouter>
  );
}

describe("WorkspaceAdminSection — a11y (#2579)", () => {
  it("exposes the sandbox-name field via its accessible name", () => {
    renderSection();

    // Queried through the label on purpose: the field carries no `data-testid`,
    // and the label association is exactly what #2579 fixes.
    const input = screen.getByRole("textbox", { name: "Name der Sandbox" });
    expect(input).toHaveAttribute("id", "clone-workspace-name");
    expect(screen.getByLabelText("Name der Sandbox")).toBe(input);
    expect(input).toHaveAccessibleName("Name der Sandbox");
  });

  it("keeps the placeholder as a hint, not as the name", () => {
    renderSection();

    const input = screen.getByLabelText("Name der Sandbox");
    expect(input).toHaveAttribute("placeholder", de.settings.cloneNamePlaceholder);
    // Different sources: the name must not come from the placeholder.
    expect(input).toHaveAccessibleName(de.settings.cloneNameLabel);
  });
});

describe("WorkspaceAdminSection — heading outline (#2583)", () => {
  it("renders every top-level card title as an <h2>", () => {
    renderSection();

    // The mock `t` resolves from de.json (it ignores the call site's English
    // fallback), so the names below are the German locale values.
    expect(
      screen.getByRole("heading", { level: 2, name: de.systemHealth.title })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { level: 2, name: de.triLabelOverview.title })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: de.settings.lifecycleSection,
      })
    ).toBeInTheDocument();

    // No section title may sit one level below the h1 while claiming to be a
    // top-level card: that is exactly the skipped level #2583 reports.
    expect(screen.queryAllByRole("heading", { level: 3 })).toHaveLength(0);
  });
});
