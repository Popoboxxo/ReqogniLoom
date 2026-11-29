/**
 * ARCH-L1-001 ReactFrontend — Unified Workflow Status Editor.
 *
 * leaf_id: COMP-RF-003
 * req_id:  REQ-160 (WorkflowFacade-driven transitions), REQ-161 (unified editor)
 *
 * A single, reusable control that renders the current WorkflowEngine state as a
 * status badge and the allowed transitions as an accessible dropdown menu, and
 * performs the transition through the WorkflowFacade transitions API. It replaces
 * the per-form hardcoded status <select> dropdowns so every artifact type shares
 * one lifecycle UI and one error-handling contract (REQ-161).
 *
 * States handled uniformly (REQ-160/161):
 *   - loading           → aria-busy badge while transitions are fetched/posted
 *   - error             → inline, role="alert" message (network / validation)
 *   - no transitions    → read-only badge (terminal state or `disabled`)
 *   - not initialized   → read-only badge + "workflow not initialized" hint when
 *                         the item has no WorkflowItemState / definition yet
 *   - change_reason     → inline required-reason input before the transition posts
 *
 * Accessibility:
 *   - role="status" on the badge; aria-busy during async work
 *   - trigger: aria-haspopup="menu" + aria-expanded; aria-label announces the move
 *   - keyboard: Enter/Space open, Arrow keys move, Escape closes; focus returns
 *     to the trigger after close/transition
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown, AlertCircle, Loader2 } from "lucide-react";
import {
  workflowTransitionsApi,
  type WorkflowArtifactType,
  type WorkflowAllowedTransition,
  type WorkflowTransitionsResponse,
} from "../../api/workflow-transitions";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import { getStatusBadgeStyle } from "../../utils/statusBadge";
import { getWorkflowStatusLabel } from "../../utils/workflowStatus";
import styles from "./WorkflowStatusEditor.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

export interface WorkflowStatusEditorProps {
  /** Artifact type — selects the backend transitions endpoint. */
  artifactType: WorkflowArtifactType;
  /** UUID of the artifact whose lifecycle is edited. */
  artifactId: string;
  /**
   * Current status mirror, used as the fallback label before transitions load.
   * Optional: artifacts without a status field (e.g. GlossaryTerm) pass
   * ``undefined`` and the control degrades to the workflow-driven state only.
   */
  currentStatus?: string;
  /** When true the control is read-only (badge only, no menu). */
  disabled?: boolean;
  /** Called with the new status after a successful transition. */
  onTransitionComplete?: (newStatus: string) => void;
  /** Optional wrapper className for layout composition. */
  className?: string;
}

/**
 * WorkflowStatusEditor — badge + accessible transitions dropdown (REQ-161).
 */
export function WorkflowStatusEditor({
  artifactType,
  artifactId,
  currentStatus,
  disabled = false,
  onTransitionComplete,
  className,
}: WorkflowStatusEditorProps): JSX.Element {
  const { t } = useTranslation();

  const [data, setData] = useState<WorkflowTransitionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  // Transition awaiting a mandatory change reason before it can be posted.
  const [pendingReason, setPendingReason] =
    useState<WorkflowAllowedTransition | null>(null);
  const [reason, setReason] = useState("");
  // #1732: the mandatory change reason is validated on click; the Confirm
  // button is only disabled while a transition is in flight.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
    fieldProps,
    errorId,
  } = useRequiredValidation();

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const reasonInputRef = useRef<HTMLTextAreaElement | null>(null);

  const allowed = useMemo(() => data?.allowed_transitions ?? [], [data]);
  const currentState = data?.current_state ?? currentStatus;
  // "not initialized": the item has neither a state nor a configured workflow.
  const notInitialized =
    data !== null &&
    data.current_state === null &&
    data.states.length === 0;
  const interactive = !disabled && allowed.length > 0;
  // Spec §4.4: a proposal replaces the plain status badge with an explicit
  // "proposed by X" hint. The transition buttons stay exactly as they are —
  // confirm/discard are ordinary transitions of the same state machine.
  const isProposal = (data?.current_state ?? null) === "proposed";
  const proposedBy = data?.proposed_by ?? null;

  const loadTransitions = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await workflowTransitionsApi.getTransitions(
        artifactType,
        artifactId
      );
      setData(resp);
    } catch {
      // A missing endpoint / uninitialized workflow degrades to read-only —
      // surface nothing noisy, just fall back to the current status badge.
      setData({
        current_state: null,
        states: [],
        allowed_transitions: [],
        proposed_by: null,
      });
    } finally {
      setLoading(false);
    }
  }, [artifactType, artifactId]);

  useEffect(() => {
    void loadTransitions();
  }, [loadTransitions]);

  // Close the menu on outside click.
  useEffect(() => {
    if (!menuOpen) return undefined;
    const onDown = (e: MouseEvent): void => {
      if (
        menuRef.current &&
        !menuRef.current.contains(e.target as Node) &&
        triggerRef.current &&
        !triggerRef.current.contains(e.target as Node)
      ) {
        setMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [menuOpen]);

  // Focus the reason input when a change-reason transition is pending.
  useEffect(() => {
    if (pendingReason) reasonInputRef.current?.focus();
  }, [pendingReason]);

  const closeMenu = useCallback((): void => {
    setMenuOpen(false);
    triggerRef.current?.focus();
  }, []);

  const runTransition = useCallback(
    async (tr: WorkflowAllowedTransition, changeReason: string): Promise<void> => {
      setBusy(true);
      setError(null);
      try {
        const result = await workflowTransitionsApi.transition(
          artifactType,
          artifactId,
          tr.target_state,
          changeReason
        );
        setPendingReason(null);
        setReason("");
        await loadTransitions();
        onTransitionComplete?.(result.new_state);
      } catch (err: unknown) {
        setError(toUserErrorMessage(err, t));
      } finally {
        setBusy(false);
        triggerRef.current?.focus();
      }
    },
    [artifactType, artifactId, loadTransitions, onTransitionComplete]
  );

  const selectTransition = useCallback(
    (tr: WorkflowAllowedTransition): void => {
      setMenuOpen(false);
      if (tr.requires_change_reason) {
        // Defer the POST until the mandatory reason is supplied.
        setPendingReason(tr);
        return;
      }
      void runTransition(tr, "");
    },
    [runTransition]
  );

  const onTriggerKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLButtonElement>): void => {
      if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex(0);
        setMenuOpen(true);
      }
    },
    []
  );

  const onMenuKeyDown = useCallback(
    (e: ReactKeyboardEvent<HTMLDivElement>): void => {
      if (e.key === "Escape") {
        e.preventDefault();
        closeMenu();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setActiveIndex((i) => (i + 1) % allowed.length);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setActiveIndex((i) => (i - 1 + allowed.length) % allowed.length);
      } else if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        const tr = allowed[activeIndex];
        if (tr) selectTransition(tr);
      }
    },
    [allowed, activeIndex, selectTransition, closeMenu]
  );

  // --- Styles (token-based, theme-safe) ---
  // Issue #876 (Etappe 5): the badge colour is a function of the (arbitrary)
  // workflow state, so it stays a computed identifier from the shared
  // `getStatusBadgeStyle()` — see `utils/badgeBase.ts` for why that returns a
  // `CSSProperties` object spread onto a `style` prop by design. Everything
  // else on this control now lives in `WorkflowStatusEditor.module.css`.
  const badgeStyle = {
    ...getStatusBadgeStyle(currentState || "draft"),
    display: "inline-flex",
    alignItems: "center",
    gap: "var(--space-1)",
    fontWeight: 600,
  } as const;

  // #2116: every status the control shows (badge text and both aria-labels) is
  // the translated label, never the raw machine value (`draft`).
  const currentStateLabel = currentState
    ? getWorkflowStatusLabel(currentState, t)
    : "";

  return (
    <div
      className={styles.root + (className ? ' ' + className : '')}
      data-testid="workflow-status-editor"
    >
      <div className={styles.triggerRow}>
        {isProposal && (
          <span
            data-testid="workflow-proposal-hint"
            role="note"
            className={styles.proposalHint}
          >
            {proposedBy
              ? t("workflow.proposal.hint", { agent: proposedBy })
              : t("workflow.proposal.hintUnknown")}
          </span>
        )}

        {/* Current state badge. #2116 follow-up: the visible text is the
            translated label, so the machine state travels alongside it as
            `data-status` for locale-independent assertions. */}
        <span
          role="status"
          aria-busy={loading || busy}
          data-testid="workflow-current-status"
          data-status={currentState || undefined}
          style={badgeStyle}
        >
          {(loading || busy) && (
            <Loader2
              size={12}
              aria-hidden="true"
              className={styles.spinner}
            />
          )}
          {currentStateLabel || "—"}
        </span>

        {/* Transition trigger (only when interactive) */}
        {interactive && (
          <button
            type="button"
            ref={triggerRef}
            data-testid="workflow-transition-trigger"
            className={"btn-secondary " + styles.trigger}
            onClick={() => {
              setActiveIndex(0);
              setMenuOpen((o) => !o);
            }}
            onKeyDown={onTriggerKeyDown}
            disabled={busy}
            aria-haspopup="menu"
            aria-expanded={menuOpen}
            aria-label={t("workflowEditor.changeStatusFrom", {
              from: currentStateLabel,
            })}
          >
            {t("workflowEditor.changeStatus")}
            <ChevronDown size={14} aria-hidden="true" />
          </button>
        )}

        {/* Transitions menu */}
        {menuOpen && interactive && (
          <div
            ref={menuRef}
            role="menu"
            data-testid="workflow-transition-menu"
            tabIndex={-1}
            onKeyDown={onMenuKeyDown}
            className={styles.menu}
          >
            {allowed.map((tr, idx) => (
              <button
                type="button"
                key={tr.target_state}
                role="menuitem"
                data-testid={`workflow-transition-option-${tr.target_state}`}
                onClick={() => selectTransition(tr)}
                onMouseEnter={() => setActiveIndex(idx)}
                aria-label={t("workflowEditor.transitionTo", {
                  from: currentStateLabel,
                  to: getWorkflowStatusLabel(tr.target_state, t),
                })}
                className={
                  'btn-ghost ' +
                  styles.menuItem +
                  ' ' +
                  (idx === activeIndex
                    ? styles.menuItemActive
                    : styles.menuItemInactive)
                }
              >
                <span>{`→ ${getWorkflowStatusLabel(tr.target_state, t)}`}</span>
                {tr.requires_change_reason && (
                  <span
                    aria-hidden="true"
                    title={t("workflowEditor.reasonRequired")}
                    className={styles.reasonMark}
                  >
                    *
                  </span>
                )}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Not-initialized hint (read-only) */}
      {notInitialized && !loading && (
        <span
          data-testid="workflow-not-initialized"
          className={styles.hint}
        >
          {t("workflowEditor.notInitialized")}
        </span>
      )}

      {/* Read-only, no-moves hint for an initialized-but-terminal state */}
      {!interactive && !notInitialized && !loading && !disabled && (
        <span
          data-testid="workflow-no-transitions"
          className={styles.hint}
        >
          {t("workflowEditor.noTransitions")}
        </span>
      )}

      {/* Mandatory change-reason prompt before posting the transition */}
      {pendingReason && (
        <div
          data-testid="workflow-reason-prompt"
          className={styles.reasonPrompt}
        >
          <label
            htmlFor="workflow-reason-input"
            className={styles.reasonLabel}
          >
            {t("workflowEditor.reasonFor", {
              to: pendingReason.target_state
                ? getWorkflowStatusLabel(pendingReason.target_state, t)
                : pendingReason.target_state,
            })}
          </label>
          <textarea
            id="workflow-reason-input"
            ref={reasonInputRef}
            data-testid="workflow-reason-input"
            value={reason}
            onChange={(e) => {
              setReason(e.target.value);
              clearError("reason");
            }}
            rows={2}
            className={styles.reasonInput}
            {...fieldProps("reason")}
          />
          {requiredErrors.reason ? (
            <p
              id={errorId("reason")}
              role="alert"
              data-testid="workflow-reason-error"
              className={styles.errorText}
            >
              {requiredErrors.reason}
            </p>
          ) : null}
          <div className={styles.reasonActions}>
            <button
              type="button"
              data-testid="workflow-reason-confirm"
              className="btn-primary"
              disabled={busy}
              onClick={() => {
                const fields = [
                  { name: "reason", value: reason, inputId: "workflow-reason-input" },
                ];
                const invalid = validate(fields);
                if (invalid.length > 0) {
                  focusFirstInvalid(fields, invalid);
                  return;
                }
                void runTransition(pendingReason, reason.trim());
              }}
            >
              {t("workflowEditor.confirm", "Confirm")}
            </button>
            <button
              type="button"
              data-testid="workflow-reason-cancel"
              className="btn-secondary"
              disabled={busy}
              onClick={() => {
                setPendingReason(null);
                setReason("");
                triggerRef.current?.focus();
              }}
            >
              {t("actions.cancel", "Cancel")}
            </button>
          </div>
        </div>
      )}

      {/* Error state */}
      {error && (
        <span
          role="alert"
          data-testid="workflow-error"
          className={styles.errorText}
        >
          <AlertCircle size={12} aria-hidden="true" />
          {error}
        </span>
      )}
    </div>
  );
}

WorkflowStatusEditor.displayName = "WorkflowStatusEditor";
