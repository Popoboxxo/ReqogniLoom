# Backend — Audit 2026-12-04

## Scope & Methode

Statische, evidenzbasierte Prüfung von `backend/` auf Baseline `main` = `a274309a` im Worktree `.tmp/wt-audit`. Schwerpunkte: Layer-2-Fassade, Transaktionen/`on_commit`, Concurrency/Idempotenz, stille Fehler, REST↔MCP-Fehlervertrag, N+1/unbounded Querysets, sowie die vom Auftrag genannten Hotspots und Neuerungen (D5 `impact_on_submit`, Capture, MCP-Counter-Split, Backup-Streaming). Ergänzend: `docs/audit/2026-11-16-deep-dive-findings.md` gegengeprüft und der Status der dortigen APP-/API-/PERF-/L1-/R2S-Findings am aktuellen Code verifiziert. Keine Tests, keine Laufzeit-Reproduktion (CI auf `main` wird als grün angenommen); repowise-Index (3 Tage alt) nur richtungsweisend.

**Kurzfazit:** Die im Vor-Audit als High geführten Integritätsfunde sind weitgehend behoben (siehe „Bestätigt behoben"). Verbleibendes Risiko liegt bei unveränderten Skalierungs-Schulden (PERF-001/003/005) und neuen, konkreten Transaktions-/Idempotenzfehlern im D5- und Capture-Pfad.

## Findings

### AUD-2026-12-04-BE-01 — Allocation-View materialisiert den ganzen Workspace pro Request
- Severity: high
- Confidence: high
- Area: `backend/application/allocation_view_service.py`
- Evidence: `allocation_view_service.py:71-75` lädt **alle** `ArchitectureElement`-Row-Values, `:93-105` **alle** `Requirement`, `:106-117` ein `Artifact`-Lookup über sämtliche IDs, `:197-198` baut für jede Zeile ein Dict, `:236` filtert in Python, `:243` schneidet erst danach `[offset:offset+page_size]`. Es gibt kein `order_by` → Pagination ist zusätzlich nicht deterministisch. Der `page_size`-Deckel (200–500, `:52-57`) begrenzt nur die Ausgabe, nicht Aufwand/Speicher.
- Impact: Speicher-/CPU-Kosten O(Elemente+Requirements) pro Request und Workspace-Größe statt O(page_size). Bei großen Workspaces CPU-/RAM-Spitzen und instabile Seitenfenster. Entspricht dem bewusst zurückgestellten **PERF-001** (Status dort: zurückgestellt, nicht fixed).
- Recommendation: Filter (allocated/intent/tier/type/state/q/open/subtree) in den QuerySet ziehen; `order_by("sort_key","id")`; DB-seitig `LIMIT/OFFSET`; `meta.total`/Zähler per `COUNT`/`FILTER`-Aggregat.
- Effort: L
- Status: open (PERF-001)

### AUD-2026-12-04-BE-02 — Tenant-Suche: O(Typen × Workspaces)-Fan-out und Fulltext ohne LIMIT
- Severity: high
- Confidence: high
- Area: `backend/application/search_service.py`
- Evidence: `search_service.py:2400-2445` (`_search_multi_workspace`) iteriert `for entity_type in entity_types:` × `for ws_id in workspace_ids:` und ruft je Paar `_port_entity_hits` **und** `_search_entity_type`; jeder Aufruf löst Fulltext-/Lexical-Passes (und ggf. Qdrant/pgvector) aus. `:1547-1566` setzt `LIMIT` nur für `permission_scoped`-Typen (TraceLink/Icd); die übrigen Typen laufen ungecappt, obwohl laut `:2194-2200` nur Requirement/ArchitectureElement/TestCase einen GIN-Expression-Index besitzen.
- Impact: Bei ~12 Typen und W Workspaces ~12×W×(2–3 SQL + 1 Vektor)-Roundtrips pro Suche; für die 9 nicht-indizierten Typen zusätzlich sequenzielle Scans. Das ist der im Code selbst als offen dokumentierte Stand (**PERF-003/PERF-005**; PERF-005 wurde in S2.2 nicht als fixed geführt).
- Recommendation: Eine `query_entities`-Anfrage pro Workspace über alle Typen; Workspace-/Tenant-Filter in weniger SQL-Passes; einheitliches `LIMIT` je Fulltext-Pass; GIN-Index-Ausbau (DB-Domäne) vorher mit `EXPLAIN`.
- Effort: L
- Status: open (PERF-003/PERF-005)

### AUD-2026-12-04-BE-03 — D5: `impact_on_submit=async` dispatcht den Refresh vor statt nach dem Submit
- Severity: medium
- Confidence: high
- Area: `backend/application/workflow_facade.py`, `backend/workflow/change_impact_on_submit.py`
- Evidence: `WorkflowFacade.transition()` ruft `self._maybe_auto_analyze_on_submit(...)` in `workflow_facade.py:208` auf, **bevor** die Transitions-Transaktion in `:217` (`with transaction.atomic():`) geöffnet wird. Die Async-Variante registriert `transaction.on_commit(_refresh)` in `change_impact_on_submit.py:114`. Außerhalb einer offenen Transaktion führt Django `on_commit`-Callbacks sofort aus. `change_request_service.transition_status` ist `@transaction.atomic` (`change_request_service.py:803`) und verzögert korrekt – die generische Route `POST .../transitions/` (`rest_api/mixins/workflow_transitions.py:393-394,562-571`) und MCP `review.approve` (`mcp_server/tools/review.py:448`) rufen die Fassade dagegen ohne äußere Transaktion auf.
- Impact: Der als „refresh after the submit commits" dokumentierte Lauf (`change_impact_on_submit.py:30-34,56-71`) startet bei direkter Fassaden-Nutzung **vor** dem Submit. Schlägt die Transition danach fehl (z. B. Version/Status), wurde trotzdem bezahlt analysiert und ein pending-Run erzeugt; das Verhalten ist transportabhängig.
- Recommendation: `on_commit` erst innerhalb der Transitions-Transaktion registrieren (Aufruf nach `:217` verschieben oder `transaction.atomic()` um den Registrierungspunkt legen); Regressionstest „async mode + abgelehnter Submit ⇒ kein Run".
- Effort: S
- Status: open

### AUD-2026-12-04-BE-04 — Inline-`on_submit` hält eine DB-Transaktion über den LLM-Call offen
- Severity: medium
- Confidence: high
- Area: `backend/workflow/change_impact_on_submit.py`, `backend/application/change_impact_engine.py`
- Evidence: `change_impact_on_submit.py:206-214` klammert `ChangeImpactEngine().analyze(...)` **und** `generate_summary(...)` in ein `transaction.atomic()`. Ist `change_impact.llm_annotation` aktiv (`change_impact_policy.py:176-179`, Default false, im Extended-Preset typischerweise an), ruft `ChangeImpactEngine.analyze` nach dem Persist `self._annotate_findings(...)` (`change_impact_engine.py:700-705`) – ein Provider-Call – innerhalb derselben Transaktion. Der 120-s-Budgetcheck (`change_impact_on_submit.py:227-233`) greift erst **nach** Abschluss.
- Impact: Transaktion und DB-Verbindung bleiben über einen externen Netzwerk-/Inferenz-Call offen; unter Last Verbindungs-/Lock-Haltezeiten bis in den Minutenbereich, ohne dass das Budget den Lauf abbrechen kann.
- Recommendation: Analyse persistieren/committen, dann Annotation außerhalb der Transaktion (oder in eigener Transaktion) ausführen; Budget als Deadline vor dem Call durchsetzen.
- Effort: M
- Status: open

### AUD-2026-12-04-BE-05 — Ungeschützter Celery-Dispatch in `on_commit` ⇒ 500 nach persistiertem Write
- Severity: medium
- Confidence: high
- Area: `backend/application/change_impact_dispatch.py`
- Evidence: `change_impact_dispatch.py:179` registriert `transaction.on_commit(lambda: run_change_impact_analysis.delay(**payload))` ohne `try/except`. `create_pending_run` (`:126-144`) legt die `pending`-Zeile im Autocommit an. Wird `dispatch_async_run` aus `change_impact_analyze_service.py:269` (manueller REST/MCP-Trigger) ohne äußere Transaktion aufgerufen, feuert der Callback sofort; ein Broker-/Redis-Ausfall lässt `.delay` raisen.
- Impact: Der Aufrufer erhält einen 500, obwohl der `pending`-Run bereits existiert und nie ausgeführt wird (Watchdog räumt ihn erst nach Timeout ab). Retry erzeugt einen zweiten pending-Run; der eigentliche Write ist aus Client-Sicht „fehlgeschlagen".
- Recommendation: Dispatch in `try/except` kapseln, Run bei Dispatch-Fehler auf `failed` setzen (oder Zeile nicht anlegen) und einen typisierten `SERVICE_UNAVAILABLE` zurückgeben; alternativ eine Outbox für Task-Dispatch nutzen.
- Effort: S
- Status: open

### AUD-2026-12-04-BE-06 — Capture: Audit-Eintrag außerhalb der Persist-Transaktion
- Severity: medium
- Confidence: high
- Area: `backend/application/capture_service.py`
- Evidence: `capture_service.py:949-1001` schreibt alle Suggestions in **einem** `transaction.atomic()`; dieses endet mit `return created, False`. Der Audit-Aufruf folgt erst danach in `:372-386` (`self._audit(...)`) im Autocommit. `application/base.py:860-864` fordert dagegen explizit „entry written in the same transaction as the mutation; a rollback removes both".
- Impact: (a) Stirbt der Prozess zwischen Commit und Audit, existieren Suggestions ohne Audit-Trail; (b) schlägt der Audit-Write fehl, antwortet die API 500, obwohl die Suggestions persistiert sind – ein Retry mit demselben Idempotenz-Key liefert dann `skipped.duplicate`, der Vorgang ist nicht mehr auditierbar. REQ-L2-AL-004 wird auf diesem Pfad verletzt.
- Recommendation: `_persist` und `_audit` in dieselbe Transaktion ziehen (Audit innerhalb des `atomic()`-Blocks, nach den Creates) und den `raced`-Fall vor dem Audit behandeln.
- Effort: S
- Status: open

### AUD-2026-12-04-BE-07 — ReqIF: `_apply_hierarchy` schluckt Fehler ohne Savepoint
- Severity: medium
- Confidence: high
- Area: `backend/application/reqif_import_service.py`
- Evidence: `reqif_import_service.py:2083-2089` ruft `child_artifact.save(update_fields=["parent"])` in einem `try/except Exception`, loggt und macht weiter – **ohne** `transaction.atomic()`-Savepoint. Der Aufruf liegt direkt im äußeren Import-`atomic()` (`:862`, Aufruf `:967`). Danach läuft `assign_sort_keys_in_order(ordered)` (`:2097-2099`) weitere Queries.
- Impact: Bei einem DB-Fehler ist die äußere Transaktion „aborted"; die Folge-Query wirft `TransactionManagementError`, der gesamte Import bricht mit 500/502 ab (statt den einen Knoten zu melden). Bei einem Nicht-DB-Fehler läuft der Import weiter und meldet `success=True`, obwohl die Hierarchie unvollständig ist. Kein Report-Item markiert den Fehler.
- Recommendation: Den `save` in ein eigenes `with transaction.atomic()` (Savepoint) legen und den Fehler als `FAILED`-Item in `needs_report`/`reqs_report` zählen; alternativ hierarchiefreies Import-Ergebnis explizit als Warnung + `success=False`.
- Effort: S
- Status: open

### AUD-2026-12-04-BE-08 — ReqIF-Import bis 5000 Objekte/20 MB synchron im Request, eine lange Transaktion
- Severity: medium
- Confidence: high
- Area: `backend/application/reqif_import_service.py`, `backend/rest_api/views_io.py`
- Evidence: `reqif_import_service.py:220` `_MAX_SPEC_OBJECTS = 5000`, `:223` `_MAX_DOCUMENT_CHARS = 20 MB`; `:862` öffnet **eine** äußere Transaktion um die komplette Schleife inkl. Hierarchie- und Relationsanwendung. Der REST-Pfad ruft `svc.import_reqif(...)` synchron im Request auf (`views_io.py:1521-1531`); ein Async-/Task-Zweig existiert nicht.
- Impact: Ein großer Import hält eine Transaktion über potenziell Minuten, belegt eine Worker-/Gunicorn-Verbindung und blockiert konkurrierende Schreiber auf denselben Zeilen; ein Client-/Proxy-Timeout bricht den Request (und damit den Import) ohne Report ab.
- Recommendation: Importer als Celery-Task mit Statuszeile (analog ZIP-Export) oder Chunking mit Savepoints je N Objekten; ein hartes `statement_timeout`/Job-Timeout und ein 202-Antwortpfad.
- Effort: L
- Status: open

### AUD-2026-12-04-BE-09 — ZIP-Snapshot-Export hält den Workspace komplett im RAM (trotz „Streaming")
- Severity: medium
- Confidence: high
- Area: `backend/application/workspace_snapshot_service.py`, `backend/application/zip_snapshot_export_service.py`
- Evidence: `workspace_snapshot_service.py:88-95` baut `entities` als `dict[str, list]` per List-Comprehension über **alle** Zeilen jedes Entitätstyps; `:104` hasht per `json.dumps(gesamtes Dokument)` (`:110`) – eine zweite Vollserialisierung. `zip_snapshot_export_service.py:322-338` reicht dieses Dict an `_write_archive` weiter, das erst beim Schreiben streamt.
- Impact: Der „streaming"-Worker (`#2175`-Optimierung betraf nur den DB-`dumpdata`) hält 2–3× die Workspace-Datenmenge im Speicher; mehrere parallele Exporte können den Celery-Worker OOM-killen. Der Metadaten-Row bleibt dann auf `in_progress` (kein Stale-Sweep, nur `failed` im `except`).
- Recommendation: Snapshot je Entitätstyp als Iterator/`values().iterator()` direkt in die ZIP schreiben und den Content-Hash inkrementell bilden; `in_progress`-Zeilen per Watchdog auf `failed` setzen.
- Effort: L
- Status: open

### AUD-2026-12-04-BE-10 — `saved_view.apply` lädt alle Treffer und paginiert in Python
- Severity: medium
- Confidence: high
- Area: `backend/application/saved_view_service.py`, `backend/mcp_server/tools/saved_view.py`
- Evidence: `saved_view_service.py:574-583` ruft `service.query(...)` und dann `serialize_rows(ctx, list(queryset), ...)` – die vollständige Treffermenge. Der MCP-Handler `mcp_server/tools/saved_view.py:195,213-218` holt dieses Komplettergebnis, schneidet `rows[offset:offset+page_size]` und setzt `count = len(result.rows)`.
- Impact: Eine gespeicherte View ohne einschränkenden Filter materialisiert und serialisiert den gesamten Workspace pro Aufruf; `count` erzwingt das zusätzlich. Unbounded Query auf einem Read-Hotpath.
- Recommendation: `limit/offset` in `TableQueryService.query` durchreichen, `count()` separat per SQL, nur die Seite serialisieren.
- Effort: M
- Status: open

### AUD-2026-12-04-BE-11 — Status-Filter in Requirement-/TestCase-Listen materialisiert alle IDs
- Severity: medium
- Confidence: high
- Area: `backend/application/requirement_service.py`, `backend/application/test_service.py`
- Evidence: `requirement_service.py:1496-1506`: `rows = list(qs.values("id"))`, dann `state_reader.current_states(..., (row["id"] ...))` über **alle** Zeilen, dann `qs.filter(id__in=matching_ids)`. Identisch in `test_service.py:812-823`. `current_states` baut daraus ein `item_id__in=[...]` (`workflow/state_reader.py:135-145`) und zusätzlich einen `outdated_ids(...).filter(id__in=ids)`-Pass.
- Impact: Jede Listen-Anfrage mit `?status=` liest alle Entity-IDs des Workspace und erzeugt ein riesiges `IN` (bei >~65k IDs sogar Parameterlimit-Risiko); Pagination hilft nicht, weil der Filter vor dem Slice läuft.
- Recommendation: Statusfilter über einen Join/Subquery auf `WorkflowItemState` (plus `Artifact.lifecycle_status`-Ausschluss) in SQL ausdrücken statt Python-Mapping; Fallback „kein State ⇒ initial state" per `COALESCE`/`LEFT JOIN`.
- Effort: M
- Status: open

### AUD-2026-12-04-BE-12 — QualityAssessment-Sweep bestimmt „latest" ohne ORDER BY
- Severity: low
- Confidence: high
- Area: `backend/application/quality_auto_assess.py`
- Evidence: `quality_auto_assess.py:255-259`: `latest = dict(QualityAssessment.objects.filter(tenant_id=...).values_list("entity_id", "created_at"))`. `QualityAssessment` ist append-only mit einer Zeile **pro Lauf** (`persistence/models.py:5306-5310`, `:5323`), hat kein `Meta.ordering`; `dict()` behält die zuletzt gelieferte Zeile in undefinierter DB-Reihenfolge.
- Impact: Der als „oldest assessed" beworbene Sweep sortiert mit einem beliebigen Zeitstempel der Historie; mehrfach bewertete Entitäten werden erneut ausgewählt, andere benachteiligt. Wegen des Throttles meist nur verschwendete Iterationen, aber die Auswahl ist nicht die dokumentierte.
- Recommendation: `values("entity_id").annotate(latest=Max("created_at"))` oder `.order_by("entity_id","created_at")` vor dem `dict()`.
- Effort: S
- Status: open

### AUD-2026-12-04-BE-13 — SSE-Generator schluckt `asyncio.CancelledError`
- Severity: low
- Confidence: high
- Area: `backend/mcp_server/sse_pubsub.py`
- Evidence: `sse_pubsub.py:275-276`: `except asyncio.CancelledError: pass` im Async-Generator. `CancelledError` ist ab Python 3.8 `BaseException` und signalisiert Task-Abbruch/Shutdown.
- Impact: Ein Abbruch (Client-Disconnect, ASGI-Shutdown, Reload) wird verschluckt; der Generator kann bis zum nächsten `await` weiterlaufen bzw. Cleanup verzögern, statt sauber zu terminieren.
- Recommendation: `except asyncio.CancelledError: raise` (nur Cleanup im `finally`), ggf. `GeneratorExit` separat behandeln.
- Effort: S
- Status: open

### AUD-2026-12-04-BE-14 — SSE-`endpoint`-Event wirbt weiter für `?session_id=` in der URL
- Severity: low
- Confidence: high
- Area: `backend/mcp_server/views.py`
- Evidence: `views.py:1241-1248` baut `endpoint = f"{prefix}/mcp/messages/?session_id={session_id}"` und schickt ihn im SSE-`endpoint`-Event. Derselbe Code erklärt `?session_id=` als geleaktes Credential in Logs/History (`:328-334,342-362`) und hält den Header nur als „primary"; der Query-Fallback ist bis `2027-04-01` befristet (`:334`).
- Impact: Da native `EventSource` keine Header setzen kann, werden Clients vom Server selbst dauerhaft auf den unsicheren Query-Kanal gelenkt; der Deprecation-/Sunset-Hinweis erreicht genau die Clients nicht, die ihn bräuchten.
- Recommendation: `endpoint` ohne Query ausliefern (Session-ID im `Mcp-Session-Id`-Header beim POST verlangen) oder einen kurzlebigen Einmal-Token im Query statt der Session-ID verwenden; Sunset deutlich vorziehen.
- Effort: M
- Status: open (API-002-Rest)

### AUD-2026-12-04-BE-15 — ChangeImpact-Fehlertext wird roh persistiert und ausgeliefert
- Severity: low
- Confidence: high
- Area: `backend/application/change_impact_async.py`
- Evidence: `change_impact_async.py:218-227` (`_mark_failed`) schreibt `error=f"{type(exc).__name__}: {exc}"[:4000]` in `ChangeImpactRun.error`; dieses Feld ist Teil des Run-DTO (`change_impact_analyze_service`, `_run_dto`) und wird über `impact_run`/`impact_context` an Clients ausgeliefert.
- Impact: Bei einer DB-/Provider-Exception können SQL-Fragmente, Constraint-/Tabellennamen oder Provider-Details an den Aufrufer gelangen (CWE-209), obwohl die übrigen Pfade maskieren (`mcp_server/tools/base.py:855-860`).
- Recommendation: Nur Fehlerklasse + stabilen Code speichern, Rohtext loggen; die Antwort auf `{code, message}` beschränken.
- Effort: S
- Status: open (Cross-Domain security)

### AUD-2026-12-04-BE-16 — MCP-Transport validiert das Credential zweimal pro Request
- Severity: low
- Confidence: medium
- Area: `backend/mcp_server/views.py`
- Evidence: `views.py:570-571` ruft `_credential_is_valid(api_key)` (→ `AuthenticationService.validate_api_key`, `:266-295`) vor dem Per-Key-Throttle; der Dispatch authentifiziert danach erneut – im Docstring selbst als bewusster Zusatz-Lookup benannt (`:276-277`).
- Impact: Jeder MCP-HTTP-Request macht zwei Credential-Validierungen (Hash-/DB-Last). Unter Last verdoppelt das die Auth-Kosten; der Nutzen (kein Bucket pro Fantasie-Key) bliebe mit einem gecachten Ergebnis desselben Requests erhalten.
- Recommendation: Ergebnis der Vorab-Validierung an den Handler durchreichen (Request-Kontext/Cache) und dort wiederverwenden.
- Effort: S
- Status: open (info-nah)

### AUD-2026-12-04-BE-17 — Eingefrorene 60+-Modul-Import-SCC ohne Burn-down
- Severity: low
- Confidence: high
- Area: `backend/tests/test_architecture_contracts.py`
- Evidence: `test_architecture_contracts.py:297-458` friert zwei SCCs ein; der zweite umfasst ~60 `application.*`-Module (u. a. `base`, `event_bus`, `tasks`, `requirement_service`, `search_service`) und wurde am `2026-11-21` um ZIP-/Snapshot-Module **erweitert** (Kommentar `:440-457`). Der Ratchet verhindert neue Kanten, aber nicht das Wachstum durch „beitretende" Module.
- Impact: Der in ADR-01 versprochene Einschnitt ist dauerhaft aufgeschoben; jede neue Service-Datei läuft Gefahr, in die SCC aufgenommen zu werden (der ZIP-Fall zeigt das Muster). Import-Reihenfolge und Test-Isolation bleiben fragil.
- Recommendation: Pro Quartal ein Modul aus der SCC lösen (Start: `tier_compute`/`tier_ladder_service`, dann `notification`↔`comment`), Allowlist-Einträge mit Ablaufdatum versehen; Beitritt neuer Module nur mit begründeter Ausnahme.
- Effort: L
- Status: open (R2S-002/R2S-009)

## Bestätigt behoben / nicht mehr reproduzierbar (Vor-Audit)

- **APP-001**: `run_sweep` armt jetzt beide Isolationsebenen (`quality_auto_assess.py:247-254,292-302`); der Event-Task armt ebenfalls (`application/tasks.py:384-389`). Kein Restfund.
- **APP-002**: `artifact_freeze.is_frozen` loggt und wirft `ArtifactFreezeLookupError` (fail-closed, `artifact_freeze.py:26-108`).
- **APP-003**: `is_change_reason_required` re-raised `CrossTenantWorkspaceError` und antwortet sonst `True` (fail-closed, `preset_policy_service.py:106-131`).
- **APP-004/005/006**: Tie-Breaker vorhanden (`context_service.py:274`, `change_request_service.py:1633-1635`, `risk_service.py:650,676,715,739`).
- **API-001**: `_latest_proposal_actor` bleibt scoped, die frühere Begründung ist widerrufen; Auth aktiviert Tenant vor der View (`workflow_transitions.py:133-143`).
- **API-002** (Großteil): Header ist primär, DELETE verlangt die gebundene Key (konstantzeit, `views.py:746-769`); Rest siehe BE-14.
- **API-003/004/005/006/007/008**: Notifications id-exempt (`protocol_handler.py:451-467`), numerischer `error.code` in Transport-Envelopes (`views.py:75-83,860-864`), Manifest bricht bei Namenskollision ab (`export_tool_manifest.py:46-89`), OpenAPI deklariert 405/415 (`openapi.py:150-194`), SSE fängt `ImproperlyConfigured` (`views.py:238-263,1161,1199`), zentrale Exception→Code-Map (`mcp_server/tools/base.py:620-734`).
- **L1-002**: Advisory-Lock je Tenant vor dem ersten Read in create/update/delete (`trace_link_manager.py:359-385`, `persistence/advisory_locks.py`).
- **R2S-002/003**: keine Wildcard-Re-Exports mehr (`services.py:185-225`), keine direkten ORM-Queries in `mcp_server/tools/users.py`/`cross_cutting.py` (nur Typ-/Enum-Imports verblieben).
- **PERF-002/010**: laut Gate-Protokoll S2.1/S2.2 erledigt; im Code keine Gegenprobe nötig.

## Cross-Domain

- **security**: `BackupService.create_backup` dumpt die gesamte Instanz (`admin_ops/services/backup_service.py:316`) – der Backup-Blob enthält Passwort-Hashes, API-Key-Hashes und alle Tenant-Daten; Zugriff ist nur `_assert_permission(ctx,"admin")` (Workspace-/Tenant-Admin?), das gehört zur Security-Domäne (Scope vs. System-Admin, Verschlüsselung des Backups).
- **security**: BE-14 (Session-ID in URL) und BE-15 (Rohtext-Leak) sind Security-nah, hier nur wegen des Backend-Pfads geführt.
- **database**: BE-02 (fehlende GIN-Indizes, fehlendes LIMIT) und BE-01 (Pagination ohne Order) brauchen DB-seitige Index-/Plan-Prüfung; `models.py` ist mit 5414 nloc ein Monolith, aber ohne DB-Befund.
- **frontend**: keine Backend-Findings mit Frontend-Ursache; API-Contract-Änderungen (BE-03) ändern nur Timing, nicht das Response-Schema.
- **docs-se**: Der Code enthält viele „bewusst akzeptiert/zurückgestellt"-Kommentare (PERF-001, R2S-002); die Doku sollte diese Schulden als offen führen, nicht als erledigt.

## Coverage & Grenzen

- **Geprüft:** `application/`-Fassade und Transaktionsgrenzen (capture, change-impact/D5, import/reqif, snapshot/zip, saved views, allocation, search, quality sweep), `rest_api` (error envelope, transitions, import/export, views-Dateien), `mcp_server` (Transport-Throttling, Session-Handling, Fehler-Mapping, SSE), `workflow` (Facade, Precondition-Gate, Outbox/Event-Bus), `persistence` (TenantManager, Advisory Locks), Architektur-Ratchet.
- **Nicht geprüft / bewusst ausgelassen:** vollständige 103 Service-Dateien; Migrationen/RLS-Policies (DB-Domäne); konkrete Query-Pläne (`EXPLAIN`), Last-/Speichermessungen; ASGI-Deploy-Verhalten außerhalb der SSE-Pfade; Android/Frontend/CI. Keine Testläufe, keine HTTP-Reproduktion; CI auf `main` wird als grün angenommen.
- **Einschränkung:** repowise-Index ist 3 Tage alt (Commit-Stand nicht identisch mit `a274309a`), nur zur Priorisierung genutzt. `backend/rest_api/views.py` ist inzwischen nur 414 nloc (Refactor in `views_*.py`), der frühere Monolith-Befund ist damit erledigt.

## 10-Zeilen-Zusammenfassung

1. Vor-Audit-Highs APP-001/002/003, API-001…008, L1-002 sowie APP-004/005/006 sind am Code bestätigt behoben.
2. Offen bleiben die bewusst zurückgestellten Skalierungsfunde PERF-001 (Allocation-View) und PERF-003/005 (Tenant-Suche/Fulltext).
3. Neu: D5-`async`-Refresh feuert vor statt nach dem Submit, weil `on_commit` außerhalb der Transaktion registriert wird.
4. Neu: Inline-`on_submit` hält eine DB-Transaktion über den (optionalen) LLM-Annotations-Call offen.
5. Neu: `enqueue_pending_run` dispatcht Celery ungeschützt → 500 nach persistiertem `pending`-Run bei Broker-Ausfall.
6. Neu: Capture schreibt den Audit-Eintrag außerhalb der Persist-Transaktion (Audit/Write können divergieren).
7. Neu: ReqIF-Hierarchie-Speicherfehler werden ohne Savepoint geschluckt → Transaktionsvergiftung oder stiller Erfolg mit kaputter Hierarchie.
8. Neu: ZIP-Snapshot-Export materialisiert den ganzen Workspace im RAM; ReqIF-Import läuft bis 5000 Objekte synchron im Request.
9. Mittel: `saved_view.apply` und Status-Filter in Requirement/TestCase-Listen materialisieren alle Zeilen/IDs.
10. Niedrig: Qualitäts-Sweep-„latest" ohne ORDER BY, SSE-`CancelledError`-Swallow, `?session_id=` im SSE-Endpoint, roher ChangeImpact-Fehlertext, doppelte MCP-Auth, eingefrorene 60-Modul-SCC.
