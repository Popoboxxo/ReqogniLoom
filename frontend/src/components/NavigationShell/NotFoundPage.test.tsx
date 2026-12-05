import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { NotFoundPage } from "./NotFoundPage";
import { i18n } from "../../i18n/index";

describe("NotFoundPage", () => {
  it("names the unknown path and offers a way back", () => {
    render(
      <MemoryRouter initialEntries={["/does-not-exist"]}>
        <NotFoundPage />
      </MemoryRouter>
    );

    expect(screen.getByTestId("not-found-page")).toBeInTheDocument();
    expect(screen.getByText("/does-not-exist")).toBeInTheDocument();
    expect(screen.getByTestId("not-found-home")).toHaveAttribute("href", "/");
  });

  it("labels the way back neutrally (no '/dashboard' CTA, #2220)", async () => {
    // The CTA points at "/", the home route — not at a "/dashboard" page.
    // "Zum Dashboard" mislabelled that target; "Zur Startseite" names it.
    await i18n.changeLanguage("de");
    render(
      <MemoryRouter initialEntries={["/dashboard"]}>
        <NotFoundPage />
      </MemoryRouter>
    );

    const home = screen.getByTestId("not-found-home");
    expect(home).toHaveTextContent("Zur Startseite");
    expect(home).not.toHaveTextContent("Dashboard");
  });
});
