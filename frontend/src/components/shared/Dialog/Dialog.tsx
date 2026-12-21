/**
 * ARCH-L1-001 ReactFrontend — <Dialog> (UI concept ch. 12.8).
 *
 * The binding modal primitive. Before this component the codebase had no
 * real dialog at all: nine call sites set `aria-modal="true"` on a plain
 * `<div>` *without* `role="dialog"` (which ARIA ignores, so screen readers
 * kept treating them as ordinary containers), and
 * `RequirementsList/ModalDialogBase.tsx` — despite the name — used to render
 * an inline form with neither overlay nor focus handling (removed in #873).
 *
 * The contract of ch. 12.8, in full:
 *   - `role="dialog"` **and** `aria-modal="true"` **and** `aria-labelledby`,
 *   - focus moves to the first operable element when it opens,
 *   - Tab / Shift+Tab cycle inside the dialog,
 *   - `Escape` closes,
 *   - focus returns to the triggering element when it closes,
 *   - `title` is mandatory and should repeat the label of its trigger.
 *
 * Rendered through a portal into `document.body` so no ancestor
 * `overflow`, `transform` or `z-index` (SplitView panels, sticky headers)
 * can clip it.
 *
 * Issue #874 — smartphone presentation. There is deliberately no separate
 * `ResponsiveDialog` component: the transform from centred modal to bottom
 * sheet below 640px is a *presentation* of the same panel, so it lives in
 * this primitive's stylesheet and every one of the ~28 call sites benefits
 * from one change instead of each dialog opting in. The only markup the sheet
 * adds is the decorative drag handle below (which is also what carries the
 * swipe-to-dismiss gesture); ARIA, focus order and the portal target are
 * byte-for-byte the same as the desktop dialog, so #955/#873 behaviour is not
 * affected at any viewport width. See docs/UI_KONZEPT.md §16.3 for the two
 * deliberate deviations from the issue's wording (no `ResponsiveDialog.tsx`
 * file, 44px instead of 48px touch targets).
 */

import {
  useCallback,
  useEffect,
  useId,
  useRef,
  type MouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { useFocusTrap } from "./use-focus-trap";
import { useSheetViewport, useSwipeToDismiss } from "./use-sheet-gestures";
import styles from "./Dialog.module.css";

export interface DialogProps {
  /**
   * Accessible name of the dialog, wired up via `aria-labelledby`.
   * Mandatory — ch. 12.8 wants it to match the label of the button that
   * opened the dialog.
   */
  title: string;
  /** Called on Escape, on the close button and on a backdrop click. */
  onClose: () => void;
  children: ReactNode;
  /** Optional one-liner below the title, exposed as `aria-describedby`. */
  description?: string;
  /**
   * Id of an externally rendered description element, exposed as
   * `aria-describedby` when `description` is not used. Additive (review round
   * 2, A-F9): lets a wrapper such as `<ConfirmDialog>`, which renders its own
   * message paragraph, link that paragraph without changing any existing
   * `description` consumer.
   */
  describedById?: string;
  /** Action row pinned to the bottom of the panel. */
  footer?: ReactNode;
  /** Panel width. Default `md`. */
  size?: "sm" | "md" | "lg";
  /** Focus target on open. Defaults to the first focusable element. */
  initialFocusRef?: RefObject<HTMLElement | null>;
  /**
   * Element to return focus to on close (issue #1278). Pass the ref of the
   * button that opened this dialog when that button is *disabled* while the
   * dialog is open — otherwise the browser blurs it before the focus trap can
   * snapshot `document.activeElement`, and focus falls back to `<body>`. See
   * `useFocusTrap`'s `triggerRef` for the full account.
   */
  triggerRef?: RefObject<HTMLElement | null>;
  /** Default `true`. Set to false for dialogs that must not be dismissed accidentally. */
  closeOnBackdropClick?: boolean;
  /**
   * Default `true`. When `false`, NOTHING dismisses the dialog (Escape, the
   * close button, the backdrop and the mobile swipe are all disabled) until
   * the caller turns it back on — the contract an in-flight mutation needs,
   * so its error can still render where the user is looking (#2577).
   */
  dismissible?: boolean;
  /** Default `true`. */
  showCloseButton?: boolean;
  testId?: string;
}

export function Dialog({
  title,
  onClose,
  children,
  description,
  describedById,
  footer,
  size = "md",
  initialFocusRef,
  triggerRef,
  closeOnBackdropClick = true,
  dismissible = true,
  showCloseButton = true,
  testId = "dialog",
}: DialogProps): JSX.Element | null {
  const { t } = useTranslation();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const reactId = useId();
  const titleId = `${reactId}-title`;
  const descriptionId = `${reactId}-description`;

  useFocusTrap({
    containerRef: panelRef,
    // #2577: a non-dismissible dialog must not close on Escape either; the
    // old `closeOnBackdropClick` gate only covered the backdrop while Escape
    // and the × button still closed it.
    onEscape: dismissible ? onClose : undefined,
    initialFocusRef,
    triggerRef,
  });

  // Issue #874: the bottom sheet's two JS half-parts. The viewport mirror is
  // unconditional (it is a no-op above the sheet breakpoint and where
  // `visualViewport` does not exist); the swipe is tied to the dialog's
  // dismissibility so a dialog that sets `closeOnBackdropClick={false}` — e.g.
  // a delete confirmation with a mutation in flight — cannot be swiped away
  // either.
  useSheetViewport(panelRef);
  const swipeHandlers = useSwipeToDismiss({
    onDismiss: onClose,
    enabled: dismissible && closeOnBackdropClick,
  });

  // While a modal is open the page behind it must not scroll away under
  // the scrim. The previous value is restored so nested dialogs and views
  // that already locked scrolling are not disturbed.
  useEffect(() => {
    const { body } = document;
    const previousOverflow = body.style.overflow;
    body.style.overflow = "hidden";
    return () => {
      body.style.overflow = previousOverflow;
    };
  }, []);

  const handleBackdropMouseDown = useCallback(
    (event: MouseEvent<HTMLDivElement>): void => {
      // `mousedown` on the overlay itself only: a drag that starts on a
      // text selection inside the panel and ends on the backdrop must not
      // close the dialog.
      if (event.target !== event.currentTarget) return;
      // Issue #991: the scrim is an un-focusable div, so the browser's default
      // mousedown action moves focus to <body> — and it does so *after* React
      // has already closed the dialog and restored focus to the trigger. That
      // default action then clobbers the restore, dropping keyboard users at
      // the top of the page. Suppressing it keeps focus where the trap's
      // cleanup put it; the close itself is unaffected (the handler still
      // runs, only the focus/selection side effect is cancelled).
      event.preventDefault();
      if (dismissible && closeOnBackdropClick) onClose();
    },
    [closeOnBackdropClick, dismissible, onClose]
  );

  // Guard for non-browser rendering (SSR, tooling) — there is no body to
  // portal into.
  if (typeof document === "undefined") return null;

  return createPortal(
    // The scrim's mousedown is a pointer convenience layered on the dialog
    // contract, not the only way out: Escape is the keyboard close path
    // (`useFocusTrap` `onEscape`) and the close button is a real tab stop, so
    // the overlay adds no unreachable action.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={styles.overlay}
      data-testid={`${testId}-overlay`}
      onMouseDown={handleBackdropMouseDown}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : describedById}
        className={`${styles.panel} ${styles[size]}`}
        data-testid={testId}
        tabIndex={-1}
      >
        {/* Issue #874: the bottom-sheet grabber. `display: none` above the
            640px breakpoint, so it is invisible on desktop/tablet; where it
            is visible it is a pure affordance — `aria-hidden` keeps it out of
            the accessibility tree and it carries no `tabIndex`, so the focus
            trap's first Tab stop is unchanged (`#800`). */}
        <div
          className={styles.handle}
          data-testid={`${testId}-handle`}
          aria-hidden="true"
          {...swipeHandlers}
        />

        <div className={styles.header}>
          <h2 id={titleId} className={styles.title}>
            {title}
          </h2>
          {showCloseButton && dismissible && (
            <button
              type="button"
              className={`btn-icon ${styles.close}`}
              data-testid={`${testId}-close`}
              onClick={onClose}
              aria-label={t("dialog.closeLabel", "Dialog schließen")}
              title={t("dialog.close", "Schließen")}
              // Issue #800: a destructive, unconfirmed action (discards the
              // whole form) must not sit in the normal keyboard Tab flow,
              // ahead of the fields a keyboard user is filling in. Escape
              // already closes the dialog, so the button stays reachable —
              // just not via Tab. `tabIndex={-1}` also removes it from
              // getFocusableElements() (see FOCUSABLE_SELECTOR), so the
              // focus trap's initial-focus and cycling logic skip it too.
              tabIndex={-1}
            >
              <span aria-hidden="true">×</span>
            </button>
          )}
        </div>

        {description && (
          <p id={descriptionId} className={styles.description}>
            {description}
          </p>
        )}

        {/* Issue #2114: `data-dialog-body` marks this element as the panel's
            single scrolling region, so a body that owns its own action row
            (the definition-driven `<ArtifactForm>`, whose actions must stay
            inside its `<form>` to remain the submit control) can pin that row
            to the bottom of the sheet without the dialog naming the form's
            classes. Inert above the sheet breakpoint: no stylesheet rule
            outside the sheet media query reads it. */}
        <div className={styles.content} data-dialog-body="">
          {children}
        </div>

        {footer && <div className={styles.footer}>{footer}</div>}
      </div>
    </div>,
    document.body
  );
}
