/**
 * ARCH-L1-001 ReactFrontend — GlossaryView trace-link and synonym-link tests
 * (REQ-006, Cluster A C9/C10).
 *
 * leaf_id: COMP-RF-014 (ArtifactInspector), COMP-RF-GLOSSARY
 * req_id:  REQ-006 (C9 glossary trace links, C10 synonym linking)
 *
 * Covers:
 *   - C9: "Neue Verknüpfung" button + CreateTraceLinkDialog only render for
 *     an existing entry being edited (sourceId = the entry's id).
 *   - C10: a synonym whose text matches an existing entry's term renders as
 *     a clickable chip that selects that entry for editing.
 *   - C10: a synonym with no match renders a "link" button that opens a
 *     picker; selecting a candidate normalizes the synonym text via
 *     glossaryApi.update (no dedicated backend link field exists).
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { GlossaryTerm } from "../types";

// ---------------------------------------------------------------------------
// Mocks (must precede component import)
// ---------------------------------------------------------------------------

vi.mock("react-i18next", () => {
  // Second arg is either a string fallback or an i18n interpolation options
  // object (e.g. { count, defaultValue }) — mirror BaselinesView's mock so
  // PageHeader's `summary` (interpolated) doesn't render a raw object.
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-001", name: "WS" } }),
  useOptionalWorkspace: () => ({ activeWorkspace: { id: "ws-001", name: "WS" } }),
}));

// #1360: the AI derivation trigger is gated by the shared workspace-role hook
// (R2/T1 convention) — editor here, so the trigger renders; the gate itself is
// covered by the hook's own tests.
vi.mock("../hooks/useHasRole", () => ({
  useHasRole: () => () => true,
}));

// Isolate from the ArtifactInspector shell — its own data fetching is out of
// scope for this test. Since #1762/M5 the route mounts the tabbed
// `InspectorShell` (the stacked sidebar is gone since M8), so this
// captures the props GlossaryView passes in (UI-59: `currentVersion` wiring,
// D5: `artifactPk`) without rendering the real shell.
const inspectorShellPropsSpy = vi.hoisted(() => vi.fn());
vi.mock("../components/shared/ArtifactInspector", () => ({
  InspectorShell: (props: unknown) => {
    inspectorShellPropsSpy(props);
    return null;
  },
}));

// Stub CreateTraceLinkDialog so this test only asserts GlossaryView passes
// the right props (workspaceId, sourceId, allowedTypes) — the dialog's own
// behavior is covered by create-trace-link-dialog.test.tsx.
vi.mock("../components/shared/CreateTraceLinkDialog/create-trace-link-dialog", () => ({
  CreateTraceLinkDialog: (props: {
    isOpen: boolean;
    sourceId?: string;
    workspaceId: string;
    allowedTypes?: string[];
  }) =>
    props.isOpen ? (
      <div data-testid="mock-trace-link-dialog">
        source:{props.sourceId} workspace:{props.workspaceId} types:
        {(props.allowedTypes ?? []).join(",")}
      </div>
    ) : null,
}));

const TERM_A: GlossaryTerm = {
  id: "term-a",
  // #1763: `global_uuid` is the backing Artifact id the comments panel needs,
  // while `id` stays the entity id the versions/diff routes are keyed on.
  global_uuid: "artifact-term-a",
  workspace_id: "ws-001",
  term: "Requirement",
  definition: "A documented need.",
  synonyms: ["Anforderung", "Unmatched Synonym"],
  abbreviation: "REQ",
};

const TERM_B: GlossaryTerm = {
  id: "term-b",
  workspace_id: "ws-001",
  term: "Anforderung",
  definition: "German synonym entry, already a real glossary term.",
  synonyms: [],
};

vi.mock("../api/glossary", () => ({
  glossaryApi: {
    list: vi.fn(),
    get: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    diff: vi.fn(),
    versions: vi.fn(),
  },
}));

// #1393: the create form no longer hardcodes its requiredness — it resolves it
// from the attribute definition (and the #1263 create-form definition) through
// `useFieldContract`. Resolve the real contract here instead of letting the
// request fail, so the a11y test asserts what a user actually gets: `term` and
// `definition` required (with the column's own 255-char bound on `term`),
// `abbreviation`/`synonyms` optional.
vi.mock("../api/attribute-definitions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/attribute-definitions")>();
  return {
    ...actual,
    attributeDefinitionsApi: {
      ...actual.attributeDefinitionsApi,
      getWorkspace: vi.fn(() =>
        Promise.resolve({
          item_type: "GlossaryTerm",
          preset: "standard",
          attributes: [
            {
              name: "term",
              kind: "core",
              type: "text",
              required: true,
              validation: { length: 255 },
            },
            {
              name: "definition",
              kind: "core",
              type: "textarea",
              required: true,
            },
            {
              name: "abbreviation",
              kind: "core",
              type: "text",
              required: false,
            },
            {
              name: "synonyms",
              kind: "extended",
              type: "text",
              required: false,
            },
          ],
        })
      ),
    },
  };
});

// Must import AFTER vi.mock calls.
import GlossaryView from "../components/GlossaryView/GlossaryView";
import { attributeDefinitionsApi } from "../api/attribute-definitions";
import { glossaryApi } from "../api/glossary";

function renderView(): ReturnType<typeof render> {
  return render(
    <MemoryRouter>
      <GlossaryView />
    </MemoryRouter>
  );
}

describe("GlossaryView — C9 trace links + C10 synonym linking (REQ-006)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(glossaryApi.list).mockResolvedValue([TERM_A, TERM_B]);
    vi.mocked(glossaryApi.update).mockResolvedValue(TERM_A);
  });

  it("C9: does not show the create-link button before an entry is selected", async () => {
    renderView();
    await waitFor(() => {
      expect(screen.getByText("Requirement")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("glossary-create-link-button")).not.toBeInTheDocument();
  });

  it("C9: shows the create-link button and dialog wired to the selected entry once editing", async () => {
    const user = userEvent.setup();
    renderView();

    await waitFor(() => {
      expect(screen.getByText("Requirement")).toBeInTheDocument();
    });

    // Open the edit form for TERM_A via its Edit icon button. Queried by
    // data-testid, not by title: #741 replaced the hardcoded English
    // `title="Edit"` with a translated label, so under the test i18n stub
    // (which echoes raw keys) the literal string "Edit" no longer exists.
    await user.click(screen.getByTestId("glossary-edit-term-a"));

    const linkButton = await screen.findByTestId("glossary-create-link-button");
    await user.click(linkButton);

    const dialog = await screen.findByTestId("mock-trace-link-dialog");
    expect(dialog).toHaveTextContent("source:term-a");
    expect(dialog).toHaveTextContent("workspace:ws-001");
    expect(dialog).toHaveTextContent("types:requirement,architecture,testcase");
  });

  it("C10: renders a synonym matching an existing term as a clickable link", async () => {
    const user = userEvent.setup();
    renderView();

    // Synonyms render in the detail pane (relocated with the SplitView
    // migration, issue #180) — select the term row first.
    await user.click(await screen.findByTestId("glossary-row-term-a"));

    // "Anforderung" (TERM_A's synonym) matches TERM_B's term text exactly.
    const linkedChip = await screen.findByTestId("glossary-synonym-link-term-a-0");
    expect(linkedChip).toHaveTextContent("Anforderung");
  });

  it("C10: clicking a linked synonym selects the matched entry for editing", async () => {
    const user = userEvent.setup();
    renderView();

    await user.click(await screen.findByTestId("glossary-row-term-a"));
    const linkedChip = await screen.findByTestId("glossary-synonym-link-term-a-0");
    await user.click(linkedChip);

    // Editing TERM_B now — its term value appears (disabled) in the form.
    await waitFor(() => {
      expect(screen.getByDisplayValue("Anforderung")).toBeInTheDocument();
    });
  });

  it("C10: an unmatched synonym shows a link-picker that normalizes the text on selection", async () => {
    const user = userEvent.setup();
    renderView();

    await user.click(await screen.findByTestId("glossary-row-term-a"));
    const linkTrigger = await screen.findByTestId("glossary-synonym-linkbtn-term-a-1");
    await user.click(linkTrigger);

    const option = await screen.findByTestId("glossary-synonym-option-term-a-1-term-b");
    await user.click(option);

    await waitFor(() => {
      expect(glossaryApi.update).toHaveBeenCalledWith("term-a", {
        synonyms: ["Anforderung", "Anforderung"],
      });
    });
  });

  // Regression test for the WCAG 4.1.2/3.3.2 fix: each create-form field must
  // be queryable via its accessible name (First Rule of ARIA — a passing
  // getByLabelText query is direct proof the <label htmlFor> association
  // works, not just that a <label> text node happens to render nearby).
  //
  // #1393: the marker is now a real `<RequiredMark>` node inside the label and
  // is `aria-hidden`, so the accessible name is the label text WITHOUT the
  // asterisk — while the control itself carries `required`/`aria-required`.
  // Assert both halves: the association AND the contract.
  it("a11y: create-form fields (term, abbreviation, definition, synonyms) are queryable by label", async () => {
    const user = userEvent.setup();
    renderView();

    await user.click(await screen.findByTestId("create-glossary-term-btn"));

    const term = await screen.findByRole("textbox", { name: "glossary.term" });
    expect(term).toBeRequired();
    expect(term).toHaveAttribute("aria-required", "true");
    expect(term).toHaveAttribute("maxlength", "255");

    const definition = screen.getByRole("textbox", {
      name: "glossary.definition",
    });
    expect(definition).toBeRequired();

    // Optional fields keep their label association and must NOT be announced
    // as required — the contract is per field, not per dialog.
    expect(screen.getByLabelText("glossary.abbreviation")).not.toBeRequired();
    expect(screen.getByLabelText("glossary.synonyms")).toBeInTheDocument();

    // The visible marker still renders exactly once per required field.
    const termLabel = screen.getByText("glossary.term", { exact: false }).closest("label");
    expect(termLabel).not.toBeNull();
    expect(termLabel?.querySelector("[data-required-marker]")).not.toBeNull();
  });

  // GitHub #1393 review (H1): before the WIP, `term`/`definition` were
  // hard-required with a marker. Moving requiredness to the server definition
  // made it fail OPEN when that request fails — marker gone, no `required`, no
  // `aria-required` on a field the create service rejects when empty. The
  // static fallback must hold in exactly that branch.
  it("keeps term/definition required when the definition request rejects", async () => {
    vi.mocked(attributeDefinitionsApi.getWorkspace).mockRejectedValueOnce(
      new Error("definition endpoint down")
    );
    const user = userEvent.setup();
    renderView();

    await user.click(await screen.findByTestId("create-glossary-term-btn"));

    const term = await screen.findByRole("textbox", { name: "glossary.term" });
    expect(term).toBeRequired();
    expect(term).toHaveAttribute("aria-required", "true");
    expect(term).toHaveAttribute("maxlength", "255");
    expect(screen.getByRole("textbox", { name: "glossary.definition" })).toBeRequired();
    // The visible marker is back too (it was the load-time gap).
    const termLabel = screen.getByText("glossary.term", { exact: false }).closest("label");
    expect(termLabel?.querySelector("[data-required-marker]")).not.toBeNull();
  });

  // -------------------------------------------------------------------
  // #802: Need/Glossary created via an inline form while the other five
  // entities used the shared <Dialog>. Creating a term now goes through that
  // primitive too, so it is a real modal (role/aria-modal, overlay, focus
  // trap, Escape-to-close) instead of a right-pane form.
  // -------------------------------------------------------------------
  describe("create flow uses the shared Dialog (#802)", () => {
    it("renders the create form inside a modal dialog, portaled out of the view", async () => {
      const user = userEvent.setup();
      renderView();

      await user.click(await screen.findByTestId("create-glossary-term-btn"));

      const dialog = screen.getByTestId("glossary-create-dialog");
      expect(dialog).toHaveAttribute("role", "dialog");
      expect(dialog).toHaveAttribute("aria-modal", "true");
      expect(dialog).toContainElement(screen.getByTestId("glossary-form"));

      // The dialog portals into document.body: the form is no longer part of
      // the split view's right pane (the #802 finding: list controls and form
      // fields shared one DOM scope).
      expect(
        screen.getByTestId("glossary-form").closest('[data-testid="glossary-view"]')
      ).toBeNull();

      // Term field gets the initial focus — the dialog's own first tabbable
      // element would be its close button.
      expect(document.activeElement).toBe(document.getElementById("glossary-term-input"));
    });

    it("closes the create dialog on Escape", async () => {
      const user = userEvent.setup();
      renderView();

      await user.click(await screen.findByTestId("create-glossary-term-btn"));
      expect(screen.getByTestId("glossary-create-dialog")).toBeInTheDocument();

      await user.keyboard("{Escape}");

      expect(screen.queryByTestId("glossary-create-dialog")).not.toBeInTheDocument();
      expect(screen.queryByTestId("glossary-form")).not.toBeInTheDocument();
    });

    it("keeps editing in the right pane (only the create flow moved into the dialog)", async () => {
      const user = userEvent.setup();
      renderView();

      await user.click(await screen.findByTestId("glossary-edit-term-a"));

      expect(screen.getByTestId("glossary-form")).toBeInTheDocument();
      expect(screen.queryByTestId("glossary-create-dialog")).not.toBeInTheDocument();
      expect(screen.getByDisplayValue("Requirement")).toBeInTheDocument();
    });
  });

  // -------------------------------------------------------------------
  // UI-59 (Systemaudit 2026-08-27 AP-5): version-history/diff wiring.
  //
  // The shared VersionPanel/DiffPanel (REQ-142) already fully support
  // kind="glossary" (glossaryApi.versions/.diff) — the only gap was
  // GlossaryView always passing `currentVersion={undefined}`, which the
  // panel treats as "no version to compare against" and disables the
  // compare/is-current affordances for. These tests pin the actual prop
  // GlossaryView now builds from `selectedTerm.version`.
  // -------------------------------------------------------------------
  describe("version history / diff wiring (UI-59) + inspector mount (#1762 M5)", () => {
    it("passes a real currentVersion into the InspectorShell once a versioned term is selected", async () => {
      const versionedTerm: GlossaryTerm = {
        ...TERM_A,
        version: 3,
        updated_at: "2026-02-01T00:00:00Z",
      };
      vi.mocked(glossaryApi.list).mockResolvedValue([versionedTerm, TERM_B]);
      const user = userEvent.setup();
      renderView();

      await user.click(await screen.findByTestId("glossary-row-term-a"));

      await waitFor(() => {
        const lastCall = inspectorShellPropsSpy.mock.calls[
          inspectorShellPropsSpy.mock.calls.length - 1
        ]?.[0] as
          | {
              kind: string;
              entityId: string;
              artifactPk: string | null;
              currentVersion?: { version: number; label: string };
            }
          | undefined;
        expect(lastCall?.kind).toBe("glossary");
        expect(lastCall?.entityId).toBe("term-a");
        // D5: the comments route takes the backing Artifact UUID — here that
        // is `global_uuid` (#1266/#1763), never the entity id.
        expect(lastCall?.artifactPk).toBe("artifact-term-a");
        expect(lastCall?.currentVersion).toEqual(
          expect.objectContaining({ version: 3, label: "v3" })
        );
      });
    });

    it("falls back to currentVersion=undefined for a term with no version field (legacy/optimistic data)", async () => {
      // TERM_B has no `version` field at all.
      const user = userEvent.setup();
      renderView();

      await user.click(await screen.findByTestId("glossary-row-term-b"));

      await waitFor(() => {
        const lastCall = inspectorShellPropsSpy.mock.calls[
          inspectorShellPropsSpy.mock.calls.length - 1
        ]?.[0] as
          { entityId: string; artifactPk: string | null; currentVersion?: unknown } | undefined;
        expect(lastCall?.entityId).toBe("term-b");
        // No `global_uuid` on legacy data → null, never the entity id: the
        // shell then renders no comments tab at all (spec §4.3).
        expect(lastCall?.artifactPk).toBeNull();
        expect(lastCall?.currentVersion).toBeUndefined();
      });
    });

    it("does not mount the inspector before a term is selected", async () => {
      renderView();
      await screen.findByTestId("glossary-row-term-a");
      expect(screen.queryByTestId("inspector-skip-link")).not.toBeInTheDocument();
      expect(inspectorShellPropsSpy).not.toHaveBeenCalled();
    });
  });
});
