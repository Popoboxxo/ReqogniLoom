/**
 * ARCH-L1-001 ReactFrontend — <ChangeSetTable> (spec §4.7 / plan S6.2).
 *
 * The change set of a change request: one row per affected artifact with its
 * action, the optimistic `lock_version` pair and — for a removal — the recorded
 * justification.
 *
 * `lock_version` vs `revision` (spec §4.6): the columns labelled "Version
 * before/after" are the *snapshot* versions recorded on the change-set row
 * (`version_before`/`version_after`), not `Artifact.version` and not
 * `ArtifactVersion.revision`. Mixing those three up was an explicit spec
 * warning, so only the row's own pair is displayed here; the live
 * `lock_version` is not shown at all (it is an optimistic-concurrency counter
 * for writes this view does not perform).
 *
 * Accessibility (baseline, not a WCAG verdict): a real `<table>` with a
 * `<caption>` (visually hidden — the section heading above it already names the
 * table, so a second visible caption would duplicate the label) and `th
 * scope="col"` on every header cell, so the row/column relationship survives a
 * screen reader's table mode.
 */

import { useTranslation } from "react-i18next";

import type { ImpactAffectedItem } from "../../api/change-requests";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { Badge } from "../shared/Badge";
import styles from "./ChangeRequests.module.css";

export interface ChangeSetTableProps {
  items: ImpactAffectedItem[];
}

/** Render `null`/empty as the shared em dash, never as "null" or "undefined". */
function orDash(value: string | number | null | undefined, dash: string): string {
  if (value === null || value === undefined || value === "") return dash;
  return String(value);
}

export function ChangeSetTable({ items }: ChangeSetTableProps): JSX.Element {
  const { t } = useTranslation();
  const dash = t("changeRequests.changeSet.noValue");

  const actionLabel = (action: string): string => {
    if (action === "add" || action === "modify" || action === "remove") {
      return t(`changeRequests.changeSet.action.${action}`);
    }
    return t("changeRequests.changeSet.action.unknown");
  };

  if (items.length === 0) {
    return (
      <section
        className={styles.section}
        aria-labelledby="cr-impact-change-set-heading"
        data-testid="cr-impact-change-set"
      >
        <h2 id="cr-impact-change-set-heading" className={styles.sectionHeading}>
          {t("changeRequests.changeSet.title")}
        </h2>
        <p className={styles.muted}>{t("changeRequests.changeSet.empty")}</p>
      </section>
    );
  }

  return (
    <section
      className={styles.section}
      aria-labelledby="cr-impact-change-set-heading"
      data-testid="cr-impact-change-set"
    >
      <h2 id="cr-impact-change-set-heading" className={styles.sectionHeading}>
        {t("changeRequests.changeSet.title")}{" "}
        <span className={styles.count}>
          {t("changeRequests.changeSet.summary", { count: items.length })}
        </span>
      </h2>
      <div className={styles.tableScroll}>
        <table className={styles.table}>
          <caption className="visually-hidden">
            {t("changeRequests.changeSet.title")}
          </caption>
          <thead>
            <tr>
              <th scope="col">{t("changeRequests.changeSet.columns.artifact")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.type")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.action")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.state")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.versionBefore")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.versionAfter")}</th>
              <th scope="col">{t("changeRequests.changeSet.columns.removedReason")}</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.artifact_id} data-testid="cr-impact-change-set-row">
                <td>
                  {item.uid ? (
                    <span className={styles.mono}>{item.uid}</span>
                  ) : (
                    <span className={styles.muted}>
                      {t("changeRequests.changeSet.noValue")}
                    </span>
                  )}
                  <span className={styles.secondaryText}>
                    {item.title || t("changeRequests.changeSet.untitled")}
                  </span>
                </td>
                <td>{item.entity_type}</td>
                <td>{actionLabel(item.change_action)}</td>
                <td>
                  {item.status ? (
                    <Badge variant={resolveBadgeVariant(item.status)}>{item.status}</Badge>
                  ) : (
                    dash
                  )}
                </td>
                <td className={styles.numeric}>{orDash(item.version_before, dash)}</td>
                <td className={styles.numeric}>{orDash(item.version_after, dash)}</td>
                <td>{orDash(item.removed_reason, dash)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
