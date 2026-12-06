/**
 * #2223/#2224 — the Requirements list wrapper sends the two axes and the
 * textual filter as distinct query parameters.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGetAllPagesWithCount = vi.fn();

vi.mock("./client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  getAllPagesWithCount: (...args: unknown[]) =>
    mockGetAllPagesWithCount(...args),
  extractErrorMessage: (err: unknown) => String(err),
}));

import { requirementsApi } from "./requirements";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

describe("requirementsApi list axes", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetAllPagesWithCount.mockResolvedValue({ count: 0, results: [] });
  });

  it("sends lifecycle_status, workflow_state and filter separately", async () => {
    await requirementsApi.listAll(WORKSPACE, {
      lifecycleStatus: "outdated",
      workflowState: "draft",
      filter: 'title == "x"',
      dialect: "cel@1",
    });
    expect(mockGetAllPagesWithCount.mock.calls[0][1]).toMatchObject({
      workspace_id: WORKSPACE,
      lifecycle_status: "outdated",
      workflow_state: "draft",
      filter: 'title == "x"',
      dialect: "cel@1",
    });
    expect(mockGetAllPagesWithCount.mock.calls[0][1]).not.toHaveProperty(
      "include_deleted",
    );
  });

  it("keeps includeDeleted as the deprecated lifecycle alias", async () => {
    await requirementsApi.listAll(WORKSPACE, { includeDeleted: true });
    expect(mockGetAllPagesWithCount.mock.calls[0][1]).toMatchObject({
      include_deleted: "true",
    });
  });

  it("omits unset axes entirely", async () => {
    await requirementsApi.listAll(WORKSPACE);
    const params = mockGetAllPagesWithCount.mock.calls[0][1];
    expect(params).not.toHaveProperty("lifecycle_status");
    expect(params).not.toHaveProperty("workflow_state");
    expect(params).not.toHaveProperty("filter");
  });
});
