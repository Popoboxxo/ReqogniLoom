/**
 * ARCH-L1-001 ReactFrontend — framework-free rate-limit event bus (Issue #2578).
 *
 * leaf_id: COMP-RF-001 (the shell notice consumes it, `api/client.ts` emits)
 * req_id:  REQ-L2-RF-011 (Fehleranzeige)
 *
 * Why this exists
 * ---------------
 * A throttled call (HTTP 429) is replayed by `api/client.ts` inside a small,
 * fixed budget (#2169). Once that budget is spent, the call ends as a typed
 * error — and a data fetch that ends as an error on a page which only renders
 * from cached/undefined data leaves the route in its "Laden…" state forever,
 * with no message and no retry. That is exactly what a navigation sweep over
 * 28 routes produced (#2578): 24 sibling GETs answered 429, and every affected
 * page simply never finished.
 *
 * Why a bus and NOT a React context
 * ---------------------------------
 * The emitter is `api/client.ts`, which sits BELOW React: it is imported by the
 * API wrapper modules, by the TanStack fetchers and by tests that never mount a
 * component. There is no hook to call from a module-level `fetch` wrapper, and a
 * context value would have to be threaded through every caller of
 * `apiClient.get()` — a parameter for a concern the caller does not have. A
 * module-level publisher inverts that dependency: the client only says "the
 * throttle budget is spent", and whatever is mounted subscribes. That is also
 * why this file imports nothing: no React, no TanStack, no `client.ts` (which
 * imports this module — the reverse would be a cycle).
 *
 * What it is NOT
 * --------------
 * The bus is deliberately dumb: fan-out only. No timers, no retained state, no
 * debouncing. A burst of throttled sub-requests legitimately produces one event
 * each, and collapsing that burst is the *consumer's* job — the shell notice
 * keeps one banner on screen instead of re-flashing it per request (see
 * `components/shared/RateLimitNotice`). Putting the debounce here would hide the
 * real event count from anyone who needs it (diagnostics, a future "N requests
 * were throttled" counter) and would make this module stateful for no gain.
 */

/**
 * One "the retry budget is exhausted" report.
 *
 * Emitted at most once per logical call (a call plus its 401-refresh replay),
 * and only when the LAST answer was still a 429 — intermediate retries are
 * silent so a call that recovered on its second attempt never warns anyone.
 */
export interface RateLimitEvent {
  /**
   * Wait the server asked for via `Retry-After`, in ms, or `null` when the
   * header was absent/unparseable. Informational today (the banner has no
   * countdown); kept because it is the one fact the client already parsed and a
   * consumer that wants to delay its own retry needs it.
   */
  retryAfterMs: number | null;
  /** Request path that was finally refused (diagnostics, never shown raw). */
  url: string;
}

/** Receives every {@link RateLimitEvent} until it unsubscribes. */
export type RateLimitListener = (event: RateLimitEvent) => void;

/**
 * Registrations. A `Set` rather than an array: a component that (through a bug)
 * subscribes the same function twice must not receive every event twice, and
 * `delete` keeps unsubscribe O(1). The trade-off is that one function is one
 * registration — the returned unsubscriber is idempotent, so a duplicated
 * cleanup cannot remove somebody else's only subscription.
 */
const listeners = new Set<RateLimitListener>();

/**
 * Register a listener and return its unsubscriber.
 *
 * Calling the unsubscriber more than once is safe and does nothing after the
 * first call — React effect cleanups can run more than once in strict mode and
 * must not throw.
 */
export function subscribe(listener: RateLimitListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/**
 * Report an exhausted throttle budget to every current subscriber.
 *
 * Iterates a SNAPSHOT of the registrations: a listener that unsubscribes itself
 * (or a component that unmounts mid-flight) must not make the fan-out skip the
 * next listener. A throwing listener is caught and swallowed — this function
 * runs inside the request path, and a broken notification must never turn a
 * 429 into an unhandled exception for the caller that was awaiting the request.
 */
export function emitRateLimit(event: RateLimitEvent): void {
  for (const listener of [...listeners]) {
    try {
      listener(event);
    } catch {
      // A notification failure is not a request failure. Nothing to report:
      // there is no second channel to report it on.
    }
  }
}

/**
 * Drop every registration.
 *
 * For test isolation (each spec starts from a clean bus) and for a deliberate
 * teardown. Production code has no reason to call this: components unsubscribe
 * through the function {@link subscribe} returns.
 */
export function clear(): void {
  listeners.clear();
}
