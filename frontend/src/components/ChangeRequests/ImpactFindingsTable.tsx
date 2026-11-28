/**
 * ARCH-L1-001 ReactFrontend — <ImpactFindingsTable> (spec §4.7 / plan S6.2,
 * S6.4, S6.15).
 *
 * One row per finding of the latest analysis run, expandable into its effect
 * chains. The chains are the actual answer to "why does this change reach that
 * artifact?", so they are a first-class part of the row, not a tooltip.
 *
 * ## Chain display contract
 *
 * - A hop renders `uid` — or `title` when no uid exists — and **never** the raw
 *   artifact UUID. The server resolves hop metadata in one bulk lookup
 *   (S6.15); when both are `null` (artifact deleted since the run) the hop says
 *   "Unknown artifact" instead of leaking an opaque id.
 * - Disposition is shown as two distinct facts, because "inherited" and
 *   "explicitly set" are different decisions for an approver:
 *   `chains.effectiveInherited` ("Effective (inherited)") when the chain has no
 *   own disposition, `chains.override` ("Override") when it has one.
 * - `inherited_from_run_id` renders as "carried over from a previous run" — the
 *   id itself is provenance for the audit log, not for the reader.
 *
 * Accessibility baseline: real table (`th scope="col"`), a disclosure button
 * per row with `aria-expanded` + `aria-controls`, the expanded region carries
 * `role="group"` and an accessible name. No colour-only encoding: severity is
 * both a translated label and a `<Badge>`.
 */

import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { ImpactChain, ImpactDisposition, ImpactFinding } from "../../api/change-requests";
import { getTriLabel, type SupportedLang } from "../../constants/traceLinkLabels";
import { Badge } from "../shared/Badge";
import type { BadgeVariant } from "../../utils/statusBadge";
import styles from "./ChangeRequests.module.css";

export interface ImpactFindingsTableProps {
  findings: ImpactFinding[];
  /** Visible total across all pages (`findings_count`). */
  totalCount: number;
  truncated: boolean;
  canDispose: boolean;
  canAdopt: boolean;
  /** Why the write controls are unavailable (endpoint missing / role). */
  disposeReason: string | null;
  adoptReason: string | null;
}

/** Severity is gate relevance, not workflow state — an explicit mapping. */
const SEVERITY_VARIANT: Record<string, BadgeVariant> = {
  blocking: "danger",
  warning: "warning",
  info: "info",
};

const DISPOSITIONS: readonly ImpactDisposition[] = [
  "open",
  "accepted",
  "mitigated",
  "rejected",
  "waived",
];

export function ImpactFindingsTable({
  findings,
  totalCount,
  truncated,
  canDispose,
  canAdopt,
  disposeReason,
  adoptReason,
}: ImpactFindingsTableProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const lang: SupportedLang = i18n.language?.startsWith("de") ? "de" : "en";
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());

  const toggle = (key: string): void => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const dispositionLabel = (value: string): string =>
    (DISPOSITIONS as readonly string[]).includes(value)
      ? t(`changeRequests.findings.disposition.${value}`)
      : value;

  const severityLabel = (value: string): string =>
    value === "blocking" || value === "warning" || value === "info"
      ? t(`changeRequests.findings.severity.${value}`)
      : value;

  const hopLabel = (hop: ImpactChain["path"][number]): string => {
    if (hop.uid) return hop.uid;
    if (hop.title) return hop.title;
    // Fail visibly, not cryptically: a deleted artifact has no name left.
    return t("changeRequests.findings.chains.unknownArtifact");
  };

  if (findings.length === 0) {
    return (
      <section
        className={styles.section}
        aria-labelledby="cr-impact-findings-heading"
        data-testid="cr-impact-findings"
      >
        <h2 id="cr-impact-findings-heading" tabIndex={-1} className={styles.sectionHeading}>
          {t("changeRequests.findings.title")}
        </h2>
        <div data-testid="cr-impact-state-no-findings">
          <p className={styles.muted}>{t("changeRequests.findings.empty")}</p>
          <p className={styles.hint}>{t("changeRequests.findings.emptyHint")}</p>
        </div>
      </section>
    );
  }

  return (
    <section
      className={styles.section}
      aria-labelledby="cr-impact-findings-heading"
      data-testid="cr-impact-findings"
    >
      <div className={styles.sectionHeadRow}>
        <h2 id="cr-impact-findings-heading" tabIndex={-1} className={styles.sectionHeading}>
          {t("changeRequests.findings.title")}{" "}
          <span className={styles.count}>
            {t("changeRequests.findings.summary", { count: totalCount })}
          </span>
        </h2>
        <div className={styles.actionRow}>
          <button
            type="button"
            className="btn-secondary"
            data-testid="cr-impact-dispose"
            disabled={!canDispose || Boolean(disposeReason)}
          >
            {t("changeRequests.findings.dispose")}
          </button>
          <button
            type="button"
            className="btn-secondary"
            data-testid="cr-impact-adopt"
            disabled={!canAdopt || Boolean(adoptReason)}
          >
            {t("changeRequests.findings.adopt")}
          </button>
        </div>
      </div>

      {truncated ? (
        <p className={styles.stateWarning} data-testid="cr-impact-findings-truncated">
          {t("changeRequests.findings.truncated", {
            shown: findings.length,
            total: totalCount,
          })}
        </p>
      ) : null}

      {disposeReason ? (
        <p className={styles.gateNote} data-testid="cr-impact-dispose-reason">
          {disposeReason}
        </p>
      ) : null}
      {adoptReason ? (
        <p className={styles.gateNote} data-testid="cr-impact-adopt-reason">
          {adoptReason}
        </p>
      ) : null}

      <div className={styles.tableScroll}>
        <table className={styles.table}>
          <caption className="visually-hidden">{t("changeRequests.findings.title")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("changeRequests.findings.columns.artifact")}</th>
              <th scope="col">{t("changeRequests.findings.columns.severity")}</th>
              <th scope="col">{t("changeRequests.findings.columns.weight")}</th>
              <th scope="col">{t("changeRequests.findings.columns.hop")}</th>
              <th scope="col">{t("changeRequests.findings.columns.via")}</th>
              <th scope="col">{t("changeRequests.findings.columns.disposition")}</th>
              <th scope="col">{t("changeRequests.findings.columns.chains")}</th>
            </tr>
          </thead>
          <tbody>
            {findings.map((finding, rowIndex) => {
              const rowKey = finding.artifact_id;
              const regionId = `cr-impact-chains-${rowIndex}`;
              const isOpen = expanded.has(rowKey);
              return [
                <tr key={rowKey} data-testid="cr-impact-finding-row">
                  <td>
                    {finding.uid ? (
                      <span className={styles.mono}>{finding.uid}</span>
                    ) : null}
                    <span className={styles.secondaryText}>
                      {finding.title ?? t("changeRequests.changeSet.untitled")}
                    </span>
                    <span className={styles.secondaryText}>
                      {finding.entity_type}
                      {finding.origin === "deterministic" || finding.origin === "semantic"
                        ? ` · ${t(`changeRequests.findings.origin.${finding.origin}`)}`
                        : ""}
                    </span>
                  </td>
                  <td>
                    <Badge variant={SEVERITY_VARIANT[finding.severity] ?? "neutral"}>
                      {severityLabel(finding.severity)}
                    </Badge>
                  </td>
                  <td className={styles.numeric}>{finding.weight}</td>
                  <td className={styles.numeric}>{finding.hop_distance}</td>
                  <td>
                    {finding.via_link_types.length === 0
                      ? t("changeRequests.changeSet.noValue")
                      : finding.via_link_types
                          .map((key) => getTriLabel(key, lang, "neutral"))
                          .join(", ")}
                  </td>
                  <td>
                    {dispositionLabel(finding.disposition)}
                    {finding.inherited_from_run_id ? (
                      <span className={styles.secondaryText}>
                        {t("changeRequests.findings.chains.inheritedFrom")}
                      </span>
                    ) : null}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="btn-ghost"
                      data-testid="cr-impact-chain-toggle"
                      aria-expanded={isOpen}
                      aria-controls={regionId}
                      onClick={() => toggle(rowKey)}
                    >
                      {isOpen
                        ? t("changeRequests.findings.chains.hide")
                        : t("changeRequests.findings.chains.show")}
                    </button>
                  </td>
                </tr>,
                isOpen ? (
                  <tr key={`${rowKey}-chains`}>
                    <td colSpan={7}>
                      <div
                        id={regionId}
                        role="group"
                        aria-label={t("changeRequests.findings.columns.chains")}
                        data-testid="cr-impact-chains"
                        className={styles.chainRegion}
                      >
                        {finding.chains.length === 0 ? (
                          <p className={styles.muted}>
                            {t("changeRequests.findings.chains.none")}
                          </p>
                        ) : (
                          finding.chains.map((chain, chainIndex) => (
                            <div
                              key={`${chain.path_hash}-${chainIndex}`}
                              className={styles.chain}
                              data-testid="cr-impact-chain"
                            >
                              <p className={styles.chainHead}>
                                <span className={styles.numeric}>
                                  {t("changeRequests.findings.columns.weight")}: {chain.weight}
                                </span>
                                {chain.disposition === null ? (
                                  <span data-testid="cr-impact-chain-inherited">
                                    {t("changeRequests.findings.chains.effectiveInherited")}:{" "}
                                    {dispositionLabel(chain.effective_disposition)}
                                  </span>
                                ) : (
                                  <span data-testid="cr-impact-chain-override">
                                    {t("changeRequests.findings.chains.override")}:{" "}
                                    {dispositionLabel(chain.effective_disposition)}
                                  </span>
                                )}
                                {chain.inherited_from_run_id ? (
                                  <span className={styles.secondaryText}>
                                    {t("changeRequests.findings.chains.inheritedFrom")}
                                  </span>
                                ) : null}
                              </p>
                              <ol className={styles.hopList}>
                                {chain.path.map((hop, hopIndex) => (
                                  <li
                                    key={`${hop.artifact_id}-${hopIndex}`}
                                    className={styles.hop}
                                    data-testid="cr-impact-hop"
                                  >
                                    <span className="visually-hidden">
                                      {t("changeRequests.findings.chains.hopIndex", {
                                        index: hopIndex + 1,
                                      })}
                                      {": "}
                                    </span>
                                    <span className={styles.mono}>{hopLabel(hop)}</span>
                                    {hop.uid && hop.title ? (
                                      <span className={styles.secondaryText}>{hop.title}</span>
                                    ) : null}
                                    {hop.link_type ? (
                                      <span className={styles.secondaryText}>
                                        {getTriLabel(hop.link_type, lang, "neutral")}
                                      </span>
                                    ) : null}
                                    {hop.suspect ? (
                                      <Badge variant="warning">
                                        {t("changeRequests.findings.chains.suspect")}
                                      </Badge>
                                    ) : null}
                                  </li>
                                ))}
                              </ol>
                            </div>
                          ))
                        )}
                      </div>
                    </td>
                  </tr>
                ) : null,
              ];
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
