/**
 * ReactionRulesSettings — scope-bound composition for the "Regeln" tabs.
 *
 * Mounted twice with a fixed scope so neither surface can write the other's
 * scope:
 *   - WorkspaceSettings: scope="workspace", workspaceId=<active workspace>
 *   - SystemSettings:    scope="tenant",    workspaceId=null
 *
 * It owns the rule list/selection, loads the visible rules of its scope, and
 * wires the editor, dry-run, jobs (with the post-save "recompute" offer) and
 * the rule protocol together.
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { extractApiErrorMessage } from "../../../api/client";
import { reactionRulesApi, type ReactionRule } from "../../../api/reaction-rules";
import { workspacesApi } from "../../../api/workspaces";
import { useReportDirty } from "../../../hooks/use-report-dirty";
import { ConfirmDialog } from "../../shared/ConfirmDialog";
import { DryRunPanel } from "./DryRunPanel";
import { JobList } from "./JobList";
import { RuleEditor } from "./RuleEditor";
import { RuleList } from "./RuleList";
import { RuleLog } from "./RuleLog";
import styles from "./ReactionRules.module.css";

export interface ReactionRulesSettingsProps {
  scope: "workspace" | "tenant";
  /** Active workspace for scope="workspace" (required there). */
  workspaceId?: string | null;
  /** Workspace used for capability reads in the tenant scope. */
  capabilitiesWorkspaceId?: string | null;
  canEdit?: boolean;
  onDirtyChange?: (dirty: boolean) => void;
}

export function ReactionRulesSettings({
  scope,
  workspaceId = null,
  capabilitiesWorkspaceId = null,
  canEdit = true,
  onDirtyChange,
}: ReactionRulesSettingsProps): JSX.Element {
  const { t } = useTranslation();
  const [rules, setRules] = useState<ReactionRule[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedRuleId, setSelectedRuleId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [showRecomputeOffer, setShowRecomputeOffer] = useState(false);
  const [jobsRefreshKey, setJobsRefreshKey] = useState(0);
  const [logRefreshKey, setLogRefreshKey] = useState(0);
  const [recomputeSignal, setRecomputeSignal] = useState(0);
  const [editorDirty, setEditorDirty] = useState(false);
  const [fallbackWorkspaceId, setFallbackWorkspaceId] = useState<string | null>(null);
  const [pendingSelection, setPendingSelection] = useState<
    { kind: "select"; rule: ReactionRule } | { kind: "new" } | null
  >(null);

  useReportDirty(editorDirty, onDirtyChange);

  useEffect(() => {
    if (scope !== "tenant" || capabilitiesWorkspaceId || fallbackWorkspaceId) return;
    let cancelled = false;
    workspacesApi
      .listAll()
      .then((rows) => {
        if (!cancelled && rows.length > 0) setFallbackWorkspaceId(rows[0].id);
      })
      .catch(() => {
        // Capability suggestions are optional; the editor stays usable.
      });
    return () => {
      cancelled = true;
    };
  }, [capabilitiesWorkspaceId, fallbackWorkspaceId, scope]);

  const effectiveCapabilitiesWorkspaceId =
    scope === "workspace" ? workspaceId : (capabilitiesWorkspaceId ?? fallbackWorkspaceId);
  const effectiveRecomputeWorkspaceId = effectiveCapabilitiesWorkspaceId;
  const filterWorkspaceId = scope === "workspace" ? workspaceId : null;

  const loadRules = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const page = await reactionRulesApi.list({
        workspace_id: scope === "workspace" ? (workspaceId ?? undefined) : undefined,
      });
      const rows = (page.results ?? []).filter((rule) =>
        scope === "workspace" ? rule.workspace_id === workspaceId : rule.workspace_id === null
      );
      setRules(rows);
    } catch (err: unknown) {
      setLoadError(extractApiErrorMessage(err) ?? t("reactionRules.errorGeneric"));
    } finally {
      setIsLoading(false);
    }
  }, [scope, t, workspaceId]);

  useEffect(() => {
    void loadRules();
  }, [loadRules]);

  const selectedRule = selectedRuleId
    ? (rules.find((rule) => rule.id === selectedRuleId) ?? null)
    : null;

  const applySelection = useCallback(
    (next: { kind: "select"; rule: ReactionRule } | { kind: "new" }): void => {
      if (next.kind === "select") {
        setCreating(false);
        setSelectedRuleId(next.rule.id);
      } else {
        setCreating(true);
        setSelectedRuleId(null);
      }
    },
    []
  );

  const requestSelection = useCallback(
    (next: { kind: "select"; rule: ReactionRule } | { kind: "new" }): void => {
      if (editorDirty) {
        // Switching now would silently reset the editor draft; ask first.
        setPendingSelection(next);
        return;
      }
      applySelection(next);
    },
    [applySelection, editorDirty]
  );

  const handleSelect = useCallback(
    (rule: ReactionRule): void => {
      if (!creating && rule.id === selectedRuleId) return;
      requestSelection({ kind: "select", rule });
    },
    [creating, requestSelection, selectedRuleId]
  );

  const handleNew = useCallback((): void => {
    if (creating) return;
    requestSelection({ kind: "new" });
  }, [creating, requestSelection]);

  const handleSaved = useCallback((saved: ReactionRule): void => {
    setRules((current) => {
      const exists = current.some((rule) => rule.id === saved.id);
      return exists
        ? current.map((rule) => (rule.id === saved.id ? saved : rule))
        : [...current, saved];
    });
    setCreating(false);
    setSelectedRuleId(saved.id);
    setShowRecomputeOffer(true);
    setJobsRefreshKey((key) => key + 1);
    setLogRefreshKey((key) => key + 1);
  }, []);

  const handleDeleted = useCallback((ruleId: string): void => {
    setRules((current) => current.filter((rule) => rule.id !== ruleId));
    setSelectedRuleId(null);
    setCreating(false);
    setLogRefreshKey((key) => key + 1);
    setJobsRefreshKey((key) => key + 1);
  }, []);

  const handleOfferRecompute = useCallback((): void => {
    setShowRecomputeOffer(false);
    setRecomputeSignal((signal) => signal + 1);
  }, []);

  // Tenant scope: the jobs/log panels may only show rows of the visible
  // tenant-wide rules. An empty list is a real filter (zero visible rules),
  // never "no filter" — the consumers distinguish `[]` from `null`.
  const visibleRuleIds = scope === "tenant" ? rules.map((rule) => rule.id) : null;
  const editorRule = creating ? null : selectedRule;
  const editorVisible = creating || selectedRule !== null;

  return (
    <div className={styles.stack} data-testid="reaction-rules-settings" data-scope={scope}>
      <p className={styles.hint} data-testid="reaction-rules-scope-hint">
        {t(scope === "workspace" ? "reactionRules.scopeWorkspace" : "reactionRules.scopeTenant")}
      </p>

      <RuleList
        rules={rules}
        selectedId={creating ? null : selectedRuleId}
        onSelect={handleSelect}
        onNew={handleNew}
        onRefresh={() => void loadRules()}
        loading={isLoading}
        error={loadError}
        canEdit={canEdit}
      />

      {editorVisible ? (
        <RuleEditor
          scope={scope}
          workspaceId={workspaceId}
          capabilitiesWorkspaceId={effectiveCapabilitiesWorkspaceId}
          rule={editorRule}
          canEdit={canEdit}
          onSaved={handleSaved}
          onDeleted={handleDeleted}
          onCancelNew={() => setCreating(false)}
          onDirtyChange={setEditorDirty}
        />
      ) : (
        <p className={styles.hint} data-testid="reaction-rule-editor-empty">
          {t("reactionRules.selectOrCreate")}
        </p>
      )}

      <DryRunPanel rule={selectedRule} canRun={canEdit} />

      {showRecomputeOffer ? (
        <div className={`${styles.banner} ${styles.recomputeBanner}`} data-testid="recompute-offer">
          <p className={styles.hint}>{t("reactionRules.jobs.recomputeOfferText")}</p>
          <div className={styles.actions}>
            <button
              type="button"
              className="btn-primary"
              data-testid="recompute-offer-button"
              onClick={handleOfferRecompute}
            >
              {t("reactionRules.jobs.recomputeOfferButton")}
            </button>
          </div>
        </div>
      ) : null}

      <JobList
        filterWorkspaceId={filterWorkspaceId}
        recomputeWorkspaceId={effectiveRecomputeWorkspaceId}
        ruleIds={visibleRuleIds}
        defaultItemType={selectedRule?.item_type ?? "Requirement"}
        canEdit={canEdit}
        refreshKey={jobsRefreshKey}
        recomputeSignal={recomputeSignal}
      />

      <RuleLog
        workspaceId={filterWorkspaceId}
        ruleIds={visibleRuleIds}
        refreshKey={logRefreshKey}
      />

      {pendingSelection ? (
        <ConfirmDialog
          title={t("editor.unsavedChangesTitle")}
          message={t("editor.unsavedChangesMessage")}
          confirmLabel={t("editor.discardChanges")}
          cancelLabel={t("reactionRules.cancel")}
          onConfirm={() => {
            const next = pendingSelection;
            setPendingSelection(null);
            applySelection(next);
          }}
          onCancel={() => setPendingSelection(null)}
          testId="reaction-rule-discard-confirm"
        />
      ) : null}
    </div>
  );
}
