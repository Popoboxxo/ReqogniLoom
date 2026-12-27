/**
 * ARCH-L1-001 ReactFrontend — ApiKeysSection (UserProfileSettings).
 *
 * leaf_id: COMP-RF-006 (UserProfileSettings — Personal Access Token management)
 * req_id:  REQ-L2-RF-027 (User-Profile Dialog für PAT-Verwaltung),
 *          REQ-L3-RF006-001 (Token-Liste und UI-Controls),
 *          REQ-L3-AT001-003 (API key lifecycle: create / list / revoke)
 *
 * Manages the authenticated user's Personal Access Tokens, workspace-independent:
 *   - list (metadata only)
 *   - create (plaintext shown exactly ONCE with copy-me warning)
 *   - revoke (immediate)
 *
 * Issue #2501: the create form also exposes the backend's principal/scope/
 * workspace-fence/tool-group/capture fields, the list shows that metadata, and
 * the capture right is mutable per key (PATCH). The workspace list is loaded
 * best-effort — a failure there must never block key management.
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  apiKeysApi,
  parseApiKeyLimitError,
  type ApiKeyCreateInput,
  type ApiKeyCreateResult,
  type ApiKeyLimit,
  type ApiKeyMetadata,
  type ApiKeyPrincipalType,
  type ApiKeyScope,
} from "../../api/api-keys";
import { workspacesApi } from "../../api/workspaces";
import type { Workspace } from "../../types";
import { getMfaStatus } from "../../api/mfa";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import styles from "./ApiKeysSection.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

function formatDate(iso: string | null): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

export function ApiKeysSection(): JSX.Element {
  const { t } = useTranslation();
  const [keys, setKeys] = useState<ApiKeyMetadata[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [newKeyName, setNewKeyName] = useState("");
  const [expiresAt, setExpiresAt] = useState("");
  const [expiryRequired, setExpiryRequired] = useState(false);
  const [isCreating, setIsCreating] = useState(false);
  const [createdKey, setCreatedKey] = useState<ApiKeyCreateResult | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  // UI-20: unified on the shared ConfirmDialog instead of window.confirm.
  const [pendingRevokeId, setPendingRevokeId] = useState<string | null>(null);
  // -- #2501: issuance metadata -------------------------------------------
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [principalType, setPrincipalType] = useState<ApiKeyPrincipalType>("user");
  const [scope, setScope] = useState<ApiKeyScope | "">("");
  const [agentLabel, setAgentLabel] = useState("");
  const [toolGroups, setToolGroups] = useState("");
  const [workspaceIds, setWorkspaceIds] = useState<string[]>([]);
  // #2502-follow-up: a scope choice instead of "tick workspaces or nothing".
  // Global is the default and sends an empty fence; the checkbox list only
  // appears for an explicit selection.
  const [workspaceScope, setWorkspaceScope] = useState<"global" | "selected">("global");
  const [workspaceFilter, setWorkspaceFilter] = useState("");
  const [captureEnabled, setCaptureEnabled] = useState(false);
  const [agentRequirementsError, setAgentRequirementsError] = useState(false);
  const [togglingId, setTogglingId] = useState<string | null>(null);
  // Active-key cap hit on the last create (backend #2463 names the blocking
  // keys) — shown next to the generic error so the caller knows WHICH keys to
  // revoke instead of guessing from a list that puts revoked rows first.
  const [limitInfo, setLimitInfo] = useState<ApiKeyLimit | null>(null);
  // "Only active keys" filter: the cap counts active keys only, so this is the
  // view that answers "why am I at the limit when I only see a few keys?".
  const [showActiveOnly, setShowActiveOnly] = useState(false);
  // Purge of the dead rows: revoking is soft/audited, so revoked keys pile up
  // forever and could not be removed from the UI at all.
  const [isPurging, setIsPurging] = useState(false);
  const [pendingPurge, setPendingPurge] = useState(false);

  const load = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    setError(null);
    setLimitInfo(null);
    try {
      const list = await apiKeysApi.list();
      setKeys(list);
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Plan E / WP E3.6 + E3.8 (#1308): under `MFA_STAFF_ENFORCEMENT=required` a
  // new staff API key must carry a future expiry (the key would otherwise
  // outlive the second factor guarding its creation). The policy is read from
  // the caller's own MFA status rather than guessed client-side.
  useEffect(() => {
    let cancelled = false;
    void getMfaStatus()
      .then((status) => {
        if (cancelled) return;
        setExpiryRequired(status.enforcement === "required" && status.required);
      })
      .catch(() => {
        // Status unavailable: keep the field optional instead of blocking key
        // creation on a best-effort policy hint. The server still enforces.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // #2501: the workspace checkbox list and the workspace names in the key list
  // are best-effort. A failed listAll() leaves the fence unselectable but every
  // other key operation (create/list/revoke/capture) keeps working.
  useEffect(() => {
    let cancelled = false;
    void workspacesApi.listAll().then(
      (list) => {
        if (!cancelled) setWorkspaces(list);
      },
      () => {
        // Deliberately silent: the section has no workspace-dependent gate.
      }
    );
    return () => {
      cancelled = true;
    };
  }, []);

  // #1732: an empty label (or the expiry the policy requires) is explained on
  // click at the field instead of being hidden behind a disabled button.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
    fieldProps,
    errorId,
  } = useRequiredValidation();

  const toggleWorkspace = (id: string): void => {
    setWorkspaceIds((prev) =>
      prev.includes(id) ? prev.filter((workspaceId) => workspaceId !== id) : [...prev, id]
    );
  };

  const handleCreate = useCallback(async (): Promise<void> => {
    // validate() rejects a blank value before it consults isValid, so an empty
    // OPTIONAL expiry must not be listed as a field at all — otherwise it
    // aborts creation with a misleading "requires an expiry date" alert and
    // the agent-key check below never runs. The server still validates a
    // provided value.
    const fields = [
      { name: "newKeyName", value: newKeyName, inputId: "api-key-name-input" },
      ...(expiryRequired
        ? [
            {
              name: "expiresAt",
              value: expiresAt,
              inputId: "api-key-expires-input",
              message: t("apiKeys.expiresRequired"),
            },
          ]
        : []),
    ];
    const invalid = validate(fields);
    if (invalid.length > 0) {
      focusFirstInvalid(fields, invalid);
      return;
    }

    // #2501: an agent key is fenced to at least one workspace and needs both a
    // scope and a strictly future expiry. Explain the requirement at the form
    // instead of firing a request the server would reject.
    const isAgent = principalType === "agent";
    const expiryTime = expiresAt ? new Date(expiresAt).getTime() : Number.NaN;
    const hasFutureExpiry = Number.isFinite(expiryTime) && expiryTime > Date.now();
    if (isAgent && (!scope || !hasFutureExpiry)) {
      setAgentRequirementsError(true);
      return;
    }
    setAgentRequirementsError(false);

    setIsCreating(true);
    setError(null);
    setLimitInfo(null);
    try {
      const input: ApiKeyCreateInput = {
        name: newKeyName.trim(),
        expiresAt: expiresAt ? new Date(expiresAt).toISOString() : null,
        principalType: isAgent ? "agent" : undefined,
        scope: scope || null,
        workspaceIds: workspaceScope === "selected" ? workspaceIds : [],
        toolGroups: toolGroups
          .split(",")
          .map((group) => group.trim())
          .filter(Boolean),
        agentLabel: agentLabel.trim() || undefined,
        captureEnabled,
      };
      const result = await apiKeysApi.create(input);
      setCreatedKey(result);
      setNewKeyName("");
      setExpiresAt("");
      setPrincipalType("user");
      setScope("");
      setAgentLabel("");
      setToolGroups("");
      setWorkspaceIds([]);
      setWorkspaceScope("global");
      setWorkspaceFilter("");
      setCaptureEnabled(false);
      await load();
    } catch (err) {
      setLimitInfo(parseApiKeyLimitError(err));
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsCreating(false);
    }
  }, [
    newKeyName,
    expiresAt,
    expiryRequired,
    principalType,
    workspaceIds,
    workspaceScope,
    scope,
    toolGroups,
    agentLabel,
    captureEnabled,
    load,
    t,
    validate,
    focusFirstInvalid,
  ]);

  const handleRevoke = useCallback(
    async (id: string): Promise<void> => {
      setRevokingId(id);
      setError(null);
      try {
        await apiKeysApi.revoke(id);
        if (createdKey?.id === id) setCreatedKey(null);
        await load();
      } catch (err) {
        setError(toUserErrorMessage(err, t));
      } finally {
        setRevokingId(null);
      }
    },
    [createdKey, load]
  );

  const confirmRevoke = useCallback((): void => {
    if (!pendingRevokeId) return;
    const id = pendingRevokeId;
    setPendingRevokeId(null);
    void handleRevoke(id);
  }, [pendingRevokeId, handleRevoke]);

  /** Delete the caller's revoked keys (backend purge; active keys survive). */
  const handlePurgeRevoked = useCallback(async (): Promise<void> => {
    setIsPurging(true);
    setError(null);
    setLimitInfo(null);
    try {
      await apiKeysApi.purgeRevoked();
      await load();
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsPurging(false);
    }
  }, [load, t]);

  const confirmPurge = useCallback((): void => {
    setPendingPurge(false);
    void handlePurgeRevoked();
  }, [handlePurgeRevoked]);

  /** #2501: capture_enabled is the only post-issuance mutable property. */
  const handleToggleCapture = useCallback(
    async (key: ApiKeyMetadata): Promise<void> => {
      setTogglingId(key.id);
      setError(null);
      try {
        await apiKeysApi.updateCapture(key.id, !key.capture_enabled);
        await load();
      } catch (err) {
        setError(toUserErrorMessage(err, t));
      } finally {
        setTogglingId(null);
      }
    },
    [load, t]
  );

  // Bound the rendered list: a tenant can have hundreds of workspaces, and a
  // checkbox wall is exactly what this change removes.
  const WORKSPACE_OPTION_LIMIT = 50;
  const filteredWorkspaces = workspaces.filter((workspace) =>
    workspace.name.toLowerCase().includes(workspaceFilter.trim().toLowerCase())
  );
  const visibleWorkspaces = filteredWorkspaces.slice(0, WORKSPACE_OPTION_LIMIT);

  /** Workspace name for a fence id; falls back to the id when the list failed. */
  const workspaceName = (id: string): string =>
    workspaces.find((workspace) => workspace.id === id)?.name ?? id;

  // The backend cap counts non-revoked, non-expired keys only, and the list
  // arrives oldest-first — so the keys that actually hold the slots are at the
  // bottom, behind every revoked row. Count them, put them first, and let the
  // caller narrow to them (#limit: "I only see three keys but I am at 10").
  const isActiveKey = (key: ApiKeyMetadata): boolean => !key.revoked && !key.expired;
  const activeKeyCount = keys.filter(isActiveKey).length;
  const revokedKeyCount = keys.filter((key) => key.revoked).length;
  const sortedKeys = [...keys].sort((a, b) => {
    const activeRank = Number(isActiveKey(b)) - Number(isActiveKey(a));
    if (activeRank !== 0) return activeRank;
    return (b.created_at ?? "").localeCompare(a.created_at ?? "");
  });
  const visibleKeys = showActiveOnly ? sortedKeys.filter(isActiveKey) : sortedKeys;

  return (
    <section className={styles.section} data-testid="api-keys-section">
      <h2 className={styles.title}>{t("apiKeys.title", "Persönliche API-Tokens")}</h2>
      <p className={styles.hint}>
        {t(
          "apiKeys.hint",
          "API keys authenticate MCP and REST clients (X-API-Key header). The key value is shown exactly once after creation."
        )}
      </p>

      {/* Create form card */}
      <div className={styles.card}>
        <h3 className={styles.subheading}>{t("apiKeys.createNew")}</h3>
        <div className={styles.createRow}>
          <input
            id="api-key-name-input"
            data-testid="api-key-name-input"
            type="text"
            value={newKeyName}
            onChange={(e) => {
              setNewKeyName(e.target.value);
              clearError("newKeyName");
            }}
            placeholder={t("apiKeys.namePlaceholder", "Key label (e.g. ci-pipeline)")}
            disabled={isCreating}
            className={styles.nameInput}
            {...fieldProps("newKeyName")}
          />
          <input
            id="api-key-expires-input"
            data-testid="api-key-expires-input"
            type="datetime-local"
            value={expiresAt}
            onChange={(e) => {
              setExpiresAt(e.target.value);
              clearError("expiresAt");
            }}
            aria-label={t("apiKeys.expiresLabel")}
            required={expiryRequired}
            disabled={isCreating}
            className={styles.expiresInput}
            {...fieldProps("expiresAt")}
          />
          <button
            type="button"
            data-testid="api-key-create-btn"
            onClick={() => void handleCreate()}
            disabled={isCreating}
            className={`btn-primary ${styles.primaryButton} ${
              isCreating ? styles.primaryButtonDisabled : styles.primaryButtonEnabled
            }`}
          >
            {isCreating ? "…" : `+ ${t("actions.new")} ${t("apiKeys.newKeyLabel")}`}
          </button>
        </div>

        {/* #2501: issuance metadata. Empty values are omitted from the payload. */}
        <div className={styles.formGrid}>
          <label className={styles.field}>
            <span className={styles.fieldLabel}>{t("apiKeys.scopeLabel")}</span>
            <select
              data-testid="api-key-scope-select"
              value={scope}
              onChange={(e) => setScope(e.target.value as ApiKeyScope | "")}
              disabled={isCreating}
              className={styles.selectInput}
            >
              <option value="">{t("apiKeys.scopeDefaultOption")}</option>
              <option value="read_only">read_only</option>
              <option value="author">author</option>
              <option value="admin">admin</option>
            </select>
          </label>

          <label className={styles.field}>
            <span className={styles.fieldLabel}>{t("apiKeys.principalLabel")}</span>
            <select
              data-testid="api-key-principal-select"
              value={principalType}
              onChange={(e) => setPrincipalType(e.target.value as ApiKeyPrincipalType)}
              disabled={isCreating}
              className={styles.selectInput}
            >
              <option value="user">{t("apiKeys.principalUser")}</option>
              <option value="agent">{t("apiKeys.principalAgent")}</option>
            </select>
          </label>

          <label className={styles.field}>
            <span className={styles.fieldLabel}>{t("apiKeys.agentLabelLabel")}</span>
            <input
              data-testid="api-key-agent-label-input"
              type="text"
              value={agentLabel}
              onChange={(e) => setAgentLabel(e.target.value)}
              disabled={isCreating}
              className={styles.nameInput}
            />
          </label>

          <label className={styles.field}>
            <span className={styles.fieldLabel}>{t("apiKeys.toolGroupsLabel")}</span>
            <input
              data-testid="api-key-tool-groups-input"
              type="text"
              value={toolGroups}
              onChange={(e) => setToolGroups(e.target.value)}
              placeholder={t("apiKeys.toolGroupsPlaceholder")}
              disabled={isCreating}
              className={styles.nameInput}
            />
          </label>
        </div>

        <div className={styles.workspaceBlock}>
          <span className={styles.fieldLabel}>{t("apiKeys.workspacesLabel")}</span>
          <label className={styles.workspaceOption}>
            <input
              type="radio"
              name="api-key-workspace-scope"
              data-testid="api-key-scope-global"
              checked={workspaceScope === "global"}
              onChange={() => setWorkspaceScope("global")}
              disabled={isCreating}
            />
            {t("apiKeys.workspaceScopeGlobal")}
          </label>
          <label className={styles.workspaceOption}>
            <input
              type="radio"
              name="api-key-workspace-scope"
              data-testid="api-key-scope-selected"
              checked={workspaceScope === "selected"}
              onChange={() => setWorkspaceScope("selected")}
              disabled={isCreating}
            />
            {t("apiKeys.workspaceScopeSelected")}
          </label>
          {workspaceScope === "selected" ? (
            <div data-testid="api-key-workspace-list" className={styles.workspaceList}>
              <input
                type="search"
                className={styles.nameInput}
                data-testid="api-key-workspace-filter"
                placeholder={t("apiKeys.workspaceFilterPlaceholder")}
                value={workspaceFilter}
                onChange={(event) => setWorkspaceFilter(event.target.value)}
                disabled={isCreating}
                aria-label={t("apiKeys.workspaceFilterPlaceholder")}
              />
              {visibleWorkspaces.map((workspace) => (
                <label key={workspace.id} className={styles.workspaceOption}>
                  <input
                    type="checkbox"
                    data-testid={`api-key-workspace-${workspace.id}`}
                    checked={workspaceIds.includes(workspace.id)}
                    onChange={() => toggleWorkspace(workspace.id)}
                    disabled={isCreating}
                  />
                  {workspace.name}
                </label>
              ))}
              {filteredWorkspaces.length > visibleWorkspaces.length ? (
                <span className={styles.workspaceHint}>
                  {t("apiKeys.workspaceMoreHint", {
                    count: filteredWorkspaces.length - visibleWorkspaces.length,
                  })}
                </span>
              ) : null}
              <span className={styles.workspaceHint}>
                {t("apiKeys.workspaceSelectedCount", { count: workspaceIds.length })}
              </span>
            </div>
          ) : (
            <span className={styles.workspaceHint}>{t("apiKeys.workspaceHint")}</span>
          )}
        </div>

        <label className={styles.checkboxRow}>
          <input
            type="checkbox"
            data-testid="api-key-capture-checkbox"
            checked={captureEnabled}
            onChange={(e) => setCaptureEnabled(e.target.checked)}
            disabled={isCreating}
          />
          {t("apiKeys.captureLabel")}
        </label>

        {agentRequirementsError && (
          <p role="alert" data-testid="api-key-agent-requirements" className={styles.errorText}>
            {t(
              "apiKeys.agentRequirements",
              "Agent-Keys benötigen einen Scope und ein zukünftiges Ablaufdatum."
            )}
          </p>
        )}
        {requiredErrors.newKeyName ? (
          <p
            id={errorId("newKeyName")}
            role="alert"
            data-testid="api-key-name-error"
            className={styles.errorText}
          >
            {requiredErrors.newKeyName}
          </p>
        ) : null}
        {requiredErrors.expiresAt ? (
          <p
            id={errorId("expiresAt")}
            role="alert"
            data-testid="api-key-expires-error"
            className={styles.errorText}
          >
            {requiredErrors.expiresAt}
          </p>
        ) : null}
      </div>

      {/* One-time plaintext display */}
      {createdKey && (
        <div data-testid="api-key-plaintext-box" role="alert" className={styles.plaintextBox}>
          <p className={styles.plaintextWarning}>
            {t("apiKeys.plaintextWarning", "Save this key now — it will not be shown again.")}
          </p>
          <div className={styles.plaintextRow}>
            <code data-testid="api-key-plaintext" className={styles.plaintextCode}>
              {createdKey.plaintext}
            </code>
            <button
              type="button"
              data-testid="api-key-copy-btn"
              onClick={() => {
                void navigator.clipboard?.writeText(createdKey.plaintext);
              }}
              className={`btn-secondary ${styles.copyButton}`}
            >
              {t("actions.copy", "Copy")}
            </button>
            <button
              type="button"
              data-testid="api-key-dismiss"
              onClick={() => setCreatedKey(null)}
              className={`btn-ghost ${styles.dismissButton}`}
            >
              {t("actions.dismiss", "Dismiss")}
            </button>
          </div>
        </div>
      )}

      {error && (
        <p role="alert" data-testid="api-keys-error" className={styles.errorText}>
          {error}
        </p>
      )}

      {limitInfo && (
        <div role="alert" data-testid="api-key-limit-box" className={styles.limitBox}>
          <p className={styles.limitText}>
            {t(
              "apiKeys.limitReached",
              "Limit aktiver Schlüssel erreicht ({{limit}}). Widerrufe einen dieser Schlüssel und versuche es erneut:",
              { limit: limitInfo.limit }
            )}
          </p>
          <ul data-testid="api-key-limit-keys" className={styles.limitList}>
            {limitInfo.activeKeys.map((occupant, index) => (
              <li key={occupant.id ?? `${occupant.name ?? "key"}-${index}`}>
                {occupant.name || occupant.id || "—"}
                {occupant.created_at ? ` · ${formatDate(occupant.created_at)}` : ""}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Active-key overview: the cap counts active keys only. */}
      {!isLoading && keys.length > 0 && (
        <div className={styles.summaryRow}>
          <p data-testid="api-keys-summary" className={styles.summaryText}>
            {t("apiKeys.summary", "{{active}} aktiv · {{revoked}} widerrufen", {
              active: activeKeyCount,
              revoked: revokedKeyCount,
            })}
          </p>
          <label className={`${styles.checkboxRow} ${styles.summaryFilter}`}>
            <input
              type="checkbox"
              data-testid="api-keys-active-only"
              checked={showActiveOnly}
              onChange={(event) => setShowActiveOnly(event.target.checked)}
            />
            {t("apiKeys.activeOnly", "Nur aktive anzeigen")}
          </label>
          {revokedKeyCount > 0 && (
            <button
              type="button"
              data-testid="api-keys-purge-btn"
              className={`btn-secondary ${styles.purgeButton}`}
              onClick={() => setPendingPurge(true)}
              disabled={isPurging}
            >
              {isPurging
                ? "…"
                : t("apiKeys.purgeRevoked", "Widerrufene entfernen ({{count}})", {
                    count: revokedKeyCount,
                  })}
            </button>
          )}
        </div>
      )}

      {/* Key list */}
      {isLoading ? (
        <div className={styles.card}>
          <p role="status" className={styles.loadingText}>
            {t("loading", "Loading...")}
          </p>
        </div>
      ) : keys.length === 0 ? (
        <div className={styles.card}>
          <p data-testid="api-keys-empty" className={styles.emptyText}>
            {t(
              "apiKeys.empty",
              "Noch keine API-Tokens vorhanden. Erstelle einen neuen Token oben, um Clients zu authentifizieren."
            )}
          </p>
        </div>
      ) : visibleKeys.length === 0 ? (
        <div className={styles.card}>
          <p data-testid="api-keys-filter-empty" className={styles.emptyText}>
            {t("apiKeys.noActive", "Keine aktiven Schlüssel.")}
          </p>
        </div>
      ) : (
        <div data-testid="api-keys-list" className={styles.keyList}>
          {visibleKeys.map((key) => (
            <div key={key.id} data-testid={`api-key-row-${key.id}`} className={styles.keyRow}>
              <div className={styles.keyHeader}>
                <div>
                  <p className={styles.keyName}>{key.name}</p>
                  <div className={styles.keyMeta}>
                    <span>
                      {t("apiKeys.created", "Created")}: {formatDate(key.created_at)}
                    </span>
                    <span>
                      {t("apiKeys.lastUsed", "Last used")}: {formatDate(key.last_used_at)}
                    </span>
                  </div>
                </div>
                <span
                  className={`${styles.statusBadge} ${
                    key.revoked ? styles.statusBadgeRevoked : styles.statusBadgeActive
                  }`}
                >
                  {key.revoked ? t("apiKeys.revoked", "revoked") : t("apiKeys.active", "active")}
                </span>
              </div>
              {/* #2501: issuance metadata, then the mutable capture right. */}
              <div className={styles.keyMeta}>
                <span data-testid={`api-key-scope-${key.id}`}>
                  {t("apiKeys.scope")}: {key.scope ?? t("apiKeys.scopeDefaultOption")}
                </span>
                <span data-testid={`api-key-principal-${key.id}`}>
                  {key.principal_type === "agent"
                    ? `${t("apiKeys.principalAgent")}${
                        key.agent_label ? ` (${key.agent_label})` : ""
                      }`
                    : t("apiKeys.principalUser")}
                </span>
                <span data-testid={`api-key-workspaces-${key.id}`}>
                  {key.workspace_ids && key.workspace_ids.length > 0
                    ? key.workspace_ids.map(workspaceName).join(", ")
                    : t("apiKeys.workspaceGlobal")}
                </span>
                <span data-testid={`api-key-expires-${key.id}`}>
                  {key.expires_at ? formatDate(key.expires_at) : t("apiKeys.expiresNever")}
                </span>
                {key.expired && (
                  <span data-testid={`api-key-expired-${key.id}`} className={styles.expiredBadge}>
                    {t("apiKeys.expired")}
                  </span>
                )}
              </div>
              {!key.revoked && (
                <div className={styles.revokeRow}>
                  <label className={styles.captureToggle}>
                    <input
                      type="checkbox"
                      data-testid={`api-key-capture-toggle-${key.id}`}
                      checked={Boolean(key.capture_enabled)}
                      onChange={() => void handleToggleCapture(key)}
                      disabled={togglingId === key.id}
                    />
                    {t("apiKeys.captureLabel")}
                  </label>
                  <button
                    type="button"
                    data-testid={`api-key-revoke-${key.id}`}
                    onClick={() => setPendingRevokeId(key.id)}
                    disabled={revokingId === key.id}
                    className={`btn-danger ${styles.dangerButton} ${
                      revokingId === key.id
                        ? styles.dangerButtonDisabled
                        : styles.dangerButtonEnabled
                    }`}
                  >
                    {revokingId === key.id ? "…" : t("apiKeys.revoke", "Revoke")}
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {pendingRevokeId && (
        <ConfirmDialog
          title={t("apiKeys.revoke", "Revoke")}
          message={t(
            "apiKeys.revokeConfirm",
            "Revoke this API key? Clients using it will lose access immediately."
          )}
          confirmLabel={t("apiKeys.revoke", "Revoke")}
          onConfirm={confirmRevoke}
          onCancel={() => setPendingRevokeId(null)}
          testId="api-key-revoke-confirm"
        />
      )}

      {pendingPurge && (
        <ConfirmDialog
          title={t("apiKeys.purgeTitle", "Widerrufene entfernen")}
          message={t(
            "apiKeys.purgeConfirm",
            "Alle widerrufenen Schlüssel endgültig löschen? Die Einträge verschwinden aus der Liste; aktive Schlüssel bleiben unberührt."
          )}
          confirmLabel={t("apiKeys.purgeTitle", "Widerrufene entfernen")}
          onConfirm={confirmPurge}
          onCancel={() => setPendingPurge(false)}
          testId="api-key-purge-confirm"
        />
      )}
    </section>
  );
}
