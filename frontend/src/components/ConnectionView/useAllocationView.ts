/**
 * ARCH-L1-001 ReactFrontend — connection-view state (P3 Tasks 3.2–3.4, V10/B9).
 *
 * One hook owns everything the renderers share:
 *
 * - the filter state lives in the URL (round-trips across reloads, survives
 *   switching the view), never in component state;
 * - the flat `allocation-view` read object is fetched through React Query in
 *   two targeted reads (`kind=requirement` / `kind=element`, V2/B-3), so the
 *   page cap applies per row kind — and the two reads carry *different*
 *   filters: the requirement read takes the whole filter set, the element read
 *   only the filters an element row can answer (`elementFiltersToQuery`,
 *   V2/B-4), because requirement-state filters would empty the element column
 *   server-side;
 * - the requirement/element split and the two UI-only quick filters
 *   (`Gesperrt`, `Befunde`) are applied client-side because the committed
 *   read object exposes those two flags per row but has no server filter for
 *   them.
 *
 * The pure (de)serializers are exported so they can be tested without a
 * router or a network mock.
 */

import { useCallback, useLayoutEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";

import {
  allocationViewApi,
  type AllocationRow,
  type AllocationViewQuery,
} from "../../api/allocation-view";
import { loadGroupsWithMembers } from "../../api/groups";
import { asError } from "../../queries/query-error";
import { compareRows } from "./allocation-sort";
import { isRowLocked } from "../../utils/allocation";
import { useWorkspace } from "../../context/WorkspaceContext";

/**
 * The five renderers (V.5 final set): the two trees, the element-centred
 * architecture tree (`tree` until V.5), two columns, the matrix and the card
 * graph.
 */
export type ConnectionViewMode = "trees" | "architecture" | "two-column" | "matrix" | "graph";

export const CONNECTION_VIEW_MODES: readonly ConnectionViewMode[] = [
  "trees",
  "architecture",
  "two-column",
  "matrix",
  "graph",
];

/**
 * S0 decision D4/O5 = option (a): the two trees are the default view, so a URL
 * without a `view` parameter opens `trees` — and `setView("trees")` writes no
 * parameter at all (see `setView`).
 */
export const DEFAULT_CONNECTION_VIEW: ConnectionViewMode = "trees";

/**
 * URL aliases of the mode names (spec S4, plan V.5). `tree` is the pre-V.5
 * name of the architecture renderer; saved views and bookmarks carry it, so it
 * stays a **permanent** alias instead of a migration step.
 */
const VIEW_ALIASES: Readonly<Record<string, ConnectionViewMode>> = {
  tree: "architecture",
  architecture: "architecture",
  trees: "trees",
  "two-column": "two-column",
  matrix: "matrix",
  graph: "graph",
};

/** Default client-side window for the matrix. */
export const DEFAULT_PAGE_SIZE = 50;

/**
 * The read object paginates per call; the renderers need the full catalogue,
 * so each targeted read (requirements / elements, V2/B-3) takes the maximum
 * page. The 500 cap therefore applies **per kind**, not to the combined set.
 */
export const SERVER_PAGE_SIZE = 500;

export interface ConnectionFilters {
  /** `allocated=false` is the "Nicht allokiert" quick filter. */
  allocated?: boolean;
  /** `open=true` is the "Offen" quick filter (server-side). */
  open?: boolean;
  /** UI-only quick filter over `row.locked`. */
  locked?: boolean;
  /** UI-only quick filter over `row.findings`. */
  hasFindings?: boolean;
  intent?: string;
  tier?: string;
  type?: string;
  category?: string;
  state?: string;
  elementSubtree?: string;
  q?: string;
  /**
   * P6 Task 6.3: id of a visual group. The committed read object has no group
   * filter, so membership is fetched separately and matched client-side over
   * `row.artifact_id`.
   */
  group?: string;
  /** 1-based client-side matrix window. */
  page: number;
  pageSize: number;
}

function readBoolean(raw: string | null): boolean | undefined {
  if (raw === "true") return true;
  if (raw === "false") return false;
  return undefined;
}

/** Parse the connection view's filter state out of a `URLSearchParams`. */
export function parseConnectionSearch(params: URLSearchParams): ConnectionFilters {
  const page = Number.parseInt(params.get("page") ?? "1", 10);
  const pageSize = Number.parseInt(params.get("page_size") ?? String(DEFAULT_PAGE_SIZE), 10);
  return {
    allocated: readBoolean(params.get("allocated")),
    open: readBoolean(params.get("open")),
    locked: readBoolean(params.get("locked")),
    hasFindings: readBoolean(params.get("has_findings")),
    intent: params.get("intent") || undefined,
    tier: params.get("tier") || undefined,
    type: params.get("type") || undefined,
    category: params.get("category") || undefined,
    state: params.get("state") || undefined,
    elementSubtree: params.get("element_subtree") || undefined,
    q: params.get("q") || undefined,
    group: params.get("group") || undefined,
    page: Number.isFinite(page) && page > 0 ? page : 1,
    pageSize:
      Number.isFinite(pageSize) && pageSize > 0
        ? Math.min(pageSize, SERVER_PAGE_SIZE)
        : DEFAULT_PAGE_SIZE,
  };
}

/**
 * Serialize filter state into the URL. `view` is deliberately not part of the
 * filter object — it is orthogonal (switching the renderer must never reset a
 * filter), so the caller composes it separately.
 */
export function buildConnectionSearch(filters: ConnectionFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (filters.allocated !== undefined) {
    params.set("allocated", String(filters.allocated));
  }
  if (filters.open) params.set("open", "true");
  if (filters.locked) params.set("locked", "true");
  if (filters.hasFindings) params.set("has_findings", "true");
  if (filters.intent) params.set("intent", filters.intent);
  if (filters.tier) params.set("tier", filters.tier);
  if (filters.type) params.set("type", filters.type);
  if (filters.category) params.set("category", filters.category);
  if (filters.state) params.set("state", filters.state);
  if (filters.elementSubtree) {
    params.set("element_subtree", filters.elementSubtree);
  }
  if (filters.q) params.set("q", filters.q);
  if (filters.group) params.set("group", filters.group);
  if (filters.page > 1) params.set("page", String(filters.page));
  if (filters.pageSize !== DEFAULT_PAGE_SIZE) {
    params.set("page_size", String(filters.pageSize));
  }
  return params;
}

/** Only the filters the committed backend accepts go over the wire. */
export function filtersToQuery(filters: ConnectionFilters): AllocationViewQuery {
  const query: AllocationViewQuery = {
    page_size: SERVER_PAGE_SIZE,
    offset: 0,
  };
  if (filters.allocated !== undefined) query.allocated = filters.allocated;
  if (filters.open !== undefined) query.open = filters.open;
  if (filters.intent) query.intent = filters.intent;
  if (filters.tier) query.tier = filters.tier;
  if (filters.type) query.type = filters.type;
  if (filters.category) query.category = filters.category;
  if (filters.state) query.state = filters.state;
  if (filters.elementSubtree) query.element_subtree = filters.elementSubtree;
  if (filters.q) query.q = filters.q;
  // `filters.group` is deliberately not forwarded: group membership is a
  // client-side join, the read object accepts no group parameter.
  // `kind` is not a filter either — the two reads set it themselves (V2/B-3),
  // so it must never leak into the URL or into a filter round-trip.
  return query;
}

/**
 * Element-side query (V2/B-4): only the filters an **element row** can answer.
 *
 * The read object drops every element row outright as soon as `allocated`,
 * `intent`, `category`, `tier` or `open` is set (`allocation_view_service
 * .matches()`: an element is never allocated and never "open", and its row is
 * built with `allocated_to` / `allocation_intent` / `category` / `tier_key`
 * unset). Forwarding those requirement-state filters would therefore empty the
 * element column — and with it the element picker and the matrix points —
 * while e.g. "Nicht allokiert" is active. So they are deliberately not
 * forwarded; `kind` is set by the caller (V2/B-3), `group`, `locked` and
 * `hasFindings` are client-side. `type` and `state` do apply to elements
 * (element type and its workflow state), so they stay.
 */
export function elementFiltersToQuery(filters: ConnectionFilters): AllocationViewQuery {
  const query: AllocationViewQuery = {
    page_size: SERVER_PAGE_SIZE,
    offset: 0,
  };
  if (filters.type) query.type = filters.type;
  if (filters.state) query.state = filters.state;
  if (filters.elementSubtree) query.element_subtree = filters.elementSubtree;
  if (filters.q) query.q = filters.q;
  return query;
}

/**
 * Parse the selected renderer from the URL.
 *
 * - `tree` (pre-V.5) and `architecture` both open the element-centred tree;
 * - a missing or unknown `view` opens the default `trees` (S0 = option a).
 */
export function parseConnectionView(params: URLSearchParams): ConnectionViewMode {
  const raw = params.get("view");
  if (raw === null) return DEFAULT_CONNECTION_VIEW;
  return VIEW_ALIASES[raw] ?? DEFAULT_CONNECTION_VIEW;
}

/** Whether a row passes the two client-side quick filters. */
export function rowMatchesClientFilters(row: AllocationRow, filters: ConnectionFilters): boolean {
  if (row.kind !== "requirement") return true;
  if (filters.locked && !isRowLocked(row.locked)) return false;
  if (filters.hasFindings && row.findings.length === 0) return false;
  return true;
}

// V.1: the comparator lives in the pure `allocation-sort` module so the tree
// builder does not import this hook module for it; re-exported here because
// this module is its historical public entry point.
export { compareRows } from "./allocation-sort";

export const allocationViewKeys = {
  all: ["allocation-view"] as const,
  rows: (workspaceId: string | null, query: AllocationViewQuery) =>
    [...allocationViewKeys.all, "rows", workspaceId, query] as const,
  elements: (workspaceId: string | null, query: AllocationViewQuery) =>
    [...allocationViewKeys.all, "elements", workspaceId, query] as const,
  groups: (workspaceId: string | null) =>
    [...allocationViewKeys.all, "groups", workspaceId] as const,
};

/** One group option of the filter bar. */
export interface ConnectionGroupOption {
  id: string;
  title: string;
}

export interface UseAllocationViewResult {
  workspaceId: string | null;
  view: ConnectionViewMode;
  filters: ConnectionFilters;
  /** Requirements after the client-side quick filters, sorted by `sort_key`. */
  requirements: AllocationRow[];
  /** Requirements before the two client-side quick filters (filter options). */
  allRequirements: AllocationRow[];
  /**
   * Elements of the element read (V2/B-3). It carries only the filters an
   * element row can answer (V2/B-4): `element_subtree`, `q`, `tier`, `type`,
   * `state`. The requirement-state filters (`allocated`, `open`, `intent`,
   * `category`) are intentionally not sent, so the column stays complete while
   * "Nicht allokiert" is active.
   */
  elements: AllocationRow[];
  /** P6: groups offered by the `group` filter (empty when none exist). */
  groups: ConnectionGroupOption[];
  meta: {
    total: number;
    unallocated: number;
    locked: number;
    findings: number;
  };
  /** True while either targeted read (requirements or elements) is loading. */
  isLoading: boolean;
  isFetching: boolean;
  /**
   * First error of the reads backing the view (`rowsError ?? elementsError`,
   * plus the groups read while an active group filter cannot be resolved,
   * M-615), so a failed read is never swallowed.
   */
  error: Error | null;
  /** Error of the element read alone — drives the element column's error state. */
  elementsError: Error | null;
  /** Loading state of the element read alone — never an empty element column. */
  elementsLoading: boolean;
  setView: (view: ConnectionViewMode) => void;
  setFilters: (patch: Partial<ConnectionFilters>) => void;
  resetFilters: () => void;
  setPage: (page: number) => void;
  /**
   * Apply a complete URL snapshot (e.g. a saved view's params) through the
   * write authority. Replaces the whole search string, but via `commitParams`,
   * so `latestSearchRef` stays in sync and a write in the same commit window
   * cannot be computed from the pre-apply URL (H-197).
   */
  applyParams: (params: URLSearchParams | Record<string, string>) => void;
}

/**
 * M-616: reconcile the newest URL intent with a committed search string.
 *
 * `pendingWrites` holds every search string this hook has written and that
 * react-router has not committed yet, oldest first; `latestIntent` is the
 * newest one. A commit of an *older* write must not clobber the newest intent
 * (the late-commit race), so only the matching entry and everything before it
 * are drained. A committed string we never wrote is an external navigation
 * (back/forward, applied saved view) and wins over any pending intent.
 *
 * Pure so the race can be tested without staging React transitions.
 */
export function reconcileLatestSearch(
  pendingWrites: readonly string[],
  committed: string,
  latestIntent: string
): { pendingWrites: string[]; latestIntent: string } {
  const index = pendingWrites.indexOf(committed);
  if (index === -1) {
    return { pendingWrites: [], latestIntent: committed };
  }
  return { pendingWrites: pendingWrites.slice(index + 1), latestIntent };
}

export function useAllocationView(): UseAllocationViewResult {
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id ?? null;
  const [searchParams, setSearchParams] = useSearchParams();

  /**
   * GH-2155 — write-side authority for the URL.
   *
   * `setSearchParams`'s functional updater receives the *rendered* search
   * params, not the newest one written (react-router 7.18.5 passes
   * `new URLSearchParams(searchParams)`), and it commits navigation state in a
   * `startTransition`. A write that lands before the previous one has committed
   * — clearing the "Nicht allokiert" chip and then switching the renderer, as
   * the E2E flow does — is therefore computed from the pre-clear URL and
   * silently resurrects the filter the user just cleared.
   *
   * `latestSearchRef` is that newest intent: `commitParams` updates it
   * synchronously, so it can never be one click behind. The layout effect
   * re-seeds it only from a *committed* location (saved view applied,
   * back/forward) — `useLayoutEffect` because a passive effect runs after
   * paint, and the click that must not be clobbered can arrive first. A render
   * that never commits leaves the ref untouched.
   */
  const latestSearchRef = useRef<string>(searchParams.toString());
  /**
   * M-616: the search strings written but not committed yet, oldest first.
   * The layout effect below drains them in commit order instead of blindly
   * adopting every commit, so a late commit of an older navigation can never
   * overwrite the newest intent.
   */
  const pendingWritesRef = useRef<string[]>([]);
  const searchString = searchParams.toString();
  useLayoutEffect(() => {
    const reconciled = reconcileLatestSearch(
      pendingWritesRef.current,
      searchString,
      latestSearchRef.current
    );
    pendingWritesRef.current = reconciled.pendingWrites;
    latestSearchRef.current = reconciled.latestIntent;
  }, [searchString]);

  /** Read-modify-write the URL from the newest intent, never from a render. */
  const commitParams = useCallback(
    (build: (previous: URLSearchParams) => URLSearchParams): void => {
      const next = build(new URLSearchParams(latestSearchRef.current));
      const nextSearch = next.toString();
      latestSearchRef.current = nextSearch;
      pendingWritesRef.current.push(nextSearch);
      setSearchParams(next, { replace: true });
    },
    [setSearchParams]
  );

  const filters = useMemo(() => parseConnectionSearch(searchParams), [searchParams]);
  const view = parseConnectionView(searchParams);
  const query = useMemo(() => filtersToQuery(filters), [filters]);
  // V2/B-4: the element read gets its own, narrower filter set —
  // requirement-state filters would empty the element column server-side (see
  // `elementFiltersToQuery`).
  const elementQuery = useMemo(() => elementFiltersToQuery(filters), [filters]);

  // V2/B-3: two targeted reads instead of two full loads. `kind` narrows the
  // page server-side, so the 500 cap applies per row kind and a page full of
  // requirements can no longer crowd the element rows out.
  const rowsQuery = useQuery({
    queryKey: allocationViewKeys.rows(workspaceId, {
      ...query,
      kind: "requirement",
    }),
    queryFn: () =>
      allocationViewApi.view(workspaceId as string, {
        ...query,
        kind: "requirement",
      }),
    enabled: Boolean(workspaceId),
  });

  const elementsQuery = useQuery({
    queryKey: allocationViewKeys.elements(workspaceId, {
      ...elementQuery,
      kind: "element",
    }),
    queryFn: () =>
      allocationViewApi.view(workspaceId as string, {
        ...elementQuery,
        kind: "element",
      }),
    enabled: Boolean(workspaceId),
  });

  // P6 Task 6.3: groups + membership. A failed read degrades to "no groups"
  // (the filter and the card field simply stay empty) instead of blocking the
  // connection view.
  const groupsQuery = useQuery({
    queryKey: allocationViewKeys.groups(workspaceId),
    queryFn: () => loadGroupsWithMembers(workspaceId as string),
    enabled: Boolean(workspaceId),
    staleTime: 60 * 1000,
  });

  const groups = useMemo(
    (): ConnectionGroupOption[] =>
      (groupsQuery.data ?? []).map((group) => ({
        id: group.id,
        title: group.title,
      })),
    [groupsQuery.data]
  );

  /** Requirement artifact id -> names of the groups it belongs to. */
  const groupNamesByArtifact = useMemo(() => {
    const map = new Map<string, string>();
    for (const group of groupsQuery.data ?? []) {
      for (const member of group.members) {
        const previous = map.get(member.requirement_artifact_id);
        map.set(
          member.requirement_artifact_id,
          previous ? `${previous}, ${group.title}` : group.title
        );
      }
    }
    return map;
  }, [groupsQuery.data]);

  /** Membership set of the active group filter (empty when none is active). */
  const groupMemberArtifactIds = useMemo((): Set<string> => {
    if (!filters.group) return new Set<string>();
    const group = (groupsQuery.data ?? []).find((candidate) => candidate.id === filters.group);
    if (!group) return new Set<string>();
    return new Set(group.members.map((member) => member.requirement_artifact_id));
  }, [filters.group, groupsQuery.data]);

  const allRows = useMemo(() => rowsQuery.data?.results ?? [], [rowsQuery.data]);

  /**
   * M-615: an active group filter is a client-side membership join. When the
   * groups read failed the membership is unknown, and filtering against the
   * empty set would silently turn the whole requirement list into an empty
   * one. The join is therefore skipped until membership is available; the
   * failure itself is surfaced through `error` below.
   */
  const groupFilterUnresolved = Boolean(filters.group) && groupsQuery.isError;

  const allRequirements = useMemo(
    () =>
      allRows
        .filter((row) => row.kind === "requirement")
        .slice()
        .sort(compareRows),
    [allRows]
  );

  const requirements = useMemo(() => {
    const filtered = allRequirements.filter((row) => rowMatchesClientFilters(row, filters));
    // P6: the group filter is a client-side membership join (no server
    // parameter exists on the committed read object).
    if (!filters.group || groupFilterUnresolved) return filtered;
    return filtered.filter((row) => groupMemberArtifactIds.has(row.artifact_id));
  }, [allRequirements, filters, groupFilterUnresolved, groupMemberArtifactIds]);

  /**
   * P6 Task 6.3: the read object's `group` field is not populated by the
   * backend yet. Where membership data is available, fill it with the group
   * name(s) so the card field "group" shows a name instead of "—"; when there
   * is nothing to resolve the original value wins.
   */
  const requirementsWithGroup = useMemo(
    () =>
      requirements.map((row) => {
        const groupName = groupNamesByArtifact.get(row.artifact_id);
        return groupName ? { ...row, group: groupName } : row;
      }),
    [requirements, groupNamesByArtifact]
  );

  const elements = useMemo(() => {
    // V2/B-3: elements come only from the element read — no fallback to the
    // requirement page (which no longer contains element rows at all).
    const fromElementRead =
      elementsQuery.data?.results.filter((row) => row.kind === "element") ?? [];
    return fromElementRead.slice().sort(compareRows);
  }, [elementsQuery.data]);

  const setFilters = useCallback(
    (patch: Partial<ConnectionFilters>) => {
      commitParams((previous) => {
        const current = parseConnectionSearch(previous);
        const next: ConnectionFilters = {
          ...current,
          ...patch,
          // Every filter change restarts the matrix window; an explicit
          // `page` in the patch (paging) wins.
          page: patch.page ?? 1,
        };
        const params = buildConnectionSearch(next);
        // The mode is orthogonal to the filters (switching a filter must
        // never switch the renderer), so it is carried over explicitly.
        // `trees` is the default and therefore lives in no parameter.
        const mode = parseConnectionView(previous);
        if (mode !== DEFAULT_CONNECTION_VIEW) params.set("view", mode);
        return params;
      });
    },
    [commitParams]
  );

  const setView = useCallback(
    (nextView: ConnectionViewMode) => {
      commitParams((previous) => {
        const params = new URLSearchParams(previous);
        // V.5: the default mode writes no `view` parameter, every other mode
        // writes its own name.
        if (nextView === DEFAULT_CONNECTION_VIEW) params.delete("view");
        else params.set("view", nextView);
        return params;
      });
    },
    [commitParams]
  );

  const resetFilters = useCallback(() => {
    commitParams((previous) => {
      const params = buildConnectionSearch({
        page: 1,
        pageSize: parseConnectionSearch(previous).pageSize,
      });
      const mode = parseConnectionView(previous);
      if (mode !== DEFAULT_CONNECTION_VIEW) params.set("view", mode);
      return params;
    });
  }, [commitParams]);

  const setPage = useCallback(
    (page: number) => {
      setFilters({ page: Math.max(1, page) });
    },
    [setFilters]
  );

  /**
   * H-197: a saved view is a full URL snapshot, so it replaces the search
   * string. It still goes through `commitParams` (like every other write):
   * a raw `setSearchParams` would leave `latestSearchRef` on the pre-apply
   * URL, and a renderer switch in the same commit window would then rebuild
   * from that stale intent and drop the view the user just applied.
   */
  const applyParams = useCallback(
    (params: URLSearchParams | Record<string, string>) => {
      commitParams(() => new URLSearchParams(params));
    },
    [commitParams]
  );

  const meta = rowsQuery.data?.meta ?? {
    total: 0,
    unallocated: 0,
    locked: 0,
    findings: 0,
  };

  // V2 follow-up: the element read is a peer of the requirement read. A failed
  // element read must reach the caller instead of leaving the element column
  // silently empty, so both the aggregate and the dedicated field reflect it.
  const rowsError = rowsQuery.error ? asError(rowsQuery.error) : null;
  const elementsError = elementsQuery.error ? asError(elementsQuery.error) : null;
  const groupsError = groupsQuery.error ? asError(groupsQuery.error) : null;

  return {
    workspaceId,
    view,
    filters,
    requirements: requirementsWithGroup,
    allRequirements,
    elements,
    groups,
    meta: {
      total: meta.total,
      unallocated: meta.unallocated,
      locked: meta.locked,
      findings: meta.findings,
    },
    isLoading: rowsQuery.isLoading || elementsQuery.isLoading,
    isFetching: rowsQuery.isFetching,
    error: rowsError ?? elementsError ?? (groupFilterUnresolved ? groupsError : null),
    elementsError,
    elementsLoading: elementsQuery.isLoading,
    setView,
    setFilters,
    resetFilters,
    setPage,
    applyParams,
  };
}
