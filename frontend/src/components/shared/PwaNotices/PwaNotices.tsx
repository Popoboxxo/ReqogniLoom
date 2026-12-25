/**
 * Offline notice + update banner (plan M2, REQ-214).
 *
 * Both are context-free primitives rendered next to the app shell: an offline
 * banner tells the user why writes fail, the update banner asks before a new
 * service worker takes over. `data-testid` on both for E2E.
 */
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { onPwaUpdateAvailable, pwaApplyUpdate, pwaNeedsRefresh } from "../../../pwa/register";
import styles from "./PwaNotices.module.css";

export function PwaNotices(): JSX.Element | null {
  const { t } = useTranslation();
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine
  );
  const [updateAvailable, setUpdateAvailable] = useState(() => pwaNeedsRefresh());

  useEffect(() => {
    const onOnline = (): void => setOnline(true);
    const onOffline = (): void => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    const unsubscribe = onPwaUpdateAvailable(() => setUpdateAvailable(pwaNeedsRefresh()));
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      unsubscribe();
    };
  }, []);

  const applyUpdate = useCallback((): void => {
    void pwaApplyUpdate();
  }, []);

  // M-138: keep the live region mounted even with nothing to say — a region
  // that is created together with its text is not reliably announced.
  return (
    <div className={styles.pwaNotices} role="status" aria-live="polite">
      {!online && (
        <div className={`${styles.pwaNotice} ${styles.offline}`} data-testid="offline-notice">
          {t("pwa.offlineNotice", "Offline — changes cannot be saved.")}
        </div>
      )}
      {updateAvailable && (
        <div className={`${styles.pwaNotice} ${styles.update}`} data-testid="pwa-update-banner">
          <span>{t("pwa.updateAvailable", "A new version is available.")}</span>
          <button
            type="button"
            className="btn-primary"
            onClick={applyUpdate}
            data-testid="pwa-update-apply"
          >
            {t("pwa.updateApply", "Reload now")}
          </button>
        </div>
      )}
    </div>
  );
}
