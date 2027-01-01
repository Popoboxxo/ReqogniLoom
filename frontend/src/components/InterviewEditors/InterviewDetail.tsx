/**
 * ARCH-L1-001 ReactFrontend — InterviewDetail (plan Task 6).
 *
 * Right-panel detail view for a selected interview session: the workflow status
 * editor (`<WorkflowStatusEditor/>`, issue #2592), missing-field checklist, the
 * existing chat pane (`InterviewChatPane`) and artifact pane
 * (`InterviewArtifactPane`, formalize), plus the Abandon action -- the
 * `interview.abandon` REST/MCP tool this plan added had no UI consumer yet.
 *
 * #2592: until the interview ViewSet mixed in `WorkflowTransitionsMixin` the
 * only lifecycle surface here was the badge plus Abandon, so `interview_default`
 * had states nobody could reach and the list showed a status nobody could set.
 * The badge stays (it renders from the row's own `status`, immediately, while
 * the editor is still fetching) and the editor adds the engine's
 * `allowed_transitions` next to it. The Abandon button keeps its confirm step:
 * it is the domain action for the same `abandoned` edge, so it stays as the
 * discoverable shortcut, not as a second state machine.
 */
import { useContext, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { InterviewField, InterviewState } from "../../api/interviews";
import { interviewsApi, interviewSessionId } from "../../api/interviews";
import { WorkspaceContext } from "../../context/WorkspaceContext";
import { StatusBadge } from "../shared/StatusBadge";
import { Spinner } from "../shared/Spinner/Spinner";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import { WorkflowStatusEditor } from "../WorkflowStatusEditor";
import { InterviewChatPane } from "../InterviewWidget/InterviewChatPane";
import { InterviewArtifactPane } from "../InterviewWidget/InterviewArtifactPane";
import styles from "./InterviewDetail.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

interface InterviewDetailProps {
  interview: InterviewState | null;
  /** From the selected row's `InterviewSummary` -- `InterviewState` itself carries no `artifact_type`. */
  artifactType?: string;
  onChanged: () => void;
}

export function InterviewDetail({
  interview,
  artifactType,
  onChanged,
}: InterviewDetailProps): JSX.Element {
  const { t } = useTranslation();
  const workspaceId = useContext(WorkspaceContext)?.activeWorkspace?.id;
  const [session, setSession] = useState<InterviewState | null>(interview);
  const [isAbandoning, setIsAbandoning] = useState(false);
  const [abandonError, setAbandonError] = useState<string | null>(null);
  const [confirmAbandon, setConfirmAbandon] = useState(false);

  // Keep local (chat-pane-mutated) state in sync when a different session is
  // selected or the parent's query refetches.
  useEffect(() => {
    setSession(interview);
    setConfirmAbandon(false);
    setAbandonError(null);
  }, [interview]);

  if (!interview) {
    return (
      <p className={styles.placeholder}>
        {t("interviews.selectInterview", "Select an interview session")}
      </p>
    );
  }

  const current = session ?? interview;
  // H-120: `id` and `session_id` are both wire keys of a state payload.
  const sessionId = interviewSessionId(current);
  const canAbandon = current.status === "in_progress";

  const handleAbandon = async (): Promise<void> => {
    if (!sessionId) return;
    setIsAbandoning(true);
    setAbandonError(null);
    try {
      await interviewsApi.abandon(sessionId);
      setConfirmAbandon(false);
      onChanged();
    } catch (err) {
      setAbandonError(toUserErrorMessage(err, t));
    } finally {
      setIsAbandoning(false);
    }
  };

  return (
    <div className={styles.detail} data-testid="interview-detail">
      <div className={styles.header}>
        <div className={styles.headerLeft}>
          <h2 className={styles.headerTitle}>
            {artifactType
              ? t(`interviews.forType.${artifactType}`, artifactType)
              : t("interviews.detailTitle", "Interview")}
          </h2>
          <StatusBadge
            status={current.status}
            label={getWorkflowStatusLabel(current.status, t)}
            testId="interview-detail-status"
          />
        </div>
        {canAbandon && (
          <div className={styles.headerActions}>
            {confirmAbandon ? (
              <>
                <span>{t("interviews.confirmAbandon", "Abandon this interview?")}</span>
                <button
                  type="button"
                  className="btn-secondary"
                  data-testid="interview-abandon-confirm"
                  disabled={isAbandoning}
                  onClick={() => void handleAbandon()}
                >
                  {isAbandoning ? (
                    <Spinner label={t("actions.confirm", "Confirm")} />
                  ) : (
                    t("actions.confirm", "Confirm")
                  )}
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  data-testid="interview-abandon-cancel"
                  disabled={isAbandoning}
                  onClick={() => setConfirmAbandon(false)}
                >
                  {t("actions.cancel", "Cancel")}
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-secondary"
                data-testid="interview-abandon-btn"
                onClick={() => setConfirmAbandon(true)}
              >
                {t("interviews.abandon", "Abandon")}
              </button>
            )}
          </div>
        )}
      </div>

      {abandonError && (
        <p role="alert" data-testid="interview-abandon-error" className={styles.abandonError}>
          {abandonError}
        </p>
      )}

      {/* #2592: the engine's own transition menu. `currentStatus` seeds the
          badge label until the transitions GET resolves, and
          `onTransitionComplete` refetches the list so the row/badge upstream
          cannot keep showing the state the session just left. */}
      {sessionId && (
        <div className={styles.section} data-testid="interview-workflow-status">
          <h3 className={styles.sectionTitle}>{t("interviews.status")}</h3>
          <WorkflowStatusEditor
            artifactType="interview"
            artifactId={sessionId}
            currentStatus={current.status}
            onTransitionComplete={() => onChanged()}
          />
        </div>
      )}

      {/* Single-mode protocol gap checklist. A multi-kind session has no
          protocol; since P0.6 its `missing_fields` carries proposal items
          ({item_index, artifact_type, fields}) instead -- a different shape
          that must not reach the `.name` render below. The chat pane already
          asks those questions server-side, so multi mode shows no checklist.
          `?? []` keeps this safe when the key is absent (final review B1:
          `undefined.length` took the whole route down via the ErrorBoundary). */}
      {current.session_kind !== "multi" &&
        (current.missing_fields ?? []).some((f) => "name" in f) && (
          <div className={styles.section}>
            <h3 className={styles.sectionTitle}>
              {t("interviews.missingFields", "Still missing")}
            </h3>
            <ul className={styles.missingFieldList} data-testid="interview-missing-fields">
              {(current.missing_fields ?? [])
                .filter((f): f is InterviewField => "name" in f)
                .map((f) => (
                  <li key={f.name}>{f.name}</li>
                ))}
            </ul>
          </div>
        )}

      <div className={styles.section}>
        <h3 className={styles.sectionTitle}>{t("interviews.chat", "Conversation")}</h3>
        {/* onFormalized: a confirmed multi proposal completes the session, so
            the list row / status badge upstream is stale without a refetch --
            the single-mode pane below does the same via its own handler. */}
        <InterviewChatPane
          interview={current}
          onStateChange={setSession}
          onFormalized={() => onChanged()}
          workspaceId={workspaceId}
        />
      </div>

      {/* Single-mode only: the pane's Formalize button posts without a
          confirmed proposal, which `_formalize_multi` rejects with a 400
          ("confirmed_proposal is required"). A multi session formalises
          through the chat pane's proposal card instead. */}
      {current.session_kind !== "multi" && (
        <div className={styles.section}>
          <InterviewArtifactPane
            interview={current}
            onFormalized={() => {
              if (!sessionId) return;
              void interviewsApi.getState(sessionId).then((s) => {
                setSession(s);
                onChanged();
              });
            }}
          />
        </div>
      )}
    </div>
  );
}

InterviewDetail.displayName = "InterviewDetail";
