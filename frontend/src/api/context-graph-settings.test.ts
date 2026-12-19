/**
 * M-1249 — `contextGraphSettingsApi.update` is a full PUT.
 *
 * A caller that only toggles `enabled` must not reset the stored
 * `enabled_generators`; an explicit list (including `[]`) must still win.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";

const mockGet = vi.fn();
const mockPut = vi.fn();

vi.mock("./client", () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    put: (...args: unknown[]) => mockPut(...args),
  },
}));

import { contextGraphSettingsApi } from "./context-graph-settings";

const WORKSPACE = "11111111-1111-1111-1111-111111111111";

const SETTINGS = {
  enabled: false,
  enabled_generators: ["glossary", "trace"],
  provider: "embedded",
  last_projected_at: null,
  last_refresh_at: null,
  last_error: "",
  node_count: 0,
  edge_count: 0,
};

describe("contextGraphSettingsApi.update (M-1249)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockResolvedValue(SETTINGS);
    mockPut.mockResolvedValue({ ...SETTINGS, enabled: true });
  });

  it("carries the stored generators over when the caller omits them", async () => {
    await contextGraphSettingsApi.update(WORKSPACE, { enabled: true });

    expect(mockGet).toHaveBeenCalledWith(`/workspaces/${WORKSPACE}/context-graph-settings/`);
    expect(mockPut).toHaveBeenCalledWith(
      `/workspaces/${WORKSPACE}/context-graph-settings/`,
      { enabled: true, enabled_generators: ["glossary", "trace"] }
    );
  });

  it("sends an explicit generator list without a preparatory read", async () => {
    await contextGraphSettingsApi.update(WORKSPACE, {
      enabled: true,
      enabled_generators: ["glossary"],
    });

    expect(mockGet).not.toHaveBeenCalled();
    expect(mockPut).toHaveBeenCalledWith(
      `/workspaces/${WORKSPACE}/context-graph-settings/`,
      { enabled: true, enabled_generators: ["glossary"] }
    );
  });

  it("honours an explicit empty list as a deliberate clear", async () => {
    await contextGraphSettingsApi.update(WORKSPACE, { enabled: false, enabled_generators: [] });

    expect(mockGet).not.toHaveBeenCalled();
    expect(mockPut.mock.calls[0][1]).toEqual({ enabled: false, enabled_generators: [] });
  });

  it("does not write when the current settings cannot be read", async () => {
    const failure = new Error("offline");
    mockGet.mockRejectedValue(failure);

    await expect(contextGraphSettingsApi.update(WORKSPACE, { enabled: true })).rejects.toBe(
      failure
    );
    expect(mockPut).not.toHaveBeenCalled();
  });
});
