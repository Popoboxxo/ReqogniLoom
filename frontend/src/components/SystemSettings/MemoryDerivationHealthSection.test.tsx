import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { memoryApi } from "../../api/memory";
import { artifactVectorSettingsApi } from "../../api/system-artifact-vector-settings";
import { MemoryDerivationHealthSection } from "./MemoryDerivationHealthSection";

vi.mock("../../api/memory", () => ({
  memoryApi: { getDerivationHealth: vi.fn(), retryDerivation: vi.fn() },
}));
vi.mock("../../api/system-artifact-vector-settings", () => ({
  artifactVectorSettingsApi: { reconcile: vi.fn() },
}));
vi.mock("react-i18next", () => {
  const t = (key: string, fallback?: unknown): string => {
    if (key === "systemSettings.memoryHealth.queueUnsupported") return "Nicht unterstützt";
    if (typeof fallback === "string") return fallback;
    return key;
  };
  return { useTranslation: () => ({ t }) };
});

const HEALTH = {
  backend: "honcho",
  ok: true,
  degraded: false,
  detail: "",
  derivation_status: "unknown",
  consolidation: {
    by_source: { RequirementCreated: 3 },
    total: 3,
    last_consolidation_at: "2027-01-02T10:00:00Z",
  },
  queue: {
    supported: false,
    status: "unsupported",
    last_error: null,
    last_error_at: null,
    last_success_at: null,
    pending: null,
    in_progress: null,
    total: null,
    completed: null,
    errored: null,
    error_rate: null,
  },
  artifact_index: {
    backend: "pgvector",
    supported: false,
    applicable: false,
    complete: null,
    partial_reason: "external_index_not_required",
    reasons: ["external_index_not_required"],
  },
  retry: {
    derivation: { supported: false, reason: "backend has no consolidation capability" },
    artifact_index: {
      supported: false,
      reason: "external_index_not_required",
      backend: "pgvector",
    },
  },
};

describe("MemoryDerivationHealthSection (#2735/#2751)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders consolidation counters and explicit unsupported queue state", async () => {
    vi.mocked(memoryApi.getDerivationHealth).mockResolvedValue(HEALTH as never);
    render(<MemoryDerivationHealthSection />);

    expect(await screen.findByTestId("memory-derivation-health-backend")).toHaveTextContent(
      "honcho"
    );
    expect(screen.getByTestId("memory-derivation-health-total")).toHaveTextContent("3");
    expect(screen.getByTestId("memory-derivation-health-queue-status")).toHaveTextContent(
      /Nicht unterstützt/
    );
  });

  it("shows the degraded status and error state", async () => {
    vi.mocked(memoryApi.getDerivationHealth).mockResolvedValue({
      ...HEALTH,
      degraded: true,
    } as never);
    const { rerender } = render(<MemoryDerivationHealthSection />);
    expect(await screen.findByTestId("memory-derivation-health-degraded")).toBeInTheDocument();

    vi.mocked(memoryApi.getDerivationHealth).mockRejectedValue(new Error("boom"));
    rerender(<MemoryDerivationHealthSection key="err" />);
    expect(await screen.findByTestId("memory-derivation-health-error")).toBeInTheDocument();
  });

  it("shows partial index completeness and disabled unsupported retry actions", async () => {
    vi.mocked(memoryApi.getDerivationHealth).mockResolvedValue({
      ...HEALTH,
      queue: {
        ...HEALTH.queue,
        supported: true,
        status: "degraded",
        pending: 2,
        in_progress: 1,
        completed: 8,
        errored: 1,
        error_rate: 0.1,
        last_error: "Timeout",
        last_error_at: "2027-01-02T11:00:00Z",
      },
      artifact_index: {
        backend: "qdrant",
        supported: true,
        applicable: true,
        complete: false,
        indexed_count: 64,
        total_count: 296,
        missing_count: 232,
        drift_count: 0,
        sparse_ready: false,
        last_reconcile_at: "2027-01-01T00:00:00Z",
        partial_reason: "index_incomplete",
        reasons: ["index_incomplete", "sparse_vector_missing"],
      },
      retry: {
        derivation: { supported: false, reason: "backend has no consolidation capability" },
        artifact_index: { supported: true, reason: null, backend: "qdrant" },
      },
    } as never);

    render(<MemoryDerivationHealthSection />);

    expect(await screen.findByTestId("memory-index-status")).toHaveTextContent("incomplete");
    expect(screen.getByTestId("memory-index-completeness")).toHaveTextContent("64/296");
    expect(screen.getByTestId("memory-index-missing")).toHaveTextContent("232");
    expect(screen.getByTestId("memory-index-reason")).toHaveTextContent("index_incomplete");
    expect(screen.getByTestId("memory-derivation-health-queue-totals")).toHaveTextContent(
      "pending"
    );
    expect(screen.getByTestId("memory-derivation-health-last-error")).toHaveTextContent("Timeout");

    const derivationRetry = screen.getByTestId("memory-derivation-retry") as HTMLButtonElement;
    expect(derivationRetry).toBeDisabled();
    expect(screen.getByTestId("memory-derivation-retry-reason")).toBeInTheDocument();

    const indexRetry = screen.getByTestId("memory-index-reconcile") as HTMLButtonElement;
    expect(indexRetry).not.toBeDisabled();
  });

  it("calls retry APIs and shows success/error states", async () => {
    vi.mocked(memoryApi.getDerivationHealth).mockResolvedValue({
      ...HEALTH,
      queue: { ...HEALTH.queue, supported: true, status: "ok" },
      artifact_index: {
        backend: "qdrant",
        supported: true,
        applicable: true,
        complete: false,
        indexed_count: 1,
        total_count: 2,
        missing_count: 1,
        drift_count: 0,
        sparse_ready: true,
        partial_reason: "index_incomplete",
        reasons: ["index_incomplete"],
      },
      retry: {
        derivation: { supported: true, reason: null },
        artifact_index: { supported: true, reason: null, backend: "qdrant" },
      },
    } as never);
    vi.mocked(memoryApi.retryDerivation).mockResolvedValue({
      accepted: true,
      status: "scheduled",
      backend: "honcho",
    } as never);
    vi.mocked(artifactVectorSettingsApi.reconcile).mockResolvedValue({
      accepted: true,
      status: "queued",
      task_id: "t1",
    } as never);

    const user = userEvent.setup();
    render(<MemoryDerivationHealthSection />);

    const derivationRetry = await screen.findByTestId("memory-derivation-retry");
    await user.click(derivationRetry);
    await waitFor(() => expect(memoryApi.retryDerivation).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId("memory-derivation-retry-result")).toBeInTheDocument();

    vi.mocked(artifactVectorSettingsApi.reconcile).mockRejectedValueOnce(new Error("nope"));
    const indexRetry = screen.getByTestId("memory-index-reconcile");
    await user.click(indexRetry);
    await waitFor(() => expect(artifactVectorSettingsApi.reconcile).toHaveBeenCalled());
    expect(await screen.findByTestId("memory-derivation-health-action-error")).toBeInTheDocument();
  });
});
