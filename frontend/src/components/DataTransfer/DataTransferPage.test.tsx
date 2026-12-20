/**
 * MEDIUM audit sweep (#2519) — DataTransferPage regressions.
 *
 * M-1434: unguarded `warnings.map` on an unvalidated API payload.
 * M-1435: a real import relied on the server default for `dry_run`.
 * M-1436: new-workspace name and target workspace could be set at once.
 * M-1437: the admin-only restore panel was rendered for every user.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockRoles = vi.hoisted(() => ({ value: ["admin"] as string[] }));

vi.mock("../../context/WorkspaceContext", () => ({
  useWorkspace: () => ({ activeWorkspace: { id: "ws-1", name: "Acme" } }),
}));

// `useHasRole` reads `roles` from the auth context; mocking the context keeps
// the real hook (and its admin-superset rule) under test.
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ roles: mockRoles.value }),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: unknown) => {
      if (typeof options === "string") return options;
      if (options && typeof options === "object") {
        const opts = options as Record<string, unknown>;
        const template = typeof opts.defaultValue === "string" ? opts.defaultValue : key;
        return template.replace(/\{\{(\w+)\}\}/g, (match, name: string) =>
          name in opts ? String(opts[name]) : match
        );
      }
      return key;
    },
  }),
}));

const mockImportSnapshot = vi.hoisted(() => vi.fn());

vi.mock("../../api/dataTransfer", () => ({
  dataTransferApi: {
    exportSnapshot: vi.fn(),
    importSnapshot: mockImportSnapshot,
    restoreBackup: vi.fn(),
    downloadSnapshot: vi.fn(),
  },
}));

import DataTransferPage from "./DataTransferPage";

/** Select a snapshot file without depending on jsdom's Blob/File text APIs. */
function selectFile(): void {
  const file = { text: async () => JSON.stringify({ format_version: "1.0" }) };
  fireEvent.change(screen.getByTestId("snapshot-import-file"), {
    target: { files: [file] },
  });
}

describe("DataTransferPage (MEDIUM sweep #2519)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockRoles.value = ["admin"];
    mockImportSnapshot.mockResolvedValue({
      success: true,
      workspace_id: "ws-1",
      created: 1,
      updated: 0,
      skipped: 0,
      reconciled: 0,
      dry_run: true,
      warnings: [],
      id_map: {},
    });
  });

  it("hides the admin-only restore panel from non-admins (M-1437)", () => {
    mockRoles.value = ["viewer"];
    render(<DataTransferPage />);
    expect(screen.queryByTestId("restore-backup-id")).toBeNull();
    expect(screen.queryByTestId("restore-button")).toBeNull();
  });

  it("shows the restore panel to admins (M-1437)", () => {
    mockRoles.value = ["admin"];
    render(<DataTransferPage />);
    expect(screen.getByTestId("restore-backup-id")).toBeTruthy();
    expect(screen.getByTestId("restore-button")).toBeTruthy();
  });

  it("keeps new-workspace name and target workspace mutually exclusive (M-1436)", () => {
    render(<DataTransferPage />);
    const newWorkspace = screen.getByTestId("snapshot-import-new-workspace") as HTMLInputElement;
    const targetWorkspace = screen.getByTestId(
      "snapshot-import-target-workspace"
    ) as HTMLInputElement;

    fireEvent.change(newWorkspace, { target: { value: "Copy of Acme" } });
    expect(newWorkspace.value).toBe("Copy of Acme");

    fireEvent.change(targetWorkspace, {
      target: { value: "11111111-1111-1111-1111-111111111111" },
    });
    expect(targetWorkspace.value).toBe("11111111-1111-1111-1111-111111111111");
    expect(newWorkspace.value).toBe("");

    // …and the other direction.
    fireEvent.change(newWorkspace, { target: { value: "Another copy" } });
    expect(newWorkspace.value).toBe("Another copy");
    expect(targetWorkspace.value).toBe("");
  });

  it("renders an import result with a missing warnings field without crashing (M-1434)", async () => {
    mockImportSnapshot.mockResolvedValue({
      success: true,
      workspace_id: "ws-1",
      created: 1,
      updated: 0,
      skipped: 0,
      reconciled: 0,
      dry_run: true,
      // warnings intentionally absent: the API payload is not validated
      // client-side, so the render must not call .map on undefined.
      id_map: {},
    });
    render(<DataTransferPage />);
    selectFile();
    fireEvent.click(screen.getByTestId("snapshot-import-button"));

    await waitFor(() => expect(screen.getByTestId("snapshot-import-result")).toBeTruthy());
    expect(screen.queryByTestId("data-transfer-error")).toBeNull();
  });

  it("sends an explicit real-import intent when dry run is unchecked (M-1435)", async () => {
    render(<DataTransferPage />);
    fireEvent.click(screen.getByTestId("snapshot-import-dry-run")); // uncheck
    selectFile();
    fireEvent.click(screen.getByTestId("snapshot-import-button"));

    await waitFor(() => expect(mockImportSnapshot).toHaveBeenCalledTimes(1));
    expect(mockImportSnapshot).toHaveBeenCalledWith(
      "ws-1",
      expect.anything(),
      expect.objectContaining({ dryRun: false })
    );
  });
});
