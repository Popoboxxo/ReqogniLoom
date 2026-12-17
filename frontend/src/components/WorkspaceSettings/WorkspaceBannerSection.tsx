/**
 * ARCH-L1-001 ReactFrontend — WorkspaceBannerSection (WorkspaceSettings, general tab).
 *
 * leaf_id: COMP-RF-001 (NavigationShell scope — Workspace-Konfigurations-UI)
 *
 * Workspace-Admin (or System-Admin) editor for this workspace's single
 * banner. Page-level access mirrors PermissionsSection's precedent (parent
 * gates on the admin role, UX-only — real enforcement is server-side via
 * WorkspaceBannerView's ctx.has_role("admin") / is_tenant_admin check).
 * No `show_on_login_page` field — the login page has no workspace context
 * (spec: that flag only exists on the global banner).
 */

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { bannersApi, type Banner, type BannerLevel } from "../../api/banners";
import type { UUID } from "../../types";
import styles from "./WorkspaceBannerSection.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import { useReportDirty } from "../../hooks/use-report-dirty";

const LEVELS: BannerLevel[] = ["neutral", "info", "warning", "critical"];

interface Props {
  workspaceId: UUID;
  /** Issue #2234: staged-edit signal for the host's unsaved-changes guard. */
  onDirtyChange?: (dirty: boolean) => void;
}

export function WorkspaceBannerSection({ workspaceId, onDirtyChange }: Props): JSX.Element {
  const { t } = useTranslation();
  const [banner, setBanner] = useState<Banner | null>(null);
  const [level, setLevel] = useState<BannerLevel>("neutral");
  const [message, setMessage] = useState("");
  const [enabled, setEnabled] = useState(false);
  const [dismissible, setDismissible] = useState(true);
  const [isLoading, setIsLoading] = useState(true);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A failed load is its own state: it must not be conflated with a failed
  // save, and it blocks writing until a load succeeds again (H-53).
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [savedOk, setSavedOk] = useState(false);
  // See BannerSection: the initial load must never overwrite input the admin
  // already typed (StrictMode runs the effect twice; issue #947).
  const dirtyRef = useRef(false);
  // The workspace whose server state the form reflects. A save is only
  // allowed while this matches the selected workspace: right after a switch
  // the inputs still carry the previous workspace's values for one frame
  // (H-53).
  const loadedWorkspaceRef = useRef<UUID | null>(null);

  // Issue #2234: compare the draft against the last server state so the host
  // can warn before this section's Save-only edits are discarded.
  const isDirty =
    !isLoading &&
    (message !== (banner?.message ?? "") ||
      level !== (banner?.level ?? "neutral") ||
      enabled !== (banner?.enabled ?? false) ||
      dismissible !== (banner?.dismissible ?? true));
  useReportDirty(isDirty, onDirtyChange);

  useEffect(() => {
    let cancelled = false;
    // A different workspace is a fresh load, so prior edits no longer apply.
    dirtyRef.current = false;
    loadedWorkspaceRef.current = null;
    // Reset the form before loading: after a failed load the inputs would
    // otherwise keep the previous workspace's banner and Save could write it
    // into the newly selected workspace (H-53).
    setBanner(null);
    setLevel("neutral");
    setMessage("");
    setEnabled(false);
    setDismissible(true);
    setError(null);
    setLoadError(null);
    setSavedOk(false);
    setIsLoading(true);
    bannersApi
      .getWorkspace(workspaceId)
      .then((existing) => {
        if (cancelled) return;
        loadedWorkspaceRef.current = workspaceId;
        if (!existing || dirtyRef.current) return;
        setBanner(existing);
        setLevel(existing.level);
        setMessage(existing.message);
        setEnabled(existing.enabled);
        setDismissible(existing.dismissible);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(toUserErrorMessage(err, t));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, reloadToken]);

  const handleLevelChange = (next: BannerLevel): void => {
    dirtyRef.current = true;
    setLevel(next);
    setSavedOk(false);
    if (next === "critical" && !banner) setDismissible(false);
  };

  const handleSave = async (): Promise<void> => {
    // Never write values that do not belong to this workspace: a failed load
    // leaves no trustworthy server state behind the form (H-53).
    if (loadError !== null || loadedWorkspaceRef.current !== workspaceId) return;
    setIsSaving(true);
    setError(null);
    setSavedOk(false);
    try {
      const updated = await bannersApi.putWorkspace(workspaceId, {
        level,
        message,
        enabled,
        dismissible,
      });
      setBanner(updated);
      setSavedOk(true);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsSaving(false);
    }
  };

  if (isLoading) {
    return (
      <section className={styles.section} data-testid="workspace-banner-section">
        <h3 className={styles.heading}>{t("banners.workspaceTitle", "Workspace Banner")}</h3>
        <p>{t("loading", "Loading...")}</p>
      </section>
    );
  }

  return (
    <section className={styles.section} data-testid="workspace-banner-section">
      <h3 className={styles.heading}>{t("banners.workspaceTitle", "Workspace Banner")}</h3>

      {loadError && (
        <div role="alert" className={styles.error} data-testid="workspace-banner-load-error">
          <p>{loadError}</p>
          <button
            type="button"
            className="btn-secondary"
            data-testid="workspace-banner-retry"
            onClick={() => setReloadToken((token) => token + 1)}
          >
            {t("actions.retry", "Retry")}
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      )}
      {savedOk && <p className={styles.saved}>{t("actions.saved", "Saved.")}</p>}

      <label className={styles.checkboxLabel}>
        <input
          type="checkbox"
          data-testid="workspace-banner-enabled-toggle"
          checked={enabled}
          onChange={(e) => {
            dirtyRef.current = true;
            setEnabled(e.target.checked);
            setSavedOk(false);
          }}
        />
        {t("banners.enabled", "Enabled")}
      </label>

      <div className={styles.field}>
        <span className={styles.label}>{t("banners.levelLabel", "Level")}</span>
        <div className={styles.levelGroup} data-testid="workspace-banner-level-group">
          {LEVELS.map((lvl) => (
            <label key={lvl} className={styles.checkboxLabel}>
              <input
                type="radio"
                name="workspace-banner-level"
                data-testid={`workspace-banner-level-${lvl}`}
                checked={level === lvl}
                onChange={() => handleLevelChange(lvl)}
              />
              {t(`banners.level.${lvl}`, lvl)}
            </label>
          ))}
        </div>
      </div>

      <div className={styles.field}>
        <label className={styles.label} htmlFor="workspace-banner-message-input">
          {t("banners.messageLabel", "Message (Markdown)")}
        </label>
        <textarea
          id="workspace-banner-message-input"
          data-testid="workspace-banner-message-input"
          className={styles.textarea}
          value={message}
          onChange={(e) => {
            dirtyRef.current = true;
            setMessage(e.target.value);
            setSavedOk(false);
          }}
          placeholder={t("banners.messagePlaceholder", "Markdown text...")}
        />
      </div>

      <label className={styles.checkboxLabel}>
        <input
          type="checkbox"
          data-testid="workspace-banner-dismissible-toggle"
          checked={dismissible}
          onChange={(e) => {
            dirtyRef.current = true;
            setDismissible(e.target.checked);
            setSavedOk(false);
          }}
        />
        {t("banners.dismissibleField", "Dismissible by end users")}
      </label>

      <div>
        <button
          type="button"
          data-testid="workspace-banner-save-button"
          className={`btn-primary ${styles.saveButton}`}
          disabled={isSaving || loadError !== null}
          onClick={() => void handleSave()}
        >
          {isSaving ? "…" : t("actions.save")}
        </button>
      </div>
    </section>
  );
}
