/**
 * ARCH-L1-001 ReactFrontend — <ArtifactNotFound> (G5.2, plan 2026-10-21 G).
 *
 * Terminal state for a detail route whose id does not resolve: the API
 * answered HTTP 404, so the artifact is deleted, unknown, or belongs to
 * another tenant/workspace (which the API deliberately reports as 404, never
 * 403, so existence never leaks).
 *
 * Without this state a 404 fell through to the generic editor error banner:
 * "delete an artifact, keep the deep link open" looked exactly like a broken
 * editor, and a stale bookmark offered "Reload" forever. A 404 is not a
 * transport/loading failure — retrying cannot succeed — so it gets its own
 * copy and one forward action: back to the list.
 *
 * Shared primitive: the first consumer is the Requirement detail pane, the
 * remaining artifact routes can adopt it by passing their own `backTo`.
 */

import { useEffect, useId, useRef } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import styles from "./ArtifactNotFound.module.css";

export interface ArtifactNotFoundProps {
  /** List route the reader returns to, e.g. `/requirements`. */
  backTo: string;
  /** Overrides the back-link label (defaults to `artifactNotFound.back`). */
  backLabel?: string;
  /**
   * Heading level of this state (issue #2299).
   *
   * `h2` (default) is the pane-level variant: the embedding page already
   * renders the screen's single `<h1>`, so a second one would break the
   * heading outline. `h1` is the page-level variant for a route that IS the
   * whole screen — the page has no other heading, and without one the
   * not-found state had zero headings at all.
   */
  level?: "h1" | "h2";
  /** Overrides the default `artifactNotFound.title` (e.g. a route-specific one). */
  title?: string;
  /** Overrides the default `artifactNotFound.body`. */
  body?: string;
}

export function ArtifactNotFound({
  backTo,
  backLabel,
  level = "h2",
  title,
  body,
}: ArtifactNotFoundProps): JSX.Element {
  const { t } = useTranslation();
  // A stable, instance-unique heading id: the component may be mounted next to
  // another one (e.g. side-by-side panes), and a hardcoded id would make the
  // accessible name of one section resolve to the other's heading.
  const headingId = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  // M-1058: a terminal 404 state is the whole content of the route — announce
  // it and move focus to its heading instead of silently replacing the pane.
  useEffect(() => {
    headingRef.current?.focus({ preventScroll: true });
  }, []);
  const isPageLevel = level === "h1";
  const headingText = title ?? t("artifactNotFound.title");
  const headingClass = `${styles.heading}${isPageLevel ? ` ${styles.pageHeading}` : ""}`;

  return (
    <section
      className={`${styles.root}${isPageLevel ? ` ${styles.page}` : ""}`}
      data-testid={isPageLevel ? "artifact-not-found-page" : "artifact-not-found"}
      aria-labelledby={headingId}
      role="alert"
    >
      {isPageLevel ? (
        <h1 ref={headingRef} tabIndex={-1} id={headingId} className={headingClass}>
          {headingText}
        </h1>
      ) : (
        <h2 ref={headingRef} tabIndex={-1} id={headingId} className={headingClass}>
          {headingText}
        </h2>
      )}
      <p className={styles.body}>{body ?? t("artifactNotFound.body")}</p>
      <div className={styles.actions}>
        <Link to={backTo} className="btn-secondary" data-testid="artifact-not-found-back">
          {backLabel ?? t("artifactNotFound.back")}
        </Link>
      </div>
    </section>
  );
}
