import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";

import { ActorDisplay, actorDisplayText } from "./ActorDisplay";

describe("ActorDisplay", () => {
  it("renders a single user name via namesById", () => {
    const names = new Map([["u-1", "Alice Admin"]]);
    render(<ActorDisplay value={{ kind: "user", id: "u-1" }} namesById={names} testId="actor" />);
    expect(screen.getByTestId("actor")).toHaveTextContent("Alice Admin");
  });

  it("M-406: renders all actors of a multiple value instead of the fallback", () => {
    const names = new Map([["u-1", "Alice Admin"]]);
    const value = {
      multiple: true as const,
      items: [
        { kind: "user" as const, id: "u-1" },
        { kind: "external" as const, name: "TÜV" },
      ],
    };
    expect(actorDisplayText(value, names)).toBe("Alice Admin, TÜV");
    render(<ActorDisplay value={value} namesById={names} testId="actor" />);
    expect(screen.getByTestId("actor")).toHaveTextContent("Alice Admin, TÜV");
  });

  it("falls back for an empty or malformed multiple value", () => {
    render(<ActorDisplay value={{ multiple: true, items: [] }} testId="actor" />);
    expect(screen.getByTestId("actor")).toHaveTextContent("—");
  });
});
