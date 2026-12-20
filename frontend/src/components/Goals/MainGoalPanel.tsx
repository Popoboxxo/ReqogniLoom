/**
 * ARCH-L1-001 ReactFrontend — MainGoalPanel (REQ-L2-TE-020).
 *
 * Shows the currently approved (Freigegeben) MainGoal of a workspace and lets
 * an editor produce a new draft either
 *   - via LLM aggregation of the workspace's approved Goals, or
 *   - by authoring it manually (`mainGoalApi.createManual`),
 * and then approve that draft.
 *
 * AI-toggle behaviour (design spec 6): the generate entry point stays VISIBLE
 * even when the workspace's AI toggle is off. The backend answers with an
 * explicit "AI generation is disabled for this workspace" error, which is
 * surfaced here — the button is deliberately not hidden client-side, so the
 * user learns why it is unavailable instead of the feature silently vanishing.
 *
 * UI concept rollout: identity row (StatusBadge + VersionBadge) above the
 * content, an empty state that offers the next step instead of reporting a
 * condition (ch. 3.5 / 12.7), and action labels that name the result
 * (ch. 14.2).
 *
 * Issue #238: the panel also offers the archive move, which it did not have
 * at all before — a MainGoal could be created and approved but never retired.
 * It is driven by the generic `/main-goals/{id}/transitions/` contract
 * (`workflowTransitionsApi`, which already lists `main-goal`), so a workspace
 * with a customised MainGoal state machine (ADR-06) gets its own moves rather
 * than a hardcoded "Archiviert".
 *
 * Issue #219: `onActiveChange` reports the MainGoal the panel is currently
 * showing so the page can mount the `<ArtifactInspector>` beside it — the
 * panel itself must not, because the inspector is a sibling of the whole
 * detail column, not of this card.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { mainGoalApi } from "../../api/main-goal";
import { workflowTransitionsApi } from "../../api/workflow-transitions";
import type { WorkflowAllowedTransition } from "../../api/workflow-transitions";
import { ArtifactId } from "../shared/ArtifactId";
import { StatusBadge } from "../shared/StatusBadge";
import { VersionBadge } from "../shared/VersionBadge";
import { ArchiveConfirmDialog } from "./ArchiveConfirmDialog";
import { isArchiveTransition, isDraftState } from "./goal-workflow";
import type { MainGoal, UUID } from "../../types";
import styles from "./Goals.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

interface MainGoalPanelProps {
  workspaceId: UUID;
  aiEnabled: boolean;
  /**
   * Reports the MainGoal currently on screen (the draft while one exists,
   * otherwise the approved one, `null` when there is neither). Issue #219 —
   * the page uses it as the inspector's subject.
   */
  onActiveChange?: (mainGoal: MainGoal | null) => void;
}

export function MainGoalPanel({
  workspaceId,
  aiEnabled,
  onActiveChange,
}: MainGoalPanelProps): JSX.Element {
  const { t } = useTranslation();
  const [current, setCurrent] = useState<MainGoal | null>(null);
  const [draft, setDraft] = useState<MainGoal | null>(null);
  const [manualContent, setManualContent] = useState("");
  const [manualOpen, setManualOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // UI-28 (Systemaudit 2026-08-27 AP-5): the Generate button had no busy
  // state at all, so a double click (or an impatient repeat click while the
  // LLM call is in flight) fired a second, fully independent
  // `generate_ai` request — each one persists its own MainGoal draft row.
  const [generating, setGenerating] = useState(false);
  // M-854: the UI-28 re-entrancy guard covered Generate only. Approve and the
  // manual create are the same kind of one-shot write, so a double click fired
  // two independent requests (a second approval, a second draft row).
  const [pendingAction, setPendingAction] = useState<"approve" | "manual" | null>(null);
  const [archiveTransition, setArchiveTransition] = useState<WorkflowAllowedTransition | null>(
    null
  );
  const [archivePending, setArchivePending] = useState<WorkflowAllowedTransition | null>(null);

  useEffect(() => {
    let cancelled = false;
    // Review round 2, finding 1: the panel is rendered without a `key` in
    // `GoalsPage` (workspace switches do not remount it), so a workspace
    // change re-runs this effect with new props but leaves whatever `draft`/
    // `error` state the PREVIOUS workspace left behind on screen until this
    // fetch resolves — an approve button bound to another workspace's draft
    // id, and a stale error banner. Clear both up front, before the first
    // `await`, so switching to a workspace with neither shows neither.
    //
    // #2518 H-105: `current` and the archive state belong to the previous
    // workspace just the same. Until this fetch resolves the old approved
    // MainGoal stayed on screen (and an open archive dialog stayed open,
    // bound to that old row), so they are cleared here as well.
    setDraft(null);
    setError(null);
    setCurrent(null);
    setArchiveTransition(null);
    setArchivePending(null);
    void (async () => {
      let approved: MainGoal | null;
      try {
        // "No approved main goal yet" is an empty result, not an error
        // (ch. 13.3): the endpoint answers 200 with an empty body, so
        // normalise undefined to null and let the empty state speak.
        approved = (await mainGoalApi.current(workspaceId)) ?? null;
      } catch (err) {
        if (!cancelled) setError(toUserErrorMessage(err, t));
        return;
      }
      if (cancelled) return;
      setCurrent(approved);

      // Issue #221 finding 6: before this, `draft` was only ever set by
      // handleGenerate/handleCreateManual/handleApprove — a page refresh
      // after generating or authoring a draft made the Approve control
      // unreachable for the rest of that draft's life, even though the
      // backend still had it. Re-derive it from the workspace's full
      // version chain: the newest row that is neither approved nor
      // archived AND newer than the currently approved row (so an older,
      // abandoned draft below the current version never resurfaces and
      // outranks it). A failed lookup degrades quietly, same contract as
      // the archive-transitions lookup below — the approved MainGoal above
      // already rendered.
      try {
        const versions = await mainGoalApi.list(workspaceId);
        if (cancelled || !Array.isArray(versions)) return;
        const approvedSeq = approved?.sequence_number ?? -1;
        const pendingDraft = versions
          .filter((mg) => mg.sequence_number > approvedSeq && isDraftState(mg.status))
          .sort((a, b) => b.sequence_number - a.sequence_number)[0];
        // Review round 2, recommendation 4: if the user generated/authored
        // their own fresh draft while this hydration fetch was still in
        // flight, a late-arriving `pendingDraft` here must not clobber it
        // with an older one — keep whatever is already on screen.
        if (pendingDraft) setDraft((prev) => prev ?? pendingDraft);
      } catch {
        // no-op — see comment above.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  // The artifact on screen: a fresh draft takes precedence over the approved
  // version, because that is what the user is working on.
  const active = draft ?? current;

  // M-856: `onActiveChange` used to be an effect dependency, so an inline
  // parent callback re-fired the effect on every parent render (and a parent
  // that stores the reported value would re-render again) — a loop waiting to
  // happen. The latest callback is kept in a ref and the effect depends on the
  // reported value only; every active change is still delivered, through the
  // newest callback.
  const onActiveChangeRef = useRef(onActiveChange);
  useEffect(() => {
    onActiveChangeRef.current = onActiveChange;
  }, [onActiveChange]);
  useEffect(() => {
    onActiveChangeRef.current?.(active);
  }, [active]);

  // Which moves the WorkflowEngine currently allows for the approved main
  // goal. A 404 (no workflow configured) or 403 (role gate) degrades to "no
  // archive button" rather than an error banner — same contract GoalDetail
  // uses for Goal.
  useEffect(() => {
    const target = current;
    if (!target) {
      setArchiveTransition(null);
      return undefined;
    }
    let cancelled = false;
    void (async () => {
      try {
        const resp = await workflowTransitionsApi.getTransitions("main-goal", target.id);
        if (cancelled) return;
        const allowed = Array.isArray(resp?.allowed_transitions) ? resp.allowed_transitions : [];
        setArchiveTransition(allowed.find((tr) => isArchiveTransition(tr.target_state)) ?? null);
      } catch {
        if (!cancelled) setArchiveTransition(null);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [current]);

  const handleGenerate = async (): Promise<void> => {
    // UI-28: re-entrancy guard — a click while a previous generate call is
    // still in flight must be a no-op, not a second parallel LLM request.
    if (generating) return;
    setError(null);
    setGenerating(true);
    try {
      setDraft(await mainGoalApi.generate(workspaceId));
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setGenerating(false);
    }
  };

  const handleCreateManual = async (): Promise<void> => {
    // M-854: same re-entrancy guard as Generate.
    if (pendingAction) return;
    setError(null);
    setPendingAction("manual");
    try {
      setDraft(await mainGoalApi.createManual(workspaceId, manualContent));
      setManualContent("");
      setManualOpen(false);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setPendingAction(null);
    }
  };

  const handleApprove = async (id: string): Promise<void> => {
    // M-854: same re-entrancy guard as Generate.
    if (pendingAction) return;
    setError(null);
    setPendingAction("approve");
    try {
      // The backend returns the FULLY serialized MainGoal (including
      // `content`), so this can replace the panel state directly.
      const approved = await mainGoalApi.approve(id);
      setCurrent(approved);
      setDraft(null);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setPendingAction(null);
    }
  };

  const handleArchive = useCallback(
    async (transition: WorkflowAllowedTransition, userReason?: string): Promise<void> => {
      const target = current;
      if (!target) return;
      setError(null);
      try {
        // UI-29 (Systemaudit 2026-08-27 AP-5): `ArchiveConfirmDialog` now
        // prompts for a real reason (see confirmArchive below) instead of
        // this computed string — kept only as a defense-in-depth fallback,
        // mirroring `GoalsPage.runTransition`'s identical change.
        await workflowTransitionsApi.transition(
          "main-goal",
          target.id,
          transition.target_state,
          transition.requires_change_reason
            ? userReason?.trim() ||
                t("goals.transitionReason", {
                  state: transition.target_state,
                  defaultValue: `Statuswechsel nach ${transition.target_state}.`,
                })
            : ""
        );
        // `MainGoalService.get_current()` returns the NEWEST `Freigegeben`
        // row, which is not necessarily `null` after archiving: e.g. v1
        // approved, then v2 generated+approved, then v2 archived leaves v1
        // (still `Freigegeben`) as the current one. Re-fetch instead of
        // assuming "none approved" so the panel, the inspector, and the
        // backend agree. This also re-derives `archiveTransition` for the
        // new current row via the effect keyed on `current`.
        const refreshed = await mainGoalApi.current(workspaceId);
        setCurrent(refreshed ?? null);
      } catch (err) {
        setError(toUserErrorMessage(err, t));
      }
    },
    [current, t, workspaceId]
  );

  // Issue #238 finding 2: the dialog closes BEFORE the request starts (same
  // pattern as `GoalsPage.confirmArchive`), so a doubled click on the confirm
  // button cannot fire a second `transitions/` request — the button is gone
  // by the time the first request is even in flight.
  const confirmArchive = useCallback(
    (changeReason: string): void => {
      if (!archivePending) return;
      const transition = archivePending;
      setArchivePending(null);
      void handleArchive(transition, changeReason);
    },
    [archivePending, handleArchive]
  );

  const archiveLabel = archiveTransition
    ? t(`goals.transition.${archiveTransition.target_state}`, {
        defaultValue: archiveTransition.target_state,
      })
    : "";

  return (
    <div data-testid="main-goal-panel" className={styles.mainGoalPanel}>
      <div className={styles.mainGoalHeader}>
        <h2 className={styles.mainGoalTitle}>{t("goals.mainGoal", "Haupt-Ziel")}</h2>
        {current && (
          <div className={styles.identityRow} data-testid="main-goal-artifact-head">
            {/* #1762/M4 DoD 2: the main goal's artifact head carries identity
                and status, exactly like the other routes' detail heads
                (spec §2.2). MainGoal has no semantic uid, so the short UUID
                is the readable handle. */}
            <ArtifactId
              fallback={current.id.slice(0, 8)}
              copyValue={current.id}
              testId="main-goal-detail-id"
            />
            <StatusBadge status={current.status} testId="main-goal-status" />
            <VersionBadge version={current.sequence_number} hideWhenFirst />
          </div>
        )}
      </div>

      {error && (
        <p data-testid="main-goal-error" role="alert" className={styles.mainGoalError}>
          {error}
        </p>
      )}

      {current ? (
        <p className={styles.mainGoalBody}>{current.content}</p>
      ) : (
        <div data-testid="main-goal-empty">
          <p className={styles.mainGoalEmptyTitle}>
            {t("goals.mainGoalNone", "Noch kein Haupt-Ziel freigegeben.")}
          </p>
          <p className={styles.mainGoalEmptyHint}>
            {t(
              "goals.mainGoalNoneHint",
              "Das Haupt-Ziel fasst die freigegebenen Ziele des Workspace zusammen."
            )}
          </p>
        </div>
      )}

      <div className={styles.mainGoalActions}>
        <button
          type="button"
          className="btn-secondary"
          data-testid="main-goal-generate-button"
          onClick={() => void handleGenerate()}
          disabled={generating}
          aria-busy={generating}
          title={
            aiEnabled
              ? undefined
              : t(
                  "goals.generateDisabledHint",
                  "KI-Generierung ist für diesen Workspace deaktiviert."
                )
          }
        >
          {generating
            ? t("goals.generating", "Wird erzeugt...")
            : t("goals.generate", "Haupt-Ziel per KI erzeugen")}
        </button>
        <button
          type="button"
          className="btn-secondary"
          data-testid="main-goal-manual-toggle-button"
          aria-expanded={manualOpen}
          onClick={() => {
            setError(null);
            setManualOpen((open) => !open);
          }}
        >
          {manualOpen
            ? t("goals.manualCancel", "Eingabe abbrechen")
            : t("goals.manualOpen", "Haupt-Ziel selbst schreiben")}
        </button>
        {/*
            The archive move — the only way to retire a MainGoal, since
            MainGoals cannot be deleted (see goal-workflow.ts). Only shown
            when the WorkflowEngine actually allows it for the caller.
            M-855: it always acts on the approved `current` row, so while a
            draft is on screen (the panel's displayed subject) it is disabled
            instead of silently archiving the row behind it. */}
        {current && archiveTransition && (
          <button
            type="button"
            className="btn-danger"
            data-testid="main-goal-archive-button"
            disabled={draft !== null}
            title={
              draft
                ? t(
                    "goals.archiveBlockedByDraft",
                    "Erst den Entwurf auflösen (freigeben), dann archivieren."
                  )
                : undefined
            }
            onClick={() => {
              setError(null);
              setArchivePending(archiveTransition);
            }}
          >
            {archiveLabel}
          </button>
        )}
      </div>

      {manualOpen && (
        <form
          data-testid="main-goal-manual-form"
          onSubmit={(e) => {
            e.preventDefault();
            void handleCreateManual();
          }}
          className={styles.mainGoalManualForm}
        >
          <label htmlFor="main-goal-manual" className={styles.mainGoalManualLabel}>
            {t("goals.manualPlaceholder", "Haupt-Ziel")}
          </label>
          <textarea
            id="main-goal-manual"
            data-testid="main-goal-manual-input"
            value={manualContent}
            rows={5}
            onChange={(e) => setManualContent(e.target.value)}
            className={styles.mainGoalManualTextarea}
          />
          <div className={styles.mainGoalManualActions}>
            <button
              type="submit"
              className="btn-primary"
              data-testid="main-goal-manual-create-button"
              disabled={pendingAction !== null}
              aria-busy={pendingAction === "manual"}
            >
              {t("goals.manualCreate", "Entwurf anlegen")}
            </button>
          </div>
        </form>
      )}

      {draft && (
        <div data-testid="main-goal-draft" className={styles.mainGoalDraft}>
          <div className={styles.mainGoalDraftHeader}>
            <StatusBadge status={draft.status} testId="main-goal-draft-status" />
            <VersionBadge version={draft.sequence_number} hideWhenFirst />
          </div>
          {/* UI-28: `MainGoalService.generate_ai()` flags a draft served by
              the mock-provider degradation path (ADR-02) so it does not look
              like genuine AI output. Only ever set on the response of the
              generate call itself (see MainGoalSerializer), so this reads
              `draft.is_mock_fallback` rather than re-deriving it. */}
          {draft.is_mock_fallback && (
            <p
              data-testid="main-goal-mock-fallback"
              role="status"
              className={styles.mainGoalMockFallback}
            >
              {t(
                "goals.mockFallback",
                "Hinweis: deterministischer Mock-Output (kein echter LLM-Provider konfiguriert)."
              )}
            </p>
          )}
          <p className={styles.mainGoalBody}>{draft.content}</p>
          <button
            type="button"
            className={"btn-primary " + styles.mainGoalApprove}
            data-testid="main-goal-approve-button"
            disabled={pendingAction !== null}
            aria-busy={pendingAction === "approve"}
            onClick={() => void handleApprove(draft.id)}
          >
            {t("goals.approve", "Freigeben")}
          </button>
        </div>
      )}

      {archivePending && current && (
        <ArchiveConfirmDialog
          testId="main-goal-archive-dialog"
          itemLabel={t("goals.mainGoal", "Haupt-Ziel")}
          confirmLabel={archiveLabel}
          requiresChangeReason={archivePending.requires_change_reason}
          onConfirm={confirmArchive}
          onCancel={() => setArchivePending(null)}
        />
      )}
    </div>
  );
}
