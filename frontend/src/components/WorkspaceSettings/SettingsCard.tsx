/**
 * SettingsCard — the `<section class="card">` + `<h2 class="heading">` shell
 * shared by the eight blocks of the WorkspaceSettings page (frontend
 * code-health plan §2 A4b, 2026-12-07).
 *
 * Issue #2583: the heading is an `<h2>`, not an `<h3>`. These cards are the
 * top level of the route (the only `<h1>` is the page header), so an `<h3>`
 * skipped a level in the outline. The class is unchanged, so the typography is
 * unchanged — this is a semantics-only change.
 *
 * HONEST SCOPE — derived from the real call sites, not from the plan's wording
 * -------------------------------------------------------------------------
 * The page renders the identical two-element shell eight times (workspace name,
 * preset, terminology profile, Ziele, Datenmanagement, Sprache, Theme,
 * Traceability); the only variation is the heading text and, on exactly one of
 * them, the `id` the name input points at via `aria-labelledby`
 * (`"workspace-name-heading"`).
 *
 * The card/heading classes come from `WorkspaceSettings.module.css` on purpose:
 * these are page-local presentation classes, and a component that brought its
 * own CSS module would rename every class in the rendered DOM. Had that been
 * acceptable, `SettingsCard` could live in `shared/` — it deliberately does not.
 *
 * Prop-surface deviations from the plan's proposed list
 * -----------------------------------------------------
 *   - `testId` was DROPPED. None of the eight sections carries a `data-testid`
 *     today, and adding one would change the rendered DOM for no consumer. A
 *     prop that can only ever be `undefined` is dead API (same call as
 *     `EditorPageShell`'s dropped `errorTestId`).
 *
 * Not a consumer (deliberate): the embedded child sections
 * (`LlmSettingsSection`, `PermissionsSection`, `BackupRestoreSection`, …) render
 * their own cards from their own CSS modules; they are mounted as children and
 * are not this page's shell.
 */

import type { ReactNode } from "react";
import styles from "./WorkspaceSettings.module.css";

export interface SettingsCardProps {
  title: ReactNode;
  /** Only the workspace-name card sets one (its input references it). */
  headingId?: string;
  children: ReactNode;
}

export function SettingsCard({ title, headingId, children }: SettingsCardProps): JSX.Element {
  return (
    <section className={styles.card}>
      <h2 id={headingId} className={styles.heading}>
        {title}
      </h2>
      {children}
    </section>
  );
}
