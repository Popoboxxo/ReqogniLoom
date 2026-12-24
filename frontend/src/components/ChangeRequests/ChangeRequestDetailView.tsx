/**
 * ARCH-L1-001 ReactFrontend — ChangeRequestDetailView (spec §4.8 / plan S6.2).
 *
 * leaf_id: COMP-AS-021 (ChangeRequest read surface)
 * req_id:  REQ-157 (Change Request / CCB), AC-14 (CR detail view)
 *
 * The **only** change-request detail surface in the SPA. Route:
 * `/change-requests/:id`, registered in `NavigationShell`'s `<Routes>`.
 * A list surface now exists as `ChangeRequestsListPage` at `/change-requests`;
 * specific CRs are reached from that list, the reviews queue, and direct links
 * from `BaselineDriftBadge` / `BaselineRollbackPanel`.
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
 * The S5.6 write surface is **REST-only because the MCP transport is
 * API-key-only** (spec §4.6, AC-27) — not because the SPA lacks the routes.
 * Finding/chain dispositions (`PATCH .../impact-findings|chains/{id}/`) and
 * adoption (`POST .../adopt/`) are wired here; starting an analysis is a
 * separate slice and stays disabled with `gate.analyzeUnwired` as its reason.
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
import { useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";

import {
  changeRequestsApi,
  type ChangeRequest,
  type ChangeRequestImpactContext,
  type ImpactChain,
  type ImpactDisposition,
  type ImpactFinding,
} from "../../api/change-requests";
import type {
  WorkflowAllowedTransition,
  WorkflowTransitionsResponse,
} from "../../api/workflow-transitions";
import { getApiErrorMeta } from "../../api/client";
import { useAuth } from "../../context/AuthContext";
import { useHasRole } from "../../hooks/useHasRole";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { Badge } from "../shared/Badge";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { EmptyState } from "../shared/EmptyState";
import { PageHeader } from "../shared/PageHeader";
import { ChangeRequestAddendumSection } from "./ChangeRequestAddendumSection";
import { ChangeRequestAuditFindings } from "./ChangeRequestAuditFindings";
import { ChangeRequestTransitionsSection } from "./ChangeRequestTransitionsSection";
import { ChangeSetTable } from "./ChangeSetTable";
import { ImpactFindingsTable } from "./ImpactFindingsTable";
import { ImpactRunPanel } from "./ImpactRunPanel";
import { ImpactWarnings } from "./ImpactWarnings";
import { MarkdownText } from "./MarkdownText";
import { resolveImpactErrorCopy, impactAnchorTestId, type ImpactErrorAnchor } from "./error-copy";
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

  const [state, setState] = useState<ViewState>({ kind: "loading" });
  const [isBusy, setIsBusy] = useState(false);
  const [failedReason, setFailedReason] = useState<string | null>(null);
  const [truncatedReason, setTruncatedReason] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [actionError, setActionError] = useState<unknown>(null);
  // FE-03: monotonically increasing run ids. Every new run supersedes the
  // previous one, so a late response (route change, refresh, action refetch)
  // can never overwrite the newer view state.
  const loadGenerationRef = useRef(0);
  const transitionsGenerationRef = useRef(0);

  const [addendumOpen, setAddendumOpen] = useState(false);
  const [assessmentDraft, setAssessmentDraft] = useState("");
  const [reasonDraft, setReasonDraft] = useState("");
  const [addendumSaving, setAddendumSaving] = useState(false);
  const [addendumError, setAddendumError] = useState<string | null>(null);
  const addendumHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const reasonInputRef = useRef<HTMLTextAreaElement | null>(null);

  // S6.11 — the CCB lifecycle. The transitions GET is a separate, fail-soft
  // read: losing it degrades the action block to "unavailable", never the page.
  const [transitions, setTransitions] = useState<WorkflowTransitionsResponse | null>(null);
  const [transitionsLoading, setTransitionsLoading] = useState(true);
  const [pendingTransition, setPendingTransition] = useState<WorkflowAllowedTransition | null>(
    null
  );
  const [transitionReason, setTransitionReason] = useState("");
  const [transitionReasonMissing, setTransitionReasonMissing] = useState(false);
  const [transitionBusy, setTransitionBusy] = useState(false);
  const [transitionError, setTransitionError] = useState<unknown>(null);
  const [transitionMessage, setTransitionMessage] = useState<string | null>(null);
  const transitionsHeadingRef = useRef<HTMLHeadingElement | null>(null);
  const transitionReasonRef = useRef<HTMLTextAreaElement | null>(null);

  // S5.6 write surface (REST-only): dispositions, chain overrides and adoption.
  // One shared busy flag — the routes mutate the same run, so overlapping
  // writes would race their own refetch.
  const [impactWriteBusy, setImpactWriteBusy] = useState(false);
  const [impactWriteError, setImpactWriteError] = useState<unknown>(null);
  const [adoptTarget, setAdoptTarget] = useState<ImpactFinding | null>(null);

  const canAnalyze = hasRole("editor");
  const canAdopt = hasRole("editor");
  const canEditAddendum = hasRole("editor");
  const canDispose = hasRole("approver");
  const canForce = hasRole("approver");
  // S6.11: the server already filters `allowed_transitions` by role, so this
  // gate exists only to *explain* an empty list instead of leaving a silent
  // gap. `admin` supersets both, per `useHasRole`.
  const canTransition = hasRole("editor") || hasRole("approver");

  const load = useCallback(
    async (isCancelled: () => boolean = () => false): Promise<boolean> => {
      if (!id) {
        setState({ kind: "notFound" });
        return false;
      }
      const generation = ++loadGenerationRef.current;
      // #audit FE-03: a navigation from CR A to CR B starts a second run
      // while A's response may still be in flight. The late A payload must
      // not overwrite B's header/impact/transitions. The same race exists
      // between an ACTION refetch (refresh, post-transition, 409 recovery)
      // and the route's own reload, so both are covered by the generation:
      // only the newest run may write state.
      const isStale = (): boolean => isCancelled() || generation !== loadGenerationRef.current;
      setIsBusy(true);
      setActionError(null);
      try {
        const [detail, context] = await Promise.all([
          changeRequestsApi.get(id),
          changeRequestsApi.getImpactContext(id),
        ]);
        if (isStale()) return false;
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
        if (isStale()) return false;
        setFailedReason(reason);
        setTruncatedReason(truncated);
        setState({ kind: "ready", detail, context });
        return true;
      } catch (error) {
        if (isStale()) return false;
        const meta = getApiErrorMeta(error);
        const copy = resolveImpactErrorCopy(error);
        if (meta.status === 403) setState({ kind: "forbidden" });
        else if (meta.status === 404 || copy.key === "NOT_FOUND") {
          setState({ kind: "notFound" });
        } else setState({ kind: "error", error });
        return false;
      } finally {
        if (!isStale()) setIsBusy(false);
      }
    },
    [id]
  );

  useEffect(() => {
    let cancelled = false;
    void load(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [load]);

  const loadTransitions = useCallback(
    async (isCancelled: () => boolean = () => false): Promise<void> => {
      if (!id) {
        setTransitions(null);
        setTransitionsLoading(false);
        return;
      }
      const generation = ++transitionsGenerationRef.current;
      // FE-03, same race as `load`: an action refetch must not write the
      // transitions of a CR the user already navigated away from.
      const isStale = (): boolean =>
        isCancelled() || generation !== transitionsGenerationRef.current;
      setTransitionsLoading(true);
      try {
        const response = await changeRequestsApi.getTransitions(id);
        if (isStale()) return;
        setTransitions(response ?? null);
      } catch {
        // Fail soft: the read surface above is still the point of the page.
        if (isStale()) return;
        setTransitions(null);
      } finally {
        if (!isStale()) setTransitionsLoading(false);
      }
    },
    [id]
  );

  useEffect(() => {
    let cancelled = false;
    void loadTransitions(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [loadTransitions]);

  // S6.11 / S6.12: a rejected transition (409 `CHANGE_IMPACT_*`,
  // `CHANGE_SET_FROZEN`, stale workflow revision) is turned into its copy and
  // the copy's anchor is focused, so the approver lands on the section that
  // explains the refusal instead of on <body>.
  const focusAnchor = useCallback((anchor: ImpactErrorAnchor): void => {
    const headingId =
      anchor === "run"
        ? "cr-impact-run-heading"
        : anchor === "findings"
          ? "cr-impact-findings-heading"
          : anchor === "change-set"
            ? "cr-impact-change-set-heading"
            : anchor === "addendum"
              ? "change-request-addendum-heading"
              : null;
    queueMicrotask(() => {
      const node = headingId
        ? document.getElementById(headingId)
        : (() => {
            const testId = impactAnchorTestId(anchor);
            return testId ? document.querySelector<HTMLElement>(`[data-testid="${testId}"]`) : null;
          })();
      if (!node) return;
      if (!node.hasAttribute("tabindex")) node.setAttribute("tabindex", "-1");
      node.focus();
    });
  }, []);

  const postTransition = useCallback(
    async (transition: WorkflowAllowedTransition, reason: string): Promise<void> => {
      if (!id) return;
      setTransitionBusy(true);
      setTransitionError(null);
      setTransitionMessage(null);
      try {
        await changeRequestsApi.postTransition(
          id,
          transition.target_state,
          reason,
          transitions?.version
        );
        setPendingTransition(null);
        setTransitionReason("");
        setTransitionReasonMissing(false);
        // Refetch both halves: the status/impact context actually changed, and
        // the new state has a different allowed set.
        const [reloaded] = await Promise.all([load(), loadTransitions()]);
        // A superseded (navigated away) or failed reload must not announce the
        // old CR's transition on whatever view is current now.
        if (!reloaded) return;
        setTransitionMessage(
          t("changeRequests.transitions.done", {
            state: getWorkflowStatusLabel(transition.target_state, t),
          })
        );
        queueMicrotask(() => transitionsHeadingRef.current?.focus());
      } catch (err: unknown) {
        setTransitionError(err);
        focusAnchor(resolveImpactErrorCopy(err).anchor);
        // FE-03: a stale-revision / impact-gate 409 means the server state has
        // moved on. Refetch instead of leaving the approver on a stale action
        // block (the refreshed `transitions.version` makes the next attempt
        // legitimate).
        if (getApiErrorMeta(err).status === 409) {
          await Promise.all([load(), loadTransitions()]);
        }
      } finally {
        setTransitionBusy(false);
      }
    },
    [focusAnchor, id, load, loadTransitions, t, transitions?.version]
  );

  const onSelectTransition = useCallback(
    (transition: WorkflowAllowedTransition): void => {
      setTransitionError(null);
      setTransitionMessage(null);
      if (!transition.requires_change_reason) {
        void postTransition(transition, "");
        return;
      }
      setPendingTransition(transition);
      setTransitionReason("");
      setTransitionReasonMissing(false);
      queueMicrotask(() => transitionReasonRef.current?.focus());
    },
    [postTransition]
  );

  const onConfirmTransition = useCallback((): void => {
    if (!pendingTransition) return;
    if (pendingTransition.requires_change_reason && transitionReason.trim() === "") {
      setTransitionReasonMissing(true);
      transitionReasonRef.current?.focus();
      return;
    }
    void postTransition(pendingTransition, transitionReason.trim());
  }, [pendingTransition, postTransition, transitionReason]);

  // -- S5.6 dispositions / adoption ---------------------------------------
  const runImpactWrite = useCallback(
    async (operation: () => Promise<void>, anchor: ImpactErrorAnchor): Promise<void> => {
      setImpactWriteBusy(true);
      setImpactWriteError(null);
      try {
        await operation();
      } catch (err: unknown) {
        setImpactWriteError(err);
        focusAnchor(anchor);
      } finally {
        setImpactWriteBusy(false);
      }
    },
    [focusAnchor]
  );

  const onSetFindingDisposition = useCallback(
    (finding: ImpactFinding, disposition: ImpactDisposition, note: string): void => {
      if (!id) return;
      void runImpactWrite(async () => {
        await changeRequestsApi.setFindingDisposition(id, finding.id, {
          disposition,
          note,
          expected_version: finding.version,
        });
        await load();
        setAnnouncement(t("changeRequests.findings.dispositionSaved"));
      }, "findings");
    },
    [id, load, runImpactWrite, t]
  );

  const onSetChainDisposition = useCallback(
    (
      _finding: ImpactFinding,
      chain: ImpactChain,
      disposition: ImpactDisposition | null,
      note: string
    ): void => {
      if (!id) return;
      void runImpactWrite(async () => {
        await changeRequestsApi.setChainDisposition(id, chain.id, {
          disposition,
          note,
          expected_version: chain.version,
        });
        await load();
        setAnnouncement(t("changeRequests.findings.dispositionSaved"));
      }, "findings");
    },
    [id, load, runImpactWrite, t]
  );

  const onConfirmAdopt = useCallback((): void => {
    if (!id || !adoptTarget || state.kind !== "ready") return;
    const finding = adoptTarget;
    setAdoptTarget(null);
    void runImpactWrite(async () => {
      const result = await changeRequestsApi.adoptFinding(id, finding.id, state.detail.version);
      await load();
      setAnnouncement(
        t(
          result.created
            ? "changeRequests.findings.adoptDone"
            : "changeRequests.findings.adoptAlready"
        )
      );
    }, "change-set");
  }, [adoptTarget, id, load, runImpactWrite, state, t]);

  // S6.13: after a completed action, put focus back on the section the action
  // changed. Without this a keyboard user lands on <body> once the control
  // that had focus is re-rendered.
  const focusSection = useCallback((domId: string): void => {
    // A microtask: the target must exist in the committed tree.
    queueMicrotask(() => {
      const node =
        document.getElementById(domId) ??
        // Never lose focus silently to <body>: when the section is gone (the
        // page degraded to an error state) fall back to the page itself.
        document.querySelector<HTMLElement>(
          '[data-testid="change-request-load-error"], [data-testid="change-request-detail"]'
        );
      if (!node) return;
      // A heading is not focusable by default: without tabindex `focus()` is a
      // silent no-op and the keyboard user stays where they were.
      if (!node.hasAttribute("tabindex")) node.setAttribute("tabindex", "-1");
      node.focus();
    });
  }, []);

  const onRefresh = (): void => {
    void load().then((reloaded) => {
      // Announce success only when the reload actually landed: a failed or
      // superseded run leaves the page on its error/newer state, where
      // "refreshed" would be a lie.
      if (!reloaded) return;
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
            : prev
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
        {/* Issue #2299: this route IS the whole screen, so the not-found state
            must own the page's single <h1>. The former <EmptyState> rendered
            only <p> elements — a detail route with an unknown id had zero
            headings. */}
        <ArtifactNotFound
          level="h1"
          backTo="/reviews"
          backLabel={t("changeRequests.notFoundAction")}
          title={t("changeRequests.notFoundTitle")}
          body={t("changeRequests.notFoundDescription")}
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
  // The analysis write path is still unwired (a separate slice); the S5.6
  // disposition/adopt routes ARE wired, so their gate is role-only now.
  const analyzeUnavailableReason = canAnalyze
    ? t("changeRequests.gate.analyzeUnwired")
    : t("changeRequests.gate.analyze");
  const forceUnavailableReason = canForce
    ? t("changeRequests.gate.analyzeUnwired")
    : t("changeRequests.gate.force");
  const impactWriteErrorCopy = impactWriteError ? resolveImpactErrorCopy(impactWriteError) : null;

  const actionErrorCopy = actionError ? resolveImpactErrorCopy(actionError) : null;
  const transitionUnavailableReason = transitionsLoading
    ? null
    : canTransition
      ? null
      : t("changeRequests.gate.transition");

  return (
    <div className={styles.page} data-testid="change-request-detail">
      <PageHeader
        title={detail.title}
        summary={`${t("changeRequests.status")}: ${getWorkflowStatusLabel(header.status, t)} · ${t("changeRequests.tagline")}`}
        testId="change-request-header"
      />

      <dl className={styles.metaRow} data-testid="change-request-meta">
        <div>
          <dt>{t("changeRequests.status")}</dt>
          {/* The badge shows the translated label; `data-status` keeps the raw
              machine value on the same element as a locale-independent contract
              for E2E assertions (the label differs per language). */}
          <dd data-testid="change-request-status" data-status={header.status}>
            <Badge variant={resolveBadgeVariant(header.status)}>
              {getWorkflowStatusLabel(header.status, t)}
            </Badge>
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

      <ChangeRequestTransitionsSection
        transitions={transitions}
        loading={transitionsLoading}
        busy={transitionBusy}
        pending={pendingTransition}
        reason={transitionReason}
        reasonMissing={transitionReasonMissing}
        error={transitionError}
        message={transitionMessage}
        unavailableReason={transitionUnavailableReason}
        headingRef={transitionsHeadingRef}
        reasonRef={transitionReasonRef}
        onSelect={onSelectTransition}
        onConfirm={onConfirmTransition}
        onCancel={() => {
          setPendingTransition(null);
          setTransitionReason("");
          setTransitionReasonMissing(false);
        }}
        onReasonChange={(value) => {
          setTransitionReason(value);
          if (value.trim() !== "") setTransitionReasonMissing(false);
        }}
      />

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
          <MarkdownText testId="change-request-summary-text">{detail.impact_summary}</MarkdownText>
        ) : (
          <p className={styles.muted}>{t("changeRequests.summary.empty")}</p>
        )}
      </section>

      <ChangeRequestAddendumSection
        detail={detail}
        canEdit={canEditAddendum}
        open={addendumOpen}
        assessmentDraft={assessmentDraft}
        reasonDraft={reasonDraft}
        saving={addendumSaving}
        error={addendumError}
        headingRef={addendumHeadingRef}
        reasonRef={reasonInputRef}
        onToggle={() => {
          setAddendumOpen((open) => !open);
          setAssessmentDraft(detail.impact_assessment ?? "");
          setReasonDraft(detail.impact_override_reason ?? "");
          setAddendumError(null);
        }}
        onAssessmentChange={setAssessmentDraft}
        onReasonChange={setReasonDraft}
        onSave={onSaveAddendum}
        onCancel={() => setAddendumOpen(false)}
      />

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
        forceUnavailableReason={forceUnavailableReason}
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
        disposeReason={canDispose ? null : t("changeRequests.gate.dispose")}
        adoptReason={canAdopt ? null : t("changeRequests.gate.adopt")}
        writeError={
          impactWriteErrorCopy ? t(`changeRequests.errors.${impactWriteErrorCopy.key}`) : null
        }
        isWriteBusy={impactWriteBusy}
        onSetFindingDisposition={onSetFindingDisposition}
        onSetChainDisposition={onSetChainDisposition}
        onAdoptFinding={setAdoptTarget}
      />

      {adoptTarget ? (
        <ConfirmDialog
          title={t("changeRequests.findings.adoptConfirmTitle")}
          message={t("changeRequests.findings.adoptConfirmMessage")}
          confirmLabel={t("changeRequests.findings.adoptConfirm")}
          cancelLabel={t("changeRequests.findings.cancel")}
          onConfirm={onConfirmAdopt}
          onCancel={() => setAdoptTarget(null)}
          testId="cr-impact-adopt-confirm"
          isSubmitting={impactWriteBusy}
        />
      ) : null}

      <ChangeRequestAuditFindings findings={context.audit_findings} />
    </div>
  );
}
