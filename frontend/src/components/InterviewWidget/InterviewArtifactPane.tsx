/**
 * Interview-management web widget — artifact panel pane (plan Task 7).
 *
 * Shows grounding candidates as "possibly related" hints while the
 * interview is in progress, and a "Formalize" button once no fields are
 * missing. `formalize`'s response only returns bare artifact ids -- v1
 * deliberately renders a plain, non-navigable id list rather than adding a
 * per-id lookup call to resolve a route/type, which would be speculative
 * scope beyond what the spec asks for (plan Task 7 interfaces note).
 */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { interviewsApi, interviewSessionId, type InterviewState } from "../../api/interviews";
import styles from "./InterviewArtifactPane.module.css";

export function InterviewArtifactPane({
  interview,
  onFormalized,
}: {
  interview: InterviewState;
  onFormalized: (r: { resulting_artifact_ids: string[] }) => void;
}): JSX.Element {
  const { t } = useTranslation();
  const [result, setResult] = useState<{ resulting_artifact_ids: string[] } | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // H-40: the backend re-validates `in_progress` under a row lock
  // (`interview_formalize_service._lock_in_progress_session`) and rejects a
  // second POST -- and a double click would otherwise fire two formalizes
  // that each create artifacts. Both guards live here so the button state and
  // the handler agree on the same predicate.
  //
  // H-120: the session id may arrive as `id` or `session_id`, so it is
  // resolved through the accessor; an unresolvable id disables the action
  // instead of posting to `/interviews/undefined/formalize/`.
  const sessionId = interviewSessionId(interview);
  const canFormalize =
    Boolean(sessionId) &&
    interview.status === "in_progress" &&
    (interview.missing_fields?.length ?? 0) === 0;

  const formalize = async (): Promise<void> => {
    if (!canFormalize || isSubmitting || !sessionId) return;
    setIsSubmitting(true);
    setError(null);
    try {
      const r = await interviewsApi.formalize(sessionId);
      setResult(r);
      onFormalized({ resulting_artifact_ids: r.resulting_artifact_ids });
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : t("interview.artifact.formalizeError", "Could not formalize the interview.")
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className={styles.pane}>
      {interview.status === "in_progress" &&
        (interview.grounding_snapshot.candidates ?? []).length > 0 && (
          <ul className={styles.hints} aria-label="Possibly related artifacts">
            {interview.grounding_snapshot.candidates!.map((c) => (
              <li key={c.artifact_id}>Possibly related: {c.title}</li>
            ))}
          </ul>
        )}
      <button
        type="button"
        className="btn-primary"
        data-testid="interview-artifact-formalize"
        // `missing_fields` is a single-mode concept and absent from multi-mode
        // state payloads (see InterviewState) -- optional-safe so this pane
        // can never repeat B1's `undefined.length` crash either.
        disabled={!canFormalize || isSubmitting}
        aria-busy={isSubmitting}
        onClick={() => void formalize()}
      >
        Formalize
      </button>
      {error && (
        <p role="alert" data-testid="interview-artifact-error" className={styles.error}>
          {error}
        </p>
      )}
      {result && (
        <p className={styles.result}>Created/updated: {result.resulting_artifact_ids.join(", ")}</p>
      )}
    </div>
  );
}
