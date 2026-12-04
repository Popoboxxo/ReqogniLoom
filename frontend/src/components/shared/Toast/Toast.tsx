/**
 * ARCH-L1-001 ReactFrontend — shared toast rendering (A11Y-10).
 *
 * Pairs with `useToast`. Adds the two things the WCAG 2.2.1 finding asked for:
 * a manual dismiss control and pause-on-hover/focus, so a transient
 * confirmation does not vanish while the reader is still on it or while an AT
 * polite queue is still speaking.
 *
 * The status/alert role stays on the wrapper (not the inner text) because
 * existing call sites and their tests assert the role on the toast element
 * itself. Consumers keep their own visual class via `className`.
 */
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { ToastController } from "./useToast";
import styles from "./Toast.module.css";

export interface ToastProps {
  controller: ToastController;
  /** Root test id — kept byte-identical by each migrated call site. */
  testId: string;
  /** Consumer styling (background, spacing) applied to the wrapper. */
  className?: string;
  role?: "status" | "alert";
  /** Extra actions rendered between the message and the dismiss button. */
  children?: ReactNode;
}

export function Toast({
  controller,
  testId,
  className,
  role = "status",
  children,
}: ToastProps): JSX.Element | null {
  const { t } = useTranslation();

  if (!controller.message) return null;

  return (
    // Hover/focus only pause the auto-dismiss timer; this element is a
    // status/alert region, not an interactive control.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={className ? `${styles.toast} ${className}` : styles.toast}
      data-testid={testId}
      role={role}
      onMouseEnter={controller.pause}
      onMouseLeave={controller.resume}
      onFocus={controller.pause}
      onBlur={controller.resume}
    >
      <span className={styles.message}>{controller.message}</span>
      {children}
      <button
        type="button"
        className={`btn btn-icon ${styles.dismiss}`}
        data-testid={`${testId}-dismiss`}
        aria-label={t("banners.dismiss")}
        onClick={controller.clear}
      >
        ×
      </button>
    </div>
  );
}
