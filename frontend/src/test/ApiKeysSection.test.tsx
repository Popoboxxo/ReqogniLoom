/**
 * ARCH-L1-001 ReactFrontend — ApiKeysSection (UserProfileSettings).
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ApiKeysSection } from "../components/UserProfileSettings/ApiKeysSection";
import { apiKeysApi, type ApiKeyMetadata } from "../api/api-keys";
import { workspacesApi } from "../api/workspaces";
import { getMfaStatus } from "../api/mfa";
import type { Workspace } from "../types";
import "../i18n/index";
import { i18n } from "../i18n/index";

vi.mock("../api/api-keys", () => ({
  apiKeysApi: {
    list: vi.fn(),
    create: vi.fn(),
    updateCapture: vi.fn(),
    revoke: vi.fn(),
  },
}));

vi.mock("../api/workspaces", () => ({
  workspacesApi: {
    listAll: vi.fn(),
  },
}));

vi.mock("../api/mfa", () => ({
  getMfaStatus: vi.fn(),
}));

const WORKSPACE_ID = "22222222-2222-2222-2222-222222222222";

function key(overrides: Partial<ApiKeyMetadata> & { id: string }): ApiKeyMetadata {
  return {
    name: overrides.id,
    created_at: null,
    last_used_at: null,
    revoked: false,
    ...overrides,
  };
}

describe("ApiKeysSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(apiKeysApi.list).mockResolvedValue([]);
    vi.mocked(workspacesApi.listAll).mockResolvedValue([
      { id: WORKSPACE_ID, name: "Alpha" },
    ] as unknown as Workspace[]);
    vi.mocked(getMfaStatus).mockResolvedValue({
      enrolled: false,
      confirmed_at: null,
      recovery_codes_remaining: 0,
      enforcement: "optional",
      required: false,
    });
  });

  it("uses the unified + New API Key trigger label", async () => {
    const previousLanguage = i18n.language;
    void i18n.changeLanguage("de");

    render(<ApiKeysSection />);

    await waitFor(() => {
      expect(screen.getByTestId("api-key-create-btn")).toBeInTheDocument();
    });

    expect(screen.getByTestId("api-key-create-btn")).toHaveTextContent("+ Neu API-Key");

    void i18n.changeLanguage(previousLanguage);
  });

  it("renders the optional expiry field when the policy does not require it", async () => {
    render(<ApiKeysSection />);

    const expiry = await screen.findByTestId("api-key-expires-input");
    expect(expiry).not.toHaveAttribute("required");
  });

  it("marks the expiry field required under MFA_STAFF_ENFORCEMENT=required", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue({
      enrolled: true,
      confirmed_at: "2026-10-01T10:00:00Z",
      recovery_codes_remaining: 9,
      enforcement: "required",
      required: true,
    });

    render(<ApiKeysSection />);

    await waitFor(() =>
      expect(screen.getByTestId("api-key-expires-input")).toHaveAttribute("required")
    );
  });

  it("keeps key management usable when the workspace list fails (#2501)", async () => {
    vi.mocked(workspacesApi.listAll).mockRejectedValueOnce(new Error("workspaces down"));

    render(<ApiKeysSection />);

    // The rest of the section still renders; the scope choice stays usable and
    // the (empty) fence list only appears once selected.
    expect(await screen.findByTestId("api-key-create-btn")).toBeInTheDocument();
    expect(screen.getByTestId("api-key-scope-global")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("api-key-scope-selected"));
    expect(screen.getByTestId("api-key-workspace-list")).toBeInTheDocument();
    expect(screen.queryByTestId("api-keys-error")).not.toBeInTheDocument();
  });

  it("sends the issuance metadata in the create payload (#2501)", async () => {
    vi.mocked(apiKeysApi.create).mockResolvedValue({
      id: "k1",
      name: "ci",
      plaintext: "reqlo_x",
      warning: "save it",
    });

    render(<ApiKeysSection />);
    fireEvent.click(await screen.findByTestId("api-key-scope-selected"));

    fireEvent.change(screen.getByTestId("api-key-name-input"), { target: { value: "ci" } });
    fireEvent.change(screen.getByTestId("api-key-scope-select"), { target: { value: "author" } });
    fireEvent.change(screen.getByTestId("api-key-principal-select"), {
      target: { value: "agent" },
    });
    fireEvent.change(screen.getByTestId("api-key-agent-label-input"), {
      target: { value: "builder" },
    });
    fireEvent.change(screen.getByTestId("api-key-tool-groups-input"), {
      target: { value: "req, trace" },
    });
    fireEvent.click(screen.getByTestId(`api-key-workspace-${WORKSPACE_ID}`));
    fireEvent.click(screen.getByTestId("api-key-capture-checkbox"));
    fireEvent.change(screen.getByTestId("api-key-expires-input"), {
      target: { value: "2099-01-01T00:00" },
    });
    fireEvent.click(screen.getByTestId("api-key-create-btn"));

    await waitFor(() => expect(apiKeysApi.create).toHaveBeenCalledTimes(1));
    expect(apiKeysApi.create).toHaveBeenCalledWith({
      name: "ci",
      expiresAt: new Date("2099-01-01T00:00").toISOString(),
      principalType: "agent",
      scope: "author",
      workspaceIds: [WORKSPACE_ID],
      toolGroups: ["req", "trace"],
      agentLabel: "builder",
      captureEnabled: true,
    });
  });

  it("blocks an agent key without scope and expiry (#2501)", async () => {
    render(<ApiKeysSection />);
    fireEvent.click(await screen.findByTestId("api-key-scope-selected"));

    fireEvent.change(screen.getByTestId("api-key-name-input"), {
      target: { value: "agent-key" },
    });
    fireEvent.change(screen.getByTestId("api-key-principal-select"), {
      target: { value: "agent" },
    });
    fireEvent.click(screen.getByTestId("api-key-create-btn"));

    expect(await screen.findByTestId("api-key-agent-requirements")).toBeInTheDocument();
    expect(apiKeysApi.create).not.toHaveBeenCalled();
  });

  it("shows a global key and a workspace-pinned expired key (#2501)", async () => {
    vi.mocked(apiKeysApi.list).mockResolvedValue([
      key({ id: "k-global", workspace_ids: [], expired: false }),
      key({
        id: "k-pinned",
        workspace_ids: [WORKSPACE_ID],
        expired: true,
        expires_at: "2020-01-01T00:00:00Z",
      }),
    ]);

    render(<ApiKeysSection />);
    await screen.findByTestId("api-keys-list");

    expect(screen.getByTestId("api-key-workspaces-k-global")).toHaveTextContent("Global");
    await waitFor(() =>
      expect(screen.getByTestId("api-key-workspaces-k-pinned")).toHaveTextContent("Alpha")
    );
    expect(screen.getByTestId("api-key-expired-k-pinned")).toBeInTheDocument();
    expect(screen.queryByTestId("api-key-expired-k-global")).toBeNull();
  });

  it("patches the capture right from the list row and reloads (#2501)", async () => {
    vi.mocked(apiKeysApi.list).mockResolvedValue([key({ id: "k1", capture_enabled: false })]);
    vi.mocked(apiKeysApi.updateCapture).mockResolvedValue(key({ id: "k1", capture_enabled: true }));

    render(<ApiKeysSection />);

    fireEvent.click(await screen.findByTestId("api-key-capture-toggle-k1"));

    await waitFor(() => expect(apiKeysApi.updateCapture).toHaveBeenCalledWith("k1", true));
    // One load on mount, one after the PATCH.
    await waitFor(() => expect(apiKeysApi.list).toHaveBeenCalledTimes(2));
  });

  it("sends an empty fence for the global scope (#2502-follow-up)", async () => {
    vi.mocked(apiKeysApi.create).mockResolvedValue({
      id: "k-global",
      name: "global",
      plaintext: "reqlo_y",
      warning: "save it",
    });

    render(<ApiKeysSection />);
    fireEvent.click(await screen.findByTestId("api-key-scope-selected"));

    fireEvent.change(screen.getByTestId("api-key-name-input"), {
      target: { value: "global" },
    });
    fireEvent.click(screen.getByTestId("api-key-create-btn"));

    await waitFor(() => expect(apiKeysApi.create).toHaveBeenCalledTimes(1));
    expect(vi.mocked(apiKeysApi.create).mock.calls[0][0].workspaceIds).toEqual([]);
  });
});
