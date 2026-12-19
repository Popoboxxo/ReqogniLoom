/**
 * Unit tests for the embedding maintenance section of SystemHealthDialog
 * (GitHub #2210).
 *
 * Verifies:
 *   - the drift state (provider ok, columns too narrow) is rendered as a
 *     non-green state with both widths and the NULL backlog;
 *   - neither destructive action is reachable without a dry-run preview, and
 *     both require an explicit confirmation dialog before they call the API;
 *   - the resulting counters are shown.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("../../api/admin-ops");
vi.mock("../../api/version");
vi.mock("react-i18next", () => {
  // Resolve real English labels: this doubles as a check that every key the
  // section uses actually exists in the shipped locale, and it lets the
  // assertions match the interpolated text a user sees.
  const t = (key: string, options?: string | Record<string, unknown>): string => {
    const segments = key.split(".");
    let node: unknown = en;
    for (const segment of segments) {
      if (node && typeof node === "object" && segment in node) {
        node = (node as Record<string, unknown>)[segment];
      } else {
        node = undefined;
        break;
      }
    }
    if (typeof node !== "string") {
      return typeof options === "string" ? options : key;
    }
    let out = node;
    if (options && typeof options === "object") {
      for (const [k, v] of Object.entries(options)) {
        out = out.split(`{{${k}}}`).join(String(v));
      }
    }
    return out;
  };
  return { useTranslation: () => ({ t }) };
});

import * as adminOpsModule from "../../api/admin-ops";
import * as versionModule from "../../api/version";
import en from "../../i18n/locales/en.json";
import { SystemHealthDialog } from "./SystemHealthDialog";

const EMBEDDING_STATE = {
  name: "embedding_state",
  status: "down" as const,
  detail:
    "dimension mismatch: provider ollama/nomic-embed-text produces 768-dim vectors but the configured column width is vector(384)",
  state: "dimension_mismatch" as const,
  provider: {
    name: "ollama",
    model: "nomic-embed-text",
    dimensions: 768,
    available: null,
  },
  provider_dimensions: 768,
  configured_dimensions: 384,
  counts_scope: "tenant" as const,
  mismatched_columns: ["Requirement.embedding"],
  missing_columns: [],
  rows_total: 10,
  rows_embedded: 8,
  rows_null: 2,
  columns: [
    {
      label: "Requirement.embedding",
      table: "pl_requirement",
      column: "embedding",
      db_type: "vector(384)",
      db_dimensions: 384,
      declared_dimensions: 384,
      matches_configured: true,
      matches_provider: false,
      rows_total: 10,
      rows_embedded: 8,
      rows_null: 2,
    },
  ],
};

const SNAPSHOT = {
  components: [
    { name: "database", status: "ok" as const, detail: "connected" },
    { name: "memory_embedding", status: "ok" as const, detail: "768-dim vector returned" },
    EMBEDDING_STATE,
  ],
  recent_events: [],
};

const ALIGN_PREVIEW = {
  action: "align" as const,
  dry_run: true as const,
  target_dimensions: 384,
  target_type: "vector(384)",
  columns: [],
  pending_columns: ["Requirement.embedding"],
  missing_columns: [],
  noop: false,
  rows_to_discard: 8,
  requires_backup: true,
  counts_scope: "deployment" as const,
  status: EMBEDDING_STATE,
};

const ALIGN_RESULT = {
  action: "align" as const,
  dry_run: false as const,
  resized_columns: ["Requirement.embedding"],
  target_dimensions: 384,
  target_type: "vector(384)",
  rows_discarded: 8,
  noop: false,
  output: "",
  status: EMBEDDING_STATE,
  preview: ALIGN_PREVIEW,
};

const REEMBED_PREVIEW = {
  action: "reembed" as const,
  dry_run: true as const,
  force: false,
  limit: 200,
  models: [{ model: "Requirement", key: "requirement", pending: 2, selected: 2 }],
  rows_pending: 2,
  rows_selected: 2,
  rows_remaining_after: 0,
  counts_scope: "tenant" as const,
  status: EMBEDDING_STATE,
};

const REEMBED_RESULT = {
  action: "reembed" as const,
  dry_run: false as const,
  force: false,
  limit: 200,
  models: [{ model: "Requirement", key: "requirement", processed: 2, written: 2 }],
  embedded: 2,
  skipped_empty: 0,
  failed: 0,
  rows_pending_after: 0,
  has_more: false,
  status: EMBEDDING_STATE,
};

function renderDialog(): void {
  render(<SystemHealthDialog isOpen onClose={vi.fn()} />);
}

describe("SystemHealthDialog — embedding maintenance (#2210)", () => {
  beforeEach(() => {
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValue(SNAPSHOT);
    vi.mocked(versionModule.versionApi.getVersion).mockResolvedValue({
      app_version: "1.9.0-beta.10",
      commit_short: "48153ad",
    });
  });

  it("renders the mismatch state instead of a green embedding row", async () => {
    renderDialog();

    expect(await screen.findByTestId("embedding-maintenance")).toBeInTheDocument();
    expect(screen.getByTestId("embedding-state-badge")).toHaveTextContent("Dimension mismatch");
    expect(screen.getByTestId("embedding-state-detail")).toHaveTextContent(/768-dim/);
    // Both widths are visible per column, plus the NULL backlog.
    const row = screen.getByTestId("embedding-column-Requirement.embedding");
    expect(row).toHaveTextContent("vector(384)");
    expect(row).toHaveTextContent("8/10");
    expect(screen.getByTestId("embedding-null-Requirement.embedding")).toHaveTextContent("2");
  });

  it("does not offer the align action before a preview", async () => {
    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    expect(screen.getByTestId("embedding-align-apply")).toBeDisabled();
    expect(screen.getByTestId("embedding-reembed-apply")).toBeDisabled();
  });

  it("previews, confirms and applies the align action", async () => {
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.alignEmbeddings)
      .mockResolvedValueOnce(ALIGN_PREVIEW)
      .mockResolvedValueOnce(ALIGN_RESULT);

    renderDialog();
    await screen.findByTestId("embedding-maintenance");

    await user.click(screen.getByTestId("embedding-align-preview"));
    await waitFor(() => {
      expect(adminOpsModule.adminOpsApi.alignEmbeddings).toHaveBeenCalledWith({
        dry_run: true,
      });
    });
    expect(await screen.findByTestId("embedding-align-warning")).toHaveTextContent(
      "8 stored vector(s) will be DISCARDED"
    );

    // Preview alone never runs the DDL.
    expect(adminOpsModule.adminOpsApi.alignEmbeddings).toHaveBeenCalledTimes(1);

    await user.click(screen.getByTestId("embedding-align-apply"));
    await user.click(await screen.findByTestId("embedding-align-confirm-confirm"));

    await waitFor(() => {
      expect(adminOpsModule.adminOpsApi.alignEmbeddings).toHaveBeenLastCalledWith(
        expect.objectContaining({ dry_run: false, confirm: "ALIGN" })
      );
    });
    expect(await screen.findByTestId("embedding-align-result")).toHaveTextContent(
      "Resized 1 column(s)"
    );
  });

  it("cancelling the align confirmation runs nothing", async () => {
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.alignEmbeddings).mockResolvedValueOnce(ALIGN_PREVIEW);

    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    await user.click(screen.getByTestId("embedding-align-preview"));
    await user.click(await screen.findByTestId("embedding-align-apply"));
    await user.click(await screen.findByTestId("embedding-align-confirm-cancel"));

    expect(adminOpsModule.adminOpsApi.alignEmbeddings).toHaveBeenCalledTimes(1);
  });

  it("previews, confirms and applies the re-embed action", async () => {
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.reembedEmbeddings)
      .mockResolvedValueOnce(REEMBED_PREVIEW)
      .mockResolvedValueOnce(REEMBED_RESULT);

    renderDialog();
    await screen.findByTestId("embedding-maintenance");

    await user.click(screen.getByTestId("embedding-reembed-preview"));
    expect(await screen.findByTestId("embedding-reembed-preview-box")).toHaveTextContent(
      "2 of 2 row(s)"
    );

    await user.click(screen.getByTestId("embedding-reembed-apply"));
    await user.click(await screen.findByTestId("embedding-reembed-confirm-confirm"));

    await waitFor(() => {
      expect(adminOpsModule.adminOpsApi.reembedEmbeddings).toHaveBeenLastCalledWith(
        expect.objectContaining({ dry_run: false, confirm: "REEMBED" })
      );
    });
    expect(await screen.findByTestId("embedding-reembed-result")).toHaveTextContent(
      "Embedded 2 row(s)"
    );
  });

  it("invalidates a preview when the health snapshot is refreshed", async () => {
    // Audit M-482: a preview may only authorise an apply against the snapshot
    // it was computed from. The parent refresh hands over a NEW snapshot row.
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.alignEmbeddings).mockResolvedValueOnce(ALIGN_PREVIEW);

    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    await user.click(screen.getByTestId("embedding-align-preview"));
    expect(await screen.findByTestId("embedding-align-preview-box")).toBeInTheDocument();
    expect(screen.getByTestId("embedding-align-apply")).toBeEnabled();

    // The refresh answers with a NEW snapshot row (new object identities).
    vi.mocked(adminOpsModule.adminOpsApi.getSystemHealth).mockResolvedValueOnce({
      components: SNAPSHOT.components.map((component) => ({ ...component })),
      recent_events: [],
    });
    await user.click(screen.getByTestId("system-health-refresh"));

    await waitFor(() => {
      expect(screen.queryByTestId("embedding-align-preview-box")).not.toBeInTheDocument();
    });
    expect(screen.getByTestId("embedding-align-apply")).toBeDisabled();
  });

  it("marks a running action aria-busy without losing its accessible name", async () => {
    // Audit M-483: the busy button used to show only "…" as its label.
    const user = userEvent.setup();
    let resolvePreview!: (value: adminOpsModule.AlignPreview) => void;
    vi.mocked(adminOpsModule.adminOpsApi.alignEmbeddings).mockImplementationOnce(
      () =>
        new Promise<adminOpsModule.AlignPreview>((resolve) => {
          resolvePreview = resolve;
        })
    );

    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    const button = screen.getByTestId("embedding-align-preview");
    await user.click(button);

    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "true"));
    expect(button).toHaveAccessibleName("Preview column alignment");

    resolvePreview(ALIGN_PREVIEW);
    await waitFor(() => expect(button).not.toHaveAttribute("aria-busy"));
  });

  it("keeps the force mode behind its own preview", async () => {
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.reembedEmbeddings)
      .mockResolvedValueOnce(REEMBED_PREVIEW)
      .mockResolvedValueOnce({
        ...REEMBED_PREVIEW,
        force: true,
        rows_pending: 10,
        rows_selected: 10,
      });

    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    await user.click(screen.getByTestId("embedding-reembed-preview"));
    await screen.findByTestId("embedding-reembed-preview-box");

    // Switching to force invalidates the previous preview.
    await user.click(screen.getByTestId("embedding-reembed-force"));
    expect(screen.getByTestId("embedding-reembed-apply")).toBeDisabled();

    await user.click(screen.getByTestId("embedding-reembed-preview"));
    await waitFor(() => {
      expect(adminOpsModule.adminOpsApi.reembedEmbeddings).toHaveBeenLastCalledWith({
        dry_run: true,
        force: true,
      });
    });
  });

  it("shows the server error when an action is refused", async () => {
    const user = userEvent.setup();
    vi.mocked(adminOpsModule.adminOpsApi.alignEmbeddings).mockRejectedValueOnce({
      status: 409,
      message: "resize refused: must be owner of table pl_requirement",
    });

    renderDialog();
    await screen.findByTestId("embedding-maintenance");
    await user.click(screen.getByTestId("embedding-align-preview"));

    const error = await screen.findByTestId("embedding-action-error");
    expect(error).toHaveTextContent("must be owner of table");
    expect(screen.getByTestId("embedding-align-apply")).toBeDisabled();
  });
});
