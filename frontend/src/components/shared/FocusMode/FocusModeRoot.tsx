/**
 * Issue #2216 — focus-mode shell affordances.
 *
 * Mounted once, as a direct child of the authenticated shell root (AppShell):
 *
 *   - installs the `F` / `Escape` keyboard contract,
 *   - renders the polite live region that announces entering/leaving,
 *   - renders the floating, keyboard-reachable "leave focus mode" chip while
 *     focus mode is on — the issue's guarantee that no user can get stuck in a
 *     chromeless state.
 *
 * The header/footer hiding itself is pure CSS on the shell root's
 * `data-focus-mode` attribute (see `AppShell.module.css`); this component only
 * owns what must stay visible and what must be spoken.
 */

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Minimize2 } from "lucide-react";

import {
  FOCUS_MODE_EXIT_SHORTCUT_ARIA,
  useFocusMode,
} from "../../../hooks/useFocusMode";
import {
  FOCUS_MODE_EXIT_TESTID,
  exitFocusMode,
  useFocusModeShortcut,
} from "../../../hooks/useFocusModeShortcut";
import styles from "./FocusModeRoot.module.css";

export function FocusModeRoot(): JSX.Element {
  useFocusModeShortcut();
  const { focusMode } = useFocusMode();
  const { t } = useTranslation();

  // One region, two messages: its text changing is what screen readers
  // announce. It starts EMPTY so the initial page paint does not announce
  // "focus mode off" — only an actual toggle speaks.
  const [announcement, setAnnouncement] = useState("");
  const previousFocusMode = useRef(focusMode);
  useEffect(() => {
    if (previousFocusMode.current === focusMode) return;
    previousFocusMode.current = focusMode;
    setAnnouncement(focusMode ? t("focusMode.entered") : t("focusMode.exited"));
  }, [focusMode, t]);

  return (
    <>
      <p
        className="visually-hidden"
        // `role="status"` only while there is a message: a permanently mounted
        // status region counts as a *visible* `[role="status"]` for Playwright
        // (the visually-hidden box has a 1px size) and breaks the global
        // "no visible status region when idle" contract that the toast/baseline
        // specs rely on. `aria-live` stays on the element, so the announcement
        // still works; the role appears together with the text.
        role={announcement ? "status" : undefined}
        aria-live="polite"
        aria-atomic="true"
        data-testid="focus-mode-announcement"
      >
        {announcement}
      </p>

      {focusMode && (
        <button
          type="button"
          className={`btn-secondary ${styles.exit}`}
          data-testid={FOCUS_MODE_EXIT_TESTID}
          aria-keyshortcuts={FOCUS_MODE_EXIT_SHORTCUT_ARIA}
          title={t("focusMode.exit")}
          onClick={exitFocusMode}
        >
          <Minimize2 aria-hidden="true" size={16} />
          <span>{t("focusMode.exit")}</span>
        </button>
      )}
    </>
  );
}
