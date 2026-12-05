# database — Audit 2026-12-04

## Scope & Methode

**Baseline:** `main` = `a274309a`, Audit-Worktree `.tmp/wt-audit` (read-only, keine Migration ausgeführt, keine Commits).

Geprüft:

- **Migrationsgraph:** alle 403 Migrationsdateien (16 Apps), Fokus `persistence` (162 Dateien, letzte `0157`/`0158`). Statische AST-Analyse aller `RunSQL`/`RunPython`-Operationen.
- **`makemigrations --check`** real ausgeführt (nicht nur gelesen): `docker run --rm --network none -v .tmp/wt-audit/backend:/app:ro reqogniloom-backend:dev python manage.py makemigrations --check --dry-run` → **`No changes detected`**. Also kein Model/Migrations-Drift am Baseline-Commit.
- **RLS-Coverage** programmatisch gegen die laufende Django-App gemessen (Skript im Container, read-only): 91 `TenantScopedModel`-Tabellen, 105 Tabellen mit `CREATE POLICY`, Ergebnis: 1 dokumentierte Ausnahme (`audit_entry`), 7 „staged" Tabellen, **0 undokumentierte Lücken**. Zusätzlich `pytest persistence/tests/test_rls_coverage.py` → `10 passed`.
- **Constraints/Indizes/JSON-Invarianten** in `persistence/models.py` (6896 Zeilen, 55 Models / 30 Meta-`constraints`-Blöcke / 72 `models.Index`), `application/models.py`, `audit/models.py`, `memory/models.py`.
- **Retention/Purge:** `CELERY_BEAT_SCHEDULE` (`settings.py:1611-1731`) gegen alle Tabellen mit Wachstumspotenzial abgeglichen.
- **Query-/N+1-Pfade:** stichprobenartig `allocation_view_service`, `artifact_service`, `traceability/coverage_calculator`, `change_impact_*`.
- Vorherige Audits gegengeprüft: `docs/audit/2026-11-16-deep-dive-findings.md` (PERF-001, PERF-010, SEC-002, L1-006, OPS-010).

**Nicht** geprüft (Begründung unter „Coverage & Grenzen"): `EXPLAIN ANALYZE` auf Produktionsdaten, Lastverhalten, echte Datenmengen, vollständige Testsuite.

**Positiv vorab** (kein Finding, weil belegt gut): Migrationen sind durchgängig additiv — die letzte destruktive Operation ist `0080_retire_legacy_field_config` (RemoveField/DeleteModel), danach ausschließlich `AddField`/`AddConstraint`/`CreateModel`. Große Indizes laufen korrekt über `AddIndexConcurrently` + `atomic = False` (`0120`, `0138`, `0153`, `0154`). `0158` testet Up **und** Down (`persistence/tests/test_migration_0158.py`). HNSW-/Dimension-Migrationen dokumentieren Datenverlust explizit (`0069_align_embedding_dimensions.py:25-40`). Allocation-Invarianten sind DB-erzwungen (`models.py:6515-6535`).

---

## Findings

### AUD-2026-12-04-DB-01 — Cross-Tenant-Read über `.unscoped` auf einer client-gelieferten `workspace_id`
- Severity: high
- Confidence: high
- Area: `application/artifact_service.py`, `rest_api/views_entity_core.py`, `rest_api/views_governance.py`, `auth_tenancy/resource_scope.py`
- Evidence:

  Zwei erreichbare Lesepfade nehmen eine `workspace_id` aus URL bzw. Query-String und lesen sie **ohne Tenant-Prädikat** über den `unscoped`-Manager:

  1. `application/artifact_service.py:1182-1184` (`get_workspace_tree`):
     ```python
     queryset = Artifact.unscoped.filter(
         workspace_id=workspace_id, artifact_type=artifact_type
     ).order_by(...)
     ```
     aufgerufen aus `rest_api/views_governance.py:2250-2251` mit `workspace_id=UUID(pk)` direkt aus dem URL-Pfad.
  2. `application/artifact_service.py:762-766` (`list_child_summaries`):
     ```python
     Artifact.unscoped.filter(workspace_id=workspace_id)
     ```
     aufgerufen aus `rest_api/views_entity_core.py:2401` mit `?workspace_id=` (nur `parse_workspace_id`, `rest_api/query_params.py:109-118` = reine UUID-Validierung, **keine** Membership-Prüfung).

  Dass keine zentrale Prüfung greift, ist im Code explizit begründet und damit belegbar:

  - `WorkspaceViewSet` ist als **TENANT**-Scope klassifiziert (`auth_tenancy/resource_scope.py:514`), also überspringt `enforce_request_scope` jede Workspace-Rollenprüfung (`resource_scope.py:1499-1500`).
  - Für `ArtifactViewSet` (WORKSPACE-Scope) gilt: `auth_tenancy/resource_scope.py:1436-1439` — *„Names a workspace outside the caller's tenant: never deny here, **the tenant-scoped view answers 404/400**"*. Die Seam verlässt sich also ausdrücklich darauf, dass die View tenant-scoped liest — genau das tut `list_child_summaries` nicht.
  - RLS als zweite Schicht ist im Default **aus** (siehe DB-02), also kein Backstop.

  Testlücke als Bestätigung: `rest_api/tests/test_artifact_viewset_rest.py:112-117` prüft nur eine *zufällige* (nirgends existierende) UUID, nie die Workspace eines fremden Tenants.

- Impact: Jeder authentifizierte Benutzer eines beliebigen Tenants kann mit einer fremden Workspace-UUID (a) den Requirement-/Architecture-Baum (`id`, `artifact_type`, `custom_fields`, `sort_key`) und (b) die Artifact-Kindliste (`id`, `parent_id`, `artifact_type`, `sort_key`) eines anderen Tenants auslesen. `custom_fields` enthält nutzerdefinierte Werte und kann sensitive Inhalte tragen. Kein Schreibzugriff, aber ein Cross-Tenant-Datenleck (CWE-639/CWE-284) und ein Bruch der in ADR-03/ADR-013 dokumentierten Isolation.
- Recommendation: In beiden Methoden `Artifact.objects` (tenant-scoped) statt `.unscoped` verwenden — der Tenant ist durch `_set_tenant_context(ctx)` bereits gesetzt; alternativ vor dem `unscoped`-Read explizit `Workspace.objects.filter(id=workspace_id).exists()` (tenant-scoped) prüfen und sonst `NotFoundError`. Zusätzlich pro `.unscoped`-Aufruf mit client-gelieferter ID einen Regressionstest mit **zwei echten Tenants** ergänzen (`test_artifact_viewset_rest.py`, `views_governance`-Tree).
- Effort: S
- Status: open

### AUD-2026-12-04-DB-02 — RLS ist auf 7 Tabellen „staged" und im Default vollständig permissiv (kein DB-Backstop)
- Severity: medium
- Confidence: high
- Area: `reqogniloom/settings.py:616-617`, `application/migrations/0032_as_staged_rls.py`, `auth_tenancy/migrations/0017_preauth_staged_rls.py`, `persistence/rls_hardening.py`
- Evidence: `settings.py:616-617` → `RLS_AS_ENFORCED = config(..., default=False)`, `RLS_PREAUTH_ENFORCED = config(..., default=False)`. `_build_pg_options()` (`settings.py:620-634`) hängt die GUCs nur bei `True` an. Prädikat ist `current_setting(...) IS DISTINCT FROM 'on' OR tenant_id = ...` → bei unset GUC **permissiv** (`rls_hardening.py:15-20`). Betroffen: `at_api_key`, `at_refresh_token`, `at_user_role`, `as_domain_event_outbox`, `as_domain_event_dlq`, `as_webhook_subscription`, `as_webhook_delivery_log` (`persistence/tests/test_rls_coverage.py:109-245`, Empfehlung `:247-256`). `deploy/docker-compose.yml` setzt die Flags nicht (grep über `deploy/` ohne Treffer). Der Owner-Control-Row-Hebel (`rls_hardening.py`) ist vorhanden, aber `hard_enforced` bleibt laut `docs/ops/CONFIG_PROVENANCE.md:96` im Default `false`.
- Impact: Die DB-Schicht schützt in der Default-Deployment **nichts**; API-Keys, Refresh-Tokens und Rollen sind ausschließlich durch den ORM-Manager getrennt. Jede Stelle, die `.unscoped`, Raw-SQL oder einen künftigen Refactor ohne Tenant-Kontext nutzt, liest cross-tenant — DB-01 ist der aktuelle Beleg. Vorbestehendes Finding **SEC-002 (MEDIUM, open)** aus `docs/audit/2026-11-16-deep-dive-findings.md:420`; unverändert.
- Recommendation: In Produktion `RLS_AS_ENFORCED=true`, `RLS_PREAUTH_ENFORCED=true`, `pl_rls_enforcement.hard_enforced=true` ausliefern (der Control-Row ist app-role-fest, siehe `rls_hardening.py:26-45`) und einen CI-Gate ergänzen, der die Flags in `deploy/` erzwingt. Wenn bewusst gestaged: Restrisiko im Risikoregister + Release-Blocker dokumentieren.
- Effort: M
- Status: open (Wiederholung SEC-002)

### AUD-2026-12-04-DB-03 — Tree-Endpoint liefert leere `title`/`uid`/`status` (Regression aus #2027 im REST-Pfad)
- Severity: medium
- Confidence: high
- Area: `application/artifact_service.py:1211-1217`, `rest_api/views_governance.py:2266`
- Evidence: `TreeNodeDTO` hat seit #2027 die Felder `title`, `uid`, `status` (`application/artifact_service.py:297-303`), aber `get_workspace_tree` konstruiert die Knoten ohne sie:
  ```python
  row.id: TreeNodeDTO(
      id=row.id,
      artifact_type=row.artifact_type,
      custom_fields=coerce_custom_fields(row.custom_fields),
      sort_key=row.sort_key,
  )
  ```
  (`application/artifact_service.py:1212-1217`). `as_dict()` (`:305-317`) serialisiert `"title": self.title` → immer `""`. Der View gibt `[node.as_dict() for node in roots]` unverändert zurück (`rest_api/views_governance.py:2266`). Es gibt keinen zweiten Aufrufer, der die Felder nachträglich füllt (`grep get_workspace_tree` → nur dieser Pfad).
- Impact: `GET /api/v1/workspaces/{id}/tree/?type=requirement|architecture` liefert für jeden Knoten `title: ""`, `uid: ""`, `status: ""`. Ein Tree-Client, der auf #2027 aufbaut (der MCP-`artifact.get_tree` füllt die Felder), bekommt unlabeled Nodes; der Endpoint ist damit funktional unbrauchbar für Label-Anzeige und Soft-Delete-Markierung. Reiner Regressionsbefund, keine Sicherheitswirkung.
- Recommendation: `get_workspace_tree` muss `title`/`uid`/`status` mitlesen (ein `values()`-Query über die Entity-Tabellen bzw. `artifact_attribute_gateway.artifact_system_fields`, batched) und den `lifecycle_status`-Wert in `status` spiegeln; Regressionstest auf `title != ""`.
- Effort: S
- Status: regression

### AUD-2026-12-04-DB-04 — Audit-Purge hält `ACCESS EXCLUSIVE` auf einer unpartitionierten, unbegrenzt wachsenden Tabelle
- Severity: medium
- Confidence: high
- Area: `audit/archive.py:314-372`, `audit/migrations/0020_retention_purge_function.py`, `reqogniloom/settings.py:1616-1619`
- Evidence: `audit_entry` ist **nicht** partitioniert — abweichend von REQ-L2-AL-008; `audit/migrations/0001_initial.py:12-14` verweist Partitionierung an „database DBA / separate DDL script", `audit/archive.py:320-324` bestätigt: *„AuditEntry is not natively PostgreSQL-partitioned in v1, so there is no DETACH/DROP PARTITION to issue."* Der Purge läuft über `SELECT audit_ops.purge_entries_before(%s)` (`archive.py:346`), und der Code dokumentiert die Konsequenz selbst (`archive.py:334-342`): *„`DISABLE TRIGGER` holds ACCESS EXCLUSIVE on `audit_entry` until the calling transaction commits … the whole loop runs under one lock."* Beat: monatlich (`settings.py:1616-1619`). `DB_STATEMENT_TIMEOUT_MS: "0"` für den `migrate`-Service (`deploy/docker-compose.yml:933`) betrifft diesen Task nicht, aber es gibt kein Timeout-Budget für den Purge selbst.
- Impact: Während des monatlichen Purge ist die Tabelle für **alle** Audit-INSERTs gesperrt. Da Audit-Zeilen transaktional mit der Fachmutation geschrieben werden, blockiert das den gesamten Schreibpfad der Anwendung (nicht nur Audit) für die Dauer des Löschlaufs; bei mehrjährigem Rückstand ist die Laufzeit linear zur Zeilenzahl. Kein Datenverlust, aber ein wiederkehrendes, planbares Verfügbarkeitsrisiko, das mit der Instanzalterung wächst.
- Recommendation: Entweder echte monatliche `RANGE`-Partitionierung nachziehen (dann `DROP PARTITION` statt `DELETE`) oder den Purge in kurze, einzeln committete Batches außerhalb eines `DISABLE TRIGGER`-Fensters zerlegen (z. B. `DELETE ... WHERE ctid IN (SELECT ctid ... LIMIT n)` über eine `SECURITY DEFINER`-Funktion, die den Trigger nur pro Batch und mit `LOCK TABLE ... IN ROW EXCLUSIVE MODE` abschaltet). Bis dahin Purge-Fenster + Alerting auf `pg_locks` dokumentieren.
- Effort: L
- Status: open

### AUD-2026-12-04-DB-05 — `Suggestion.expires_at` Retention-Hook ist implementiert, aber nichts purgt oder filtert ihn
- Severity: medium
- Confidence: high
- Area: `persistence/models.py:5206-5213`, `application/suggestion_service.py:108-133`, `reqogniloom/settings.py:1611-1731`
- Evidence: Das Feld existiert mit dem Help-Text „ADR-019 O9 retention hook" und `NULL = never expires` (`persistence/models.py:5206-5213`), wird beim Capture gesetzt (`application/suggestion_service.py:272,323`). Es gibt aber **keinen** Purge-Pfad: `grep -rn "expires_at__lt\|expires_at__lte" --include=*.py . | grep -v /tests/` liefert nur `import_idempotency`, `zip_snapshot_export_service`, `capture_service` (Dedup-`Q`) und `auth_tenancy` — keinen für `Suggestion`. `CELERY_BEAT_SCHEDULE` (`settings.py:1611-1731`) enthält keinen Suggestion-Eintrag. `list_open` filtert nur `status=OPEN` (`application/suggestion_service.py:127-133`), nicht `expires_at`.
- Impact: Abgelaufene Vorschläge bleiben (a) dauerhaft in der Inbox sichtbar und (b) dauerhaft in der Tabelle — die Retention-Zusage aus ADR-019 O9 ist toter Code. Die Tabelle wächst unbegrenzt mit jedem Capture-Versuch; es gibt zusätzlich keinen Index auf `expires_at`, ein späterer Purge wäre ein Full Scan (vertretbar, aber dann bewusst zu begründen wie in `application/models.py:462-466`).
- Recommendation: Entweder `expires_at` beim Lesen (`list_open`) und im Dedup-`Q` gleich behandeln und einen Beat-Task (`application.purge_expired_suggestions`, stündlich, bounded batches) ergänzen, oder das Feld samt Help-Text entfernen. Beides in einem Test festnageln, der einen abgelaufenen Vorschlag nach dem Purge als nicht mehr vorhanden prüft.
- Effort: S
- Status: open

### AUD-2026-12-04-DB-06 — Soft-Delete-Semantik gespalten: `'deleted'`/`'deprecated'` werden von der kanonischen Sichtbarkeitsfunktion nie gematcht
- Severity: medium
- Confidence: high
- Area: `persistence/models.py:171-201`, `workflow/services.py:1061-1095`, `application/attribute_migration_service.py:900-906`
- Evidence: `LifecycleStatus` deklariert vier Werte `active|outdated|deprecated|deleted` (`persistence/models.py:195-198`); `outdated_item_ids()` — laut eigenem Docstring *„the only correct way to ask 'is it soft-deleted?'"* (`workflow/services.py:1071`) — matcht ausschließlich `Artifact.lifecycle_status` gegen `outdated`. `DELETED` wird im Modell-Docstring als „legacy value only" markiert und an den manuellen Command `workflow.management.commands.backfill_outdated_from_legacy_status` delegiert (`persistence/models.py:188-192`); `workflow/migrations/0017_backfill_lifecycle_status_mirror.py:15-22` lässt `"deleted"`-Zeilen ausdrücklich unangetastet. Kein Migrationsschritt ruft den Command auf. Zusätzlich inkonsistent: `application/attribute_migration_service.py:905` schließt `artifact__lifecycle_status="deleted"` aus — was bei aktuellen Daten **nichts** ausschließt, d. h. der AWMS-Plan läuft über soft-deleted Zeilen, obwohl die Zeile das Gegenteil suggeriert.
- Impact: Auf einer aus einer Vor-Phase-4-Version migrierten Datenbank bleiben `'deleted'`-Zeilen in allen Listen sichtbar (`outdated_item_ids` matcht sie nicht), bis ein Operator manuell `backfill_outdated_from_legacy_status` fährt — der Endpoint „Soft-Delete versteckt" lügt dann still. Umgekehrt behandeln zwei Codepfade dieselbe Frage unterschiedlich (`outdated` vs. `deleted`), was bei AWMS-Migrationen und Baseline-Capture zu divergierenden Zeilmengen führt.
- Recommendation: Datenmigration ergänzen, die `lifecycle_status IN ('deleted')` → `'outdated'` überführt (idempotent, mit Reverse = No-op + dokumentierter Begründung), danach `DELETED` aus den Choices entfernen; und `_rows()` in `attribute_migration_service` auf `outdated_item_ids()` umstellen, statt einen toten String zu filtern.
- Effort: M
- Status: open

### AUD-2026-12-04-DB-07 — `workspace_id` ist auf 7 Entitäten ein FK-loses `UUIDField` (keine referentielle Integrität, keine Tenant-Bindung)
- Severity: medium
- Confidence: high
- Area: `persistence/models.py:3625, 3768, 3905, 3964, 4072, 4178, 4520`
- Evidence: `Adr.workspace_id` (`:3625`), `Risk` (`:3768`), `Goal` (`:3905`), `MainGoal` (`:3964`), `Issue` (`:4072`), `ChangeRequest` (`:4178`), `ChangeImpactRun` (`:4520`) sind alle `models.UUIDField(db_index=True)` — ohne `ForeignKey`. Zum Vergleich: `Artifact` (`:1351`), `StakeholderNeed` (`:1689`), `Requirement` (`:1758`), `Allocation` (`:6475`) nutzen echte FKs. `ChangeImpactRun` sagt es selbst: *„Explicit workspace fence; RLS covers the tenant only."* (`:4522`). Es existiert also weder ein DB-Constraint, dass die Workspace existiert, noch dass sie zum selben Tenant gehört.
- Impact: (a) Beim Hard-Delete einer Workspace (`workspace_service.delete_workspace`, `application/workspace_service.py:756-780`) bleiben `pl_adr`/`pl_risk`/`pl_issue`/`pl_change_request`-Zeilen mit hängender `workspace_id` zurück, sofern sie nicht über ihren `artifact`-FK kaskadieren — sie sind über die API unerreichbar, zählen aber in Tenant-Counts/Metriken und halten den Tenant am Leben (`tenant`-FK ist `PROTECT`). (b) Eine `workspace_id` aus einem fremden Tenant kann per ORM geschrieben werden, ohne dass die DB widerspricht; nur die Service-Validierung verhindert es. (c) `ON DELETE`-Semantik ist pro Modell unterschiedlich (CASCADE via Artifact vs. gar nicht), was Purge- und Retention-Jobs unvorhersehbar macht.
- Recommendation: `workspace` als echten FK mit `on_delete=CASCADE` + `db_index` nachziehen (Expand/Contract: Spalte `workspace_id` behalten, FK-Constraint additiv per `NOT VALID` + `VALIDATE CONSTRAINT` in separater Migration), plus `CheckConstraint`, dass `workspace.tenant_id == tenant_id` — oder, wenn die FK-lose Form bewusst ist, einen dokumentierten Grund und einen periodischen Orphan-Check (analog `management/commands/audit_orphan_artifacts.py`) ergänzen.
- Effort: L
- Status: open

### AUD-2026-12-04-DB-08 — Allocation-View materialisiert weiterhin alle Requirements + Elements pro Request (PERF-001 unverändert offen)
- Severity: medium
- Confidence: high
- Area: `application/allocation_view_service.py:73-117, 197-260`
- Evidence: `elements = list(ArchitectureElement.objects.filter(...).values(...))` (`:73-77`) und `requirements = list(Requirement.objects.filter(workspace_id=...).values(...))` (`:92-104`) laden die **gesamte** Workspace-Menge; danach `rows = [_requirement_row(req) for req in requirements]` (`:197-198`), Python-Filter (`:203-243`) und erst am Ende der Slice `visible[offset:offset+page_size]` (`:245`). `page_size` beeinflusst nur die Ausgabe, nicht Kosten oder Speicher. Bestätigt gegenüber `docs/audit/2026-11-16-deep-dive-findings.md:600` (PERF-001) — der Code ist unverändert, `state_reader.current_states` ist inzwischen batched (Query-Anzahl konstant), die Materialisierung nicht.
- Impact: Latenz und RSS skalieren mit der Workspace-Größe, nicht mit der Seitengröße: bei mehreren tausend Requirements/Elements pro Request O(n) Speicher und CPU; mehrere parallele Aufrufe können den Worker OOM-nah bringen. Kein Datenfehler.
- Recommendation: Filter (`allocated`, `intent`, `category`, `state`, `tier`, `q`, `element_subtree`) in den QuerySet ziehen (Subquery auf `TraceLink(allocated-to)`, `Allocation`, Status über `state_reader`-Join), deterministisch `order_by("sort_key", "id")`, `LIMIT/OFFSET` in der DB, `total`/Zähler via `COUNT(...) FILTER`.
- Effort: M
- Status: open (Wiederholung PERF-001)

### AUD-2026-12-04-DB-09 — `as_domain_event_dlq` hat keinerlei Index, wird aber nach `workspace_id` gefiltert
- Severity: low
- Confidence: high
- Area: `application/models.py:217-239`, `application/dlq_service.py:115`
- Evidence: `DomainEventDLQ.Meta` (`application/models.py:235-236`) enthält nur `db_table = "as_domain_event_dlq"` — kein `indexes`, kein `db_index` auf `workspace_id` (`:226`). Der Lesezugriff ist `DomainEventDLQ.objects.filter(workspace_id=workspace_id)` (`application/dlq_service.py:115`), das MCP-Tool `events.dlq_list` verlangt `workspace_id` als Pflichtparameter.
- Impact: Seq Scan über die DLQ-Tabelle pro Admin-Abfrage. Solange die DLQ klein ist, irrelevant; bei einem Event-Bus-Vorfall (genau der Fall, in dem man die DLQ liest) ist sie per Definition groß — dann ist die Diagnose-Abfrage am langsamsten, wenn sie am dringendsten gebraucht wird.
- Recommendation: `models.Index(fields=["workspace_id", "event_type"], name="idx_dlq_ws_type")` + `(moved_at)` für die Retention-Sicht; in einer eigenen Migration (`AddIndex` genügt, Tabelle klein).
- Effort: S
- Status: open

### AUD-2026-12-04-DB-10 — `0158` mischt neue Tabellen mit `ALTER`/`CHECK` auf der Live-Tabelle `pl_changerequest` in einer Transaktion
- Severity: low
- Confidence: high
- Area: `persistence/migrations/0158_change_impact_analysis.py:155-222, 320-321`
- Evidence: Dieselbe Transaktion enthält `CreateModel` × 3 (`:54, 81, 110`), dann `AddField` × 12 auf `changerequest`/`changerequestaffecteditem` (`:155-218`), `AddConstraint(CheckConstraint)` auf `changerequest` (`:220-222`, Scan über die ganze Tabelle) und zuletzt die RLS-`RunSQL` (`:401`, bewusst als letzte Operation). `AddField` mit Default ist auf PG16 „fast default" (kein Rewrite), der `CheckConstraint` aber scannt und hält `ACCESS EXCLUSIVE` bis zum Commit — inklusive der drei `CreateModel`-Operationen. Der `migrate`-Service fährt mit `DB_STATEMENT_TIMEOUT_MS: "0"` (`deploy/docker-compose.yml:939`), also ohne Obergrenze für Lock-Wartezeit. Zusätzlich: `ck_change_impact_chain_path_length` (`:320-321`) ruft `jsonb_array_length(path)` in einem CHECK — ist `path` kein JSON-Array, wirft die Constraint-Auswertung einen DB-Fehler statt einer sauberen Verletzung.
- Impact: Auf einer Instanz mit vielen Change Requests kann der Deploy beim `migrate` für die Dauer des CHECK-Scans alle Schreibzugriffe auf Change Requests blockieren — und dank Timeout 0 auch unbegrenzt auf einen fremden Lock warten, was den gesamten Deploy (backend hängt an `migrate: service_completed_successfully`, `docker-compose.yml:601-602`) anhält. Verletzt die Projektregel „kein `ALTER` auf Live-Spalten in derselben Migration wie das Feature" (`constraints`, Punkt 2).
- Recommendation: `AddConstraint` als `NOT VALID` anlegen und in einer separaten Migration `VALIDATE CONSTRAINT` (nur `SHARE UPDATE EXCLUSIVE`); die drei `CreateModel` in eine eigene, vorhergehende Migration ziehen. Für `ck_change_impact_chain_path_length` `jsonb_typeof(path) = 'array'` voranstellen (`AND`-Kurzschluss) oder die Länge im Service prüfen.
- Effort: S
- Status: open

### AUD-2026-12-04-DB-11 — Change-Impact speichert Artifact-IDs als `CharField(64)` ohne FK/UUID-Validierung
- Severity: low
- Confidence: medium
- Area: `persistence/models.py:4700-4702, 4855-4857`
- Evidence: `ChangeImpactFinding.artifact_id = models.CharField(max_length=64, db_index=True, help_text="Artifact UUID ...")` und `ChangeImpactChain.root_artifact_id = models.CharField(max_length=64, ...)`. Beide sind an `Artifact.id` (UUID) nur per Konvention gebunden; `UniqueConstraint(fields=["run", "artifact_id"])` (`persistence/models.py:4755-4758`; Migration `0158_change_impact_analysis.py:365`) dedupliziert auf dem Rohstring, also sind `"...ABC"` und `"...abc"` zwei verschiedene Findings. Serverseitig werden die Werte aus dem Graph erzeugt (`str(uuid)`, konsistent), aber nichts hindert einen künftigen Schreiber an einem Tippfehler.
- Impact: Ein fehlerhafter String erzeugt ein Finding, das nie zu einem Artifact auflöst — Gate-Entscheidungen und der Impact-Report zeigen dann eine Geisterzeile, die kein Nutzer wegklicken kann. Kein Sicherheitsrisiko; Datenintegrität über Konvention statt Constraint.
- Recommendation: `models.UUIDField` verwenden (Typwechsel bei leerer/neuer Tabelle unkritisch) oder mindestens eine `CheckConstraint` auf das UUID-Textformat; alternativ einen periodischen Konsistenz-Check analog `audit_orphan_artifacts`.
- Effort: S
- Status: open

### AUD-2026-12-04-DB-12 — Tote Audit-Tabelle `pl_audit_log_entry` mit eigener RLS-Policy und Index
- Severity: low
- Confidence: high
- Area: `persistence/models.py:2659-2686`, `audit/models.py:21-23`
- Evidence: `AuditLogEntry` (`db_table="pl_audit_log_entry"`, `Index idx_audit_object`) wird nirgends geschrieben: `grep -rn "AuditLogEntry.objects\|AuditLogEntry(" --include=*.py . | grep -v test` liefert **nur** die Modelldefinition. Gelesen/gelöscht wird sie an drei Stellen (`application/workspace_service.py:757`, `persistence/management/commands/cleanup_e2e_artifacts.py:234`, `baseline/version_reconstructor.py:486`). `audit/models.py:21-23` bestätigt das Duplikat explizit als Eskalationsnotiz („incompatible with the L2 spec").
- Impact: Zwei Audit-Schemata im gleichen Datenmodell; ein Leser, der die „falsche" Tabelle abfragt, sieht immer leer. Die Tabelle belegt eine RLS-Policy, einen Index und Migrationspflege für null Zeilen — und `workspace_service.delete_workspace` löscht aktiv aus ihr, was wie ein funktionierender Audit-Purge aussieht, aber keiner ist.
- Recommendation: `pl_audit_log_entry` per separater Migration entfernen (nach Bestätigung, dass keine Deployment-Zeilen mehr existieren) und die drei Aufrufstellen auf `audit.AuditEntry` umstellen; oder, falls als Legacy-Brücke gewollt, als deprecated markieren und im Docstring auf `audit.AuditEntry` verweisen.
- Effort: S
- Status: open

### AUD-2026-12-04-DB-13 — 110 `RunPython`-Datenmigrationen ohne `reverse_code`; Irreversibilität ist nur teilweise automatisiert geprüft
- Severity: low
- Confidence: high
- Area: alle `*/migrations/*.py`
- Evidence: AST-Scan über alle 403 Migrationsdateien: `RunSQL` ohne `reverse_sql` = **0** (gut), `RunPython` ohne `reverse_code` = **110**. Die meisten sind dokumentiert-absichtlich (`0144_normalize_testcase_steps.py:13-16`: *„Deliberately irreversible: the legacy pair is lossy"*; `0131`, `0141`). Ein automatischer Guard existiert nur punktuell für `0141` (`persistence/tests/test_backfill_allocations_reverse_guard.py`), nicht generell — `grep -rn "one_way_door" --include=*.py` findet den Begriff ausschließlich in `0141_backfill_allocations.py`.
- Impact: Eine neue irreversible Datenmigration kann ohne Review-Widerstand gemergt werden; die Projektregel „jede Migration hat ein getestetes Down" ist damit strukturell ungeprüft. Kein akuter Defekt, weil die heute vorhandenen Fälle begründet sind.
- Recommendation: Ein Meta-Test (analog `test_rls_coverage.py`, statisch über den Migrationsgraph), der für jede `RunPython` ohne `reverse_code` einen Marker im Modul-Docstring (z. B. `IRREVERSIBLE: <Grund>`) verlangt. Cost: ein Test, kein Laufzeitrisiko.
- Effort: S
- Status: open

### AUD-2026-12-04-DB-14 — Kein Guard gegen `.unscoped` außerhalb von Migrations/Management-Commands
- Severity: low
- Confidence: high
- Area: `application/`, `rest_api/`, `mcp_server/`
- Evidence: `grep -rn "\.unscoped\b" --include=*.py . | grep -v /tests/ | grep -v migrations` → **364 Treffer**; davon in den Randschichten `rest_api/mixins/workflow_transitions.py:147` und `mcp_server/tools/permissions.py:356`. Es gibt keine Ruff-/Test-Regel (kein Treffer für `unscoped` in `ruff.toml`/`pyproject.toml`). DB-01 und das vorbestehende L1-006 (`baseline/version_reconstructor.py:486`, `docs/audit/2026-11-16-deep-dive-findings.md:216`, weiter offen: `AuditLogEntry.unscoped.filter(...)` ohne Tenant-Filter) sind Instanzen derselben Klasse.
- Impact: Der Escape-Hatch ist per Docstring „must be used deliberately" (`persistence/tenancy.py:160-168`), aber nichts erzwingt die Deliberation. Bei ausgeschaltetem RLS (DB-02) ist ein vergessenes `tenant_id=` ein Cross-Tenant-Leak, kein lauter Fehler.
- Recommendation: Zweistufig: (a) ein statischer Test, der `.unscoped` außerhalb von `*/migrations/`, `*/management/commands/` und einer expliziten Allowlist (Datei + Zeile + Begründung) verbietet; (b) für die erlaubten Fälle einen Helfer `unscoped_for_tenant(tenant_id)` einführen, der das Prädikat erzwingt.
- Effort: M
- Status: open

### AUD-2026-12-04-DB-15 — `AddIndex` (nicht-konkurrent) auf `pl_suggestion` in `0157`
- Severity: info
- Confidence: high
- Area: `persistence/migrations/0157_suggestion_capture_fields.py:77-80`
- Evidence: `migrations.AddIndex(model_name='suggestion', index=Index(fields=['workspace','source_hash'], name='idx_suggestion_ws_source_hash'))` innerhalb einer normalen (atomaren) Migration. Auf den großen Tabellen ist das Muster korrekt anders (`0120`, `0138`, `0153`, `0154` nutzen `AddIndexConcurrently` + `atomic = False`).
- Impact: Heute unkritisch — `pl_suggestion` ist eine neue, junge Tabelle. Das Muster ist aber die Vorlage für die nächste Kopie; wer es auf `pl_artifact`/`pl_tracelink` überträgt, sperrt Schreibzugriffe für die Dauer des Builds.
- Recommendation: Entweder Migration auf `AddIndexConcurrently` umstellen (konsistent zum Rest) oder im Modul-Docstring festhalten, warum hier bewusst nicht-konkurrent gebaut wird (junge Tabelle), damit die Ausnahme nicht als Regel gelesen wird.
- Effort: S
- Status: open

---

## Cross-Domain

- **security (primär dort):** DB-01 (Cross-Tenant-Read) und DB-02 (RLS default off, = SEC-002) sind Sicherheitsbefunde; hier nur mit dem Datenbank-Layer belegt. `at_user_totp_device`, `at_user_recovery_code`, `pl_user` tragen Credential-/MFA-Daten **ohne** RLS-Policy (bewusst: `persistence/models.py:564-574`, prä-Auth-Pfad) — DB-Backstop fehlt, App-Layer ist die einzige Schranke.
- **backend:** Die zwei `.unscoped`-Lesepfade (DB-01) gehören architektonisch zur Service-Schicht; Fix dort, nicht im Schema. Ebenso PERF-006/PERF-008 (`docs/audit/...-deep-dive-findings.md:605,607`) — unverändert offen, aber Query-/Pooling-Thema, nicht Schema.
- **devops:** OPS-010 (kein Staging-/Migrations-Smoke) bleibt offen und ist die eigentliche Absicherung für DB-10; `DB_STATEMENT_TIMEOUT_MS: "0"` im `migrate`-Service ist bewusst, macht aber Lock-Wartezeiten unbegrenzt.
- **docs-se:** `workflow/migrations/0017_backfill_lifecycle_status_mirror.py:38-42` behauptet „nothing reads this column for correctness (`outdated_item_ids` still queries WorkflowItemState)" — das ist seit Phase 4 falsch: `outdated_item_ids` liest `Artifact.lifecycle_status` (`workflow/services.py:1066-1069`). Doku-Drift im Migrationskommentar. Dieselbe Migration dokumentiert außerdem (`:32-35`), dass ihre Updates unter der NOSUPERUSER-App-Rolle **null Zeilen** treffen — anders als `0144`/`icd/0011` warnt sie nicht laut, sie ist dann still wirkungslos.

## Coverage & Grenzen

**Geprüft und belegt:** Migrationsgraph (403 Dateien, AST-Analyse aller `RunSQL`/`RunPython`), realer `makemigrations --check` (`No changes detected`), RLS-Coverage programmatisch (91 Tenant-Tabellen: 0 undokumentierte Lücken) + `pytest persistence/tests/test_rls_coverage.py` (`10 passed`), Index-/Constraint-Inventar der Modelle, Beat-Schedule gegen Retention-Flächen, zwei erreichbare `.unscoped`-Lesepfade end-to-end durch View → Seam → Service.

**Nicht geprüft / Grenzen:**

- **Kein `EXPLAIN ANALYZE`, keine echten Datenmengen.** Alle Index-/Performance-Aussagen sind strukturell (Query-Form vs. Index-Definition), nicht messend. DB-04 und DB-08 sind ohne Lastprofil qualitativ bewertet.
- **Keine Migration angewendet, keine DB verändert.** Der Up/Down-Nachweis stützt sich auf vorhandene Tests (`test_migration_0158.py`, `test_backfill_allocations_reverse_guard.py`) und Code-Review, nicht auf einen eigenen Rollback-Lauf.
- **DB-01 nicht zur Laufzeit ausgenutzt.** Der Beweis ist statisch (drei zitierte Fakten: TENANT-Klassifikation, `.unscoped`-Read, fehlende Membership-Prüfung). Ein Zwei-Tenant-Integrationstest existiert nicht — genau das ist Teil des Findings. Ein Reproduktionslauf hätte Schreibzugriffe in eine Test-DB erfordert und wurde unterlassen.
- **Kein vollständiger Testlauf** (`pytest` gesamt, `npm`) — CI deckt das ab; hier nur gezielte, DB-relevante statische Tests.
- **Nicht in dieser Domäne:** MCP-Tool-Scope, Uploads/SSRF, Secrets, Android, E2E — siehe jeweilige Domäne.
- **Repowise-Metriken** (Index 3 Tage alt) wurden nicht als Evidenz verwendet; alle Findings beruhen auf Quellcode/Testläufen aus `a274309a`.
