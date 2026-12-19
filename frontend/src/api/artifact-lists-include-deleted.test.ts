import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGetList = vi.fn();
const mockGetAllPages = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
  getList: (...args: unknown[]) => mockGetList(...args),
  getAllPages: (...args: unknown[]) => mockGetAllPages(...args),
  // #2514: the list wrappers walk with progress reporting now. The mock keeps
  // delegating to the same spy so every parameter assertion below stays valid,
  // and returns the walker's {count, results} envelope.
  getAllPagesWithProgress: (...args: unknown[]) =>
    mockGetAllPages(...args).then((results: unknown[]) => ({
      count: results.length,
      results,
    })),
  extractErrorMessage: (err: unknown) => String(err),
}));

import { adrsApi } from "./adrs";
import { risksApi } from "./risks";
import { issuesApi } from "./issues";
import { testcasesApi } from "./testcases";
import { stakeholderNeedApi } from "./stakeholder-need";
import { architectureApi } from "./architecture";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

function emptyPage() {
  return { results: [], count: 0, next: null, previous: null };
}

describe("artifact list wrappers expose include_deleted (D6)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetList.mockResolvedValue(emptyPage());
    mockGetAllPages.mockResolvedValue([]);
  });

  it("adrsApi.listAll forwards include_deleted only when asked", async () => {
    await adrsApi.listAll(WORKSPACE);
    expect(mockGetAllPages.mock.calls[0][1]).toEqual({ workspace_id: WORKSPACE });

    await adrsApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[1][1]).toMatchObject({
      workspace_id: WORKSPACE,
      include_deleted: "true",
    });
  });

  it("risksApi.listAll forwards include_deleted only when asked", async () => {
    await risksApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[0][0]).toBe("/risks/");
    expect(mockGetAllPages.mock.calls[0][1]).toMatchObject({
      include_deleted: "true",
    });

    await risksApi.listAll(WORKSPACE);
    expect(mockGetAllPages.mock.calls[1][1]).not.toHaveProperty("include_deleted");
  });

  it("issuesApi.listAll forwards include_deleted only when asked", async () => {
    await issuesApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[0][1]).toMatchObject({
      include_deleted: "true",
    });
  });

  it("testcasesApi.listAll forwards include_deleted only when asked", async () => {
    await testcasesApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[0][1]).toMatchObject({
      include_deleted: "true",
    });
  });

  it("stakeholderNeedApi.listAll forwards include_deleted only when asked", async () => {
    await stakeholderNeedApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[0][0]).toBe(`/workspaces/${WORKSPACE}/needs/`);
    expect(mockGetAllPages.mock.calls[0][1]).toMatchObject({
      include_deleted: "true",
    });
  });

  it("architectureApi.listAll forwards include_deleted only when asked", async () => {
    // R2A-005: listAll now uses the central getAllPages walker (same as the
    // other listAll wrappers above), which supplies page_size=100 itself.
    await architectureApi.listAll(WORKSPACE, true);
    expect(mockGetAllPages.mock.calls[0][0]).toBe("/architecture/");
    expect(mockGetAllPages.mock.calls[0][1]).toMatchObject({
      workspace_id: WORKSPACE,
      include_deleted: "true",
    });

    await architectureApi.listAll(WORKSPACE);
    expect(mockGetAllPages.mock.calls[1][1]).not.toHaveProperty("include_deleted");
  });

  it("#2225 architectureApi.listAll forwards the workflow status, never as the soft-delete flag", async () => {
    await architectureApi.listAll(WORKSPACE, false, "approved");
    expect(mockGetAllPages.mock.calls[0][0]).toBe("/architecture/");
    expect(mockGetAllPages.mock.calls[0][1]).toEqual({
      workspace_id: WORKSPACE,
      status: "approved",
    });
    // The status control must not double as the visibility switch.
    expect(mockGetAllPages.mock.calls[0][1]).not.toHaveProperty("include_deleted");
    expect(mockGetAllPages.mock.calls[0][1]).not.toHaveProperty("include_outdated");

    // The two axes are independent: showing outdated rows does not change the
    // workflow filter, and vice versa.
    await architectureApi.listAll(WORKSPACE, true, "approved");
    expect(mockGetAllPages.mock.calls[1][1]).toEqual({
      workspace_id: WORKSPACE,
      include_deleted: "true",
      status: "approved",
    });

    // An empty selection sends no status parameter at all.
    await architectureApi.listAll(WORKSPACE, false, "  ");
    expect(mockGetAllPages.mock.calls[2][1]).toEqual({ workspace_id: WORKSPACE });
  });
});
