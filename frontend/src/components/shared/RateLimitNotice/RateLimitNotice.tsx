/**
 * ARCH-L1-001 ReactFrontend — RateLimitNotice (Issue #2578).
 *
 * leaf_id: COMP-RF-001 (NavigationShell chrome)
 * req_id:  REQ-L2-RF-011 (Fehleranzeige)
 *
 * The shell-level answer to "the API throttled us": a dismissible banner that
 * says what happened and offers a retry.
 *
 * Why the shell and not the routes
 * --------------------------------
 * A route that never settles cannot render its own error: it is stuck in its
 * loading branch, which is the whole defect reported in #2578. The one surface
 * that is mounted no matter which route is stuck is the authenticated shell, so
 * the notice lives there (mounted in `NavigationShell`'s `AppShell`, on every
 * route). Per-route loading-state rework is deliberately NOT part of this fix —
 * it is a separate, much larger change.
 *
 * Why it reads the shared `queryClient` singleton instead of `useQueryClient()`
 * ---------------------------------------------------------------------------
 * `App.tsx` hands exactly that instance to `QueryClientProvider`, so a retry
 * invalidates the cache the app is really rendering from. The hook would be the
 * idiomatic choice, but it requires a provider: the shell is also rendered by
 * unit tests that mount `NavigationShell` without one
 * (`test/NavigationShell.boundary.test.tsx`), and a notice that throws
 * "No QueryClient set" would blank the app for a condition that has nothing to
 * do with the query client. The singleton is the same object either way, so
 * nothing is lost by importing it.
 */

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { subscribe, type RateLimitEvent } from "../../../api/rate-limit-bus";
import { queryClient } from "../../../queries/queryClient";
import styles from "./RateLimitNotice.module.css";

export function RateLimitNotice(): JSX.Element | null {
  const { t } = useTranslation();
  const [notice, setNotice] = useState<RateLimitEvent | null>(null);

  useEffect(() => {
    // Debounce by state identity, not by a timer. A navigation sweep that trips
    // the ceiling emits one event per throttled sub-request; a caller that has
    // already been told does not need to be told again, so an event that
    // arrives while the banner is up returns the CURRENT state unchanged and
    // React bails out of the re-render (`Object.is` on the same reference). The
    // banner therefore neither stacks nor re-flashes mid-sweep, while a
    // dismissal followed by a genuinely new event shows it again — that second
    // case is a new fact, not a repeat.
    return subscribe((event) => {
      setNotice((current) => current ?? event);
    });
  }, []);

  if (notice === null) return null;

  const dismiss = (): void => {
    setNotice(null);
  };

  const retry = (): void => {
    // Refetch everything active. This is the only retry that does not need to
    // know WHICH query was refused: the requests that died were sibling reads
    // on whatever route is mounted (banner, link types, preferences, …), and
    // the shell does not own that list. Closing the banner afterwards keeps the
    // notice honest — if the retry is throttled again, a new event re-shows it.
    void queryClient.invalidateQueries();
    setNotice(null);
  };

  // Diagnostics, not user-facing: `data-throttled-url` / `data-retry-after-ms`
  // publish which path was refused and how long the server asked us to wait, so
  // an E2E spec or a bug report can read the real numbers instead of inferring
  // them from the message text.
  return (
    <div
      className={styles.notice}
      data-testid="rate-limit-notice"
      data-throttled-url={notice.url}
      data-retry-after-ms={notice.retryAfterMs ?? undefined}
    >
      {/* `role="alert"` sits on the TEXT, not on the whole banner: an alert is
          announced assertively and in full, so the two action buttons must not
          be part of it (their labels would be read out as message content).
          No `aria-live` on top — `role="alert"` already implies assertive. */}
      <div className={styles.body} role="alert">
        <p className={styles.title}>{t("rateLimit.title")}</p>
        <p className={styles.message}>{t("rateLimit.message")}</p>
      </div>
      <div className={styles.actions}>
        <button
          type="button"
          className="btn-primary"
          data-testid="rate-limit-retry"
          onClick={retry}
        >
          {t("rateLimit.retry")}
        </button>
        {/* A real <button>: reachable with Tab and activatable with Enter/Space,
            without the banner ever stealing focus or installing a key handler. */}
        <button
          type="button"
          className="btn-ghost"
          data-testid="rate-limit-dismiss"
          onClick={dismiss}
        >
          {t("rateLimit.dismiss")}
        </button>
      </div>
    </div>
  );
}
