import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { memoryApi } from "../../api/memory";
import { MemoryDerivationHealthSection } from "./MemoryDerivationHealthSection";

vi.mock("../../api/memory", () => ({
  memoryApi: { getDerivationHealth: vi.fn() },
}));
vi.mock("react-i18next", () => {
  const t = (key: string, fallback?: string): string => {
    if (key === "systemSettings.memoryHealth.queueUnsupported") return "Nicht unterstützt";
    return fallback ?? key;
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
  },
};

describe("MemoryDerivationHealthSection (#2735)", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders consolidation counters and explicit unsupported queue state", async () => {
    vi.mocked(memoryApi.getDerivationHealth).mockResolvedValue(HEALTH);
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
    });
    const { rerender } = render(<MemoryDerivationHealthSection />);
    expect(await screen.findByTestId("memory-derivation-health-degraded")).toBeInTheDocument();

    vi.mocked(memoryApi.getDerivationHealth).mockRejectedValue(new Error("boom"));
    rerender(<MemoryDerivationHealthSection key="err" />);
    expect(await screen.findByTestId("memory-derivation-health-error")).toBeInTheDocument();
  });
});
