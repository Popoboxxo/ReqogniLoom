# Code- & API-Best-Practice-/Consistency-Audit — ReqogniLoom

**Datum:** 2026-12-09
**Audit-Typ:** rein lesend (read-only), Best-Practice- und Konsistenz-Audit über Code und API-Oberflächen
**Snapshot:** Branch `fix/2341-workspace-readability`, HEAD `ed6715df04b4c1c67d1cfd2934abb9b05c947723`. Ein parallel laufender Orchestrator konnte den Arbeitsbaum während des Audits verändern; alle Befunde beziehen sich auf die jeweils gelesenen Dateistände. Uncommittete Änderungen Dritter (u. a. `backend/application/workspace_service.py`, Frontend-Dateien) wurden nicht angefasst und nicht als Beleg verwendet.
**Ergebnis:** 60 Findings in diesem Dokument konsolidiert: **0 critical · 4 high · 26 medium · 30 low**.

---

## Auftrag

Detailliertes, rein lesendes Best-Practice- und Consistency-Audit über Code und API-Oberflächen von ReqogniLoom (Django 6.1+/Python, React 19/TS, DRF-REST unter `/api/v1/`, nativer MCP-Server unter `/mcp/`, Memory-App, PostgreSQL + pgvector). Die passenden Reviewer-Rollen wurden parallel orchestriert (max. 5) und ihre Befunde hier konsolidiert. Es wurde nichts implementiert, kein Code geändert, kein Commit erstellt und kein GitHub-Issue angelegt.

## Scope & Methode

- **Disziplinen:** fünf parallele Reviewer mit begrenztem Auftrag und belegbaren Befunden (`Datei:Zeile`):
  `backend-reviewer` (Backend-Layering), `api-specialist` (REST + MCP), `frontend-reviewer` (Frontend-API-Layer), `security-auditor` (Security-Grundmuster), `code-reviewer` (Querschnitt/Duplikation in den Hilfs-Apps).
- **Konsolidierung:** Duplikate aus mehreren Reviews wurden zusammengeführt (z. B. Flat-`detail`-Bodies aus REST- und Querschnitt-Review; Tenant-Scoping-Beobachtungen), Querverweise auf verwandte Findings gesetzt, IDs fortlaufend als `AUD-001…AUD-060` vergeben.
- **Keine** Netzwerkzugriffe, **keine** Testläufe, **keine** dynamische Analyse, **keine** Codeausführung.
- Jeder Befund hat: Severity, Kategorie, Titel, Evidenz (`Datei:Zeile`/Symbol), Auswirkung, Empfehlung und – wo relevant – die Muster-Gegenstelle, zu der der Befund inkonsistent ist.

## Coverage-Grenzen

- Keine Test-Suite ausgeführt (read-only): Test-Befunde sind strukturell (Counts, Referenzen), keine Pass/Fail-Evidenz.
- Stichproben statt Vollabdeckung: ~15 von ~100 Application-Services, Teile der REST-ViewSets/Serializer, ein Bruchteil der 366 MCP-Tool-Handler, 2 von ~50 MCP-Tool-Gruppen im Detail. Die vier größten Dateien (`memory/backends.py` 1661 Z., `memory/honcho_backend.py` 2926 Z., `memory/memory_rest.py` 2901 Z., `mcp_server/tool_registry.py` 2730 Z.) wurden nicht durchgängig gelesen.
- Frontend: nur Stichprobe der handgeschriebenen Typen gegen DRF-Serializer/OpenAPI (u. a. `Requirement`, `TestCase`, `TierEntry`, `Comment`, `Notification`); kein Typecheck, Lint oder Build.
- OpenAPI-Vergleich über den committeten Contract-Snapshot; nicht alle 650 REST-Operationen und nicht alle 366 MCP-Tools einzeln inspiziert.
- ReqIF-XML-Parser ist die Drittbibliothek `reqif>=0.1.1,<0.2` (lokal nicht installiert) → XXE/Entity-Expansion auf dem Upload-Pfad nicht verifizierbar (offener Verifikationspunkt, kein bestätigtes Finding).
- Keine volle RLS-Policy-Matrix, keine Celery-/Worker-Pfade in der Tiefe, keine Honcho/Qdrant-Backends, kein Runtime-Verhalten.
- Der Branch konnte sich während des Audits ändern (Parallel-Orchestrator); Zeilennummern können nach einem Branch-Wechsel verschieben.

---

## Executive Summary

ReqogniLoom zeigt für seine Größe ein ungewöhnlich diszipliniertes Bild: Die Application-Schicht ist Single-Entry-Point, die REST-/MCP-Oberflächen sind gut dokumentiert, die Security-Härtung (RLS-Setzung in `finally`, gepinnte JWT-Verifikation, CSRF bei Cookie-Auth, TOTP-Replay-Schutz, Non-Root-Container, keine Secrets im Repo) liegt über dem Durchschnitt. Die meisten Asymmetrien, die gefunden wurden, sind **Konsistenz-Schulden, keine bestätigten Exploits**.

**Top-Risiken (high):**
- **AUD-001** Memory-Selbstbedienung löscht Einträge direkt per ORM am Service vorbei → aktives Memory-Backend und Audit-Trail bleiben unberührt.
- **AUD-013** Vier Admin-Gates unter zwei Namen mit zwei Bedeutungen → gleicher Name, unterschiedliche Rechte je Datei.
- **AUD-034** Drei reine Read-Tools im MCP werden durch Fail-Closed-Default als WRITE beworben und erzwungen.
- **AUD-045** `tracelinksApi.listForArtifact` liest nur die erste Seite; Trace-Panel, Impact-View und ADR-Supersede arbeiten still mit unvollständigen Daten.

**Dominante Muster:**
1. **Fehlende gemeinsame Primitive mit Drift** (Cross-Cutting A): Auth-Context 7×, UUID-Parsing 9× mit zwei Fehlerverträgen, Admin-Gates 4 Varianten, Page-Parsing 4×, Tenant-Arming 6× mit zwei Teardown-Semantiken, Transient-Error-Klassifikation 3×, Frontend-Fehlermeldungs-Extraktion in 5+ Varianten.
2. **Error-Contract-Fragmentierung** (Cross-Cutting B): kanonischer Envelope vs. flache `{"detail"}`-Bodies; MCP-`tools/call` ohne maschinenlesbaren Fehlercode; Frontend uneinheitliche Normalisierung.
3. **Read/Write- und Lifecycle-Klassifikation inkonsistent** (Cross-Cutting C): MCP-Read-Tools als WRITE, REST-POST-Reads write-gated, `status=outdated` je Entity unterschiedlich, `include_deleted` vs. `include_outdated`.
4. **Layer-Bypässe und doppelte Schreibpfade** (Cross-Cutting D): direkte ORM-Zugriffe in REST/MCP, ungenutzte Serializer-Schreibpfade, doppelte Wrapper.
5. **Skalierung/Pagination nicht einheitlich** (Cross-Cutting E): In-Memory-Filterung, unbounded MCP-Listen, still abgeschnittene Frontend-Listen.

---

## Findings

## Kategorie: Backend-Code

### AUD-001 · high · Backend-Code / Layer-Bypass, Datenkonsistenz, Audit-Trail
**Titel:** Persönliche Memory-Selbstbedienung löscht Zeilen direkt per ORM statt über `MemoryEntryService` — aktives Backend und Audit-Trail bleiben unberührt.
**Evidenz:** `memory/memory_rest.py:2532` (`MemoryEntry.objects.filter(scope=USER, user_id=ctx.user_id).aggregate(...)`), `memory/memory_rest.py:2583` (`MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_USER, user_id=ctx.user_id).delete()`), `memory/memory_rest.py:368` (`User.objects.filter(id=user_id)` in `_is_superuser`).
**Auswirkung:** `DELETE /api/v1/memory/me/` entfernt nur die relationalen Spiegelzeilen. Der Service-Pfad `MemoryEntryService.delete_scope` (`application/memory_entry_service.py:580-606`) ruft dagegen `get_memory_backend().delete_scope(...)` (Qdrant/Honcho-Vektoren überleben einen rohen ORM-Delete) und schreibt den Audit-Eintrag (`_audit`, Zeile 596). Ein Nutzer, der seine Memory löschen will, kann Embeddings in einem externen Backend hinterlassen und keinen Audit-Eintrag erzeugen. Dieselbe Datei nutzt den Service an anderer Stelle bereits korrekt (`memory/memory_rest.py:1582`).
**Empfehlung:** DELETE (und das Aggregat-Read) über `MemoryEntryService` (`delete_scope(scope="user")`, `list`) routen und `_is_superuser` nach `auth_tenancy`/`application` verschieben; die View bleibt transport-only.
**Gegenstelle:** `memory/memory_rest.py:1582` und `MemoryEntryService.forget/delete_scope` (auditiert, backend-aware) sowie ADR-01s Single-Entry-Point-Anspruch für die Memory-Domäne.
**Reviewer:** backend-reviewer

### AUD-002 · medium · Backend-Code / ADR-01-Verletzung + N+1
**Titel:** `ChangeRequestSerializer.to_representation` fragt pro Zeile das ORM ab — und wird vom Change-Request-Listen-Endpoint genutzt.
**Evidenz:** `rest_api/serializers_governance.py:1506-1515` (`ChangeRequestAffectedItem.objects.filter(change_request_id=cr_id)` in `to_representation`), genutzt in `rest_api/views_governance.py:5029-5031` (`serialize_page=lambda page: ChangeRequestSerializer([...], many=True).data`).
**Auswirkung:** Eine Extra-Query pro serialisiertem Change Request (bis zu einer vollen Seite, Default 25). Der Serializer übernimmt Persistenz-Reads, obwohl die REST-Layer-Doku das ausdrücklich ausschließt (`rest_api/serializers.py:27` „No business logic in serializers“).
**Empfehlung:** Affected-Item-IDs im Service/DTO (`_cr_to_dict` oder `ChangeRequestService`) mit einer gebatchten Query laden und als einfachen Key ausgeben; den Serializer rein halten.
**Gegenstelle:** `rest_api/serializers_trace_baseline.py:109-120` (View pre-computet `proposed_by_label` zur Vermeidung von Per-Row-Queries) und der Hinweis im `ChangeRequestDetailSerializer` (`serializers_governance.py:1522-1526`), dass die Liste schlank bleiben muss.
**Reviewer:** backend-reviewer

### AUD-003 · medium · Backend-Code / Skalierbarkeit, Query-Muster
**Titel:** `ArchitectureService.list_architecture_elements` materialisiert den ganzen Workspace und filtert `status`/`search` in Python, obwohl das SQL-Subquery-Muster existiert.
**Evidenz:** `application/architecture_service.py:552-562` (`rows = list(qs.values("id"))`, danach Python-State-Vergleich), `:575` (`elements = list(qs)`), `:585-593` (Search auf der In-Memory-Liste).
**Auswirkung:** Speicher und Laufzeit wachsen mit der Workspace-Größe unabhängig von der angefragten Seite (das ViewSet paginiert danach eine Python-Liste); der Status-Filter re-implementiert, was `state_reader.projected_state_q` bereits in SQL ausdrückt.
**Empfehlung:** `state_reader.projected_state_q(...)` nutzen und `search` wie in `list_requirements` in den Queryset schieben; Ordering vor Pagination beibehalten.
**Gegenstelle:** `application/requirement_service.py:1704-1708` und `application/test_service.py:816-823` (gleicher Filter via `projected_state_q`).
**Reviewer:** backend-reviewer

### AUD-004 · medium · Backend-Code / Transaktionalität, Validierung, N+1
**Titel:** `TestRunService.create_test_run` fragt jedes TestCase in einer Schleife ab und legt für unbekannte IDs still ein Ergebnis mit `test_case=None` an.
**Evidenz:** `application/test_run_service.py:91-99` (`for tc_id in test_case_ids: tc = TestCase.objects.filter(id=tc_id).first()` … `TestRunResult.objects.create(..., test_case=tc, test_case_title=tc.title if tc else f"TestCase:{tc_id}")`).
**Auswirkung:** N+1 bei Run-Erstellung; eine vertippte/fremde `test_case_id` erzeugt eine Ergebniszeile ohne TestCase statt 400/404. Der Tenant-Manager scoped nach Tenant, nicht Workspace → ein TestCase aus einem anderen Workspace desselben Tenants kann angehängt werden.
**Empfehlung:** Eine Query `TestCase.objects.filter(id__in=..., workspace_id=...)`; unbekannte IDs mit `NotFoundError` ablehnen (oder explizit berichten). Der Write selbst ist bereits `@atomic_transaction`.
**Gegenstelle:** `add_result` (`application/test_run_service.py:223-225`) wirft für ein unbekanntes TestCase `NotFoundError`.
**Reviewer:** backend-reviewer

### AUD-005 · medium · Backend-Code / ADR-01-Verletzung (MCP)
**Titel:** `ToolRegistry` fragt für die Workspace-Existenzprüfung direkt das `Workspace`-Model ab.
**Evidenz:** `mcp_server/tool_registry.py:2696-2702` (`from persistence.models import Workspace` … `Workspace.objects.filter(id=workspace_uuid).exists()`), aufgerufen aus `_resolve_dispatch_context` (`:1937`).
**Auswirkung:** Die MCP-Transportschicht greift mit einer ORM-Query in Layer 0 statt über einen Application-Service — genau die Kopplung, die ADR-01 verbietet. Zudem hängt die Prüfung an einem live `TenantContext` (zufällig zu diesem Zeitpunkt bewaffnet) und dupliziert Workspace-Resolution-Logik aus `application.workspace_lookup`/`WorkspaceService`.
**Empfehlung:** Existenz über einen Application-Service/Helper (`application.workspace_lookup` oder `WorkspaceService`) auflösen; die injizierbare `workspace_exists`-Naht für Tests behalten.
**Gegenstelle:** Der eigene Vertrag des Moduls (`mcp_server/tool_registry.py:7`, „REQ-L2-MC-009 direct ApplicationService access“) und `rest_api/user_management_views.py:38`, das `persistence.models` bewusst nicht importiert („ADR-01 / REQ-066“).
**Reviewer:** backend-reviewer

### AUD-006 · medium · Backend-Code / ADR-01-Verletzung + ADR-03-Scoping
**Titel:** Das REST-Workflow-Mixin fragt `workflow.models` direkt ab, inklusive eines `unscoped`-Reads.
**Evidenz:** `rest_api/mixins/workflow_transitions.py:103-115` (`from workflow.models import WorkflowHistoryEntry, WorkflowItemState`; `WorkflowItemState.objects.filter(...)`), `:144-152` (`WorkflowItemState.unscoped.filter(...).values_list("version")`), `:718` (`state_reader`).
**Auswirkung:** Die Transportschicht dupliziert das Read-Model der Workflow-Fassade und verlässt sich für einen Versions-Read auf `.unscoped` (nur RLS-Backstop). Der eigene Docstring (`:10-13`) behauptet „only translates between HTTP and the facade — no business logic (REQ-L3-RA001-004)“; der Kommentar `:133-142` nimmt die ursprüngliche Begründung für die unscoped-Query sogar zurück. Jede Workflow-Schema-Änderung hat nun einen zweiten Konsumenten.
**Empfehlung:** `resolve_workflow_version`, `resolve_proposed_by` und den History-Lookup in `WorkflowFacade`/`workflow.state_reader` verschieben und vom Mixin aus aufrufen.
**Gegenstelle:** `rest_api/mixins/workflow_state.py:31` (nutzt nur `workflow.state_reader`) und die dokumentierte Absicht von `WorkflowTransitionsMixin`.
**Reviewer:** backend-reviewer

### AUD-007 · low · Backend-Code / Toter Code, irreführende Doku
**Titel:** `QUERYSET_OPTIMIZATIONS` + `apply_queryset_optimizations` haben keinen Produktions-Aufrufer.
**Evidenz:** `rest_api/serializers_common.py:1553-1617` (Definition), re-exportiert in `rest_api/serializers.py:67,76,175,215`; einzige Konsumenten sind Tests (`rest_api/tests/test_serializers.py:654-672`). Grep über `backend/` findet keine View-/Service-Nutzung.
**Auswirkung:** Der Modul-Docstring (`serializers.py:25-26`) bewirbt dies als N+1-Vermeidungsmechanismus „applied in ViewSets“, aber nichts wendet ihn an; die echte Optimierung liegt in den Services (`requirement_service.py:1667`, `architecture_service.py:521`). Ein Maintainer kann die tote Map pflegen und glauben, die Listen-Endpoints seien verbessert.
**Empfehlung:** Entweder in die Listen-ViewSets verdrahten oder löschen (inkl. Tests und Docstring-Behauptungen).
**Gegenstelle:** Service-seitige `select_related`-Implementierungen und die dokumentierte Absicht.
**Reviewer:** backend-reviewer

### AUD-008 · low · Backend-Code / Stiller Fehler, Error-Mapping
**Titel:** Breites `except Exception` klassifiziert Fehler per Substring (`"cross"`/`"tenant"`) und kann Serverfehler als Client-Validierungsfehler etikettieren.
**Evidenz:** `application/trace_link_service.py:871-878` (`except Exception as exc:` … `msg = str(exc); if "cross" in msg.lower() or "tenant" in msg.lower(): raise ValidationError("Cross-workspace TraceLinks are not permitted")`).
**Auswirkung:** Jeder DB-/Infra-Fehler, dessen Meldung „tenant“ enthält (NOT NULL auf `tenant_id`, Constraint-Name, Connection-Fehler mit Tenant-Routing), wird zu einem 400 „cross-workspace link“ und verdeckt den echten Fehler gegenüber Aufrufer und Fehler-Taxonomie. Der spezifische `CrossTenantLinkError`-Branch darüber (`:866-869`) deckt den echten Fall bereits ab.
**Empfehlung:** Den Catch-All-Branch entfernen (unerwartete Fehler in den maskierten 500-Pfad laufen lassen) oder nur auf den typisierten Fehler matchen.
**Gegenstelle:** Das typisierte Exception-Mapping direkt darüber und `mcp_server/tools/base.py:620-769` (`map_tool_exception` mappt nach Typ, nie nach Message).
**Reviewer:** backend-reviewer

### AUD-009 · low · Backend-Code / Observability, stiller Fehler
**Titel:** Best-effort-Embedding-Fehler werden nur auf DEBUG geloggt.
**Evidenz:** `application/requirement_service.py:1807-1812` (`except Exception as exc: # noqa: BLE001` … `logger.debug("... embedding generation skipped ...")`).
**Auswirkung:** Ein Embedding-Ausfall oder Dimensions-Mismatch degradiert die semantische Suche still, ohne etwas auf normalem Log-Level sichtbar zu machen. Genau die Fehlerklasse (#794), für die laut umgebendem Docstring Dimensions-Mismatches auf WARNING gehoben wurden.
**Empfehlung:** WARNING (rate-limited) oder Metrik für den Fehler; der nicht-fatale Rückgabevertrag bleibt.
**Gegenstelle:** `warn_dimension_mismatch` (WARNING) zwei Zeilen höher und `application/vector_port.py:1231` (degraded-Flag).
**Reviewer:** backend-reviewer

### AUD-010 · low · Backend-Code / Nebenläufigkeit (Read-Modify-Write)
**Titel:** `TestRunService.close_test_run` leitet den Aggregat-Status aus einem ungelockten Read ab, während der Ergebnis-Pfad `select_for_update` nutzt.
**Evidenz:** `application/test_run_service.py:147-186` (plain `TestRun.objects.prefetch_related("results").filter(...)` dann `test_run.save()`), im eigenen Docstring `:157-163` eingestanden; das gelockte Gegenstück ist `_sync_run_status_from_results` (`:473-505`).
**Auswirkung:** Ein Close, das mit einem Result-Post konkurriert, kann einen frisch abgeleiteten Status/`finished_at` überschreiben. Das Fenster ist schmal und selbstheilend, aber der Endpoint kann ein veraltetes Urteil zurückgeben.
**Empfehlung:** `_sync_run_status_from_results` (oder ein Row-Lock) in `close_test_run` wiederverwenden.
**Gegenstelle:** Die Methode 300 Zeilen tiefer in derselben Klasse, die dokumentiert, warum der Lock zwingend ist.
**Reviewer:** backend-reviewer

### AUD-011 · low · Backend-Code / ADR-01 (doppelter Schreibpfad), toter Produktivcode
**Titel:** `UserProfileSerializer.update()` persistiert die User-Zeile direkt, aber der einzige Produktions-Aufrufer umgeht ihn.
**Evidenz:** `rest_api/serializers_io.py:297-310` (`instance.save(update_fields=updated_fields)`), während `rest_api/auth_views.py:1242-1244` den Serializer validiert und dann `UserProfileService().update_profile(...)` aufruft.
**Auswirkung:** Zwei Persistenzpfade für `PATCH /auth/me/`; der Serializer-Pfad umgeht den Service (kein Audit/Validierung dort) und wird nur von Tests ausgeführt (`rest_api/tests/test_auth_login.py:318-322`). Ein künftiger Aufrufer, der `serializer.save()` nutzt, umgeht still die Service-Schicht.
**Empfehlung:** `update()` entfernen (Read/Write-Field-Serializer + Service) oder die View darauf umstellen und den doppelten Service-Aufruf löschen.
**Gegenstelle:** Jede andere Entity-Schreiboperation in der REST-Schicht geht durch einen Application-Service.
**Reviewer:** backend-reviewer

### AUD-012 · low · Backend-Code / N+1, Nebenläufigkeit
**Titel:** `TraceLinkManager.batch_delete` holt jeden Link einzeln und nimmt keinen Graph-Lock, anders als die übrigen Graph-Mutationen.
**Evidenz:** `traceability/trace_link_manager.py:695-705` (`for link_id in link_ids: link = TraceLink.objects.get(pk=link_id)`); der Modul-Docstring `:29-38` stellt `batch_delete` bewusst außerhalb des Advisory-Locks.
**Auswirkung:** N+1 für einen Batch-Endpoint; eine konkurrierende Graph-Mutation kann mit der Hierarchie-Re-Derivation interleaven. Die Lock-Auslassung ist dokumentiert, das N+1 nicht.
**Empfehlung:** Das ganze Set mit einer `filter(id__in=link_ids)`-Query laden (und den Advisory-Lock erwägen, wenn die Re-Derivation serialisiert sein muss).
**Gegenstelle:** `create/update/delete/batch_create` derselben Klasse nehmen alle `acquire_tenant_advisory_lock`.
**Reviewer:** backend-reviewer

### AUD-013 · high · Backend-Code / Maintainability, Security (Authorization)
**Titel:** Vier Admin-Gates, zwei Namen, zwei Bedeutungen über `admin_ops` und `memory`.
**Evidenz:** `backend/admin_ops/theme_rest.py:58-61`, `backend/admin_ops/rate_limit_rest.py:57-63` (`ctx.has_role("admin") or is_tenant_admin`) vs. `backend/admin_ops/artifact_vector_rest.py:45-49`, `backend/memory/memory_rest.py:328` (nur Tenant-Admin); `admin_ops/embedding_rest.py:72-78` und `artifact_vector_rest.py:52-58` sind byte-identische `_is_superuser`-Kopien.
**Auswirkung:** Das gleichnamige `_is_system_admin` gewährt je nach Datei unterschiedlichen Zugriff: ein workspace-scoped Admin passiert Theme-/Rate-Limit-Writes, wird aber bei Vector-/Memory-Writes abgelehnt. Ein Test, der den einen Helper patcht, schützt den anderen nicht. Die strengere Memory-Variante wurde explizit nach einem Review eingeführt, weil die lose Form zu breit war (`memory/memory_rest.py:330-345`) — die losen Kopien sind eine bekannte Bug-Klasse, keine Stilfrage.
**Empfehlung:** Ein `auth_tenancy`-Helper mit expliziten Varianten (`require_tenant_admin`, `require_admin_or_tenant_admin`, `require_superuser`) überall nutzen; lokale Kopien löschen.
**Gegenstelle:** `auth_tenancy/resource_scope.py:1347` `_is_tenant_admin` ist die kanonische Quelle; jede App leitet sie neu ab statt zu importieren.
**Reviewer:** code-reviewer

### AUD-014 · medium · Backend-Code / Maintainability (Duplikation)
**Titel:** `_auth_context` 7× in 5 Dateien kopiert, `_workspace_id_from_kwargs` 3×.
**Evidenz:** `_auth_context`: `admin_ops/rest.py:263`, `:513`, `admin_ops/health_rest.py:908`, `admin_ops/banner_rest.py:82`, `auth_tenancy/rest_item_permission.py:201`, `auth_tenancy/rest_workspace_members.py:139`, `:361`; `_workspace_id_from_kwargs`: `admin_ops/banner_rest.py:275`, `auth_tenancy/rest_item_permission.py:210`, `auth_tenancy/rest_workspace_members.py:148`.
**Auswirkung:** Derselbe Fünf-Zeilen-Guard in zwei Apps und zwei Layern, bereits gedriftet: teils `@staticmethod`, teils Modulfunktion, `banner_rest.py:82` ohne Docstring, die auth_tenancy-Kopien mit. Eine Änderung am Auth-Context-Vertrag müsste an sieben Stellen nachgezogen werden; eine vergessene Stelle schwächt still eine View.
**Empfehlung:** `auth_tenancy.rest.AuthContextMixin` (oder `get_auth_context_or_403`) und `workspace_id_from_kwargs(request)` bereitstellen; alle Views erben/importieren.
**Gegenstelle:** `admin_ops` importiert `HasOperationPermission` bereits aus `auth_tenancy.rest`.
**Reviewer:** code-reviewer

### AUD-015 · medium · Backend-Code / Maintainability, Robustheit (Input-Validierung)
**Titel:** UUID-Coercion-Helper ≥9× neu implementiert, mit zwei inkompatiblen Fehlerverträgen.
**Evidenz:** Rückgabe `None` bei Fehler: `memory/policy.py:88`, `memory/tasks.py:244`, `memory/context_builder.py:395`, `memory/backends.py:1199`, `baseline/views.py:130`, `application/memory_entry_service.py:93`. Wirft `ValidationError`: `memory/memory_rest.py:209`, `admin_ops/rest.py:201`, `admin_ops/services/admin_restore_service.py:101`.
**Auswirkung:** Ein Aufrufer kann nicht vorhersagen, ob eine kaputte ID einen 400 oder ein stilles `None` erzeugt. `baseline/views.py:130` verlässt sich darauf, dass jede Aufrufstelle das `None` prüft (tut sie heute, nichts erzwingt es). Der Docstring in `memory/tasks.py:244` sagt sogar, er „mirrors `memory.backends._maybe_uuid`“ — die Kopien wissen voneinander.
**Empfehlung:** Ein Helper mit explizitem `strict`-Flag (oder `parse_uuid_or_none`/`parse_uuid_or_raise`) in `application`/`persistence`, überall importiert.
**Gegenstelle:** Das Repo zentralisiert andere Primitive (Pagination, Error-Envelope) in Shared Modules; UUID-Parsing ist die Ausnahme.
**Reviewer:** code-reviewer

### AUD-016 · medium · Backend-Code / Maintainability, Robustheit (Pagination)
**Titel:** `page`/`page_size`-Parsing 4× in `memory_rest.py` dupliziert, nur eine Stelle clampt.
**Evidenz:** `memory/memory_rest.py:1178` (parst und clampt bei `:1190-1191` auf `MAX_PAGE_SIZE`) vs. `:1437`, `:2111`, `:2546` (nur parsen; der Service clampt in `application/memory_entry_service.py:270`).
**Auswirkung:** Die vier Endpoints verhalten sich bei Out-of-Range-Input unterschiedlich: einer clampt in der View, drei hängen am Service-Clamp; zwei fangen `(TypeError, ValueError)`, einer `(ValidationError, TypeError, ValueError)`. Ein künftiges Bound müsste an vier Stellen ergänzt werden.
**Empfehlung:** `_parse_page_params(request) -> tuple[int, int]` extrahieren (oder eine DRF-Pagination-Klasse wiederverwenden) und die drei Kopien löschen.
**Gegenstelle:** `admin_ops`/`rest_api` nutzen `StandardPagination` (`rest_api/views_common.py:1182`) statt Hand-Parsing.
**Reviewer:** code-reviewer

### AUD-017 · medium · Backend-Code / Robustheit, Maintainability (Tenant-Scoping)
**Titel:** Tenant-Context-Arming 6× in `se_metrics/aggregator.py` handgerollt, mit zwei unterschiedlichen Teardown-Semantiken.
**Evidenz:** `se_metrics/aggregator.py:144/190`, `:200/211`, `:230/329`, `:347/385` — `set_request_tenant(...)` + unbedingtes `clear_request_tenant()` im `finally`; `:420-468` und `:503-556` sichern den vorherigen Kontext und restaurieren ihn stattdessen.
**Auswirkung:** Die zwei Varianten sind nur durch die Aufrufstelle sicher (Worker-Thread vs. Caller-Thread). Nichts kodiert das: Wird einer der vier Fetcher je auf dem Request-Thread gerufen, deaktiviert sein `finally` den Tenant/RLS-Kontext des Aufrufers für alles Folgende — genau das, was `persistence/middleware.py:50-59` „load-bearing“ nennt. Das korrekte, verschachtelungsgesicherte Muster existiert bereits in `memory/backends.py:1277-1295` (`_tenant_context`).
**Empfehlung:** Einen `@contextmanager tenant_scoped(tenant_id)` in `persistence` extrahieren und an allen sechs Stellen nutzen.
**Gegenstelle:** `memory/backends.py:1277` und `memory/injection_policy.py:129` implementieren die abgesicherte Variante; `se_metrics` beide Varianten.
**Reviewer:** code-reviewer

### AUD-018 · medium · Backend-Code / Maintainability (toter Code)
**Titel:** Exportierte Funktionen ohne Aufrufer; eine dupliziert eine lebende Service-Methode.
**Evidenz:** `memory/backends.py:1262-1274` `resolve_memory_entry_owner` ist in `__all__` (`:1659`), hat null Aufrufer, während `application/memory_entry_service.py:1096-1101` `_fetch_entry` denselben Lookup implementiert; `resilience/services.py:96-121` `execute_optional_async` (in `__all__`) ohne Aufrufer und Test; `diagram/mermaid_live_renderer.py:355-360` `get_mermaid_live_renderer` (in `__all__`) ohne Aufrufer.
**Auswirkung:** Tote Oberfläche, die trotzdem gepflegt und typisiert werden muss. Der Docstring von `resolve_memory_entry_owner` begründet sich mit „so `mcp_server/tools/*.py` never needs a direct `.objects` access“, aber die MCP-Tools rufen sie nicht auf — die Begründung ist veraltet. `execute_optional_async` ist eine nicht verdrahtete Fassade (Rewiring laut Modul out of scope), die öffentliche API bewirbt eine Fähigkeit, die nichts ausübt.
**Empfehlung:** `resolve_memory_entry_owner` und `get_mermaid_live_renderer` löschen; `execute_optional_async` entweder verdrahten (mit Test) oder aus `__all__` und Fassade nehmen.
**Gegenstelle:** `context_graph` hält seine öffentliche Oberfläche minimal (`admin_ops.py` exportiert nur, was `tasks.py` und das Management-Command nutzen).
**Reviewer:** code-reviewer

### AUD-019 · medium · Backend-Code / Maintainability (Struktur-Konsistenz)
**Titel:** Vier verschiedene Ablageorte und zwei Namensschemata für REST-Adapter.
**Evidenz:** `rest_api/*_views.py` (35 Dateien: `diagram_views.py`, `icd_views.py`, `metrics_views.py`) vs. app-lokal `memory/memory_rest.py` und `admin_ops/{rest,banner_rest,theme_rest,rate_limit_rest,embedding_rest,artifact_vector_rest,health_rest}.py` vs. `baseline/views.py` + `baseline/urls.py` (gemountet in `rest_api/urls.py:449`) vs. `admin_ops/rest.py` (generischer Name neben domänenbenannten Geschwistern).
**Auswirkung:** Es gibt keine Regel, der ein Contributor folgen kann: REST für die acht Apps liegt an vier Orten und heißt `*_views`, `*_rest` oder `views.py`. Tests folgen der Aufteilung (`rest_api/tests/test_diagram_crud_views.py` vs. `admin_ops/tests/test_banner_rest.py`), Auffindbarkeit und Review-Grenzen unterscheiden sich pro Domäne.
**Empfehlung:** Eine Regel dokumentieren und konvergieren (z. B. alle Adapter in `rest_api/<domain>_views.py` oder alle app-lokal `<domain>_views.py`); `_rest`-Module umbenennen oder `admin_ops`/`memory` explizit als Ausnahme im Architektur-Dokument deklarieren.
**Gegenstelle:** Die dominante Konvention ist `rest_api/<domain>_views.py` (35 Dateien vs. 7 `*_rest.py`).
**Reviewer:** code-reviewer

### AUD-020 · medium · Backend-Code / Maintainability (Duplikation, Drift)
**Titel:** Transient-Error-Klassifikation dreifach implementiert, mit bereits divergierten Namensmengen.
**Evidenz:** `resilience/retry.py:67,73-97,114-141` (`_RETRYABLE_STATUS`, `_TRANSIENT_NAMES`, `is_transient`), `llm_adapter/resilient_transport.py:107+` (`classify_exception`), `memory/honcho_backend.py:593-645` (`_UNAVAILABLE_EXCEPTION_NAMES`, `_is_engine_unavailable_error`).
**Auswirkung:** Dieselbe Exception kann auf einem Pfad retrybar und auf einem anderen permanent sein (z. B. `ResponseHandlingException` nur im Retry-Set, `ServerError` nur im Honcho-Set, die Auth-Failure-Regel nur im LLM-Adapter). Genau solche Mengen driften still; eine falsche Klassifikation verbrennt entweder das Retry-Budget oder öffnet den Circuit Breaker für eine permanente Fehlkonfiguration (der dokumentierte #714-Fall).
**Empfehlung:** Die Taxonomie in `resilience.policies` belassen (existiert bereits, `policies.py:19-47`), `classify_exception(exc) -> ResilienceError` einmal exponieren und die drei Aufrufstellen die Klassenmenge per optionalem Parameter erweitern lassen statt neu deklarieren.
**Gegenstelle:** `resilience/policies.py` definiert die gemeinsame `TransientError`/`NonRetryableError`-Hierarchie explizit, um diese Spaltung zu vermeiden.
**Reviewer:** code-reviewer

### AUD-021 · low · Backend-Code / Maintainability (SRP)
**Titel:** `memory_rest.py` ist ein 2901-Zeilen-God-Modul mit 25 Klassen.
**Evidenz:** `memory/memory_rest.py` — 2901 Zeilen, 25 Klassen (`:219` … `:2829`), 47 Funktionen, deckt Settings, Entries, Digest, Session-Summaries, Search, Ask, Promote, Export, Selbstbedienung und Webhooks ab.
**Auswirkung:** Jede Memory-Admin-/User-Angelegenheit teilt sich ein Modul und eine Testdatei. Reviews und Merges kollidieren; die duplizierte Pagination (AUD-016) ist ein Symptom der Größe.
**Empfehlung:** Nach Ressource aufteilen (`memory_entries_rest.py`, `memory_settings_rest.py`, `memory_search_rest.py`, `memory_webhooks_rest.py`) und in `rest_api/urls.py` mounten.
**Gegenstelle:** `admin_ops` splittet seine Adapter bereits pro Domäne (`banner_rest`, `theme_rest`, `rate_limit_rest`, …).
**Reviewer:** code-reviewer

### AUD-022 · low · Backend-Code / Lesbarkeit (Docstrings/Typing)
**Titel:** Öffentliche Handler und Entry-Points ohne Docstring; eine fehlende Return-Annotation.
**Evidenz:** 28 HTTP-Handler ohne Docstring in `memory/memory_rest.py` (z. B. `:636`, `:1166`, `:2473`), ~20 in `admin_ops/*_rest.py` (z. B. `theme_rest.py:109`, `rate_limit_rest.py:124`), `context_graph/projector.py:76 handle_event`, `memory/projector.py:141 handle_event`, 12 Methoden in `memory/backends.py` (z. B. `:1342`), 5 `assert_*` in `memory/policy.py:287-323`; `icd/services.py:464` ohne Return-Annotation.
**Auswirkung:** Die Docstring-Abdeckung in `application/` und `rest_api/` ist exzellent, die Lücke konzentriert sich genau auf die Adapter, die ohne Kontext am schwersten zu lesen sind. Zwei `handle_event`-Projektor-Einstiegspunkte sind der Kern der Event-Pipeline und undokumentiert.
**Empfehlung:** Ein-Zeilen-Docstrings für öffentliche Handler/Entry-Points; `list_icd_parameters` annotieren; ggf. ein Docstring-Check in CI für öffentliche Defs in `backend/*/[a-z_]*.py`.
**Gegenstelle:** `rest_api/*_views.py` dokumentiert fast jeden Handler; `memory/apps.py:88 ready` und die `admin_ops`-Handler nicht.
**Reviewer:** code-reviewer

### AUD-023 · low · Backend-Code / Robustheit (Tests)
**Titel:** `context_graph` hat das dünnste Test-Verhältnis; der Celery-Task ist ungetestet.
**Evidenz:** `context_graph` = 907 Source-Zeilen vs. 27 Testfunktionen in 5 Dateien (≈34 Zeilen/Test) gegenüber `se_metrics` 2934/125 (≈23), `diagram` 5646/313 (≈18), `icd` 2904/93 (≈31); `context_graph/tasks.py:20-45` hat keinen Test (Konsumenten patchen nur `.delay`, `rest_api/tests/test_context_graph_settings_views.py:101`), die Error-/Logging-Branches `:32-45` laufen nie.
**Auswirkung:** Projektor, Generatoren und RLS-Pfade sind gut abgedeckt, aber der Async-Wrapper, der einen potenziell teuren Rebuild auslöst, wird gar nicht ausgeübt; ein kaputtes Result-Mapping oder ein Exception-Pfad zeigte sich nur in Produktionslogs.
**Empfehlung:** Direkten Test für `rebuild_workspace_graph_task` (Erfolg + fehlschlagender Rebuild) mit gepatchter `admin_ops`-Funktion; ggf. ein Coverage-Floor pro App.
**Gegenstelle:** `resilience/tests` und `se_metrics/tests` decken ihre Task-/Service-Grenzen direkt ab.
**Reviewer:** code-reviewer

### AUD-024 · low · Backend-Code / Maintainability (AppConfig-Hygiene)
**Titel:** AppConfig trägt Settings-Mapping-Logik; `admin_ops`-Metadaten sind veraltet.
**Evidenz:** `memory/apps.py:23-46` `_apply_memory_settings_override` mappt eine `SystemMemorySettings`-Zeile auf `EmbeddingProviderConfig`, plus Tenant-Teardown-Signal `:49-75` (262-Zeilen-`apps.py`); `admin_ops/apps.py:20` `verbose_name = "AdminOps — Disaster Recovery"`, obwohl die App auch Banner, Themes, Rate Limits, Embeddings und Health besitzt.
**Auswirkung:** `apps.py` sollte verdrahten, nicht Business-Mapping enthalten. Das Mapping gehört neben `memory/consolidation_config.py`, es ist über eine DI-Naht registriert, Verschieben ändert also nur die Lokalität. Der veraltete `verbose_name` führt jeden Admin-UI-Leser irre.
**Empfehlung:** `_apply_memory_settings_override` in ein Memory-Settings-Modul verschieben; `AdminOpsConfig.verbose_name` aktualisieren.
**Gegenstelle:** `context_graph/apps.py:12-21` ist reine Metadaten- und `ready()`-Verdrahtung.
**Reviewer:** code-reviewer

### AUD-025 · low · Backend-Code / Maintainability (Magic Numbers)
**Titel:** `_parse_timeframe_days` hardcodet `30` dreimal, obwohl `DEFAULT_TIMEFRAME` deklariert ist.
**Evidenz:** `se_metrics/aggregator.py:66` `DEFAULT_TIMEFRAME = "P30D"`; `:86-94` liefert Literal `30` auf drei Fallback-Branches.
**Auswirkung:** Deklarierter Default und Fallback sind unabhängige Literale: `DEFAULT_TIMEFRAME` auf `P7D` zu ändern ließe den Parse-Fallback bei 30 Tagen, „kein Timeframe“ und „Default-Timeframe“ würden auseinanderlaufen. Klein, aber genau die Drift, die ein benannter Konstanten-Wert verhindert.
**Empfehlung:** Fallback aus `DEFAULT_TIMEFRAME` ableiten (`_parse_timeframe_days(DEFAULT_TIMEFRAME)`) oder `DEFAULT_TIMEFRAME_DAYS = 30` einführen und beides nutzen.
**Gegenstelle:** Der Rest von `se_metrics` benennt seine Konstanten (`_MAX_WORKERS = 4`, `_NON_TEST_VERIFICATION_METHODS`).
**Reviewer:** code-reviewer

---

## Kategorie: REST

### AUD-026 · medium · REST / Error-Contract
**Titel:** Mehrere Views liefern flache `{"detail": ...}`-Bodies statt des kanonischen Error-Envelopes (konsolidiert aus zwei Reviews).
**Evidenz:** `rest_api/link_type_views.py:44-48`, `admin_ops/rate_limit_rest.py:146,167,187,201,219`, `rest_api/auth_views.py:1080`, `baseline/views.py:206,212,223,229,238,244,250,274,280`.
**Auswirkung:** Der Exception-Handler normalisiert Exceptions, aber explizite `Response({"detail": ...})`-Bodies umgehen ihn; Clients, die auf `body.error.code` branchen, müssen diese Routen spezialbehandeln. `error_envelope.py:11-15` formuliert den Ein-Vertrag ausdrücklich: ein flacher Body beim Client ist eine Vertrags-Divergenz. Im `baseline`-Fall kommen bewusst gebaute Response-Objekte hinzu, sodass der Handler gar nicht greifen kann.
**Empfehlung:** Diese Stellen über `build_error_response("PERMISSION_DENIED"/"NOT_FOUND"/"VALIDATION_ERROR", lang, ...)` routen.
**Gegenstelle:** `rest_api/error_envelope.py:11-15`; alle anderen Views nutzen `build_error_response`.
**Reviewer:** api-specialist, code-reviewer

### AUD-027 · medium · REST / Stiller Fehler, Tenant-Scoping
**Titel:** `baseline/views.py` verwandelt einen fehlenden Tenant-Kontext in ein leeres 200.
**Evidenz:** `baseline/views.py:259-264` (`except Exception: tenant_id = None`); `baseline/services.py:376-378` liefert `[]` für `tenant_id is None`, der Endpoint antwortet `200 {"count": 0, ...}`; die Klasse `BaselineScopePreviewView` (`:288-300`) existiert nur für einen Test (`baseline/tests/test_scope_preview.py:381`).
**Auswirkung:** „Kein Tenant-Kontext“ ist ununterscheidbar von „nichts im Scope“ — ein stiller Fehler bei einem potenziell workspace-übergreifenden Read. Der Test-only-Wrapper ist Indirektion mit `# pragma: no cover`.
**Empfehlung:** Bei ungesetztem `TenantContext` 400/500 zurückgeben statt auf „kein Tenant-Filter“ zu fallen; Wrapper durch echte `APIView` ersetzen oder löschen und Test anpassen.
**Gegenstelle:** `memory/memory_rest.py` und alle `admin_ops`-Adapter nutzen den kanonischen Envelope (siehe AUD-026).
**Reviewer:** code-reviewer

### AUD-028 · medium · REST / OpenAPI-Korrektheit
**Titel:** OpenAPI dokumentiert falsche Erfolgscodes (und fehlende 409/Body) für die Workspace-Clone-/Delete-Actions.
**Evidenz:** `rest_api/views_governance.py:2890-2893` (Clone liefert 201), `:3045-3052` (geteilter Hard-Delete liefert 204, plus 409 bei `:3012`/`:3024`); committeter Contract `rest_api/tests/fixtures/openapi_contract_snapshot.json` (`workspaces_clone_create` = nur 200, `workspaces_delete_create` = nur 200, `workspaces_destroy` = 204 ohne Request-Body und ohne 409).
**Auswirkung:** Generierte Clients modellieren den falschen Erfolgsstatus; `DELETE /workspaces/{id}/` ist ohne den required `confirmation`-Body und ohne die zwei realen CONFLICT-Branches dokumentiert und wirkt ohne Payload aufrufbar.
**Empfehlung:** `@extend_schema(request=..., responses={...})` an `clone`, `delete_workspace` und `destroy` ergänzen (204 + 409 + 400 für Hard-Delete; 201 für Clone).
**Gegenstelle:** Jedes Router-`destroy` dokumentiert 204, `workspaces_create` korrekt 201.
**Reviewer:** api-specialist

### AUD-029 · medium · REST / MCP-Parität, Read/Write-Gate
**Titel:** Read-only-Operationen sind auf REST write-gated, auf MCP aber read-klassifiziert.
**Evidenz:** `rest_api/filter_views.py:226-239` (`POST /filters/validate/`; das 403 ist als „caller has no read role“ dokumentiert, aber kein `required_operation = READ` deklariert, daher mappt `RbacPermission` POST auf WRITE); `mcp_server/tool_registry.py:751` (`document.projection_status` ist READ auf MCP, während der REST-Zwilling `POST /documents/projection-status/` write-gated ist); ebenso Glossary `reference_resolve`/`upgrade_to_head`.
**Auswirkung:** Ein Viewer (READ only, `auth_tenancy/services/authorization.py:272`) wird bei reinen Reads/Validierungen auf REST abgewiesen, während dieselbe Fähigkeit auf MCP offen ist. OpenAPI-Text und Implementierung widersprechen sich, wer aufrufen darf.
**Empfehlung:** `required_operation = Operation.READ` auf read-only POST-Views deklarieren (Präzedenz `ApiKeyViewSet`, #716) oder wo möglich auf GET umstellen.
**Gegenstelle:** `ApiKeyViewSet` senkt seinen POST ausdrücklich auf READ (`rest_api/api_key_views.py:103`), damit ein Viewer ihn nutzen kann.
**Reviewer:** api-specialist

### AUD-030 · medium · REST / MCP-Parität, Lifecycle-Semantik
**Titel:** `status=outdated` bedeutet je Entity etwas anderes: akzeptiert bei ADR/Risk/Issue, abgelehnt bei Requirement; MCP bewirbt es weiterhin.
**Evidenz:** `application/adr_service.py:478-497` (routet `"outdated"` auf das Soft-Delete-Flag), `application/requirement_service.py:1639-1644` (`FILTER_UNKNOWN_VALUE`), `mcp_server/tools/requirements.py:457-460` (Schema sagt, `status` dürfe `'outdated'` sein).
**Auswirkung:** Derselbe Query-Parameter ist auf den meisten Entity-Collections ein gültiger Lifecycle-Selektor, auf `/requirements/` aber ein 400; die MCP-`requirement.query`-Beschreibung sagt einem Agenten das Gegenteil dessen, was der Service tut.
**Empfehlung:** Eine Lifecycle-Konvention (die #2223-`lifecycle_status`-Achse) über alle Entity-Listen festschreiben und bis dahin die MCP-Beschreibung korrigieren.
**Gegenstelle:** `docs/api/REST-CONVENTIONS.md` und der #2223-Split erklären die zwei Achsen als getrennt.
**Reviewer:** api-specialist

### AUD-031 · low · REST / OpenAPI-Metadaten
**Titel:** OpenAPI `info.version` ist `0.1.0` und widerspricht der `/api/v1/`-URI und der Produktversion.
**Evidenz:** `reqogniloom/settings.py:1370`.
**Auswirkung:** Clients und SDK-Generatoren stempeln das Schema als v0.1.0, während der Pfad v1 sagt und `VERSION` 1.9.0-beta.11 ist; das generierte Dokument ist keiner Release zuordenbar.
**Empfehlung:** Produkt-/API-Version in `SPECTACULAR_SETTINGS` einspeisen (oder `v1` setzen) statt eines Literals.
**Gegenstelle:** `/api/v1/`-Routing und `reqogniloom/version.py`.
**Reviewer:** api-specialist

### AUD-032 · low · REST / Toter Code, irreführende Doku
**Titel:** `EXEMPT_PATH_PREFIXES` ist toter Code und widerspricht den dokumentierten öffentlichen Entry-Points.
**Evidenz:** `auth_tenancy/middleware.py:32-38` (listet `/api/openapi.json`, aber nicht `/openapi.json` oder die Schema-Routen), `:68` (`is_exempt_path` hat keinen Produktions-Aufrufer).
**Auswirkung:** Die Exempt-Liste wird gepflegt und getestet, als schütze sie öffentliche Endpoints, aber nichts ruft sie auf; ein Leser (oder der `urls.py`-Kommentar `reqogniloom/urls.py:49-57`) wird über die tatsächlich exempten Pfade getäuscht.
**Empfehlung:** Entweder in die Middleware verdrahten oder löschen; vor dem Behalten mit dem realen öffentlichen Routen-Set abgleichen.
**Gegenstelle:** Die realen Probe-/Schema-Routen in `reqogniloom/urls.py`.
**Reviewer:** api-specialist

### AUD-033 · low · REST / Routing-Konsistenz
**Titel:** Der deprecated `/health/`-Alias hat keine No-Slash-Form, anders als die Live-/Ready-Probes.
**Evidenz:** `reqogniloom/urls.py:37-43`.
**Auswirkung:** `/health/live` und `/health/ready` antworten in beiden Formen (damit `curl -f` einen Redirect nicht als grün liest), `/health` liefert dagegen eine HTML-404, während `/health/` funktioniert; mit `APPEND_SLASH=False` gibt es keinen Redirect.
**Empfehlung:** `path("health", HealthAliasView...)` daneben registrieren, passend zu den Probe-Paaren.
**Gegenstelle:** `/health/live`- und `/health/ready`-Paarung.
**Reviewer:** api-specialist

---

## Kategorie: MCP

### AUD-034 · high · MCP / Read/Write-Klassifikation
**Titel:** Read-only-Tools werden als WRITE beworben und erzwungen (`context.related`, `traceability.coverage`, `traceability.vcrm`).
**Evidenz:** `mcp_server/tool_registry.py:445` (Context-`read_only` listet nur `change_impact`/`test_coverage`), `:405` (Traceability-`read_only` lässt `coverage`/`vcrm` weg), `:2414` (`_is_write_tool` fail-closed).
**Auswirkung:** `_is_write_tool` exemptet nur Namen in `read_only` oder mit `.read`/`.query`-Suffix, diese drei reinen Reads fallen also auf WRITE. Ein read-only gescopter API-Key wird ihnen verweigert, das Write-RBAC-Gate läuft auf einem Read, und `tools/list` blendet sie für Viewer aus. Der eigene Test zu `context.related` prüft Read-only-Status, aber gegen den historischen `_WRITE_TOOL_PREFIXES`-Katalog, der nur aus expliziten `write_tools` abgeleitet ist und den Fail-Closed-Default daher nicht sieht.
**Empfehlung:** Die drei Namen in die `_GroupSpec.read_only`-Sets aufnehmen (und den Test `registry._is_write_tool(name) is False` prüfen lassen statt den Katalog).
**Gegenstelle:** `audit.se_audit` wurde aus genau diesem Grund in #2214 auf read verschoben (`tool_registry.py:536`); `docs/api/MCP-SURFACE.md:492` beschreibt coverage/vcrm als Read-Capabilities.
**Reviewer:** api-specialist

### AUD-035 · medium · MCP / Input-Schema-Konsistenz
**Titel:** Zwei Query-Tools exponieren nur den Legacy-Parameter `include_deleted`; das kanonische `include_outdated` wird still ignoriert.
**Evidenz:** `mcp_server/tools/needs.py:105` (Schema `include_deleted`), `:305` (`bool(params.get("include_deleted"))`), `mcp_server/tools/diagram.py:209,553`.
**Auswirkung:** Jedes andere MCP-List-Tool (`architecture`, `document`, `work_item`, `generic`) nutzt `include_outdated`. Ein Agent, der den kanonischen Key an `needs.query`/`diagram.query` schickt, erhält weder Fehler noch Outdated-Zeilen — genau die Klasse „silently ignored parameter“, gegen die das Projekt `reject_unknown_params` (#459) eingeführt hat.
**Empfehlung:** `include_outdated` als kanonisch akzeptieren, `include_deleted` als deprecated Alias (das `parse_include_outdated`-Muster), oder unbekannte Parameter ablehnen.
**Gegenstelle:** `rest_api/query_params.py:127` definiert `INCLUDE_OUTDATED_ALIASES` für REST; MCP folgt dem in diesen zwei Tools nicht.
**Reviewer:** api-specialist

### AUD-036 · medium · MCP / Pagination
**Titel:** 25 MCP-List-/Query-Tools liefern unbeschränkte Collections, während ihre REST-Zwillinge paginieren.
**Evidenz:** `mcp_server/tools/base.py:69-72` (`parse_pagination`, opt-in genutzt), `mcp_server/tools/architecture.py:154-166` (`architecture.query` ohne limit/offset), `mcp_server/tools/needs.py:99-111`.
**Auswirkung:** `architecture.query`, `document.query`, `test.query`, `work_item.query`, `needs.query`, `baseline.list`, `comment.list`, `goal.query`, `icd.query`, `milestone.list` u. a. materialisieren einen ganzen Workspace in einer Antwort, während `requirement.query`, `adr.query`, `risk.query` bei 50/500 kappen. Ein Agent kann seinen Kontext mit einem Call sprengen, und dieselbe Entity verhält sich je Tool-Familie anders.
**Empfehlung:** `parse_pagination` (oder den workspace-konfigurierten Default) für jedes List-/Query-Schema übernehmen und einen Lint ergänzen, der für jedes `*.query`/`*.list` ein Bound verlangt.
**Gegenstelle:** `rest_api/serializers_common.py:829-872` (`StandardPagination` auf jeder REST-Liste, Default 25/max 100); der `parse_pagination`-Docstring sagt selbst, dass ein `*.query` früher den ganzen Workspace lud und durch C3/#1668 beschränkt wurde.
**Reviewer:** api-specialist

### AUD-037 · low · MCP / Pagination-Konstanten
**Titel:** MCP-Seitengrößen-Defaults/-Caps divergieren von REST (50/500 vs. 25/100).
**Evidenz:** `mcp_server/tools/base.py:71-72` vs. `rest_api/serializers_common.py:869-872`.
**Auswirkung:** Dieselbe Entity-Liste liefert je Transport unterschiedliche Fenster (z. B. `test.run_list` Default 100, max 500; REST test-runs 25/100), ohne gemeinsame Konstante und ohne dokumentierte Begründung der Divergenz.
**Empfehlung:** Entweder Konstanten teilen oder die MCP-Rationale in `MCP-SURFACE.md` dokumentieren.
**Gegenstelle:** RESTs `StandardPagination` ist die einzige Quelle für REST.
**Reviewer:** api-specialist

### AUD-038 · low · MCP / Schema-Qualität
**Titel:** Input-Schemas unvollständig: 197 von 1307 Properties ohne Beschreibung, 37 Object-/Array-Properties ohne verschachtelte Shape.
**Evidenz:** `mcp_server/tools/memory.py:296-309` (`memory.list`-Properties sind nackte Typen), `mcp_server/tools/cross_cutting.py:1052-1059` (`group.list`), lose Beispiele `attribute_migration.plan` und `create_form_definition.import` (`document`).
**Auswirkung:** Agenten müssen Parameternamen und Payload-Keys raten; Memory (45/46) und Group (13/13) sind am schlechtesten. Das Manifest dokumentiert den Rest, es ist also per-Schema-Drift, keine Policy.
**Empfehlung:** `description` an jede Property und `items`/`additionalProperties`/`properties` an jeden Container-Typ; Schema-Lint im Manifest-Drift-Gate ergänzen.
**Gegenstelle:** Die meisten `requirement.*`-, `document.*`- und `work_item.*`-Schemas sind vollständig beschrieben.
**Reviewer:** api-specialist

### AUD-039 · low · MCP / Fehler-Mapping
**Titel:** `tools/call`-Ausführungsfehler tragen keinen maschinenlesbaren Fehlercode, obwohl die Code-Kommentare das behaupten.
**Evidenz:** `mcp_server/protocol_handler.py:892-899` (Result ist nur `content` + `isError`), Kommentare `:103-105` und `:168-171` („with the string error_code“).
**Auswirkung:** Ein Agent kann auf der Standard-Tool-Oberfläche `VALIDATION_ERROR` nicht von `NOT_FOUND`/`CONFLICT` unterscheiden; er muss die Human-Message string-matchen. Die Tests asserten die code-lose Shape, falsch sind also die Kommentare.
**Empfehlung:** Den String-Code ins Result legen (z. B. `structuredContent: {"error_code": ...}` oder ein `code`-Feld) und die Kommentare angleichen.
**Gegenstelle:** Der Direct-Method-Pfad liefert den numerischen JSON-RPC-Code.
**Reviewer:** api-specialist

### AUD-040 · low · MCP / Description-Konsistenz
**Titel:** Tool-Beschreibungen versprechen JSON-RPC-Codes/HTTP-Status, die bei `tools/call` nie erscheinen.
**Evidenz:** `mcp_server/tools/requirements.py:664` („fails with LLM_NOT_CONFIGURED (JSON-RPC -32003)“), `mcp_server/tools/goals.py:336` („VALIDATION_ERROR (JSON-RPC error, HTTP 400)“).
**Auswirkung:** `LLM_NOT_CONFIGURED` und `VALIDATION_ERROR` fehlen in `_PROTOCOL_ERROR_CODES`, auf `tools/call` erscheinen sie also als `isError` mit HTTP 200. Die Beschreibungen beschreiben den Legacy-Direct-Dispatch-Pfad.
**Empfehlung:** Auf den Consumer-sichtbaren Vertrag umformulieren („returns isError with ...“) oder auf ein Code-Feld referenzieren, sobald es es gibt (AUD-039).
**Gegenstelle:** `mcp_server/protocol_handler.py:280-292` dokumentiert den isError-Split.
**Reviewer:** api-specialist

### AUD-041 · low · MCP / Manifest-Provenance
**Titel:** Manifest-Provenance hinkt der Checkout-Version hinterher; Code-Kommentare behaupten weiter 313 Tools.
**Evidenz:** `docs/agent-templates/tool-manifest.json:2` (`reqogniloom==1.9.0-beta.10`), `VERSION:1` (`1.9.0-beta.11`), `mcp_server/tools/base.py:220-221`, `mcp_server/tool_registry.py:1314`.
**Auswirkung:** Das Drift-Gate prüft nur `generated_from != "unknown"`, das Manifest kann also still eine ältere Release nennen; die zwei Kommentare zitieren einen Count (313), der 53 Tools hinter dem referenzierten Manifest (366) liegt — genau die stale-figure-Klasse, die die Doku anderswo schon behoben hat.
**Empfehlung:** `generated_from` im Drift-Test an die Checkout-`VERSION` pinnen und die hartcodierten Counts aus den Kommentaren löschen.
**Gegenstelle:** `backend/mcp_server/tests/test_tool_manifest_drift.py` und die aktuelle Manifest-Zahl.
**Reviewer:** api-specialist

### AUD-042 · low · MCP / Input-Schema
**Titel:** `needs.update` bewirbt `status` als Input, obwohl er verworfen wird.
**Evidenz:** `mcp_server/tools/needs.py:153` (Schema-Property), `:368-369` (immer in `ignored_read_only_fields` gehängt).
**Auswirkung:** Das Schema lädt zu einem Call ein, der nie Wirkung haben kann (die Beschreibung sagt es, das Feld rendert aber als ausfüllbar); `requirement.update` bewirbt es bewusst nicht.
**Empfehlung:** Aus dem Input-Schema entfernen (oder `readOnly: true` modellieren) und die Toleranz des Handlers für Altclients behalten.
**Gegenstelle:** `requirement.update`-Schema.
**Reviewer:** api-specialist

### AUD-043 · low · MCP / Tool-Oberfläche
**Titel:** Sechs Entity-Gruppen veröffentlichen sowohl `{prefix}.delete` als auch `{prefix}.outdate` für dasselbe Soft-Delete.
**Evidenz:** `mcp_server/tool_registry.py:596-608` (`adr.delete` + `adr.outdate`; ebenso change_request, glossary, goal, issue, risk).
**Auswirkung:** Zwei beworbene Tools für eine Operation blähen die Oberfläche auf und zwingen einen Agenten zur Wahl; `delete` kann `change_reason` (den kanonischen Audit-Key) nicht tragen, die „falsche“ Wahl verliert also Audit-Detail.
**Empfehlung:** Nur `outdate` behalten und `delete` als Metadaten-Alias verstecken (der Mechanismus `hidden_tool_aliases` existiert bereits).
**Gegenstelle:** `requirement`, `document`, `diagram`, `work_item` und `icd` veröffentlichen nur `outdate`.
**Reviewer:** api-specialist

### AUD-044 · medium · MCP / Layering, Adapter-Kopplung
**Titel:** MCP-Tool importiert einen privaten Helper aus dem REST-Adapter; das Settings-Feld-Mapping existiert an drei Stellen.
**Evidenz:** `mcp_server/tools/memory.py:853` `from memory.memory_rest import _with_env_fallback` (und `:824` für `EXPORT_MAX_ROWS`); kanonische Implementierung `memory/memory_rest.py:463-...`; Hand-Transkription der Feldliste in `memory/schema_serializers.py:449-508`; echter Serializer `application/memory_settings_service.py:134-155`.
**Auswirkung:** Adapter→Adapter-Kopplung (MCP hängt von REST), auf einem privaten Namen, versteckt hinter einem funktionslokalen Import, weil ein Top-Level-Import zirkulär wäre. Das Env-Fallback-Mapping enthält zusätzlich rohe `int(os.environ.get(...))`-Konvertierungen (`:474`, `:483`), die bei kaputter Env-Variable zur Request-Zeit `ValueError` werfen. Ein neues Settings-Feld erfordert Änderungen in drei Modulen plus der OpenAPI-Transkription.
**Empfehlung:** Das Env-Fallback-Overlay in `MemorySettingsService` (oder einen `memory/consolidation_config.py`-artigen Helper) verschieben und beide Adapter darauf zugreifen lassen; Env-Werte defensiv parsen.
**Gegenstelle:** `application/memory_entry_service.py` ist laut ADR-01 die einzige Fassade für Memory-Reads/-Writes; Settings sollten derselben Regel folgen.
**Reviewer:** code-reviewer

---

## Kategorie: Frontend-API

### AUD-045 · high · Frontend-API / Pagination-Konsistenz
**Titel:** `tracelinksApi.listForArtifact` liefert nur die erste Seite, aber jeder Aufrufer behandelt `results` als vollständige Linkmenge.
**Evidenz:** `frontend/src/api/tracelinks.ts:141-146` (kein `page_size`, kein Page-Walk); Konsumenten: `frontend/src/queries/requirements.ts:81-83`, `frontend/src/components/shared/TraceLinkPanel.tsx:46-47`, `frontend/src/components/ImpactView/ImpactView.tsx:196-197`, `frontend/src/components/AdrEditors/AdrSupersedePanel.tsx:127`.
**Auswirkung:** `/tracelinks/` ist paginiert mit `PAGE_SIZE=25` (`backend/reqogniloom/settings.py:1259`); `TraceLinkPagination` hebt nur `max_page_size` auf 500 (`backend/rest_api/serializers_common.py:1042-1061`). Ein Artefakt mit mehr als 25 Links rendert still ein unvollständiges Trace-Panel, einen unvollständigen Upstream/Downstream-Split im Requirement-Detail, eine unvollständige Impact-Expansion und einen möglicherweise verpassten ADR-Nachfolger. Es gibt keinen Pager, keine Count-Anzeige und keine Warnung.
**Empfehlung:** Seiten durchlaufen (`getAllPages` mit `page_size=TRACELINK_PAGE_SIZE`) oder `count/next` zurückgeben und im Panel anzeigen; mindestens die maximale Seitengröße anfragen und die Truncation dokumentieren.
**Gegenstelle:** `tracelinksApi.listAll` (`tracelinks.ts:92-97`) und `listAllProgressively` (`tracelinks.ts:125-139`) laufen für denselben Endpoint explizit alle Seiten bei `page_size=500` ab; `listForArtifact` ist der einzige Reader, der Pagination ignoriert.
**Reviewer:** frontend-reviewer

### AUD-046 · medium · Frontend-API / Einheitlicher Wrapper, Error Handling
**Titel:** Neun Module umgehen `apiClient` mit rohem `fetch` und re-implementieren Header und je einen anderen Fehlervertrag.
**Evidenz:** `frontend/src/api/export.ts:40,77` · `frontend/src/api/import.ts:175,238` · `frontend/src/api/dataTransfer.ts:101,136,173` · `frontend/src/api/workspaces.ts:98` · `frontend/src/api/memory.ts:345` · `frontend/src/api/mfa.ts:117` · `frontend/src/api/requirementBundle.ts:109` · `frontend/src/context/AuthContext.tsx:279`.
**Auswirkung:** Keiner dieser Calls erhält den 30/180-s-Timeout (#450), den Single-Flight-401-Refresh-and-Retry (#135), den 429-Backoff (#2169) oder den typisierten `ApiRequestError`. Die Fehler-Shapes divergieren: plain `Error` (`export.ts:53`, `import.ts:200`, `dataTransfer.ts:108,144`, `workspaces.ts:102`, `requirementBundle.ts:122`), roher geparster Body (`memory.ts:356`), `MfaLoginError` (`mfa.ts:137`), `LoginRequestError` (`AuthContext.tsx:301`). Aufrufer können nicht einheitlich auf Status/Code branchen, und ein hängender Export hat gar keinen Timeout. `dataTransfer.ts:110,146` castet zusätzlich unvalidiertes JSON mit `as unknown as`.
**Empfehlung:** Einen geteilten Raw-Request-Helper aus `client.ts` exportieren (Base-URL, Accept-Language, CSRF, Timeout, `ApiRequestError`-Konstruktion, optional Refresh) und für Blob-/Stream-/Upload-/Login-Calls nutzen; nur den dokumentierten Login-401-Sonderfall behalten.
**Gegenstelle:** `client.ts:1-21` erklärt sich selbst zum einzigen REST-Einstiegspunkt („All REST calls go through this module“).
**Reviewer:** frontend-reviewer

### AUD-047 · medium · Frontend-API / Error Handling
**Titel:** Fehlermeldungs-Extraktion ist fragmentiert über fünf überlappende Helper plus ~20 Ad-hoc-Casts.
**Evidenz:** zentral: `frontend/src/api/client.ts:675` (`extractApiErrorMessage`), `:704` (`extractErrorMessage`), `frontend/src/utils/userErrorMessage.ts:127` (`toUserErrorMessage`); gleichnamiger divergenter Helper: `frontend/src/components/IcdView/icd-view-shared.ts:31` (`extractErrorMessage(err, fallback)`); doppeltes Prädikat: `frontend/src/api/errors.ts:153-155` vs. `frontend/src/queries/query-error.ts:24-27`; Ad-hoc-Casts: `ImpactView.tsx:200,379`, `TraceabilityView.tsx:483`, `ReqTraceLinkPanel.tsx:148,171,190`, `UserProfileSettings.tsx:51,66`, `BaselinesView.tsx:60`, `MetricsDashboard.tsx:468`, `MermaidEditor.tsx:264`, `DiagramCreateForm.tsx:93`, `SimilarIcdsPanel.tsx:35-36`, `LinkTypeEditorPage.tsx:112-113`.
**Auswirkung:** Ad-hoc-Varianten umgehen den Transport-String-Filter (ein rohes „Failed to fetch“ kann in ein Alert gelangen), umgehen i18n-Fallbacks und enden häufig in `String(err)` → `[object Object]` für den Raw-Body-Throw aus `memory.ts`. Die zwei `isNotFoundError`-Implementierungen widersprechen sich für Nicht-`Error`-Envelopes, 404-Handling hängt also vom Importpfad ab (`MermaidEditor.tsx:28` vs. `useAdrData.ts:14`). `Documents.tsx:239` rendert `detailQuery.error.message` auf einem Error, der nie zu `Error` normalisiert wurde. Der verwaiste `frontend/src/api/versioning.test.ts:100-107` kodifiziert `[object Object]` sogar als akzeptabel.
**Empfehlung:** Einen Helper als autoritativ machen (`toUserErrorMessage` für UI), die anderen entfernen oder re-exportieren, `isNotFoundError` in einem Modul vereinigen und die Ad-hoc-Casts migrieren (Lint-Regel gegen `as { error?: { message`-Muster).
**Gegenstelle:** ~40 Komponenten nutzen den zentralen Helper bereits korrekt (z. B. `Documents.tsx:160`, `RequirementEditors.tsx:368`).
**Reviewer:** frontend-reviewer

### AUD-048 · medium · Frontend-API / Typen vs. Backend-Verträge
**Titel:** `TestCase` ist doppelt deklariert, mit divergierenden Feldern für einen Backend-Serializer.
**Evidenz:** `frontend/src/types/testing.ts:15-41` vs. `frontend/src/api/testcases.ts:83-119`.
**Auswirkung:** `types/testing.ts` lässt `steps`/`test_type` weg; `api/testcases.ts` lässt `suspect` und die `SystemFieldValues` (`owner`/`reporter`/`priority`) weg. Konsumenten splitten nach Importpfad: `TestCaseArtifactForm.tsx:58` importiert aus `@/types`, `useTestCaseData.ts:2` und `queries/testcases.ts:9` aus `@/api/testcases` — der eine sieht `steps` nicht, der andere `suspect` nicht.
**Empfehlung:** Ein kanonisches `TestCase` in `types/`, aus dem API-Modul re-exportiert; in `api/testcases.ts` nur echte abweichende Payload-Typen behalten.
**Gegenstelle:** `Requirement`, `Document`, `Risk`, `ArchitectureElement` haben je genau ein Interface in `types/`.
**Reviewer:** frontend-reviewer

### AUD-049 · medium · Frontend-API / Verschluckte Fehler
**Titel:** `useAllowedTransitions` kollabiert jeden Fehler zu „keine Transitions“.
**Evidenz:** `frontend/src/hooks/use-allowed-transitions.ts:25-27`.
**Auswirkung:** Ein 403/404/500 rendert eine Workflow-Leiste mit null Aktionen und ohne Fehler, ununterscheidbar von einem wirklich terminalen Artefakt; der Nutzer kann nicht wissen, ob das Item fertig oder der Read fehlgeschlagen ist.
**Empfehlung:** `{transitions, error, isLoading}` zurückgeben (oder rethrow) und den Fehlerzustand im Aufrufer rendern; mindestens ein Failure-Flag.
**Gegenstelle:** `useNotificationFeed.ts:176-185` exponiert einen expliziten `error`-Status; `useBundleCompressionStatus.ts:65-73` zeigt Poll-Fehler an.
**Reviewer:** frontend-reviewer

### AUD-050 · low · Frontend-API / Doppelte Wrapper, tote Oberfläche
**Titel:** Dieselbe Backend-Ressource ist doppelt gewrappt, mit divergierenden Pfaden oder Response-Typen.
**Evidenz:** Tiers: `frontend/src/api/tiers.ts:123` (`/workspaces/${id}/tiers/`, `TierEntry.name: TierName`) vs. `frontend/src/api/allocation-view.ts:192` + `:150-162` (`WorkspaceTier.name: Record<string,string>`); Trace-Links: `tracelinks.ts:142` (`/tracelinks/`) vs. `allocation-view.ts:201,206` (`/trace-links/…`); Artifact-References: `artifactRefs.ts:51` (4 Titel-Fetcher) vs. `artifact-reference-resolve.ts:59` (7 Detail-Fetcher), beide rufen `traceabilityApi.resolve`.
**Auswirkung:** Die zwei Tier-Spiegel widersprechen sich bereits beim `name`-Typ; dasselbe TraceLink-ViewSet wird unter Legacy- und Kebab-Pfad adressiert; die zwei Reference-Resolver liefern für dieselbe Referenz einmal einen Titel, einmal eine Short-ID.
**Empfehlung:** Ein Modul pro Ressource (`tiers.ts`, `tracelinks.ts`), überall importiert; die zwei Reference-Resolver konsolidieren oder den Split dokumentieren.
**Gegenstelle:** `backend/rest_api/urls.py:333-339` nennt `/trace-links/` die Konvention und `/tracelinks/` den Legacy-Alias.
**Reviewer:** frontend-reviewer

### AUD-051 · low · Frontend-API / Hardcodierte URLs, URL-Konstruktion
**Titel:** Das API-Präfix ist eine private Konstante, in 12 rohen URLs dupliziert, und Query-Strings werden auf vier Arten gebaut.
**Evidenz:** `frontend/src/api/client.ts:145` (`const BASE_URL = "/api/v1"`, nicht exportiert); rohe Literale: `export.ts:41,77`, `import.ts:175,238`, `dataTransfer.ts:101,136,173`, `memory.ts:345`, `requirementBundle.ts:109`, `mfa.ts:117`, `workspaces.ts:98`, `AuthContext.tsx:279`; Query-Builder: `client.ts:720`, `memory.ts:316`, `requirementBundle.ts:83`, `attributeCatalog.ts:108`; inline `?page_size=100`: `users.ts:45`, `link-types.ts:97,129`.
**Auswirkung:** Eine Präfix-Änderung (Proxy-Pfad, Version) muss an einem Dutzend Stellen nachgezogen werden; Encoding und Param-Namen driften zwischen den Buildern (Arrays komma-joined in `tracelinks.ts:163` vs. wiederholte Keys in `search.ts:150-153`).
**Empfehlung:** `BASE_URL` exportieren oder einen `buildUrl(path, params)`-Helper überall nutzen; einen Query-Serializer.
**Gegenstelle:** `config/app-name.ts` zeigt das intendierte Muster für einen konfigurierbaren Wert (`import.meta.env`).
**Reviewer:** frontend-reviewer

### AUD-052 · low · Frontend-API / Namenskonventionen
**Titel:** Einige API-Module übersetzen Wire-snake_case zu camelCase, die meisten reichen snake_case durch.
**Evidenz:** camelCase-Mapper: `frontend/src/api/comments.ts:12-34,41-53`, `frontend/src/api/notifications.ts:14-35,45-54`, `frontend/src/api/artifact-summary.ts:34-86`; Pass-Through: `frontend/src/types/requirement.ts:87-127`, `frontend/src/types/traceability.ts:26`.
**Auswirkung:** Ein Leser muss pro Modul wissen, ob ein Feld `artifact_id` oder `artifactId` heißt; beides erscheint in einem Feature (ein `Comment.artifactId` neben einem `TraceLink.source_id`), was Mapping-Fehler einlädt.
**Empfehlung:** Eine Konvention wählen (der dominante snake_case-Pass-Through) und Ausnahmen dokumentieren, oder konsistent an der API-Grenze mappen.
**Gegenstelle:** `types/*` und die große Mehrheit der API-Wrapper behalten die Wire-Namen.
**Reviewer:** frontend-reviewer

### AUD-053 · low · Frontend-API / Doppelte API-Oberflächen
**Titel:** Zwei user-scoped Preference-Stores koexistieren für überlappende Einstellungen.
**Evidenz:** `frontend/src/api/preferences.ts:8-9,81,112` (`/users/me/preferences/`-JSON-Blob für Feature-Sichtbarkeit) + `frontend/src/hooks/useWorkspacePreferences.ts` vs. `frontend/src/api/preference-values.ts:8-12,91-120` (generischer Drei-Ebenen-Store) + `frontend/src/queries/preferences.ts`.
**Auswirkung:** Zwei Schreibpfade für User-Settings mit unterschiedlicher Semantik (workspace-scoped Blob vs. user/workspace/global-Auflösung), zwei Caching-Strategien (manueller State vs. TanStack Query) und zwei Fehlerstile (`preferences.ts:83-88` inspiziert den Legacy-Envelope; der generische Pfad nutzt typisierte Fehler).
**Empfehlung:** Falls der generische Store der Nachfolger ist, die Visibility-Keys dorthin migrieren und `/users/me/preferences/` zurückziehen; sonst dokumentieren, welche Oberfläche welche Einstellung besitzt.
**Gegenstelle:** `display-preferences.ts`, `notification-preferences.ts` und `tree-display-config.ts` nutzen bereits dedizierte typisierte Routen.
**Reviewer:** frontend-reviewer

---

## Kategorie: Security

### AUD-054 · medium · Security / Auth-Policy (MFA-Abdeckung privilegierter Konten)
**Titel:** MFA deckt nur `is_staff`/`is_superuser` ab — Tenant-Admins und Workspace-Admins können sich ohne zweiten Faktor anmelden und Admin-API-Keys erzeugen.
**Evidenz:** `reqogniloom/settings.py:1138-1140` (`MFA_STAFF_ENFORCEMENT` default `optional`); `auth_tenancy/services/mfa.py:378-395` (`mfa_required()`: im Modus `required` nur `bool(user.is_staff or user.is_superuser) or confirmed`; im Default `optional` nur bereits bestätigte Geräte); `:451-481` (`step_up_required()` ist unter `off`/`optional` immer `False`); `:483-488` (`_require_staff()` verweigert Nicht-Staff-Konten sogar die Enrollment); `rest_api/user_management_views.py:139,186` (Tenant-Admin-Oberfläche hängt nur an `is_tenant_admin`, nicht an MFA).
**Auswirkung:** Ein gestohlenes Passwort eines Tenant-Admins (tenant-weite User-Verwaltung, Rollenvergabe, API-Key-Erzeugung) oder Workspace-Admins genügt für vollständige Übernahme. Das ist genau die Angreiferklasse, gegen die `/admin/` mit TOTP geschützt ist. Ein Angreifer kann zudem ohne Step-up einen ADMIN-Tier-API-Key erzeugen, der den Faktor überlebt.
**Empfehlung:** Privilegierte Rollen (`TenantRole.admin`, Workspace-Rolle `admin`/`approver`) in `mfa_required()`/`step_up_required()` aufnehmen oder `MFA_STAFF_ENFORCEMENT=required` für Governance-Konten erzwingen; Enrollment für Nicht-Staff-Admins öffnen, sonst ist die Policy für sie nicht erfüllbar.
**Gegenstelle:** `/admin/`-Login verlangt TOTP + Lockout (`auth_tenancy/admin_login.py:159-235`), die mächtigere REST-Governance-Fläche per Default nicht.
**Reviewer:** security-auditor

### AUD-055 · medium · Security / Auth-Policy, Credential-Hygiene
**Titel:** Die MCP-Session-ID ist ein Bearer-Credential, wird aber in einer URL ausgeliefert und auf POST ohne Besitznachweis des gebundenen Keys akzeptiert.
**Evidenz:** `mcp_server/views.py:1248` (SSE-`endpoint`-Event bewirbt `/mcp/messages/?session_id={session_id}`); `:532-536` (`POST /mcp/` ersetzt die fehlende `X-API-Key`/`Authorization`-Angabe durch den serverseitig gebundenen Key, nur anhand der `Mcp-Session-Id`); `:939-991` (`/mcp/messages/` autorisiert ausschließlich per Session-ID); `:759-767` (`DELETE /mcp/` verlangt dagegen den gebundenen API-Key per `hmac.compare_digest`); `sse_pubsub.py:17` (8 h TTL, das Binding ist der einzige Faktor).
**Auswirkung:** Die Session-ID ist ein 8 h gültiges Tool-Ausführungs-Credential mit den Rechten des gebundenen Keys. Query-Strings landen in Proxy-/Access-Logs, Browser-History und `Referer`; wer sie dort liest (Log-Zugriff, Log-Shipper, Proxy-Betreiber), kann Tools im Namen des Opfers aufrufen. Genau dieses Leak-Muster wird für API-Keys an anderer Stelle ausdrücklich vermieden.
**Empfehlung:** Auf Message-POSTs wie bei DELETE den gebundenen Key (oder ein separates, kurzlebiges Message-Token) verlangen; das `endpoint`-Event auf den Header-Transport umstellen und die Query-Form nicht mehr selbst bewerben.
**Gegenstelle:** `mcp_server/views.py:307-315` und REQ-018 verbieten API-Keys in Query-Strings; DELETE behandelt die Session-ID bereits als unzureichend.
**Reviewer:** security-auditor

### AUD-056 · low · Security / Passwort-Policy
**Titel:** Kein Abgleich gegen bekannte/geleakte Passwörter in der Passwort-Policy.
**Evidenz:** `reqogniloom/settings.py:709-714` (nur `UserAttributeSimilarity`, `MinimumLength`, `CommonPassword`, `NumericPassword`).
**Auswirkung:** Nutzer können ein bei Breaches bekanntes Passwort setzen; es ist weder in der lokalen Common-List noch für die anderen Validatoren auffällig. Credential-Stuffing gegen Login (trotz Throttling/Lockout) wird wirksamer.
**Empfehlung:** Breached-Password-Validator (z. B. HaveIBeenPwned-k-Anonymität oder lokale Breach-Liste) in `AUTH_PASSWORD_VALIDATORS` ergänzen; gilt für Login-Erzeugung, `change_password` und Admin-User-Anlage gleichermaßen.
**Gegenstelle:** Der Rest der Auth-Kette ist überdurchschnittlich gehärtet (Throttle, Lockout, TOTP-Replay-Schutz, Session-Family-Revocation) — nur dieser Punkt fehlt.
**Reviewer:** security-auditor

### AUD-057 · low · Security / Insecure Defaults (CORS/CSRF)
**Titel:** Produktions-Defaults für CORS und CSRF-Trusted-Origins bleiben localhost-Dev-Origins.
**Evidenz:** `reqogniloom/settings.py:371-375` (`CORS_ALLOWED_ORIGINS` default `http://localhost:3000,http://localhost:5173`), `:412-422` (`CSRF_TRUSTED_ORIGINS` default localhost/127.0.0.1), `:567-569` (`SECURITY_STRICT_PRODUCTION_CHECKS` default `False`, d. h. W011 bleibt Warnung).
**Auswirkung:** Eine Produktion ohne gesetzte Env akzeptiert `Origin: http://localhost:5173` als CSRF-vertrauenswürdig und als credentialed CORS-Origin. Ein lokaler Prozess/eine lokale Web-App auf Port 5173/3000 kann im Browser des Opfers credentialed Requests im Namen des eingeloggten Nutzers auslösen und Antworten lesen. Kein Remote-Angriff (Origin nicht spoofbar), daher low.
**Empfehlung:** In `DJANGO_ENV=production` leere Defaults erzwingen (explizites Setzen nötig) und W011 im Produktionskontext als Error behandeln.
**Gegenstelle:** `ALLOWED_HOSTS` und `SECURE_PROXY_SSL_HEADER` sind bereits env-kontextabhängig gehärtet; CORS/CSRF nicht.
**Reviewer:** security-auditor

### AUD-058 · low · Security / Credential-Exposure
**Titel:** Die Login-Response enthält standardmäßig das JWT im Body (`AUTH_LOGIN_INCLUDE_BODY_TOKEN=True`).
**Evidenz:** `reqogniloom/settings.py:1496-1498`; Ausgabe in `rest_api/auth_views.py:355-375`.
**Auswirkung:** Jeder JS-Client, der das Feld persistiert, reißt das mit REQ-052 geschlossene XSS-Token-Diebstahl-Loch wieder auf. Es ist als deprecated dokumentiert, aber per Default an.
**Empfehlung:** Default auf `False` umstellen (Cookie ist der unterstützte Pfad), nachdem e2e-Helper auf Cookie-Login migriert sind.
**Gegenstelle:** httpOnly-Cookie-Pfad (`auth_views.py:98-134`) und die dokumentierte REQ-052-Rationale.
**Reviewer:** security-auditor

### AUD-059 · low · Security / Secrets, Fail-fast
**Titel:** `FIELD_ENCRYPTION_KEY` wird nur auf Existenz geprüft, nicht auf Format/Stärke.
**Evidenz:** `reqogniloom/settings.py:353-362` (nur `config("FIELD_ENCRYPTION_KEY")`); `.env.example:285` (`FIELD_ENCRYPTION_KEY=CHANGE-ME-generate-with-python-cryptography-fernet`).
**Auswirkung:** Eine aus der Vorlage kopierte, ungültige Fernet-Key-Zeichenkette startet alle Prozesse erfolgreich; der Fehler tritt erst beim ersten Ver-/Entschlüsseln auf (LLM-Key speichern, MFA-Secret, MCP-Session-Binding) und ist dann schwer zuzuordnen. Kein Datenverlust (fail-closed), aber ein Deployment, das scheinbar gesund startet und später bricht.
**Empfehlung:** Beim Import `Fernet(FIELD_ENCRYPTION_KEY)` validieren (Format + Länge) analog zur Weak-Secret-Gate-Logik; `CHANGE-ME`-Marker ablehnen.
**Gegenstelle:** `SECRET_KEY`/`AUTH_JWT_SECRET` (`settings.py:275-278,1434-1439`) und `API_KEY_PEPPER` (E001/E002, `:1441-1465`) haben genau diese Gates.
**Reviewer:** security-auditor

### AUD-060 · low · Security / Injection (CSV/Formula)
**Titel:** Der Memory-CSV-Export neutralisiert Spreadsheet-Formeln nicht.
**Evidenz:** `memory/memory_rest.py:2292-2311` (`csv.writer` schreibt `content`/`owner_label` roh).
**Auswirkung:** Ein Memory-Eintrag, der mit `=`, `+`, `-`, `@`, TAB oder CR beginnt (Memory-Content stammt aus User-/LLM-Extraktion via `memory.write`/`remember_interaction`), wird beim Öffnen des DSGVO-Exports in Excel/LibreOffice als Formel ausgeführt (CWE-1236), z. B. `=HYPERLINK(...)` oder DDE-Payloads. Angreifer: Editor+ einer Workspace-Memory; Opfer: System-Admin, der exportiert.
**Empfehlung:** `application.csv_safety.neutralize_csv_formula` auf jede Zelle anwenden.
**Gegenstelle:** `application/export_service.py:248-272`, `application/generic_export_service.py:176` und `application/requirement_bundle_formatters` neutralisieren bereits über `application/csv_safety.py`; der VCRM-Export (`traceability/vcrm_report_generator.py:205-221`) ist unkritisch, weil seine Zellen nur UUIDs/Enums sind.
**Reviewer:** security-auditor

---

## Cross-Cutting-Muster

### A. Fehlende gemeinsame Primitive → Duplikate mit Drift
Mehrere Teams/Module lösen dieselbe Aufgabe neu, und die Kopien driften bereits auseinander: Auth-Context (AUD-014), UUID-Parsing mit zwei Fehlerverträgen (AUD-015), Page-Parsing (AUD-016), Tenant-Arming mit zwei Teardown-Semantiken (AUD-017), Admin-Gates (AUD-013), Transient-Error-Klassifikation (AUD-020), Frontend-Fehlerextraktion (AUD-047), URL-/Query-Builder (AUD-051), doppelte Ressourcen-Wrapper (AUD-050), doppelte Preference-Stores (AUD-053), doppelte `TestCase`-Typen (AUD-048). Das Muster ist strukturell: Es fehlt die Shared-Primitive-Schicht, nicht der Wille.

### B. Error-Contract-Fragmentierung
Der kanonische Envelope existiert, wird aber nicht überall benutzt: flache `{"detail"}`-Bodies (AUD-026), leeres 200 statt Fehler (AUD-027), MCP-`tools/call` ohne maschinenlesbaren Code (AUD-039) und irreführende Beschreibungen (AUD-040), Substring-basiertes Error-Mapping im Backend (AUD-008), Frontend mit fünf Extraktions-Helpern (AUD-047) und verschluckten Fehlern (AUD-049). Ein Client kann heute nicht transport- und schichtübergreifend auf Fehlercodes branchen.

### C. Read/Write- und Lifecycle-Klassifikation inkonsistent
Dieselbe Fähigkeit ist auf einem Transport anders klassifiziert als auf dem anderen: MCP-Read-Tools als WRITE erzwungen (AUD-034), REST-POST-Reads write-gated (AUD-029), `status=outdated` je Entity unterschiedlich (AUD-030), `include_deleted` vs. `include_outdated` (AUD-035), `needs.update.status` beworben aber verworfen (AUD-042), doppelte `delete`/`outdate`-Tools (AUD-043), divergente Pagination-Defaults (AUD-037). Ursache: keine gemeinsame Lifecycle- und Operation-Achse.

### D. Layer-Bypässe und doppelte Schreibpfade
Die Architektur ist überwiegend sauber, aber es gibt konkrete Leaks: direkte ORM-Deletes im REST-Layer (AUD-001), direkte Workspace-Query im MCP-Registry (AUD-005), direkte Workflow-Models inkl. `unscoped` im REST-Mixin (AUD-006), ungenutzter Serializer-Schreibpfad (AUD-011), MCP-Import eines privaten REST-Helpers (AUD-044), N+1 im Listen-Serializer (AUD-002).

### E. Skalierung und Pagination
Nicht alle Listen sind beschränkt oder korrekt paginiert: In-Memory-Filterung im Backend (AUD-003), unbounded MCP-Listen (AUD-036), still abgeschnittene Frontend-Liste (AUD-045), uneinheitliche Page-Parsing-Defaults (AUD-016, AUD-037).

### F. Stille Fehler und Observability
Fehler werden geschluckt oder unsichtbar: DEBUG-only-Embedding-Logs (AUD-009), Tenant-None→leeres 200 (AUD-027), verschluckte Transitions-Fehler (AUD-049), Substring-Error-Mapping (AUD-008).

### G. Toter Code und veraltete Dokumentation
Tote oder irreführende Oberflächen: `QUERYSET_OPTIMIZATIONS` (AUD-007), ungenutzte Exporte (AUD-018), `EXEMPT_PATH_PREFIXES` (AUD-032), Manifest-Provenance/stale Tool-Counts (AUD-041), veraltete Code-Kommentare zu `tools/call` (AUD-040), `AdminOpsConfig.verbose_name` (AUD-024).

---

## Priorisierter Maßnahmen-Backlog

### P0 — high (4)
| ID | Maßnahme |
|----|----------|
| AUD-001 | Memory-Selbstbedienung über `MemoryEntryService` routen (Backend + Audit-Trail). |
| AUD-013 | Admin-Gates auf einen `auth_tenancy`-Helper mit expliziten Varianten konsolidieren. |
| AUD-034 | `context.related`, `traceability.coverage`, `traceability.vcrm` als read-only registrieren + Test auf `_is_write_tool`. |
| AUD-045 | `listForArtifact` paginieren (Page-Walk oder `count/next` anzeigen). |

### P1 — medium (26)
- **Layer/Schreibpfade:** AUD-002, AUD-005, AUD-006, AUD-044.
- **Transaktionen/Korrektheit:** AUD-003, AUD-004.
- **Shared Primitives:** AUD-014, AUD-015, AUD-016, AUD-017, AUD-019, AUD-020.
- **Error-Contract:** AUD-026, AUD-027, AUD-039 (Umfeld), AUD-047, AUD-049.
- **API-Klassifikation/Lifecycle:** AUD-029, AUD-030, AUD-035, AUD-036.
- **OpenAPI/Contract:** AUD-028.
- **Frontend-Konsistenz:** AUD-046, AUD-048.
- **Security:** AUD-054, AUD-055.
- **Tote Oberfläche:** AUD-018.

### P2 — low (30)
- **Docs/Typing/Tests:** AUD-022, AUD-023, AUD-024, AUD-025.
- **Toter Code/Doku:** AUD-007, AUD-032, AUD-041.
- **Robustheit/Concurrency:** AUD-008, AUD-009, AUD-010, AUD-012.
- **Doppelte Pfade:** AUD-011, AUD-050, AUD-052, AUD-053.
- **Struktur:** AUD-021.
- **OpenAPI/MCP-Schema/Oberfläche:** AUD-031, AUD-033, AUD-037, AUD-038, AUD-040, AUD-042, AUD-043.
- **Frontend-URL-Konsistenz:** AUD-051.
- **Security-Härtung:** AUD-056, AUD-057, AUD-058, AUD-059, AUD-060.

---

## Appendix

### Geprüfte Module/Verzeichnisse (Auszug, pro Reviewer)

- **backend-reviewer:** `persistence/tenancy.py`, `persistence/middleware.py`, `persistence/rls_visibility.py`; ~15 `application/*_service.py` (u. a. test_run, architecture, requirement, trace_link, memory_entry, workspace, search, ai_derivation); `rest_api/views_common.py`, `mixins/workflow_state.py`, `mixins/workflow_transitions.py`, `serializers_common.py`, `serializers_governance.py`, `serializers_io.py`, `serializers_trace_baseline.py`, `views_governance.py`, `views_trace_baseline.py`, `auth_views.py`; `mcp_server/tool_registry.py`, `mcp_server/tools/base.py`; `workflow/state_reader.py`, `workflow/lifecycle_manager.py`; `traceability/trace_link_manager.py`, `query_engine.py`, `vcrm_report_generator.py`; `baseline/services.py`; `context_graph/admin_ops.py`, `projector.py`; `memory/memory_rest.py`; `auth_tenancy/middleware.py`, `services/authorization.py`, `resource_scope.py`.
- **api-specialist:** `reqogniloom/urls.py`, `rest_api/urls.py` (vollständig), `rest_api/error_envelope.py`, `not_found.py`, `query_params.py` (teilw.), `views_common.py` (Bereiche), `auth_tenancy/middleware.py`, `mcp_server/tools/base.py` (Bereiche), `mcp_server/tool_registry.py` (Policy-Tabelle/Gating), `mcp_server/protocol_handler.py` (Error-Mapping), `mcp_server/tests/entity_surface_matrix.py`, `docs/api/REST-CONVENTIONS.md`, `docs/api/MCP-SURFACE.md`; programmatisch: `docs/agent-templates/tool-manifest.json` (366 Tools/50 Prefixe), `openapi_contract_snapshot.json` (650 Operationen), `openapi_operations_manifest.json`, Ratchet-Baselines.
- **frontend-reviewer:** vollständig u. a. `api/client.ts`, `api/errors.ts`, `api/index.ts`, `api/comments.ts`, `api/notifications.ts`, `api/preferences.ts`, `api/preference-values.ts`, `api/export.ts`, `hooks/use-allowed-transitions.ts`, `hooks/useBundleCompressionStatus.ts`, `hooks/useNotificationFeed.ts`, `queries/*`, `types/common.ts`, `types/requirement.ts`, `config/*`; teilweise `tracelinks.ts`, `workspaces.ts`, `import.ts`, `dataTransfer.ts`, `memory.ts`, `mfa.ts`, `testcases.ts`, `tiers.ts`, `allocation-view.ts`, `artifactRefs.ts`, `artifact-reference-resolve.ts` u. a.; Grep-Survey über alle ~113 `frontend/src/api`-Module.
- **security-auditor:** `reqogniloom/settings.py` (komplett), `auth_tenancy/*` (REST/Services/JWT/Scope), `rest_api/auth_views.py`, `auth_enforcer.py`, `mfa_views.py`, `api_key_views.py` (teilw.), `views_io.py`, `user_management_views.py`, `sanitization.py`, `views_common.py`; `mcp_server/views.py`, `sse_pubsub.py`, `workspace_scope.py`, `urls.py`; `application/base.py`, `webhook_dispatcher.py`, `pgvector_ann.py`, `reqif_import_service.py`, `csv_safety.py`, `export_service.py`; `admin_ops/banner_rest.py`, `health_rest.py`; `health.py`, `version.py`; `deploy/docker-compose.yml`, Dockerfiles, `.env.example`, `.gitignore`. Muster-Sweeps via Grep.
- **code-reviewer:** alle acht Hilfs-Apps (`memory`, `context_graph`, `se_metrics`, `resilience`, `admin_ops`, `baseline`, `diagram`, `icd`) file-by-file inventarisiert; AST-Duplikat-Scan über acht Apps plus `application`, `rest_api`, `auth_tenancy`, `persistence`, `mcp_server`; AST-Docstring-/Return-Annotation-Scan; Public-Symbol-Cross-Reference mit manueller Grep-Verifikation.

### Nicht geprüfte Bereiche

- Keine Testausführung, keine dynamische Analyse, kein Runtime-Verhalten, kein Build/Typecheck/Lint.
- Migrationen, `presets`, `llm_adapter`, Teile von `se_metrics`/`diagram`/`icd`, die meisten der 366 MCP-Tool-Group-Module, die vollständige Serializer-/View-Katalog-Prüfung.
- Keine vollständige RLS-Policy-Matrix, keine Celery-/Worker-Tiefenprüfung, keine Honcho/Qdrant-Backends.
- ReqIF-XML-Parser (Drittbibliothek) nicht verifizierbar; offener Verifikationspunkt zu XXE/Entity-Expansion.
- Kein Feld-für-Feld-Abgleich aller handgeschriebenen Frontend-Typen gegen alle DRF-Serializer/OpenAPI-Schemas.
- WCAG-Tiefe (→ `accessibility-specialist`) und allgemeine Code-Qualität außerhalb der acht Hilfs-Apps nur stichprobenartig.

### Reviewer-Rollen

| Rolle | Auftrag | Ergebnis |
|-------|---------|----------|
| `backend-reviewer` | Backend-Layering, ADR-01/03, Transaktionen, N+1, Silent Failures, Typing | 12 Findings (1H/5M/6L) |
| `api-specialist` | REST + MCP: Konventionen, Statuscodes, Envelope, Pagination, OpenAPI, Schemas, Parität, Manifest | 17 Findings (1H/6M/10L) |
| `frontend-reviewer` | Frontend-API-Layer: Wrapper, Fehlerbehandlung, Typen, URLs, Konventionen | 9 Findings (1H/4M/4L) |
| `security-auditor` | Security-Grundmuster: Validierung, Authz, Secrets, Defaults, unsichere Patterns | 7 Findings (0H/2M/5L) |
| `code-reviewer` | Querschnitt der Hilfs-Apps: Duplikation, toter Code, Naming, Struktur, Tests | 15 Findings (1H/9M/5L) |

**Konsolidierung:** 60 Roh-Findings aus fünf Reviews → 60 konsolidierte Findings nach Zusammenführung von Envelope-Duplikaten (AUD-026) und Aufteilung des Baseline-Befunds in Envelope (AUD-026) und Tenant-Fallback (AUD-027). **Verteilung:** 0 critical, 4 high, 26 medium, 30 low.
