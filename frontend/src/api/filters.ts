/**
 * ARCH-L1-001 ReactFrontend — exchangeable filter language (issue #2224).
 *
 * Thin wrapper over the three filter routes. The UI never parses an expression
 * itself and never builds a query: it sends the text, renders the server's
 * dialect/capability document and displays the typed issues (code + position)
 * the server returns. That keeps a language swap a server-side concern.
 *
 *   GET  /filters/dialects/                 → registered languages
 *   GET  /filters/capabilities/?workspace_id=&item_type=
 *   POST /filters/validate/                 → {valid, issues}
 */
import { apiClient } from "./client";

/** One registered dialect as the registry reports it. */
export interface FilterDialect {
  id: string;
  label: string;
  status: "default" | "available";
}

export interface FilterDialectsResponse {
  dialects: FilterDialect[];
  default: string;
}

/**
 * One suggested right-hand-side value for a field.
 *
 * Advisory only: the server's parser and compiler stay the authority, so a
 * stale suggestion can never widen what a filter reaches.
 */
export interface FilterValueSuggestion {
  /** Literal to insert into the expression (the editor adds the quotes). */
  value: string;
  label: string;
  /** Underlying id for actor values; absent for enums and workflow states. */
  id?: string;
  /** Other spellings the server resolves to the same entry (username, e-mail). */
  aliases?: string[];
}

/** One filterable field (name/type/kind + the operators it supports). */
export interface FilterCapabilityField {
  name: string;
  type: string;
  kind: string;
  operators: string[];
  /** Workflow states, enum options, boolean literals or the actor set. */
  values?: FilterValueSuggestion[];
}

export interface FilterLimits {
  max_expression_length: number;
  max_depth: number;
  max_terms: number;
}

export interface FilterCapabilities {
  item_type: string;
  dialect: string;
  dialects: FilterDialect[];
  fields: FilterCapabilityField[];
  limits: FilterLimits;
}

/** One structured rejection; `position` is a 0-based character offset. */
export interface FilterIssue {
  code: string;
  message: string;
  position: number;
  length: number;
}

export interface FilterValidationResult {
  valid: boolean;
  issues: FilterIssue[];
}

const BASE = "/filters";

export const filtersApi = {
  dialects(): Promise<FilterDialectsResponse> {
    return apiClient.get<FilterDialectsResponse>(`${BASE}/dialects/`);
  },

  capabilities(workspaceId: string, itemType: string) {
    const query = new URLSearchParams({
      workspace_id: workspaceId,
      item_type: itemType,
    }).toString();
    return apiClient.get<FilterCapabilities>(`${BASE}/capabilities/?${query}`);
  },

  validate(
    workspaceId: string,
    expression: string,
    itemType: string,
    dialect?: string
  ): Promise<FilterValidationResult> {
    return apiClient.post<FilterValidationResult>(`${BASE}/validate/`, {
      workspace_id: workspaceId,
      item_type: itemType,
      filter: expression,
      ...(dialect ? { dialect } : {}),
    });
  },
};
