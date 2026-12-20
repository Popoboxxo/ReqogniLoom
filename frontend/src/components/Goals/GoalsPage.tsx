/**
 * ARCH-L1-001 ReactFrontend — GoalsPage (REQ-L2-TE-020).
 *
 * Route: /goals (only reachable when the workspace's `goals_enabled` toggle
 * is on — gated in SidebarNavigation, see NAV_ITEMS).
 *
 * UI concept ch. 6 / 12.6: the route is a split view, not a stack of panels.
 *
 * Layout:
 *   PageHeader (one <h1>, always-visible summary, one primary action)
 *   SplitView
 *     left  — <GoalsTree>: "Haupt-Ziel" and "Ziele" as the two roots,
 *              with ListToolbar search/status-filter/sort above them
 *     right — <MainGoalPanel> | <GoalDetail>, with the shared
 *              <ArtifactInspector> sidebar beside it
 *   <GoalFormDialog>        — create / edit, modal (issue #238)
 *   <ArchiveConfirmDialog>  — the archive move (issue #238)
 *
 * Issue #238 brought the route onto the same shape every other artifact route
 * has: creation happens in a modal instead of inside the detail pane, the
 * archive move is confirmed and danger-styled instead of sitting unlabelled
 * among the lifecycle buttons, and the list rows/empty states are the shared
 * <ArtifactRow>/<EmptyState> primitives (see GoalsTree).
 *
 * Issue #219: the `<ArtifactInspector>` sidebar is mounted here for both
 * artifact types of this route — `kind="goal"` next to a selected Goal and
 * `kind="mainGoal"` next to the main goal panel. Its VersionPanel is what
 * finally makes Goal/MainGoal version history reachable; the wiring
 * (VERSION_SUPPORTED_KINDS / VERSIONS_FETCHERS) had existed but no component
 * rendered the sidebar.
 *
 * #1762/M4: the stacked sidebar became the tabbed `InspectorShell`, the split
 * view moved to the concept contract (`list`/`detail`/`spine`, no divider) and
 * the Goal's trace chain moved into the spine slot — scrolling the detail can
 * no longer move it. Both kinds share one tab-persistence slot, so switching
 * between them does not move the selected tab. `mainGoal` has no trace graph
 * (spec §3), so it gets no spine and no Links tab.
 *
 * The page owns all Goal mutations so that a rejected create / edit /
 * transition surfaces in exactly one place (ch. 12.12) — inside the dialog
 * while one is open, in the detail pane otherwise. MainGoal keeps its own
 * state inside <MainGoalPanel>: AI generation, manual authoring, release and
 * archiving are a self-contained flow on a different artifact type.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { fieldErrorsFromException } from "../shared/ArtifactForm/field-errors";
import { goalsApi } from "../../api/goals";
import { useWorkspace } from "../../context/WorkspaceContext";
import { PageHeader } from "../shared/PageHeader";
import { useInterviewStartCta } from "../shared/useInterviewStartCta";
import { InspectorShell } from "../shared/ArtifactInspector";
import type { VersionRef } from "../shared/ArtifactInspector";
import { TraceSpineFooter } from "../shared/TraceSpine";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { useTraceFooterVisible } from "../../hooks/useTraceFooterVisible";
import { useTreeWidth } from "../../hooks/useTreeWidth";
import { SplitView } from "../SplitView/SplitView";
import { resolveBadgeVariant } from "../../utils/statusBadge";
import { ArchiveConfirmDialog } from "./ArchiveConfirmDialog";
import { GoalDetail } from "./GoalDetail";
import { GoalFormDialog } from "./GoalFormDialog";
import type { GoalFormValues } from "./GoalFormDialog";
import { isArchiveTransition } from "./goal-workflow";
import { GOALS_ROOT_NODE_ID, GoalsTree, MAIN_GOAL_NODE_ID } from "./GoalsTree";
import { MainGoalPanel } from "./MainGoalPanel";
import type { WorkflowAllowedTransition } from "../../api/workflow-transitions";
import type { Goal, MainGoal } from "../../types";
import styles from "./Goals.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

/** Create/edit form state. `null` = no dialog, `{ editing: null }` = create. */
interface FormState {
  editing: Goal | null;
}

/** A confirmed-before-it-runs transition (currently only the archive move). */
interface PendingTransition {
  goal: Goal;
  transition: WorkflowAllowedTransition;
}

export default function GoalsPage(): JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { activeWorkspace, isLoadingWorkspace } = useWorkspace();
  // Shared with the other artifact routes so the CTA cannot drift.
  const interviewCta = useInterviewStartCta("Goal");
  const workspaceId = activeWorkspace?.id;

  const [goals, setGoals] = useState<Goal[]>([]);
  const [error, setError] = useState<string | null>(null);
  // ch. 13.5: never show an empty detail pane — the main goal is the anchor
  // of this route, so it is what an arriving user sees.
  const [selectedId, setSelectedId] = useState<string>(MAIN_GOAL_NODE_ID);
  const [form, setForm] = useState<FormState | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  // GitHub #1392: per-field half of a rejected create/version save, keyed by
  // the attribute name the server named in `details[].field`.
  const [formFieldErrors, setFormFieldErrors] = useState<Record<string, string[]>>({});
  const [pendingArchive, setPendingArchive] = useState<PendingTransition | null>(null);
  // Issue #219: the MainGoal the panel currently shows, so the inspector can
  // be mounted beside it. Reported upwards because the inspector is a sibling
  // of the whole detail column, not of the panel card.
  const [activeMainGoal, setActiveMainGoal] = useState<MainGoal | null>(null);
  /**
   * Issue #1405 / R1-07: where the CREATE dialog must return focus when it
   * closes. The header create action carries it directly (its `triggerRef`)
   * and `openCreateDialog` additionally snapshots the button the user actually
   * clicked, so the second create path (`GoalsTree onCreateNew`) restores to
   * its own button instead. See `openCreateDialog`.
   *
   * Deliberately create-only: the edit dialog is opened by `handleEdit`, whose
   * trigger (`goal-edit-button`) stays enabled while the dialog is open, so the
   * focus trap's own `document.activeElement` snapshot is the truthful owner
   * there. Handing this ref to the edit dialog would restore focus to the
   * header CTA instead — the button that did *not* open it (R1-08).
   */
  const dialogTriggerRef = useRef<HTMLButtonElement | null>(null);

  const loadGoals = useCallback(async (): Promise<void> => {
    if (!workspaceId) return;
    try {
      const list = await goalsApi.list(workspaceId);
      setGoals(Array.isArray(list) ? list : []);
      // Issue #221 finding 7: every caller of loadGoals happened to clear
      // `error` itself before calling it (handleSelect, runTransition, ...),
      // but loadGoals is also the effect that re-fetches on a bare
      // `workspaceId` change (workspace switch) — a stale error from the
      // previous workspace stayed on screen there even though the new
      // workspace's list loaded fine. A successful load must clear it here,
      // not rely on every future caller remembering to.
      setError(null);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    }
  }, [workspaceId]);

  useEffect(() => {
    void loadGoals();
  }, [loadGoals]);

  const selectedGoal = useMemo(
    () => goals.find((g) => g.id === selectedId) ?? null,
    [goals, selectedId]
  );

  // Defensive fix (issue #238 review finding 3): fall back to the main-goal
  // anchor whenever the selected Goal is missing from a freshly loaded list,
  // regardless of which state it moved into. Previously this only ran for
  // moves classified as "archive" (`isArchiveTransition`), which depends on
  // `resolveBadgeVariant` recognising the target state's warning family — an
  // unrecognised/custom state that still drops the row from
  // `GoalService.list_current()` used to leave the detail pane silently
  // empty (not the empty state, nothing) instead of falling back (ch. 13.5).
  useEffect(() => {
    if (selectedId === MAIN_GOAL_NODE_ID) return;
    if (!goals.some((g) => g.id === selectedId)) {
      setSelectedId(MAIN_GOAL_NODE_ID);
    }
  }, [goals, selectedId]);

  // Task 5 (Schnitt 2b): the derivation chain now lives inside the footer,
  // so this page only decides *whether* it is mounted. The MainGoal kind has
  // no trace graph (spec §3), so the footer is gated on a selected Goal.
  const [traceFooterVisible] = useTraceFooterVisible();
  // Task 9 / ADR-030: per-module persisted tree width (min matches minWidths[0]).
  const { treeWidth, defaultTreeWidth, setTreeWidth } = useTreeWidth("goals", { min: 350 });

  // #1762 (M4, mirrors M1–M3): the inspector's programmatic focus targets live
  // in the route, not in the shell — the shell must not know the detail area's
  // DOM (it only receives `coveredRef` for the `inert` bracket).
  const detailScrollRef = useRef<HTMLDivElement | null>(null);

  const focusInspectorHeading = useCallback((): void => {
    document.getElementById("inspector-heading")?.focus();
  }, []);

  // Spec §2.3 rule 1: the Links tab's summary line jumps into the spine. The
  // spine is a separate flex zone now, so this is the one place that knows its
  // first station.
  const focusSpine = useCallback((): void => {
    document.querySelector<HTMLElement>('[data-testid="trace-footer-station"]')?.focus();
  }, []);

  const summary = useMemo(() => {
    // Issue #220: no hardcoded state name here either. `resolveBadgeVariant`
    // is the codebase's shared status-semantics classifier (ch. 8.2) —
    // "success" is the family of done/approved/released states across every
    // artifact type and both locales, so a workspace that renamed its
    // approved state still gets a truthful count instead of a constant 0.
    const approved = goals.filter((g) => resolveBadgeVariant(g.status) === "success").length;
    return [
      t("goals.summary", { count: goals.length, defaultValue: `${goals.length} Ziele` }),
      t("goals.approvedSuffix", {
        count: approved,
        defaultValue: `${approved} freigegeben`,
      }),
    ].join(" · ");
  }, [goals, t]);

  const handleSelect = useCallback((id: string): void => {
    // The "Ziele" node is a grouping row, not an artifact — clicking it only
    // ever expands/collapses (the caret handles that itself).
    if (id === GOALS_ROOT_NODE_ID) return;
    setError(null);
    setSelectedId(id);
  }, []);

  const openCreateDialog = useCallback((): void => {
    // #1405: snapshot the trigger that opened the dialog while it can still
    // hold focus (the tree's own create button has no declared ref). The
    // header CTA additionally carries `dialogTriggerRef` directly, so a click
    // that did not focus a button must keep that declared value instead of
    // replacing it with `null`.
    if (document.activeElement instanceof HTMLButtonElement) {
      dialogTriggerRef.current = document.activeElement;
    }
    setError(null);
    setFormFieldErrors({});
    setForm({ editing: null });
  }, []);

  const closeFormDialog = useCallback((): void => {
    setError(null);
    setFormFieldErrors({});
    setForm(null);
  }, []);

  const handleSubmit = useCallback(
    async (values: GoalFormValues): Promise<void> => {
      if (!workspaceId) return;
      setError(null);
      setFormFieldErrors({});
      setIsSubmitting(true);
      const editing = form?.editing ?? null;
      try {
        if (editing) {
          // Immutable-row-per-version: an "edit" inserts into the same
          // lineage, starting again at `Entwurf`.
          const created = await goalsApi.createVersion(editing.lineage_id, {
            workspace_id: workspaceId,
            title: values.title,
            description: values.description,
          });
          await loadGoals();
          if (created?.id) setSelectedId(created.id);
        } else {
          const created = await goalsApi.create(workspaceId, values);
          setGoals((prev) => (created ? [...prev, created] : prev));
          if (created?.id) setSelectedId(created.id);
        }
        setForm(null);
      } catch (err) {
        // ch. 12.12: a failed action keeps the dialog open and states the
        // cause inside it, where the action was triggered. GitHub #1392: the
        // per-field half (when the 400 names a field) renders under the
        // control instead of leaving the user to guess which one.
        const message = toUserErrorMessage(err, t);
        setError(message);
        setFormFieldErrors(fieldErrorsFromException(err, message));
      } finally {
        setIsSubmitting(false);
      }
    },
    [form, loadGoals, workspaceId]
  );

  const runTransition = useCallback(
    async (
      goal: Goal,
      transition: WorkflowAllowedTransition,
      userReason?: string
    ): Promise<void> => {
      setError(null);
      setIsSubmitting(true);
      try {
        // M-1262: the `requires_change_reason` gate is no longer satisfied by a
        // synthesised sentence. Every gated move is routed through the confirm
        // dialog by `handleTransition`, which collects the user's own reason;
        // reaching this function without one is a programming error, so fail
        // closed instead of forging an audit entry.
        const changeReason = transition.requires_change_reason
          ? userReason?.trim() ?? ""
          : "";
        if (transition.requires_change_reason && !changeReason) {
          setError(
            t("goals.changeReasonRequired", "Für diesen Statuswechsel ist eine Begründung nötig.")
          );
          return;
        }
        await goalsApi.transition(goal.id, transition.target_state, changeReason);
        // A goal dropped from `GoalService.list_current()` by this move (the
        // archive move today, potentially other states in a customised
        // workflow tomorrow) leaves the selection dangling — the defensive
        // effect above resets it to the route's anchor once `goals` reloads.
        await loadGoals();
      } catch (err) {
        setError(toUserErrorMessage(err, t));
      } finally {
        setIsSubmitting(false);
      }
    },
    [loadGoals, t]
  );

  const handleTransition = useCallback(
    (goal: Goal, transition: WorkflowAllowedTransition): void => {
      // Archiving removes the goal from the list, and a move gated by
      // `requires_change_reason` needs the user's own reason (M-1262) — both
      // are confirmed first; every other move is immediate and reversible
      // through the workflow.
      if (isArchiveTransition(transition.target_state) || transition.requires_change_reason) {
        setError(null);
        setPendingArchive({ goal, transition });
        return;
      }
      void runTransition(goal, transition);
    },
    [runTransition]
  );

  const confirmArchive = useCallback(
    (changeReason: string): void => {
      if (!pendingArchive) return;
      const { goal, transition } = pendingArchive;
      setPendingArchive(null);
      void runTransition(goal, transition, changeReason);
    },
    [pendingArchive, runTransition]
  );

  const handleEdit = useCallback((goal: Goal): void => {
    setError(null);
    // M-1266: server-side field errors belong to the goal that produced them;
    // switching to another goal must not show them under the new one.
    setFormFieldErrors({});
    setSelectedId(goal.id);
    setForm({ editing: goal });
  }, []);

  if (isLoadingWorkspace || !activeWorkspace) {
    return (
      <p role="status" className={styles.loading}>
        {t("loading", "Laden...")}
      </p>
    );
  }

  const isMainGoalSelected = selectedId === MAIN_GOAL_NODE_ID;

  /**
   * Subject of the inspector (#219 / #1762 M4). Both kinds resolve their
   * version list from the *entity* id: `GET /goals/{id}/versions/` looks the
   * lineage up from the row, `GET /main-goals/{id}/versions/` the workspace
   * chain — neither takes an `artifact_id`. The **comments** tab, by contrast,
   * needs the backing generic Artifact UUID and nothing else (#1763).
   */
  const inspector: {
    kind: "goal" | "mainGoal";
    entityId: string;
    /** Backing Artifact UUID — `null` when the payload does not publish it;
     *  the shell then renders no comments tab (spec §4.3). */
    artifactPk: string | null;
    version: VersionRef;
  } | null = isMainGoalSelected
    ? activeMainGoal
      ? {
          kind: "mainGoal",
          entityId: activeMainGoal.id,
          // B2.0-4 (#1763) projects `MainGoal.artifact_id`; never fall back to
          // the entity id here, that is exactly the comments 404.
          artifactPk: activeMainGoal.artifact_id ?? null,
          version: {
            version: activeMainGoal.sequence_number,
            label: `v${activeMainGoal.sequence_number}`,
            createdAt: activeMainGoal.created_at ?? null,
            baselineIds: [],
          },
        }
      : null
    : selectedGoal
      ? {
          kind: "goal",
          entityId: selectedGoal.id,
          artifactPk: selectedGoal.artifact_id ?? null,
          version: {
            version: selectedGoal.sequence_number,
            label: `v${selectedGoal.sequence_number}`,
            createdAt: selectedGoal.created_at ?? null,
            baselineIds: [],
          },
        }
      : null;

  const detailPane = (
    <div className={styles.detailPane}>
      <div className={styles.detailColumn} ref={detailScrollRef}>
        {/* Spec §5.1 #1: the skip link is the first focusable element of the
            detail area and the only way into the inspector that does not
            require walking the detail first (#1762 M4). */}
        {inspector && (
          <a
            href="#inspector-heading"
            className={`btn-ghost ${styles.inspectorSkipLink}`}
            data-testid="inspector-skip-link"
            onClick={(event) => {
              event.preventDefault();
              focusInspectorHeading();
            }}
          >
            {t("sidebar.inspector.skipLink", "Direkt zum Inspektor")}
          </a>
        )}

        {error && !form && (
          <p data-testid="goals-error" role="alert" className={styles.error}>
            {error}
          </p>
        )}

        {isMainGoalSelected ? (
          <MainGoalPanel
            workspaceId={activeWorkspace.id}
            aiEnabled={!!activeWorkspace.goals_ai_enabled}
            onActiveChange={setActiveMainGoal}
          />
        ) : selectedGoal ? (
          <GoalDetail goal={selectedGoal} onEdit={handleEdit} onTransition={handleTransition} />
        ) : null}
      </div>

      {/* #1762/M4: the tabbed inspector replaces the stacked sidebar.
          Both Goal kinds share ONE tab-persistence slot
          (`reqflow_inspector_tab_goals`, inspectorContract.ts) so switching
          between them does not move the selected tab (I-14). */}
      {inspector && (
        <InspectorShell
          kind={inspector.kind}
          entityId={inspector.entityId}
          artifactPk={inspector.artifactPk}
          currentVersion={inspector.version}
          coveredRef={detailScrollRef}
          onShowInSpine={traceFooterVisible ? focusSpine : undefined}
        />
      )}
    </div>
  );

  return (
    <div data-testid="goals-page" className={styles.pageRoot}>
      <PageHeader
        title={t("goals.title", "Ziele")}
        summary={summary}
        primaryAction={{
          label: t("goals.newGoal", "Neues Ziel"),
          prefixWithPlus: true,
          onClick: openCreateDialog,
          disabled: Boolean(form),
          testId: "create-goal-btn",
          // #1405: also carry the ref on the button itself. The
          // `document.activeElement` capture in `openCreateDialog` only has
          // the trigger while the click actually focused it — Safari does not
          // focus a button on click — so the declared ref is what makes the
          // restore reliable there (same shape as `ArchitectureEditors`).
          triggerRef: dialogTriggerRef,
        }}
        // #797: the guided-interview start is a second *create path*, not a
        // variant of the primary one — as a visible secondary button it made
        // this route show two create buttons where Glossary/ICD/Diagram show
        // one. Secondary actions belong in the overflow menu (ch. 12.1), so
        // it moved there: same action, same `interview-start-cta` testid,
        // exactly one visible create CTA per route.
        overflowActions={[interviewCta]}
      />
      {/* #2215: shared editor grid — pane row + auto footer row
          (styles/global.css). */}
      <div className="editor-split-host">
        {/* #1762/M4: concept contract (UI_KONZEPT ch. 12.6) — `list`/`detail`/
            `spine`, no drag divider. The spine slot carries the Goal chain;
            `mainGoal` has no trace graph at all (spec §3), so the slot stays
            empty for it. */}
        <SplitView
          moduleType="goals"
          detailOwnScroll
          treeWidth={treeWidth}
          onTreeWidthChange={setTreeWidth}
          defaultTreeWidth={defaultTreeWidth}
          list={
            <GoalsTree
              goals={goals}
              selectedId={selectedId}
              onSelect={handleSelect}
              workspaceId={workspaceId}
              onCreateNew={openCreateDialog}
            />
          }
          detail={detailPane}
          ratio={[40, 60]}
          minWidths={[350, 448]}
        />
        {traceFooterVisible && selectedGoal && (
          <TraceSpineFooter
            artifact={{
              artifactId: selectedGoal.artifact_id,
              id: selectedGoal.id,
              artifactType: "Goal",
              level: null,
            }}
            onOpenArtifact={(_artifact, entry) => {
              if (entry) navigate(getArtifactRoute(entry.entityType, entry.entityId));
            }}
          />
        )}
      </div>

      {form && (
        <GoalFormDialog
          editing={form.editing}
          error={error}
          fieldErrors={formFieldErrors}
          isSubmitting={isSubmitting}
          // R1-08: create and edit have different focus owners. On create the
          // header CTA blurs itself the moment the dialog mounts (it is
          // `disabled={Boolean(form)}`), so only this declared ref can restore
          // focus to it — and `openCreateDialog` has filled in whichever button
          // actually started the flow. On edit the trigger is the *enabled*
          // `goal-edit-button` in the detail pane, which the focus trap still
          // sees as `document.activeElement`; passing the ref here would send
          // focus back to the header CTA instead of the button that opened the
          // dialog, so the trap's own snapshot must win (`undefined`).
          triggerRef={form.editing ? undefined : dialogTriggerRef}
          onSubmit={(values) => void handleSubmit(values)}
          onClose={closeFormDialog}
        />
      )}

      {pendingArchive && (
        <ArchiveConfirmDialog
          testId="goal-archive-dialog"
          itemLabel={pendingArchive.goal.title || t("goals.untitled", "Ohne Titel")}
          confirmLabel={t(`goals.transition.${pendingArchive.transition.target_state}`, {
            defaultValue: pendingArchive.transition.target_state,
          })}
          requiresChangeReason={pendingArchive.transition.requires_change_reason}
          description={
            isArchiveTransition(pendingArchive.transition.target_state)
              ? undefined
              : t("goals.transitionConfirm", {
                  title: pendingArchive.goal.title || t("goals.untitled", "Ohne Titel"),
                  state: pendingArchive.transition.target_state,
                  defaultValue: `„{{title}}“ wechselt nach {{state}}. Bitte Begründung angeben.`,
                })
          }
          isSubmitting={isSubmitting}
          onConfirm={confirmArchive}
          onCancel={() => setPendingArchive(null)}
        />
      )}
    </div>
  );
}
