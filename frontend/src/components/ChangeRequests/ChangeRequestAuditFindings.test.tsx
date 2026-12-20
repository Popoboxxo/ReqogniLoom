/**
 * ChangeRequestAuditFindings (M-443) — the audit severity is a machine enum
 * (`blocker`/`warning`) and must reach the reader translated. The raw value is
 * only the fallback for a severity the catalogue does not know.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string): string =>
      (
        ({
          "audit.severity.blocker": "Blocker (de)",
          "audit.severity.warning": "Warnung (de)",
        }) as Record<string, string>
      )[key] ?? key,
  }),
}));

import type { ImpactAuditFinding } from "../../api/change-requests";
import { ChangeRequestAuditFindings } from "./ChangeRequestAuditFindings";

function makeFinding(over: Partial<ImpactAuditFinding> = {}): ImpactAuditFinding {
  return {
    rule_id: "TRACE-P1",
    severity: "blocker",
    message: "Requirement without a verifying test",
    artifact_ids: [],
    ...over,
  };
}

describe("ChangeRequestAuditFindings", () => {
  it("renders the severity through the translation catalogue", () => {
    render(<ChangeRequestAuditFindings findings={[makeFinding()]} />);
    expect(screen.getByText("Blocker (de)")).toBeInTheDocument();
    expect(screen.queryByText("blocker")).toBeNull();
  });

  it("falls back to the raw severity for an unknown enum value", () => {
    render(<ChangeRequestAuditFindings findings={[makeFinding({ severity: "info" })]} />);
    expect(screen.getByText("info")).toBeInTheDocument();
  });

  it("renders nothing for an empty finding list", () => {
    const { container } = render(<ChangeRequestAuditFindings findings={[]} />);
    expect(container).toBeEmptyDOMElement();
  });
});
