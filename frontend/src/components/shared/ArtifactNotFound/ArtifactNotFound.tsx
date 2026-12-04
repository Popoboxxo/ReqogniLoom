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

import { useId } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import styles from "./ArtifactNotFound.module.css";

export interface ArtifactNotFoundProps {
  /** List route the reader returns to, e.g. `/requirements`. */
  backTo: string;
  /** Overrides the back-link label (defaults to `artifactNotFound.back`). */
  backLabel?: string;
}

export function ArtifactNotFound({
  backTo,
  backLabel,
}: ArtifactNotFoundProps): JSX.Element {
  const { t } = useTranslation();
  // A stable, instance-unique heading id: the component may be mounted next to
  // another one (e.g. side-by-side panes), and a hardcoded id would make the
  // accessible name of one section resolve to the other's heading.
  const headingId = useId();

  return (
    <section
      className={styles.root}
      data-testid="artifact-not-found"
      aria-labelledby={headingId}
    >
      <h2 id={headingId} className={styles.heading}>
        {t("artifactNotFound.title")}
      </h2>
      <p className={styles.body}>{t("artifactNotFound.body")}</p>
      <div className={styles.actions}>
        <Link
          to={backTo}
          className="btn-secondary"
          data-testid="artifact-not-found-back"
        >
          {backLabel ?? t("artifactNotFound.back")}
        </Link>
      </div>
    </section>
  );
}
