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
    </MemoryRouter>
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
      })
    ).toBeInTheDocument();
    expect(screen.getByText(/Dieses Element existiert nicht \(mehr\)\./)).toBeInTheDocument();
  });

  it("M-1058: announces the terminal state and focuses its heading", () => {
    renderComponent();

    const section = screen.getByTestId("artifact-not-found");
    expect(section).toHaveAttribute("role", "alert");
    expect(document.activeElement).toBe(screen.getByRole("heading", { level: 2 }));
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
      </MemoryRouter>
    );

    expect(screen.getByTestId("artifact-not-found-back")).toHaveTextContent("Back to ADRs");
  });

  /*
   * Issue #2299 — a detail route that IS the whole screen has no other
   * heading, so the not-found state must supply the page's single <h1>.
   * Asserting the level (not the text) is the point: the defect was a page
   * with zero headings.
   */
  it("test_2299_artifact_not_found_page_variant_renders_h1", () => {
    const { container } = render(
      <MemoryRouter>
        <ArtifactNotFound backTo="/change-requests" level="h1" />
      </MemoryRouter>
    );

    expect(screen.getByTestId("artifact-not-found-page")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-not-found")).toBeNull();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(
      screen.getByRole("heading", { level: 1, name: "Element nicht gefunden" })
    ).toBeInTheDocument();
    expect(screen.getByTestId("artifact-not-found-back")).toHaveAttribute(
      "href",
      "/change-requests"
    );
  });

  /*
   * Issue #2299 guard: the six pane consumers keep the default variant. Their
   * embedding page owns the <h1>, so a second one would break the outline.
   */
  it("test_2299_pane_variant_keeps_h2", () => {
    const { container } = renderComponent();

    expect(container.querySelectorAll("h1")).toHaveLength(0);
    expect(container.querySelectorAll("h2")).toHaveLength(1);
    expect(
      screen.getByRole("heading", { level: 2, name: "Element nicht gefunden" })
    ).toBeInTheDocument();
  });

  it("lets a page variant override the title and body copy", () => {
    render(
      <MemoryRouter>
        <ArtifactNotFound
          backTo="/reviews"
          level="h1"
          title="Change Request nicht gefunden"
          body="Route-specific copy."
        />
      </MemoryRouter>
    );

    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "Change Request nicht gefunden",
      })
    ).toBeInTheDocument();
    expect(screen.getByText("Route-specific copy.")).toBeInTheDocument();
  });
});
