/**
 * M-386: the tenant user roster is paginated through the central walker
 * instead of a single `page_size=100` request that cut it at 100 users.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mockGetAllPages = vi.fn();

vi.mock("./client", () => ({
  apiClient: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  getAllPages: (...args: unknown[]) => mockGetAllPages(...args),
}));

import { usersApi } from "./users";

describe("usersApi.list", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("delegates to the full-pagination walker", async () => {
    const rows = [{ id: "u1", username: "admin" }];
    mockGetAllPages.mockResolvedValueOnce(rows);
    await expect(usersApi.list()).resolves.toEqual(rows);
    expect(mockGetAllPages).toHaveBeenCalledTimes(1);
    expect(mockGetAllPages).toHaveBeenCalledWith("/users/");
  });
});
