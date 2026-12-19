/**
 * ARCH-L1-001 ReactFrontend — Document artifact API (Plan F F2-T8, ADR-026).
 *
 * Wraps the REST surface from F2-T5:
 *
 *   GET    /api/v1/documents/?workspace_id=[&include_outdated=true]
 *   GET    /api/v1/documents/{id}/
 *   GET    /api/v1/documents/{id}/view/       (chaptered reading object, R1)
 *   POST   /api/v1/documents/
 *   PATCH  /api/v1/documents/{id}/            (If-Match: "<version>")
 *   DELETE /api/v1/documents/{id}/            (optional change_reason)
 *   POST   /api/v1/documents/{id}/reactivate/
 *   GET    /api/v1/documents/{id}/transitions/
 *   POST   /api/v1/documents/{id}/transitions/
 *
 * The transitions pair is Document-specific rather than the generic
 * `workflow-transitions` wrapper's `transition()`: Document's POST guards the
 * **entity** version (`expected_version` / `If-Match`), not the
 * WorkflowItemState revision (ADR-026 §9), and its response carries the
 * serialized `document`. The request itself goes through the shared
 * `postWorkflowTransition` helper so the resource URL has one owner (P1.9).
 *
 * Query contract: `include_outdated` is the canonical list parameter that
 * reveals soft-deleted rows. The older `include_deleted` spelling is accepted
 * server-side as a deprecated alias and must not be sent by new callers.
 */

import { apiClient, getAllPages } from "./client";
import { postWorkflowTransition, type WorkflowTransitionResult } from "./workflow-transitions";
import type { CustomFields, Document, DocumentKind, DocumentReading, UUID } from "../types";
import { DOCUMENT_KINDS } from "../types/documents";

export interface DocumentCreatePayload {
  workspace_id: UUID;
  title: string;
  kind: DocumentKind;
  description?: string;
  body?: string;
  doc_date?: string | null;
  custom_fields?: CustomFields;
}

/**
 * PATCH payload. Only fields present are sent; `doc_date: null` clears the
 * stored date. Frozen fields (`frozen_fields`) must be omitted by the caller —
 * the service rejects any write that touches one with `409 FIELD_FROZEN`.
 */
export interface DocumentUpdatePayload {
  title?: string;
  kind?: DocumentKind;
  description?: string;
  body?: string;
  doc_date?: string | null;
  change_reason?: string;
  custom_fields?: CustomFields;
}

/**
 * Fields `updateField` may write one at a time (R5). A closed allowlist on
 * purpose: the caller sends exactly one key, and a name that is not editable
 * (a frozen field, `workspace_id`, `change_reason`, ...) has to be refused
 * instead of being trusted through a cast.
 */
const INLINE_EDITABLE_FIELDS = [
  "title",
  "kind",
  "description",
  "body",
  "doc_date",
  "custom_fields",
] as const;

export type DocumentInlineField = (typeof INLINE_EDITABLE_FIELDS)[number];

function isInlineEditableField(field: string): field is DocumentInlineField {
  return (INLINE_EDITABLE_FIELDS as readonly string[]).includes(field);
}

function expectString(field: DocumentInlineField, value: unknown): string {
  if (typeof value !== "string") throw new Error(`updateField: "${field}" expects a string`);
  return value;
}

/** One-key PATCH body for `updateField`; field name and value are checked. */
function inlineFieldPayload(field: DocumentInlineField, value: unknown): DocumentUpdatePayload {
  switch (field) {
    case "title":
      return { title: expectString(field, value) };
    case "kind": {
      const kind =
        typeof value === "string"
          ? DOCUMENT_KINDS.find((candidate) => candidate === value)
          : undefined;
      if (!kind) {
        throw new Error(`updateField: "${field}" expects one of ${DOCUMENT_KINDS.join(", ")}`);
      }
      return { kind };
    }
    case "description":
      return { description: expectString(field, value) };
    case "body":
      return { body: expectString(field, value) };
    case "doc_date":
      if (value !== null && typeof value !== "string") {
        throw new Error(`updateField: "${field}" expects an ISO date string or null`);
      }
      return { doc_date: value };
    case "custom_fields":
      if (typeof value !== "object" || value === null || Array.isArray(value)) {
        throw new Error(`updateField: "${field}" expects a custom-fields object`);
      }
      return { custom_fields: value as CustomFields };
    default: {
      const unreachable: never = field;
      throw new Error(`updateField: unsupported document field "${String(unreachable)}"`);
    }
  }
}

/** One move allowed from the document's current state. */
export interface DocumentAllowedTransition {
  target_state: string;
  requires_change_reason: boolean;
  signature_gate: boolean;
}

/** Response of `GET /api/v1/documents/{id}/transitions/`. */
export interface DocumentTransitionsResponse {
  current_state: string | null;
  /** The Document revision (the value to echo as `expected_version`). */
  version: number;
  workflow_version?: number;
  states: string[];
  allowed_transitions: DocumentAllowedTransition[];
  proposed_by?: string | null;
}

/** Response of `POST /api/v1/documents/{id}/transitions/`. */
export interface DocumentTransitionResult extends WorkflowTransitionResult {
  /** The Document revision after the transition. */
  version: number;
  document: Document;
}

export interface DocumentTransitionOptions {
  changeReason?: string;
  credential?: string;
  expectedVersion?: number;
}

export const documentsApi = {
  /**
   * Fetch every document of a workspace, following pagination links until
   * exhaustion (the list endpoint is paginated like every other artifact
   * list; `getList` alone would silently stop after page one).
   */
  listAll(workspaceId: UUID, includeDeleted = false): Promise<Document[]> {
    // The wire key is the canonical `include_outdated`; the TS parameter keeps
    // its historical name to avoid component churn. The deprecated
    // `include_deleted` alias is still accepted server-side (P2.1 / m-8).
    return getAllPages<Document>("/documents/", {
      workspace_id: workspaceId,
      ...(includeDeleted ? { include_outdated: "true" } : {}),
    });
  },

  get(id: UUID): Promise<Document> {
    return apiClient.get<Document>(`/documents/${id}/`);
  },

  /**
   * Fetch the chaptered reading object (R1/R2). Read-only: it carries the
   * document head, the per-field write verdicts and the Markdown body split
   * into numbered chapters — writing still goes through `update`.
   */
  readingView(id: UUID): Promise<DocumentReading> {
    return apiClient.get<DocumentReading>(`/documents/${id}/view/`);
  },

  create(payload: DocumentCreatePayload): Promise<Document> {
    return apiClient.post<Document>("/documents/", payload);
  },

  /**
   * PATCH a document. `expectedVersion` becomes the strong `If-Match`
   * precondition (KA-F-08): a stale value answers 412, while a stale body
   * `expected_version` answers 409. The UI forwards the version it rendered.
   */
  update(id: UUID, payload: DocumentUpdatePayload, expectedVersion?: number): Promise<Document> {
    return apiClient.patch<Document>(
      `/documents/${id}/`,
      payload,
      undefined,
      expectedVersion !== undefined ? { "If-Match": `"${expectedVersion}"` } : undefined
    );
  },

  /**
   * PATCH exactly **one** field, guarded by the strong `If-Match`
   * precondition (R5, plan 2026-11-15-document-view-on-document.md).
   *
   * Inline editing sends one field per request on purpose: the smallest
   * possible write means a lost race can only cost that one field, and the
   * 412 can be attributed to the field the user just touched. `expectedVersion`
   * is required (not optional like `update`) because an inline save without a
   * precondition would silently overwrite a concurrent edit — the exact
   * failure the reading view has to surface instead.
   */
  updateField(id: UUID, field: string, value: unknown, expectedVersion: number): Promise<Document> {
    if (!isInlineEditableField(field)) {
      throw new Error(`updateField: "${field}" is not an editable document field`);
    }
    return apiClient.patch<Document>(
      `/documents/${id}/`,
      inlineFieldPayload(field, value),
      undefined,
      { "If-Match": `"${expectedVersion}"` }
    );
  },

  /**
   * Soft-delete a document (G1.5 V2). The backend may require a
   * `change_reason` depending on the workspace preset.
   */
  delete(id: UUID, changeReason?: string): Promise<void> {
    return apiClient.delete(
      `/documents/${id}/`,
      changeReason ? { change_reason: changeReason } : undefined
    );
  },

  /** Undo a soft delete (G1.5 V5). */
  reactivate(id: UUID): Promise<{ document: Document }> {
    return apiClient.post<{ document: Document }>(`/documents/${id}/reactivate/`, {});
  },

  /** GET the current state and the moves allowed from it. */
  transitions(id: UUID): Promise<DocumentTransitionsResponse> {
    return apiClient.get<DocumentTransitionsResponse>(`/documents/${id}/transitions/`);
  },

  /**
   * POST a transition. The F-1 freeze, the F-5 re-open version bump and the
   * G-1…G-4 gates live in `DocumentService.transition_status`; this wrapper
   * only forwards the caller's input.
   */
  transition(
    id: UUID,
    targetState: string,
    options: DocumentTransitionOptions = {}
  ): Promise<DocumentTransitionResult> {
    return postWorkflowTransition<DocumentTransitionResult>("document", id, {
      target_state: targetState,
      change_reason: options.changeReason ?? "",
      credential: options.credential ?? "",
      ...(options.expectedVersion !== undefined
        ? { expected_version: options.expectedVersion }
        : {}),
    });
  },
};
