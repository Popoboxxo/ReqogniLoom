/**
 * #1266 — MarkdownPreview renders version-bound glossary references.
 *
 * Pins: the token is resolved through the API, shown as a highlighted mark
 * with the resolved version + drift flag, and the "raise to head" bulk action
 * rewrites the field value. The stored token text is never altered by the
 * preview itself.
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("react-i18next", () => {
  const messages: Record<string, string> = {
    "markdown.reference.unknownLabel": "Unknown term",
    "markdown.reference.unknownHint": "Term not found — check the reference",
    "markdown.reference.loadingLabel": "Resolving…",
    "markdown.reference.versionBadge": "v{{version}}",
    "markdown.reference.remove": "Remove reference {{term}}",
    "markdown.reference.removeUnknown": "Remove unknown reference",
    "markdown.reference.editorChipsLabel": "Glossary references",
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
  return { useTranslation: () => ({ t, i18n: { language: "de" } }) };
});

let workspaceMode = "pinned";
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "WS", glossary_reference_mode: workspaceMode },
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "WS", glossary_reference_mode: workspaceMode },
  }),
}));

vi.mock("../../api/glossary", () => ({
  glossaryApi: {
    list: vi.fn().mockResolvedValue([]),
    resolveReferences: vi.fn(),
    insertReference: vi.fn(),
    upgradeReferencesToHead: vi.fn(),
  },
}));

import { MarkdownPreview } from "./MarkdownPreview";
import { glossaryApi } from "../../api/glossary";

const UUID = "11111111-1111-1111-1111-111111111111";

function mockResolve(overrides: Partial<Record<string, unknown>> = {}) {
  vi.mocked(glossaryApi.resolveReferences).mockResolvedValue({
    mode: "pinned",
    has_drift: false,
    references: [
      {
        global_uuid: UUID,
        requested_revision: 1,
        resolved_revision: 1,
        head_revision: 1,
        term: "Autopilot",
        definition: "self-driving",
        resolved: true,
        drift: false,
        ...overrides,
      },
    ],
  });
}

describe("MarkdownPreview glossary references (#1266)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    workspaceMode = "pinned";
    mockResolve();
  });

  it("resolves a token and shows the term with its version", async () => {
    render(
      <MarkdownPreview
        value={`see [[glossary:${UUID}@1]] here`}
        onChange={vi.fn()}
      />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const mark = await screen.findByTestId("glossary-reference-mark");
    expect(mark).toHaveTextContent("Autopilot");
    expect(mark).toHaveAttribute("data-version", "1");
    expect(mark).toHaveAttribute("data-drift", "false");
    expect(glossaryApi.resolveReferences).toHaveBeenCalledWith(
      "ws-1",
      `see [[glossary:${UUID}@1]] here`
    );
  });

  it("flags drift and offers a bulk raise-to-head action", async () => {
    vi.mocked(glossaryApi.resolveReferences).mockResolvedValue({
      mode: "pinned",
      has_drift: true,
      references: [
        {
          global_uuid: UUID,
          requested_revision: 1,
          resolved_revision: 1,
          head_revision: 3,
          term: "Autopilot",
          definition: "self-driving",
          resolved: true,
          drift: true,
        },
      ],
    });
    const onChange = vi.fn();
    vi.mocked(glossaryApi.upgradeReferencesToHead).mockResolvedValue({
      text: `see [[glossary:${UUID}@3]] here`,
      upgraded: 1,
    });

    render(
      <MarkdownPreview value={`see [[glossary:${UUID}@1]] here`} onChange={onChange} />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const mark = await screen.findByTestId("glossary-reference-mark");
    expect(mark).toHaveAttribute("data-drift", "true");

    fireEvent.click(await screen.findByTestId("glossary-drift-upgrade"));
    await waitFor(() =>
      expect(glossaryApi.upgradeReferencesToHead).toHaveBeenCalledWith(
        "ws-1",
        `see [[glossary:${UUID}@1]] here`
      )
    );
    expect(onChange).toHaveBeenCalledWith(`see [[glossary:${UUID}@3]] here`);
  });

  it("marks an unresolvable token instead of dropping it — and never shows the UUID", async () => {
    vi.mocked(glossaryApi.resolveReferences).mockResolvedValue({
      mode: "pinned",
      has_drift: false,
      references: [
        {
          global_uuid: UUID,
          requested_revision: null,
          resolved_revision: 0,
          head_revision: 0,
          term: "",
          definition: "",
          resolved: false,
          drift: false,
        },
      ],
    });

    render(<MarkdownPreview value={`ghost [[glossary:${UUID}]]`} onChange={vi.fn()} />);
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const placeholder = await screen.findByTestId("glossary-reference-unresolved");
    expect(placeholder).toHaveTextContent("Unknown term");
    expect(placeholder).toHaveAttribute("data-unknown", "true");
    expect(placeholder.textContent).not.toContain(UUID);
  });

  it("renders an editor chip strip with a removable reference and keeps the stored token", async () => {
    const onChange = vi.fn();
    render(
      <MarkdownPreview
        value={`see [[glossary:${UUID}@1]] here`}
        onChange={onChange}
      />
    );

    const strip = await screen.findByTestId("glossary-editor-chips");
    const chip = screen.getByTestId("glossary-editor-chip");
    await waitFor(() => expect(chip).toHaveTextContent("Autopilot"));
    expect(chip).toHaveTextContent("v1");

    // The canonical token is still the value the user is editing.
    expect(screen.getByRole("textbox")).toHaveValue(
      `see [[glossary:${UUID}@1]] here`
    );

    fireEvent.click(screen.getByTestId("glossary-editor-chip-remove"));

    expect(onChange).toHaveBeenCalledWith("see  here");
    expect(strip).toBeInTheDocument();
  });

  it("does not call the resolver when the text carries no token", () => {
    render(<MarkdownPreview value="plain text" onChange={vi.fn()} />);
    fireEvent.click(screen.getByTestId("md-preview-btn"));
    expect(glossaryApi.resolveReferences).not.toHaveBeenCalled();
  });
});
