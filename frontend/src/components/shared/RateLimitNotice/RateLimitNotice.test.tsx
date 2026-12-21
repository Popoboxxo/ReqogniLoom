/**
 * Co-located tests for the shell-level rate-limit notice (Issue #2578).
 *
 * What is pinned here, in the order the defect hurt:
 *   - nothing renders until the bus actually reports a throttle (the banner
 *     must not become permanent page furniture);
 *   - one banner per burst, not one per throttled sub-request (24 sibling GETs
 *     answered 429 in the reported sweep);
 *   - "retry" invalidates the real query cache and closes the banner;
 *   - "dismiss" closes it, and a LATER event re-opens it;
 *   - the copy comes from i18n, proven by rendering the same component under
 *     two languages (a hardcoded German string would survive the switch).
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
// Side effect + handle in one import: the module initialises i18next.
import { i18n } from "../../../i18n/index";
import de from "../../../i18n/locales/de.json";
import en from "../../../i18n/locales/en.json";
import { clear, emitRateLimit } from "../../../api/rate-limit-bus";
import { queryClient } from "../../../queries/queryClient";
import { RateLimitNotice } from "./RateLimitNotice";

/**
 * Publish one throttle event, flushed like a real one.
 *
 * The bus is framework-free, so an emit is not a React event: `act` is what
 * turns the resulting `setState` into a committed render the assertions can
 * read (without it React only warns about an unwrapped update and the DOM read
 * races the scheduler).
 */
function report(url: string, retryAfterMs: number | null = null): void {
  act(() => {
    emitRateLimit({ retryAfterMs, url });
  });
}

describe("RateLimitNotice (#2578)", () => {
  beforeEach(async () => {
    clear();
    await i18n.changeLanguage("de");
  });

  afterEach(() => {
    clear();
    vi.restoreAllMocks();
  });

  it("renders nothing until the bus reports a throttle", () => {
    render(<RateLimitNotice />);

    expect(screen.queryByTestId("rate-limit-notice")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("renders an alert with the throttled request's details once an event arrives", () => {
    render(<RateLimitNotice />);

    report("/preferences/effective/", 2_000);

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(de.rateLimit.title);
    expect(alert).toHaveTextContent(de.rateLimit.message);

    const banner = screen.getByTestId("rate-limit-notice");
    expect(banner).toHaveAttribute("data-throttled-url", "/preferences/effective/");
    expect(banner).toHaveAttribute("data-retry-after-ms", "2000");
  });

  it("keeps a single banner for a burst and shows the first event's details", () => {
    render(<RateLimitNotice />);

    // The 24-sub-request sweep from the issue: one event each, one banner.
    for (let i = 0; i < 24; i += 1) {
      report(`/route-${i}/`, 1_000 + i);
    }

    expect(screen.getAllByTestId("rate-limit-notice")).toHaveLength(1);
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    // The first event owns the banner; the later ones must not overwrite it
    // (that is what "no flicker" means here).
    expect(screen.getByTestId("rate-limit-notice")).toHaveAttribute(
      "data-throttled-url",
      "/route-0/"
    );
  });

  it("invalidates the query cache and closes the banner on retry", async () => {
    const user = userEvent.setup();
    // Call-through spy (the repo's established pattern): the assertion is that
    // the retry reaches the shared client's cache, not that a stub was hit.
    // Nothing here has active queries, so no refetch is triggered.
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    render(<RateLimitNotice />);
    report("/link-types/");

    await user.click(screen.getByTestId("rate-limit-retry"));

    expect(invalidate).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("rate-limit-notice")).not.toBeInTheDocument();
  });

  it("closes on dismiss and re-opens on a later event", async () => {
    const user = userEvent.setup();
    render(<RateLimitNotice />);
    report("/banner/");

    await user.click(screen.getByTestId("rate-limit-dismiss"));
    expect(screen.queryByTestId("rate-limit-notice")).not.toBeInTheDocument();

    // A dismissal acknowledges the current condition, not the future: if the
    // API throttles again later, the user must be told again.
    report("/milestones/");
    expect(screen.getByTestId("rate-limit-notice")).toBeInTheDocument();
  });

  it("takes its copy from i18n in both languages (no hardcoded string)", async () => {
    const { unmount } = render(<RateLimitNotice />);
    report("/theme-palettes/");
    expect(screen.getByTestId("rate-limit-retry")).toHaveTextContent(de.rateLimit.retry);
    expect(screen.getByTestId("rate-limit-dismiss")).toHaveTextContent(de.rateLimit.dismiss);
    unmount();

    await i18n.changeLanguage("en");
    render(<RateLimitNotice />);
    report("/theme-palettes/");

    expect(screen.getByRole("alert")).toHaveTextContent(en.rateLimit.title);
    expect(screen.getByTestId("rate-limit-retry")).toHaveTextContent(en.rateLimit.retry);
    expect(screen.getByTestId("rate-limit-dismiss")).toHaveTextContent(en.rateLimit.dismiss);
  });

  it("stops listening on unmount (no state update after teardown)", () => {
    const { unmount } = render(<RateLimitNotice />);
    unmount();

    // Emitting against a torn-down subscriber must be a no-op.
    expect(() => report("/audit/")).not.toThrow();
    expect(screen.queryByTestId("rate-limit-notice")).not.toBeInTheDocument();
  });
});
