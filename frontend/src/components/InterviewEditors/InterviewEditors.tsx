/**
 * ARCH-L1-001 ReactFrontend — InterviewEditors (plan Task 6/7).
 *
 * Main view for interview sessions -- SplitView(InterviewList | InterviewDetail),
 * same page shape every other artifact type gets (AdrEditors/RiskEditors/...).
 * Closes the "Interview artifact doesn't show up in the UI / workflow engine"
 * gap: sessions are now workflow-tracked entities with their own list/detail
 * route instead of only existing behind the floating chat widget.
 *
 * Interfaces implemented:
 * IF-RF-INT-001 <- NavigationShell activates
 * IF-RF-INT-003 <- session id URL params
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useParams, useNavigate, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { Dialog } from "../shared/Dialog";
import { Spinner } from "../shared/Spinner/Spinner";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { InterviewList } from "./InterviewList";
import { InterviewDetail } from "./InterviewDetail";
import { useInterviewData } from "./useInterviewData";
import { useWorkspace } from "../../context/WorkspaceContext";
import { interviewsApi } from "../../api/interviews";
import {
  INTERVIEW_ARTIFACT_TYPES,
  MULTI_START_PARAM,
} from "../../constants/interviewArtifactTypes";
import styles from "./InterviewEditors.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

export default function InterviewEditors(): JSX.Element {
  const { t } = useTranslation();
  const { id: selectedId } = useParams<{ id?: string }>();
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  const { items, item, isLoading, error, notFound, refresh } = useInterviewData(selectedId);

  const [showStartDialog, setShowStartDialog] = useState(false);
  const [startingType, setStartingType] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const firstTypeButtonRef = useRef<HTMLButtonElement>(null);

  const openStartDialog = useCallback((): void => {
    setStartError(null);
    setShowStartDialog(true);
  }, []);

  const closeStartDialog = useCallback((): void => {
    setShowStartDialog(false);
    setStartError(null);
  }, []);

  const handleStart = async (artifactType: string): Promise<void> => {
    if (!activeWorkspace) return;
    setStartingType(artifactType);
    setStartError(null);
    try {
      // A multi-kind discovery session is bound to no protocol, so it starts
      // with artifact_type=null and session_kind="multi".
      const state =
        artifactType === MULTI_START_PARAM
          ? await interviewsApi.start(activeWorkspace.id, null, "multi")
          : await interviewsApi.start(activeWorkspace.id, artifactType);
      setShowStartDialog(false);
      refresh();
      navigate(`/interviews/${state.id}`);
    } catch (err) {
      setStartError(toUserErrorMessage(err, t));
    } finally {
      setStartingType(null);
    }
  };

  // CTA entry point from other artifact list pages ("Prefer to create it in
  // a dialog?" -- RequirementEditors & co. link here as `/interviews?start=<Type>`)
  // and from the interview widget (`?start=<Type>` / `?start=multi`).
  // Skips the picker dialog since the type is already known; the param is
  // stripped right away so back/refresh never re-triggers a second session.
  const [searchParams, setSearchParams] = useSearchParams();
  const autoStartRequested = useRef(false);
  useEffect(() => {
    const requestedType = searchParams.get("start");
    if (!requestedType || autoStartRequested.current || !activeWorkspace) return;
    const isKnown =
      requestedType === MULTI_START_PARAM ||
      INTERVIEW_ARTIFACT_TYPES.includes(requestedType as (typeof INTERVIEW_ARTIFACT_TYPES)[number]);
    if (!isKnown) return;
    autoStartRequested.current = true;
    setSearchParams({}, { replace: true });
    void handleStart(requestedType);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, activeWorkspace]);

  const selectedSummary = items.find((s) => s.id === selectedId);

  // Issue #2124: the page-level loading and error states used to replace the
  // whole route, including its header — so this route (like every sibling
  // list page) had 0 <h1> until the first list response arrived, and a
  // screen-reader user entering the page lost the outline's entry point.
  // Both states keep the header and only swap the body.
  if (isLoading && items.length === 0) {
    return (
      <div data-testid="interviews-page" className={styles.page}>
        <PageHeader title={t("nav.interviews", "Interviews")} />
        <p className={styles.statusMessage}>{t("loading", "Laden...")}</p>
      </div>
    );
  }

  if (error && items.length === 0 && !notFound) {
    return (
      <div data-testid="interviews-page" className={styles.page}>
        <PageHeader title={t("nav.interviews", "Interviews")} />
        <div role="alert" className={styles.errorMessage}>
          <p className={styles.errorText}>{error.message}</p>
          <button className="btn-secondary" onClick={refresh} data-testid="interview-reload-btn">
            {t("actions.retry", "Retry")}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div data-testid="interviews-page" className={styles.page}>
      <PageHeader
        title={t("nav.interviews", "Interviews")}
        summary={t("interviews.summary", { count: items.length })}
        primaryAction={{
          label: t("interviews.newInterview", "New Interview"),
          prefixWithPlus: true,
          onClick: openStartDialog,
          testId: "create-interview-btn",
        }}
      />

      <div className={styles.splitWrapper}>
        <SplitView
          list={
            <InterviewList
              items={items}
              selectedId={selectedId}
              onSelect={(id) => navigate(`/interviews/${id}`)}
              workspaceId={activeWorkspace?.id ?? null}
            />
          }
          detail={
            notFound ? (
              // FE-04 (G5.2): a 404 deep link is a terminal state, not an
              // empty selection.
              <ArtifactNotFound backTo="/interviews" />
            ) : item ? (
              // #2218: no selection collapses the detail pane so the list
              // takes the full width.
              <InterviewDetail
                interview={item}
                artifactType={selectedSummary?.artifact_type}
                onChanged={refresh}
              />
            ) : null
          }
        />
      </div>

      {showStartDialog && (
        <Dialog
          title={t("interviews.newInterview", "New Interview")}
          description={t(
            "interviews.newInterviewDescription",
            "Pick what you want to brainstorm -- the assistant will interview you for it."
          )}
          onClose={closeStartDialog}
          testId="interview-start-dialog"
          initialFocusRef={firstTypeButtonRef}
        >
          {/* Issue #2124: the picker body is a *choice set*, not a form — the
              accessible name of the surrounding dialog only describes the
              dialog, so without a group name a screen-reader user tabbing into
              the buttons heard eight unrelated type names. `role="group"` +
              `aria-label` names the decision ("Pick an interview type") while
              keeping the buttons' own names meaningful. The dialog's own title
              stays an <h2> (page <h1> -> dialog <h2>, no skipped level). */}
          <div
            className={styles.typeGrid}
            role="group"
            aria-label={t("interviews.pickType", "Interviewtyp wählen")}
            data-testid="interview-type-group"
          >
            {INTERVIEW_ARTIFACT_TYPES.map((type, i) => (
              <button
                key={type}
                type="button"
                ref={i === 0 ? firstTypeButtonRef : undefined}
                className={`btn-secondary ${styles.typeButton}`}
                data-testid={`interview-start-${type}`}
                disabled={startingType !== null}
                onClick={() => void handleStart(type)}
              >
                {startingType === type ? (
                  <Spinner label={t("actions.creating", "Starting...")} />
                ) : (
                  // M-257: show the localized artifact type, not the raw API identifier.
                  t(`interview.start.${type}`, type)
                )}
              </button>
            ))}
            {/* Discovery entry point for users who don't know yet which type
                they need -- same option the widget offers, so /interviews on
                its own is the complete surface. */}
            <button
              type="button"
              className={`btn-secondary ${styles.typeButton}`}
              data-testid={`interview-start-${MULTI_START_PARAM}`}
              disabled={startingType !== null}
              onClick={() => void handleStart(MULTI_START_PARAM)}
            >
              {startingType === MULTI_START_PARAM ? (
                <Spinner label={t("actions.creating", "Starting...")} />
              ) : (
                t("interview.multiEntry")
              )}
            </button>
          </div>
          {startError && (
            <p role="alert" data-testid="interview-start-error" className={styles.createError}>
              {startError}
            </p>
          )}
        </Dialog>
      )}
    </div>
  );
}
