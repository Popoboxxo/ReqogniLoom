/**
 * ARCH-L1-001 ReactFrontend — architecture list filters (#598 S2).
 *
 * Extracted from `ArchitectureEditors.tsx`: the include-deleted switch, the
 * search box and the status filter are list controls, independent of the
 * create form, the derive flows, the decompose panel and the risk dialog.
 *
 * Issue #2225 — the "Status" filter is the *workflow* axis. It used to filter
 * `lifecycle_status` (the backing Artifact's soft-delete flag, values
 * `active`/`outdated`) and was therefore a second control for the axis
 * `IncludeDeletedToggle` already owns ("Veraltete anzeigen"). It now offers the
 * workspace's configured workflow states (`draft`, `in_review`, `approved`,
 * `released`, `deprecated` for `architecture_default`) and is forwarded to the
 * server as `?status=`. The soft-delete axis stays on its own control.
 *
 * `resetFilters()` clears search and status only — that is what the empty-state
 * action has always done. The include-deleted switch stays on, because turning
 * it off is a data-visibility decision, not a filter reset.
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import { workflowsApi } from "../../api/workflows";
import { useWorkspace } from "../../context/WorkspaceContext";
import { getWorkflowStatusLabel, type WorkflowStatusOption } from "../../utils/workflowStatus";

export interface UseArchitectureListFiltersResult {
  includeDeleted: boolean;
  setIncludeDeleted: (value: boolean) => void;
  listSearch: string;
  setListSearch: (value: string) => void;
  /** Workflow-state filter value forwarded to the list endpoint as `?status=`. */
  statusFilter: string;
  setStatusFilter: (value: string) => void;
  /** Workflow states offered by the "Status" control (issue #2225). */
  statusOptions: WorkflowStatusOption[];
  resetFilters: () => void;
}

export function useArchitectureListFilters(): UseArchitectureListFiltersResult {
  const { t } = useTranslation();
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id;
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [listSearch, setListSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [workflowStates, setWorkflowStates] = useState<string[]>([]);

  // #2225: the option set is the workspace's live workflow definition, not a
  // hardcoded snapshot of `architecture_default` — a workspace may customize
  // its state machine. Same live-lookup pattern as `GoalsTree`; a failed lookup
  // degrades to "no options" (the active selection is still kept below) instead
  // of breaking the toolbar.
  useEffect(() => {
    if (!workspaceId) return;
    let cancelled = false;
    workflowsApi
      .getDefinition("ArchitectureElement", workspaceId)
      .then((definition) => {
        if (cancelled) return;
        setWorkflowStates(definition.states ?? []);
      })
      .catch(() => {
        if (cancelled) return;
        setWorkflowStates([]);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  const statusOptions: WorkflowStatusOption[] = (() => {
    const seen = new Set(workflowStates.map((state) => state.trim()).filter(Boolean));
    // Keep the active value selectable while the definition is in flight (or
    // when it is not part of the current definition anymore).
    if (statusFilter.trim()) seen.add(statusFilter.trim());
    return [...seen].map((value) => ({
      value,
      label: getWorkflowStatusLabel(value, t),
    }));
  })();

  const resetFilters = useCallback((): void => {
    setListSearch("");
    setStatusFilter("");
  }, []);

  return {
    includeDeleted,
    setIncludeDeleted,
    listSearch,
    setListSearch,
    statusFilter,
    setStatusFilter,
    statusOptions,
    resetFilters,
  };
}
