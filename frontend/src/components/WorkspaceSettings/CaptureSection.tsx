/**
 * CaptureSection — the workspace half of the "listening" switch (ADR-032).
 *
 * `capture.enabled` is a registered workspace-only preference (default off).
 * The generic `PreferenceLevelSection` in the appearance tab already renders
 * every registered key, but it shows the raw key with no explanation of the
 * second switch, so this dedicated section in the LLM tab carries the label,
 * the hint about the client-local switch and the same immediate PATCH.
 *
 * Both switches must be on: this workspace preference AND the client's local
 * listen switch (`reqogniloom-listen on <workspace_id>`), plus an API key with
 * the `capture` right. The section only owns the workspace one.
 */
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../api/client";
import {
  useEffectivePreferences,
  usePatchPreferenceLevel,
  usePreferenceLevel,
} from "../../queries/preferences";
import { SettingsCard } from "./SettingsCard";
import styles from "./WorkspaceSettings.module.css";

/** The registered preference key this section edits. */
export const CAPTURE_ENABLED_KEY = "capture.enabled";

export interface CaptureSectionProps {
  workspaceId: string;
}

export function CaptureSection({ workspaceId }: CaptureSectionProps): JSX.Element {
  const { t } = useTranslation();
  const level = usePreferenceLevel("workspace", workspaceId);
  const effective = useEffectivePreferences(workspaceId);
  const patch = usePatchPreferenceLevel("workspace", workspaceId);

  const stored = level.data?.values ?? {};
  const isSet = Object.prototype.hasOwnProperty.call(stored, CAPTURE_ENABLED_KEY);
  const effectiveEntry = effective.data?.values?.[CAPTURE_ENABLED_KEY];
  const value = isSet ? Boolean(stored[CAPTURE_ENABLED_KEY]) : Boolean(effectiveEntry?.value);

  const error = patch.error ?? level.error ?? effective.error;
  const errorMessage =
    error === null || error === undefined
      ? null
      : (extractApiErrorMessage(error) ?? t("errors.generic"));

  return (
    <SettingsCard title={t("settings.capture.title", "Zuhören (Ambient Capture)")}>
      <p className={styles.hint}>
        {t(
          "settings.capture.hint",
          "Erlaubt ReqogniLoom, Nutzer-Nachrichten aus Clients in diesem Workspace zu erfassen, um daraus Artefakt-Vorschläge zu bilden."
        )}
      </p>

      {errorMessage !== null && (
        <p role="alert" className={styles.errorBanner} data-testid="capture-error">
          {errorMessage}
        </p>
      )}

      <label className={styles.controlRow}>
        <input
          type="checkbox"
          checked={value}
          disabled={patch.isPending || level.isLoading}
          onChange={(event) => patch.mutate({ [CAPTURE_ENABLED_KEY]: event.target.checked })}
          data-testid="capture-enabled-toggle"
        />
        {t("settings.capture.enable", "Zuhören für diesen Workspace erlauben")}
      </label>

      <p className={styles.hint} data-testid="capture-source">
        {isSet
          ? t("preferences.setHere", "Hier gesetzt")
          : t("preferences.inherited", {
              source: t(`preferences.source.${effectiveEntry?.source ?? "default"}`, "Standard"),
            })}
      </p>
      <p className={styles.hint}>
        {t(
          "settings.capture.localSwitch",
          "Der lokale Schalter im Client muss zusätzlich an sein (reqogniloom-listen on <workspace_id>), und der API-Key braucht das capture-Recht."
        )}
      </p>
    </SettingsCard>
  );
}
