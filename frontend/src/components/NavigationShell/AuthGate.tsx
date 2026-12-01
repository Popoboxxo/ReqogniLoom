/**
 * ARCH-L1-001 ReactFrontend — AuthGate HOC.
 *
 * leaf_id: COMP-RF-001 (NavigationShell)
 * req_id:  REQ-L3-RF001-001 (Authentifizierungs-Gate),
 *          REQ-L2-RF-010 (Bearer-Token auth, 401 → redirect)
 *
 * Wraps protected routes. Redirects to /login when not authenticated.
 */

import { type ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useAuth } from "../../context/AuthContext";
import styles from "./AppShell.module.css";

interface AuthGateProps {
  children: ReactNode;
}

export function AuthGate({ children }: AuthGateProps): JSX.Element {
  const { isAuthenticated, status } = useAuth();
  const { t } = useTranslation();
  const location = useLocation();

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
    return (
      <main
        role="main"
        className={styles.restoring}
        data-testid="auth-restoring-main"
      >
        <div
          role="status"
          aria-live="polite"
          aria-busy="true"
          data-testid="auth-restoring"
        >
          {t("restoringSession")}
        </div>
      </main>
    );
  }

  if (!isAuthenticated) {
    // Preserve the intended destination so login can redirect back
    return <Navigate to="/login" state={{ from: location }} replace />;
  }

  return <>{children}</>;
}
