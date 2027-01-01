import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { searchApi, type SearchHit } from "../../api/search";
import styles from "./SimilarRequirementsPanel.module.css";

interface Props {
  workspaceId?: string | null;
  title: string;
  description?: string;
  artifactType?: string;
}

export function DuplicateCandidatesPanel({
  workspaceId,
  title,
  description = "",
  artifactType = "Requirement",
}: Props): JSX.Element | null {
  const { t } = useTranslation();
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [loading, setLoading] = useState(false);
  const [noReliable, setNoReliable] = useState(false);

  useEffect(() => {
    const q = `${title} ${description}`.trim();
    if (!workspaceId || q.length < 4) {
      setHits([]);
      setNoReliable(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      setLoading(true);
      try {
        const res = await searchApi.similar({
          workspace_id: workspaceId,
          title,
          description,
          artifact_type: artifactType,
          limit: 5,
          min_score: 0.6,
        });
        if (cancelled) return;
        setHits(res.results ?? []);
        setNoReliable(Boolean(res.no_reliable_match));
      } catch {
        if (!cancelled) {
          setHits([]);
          setNoReliable(false);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [workspaceId, title, description, artifactType]);

  if (!workspaceId || `${title} ${description}`.trim().length < 4) return null;

  return (
    <section data-testid="duplicate-candidates-panel" className={styles.panel}>
      <div className={styles.header}>
        <h4 className={styles.heading}>
          {t("requirements.duplicates.heading", "Mögliche Duplikate / Verwandte")}
        </h4>
        {loading && <span className={styles.mutedText}>{t("loading", "Loading…")}</span>}
      </div>
      {!loading && hits.length === 0 && (
        <p data-testid="duplicate-candidates-empty" className={styles.mutedText}>
          {noReliable
            ? t("requirements.duplicates.noneReliable", "Keine zuverlässigen ähnlichen Treffer.")
            : t("requirements.duplicates.empty", "Keine ähnlichen Artefakte gefunden.")}
        </p>
      )}
      {hits.length > 0 && (
        <ul data-testid="duplicate-candidates-list" className={styles.results}>
          {hits.map((hit) => (
            <li key={hit.id} className={styles.resultButton}>
              <span className={styles.resultName}>{hit.title || hit.id}</span>
              <span className={styles.resultMeta}>
                {`${Math.round(hit.relevance_score * 100)}% · ${hit.artifact_type}${hit.status ? ` · ${hit.status}` : ""}`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
