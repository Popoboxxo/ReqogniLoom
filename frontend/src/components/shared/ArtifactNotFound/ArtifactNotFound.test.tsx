/**
 * <ArtifactNotFound> (G5.2) — the terminal state for a detail route whose id
 * answered HTTP 404.
 *
 * Pins the contract the Requirement detail pane relies on: the root
 * `data-testid`, a real heading + body (so it is not an unlabelled box for a
 * screen reader), and a single back link with the list route and translated
 * label.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => resolveLocaleKey(key) ?? key,
    i18n: { language: "de" },
  }),
}));

import { ArtifactNotFound } from "./ArtifactNotFound";
import { resolveLocaleKey } from "../../../test/i18n-test-helpers";

function renderComponent(): ReturnType<typeof render> {
  return render(
    <MemoryRouter>
      <ArtifactNotFound backTo="/requirements" />
    </MemoryRouter>,
  );
}

describe("<ArtifactNotFound> (G5.2)", () => {
  it("names the state with a heading and body", () => {
    renderComponent();

    expect(screen.getByTestId("artifact-not-found")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "Element nicht gefunden",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Dieses Element existiert nicht \(mehr\)\./),
    ).toBeInTheDocument();
  });

  it("links back to the list route", () => {
    renderComponent();

    const back = screen.getByTestId("artifact-not-found-back");
    expect(back).toHaveAttribute("href", "/requirements");
    expect(back).toHaveTextContent("Zurück zur Liste");
  });

  it("uses an explicit back label when one is supplied", () => {
    render(
      <MemoryRouter>
        <ArtifactNotFound backTo="/adrs" backLabel="Back to ADRs" />
      </MemoryRouter>,
    );

    expect(screen.getByTestId("artifact-not-found-back")).toHaveTextContent(
      "Back to ADRs",
    );
  });
});
