/**
 * ARCH-L1-001 ReactFrontend — the seven document kinds, one source of truth
 * (Plan F F2-T8, ADR-026; frontend code-health plan P2).
 *
 * `KIND_LABEL_KEY` existed verbatim in four files (`Documents`, `DocumentForm`,
 * `DocumentList`, `DocumentReadingView`). It is MOVED here, not copied: a new
 * kind or a changed label key is edited in exactly one place. The option list
 * is derived from `DOCUMENT_KINDS` (the backend's declaration order), so every
 * kind `<select>` renders the kinds in API order and the map can not drift.
 */

import { DOCUMENT_KINDS } from "../../types";
import type { DocumentKind } from "../../types";

/** i18n label key per document kind (`documents.kinds.*`). */
export const KIND_LABEL_KEY: Record<DocumentKind, string> = {
  Spec: "documents.kinds.spec",
  Plan: "documents.kinds.plan",
  AuditReport: "documents.kinds.auditReport",
  Review: "documents.kinds.review",
  Conclusion: "documents.kinds.conclusion",
  Concept: "documents.kinds.concept",
  Guide: "documents.kinds.guide",
};

/**
 * `<option>` source of the kind selects — `DOCUMENT_KINDS` order, label key
 * resolved from the single map above.
 */
export const DOCUMENT_KIND_OPTIONS: ReadonlyArray<{
  value: DocumentKind;
  labelKey: string;
}> = DOCUMENT_KINDS.map((kind) => ({
  value: kind,
  labelKey: KIND_LABEL_KEY[kind],
}));
