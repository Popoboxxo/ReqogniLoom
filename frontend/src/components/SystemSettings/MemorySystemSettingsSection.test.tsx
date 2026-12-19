import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { MemorySystemSettingsSection } from "./MemorySystemSettingsSection";
import { systemMemorySettingsApi } from "../../api/system-memory-settings";
// Real i18n singleton, as in MemoryManagementSection.test.tsx — this test
// asserts against rendered copy, so `t()` must actually resolve keys against
// the locale bundles rather than echoing the key back.
import { i18n } from "../../i18n/index";

vi.mock("../../api/system-memory-settings", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/system-memory-settings")>();
  return {
    // Keep the real vocabulary/guard (`HONCHO_DIALECTIC_LEVELS`,
    // `isHonchoDialecticLevel`) — the component validates against them.
    ...actual,
    systemMemorySettingsApi: {
      get: vi.fn(),
      update: vi.fn(),
      reset: vi.fn(),
    },
  };
});

const SETTINGS = {
  embedding_provider: "sentence-transformers" as const,
  embedding_provider_is_override: false,
  embedding_model_name: null,
  embedding_model_name_is_override: false,
  ollama_base_url: null,
  ollama_base_url_is_override: false,
  embedding_timeout: 10,
  embedding_timeout_is_override: false,
  memory_backend: "pgvector" as const,
  memory_backend_is_override: false,
  honcho_base_url: null,
  honcho_base_url_is_override: false,
  honcho_api_key_is_set: false,
  honcho_dialectic_level: null,
  honcho_dialectic_level_is_override: false,
  honcho_peer_name: null,
  honcho_peer_name_is_override: false,
  honcho_workspace_id: null,
  honcho_workspace_id_is_override: false,
  honcho_app_id: null,
  honcho_app_id_is_override: false,
  honcho_session_ttl: null,
  honcho_session_ttl_is_override: false,
  honcho_version: null,
  memory_write_rate_limit_per_hour: 60,
  memory_write_rate_limit_per_hour_is_override: false,
  warning: null,
};

describe("MemorySystemSettingsSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({ ...SETTINGS });
    vi.mocked(systemMemorySettingsApi.update).mockResolvedValue({ ...SETTINGS });
    vi.mocked(systemMemorySettingsApi.reset).mockResolvedValue({ ...SETTINGS });
  });

  afterEach(async () => {
    // The H-209 tests switch the shared singleton; leave it as they found it.
    await i18n.changeLanguage("en");
  });

  it("loads and renders the effective values", async () => {
    render(<MemorySystemSettingsSection />);

    const section = await screen.findByTestId("memory-system-settings-section");
    expect(section).toBeInTheDocument();
    expect(screen.getByTestId("memory-settings-embedding-provider")).toHaveValue(
      "sentence-transformers"
    );
    expect(screen.getByTestId("memory-settings-backend")).toHaveValue("pgvector");
    // No overrides set → no override badges rendered.
    expect(screen.queryByTestId("embedding-provider-override-badge")).not.toBeInTheDocument();
    expect(screen.queryByTestId("memory-backend-override-badge")).not.toBeInTheDocument();
  });

  it("shows override badges when a field is overridden", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      embedding_provider: "ollama",
      embedding_provider_is_override: true,
      memory_backend: "pgvector",
      memory_backend_is_override: true,
    });

    render(<MemorySystemSettingsSection />);

    expect(await screen.findByTestId("embedding-provider-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("memory-backend-override-badge")).toBeInTheDocument();
  });

  it("offers openai as a selectable embedding provider and does NOT offer the honcho backend", async () => {
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const providerOptions = Array.from(
      screen.getByTestId("memory-settings-embedding-provider").querySelectorAll("option")
    ).map((o) => o.value);
    expect(providerOptions).toEqual(["sentence-transformers", "ollama", "openai", "mock"]);

    // C-2: only backends that are really registered on the server may be
    // offered — picking an unregistered one breaks memory deployment-wide.
    // "honcho" qualifies now that HonchoMemoryBackend is fully implemented.
    // Keep in sync with SystemMemorySettingsWriteSerializer.memory_backend.
    const backendOptions = Array.from(
      screen.getByTestId("memory-settings-backend").querySelectorAll("option")
    ).map((o) => o.value);
    expect(backendOptions).toEqual(["pgvector", "honcho", "qdrant"]);
  });

  it("renders the 4 connection-detail fields with their loaded effective values", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      embedding_model_name: "all-MiniLM-L6-v2",
      ollama_base_url: "http://ollama:11434",
      embedding_timeout: 30,
      honcho_base_url: "http://honcho:8000",
    });

    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    expect(screen.getByTestId("memory-settings-embedding-model-name")).toHaveValue(
      "all-MiniLM-L6-v2"
    );
    expect(screen.getByTestId("memory-settings-ollama-base-url")).toHaveValue(
      "http://ollama:11434"
    );
    expect(screen.getByTestId("memory-settings-embedding-timeout")).toHaveValue(30);
    expect(screen.getByTestId("memory-settings-honcho-base-url")).toHaveValue("http://honcho:8000");
  });

  it("shows override badges for the 4 connection-detail fields when overridden", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      embedding_model_name_is_override: true,
      ollama_base_url_is_override: true,
      embedding_timeout_is_override: true,
      honcho_base_url_is_override: true,
    });

    render(<MemorySystemSettingsSection />);

    expect(await screen.findByTestId("embedding-model-name-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("ollama-base-url-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("embedding-timeout-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("honcho-base-url-override-badge")).toBeInTheDocument();
  });

  it("changing the 4 connection-detail fields stages them and saves without a confirm dialog", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.type(screen.getByTestId("memory-settings-embedding-model-name"), "all-MiniLM-L6-v2");
    await user.type(screen.getByTestId("memory-settings-ollama-base-url"), "http://ollama:11434");
    // A single direct value change (e.g. paste, or the browser's numeric
    // stepper) rather than clear()+type() char-by-char: clearing a
    // controlled number input to "" round-trips through `undefined` (the
    // "no pending change" sentinel), which the display's `?? settings...`
    // fallback then redraws as the still-loaded effective value — so
    // simulating a full backspace-then-retype here would concatenate onto
    // that redrawn value instead of really starting from empty.
    fireEvent.change(screen.getByTestId("memory-settings-embedding-timeout"), {
      target: { value: "45" },
    });
    await user.type(screen.getByTestId("memory-settings-honcho-base-url"), "http://honcho:8000");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    expect(screen.queryByTestId("memory-settings-confirm-dialog")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({
        embedding_model_name: "all-MiniLM-L6-v2",
        ollama_base_url: "http://ollama:11434",
        embedding_timeout: 45,
        honcho_base_url: "http://honcho:8000",
      });
    });
  });

  it("clearing an overridden text field stages null (clear the override), not an empty string", async () => {
    const user = userEvent.setup();
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      ollama_base_url: "http://ollama:11434",
      ollama_base_url_is_override: true,
    });
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const input = screen.getByTestId("memory-settings-ollama-base-url");
    await user.clear(input);
    // The cleared input must stay empty, not redraw the loaded value.
    expect(input).toHaveValue("");

    await user.click(screen.getByTestId("memory-settings-save-btn"));
    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({ ollama_base_url: null });
    });
  });

  it("clearing the honcho_api_key field back to empty removes it from the pending change instead of staging a no-op empty string", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const input = screen.getByTestId("memory-settings-honcho-api-key");
    await user.type(input, "temp-secret");
    expect(screen.getByTestId("memory-settings-save-btn")).toBeEnabled();

    await user.clear(input);
    // aria-disabled (not disabled) keeps the button focusable for the
    // confirm-dialog focus restore; the click handler guards the no-op.
    expect(screen.getByTestId("memory-settings-save-btn")).toHaveAttribute("aria-disabled", "true");
  });

  it("switching the memory backend to honcho stages the change and confirms before saving", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.selectOptions(screen.getByTestId("memory-settings-backend"), "honcho");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    // Swapping the memory backend repoints every read/write at another store,
    // so it must go through the same confirm gate as an embedding change.
    expect(await screen.findByTestId("memory-settings-confirm-dialog")).toBeInTheDocument();
    expect(systemMemorySettingsApi.update).not.toHaveBeenCalled();

    await user.click(screen.getByTestId("memory-settings-confirm-btn"));
    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({ memory_backend: "honcho" });
    });
  });

  it("changing the embedding provider and saving shows a confirm dialog instead of calling update() directly", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.selectOptions(screen.getByTestId("memory-settings-embedding-provider"), "ollama");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    expect(await screen.findByTestId("memory-settings-confirm-dialog")).toBeInTheDocument();
    expect(systemMemorySettingsApi.update).not.toHaveBeenCalled();
  });

  it("confirming the risky-change dialog calls update() with the pending change", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    // Staged via the embedding provider rather than the backend select; the
    // backend select has its own risky-change coverage below.
    await user.selectOptions(screen.getByTestId("memory-settings-embedding-provider"), "openai");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    const dialog = await screen.findByTestId("memory-settings-confirm-dialog");
    await user.click(screen.getByTestId("memory-settings-confirm-btn"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({
        embedding_provider: "openai",
      });
    });
    await waitFor(() => {
      expect(screen.queryByTestId("memory-settings-confirm-dialog")).not.toBeInTheDocument();
    });
    void dialog;
  });

  it("changing a non-risky field (honcho_api_key) saves without a confirm dialog", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.type(screen.getByTestId("memory-settings-honcho-api-key"), "new-secret");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({ honcho_api_key: "new-secret" });
    });
    expect(screen.queryByTestId("memory-settings-confirm-dialog")).not.toBeInTheDocument();
  });

  it("renders the write-rate-limit field with the effective value and a default hint", async () => {
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    expect(screen.getByTestId("memory-settings-write-rate-limit")).toHaveValue(60);
    expect(screen.getByTestId("write-rate-limit-default-hint")).toBeInTheDocument();
    expect(screen.queryByTestId("write-rate-limit-override-badge")).not.toBeInTheDocument();
  });

  it("shows the override badge when the write rate limit is overridden", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      memory_write_rate_limit_per_hour: 5,
      memory_write_rate_limit_per_hour_is_override: true,
    });

    render(<MemorySystemSettingsSection />);

    expect(await screen.findByTestId("write-rate-limit-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("memory-settings-write-rate-limit")).toHaveValue(5);
  });

  it("stages the write rate limit and saves it", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const input = screen.getByTestId("memory-settings-write-rate-limit");
    await user.clear(input);
    await user.type(input, "120");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({
        memory_write_rate_limit_per_hour: 120,
      });
    });
  });

  it("renders backend fields from the server schema and saves them as backend_options", async () => {
    const user = userEvent.setup();
    const field = (
      name: string,
      type: "str" | "bool",
      extra: Partial<Record<string, unknown>> = {}
    ) => ({
      name,
      type,
      env_var: null,
      label_key: "",
      choices: [],
      min_value: null,
      max_length: null,
      default: null,
      ...extra,
    });

    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      backends: {
        pgvector: {
          schema: [],
          values: {},
          is_override: {},
          secrets_set: {},
          capabilities: {},
        },
        honcho: {
          schema: [field("base_url", "str")],
          values: { base_url: "http://honcho:8000" },
          is_override: { base_url: false },
          secrets_set: { api_key: false },
          capabilities: {},
        },
        qdrant: {
          schema: [field("collection_prefix", "str"), field("prefer_grpc", "bool")],
          values: { collection_prefix: "reqlo", prefer_grpc: false },
          is_override: { collection_prefix: false, prefer_grpc: false },
          secrets_set: { api_key: false },
          capabilities: {},
        },
      },
    });

    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    expect(screen.getByTestId("memory-settings-honcho-base-url")).toHaveValue("http://honcho:8000");
    const prefix = screen.getByTestId("memory-settings-qdrant-collection-prefix");
    expect(prefix).toHaveValue("reqlo");
    await user.clear(prefix);
    await user.type(prefix, "reqlo2");
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({
        backend_options: { qdrant: { collection_prefix: "reqlo2" } },
      });
    });
  });

  it("reset button calls reset() after confirming the ConfirmDialog", async () => {
    // UI-20: window.confirm replaced by the shared ConfirmDialog.
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.click(screen.getByTestId("memory-settings-reset-btn"));
    await user.click(await screen.findByTestId("memory-settings-reset-confirm-confirm"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.reset).toHaveBeenCalled();
    });
  });

  it("does not call reset() when the ConfirmDialog is cancelled", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.click(screen.getByTestId("memory-settings-reset-btn"));
    await user.click(await screen.findByTestId("memory-settings-reset-confirm-cancel"));

    expect(systemMemorySettingsApi.reset).not.toHaveBeenCalled();
  });

  // --- #1286: expanded Honcho fields ------------------------------------

  it("renders the effective Honcho fields the backend persists", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      honcho_dialectic_level: "high",
      honcho_peer_name: "reqlo-admin",
      honcho_workspace_id: "ws-honcho-1",
      honcho_app_id: "app-42",
      honcho_session_ttl: 3600,
      honcho_version: "2.5.1",
    });

    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    expect(screen.getByTestId("memory-settings-honcho-dialectic-level")).toHaveValue("high");
    expect(screen.getByTestId("memory-settings-honcho-session-ttl")).toHaveValue(3600);
    expect(screen.getByTestId("memory-settings-honcho-version")).toHaveValue("2.5.1");
    // The no-effect peer/workspace/app fields were removed from the UI: the
    // backend never persisted them (usability review M11).
    expect(screen.queryByTestId("memory-settings-honcho-peer-name")).toBeNull();
  });

  it("offers exactly the five dialectic levels plus an explicit default option", async () => {
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const options = Array.from(
      screen.getByTestId("memory-settings-honcho-dialectic-level").querySelectorAll("option")
    ).map((o) => o.value);
    expect(options).toEqual(["", "minimal", "low", "medium", "high", "max"]);
  });

  it("stages the additional Honcho fields and saves them", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.selectOptions(
      screen.getByTestId("memory-settings-honcho-dialectic-level"),
      "medium"
    );
    fireEvent.change(screen.getByTestId("memory-settings-honcho-session-ttl"), {
      target: { value: "1800" },
    });
    await user.click(screen.getByTestId("memory-settings-save-btn"));

    await waitFor(() => {
      expect(systemMemorySettingsApi.update).toHaveBeenCalledWith({
        honcho_dialectic_level: "medium",
        honcho_session_ttl: 1800,
      });
    });
  });

  it("rejects an unknown dialectic level from the server (renders the default, never the raw value)", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      honcho_dialectic_level: "ultra" as never,
      honcho_dialectic_level_is_override: true,
    });

    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const select = screen.getByTestId("memory-settings-honcho-dialectic-level");
    expect(select).toHaveValue("");
    // The unknown value never leaks into the option list either.
    const options = Array.from(select.querySelectorAll("option")).map((o) => o.value);
    expect(options).not.toContain("ultra");
  });

  it("shows the Honcho version read-only and falls back to a placeholder when unknown", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      honcho_version: null,
    });

    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const version = screen.getByTestId("memory-settings-honcho-version");
    expect(version).toHaveAttribute("readonly");
    expect(version).toHaveValue("");
  });

  it("renders override badges for the additional Honcho fields when overridden", async () => {
    vi.mocked(systemMemorySettingsApi.get).mockResolvedValue({
      ...SETTINGS,
      honcho_dialectic_level_is_override: true,
      honcho_peer_name_is_override: true,
      honcho_workspace_id_is_override: true,
      honcho_app_id_is_override: true,
      honcho_session_ttl_is_override: true,
    });

    render(<MemorySystemSettingsSection />);

    expect(await screen.findByTestId("honcho-dialectic-level-override-badge")).toBeInTheDocument();
    expect(screen.getByTestId("honcho-session-ttl-override-badge")).toBeInTheDocument();
    // peer/workspace/app are no longer rendered (never persisted, M11).
    expect(screen.queryByTestId("honcho-peer-name-override-badge")).toBeNull();
  });

  // --- H-209: a reload must not discard unsaved edits --------------------

  it("keeps unsaved edits when a language switch re-runs the load (H-209)", async () => {
    const user = userEvent.setup();
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    const input = screen.getByTestId("memory-settings-embedding-model-name");
    await user.type(input, "my-model");
    expect(input).toHaveValue("my-model");

    // A language switch changes `t`, a dependency of `reload`, so the load
    // runs again. It must refresh the loaded settings only, never clear the
    // staged form.
    await act(async () => {
      await i18n.changeLanguage("de");
    });

    await waitFor(() => expect(systemMemorySettingsApi.get).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("memory-settings-embedding-model-name")).toHaveValue("my-model");
  });

  it("keeps the load error and the staged edits across a failed language reload (H-209)", async () => {
    const user = userEvent.setup();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    render(<MemorySystemSettingsSection />);

    await screen.findByTestId("memory-system-settings-section");
    await user.type(screen.getByTestId("memory-settings-embedding-model-name"), "my-model");

    vi.mocked(systemMemorySettingsApi.get).mockRejectedValueOnce(new Error("network down"));
    await act(async () => {
      await i18n.changeLanguage("de");
    });

    // The reload's failure is still surfaced (the error is not swallowed by
    // preserving the form).
    expect(await screen.findByTestId("memory-system-settings-error")).toBeInTheDocument();

    // Retrying loads the settings again without discarding what the user typed.
    await user.click(screen.getByTestId("memory-system-settings-retry"));
    expect(await screen.findByTestId("memory-system-settings-section")).toBeInTheDocument();
    expect(screen.getByTestId("memory-settings-embedding-model-name")).toHaveValue("my-model");
    consoleError.mockRestore();
  });
});
