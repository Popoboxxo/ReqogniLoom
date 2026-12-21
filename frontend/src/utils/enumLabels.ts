/**
 * Single source of truth for "raw enum value -> translated label" (issue #2116).
 *
 * Background
 * ----------
 * The backend sends machine values (`draft`, `derived_allocation`, `1`,
 * `Functional`, `SyReq`) and — for definition-driven form controls — the
 * *definition* also ships option labels. Those labels are generated from the
 * Django `choices` label (see
 * `backend/attribute_definitions/management/commands/bootstrap_attribute_definitions.py::
 * _options_from_choices`), which copies one English label into BOTH the `de`
 * and the `en` slot. A German workspace therefore rendered
 * "Derived from hierarchy" / "Manually overridden" verbatim, and `REQ_CATEGORY_OPTIONS`
 * (whose labels intentionally default to the raw value) rendered
 * "functional"/"non-functional" in the category picker.
 *
 * Issue #2116 measured the leak in the beta.8 UI audit:
 *   - statuses: `Draft`, `In Review`, `In Progress`, `Open`
 *   - the requirement form: `Unbekannter Wert: 1`,
 *     `Unbekannter Wert: derived_allocation`, `Derived from hierarchy`,
 *     `Manually overridden`
 *   - the requirement detail/head: raw `draft`
 *   - a missing key: `Missing translation key "categories.Functional"`
 *
 * One registry, one resolver
 * --------------------------
 * Every enum domain is described ONCE here as `value -> i18n key`. Renderers
 * (`EnumSelect`, the read-only display engine, the artifact lists,
 * `StatusBadge`, `getWorkflowStatusLabel`) all resolve through `enumLabel`, so
 * a new value is added in exactly one place and can never be labelled with a
 * second, competing mapping.
 *
 * Fail-loud
 * ---------
 * Every value this issue enumerates has a key, so a known value can never
 * reach the DOM as a raw token. A value the registry does NOT know (a
 * workspace-defined state, a hand-edited free `CharField`) is reported once per
 * `domain:value` with a development-only `console.warn` and rendered
 * unchanged — silently re-spelling data would hide the gap instead of making
 * it visible to the next developer. `isKnownEnumValue` /
 * `registeredEnumValues` let the guard test assert the registry stays complete.
 */

import type { TFunction } from "i18next";

/** Enum domains whose values the UI renders as translated labels. */
export type EnumDomain =
  | "category"
  | "level"
  | "level_source"
  | "requirement_type"
  | "verification_method"
  | "workflow_status";

/**
 * Per-domain value -> i18n key. Keys of the record are the *lowercased* wire
 * value: `Requirement.category` is a free `CharField` and older rows carry
 * `Functional` while the current vocabulary emits `functional` (see
 * `types/requirement.ts::REQ_CATEGORIES`), and workflow definitions are
 * workspace-editable, so matching case-insensitively is the only stable
 * contract. Where one domain has several spellings for the same state
 * (`in_review` / `In Review`) each spelling gets its own entry.
 */
const ENUM_LABEL_KEYS: Record<EnumDomain, Record<string, string>> = {
  /** Requirement category (REQ-L2-RF-001, `types/requirement.ts`). */
  category: {
    functional: "categories.functional",
    "non-functional": "categories.non-functional",
    api: "categories.api",
    "ui-ux": "categories.ui-ux",
    data: "categories.data",
    integration: "categories.integration",
    test: "categories.test",
    stakeholder: "categories.stakeholder",
  },

  /** `Requirement.level` — the derived V-model/hierarchy level (ADR-005). */
  level: {
    "1": "reqLevel.L1",
    "2": "reqLevel.L2",
    "3": "reqLevel.L3",
    "4": "reqLevel.L4",
  },

  /**
   * `Requirement.level_source` — provenance of `level` (#1289). The model's
   * `choices` also carry `derived_allocation`/`derived_hierarchy`/
   * `derived_type`/`unresolved`, which older published definitions miss
   * (#2116: "Unbekannter Wert: derived_allocation").
   */
  level_source: {
    derived: "reqLevel.derived",
    manual: "reqLevel.manual",
    derived_allocation: "reqLevel.derivedAllocation",
    derived_hierarchy: "reqLevel.derivedHierarchy",
    derived_type: "reqLevel.derivedType",
    unresolved: "reqLevel.unresolved",
  },

  /** `Requirement.type` (REQ-L3-RF003-005). */
  requirement_type: {
    streq: "reqType.StReq",
    syreq: "reqType.SyReq",
    usecase: "reqType.UseCase",
    featurereq: "reqType.FeatureReq",
    swreq: "reqType.SWReq",
    hwreq: "reqType.HWReq",
  },

  /** `Requirement.verification_method` (IEEE 29148). */
  verification_method: {
    test: "verificationMethod.Test",
    review: "verificationMethod.Review",
    analysis: "verificationMethod.Analysis",
    inspection: "verificationMethod.Inspection",
    demonstration: "verificationMethod.Demonstration",
  },

  /**
   * Workflow states. Every entity type has its own vocabulary
   * (`backend/workflow/definition_store.py`) and workspaces may edit it.
   * The registry covers the canonical machine tokens (and their Title-Case
   * spellings); values the definitions author in German (`Entwurf`,
   * `Freigegeben`, `Archiviert`) are handled by `PASS_THROUGH_VALUES` instead,
   * so a Goal's state name stays what its workflow definition says.
   * English labels are byte-identical to what `humanizeStatus` produced before
   * this module existed, so an `en` UI is unchanged.
   */
  workflow_status: {
    proposed: "workflowStatus.proposed",
    draft: "workflowStatus.draft",
    open: "workflowStatus.open",
    identified: "workflowStatus.identified",
    submitted: "workflowStatus.submitted",
    ready: "workflowStatus.ready",
    in_progress: "workflowStatus.inProgress",
    "in progress": "workflowStatus.inProgress",
    in_review: "workflowStatus.inReview",
    "in review": "workflowStatus.inReview",
    review: "workflowStatus.inReview",
    under_review: "workflowStatus.underReview",
    "under review": "workflowStatus.underReview",
    monitored: "workflowStatus.monitored",
    approved: "workflowStatus.approved",
    accepted: "workflowStatus.accepted",
    mitigated: "workflowStatus.mitigated",
    resolved: "workflowStatus.resolved",
    implemented: "workflowStatus.implemented",
    verified: "workflowStatus.verified",
    done: "workflowStatus.done",
    closed: "workflowStatus.closed",
    rejected: "workflowStatus.rejected",
    wontfix: "workflowStatus.wontFix",
    "won't fix": "workflowStatus.wontFix",
    superseded: "workflowStatus.superseded",
    outdated: "workflowStatus.outdated",
    archived: "workflowStatus.archived",
    deprecated: "workflowStatus.deprecated",
    deleted: "workflowStatus.deleted",
    // Issue #2592: the interview lifecycle's terminal states. Without these the
    // badge/transition menu fell back to the English humanized form
    // ("Completed"/"Abandoned") in a German UI.
    completed: "workflowStatus.completed",
    abandoned: "workflowStatus.abandoned",
  },
};

/**
 * Attribute name -> domain. Definition-driven renderers only receive the
 * attribute, not a domain, so this is the single place the mapping lives.
 *
 * `type` is the Requirement's `SyReq`-style classification; no other item type
 * uses `type` for an enum whose values are `reqType.*` keys, and an unmapped
 * attribute simply keeps its definition-supplied option labels.
 */
const ATTRIBUTE_ENUM_DOMAINS: Record<string, EnumDomain> = {
  category: "category",
  level: "level",
  level_source: "level_source",
  type: "requirement_type",
  verification_method: "verification_method",
};

/** The enum domain an attribute name belongs to, or `null` when it has none. */
export function enumDomainForAttribute(name: string): EnumDomain | null {
  return ATTRIBUTE_ENUM_DOMAINS[name] ?? null;
}

/** Normalise any wire representation (string, number) to a lookup token. */
export function normalizeEnumValue(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  // `Requirement.level` is a JSON number (`1`) while the definition's option
  // values are strings (`"1"`) — #2116's "Unbekannter Wert: 1" came from
  // comparing them with `===` instead of normalising first.
  const raw = String(value).trim();
  return raw === "" ? null : raw;
}

/** `derived_allocation` -> "Derived Allocation"; `in review` -> "In Review". */
export function humanizeEnumValue(raw: string): string {
  return raw
    .split(/[\s_-]+/)
    .filter(Boolean)
    .map((word) => word[0]!.toUpperCase() + word.slice(1))
    .join(" ");
}

/**
 * Values that are authored in German by the workflow definitions themselves.
 *
 * `backend/workflow/definition_store.py` ships the Goal state machine with
 * German names (`Entwurf`/`Freigegeben`/`Archiviert`) — they are admin-visible
 * state NAMES, not machine tokens, and a workspace may add its own. They are
 * rendered verbatim in both languages (which is also what happened before this
 * module existed), so they are "known" without being translated — and without
 * tripping the unknown-value warning on every Goals page.
 */
const PASS_THROUGH_VALUES: Record<EnumDomain, ReadonlySet<string>> = {
  category: new Set(),
  level: new Set(),
  level_source: new Set(),
  requirement_type: new Set(),
  verification_method: new Set(),
  workflow_status: new Set(["entwurf", "freigegeben", "archiviert"]),
};

/** `domain:value` pairs already reported, so a render loop warns once. */
const reportedUnknown = new Set<string>();

/** Dev-only, once-per-value diagnostic for an unmapped enum value. */
function reportUnknownEnumValue(domain: EnumDomain, raw: string): void {
  if (!import.meta.env.DEV) return;
  const id = `${domain}:${raw.toLowerCase()}`;
  if (reportedUnknown.has(id)) return;
  reportedUnknown.add(id);
  console.warn(
    `[enumLabels] Unknown ${domain} value "${raw}" — no label key registered in ` +
      `utils/enumLabels.ts; rendering the value unchanged (#2116).`
  );
}

/** Test-only: forget which unknown values were already reported. */
export function resetUnknownEnumValueReports(): void {
  reportedUnknown.clear();
}

/**
 * Translated label for `value` in `domain`, or `null` when the value is empty
 * or the domain has no key for it (the caller keeps its own fallback).
 */
export function enumLabelOrNull(t: TFunction, domain: EnumDomain, value: unknown): string | null {
  const raw = normalizeEnumValue(value);
  if (raw === null) return null;
  const key = ENUM_LABEL_KEYS[domain][raw.toLowerCase()];
  if (key) return t(key);
  if (PASS_THROUGH_VALUES[domain].has(raw.toLowerCase())) return raw;
  return null;
}

/**
 * Translated label for `value` in `domain`.
 *
 * The fail-loud half of this module: every value the issue enumerates has a
 * key, so a registered value never reaches the DOM raw. A value the registry
 * does not know (a workspace-defined state, a hand-edited `CharField`) is
 * reported once per `domain:value` in development and rendered unchanged —
 * silently re-spelling user or workspace data would hide the gap instead of
 * surfacing it. Returns `""` for an empty value so callers can render "unset"
 * without a second check.
 */
export function enumLabel(t: TFunction, domain: EnumDomain, value: unknown): string {
  const raw = normalizeEnumValue(value);
  if (raw === null) return "";
  const key = ENUM_LABEL_KEYS[domain][raw.toLowerCase()];
  if (key) return t(key);
  if (PASS_THROUGH_VALUES[domain].has(raw.toLowerCase())) return raw;
  reportUnknownEnumValue(domain, raw);
  return raw;
}

/** `true` when `domain` has a registered label for `value`. */
export function isKnownEnumValue(domain: EnumDomain, value: unknown): boolean {
  const raw = normalizeEnumValue(value);
  if (raw === null) return false;
  const token = raw.toLowerCase();
  return ENUM_LABEL_KEYS[domain][token] !== undefined || PASS_THROUGH_VALUES[domain].has(token);
}

/** The subset of an `AttributeOption` this module needs. */
export interface EnumOptionLike {
  value: string;
  label_de?: string;
  label_en?: string;
}

/**
 * The label for one DEFINITION option, resolved the way every renderer should.
 *
 * Order: shared registry -> the definition's localized label -> the raw value.
 * `label_de` is unreliable on its own — the backend copies one English
 * `choices` label into both slots (`"Derived from hierarchy"` in a German
 * form, #2116) — so the registry always wins; a registry miss is legitimate
 * (an attribute NAME can belong to two vocabularies, e.g. `category`), hence
 * no warning here.
 *
 * Used by every option-rendering surface (the select controls, the read-only
 * display engine, the table cells and the column filter popover), so no second
 * mapping can drift away from the registry.
 */
export function optionText(
  t: TFunction,
  attributeName: string,
  option: EnumOptionLike,
  language: string
): string {
  const domain = enumDomainForAttribute(attributeName);
  const translated = domain ? enumLabelOrNull(t, domain, option.value) : null;
  if (translated) return translated;
  const localized = language.startsWith("de") ? option.label_de : option.label_en;
  return localized || option.value;
}

/** Every value registered for `domain` (the completeness guard test needs it). */
export function registeredEnumValues(domain: EnumDomain): string[] {
  return Object.keys(ENUM_LABEL_KEYS[domain]);
}
