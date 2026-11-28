import { describe, expect, it } from "vitest";

import { NOTIFICATION_PREFERENCE_KINDS } from "../api/notification-preferences";
import de from "./locales/de.json";
import en from "./locales/en.json";

const COMMENT_KEYS = [
  "ariaLabel",
  "heading",
  "empty",
  "placeholder",
  "inputLabel",
  "submit",
  "resolve",
  "delete",
  "deleteTitle",
  "deleteMessage",
  "unknownAuthor",
  "loadFailed",
  "createFailed",
  "resolveFailed",
  "deleteFailed",
];

const NOTIFICATION_KEYS = ["ariaLabel", "label", "empty", "markAllRead"];

// Issue #1792/S2: the inspector's Summary tab. Listed explicitly for the same
// reason as the comments namespace — a missing key in one language is a
// visible half-translated panel, not a build error.
const SUMMARY_KEYS = [
  "title",
  "ariaLabel",
  "idle",
  "trigger",
  "refresh",
  "working",
  "loading",
  "loaded",
  "error",
  "retry",
  "degraded",
  "meta",
  "omitted",
  "generatedAt",
  "cacheHit",
];

const SUMMARY_REASON_KEYS = [
  "budget_exhausted",
  "provider_unavailable",
  "stale",
  "disabled",
  "unknown",
];

// Issue #1793/S8: the stored type stand above the Summary tab. Same rule —
// a half-translated overview is a visible defect, not a build error.
const SUMMARY_OVERVIEW_KEYS = [
  "title",
  "ariaLabel",
  "refresh",
  "working",
  "loading",
  "loadFailed",
  "refreshFailed",
  "refreshed",
  "empty",
  "itemCount",
  "generatedAt",
  "staleBadge",
];

// Plan F F2-T8: the Documents route's own namespace. Listed explicitly so a
// newly added call site cannot ship with only one language filled in — the
// generic de/en key-set parity guard covers presence, this covers usage.
const DOCUMENT_KEYS = [
  "title",
  "summary",
  "newDocument",
  "emptyTitle",
  "emptyDescription",
  "emptyLabel",
  "noMatches",
  "untitled",
  "loading",
  "loadFailed",
  "retry",
  "createFailed",
  "saveFailed",
  "deleteFailed",
  "reactivateFailed",
  "searchPlaceholder",
  "allKinds",
  "allStatuses",
  "sortDefault",
  "sortTitle",
  "sortKind",
  "sortUpdated",
  "sortLabel",
  "filteredCount",
  "resetFilters",
  "selectDocument",
  "notFound",
  "edit",
  "delete",
  "reactivate",
  "lifecycle",
  "frozenTitle",
  "frozenSince",
  "frozenHint",
  "frozenFields",
  "frozenEditHint",
  "description",
  "body",
  "bodyEmpty",
  "editTitle",
  "fieldTitle",
  "fieldKind",
  "fieldDate",
  "fieldDescription",
  "fieldBody",
  "fieldChangeReason",
  "save",
  "saving",
  "cancel",
  "versionLabel",
  "deleteTitle",
  "deleteMessage",
  "deleteConfirm",
];

const DOCUMENT_KIND_KEYS = [
  "spec",
  "plan",
  "auditReport",
  "review",
  "conclusion",
  "concept",
  "guide",
];

// Keys the NotificationsSection component calls as
// `t("notificationPreferences.<key>", "<English fallback>")`. The four
// trigger labels (`assigned`, `comment_added`, `transition_pending`,
// `suspect_flagged`) duplicate the kind vocabulary owned by
// `notification-preferences.ts` — that duplication is guarded separately
// below via the imported `NOTIFICATION_PREFERENCE_KINDS`.
const NOTIFICATION_PREFERENCE_KEYS = [
  "title",
  "hint",
  "assigned",
  "comment_added",
  "transition_pending",
  "suspect_flagged",
  "error",
  "loading",
];

// Plan S6.6 / AC-14: the change-request detail surface. Every key the view
// renders is listed explicitly — a half-translated approver screen is a visible
// defect, not a build error. The lists mirror `ChangeRequests/*.tsx`.
const CHANGE_REQUESTS_TOP_KEYS = [
  "title",
  "loading",
  "notFoundTitle",
  "notFoundDescription",
  "notFoundAction",
  "loadFailedTitle",
  "loadFailedDescription",
  "retry",
  "status",
  "requestor",
  "requestorUnknown",
  "baseline",
  "noBaseline",
  "changeReason",
  "selfApprovalHint",
  "tagline",
];

const CHANGE_REQUESTS_PROVENANCE_KEYS = ["label", "source", "run", "generatedAt", "none"];

const CHANGE_REQUESTS_SOURCE_KEYS = ["none", "analysis", "manual", "hybrid"];

const CHANGE_REQUESTS_SUMMARY_KEYS = [
  "heading",
  "empty",
  "addendumHeading",
  "addendumNotGateRelevant",
  "addendumEmpty",
  "edit",
  "save",
  "cancel",
  "reasonLabel",
  "reasonHint",
  "reasonRequired",
  "saveFailed",
  "saved",
  "readOnly",
];

const CHANGE_REQUESTS_STATS_KEYS = [
  "heading",
  "blocking",
  "coverage",
  "coverageValue",
  "linkedTests",
  "lastRun",
  "lastRunNone",
  "auditHeading",
  "auditRule",
  "auditSeverity",
  "auditMessage",
];

const CHANGE_REQUESTS_GATE_KEYS = [
  "analyze",
  "dispose",
  "adopt",
  "force",
  "transition",
  "analyzeUnwired",
];

// Plan S6.11/S6.12: the CCB transition block's own copy. Listed explicitly so a
// half-translated action cannot ship (same rule as every other namespace).
const CHANGE_REQUESTS_TRANSITION_KEYS = [
  "heading",
  "loading",
  "unavailable",
  "noActions",
  "reasonLabel",
  "reasonHint",
  "reasonRequired",
  "confirm",
  "cancel",
  "done",
];

const CHANGE_REQUESTS_CHANGE_SET_KEYS = ["title", "summary", "empty", "noValue", "untitled"];

const CHANGE_REQUESTS_CHANGE_SET_COLUMN_KEYS = [
  "artifact",
  "type",
  "action",
  "state",
  "versionBefore",
  "versionAfter",
  "removedReason",
];

const CHANGE_REQUESTS_CHANGE_SET_ACTION_KEYS = ["add", "modify", "remove", "unknown"];

const CHANGE_REQUESTS_RUN_KEYS = [
  "title",
  "empty",
  "emptyHint",
  "statusLabel",
  "finishedAt",
  "algorithm",
  "llmUsed",
  "yes",
  "no",
  "truncated",
  "truncatedNoReason",
  "failedReason",
  "failedNoReason",
  "failedHint",
  "stale",
  "restart",
  "analyze",
  "refresh",
  "refreshing",
  "refreshed",
  "force",
  "forceHint",
];

const CHANGE_REQUESTS_RUN_STATUS_KEYS = ["pending", "running", "completed", "failed", "unknown"];

const CHANGE_REQUESTS_RUN_COUNTER_KEYS = ["findings", "blocking", "maxWeight", "fanOut"];

const CHANGE_REQUESTS_POLICY_KEYS = ["title", "key", "value", "source", "empty"];

const CHANGE_REQUESTS_POLICY_VALUE_KEYS = [
  "trigger",
  "semantic_edges",
  "max_depth",
  "max_nodes",
  "min_weight",
  "llm_annotation",
];

const CHANGE_REQUESTS_POLICY_SOURCE_KEYS = ["workspace", "global", "default"];

const CHANGE_REQUESTS_FINDINGS_KEYS = [
  "title",
  "summary",
  "empty",
  "emptyHint",
  "truncated",
  "dispose",
  "adopt",
  "changeDisposition",
  "noteLabel",
  "noteHint",
  "noteRequired",
  "save",
  "cancel",
  "inherit",
  "dispositionSaved",
  "adoptConfirmTitle",
  "adoptConfirmMessage",
  "adoptConfirm",
  "adoptDone",
  "adoptAlready",
];

const CHANGE_REQUESTS_FINDING_COLUMN_KEYS = [
  "artifact",
  "severity",
  "weight",
  "hop",
  "via",
  "disposition",
  "chains",
];

const CHANGE_REQUESTS_SEVERITY_KEYS = ["info", "warning", "blocking"];

const CHANGE_REQUESTS_ORIGIN_KEYS = ["deterministic", "semantic"];

const CHANGE_REQUESTS_DISPOSITION_KEYS = [
  "open",
  "accepted",
  "mitigated",
  "rejected",
  "waived",
];

const CHANGE_REQUESTS_CHAIN_KEYS = [
  "show",
  "hide",
  "none",
  "hopIndex",
  "effectiveInherited",
  "override",
  "inheritedFrom",
  "unknownArtifact",
  "suspect",
];

// Must equal `KNOWN_WARNING_CODES` in ChangeRequests/ImpactWarnings.tsx and the
// server's closed enum (backend/application/change_request_impact_context_service.py).
const CHANGE_REQUESTS_WARNING_CODES = [
  "item_hidden",
  "audit_section_hidden",
  "policy_clamped",
  "no_baseline",
  "finding_outdated",
  "truncated_scope",
  "change_set_item_without_trace",
  "impact_analysis_stale",
  "impact_analysis_not_available",
  "graph_truncated",
  "findings_truncated",
];

const CHANGE_REQUESTS_ERROR_CODES = [
  "CHANGE_IMPACT_INCOMPLETE",
  "CHANGE_IMPACT_MISSING",
  "CHANGE_IMPACT_OPEN_FINDINGS",
  "CHANGE_IMPACT_POLICY_FORBIDDEN",
  "CHANGE_IMPACT_POLICY_UNAVAILABLE",
  "CHANGE_IMPACT_RATE_LIMITED",
  "CHANGE_IMPACT_RUNNING",
  "CHANGE_IMPACT_STALE",
  "CHANGE_IMPACT_TIMEOUT",
  "CHANGE_SET_FROZEN",
  "CONFLICT",
  "PRECONDITION_FAILED",
  "PERMISSION_DENIED",
  "NOT_FOUND",
  "UNKNOWN",
];

describe.each([
  ["de", de as Record<string, unknown>],
  ["en", en as Record<string, unknown>],
])("%s locale", (_name, locale) => {
  it("has a nested comments namespace", () => {
    expect(typeof locale.comments).toBe("object");
  });

  it.each(COMMENT_KEYS)("has comments.%s", (key) => {
    expect((locale.comments as Record<string, string>)[key]).toBeTruthy();
  });

  it.each(NOTIFICATION_KEYS)("has notifications.%s", (key) => {
    expect((locale.notifications as Record<string, string>)[key]).toBeTruthy();
  });

  it.each(NOTIFICATION_PREFERENCE_KEYS)("has notificationPreferences.%s", (key) => {
    expect((locale.notificationPreferences as Record<string, string>)[key]).toBeTruthy();
  });

  it.each(DOCUMENT_KEYS)("has documents.%s", (key) => {
    expect((locale.documents as Record<string, string>)[key]).toBeTruthy();
  });

  it.each(DOCUMENT_KIND_KEYS)("has documents.kinds.%s", (key) => {
    expect(
      ((locale.documents as Record<string, unknown>).kinds as Record<string, string>)[key]
    ).toBeTruthy();
  });

  it("has nav.documents", () => {
    expect((locale.nav as Record<string, string>).documents).toBeTruthy();
  });

  it("uses no flat dotted keys in the documents namespace", () => {
    expect(Object.keys(locale).some((k) => k.startsWith("documents."))).toBe(false);
  });

  it("has a locale entry for every notification preference kind", () => {
    // Drift guard: the kind vocabulary lives in notification-preferences.ts
    // and is rendered through the component's exhaustive switch. Reading it
    // from the module (rather than re-typing the four literals) means a new
    // kind cannot be added without either a matching locale entry here or a
    // red test — the exact silent divergence this suite exists to catch.
    const block = locale.notificationPreferences as Record<string, string>;
    for (const kind of NOTIFICATION_PREFERENCE_KINDS) {
      expect(
        block[kind],
        `notificationPreferences.${kind} (kind from notification-preferences.ts)`
      ).toBeTruthy();
    }
  });

  it.each(SUMMARY_KEYS)("has summary.%s", (key) => {
    expect((locale.summary as Record<string, string>)[key]).toBeTruthy();
  });

  it.each(SUMMARY_REASON_KEYS)("has summary.reason.%s", (key) => {
    expect(
      ((locale.summary as Record<string, unknown>).reason as Record<string, string>)[key]
    ).toBeTruthy();
  });

  it.each(SUMMARY_OVERVIEW_KEYS)("has summary.overview.%s", (key) => {
    expect(
      ((locale.summary as Record<string, unknown>).overview as Record<string, string>)[key]
    ).toBeTruthy();
  });

  it("uses no flat dotted keys in these namespaces", () => {
    // keySeparator is "."; a literal "comments.heading" key never resolves.
    expect(Object.keys(locale).some((k) => k.startsWith("comments."))).toBe(false);
    expect(Object.keys(locale).some((k) => k.startsWith("notifications."))).toBe(false);
    expect(Object.keys(locale).some((k) => k.startsWith("notificationPreferences."))).toBe(false);
    expect(Object.keys(locale).some((k) => k.startsWith("summary."))).toBe(false);
  });

  // -- changeRequests (plan S6.6 / AC-14) --------------------------------
  const cr = locale.changeRequests as Record<string, unknown>;
  const crGroup = (path: string): Record<string, unknown> =>
    path
      .split(".")
      .reduce<Record<string, unknown>>(
        (node, segment) => (node[segment] ?? {}) as Record<string, unknown>,
        cr,
      );
  const crKeys = (path: string, keys: string[]): void => {
    const group = crGroup(path);
    for (const key of keys) {
      expect(group[key], `changeRequests.${path}.${key}`).toBeTruthy();
    }
  };

  it("has a nested changeRequests namespace", () => {
    expect(typeof cr).toBe("object");
    expect(cr).not.toBeNull();
  });

  it.each(CHANGE_REQUESTS_TOP_KEYS)("has changeRequests.%s", (key) => {
    expect(cr[key], `changeRequests.${key}`).toBeTruthy();
  });

  it.each(CHANGE_REQUESTS_PROVENANCE_KEYS)("has changeRequests.provenance.%s", (key) => {
    crKeys("provenance", [key]);
  });

  it.each(CHANGE_REQUESTS_SOURCE_KEYS)("has changeRequests.impactSource.%s", (key) => {
    crKeys("impactSource", [key]);
  });

  it.each(CHANGE_REQUESTS_SUMMARY_KEYS)("has changeRequests.summary.%s", (key) => {
    crKeys("summary", [key]);
  });

  it.each(CHANGE_REQUESTS_STATS_KEYS)("has changeRequests.stats.%s", (key) => {
    crKeys("stats", [key]);
  });

  it.each(CHANGE_REQUESTS_GATE_KEYS)("has changeRequests.gate.%s", (key) => {
    crKeys("gate", [key]);
  });

  it.each(CHANGE_REQUESTS_TRANSITION_KEYS)(
    "has changeRequests.transitions.%s",
    (key) => {
      crKeys("transitions", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_CHANGE_SET_KEYS)("has changeRequests.changeSet.%s", (key) => {
    crKeys("changeSet", [key]);
  });

  it.each(CHANGE_REQUESTS_CHANGE_SET_COLUMN_KEYS)(
    "has changeRequests.changeSet.columns.%s",
    (key) => {
      crKeys("changeSet.columns", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_CHANGE_SET_ACTION_KEYS)(
    "has changeRequests.changeSet.action.%s",
    (key) => {
      crKeys("changeSet.action", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_RUN_KEYS)("has changeRequests.run.%s", (key) => {
    crKeys("run", [key]);
  });

  it.each(CHANGE_REQUESTS_RUN_STATUS_KEYS)("has changeRequests.run.status.%s", (key) => {
    crKeys("run.status", [key]);
  });

  it.each(CHANGE_REQUESTS_RUN_COUNTER_KEYS)("has changeRequests.run.counters.%s", (key) => {
    crKeys("run.counters", [key]);
  });

  it.each(CHANGE_REQUESTS_POLICY_KEYS)("has changeRequests.run.policy.%s", (key) => {
    crKeys("run.policy", [key]);
  });

  it.each(CHANGE_REQUESTS_POLICY_VALUE_KEYS)(
    "has changeRequests.run.policy.keys.%s",
    (key) => {
      crKeys("run.policy.keys", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_POLICY_SOURCE_KEYS)(
    "has changeRequests.run.policy.sourceValues.%s",
    (key) => {
      crKeys("run.policy.sourceValues", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_FINDINGS_KEYS)("has changeRequests.findings.%s", (key) => {
    crKeys("findings", [key]);
  });

  it.each(CHANGE_REQUESTS_FINDING_COLUMN_KEYS)(
    "has changeRequests.findings.columns.%s",
    (key) => {
      crKeys("findings.columns", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_SEVERITY_KEYS)("has changeRequests.findings.severity.%s", (key) => {
    crKeys("findings.severity", [key]);
  });

  it.each(CHANGE_REQUESTS_ORIGIN_KEYS)("has changeRequests.findings.origin.%s", (key) => {
    crKeys("findings.origin", [key]);
  });

  it.each(CHANGE_REQUESTS_DISPOSITION_KEYS)(
    "has changeRequests.findings.disposition.%s",
    (key) => {
      crKeys("findings.disposition", [key]);
    },
  );

  it.each(CHANGE_REQUESTS_CHAIN_KEYS)("has changeRequests.findings.chains.%s", (key) => {
    crKeys("findings.chains", [key]);
  });

  it.each(CHANGE_REQUESTS_WARNING_CODES)("has changeRequests.warnings.%s", (code) => {
    crKeys("warnings", [code]);
  });

  it.each(CHANGE_REQUESTS_ERROR_CODES)("has changeRequests.errors.%s", (code) => {
    crKeys("errors", [code]);
  });

  it("has changeRequests.warnings.title and .unknown", () => {
    crKeys("warnings", ["title", "unknown"]);
  });

  it("uses no flat dotted keys in the changeRequests namespace", () => {
    expect(Object.keys(locale).some((k) => k.startsWith("changeRequests."))).toBe(false);
  });
});
