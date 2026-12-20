/**
 * ChangeRequestAuditFindings — the SE-Auditor findings table of a CR context.
 *
 * Extracted from `ChangeRequestDetailView` (repowise health finding: one
 * 831-line component with CCN 104). Read-only; renders nothing for an empty
 * list.
 *
 * leaf_id: COMP-AS-021 (ChangeRequest read surface)
 * req_id:  REQ-157 (Change Request / CCB), AC-14
 */
import { useTranslation } from "react-i18next";

import type { ChangeRequestImpactContext } from "../../api/change-requests";
import { Badge } from "../shared/Badge";
import styles from "./ChangeRequests.module.css";

export interface ChangeRequestAuditFindingsProps {
  findings: ChangeRequestImpactContext["audit_findings"];
}

/** Severities the audit catalogue translates; anything else renders raw. */
const TRANSLATED_SEVERITIES: ReadonlySet<string> = new Set(["blocker", "warning"]);

export function ChangeRequestAuditFindings({
  findings,
}: ChangeRequestAuditFindingsProps): JSX.Element | null {
  const { t } = useTranslation();
  if (findings.length === 0) return null;

  return (
    <section
      className={styles.section}
      aria-labelledby="change-request-audit-heading"
      data-testid="change-request-audit-findings"
    >
      <h2 id="change-request-audit-heading" className={styles.sectionHeading}>
        {t("changeRequests.stats.auditHeading")}
      </h2>
      <div className={styles.tableScroll}>
        <table className={styles.table}>
          <caption className="visually-hidden">{t("changeRequests.stats.auditHeading")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("changeRequests.stats.auditRule")}</th>
              <th scope="col">{t("changeRequests.stats.auditSeverity")}</th>
              <th scope="col">{t("changeRequests.stats.auditMessage")}</th>
            </tr>
          </thead>
          <tbody>
            {findings.map((finding, index) => (
              <tr key={`${finding.rule_id}-${index}`}>
                <td className={styles.mono}>{finding.rule_id}</td>
                <td>
                  <Badge
                    variant={
                      finding.severity === "blocker"
                        ? "danger"
                        : finding.severity === "warning"
                          ? "warning"
                          : "neutral"
                    }
                  >
                    {TRANSLATED_SEVERITIES.has(finding.severity)
                      ? t(`audit.severity.${finding.severity}`)
                      : finding.severity}
                  </Badge>
                </td>
                <td>{finding.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
