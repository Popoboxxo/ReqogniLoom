/**
 * ARCH-L1-001 ReactFrontend — <ImpactWarnings> (spec §4.7, plan S6.5).
 *
 * Renders the impact context's **typed** warning enum as a visible, translated
 * list. The server never sends a user-facing sentence for these: `detail` is
 * diagnostic prose (an audit trail note, a count, a cap name) and the code is
 * the contract. Rendering `detail` alone would surface raw English in the
 * German UI; rendering the code alone would be unreadable. So the code is
 * mapped, and `detail` — when present — is appended as secondary text.
 *
 * Accessibility (baseline, not a WCAG verdict):
 *   - the list is a real `<ul>`/`<li>` with a heading, so a screen reader can
 *     jump to it and hear the count;
 *   - the region is **not** a live region: warnings are part of the loaded
 *     document, and re-announcing eleven of them on every poll would be noise.
 *     Only *changes* (a failed action) go through the view's `role="alert"`.
 *   - an unknown code (a newer server) is rendered with the code in the text
 *     rather than dropped — a silent omission is the failure mode that matters.
 */

import { useTranslation } from "react-i18next";

import type { ImpactWarning } from "../../api/change-requests";
import styles from "./ChangeRequests.module.css";

export interface ImpactWarningsProps {
  warnings: ImpactWarning[];
}

/**
 * Codes with a translated entry in `changeRequests.warnings.*`. Kept as an
 * explicit set (not `code in block`) so a typo in one locale cannot silently
 * pass: `locales.test.ts` asserts the same list against both files.
 */
export const KNOWN_WARNING_CODES = [
  "item_hidden",
  "audit_section_hidden",
  "policy_clamped",
  "no_baseline",
  "finding_outdated",
  "truncated_scope",
  "change_set_item_without_trace",
  "impact_analysis_stale",
  "impact_analysis_not_available",
  "graph_truncated",
  "findings_truncated",
] as const;

export function ImpactWarnings({ warnings }: ImpactWarningsProps): JSX.Element | null {
  const { t } = useTranslation();

  if (warnings.length === 0) return null;

  return (
    <section
      className={styles.warnings}
      aria-labelledby="cr-impact-warnings-heading"
      data-testid="cr-impact-warnings"
    >
      <h2 id="cr-impact-warnings-heading" className={styles.sectionHeading}>
        {t("changeRequests.warnings.title")}
      </h2>
      <ul className={styles.warningList}>
        {warnings.map((warning, index) => {
          const known = (KNOWN_WARNING_CODES as readonly string[]).includes(
            warning.code,
          );
          return (
            <li
              // A code may legitimately repeat with a different detail (two
              // truncation caps), so the index is part of the key.
              key={`${warning.code}-${index}`}
              className={styles.warningItem}
              data-testid={`cr-impact-warning-${warning.code}`}
            >
              <span>
                {known
                  ? t(`changeRequests.warnings.${warning.code}`)
                  : t("changeRequests.warnings.unknown", { code: warning.code })}
              </span>
              {warning.detail ? (
                <span className={styles.warningDetail}>{warning.detail}</span>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
