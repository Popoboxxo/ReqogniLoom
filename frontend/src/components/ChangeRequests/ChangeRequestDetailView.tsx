/**
 * ARCH-L1-001 ReactFrontend — ChangeRequestDetailView (spec §4.8 / plan S6.2).
 *
 * leaf_id: COMP-AS-021 (ChangeRequest read surface)
 * req_id:  REQ-157 (Change Request / CCB), AC-14 (CR detail view)
 *
 * The **only** change-request detail surface in the SPA. Route:
 * `/change-requests/:id`, registered in `NavigationShell`'s `<Routes>`.
 * There is deliberately no CR list (O2): the entry points are the reviews
 * queue and a direct link from `BaselineDriftBadge` / `BaselineRollbackPanel`.
 *
 * ## What it answers
 *
 * "What does this change request actually touch, and is it safe to approve?"
 * in one screen: the generated `impact_summary` (primary text) with its
 * provenance, the free-text addendum (secondary, explicitly *not* gate
 * relevant), the change set, the analysis run with its effective policy, the
 * findings with their effect chains, and the typed warning list.
 *
 * ## State model (S6.5) — mapped from the response, never guessed
 *
 * | situation                                        | render |
 * |--------------------------------------------------|--------|
 * | request in flight                                | `loading` |
 * | `GET` answers 403                                | `forbidden` |
 * | `GET` answers 404 (also: foreign workspace)      | `notFound` |
 * | any other failure                                | `error` + code copy |
 * | `latest_analysis === null`                       | run panel `empty` |
 * | `status = pending/running/failed/completed`      | run panel `pending`/`running`/`failed`/`completed` |
 * | `status = completed` and `stale`                 | run panel `stale` (restart affordance) |
 * | `graph_truncated` / `findings_truncated`         | truncation banner naming the cap |
 * | `findings.length === 0`                          | findings `no-findings` |
 * | write action without the role                    | disabled control + reason |
 *
 * A read is **never** `forbidden`: a non-member gets 404 so the endpoint cannot
 * be used as an existence oracle (spec §4.7, AC-22). `forbidden` therefore only
 * exists for an explicit 403 (e.g. a revoked API key scope).
 *
 * ## Role matrix (S6.4, all through `useHasRole` — no inline role checks)
 *
 * | capability              | roles            |
 * |-------------------------|------------------|
 * | `canAnalyze`            | admin, editor    |
 * | `canAdopt`              | admin, editor    |
 * | `canEditAddendum`       | admin, editor    |
 * | `canDispose`            | admin, approver  |
 * | `canForce`              | admin, approver  |
 *
 * Viewer: read-only. Every disabled control shows its reason next to it —
 * nothing disappears, so an approver can see that the capability exists.
 *
 * Because the change-impact **write** path is wired up in S6.11 (not this
 * slice), analyze/adopt/dispose are disabled with the follow-up slice named as
 * the reason (`CR_IMPACT_WRITE_ENDPOINTS_AVAILABLE === false`, see
 * `api/change-requests.ts`). That is honest: a button that cannot complete its
 * preconditions yet is worse than a disabled one that says so.
 *
 * ## Accessibility (baseline only — the WCAG verdict is `accessibility-specialist`'s)
 *
 * - one `<h1>` (PageHeader) and a flat `h2` section order;
 * - `aria-expanded`/`aria-controls` on the addendum disclosure and on every
 *   chain disclosure;
 * - `aria-busy` on the refresh/analyze controls;
 * - `role="alert"` for a failed action, mounted next to the control that
 *   caused it;
 * - `role="status" aria-live="polite"` only mounted **with** content;
 * - focus moves to the affected section heading after an action completes
 *   (refresh → run heading, addendum save → addendum heading) so a keyboard
 *   user is not dropped back to `<body>`;
 * - markdown renders through `<MarkdownText>` (no raw HTML, sanitised URLs).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";

import {
  changeRequestsApi,
  CR_IMPACT_WRITE_ENDPOINTS_AVAILABLE,
  type ChangeRequest,
  type ChangeRequestImpactContext,
} from "../../api/change-requests";
import { getApiErrorMeta } from "../../api/client";
import { useAuth } from "../../context/AuthContext";
import { useHasRole } from "../../hooks/useHasRole";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { Badge } from "../shared/Badge";
import { EmptyState } from "../shared/EmptyState";
import { PageHeader } from "../shared/PageHeader";
import { ChangeSetTable } from "./ChangeSetTable";
import { ImpactFindingsTable } from "./ImpactFindingsTable";
import { ImpactRunPanel } from "./ImpactRunPanel";
import { ImpactWarnings } from "./ImpactWarnings";
import { MarkdownText } from "./MarkdownText";
import { resolveImpactErrorCopy } from "./error-copy";
import styles from "./ChangeRequests.module.css";

type ViewState =
  | { kind: "loading" }
  | { kind: "notFound" }
  | { kind: "forbidden" }
  | { kind: "error"; error: unknown }
  | { kind: "ready"; detail: ChangeRequest; context: ChangeRequestImpactContext };

/** Short, human-sized id for the requestor (the CR read carries no name). */
function shortId(value: string | null | undefined): string | null {
  if (!value) return null;
  return value.length > 8 ? value.slice(0, 8) : value;
}

export function ChangeRequestDetailView(): JSX.Element {
  const { id } = useParams<{ id: string }>();
  const { t } = useTranslation();
  const hasRole = useHasRole();
  const { user } = useAuth();
  const navigate = useNavigate();

  const [state, setState] = useState<ViewState>({ kind: "loading" });
  const [isBusy, setIsBusy] = useState(false);
  const [failedReason, setFailedReason] = useState<string | null>(null);
  const [truncatedReason, setTruncatedReason] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [actionError, setActionError] = useState<unknown>(null);

  const [addendumOpen, setAddendumOpen] = useState(false);
  const [assessmentDraft, setAssessmentDraft] = useState("");
  const [reasonDraft, setReasonDraft] = useState("");
  const [addendumSaving, setAddendumSaving] = useState(false);
  const [addendumError, setAddendumError] = useState<string | null>(null);
  const addendumHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const reasonInputRef = useRef<HTMLTextAreaElement | null>(null);

  const canAnalyze = hasRole("editor");
  const canAdopt = hasRole("editor");
  const canEditAddendum = hasRole("editor");
  const canDispose = hasRole("approver");
  const canForce = hasRole("approver");

  const load = useCallback(async (): Promise<void> => {
    if (!id) {
      setState({ kind: "notFound" });
      return;
    }
    setIsBusy(true);
    setActionError(null);
    try {
      const [detail, context] = await Promise.all([
        changeRequestsApi.get(id),
        changeRequestsApi.getImpactContext(id),
      ]);
      let reason: string | null = null;
      let truncated: string | null = null;
      const analysis = context.latest_analysis;
      if (analysis && (analysis.status === "failed" || analysis.truncated)) {
        // `latest_analysis` is a light profile: the failure reason and the
        // truncation reason only exist on the run read. Losing this second call
        // must not lose the page, so it degrades to "no reason given".
        try {
          const run = await changeRequestsApi.getImpactRun(id, analysis.id);
          reason = run.error;
          truncated = run.truncated_reason;
        } catch {
          reason = null;
          truncated = null;
        }
      }
      setFailedReason(reason);
      setTruncatedReason(truncated);
      setState({ kind: "ready", detail, context });
    } catch (error) {
      const meta = getApiErrorMeta(error);
      const copy = resolveImpactErrorCopy(error);
      if (meta.status === 403) setState({ kind: "forbidden" });
      else if (meta.status === 404 || copy.key === "NOT_FOUND") {
        setState({ kind: "notFound" });
      } else setState({ kind: "error", error });
    } finally {
      setIsBusy(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  // S6.13: after a completed action, put focus back on the section the action
  // changed. Without this a keyboard user lands on <body> once the control
  // that had focus is re-rendered.
  const focusSection = useCallback((domId: string): void => {
    // A microtask: the target must exist in the committed tree.
    queueMicrotask(() => {
      const node = document.getElementById(domId);
      node?.focus();
    });
  }, []);

  const onRefresh = (): void => {
    void load().then(() => {
      setAnnouncement(t("changeRequests.run.refreshed"));
      focusSection("cr-impact-run-heading");
    });
  };

  const onSaveAddendum = (): void => {
    if (state.kind !== "ready" || !id) return;
    if (reasonDraft.trim() === "") {
      setAddendumError(t("changeRequests.summary.reasonRequired"));
      reasonInputRef.current?.focus();
      return;
    }
    setAddendumSaving(true);
    setAddendumError(null);
    setActionError(null);
    void changeRequestsApi
      .updateAddendum(id, {
        impact_assessment: assessmentDraft,
        impact_override_reason: reasonDraft,
      })
      .then((updated) => {
        setState((prev) =>
          prev.kind === "ready"
            ? {
                ...prev,
                detail: {
                  ...prev.detail,
                  impact_assessment: updated.impact_assessment,
                  impact_override_reason: updated.impact_override_reason,
                  impact_source: updated.impact_source ?? prev.detail.impact_source,
                },
              }
            : prev,
        );
        setAddendumOpen(false);
        setAnnouncement(t("changeRequests.summary.saved"));
        focusSection("change-request-addendum-heading");
      })
      .catch((error: unknown) => {
        setActionError(error);
        setAddendumError(t("changeRequests.summary.saveFailed"));
      })
      .finally(() => setAddendumSaving(false));
  };

  if (state.kind === "loading") {
    return (
      <div className={styles.page} data-testid="change-request-loading">
        <EmptyState
          variant="loading"
          label={t("changeRequests.loading")}
          testId="change-request-skeleton"
        />
      </div>
    );
  }

  if (state.kind === "notFound") {
    return (
      <div className={styles.page} data-testid="change-request-not-found">
        <EmptyState
          variant="empty"
          title={t("changeRequests.notFoundTitle")}
          description={t("changeRequests.notFoundDescription")}
          testId="change-request-not-found-state"
          actions={[
            {
              label: t("changeRequests.notFoundAction"),
              testId: "change-request-not-found-action",
              onClick: () => navigate("/reviews"),
            },
          ]}
        />
      </div>
    );
  }

  if (state.kind === "forbidden") {
    return (
      <div className={styles.page} data-testid="change-request-forbidden">
        <EmptyState
          variant="forbidden"
          requiredRole={t("changeRequests.requestor")}
          grantedBy={t("changeRequests.errors.PERMISSION_DENIED")}
          testId="change-request-forbidden-state"
        />
      </div>
    );
  }

  if (state.kind === "error") {
    const copy = resolveImpactErrorCopy(state.error);
    return (
      <div className={styles.page} data-testid="change-request-load-error">
        <EmptyState
          variant="error"
          title={t("changeRequests.loadFailedTitle")}
          description={t(`changeRequests.errors.${copy.key}`)}
          onRetry={() => void load()}
          retryLabel={t("changeRequests.retry")}
          testId="change-request-error-state"
        />
      </div>
    );
  }

  const { detail, context } = state;
  const header = context.change_request;
  const isRequestor = Boolean(detail.requestor_id) && detail.requestor_id === user?.id;
  const requestorName =
    detail.reporter?.kind === "external" && detail.reporter.name
      ? detail.reporter.name
      : shortId(detail.requestor_id);
  const impactSource = detail.impact_source ?? header.impact_source;
  const sourceLabel =
    impactSource === "none" ||
    impactSource === "analysis" ||
    impactSource === "manual" ||
    impactSource === "hybrid"
      ? t(`changeRequests.impactSource.${impactSource}`)
      : impactSource;
  const analyzeUnavailableReason = CR_IMPACT_WRITE_ENDPOINTS_AVAILABLE
    ? null
    : t("changeRequests.gate.writeUnavailable");

  const actionErrorCopy = actionError ? resolveImpactErrorCopy(actionError) : null;

  return (
    <div className={styles.page} data-testid="change-request-detail">
      <PageHeader
        title={detail.title}
        summary={`${t("changeRequests.status")}: ${header.status}`}
        testId="change-request-header"
      />

      <dl className={styles.metaRow} data-testid="change-request-meta">
        <div>
          <dt>{t("changeRequests.status")}</dt>
          <dd data-testid="change-request-status">
            <Badge variant={resolveBadgeVariant(header.status)}>{header.status}</Badge>
          </dd>
        </div>
        <div>
          <dt>{t("changeRequests.requestor")}</dt>
          <dd data-testid="change-request-requestor">
            {requestorName ?? t("changeRequests.requestorUnknown")}
          </dd>
        </div>
        <div>
          <dt>{t("changeRequests.baseline")}</dt>
          <dd data-testid="change-request-baseline">
            {context.baseline ? context.baseline.name : t("changeRequests.noBaseline")}
          </dd>
        </div>
        {detail.change_reason || header.change_reason ? (
          <div>
            <dt>{t("changeRequests.changeReason")}</dt>
            <dd>{detail.change_reason || header.change_reason}</dd>
          </div>
        ) : null}
      </dl>

      {isRequestor ? (
        <p className={styles.gateNote} data-testid="change-request-self-approval-hint">
          {t("changeRequests.selfApprovalHint")}
        </p>
      ) : null}

      {announcement ? (
        <p
          className={styles.statusRegion}
          role="status"
          aria-live="polite"
          data-testid="cr-impact-status-region"
        >
          {announcement}
        </p>
      ) : null}

      {actionErrorCopy ? (
        <p className={styles.stateError} role="alert" data-testid="cr-impact-error">
          {t(`changeRequests.errors.${actionErrorCopy.key}`)}
          {actionErrorCopy.serverMessage ? (
            <span className={styles.hint}> {actionErrorCopy.serverMessage}</span>
          ) : null}
        </p>
      ) : null}

      {/* -- summary + provenance ---------------------------------------- */}
      <section
        className={styles.section}
        aria-labelledby="change-request-summary-heading"
        data-testid="change-request-summary"
      >
        <h2 id="change-request-summary-heading" className={styles.sectionHeading}>
          {t("changeRequests.summary.heading")}
        </h2>
        <p className={styles.provenance} data-testid="change-request-provenance">
          <span>{t("changeRequests.provenance.label")}</span>
          {": "}
          <span>{t("changeRequests.provenance.source")}</span> = {sourceLabel}
          {detail.summary_run_id ? (
            <>
              {" · "}
              <span>{t("changeRequests.provenance.run")}</span> ={" "}
              <span className={styles.mono}>{shortId(detail.summary_run_id)}</span>
            </>
          ) : null}
          {detail.impact_generated_at ? (
            <>
              {" · "}
              <span>{t("changeRequests.provenance.generatedAt")}</span> ={" "}
              {detail.impact_generated_at}
            </>
          ) : null}
        </p>
        {detail.impact_summary ? (
          <MarkdownText testId="change-request-summary-text">
            {detail.impact_summary}
          </MarkdownText>
        ) : (
          <p className={styles.muted}>{t("changeRequests.summary.empty")}</p>
        )}
      </section>

      {/* -- addendum (not gate-relevant) -------------------------------- */}
      <section
        className={styles.section}
        aria-labelledby="change-request-addendum-heading"
        data-testid="change-request-addendum"
      >
        <div className={styles.sectionHeadRow}>
          <h2
            id="change-request-addendum-heading"
            ref={addendumHeadingRef}
            tabIndex={-1}
            className={styles.sectionHeading}
          >
            {t("changeRequests.summary.addendumHeading")}{" "}
            <span className={styles.badgeNote}>
              {t("changeRequests.summary.addendumNotGateRelevant")}
            </span>
          </h2>
          {canEditAddendum ? (
            <button
              type="button"
              className="btn-secondary"
              data-testid="change-request-addendum-toggle"
              aria-expanded={addendumOpen}
              aria-controls="change-request-addendum-region"
              onClick={() => {
                setAddendumOpen((open) => !open);
                setAssessmentDraft(detail.impact_assessment ?? "");
                setReasonDraft(detail.impact_override_reason ?? "");
                setAddendumError(null);
              }}
            >
              {t("changeRequests.summary.edit")}
            </button>
          ) : (
            <p className={styles.gateNote} data-testid="change-request-addendum-readonly">
              {t("changeRequests.summary.readOnly")}
            </p>
          )}
        </div>

        {detail.impact_assessment ? (
          <MarkdownText testId="change-request-addendum-text">
            {detail.impact_assessment}
          </MarkdownText>
        ) : (
          <p className={styles.muted}>{t("changeRequests.summary.addendumEmpty")}</p>
        )}

        {addendumOpen ? (
          <div
            id="change-request-addendum-region"
            className={styles.addendumEditor}
            data-testid="change-request-addendum-editor"
          >
            {detail.impact_override_reason ? (
              <p className={styles.hint}>
                {t("changeRequests.provenance.label")}: {detail.impact_override_reason}
              </p>
            ) : null}
            <label className={styles.formLabel} htmlFor="change-request-addendum-input">
              {t("changeRequests.summary.addendumHeading")}
            </label>
            <textarea
              id="change-request-addendum-input"
              className="field-textarea"
              rows={5}
              value={assessmentDraft}
              data-testid="change-request-addendum-input"
              onChange={(event) => setAssessmentDraft(event.target.value)}
            />
            <label className={styles.formLabel} htmlFor="change-request-addendum-reason">
              {t("changeRequests.summary.reasonLabel")}
            </label>
            <p className={styles.hint}>{t("changeRequests.summary.reasonHint")}</p>
            <textarea
              id="change-request-addendum-reason"
              ref={reasonInputRef}
              className="field-textarea"
              rows={2}
              value={reasonDraft}
              aria-invalid={addendumError !== null}
              data-testid="change-request-addendum-reason"
              onChange={(event) => setReasonDraft(event.target.value)}
              required
            />
            {addendumError ? (
              <p className={styles.stateError} role="alert" data-testid="change-request-addendum-error">
                {addendumError}
              </p>
            ) : null}
            <div className={styles.actionRow}>
              <button
                type="button"
                className="btn-primary"
                data-testid="change-request-addendum-save"
                aria-busy={addendumSaving}
                disabled={addendumSaving}
                onClick={onSaveAddendum}
              >
                {t("changeRequests.summary.save")}
              </button>
              <button
                type="button"
                className="btn-secondary"
                data-testid="change-request-addendum-cancel"
                onClick={() => setAddendumOpen(false)}
              >
                {t("changeRequests.summary.cancel")}
              </button>
            </div>
          </div>
        ) : null}
      </section>

      {/* -- key figures -------------------------------------------------- */}
      <section
        className={styles.section}
        aria-labelledby="change-request-stats-heading"
        data-testid="change-request-stats"
      >
        <h2 id="change-request-stats-heading" className={styles.sectionHeading}>
          {t("changeRequests.stats.heading")}
        </h2>
        <dl className={styles.counterList}>
          <div>
            <dt>{t("changeRequests.stats.blocking")}</dt>
            <dd className={styles.numericBold}>{context.impact_stats.blocking_count}</dd>
          </div>
          <div>
            <dt>{t("changeRequests.stats.coverage")}</dt>
            <dd className={styles.numericBold}>
              {t("changeRequests.stats.coverageValue", {
                covered: context.coverage.covered,
                total: context.coverage.requirements_affected,
              })}
            </dd>
          </div>
          <div>
            <dt>{t("changeRequests.stats.linkedTests")}</dt>
            <dd className={styles.numericBold}>{context.test_evidence.linked_test_cases}</dd>
          </div>
          <div>
            <dt>{t("changeRequests.stats.lastRun")}</dt>
            <dd>
              {context.test_evidence.last_run_status ?? t("changeRequests.stats.lastRunNone")}
            </dd>
          </div>
        </dl>
      </section>

      <ImpactWarnings warnings={context.warnings} />

      <ImpactRunPanel
        analysis={context.latest_analysis}
        policy={context.policy}
        stats={context.impact_stats}
        findingsCount={context.findings_count}
        graphTruncated={context.graph_truncated}
        truncatedReason={truncatedReason}
        failedReason={failedReason}
        canAnalyze={canAnalyze}
        canForce={canForce}
        analyzeUnavailableReason={analyzeUnavailableReason}
        isBusy={isBusy}
        onRefresh={onRefresh}
      />

      <ChangeSetTable items={context.affected_items} />

      <ImpactFindingsTable
        findings={context.findings}
        totalCount={context.findings_count}
        truncated={context.findings_truncated}
        canDispose={canDispose}
        canAdopt={canAdopt}
        disposeReason={
          canDispose
            ? analyzeUnavailableReason
            : t("changeRequests.gate.dispose")
        }
        adoptReason={
          canAdopt ? analyzeUnavailableReason : t("changeRequests.gate.adopt")
        }
      />

      {context.audit_findings.length > 0 ? (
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
              <caption className="visually-hidden">
                {t("changeRequests.stats.auditHeading")}
              </caption>
              <thead>
                <tr>
                  <th scope="col">{t("changeRequests.stats.auditRule")}</th>
                  <th scope="col">{t("changeRequests.stats.auditSeverity")}</th>
                  <th scope="col">{t("changeRequests.stats.auditMessage")}</th>
                </tr>
              </thead>
              <tbody>
                {context.audit_findings.map((finding, index) => (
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
                        {finding.severity}
                      </Badge>
                    </td>
                    <td>{finding.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </div>
  );
}
