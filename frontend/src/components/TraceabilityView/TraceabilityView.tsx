/**
 * ARCH-L1-001 ReactFrontend — TraceabilityView (COMP-RF-005).
 *
 * leaf_id: COMP-RF-005
 * req_id:  REQ-L2-RF-006 (Traceability-Anzeige)
 *
 * Lists TraceLinks for the active workspace, grouped by link_type.
 * Each link shows source -> link_type -> target, resolving requirement
 * titles where possible so the table stays human-readable.
 *
 * Issue #413: "where possible" used to mean "never". TraceLink endpoints are
 * **Artifact** ids, while the title index was built from entity list responses
 * keyed by *entity* id (`Requirement.id`, `ArchitectureElement.id`, ...) — two
 * disjoint id spaces, so every lookup missed and the whole view degraded to
 * truncated UUID pairs, while `/impact` (which reads the backend-supplied
 * `source_title`/`target_title`) showed titles for the very same links. The
 * index is now keyed by Artifact id and seeded from the link payload itself;
 * entity lists only add titles for artifacts that appear in no link at all.
 * The same index feeds the impact hand-off, whose root node showed a bare
 * UUID for exactly this reason (#415).
 *
 * Issue #413 also adds the coverage surface: every Requirement endpoint is
 * marked verified / not verified, and a filter lists the requirements with no
 * verifying test at all — including those with no trace link whatsoever, which
 * a link-centric list can never show.
 *
 * Interfaces consumed:
 *   IF-RF-EXT-OUT-001 → GET  /api/v1/tracelinks/?workspace_id=<id>
 *   IF-RF-EXT-OUT-001 → POST /api/v1/tracelinks/
 *   IF-RF-EXT-OUT-001 → GET  /api/v1/requirements/ (title resolution)
 *   IF-RF-EXT-OUT-001 → GET  /api/v1/artifacts/?workspace_id=<id> (form options)
 */

import { useEffect, useMemo, useRef, useState, useTransition } from "react";
import type { CSSProperties } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Check, TriangleAlert } from "lucide-react";
import type { TFunction } from "i18next";
import { getArtifactRoute } from "../../utils/artifactRoutes";
import { safeSessionStorage } from "../../utils/safeStorage";
import { toUserErrorMessage } from "../../utils/userErrorMessage";
import { tracelinksApi } from "../../api/tracelinks";
import { traceabilityApi } from "../../api/traceability";
import { requirementsApi } from "../../api/requirements";
import { artifactsApi } from "../../api/artifacts";
import { resolveArtifactRefs } from "../../api/artifactRefs";

import { useWorkspace } from "../../context/WorkspaceContext";
import { LINK_TYPE_LABELS, getLinkTypeLabel } from "../../constants/traceLinkLabels";
import { CreateTraceLinkDialog } from "../shared/CreateTraceLinkDialog";
import { LevelBadge } from "../shared/LevelBadge";
import { SplitView } from "../SplitView/SplitView";
import { PageHeader } from "../shared/PageHeader";
import { ListToolbar } from "../shared/ListToolbar";
import { EmptyState } from "../shared/EmptyState";
import { Spinner } from "../shared/Spinner/Spinner";
import { PendingAiReviewNote } from "./PendingAiReviewNote";
import { CoverageStatusBadge } from "./CoverageStatusBadge";
import { useCoverageSummary } from "./useCoverageSummary";
import { ImpactDrawer } from "./ImpactDrawer";
import { IMPACT_PRESET_STORAGE_KEY } from "../ImpactView/impact-preset";
import type { ImpactPreset } from "../ImpactView/impact-preset";
import {
  buildArtifactTitleIndex,
  collectVerifiedArtifactIds,
  endpointOf,
  formatShortId,
  type TraceEndpoint,
} from "../../utils/traceEndpoints";
import styles from "./TraceabilityView.module.css";
import { useTraceabilityFilters } from "./use-traceability-filters";
import { useTraceabilityPageActions } from "./use-traceability-page-actions";
import type { Artifact, LinkType, Requirement, TraceLink, UUID, Workspace } from "../../types";

interface TraceabilityState {
  links: TraceLink[];
  /**
   * Backend-reported total link count (issue #2104). `links` grows while the
   * progressive walk is still running, so `links.length` is not the workspace
   * total until `isEnriching` flips to false.
   */
  totalLinks: number;
  /**
   * Progress of the in-flight link walk, `null` once it finished (issue
   * #2104). Drives the determinate progress bar so the initial load is never
   * a blank frozen screen.
   */
  progress: { loaded: number; total: number } | null;
  /**
   * True while the background half of the load (title indexes, requirements,
   * artifacts, cycles) is still running. The link list is already rendered at
   * that point — this only marks the data as not-yet-complete.
   */
  isEnriching: boolean;
  /** Artifact-id keyed display titles (#413) — never entity-id keyed. */
  titles: Record<UUID, string>;
  /** Artifact-id keyed artifact types (#413). */
  types: Record<UUID, string>;
  /**
   * Artifact-id keyed SPA route (#2342). A TraceLink endpoint is an
   * `Artifact.id`; the editor routes take the entity's own id (e.g.
   * `Requirement.id`), which differs for every type except TestCase (#414 —
   * the two ID spaces the rest of the app conflates). The route is built by
   * the batched `/traceability/resolve/` answer, so a trace-link entry opens
   * the right editor instead of being inert text.
   */
  routes: Record<UUID, string>;
  artifacts: Artifact[];
  /** Workspace requirements, for the coverage surface (#413). */
  requirements: Requirement[];
  cycles: UUID[][];
  isLoading: boolean;
  error: string | null;
}

const INITIAL_STATE: TraceabilityState = {
  links: [],
  totalLinks: 0,
  progress: null,
  isEnriching: false,
  titles: {},
  types: {},
  routes: {},
  artifacts: [],
  requirements: [],
  cycles: [],
  isLoading: true,
  error: null,
};

/** Artifact type of a requirement endpoint, as reported by the backend. */
const REQUIREMENT_ARTIFACT_TYPE = "Requirement";

/**
 * V6 (triage 2026-11-10): the V-Modell level of one requirement, as far as the
 * trace view needs it. Keyed by the **backing Artifact id** — the same id space
 * as `titles`/`types`/`verifiedIds`, because a `TraceLink` endpoint is an
 * `Artifact.id`, never the entity id.
 */
interface RequirementLevelInfo {
  level: number | null;
  tierName: string | null;
}

// Canonical link_type order (REQ-L2-RF-006 — predictable section order).
// Sourced from the shared label map, which now only covers the eight
// built-in link types (Task 23) — the per-workspace catalog is the source
// of truth for anything beyond that.
const LINK_TYPE_ORDER: string[] = Object.keys(LINK_TYPE_LABELS);

const MAX_TITLE_LENGTH = 60;

/**
 * Rows rendered per page of the trace-link list (issue #2104).
 *
 * The view used to render every link of the workspace in one pass — the demo
 * workspace has 7,063 links, and since each row renders its two endpoints as
 * interactive elements, that was 13,833 `<button>` nodes and 137,113 DOM
 * nodes in one commit (measured: 38.4 s to first content).
 *
 * 100 rows per page bounds the rendered set to ~200 endpoint buttons plus
 * list chrome (~215 interactive elements total, see
 * `MAX_RENDERED_INTERACTIVE_ELEMENTS`), which keeps the page under the
 * documented cap with a wide margin while staying big enough that paging is
 * not a chore. Paging is client-side because the coverage surface legitimately
 * needs *every* link (`collectVerifiedArtifactIds`), so the full set is in
 * memory either way — only the render is bounded.
 */
export const TRACEABILITY_PAGE_SIZE = 100;

/**
 * Rows fetched for the *first paint* (issue #2104).
 *
 * The background walk uses 500-row pages, which is the right trade-off for
 * 15 sequential round-trips but costs ~1.6 s for the first response. A
 * 100-row page answers in ~0.3 s, so the list appears roughly a second
 * earlier; the walk then supersedes it with the complete set. Measured
 * data-request → first-content latency: ~0.3-1.2 s (was: never under 25 s,
 * because the view awaited all 15 pages).
 */
export const TRACEABILITY_FIRST_PAINT_ROWS = 100;

/**
 * Documented ceiling for interactive elements rendered by this view
 * (issue #2104). 100 rows × 2 endpoint buttons = 200; the list chrome
 * (toolbar selects, pagination, header actions, coverage toggle) adds well
 * under 30. The cap leaves room for future row-level actions while still
 * failing loudly if an unbounded render sneaks back in.
 */
export const MAX_RENDERED_INTERACTIVE_ELEMENTS = 1500;

// Truncate long titles so the artifact selector stays scannable (issue #51).
function truncateTitle(title: string): string {
  return title.length > MAX_TITLE_LENGTH ? `${title.slice(0, MAX_TITLE_LENGTH)}…` : title;
}

function renderEndpoint(id: UUID, titles: Record<UUID, string>): string {
  const title = titles[id];
  return title ? `${truncateTitle(title)} (${formatShortId(id)})` : formatShortId(id);
}

function artifactLabel(a: Artifact, titles: Record<UUID, string>): string {
  const title = titles[a.id];
  if (title) return `${a.artifact_type}: ${truncateTitle(title)} (${formatShortId(a.id)})`;
  return `${a.artifact_type} (${formatShortId(a.id)})`;
}

/**
 * One rendered trace-link endpoint (#413): artifact-type badge, resolved
 * title and — for requirements — its verification-coverage marker.
 */
function EndpointCell({
  endpoint,
  titles,
  types,
  routes,
  verifiedIds,
  levels,
  testId,
  coveredLabel,
  uncoveredLabel,
  onOpen,
}: {
  endpoint: TraceEndpoint;
  titles: Record<UUID, string>;
  types: Record<UUID, string>;
  routes: Record<UUID, string>;
  verifiedIds: ReadonlySet<UUID>;
  /** V6: requirement levels keyed by backing Artifact id (the endpoint id space). */
  levels: Record<UUID, RequirementLevelInfo>;
  testId: string;
  coveredLabel: string;
  uncoveredLabel: string;
  /** #425/#2342: undefined when the endpoint has no resolvable editor route
      (e.g. an artifact the batched resolve could not map) — falls back to
      inert text instead of a dead link. */
  onOpen?: (route: string) => void;
}): JSX.Element {
  const artifactType = endpoint.artifactType || types[endpoint.id] || "";
  const title = endpoint.title || titles[endpoint.id] || "";
  const isRequirement = artifactType === REQUIREMENT_ARTIFACT_TYPE;
  const isVerified = verifiedIds.has(endpoint.id);
  const route = routes[endpoint.id];
  const levelInfo = isRequirement ? levels[endpoint.id] : undefined;

  const content = (
    <>
      {artifactType && (
        <span data-testid={`${testId}-type`} className={styles.endpointType}>
          {artifactType}
        </span>
      )}
      {/* V6 (triage 2026-11-10): the V-Modell level is readable in the
          requirement list only; the trace row now carries the same neutral
          badge. Data source is the requirement response already loaded for
          the coverage surface — no extra request. */}
      {levelInfo && (
        <span className={styles.endpointLevel}>
          <LevelBadge
            level={levelInfo.level}
            title={levelInfo.tierName ?? undefined}
            testId={`${testId}-level`}
          />
        </span>
      )}
      {/* GESAMTTEST_BERICHT_2026-08-21.md §6/§10.2 "Traceability: target-
          requirement-id hard-truncated, no ellipsis, ~1100px unused
          space": unlike `artifactLabel`/`renderEndpoint` (native <select>
          <option> text, which can't CSS-ellipsis, so a JS pre-cut makes
          sense there), this is a real DOM element — `truncateTitle`'s fixed
          60-char JS slice cut every long title the same way regardless of
          how much row width was actually free, which is the "unused
          space" half of the finding. Passing the full, untruncated title
          and letting `.endpointTitle`'s own `overflow: hidden;
          text-overflow: ellipsis` (below, and see the `.endpoint` flex-grow
          fix in TraceabilityView.module.css) size itself against the real
          available width fixes both halves at once. */}
      <span className={styles.endpointTitle} title={title || endpoint.id}>
        {title || formatShortId(endpoint.id)}
      </span>
      {title && <span className={styles.endpointId}>({formatShortId(endpoint.id)})</span>}
      {isRequirement && (
        <span
          data-testid="tracelink-coverage-badge"
          data-covered={isVerified ? "true" : "false"}
          className={`${styles.coverageBadge} ${isVerified ? styles.covered : styles.uncovered}`}
        >
          {isVerified ? (
            <>
              <Check aria-hidden="true" size={14} /> {coveredLabel}
            </>
          ) : (
            <>
              <TriangleAlert aria-hidden="true" size={14} /> {uncoveredLabel}
            </>
          )}
        </span>
      )}
    </>
  );

  if (onOpen && route) {
    return (
      <button
        type="button"
        data-testid={testId}
        className={`btn-ghost ${styles.endpoint} ${styles.endpointButton}`}
        onClick={() => onOpen(route)}
      >
        {content}
      </button>
    );
  }

  return (
    <span data-testid={testId} className={styles.endpoint}>
      {content}
    </span>
  );
}

function groupByLinkType(links: TraceLink[]): Record<string, TraceLink[]> {
  const grouped: Record<string, TraceLink[]> = {};
  for (const link of links) {
    const key = link.link_type || "other";
    if (!grouped[key]) grouped[key] = [];
    grouped[key].push(link);
  }
  return grouped;
}

function orderedGroupKeys(grouped: Record<string, TraceLink[]>): string[] {
  const known = LINK_TYPE_ORDER.filter((k) => grouped[k]);
  const unknown = Object.keys(grouped)
    .filter((k) => !LINK_TYPE_ORDER.includes(k))
    .sort();
  return [...known, ...unknown];
}

/**
 * Loads every source TraceabilityView renders (links, requirements,
 * artifact/title/route indexes, cycles) and mirrors loading/error state.
 *
 * Issue #2104 — the load is split into two overlapping phases so the first
 * row can be painted long before the workspace's whole link graph is in
 * memory:
 *
 *  1. **Links, progressively.** `listAllProgressively` reports every arriving
 *     page (500 rows each). On the demo workspace the full walk is 15 serial
 *     requests; blocking on all of them is what produced the reported
 *     25.9 s blank render. Each page lands in state immediately, so the list
 *     is on screen after the *first* one, with a determinate progress bar
 *     covering the rest.
 *  2. **Enrichment, concurrently.** Requirements (coverage surface), the
 *     artifact picker and the cycle detector run in parallel with the walk,
 *     so their latency overlaps instead of adding up. Once the links are
 *     complete, the endpoint metadata (title, type, entity route) is resolved
 *     in batched requests over the ids that actually appear (issue #2342)
 *     rather than by walking every entity list. The result is merged into one
 *     final state update that clears `isEnriching`.
 */
function useTraceabilityData(
  activeWorkspace: Workspace | null,
  isLoadingWorkspace: boolean,
  t: TFunction,
  reloadKey: number
): TraceabilityState {
  const [state, setState] = useState<TraceabilityState>(INITIAL_STATE);

  useEffect(() => {
    // Issue B: activeWorkspace starts as the DEFAULT_WORKSPACE placeholder
    // (truthy fake UUID) until isLoadingWorkspace flips to false, so a bare
    // `!activeWorkspace` guard fires against the fake id (401).
    if (!activeWorkspace || isLoadingWorkspace) {
      setState({ ...INITIAL_STATE, isLoading: false });
      return;
    }

    let cancelled = false;
    setState({ ...INITIAL_STATE, isLoading: true });

    const workspaceId = activeWorkspace.id;

    async function load(): Promise<void> {
      // Enrichment is now three reads instead of nine full entity walks
      // (issue #2342). Titles and types of every trace endpoint already come
      // from the link payload (`source_title`/`target_title`/`*_type`), and
      // the entity id needed for navigation is resolved below in ONE batched
      // `/traceability/resolve/` call over the ids that actually appear.
      // What stays is what the view genuinely needs in full:
      //   - requirements: the coverage panel must know about *every*
      //     requirement (#413), including ones without any trace link;
      //   - artifacts: the impact drawer's workspace-scoped picker;
      //   - cycles: the cycle warning panel.
      const emptyCycles = { cycles: [] as UUID[][], count: 0 };

      // Kept as a thunk: the enrichment batch must not compete with the
      // first-paint request for the backend's query capacity (#2104 — ten
      // concurrent list walks pushed the 100-row first page from ~0.3 s to
      // ~3 s). It is started right after the first page is painted, and then
      // overlaps the full link walk.
      const startEnrichment = async () =>
        Promise.all([
          // #413: listAll, not list — the coverage panel must know about
          // *every* requirement.
          requirementsApi.listAll(workspaceId),
          artifactsApi.list(workspaceId),
          traceabilityApi.cycles(workspaceId).catch(() => emptyCycles),
        ]);

      let links: readonly TraceLink[] = [];
      let enrichment: ReturnType<typeof startEnrichment> | undefined;
      /**
       * Paint one page of links (#413 keying rules, #2104 bounded render).
       * Titles/types accumulate so already-painted rows keep theirs.
       */
      const paintPage = (
        rows: readonly TraceLink[],
        total: number,
        progress = { loaded: rows.length, total }
      ): void => {
        const pageTypes: Record<UUID, string> = {};
        for (const link of rows) {
          if (link.source_type) pageTypes[link.source_id] = link.source_type;
          if (link.target_type) pageTypes[link.target_id] = link.target_type;
        }
        const pageTitles = buildArtifactTitleIndex(rows);
        setState((prev) => ({
          ...prev,
          links: [...rows],
          totalLinks: Math.max(total, rows.length),
          progress: { loaded: progress.loaded, total: progress.total },
          titles: { ...prev.titles, ...pageTitles },
          types: { ...prev.types, ...pageTypes },
          isLoading: false,
          isEnriching: true,
          error: null,
        }));
      };

      try {
        // #2104 first paint: a 100-row page answers in ~0.3 s (vs ~1.6 s for
        // the walk's 500-row page), so the list is on screen immediately and
        // the walk below only completes it.
        const firstPage = await tracelinksApi.listFirstPage(
          workspaceId,
          TRACEABILITY_FIRST_PAINT_ROWS
        );
        if (cancelled) return;
        paintPage(firstPage.results, firstPage.count);

        // Enrichment joins only after the rows are painted, then overlaps the
        // walk — see `startEnrichment` for why it must not compete with the
        // first-paint request.
        enrichment = startEnrichment();
        // H-169: the batch is awaited only after the link walk below. Without
        // a handler attached now, a rejection in the meantime would surface as
        // an unhandled rejection; the later `await` still observes the error.
        void enrichment.catch(() => undefined);

        links = await tracelinksApi.listAllProgressively(workspaceId, (rows, progress) => {
          if (cancelled) return;
          // The link payload already carries `source_title`/`target_title`,
          // so each page renders readably without the entity lists.
          paintPage(rows, progress.total, progress);
        });
      } catch (err: unknown) {
        if (cancelled) return;
        // 404 → endpoint missing → render empty state gracefully
        const status = (err as { status?: number })?.status;
        if (status === 404) {
          setState({ ...INITIAL_STATE, isLoading: false });
          return;
        }
        const msg = toUserErrorMessage(err, t);
        setState({ ...INITIAL_STATE, isLoading: false, error: msg });
        return;
      }

      // H-169: the enrichment tail used to run after the try/catch above, so
      // a rejection was an unhandled promise rejection and `isEnriching`
      // stayed true forever. It is guarded on its own: the link walk already
      // succeeded, so a failed enrichment settles the flags and keeps the
      // painted rows instead of replacing a usable view with an error page.
      try {
        const [reqResp, artifactsResp, cyclesResp] = await (enrichment ?? startEnrichment());
        if (cancelled) return;

        // #2342: one batched resolve for every endpoint that actually appears
        // in the links (+ the picker's artifacts + cycle nodes) instead of
        // walking the full list of seven entity types. `resolveArtifactRefs`
        // chunks by the backend's RESOLVE_BATCH_LIMIT and degrades a failed
        // batch to "not resolvable" instead of rejecting the load.
        const endpointIds = new Set<UUID>();
        for (const link of links) {
          endpointIds.add(link.source_id);
          endpointIds.add(link.target_id);
        }
        for (const artifact of artifactsResp.results) endpointIds.add(artifact.id);
        for (const cycle of cyclesResp.cycles) {
          for (const id of cycle) endpointIds.add(id);
        }
        const refs = await resolveArtifactRefs([...endpointIds]);
        if (cancelled) return;

        const titles: Record<UUID, string> = {};
        const types: Record<UUID, string> = {};
        const routes: Record<UUID, string> = {};
        const requirements = reqResp as Requirement[];
        const indexEntity = (
          entityId: UUID,
          artifactId: UUID | undefined,
          title: string | undefined,
          artifactType: string,
          route: string
        ): void => {
          titles[artifactId ?? entityId] = title || t("editor.untitled");
          types[artifactId ?? entityId] = artifactType;
          routes[artifactId ?? entityId] = route;
        };

        for (const r of requirements) {
          indexEntity(
            r.id,
            r.artifact_id,
            r.title,
            REQUIREMENT_ARTIFACT_TYPE,
            getArtifactRoute(REQUIREMENT_ARTIFACT_TYPE, r.id)
          );
        }
        for (const [artifactId, ref] of Object.entries(refs)) {
          // Only a resolved entry carries a real label/route; the fallback is a
          // short id with an empty route, and rendering both would duplicate it.
          if (!ref.route) continue;
          titles[artifactId] = ref.title;
          routes[artifactId] = ref.route;
        }
        for (const a of artifactsResp.results) {
          types[a.id] = a.artifact_type;
        }
        // REQ-002 endpoint metadata wins: it is already Artifact-id keyed and
        // resolved by the backend across every artifact type.
        Object.assign(titles, buildArtifactTitleIndex(links));
        for (const link of links) {
          if (link.source_type) types[link.source_id] = link.source_type;
          if (link.target_type) types[link.target_id] = link.target_type;
        }

        setState((prev) => ({
          ...prev,
          links: [...links],
          totalLinks: Math.max(prev.totalLinks, links.length),
          progress: null,
          isEnriching: false,
          titles,
          types,
          routes,
          artifacts: artifactsResp.results,
          requirements,
          cycles: cyclesResp.cycles,
          isLoading: false,
          error: null,
        }));
      } catch (err: unknown) {
        if (cancelled) return;
        console.error("TraceabilityView: enrichment failed", err);
        setState((prev) => ({
          ...prev,
          progress: null,
          isEnriching: false,
          isLoading: false,
        }));
      }
    }

    void load();
    return () => {
      cancelled = true;
    };
  }, [activeWorkspace, isLoadingWorkspace, t, reloadKey]);

  return state;
}

/**
 * #181: search across resolved endpoint titles/ids + link-type filter,
 * applied before grouping so both controls narrow the same result set the
 * count label reports.
 *
 * Issue #2104: returns the flat filtered list only. Grouping happens on the
 * current page slice (see `TraceabilityView`), so a keystroke no longer
 * re-groups the workspace's whole link set.
 */
function useFilteredTraceLinks(
  links: TraceLink[],
  titles: Record<UUID, string>,
  listSearch: string,
  linkTypeFilter: string
): TraceLink[] {
  return useMemo(() => {
    const q = listSearch.trim().toLowerCase();
    return links.filter((link) => {
      if (linkTypeFilter && link.link_type !== linkTypeFilter) return false;
      if (!q) return true;
      const sourceLabel = renderEndpoint(link.source_id, titles).toLowerCase();
      const targetLabel = renderEndpoint(link.target_id, titles).toLowerCase();
      const typeLabel = getLinkTypeLabel(link.link_type).toLowerCase();
      return sourceLabel.includes(q) || targetLabel.includes(q) || typeLabel.includes(q);
    });
  }, [links, titles, listSearch, linkTypeFilter]);
}

/**
 * #413: verification coverage surface. Rendered whenever the workspace has
 * requirements, because "which requirement has no test?" must be answerable
 * even when not a single trace link exists yet.
 */
function CoveragePanel({
  requirements,
  uncoveredCount,
  showUncoveredOnly,
  onToggleUncovered,
  activeWorkspace,
  t,
}: {
  requirements: Requirement[];
  uncoveredCount: number;
  showUncoveredOnly: boolean;
  onToggleUncovered: (value: boolean) => void;
  activeWorkspace: Workspace | null;
  t: TFunction;
}): JSX.Element {
  const coveredCount = requirements.length - uncoveredCount;
  // #2331: one summary fetch shared with the pending-AI-review note below, so
  // the ratio/target/traffic light and that note describe the same measurement.
  const { summary, includeUnreviewedAi, setIncludeUnreviewedAi } = useCoverageSummary(
    activeWorkspace?.id
  );
  return (
    <div className={styles.coveragePanel} data-testid="traceability-coverage-panel">
      <p className={styles.coverageSummary} data-testid="traceability-coverage-summary">
        {t(
          "traceability.coverageSummary",
          "{{covered}}/{{total}} Anforderungen verifiziert · {{uncovered}} ohne Test",
          {
            covered: coveredCount,
            total: requirements.length,
            uncovered: uncoveredCount,
          }
        )}
        {/* #2331: target + traffic light next to the ratio, so 0.0 % cannot
            read as "done". The badge carries a text label, never colour only. */}
        {summary ? (
          <>
            {" · "}
            {t("traceability.coverageRatio", { percentage: summary.percentage })}
            {" · "}
            {t("traceability.coverageTarget", { target: Math.round(summary.target_ratio * 100) })}
            {" · "}
            <CoverageStatusBadge status={summary.status_light} />
          </>
        ) : null}
      </p>
      <label className={styles.coverageToggle}>
        <input
          type="checkbox"
          data-testid="traceability-uncovered-toggle"
          checked={showUncoveredOnly}
          onChange={(e) => onToggleUncovered(e.target.checked)}
        />
        {t("traceability.showUncoveredOnly", "Nur nicht abgedeckte Anforderungen")}
      </label>
      {/* #424: unreviewed AI test cases do not count as coverage, but the
          exclusion must be visible and reversible from where coverage is
          shown. The component owns its own empty state; the summary is shared
          with the traffic light above (#2331). */}
      {activeWorkspace && (
        <PendingAiReviewNote
          summary={summary}
          includeUnreviewedAi={includeUnreviewedAi}
          onToggleIncludeUnreviewedAi={setIncludeUnreviewedAi}
        />
      )}
    </div>
  );
}

/** Cycle detector alert, listed above the grouped links. */
function CycleWarningPanel({
  cycles,
  titles,
  t,
}: {
  cycles: UUID[][];
  titles: Record<UUID, string>;
  t: TFunction;
}): JSX.Element {
  return (
    <div role="alert" data-testid="cycle-warning" className={styles.cycleWarning}>
      <strong className={styles.cycleWarningTitle}>
        <TriangleAlert aria-hidden="true" size={14} /> {t("traceability.cycleWarning")} (
        {cycles.length})
      </strong>
      <ul className={styles.cycleList}>
        {cycles.map((cycle, i) => (
          <li key={i} data-testid="cycle-item">
            {cycle.map((id) => renderEndpoint(id, titles)).join(" → ")} →{" "}
            {renderEndpoint(cycle[0], titles)}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One trace-link row: source -> link type -> target with coverage badges. */
function TraceLinkItem({
  link,
  titles,
  types,
  routes,
  verifiedIds,
  levels,
  coveredLabel,
  uncoveredLabel,
  onOpen,
}: {
  link: TraceLink;
  titles: Record<UUID, string>;
  types: Record<UUID, string>;
  routes: Record<UUID, string>;
  verifiedIds: ReadonlySet<UUID>;
  /** V6: requirement levels keyed by backing Artifact id. */
  levels: Record<UUID, RequirementLevelInfo>;
  coveredLabel: string;
  uncoveredLabel: string;
  onOpen: (route: string) => void;
}): JSX.Element {
  return (
    <li
      key={link.id}
      data-testid="tracelink-item"
      data-link-type={link.link_type}
      className={styles.groupItem}
    >
      <EndpointCell
        endpoint={endpointOf(link, "source")}
        titles={titles}
        types={types}
        routes={routes}
        verifiedIds={verifiedIds}
        levels={levels}
        testId="tracelink-source"
        coveredLabel={coveredLabel}
        uncoveredLabel={uncoveredLabel}
        onOpen={onOpen}
      />
      <span aria-hidden="true" className={styles.arrow}>
        →
      </span>
      <span data-testid="tracelink-type" className={styles.linkTypeBadge}>
        {getLinkTypeLabel(link.link_type)}
      </span>
      <span aria-hidden="true" className={styles.arrow}>
        →
      </span>
      <EndpointCell
        endpoint={endpointOf(link, "target")}
        titles={titles}
        types={types}
        routes={routes}
        verifiedIds={verifiedIds}
        levels={levels}
        testId="tracelink-target"
        coveredLabel={coveredLabel}
        uncoveredLabel={uncoveredLabel}
        onOpen={onOpen}
      />
    </li>
  );
}

/** All links of one link type, under the canonical section header. */
function LinkTypeGroupSection({
  linkType,
  links,
  totalCount,
  titles,
  types,
  routes,
  verifiedIds,
  levels,
  coveredLabel,
  uncoveredLabel,
  onOpen,
}: {
  linkType: string;
  links: TraceLink[];
  /**
   * Total links of this type in the filtered set (issue #2104). The rendered
   * list is one page, so the header shows "page rows / total" whenever the
   * pagination actually splits this type across pages.
   */
  totalCount: number;
  titles: Record<UUID, string>;
  types: Record<UUID, string>;
  routes: Record<UUID, string>;
  verifiedIds: ReadonlySet<UUID>;
  /** V6: requirement levels keyed by backing Artifact id. */
  levels: Record<UUID, RequirementLevelInfo>;
  coveredLabel: string;
  uncoveredLabel: string;
  onOpen: (route: string) => void;
}): JSX.Element {
  return (
    <section
      data-testid="tracelink-group"
      data-link-type={linkType}
      className={styles.groupSection}
    >
      <header className={styles.groupHeader}>
        {/* Issue #2583: the link-type groups are the top level of this route's
            list pane (the only <h1> is the page header), so <h2>. */}
        <h2 className={styles.groupTitle}>{getLinkTypeLabel(linkType)}</h2>
        <span className={styles.groupCount} data-testid="tracelink-group-count">
          {links.length < totalCount ? `${links.length} / ${totalCount}` : links.length}
        </span>
      </header>
      <ul className={styles.groupList}>
        {links.map((link) => (
          <TraceLinkItem
            key={link.id}
            link={link}
            titles={titles}
            types={types}
            routes={routes}
            verifiedIds={verifiedIds}
            levels={levels}
            coveredLabel={coveredLabel}
            uncoveredLabel={uncoveredLabel}
            onOpen={onOpen}
          />
        ))}
      </ul>
    </section>
  );
}

/** #413 uncovered-only mode: coverage surface plus the requirements list. */
function UncoveredRequirementsPanel({
  requirements,
  uncoveredRequirements,
  showUncoveredOnly,
  onToggleUncovered,
  activeWorkspace,
  t,
}: {
  requirements: Requirement[];
  uncoveredRequirements: Requirement[];
  showUncoveredOnly: boolean;
  onToggleUncovered: (value: boolean) => void;
  activeWorkspace: Workspace | null;
  t: TFunction;
}): JSX.Element {
  return (
    <>
      <CoveragePanel
        requirements={requirements}
        uncoveredCount={uncoveredRequirements.length}
        showUncoveredOnly={showUncoveredOnly}
        onToggleUncovered={onToggleUncovered}
        activeWorkspace={activeWorkspace}
        t={t}
      />
      {uncoveredRequirements.length === 0 ? (
        <EmptyState
          variant="empty"
          testId="traceability-uncovered-empty"
          title={t("traceability.allCoveredTitle", "Alle Anforderungen sind verifiziert")}
          description={t(
            "traceability.allCoveredDescription",
            "Jede Anforderung hat mindestens einen verifizierenden Testfall."
          )}
        />
      ) : (
        <ul className={styles.uncoveredList} data-testid="traceability-uncovered-list">
          {uncoveredRequirements.map((r) => (
            <li
              key={r.id}
              className={styles.uncoveredItem}
              data-testid="uncovered-requirement-item"
            >
              <span className={styles.endpointType}>{REQUIREMENT_ARTIFACT_TYPE}</span>
              <span className={styles.endpointTitle} title={r.title}>
                {truncateTitle(r.title || t("editor.untitled"))}
              </span>
              <span className={styles.uncoveredUid}>{r.uid ?? formatShortId(r.id)}</span>
              <span
                className={`${styles.coverageBadge} ${styles.uncovered}`}
                data-testid="uncovered-requirement-badge"
              >
                <TriangleAlert aria-hidden="true" size={14} />{" "}
                {t("traceability.notVerified", "kein Test")}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * #184: this panel used to run its own reachability query
 * (traceabilityApi.impact) and render a duplicate result list — that
 * computation now lives solely on the canonical `/impact` route. This
 * panel keeps only the workspace-scoped artifact picker (a convenience
 * `/impact`'s free-text search doesn't have) and hands off via
 * openImpactAnalysis(). See impact-preset.ts for the rationale.
 */
function ImpactDetailPanel({
  artifacts,
  titles,
  impactArtifact,
  onArtifactChange,
  onOpen,
  t,
}: {
  artifacts: Artifact[];
  titles: Record<UUID, string>;
  impactArtifact: string;
  onArtifactChange: (value: string) => void;
  onOpen: () => void;
  t: TFunction;
}): JSX.Element {
  const hasArtifacts = artifacts.length > 0;
  return (
    <section data-testid="impact-panel" className={styles.impactPanel}>
      <h2 className={styles.impactTitle}>{t("traceability.impactTitle")}</h2>
      <p className={styles.impactHint}>
        {t(
          "traceability.impactHint",
          "Wähle ein Artefakt und öffne die vollständige Impact-Analyse (interaktiver Baum, beide Richtungen)."
        )}
      </p>
      <div className={styles.impactRow}>
        <label className={styles.impactFieldLabel}>
          <span>{t("traceability.impactArtifact")}</span>
          <select
            data-testid="impact-artifact-select"
            value={impactArtifact}
            onChange={(e) => onArtifactChange(e.target.value)}
            disabled={!hasArtifacts}
            className={styles.impactSelect}
          >
            <option value="">{hasArtifacts ? "—" : t("traceability.noArtifacts")}</option>
            {artifacts.map((a) => (
              <option key={a.id} value={a.id}>
                {artifactLabel(a, titles)}
              </option>
            ))}
          </select>
        </label>

        <button
          type="button"
          data-testid="impact-run-btn"
          onClick={onOpen}
          disabled={!impactArtifact}
          className={`btn-primary ${styles.impactRunBtn} ${
            !impactArtifact ? styles.impactRunBtnDisabled : styles.impactRunBtnEnabled
          }`}
        >
          {t("traceability.impactRun", "Impact-Analyse öffnen")}
        </button>
      </div>
    </section>
  );
}

/**
 * Page controls for the trace-link list (issue #2104).
 *
 * Client-side: the full link set is loaded anyway (coverage needs it), so
 * paging only bounds what is *rendered*. Switching page replaces the rendered
 * rows — it never appends — which is what keeps the interactive-element count
 * at a constant ~200 regardless of workspace size.
 */
function TraceabilityPagination({
  page,
  totalPages,
  totalRows,
  startRow,
  endRow,
  onPageChange,
  isPending,
  t,
}: {
  page: number;
  totalPages: number;
  totalRows: number;
  startRow: number;
  endRow: number;
  onPageChange: (next: number) => void;
  isPending: boolean;
  t: TFunction;
}): JSX.Element {
  return (
    <div
      data-testid="tracelink-pagination"
      className={styles.paginationRow}
      aria-busy={isPending || undefined}
    >
      <button
        type="button"
        data-testid="tracelink-pagination-prev"
        className="btn-secondary"
        disabled={page <= 1}
        onClick={() => onPageChange(page - 1)}
      >
        {t("actions.previous", "Zurück")}
      </button>
      <span
        className={styles.paginationIndicator}
        data-testid="tracelink-pagination-status"
        role="status"
        aria-live="polite"
      >
        {t(
          "traceability.pageIndicator",
          "Seite {{page}} von {{totalPages}} · Verknüpfungen {{start}}–{{end}} von {{total}}",
          { page, totalPages, start: startRow, end: endRow, total: totalRows }
        )}
      </span>
      <button
        type="button"
        data-testid="tracelink-pagination-next"
        className="btn-secondary"
        disabled={page >= totalPages}
        onClick={() => onPageChange(page + 1)}
      >
        {t("actions.next", "Weiter")}
      </button>
    </div>
  );
}

/**
 * Determinate progress for the initial load (issue #2104).
 *
 * The link walk over a real workspace is 15 serial requests; showing
 * "1,500 / 7,063 Verknüpfungen" instead of a bare "Loading…" is what turns
 * the wait into feedback. `loaded` may exceed `total` for a moment when the
 * backend count changes mid-walk, hence the clamp.
 */
function LoadProgressPanel({
  loaded,
  total,
  t,
}: {
  loaded: number;
  total: number;
  t: TFunction;
}): JSX.Element {
  const safeTotal = Math.max(total, loaded, 1);
  const percent = Math.min(100, Math.round((loaded / safeTotal) * 100));
  // Hoisted per the house pattern (see `no-static-inline-style`): the rule
  // only reports an object literal directly inside the `style` attribute, and
  // the width is the one genuinely dynamic value on this element.
  const fillStyle: CSSProperties = { width: `${percent}%` };
  // The visible label is the accessible name: `aria-labelledby` names the
  // progressbar from the sibling instead of leaving it nameless.
  const labelId = "traceability-progress-label";
  return (
    <div data-testid="traceability-progress" className={styles.progressPanel}>
      <span id={labelId} className={styles.progressLabel}>
        {t("traceability.progressLabel", "Traceability wird geladen")}
      </span>
      <span className={styles.progressCount} data-testid="traceability-progress-count">
        {loaded} / {total}
      </span>
      <div
        role="progressbar"
        aria-labelledby={labelId}
        aria-valuemin={0}
        aria-valuemax={safeTotal}
        aria-valuenow={loaded}
        aria-valuetext={`${loaded} / ${total}`}
        data-testid="traceability-progress-bar"
        className={styles.progressTrack}
      >
        <div className={styles.progressFill} style={fillStyle} />
      </div>
    </div>
  );
}

export default function TraceabilityView(): JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { activeWorkspace, isLoadingWorkspace } = useWorkspace();
  // REQ-005: unified CreateTraceLinkDialog replaces the old inline form
  const {
    showCreateDialog,
    reloadKey,
    isExportingPdf,
    openCreateDialog,
    closeCreateDialog,
    handleCreated,
    exportPdf,
  } = useTraceabilityPageActions({ workspaceId: activeWorkspace?.id });
  const state = useTraceabilityData(activeWorkspace, isLoadingWorkspace, t, reloadKey);
  // #425/#2342: trace-link endpoints were plain text — not focusable, not
  // operable. The batched resolve already produced the editor route of every
  // endpoint (entity-id space, #414), so opening one is a plain navigation;
  // endpoints without a resolved route stay inert text.
  const handleOpenEndpoint = (route: string): void => {
    navigate(route);
  };
  // Impact-analysis artifact picker (REQ-L2-TE-019). Issue #184: the actual
  // reachability computation/rendering used to be duplicated here and on
  // the canonical `/impact` route — this panel now only pre-selects a
  // workspace-scoped artifact; the analysis is shown in the on-demand drawer
  // (Task 10) instead of navigating to `/impact` (see impact-preset.ts).
  const [impactArtifact, setImpactArtifact] = useState<string>("");
  // Task 10: the permanent right-hand Impact column is gone. The drawer is
  // mounted only while open; the preset carries the resolved impact data and
  // the trigger ref lets the focus trap return focus to the opening button.
  const [isImpactDrawerOpen, setImpactDrawerOpen] = useState(false);
  const [impactPreset, setImpactPreset] = useState<ImpactPreset | null>(null);
  const impactTriggerRef = useRef<HTMLButtonElement>(null);
  // REQ-005/#181: list-panel search + link-type filter (ListToolbar).
  const {
    listSearch,
    setListSearch,
    linkTypeFilter,
    setLinkTypeFilter,
    showUncoveredOnly,
    setShowUncoveredOnly,
    resetFilters,
  } = useTraceabilityFilters();
  // #413: "nicht abgedeckt" filter — swaps the link list for the list of
  // requirements without a verifying test.

  const filteredLinks = useFilteredTraceLinks(
    state.links,
    state.titles,
    listSearch,
    linkTypeFilter
  );
  const hasActiveListControls = Boolean(listSearch || linkTypeFilter);

  // -------------------------------------------------------------------------
  // Issue #2104 — bounded rendering.
  //
  // Only one page of the filtered set is rendered. The page slice is grouped
  // and ordered per page, so switching page *replaces* the rendered rows
  // instead of appending: the interactive-element count stays at ~215 no
  // matter how many links the workspace owns (measured baseline: 13,833
  // buttons for the demo workspace's 7,063 links).
  // -------------------------------------------------------------------------
  const [page, setPage] = useState(1);
  const [isPagePending, startPageTransition] = useTransition();

  const totalPages = Math.max(1, Math.ceil(filteredLinks.length / TRACEABILITY_PAGE_SIZE));
  // A page number from a longer previous result set (or from before the
  // progressive walk delivered more pages) must never point past the end.
  const currentPage = Math.min(page, totalPages);
  const pageStart = (currentPage - 1) * TRACEABILITY_PAGE_SIZE;
  const pageLinks = useMemo(
    () => filteredLinks.slice(pageStart, pageStart + TRACEABILITY_PAGE_SIZE),
    [filteredLinks, pageStart]
  );
  const pageGrouped = useMemo(() => groupByLinkType(pageLinks), [pageLinks]);
  const pageGroupKeys = useMemo(() => orderedGroupKeys(pageGrouped), [pageGrouped]);
  /** Per-link-type totals over the whole filtered set, for the group headers. */
  const totalsByLinkType = useMemo(() => {
    const totals: Record<string, number> = {};
    for (const link of filteredLinks) {
      const key = link.link_type || "other";
      totals[key] = (totals[key] ?? 0) + 1;
    }
    return totals;
  }, [filteredLinks]);

  /** Back to page 1 whenever the filtered set's origin changes. */
  useEffect(() => {
    setPage(1);
  }, [listSearch, linkTypeFilter]);

  const changePage = (next: number): void => {
    const clamped = Math.min(Math.max(1, next), totalPages);
    if (clamped === currentPage) return;
    startPageTransition(() => setPage(clamped));
  };

  // #413: verification coverage. `verifiedIds` holds Artifact ids (the link
  // endpoint id space); requirements are matched through their `artifact_id`.
  const verifiedIds = useMemo(() => collectVerifiedArtifactIds(state.links), [state.links]);
  const uncoveredRequirements = useMemo(
    () => state.requirements.filter((r) => !verifiedIds.has(r.artifact_id ?? r.id)),
    [state.requirements, verifiedIds]
  );

  const coveredLabel = t("traceability.verified", "verifiziert");
  const uncoveredLabel = t("traceability.notVerified", "kein Test");

  // V6 (triage 2026-11-10): level map for the requirement endpoints of the
  // trace rows. Keyed by the backing Artifact id — the endpoint id space — and
  // fed by the requirement response the coverage surface already loads, so the
  // badge costs no extra request. Rows without a resolved level (derived but
  // still `null`, ADR-005) are omitted rather than rendered as an empty chip.
  const requirementLevels = useMemo(() => {
    const map: Record<UUID, RequirementLevelInfo> = {};
    for (const requirement of state.requirements) {
      if (requirement.level == null && !requirement.tier_name) continue;
      map[requirement.artifact_id ?? requirement.id] = {
        level: requirement.level ?? null,
        tierName: requirement.tier_name ?? null,
      };
    }
    return map;
  }, [state.requirements]);

  // #184 / Task 10: resolve the preset from data already loaded here (titles
  // + artifacts). The preset handoff contract (impact-preset.ts) is preserved
  // so the canonical `/impact` route can still consume it, but opening the
  // analysis no longer performs a full-page navigation — it mounts the modal
  // drawer instead.
  function buildImpactPreset(id: string): ImpactPreset | null {
    if (!id) return null;
    const artifact = state.artifacts.find((a) => a.id === id);
    return {
      id,
      // #415: the title index is Artifact-id keyed now, so this resolves —
      // it used to always fall through to the shortened UUID, which is what
      // the impact tree then displayed as its root node.
      title: state.titles[id] ?? "",
      artifactType: artifact?.artifact_type ?? state.types[id] ?? "",
    };
  }

  /** Persist the preset handoff (defensive wrapper absorbs lockout/quota). */
  function storeImpactPreset(preset: ImpactPreset | null): void {
    if (!preset) return;
    try {
      safeSessionStorage.setItem(IMPACT_PRESET_STORAGE_KEY, JSON.stringify(preset));
    } catch {
      // `JSON.stringify` is the only remaining throwing surface here (the
      // wrapper absorbs lockout/quota) — same fallback as a lockout.
    }
  }

  /** The single trigger for the impact surface: opens the modal drawer. */
  function openImpactAnalysis(): void {
    const id = impactArtifact || state.artifacts[0]?.id || "";
    if (!impactArtifact && id) setImpactArtifact(id);
    const preset = buildImpactPreset(id);
    storeImpactPreset(preset);
    setImpactPreset(preset);
    setImpactDrawerOpen(true);
  }

  /** Refresh the drawer's data after the artifact selection changes. */
  function runImpactInDrawer(): void {
    const preset = buildImpactPreset(impactArtifact);
    storeImpactPreset(preset);
    setImpactPreset(preset);
  }

  // ---------------------------------------------------------------------------
  // Render
  // ---------------------------------------------------------------------------

  // Issue #2124: this route had **no** <h1> until the whole trace-link walk
  // had finished — the loading and error branches replaced the page instead of
  // only its body, so a screen reader entering /traceability lost the heading
  // outline's entry point exactly while the (pre-#2104: up to fifteen serial
  // round-trip) first load was running. Both branches now render the same
  // <PageHeader> as the settled page; only the body below it differs.
  if (state.isLoading) {
    return (
      <div data-testid="traceability-view">
        <PageHeader title={t("nav.traceability")} />
        {/* #2104: the initial load must never look frozen. The walk paints as
            soon as its first page arrives (then this panel is replaced by the
            determinate progress bar inside the list), so this is only the
            pre-first-page state. */}
        <div
          role="status"
          aria-live="polite"
          data-testid="traceability-loading"
          className={styles.loadingPanel}
        >
          <Spinner label={t("loading")} size="md" />
          <span className={styles.loadingText}>{t("loading")}</span>
        </div>
      </div>
    );
  }

  if (state.error) {
    return (
      <div data-testid="traceability-view">
        <PageHeader title={t("nav.traceability")} />
        <div role="alert" className={styles.errorPanel}>
          <p className={styles.errorText}>{state.error}</p>
        </div>
      </div>
    );
  }

  // REQ-L2-RF-006 / ch. 17 step 6: Trace Links is an explicit Split-View
  // candidate. Task 10 removed the standing Impact-Analysis "detail" pane:
  // it wasted ~40% of the viewport while empty. The list now owns the full
  // width and the Impact panel is mounted on demand inside the modal drawer.
  const resetListFilters = resetFilters;

  const coveragePanel = state.requirements.length > 0 && (
    <CoveragePanel
      requirements={state.requirements}
      uncoveredCount={uncoveredRequirements.length}
      showUncoveredOnly={showUncoveredOnly}
      onToggleUncovered={setShowUncoveredOnly}
      activeWorkspace={activeWorkspace}
      t={t}
    />
  );

  const uncoveredPanel = (
    <UncoveredRequirementsPanel
      requirements={state.requirements}
      uncoveredRequirements={uncoveredRequirements}
      showUncoveredOnly={showUncoveredOnly}
      onToggleUncovered={setShowUncoveredOnly}
      activeWorkspace={activeWorkspace}
      t={t}
    />
  );

  const linkListPanel = (
    <>
      <ListToolbar
        testIdPrefix="tracelink-list"
        searchValue={listSearch}
        onSearchChange={setListSearch}
        searchPlaceholder={t("editor.searchPlaceholder", "Search...")}
        filters={[
          {
            id: "link-type",
            allLabel: t("traceability.allLinkTypes", "Alle Verknüpfungstypen"),
            value: linkTypeFilter,
            options: LINK_TYPE_ORDER.map((lt) => ({ value: lt, label: getLinkTypeLabel(lt) })),
            onChange: setLinkTypeFilter,
          },
        ]}
        countLabel={
          hasActiveListControls
            ? t("editor.filteredCount", { shown: filteredLinks.length, total: state.links.length })
            : String(state.links.length)
        }
      />

      {/* #2104: determinate progress while the background walk is still
          running — the rows already delivered are rendered underneath, so
          this is additive feedback, not a blocker. */}
      {state.progress && state.progress.total > state.progress.loaded && (
        <LoadProgressPanel loaded={state.progress.loaded} total={state.progress.total} t={t} />
      )}

      {coveragePanel}

      {state.cycles.length > 0 && (
        <CycleWarningPanel cycles={state.cycles} titles={state.titles} t={t} />
      )}

      {state.links.length === 0 ? (
        // ch. 13.3: "there is nothing" — offer the create action.
        <EmptyState
          variant="empty"
          testId="traceability-empty"
          title={t("traceability.emptyTitle", "Noch keine Verknüpfungen")}
          description={t("traceability.empty")}
          actions={[
            {
              label: t("traceability.create"),
              prefixWithPlus: true,
              onClick: openCreateDialog,
              testId: "traceability-empty-create",
            },
          ]}
        />
      ) : filteredLinks.length === 0 ? (
        // ch. 13.3: "there is something, just not under this filter" — only
        // a filter/search reset, never a create action.
        <EmptyState
          variant="no-match"
          testId="traceability-no-match"
          onResetFilters={resetListFilters}
        />
      ) : (
        <>
          <div
            data-testid="traceability-list"
            className={styles.linkList}
            aria-busy={isPagePending || state.isEnriching || undefined}
            data-page={currentPage}
            data-rendered-rows={pageLinks.length}
          >
            {pageGroupKeys.map((linkType) => (
              <LinkTypeGroupSection
                key={linkType}
                linkType={linkType}
                links={pageGrouped[linkType]}
                totalCount={totalsByLinkType[linkType] ?? pageGrouped[linkType].length}
                titles={state.titles}
                types={state.types}
                routes={state.routes}
                verifiedIds={verifiedIds}
                levels={requirementLevels}
                coveredLabel={coveredLabel}
                uncoveredLabel={uncoveredLabel}
                onOpen={handleOpenEndpoint}
              />
            ))}
          </div>
          {filteredLinks.length > TRACEABILITY_PAGE_SIZE && (
            <TraceabilityPagination
              page={currentPage}
              totalPages={totalPages}
              totalRows={filteredLinks.length}
              startRow={pageStart + 1}
              endRow={pageStart + pageLinks.length}
              onPageChange={changePage}
              isPending={isPagePending}
              t={t}
            />
          )}
        </>
      )}
    </>
  );

  const listPanel = showUncoveredOnly ? uncoveredPanel : linkListPanel;

  // Existing ImpactDetailPanel content now lives inside the drawer (it used
  // to occupy the permanent right column). Its button refreshes the data
  // shown in the drawer; opening the drawer itself is the dedicated trigger
  // button above the split view.
  const impactPanelContent = (
    <ImpactDetailPanel
      artifacts={state.artifacts}
      titles={state.titles}
      impactArtifact={impactArtifact}
      onArtifactChange={setImpactArtifact}
      onOpen={runImpactInDrawer}
      t={t}
    />
  );

  return (
    <div data-testid="traceability-view" className={styles.page}>
      <PageHeader
        title={t("nav.traceability")}
        count={{ shown: state.links.length, total: Math.max(state.totalLinks, state.links.length) }}
        primaryAction={{
          label: t("traceability.create"),
          // #797: "+ New Trace Link", like every sibling list route — this
          // primary action was the only one rendering without the gesture
          // marker its own empty-state CTA already used.
          prefixWithPlus: true,
          onClick: openCreateDialog,
          disabled: !activeWorkspace,
          testId: "tracelink-create-btn",
        }}
        overflowActions={[
          {
            label: isExportingPdf ? "Exporting…" : "Export PDF",
            onClick: () => void exportPdf(),
            disabled: !activeWorkspace || isExportingPdf,
            testId: "export-pdf-btn",
          },
        ]}
      />

      {/* Task 10: the Impact analysis opens on demand — no standing column. */}
      <div className={styles.impactTriggerBar}>
        <button
          ref={impactTriggerRef}
          type="button"
          data-testid="impact-open-btn"
          className={`btn-primary ${styles.impactOpenBtn}`}
          onClick={openImpactAnalysis}
        >
          {t("traceability.impactRun")}
        </button>
      </div>

      <div className={styles.splitHost}>
        <SplitView list={listPanel} />
      </div>

      {isImpactDrawerOpen && (
        <ImpactDrawer
          preset={impactPreset}
          onClose={() => setImpactDrawerOpen(false)}
          triggerRef={impactTriggerRef}
        >
          {impactPanelContent}
        </ImpactDrawer>
      )}

      {/* REQ-005: unified CreateTraceLinkDialog (global mode — no fixed sourceId) */}
      {activeWorkspace && (
        <CreateTraceLinkDialog
          workspaceId={activeWorkspace.id}
          isOpen={showCreateDialog}
          onClose={closeCreateDialog}
          onCreated={handleCreated}
          defaultLinkType={(activeWorkspace.default_link_type as LinkType) || "derives-from"}
        />
      )}
    </div>
  );
}
