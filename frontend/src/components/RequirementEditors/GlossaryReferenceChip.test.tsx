/**
 * #2268 — <GlossaryReferenceChip> renderer.
 *
 * Pins the three states the editor and the preview rely on:
 *   - a resolved token renders term + abbreviation + version and announces the
 *     term through its accessible name;
 *   - an unknown token degrades to a labelled placeholder (never a UUID);
 *   - an editable chip exposes a real remove button.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => {
  const messages: Record<string, string> = {
    "markdown.reference.versionBadge": "v{{version}}",
    "markdown.reference.chipAria": "Glossary reference {{term}}",
    "markdown.reference.chipAriaAbbr":
      "Glossary reference {{term}} ({{abbreviation}})",
    "markdown.reference.chipAriaVersion":
      "Glossary reference {{term}}, version {{version}}",
    "markdown.reference.chipAriaAbbrVersion":
      "Glossary reference {{term}} ({{abbreviation}}), version {{version}}",
    "markdown.reference.chipAriaUnknown":
      "Glossary reference, term not found",
    "markdown.reference.chipAriaPending": "Glossary reference, resolving",
    "markdown.reference.unknownLabel": "Unknown term",
    "markdown.reference.unknownHint": "Term not found — check the reference",
    "markdown.reference.loadingLabel": "Resolving…",
    "markdown.reference.remove": "Remove reference {{term}}",
    "markdown.reference.removeUnknown": "Remove unknown reference",
    "markdown.reference.driftTooltip":
      "Version {{resolved}}, current is {{head}}",
  };
  const t = (key: string, options?: unknown): string => {
    if (typeof options === "string") return options;
    let text = messages[key] ?? key;
    if (options && typeof options === "object") {
      for (const [name, value] of Object.entries(options)) {
        text = text.replace(`{{${name}}}`, value == null ? "" : String(value));
      }
    }
    return text;
  };
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

import { GlossaryReferenceChip } from "./GlossaryReferenceChip";

describe("GlossaryReferenceChip (#2268)", () => {
  it("renders the term, abbreviation and version of a resolved token", () => {
    render(
      <GlossaryReferenceChip
        term="Freigabe-Workflow"
        abbreviation="FW"
        definition="Beschreibt den Freigabeprozess."
        version={7}
        headRevision={7}
      />
    );

    const chip = screen.getByTestId("glossary-reference-chip");
    expect(chip).toHaveTextContent("Freigabe-Workflow");
    expect(chip).toHaveTextContent("FW");
    expect(chip).toHaveTextContent("v7");
    expect(chip).toHaveAttribute("data-version", "7");
    expect(chip).toHaveAttribute("data-drift", "false");
    expect(chip).toHaveAttribute("tabindex", "0");
    expect(chip.getAttribute("aria-label")).toContain("Freigabe-Workflow");
    expect(chip.getAttribute("aria-label")).toContain("version 7");
  });

  it("describes itself with the definition for hover and focus", () => {
    render(
      <GlossaryReferenceChip
        term="Freigabe-Workflow"
        definition="Beschreibt den Freigabeprozess."
        version={7}
      />
    );

    const chip = screen.getByTestId("glossary-reference-chip");
    const describedBy = chip.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    expect(document.getElementById(describedBy!)).toHaveTextContent(
      "Beschreibt den Freigabeprozess."
    );
  });

  it("degrades an unknown id to a labelled placeholder, never a UUID", () => {
    render(<GlossaryReferenceChip term="" unknown />);

    const chip = screen.getByTestId("glossary-reference-chip");
    expect(chip).toHaveTextContent("Unknown term");
    expect(chip).toHaveAttribute("data-unknown", "true");
    expect(chip.getAttribute("aria-label")).not.toMatch(
      /[0-9a-f]{8}-[0-9a-f]{4}/
    );
    expect(chip.getAttribute("title")).toContain("check the reference");
  });

  it("marks version drift against the term's head", () => {
    render(
      <GlossaryReferenceChip
        term="Freigabe-Workflow"
        version={7}
        headRevision={12}
      />
    );

    const chip = screen.getByTestId("glossary-reference-chip");
    expect(chip).toHaveAttribute("data-drift", "true");
    expect(chip.getAttribute("title")).toContain("Version 7");
    expect(chip.getAttribute("title")).toContain("12");
  });

  it("renders no remove control unless the field is editable", () => {
    render(<GlossaryReferenceChip term="Freigabe-Workflow" version={1} />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("exposes an accessible remove control that removes the token", () => {
    const onRemove = vi.fn();
    render(
      <GlossaryReferenceChip
        term="Freigabe-Workflow"
        version={1}
        testId="chip"
        onRemove={onRemove}
      />
    );

    const button = screen.getByTestId("chip-remove");
    expect(button.getAttribute("aria-label")).toContain("Freigabe-Workflow");

    fireEvent.click(button);
    expect(onRemove).toHaveBeenCalledTimes(1);
  });
});
