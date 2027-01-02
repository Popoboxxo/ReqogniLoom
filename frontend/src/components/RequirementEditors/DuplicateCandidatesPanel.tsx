import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { searchApi, type SearchHit } from "../../api/search";
import styles from "./SimilarRequirementsPanel.module.css";

interface Props {
  workspaceId?: string | null;
  title: string;
  description?: string;
  artifactType?: string;
  artifactId?: string;
  excludeArtifactId?: string;
}

const ROUTES: Record<string, string> = {
  ArchitectureElement: "/architecture",
  Adr: "/adrs",
  Risk: "/risks",
  Issue: "/issues",
  TestCase: "/testcases",
  StakeholderNeed: "/needs",
  Requirement: "/requirements",
};

function routeForHit(hit: SearchHit): string {
  return `${ROUTES[hit.artifact_type] ?? "/requirements"}/${hit.id}`;
}

export function DuplicateCandidatesPanel({
  workspaceId,
  title,
  description = "",
  artifactType = "Requirement",
  artifactId,
  excludeArtifactId,
}: Props): JSX.Element | null {
  const { t } = useTranslation();
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [ignored, setIgnored] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [searched, setSearched] = useState(false);
  const [noReliable, setNoReliable] = useState(false);
  const [error, setError] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);

  useEffect(() => {
    const q = `${title} ${description}`.trim();
    if (!workspaceId || q.length < 4) {
      setHits([]);
      setNoReliable(false);
      setSearched(false);
      setError(false);
      return;
    }
    setSearched(false);
    setError(false);
    let cancelled = false;
    const timer = setTimeout(async () => {
      setLoading(true);
      try {
        const res = await searchApi.similar({
          workspace_id: workspaceId,
          title,
          description,
          artifact_type: artifactType,
          artifact_id: artifactId,
          exclude_artifact_id: excludeArtifactId ?? artifactId,
          limit: 5,
          min_score: 0.6,
          duplicate_threshold: 0.85,
        });
        if (cancelled) return;
        setHits(res.results ?? []);
        setNoReliable(Boolean(res.no_reliable_match));
        setSearched(true);
        setError(false);
      } catch {
        if (!cancelled) {
          setHits([]);
          setNoReliable(false);
          setSearched(true);
          setError(true);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [workspaceId, title, description, artifactType, artifactId, excludeArtifactId, reloadNonce]);

  if (!workspaceId || `${title} ${description}`.trim().length < 4) return null;

  const visibleHits = hits.filter((hit) => !ignored.has(hit.id));
  const hasPossibleDuplicate = visibleHits.some(
    (hit) => hit.is_possible_duplicate || hit.relevance_score >= 0.85
  );

  return (
    <section data-testid="duplicate-candidates-panel" className={styles.panel}>
      <div className={styles.header}>
        <h4 className={styles.heading}>{t("requirements.duplicates.heading")}</h4>
        {loading && <span className={styles.mutedText}>{t("loading")}</span>}
      </div>
      {!loading && hasPossibleDuplicate && (
        <p data-testid="duplicate-candidates-warning" className={styles.mutedText} role="status">
          {t("requirements.duplicates.possibleDuplicate")}
        </p>
      )}
      {!loading && error && (
        <p data-testid="duplicate-candidates-error" className={styles.mutedText} role="status">
          {t("requirements.duplicates.loadError")}{" "}
          <button
            type="button"
            data-testid="duplicate-candidates-retry"
            className="btn-ghost"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            {t("common.retry", "Retry")}
          </button>
        </p>
      )}
      {!loading && !error && searched && visibleHits.length === 0 && (
        <p data-testid="duplicate-candidates-empty" className={styles.mutedText}>
          {noReliable
            ? t("requirements.duplicates.noneReliable")
            : t("requirements.duplicates.empty")}
        </p>
      )}
      {visibleHits.length > 0 && (
        <ul data-testid="duplicate-candidates-list" className={styles.results}>
          {visibleHits.map((hit) => (
            <li key={hit.id} className={styles.resultButton}>
              <span className={styles.resultName}>{hit.title || hit.id}</span>
              <span className={styles.resultMeta}>
                {`${Math.round(hit.relevance_score * 100)}% · ${hit.artifact_type}${hit.status ? ` · ${hit.status}` : ""}`}
              </span>
              <span data-testid={`duplicate-actions-${hit.id}`}>
                <Link
                  data-testid={`duplicate-link-${hit.id}`}
                  to={routeForHit(hit)}
                  className="btn-ghost"
                  title={t("requirements.duplicates.actionLink")}
                >
                  {t("requirements.duplicates.actionLinkShort")}
                </Link>
                <Link
                  data-testid={`duplicate-merge-${hit.id}`}
                  to={routeForHit(hit)}
                  className="btn-ghost"
                  title={t("requirements.duplicates.actionMerge")}
                >
                  {t("requirements.duplicates.actionMergeShort")}
                </Link>
                <button
                  type="button"
                  data-testid={`duplicate-ignore-${hit.id}`}
                  className="btn-ghost"
                  onClick={() => setIgnored((current) => new Set(current).add(hit.id))}
                  title={t("requirements.duplicates.actionIgnore")}
                >
                  {t("requirements.duplicates.actionIgnoreShort")}
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
