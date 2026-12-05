/**
 * ARCH-L1-001 ReactFrontend — LLM settings admin section (REQ-L2-LLM-001).
 *
 * Renders the tenant-scoped LLM provider configuration form:
 *   - provider dropdown (see LLM_PROVIDERS)
 *   - base_url input (Ollama only)
 *   - api_key password input (write-only; placeholder reflects api_key_is_set)
 *   - model_name text input
 *   - Save button
 *
 * The api_key is never returned by the backend; an empty submission keeps the
 * stored key unchanged.
 *
 * Forward compatibility (issue #274): the backend enum may know provider
 * values that this frontend build does not. A `<select>` cannot render a
 * value that has no matching `<option>` — the browser silently falls back to
 * the FIRST option ("anthropic"), so a Save without any user edit used to
 * overwrite a working configuration with a different provider. Two guards
 * prevent that now:
 *   1. an unrecognized server value is rendered as its own (selected) option
 *      plus an explicit hint, so the UI never shows a wrong provider;
 *   2. `provider` is only part of the PATCH payload when the selected value
 *      is one this build actually knows — an untouched form can therefore
 *      never downgrade an unknown-but-working provider.
 */

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  llmSettingsApi,
  LLM_PROVIDERS,
  type LlmProvider,
  type LlmSettingsUpdate,
} from "../../api/llm-settings";
import styles from "./LlmSettingsSection.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import { useReportDirty } from "../../hooks/use-report-dirty";

/**
 * Type guard: does this build know `value` as a selectable provider?
 *
 * Deliberately kept local (rather than exported from `api/llm-settings`)
 * because the test suite auto-mocks that module and re-supplies only the
 * `LLM_PROVIDERS` constant.
 */
function isKnownProvider(value: string): value is LlmProvider {
  return (LLM_PROVIDERS as readonly string[]).includes(value);
}

export interface LlmSettingsSectionProps {
  /**
   * Issue #2234: render the effective tenant configuration read-only.
   *
   * The LLM settings row is tenant-scoped (`LlmSettings(TenantScopedModel)`),
   * so the workspace view must never offer the editor — it shows the inherited
   * value with a pointer to System Settings instead.
   */
  readOnly?: boolean;
  /** Staged-edit signal for the host page's unsaved-changes guard. */
  onDirtyChange?: (dirty: boolean) => void;
}

/** Values as loaded from the server, used as the dirty baseline. */
interface LlmFormSnapshot {
  provider: string;
  baseUrl: string;
  modelName: string;
}

export function LlmSettingsSection({
  readOnly = false,
  onDirtyChange,
}: LlmSettingsSectionProps): JSX.Element {
  const { t } = useTranslation();
  // Typed as `string`, not `LlmProvider`: the server may legitimately return
  // an enum value this build predates (see the module docstring).
  const [provider, setProvider] = useState<string>("mock");
  const [baseUrl, setBaseUrl] = useState("");
  const [modelName, setModelName] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [apiKeyIsSet, setApiKeyIsSet] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedOk, setSavedOk] = useState(false);
  const [baseline, setBaseline] = useState<LlmFormSnapshot>({
    provider: "mock",
    baseUrl: "",
    modelName: "",
  });

  useEffect(() => {
    let active = true;
    llmSettingsApi
      .get()
      .then((s) => {
        if (!active) return;
        setProvider(s.provider);
        setBaseUrl(s.base_url);
        setModelName(s.model_name);
        setApiKeyIsSet(s.api_key_is_set);
        setBaseline({
          provider: s.provider,
          baseUrl: s.base_url,
          modelName: s.model_name,
        });
      })
      .catch((err) => {
        if (active) setError(toUserErrorMessage(err, t));
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const isDirty =
    !isLoading &&
    (provider !== baseline.provider ||
      baseUrl !== baseline.baseUrl ||
      modelName !== baseline.modelName ||
      apiKey !== "");
  useReportDirty(readOnly ? false : isDirty, onDirtyChange);

  const handleSave = async (): Promise<void> => {
    setIsSaving(true);
    setError(null);
    setSavedOk(false);
    try {
      const payload: LlmSettingsUpdate = {
        base_url: baseUrl,
        model_name: modelName,
      };
      // Only send provider when this build recognises the selected value.
      // An unrecognised value can only originate from the server, and echoing
      // a *different* one back would silently destroy a working config (#274).
      if (isKnownProvider(provider)) payload.provider = provider;
      // Only send api_key when the user typed a new one (write-only field).
      if (apiKey) payload.api_key = apiKey;
      const updated = await llmSettingsApi.update(payload);
      setApiKeyIsSet(updated.api_key_is_set);
      setApiKey("");
      setBaseline({ provider, baseUrl, modelName });
      setSavedOk(true);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsSaving(false);
    }
  };

  if (isLoading) {
    return (
      <section className={styles.section} data-testid="llm-settings-section">
        <h3 className={styles.heading}>{t("settings.llm.title", "LLM Provider")}</h3>
        <p>{t("loading", "Loading...")}</p>
      </section>
    );
  }

  // Issue #2234: the workspace view must not offer the editor — this row is
  // tenant-scoped. Show the effective (inherited) value and point at the page
  // that owns the scope instead.
  if (readOnly) {
    return (
      <section
        className={styles.section}
        data-testid="llm-settings-section"
        data-scope="tenant-inherited"
      >
        <h3 className={styles.heading}>
          {t("settings.llm.inheritedTitle")}
        </h3>
        <p className={styles.inheritedHint} data-testid="llm-settings-inherited-hint">
          {t("settings.llm.inheritedHint")}
        </p>
        {error && (
          <p
            role="alert"
            data-testid="llm-settings-error"
            className={styles.errorText}
          >
            {error}
          </p>
        )}
        {/* Only show the inherited values once they were actually read — the
            component defaults must never masquerade as the tenant config. */}
        {!error && (
          <dl className={styles.summaryList} data-testid="llm-settings-inherited">
            <div className={styles.summaryRow}>
              <dt className={styles.summaryTerm}>{t("settings.llm.provider")}</dt>
              <dd className={styles.summaryValue} data-testid="llm-settings-inherited-provider">
                {provider}
              </dd>
            </div>
            {baseUrl && (
              <div className={styles.summaryRow}>
                <dt className={styles.summaryTerm}>{t("settings.llm.baseUrl")}</dt>
                <dd className={styles.summaryValue}>{baseUrl}</dd>
              </div>
            )}
            <div className={styles.summaryRow}>
              <dt className={styles.summaryTerm}>{t("settings.llm.modelName")}</dt>
              <dd className={styles.summaryValue}>
                {modelName || t("settings.llm.modelNameNotSet")}
              </dd>
            </div>
            <div className={styles.summaryRow}>
              <dt className={styles.summaryTerm}>{t("settings.llm.apiKey")}</dt>
              <dd className={styles.summaryValue}>
                {apiKeyIsSet
                  ? t("settings.llm.apiKeySet")
                  : t("settings.llm.apiKeyNotSet")}
              </dd>
            </div>
          </dl>
        )}
      </section>
    );
  }

  return (
    <section className={styles.section} data-testid="llm-settings-section">
      <h3 className={styles.heading}>{t("settings.llm.title", "LLM Provider")}</h3>
      <p className={styles.description}>
        {t(
          "settings.llm.description",
          "Configure the LLM provider used for AI-assisted derivation. Credentials are stored per tenant and never returned by the API."
        )}
      </p>

      <label className={styles.fieldLabel} htmlFor="llm-provider">
        {t("settings.llm.provider")}
      </label>
      <select
        id="llm-provider"
        data-testid="llm-provider-select"
        value={provider}
        onChange={(e) => setProvider(e.target.value)}
        className={styles.input}
      >
        {/*
          Render the server value itself when it is unknown to this build, so
          the browser cannot fall back to the first option and display a
          provider that is not actually configured (#274).
        */}
        {!isKnownProvider(provider) && (
          <option value={provider}>
            {t(
              "settings.llm.providerUnsupportedOption",
              "{{provider}} (not supported by this UI version)",
              { provider }
            )}
          </option>
        )}
        {LLM_PROVIDERS.map((p) => (
          <option key={p} value={p}>
            {p}
          </option>
        ))}
      </select>
      {!isKnownProvider(provider) && (
        <p
          data-testid="llm-provider-unsupported-hint"
          className={styles.unsupportedHint}
        >
          {t(
            "settings.llm.providerUnsupportedHint",
            "Provider \"{{provider}}\" is not supported by this UI version. It stays unchanged on save unless you pick a different provider.",
            { provider }
          )}
        </p>
      )}

      {(provider === "ollama" ||
        provider === "opencode_go" ||
        provider === "anthropic" ||
        provider === "openai") && (
        <>
          <label className={styles.fieldLabel} htmlFor="llm-base-url">
            {t("settings.llm.baseUrl")}
          </label>
          <input
            id="llm-base-url"
            data-testid="llm-base-url-input"
            type="url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="http://localhost:11434"
            className={styles.input}
          />
        </>
      )}

      <label className={styles.fieldLabel} htmlFor="llm-api-key">
        {t("settings.llm.apiKey")}
      </label>
      <input
        id="llm-api-key"
        data-testid="llm-api-key-input"
        type="password"
        value={apiKey}
        onChange={(e) => setApiKey(e.target.value)}
        placeholder={
          apiKeyIsSet
            ? "••••••••"
            : t("settings.llm.apiKeyNotSet", "Not set")
        }
        className={styles.input}
      />

      <label className={styles.fieldLabel} htmlFor="llm-model-name">
        {t("settings.llm.modelName")}
      </label>
      <input
        id="llm-model-name"
        data-testid="llm-model-name-input"
        type="text"
        value={modelName}
        onChange={(e) => setModelName(e.target.value)}
        placeholder="claude-3-opus-20240229"
        className={styles.input}
      />

      {error && (
        <p
          role="alert"
          data-testid="llm-settings-error"
          className={styles.errorText}
        >
          {error}
        </p>
      )}
      {savedOk && (
        <p
          data-testid="llm-settings-saved"
          className={styles.savedText}
        >
          {t("settings.saved", "Saved")}
        </p>
      )}

      <button
        type="button"
        data-testid="llm-settings-save"
        onClick={handleSave}
        disabled={isSaving}
        className="btn-primary"
      >
        {isSaving ? t("actions.saving") : t("actions.save")}
      </button>
    </section>
  );
}
