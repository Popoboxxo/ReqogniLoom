/**
 * ARCH-L1-001 ReactFrontend — WorkspaceCard.
 *
 * leaf_id: COMP-RF-002 (DashboardViews)
 * req_id:  REQ-L3-RF002-001 (Workspace-Kartenliste mit Metriken),
 *          REQ-L3-RF002-002 (Terminologie-Profil-Label-Rendering),
 *          REQ-L3-RF002-003 (Navigation von Dashboard zu Workspace-Detail)
 */

import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import type { WorkspaceWithMetrics } from "../../types";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useActivationKeys } from "../../hooks/useActivationKeys";
import styles from "./WorkspaceCard.module.css";

interface WorkspaceCardProps {
  workspace: WorkspaceWithMetrics;
  onSelect: (workspace: WorkspaceWithMetrics) => void;
  onOpenSettings: (workspace: WorkspaceWithMetrics) => void;
  /**
   * BUG-18 (docs/SYSTEMAUDIT_2026-08-18.md §4): the Dashboard workspace grid
   * previously had no way to tell which of the (potentially dozens of)
   * cards was the currently active workspace — unlike the sidebar
   * workspace switcher, which already marks the active entry.
   */
  isActive?: boolean;
}

export function WorkspaceCard({
  workspace,
  onSelect,
  onOpenSettings,
  isActive = false,
}: WorkspaceCardProps): JSX.Element {
  const { t } = useTranslation();
  const { terminologyLabel } = useWorkspace();
  const [isHovered, setIsHovered] = useState(false);
  // L-2 (WCAG SC 4.1.2): the whole card body is a role="button" region, so it
  // needs an accessible name. It is labelled by its own title heading rather
  // than a duplicated aria-label, keeping the name in sync with the visible
  // text and with the terminology profile.
  const titleId = useId();
  // UI-006: the card body is a non-semantic container that acts as a button, so it
  // needs the explicit APG button role/tabIndex plus Enter/Space activation.
  // The shared hook supplies all four props in one contract; the badge below
  // stays a real sibling <button> (no nested interactive elements).
  const activation = useActivationKeys(() => onSelect(workspace), {
    role: "button",
  });

  // Use terminology-profile-aware label (REQ-L3-RF002-002)
  const reqLabel = terminologyLabel("requirements");

  const terminologyText =
    workspace.terminology_profile === "dev_mode" ? t("settings.devMode") : t("settings.seMode");

  return (
    // GESAMTTEST_BERICHT_2026-08-21.md §5 finding 6: `data-testid="workspace-card"`
    // stays on this OUTER, non-interactive wrapper (not on the role="button"
    // region below) — several e2e specs (e.g. dashboard.spec.ts's terminology
    // label test) read `firstCard.innerText()` expecting it to include BOTH
    // the card content AND the preset/mode badge text, and `firstCard.click()`
    // expecting a click at this element's center to select the workspace.
    // Putting role="button" directly on this element instead would recreate
    // the original violation (a role="button" element containing a real
    // <button> descendant), since the badge button must remain a descendant
    // of this wrapper for those innerText() checks to keep seeing it.
    <div
      data-testid="workspace-card"
      data-active={isActive ? "true" : "false"}
      className={styles.cardWrapper}
    >
      {/* The APG button role/tabIndex/keydown arrive via the shared activation
          spread, which this static a11y rule cannot resolve; the runtime element
          is a fully keyboard-operable role="button" region. */}
      {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
      <div
        data-testid="workspace-card-clickable-region"
        aria-labelledby={titleId}
        {...activation}
        onMouseEnter={() => setIsHovered(true)}
        onMouseLeave={() => setIsHovered(false)}
        className={
          styles.card +
          (isHovered ? " " + styles.cardHovered : "") +
          (isActive ? " " + styles.cardActive : "")
        }
      >
        <div>
          <div className={styles.titleRow}>
            {/* Issue #2583: the workspace cards are the top level of the
                dashboard (only PageHeader owns an <h1>), so the card title is
                an <h2>. */}
            <h2 id={titleId} className={styles.title}>
              <span title={workspace.name} className={styles.nameTruncate}>
                {workspace.name}
              </span>
            </h2>
          </div>
          <div className={styles.metaRow}>
            <span>{terminologyText}</span>
            {isActive && (
              <span
                data-testid="workspace-card-active-badge"
                title={t("dashboard.activeWorkspace")}
                className={styles.activeBadge}
              >
                {t("dashboard.activeWorkspace")}
              </span>
            )}
          </div>
        </div>

        <div className={styles.statsGrid}>
          <div className={styles.statColumn}>
            <strong className={styles.statValue}>{workspace.open_requirements}</strong>
            <span className={styles.statLabel}>
              {t("dashboard.metric.openTerm", { term: reqLabel })}
            </span>
          </div>
          <div className={styles.statColumn}>
            <strong className={styles.statValue}>{workspace.open_issues}</strong>
            <span className={styles.statLabel}>{t("dashboard.metric.openIssues")}</span>
          </div>
        </div>
      </div>
      {/*
        GESAMTTEST_BERICHT_2026-08-21.md §5 finding 6: rendered as a sibling
        of the card above (not nested inside its role="button" div) to avoid
        an accessibility-tree violation (button-inside-button). stopPropagation
        still guards against also triggering the card's onSelect.
      */}
      <button
        type="button"
        data-testid="workspace-card-preset-badge"
        title={t("dashboard.changeMode")}
        aria-label={t("dashboard.changeMode")}
        onClick={(e) => {
          e.stopPropagation();
          onOpenSettings(workspace);
        }}
        className={`btn-ghost ${styles.presetBadge}`}
      >
        {workspace.preset}
      </button>
    </div>
  );
}
