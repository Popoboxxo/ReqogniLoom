# Systemaudit — Domäne „REST-API + MCP-Vertrag" (final, 15 Befunde)

**Repo:** `/home/hermes/repos/ReqogniLoom`
**HEAD:** `2bc390e98d8ae79c5c77c6ab33e1ce51106ac4ab`
**Datum:** 2026-12-20 · **Instanz:** `http://localhost:8001`, Version `1.9.0-beta.15`
**Methode:** Read-only. Live-Proben nur lesend (Login `admin/admin`, GETs, Manifest-Regeneration nach `/tmp` im Container). Keine Mutation geteilter Daten, kein Git-Schreiben außer diesem Bericht.

> **Einschränkung:** Für `POST /mcp/` stand kein `reqlo_*`-API-Key zur Verfügung (Anlage wäre eine Mutation). MCP-Befunde sind **statisch** aus `backend/mcp_server/**` + `docs/agent-templates/tool-manifest.json` verifiziert; der Transport selbst wurde nur bis zur 401-Form geprüft. REST-Befunde mit `verified: ja` wurden live bestätigt.

**Umfang:** 471 OpenAPI-Pfade / 660 Operationen / 568 Schemas; 375 MCP-Tools / 51 Präfixe; `backend/rest_api/**`, `backend/mcp_server/**`, `docs/api/REST-CONVENTIONS.md`, `docs/api/MCP-SURFACE.md`.

---

## Kurzfazit

Kernvertrag gut gehärtet (einheitlicher Error-Envelope mit `request_id`, validierte Paginierung, maschinell gegateter `If-Match`/ETag-Vertrag, fail-closed Write-Klassifikation, Manifest-Drift-Gate). Die 15 verbleibenden Befunde konzentrieren sich auf **(a)** den MCP-Fehlervertrag (Codes gehen verloren bzw. fehlen in der Registry), **(b)** REST↔MCP-Semantikdrift bei IDs und Filtern sowie **(c)** Discoverability bereits implementierter Fähigkeiten im OpenAPI.

---

## Befunde

### [HIGH] 1 — `tools/call` verwirft den maschinellen `error_code` bei Tool-Ausführungsfehlern

**Datei:** `backend/mcp_server/protocol_handler.py:927-942`
**Beleg:** Der isError-Zweig baut nur `{"content":[{"type":"text","text":f"Error: {error_text}"}],"isError":true}`. `result.error_code` dient nur der Textwahl, `result.details` wird verworfen.
**Impact:** Clients können `CONFLICT`, `NOT_FOUND`, `INVALID_STATE`, `CHANGE_SET_FROZEN` nicht unterscheiden, obwohl Tool-Beschreibungen genau diese Codes zusagen. REST liefert `error.code`; die Transporte sind nicht automatisierbar äquivalent. `docs/api/MCP-SURFACE.md:655-663` dokumentiert nur die zwei JSON-RPC-Shapes, nicht das isError-Shape.
**Fix:** `structuredContent: {"error_code":…, "details":…}` additiv im isError-Result; drittes Fehlershape in `MCP-SURFACE.md` §6 dokumentieren.
**verified:** ja (Code; Live-Call ohne Key nicht möglich)

---

### [HIGH] 2 — Sieben emittierte MCP-Codes fehlen in `ERROR_CODES`/`ERROR_CODE_MAP` → `-32603`

**Datei:** `backend/mcp_server/protocol_handler.py:90-386` (Registry), `:519-523` (Fallback)
**Beleg:** Fehlend: `RELEASE_NOT_ALLOWED` (`tools/requirements.py:1284`, `tools/architecture.py:865`), `RELEASE_TOO_LARGE` (`:1286` / `:867`), `CAPTURE_DISABLED` (`tools/suggestion.py:338`), `PRODUCER_CONTEXT_REQUIRED` (`:246,350,425`), `WORKSPACE_FORBIDDEN` (`:336`), `TEXT_TOO_LONG` (`:340`), `BACKUP_STORAGE_ERROR` (`tools/backup.py:318`).
**Impact:** Auf dem Direkt-Dispatch (`{"method":"requirement.release"}`) wird ein Aufruferfehler als **Internal Error** gemeldet — die #1082-Klasse. Auf `tools/call` erscheint ggf. der nackte Code. REST antwortet für dieselben Fälle 403/409.
**Fix:** alle sieben in `ERROR_CODES` + `ERROR_CODE_MAP` registrieren (ab `-32031`); Gate-Test „jeder `ToolResult.error("…")`-String ist registriert".
**verified:** ja (statischer Registry-Diff)

---

### [HIGH] 3 — `requirement.query` bewirbt `status='outdated'`, Service lehnt ab; MCP maskiert als `INTERNAL_ERROR`

**Dateien:** `backend/mcp_server/tools/requirements.py:463` (Schema), `:900-929` (Handler); `backend/application/requirement_service.py:1766-1774`; `backend/mcp_server/tools/base.py:621` (`map_tool_exception`, ohne `FilterError`-Zweig); `backend/application/filter_ast.py:102` (`FilterError(Exception)`)
**Beleg (REST live):** `GET /api/v1/requirements/?workspace_id=<ws>&status=outdated` → `400 {"code":"FILTER_UNKNOWN_VALUE","message":"… Use lifecycle_status=outdated instead …"}`. MCP: `_handle_query` fängt nur `PermissionDeniedError`; `FilterError` → `map_tool_exception` → `None` → `INTERNAL_ERROR`.
**Impact:** Schema dokumentiert eine nie funktionierende Eingabe; Aufruferfehler wird als Serverfehler klassifiziert; REST und MCP widersprechen sich.
**Fix:** `FilterError` auf `VALIDATION_ERROR`/`exc.code` mit `details` abbilden; `status`-Beschreibung für `requirement.query` korrigieren.
**verified:** ja (REST live; MCP-Pfad statisch)

---

### [HIGH] 4 — `traceability.create_link` liefert andere IDs als REST (`source_id` ≠ Artifact-UUID)

**Datei:** `backend/mcp_server/tools/cross_cutting.py:802-819`; Vertrag `docs/api/REST-CONVENTIONS.md:391-401`
**Beleg:** Response setzt `"source_id": str(source_id)` (Eingabe, Entity- **oder** Artifact-ID) und separat `source_artifact_id` (persistiert). REST garantiert: *„The response's `source_id`/`target_id` are always the Artifact UUIDs, whatever you sent."* (`REST-CONVENTIONS.md:391`; Serializer `serializers_trace_baseline.py:94-99`).
**Impact:** Derselbe Feldname bedeutet je Transport eine andere ID-Domäne — genau die Klasse Fehler, die #1270 als „100 % Orphans statt 0,7 %" dokumentiert.
**Fix:** `source_id`/`target_id` im MCP wie REST auf persistierte Artifact-IDs setzen; Eingabe-IDs nur additiv (`source_entity_id`).
**verified:** ja (Code + Doku)

---

### [MEDIUM] 5 — `traceability.create_link`: Pflichtfelder fehlen im `inputSchema`

**Datei:** `backend/mcp_server/tools/cross_cutting_schemas.py:217` (`"required": ["link_type"]`); Handler `cross_cutting.py:744-757`
**Impact:** `tools/list`/Manifest versprechen einen schema-konformen Aufruf mit nur `link_type`; der Handler verlangt zusätzlich `source_id`/`source_artifact_id` und `target_id`/`artifact_id` und antwortet sonst `VALIDATION_ERROR`.
**Fix:** `anyOf` für Source und Target im Schema; `link_type` bleibt required.
**verified:** ja

---

### [MEDIUM] 6 — MCP `needs.*`/`test.*` lassen `artifact_id` weg, das REST liefert

**Dateien:** `backend/mcp_server/tools/needs.py:48-65`; `backend/mcp_server/tools/tests.py:195-258` (Docstring behauptet „same vocabulary the REST TestCaseSerializer returns"); REST `backend/rest_api/serializers_entity.py:417,790`
**Impact:** Need-/TestCase-Antworten sind nicht in `traceability.query`/`context.query`/`traceability.create_link` weiterverwendbar (Artifact-IDs erwartet) — obwohl derselbe Fix für Requirements existiert (`tools/requirements.py:100-122`). Zwei von neun Kern-Entities betroffen.
**Fix:** `artifact_id` (plus `global_uuid`-Alias) additiv in beide Dicts; Feldparitätstest REST↔MCP je Entity.
**verified:** ja

---

### [MEDIUM] 7 — Aktives `Idempotency-Key`-Feature fehlt im OpenAPI und in den REST-Conventions

**Dateien:** `backend/rest_api/views_io.py:826-863` (Header), `:1159-1170` (CSV), `:1773` (ReqIF); aktiv per Default `backend/reqogniloom/settings.py:2195` (`IMPORT_CONTRACT_V2=True`)
**Beleg:** Keine Schema-Operation deklariert den Header; `POST /api/v1/workspaces/{id}/import/csv/` deklariert **keinen** `409`, obwohl `_idempotency_conflict_response` (`views_io.py:795-805`) `IDEMPOTENCY_KEY_REUSED`/`IDEMPOTENCY_IN_FLIGHT` liefert. `grep "Idempotency" docs/api/REST-CONVENTIONS.md` → keine Treffer.
**Impact:** Replay-Garantie nicht entdeckbar; Retry nach Timeout dupliziert Imports; die beiden 409-Codes fehlen auch in der Fehlercode-Registry.
**Fix:** Header + `409 ErrorResponse` an beiden Import-Operationen via `@extend_schema`; Abschnitt in `REST-CONVENTIONS.md` (Scope, Fingerprint, TTL, Cache nur bei Erfolg).
**verified:** ja (Schema + Code)

---

### [MEDIUM] 8 — Legacy-Aliase sind im OpenAPI nicht `deprecated`

**Beleg:** 46 Alias-Pfade / **62 Operationen** unter `changerequests`, `testcases`, `tracelinks`, `testruns`, `maingoals` ohne `deprecated: true`; `docs/api/REST-CONVENTIONS.md:585-595` nennt sie „backward-compatible alias … frozen". Gegenbeispiel korrekt: `include_deleted` ist 19× `deprecated: true`.
**Impact:** Generierte SDKs bieten eingefrorene Pfade als gleichwertig an; API-Diff-/Lint-Tooling sieht die Deprecation nicht.
**Fix:** `@extend_schema(deprecated=True)` für Alias-Registrierungen; Gate-Test über die Alias-Path-Mengen.
**verified:** ja (Schema)

---

### [MEDIUM] 9 — `POST /api/v1/suggestions/capture/` deklariert seinen Fehlervertrag nicht

**Datei:** `backend/rest_api/suggestion_views.py:122-181`
**Beleg:** Handler liefert `403 WORKSPACE_FORBIDDEN`, `409 PRODUCER_CONTEXT_REQUIRED`, `400 TEXT_TOO_LONG`, `429 RATE_LIMITED`, `409 CAPTURE_DISABLED`, `409 CONFLICT`, `503 LLM_UNAVAILABLE`; Schema deklariert nur `400/401/403/404/405/415/500` (kein 409/429/503). `CAPTURE_DISABLED` (Deployment-Schalter) ist zudem 409, während `FEATURE_NOT_ENABLED` 403 ist.
**Impact:** „Feature aus" und Retry-Fälle sind im Vertrag unsichtbar; 409 semantisiert fälschlich einen Konfigurationszustand.
**Fix:** fehlende Responses deklarieren; `CAPTURE_DISABLED` auf 403/422 vereinheitlichen; Registry-Einträge ergänzen.
**verified:** ja (Schema + Code)

---

### [MEDIUM] 10 — Feldbezogene 400er tragen nur teilweise strukturierte `details`

**Dateien:** `backend/rest_api/query_params.py:70-75` (`details=[]`), dagegen `backend/rest_api/serializers_common.py:1565` und `:818,:837`
**Beleg (live):** `?workspace_id=kaputt` → `details: []`; `?page=0` → `details: [{"field":"page","errors":[…]}]`.
**Impact:** Clients müssen die `message` parsen statt `details` zu lesen — inkonsistent innerhalb derselben Fehlerklasse und entgegen dem `ErrorDetail`-Schema.
**Fix:** `parse_uuid_param`/`require_non_empty_param` auf `details=[{"field":name,"errors":[message]}]` umstellen.
**verified:** ja (live)

---

### [MEDIUM] 11 — MCP-Listen nutzen `count` als Seitengröße, REST als Gesamtzahl

**Dateien:** `backend/mcp_server/tools/requirements.py:934-940`; `backend/mcp_server/tools/generic.py:991-992`; insgesamt 34 Stellen mit `"count": len(...)`; REST `backend/rest_api/serializers_common.py:856-868`
**Impact:** Wiederverwendete Parsing-Logik liest falsche Gesamtzahlen (MCP `count=50` bei 500 Treffern vs. REST `count=500`); nur ein Teil der Tools liefert `total_count`.
**Fix:** `count` = Gesamtzahl, `returned`/`page_size` = Seitengröße (oder `total_count` verpflichtend); MCP-Envelope dokumentieren.
**verified:** ja

---

### [MEDIUM] 12 — `tools/list` liefert keine maschinenlesbare Read/Write-Klassifikation

**Datei:** `backend/mcp_server/tool_registry.py:680-737` (`list_tools`), `:741+` (`list_tools_page`); `is_write` existiert nur im Manifest (`export_tool_manifest.py:build_manifest`)
**Impact:** Agenten können ohne Prosa-Parsing nicht erkennen, dass `artifact.delete` hart löscht oder `summary.refresh` Kosten verursacht. Serverseitige Gates sind korrekt, die Client-Entscheidung ist es nicht.
**Fix:** `annotations: {"readOnlyHint": not is_write, "destructiveHint": …}` je Tool.
**verified:** ja (statisch)

---

### [LOW] 13 — Manifest-Provenienz veraltet; Drift-Gate prüft sie nicht

**Datei:** `docs/agent-templates/tool-manifest.json:2` (`reqogniloom==1.9.0-beta.12`) vs. `VERSION`/Instanz `1.9.0-beta.15`
**Beleg:** Live-Regeneration im Container: 375 Tools, **0 inhaltliche Diffs**, nur der Stempel weicht ab. `backend/mcp_server/tests/test_tool_manifest_drift.py:233-270` prüft nur das Semver-Format, nicht Gleichheit mit `get_app_version()`.
**Impact:** Manifest inhaltlich korrekt, aber nicht auf die Release-Version zurückführbar.
**Fix:** Gate auf `generated_from == f"reqogniloom=={get_app_version()}"`.
**verified:** ja (live)

---

### [LOW] 14 — `DELETE /requirements/{id}` empfiehlt `?status=outdated`, das 400 liefert

**Datei:** `backend/rest_api/views_entity_core.py:1851` (publiziert als OpenAPI-`description` von `DELETE /api/v1/requirements/{id}/`)
**Beleg (live):** `GET /api/v1/requirements/?…&status=outdated` → `400 FILTER_UNKNOWN_VALUE`. Die Listen-Beschreibung dokumentiert die Ablehnung korrekt, die DELETE-Beschreibung nicht.
**Impact:** Client folgt der offiziellen Operationsbeschreibung und erhält einen Fehler.
**Fix:** Satz auf `?lifecycle_status=outdated`/`?include_outdated=true` ändern.
**verified:** ja (live)

---

### [LOW] 15 — ETag auf GET, aber kein `If-None-Match`/`304`

**Datei:** `backend/rest_api/mixins/etag.py` (ETag-Ausgabe); Schema deklariert **0** `304`-Antworten
**Beleg (live):** `GET /api/v1/requirements/<id>/` → `200, ETag: "1"`; mit `If-None-Match: "1"` → `200` mit vollem Body. `If-Match` auf GET wird ebenfalls ignoriert (RFC 9110 §13.1.1).
**Impact:** Conditional GET/Revalidierung nicht nutzbar, obwohl ein starker Validator existiert.
**Fix:** `If-None-Match` auf den ETag-Familien auswerten und `304` deklarieren — oder explizit auf Write-Preconditions begrenzen.
**verified:** ja (live)

---

## Gesund (verifiziert)

- **Error-Envelope:** 401/403/404/405/400 live konsistent `{"error":{code,message,details,request_id}}`; `X-Request-ID` gesetzt, Inbound-UUID wird validiert (Nicht-UUID verworfen).
- **Paginierung:** Default 25, Cap 100, `page_size`/`max_page_size` zurückgespiegelt (`page_size=999`→100), `page=0`→strukturierter 400, `page=999`→404 (live).
- **Unbekannte Query-Parameter** werden mit Namensliste abgelehnt (`?alocated=false`); `include_deleted` korrekt `deprecated:true`.
- **OpenAPI valide:** `manage.py spectacular --validate` ohne Spectacular-Warnungen; jede Operation deklariert 400/401/403/404/405/415/500.
- **Conditional Requests:** `If-Match`/`412` nur auf den 16 tatsächlich prüfenden Operationen; negatives Gate maschinenlesbar (`conditional_requests.py`).
- **Soft-Delete** pro Ressource dokumentiert (204, GET bleibt 200, `reactivate`, `change_reason` aus Body/Query).
- **Manifest-Gate** vergleicht den vollen Vertrag; Live-Registry == Manifest (375/375).
- **MCP-Auth:** JWT wird explizit abgelehnt (`bearer_not_supported`), API-Key-only, Scope/RBAC/Preset fail-closed.
- **Deprecated Alias** `/api/v1/mcp/` sendet `Deprecation`/`Sunset`/`Link` (live).
- **Keine verwaisten Nicht-MCP-Routen** außer bewusst ausgeschlossenen, kommentierten Stubs.

---

## Top 5 Prioritäten

1. **MCP-Fehlervertrag (1+2):** `structuredContent.error_code` + sieben Codes registrieren + Gate.
2. **`requirement.query`/`FilterError` (3):** dokumentierter Parameter, der 400/Internal Error erzeugt.
3. **`traceability.create_link` (4+5):** Response-ID-Domäne an REST angleichen, Pflichtfelder ins Schema.
4. **`artifact_id`-Parität Needs/TestCase (6):** sonst für Traceability-Agenten nicht anschlussfähig.
5. **Discoverability (7+8+9):** `Idempotency-Key`, Alias-Deprecation, Action-spezifische 409/429/503 ins OpenAPI.
