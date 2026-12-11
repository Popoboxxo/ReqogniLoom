/**
 * #2331 — CoverageStatusBadge unit test.
 *
 * The issue's whole point: a bare ratio (0.0 %) reads as "done". The badge must
 * therefore carry the verdict as *text*; colour is only a reinforcement, so
 * these tests assert the rendered label, never a class name.
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { CoverageStatusBadge } from "../components/TraceabilityView/CoverageStatusBadge";
import type { CoverageStatusLight } from "../api/requirements";

vi.mock("react-i18next", () => {
  const labels: Record<string, string> = {
    "traceability.coverageStatusOk": "Target met",
    "traceability.coverageStatusWarn": "Partially covered",
    "traceability.coverageStatusCritical": "Well below target",
  };
  return { useTranslation: () => ({ t: (key: string) => labels[key] ?? key }) };
});

describe("CoverageStatusBadge (#2331)", () => {
  const cases: Array<[CoverageStatusLight, string]> = [
    ["ok", "Target met"],
    ["warn", "Partially covered"],
    ["critical", "Well below target"],
  ];

  it.each(cases)("renders the %s verdict as text, not colour only", (status, label) => {
    render(<CoverageStatusBadge status={status} />);

    const badge = screen.getByTestId("traceability-coverage-status");
    expect(badge).toHaveTextContent(label);
    expect(badge).toHaveAttribute("data-status", status);
  });
});
