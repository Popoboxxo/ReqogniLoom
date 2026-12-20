/**
 * ARCH-L1-001 ReactFrontend — GoalDetail (REQ-L2-TE-020).
 *
 * Detail pane of the Goals split view (UI concept ch. 12.4 / 12.6 / 12.11).
 * Until now the route had no detail view at all — title, status and version
 * were crammed into a list row and nothing else about a Goal was reachable.
 *
 * Shows, in the order the concept prescribes:
 *   1. identity row  — <ArtifactId>, <StatusBadge>, <VersionBadge>
 *   2. title + description
 *   3. actions       — edit (= new lineage version) plus one button per move
 *                      the WorkflowEngine currently allows (issue #220: never
 *                      gated on hardcoded state names — a workspace may
 *                      customise its Goal state machine, ADR-06). The archive
 *                      move is separated out and danger-styled (issue #238):
 *                      it takes the goal out of the list, so it must not look
 *                      like the approve/rework buttons beside it.
 *
 * Version history is NOT rendered here any more (issue #219): it now lives in
 * the `<ArtifactInspector>` sidebar the page mounts next to this pane, whose
 * `VersionPanel` reads the very same `GET /goals/{id}/versions/` endpoint and
 * additionally offers switch/compare. Two surfaces for one job is exactly
 * what ch. 3.4 ("Eine Fläche, eine Aufgabe") forbids — same reason
 * RiskEditors keeps its version list only in the sidebar.
 *
 * Trace links are NOT rendered here either since #1762/M4: the derivation
 * chain moved into the split view's own spine slot (the page owns it), so
 * scrolling this pane cannot move it. What remains here is the identity row —
 * the artifact head of the route, per spec §2.2: id + workflow status +
 * version, one home each.
 *
 * Mutations are delegated upwards: the page owns the API calls so that a
 * rejected action surfaces in exactly one place (ch. 12.12).
 */

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { goalsApi } from "../../api/goals";
import { getApiErrorMeta } from "../../api/client";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { VersionBadge } from "../shared/VersionBadge";
import { isArchiveTransition } from "./goal-workflow";
import type { WorkflowAllowedTransition } from "../../api/workflow-transitions";
import type { Goal } from "../../types";
import styles from "./Goals.module.css";

export interface GoalDetailProps {
  goal: Goal;
  onEdit: (goal: Goal) => void;
  /**
   * Perform one of the moves the WorkflowEngine currently allows. The whole
   * transition descriptor is handed over (not just the target state) so the
   * page can honour `requires_change_reason` without re-deriving it, and can
   * confirm the archive move before it runs.
   */
  onTransition: (goal: Goal, transition: WorkflowAllowedTransition) => void;
}

export function GoalDetail({ goal, onEdit, onTransition }: GoalDetailProps): JSX.Element {
  const { t } = useTranslation();
  const [transitions, setTransitions] = useState<WorkflowAllowedTransition[]>([]);
  // M-1264: a failed lookup used to be indistinguishable from "no moves".
  // Expected refusals (no workflow / no permission) keep degrading quietly,
  // but a network error or a 5xx is a real failure and is stated.
  const [transitionsError, setTransitionsError] = useState(false);
  const [transitionsReload, setTransitionsReload] = useState(0);

  // Issue #220: the lifecycle controls are driven by the WorkflowEngine, not
  // by string equality against hardcoded German state names. A workspace may
  // customise its Goal state machine (ADR-06), so which moves exist — and
  // what they are called — is only knowable from the server. Same contract
  // and same "render allowed_transitions as actions" shape ReviewsView and
  // WorkflowStatusEditor use for every other artifact type.
  //
  // `goal.status` is in the dependency list on purpose: a completed
  // transition changes it, which must re-fetch the now-different move set.
  useEffect(() => {
    let cancelled = false;
    setTransitionsError(false);
    void (async () => {
      try {
        const resp = await goalsApi.getTransitions(goal.id);
        if (cancelled) return;
        setTransitions(Array.isArray(resp?.allowed_transitions) ? resp.allowed_transitions : []);
      } catch (err) {
        if (cancelled) return;
        setTransitions([]);
        const status = getApiErrorMeta(err).status;
        // A 404 means "no workflow configured for this workspace/type"; a
        // 403 means the caller may not move it. Both degrade to a read-only
        // detail pane rather than an error banner — the edit action stays
        // usable (WorkflowStatusEditor does the same). Everything else
        // (network failure, timeout, 5xx) is NOT an expected refusal and
        // must not be silently presented as "there are no moves".
        if (status !== 404 && status !== 403) {
          setTransitionsError(true);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [goal.id, goal.status, transitionsReload]);

  // The archive move is destructive from the user's point of view (the goal
  // leaves the list), so it is pulled out of the lifecycle row and rendered
  // last, danger-styled — see goal-workflow.ts for why this is classified
  // rather than name-matched.
  const lifecycleTransitions = transitions.filter((tr) => !isArchiveTransition(tr.target_state));
  const archiveTransitions = transitions.filter((tr) => isArchiveTransition(tr.target_state));

  return (
    <article data-testid="goal-detail">
      {/* 1. Identity — ch. 12.4, same order and representation as the tree.
          This is the route's artifact head (#1762/M4, spec §2.2): id, workflow
          status and version live here and nowhere else. */}
      <div className={styles.goalIdentityRow} data-testid="goal-artifact-head">
        <ArtifactId
          testId="goal-artifact-id"
          // A Goal has no semantic uid; the lineage prefix is the stable
          // handle that survives across all versions of one goal.
          fallback={goal.lineage_id.slice(0, 8)}
          copyValue={goal.lineage_id}
        />
        <StatusBadge status={goal.status} testId="goal-status" />
        <VersionBadge version={goal.sequence_number} />
      </div>

      {/* 2. Title + description */}
      <h2 data-testid="goal-detail-title" className={styles.detailTitle}>
        {goal.title}
      </h2>

      <p
        data-testid="goal-detail-description"
        className={`${styles.detailDescription} ${goal.description ? "" : styles.detailDescriptionEmpty}`}
      >
        {goal.description || t("goals.noDescription", "Keine Beschreibung.")}
      </p>

      {/* 3. Actions */}
      <div className={styles.detailActions}>
        <button
          type="button"
          className="btn-secondary"
          data-testid="goal-edit-button"
          onClick={() => onEdit(goal)}
        >
          {t("goals.edit", "Bearbeiten")}
        </button>
        {lifecycleTransitions.map((transition, index) => (
          <button
            key={transition.target_state}
            type="button"
            // The first available move is the primary one; a customised
            // workflow may offer several (e.g. approve / rework).
            className={index === 0 ? "btn-primary" : "btn-secondary"}
            data-testid={`goal-transition-${transition.target_state}`}
            onClick={() => onTransition(goal, transition)}
          >
            {/* Label comes from the target state, with a translation only
                for the states the stock `goal_default` preset ships. Any
                custom state falls back to its own name, which is still
                better than a wrong hardcoded label. */}
            {t(`goals.transition.${transition.target_state}`, {
              defaultValue: transition.target_state,
            })}
          </button>
        ))}
        {archiveTransitions.map((transition) => (
          <button
            key={transition.target_state}
            type="button"
            className="btn-danger"
            data-testid={`goal-transition-${transition.target_state}`}
            onClick={() => onTransition(goal, transition)}
          >
            {t(`goals.transition.${transition.target_state}`, {
              defaultValue: transition.target_state,
            })}
          </button>
        ))}
      </div>

      {transitionsError && (
        <p role="alert" data-testid="goal-transitions-error" className={styles.error}>
          {t(
            "goals.transitionsError",
            "Die möglichen Statuswechsel konnten nicht geladen werden."
          )}{" "}
          <button
            type="button"
            className="btn-secondary"
            data-testid="goal-transitions-retry"
            onClick={() => setTransitionsReload((n) => n + 1)}
          >
            {t("actions.retry", "Erneut versuchen")}
          </button>
        </p>
      )}
    </article>
  );
}

GoalDetail.displayName = "GoalDetail";
