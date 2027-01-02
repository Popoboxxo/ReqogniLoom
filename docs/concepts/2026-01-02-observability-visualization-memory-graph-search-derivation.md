# Konzept: Observability für Memory, Graph, Suche und Ableitung (#2752)

## Status

- Issue: #2752 `[FEATURE][ANALYSIS] Visualization concept: memory, graph, search, and derivation observability`
- Datum: 2026-01-02
- Scope: Konzept + erste umsetzbare Observability-Oberfläche im Frontend (mit minimalen Read-only-REST-Endpunkten)

## Problem

ReqogniLoom besitzt bereits Honcho/Memory-Einträge, semantische Suche (Qdrant/pgvector-Hybrid), Trace-Links und den Context-Graph. Für Nutzer und Operatoren ist aber nicht sichtbar,

- welche Wissensobjekte miteinander verbunden sind,
- ob eine Verbindung hart (Trace-Link) oder weich/semantisch abgeleitet ist,
- wie aktuell/komplett der Index ist,
- warum ein Suchtreffer gerankt wurde,
- ob Ableitung/Queue/Index degradiert oder kaputt ist.

## Ziele

1. Sechs zusammenhängende Sichten definieren, die dieselben Domänenobjekte zeigen.
2. Jede Sicht macht Datenstand und Degraded/Partial-Index-Zustand explizit.
3. Klick auf Knoten/Eintrag öffnet das Quellartefakt bzw. den Memory-Eintrag.
4. Operatoren können kaputte Ableitung/Index-Zustände erkennen, ohne Logs zu lesen.
5. Umsetzung nutzt bestehende APIs/Services wieder; keine Fake-Daten.

## Nicht-Ziele

- Keine neue Graph-Datenbank, kein neues Event-Sourcing.
- Keine Schreibpfade aus der Observability-UI.
- Kein Vollausbau als separates Analytics-Produkt; Fokus auf diagnosefähige MVP-Sichten.

## Bestehende Datenquellen (Ist)

| Quelle | Vorhandene API/Service | Nutzen |
|---|---|---|
| Trace-Graph | `GET /api/v1/tracelinks/?workspace_id=...`, `GET /api/v1/traceability/impact/` | Harte Kanten, Impact-Radius |
| Context-Graph | `context_graph.models.ContextEdge`, `context_service.get_context/get_related`, `GET /api/v1/workspaces/{id}/context-graph-settings/` | Weiche Kanten, Stale-Status |
| Memory | `GET /api/v1/workspaces/{id}/memory/entries/`, `GET /api/v1/workspaces/{id}/memory/digest/`, `GET /api/v1/system/memory/health/` | Timeline, Digest, Derivation/Index-Health |
| Suche | `GET /api/v1/search/` (`explain`, `score_breakdown`, `degraded`, `partial_index`, `index_complete`, `min_score_applied`) | Search-Explain |
| Impact | `traceabilityApi.impact()` / Traceability-Service | Heatmap/Radius |

## Neue minimale Read-only-Endpunkte

Diese Endpunkte sind dünne Wrapper über bestehende Services/Queries:

- `GET /api/v1/artifacts/{artifact_id}/context/`
  - Wrapper über `application.context_service.get_context`.
  - Liefert `upstream/downstream/semantic/open_risks/open_issues/stale/generated_at/truncated`.
  - Nutzt bestehende Read-Permission-Prüfung des Context-Service.

- `GET /api/v1/workspaces/{workspace_id}/context-graph/edges/`
  - Listet `ContextEdge`-Datensätze workspace-/tenant-scoped (limitierbar).
  - Reichert Endpunkte über bestehende Traceability-Enrichment-Metadaten an.
  - Für Graph-Visualisierung ohne Admin-Rechte auf Settings.

- `GET /api/v1/workspaces/{workspace_id}/observability/`
  - Aggregiert Context-Graph-Status, Memory-Zähler, Trace-Link-Zähler, Warnungen.
  - Derivation/Index-Health wird best-effort aus `MemoryAdminService.get_derivation_health()` gelesen; bei fehlender Berechtigung explizit `limited/admin_only` statt Fake-Wert.

## Sichten (6)

### 1. Workspace Knowledge Graph

- **Knoten:** Artefakte (aus Trace-Links + Context-Edges). Memory-Facts/Terms können als nächste Ausbaustufe ergänzt werden; MVP zeigt relationale Knoten mit Typ/Farbe.
- **Kanten:**
  - hard trace = solid (`TraceLink.link_type`)
  - soft/semantic = dashed (`ContextEdge.edge_kind`, `confidence`, `origin`)
  - semantic neighbors = dotted/als semantische Kanten im selben Panel ausgewiesen (Edge-Typ/Origin sichtbar)
- **Filter:** Textfilter nach Label/Typ (MVP); Erweiterung: confidence/source/type.
- **Freshness:** `context_graph.stale` + `generated_at`.
- **Klick:** öffnet Artefakt-Route.

### 2. Artifact Context Radar

- **Input:** Artefaktsuche.
- **Daten:** `artifact context` Endpoint (upstream/downstream/semantic/open_risks/open_issues).
- **Darstellung:** Listen/Radar-Sektionen pro Beziehungstyp; semantische Kanten mit Konfidenz.
- **Freshness:** `context.stale` und `generated_at`.
- **Klick:** Artefakt/Issue/Risk öffnen.

### 3. Memory Timeline

- **Daten:** `memoryApi.listEntries` (workspace scope).
- **Darstellung:** chronologische Einträge mit `memory_level` (explicit/deductive/inductive/contradiction wenn vorhanden), Scope, Zeitstempel.
- **Freshness:** letzter Eintrag / Summary-Zeitstempel.
- **Degraded:** Einträge tragen `degraded`; leere Liste ist explizit "keine Daten".
- **Klick:** Memory-Seite ist verlinkbar; Eintrag-ID sichtbar.

### 4. Derivation/Queue Board

- **Daten:** Observability-Summary (`derivation` Block) aus Memory Health.
- **Darstellung:** Karten für Statusfelder (Queue processed/errored/pending, error classes, last success/refresh, backend status).
- **Degraded/Unsupported:** explizite Badges (`available`, `admin_only`, `unavailable`).
- **Operator-Nutzen:** kaputte Ableitung/Index ohne Log-Suche erkennbar.

### 5. Search Explain View

- **Daten:** `searchApi.search` mit `explain`/`score_breakdown`/`partial_index`/`index_complete`/`degraded`/`min_score_applied`.
- **Darstellung:** Trefferliste + Score + raw similarity + JSON-Explain.
- **Degraded/Partial:** sichtbare Warn-Badges.
- **Klick:** Treffer öffnet Quellartefakt.

### 6. Impact Heatmap

- **Daten:** `traceabilityApi.impact` (both, depth-limit).
- **Darstellung:** Heat-Bars nach Artefakttyp + betroffene Knotenliste.
- **Freshness:** Live-Abfrage (Zeitpunkt der Abfrage sichtbar im UI-Kontext).
- **Semantik:** harter Trace-Radius; semantische Nachbarn bleiben im Graph/Radar sichtbar (nicht als harter Trace behauptet).
- **Klick:** betroffener Knoten öffnet Artefakt.

## Edge-Semantik

| Typ | Bedeutung | Darstellung | Quelle |
|---|---|---|---|
| Hard trace | bestätigter Trace-Link | solid | `TraceLink` / Traceability API |
| Soft/semantic | abgeleitete/semantische Beziehung | dashed | `ContextEdge` |
| Semantic neighbor | semantischer Nachbar aus Kontextabfrage | dashed/dotted label | `context_service.get_context().semantic` |

Regel: Soft-Kanten werden nie als Trace-Links gespeichert oder als Coverage-Beweis behandelt.

## Freshness / Degraded / Partial-Index

Jede Sicht zeigt mindestens einen Status:

- `generated_at` oder "Live-Abfrage"
- `stale` (Context-Graph)
- `degraded` / `degraded_reason`
- `partial_index` / `index_complete` / `no_reliable_match`
- Admin-only Limitation als expliziter Zustand (`DERIVATION_ADMIN_ONLY`)

Kein stiller Fallback auf Fake-Daten.

## Acceptance-Mapping

| Acceptance Criterion | Umsetzung |
|---|---|
| Each view states data freshness and partial-index/degraded state | Meta-Bar + panel-spezifische Badges (`stale`, `degraded`, `partial_index`, `admin_only`, `Live-Abfrage`) |
| Clicking a node opens source artifact/memory entry | `tryGetArtifactRoute` Navigation für Artefaktknoten/Treffer/Impact-Knoten; Memory-Einträge zeigen Quelle/ID |
| Graph distinguishes hard trace vs soft/semantic edge | Solid vs dashed Linien/Legende + Edge-Typ/Origin/Confidence |
| Operators can identify broken derivation/index from dashboard | Derivation/Queue Board + Warnungen + Health-Degraded-Badges |

## Umsetzung (MVP)

- Frontend: `frontend/src/components/Observability/ObservabilityPage.tsx|.module.css|.test.tsx`
- Route: `/observability` (NavigationShell + Sidebar)
- API Client: `frontend/src/api/observability.ts`
- Backend: `backend/rest_api/observability_views.py`, URL-Wiring in `backend/rest_api/urls.py`
- Tests: Frontend Vitest; Backend REST-Tests für neue Endpunkte.

## Erweiterungen (Folge)

- Echte Graph-Layout-Engine (force layout) bei größeren Datenmengen.
- Memory-Artifact/Term-Knoten als eigene Node-Typen im Graph.
- Impact-Overlay (semantic neighbors) direkt in Heatmap.
- Workspace-weiter Memory-Level-Aggregation aus Backend-Metadaten (wenn persistiert).
- Drilldown auf konkrete Queue-Items/Fehlerklassen mit auditierbarer Fehlerhistorie.
