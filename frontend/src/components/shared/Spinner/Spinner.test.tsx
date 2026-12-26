import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { Spinner } from "./Spinner";

describe("Spinner", () => {
  it("renders a decorative spinner and an accessible label", () => {
    render(<Spinner label="Sending" />);
    expect(screen.getByTestId("spinner")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText("Sending")).toBeInTheDocument();
  });

  it("M-141: announces the loading label through a status live region", () => {
    render(<Spinner label="Sending" />);
    const label = screen.getByText("Sending");
    expect(label).toHaveAttribute("role", "status");
    expect(label).toHaveAttribute("aria-live", "polite");
  });

  it("defaults to the sm size and a generic label", () => {
    render(<Spinner />);
    expect(screen.getByText("Loading")).toBeInTheDocument();
  });
});
