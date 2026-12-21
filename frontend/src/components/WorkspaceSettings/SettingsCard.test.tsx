/**
 * ARCH-L1-001 ReactFrontend — <SettingsCard> unit test (code-health plan P4).
 *
 * Pins the DOM the eight WorkspaceSettings blocks must keep: a `<section>`
 * carrying the page card class, an `<h2>` heading carrying the page heading
 * class (issue #2583 — the card is the route's top level, so an `<h3>` skipped
 * a level under the page's only `<h1>`), an `id` only where the caller passes
 * one, and the children unchanged.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SettingsCard } from "./SettingsCard";
import styles from "./WorkspaceSettings.module.css";

describe("SettingsCard", () => {
  it("renders a section card with an h2 heading and the children", () => {
    render(
      <SettingsCard title="Workspace Name">
        <div data-testid="card-body" />
      </SettingsCard>
    );

    const heading = screen.getByRole("heading", { level: 2, name: "Workspace Name" });
    const section = heading.closest("section");
    expect(section).not.toBeNull();
    expect(section).toHaveClass(styles.card);
    expect(heading).toHaveClass(styles.heading);
    expect(screen.getByTestId("card-body")).toBeInTheDocument();
  });

  it("renders the heading id only when the caller passes one", () => {
    const { rerender } = render(
      <SettingsCard title="Plain">
        <span />
      </SettingsCard>
    );
    expect(screen.getByRole("heading", { level: 2 })).not.toHaveAttribute("id");

    rerender(
      <SettingsCard title="Named" headingId="workspace-name-heading">
        <span />
      </SettingsCard>
    );
    expect(screen.getByRole("heading", { level: 2 })).toHaveAttribute(
      "id",
      "workspace-name-heading"
    );
  });

  it("accepts a translated (non-string) heading node", () => {
    render(
      <SettingsCard title={<span data-testid="translated-title">Titel</span>}>
        <p>body</p>
      </SettingsCard>
    );

    expect(screen.getByTestId("translated-title")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("Titel");
  });
});
