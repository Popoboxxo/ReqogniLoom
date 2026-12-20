/**
 * GlossarySynonyms — #M-395: the synonym picker must expose combobox/listbox
 * semantics and handle focus (Escape closes and returns focus to its trigger).
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { GlossaryTerm } from "../../types";
import { GlossarySynonyms } from "./GlossarySynonyms";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, second?: unknown): string =>
      typeof second === "string" ? second : key,
  }),
}));

const TERM: GlossaryTerm = {
  id: "term-1",
  global_uuid: "artifact-term-1",
  workspace_id: "ws-1",
  term: "Requirement",
  definition: "A documented need.",
  synonyms: ["Need"],
};

const CANDIDATE: GlossaryTerm = {
  id: "term-2",
  global_uuid: "artifact-term-2",
  workspace_id: "ws-1",
  term: "Need",
  definition: "A stakeholder need.",
  synonyms: [],
};

function renderPicker(linkingSynonym = { termId: TERM.id, index: 0 }) {
  const handlers = {
    onToggleLinking: vi.fn(),
    onSynonymLinkQueryChange: vi.fn(),
    onCancelLinking: vi.fn(),
    onLinkSynonym: vi.fn(),
    onEditLinked: vi.fn(),
  };
  render(
    <GlossarySynonyms
      term={TERM}
      terms={[TERM, CANDIDATE]}
      synonymLinkIndex={new Map()}
      linkingSynonym={linkingSynonym}
      synonymLinkQuery=""
      {...handlers}
    />
  );
  return handlers;
}

describe("GlossarySynonyms", () => {
  it("exposes dialog, combobox, listbox and option semantics (#M-395)", () => {
    renderPicker();

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByRole("combobox")).toBeInTheDocument();
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Need" })).toBeInTheDocument();
  });

  it("closes the picker on Escape and returns focus to the trigger button (#M-395)", () => {
    const { onCancelLinking } = renderPicker();
    const search = screen.getByTestId("glossary-synonym-search-term-1-0");

    fireEvent.keyDown(search, { key: "Escape" });

    expect(onCancelLinking).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(
      screen.getByTestId("glossary-synonym-linkbtn-term-1-0")
    );
  });

  it("portals the picker out of the scroll container so it cannot be clipped (M-397)", () => {
    const { container } = render(
      <div data-testid="scroll-host" style={{ overflow: "auto" }}>
        <GlossarySynonyms
          term={TERM}
          terms={[TERM, CANDIDATE]}
          synonymLinkIndex={new Map()}
          linkingSynonym={{ termId: TERM.id, index: 0 }}
          synonymLinkQuery=""
          onToggleLinking={vi.fn()}
          onSynonymLinkQueryChange={vi.fn()}
          onCancelLinking={vi.fn()}
          onLinkSynonym={vi.fn()}
          onEditLinked={vi.fn()}
        />
      </div>
    );

    // The picker is a child of <body>, not of the (scrollable) host subtree.
    expect(container.querySelector('[role="dialog"]')).toBeNull();
    expect(screen.getByRole("dialog").parentElement).toBe(document.body);
  });
});
