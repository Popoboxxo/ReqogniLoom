/**
 * ARCH-L1-001 ReactFrontend — <InlineAlert> unit test (code-health plan P3).
 *
 * Pins the one contract the Memory feature depends on: the tone alone decides
 * the ARIA role (so a site cannot drift from its semantics), the test id is
 * passed through untouched, and the retry row only exists when a handler is
 * given — with the host classes reaching exactly the elements they used to.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { InlineAlert } from "./InlineAlert";

describe("InlineAlert", () => {
  it("renders an error as role=alert with the host class and test id", () => {
    render(
      <InlineAlert tone="error" testId="memory-load-error" className="errorClass">
        boom
      </InlineAlert>
    );

    const alert = screen.getByTestId("memory-load-error");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveClass("errorClass");
    expect(alert).toHaveTextContent("boom");
    expect(alert.tagName).toBe("P");
  });

  it("renders loading and degraded as role=status", () => {
    const { rerender } = render(
      <InlineAlert tone="loading" testId="memory-loading" className="loadingClass">
        Loading...
      </InlineAlert>
    );
    expect(screen.getByTestId("memory-loading")).toHaveAttribute("role", "status");

    rerender(
      <InlineAlert tone="degraded" testId="memory-degraded-banner" className="degradedClass">
        degraded
      </InlineAlert>
    );
    expect(screen.getByTestId("memory-degraded-banner")).toHaveAttribute("role", "status");
    expect(screen.getByTestId("memory-degraded-banner")).toHaveClass("degradedClass");
  });

  it("renders an empty notice without any role attribute", () => {
    render(
      <InlineAlert tone="empty" testId="memory-empty" className="emptyClass">
        Nothing here yet.
      </InlineAlert>
    );

    const empty = screen.getByTestId("memory-empty");
    expect(empty).not.toHaveAttribute("role");
    expect(empty).toHaveClass("emptyClass");
  });

  it("renders no wrapper and no button without onRetry", () => {
    const { container } = render(
      <InlineAlert tone="error" testId="artifact-memory-error" className="errorClass">
        boom
      </InlineAlert>
    );

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    // The paragraph is the only rendered node: no host wrapper div around it.
    // RTL always mounts into its own container <div>, so the check is on the
    // container's children, not on the paragraph's `parentElement`.
    expect(container.children).toHaveLength(1);
    expect(container.firstElementChild).toBe(
      screen.getByTestId("artifact-memory-error")
    );
  });

  it("renders the retry row with the host wrapper and button classes", async () => {
    const onRetry = vi.fn();
    const user = userEvent.setup();
    render(
      <InlineAlert
        tone="error"
        testId="memory-digest-error"
        className="errorClass"
        containerClassName="errorBlockClass"
        onRetry={onRetry}
        retryLabel="Erneut versuchen"
        retryTestId="memory-digest-retry"
      >
        digest boom
      </InlineAlert>
    );

    expect(screen.getByTestId("memory-digest-error").parentElement).toHaveClass(
      "errorBlockClass"
    );

    const retry = screen.getByTestId("memory-digest-retry");
    expect(retry).toHaveTextContent("Erneut versuchen");
    expect(retry).toHaveClass("btn-secondary");

    await user.click(retry);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("lets a call site override the retry button class", () => {
    render(
      <InlineAlert
        tone="error"
        testId="some-error"
        onRetry={() => undefined}
        retryTestId="some-retry"
        retryClassName="hostRetryClass"
        retryLabel="retry"
      >
        boom
      </InlineAlert>
    );

    expect(screen.getByTestId("some-retry")).toHaveClass("hostRetryClass");
  });
});
