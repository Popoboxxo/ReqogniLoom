/**
 * ARCH-L1-001 ReactFrontend — AuthGate HOC.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L3-RF001-001 (Authentifizierungs-Gate),
 *          REQ-L2-RF-010 (Bearer-Token auth, 401 → redirect)
 *
 * Wraps protected routes. Redirects to /login when not authenticated.
 *
 * Issue #2345: the session restore is no longer an undifferentiated wait.
 * `restore.phase` distinguishes a slow probe (5 s: hint + actions while it
 * keeps running) from a failed one (8 s deadline, 5xx or transport error:
 * explicit error state with retry and a deliberate "go to login" instead of a
 * silent redirect). A 401 is NOT a failure and keeps the normal redirect.
 */

import { type ReactNode } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../context/AuthContext";
import styles from "./AppShell.module.css";

interface AuthGateProps {
  children: ReactNode;
}

export function AuthGate({ children }: AuthGateProps): JSX.Element {
  const { isAuthenticated, status, restore } = useAuth();
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();

  const goToLogin = (): void => {
    navigate("/login", { state: { from: location }, replace: true });
  };

  // Deliberately explicit: `server` names the 5xx answer, `rate_limited` the
  // 429 answer (issue #2597: the session stays valid, only the probe was
  // throttled), everything else is the transport/deadline copy. The failed
  // phase is only entered with a non-null failure today, so the `null`
  // fallback is defensive — and when in doubt the network copy is the safe
  // default, because it names the retryable cause instead of blaming the
  // server.
  const restoreFailureMessage =
    restore.failure === "server"
      ? t("sessionRestore.serverError")
      : restore.failure === "rate_limited"
        ? t("sessionRestore.rateLimitedError")
        : t("sessionRestore.networkError");

  // The two restore actions. They are siblings of the message region (never
  // inside it) so assistive tech announces the message, not the buttons.
  const restoreButtons = (
    <>
      <button
        type="button"
        className="btn-primary"
        data-testid="auth-restore-retry"
        onClick={restore.retry}
      >
        {t("sessionRestore.retry")}
      </button>
      <button
        type="button"
        className="btn-secondary"
        data-testid="auth-restore-login"
        onClick={goToLogin}
      >
        {t("sessionRestore.toLogin")}
      </button>
    </>
  );

  if (restore.phase === "failed") {
    // Issue #2345: a deadline/5xx/transport failure is NOT "not logged in".
    // Without this branch it silently redirected to /login, hiding an outage
    // behind a login form. Still a `main` landmark: the shell does not exist.
    return (
      <main role="main" className={styles.restoring} data-testid="auth-restore-failed-main">
        <div role="alert" data-testid="auth-restore-failed" className={styles.restoreMessage}>
          {restoreFailureMessage}
        </div>
        <div className={styles.restoreActions}>{restoreButtons}</div>
      </main>
    );
  }

  if (status === "restoring") {
    // Session restore (GET /auth/me/) is in flight — never flash the login page
    // for an already-authenticated user (REQ-052).
    //
    // Issue #2164: this is the application's first paint, so it must not be a
    // blank page. It carries the same contract the rest of the app uses — a
    // `main` landmark (every state answers `main[role="main"]`) plus a live
    // status region with a translated message, mirroring the route-level
    // Suspense fallback in NavigationShell. Before this, assistive tech
    // announced nothing and a stalled restore left an empty document.
    //
    // Issue #2345: after RESTORE_SLOW_HINT_MS the message says the connection
    // is not answering and offers the same escape actions; `aria-busy` flips
    // to false because the UI now asks for input instead of only waiting.
    const isSlow = restore.phase === "slow";
    return (
      <main role="main" className={styles.restoring} data-testid="auth-restoring-main">
        <div
          role="status"
          aria-live="polite"
          aria-busy={isSlow ? "false" : "true"}
          data-testid="auth-restoring"
        >
          {isSlow ? t("sessionRestore.slowHint") : t("restoringSession")}
        </div>
        {isSlow && (
          <div className={styles.restoreActions} data-testid="auth-restoring-slow">
            {restoreButtons}
          </div>
        )}
      </main>
    );
  }

  if (!isAuthenticated) {
    // Preserve the intended destination so login can redirect back
    return <Navigate to="/login" state={{ from: location }} replace />;
  }

  return <>{children}</>;
}
