/**
 * #2269 — <ArtifactReferenceChip> renderer.
 *
 * Pins what the issue asks of the display:
 *   - a resolved token renders type + key + title + state, and announces the
 *     key/title through its accessible name (never the token or the UUID);
 *   - the state is visible without the tooltip, and an `outdated` reference is
 *     marked on the chip itself;
 *   - an unknown token degrades to a labelled placeholder (never a UUID, no
 *     throw); a token still being resolved shows a neutral placeholder;
 *   - the description is a described-by element (hover *and* focus) and an
 *     editable chip exposes a real, named remove button.
 */
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("react-i18next", () => {
  const messages: Record<string, string> = {
    "markdown.artifactReference.type.Requirement": "Requirement",
    "markdown.artifactReference.type.ArchitectureElement": "Architecture",
    "markdown.artifactReference.type.Risk": "Risk",
    "markdown.artifactReference.type.unknown": "Artifact",
    "markdown.artifactReference.unknownLabel": "Unknown artifact",
    "markdown.artifactReference.unknownHint":
      "Artifact not found — check the reference",
    "markdown.artifactReference.loadingLabel": "Resolving…",
    "markdown.artifactReference.keyMissing": "No key",
    "markdown.artifactReference.chipAria":
      "Artifact reference {{key}} — {{title}}",
    "markdown.artifactReference.chipAriaKeyOnly": "Artifact reference {{key}}",
    "markdown.artifactReference.chipAriaUnknown":
      "Artifact reference, artifact not found",
    "markdown.artifactReference.chipAriaPending":
      "Artifact reference, resolving",
    "markdown.artifactReference.remove": "Remove reference {{key}}",
    "markdown.artifactReference.removeUnknown":
      "Remove unknown artifact reference",
    "markdown.artifactReference.statusLabel": "Status: {{status}}",
    "markdown.artifactReference.foreignWorkspace": "Other workspace",
    "markdown.artifactReference.foreignWorkspaceTooltip":
      "Points into workspace {{workspace}}",
    "workflowStatus.approved": "Approved",
    "workflowStatus.draft": "Draft",
    "workflowStatus.outdated": "Outdated",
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

import { ArtifactReferenceChip } from "./ArtifactReferenceChip";

describe("ArtifactReferenceChip (#2269)", () => {
  it("shows type, key, title and state of a resolved token", () => {
    render(
      <ArtifactReferenceChip
        artifactKey="REQ-L1-007"
        title="Autopilot freigeben"
        entityType="Requirement"
        status="approved"
      />
    );

    const chip = screen.getByTestId("artifact-reference-chip");
    expect(chip).toHaveTextContent("Requirement");
    expect(chip).toHaveTextContent("REQ-L1-007");
    expect(chip).toHaveTextContent("Autopilot freigeben");
    expect(chip).toHaveTextContent("Approved");
    expect(chip).toHaveAttribute("role", "note");
    expect(chip).toHaveAttribute("tabindex", "0");
    expect(chip).toHaveAttribute("data-status", "approved");
    expect(chip.getAttribute("aria-label")).toContain("REQ-L1-007");
    expect(chip.getAttribute("aria-label")).toContain("Autopilot freigeben");
  });

  it("makes the workflow state distinguishable without the tooltip", () => {
    const { rerender } = render(
      <ArtifactReferenceChip artifactKey="REQ-L1-007" status="draft" />
    );
    expect(screen.getByTestId("artifact-reference-chip-status")).toHaveAttribute(
      "data-status",
      "draft"
    );
    expect(screen.getByTestId("artifact-reference-chip")).toHaveTextContent(
      "Draft"
    );

    rerender(<ArtifactReferenceChip artifactKey="REQ-L1-007" status="approved" />);
    expect(screen.getByTestId("artifact-reference-chip")).toHaveTextContent(
      "Approved"
    );

    rerender(<ArtifactReferenceChip artifactKey="REQ-L1-007" status="outdated" />);
    const chip = screen.getByTestId("artifact-reference-chip");
    expect(chip).toHaveTextContent("Outdated");
    // The stale marker lives on the chip, not only in the tooltip.
    expect(chip.textContent).toContain("!");
  });

  it("describes itself for hover and focus with title, state and workspace", () => {
    render(
      <ArtifactReferenceChip
        artifactKey="ARCH-003"
        title="Event Bus"
        entityType="ArchitectureElement"
        status="draft"
        foreignWorkspace="Platform"
      />
    );

    const chip = screen.getByTestId("artifact-reference-chip");
    const describedBy = chip.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    const description = document.getElementById(describedBy!);
    expect(description).toHaveTextContent("Event Bus");
    expect(description).toHaveTextContent("Draft");
    expect(description).toHaveTextContent("Platform");
    expect(chip).toHaveAttribute("data-foreign-workspace", "true");
  });

  it("degrades an unknown id to a labelled placeholder, never a UUID", () => {
    const uuid = "11111111-1111-1111-1111-111111111111";
    render(<ArtifactReferenceChip unknown />);

    const chip = screen.getByTestId("artifact-reference-chip");
    expect(chip).toHaveTextContent("Unknown artifact");
    expect(chip).toHaveAttribute("data-unknown", "true");
    expect(chip.getAttribute("aria-label")).not.toMatch(
      /[0-9a-f]{8}-[0-9a-f]{4}/
    );
    expect(chip.getAttribute("title")).toContain("check the reference");
    expect(chip.textContent).not.toContain(uuid);
  });

  it("shows a neutral placeholder while the id is still resolving", () => {
    render(<ArtifactReferenceChip pending />);

    const chip = screen.getByTestId("artifact-reference-chip");
    expect(chip).toHaveTextContent("Resolving…");
    expect(chip.getAttribute("aria-label")).toContain("resolving");
    expect(chip).not.toHaveAttribute("data-status");
  });

  it("falls back to a type-only chip when the key is unavailable", () => {
    render(<ArtifactReferenceChip entityType="Risk" title="Supplier risk" />);

    const chip = screen.getByTestId("artifact-reference-chip");
    expect(chip).toHaveTextContent("Risk");
    expect(chip).toHaveTextContent("No key");
    expect(chip).toHaveTextContent("Supplier risk");
  });

  it("renders no remove control unless the field is editable", () => {
    render(<ArtifactReferenceChip artifactKey="REQ-L1-007" />);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("exposes an accessible remove control that removes the token", () => {
    const onRemove = vi.fn();
    render(
      <ArtifactReferenceChip
        artifactKey="REQ-L1-007"
        testId="chip"
        onRemove={onRemove}
      />
    );

    const button = screen.getByTestId("chip-remove");
    expect(button.getAttribute("aria-label")).toContain("REQ-L1-007");

    fireEvent.click(button);
    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it("names the unknown placeholder's remove control honestly", () => {
    const onRemove = vi.fn();
    render(<ArtifactReferenceChip unknown testId="chip" onRemove={onRemove} />);

    const button = screen.getByTestId("chip-remove");
    expect(button.getAttribute("aria-label")).toContain("unknown");

    fireEvent.click(button);
    expect(onRemove).toHaveBeenCalledTimes(1);
  });
});
