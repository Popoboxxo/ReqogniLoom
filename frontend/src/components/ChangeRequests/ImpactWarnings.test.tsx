/**
 * Plan S6.5 — ImpactWarnings.
 *
 * The warning list is a closed enum from the server (spec §4.7), so the two
 * ways it can go wrong are: a code renders as its raw snake_case identifier
 * (untranslated), or a code the UI does not know is dropped silently. Both are
 * pinned here, including the two role-dependent codes (`audit_section_hidden`,
 * `item_hidden`) that only appear when a section or rows were withheld.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown): string => {
      if (opts && typeof opts === "object") {
        const o = opts as Record<string, unknown>;
        if (typeof o.code === "string") return `${key}:${o.code}`;
      }
      return key;
    },
    i18n: { language: "de" },
  }),
}));

import { ImpactWarnings, KNOWN_WARNING_CODES } from "./ImpactWarnings";

describe("ImpactWarnings", () => {
  it("renders nothing when there is nothing to say", () => {
    const { container } = render(<ImpactWarnings warnings={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("translates the role-dependent codes instead of echoing them", () => {
    render(
      <ImpactWarnings
        warnings={[
          { code: "audit_section_hidden" },
          { code: "item_hidden", detail: "2 item(s) hidden" },
        ]}
      />,
    );

    const audit = screen.getByTestId("cr-impact-warning-audit_section_hidden");
    // Equality, not "contains": a raw echo of the enum value would render
    // "audit_section_hidden" alone, so only the translated key proves the map.
    expect(audit.textContent).toBe("changeRequests.warnings.audit_section_hidden");

    const hidden = screen.getByTestId("cr-impact-warning-item_hidden");
    expect(hidden).toHaveTextContent("changeRequests.warnings.item_hidden");
    expect(hidden).toHaveTextContent("2 item(s) hidden");
  });

  it("keeps an unknown code visible instead of dropping it", () => {
    render(<ImpactWarnings warnings={[{ code: "future_code" as never }]} />);
    expect(screen.getByTestId("cr-impact-warning-future_code")).toHaveTextContent(
      "changeRequests.warnings.unknown:future_code",
    );
  });

  it("has a translated entry for every documented code", () => {
    // Drift guard: the enum list lives in the component; locales.test.ts asserts
    // the same names against both JSON files. A code added to one and not the
    // other goes red in exactly one of the two places.
    expect(KNOWN_WARNING_CODES).toHaveLength(11);
    render(
      <ImpactWarnings
        warnings={KNOWN_WARNING_CODES.map((code) => ({ code }))}
      />,
    );
    for (const code of KNOWN_WARNING_CODES) {
      expect(screen.getByTestId(`cr-impact-warning-${code}`)).toHaveTextContent(
        `changeRequests.warnings.${code}`,
      );
    }
  });
});
