/**
 * M-250 — data-transfer calls go through the shared `apiClient`.
 *
 * The wrapper used to call `fetch` directly, which skipped the silent 401
 * refresh, the CSRF header and the typed error envelope. These tests pin the
 * routes/bodies and that a typed client error propagates unchanged.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";

const mockPost = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    post: (...args: unknown[]) => mockPost(...args),
  },
}));

import { exportSnapshot, importSnapshot, restoreBackup } from "./dataTransfer";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

describe("dataTransfer API (M-250)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("exports through apiClient with a bounded transfer timeout", async () => {
    const snapshot = { format_version: "1.0", entities: {} };
    mockPost.mockResolvedValue(snapshot);

    await expect(exportSnapshot(WORKSPACE)).resolves.toEqual(snapshot);
    expect(mockPost).toHaveBeenCalledWith(`/workspaces/${WORKSPACE}/export/snapshot/`, {}, 290_000);
  });

  it("imports through apiClient and forwards every option", async () => {
    const result = { success: true, workspace_id: WORKSPACE, created: 0 };
    mockPost.mockResolvedValue(result);

    await expect(
      importSnapshot(
        WORKSPACE,
        { format_version: "1.0" },
        { targetWorkspaceId: "target", dryRun: true, conflictMode: "update" }
      )
    ).resolves.toEqual(result);

    const [path, body] = mockPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(path).toBe(`/workspaces/${WORKSPACE}/import/snapshot/`);
    expect(body).toEqual({
      snapshot: { format_version: "1.0" },
      target_workspace_id: "target",
      dry_run: true,
      conflict_mode: "update",
    });
  });

  it("sends dry_run explicitly for a real import instead of relying on the server default (M-1435)", async () => {
    mockPost.mockResolvedValue({ success: true });

    await importSnapshot(WORKSPACE, { format_version: "1.0" }, { dryRun: false });

    const [, body] = mockPost.mock.calls[0] as [string, Record<string, unknown>];
    expect(body.dry_run).toBe(false);
  });

  it("unwraps the {restore} envelope and the bare result alike", async () => {
    const bare = { backup_id: "b1", dry_run: true };
    mockPost.mockResolvedValueOnce({ restore: bare });
    await expect(restoreBackup({ backupId: "b1", dryRun: true }, "RESTORE")).resolves.toEqual(bare);

    const plain = { backup_id: "b2", dry_run: false };
    mockPost.mockResolvedValueOnce(plain);
    await expect(restoreBackup({ backupId: "b2" }, "RESTORE")).resolves.toEqual(plain);
  });

  it("propagates a typed client error unchanged", async () => {
    const failure = new Error("no permission");
    mockPost.mockRejectedValue(failure);

    await expect(exportSnapshot(WORKSPACE)).rejects.toBe(failure);
  });
});
