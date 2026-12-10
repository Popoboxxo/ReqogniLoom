/**
 * ARCH-L1-001 ReactFrontend — TraceLinks API.
 *
 * leaf_id: COMP-RF-003, COMP-RF-004
 * req_id:  REQ-L2-RF-006 (Traceability-Anzeige)
 *
 * Wraps /api/v1/tracelinks/ endpoints.
 */

import {
  apiClient,
  getAllPages,
  getAllPagesWithCount,
  getAllPagesWithProgress,
  getList,
} from "./client";
import type { PageWalkProgress } from "./client";
import type { TraceLink, PaginatedResponse, SimilarTraceLink, UUID } from "../types";

export type { PageWalkProgress } from "./client";

/** A single artifact reachable in an impact analysis (REQ-L2-TE-019). */
export interface ImpactNode {
  artifact_id: UUID;
  artifact_type: string;
  title: string;
  uid: string | null;
  link_type: string;
  depth: number;
  path: UUID[];
}

/** A single trace path between two artifacts (REQ-L2-TE-019). */
export interface TracePath {
  nodes: UUID[];
  length: number;
}

/** Cycle-detection result for a workspace (REQ-L2-TE-019). */
export interface CyclesResponse {
  cycles: UUID[][];
  count: number;
}

/**
 * Result of resolving one ``Artifact.id`` to its backing domain entity
 * (Task 3.2a/3.2b, REQ-L2-TE-019). Mirrors
 * `backend/rest_api/serializers.py::ResolvedArtifactSerializer` — see there
 * and `backend/traceability/service.py::resolve_artifacts` for the
 * tenant-isolation and "resolved: false is never an error" contract.
 */
export interface ResolvedArtifact {
  artifact_id: UUID;
  resolved: boolean;
  entity_type: string | null;
  entity_id: UUID | null;
  /**
   * Display label of the resolved row (issue #2344): its `title`, or `""` for
   * a type whose model has no title column (`MainGoal` carries `content`).
   * Rendering a trace target from this is what removed the per-artifact
   * detail request.
   */
  title?: string | null;
  /** Local readable key (`REQ-L1-007`) when the type has a `uid` column. */
  uid?: string | null;
}

/** Batch cap mirrored from `backend/traceability/service.py::RESOLVE_BATCH_LIMIT`. */
export const RESOLVE_BATCH_LIMIT = 200;

/**
 * Page size used when walking the full link set (issue #571). Mirrors
 * `max_page_size` of `backend/rest_api/serializers.py::TraceLinkPagination` —
 * requesting more is clamped there (the response echoes both the applied
 * `page_size` and `max_page_size`).
 */
export const TRACELINK_PAGE_SIZE = 500;

export type ImpactDirection = "outgoing" | "incoming" | "both";

export interface ImpactParams {
  direction?: ImpactDirection;
  maxDepth?: number;
  linkTypes?: string[];
  limit?: number;
}

export const tracelinksApi = {
  list(workspaceId: UUID): Promise<PaginatedResponse<TraceLink>> {
    return getList<TraceLink>("/tracelinks/", {
      workspace_id: workspaceId,
    });
  },

  /**
   * Fetch all TraceLinks for a workspace, following pagination links until
   * exhaustion (issue C — list() only returned the first page, capped at
   * PAGE_SIZE=25).
   *
   * Issue #571 (reopen): this loop is serial, so its round-trip count is
   * `count / page_size`. At the shared default of 100 a real workspace
   * (~1980 links) needed 20 back-to-back requests, and that pile-up — not any
   * single response — is what OOM-killed the backend worker. `/tracelinks/`
   * accepts up to `TRACELINK_PAGE_SIZE` per page (backend:
   * `rest_api/serializers.py::TraceLinkPagination`), which cuts it to 4.
   */
  async listAll(workspaceId: UUID): Promise<TraceLink[]> {
    return getAllPages<TraceLink>("/tracelinks/", {
      workspace_id: workspaceId,
      page_size: String(TRACELINK_PAGE_SIZE),
    });
  },

  /**
   * Fetch only the first page of a workspace's trace links (issue #2104).
   *
   * Used as the *first paint* source: a 100-row page answers in ~0.3 s where
   * the walk's 500-row page needs ~1.6 s (measured on the 7,063-link demo
   * workspace), so the traceability view can render rows instead of a spinner
   * that much earlier. The full walk (`listAllProgressively`) then supersedes
   * this page with the complete set.
   */
  listFirstPage(workspaceId: UUID, pageSize = 100): Promise<PaginatedResponse<TraceLink>> {
    return getList<TraceLink>("/tracelinks/", {
      workspace_id: workspaceId,
      page_size: String(pageSize),
    });
  },

  /**
   * Like `listAll`, but reports each arriving page (issue #2104).
   *
   * The traceability view has to paint its first page before the whole link
   * graph is in memory: on the demo workspace the walk is 15 serial requests
   * (~25-35 s), and waiting for all of them is what produced the reported
   * 25.9 s blank render. `onPage` is called with the merged rows so far plus
   * `{loaded, total, page}` so the caller can show determinate progress and
   * render the rows it already has.
   */
  async listAllProgressively(
    workspaceId: UUID,
    onPage?: (links: readonly TraceLink[], progress: PageWalkProgress) => void
  ): Promise<TraceLink[]> {
    return (
      await getAllPagesWithProgress<TraceLink>(
        "/tracelinks/",
        {
          workspace_id: workspaceId,
          page_size: String(TRACELINK_PAGE_SIZE),
        },
        onPage
      )
    ).results;
  },

  /**
   * Fetch every TraceLink of one artifact, walking all pages (AUD-045).
   *
   * `/tracelinks/` is paginated (backend `PAGE_SIZE` = 25), so reading only
   * the first page silently truncated the trace panel, the upstream/downstream
   * split, impact expansion and the ADR supersede lookup for any artifact
   * with more than one page of links. The `PaginatedResponse` envelope is
   * kept (with `next`/`previous` always `null`) so every existing consumer
   * still treats `results` as the complete link set.
   */
  async listForArtifact(
    workspaceId: UUID,
    artifactId: UUID
  ): Promise<PaginatedResponse<TraceLink>> {
    const { count, results } = await getAllPagesWithCount<TraceLink>("/tracelinks/", {
      workspace_id: workspaceId,
      artifact_id: artifactId,
      page_size: String(TRACELINK_PAGE_SIZE),
    });
    return { count, next: null, previous: null, results };
  },

  create(data: { source_id: UUID; target_id: UUID; link_type: string }): Promise<TraceLink> {
    return apiClient.post<TraceLink>("/tracelinks/", data);
  },

  delete(id: UUID): Promise<void> {
    return apiClient.delete(`/tracelinks/${id}/`);
  },

  /** Impact analysis: all artifacts reachable from an artifact (REQ-L2-TE-019). */
  impact(artifactId: UUID, params: ImpactParams = {}): Promise<ImpactNode[]> {
    const query = new URLSearchParams({ artifact_id: artifactId });
    if (params.direction) query.set("direction", params.direction);
    if (params.maxDepth != null) query.set("max_depth", String(params.maxDepth));
    if (params.limit != null) query.set("limit", String(params.limit));
    if (params.linkTypes && params.linkTypes.length > 0) {
      query.set("link_types", params.linkTypes.join(","));
    }
    return apiClient.get<ImpactNode[]>(`/tracelinks/impact/?${query.toString()}`);
  },

  /** Shortest path(s) between two artifacts (REQ-L2-TE-019). */
  path(sourceId: UUID, targetId: UUID, maxDepth?: number): Promise<TracePath[]> {
    const query = new URLSearchParams({
      source_id: sourceId,
      target_id: targetId,
    });
    if (maxDepth != null) query.set("max_depth", String(maxDepth));
    return apiClient.get<TracePath[]>(`/tracelinks/path/?${query.toString()}`);
  },

  /** Cycles detected in a workspace trace graph (REQ-L2-TE-019). */
  cycles(workspaceId: UUID): Promise<CyclesResponse> {
    return apiClient.get<CyclesResponse>(`/tracelinks/cycles/?workspace_id=${workspaceId}`);
  },

  /**
   * REQ-L2-VS-004: fetch the top-N trace links most similar to the given one
   * by semantic (cosine) similarity over pgvector embeddings. The backend
   * returns 400 when the link has no embedding yet and 503 when pgvector is
   * unavailable — callers should surface these.
   */
  getSimilar(tracelinkId: UUID, limit = 10): Promise<SimilarTraceLink[]> {
    return apiClient.get<SimilarTraceLink[]>(
      `/tracelinks/similar/?tracelink_id=${tracelinkId}&limit=${limit}`
    );
  },
};
