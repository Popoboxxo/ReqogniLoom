/**
 * #2331: the coverage traffic light.
 *
 * A ratio alone reads as "done" at 0.0 %; the badge makes the verdict explicit
 * against the target. It is never colour-only: the status label is rendered as
 * text inside the badge, and the colour (design tokens only) merely reinforces
 * it for sighted users.
 */

import { useTranslation } from "react-i18next";

import type { CoverageStatusLight } from "../../api/requirements";
import styles from "./CoverageStatusBadge.module.css";

const STATUS_CLASS: Record<CoverageStatusLight, string> = {
  ok: styles.ok,
  warn: styles.warn,
  critical: styles.critical,
};

const STATUS_LABEL_KEY: Record<CoverageStatusLight, string> = {
  ok: "traceability.coverageStatusOk",
  warn: "traceability.coverageStatusWarn",
  critical: "traceability.coverageStatusCritical",
};

export interface CoverageStatusBadgeProps {
  status: CoverageStatusLight;
}

export function CoverageStatusBadge({ status }: CoverageStatusBadgeProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <span
      className={`${styles.badge} ${STATUS_CLASS[status]}`}
      data-testid="traceability-coverage-status"
      data-status={status}
    >
      {t(STATUS_LABEL_KEY[status])}
    </span>
  );
}

CoverageStatusBadge.displayName = "CoverageStatusBadge";
