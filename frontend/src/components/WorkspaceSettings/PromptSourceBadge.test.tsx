/**
 * PromptSourceBadge (#2347) — provenance rendering per source kind.
 *
 * The badge is a pure projection of the slot's `source_*` fields, so these
 * tests cover the whole degradation matrix without mounting the editor:
 * every known kind, the legacy `git` alias, missing optional fields and an
 * unknown future kind.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => {
  const messages: Record<string, string> = {
    "settings.promptTemplates.origin.workspace": "Workspace override",
    "settings.promptTemplates.origin.global": "Global default",
    "settings.promptTemplates.origin.factory": "Factory default",
    "settings.promptTemplates.source.label": "Effective source",
    "settings.promptTemplates.source.gitPinned": "Git-pinned",
    "settings.promptTemplates.source.local": "Local",
    "settings.promptTemplates.source.unknown": "Unknown source",
  };
  return { useTranslation: () => ({ t: (key: string) => messages[key] ?? key }) };
});

import { PromptSourceBadge, shortCommit } from "./PromptSourceBadge";

describe("PromptSourceBadge (#2347)", () => {
  it("renders a workspace override", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "workspace" }} />);

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Effective source");
    expect(badge).toHaveTextContent("Workspace override");
    expect(badge).toHaveAttribute("data-source-kind", "workspace");
  });

  it("renders a tenant-global default", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "global" }} />);

    expect(screen.getByTestId("prompt-slot-provenance")).toHaveTextContent("Global default");
  });

  it("renders the factory default", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "factory" }} />);

    expect(screen.getByTestId("prompt-slot-provenance")).toHaveTextContent("Factory default");
  });

  it("renders a git-pinned source with ref and abbreviated commit", () => {
    render(
      <PromptSourceBadge
        slotName="slot"
        source={{
          source_kind: "git-pinned",
          source_ref: "v1.4.2",
          source_sha: "abc1234def5678",
          source_path: "prompts/slot.md",
          source_label: "git@v1.4.2",
        }}
      />
    );

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Git-pinned");
    expect(badge).toHaveTextContent("v1.4.2");
    expect(badge).toHaveTextContent("@ abc1234");
    // Full SHA stays available as the hover title (reproducibility anchor).
    expect(badge.querySelector("code[title='abc1234def5678']")).not.toBeNull();
    expect(badge).toHaveAttribute("title", "git@v1.4.2");
    expect(badge).toHaveAttribute("data-source-kind", "git-pinned");
  });

  it("treats the legacy `git` alias as git-pinned", () => {
    render(
      <PromptSourceBadge
        slotName="slot"
        source={{ source_kind: "git", source_ref: "main", source_sha: "deadbeef" }}
      />
    );

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Git-pinned");
    expect(badge).toHaveAttribute("data-source-kind", "git-pinned");
  });

  it("renders a git-pinned source without a resolved SHA", () => {
    render(
      <PromptSourceBadge slotName="slot" source={{ source_kind: "git-pinned", source_ref: "v2" }} />
    );

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Git-pinned");
    expect(badge).toHaveTextContent("v2");
    expect(badge).not.toHaveTextContent("@");
  });

  it("renders a local source with its path", () => {
    render(
      <PromptSourceBadge
        slotName="slot"
        source={{ source_kind: "local", source_path: "/opt/prompts/slot.md" }}
      />
    );

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Local");
    expect(badge).toHaveTextContent("/opt/prompts/slot.md");
  });

  it("renders a local source without a path", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "local" }} />);

    expect(screen.getByTestId("prompt-slot-provenance")).toHaveTextContent("Local");
  });

  it("degrades an unknown future kind to a neutral fallback", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "s3-bucket" }} />);

    const badge = screen.getByTestId("prompt-slot-provenance");
    expect(badge).toHaveTextContent("Unknown source");
    expect(badge).toHaveTextContent("s3-bucket");
    expect(badge).toHaveAttribute("data-source-kind", "s3-bucket");
  });

  it("renders nothing when the server sends no source kind (empty state)", () => {
    render(<PromptSourceBadge slotName="slot" source={{}} />);

    expect(screen.queryByTestId("prompt-slot-provenance")).toBeNull();
  });

  it("treats a blank source kind as absent", () => {
    render(<PromptSourceBadge slotName="slot" source={{ source_kind: "   " }} />);

    expect(screen.queryByTestId("prompt-slot-provenance")).toBeNull();
  });

  it("renders a workspace kind without extra source fields", () => {
    render(
      <PromptSourceBadge
        slotName="slot"
        source={{
          source_kind: "workspace",
          source_ref: null,
          source_sha: null,
          source_path: null,
          source_label: "workspace",
        }}
      />
    );

    expect(screen.getByTestId("prompt-slot-provenance")).toHaveTextContent("Workspace override");
  });
});

describe("shortCommit", () => {
  it("abbreviates a full SHA to seven characters", () => {
    expect(shortCommit("abc1234def5678")).toBe("abc1234");
  });

  it("keeps a short SHA intact", () => {
    expect(shortCommit("abc12")).toBe("abc12");
  });

  it("trims surrounding whitespace", () => {
    expect(shortCommit("  abc1234def  ")).toBe("abc1234");
  });
});
