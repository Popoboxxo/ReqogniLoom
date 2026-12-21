/**
 * REQ-187 — MismatchReviewTable (SCR-206 Card 3).
 *
 * Read-only, paginated view of shadow-phase legacy-vs-new access-decision
 * mismatches, feeding the "regression-risk visibility" that gates the
 * enforcement flip. Every row is by definition a mismatch, so the whole table
 * carries a uniform soft-warning tint plus a "⚠" glyph (never color-only).
 * No row actions — the underlying log is append-only.
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, TriangleAlert, X } from "lucide-react";
import {
  permissionDefaultsApi,
  CAPABILITY_KEYS,
  type CapabilityKey,
  type MismatchQuery,
  type MismatchSubjectType,
  type PermissionDecisionMismatch,
} from "../../api/permission-defaults";
import styles from "./MismatchReviewTable.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

const PAGE_SIZE = 25;

const SUBJECT_TYPES: MismatchSubjectType[] = ["user", "apikey", "agent"];

function fmtTime(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/**
 * H-202: `<input type="date">` yields a bare "YYYY-MM-DD". `new Date(value)`
 * parses that as UTC midnight (per spec), which is the wrong instant for any
 * non-UTC user, and an `until` bound at midnight excludes the chosen day
 * entirely. Build the bounds from LOCAL date parts instead: `since` is the
 * local start of that day, `until` its local end. Returns null for a value
 * that carries no complete date (the input is normally "" or valid).
 */
function localDayBound(value: string, edge: "start" | "end"): string | null {
  const [year, month, day] = value.split("-").map(Number);
  if (!year || !month || !day) return null;
  const date =
    edge === "start"
      ? new Date(year, month - 1, day, 0, 0, 0, 0)
      : new Date(year, month - 1, day, 23, 59, 59, 999);
  return date.toISOString();
}

/**
 * #1092: the legacy/new decision marker. Was a bare "✓"/"✗" text glyph; now a
 * monochrome lucide icon. The cell that renders it carries the accessible
 * name ("allowed" / "denied"), so the icon itself stays decorative.
 */
function DecisionMark({ value }: { value: boolean }): JSX.Element {
  return value ? <Check aria-hidden="true" size={14} /> : <X aria-hidden="true" size={14} />;
}

export function MismatchReviewTable(): JSX.Element {
  const { t } = useTranslation();
  const [items, setItems] = useState<PermissionDecisionMismatch[]>([]);
  const [count, setCount] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Filters
  const [capability, setCapability] = useState<CapabilityKey | "">("");
  const [subjectType, setSubjectType] = useState<MismatchSubjectType | "">("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");

  const load = useCallback(
    async (targetPage: number): Promise<void> => {
      setLoading(true);
      setError(null);
      const query: MismatchQuery = {
        page: targetPage,
        page_size: PAGE_SIZE,
      };
      if (capability) query.capability = capability;
      if (subjectType) query.subject_type = subjectType;
      // H-202: local day bounds, not the UTC midnight `new Date(value)` parses.
      const sinceBound = since ? localDayBound(since, "start") : null;
      if (sinceBound) query.since = sinceBound;
      const untilBound = until ? localDayBound(until, "end") : null;
      if (untilBound) query.until = untilBound;
      try {
        const resp = await permissionDefaultsApi.listMismatches(query);
        setItems(resp.results);
        setCount(resp.count);
        setPage(targetPage);
      } catch (err) {
        setError(toUserErrorMessage(err, t));
        setItems([]);
      } finally {
        setLoading(false);
      }
    },
    [capability, subjectType, since, until]
  );

  // Reload from page 1 whenever a filter changes.
  useEffect(() => {
    void load(1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [capability, subjectType, since, until]);

  const totalPages = Math.max(1, Math.ceil(count / PAGE_SIZE));

  return (
    <section
      className={styles.card}
      id="mismatch-review-card"
      data-testid="mismatch-review-section"
    >
      <h2 className={styles.heading}>{t("systemSettings.mismatchReview.heading")}</h2>

      {/* Filters */}
      <div className={styles.filters}>
        <select
          data-testid="mismatch-filter-capability"
          value={capability}
          onChange={(e) => setCapability(e.target.value as CapabilityKey | "")}
          className={styles.select}
          aria-label={t("systemSettings.mismatchReview.filterCapability")}
        >
          <option value="">{t("systemSettings.mismatchReview.allCapabilities")}</option>
          {CAPABILITY_KEYS.map((cap) => (
            <option key={cap} value={cap}>
              {cap}
            </option>
          ))}
        </select>
        <select
          data-testid="mismatch-filter-subject-type"
          value={subjectType}
          onChange={(e) => setSubjectType(e.target.value as MismatchSubjectType | "")}
          className={styles.select}
          aria-label={t("systemSettings.mismatchReview.filterSubjectType")}
        >
          <option value="">{t("systemSettings.mismatchReview.allSubjects")}</option>
          {SUBJECT_TYPES.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        <input
          type="date"
          data-testid="mismatch-filter-since"
          value={since}
          onChange={(e) => setSince(e.target.value)}
          className={styles.select}
          aria-label={t("systemSettings.mismatchReview.since")}
        />
        <input
          type="date"
          data-testid="mismatch-filter-until"
          value={until}
          onChange={(e) => setUntil(e.target.value)}
          className={styles.select}
          aria-label={t("systemSettings.mismatchReview.until")}
        />
      </div>

      {error && (
        <p role="alert" data-testid="mismatch-error" className={styles.errorText}>
          {error}
        </p>
      )}

      {loading ? (
        <p className={styles.loadingText} role="status">
          {t("loading")}
        </p>
      ) : items.length === 0 ? (
        <p data-testid="mismatch-empty" className={styles.emptyText}>
          {t("systemSettings.mismatchReview.empty")}
        </p>
      ) : (
        <div className={styles.tableScroll}>
          <table data-testid="mismatch-table" className={styles.table}>
            <caption className="visually-hidden">
              {t("systemSettings.mismatchReview.tableCaption")}
            </caption>
            <thead>
              <tr>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnTime")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnSubject")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnCapability")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnWorkspace")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnArtifact")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnLegacy")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("systemSettings.mismatchReview.columnNew")}
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((m) => (
                <tr key={m.id} data-testid={`mismatch-row-${m.id}`} className={styles.rowWarn}>
                  <td className={styles.td}>
                    <span aria-hidden="true" className={styles.warnGlyph}>
                      <TriangleAlert size={14} />
                    </span>
                    {fmtTime(m.created_at)}
                  </td>
                  <td className={styles.td + " " + styles.tdMono} title={m.subject_identifier}>
                    {m.subject_type ? `${m.subject_type}: ` : ""}
                    {m.subject_identifier.length > 24
                      ? `${m.subject_identifier.slice(0, 24)}…`
                      : m.subject_identifier}
                  </td>
                  <td className={styles.td}>{m.capability}</td>
                  <td className={styles.td}>
                    {m.workspace_id
                      ? `${m.workspace_id.slice(0, 8)}…`
                      : t("systemSettings.mismatchReview.tenantWide")}
                  </td>
                  <td className={styles.td + " " + styles.tdMono}>
                    {m.artifact_id ? `${m.artifact_id.slice(0, 8)}…` : "—"}
                  </td>
                  <td className={styles.td}>
                    <DecisionMark value={m.legacy_decision} />
                    <span className="visually-hidden">
                      {m.legacy_decision
                        ? t("systemSettings.mismatchReview.allowed")
                        : t("systemSettings.mismatchReview.denied")}
                    </span>
                  </td>
                  <td className={styles.td}>
                    <DecisionMark value={m.new_decision} />
                    <span className="visually-hidden">
                      {m.new_decision
                        ? t("systemSettings.mismatchReview.allowed")
                        : t("systemSettings.mismatchReview.denied")}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {count > PAGE_SIZE && (
        <div className={styles.pagination}>
          <button
            type="button"
            data-testid="mismatch-prev"
            disabled={page <= 1 || loading}
            onClick={() => void load(page - 1)}
            className="btn-secondary btn-sm"
          >
            {t("actions.previous")}
          </button>
          <span
            className={styles.pageIndicator}
            role="status"
            data-testid="mismatch-page-indicator"
          >
            {t("systemSettings.mismatchReview.page", {
              page,
              total: totalPages,
            })}
          </span>
          <button
            type="button"
            data-testid="mismatch-next"
            disabled={page >= totalPages || loading}
            onClick={() => void load(page + 1)}
            className="btn-secondary btn-sm"
          >
            {t("actions.next")}
          </button>
        </div>
      )}
    </section>
  );
}
