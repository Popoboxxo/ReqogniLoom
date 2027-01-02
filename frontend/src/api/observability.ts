/**
 * Observability API (Issue #2752).
 * Read-only endpoints for graph/context/derivation/search observability.
 */

import { apiClient } from "./client";
import type { UUID } from "../types";

export interface ContextNodeDto {
  artifact_id: string;
  artifact_type: string;
  title: string;
  uid: string | null;
  link_type: string;
  depth: number;
}

export interface SoftEdgeDto {
  artifact_id: string;
  artifact_type: string;
  title: string;
  uid: string | null;
  edge_kind: string;
  origin: string;
  confidence: number;
  evidence: Record<string, unknown>;
}

export interface ArtifactContextResponse {
  artifact: { artifact_id: string; artifact_type: string; workspace_id: string };
  upstream: ContextNodeDto[];
  downstream: ContextNodeDto[];
  semantic: SoftEdgeDto[];
  open_risks: Array<Record<string, unknown> & { id: string }>;
  open_issues: Array<Record<string, unknown> & { id: string }>;
  stale: boolean;
  generated_at: string | null;
  truncated: boolean;
}

export interface ContextGraphEdgeDto {
  id: string;
  source_id: string;
  target_id: string;
  source_title: string;
  source_type: string;
  target_title: string;
  target_type: string;
  edge_kind: string;
  origin: string;
  confidence: number;
  evidence: Record<string, unknown>;
  generator: string;
  generated_at: string | null;
}

export interface WorkspaceContextGraphEdgesResponse {
  workspace_id: string;
  edges: ContextGraphEdgeDto[];
  count: number;
  total: number;
  truncated: boolean;
  generated_at: string;
}

export interface ObservabilitySummary {
  workspace_id: string;
  generated_at: string;
  context_graph: {
    available: boolean;
    enabled?: boolean | null;
    stale?: boolean;
    node_count?: number | null;
    edge_count?: number | null;
    last_projected_at?: string | null;
    last_refresh_at?: string | null;
    last_error?: string;
    enabled_generators?: string[];
    limited?: boolean;
    error?: string;
  };
  memory: {
    available: boolean;
    total_entries: number;
    by_scope: Record<string, number>;
    by_level: Record<string, number>;
    last_entry_at: string | null;
  };
  derivation: Record<string, unknown> & { available: boolean; limited?: boolean; reason?: string; error?: string };
  trace: {
    available: boolean;
    total_links: number;
    by_link_type: Record<string, number>;
  };
  warnings: Array<{ code: string; message: string }>;
}

export const observabilityApi = {
  getArtifactContext(artifactId: UUID, params?: { depth?: number; max_nodes?: number; include?: string[] }): Promise<ArtifactContextResponse> {
    const q = new URLSearchParams();
    if (params?.depth != null) q.set("depth", String(params.depth));
    if (params?.max_nodes != null) q.set("max_nodes", String(params.max_nodes));
    if (params?.include?.length) q.set("include", params.include.join(","));
    const suffix = q.toString() ? `?${q.toString()}` : "";
    return apiClient.get<ArtifactContextResponse>(`/artifacts/${artifactId}/context/${suffix}`);
  },

  getWorkspaceContextGraphEdges(workspaceId: UUID, limit = 200): Promise<WorkspaceContextGraphEdgesResponse> {
    return apiClient.get<WorkspaceContextGraphEdgesResponse>(
      `/workspaces/${workspaceId}/context-graph/edges/?limit=${limit}`
    );
  },

  getWorkspaceSummary(workspaceId: UUID): Promise<ObservabilitySummary> {
    return apiClient.get<ObservabilitySummary>(`/workspaces/${workspaceId}/observability/`);
  },
};
