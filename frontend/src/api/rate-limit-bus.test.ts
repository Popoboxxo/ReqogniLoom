/**
 * Co-located tests for the framework-free rate-limit bus (Issue #2578).
 *
 * The bus is the seam between `api/client.ts` (below React) and the shell-level
 * notice (inside React), so its contract is small and absolute: an event reaches
 * every current subscriber exactly once, a listener that throws cannot break the
 * request path or the other listeners, and an unsubscribed listener is never
 * called again (no leak).
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { clear, emitRateLimit, subscribe, type RateLimitEvent } from "./rate-limit-bus";

function event(overrides: Partial<RateLimitEvent> = {}): RateLimitEvent {
  return { retryAfterMs: 1_000, url: "/preference-values/effective/", ...overrides };
}

describe("rate-limit bus (#2578)", () => {
  beforeEach(() => {
    clear();
  });

  it("delivers an emitted event to a subscriber", () => {
    const listener = vi.fn();
    subscribe(listener);

    emitRateLimit(event());

    expect(listener).toHaveBeenCalledTimes(1);
    expect(listener).toHaveBeenCalledWith(event());
  });

  it("delivers to every subscriber", () => {
    const first = vi.fn();
    const second = vi.fn();
    const third = vi.fn();
    subscribe(first);
    subscribe(second);
    subscribe(third);

    emitRateLimit(event({ retryAfterMs: null, url: "/milestones/" }));

    for (const listener of [first, second, third]) {
      expect(listener).toHaveBeenCalledTimes(1);
      expect(listener).toHaveBeenCalledWith({ retryAfterMs: null, url: "/milestones/" });
    }
  });

  it("stops delivering after unsubscribe (no leak)", () => {
    const listener = vi.fn();
    const unsubscribe = subscribe(listener);

    emitRateLimit(event());
    unsubscribe();
    emitRateLimit(event());

    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("tolerates a duplicated unsubscribe", () => {
    const listener = vi.fn();
    const unsubscribe = subscribe(listener);
    const other = vi.fn();
    subscribe(other);

    unsubscribe();
    unsubscribe();

    emitRateLimit(event());

    expect(listener).not.toHaveBeenCalled();
    expect(other).toHaveBeenCalledTimes(1);
  });

  it("keeps calling the other listeners when one throws", () => {
    const throwing = vi.fn(() => {
      throw new Error("notice exploded");
    });
    const healthy = vi.fn();
    subscribe(throwing);
    subscribe(healthy);

    // Must not propagate: this call happens inside the request path.
    expect(() => emitRateLimit(event())).not.toThrow();

    expect(throwing).toHaveBeenCalledTimes(1);
    expect(healthy).toHaveBeenCalledTimes(1);
  });

  it("keeps the fan-out intact when a listener unsubscribes mid-emit", () => {
    // The fan-out iterates a snapshot, so a listener that removes itself (a
    // component unmounting in reaction to the event) cannot make the emitter
    // skip the listeners behind it.
    const later = vi.fn();
    let unsubscribeSelf: () => void = () => undefined;
    unsubscribeSelf = subscribe(() => {
      unsubscribeSelf();
    });
    subscribe(later);

    emitRateLimit(event());
    emitRateLimit(event());

    // Called twice: the snapshot was taken before the self-unsubscribe landed.
    expect(later).toHaveBeenCalledTimes(2);
  });

  it("emits nothing when no subscriber is registered", () => {
    // A module-level publisher that throws on an empty registry would turn every
    // exhausted 429 into an unhandled error in the request path.
    expect(() => emitRateLimit(event())).not.toThrow();
  });

  it("clear() drops every registration", () => {
    const first = vi.fn();
    const second = vi.fn();
    subscribe(first);
    subscribe(second);

    clear();
    emitRateLimit(event());

    expect(first).not.toHaveBeenCalled();
    expect(second).not.toHaveBeenCalled();
  });
});
