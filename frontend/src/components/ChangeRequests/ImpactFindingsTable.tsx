/**
 * ARCH-L1-001 ReactFrontend — <ImpactFindingsTable> (spec §4.7 / plan S6.2,
 * S6.4, S6.15; disposition wiring S5.6/S6.11 follow-up).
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
 * ## Write contract (S5.6, REST-only)
 *
 * The table is presentational: the parent owns the API calls and the refetch.
 * It renders an inline editor per finding and per chain, gated by the caller's
 * role (`canDispose` = approver/admin, `canAdopt` = editor/admin). `note` is
 * mandatory for `mitigated`/`waived`/`rejected` (same rule the service
 * enforces); clearing a chain override (`null`) is offered as "inherit".
 * Every control is disabled while the parent reports `isWriteBusy`.
 *
 * Accessibility baseline: real table (`th scope="col"`), a disclosure button
 * per row with `aria-expanded` + `aria-controls`, the expanded region carries
 * `role="group"` and an accessible name, and a write failure is a
 * `role="alert"` region inside this section. No colour-only encoding: severity
 * is both a translated label and a `<Badge>`.
 */

import { useEffect, useRef, useState } from "react";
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
  /** Why the disposition controls are unavailable (role). */
  disposeReason: string | null;
  /** Why the adopt control is unavailable (role). */
  adoptReason: string | null;
  /** Copy of the last failed disposition/adopt write, if any. */
  writeError?: string | null;
  /** A write is in flight — every write control is disabled. */
  isWriteBusy?: boolean;
  /** Set a finding disposition (approver/admin). */
  onSetFindingDisposition?: (
    finding: ImpactFinding,
    disposition: ImpactDisposition,
    note: string
  ) => void;
  /** Set or clear (null) a chain override (approver/admin). */
  onSetChainDisposition?: (
    finding: ImpactFinding,
    chain: ImpactChain,
    disposition: ImpactDisposition | null,
    note: string
  ) => void;
  /** Adopt a finding into the change set (editor/admin; confirm in parent). */
  onAdoptFinding?: (finding: ImpactFinding) => void;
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

/** Server rule (`NOTE_REQUIRED_DISPOSITIONS` in the disposition service). */
const NOTE_REQUIRED: ReadonlySet<ImpactDisposition> = new Set(["mitigated", "waived", "rejected"]);

export function ImpactFindingsTable({
  findings,
  totalCount,
  truncated,
  canDispose,
  canAdopt,
  disposeReason,
  adoptReason,
  writeError = null,
  isWriteBusy = false,
  onSetFindingDisposition,
  onSetChainDisposition,
  onAdoptFinding,
}: ImpactFindingsTableProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const lang: SupportedLang = i18n.language?.startsWith("de") ? "de" : "en";
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  // `finding.id` / `chain.id` of the open inline editor (one at a time).
  const [disposeFindingId, setDisposeFindingId] = useState<string | null>(null);
  const [disposeChainId, setDisposeChainId] = useState<string | null>(null);
  const [draftDisposition, setDraftDisposition] = useState<ImpactDisposition>("open");
  const [draftNote, setDraftNote] = useState("");
  const [draftChainDisposition, setDraftChainDisposition] = useState<ImpactDisposition | "inherit">(
    "inherit"
  );
  const [draftChainNote, setDraftChainNote] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  // Focus management for the inline editors (M-1252): opening one moves focus
  // into its first field, closing it returns focus to the toggle that opened it.
  const findingSelectRef = useRef<HTMLSelectElement | null>(null);
  const chainSelectRef = useRef<HTMLSelectElement | null>(null);
  const editorTriggerRef = useRef<HTMLElement | null>(null);
  const editorWasOpenRef = useRef(false);

  useEffect(() => {
    const open = disposeFindingId !== null || disposeChainId !== null;
    if (open) {
      (disposeFindingId !== null ? findingSelectRef : chainSelectRef).current?.focus();
    } else if (editorWasOpenRef.current) {
      // The trigger may be gone after a refetch that removed the row.
      if (editorTriggerRef.current?.isConnected) editorTriggerRef.current.focus();
    }
    editorWasOpenRef.current = open;
  }, [disposeFindingId, disposeChainId]);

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

  const openFindingEditor = (finding: ImpactFinding): void => {
    setDisposeChainId(null);
    setValidationError(null);
    setDraftDisposition(finding.disposition);
    setDraftNote(finding.note ?? "");
    setDisposeFindingId(finding.id);
  };

  const saveFinding = (finding: ImpactFinding): void => {
    if (NOTE_REQUIRED.has(draftDisposition) && draftNote.trim() === "") {
      setValidationError(t("changeRequests.findings.noteRequired"));
      return;
    }
    setValidationError(null);
    setDisposeFindingId(null);
    onSetFindingDisposition?.(finding, draftDisposition, draftNote.trim());
  };

  const openChainEditor = (chain: ImpactChain): void => {
    setDisposeFindingId(null);
    setValidationError(null);
    setDraftChainDisposition(chain.disposition ?? "inherit");
    setDraftChainNote(chain.note ?? "");
    setDisposeChainId(chain.id);
  };

  const saveChain = (finding: ImpactFinding, chain: ImpactChain): void => {
    const clears = draftChainDisposition === "inherit";
    if (!clears && NOTE_REQUIRED.has(draftChainDisposition) && draftChainNote.trim() === "") {
      setValidationError(t("changeRequests.findings.noteRequired"));
      return;
    }
    setValidationError(null);
    setDisposeChainId(null);
    onSetChainDisposition?.(
      finding,
      chain,
      clears ? null : draftChainDisposition,
      clears ? "" : draftChainNote.trim()
    );
  };

  const dispositionEditor = (finding: ImpactFinding): JSX.Element => (
    <div className={styles.addendumEditor} data-testid="cr-impact-finding-disposition-editor">
      <label className={styles.formLabel} htmlFor={`cr-impact-disposition-${finding.id}`}>
        {t("changeRequests.findings.changeDisposition")}
      </label>
      <select
        id={`cr-impact-disposition-${finding.id}`}
        className="field-select"
        data-testid="cr-impact-finding-disposition-select"
        ref={findingSelectRef}
        value={draftDisposition}
        disabled={isWriteBusy}
        onChange={(event) => setDraftDisposition(event.target.value as ImpactDisposition)}
      >
        {DISPOSITIONS.map((value) => (
          <option key={value} value={value}>
            {dispositionLabel(value)}
          </option>
        ))}
      </select>
      <label className={styles.formLabel} htmlFor={`cr-impact-note-${finding.id}`}>
        {t("changeRequests.findings.noteLabel")}
      </label>
      <p className={styles.hint}>{t("changeRequests.findings.noteHint")}</p>
      <textarea
        id={`cr-impact-note-${finding.id}`}
        className="field-textarea"
        rows={2}
        data-testid="cr-impact-finding-note"
        value={draftNote}
        aria-invalid={validationError !== null}
        disabled={isWriteBusy}
        onChange={(event) => {
          setDraftNote(event.target.value);
          if (event.target.value.trim() !== "") setValidationError(null);
        }}
      />
      <div className={styles.actionRow}>
        <button
          type="button"
          className="btn-primary"
          data-testid="cr-impact-finding-disposition-save"
          aria-busy={isWriteBusy || undefined}
          disabled={isWriteBusy}
          onClick={() => saveFinding(finding)}
        >
          {t("changeRequests.findings.save")}
        </button>
        <button
          type="button"
          className="btn-secondary"
          data-testid="cr-impact-finding-disposition-cancel"
          disabled={isWriteBusy}
          onClick={() => {
            setDisposeFindingId(null);
            setValidationError(null);
          }}
        >
          {t("changeRequests.findings.cancel")}
        </button>
      </div>
    </div>
  );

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

      {writeError ? (
        <p className={styles.stateError} role="alert" data-testid="cr-impact-write-error">
          {writeError}
        </p>
      ) : null}

      {validationError ? (
        <p className={styles.stateError} role="alert" data-testid="cr-impact-write-validation">
          {validationError}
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
              const rowKey = finding.id;
              const regionId = `cr-impact-chains-${rowIndex}`;
              const isOpen = expanded.has(rowKey);
              const disposeOpen = disposeFindingId === finding.id;
              return [
                <tr key={rowKey} data-testid="cr-impact-finding-row">
                  <td>
                    {finding.uid ? <span className={styles.mono}>{finding.uid}</span> : null}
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
                    {finding.note ? (
                      <span className={styles.secondaryText}>{finding.note}</span>
                    ) : null}
                    <div className={styles.actionRow}>
                      {canDispose ? (
                        <button
                          type="button"
                          className="btn-ghost"
                          data-testid="cr-impact-finding-dispose-toggle"
                          aria-expanded={disposeOpen}
                          aria-controls={`cr-impact-disposition-${finding.id}`}
                          disabled={isWriteBusy}
                          onClick={(event) => {
                            editorTriggerRef.current = event.currentTarget;
                            if (disposeOpen) setDisposeFindingId(null);
                            else openFindingEditor(finding);
                          }}
                        >
                          {t("changeRequests.findings.changeDisposition")}
                        </button>
                      ) : null}
                      {canAdopt ? (
                        <button
                          type="button"
                          className="btn-ghost"
                          data-testid="cr-impact-adopt-finding"
                          disabled={isWriteBusy || Boolean(adoptReason)}
                          onClick={() => onAdoptFinding?.(finding)}
                        >
                          {t("changeRequests.findings.adopt")}
                        </button>
                      ) : null}
                    </div>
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
                disposeOpen ? (
                  <tr key={`${rowKey}-dispose`}>
                    <td colSpan={7}>{dispositionEditor(finding)}</td>
                  </tr>
                ) : null,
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
                          <p className={styles.muted}>{t("changeRequests.findings.chains.none")}</p>
                        ) : (
                          finding.chains.map((chain, chainIndex) => {
                            const chainOpen = disposeChainId === chain.id;
                            return (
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
                                  {canDispose ? (
                                    <button
                                      type="button"
                                      className="btn-ghost"
                                      data-testid="cr-impact-chain-dispose-toggle"
                                      aria-expanded={chainOpen}
                                      disabled={isWriteBusy}
                                      onClick={(event) => {
                                        editorTriggerRef.current = event.currentTarget;
                                        if (chainOpen) setDisposeChainId(null);
                                        else openChainEditor(chain);
                                      }}
                                    >
                                      {t("changeRequests.findings.changeDisposition")}
                                    </button>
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
                                {chainOpen ? (
                                  <div
                                    className={styles.addendumEditor}
                                    data-testid="cr-impact-chain-disposition-editor"
                                  >
                                    <label
                                      className={styles.formLabel}
                                      htmlFor={`cr-impact-chain-disposition-${chain.id}`}
                                    >
                                      {t("changeRequests.findings.changeDisposition")}
                                    </label>
                                    <select
                                      id={`cr-impact-chain-disposition-${chain.id}`}
                                      className="field-select"
                                      data-testid="cr-impact-chain-disposition-select"
                                      ref={chainSelectRef}
                                      value={draftChainDisposition}
                                      disabled={isWriteBusy}
                                      onChange={(event) =>
                                        setDraftChainDisposition(
                                          event.target.value as ImpactDisposition | "inherit"
                                        )
                                      }
                                    >
                                      <option value="inherit">
                                        {t("changeRequests.findings.inherit")}
                                      </option>
                                      {DISPOSITIONS.map((value) => (
                                        <option key={value} value={value}>
                                          {dispositionLabel(value)}
                                        </option>
                                      ))}
                                    </select>
                                    {draftChainDisposition !== "inherit" ? (
                                      <>
                                        <label
                                          className={styles.formLabel}
                                          htmlFor={`cr-impact-chain-note-${chain.id}`}
                                        >
                                          {t("changeRequests.findings.noteLabel")}
                                        </label>
                                        <p className={styles.hint}>
                                          {t("changeRequests.findings.noteHint")}
                                        </p>
                                        <textarea
                                          id={`cr-impact-chain-note-${chain.id}`}
                                          className="field-textarea"
                                          rows={2}
                                          data-testid="cr-impact-chain-note"
                                          value={draftChainNote}
                                          aria-invalid={validationError !== null}
                                          disabled={isWriteBusy}
                                          onChange={(event) => {
                                            setDraftChainNote(event.target.value);
                                            if (event.target.value.trim() !== "")
                                              setValidationError(null);
                                          }}
                                        />
                                      </>
                                    ) : null}
                                    <div className={styles.actionRow}>
                                      <button
                                        type="button"
                                        className="btn-primary"
                                        data-testid="cr-impact-chain-disposition-save"
                                        aria-busy={isWriteBusy || undefined}
                                        disabled={isWriteBusy}
                                        onClick={() => saveChain(finding, chain)}
                                      >
                                        {t("changeRequests.findings.save")}
                                      </button>
                                      <button
                                        type="button"
                                        className="btn-secondary"
                                        data-testid="cr-impact-chain-disposition-cancel"
                                        disabled={isWriteBusy}
                                        onClick={() => {
                                          setDisposeChainId(null);
                                          setValidationError(null);
                                        }}
                                      >
                                        {t("changeRequests.findings.cancel")}
                                      </button>
                                    </div>
                                  </div>
                                ) : null}
                              </div>
                            );
                          })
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
