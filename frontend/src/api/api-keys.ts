/**
 * ARCH-L1-001 ReactFrontend — API Keys API.
 *
 * leaf_id: COMP-RF-006 (UserProfileSettings — Personal Access Token management)
 * req_id:  REQ-L2-RF-027, REQ-L3-AT001-003 (API key lifecycle: create / list / revoke)
 *
 * Wraps /api/v1/api-keys/ endpoints (ApiKeyViewSet).
 * Keys are scoped to the authenticated user; the plaintext key is returned
 * exactly ONCE on create and can never be retrieved again.
 *
 * Issue #2501: the backend contract (rest_api/api_key_serializers.py) grew a
 * principal/scope/workspace-fence/tool-group/capture surface. Metadata is
 * optional-typed because an older server may omit the new fields; the create
 * payload only sends what the caller actually set.
 */

import { apiClient, normalizeApiUrl } from "./client";
import { ApiRequestError } from "./errors";
import type { PaginatedResponse, UUID } from "../types";

/** Who a key acts as: a human user or an agent principal. */
export type ApiKeyPrincipalType = "user" | "agent";

/**
 * Capability tier of a key. `read`/`write` are the legacy aliases the backend
 * still accepts (normalised to `read_only`/`author`).
 */
export type ApiKeyScope = "read_only" | "author" | "admin" | "read" | "write";

export interface ApiKeyMetadata {
  id: UUID;
  name: string;
  created_at: string | null;
  last_used_at: string | null;
  revoked: boolean;
  /** Optional expiry (Plan E / WP E3.8); `null` = no expiry. */
  expires_at?: string | null;
  // -- #2501: optional so an older server's payload still type-checks --------
  principal_type?: ApiKeyPrincipalType;
  /** Display label of the agent principal (empty for user keys). */
  agent_label?: string;
  scope?: ApiKeyScope | null;
  /** MCP tool-group prefixes advertised to this key (empty = all). */
  tool_groups?: string[];
  /** Workspace fence of an agent key (empty = global). */
  workspace_ids?: UUID[];
  /** ADR-032 capture right. */
  capture_enabled?: boolean;
  /** Server-computed: the key's expiry has passed. */
  expired?: boolean;
}

export interface ApiKeyCreateResult {
  id: UUID;
  name: string;
  /** Shown exactly once — never persisted or retrievable again. */
  plaintext: string;
  warning: string;
}

/** Caller-supplied fields of a new key (#2501). */
export interface ApiKeyCreateInput {
  name: string;
  /** ISO-8601; omitted/null = no expiry. */
  expiresAt?: string | null;
  principalType?: ApiKeyPrincipalType;
  scope?: ApiKeyScope | null;
  /** Agent keys require at least one workspace. */
  workspaceIds?: UUID[];
  /** MCP tool-group prefixes; empty = every group. */
  toolGroups?: string[];
  /** Display label of the agent principal. */
  agentLabel?: string;
  /** ADR-032: grant the 'capture' right. */
  captureEnabled?: boolean;
}

export const apiKeysApi = {
  /**
   * GET /api/v1/api-keys/ — metadata-only listing of the caller's keys.
   *
   * INT-05 (AUD-2026-09-074): the endpoint now paginates, so the body is the
   * standard `{count, next, ..., results}` envelope. The first request asks for
   * the ceiling (`page_size=100`), and every `next` page is followed as well
   * (M-336): a user holding more than 100 keys used to see a silently
   * truncated list. A bare array (older backend in the deprecation window, or
   * a stub) is returned as-is.
   */
  async list(): Promise<ApiKeyMetadata[]> {
    const first = await apiClient.get<PaginatedResponse<ApiKeyMetadata> | ApiKeyMetadata[]>(
      "/api-keys/?page_size=100"
    );
    if (Array.isArray(first)) return first;

    const keys = [...first.results];
    // Guard against a malformed backend returning a self-referencing `next`.
    const seenUrls = new Set<string>();
    let nextUrl: string | null = first.next;
    while (nextUrl) {
      const normalizedNext = normalizeApiUrl(nextUrl);
      if (seenUrls.has(normalizedNext)) break;
      seenUrls.add(normalizedNext);
      const page: PaginatedResponse<ApiKeyMetadata> =
        await apiClient.get<PaginatedResponse<ApiKeyMetadata>>(normalizedNext);
      keys.push(...page.results);
      nextUrl = page.next;
    }
    return keys;
  },

  /**
   * POST /api/v1/api-keys/ — create a key; plaintext returned once.
   *
   * Sends snake_case keys and omits every empty/undefined value, so a plain
   * name-only call is byte-identical to the pre-#2501 body.
   */
  create(input: ApiKeyCreateInput): Promise<ApiKeyCreateResult> {
    const body: Record<string, unknown> = { name: input.name };
    if (input.expiresAt) body.expires_at = input.expiresAt;
    if (input.principalType) body.principal_type = input.principalType;
    if (input.scope) body.scope = input.scope;
    if (input.workspaceIds && input.workspaceIds.length > 0) {
      body.workspace_ids = input.workspaceIds;
    }
    if (input.toolGroups && input.toolGroups.length > 0) body.tool_groups = input.toolGroups;
    if (input.agentLabel) body.agent_label = input.agentLabel;
    if (input.captureEnabled !== undefined) body.capture_enabled = input.captureEnabled;
    return apiClient.post<ApiKeyCreateResult>("/api-keys/", body);
  },

  /**
   * PATCH /api/v1/api-keys/<id>/ — toggle the ADR-032 capture right.
   *
   * `capture_enabled` is the only mutable property after issuance (#2456);
   * name/scope/workspace fence are issuance decisions and revocation has its
   * own DELETE.
   */
  updateCapture(id: UUID, enabled: boolean): Promise<ApiKeyMetadata> {
    return apiClient.patch<ApiKeyMetadata>(`/api-keys/${id}/`, { capture_enabled: enabled });
  },

  /** DELETE /api/v1/api-keys/<id>/ — revoke a key (effective immediately). */
  revoke(id: UUID): Promise<void> {
    return apiClient.delete(`/api-keys/${id}/`);
  },

  /**
   * POST /api/v1/api-keys/purge-revoked/ — delete the caller's revoked keys.
   *
   * Revoking is the soft, audited step; this clears the dead rows the list
   * keeps forever (and that made the active-key cap error unexplainable). Only
   * `revoked_at`-set rows of the caller are removed — active keys survive.
   */
  purgeRevoked(): Promise<{ deleted: number }> {
    return apiClient.post<{ deleted: number }>("/api-keys/purge-revoked/", {});
  },
};

/** One key that occupies a slot against the active-key cap (backend #2463). */
export interface ApiKeyLimitOccupant {
  id?: string;
  name?: string | null;
  created_at?: string | null;
  last_used_at?: string | null;
}

/** The active-key cap and the keys currently holding its slots. */
export interface ApiKeyLimit {
  limit: number;
  activeKeys: ApiKeyLimitOccupant[];
}

/**
 * Recognise the backend's "User already has the maximum of N active API keys."
 * 400 (`ApiKeyLimitError`, backend #2463).
 *
 * The view already names the blocking keys in `details[field=keys].active_keys`
 * next to the limit in the message, but the generic error path reduced that to
 * one sentence — a capped caller saw "maximum of 10" without learning WHICH
 * keys hold the slots, while those keys can sit far down a revoked-first list.
 * Returns null for every other failure so callers keep the plain error text.
 */
export function parseApiKeyLimitError(err: unknown): ApiKeyLimit | null {
  if (!(err instanceof ApiRequestError) || err.status !== 400) return null;
  const detail = err.details.find((entry) => entry.field === "keys");
  if (!detail) return null;
  const raw = detail.active_keys;
  if (!Array.isArray(raw)) return null;
  const activeKeys = raw.filter(
    (entry): entry is ApiKeyLimitOccupant => entry !== null && typeof entry === "object"
  );
  const limitMatch = /maximum of (\d+) active/i.exec(err.message);
  return {
    limit: limitMatch ? Number(limitMatch[1]) : activeKeys.length,
    activeKeys,
  };
}
