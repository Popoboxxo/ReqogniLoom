/**
 * ARCH-L1-001 ReactFrontend — shared transient-notification primitive (UI-51).
 *
 * leaf_id: COMP-RF-001 (shared primitives)
 * req_id:  REQ-L2-RF-030 (generic reusable frontend components)
 *
 * Four page-local toast re-implementations had converged on the same shape
 * (`useState<string | null>` + `window.setTimeout` + a `role="status"` div)
 * with three different auto-dismiss timings and, in three of them, a timer
 * that was never cleared — so a navigation away during the dismiss window
 * left a `setState` scheduled against an unmounted component (UI-38).
 *
 * This hook is that shape, once:
 *   - one canonical dismiss delay for every page,
 *   - the pending timer cancelled on re-show *and* on unmount,
 *   - `clear()` for the "a modal opened, hide the page toast" case.
 *
 * Not a global notification centre: a toast still belongs to the view that
 * raised it and is rendered by that view via `<Toast>`.
 */

import { useCallback, useEffect, useRef, useState } from "react";

/**
 * Canonical auto-dismiss delay in ms. The replaced implementations used
 * 2000/3000/3000/4000; 3000 is the value three of the four already had and is
 * long enough to read a one-line confirmation.
 */
export const TOAST_DISMISS_MS = 3000;

export interface ToastController {
  /** Currently displayed message, or `null` when nothing is shown. */
  message: string | null;
  /** Shows *message* and (re)starts the auto-dismiss timer. */
  show: (message: string) => void;
  /** Hides the current message and cancels the pending timer. */
  clear: () => void;
  /**
   * A11Y-10 (WCAG 2.2.1 Timing Adjustable): freeze the remaining dismiss time
   * while the pointer/keyboard focus is inside the toast.
   */
  pause: () => void;
  /** Resume a paused auto-dismiss timer with the time that was left. */
  resume: () => void;
}

export function useToast(dismissMs: number = TOAST_DISMISS_MS): ToastController {
  const [message, setMessage] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);
  /** Wall-clock instant at which the running timer dismisses, if any. */
  const deadlineRef = useRef<number | null>(null);
  /** Time left when paused (or the configured delay for a fresh toast). */
  const remainingRef = useRef<number>(dismissMs);
  /** M-142: hover + focus can pause concurrently; count open pauses. */
  const pauseCountRef = useRef<number>(0);

  const cancelTimer = useCallback((): void => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    deadlineRef.current = null;
  }, []);

  const schedule = useCallback((): void => {
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      deadlineRef.current = null;
      setMessage(null);
    }, remainingRef.current);
    deadlineRef.current = Date.now() + remainingRef.current;
  }, []);

  const clear = useCallback((): void => {
    cancelTimer();
    pauseCountRef.current = 0;
    setMessage(null);
  }, [cancelTimer]);

  const show = useCallback(
    (next: string): void => {
      cancelTimer();
      pauseCountRef.current = 0;
      setMessage(next);
      remainingRef.current = dismissMs;
      schedule();
    },
    [cancelTimer, dismissMs, schedule]
  );

  const pause = useCallback((): void => {
    // M-142: reference-count pauses (hover and focus can both be open) so a
    // single resume cannot restart the timer while the toast is still focused.
    pauseCountRef.current += 1;
    if (pauseCountRef.current > 1 || timerRef.current === null) return;
    const deadline = deadlineRef.current;
    const remaining = deadline === null ? dismissMs : Math.max(0, deadline - Date.now());
    cancelTimer();
    remainingRef.current = remaining;
  }, [cancelTimer, dismissMs]);

  const resume = useCallback((): void => {
    if (pauseCountRef.current <= 0) return;
    pauseCountRef.current -= 1;
    if (pauseCountRef.current > 0) return;
    if (remainingRef.current <= 0 || timerRef.current !== null) return;
    schedule();
  }, [schedule]);

  // The whole point of the primitive: no timer outlives the component.
  useEffect(() => cancelTimer, [cancelTimer]);

  return { message, show, clear, pause, resume };
}
