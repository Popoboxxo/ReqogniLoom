/**
 * Snapshot import result announces that reaction rules were not executed and
 * offers a recompute in the workspace the snapshot landed in
 * (SPEC-reaction-rules AC-17).
 */

import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { resolveLocaleKey } from "./i18n-test-helpers";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const { defaultValue, ...interpolation } = options ?? {};
      const resolved =
        resolveLocaleKey(key) ?? (typeof defaultValue === "string" ? defaultValue : key);
      return Object.entries(interpolation).reduce(
        (acc, [name, value]) => acc.replace(`{{${name}}}`, String(value)),
        resolved
      );
    },
    i18n: { language: "de" },
  }),
}));

vi.mock("../context/WorkspaceContext", () => ({
  useWorkspace: () => ({
    activeWorkspace: { id: "ws-active", name: "Active Workspace" },
  }),
  useOptionalWorkspace: () => ({
    activeWorkspace: { id: "ws-active", name: "Active Workspace" },
  }),
}));

const { hasRoleMock } = vi.hoisted(() => ({ hasRoleMock: vi.fn() }));
vi.mock("../hooks/useHasRole", () => ({ useHasRole: () => hasRoleMock }));

vi.mock("../api/dataTransfer", () => ({
  dataTransferApi: {
    exportSnapshot: vi.fn(),
    importSnapshot: vi.fn(),
    restoreBackup: vi.fn(),
    downloadSnapshot: vi.fn(),
  },
}));

vi.mock("../api/reaction-rules", () => ({
  reactionRulesApi: { recompute: vi.fn() },
}));

import { dataTransferApi } from "../api/dataTransfer";
import { reactionRulesApi } from "../api/reaction-rules";
import DataTransferPage from "../components/DataTransfer/DataTransferPage";

const snapshotFile = (): File => {
  const file = new File(['{"entities":{},"relations":{}}'], "snapshot.json", {
    type: "application/json",
  });
  // jsdom's Blob has no text() in every environment this suite runs in.
  Object.defineProperty(file, "text", {
    value: async () => '{"entities":{},"relations":{}}',
  });
  return file;
};

describe("snapshot import reaction-rule notice", () => {
  beforeEach(() => {
    hasRoleMock.mockReset();
    hasRoleMock.mockReturnValue(true);
    vi.mocked(dataTransferApi.importSnapshot).mockReset();
    vi.mocked(reactionRulesApi.recompute).mockReset();
    vi.mocked(reactionRulesApi.recompute).mockResolvedValue({
      id: "job-9",
      status: "queued",
    } as Awaited<ReturnType<typeof reactionRulesApi.recompute>>);
  });

  afterEach(() => {
    cleanup();
  });

  it("offers a recompute in the workspace the snapshot was imported into", async () => {
    vi.mocked(dataTransferApi.importSnapshot).mockResolvedValue({
      success: true,
      workspace_id: "ws-target",
      created: 3,
      updated: 0,
      skipped: 0,
      reconciled: 0,
      dry_run: false,
      warnings: [],
      id_map: {},
    });
    render(<DataTransferPage />);

    await userEvent.upload(screen.getByTestId("snapshot-import-file"), snapshotFile());
    await userEvent.click(screen.getByTestId("snapshot-import-button"));

    const notice = await screen.findByTestId("snapshot-reaction-notice");
    expect(notice).toHaveTextContent("Regeln nicht ausgeführt");
    await userEvent.click(screen.getByTestId("snapshot-reaction-recompute"));
    expect(reactionRulesApi.recompute).toHaveBeenCalledWith({
      workspace_id: "ws-target",
      item_type: "Requirement",
    });
  });
});
