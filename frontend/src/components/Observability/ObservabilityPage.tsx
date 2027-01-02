import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { useWorkspace } from "../../context/WorkspaceContext";
import { PageHeader } from "../shared/PageHeader";
import { InlineAlert } from "../shared/InlineAlert/InlineAlert";
import { observabilityApi, type ArtifactContextResponse, type ContextGraphEdgeDto, type ObservabilitySummary } from "../../api/observability";
import { memoryApi, type MemoryEntry } from "../../api/memory";
import { searchApi, type SearchHit } from "../../api/search";
import { traceabilityApi } from "../../api/traceability";
import { tracelinksApi } from "../../api/tracelinks";
import type { TraceLink } from "../../types";
import { tryGetArtifactRoute } from "../../utils/artifactRoutes";
import { getArtifactTypeColorVar } from "../../constants/artifactTypeColors";
import { handleTablistKeyDown, tabRovingTabIndex } from "../shared/tablistKeyboardNav";
import styles from "./ObservabilityPage.module.css";

type Tab = "graph" | "radar" | "memory" | "derivation" | "search" | "impact";

const TABS: Tab[] = ["graph", "radar", "memory", "derivation", "search", "impact"];

function errMsg(e: unknown, fallback: string): string {
  if (e && typeof e === "object" && "message" in e && typeof (e as { message: unknown }).message === "string") {
    return (e as { message: string }).message;
  }
  return fallback;
}

function fmtTs(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString();
}

function openArtifact(navigate: ReturnType<typeof useNavigate>, artifactType: string, artifactId: string): void {
  const route = tryGetArtifactRoute(artifactType, artifactId);
  if (route) navigate(route);
}

export function ObservabilityPage(): JSX.Element {
  const { t } = useTranslation();
  const tRef = useRef(t);
  tRef.current = t;
  const navigate = useNavigate();
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id;

  const [tab, setTab] = useState<Tab>("graph");
  const [summary, setSummary] = useState<ObservabilitySummary | null>(null);
  const [summaryError, setSummaryError] = useState<string | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);
  const summaryReqRef = useRef(0);

  const loadSummary = useCallback(async () => {
    if (!workspaceId) return;
    const req = ++summaryReqRef.current;
    setSummaryLoading(true);
    setSummaryError(null);
    try {
      const result = await observabilityApi.getWorkspaceSummary(workspaceId);
      if (req !== summaryReqRef.current) return;
      setSummary(result);
    } catch (e) {
      if (req !== summaryReqRef.current) return;
      setSummaryError(errMsg(e, tRef.current("observability.loadError", "Observability-Daten konnten nicht geladen werden.")));
    } finally {
      if (req === summaryReqRef.current) setSummaryLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    void loadSummary();
  }, [loadSummary]);

  const stale = summary?.context_graph?.stale ?? true;

  return (
    <div className={styles.page} data-testid="observability-page">
      <PageHeader
        title={t("observability.title", "Observability")}
        summary={t("observability.subtitle", "Graph, Memory, Suche und Ableitung nachvollziehbar machen.")}
      />

      {summaryError && (
        <InlineAlert
          tone="error"
          testId="observability-summary-error"
          onRetry={() => void loadSummary()}
          retryLabel={t("common.retry", "Erneut versuchen")}
          retryTestId="observability-summary-retry"
        >
          {summaryError}
        </InlineAlert>
      )}

      <div className={styles.metaBar} data-testid="observability-meta-bar">
        <span data-testid="observability-generated-at">
          {t("observability.generatedAt", "Stand")}: {fmtTs(summary?.generated_at)}
        </span>
        <span data-testid="observability-freshness" className={stale ? styles.badgeWarn : styles.badgeOk}>
          {stale ? t("observability.stale", "Stale / unvollständig") : t("observability.fresh", "Aktuell")}
        </span>
        {summary?.warnings?.length ? (
          <span className={styles.badgeWarn} data-testid="observability-warning-count">
            {t("observability.warnings", "Warnungen")}: {summary.warnings.length}
          </span>
        ) : null}
        <button type="button" className={styles.secondaryBtn} onClick={() => void loadSummary()} data-testid="observability-refresh">
          {t("common.refresh", "Aktualisieren")}
        </button>
      </div>

      {summary?.warnings?.length ? (
        <div className={styles.warningList} data-testid="observability-warnings">
          {summary.warnings.map((w) => (
            <InlineAlert key={w.code} tone="degraded" testId={`observability-warning-${w.code}`}>
              <strong>{w.code}:</strong> {w.message}
            </InlineAlert>
          ))}
        </div>
      ) : null}

      <div
        className={styles.tabs}
        role="tablist"
        aria-label={t("observability.tabs", "Observability-Ansichten")}
        onKeyDown={(e) => handleTablistKeyDown(e, TABS, tab, setTab)}
      >
        {TABS.map((id) => (
          <button
            key={id}
            id={`observability-tab-${id}`}
            role="tab"
            type="button"
            aria-selected={tab === id}
            aria-controls={tab === id ? `observability-panel-${id}` : undefined}
            tabIndex={tabRovingTabIndex(id, tab)}
            className={tab === id ? styles.tabActive : styles.tab}
            onClick={() => setTab(id)}
            data-testid={`observability-tab-${id}`}
          >
            {t(`observability.tab.${id}`, id)}
          </button>
        ))}
      </div>

      <div
        className={styles.panel}
        role="tabpanel"
        id={`observability-panel-${tab}`}
        aria-labelledby={`observability-tab-${tab}`}
        tabIndex={0}
        data-testid="observability-tabpanel"
      >
        {tab === "graph" && workspaceId && <KnowledgeGraphPanel workspaceId={workspaceId} summary={summary} onOpenArtifact={(type, id) => openArtifact(navigate, type, id)} />}
        {tab === "radar" && workspaceId && <ArtifactContextRadar workspaceId={workspaceId} summary={summary} onOpenArtifact={(type, id) => openArtifact(navigate, type, id)} />}
        {tab === "memory" && workspaceId && <MemoryTimelinePanel workspaceId={workspaceId} summary={summary} />}
        {tab === "derivation" && <DerivationQueueBoard summary={summary} loading={summaryLoading} onRefresh={() => void loadSummary()} />}
        {tab === "search" && workspaceId && <SearchExplainPanel workspaceId={workspaceId} onOpenArtifact={(type, id) => openArtifact(navigate, type, id)} />}
        {tab === "impact" && workspaceId && <ImpactHeatmapPanel workspaceId={workspaceId} onOpenArtifact={(type, id) => openArtifact(navigate, type, id)} />}
      </div>
    </div>
  );
}

function KnowledgeGraphPanel({
  workspaceId,
  summary,
  onOpenArtifact,
}: {
  workspaceId: string;
  summary: ObservabilitySummary | null;
  onOpenArtifact: (type: string, id: string) => void;
}): JSX.Element {
  const { t } = useTranslation();
  const tRef = useRef(t);
  tRef.current = t;
  const [edges, setEdges] = useState<ContextGraphEdgeDto[]>([]);
  const [links, setLinks] = useState<TraceLink[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const [edgeRes, linkRes] = await Promise.all([
          observabilityApi.getWorkspaceContextGraphEdges(workspaceId, 200),
          tracelinksApi.listAll(workspaceId).catch(() => [] as TraceLink[]),
        ]);
        if (cancelled) return;
        setEdges(edgeRes.edges);
        setLinks(linkRes);
      } catch (e) {
        if (!cancelled) setError(errMsg(e, tRef.current("observability.graphLoadError", "Graph-Daten konnten nicht geladen werden.")));
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => { cancelled = true; };
  }, [workspaceId]);

  const nodes = useMemo(() => {
    const map = new Map<string, { id: string; label: string; type: string }>();
    for (const e of edges) {
      map.set(e.source_id, { id: e.source_id, label: e.source_title || e.source_id, type: e.source_type || "Artifact" });
      map.set(e.target_id, { id: e.target_id, label: e.target_title || e.target_id, type: e.target_type || "Artifact" });
    }
    for (const l of links) {
      if (!map.has(l.source_id)) map.set(l.source_id, { id: l.source_id, label: l.source_title || l.source_id, type: l.source_type || "Artifact" });
      if (!map.has(l.target_id)) map.set(l.target_id, { id: l.target_id, label: l.target_title || l.target_id, type: l.target_type || "Artifact" });
    }
    return [...map.values()].filter((n) => !filter || n.label.toLowerCase().includes(filter.toLowerCase()) || n.type.toLowerCase().includes(filter.toLowerCase()));
  }, [edges, links, filter]);

  const nodeIds = useMemo(() => new Set(nodes.map((n) => n.id)), [nodes]);
  const shownEdges = edges.filter((e) => nodeIds.has(e.source_id) && nodeIds.has(e.target_id));
  const shownLinks = links.filter((l) => nodeIds.has(l.source_id) && nodeIds.has(l.target_id)).slice(0, 200);

  return (
    <section className={styles.section} data-testid="observability-graph-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.graph.title", "Workspace Knowledge Graph")}</h2>
        <p className={styles.muted}>{t("observability.graph.help", "Trace-Links (solid) und semantische/abgeleitete Kanten (gestrichelt) mit Konfidenz.")}</p>
      </div>
      <div className={styles.stateRow}>
        <span className={summary?.context_graph?.stale ? styles.badgeWarn : styles.badgeOk} data-testid="observability-graph-stale">
          {summary?.context_graph?.stale ? t("observability.partial", "Teilindex / stale") : t("observability.fresh", "Aktuell")}
        </span>
        <span className={styles.muted}>{t("observability.graph.counts", "Kanten")}: soft {edges.length} / hard {links.length}</span>
      </div>
      {error && <InlineAlert tone="error" testId="observability-graph-error">{error}</InlineAlert>}
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      <input
        className={styles.input}
        data-testid="observability-graph-filter"
        aria-label={t("observability.graph.filter", "Nach Label/Typ filtern")}
        placeholder={t("observability.graph.filter", "Nach Label/Typ filtern")}
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <div className={styles.graphLayout}>
        <div className={styles.graphList} data-testid="observability-graph-nodes">
          <h3>{t("observability.graph.nodes", "Knoten")}</h3>
          {nodes.length === 0 ? <p className={styles.muted}>{t("observability.empty", "Keine Daten.")}</p> : (
            <ul className={styles.nodeList}>
              {nodes.slice(0, 120).map((n) => {
                const dotStyle = { background: getArtifactTypeColorVar(n.type) };
                return (
                  <li key={n.id}>
                    <button type="button" className={styles.nodeBtn} data-testid={`observability-graph-node-${n.id}`} onClick={() => onOpenArtifact(n.type, n.id)}>
                      <span className={styles.dot} style={dotStyle} />
                      <span className={styles.nodeType}>{n.type}</span>
                      <span className={styles.nodeLabel}>{n.label}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
        <div className={styles.graphList}>
          <h3>{t("observability.graph.hardEdges", "Hard Trace Links (solid)")}</h3>
          {shownLinks.length === 0 ? <p className={styles.muted}>{t("observability.empty", "Keine Daten.")}</p> : (
            <ul className={styles.edgeList} data-testid="observability-graph-hard-edges">
              {shownLinks.slice(0, 120).map((l) => (
                <li key={l.id} className={styles.edgeItem}>
                  <span className={styles.edgeSolid} aria-hidden="true" />
                  <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(l.source_type || "Artifact", l.source_id)}>{(l.source_title || l.source_id).slice(0, 8)}</button>
                  <span className={styles.edgeType}>{l.link_type}</span>
                  <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(l.target_type || "Artifact", l.target_id)}>{(l.target_title || l.target_id).slice(0, 8)}</button>
                </li>
              ))}
            </ul>
          )}
          <h3>{t("observability.graph.softEdges", "Soft/Semantic Edges (dashed)")}</h3>
          {shownEdges.length === 0 ? <p className={styles.muted}>{t("observability.empty", "Keine Daten.")}</p> : (
            <ul className={styles.edgeList} data-testid="observability-graph-soft-edges">
              {shownEdges.slice(0, 120).map((e) => (
                <li key={e.id} className={styles.edgeItem}>
                  <span className={styles.edgeDashed} aria-hidden="true" />
                  <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(e.source_type || "Artifact", e.source_id)}>{e.source_title || e.source_id.slice(0, 8)}</button>
                  <span className={styles.edgeType}>{e.edge_kind} ({Math.round(e.confidence * 100)}%)</span>
                  <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(e.target_type || "Artifact", e.target_id)}>{e.target_title || e.target_id.slice(0, 8)}</button>
                  <span className={styles.muted}>{e.origin}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}

function ArtifactContextRadar({
  workspaceId,
  summary,
  onOpenArtifact,
}: {
  workspaceId: string;
  summary: ObservabilitySummary | null;
  onOpenArtifact: (type: string, id: string) => void;
}): JSX.Element {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[]>([]);
  const [selected, setSelected] = useState<SearchHit | null>(null);
  const [context, setContext] = useState<ArtifactContextResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runSearch = async () => {
    if (!query.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const res = await searchApi.search(query, workspaceId, { limit: 10, minScore: 0 });
      setResults(res.results);
    } catch (e) {
      setError(errMsg(e, t("observability.radar.searchError", "Suche fehlgeschlagen.")));
    } finally {
      setLoading(false);
    }
  };

  const loadContext = async (hit: SearchHit) => {
    setSelected(hit);
    setLoading(true);
    setError(null);
    try {
      const ctx = await observabilityApi.getArtifactContext(hit.id, { depth: 2, max_nodes: 50 });
      setContext(ctx);
    } catch (e) {
      setError(errMsg(e, t("observability.radar.loadError", "Kontext konnte nicht geladen werden.")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className={styles.section} data-testid="observability-radar-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.radar.title", "Artifact Context Radar")}</h2>
        <p className={styles.muted}>{t("observability.radar.help", "Upstream/Downstream-Trace, semantische Nachbarn, offene Risiken/Issues.")}</p>
      </div>
      <div className={styles.stateRow}>
        <span className={context?.stale || summary?.context_graph?.stale ? styles.badgeWarn : styles.badgeOk} data-testid="observability-radar-stale">
          {context?.stale || summary?.context_graph?.stale ? t("observability.partial", "Teilindex / stale") : t("observability.fresh", "Aktuell")}
        </span>
        <span className={styles.muted}>{t("observability.generatedAt", "Stand")}: {fmtTs(context?.generated_at ?? summary?.generated_at)}</span>
      </div>
      <div className={styles.row}>
        <input className={styles.input} data-testid="observability-radar-search-input" aria-label={t("observability.radar.search", "Artifact suchen...")} value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("observability.radar.search", "Artifact suchen...")} />
        <button type="button" className={styles.secondaryBtn} data-testid="observability-radar-search-btn" onClick={() => void runSearch()}>{t("common.search", "Suchen")}</button>
      </div>
      {error && <InlineAlert tone="error" testId="observability-radar-error">{error}</InlineAlert>}
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      <div className={styles.twoCol}>
        <div>
          <h3>{t("observability.radar.results", "Treffer")}</h3>
          <ul className={styles.nodeList} data-testid="observability-radar-results">
            {results.map((r) => {
              const dotStyle = { background: getArtifactTypeColorVar(r.artifact_type) };
              return (
                <li key={r.id}>
                  <button type="button" className={styles.nodeBtn} data-testid={`observability-radar-select-${r.id}`} onClick={() => void loadContext(r)}>
                    <span className={styles.dot} style={dotStyle} />
                    <span className={styles.nodeType}>{r.artifact_type}</span>
                    <span className={styles.nodeLabel}>{r.title || r.id}</span>
                  </button>
                </li>
              );
            })}
            {results.length === 0 && <li className={styles.muted}>{t("observability.empty", "Keine Daten.")}</li>}
          </ul>
        </div>
        <div>
          <h3>{t("observability.radar.context", "Kontext")}</h3>
          {!context || !selected ? <p className={styles.muted}>{t("observability.radar.select", "Treffer auswählen.")}</p> : (
            <div data-testid="observability-radar-context">
              <p><strong>{selected.artifact_type}</strong>: <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(selected.artifact_type, selected.id)}>{selected.title || selected.id}</button></p>
              <p className={styles.muted}>{t("observability.radar.upstream", "Upstream")}: {context.upstream.length} · {t("observability.radar.downstream", "Downstream")}: {context.downstream.length} · {t("observability.radar.semantic", "Semantic")}: {context.semantic.length}</p>
              <h4>{t("observability.radar.upstream", "Upstream")}</h4>
              <ul className={styles.edgeList}>{context.upstream.map((n) => <li key={`u-${n.artifact_id}-${n.link_type}`}><span className={styles.edgeSolid} /> <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(n.artifact_type, n.artifact_id)}>{n.title || n.artifact_id}</button> <span className={styles.muted}>{n.link_type}</span></li>)}</ul>
              <h4>{t("observability.radar.downstream", "Downstream")}</h4>
              <ul className={styles.edgeList}>{context.downstream.map((n) => <li key={`d-${n.artifact_id}-${n.link_type}`}><span className={styles.edgeSolid} /> <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(n.artifact_type, n.artifact_id)}>{n.title || n.artifact_id}</button> <span className={styles.muted}>{n.link_type}</span></li>)}</ul>
              <h4>{t("observability.radar.semantic", "Semantic Neighbors")}</h4>
              <ul className={styles.edgeList}>{context.semantic.map((n) => <li key={`s-${n.artifact_id}-${n.edge_kind}`}><span className={styles.edgeDashed} /> <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(n.artifact_type, n.artifact_id)}>{n.title || n.artifact_id}</button> <span className={styles.muted}>{n.edge_kind} ({Math.round(n.confidence * 100)}%)</span></li>)}</ul>
              <h4>{t("observability.radar.risksIssues", "Offene Risiken/Issues")}</h4>
              <ul className={styles.edgeList}>
                {context.open_risks.map((r) => <li key={`r-${String(r.id)}`}><button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact("Risk", String(r.id))}>Risk {String(r.id).slice(0, 8)}</button> <span className={styles.muted}>{String(r.status ?? "")}</span></li>)}
                {context.open_issues.map((i) => <li key={`i-${String(i.id)}`}><button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact("Issue", String(i.id))}>Issue {String(i.id).slice(0, 8)}</button> <span className={styles.muted}>{String(i.status ?? "")}</span></li>)}
                {context.open_risks.length === 0 && context.open_issues.length === 0 && <li className={styles.muted}>{t("observability.empty", "Keine Daten.")}</li>}
              </ul>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

function MemoryTimelinePanel({ workspaceId, summary }: { workspaceId: string; summary: ObservabilitySummary | null }): JSX.Element {
  const { t } = useTranslation();
  const tRef = useRef(t);
  tRef.current = t;
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const res = await memoryApi.listWorkspaceEntries(workspaceId, { scope: "workspace", page_size: 50 });
        if (!cancelled) setEntries(res.items || []);
      } catch (e) {
        if (!cancelled) setError(errMsg(e, tRef.current("observability.memory.loadError", "Memory-Einträge konnten nicht geladen werden.")));
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => { cancelled = true; };
  }, [workspaceId]);

  return (
    <section className={styles.section} data-testid="observability-memory-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.memory.title", "Memory Timeline")}</h2>
        <p className={styles.muted}>{t("observability.memory.help", "Workspace-Memory-Fakten über Zeit, inkl. Level/Status und Degraded-Markierung.")}</p>
      </div>
      <div className={styles.stateRow}>
        <span className={styles.badgeOk} data-testid="observability-memory-freshness">{t("observability.generatedAt", "Stand")}: {fmtTs(summary?.memory?.last_entry_at ?? summary?.generated_at)}</span>
        <span className={styles.muted}>{t("observability.memory.total", "Einträge")}: {summary?.memory?.total_entries ?? entries.length}</span>
      </div>
      {error && <InlineAlert tone="error" testId="observability-memory-error">{error}</InlineAlert>}
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      <ul className={styles.timeline} data-testid="observability-memory-timeline">
        {entries.map((e) => (
          <li key={e.entry_id} className={styles.timelineItem}>
            <div className={styles.timelineMeta}>
              <span className={styles.badgeNeutral}>{e.memory_level || "explicit/unknown"}</span>
              <span className={styles.muted}>{fmtTs(e.created_at)}</span>
              <span className={styles.muted}>{e.scope}</span>
            </div>
            <div className={styles.timelineContent}>{e.content}</div>
            <div className={styles.muted}>{e.artifact_id ? `artifact: ${e.artifact_id}` : "workspace-level"} {e.degraded ? "· degraded" : ""}</div>
          </li>
        ))}
        {entries.length === 0 && !loading && <li className={styles.muted}>{t("observability.empty", "Keine Daten.")}</li>}
      </ul>
    </section>
  );
}

function DerivationQueueBoard({ summary, loading, onRefresh }: { summary: ObservabilitySummary | null; loading: boolean; onRefresh: () => void }): JSX.Element {
  const { t } = useTranslation();
  const d = summary?.derivation ?? { available: false };
  const available = Boolean(d.available);
  const limited = Boolean(d.limited);
  return (
    <section className={styles.section} data-testid="observability-derivation-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.derivation.title", "Derivation / Queue Board")}</h2>
        <p className={styles.muted}>{t("observability.derivation.help", "Queue/Derivation-Status, Fehlerklassen, letzter Erfolg. Degraded/unsupported wird explizit angezeigt.")}</p>
      </div>
      <div className={styles.stateRow}>
        <span className={available ? styles.badgeOk : styles.badgeWarn} data-testid="observability-derivation-availability">
          {available ? t("observability.available", "Verfügbar") : limited ? t("observability.adminOnly", "Nur für System-Admins sichtbar") : t("observability.unavailable", "Nicht verfügbar")}
        </span>
        <button type="button" className={styles.secondaryBtn} onClick={onRefresh} data-testid="observability-derivation-refresh">{t("common.refresh", "Aktualisieren")}</button>
      </div>
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      <div className={styles.cards} data-testid="observability-derivation-cards">
        {Object.entries(d).filter(([k]) => k !== "available").map(([k, v]) => (
          <div key={k} className={styles.card}>
            <div className={styles.cardLabel}>{k}</div>
            <div className={styles.cardValue}>{typeof v === "object" ? JSON.stringify(v) : String(v ?? "—")}</div>
          </div>
        ))}
        {!available && <div className={styles.card}><div className={styles.cardLabel}>status</div><div className={styles.cardValue}>{String((d as { reason?: string; error?: string }).reason || (d as { error?: string }).error || "unknown")}</div></div>}
      </div>
      <p className={styles.muted} data-testid="observability-derivation-note">
        {t("observability.derivation.note", "Quelle: Memory-Derivation/Index-Health (System-Admin-Endpunkt) über Workspace-Observability-Summary. Bei fehlender Berechtigung wird kein falscher Erfolg angezeigt.")}
      </p>
    </section>
  );
}

function SearchExplainPanel({ workspaceId, onOpenArtifact }: { workspaceId: string; onOpenArtifact: (type: string, id: string) => void }): JSX.Element {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [meta, setMeta] = useState<{ degraded?: boolean; degraded_reason?: string; partial_index?: boolean | null; index_complete?: boolean | null; no_reliable_match?: boolean; min_score_applied?: number | null; mode_used?: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!query.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const res = await searchApi.search(query, workspaceId, { limit: 10, minScore: 0 });
      setHits(res.results);
      setMeta({
        degraded: res.degraded,
        degraded_reason: res.degraded_reason,
        partial_index: res.partial_index,
        index_complete: res.index_complete,
        no_reliable_match: res.no_reliable_match,
        min_score_applied: res.min_score_applied,
        mode_used: res.mode_used,
      });
    } catch (e) {
      setError(errMsg(e, t("observability.search.loadError", "Suche fehlgeschlagen.")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <section className={styles.section} data-testid="observability-search-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.search.title", "Search Explain View")}</h2>
        <p className={styles.muted}>{t("observability.search.help", "Score-Breakdown, Threshold, Partial-Index/Degraded-Warnungen.")}</p>
      </div>
      <div className={styles.row}>
        <input className={styles.input} data-testid="observability-search-input" aria-label={t("observability.search.placeholder", "Suchanfrage...")} value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("observability.search.placeholder", "Suchanfrage...")} />
        <button type="button" className={styles.secondaryBtn} data-testid="observability-search-run" onClick={() => void run()}>{t("common.search", "Suchen")}</button>
      </div>
      {error && <InlineAlert tone="error" testId="observability-search-error">{error}</InlineAlert>}
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      {meta && (
        <div className={styles.stateRow} data-testid="observability-search-meta">
          <span className={meta.degraded ? styles.badgeWarn : styles.badgeOk}>{meta.degraded ? `degraded: ${meta.degraded_reason || "yes"}` : "healthy"}</span>
          <span className={meta.partial_index ? styles.badgeWarn : styles.badgeOk}>index: {meta.partial_index ? "partial" : meta.index_complete === false ? "incomplete" : "complete/ok"}</span>
          <span className={styles.muted}>mode_used: {meta.mode_used || "—"}</span>
          <span className={styles.muted}>min_score: {meta.min_score_applied ?? "—"}</span>
          {meta.no_reliable_match && <span className={styles.badgeWarn}>no_reliable_match</span>}
        </div>
      )}
      <ul className={styles.hitList} data-testid="observability-search-hits">
        {hits.map((h) => (
          <li key={`${h.artifact_type}-${h.id}`} className={styles.hitItem}>
            <div className={styles.hitHeader}>
              <button type="button" className={styles.linkBtn} data-testid={`observability-search-hit-${h.id}`} onClick={() => onOpenArtifact(h.artifact_type, h.id)}>
                <span className={styles.nodeType}>{h.artifact_type}</span> {h.title || h.id}
              </button>
              <span className={styles.badgeNeutral}>score {h.relevance_score.toFixed(4)}</span>
              {h.similarity_raw != null && <span className={styles.muted}>raw {h.similarity_raw.toFixed(4)}</span>}
            </div>
            <pre className={styles.explain} data-testid={`observability-search-explain-${h.id}`}>{JSON.stringify(h.explain ?? h.score_breakdown ?? {}, null, 2)}</pre>
          </li>
        ))}
        {hits.length === 0 && !loading && <li className={styles.muted}>{t("observability.empty", "Keine Daten.")}</li>}
      </ul>
    </section>
  );
}

function ImpactHeatmapPanel({ workspaceId, onOpenArtifact }: { workspaceId: string; onOpenArtifact: (type: string, id: string) => void }): JSX.Element {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<SearchHit[]>([]);
  const [selected, setSelected] = useState<SearchHit | null>(null);
  const [impact, setImpact] = useState<Array<{ artifact_id: string; artifact_type: string; title: string; link_type: string; depth: number }>>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runSearch = async () => {
    if (!query.trim()) return;
    setLoading(true); setError(null);
    try {
      const res = await searchApi.search(query, workspaceId, { limit: 10, minScore: 0 });
      setResults(res.results);
    } catch (e) { setError(errMsg(e, t("observability.impact.searchError", "Suche fehlgeschlagen."))); }
    finally { setLoading(false); }
  };

  const loadImpact = async (hit: SearchHit) => {
    setSelected(hit);
    setLoading(true); setError(null);
    try {
      const rows = await traceabilityApi.impact(hit.id, { direction: "both", maxDepth: 4, limit: 100 });
      setImpact(rows as Array<{ artifact_id: string; artifact_type: string; title: string; link_type: string; depth: number }>);
    } catch (e) { setError(errMsg(e, t("observability.impact.loadError", "Impact konnte nicht geladen werden."))); }
    finally { setLoading(false); }
  };

  const grouped = useMemo(() => {
    const m = new Map<string, number>();
    for (const row of impact) m.set(row.artifact_type || "Unknown", (m.get(row.artifact_type || "Unknown") || 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [impact]);

  const max = Math.max(1, ...grouped.map(([, c]) => c));

  return (
    <section className={styles.section} data-testid="observability-impact-panel">
      <div className={styles.sectionHeader}>
        <h2>{t("observability.impact.title", "Impact Heatmap")}</h2>
        <p className={styles.muted}>{t("observability.impact.help", "Änderungsradius über verlinkte Artefakte/Tests/Risiken (Trace-Impact).")}</p>
      </div>
      <div className={styles.stateRow}>
        <span className={styles.badgeOk} data-testid="observability-impact-freshness">{t("observability.live", "Live-Abfrage")}</span>
        <span className={styles.muted}>{t("observability.impact.note", "Semantische Nachbarn sind im Radar/Graph-Tab sichtbar; Heatmap zeigt harten Trace-Radius.")}</span>
      </div>
      <div className={styles.row}>
        <input className={styles.input} data-testid="observability-impact-search-input" aria-label={t("observability.impact.search", "Artifact suchen...")} value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t("observability.impact.search", "Artifact suchen...")} />
        <button type="button" className={styles.secondaryBtn} data-testid="observability-impact-search-btn" onClick={() => void runSearch()}>{t("common.search", "Suchen")}</button>
      </div>
      {error && <InlineAlert tone="error" testId="observability-impact-error">{error}</InlineAlert>}
      {loading && <p className={styles.muted}>{t("common.loading", "Laden...")}</p>}
      <div className={styles.twoCol}>
        <div>
          <h3>{t("observability.radar.results", "Treffer")}</h3>
          <ul className={styles.nodeList}>
            {results.map((r) => {
              const dotStyle = { background: getArtifactTypeColorVar(r.artifact_type) };
              return (
                <li key={r.id}><button type="button" className={styles.nodeBtn} data-testid={`observability-impact-select-${r.id}`} onClick={() => void loadImpact(r)}><span className={styles.dot} style={dotStyle} /><span className={styles.nodeType}>{r.artifact_type}</span><span className={styles.nodeLabel}>{r.title || r.id}</span></button></li>
              );
            })}
          </ul>
        </div>
        <div>
          <h3>{t("observability.impact.radius", "Radius")}</h3>
          {!selected ? <p className={styles.muted}>{t("observability.radar.select", "Treffer auswählen.")}</p> : (
            <div data-testid="observability-impact-result">
              <p><strong>{selected.title || selected.id}</strong> — {impact.length} {t("observability.impact.nodes", "betroffene Knoten")}</p>
              <div className={styles.heatmap} data-testid="observability-impact-heatmap">
                {grouped.map(([type, count]) => {
                  const barStyle = { width: `${(count / max) * 100}%`, background: getArtifactTypeColorVar(type) };
                  return (
                    <div key={type} className={styles.heatRow}>
                      <span className={styles.heatLabel}>{type}</span>
                      <div className={styles.heatBarWrap}><div className={styles.heatBar} style={barStyle} /></div>
                      <span className={styles.heatCount}>{count}</span>
                    </div>
                  );
                })}
                {grouped.length === 0 && <p className={styles.muted}>{t("observability.empty", "Keine Daten.")}</p>}
              </div>
              <ul className={styles.edgeList}>
                {impact.slice(0, 60).map((n) => (
                  <li key={`${n.artifact_id}-${n.link_type}-${n.depth}`}>
                    <button type="button" className={styles.linkBtn} onClick={() => onOpenArtifact(n.artifact_type, n.artifact_id)}>{n.title || n.artifact_id}</button>
                    <span className={styles.muted}> {n.artifact_type} · {n.link_type} · depth {n.depth}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
