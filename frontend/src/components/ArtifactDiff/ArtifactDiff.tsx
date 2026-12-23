/**
 * ARCH-L1-001 ReactFrontend — ArtifactDiff (COMP-RF-014).
 *
 * leaf_id: COMP-RF-014
 * req_id:  REQ-L2-RF-014 (visual diff rendering),
 *          REQ-L1-040 (visual artifact diff),
 *          REQ-L1-095 (Adoption on 10 artifact types)
 *
 * Renders a field-level diff between two artifact versions.
 * - Status badges: green=added, red=removed, yellow=modified, gray=unchanged
 * - Text fields show unified diff with line-level highlighting
 * - Version selector dropdowns for from/to
 * - Close button
 *
 * As of REQ-142 + GH-1200, rich field-level rendering is implemented for every
 * artifact kind that exposes a `/diff/` endpoint on the backend (diagram and
 * glossary were the last two before REQ-142; goal and mainGoal followed in
 * GH-1200 with lineage-anchored diffs). The generic "no field-level renderer
 * for this kind" fallback below is kept as a defensive safety net for any
 * future kind added ahead of its backend endpoint, not the primary path.
 *
 * Interfaces:
 *   IF-RF-INT-001  ← RequirementEditor / ArchitectureEditor opens this view
 *   IF-RF-EXT-OUT-001 → GET /api/v1/requirements/{id}/diff/
 *                        GET /api/v1/requirements/{id}/versions/
 */

import { useState, useEffect, useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import type {
  ArtifactDiffResult,
  ArtifactVersion,
  DiffField,
  DiffFieldStatus,
  UUID,
} from "../../types";
import type { ArtifactKind } from "../shared/ArtifactInspector/types";
import { DIFF_SUPPORTED_KINDS } from "../shared/ArtifactInspector/types";
import { versionLabel } from "../shared/ArtifactInspector/versionLabel";
import styles from "./ArtifactDiff.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

/**
 * The set of artifact kinds accepted by this component.
 *
 * Aliased to the single source of truth in
 * `frontend/src/components/shared/ArtifactInspector/types.ts` so the
 * public `DiffEntityType` name keeps working for `DiffPanel` and other
 * callers (UI standards §4.5 / §11 open question #3).
 */
export type DiffEntityType = ArtifactKind;

/**
 * Kinds the backend exposes a `/diff/` endpoint for. All of them return
 * the same field-level `ArtifactDiffResult`, so they share the rich
 * renderer. Mirrors DIFF_SUPPORTED_KINDS (single source of truth).
 */
const RICH_DIFF_KINDS: ReadonlySet<ArtifactKind> = DIFF_SUPPORTED_KINDS;

/**
 * The comparison this component has actually resolved and is displaying.
 *
 * M-04: hosts used to describe the comparison from their own state, which is
 * only a *request* — the resolved range is decided here, from the fetched
 * version list. Reporting it back is what lets a host label the panel with
 * the range on screen instead of the one it asked for.
 */
export interface ArtifactDiffRange {
  from: number;
  to: number;
  /**
   * True when `from` is the synthetic, empty "creation baseline" (version 0)
   * and no content-bearing version sits between it and `to` — i.e. `to` has
   * no stored predecessor to be compared against, so what is on screen is the
   * artifact's initial state rather than a change set.
   */
  isInitialState: boolean;
}

/**
 * Version number of the synthetic "creation baseline" the backend prepends to
 * every version list. It holds no field values, which is why a comparison
 * starting at it reports every field as "added" (see `ArtifactDiffService`
 * and issue #213).
 */
const CREATION_BASELINE_VERSION = 0;

/**
 * Upper bound on a single diff fetch (GH-1200).
 *
 * The `diffFetcher` supplied by callers is backed by `apiClient`, which already
 * aborts after 30s — but `ArtifactDiff` is a pure component whose fetchers are
 * props, so a caller (or a future one) may supply a request with no timeout at
 * all. A hung promise would keep `loading` true forever and leave the panel
 * spinning with no way out. This bound guarantees the component's own
 * `catch`/`finally` always run, so the loading state is always left and a
 * visible message is always rendered.
 */
const DIFF_FETCH_TIMEOUT_MS = 15_000;

/** Thrown when a diff fetch exceeds {@link DIFF_FETCH_TIMEOUT_MS}. */
class DiffFetchTimeoutError extends Error {
  constructor() {
    super(`Diff request timed out after ${DIFF_FETCH_TIMEOUT_MS}ms.`);
    this.name = "DiffFetchTimeoutError";
  }
}

/** Reject with {@link DiffFetchTimeoutError} if *promise* does not settle in time. */
function withDiffTimeout<T>(promise: Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new DiffFetchTimeoutError()), DIFF_FETCH_TIMEOUT_MS);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (err) => {
        clearTimeout(timer);
        reject(err);
      }
    );
  });
}

interface ArtifactDiffProps {
  entityId: UUID;
  entityType: DiffEntityType;
  currentVersion: number;
  diffFetcher: (id: UUID, fromVersion: number, toVersion: number) => Promise<ArtifactDiffResult>;
  versionsFetcher: (id: UUID) => Promise<ArtifactVersion[]>;
  onClose: () => void;
  /**
   * Preferred left-hand side of the comparison, e.g. the version a host's
   * "Compare to current" action picked. Honoured only when it names a version
   * that exists and sits strictly below the resolved right-hand side;
   * otherwise the automatic seeding below applies. Before M-04 the host's
   * choice had no way in at all and was silently discarded.
   */
  initialFromVersion?: number;
  /** Notified whenever the resolved comparison changes (M-04). */
  onRangeChange?: (range: ArtifactDiffRange | null) => void;
}

// ---------------------------------------------------------------------------
// Status badge classes
// ---------------------------------------------------------------------------

/**
 * Shared badge geometry (`.badge`) plus one colour modifier per status, mapped
 * to the CSS-module classes that replaced the former `STATUS_STYLES`
 * `React.CSSProperties` map. `padding`/`font-size`/`nowrap`/`flex` keep the
 * badge at its natural size when the surrounding row wraps in the narrow
 * ArtifactInspector column (H-03).
 */
const STATUS_BADGE_CLASS: Record<DiffFieldStatus, string> = {
  added: `${styles.badge} ${styles.badgeAdded}`,
  removed: `${styles.badge} ${styles.badgeRemoved}`,
  modified: `${styles.badge} ${styles.badgeModified}`,
  unchanged: `${styles.badge} ${styles.badgeUnchanged}`,
};

// ---------------------------------------------------------------------------
// Diff line renderer
// ---------------------------------------------------------------------------

/**
 * Colour class for one unified-diff line, keyed by its prefix — the former
 * JS-computed `color` inline style, now one of four mutually-exclusive
 * classes in `ArtifactDiff.module.css`.
 */
function diffLineClass(line: string): string {
  if (line.startsWith("+")) return styles.lineSuccess;
  if (line.startsWith("-")) return styles.lineDanger;
  if (line.startsWith("@@")) return styles.linePrimary;
  return styles.lineMuted;
}

function DiffLines({ lines }: { lines: string[] }): JSX.Element {
  return (
    <pre data-testid="diff-lines" className={styles.diffLines}>
      {lines.map((line, i) => (
        <div key={i} className={diffLineClass(line)}>
          {line}
        </div>
      ))}
    </pre>
  );
}

// ---------------------------------------------------------------------------
// Field diff row
// ---------------------------------------------------------------------------

/** Objects and lists are not valid React children: show them as JSON. */
function fieldValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

function FieldDiffRow({ field }: { field: DiffField }): JSX.Element {
  const { t } = useTranslation();
  const showLines = field.status === "modified" && field.lines && field.lines.length > 0;

  return (
    <div data-testid={`diff-field-${field.name}`} className={styles.fieldRow}>
      {/* H-03: the field name reserved a fixed 120px and the row never
          wrapped, so inside the narrow ArtifactInspector column the status
          badge was pushed past the right edge and rendered clipped ("Add…").
          The name now shrinks and the badge wraps below it instead. */}
      <div className={`${styles.fieldHeader} ${showLines ? styles.fieldHeaderWithLines : ""}`}>
        <strong className={styles.fieldName}>{field.name}</strong>
        {/* The badge text is translated (C-L9), so its status also carries a
            locale-independent test hook for E2E — never assert the prose. */}
        <span
          className={STATUS_BADGE_CLASS[field.status]}
          data-testid={`diff-status-${field.status}`}
        >
          {t(`diff.status.${field.status}`)}
        </span>
      </div>

      {field.status === "added" && <div className={styles.addedValue}>{fieldValue(field.to)}</div>}

      {field.status === "removed" && (
        <div className={styles.removedValue}>{fieldValue(field.from)}</div>
      )}

      {field.status === "modified" && !showLines && (
        <div className={styles.modifiedWrapper}>
          <div className={styles.modifiedFrom}>{fieldValue(field.from)}</div>
          <div className={styles.modifiedTo}>{fieldValue(field.to)}</div>
        </div>
      )}

      {showLines && <DiffLines lines={field.lines!} />}

      {field.status === "unchanged" && (
        <div className={styles.unchangedValue}>{fieldValue(field.from)}</div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

export function ArtifactDiff({
  entityId,
  entityType,
  currentVersion,
  diffFetcher,
  versionsFetcher,
  onClose,
  initialFromVersion,
  onRangeChange,
}: ArtifactDiffProps): JSX.Element {
  const { t } = useTranslation();
  const [versions, setVersions] = useState<ArtifactVersion[]>([]);
  // `null` until the version list has loaded — prevents a premature diff
  // fetch with a meaningless from=0/to=currentVersion pair before the user
  // has real options to select from.
  const [fromVersion, setFromVersion] = useState<number | null>(null);
  const [toVersion, setToVersion] = useState<number | null>(null);
  const [diffResult, setDiffResult] = useState<ArtifactDiffResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Defensive hardening (see the longer note on fetchDiff below): a
  // monotonically-increasing id identifying the "latest" fetchDiff call —
  // lets an out-of-order/late response from a superseded request be ignored
  // instead of appending a spurious error banner to fresher state.
  const diffRequestIdRef = useRef(0);

  // Versions sorted ascending by version number — used for both the option
  // lists and the initial from/to selection.
  const sortedVersions = [...versions].sort((a, b) => a.version - b.version);
  const maxVersion =
    sortedVersions.length > 0 ? sortedVersions[sortedVersions.length - 1].version : null;

  // Load available versions and seed the initial from/to selection.
  useEffect(() => {
    let cancelled = false;
    versionsFetcher(entityId)
      .then((v) => {
        if (cancelled) return;
        setVersions(v);
        if (v.length === 0) return;
        const sorted = [...v].sort((a, b) => a.version - b.version);
        const last = sorted[sorted.length - 1].version;
        // Default "to" is the current version when present, else the latest.
        const to = sorted.some((x) => x.version === currentVersion) ? currentVersion : last;
        // Default "from" is the highest version strictly below "to" so the
        // initial diff is a valid forward comparison; falls back to the
        // lowest version (only meaningful when a single version exists).
        const below = sorted.filter((x) => x.version < to);
        const auto = below.length > 0 ? below[below.length - 1].version : sorted[0].version;
        // M-04: a host-requested left version wins, but only when it is a
        // real entry below "to". Hosts seed it from their own notion of the
        // current version, which is frequently equal to "to" (a comparison of
        // a version against itself) or a version that never existed — neither
        // may be allowed to produce an empty or backwards range.
        const requested =
          initialFromVersion !== undefined &&
          initialFromVersion < to &&
          sorted.some((x) => x.version === initialFromVersion)
            ? initialFromVersion
            : null;
        setFromVersion(requested ?? auto);
        setToVersion(to);
      })
      .catch((err) => {
        if (!cancelled) setError(toUserErrorMessage(err, t));
      });
    return () => {
      cancelled = true;
    };
  }, [entityId, versionsFetcher, currentVersion, initialFromVersion]);

  // Fetch diff only once both endpoints are chosen (guards the premature
  // from=0 fetch and any backwards from >= to selection).
  //
  // Hardening (not a fix for a confirmed production bug — see below):
  // `currentVersion` seeds `toVersion`, and can change shortly after mount
  // (e.g. right after the artifact's first save). That re-seed can fire a
  // new diff fetch while a PREVIOUS one is still in flight. `diffResult` is
  // never cleared on error (see the `{diffResult && !loading && ...}` render
  // below), so a late, superseded rejection landing after a fresher success
  // cannot hide `diff-fields` — it can only add a spurious error banner
  // above an otherwise-correct diff. That is a real but cosmetic bug on its
  // own; it does NOT explain the originally reported ">30s timeout" symptom
  // (SYSTEMAUDIT_2026-08-18 §4, BUG-04), which needs `diffResult` to stay
  // `null` or `loading` to stay `true` indefinitely — this component has no
  // code path that does that. Live re-execution of
  // e2e/tests/artifact-diff.spec.ts against a freshly booted dev backend +
  // Vite server reproduced the exact `page.waitForResponse` 30000ms timeout
  // once (in `saveWithChangeReason`, unrelated to version selection) and
  // then passed cleanly 5/5 times afterward on warm re-runs — consistent
  // with the compose/cold-start issues fixed the same day in #614 (890bfed:
  // stale dev image, crash-loop, OOM-tuned limits), not a deterministic
  // application defect. Root cause for BUG-04 could not be confirmed as
  // application code; see the PR description for the full write-up.
  //
  // The `requestId` ref below still closes a genuine (if cosmetic) staleness
  // gap — kept as defensive hardening, mirroring the `cancelled` flag the
  // sibling `versionsFetcher` effect above already uses for the same class
  // of problem. It is bumped unconditionally at the top of every call
  // (including the early-return branch) so an in-flight request is always
  // marked superseded the moment fetchDiff runs again, even when the new
  // run turns out to have nothing to fetch.
  const fetchDiff = useCallback(async () => {
    const requestId = ++diffRequestIdRef.current;
    if (fromVersion === null || toVersion === null || fromVersion >= toVersion) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const result = await withDiffTimeout(diffFetcher(entityId, fromVersion, toVersion));
      if (requestId !== diffRequestIdRef.current) return; // superseded — ignore
      setDiffResult(result);
      // A late success arriving after the component's own timeout (but before
      // the transport's longer abort) must clear the "unavailable" banner it
      // transiently showed, or the error and the fields would coexist.
      setError(null);
    } catch (err) {
      if (requestId !== diffRequestIdRef.current) return; // superseded — ignore
      setError(toUserErrorMessage(err, t));
    } finally {
      if (requestId === diffRequestIdRef.current) setLoading(false);
    }
  }, [entityId, fromVersion, toVersion, diffFetcher]);

  useEffect(() => {
    fetchDiff();
  }, [fetchDiff]);

  // -------------------------------------------------------------------------
  // M-04 — "this version has no predecessor"
  // -------------------------------------------------------------------------
  //
  // Version 0 is the synthetic, empty creation baseline, so a comparison that
  // starts there is not a change set: every field is reported as "added"
  // simply because the left side holds nothing. That is only misleading when
  // there is genuinely nothing else to compare against — which is exactly the
  // case for the artifact's first version. When real snapshots do sit between
  // 0 and "to", the user has deliberately widened the range back to creation
  // and the added-everything reading is the correct answer to what was asked.
  const hasStoredPredecessor =
    toVersion !== null &&
    sortedVersions.some((v) => v.version > CREATION_BASELINE_VERSION && v.version < toVersion);
  const isInitialState =
    fromVersion === CREATION_BASELINE_VERSION && toVersion !== null && !hasStoredPredecessor;

  // Report the *resolved* range upward so a host labels the panel with what is
  // on screen. Before M-04 the ArtifactInspector announced its own requested
  // range, which seeded left and right to the same version and therefore
  // claimed a comparison of a version against itself ("v1 → v1") above a
  // panel that was in fact showing 0 → 1.
  useEffect(() => {
    if (!onRangeChange) return;
    if (fromVersion === null || toVersion === null) {
      onRangeChange(null);
      return;
    }
    onRangeChange({ from: fromVersion, to: toVersion, isInitialState });
  }, [onRangeChange, fromVersion, toVersion, isInitialState]);

  // "From" cannot be the latest version (nothing sits above it); "To" is
  // restricted to versions strictly greater than the current "From". With
  // only one version total, those exclusions would leave both selects with
  // zero options (empty dropdowns, e.g. every freshly created artifact) --
  // fall back to offering the sole version in both instead.
  const fromOptions =
    sortedVersions.length <= 1
      ? sortedVersions
      : sortedVersions.filter((v) => maxVersion === null || v.version < maxVersion);
  const toOptions =
    sortedVersions.length <= 1
      ? sortedVersions
      : sortedVersions.filter((v) => fromVersion === null || v.version > fromVersion);

  // Keep "To" valid when the user moves "From" forward past it.
  const handleFromChange = (next: number): void => {
    setFromVersion(next);
    if (toVersion !== null && toVersion <= next) {
      const above = sortedVersions.find((v) => v.version > next);
      if (above) setToVersion(above.version);
    }
  };

  // GH-1200: a lineaged artifact with a single stored version resolves to
  // from === to, so `fetchDiff` deliberately fetches nothing. Before this the
  // panel simply rendered the two selects and then nothing — a silent dead end
  // that read as "the Diff button does not work". There is genuinely no diff
  // to show, so say so instead of hanging on an empty body.
  const noComparison = fromVersion !== null && toVersion !== null && fromVersion >= toVersion;

  return (
    <div data-testid="artifact-diff-view" className={styles.panel}>
      {/* Header — H-03: wraps so the title and the Close button stop
          overlapping once the inspector column narrows. */}
      <div className={styles.header}>
        <h3 className={styles.title}>
          {t("diff.title", { entity: t(`diff.entity.${entityType}`) })}
        </h3>
        <button
          data-testid="diff-close-btn"
          onClick={onClose}
          className={`btn-secondary ${styles.closeBtn}`}
        >
          {t("diff.close")}
        </button>
      </div>

      {/* Version selectors */}
      <div data-testid="diff-version-selectors" className={styles.versionSelectors}>
        <label className={styles.versionLabel}>
          {t("diff.from")}
          <select
            data-testid="diff-from-version"
            value={fromVersion ?? ""}
            onChange={(e) => handleFromChange(Number(e.target.value))}
            className={styles.versionSelect}
          >
            {fromOptions.map((v) => (
              <option key={v.version} value={v.version}>
                {versionLabel(v.label, v.is_creation_baseline, t)}
              </option>
            ))}
          </select>
        </label>

        <span className={styles.versionArrow} aria-hidden="true">
          →
        </span>

        <label className={styles.versionLabel}>
          {t("diff.to")}
          <select
            data-testid="diff-to-version"
            value={toVersion ?? ""}
            onChange={(e) => setToVersion(Number(e.target.value))}
            className={styles.versionSelect}
          >
            {toOptions.map((v) => (
              <option key={v.version} value={v.version}>
                {versionLabel(v.label, v.is_creation_baseline, t)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* M-04: name the situation instead of letting an all-"Added" field
          list read as a change set. The values below are still the only
          content view available for a first version, so they stay — what was
          missing was the framing that they are an initial state and not a
          comparison. */}
      {isInitialState && !loading && (
        <div data-testid="diff-initial-state" className={styles.initialStateNotice}>
          <strong>{t("diff.initialState.title", "Ausgangszustand")}</strong>{" "}
          {t(
            "diff.initialState.body",
            "Diese Version hat keinen gespeicherten Vorgänger. Angezeigt werden die Werte bei der Erstellung — deshalb ist jedes Feld als hinzugefügt markiert."
          )}
        </div>
      )}

      {/* Loading / Error */}
      {loading && (
        <div data-testid="diff-loading" className={styles.loading}>
          {t("diff.loading")}
        </div>
      )}

      {error && (
        <div role="alert" data-testid="diff-error" className={styles.error}>
          {t("diff.unavailable")}
          {`: ${error}`}
        </div>
      )}

      {/* GH-1200: the degenerate from === to case fetches nothing by design.
          Surface it instead of rendering an empty body below the selects. */}
      {noComparison && !loading && !error && (
        <div role="alert" data-testid="diff-unavailable" className={styles.note}>
          {t("diff.noComparison")}
        </div>
      )}

      {/* Note (limitation notice) */}
      {diffResult?.note && (
        <div data-testid="diff-note" className={styles.note}>
          {diffResult.note}
        </div>
      )}

      {/* Field diffs — rich rendering for the two backend-supported kinds. */}
      {diffResult && !loading && RICH_DIFF_KINDS.has(entityType) && (
        <div data-testid="diff-fields">
          {diffResult.fields.map((field) => (
            <FieldDiffRow key={field.name} field={field} />
          ))}
        </div>
      )}

      {/* Fallback — generic summary for any kind without a field-level
          renderer. Every backend-backed kind is a member of
          RICH_DIFF_KINDS (which mirrors DIFF_SUPPORTED_KINDS), so this
          branch is unreachable for them; kept as a defensive safety net
          for a future kind added ahead of its backend endpoint. */}
      {diffResult && !loading && !RICH_DIFF_KINDS.has(entityType) && (
        <div data-testid="diff-generic-fallback" data-kind={entityType}>
          <p className={styles.fallbackHint}>{t("diff.fallback.hint")}</p>
          <div className={styles.fallbackVersion}>
            {t("diff.fallback.range", {
              from: diffResult.from_version,
              to: diffResult.to_version,
              defaultValue: "from: v{{from}}, to: v{{to}}",
            })}
          </div>
          <details>
            <summary className={styles.rawToggle} data-testid="diff-generic-raw-toggle">
              {t("diff.fallback.rawToggle")}
            </summary>
            <pre data-testid="diff-generic-raw" className={styles.diffLines}>
              {JSON.stringify(diffResult, null, 2)}
            </pre>
          </details>
        </div>
      )}
    </div>
  );
}

export default ArtifactDiff;
