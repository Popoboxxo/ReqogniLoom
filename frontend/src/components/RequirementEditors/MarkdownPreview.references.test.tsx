/**
 * #1266 / #2268 / #2269 — MarkdownPreview renders inline reference chips.
 *
 * Pins: a glossary token is resolved through the API and shown as a chip with
 * the resolved version + drift flag; an artifact token (`[[art:<uuid>]]`) is
 * resolved to key/title/state; both stay in the stored value untouched, an
 * unresolved id degrades to a labelled placeholder (never the UUID), and the
 * editor strip's remove control deletes exactly that token occurrence.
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
    "markdown.reference.editorChipsLabel": "References in this field",
    "markdown.artifactReference.type.Requirement": "Requirement",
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
  return { useTranslation: () => ({ t, i18n: { language: "de" } }) };
});

let workspaceMode = "pinned";
vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "WS", glossary_reference_mode: workspaceMode },
    workspaces: [
      { id: "ws-1", name: "WS" },
      { id: "ws-2", name: "Platform" },
    ],
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-1", name: "WS", glossary_reference_mode: workspaceMode },
    workspaces: [{ id: "ws-1", name: "WS" }],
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

const mockResolveArtifacts = vi.fn().mockResolvedValue({});
vi.mock("../../api/artifact-reference-resolve", () => ({
  resolveArtifactReferences: (...args: unknown[]) => mockResolveArtifacts(...args),
}));

import { MarkdownPreview } from "./MarkdownPreview";
import { glossaryApi } from "../../api/glossary";

const UUID = "11111111-1111-1111-1111-111111111111";
const ARTIFACT_UUID = "22222222-2222-2222-2222-222222222222";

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

/** Resolver answer for one artifact id, as the real module returns it. */
function mockArtifact(
  overrides: Partial<{
    resolved: boolean;
    entityType: string | null;
    key: string;
    title: string;
    status: string | null;
    workspaceId: string | null;
  }> = {}
) {
  mockResolveArtifacts.mockResolvedValue({
    [ARTIFACT_UUID]: {
      artifactId: ARTIFACT_UUID,
      resolved: true,
      entityType: "Requirement",
      key: "REQ-L1-007",
      title: "Autopilot freigeben",
      status: "approved",
      workspaceId: "ws-1",
      ...overrides,
    },
  });
}

describe("MarkdownPreview glossary references (#1266)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    workspaceMode = "pinned";
    mockResolve();
    mockResolveArtifacts.mockResolvedValue({});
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

    const strip = await screen.findByTestId("reference-editor-chips");
    const chip = screen.getByTestId("glossary-editor-chip");
    await waitFor(() => expect(chip).toHaveTextContent("Autopilot"));
    expect(chip).toHaveTextContent("v1");

    // The canonical token is still the value the user is editing. #2267: the
    // editor is a CodeMirror `contenteditable`, so the document text is read
    // from its rendered content — the value contract itself is unchanged.
    expect(screen.getByRole("textbox").textContent).toBe(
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
    expect(mockResolveArtifacts).not.toHaveBeenCalled();
  });
});

describe("MarkdownPreview artifact references (#2269)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    workspaceMode = "pinned";
    mockResolve();
    mockArtifact();
  });

  it("resolves an artifact token to its key, title and state", async () => {
    render(
      <MarkdownPreview
        value={`see [[art:${ARTIFACT_UUID}]] here`}
        onChange={vi.fn()}
      />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const mark = await screen.findByTestId("artifact-reference-mark");
    expect(mark).toHaveTextContent("REQ-L1-007");
    expect(mark).toHaveTextContent("Autopilot freigeben");
    expect(mark).toHaveTextContent("Approved");
    expect(mark).toHaveAttribute("data-entity-type", "Requirement");
    expect(mark).toHaveAttribute("data-status", "approved");
    expect(mockResolveArtifacts).toHaveBeenCalledWith([ARTIFACT_UUID]);
  });

  it("keeps the UUID token in the value — the key is display only", async () => {
    const onChange = vi.fn();
    render(
      <MarkdownPreview
        value={`see [[art:${ARTIFACT_UUID}]] here`}
        onChange={onChange}
      />
    );

    const strip = await screen.findByTestId("reference-editor-chips");
    const chip = screen.getByTestId("artifact-editor-chip");
    await waitFor(() => expect(chip).toHaveTextContent("REQ-L1-007"));

    // The identity stays in the field: renaming the key never rewrites it.
    expect(screen.getByRole("textbox").textContent).toBe(
      `see [[art:${ARTIFACT_UUID}]] here`
    );
    expect(onChange).not.toHaveBeenCalled();
    expect(strip).toBeInTheDocument();
  });

  it("removes exactly one occurrence and leaves a sibling token alone", async () => {
    const onChange = vi.fn();
    const value = `[[art:${ARTIFACT_UUID}]] and [[art:${ARTIFACT_UUID}]]`;
    render(<MarkdownPreview value={value} onChange={onChange} />);

    await waitFor(() =>
      expect(screen.getAllByTestId("artifact-editor-chip")).toHaveLength(2)
    );
    fireEvent.click(
      screen.getAllByTestId("artifact-editor-chip-remove")[1] as HTMLElement
    );

    expect(onChange).toHaveBeenCalledWith(`[[art:${ARTIFACT_UUID}]] and `);
  });

  it("marks an unresolvable id as unknown and never renders the UUID", async () => {
    mockArtifact({ resolved: false, entityType: null, key: "", title: "", status: null, workspaceId: null });

    render(
      <MarkdownPreview value={`ghost [[art:${ARTIFACT_UUID}]]`} onChange={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const placeholder = await screen.findByTestId("artifact-reference-unresolved");
    expect(placeholder).toHaveTextContent("Unknown artifact");
    expect(placeholder).toHaveAttribute("data-unknown", "true");
    expect(placeholder.textContent).not.toContain(ARTIFACT_UUID);
  });

  it("shows the state of an outdated reference without opening a tooltip", async () => {
    mockArtifact({ status: "outdated", workspaceId: "ws-1" });

    render(
      <MarkdownPreview value={`old [[art:${ARTIFACT_UUID}]]`} onChange={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const mark = await screen.findByTestId("artifact-reference-mark");
    expect(mark).toHaveAttribute("data-status", "outdated");
    expect(mark).toHaveTextContent("Outdated");
    expect(mark.textContent).toContain("!");
  });

  it("labels a reference that crosses the workspace boundary", async () => {
    mockArtifact({ workspaceId: "ws-2" });

    render(
      <MarkdownPreview value={`far [[art:${ARTIFACT_UUID}]]`} onChange={vi.fn()} />
    );
    fireEvent.click(screen.getByTestId("md-preview-btn"));

    const mark = await screen.findByTestId("artifact-reference-mark");
    expect(mark).toHaveAttribute("data-foreign-workspace", "true");
    expect(mark).toHaveTextContent("Platform");
  });
});
