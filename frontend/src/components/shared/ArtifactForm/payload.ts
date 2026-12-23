/**
 * Payload contract for non-editable attributes (issue #886) and for the
 * write-only response envelopes of the artifact form (SPEC-reaction-rules).
 *
 * `backend/attribute_definitions/field_validation.py::validate_values`
 * documents the contract explicitly: a form renderer must OMIT non-editable
 * attributes from its payload, not merely render them disabled. The backend
 * rejects an UPDATE carrying a value for an `editable === false` attribute
 * with "is not editable and must not be sent in an update payload" — even when
 * the value equals the stored one, because the REST path never compares.
 *
 * That rejection is deliberately NOT enforced on create (same docstring): a
 * `required` + `editable === false` attribute would otherwise be unsatisfiable
 * by any caller. A create payload therefore still carries such a field; only
 * an update drops it.
 *
 * `editable === "system"` is server-owned (spec section 6: "ID, Status;
 * nie schreibbar") and is never a payload field at all — it is dropped in both
 * modes, exactly like the backend's own `payload_names` excludes it.
 *
 * `editable === "automation"` is server-DERIVED (SPEC-reaction-rules 6.4):
 * the backend rejects a client-supplied value on create *and* update
 * ("is derived automatically and cannot be set by a client"), so it is
 * dropped in both modes as well. Unlike `editable === false` there is no
 * create exemption to preserve: the value is never the client's to provide.
 */

import type { AttributeSpec } from "../../../api/attribute-definitions";
import type { RuleWarning } from "../../../types/common";
import type { ArtifactFormValues } from "./ArtifactForm";

/**
 * The one per-attribute omission rule of the payload contract.
 *
 * Shared by {@link stripNonEditableValues} (top-level values and the
 * `custom_fields` bag it owns) and {@link stripNonEditableCustomFields} (a
 * sibling `CustomFieldsEditor` draft), so the two cannot drift apart.
 */
function isOmitted(attribute: AttributeSpec, mode: "create" | "update"): boolean {
  return (
    attribute.editable === "system" ||
    attribute.editable === "automation" ||
    (mode === "update" && attribute.editable === false)
  );
}

/**
 * Return a copy of *values* without the attributes the backend's payload
 * contract forbids.
 *
 * The discrimination is per-field and driven by the definition metadata
 * (`editable`, `kind`) — never a static key list, which cannot know about a
 * dynamically-declared `editable: false` attribute.
 *
 * - update (`mode === "update"`): drops `editable === false` attributes.
 * - create (`mode === "create"`): keeps them (the backend accepts them, see
 *   the module docstring).
 * - both modes: drops `editable === "system"` and `editable === "automation"`
 *   attributes.
 *
 * `kind: "extended"` attributes live in the `custom_fields` bag, so they are
 * removed from there rather than from the top level.
 */
export function stripNonEditableValues(
  values: ArtifactFormValues,
  attributes: AttributeSpec[],
  mode: "create" | "update"
): ArtifactFormValues {
  const dropCore = new Set<string>();
  const dropExtended = new Set<string>();
  for (const attribute of attributes) {
    if (!isOmitted(attribute, mode)) continue;
    if (attribute.kind === "extended") dropExtended.add(attribute.name);
    else dropCore.add(attribute.name);
  }
  if (!dropCore.size && !dropExtended.size) return values;

  const next: ArtifactFormValues = {};
  for (const [key, value] of Object.entries(values)) {
    if (dropCore.has(key)) continue;
    next[key] = value;
  }

  const customFields = values.custom_fields;
  if (!dropExtended.size || !customFields) return next;

  next.custom_fields = stripNonEditableCustomFields(customFields, attributes, mode);
  return next;
}

/**
 * Filter a sibling `CustomFieldsEditor` draft against the resolved attribute
 * definition before it is written into a payload.
 *
 * Requirement/Need/TestCase adapters overwrite `patch.custom_fields` with the
 * editor's draft AFTER the shared form already stripped the payload: the draft
 * is seeded from `entity.custom_fields`, so an extended `editable:
 * "automation"` attribute would ride along on every save and be rejected
 * ("is derived automatically and cannot be set by a client") — the artifact
 * would become unsavable. Update-mode `editable === false` names are dropped
 * for the same reason {@link stripNonEditableValues} drops them.
 *
 * Only names the definition declares as `kind: "extended"` are candidates; an
 * ordinary custom-field key (or a core attribute echoed into the bag) is kept.
 */
export function stripNonEditableCustomFields(
  customFields: Record<string, unknown> | null | undefined,
  attributes: AttributeSpec[],
  mode: "create" | "update"
): Record<string, unknown> {
  const draft = customFields ?? {};
  const drop = new Set<string>();
  for (const attribute of attributes) {
    if (attribute.kind === "extended" && isOmitted(attribute, mode)) drop.add(attribute.name);
  }
  if (!drop.size) return draft;

  const next: Record<string, unknown> = {};
  let removed = false;
  for (const [key, value] of Object.entries(draft)) {
    if (drop.has(key)) {
      removed = true;
      continue;
    }
    next[key] = value;
  }
  return removed ? next : draft;
}

/**
 * Remove the write-only `warnings` envelope (SPEC-reaction-rules 6.4) from an
 * entity before it is cached, spread into form values or echoed into a
 * payload.
 *
 * The envelope is additive on a write response only and is never a stored
 * field. A cached entity that still carries it would be re-seeded into the
 * form on the next artifact switch and sent back on the following PATCH, which
 * the backend rejects as an unknown field. Returns the input object unchanged
 * (same identity) when there is nothing to strip, so memoized callers keep
 * their referential stability.
 */
export function withoutWriteWarnings<T extends object>(entity: T): T {
  if (!("warnings" in entity)) return entity;
  const next = { ...entity } as Record<string, unknown>;
  delete next.warnings;
  return next as T;
}

/**
 * Re-attach the write-only `warnings` envelope of a save response to the value
 * bag an adapter returns from `onSave` (SPEC-reaction-rules 6.4).
 *
 * {@link withoutWriteWarnings} strips the envelope from every entity before it
 * is cached, spread into initial values or echoed into a payload — that stays
 * true. But `onSave`'s return value is the ONLY channel through which the
 * shared form learns about the warnings: `splitSaveWarnings`
 * (`useArtifactFormState`) reads them off the response, routes them to the
 * banner and removes them again BEFORE the values are merged. An adapter that
 * returned only the mapped entity dropped them silently, so the banner could
 * never appear in production.
 *
 * The key therefore exists on this return value only, never on a cached
 * entity, a form value or a PATCH payload. Returns the input unchanged when
 * the write carried no warnings.
 */
export function withSaveWarnings(
  values: ArtifactFormValues,
  saved: { warnings?: RuleWarning[] }
): ArtifactFormValues {
  return saved.warnings?.length ? { ...values, warnings: saved.warnings } : values;
}
