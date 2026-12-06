/**
 * #2263 regression: a legacy alias redirect must carry the query string and
 * hash to its replacement route.
 *
 * The E2E case that failed navigated to `/workspace-settings?tab=llm`; the
 * alias rendered a bare `<Navigate to="/settings" />`, the `?tab=llm` was
 * dropped, the settings page opened on the default tab and the whole LLM
 * subtree (and therefore `prompt-template-section`) never mounted.
 */

import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { LegacyRedirect } from "./LegacyRedirect";

/** Renders the location the redirect produced. */
function Landed(): JSX.Element {
  const location = useLocation();
  return (
    <div
      data-testid="landed"
      data-pathname={location.pathname}
      data-search={location.search}
      data-hash={location.hash}
    />
  );
}

function renderAt(entry: string, to: string): void {
  render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/old" element={<LegacyRedirect to={to} />} />
        <Route path={to} element={<Landed />} />
      </Routes>
    </MemoryRouter>
  );
}

describe("LegacyRedirect (#2263)", () => {
  it("keeps the query string so ?tab= deep links survive the alias", () => {
    renderAt("/old?tab=llm", "/new");

    expect(screen.getByTestId("landed")).toHaveAttribute("data-pathname", "/new");
    expect(screen.getByTestId("landed")).toHaveAttribute("data-search", "?tab=llm");
  });

  it("keeps additional parameters and the hash", () => {
    renderAt("/old?tab=appearance&focus=1#section", "/new");

    const landed = screen.getByTestId("landed");
    expect(landed).toHaveAttribute("data-search", "?tab=appearance&focus=1");
    expect(landed).toHaveAttribute("data-hash", "#section");
  });

  it("redirects a bare legacy path with no query", () => {
    renderAt("/old", "/new");

    const landed = screen.getByTestId("landed");
    expect(landed).toHaveAttribute("data-pathname", "/new");
    expect(landed).toHaveAttribute("data-search", "");
    expect(landed).toHaveAttribute("data-hash", "");
  });
});
