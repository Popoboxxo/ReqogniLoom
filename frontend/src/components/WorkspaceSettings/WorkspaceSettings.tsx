/**
 * ARCH-L1-001 ReactFrontend — WorkspaceSettings (REQ-L2-RF-012).
 *
 * leaf_id: COMP-RF-001 (NavigationShell scope — Workspace-Konfigurations-UI)
 * req_id:  REQ-L2-RF-012 (Workspace-Konfigurations-UI),
 *          REQ-L2-RF-007 (Preset-Wechsel),
 *          REQ-L2-RF-008 (Terminologie-Profil),
 *          REQ-L1-042 (Workspace Lifecycle Management),
 *          REQ-L1-027 (Per-user visibility overrides — Sichtbarkeit section),
 *          REQ-015   (Redesign: konsistente Sektions-/Tab-Struktur)
 *
 * REQ-015: the settings surface is organised into tabs. All settings groups
 * share a single card/heading style (aligned with ApiKeysSection) instead of
 * the previous per-block inline card styles. The child sections
 * (Llm/PromptTemplate/Workflows/Permissions/BackupRestore) already render their
 * own consistently-styled <section> cards, so they are embedded unchanged.
 *
 * Issue #986: the page itself now uses the shared control standard — the
 * canonical `.btn-*` classes for every button and `.field-input`/`.field-select`
 * for inputs/selects — with all page-local layout in
 * `WorkspaceSettings.module.css`. No inline `style={{...}}` block remains here;
 * the previous ad-hoc `primaryButtonStyle`/`selectStyle`/tab geometry (the
 * "10 style signatures for 22 buttons" the issue measured) is gone.
 *
 * Issue #119 resolved the former overlap between the (unused, `ai_prompts`-blob
 * based) `AiPromptsSection` and `PromptTemplateSection`: there is now a single
 * `AiPromptsSection` backed by the `/prompt-templates/slots/` API, covering
 * every prompt slot at both the global and the per-workspace scope.
 */

import { useState, useCallback, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Check, X } from "lucide-react";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useAuth } from "../../context/AuthContext";
import { useTheme } from "../../context/ThemeContext";
import type { WorkspacePreset, TerminologyProfile } from "../../types";
import { workspacesApi } from "../../api/workspaces";
import { i18n } from "../../i18n/index";
import { WorkflowPermissionsSection } from "./WorkflowPermissionsSection";
import { AttributeEditorPage } from "../AttributeEditor";
import { PermissionsSection } from "./PermissionsSection";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import { LlmSettingsSection } from "./LlmSettingsSection";
import { AiPromptsSection } from "./AiPromptsSection";
import { PromptVariablesSection } from "./PromptVariablesSection";
import { McpConnectionSection } from "./McpConnectionSection";
import { ContextGraphSettingsSection } from "./ContextGraphSettingsSection";
import { GlossaryReferenceSection } from "./GlossaryReferenceSection";
import { WorkspaceBannerSection } from "./WorkspaceBannerSection";
import { MemorySettingsSection } from "./MemorySettingsSection";
import { TreeDisplaySection } from "./TreeDisplaySection";
import { CardFieldsSection } from "./CardFieldsSection";
import { CreateFormSection } from "./CreateFormSection";
import { TierLadderSection } from "./TierLadderSection";
import { PreferenceLevelSection } from "../shared/PreferenceLevelSection/PreferenceLevelSection";
import { useLinkTypes } from "../../context/LinkTypeContext";
import { PageHeader } from "../shared/PageHeader";
import { handleTablistKeyDown, tabRovingTabIndex } from "../shared/tablistKeyboardNav";
import { useUnsavedChangesGuard } from "../../hooks/use-unsaved-changes-guard";
import styles from "./WorkspaceSettings.module.css";

const PRESET_FEATURES: Record<WorkspacePreset, { baselines: boolean; changeReason: string; workflow: string }> = {
  minimal:  { baselines: false, changeReason: "optional", workflow: "Basic (Draft/Approved)" },
  standard: { baselines: true,  changeReason: "optional", workflow: "Full (Draft/Approved/Deprecated)" },
  extended: { baselines: true,  changeReason: "required", workflow: "Full + Approval workflow" },
};

/** Ordinal rank for rigor comparison — a switch to a lower rank is a
 * downgrade (UI-22: extended→minimal used to fire on the radio's onChange
 * with no warning that it drops rigor-gated behaviour like baselines and
 * the approval workflow). */
const PRESET_RANK: Record<WorkspacePreset, number> = {
  minimal: 0,
  standard: 1,
  extended: 2,
};

/**
 * Tab identifiers for the settings surface (REQ-015; REQ-184/185 IA split).
 * The former ``governance`` tab is rebuilt as ``workflows-permissions``; the
 * former ``admin`` tab relocated to System Settings (SCR-204).
 *
 * M-03: ``appearance`` splits the two *presentation* preferences (interface
 * language and theme) out of ``general``. They were sitting between the
 * workspace's rigor preset, terminology profile and data-management actions —
 * settings that change how the product behaves — even though they only change
 * how it looks, and are the two a user is most likely to go looking for.
 * ``general`` keeps everything that configures the workspace itself.
 */
type SettingsTabId =
  | "general"
  | "appearance"
  | "traceability"
  | "llm"
  | "workflows-permissions"
  | "attributes";

/** Keyboard (arrow-key) traversal order — must mirror the rendered order. */
const SETTINGS_TAB_IDS: SettingsTabId[] = [
  "general",
  "appearance",
  "traceability",
  "llm",
  "workflows-permissions",
  "attributes",
];

function isSettingsTabId(value: string | null): value is SettingsTabId {
  return value !== null && (SETTINGS_TAB_IDS as string[]).includes(value);
}

export default function WorkspaceSettings(): JSX.Element {
  const { t, i18n: i18nInstance } = useTranslation();
  // Same DE/EN resolution convention as CreateTraceLinkDialog (triLabelLang).
  const triLabelLang = i18nInstance?.language?.startsWith("de") ? "de" : "en";
  const {
    activeWorkspace,
    reloadWorkspaces,
  } = useWorkspace();
  const { roles } = useAuth();
  const { creatableLinkTypes, labelFor } = useLinkTypes();
  // A <select> silently falls back to option[0] for a value it does not
  // carry — render the stored value as an extra disabled option when it is
  // absent from the catalog, otherwise saving an untouched form downgrades
  // a working configuration (e.g. a retired pre-catalog default).
  const decompositionTypeIsKnown = creatableLinkTypes.some(
    (row) => row.key === activeWorkspace?.decomposition_link_type,
  );
  const defaultTypeIsKnown = creatableLinkTypes.some(
    (row) => row.key === activeWorkspace?.default_link_type,
  );

  const [name, setName] = useState(activeWorkspace?.name ?? "");
  // `activeWorkspace` often carries a stale/placeholder `name` on this
  // component's first render even though its `id` is already the real
  // workspace id (WorkspaceContext seeds `DEFAULT_WORKSPACE.id` from
  // sessionStorage before the real workspace object resolves) —
  // `useState`'s initializer only runs once, so keying this resync on `id`
  // alone misses that transition entirely and the field stays permanently
  // empty. Depending on `name` too re-syncs the moment the real value
  // arrives. This still never clobbers an in-progress edit: after a save,
  // `activeWorkspace.name` becomes exactly what `name` already holds, so
  // the resync is a same-value no-op.
  useEffect(() => {
    setName(activeWorkspace?.name ?? "");
  }, [activeWorkspace?.id, activeWorkspace?.name]);
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [savedOk, setSavedOk] = useState(false);
  // #609: allow deep-linking a tab via ?tab=llm (e.g. the /prompts redirect)
  // instead of always landing on "general".
  const [searchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState<SettingsTabId>(() => {
    const requested = searchParams.get("tab");
    return isSettingsTabId(requested) ? requested : "general";
  });

  const isAdmin = roles.includes("admin");

  // Issue #2234: unsaved-changes guard. Several sections on this page keep a
  // local draft until their Save button is clicked; a tab switch unmounts
  // them and an in-app navigation leaves the route. Both used to drop that
  // draft silently. Sections report through `markSectionDirty`, the name
  // field is compared directly (it survives a tab switch, so it only blocks
  // route exits, not tab changes).
  const [dirtySections, setDirtySections] = useState<string[]>([]);
  const [pendingTab, setPendingTab] = useState<SettingsTabId | null>(null);
  const markSectionDirty = useCallback((key: string, dirty: boolean): void => {
    setDirtySections((previous) => {
      const present = previous.includes(key);
      if (dirty === present) return previous;
      return dirty ? [...previous, key] : previous.filter((entry) => entry !== key);
    });
  }, []);
  const nameDirty = activeWorkspace
    ? name.trim() !== activeWorkspace.name
    : false;
  const isDirty = nameDirty || dirtySections.length > 0;
  const unsavedGuard = useUnsavedChangesGuard(isDirty);
  const hasSectionDrafts = dirtySections.length > 0;

  /**
   * A tab switch unmounts the active panel. Ask before discarding its staged
   * drafts — same ConfirmDialog mechanic as SystemSettings.
   */
  const requestTab = useCallback(
    (tab: SettingsTabId): void => {
      if (tab === activeTab) return;
      if (hasSectionDrafts) {
        setPendingTab(tab);
        return;
      }
      setDirtySections([]);
      setActiveTab(tab);
    },
    [activeTab, hasSectionDrafts],
  );

  const applyTab = useCallback((tab: SettingsTabId): void => {
    setPendingTab(null);
    setDirtySections([]);
    setActiveTab(tab);
  }, []);

  // UI-22: a pending downgrade waits here for confirmation instead of
  // switching the preset straight from the radio's onChange.
  const [pendingPresetDowngrade, setPendingPresetDowngrade] = useState<WorkspacePreset | null>(null);

  const handlePresetChange = useCallback(async (preset: WorkspacePreset): Promise<void> => {
    if (!activeWorkspace || preset === activeWorkspace.preset) return;
    setSaveError(null);
    setSavedOk(false);
    try {
      await workspacesApi.setPreset(activeWorkspace.id, preset);
      await reloadWorkspaces(activeWorkspace.id);
      setSavedOk(true);
    } catch (err: unknown) {
      setSaveError((err as { error?: { message?: string } })?.error?.message ?? String(err));
    }
  }, [activeWorkspace, reloadWorkspaces]);

  const requestPresetChange = useCallback((preset: WorkspacePreset): void => {
    if (!activeWorkspace) return;
    const isDowngrade = PRESET_RANK[preset] < PRESET_RANK[activeWorkspace.preset as WorkspacePreset];
    if (isDowngrade) {
      setPendingPresetDowngrade(preset);
      return;
    }
    void handlePresetChange(preset);
  }, [activeWorkspace, handlePresetChange]);

  const confirmPresetDowngrade = useCallback((): void => {
    if (!pendingPresetDowngrade) return;
    const preset = pendingPresetDowngrade;
    setPendingPresetDowngrade(null);
    void handlePresetChange(preset);
  }, [pendingPresetDowngrade, handlePresetChange]);

  const handleProfileChange = useCallback(async (profile: TerminologyProfile): Promise<void> => {
    if (!activeWorkspace || profile === activeWorkspace.terminology_profile) return;
    setSaveError(null);
    setSavedOk(false);
    try {
      await workspacesApi.update(activeWorkspace.id, { terminology_profile: profile });
      await reloadWorkspaces(activeWorkspace.id);
      setSavedOk(true);
    } catch (err: unknown) {
      setSaveError((err as { error?: { message?: string } })?.error?.message ?? String(err));
    }
  }, [activeWorkspace, reloadWorkspaces]);

  const handleLanguageChange = useCallback(async (lang: string): Promise<void> => {
    void i18n.changeLanguage(lang);
    document.documentElement.lang = lang;
    if (!activeWorkspace || lang === activeWorkspace.language) return;
    setSaveError(null);
    setSavedOk(false);
    try {
      await workspacesApi.update(activeWorkspace.id, { language: lang });
      await reloadWorkspaces(activeWorkspace.id);
      setSavedOk(true);
    } catch (err: unknown) {
      setSaveError((err as { error?: { message?: string } })?.error?.message ?? String(err));
    }
  }, [activeWorkspace, reloadWorkspaces]);

  // Theme Presets: two independent axes (palette x mode), resolved and
  // persisted by ThemeContext — no longer a workspace-owned `theme` field.
  const { paletteKey, mode, palettes, setPreference } = useTheme();

  // #1732: the rename action validates on click and explains an empty name at
  // the field instead of greying the button out.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
    fieldProps,
    errorId,
  } = useRequiredValidation();

  const handleSaveName = useCallback(async (): Promise<void> => {
    if (!activeWorkspace) return;
    const fields = [
      { name: "name", value: name, inputId: "workspace-name-input" },
    ];
    const invalid = validate(fields);
    if (invalid.length > 0) {
      focusFirstInvalid(fields, invalid);
      return;
    }
    // A no-op rename (identical value) is accepted: a silent disabled button
    // was the #1732 defect, and the PATCH is idempotent.
    if (name.trim() === activeWorkspace.name) return;
    setSaveError(null);
    setSavedOk(false);
    setIsSaving(true);
    try {
      await workspacesApi.update(activeWorkspace.id, { name: name.trim() });
      await reloadWorkspaces(activeWorkspace.id);
      setSavedOk(true);
    } catch (err: unknown) {
      setSaveError((err as { error?: { message?: string } })?.error?.message ?? String(err));
    } finally {
      setIsSaving(false);
    }
  }, [activeWorkspace, name, reloadWorkspaces, validate, focusFirstInvalid]);

  // Early returns AFTER hooks to keep hook order stable across renders.
  if (!activeWorkspace) {
    return <p className={styles.notice}>{t("errors.generic")}</p>;
  }

  if (!isAdmin) {
    return (
      <div className={styles.notice}>
        <PageHeader title={t("nav.settings")} />
        <p className={styles.noticeText}>
          {t("settings.adminOnly", "You must be an admin to view or edit Workspace Settings. Please visit the Profile dialog for personal preferences.")}
        </p>
      </div>
    );
  }

  const currentPreset = activeWorkspace.preset as WorkspacePreset;

  const TABS: { id: SettingsTabId; label: string }[] = [
    { id: "general", label: t("settings.tabs.general", "Allgemein") },
    { id: "appearance", label: t("settings.tabs.appearance", "Darstellung") },
    { id: "traceability", label: t("settings.tabs.traceability", "Traceability") },
    { id: "llm", label: t("settings.tabs.llm", "LLM & Prompts") },
    { id: "workflows-permissions", label: t("settings.tabs.governanceReplacement", "Workflows & Permissions") },
    { id: "attributes", label: t("settings.tabs.attributes", "Attributes") },
  ];

  return (
    <div data-testid="workspace-settings" className={styles.page}>
      <PageHeader
        title={t("nav.settings")}
        summary={t(
          "settings.pageSummary",
          "Workspace-Konfiguration: Preset, Traceability, Sichtbarkeit, LLM-Einstellungen und Workflows.",
        )}
      />

      {/* Tab navigation (REQ-015) */}
      <div
        role="tablist"
        aria-label={t("nav.settings")}
        data-testid="settings-tablist"
        className={styles.tablist}
        onKeyDown={(e) => handleTablistKeyDown(e, SETTINGS_TAB_IDS, activeTab, requestTab)}
      >
        {TABS.map((tab) => {
          const isTabActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`settings-tab-${tab.id}`}
              data-testid={`settings-tab-${tab.id}`}
              aria-selected={isTabActive}
              aria-controls={`settings-panel-${tab.id}`}
              tabIndex={tabRovingTabIndex(tab.id, activeTab)}
              onClick={() => requestTab(tab.id)}
              className={`btn-tab ${styles.tab}`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      <div
        role="tabpanel"
        id={`settings-panel-${activeTab}`}
        data-testid={`settings-panel-${activeTab}`}
        aria-labelledby={`settings-tab-${activeTab}`}
      >
        {/* ---------------- General ---------------- */}
        {activeTab === "general" && (
          <>
            {/* Workspace Name */}
            <section className={styles.card}>
              <h3 id="workspace-name-heading" className={styles.heading}>{t("settings.workspaceName", "Workspace Name")}</h3>
              <div className={styles.row}>
                <input
                  id="workspace-name-input"
                  data-testid="workspace-name-input"
                  aria-labelledby="workspace-name-heading"
                  value={name}
                  onChange={(e) => {
                    setName(e.target.value);
                    setSavedOk(false);
                    clearError("name");
                  }}
                  className="field-input"
                  {...fieldProps("name")}
                />
                <button
                  type="button"
                  className="btn-primary"
                  data-testid="workspace-name-save"
                  onClick={() => void handleSaveName()}
                  disabled={isSaving}
                >
                  {isSaving ? "…" : t("actions.save")}
                </button>
              </div>
              {requiredErrors.name ? (
                <p
                  id={errorId("name")}
                  role="alert"
                  data-testid="workspace-name-error"
                  className={styles.errorBanner}
                >
                  {requiredErrors.name}
                </p>
              ) : null}
            </section>

            {/* Preset */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.preset")}</h3>
              <div data-testid="preset-selector">
                {(["minimal", "standard", "extended"] as WorkspacePreset[]).map((preset) => {
                  const features = PRESET_FEATURES[preset];
                  const isActive = currentPreset === preset;
                  return (
                    <label
                      key={preset}
                      className={`${styles.optionCard} ${isActive ? styles.optionCardActive : ""}`}
                    >
                      <input
                        type="radio"
                        name="preset"
                        value={preset}
                        checked={isActive}
                        onChange={() => requestPresetChange(preset)}
                        data-testid={`preset-option-${preset}`}
                      />
                      <div>
                        <div className={styles.optionTitle}>{preset}</div>
                        <div
                          data-testid={`preset-features-${preset}`}
                          className={styles.optionMeta}
                        >
                          <div>
                            <span
                              role="img"
                              aria-label={
                                features.baselines
                                  ? t("common.yes", "Yes")
                                  : t("common.no", "No")
                              }
                            >
                              {features.baselines ? (
                                <Check aria-hidden="true" size={14} />
                              ) : (
                                <X aria-hidden="true" size={14} />
                              )}
                            </span>{" "}
                            {t("settings.presets.baselines", "Baselines")}
                          </div>
                          <div>
                            {features.changeReason === "required" ? (
                              <Check aria-hidden="true" size={14} />
                            ) : (
                              <X aria-hidden="true" size={14} />
                            )}{" "}
                            {t("settings.presets.changeReason", "Change Reason")}{" "}
                            ({features.changeReason === "required" ? t("settings.presets.required", "required") : t("settings.presets.optional", "optional")})
                          </div>
                          <div>
                            <Check aria-hidden="true" size={14} />{" "}
                            {t("settings.presets.workflow", "Workflow")}: {features.workflow}
                          </div>
                        </div>
                      </div>
                    </label>
                  );
                })}
              </div>
            </section>

            {/* Terminology Profile */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.terminologyProfile")}</h3>
              {(["dev_mode", "se_mode"] as TerminologyProfile[]).map((profile) => (
                <label
                  key={profile}
                  className={`${styles.optionCard} ${activeWorkspace.terminology_profile === profile ? styles.optionCardActive : ""}`}
                >
                  <input
                    type="radio"
                    name="profile"
                    value={profile}
                    checked={activeWorkspace.terminology_profile === profile}
                    onChange={() => void handleProfileChange(profile)}
                    data-testid={`profile-option-${profile}`}
                  />
                  <div>
                    <div className={styles.optionTitle}>
                      {profile === "dev_mode" ? t("settings.devMode") : t("settings.seMode")}
                    </div>
                    <div className={styles.optionMeta}>
                      {profile === "dev_mode" ? t("settings.devModeHint", "Feature / Story / Task") : t("settings.seModeHint", "System / Subsystem / Component")}
                    </div>
                  </div>
                </label>
              ))}
            </section>

            {/* Requirement tier ladder (P2 Task 2.10): the named positions a
                requirement's tier can take. Workspace configuration, so it sits
                next to the preset and the terminology profile; the server
                re-asserts workspace-admin on save. */}
            <TierLadderSection
              workspaceId={activeWorkspace.id}
              readOnly={!isAdmin}
              onDirtyChange={(dirty) => markSectionDirty("tier-ladder", dirty)}
            />

            {/* Ziele (Goal/MainGoal, REQ-L2-TE-020) — feature + AI-generation toggle */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.goals", "Ziele")}</h3>
              <label className={styles.controlRow}>
                <input
                  type="checkbox"
                  data-testid="goals-enabled-checkbox"
                  checked={!!activeWorkspace.goals_enabled}
                  onChange={(e) => {
                    const val = e.target.checked;
                    setSaveError(null);
                    setSavedOk(false);
                    workspacesApi.update(activeWorkspace.id, { goals_enabled: val })
                      .then(() => reloadWorkspaces(activeWorkspace.id))
                      .then(() => setSavedOk(true))
                      .catch((err) => setSaveError(err?.error?.message ?? String(err)));
                  }}
                />
                {t("settings.goalsEnabled", "Ziele-Feature aktivieren")}
              </label>
              <label className={styles.controlRow}>
                <input
                  type="checkbox"
                  data-testid="goals-ai-enabled-checkbox"
                  checked={!!activeWorkspace.goals_ai_enabled}
                  disabled={!activeWorkspace.goals_enabled}
                  onChange={(e) => {
                    const val = e.target.checked;
                    setSaveError(null);
                    setSavedOk(false);
                    workspacesApi.update(activeWorkspace.id, { goals_ai_enabled: val })
                      .then(() => reloadWorkspaces(activeWorkspace.id))
                      .then(() => setSavedOk(true))
                      .catch((err) => setSaveError(err?.error?.message ?? String(err)));
                  }}
                />
                {t("settings.goalsAiEnabled", "KI-Generierung für Haupt-Ziel aktivieren")}
              </label>
            </section>

            {/* Data Management — link to the CSV import page (REQ-L0-013) */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.dataManagement", "Datenmanagement")}</h3>
              <button
                type="button"
                className="btn-secondary"
                data-testid="settings-csv-import-btn"
                onClick={() => unsavedGuard.guardedNavigate("/import")}
              >
                {t("settings.csvImport", "CSV-Import")}
              </button>
            </section>

            {/* MCP connection info — read-only, everything an MCP client needs
                to address this workspace (endpoints, workspace_id, auth). */}
            <McpConnectionSection
              workspaceId={activeWorkspace.id}
              workspaceName={activeWorkspace.name}
            />

            <WorkspaceBannerSection
              workspaceId={activeWorkspace.id}
              onDirtyChange={(dirty) => markSectionDirty("banner", dirty)}
            />
          </>
        )}

        {/* ---------------- Darstellung (M-03) ----------------
            Interface language and theme: the two settings that change how the
            product looks rather than how it behaves. Split out of "Allgemein",
            where they were interleaved with the rigor preset, terminology
            profile and data-management actions. */}
        {activeTab === "appearance" && (
          <>
            {/* Language */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.language")}</h3>
              {["de", "en"].map((lang) => (
                <label key={lang} className={styles.controlRow}>
                  <input
                    type="radio"
                    name="language"
                    value={lang}
                    checked={(activeWorkspace.language ?? "en") === lang}
                    onChange={() => void handleLanguageChange(lang)}
                    data-testid={`language-option-${lang}`}
                  />
                  {lang === "de" ? "Deutsch" : "English"}
                </label>
              ))}
            </section>

            {/* Theme (Theme Presets): independent palette + mode pickers */}
            <section className={styles.card}>
              <h3 className={styles.heading}>{t("settings.theme")}</h3>
              <div data-testid="theme-palette-picker" className={styles.palettePicker}>
                {palettes.map((p) => (
                  <button
                    key={p.key}
                    type="button"
                    className={`btn-ghost ${styles.paletteOption}`}
                    data-testid={`theme-palette-option-${p.key}`}
                    aria-pressed={p.key === paletteKey}
                    onClick={() => setPreference(p.key, mode)}
                  >
                    {t(`nav.${p.key}Theme`, p.label)}
                  </button>
                ))}
              </div>
              <div data-testid="theme-mode-picker" className={styles.modePicker}>
                <button
                  type="button"
                  className={`btn-secondary ${styles.modeButton}`}
                  data-testid="theme-mode-dark"
                  aria-pressed={mode === "dark"}
                  onClick={() => setPreference(paletteKey, "dark")}
                >
                  {t("nav.darkMode")}
                </button>
                <button
                  type="button"
                  className={`btn-secondary ${styles.modeButton}`}
                  data-testid="theme-mode-light"
                  aria-pressed={mode === "light"}
                  onClick={() => setPreference(paletteKey, "light")}
                >
                  {t("nav.lightMode")}
                </button>
              </div>
            </section>

            {/* Issue #1257: the workspace default for the navigation tree's
                fields. Personal (UserProfileSettings) and tenant-wide
                (SystemSettings) levels are the other two. */}
            <TreeDisplaySection workspaceId={activeWorkspace.id} />

            {/* P5 Task 5.2: which fields the allocation-graph cards show.
                Persisted through the preference API with a localStorage
                fallback (no backend card-field store yet). */}
            <CardFieldsSection
              workspaceId={activeWorkspace.id}
              onDirtyChange={(dirty) => markSectionDirty("card-fields", dirty)}
            />

            {/* Issue #1263: the workspace default for the "new artifact"
                dialog's fields. Tenant-wide (SystemSettings) is the other level;
                the create dialog reads the resolved value. */}
            <CreateFormSection workspaceId={activeWorkspace.id} />

            {/* Plan C / T-C2-5: the workspace default for the generic Q1
                preference values. Personal (/profile) and tenant-wide
                (/system-settings) are the other two levels. */}
            <PreferenceLevelSection
              scope="workspace"
              workspaceId={activeWorkspace.id}
            />
          </>
        )}

        {/* ---------------- Traceability ---------------- */}
        {activeTab === "traceability" && (
          <section className={styles.card}>
            <h3 className={styles.heading}>{t("settings.traceability", "Traceability")}</h3>
            <p className={styles.hint}>
              {t("settings.traceabilityHint", "Konfiguriere, welcher Trace Link Typ standardmäßig beim Herunterbruch (Ableiten) von Requirements verwendet werden soll.")}
            </p>
            <div className={styles.fieldStack}>
              <label className={styles.fieldLabel}>
                {t("settings.decompositionLinkType", "Decomposition Link Typ")}
              </label>
              <select
                value={activeWorkspace.decomposition_link_type || "decomposes"}
                onChange={(e) => {
                  const val = e.target.value;
                  setSaveError(null);
                  setSavedOk(false);
                  workspacesApi.update(activeWorkspace.id, { decomposition_link_type: val })
                    .then(() => reloadWorkspaces(activeWorkspace.id))
                    .then(() => setSavedOk(true))
                    .catch(err => setSaveError(err?.error?.message ?? String(err)));
                }}
                className="field-select"
                data-testid="decomposition-link-type-select"
              >
                {creatableLinkTypes.map((row) => (
                  <option key={row.key} value={row.key}>{labelFor(row.key, triLabelLang, "neutral")}</option>
                ))}
                {!decompositionTypeIsKnown && activeWorkspace.decomposition_link_type && (
                  <option value={activeWorkspace.decomposition_link_type} disabled>
                    {activeWorkspace.decomposition_link_type} (unavailable)
                  </option>
                )}
              </select>
            </div>

            {/* Standard Trace Link Type — REQ-006 */}
            <div className={`${styles.fieldStack} ${styles.fieldStackSpaced}`}>
              <label className={styles.fieldLabel}>
                {t("settings.defaultLinkType", "Standard-Linktyp")}
              </label>
              <select
                value={activeWorkspace.default_link_type || "derives-from"}
                onChange={(e) => {
                  const val = e.target.value;
                  setSaveError(null);
                  setSavedOk(false);
                  workspacesApi.update(activeWorkspace.id, { default_link_type: val })
                    .then(() => reloadWorkspaces(activeWorkspace.id))
                    .then(() => setSavedOk(true))
                    .catch(err => setSaveError(err?.error?.message ?? String(err)));
                }}
                className="field-select"
                data-testid="default-link-type-select"
              >
                {creatableLinkTypes.map((row) => (
                  <option key={row.key} value={row.key}>{labelFor(row.key, triLabelLang, "neutral")}</option>
                ))}
                {!defaultTypeIsKnown && activeWorkspace.default_link_type && (
                  <option value={activeWorkspace.default_link_type} disabled>
                    {activeWorkspace.default_link_type} (unavailable)
                  </option>
                )}
              </select>
            </div>
          </section>
        )}
        {activeTab === "traceability" && (
          <ContextGraphSettingsSection workspaceId={activeWorkspace.id} />
        )}
        {activeTab === "traceability" && (
          <GlossaryReferenceSection
            workspaceId={activeWorkspace.id}
            mode={activeWorkspace.glossary_reference_mode ?? "pinned"}
            onSaved={() => reloadWorkspaces(activeWorkspace.id)}
          />
        )}

        {/* ---------------- LLM & Prompts ---------------- */}
        {activeTab === "llm" && (
          <>
            {/* Issue #2234: LLM provider configuration is tenant-scoped. This
                tab only shows the effective inherited value; editing happens
                in /system-settings (the tenant scope). */}
            <LlmSettingsSection readOnly />
            {/* AI Prompt Templates (REQ-L2-PT-001, issue #119) — workspace
                overrides; the tenant-global defaults live in System Settings. */}
            <AiPromptsSection
              workspaceId={activeWorkspace.id}
              onDirtyChange={(dirty) => markSectionDirty("prompts", dirty)}
            />
            {/* Prompt variable catalog (spec §5): the central place every
                {placeholder} value is managed, across all prompt slots. */}
            <PromptVariablesSection
              workspaceId={activeWorkspace.id}
              onDirtyChange={(dirty) => markSectionDirty("prompt-variables", dirty)}
            />
            {/* M-03: "KI-Gedächtnis" configures what the LLM is allowed to
                remember across sessions, so it belongs with the rest of the
                LLM configuration rather than at the bottom of "Allgemein". */}
            <MemorySettingsSection workspaceId={activeWorkspace.id} />
          </>
        )}

        {/* ---------------- Workflows & Permissions (REQ-185, SCR-202) ---------------- */}
        {activeTab === "workflows-permissions" && (
          <>
            {/* On-default/customized status + reset for workflows and the
                permission matrix (REQ-180/183). */}
            <WorkflowPermissionsSection workspaceId={activeWorkspace.id} />
            {/* Item Permissions (REQ-L1-039) — unchanged, relocated verbatim. */}
            <PermissionsSection workspaceId={activeWorkspace.id} />
          </>
        )}

        {/* ---------------- Attributes (Task 26) ---------------- */}
        {activeTab === "attributes" && <AttributeEditorPage />}
      </div>

      {/* Status (shared across tabs) */}
      {saveError && (
        <div role="alert" className={styles.errorBanner}>
          {saveError}
        </div>
      )}
      {savedOk && (
        <div data-testid="settings-saved-ok" className={styles.savedBanner}>
          {t("settings.saved")}
        </div>
      )}

      {/* UI-22: extended→minimal (or extended→standard, standard→minimal)
          drops rigor-gated behaviour (baselines, mandatory change reason,
          the approval workflow) — confirm before it fires. */}
      {pendingPresetDowngrade && (
        <ConfirmDialog
          title={t("settings.presetDowngradeConfirmTitle", "Downgrade preset?")}
          message={t(
            "settings.presetDowngradeConfirmMessage",
            "Switching to \"{{preset}}\" disables rigor features the current preset provides (e.g. baselines, mandatory change reason, or the approval workflow). This can be reverted later, but any data that depended on the disabled features stays as-is.",
            { preset: pendingPresetDowngrade },
          )}
          confirmLabel={t("settings.presetDowngradeConfirm", "Downgrade")}
          onConfirm={confirmPresetDowngrade}
          onCancel={() => setPendingPresetDowngrade(null)}
          testId="preset-downgrade-confirm"
        />
      )}

      {/* Issue #2234: a tab switch unmounts the panel and discards its staged
          drafts — same mechanic as SystemSettings. */}
      {pendingTab && (
        <ConfirmDialog
          title={t("settings.unsaved.title")}
          message={t("settings.unsaved.message")}
          confirmLabel={t("settings.unsaved.confirm")}
          onConfirm={() => applyTab(pendingTab)}
          onCancel={() => setPendingTab(null)}
          testId="settings-unsaved-tab-confirm"
        />
      )}

      {/* Issue #2234: leaving /settings through an in-app link with staged
          drafts. `beforeunload` covers the tab-close/reload path instead. */}
      {unsavedGuard.pendingNavigation && (
        <ConfirmDialog
          title={t("settings.unsaved.title")}
          message={t("settings.unsaved.leaveMessage")}
          confirmLabel={t("settings.unsaved.leaveConfirm")}
          onConfirm={unsavedGuard.confirmNavigation}
          onCancel={unsavedGuard.cancelNavigation}
          testId="settings-unsaved-leave-confirm"
        />
      )}
    </div>
  );
}
