/**
 * Interview-management web widget — chat pane (plan Tasks 6 and 12).
 *
 * Renders `interview.transcript` and a send box that drives server-generated
 * conversational turns via `interviewsApi.chat`. The web app has no AI agent
 * of its own (unlike Claude Code/Opencode/Antigravity/Hermes), so the
 * backend generates both sides of the exchange -- this component only owns
 * the draft text and the loading/error UI state around one request.
 *
 * Multi-mode sessions (`session_kind === "multi"`) additionally render a
 * pending LLM proposal as a reviewable card (`interviewsApi.propose`,
 * previewed by ProposalPreviewGraph) and, after confirming, a result summary
 * of the artifacts created via `interviewsApi.formalize`.
 */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import {
  interviewsApi,
  interviewSessionId,
  type InterviewState,
  type ProposalItem,
} from "../../api/interviews";
import { memoryApi } from "../../api/memory";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { Spinner } from "../shared/Spinner/Spinner";
import { ProposalPreviewGraph } from "./ProposalPreviewGraph";
import styles from "./InterviewChatPane.module.css";

/** One entry of a multi-mode result summary (`MultiFormalizeResult.created`). */
export interface CreatedArtifactRef {
  artifact_id: string;
  artifact_type: string;
}

export function InterviewChatPane({
  interview,
  onStateChange,
  onFormalized,
  workspaceId,
}: {
  // `session_kind` now lives on the shared `InterviewState` itself: the
  // backend emits it from get_state()/chat()/start() in both modes, so the
  // pane no longer needs a locally widened type (final review, B2/M1).
  interview: InterviewState;
  onStateChange: (s: InterviewState) => void;
  /**
   * Optional by orchestrator decision (documented plan deviation): the plan
   * declares it required, but the existing caller InterviewWidget.tsx wires
   * no handler until Task 13 -- defaulting to a no-op avoids breaking it.
   */
  onFormalized?: (created: CreatedArtifactRef[]) => void;
  workspaceId?: string | null;
}): JSX.Element {
  const { t } = useTranslation();
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  // Double-submit guard for the proposal confirm button (same pattern as
  // `sending`): a second click while formalize() is in flight must not fire
  // a second POST.
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionSummary, setSessionSummary] = useState<string>("");
  const [pendingProposal, setPendingProposal] = useState<ProposalItem[] | null>(null);
  const [createdArtifacts, setCreatedArtifacts] = useState<CreatedArtifactRef[] | null>(null);

  // H-41: every piece of result state above belongs to ONE session, but the
  // pane survives a session switch (the widget re-renders it with the newly
  // selected session). Without this reset an old pending proposal could be
  // confirmed into a different session. Reset *during render* when the id
  // changes (React's "adjust state when a prop changes" pattern, same as
  // BaselinesView): an effect would leave one stale render in between.
  //
  // H-120: the id arrives as `id` (start) or `session_id` (state/chat), so it
  // is read through the accessor -- never as `interview.id`, which may be
  // undefined on a non-normalised payload.
  const sessionId = interviewSessionId(interview);
  const [resultSessionId, setResultSessionId] = useState(sessionId);
  if (resultSessionId !== sessionId) {
    setResultSessionId(sessionId);
    setPendingProposal(null);
    setCreatedArtifacts(null);
    setError(null);
  }

  useEffect(() => {
    const ws = workspaceId;
    if (!ws || !sessionId) {
      setSessionSummary("");
      return;
    }
    let cancelled = false;
    const toText = (r: { summaries?: Array<{ text?: string }>; degraded?: boolean }) =>
      r.degraded ? "" : (r.summaries || []).map((s) => s.text).filter(Boolean).join("\n");
    memoryApi
      .sessionSummaries(ws, sessionId)
      .then(async (r) => {
        if (cancelled) return;
        let text = toText(r);
        if (!text) {
          try {
            const wsSummary = await memoryApi.workspaceSessionSummaries(ws);
            if (cancelled) return;
            text = toText(wsSummary);
          } catch {
            /* no-op: summary is best-effort resume context */
          }
        }
        if (!cancelled) setSessionSummary(text);
      })
      .catch(async () => {
        if (cancelled) return;
        try {
          const wsSummary = await memoryApi.workspaceSessionSummaries(ws);
          if (!cancelled) setSessionSummary(toText(wsSummary));
        } catch {
          if (!cancelled) setSessionSummary("");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, sessionId]);

  // Issue #1967: a fresh single-kind session knows its open fields but shows
  // an empty chat view -- the user had to invent a first sentence before the
  // backend asked anything. Drive one empty first turn on mount so the
  // protocol's first question is visible immediately. `greetingSessionRef`
  // keyed by session id keeps StrictMode's double effect from firing a second
  // chat call, while `greetingActiveRef` is re-armed on EVERY setup: StrictMode
  // runs setup -> cleanup -> setup, and a closure-local `cancelled` would stay
  // true after the first cleanup and silently drop the only reply.
  const greetingSessionRef = useRef<string | null>(null);
  const greetingActiveRef = useRef(true);

  useEffect(() => {
    if (!sessionId) return;
    if (interview.session_kind && interview.session_kind !== "single") return;
    if (interview.transcript.length > 0) return;
    if (!interview.missing_fields?.length) return;

    const shouldGreet = greetingSessionRef.current !== sessionId;
    greetingSessionRef.current = sessionId;
    greetingActiveRef.current = true; // re-arm after StrictMode's first cleanup

    if (shouldGreet) {
      // `Promise.resolve` normalises a transport that returns `undefined`
      // instead of a Promise (e.g. a stubbed/mocked `chat` in tests). Without
      // it, `.then` on `undefined` throws synchronously and crashes the pane.
      Promise.resolve(interviewsApi.chat(sessionId, ""))
        .then(({ state }) => {
          if (greetingActiveRef.current && greetingSessionRef.current === sessionId) {
            onStateChange(state);
          }
        })
        .catch(() => {
          // A missing LLM provider or an exhausted budget must not block the
          // page: the user can still type the first message by hand.
        });
    }
    return () => {
      greetingActiveRef.current = false;
    };
  }, [
    sessionId,
    interview.session_kind,
    interview.transcript,
    interview.missing_fields,
    onStateChange,
  ]);

  // Multi-mode: refresh the LLM proposal after every transcript turn. The
  // parent replaces the whole interview object via onStateChange after each
  // chat round-trip, so transcript identity marks a new turn. The cancelled
  // flag drops stale responses (unmount / superseded effect run).
  useEffect(() => {
    if (!sessionId || interview.session_kind !== "multi") return;
    let cancelled = false;
    interviewsApi
      .propose(sessionId)
      .then((r) => {
        if (!cancelled) setPendingProposal(r.proposal);
      })
      .catch(() => {
        // A failed proposal fetch must not wedge the pane; the next
        // transcript turn re-triggers this effect.
        if (!cancelled) setPendingProposal(null);
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId, interview.session_kind, interview.transcript]);

  const send = async () => {
    if (!draft.trim() || !sessionId) return;
    setSending(true);
    setError(null);
    try {
      const { state } = await interviewsApi.chat(sessionId, draft);
      onStateChange(state);
      setDraft("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSending(false);
    }
  };

  const confirmProposal = async (): Promise<void> => {
    if (!pendingProposal || creating || !sessionId) return;
    setCreating(true);
    setError(null);
    try {
      const result = await interviewsApi.formalize(sessionId, pendingProposal);
      if ("created" in result) {
        setCreatedArtifacts(result.created);
        setPendingProposal(null);
        onFormalized?.(result.created);
        return;
      }
      // A single-kind response to a confirmed multi proposal is anomalous.
      // Never read `.created` off it (undefined) or hand `undefined` to
      // `onFormalized` — surface the generic error and clear the stale card.
      setPendingProposal(null);
      setError(t("errors.generic"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errors.generic"));
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className={styles.pane}>
      <div
        className={styles.transcript}
        role="log"
        aria-live="polite"
        aria-relevant="additions"
        aria-label={t("interview.multi.transcriptLabel", "Chat transcript")}
      >
        {/*
         * `transcript` is only the newest turns -- the backend folds older
         * ones into `transcript_summary` once the conversation outgrows the
         * sliding window. Without this block the pane would appear to lose
         * its own earlier messages mid-conversation. Collapsed by default:
         * the digest is context, not part of the live exchange.
         */}
        {interview.transcript_summary && (
          <details className={styles.earlierSummary} data-testid="interview-earlier-summary">
            <summary>{t("interview.multi.earlierConversation")}</summary>
            <p>{interview.transcript_summary}</p>
          </details>
        )}
        {!interview.transcript_summary && sessionSummary && (
          <details className={styles.earlierSummary} data-testid="interview-session-summary">
            <summary>
              {t("interview.sessionSummary", { defaultValue: "Sitzungszusammenfassung" })}
            </summary>
            <p>{sessionSummary}</p>
          </details>
        )}
        {interview.transcript.map((msg) => (
          <p
            // FE-08 (R2F-004): the transcript is a sliding window, so an index
            // key rebinds DOM nodes (and re-announces old entries) whenever an
            // older turn falls out. role + timestamp identifies a turn stably;
            // `content` is the multi-mode mirror of `text`.
            key={`${msg.role}:${msg.timestamp}:${(msg.text ?? msg.content ?? "").slice(0, 32)}`}
            className={msg.role === "user" ? styles.userMessage : styles.assistantMessage}
          >
            {msg.text ?? msg.content}
          </p>
        ))}
      </div>
      {pendingProposal && !createdArtifacts && (
        <div className={styles.proposalCard}>
          <h3>{t("interview.multi.proposalHeading")}</h3>
          <ProposalPreviewGraph proposal={pendingProposal} />
          <button
            type="button"
            className="btn-primary"
            data-testid="interview-multi-confirm"
            onClick={() => void confirmProposal()}
            disabled={creating}
            aria-busy={creating}
          >
            {creating ? (
              <Spinner label={t("interview.multi.confirm")} />
            ) : (
              t("interview.multi.confirm")
            )}
          </button>
        </div>
      )}
      {createdArtifacts && (
        <div data-testid="interview-multi-result" className={styles.resultSummary}>
          <h3>{t("interview.multi.resultHeading")}</h3>
          <ul>
            {createdArtifacts.map((ref) => (
              <li key={ref.artifact_id}>
                <span className={styles.createdBadge} title={t("interview.multi.createdBadge")}>
                  {ref.artifact_type}
                </span>
                <Link to={getArtifactRoute(ref.artifact_type, ref.artifact_id)}>
                  {ref.artifact_id}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
      {error && (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      )}
      <div className={styles.inputRow}>
        <input
          data-testid="interview-chat-input"
          className={styles.input}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={t("interview.multi.chatPlaceholder")}
          aria-label={t("interview.multi.chatPlaceholder")}
          disabled={sending}
        />
        <button
          type="button"
          className="btn-primary"
          data-testid="interview-chat-send"
          onClick={() => void send()}
          disabled={sending}
        >
          {sending ? <Spinner label={t("interview.multi.send")} /> : t("interview.multi.send")}
        </button>
      </div>
    </div>
  );
}
