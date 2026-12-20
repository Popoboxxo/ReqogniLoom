# Systemaudit 2026-12-20 — UI, Dialoge, Server, API, MCP, Plugins, Skills, Default-Prompts

Stand: `main` @ `c3e5b1c88` (PR #2574 gemergt).
Art: read-only Systemaudit mit statischen Prüfungen, bestehenden Gates, Live-Proben gegen den laufenden Dev-Stack und sechs parallelen Domänen-Reviews.
Detailberichte: [`2026-12-20/`](./2026-12-20/) (je Domäne, inkl. `live-ui.json` als Rohdaten der UI-Sonde).

Schweregrade: **BLOCKER** (Datenverlust/Sicherheit/Ausfall), **HIGH**, **MEDIUM**, **LOW**.
Kein BLOCKER gefunden. Die Befunde sind in `verified` (durch Code/Live-Beleg bestätigt) und `Hypothese` getrennt.

---

## 0. Kurzfazit

| Domäne | Befunde | davon HIGH | Bewertung |
|---|---|---|---|
| UI & Dialoge | 16 | 1 | Sehr konsistente Modal-Primitive; ein Dismissibility-Fehler, einige Not-Found-Lücken |
| Server/Backend-Kern | 13 | 2 | Solide Transaktions-/Outbox-Architektur; Item-Permission-Gates fehlen an vier Stellen |
| API & MCP | 15 | 4 | Kern sauber; MCP-Fehlervertrag, `create_link`-IDs und der Tabellentyp-Bruch sind die Schwerpunkte |
| Plugins & Skills | 24 | 3 | Parität/Versionen vorbildlich; DOMAIN_MODEL veraltet, Installer-Secret-Handling und `--refresh` defekt |
| Default-Prompts (LLM) | 24 | 4 | Render-/Memory-Kern stark; 3 von 30 Slots validieren als `invalid` |
| System-/Agent-Prompts | 20 | 4 | Gute Guards; Versions-/Toolzahl-Drift und Rollen ohne technische Read-only-Grenze |

**Die sechs wichtigsten, verifizierten Probleme:**

1. **Item-Level-Permission-Bypass über Workflow-Transitions und Bulk-Transitions** — eine explizite `read`/`none`-Item-Regel verhindert PATCH, aber nicht den Statuswechsel (inkl. Bulk/MCP). (§3, Server 1–4)
2. **Testplan- und ChangeRequest-Liste sind live defekt** — die Seiten nutzen `ArtifactTableView`, deren Backend nur 8 Artefakttypen kennt; `/api/v1/artifacts/table/`, `saved-views` und `table-view-state` antworten mit `400 Unknown item_type` und die Seite zeigt den Fehler statt Daten. (§5, live reproduziert)
3. **DOMAIN_MODEL.md lehrt 15 statt 20 Link-Typen** — inkl. fünf abgeschaffter Schlüssel; es liegt byte-identisch in vier Client-Paketen und ist der Anker aller 8 Skills. Der `risk-derivation`-Skill nutzt zusätzlich den abgeschafften Typ `traces`. (§6, Plugins 1–2)
4. **Drei Fabrik-Prompts validieren als `invalid`** — `capture.extract` (5 unbekannte Platzhalter), `interview.protocol.multi` (3), `bundle_compression` (Memory-HARD_OFF-Verletzung). Live über `validate_prompt_template_static` bestätigt. (§7)
5. **Der Antigravity-Installer schreibt den API-Key im Klartext in eine 0664-Datei** (plus `.bak` mit demselben Key) — der einzige Bruch der sonst durchgezogenen `0600`-Disziplin. (§6, Plugins 3)
6. **Der MCP-Vertrag verliert Fehlersemantik und ID-Konsistenz** — `tools/call` wirft `error_code` weg, sieben emittierte Codes fehlen (→ `-32603 INTERNAL_ERROR`), `requirement.query` bewirbt `status=outdated`, das der Service ablehnt, und `traceability.create_link` liefert andere IDs als REST (`source_id` ≠ Artifact-UUID → stille Fehl-Joins). (§4, API/MCP 1–4)

---

## 1. Methodik und Grenzen

- **Statisch:** sechs Domänen-Reviews parallel (`ui-reviewer`, `backend-reviewer`, `api-specialist`, `general` für Plugins/Skills, `prompt-engineer`, `prompt-governor`) auf dem aktuellen Arbeitsbaum.
- **Automatisierte Gates:** `scripts/check_plugin_packages.py --expect-version 1.9.0-beta.15` (OK, 12 Quellen/13 Orte), `scripts/clients/render.py --check` (20 Artefakte aktuell), `test_feature_catalog_drift`, `test_agent_instruction_files`, `test_internal_doc_language`, `test_doc_number_drift` (34 Tests grün), `dist/test_full_regeneration.py` + `dist/test_mcp_convention_parity.py` (67 grün), `scripts/clients` (95 grün), Hermes-Plugin-Tests (187) + Agent-Plugin (372) + Skill (58), Hermes-Build/verify (OK), `npm pack --dry-run` beider Pakete (OK).
- **Live:** Dev-Stack `frontend:5173` / `backend:8001`, Login `admin`, Workspace `Demo Workspace` (minimal) und `extended` für Preset-Vergleiche.
  - 35 UI-Routen (1440×900) inkl. Konsole/Netzwerk; 10 Create-Dialoge (Open/Fokus/Escape).
  - REST: Login, Listen/Detail, Fehler-Envelope, Pagination, Workspace-Existenz-Orakel.
  - MCP: `initialize` (200, Protokoll 2025-06-18), JWT-Ablehnung (`bearer_not_supported` — korrekt), `/mcp/` + `/mcp/sse/` erreichbar (401 ohne Key, keine 404).
  - OpenAPI: `GET /api/schema/` → 471 Pfade; `manage.py spectacular --validate` → Exit 0, keine Schema-Fehler.
  - Prompt-Validierung: `validate_prompt_template_static` über alle 30 Fabrik-Slots (3 invalid, s. §7).
- **Grenzen:** Backend-Test-Suiten liefen nicht lokal (kein Django im Host, Dev-Container ohne `CREATEDB`); Django-Drift-Gates wurden über CI (PR #2574) und statische Nachrechnung bewertet. Die Live-MCP-`tools/list`-Probe scheiterte am API-Key-Limit (10 aktive Keys); das Manifest-Gate bleibt CI-verifiziert. Keine Last-/Performance-Messungen.

---

## 2. UI & Dialoge

Detail: [ui-dialogs.md](./2026-12-20/ui-dialogs.md). Live-Rohdaten: [live-ui.json](./2026-12-20/live-ui.json).

**Live-Ergebnis:** 35 Routen, 30 ohne Befund. Auffällig:
- `/test-plans` und `/change-requests` rendern einen sichtbaren Fehler statt Daten (siehe §5.1 — API/UI-Vertragsbruch).
- `/baselines` im Preset `minimal`: `404 /api/v1/baselines/` → „Der angeforderte API-Endpunkt existiert nicht." mit aktivem „Neu laden"; im Preset `extended` lädt die Seite normal. **MEDIUM:** Preset-gated Feature wird als generischer 404 statt als „im minimalen Preset nicht verfügbar" dargestellt (Navigation bietet den Eintrag weiter an).
- `/impact` und `/glossary` sind legitime Leerzustände (kein Artefakt gewählt / 0 Begriffe), kein Defekt.
- 9/10 Create-Dialoge öffnen, halten den Fokus im Dialog und schließen mit Escape. Der Baseline-Dialog war wegen des 404 nicht erreichbar.

**Wichtigste statische Befunde:**
- **HIGH F-01:** `closeOnBackdropClick={false}` gatet nur den Backdrop; Escape und × schließen trotzdem (`Dialog.tsx:85-88,112-117,203-222`). Sechs Call-Sites verlassen sich auf den Schutz (u. a. Attribut-Import). Bei laufendem Import geht die Fehlermeldung auf einer unmounteten Komponente verloren.
- **MEDIUM F-02/F-03/F-04:** `/architecture/:id`, `/needs/:id`, `/icds/:id` haben keinen `notFound`-Zweig; unbekannte/fremde IDs ergeben ein nacktes Fehler-Panel bzw. ein leeres Detail-Pane. Die Schwester-Editoren (Requirement/Risk/Issue/TestCase/ADR) machen es korrekt.
- **MEDIUM F-05:** `InterviewArtifactPane` ist hartkodiertes Englisch („Formalize") in der DE-default-UI.
- **MEDIUM F-06:** `SignatureDialog` hat keinen Feld-Fehlervertrag (`aria-invalid`/`aria-describedby`/`required`), obwohl `FormField` im Repo existiert.
- LOW: Workflow-Cancel umgeht `preventClose`; Memory-Dialog-Felder bleiben während des Speicherns editierbar; hartkodierter Test-Run-Platzhalter; „…" als Busy-Label; fehlende `aria-invalid` an Pflicht-Begründungen; fehlende Cancellation im System-Health-Dialog; ICD-Cancel ohne `data-testid`; `role=alert` umschließt Retry-Buttons; `allowed_roles` als Freitext.

---

## 3. Server / Backend-Kern

Detail: [server.md](./2026-12-20/server.md).

- **HIGH 1 — Bulk-Transition umgeht das Item-Write-Gate.** `ArtifactLifecycleService.transition()` prüft `_assert_item_write_permission` (`artifact_lifecycle_service.py:243`); `apply_transition()` (`:267`) tut es nicht und wird von `BulkUpdateService.bulk_transition` (`bulk_update_service.py:650-683`) direkt genutzt. Ein Aufrufer mit Item-Regel `read`/`none` kann per `POST /api/v1/artifacts/bulk-transition/` bzw. `artifact.bulk_transition` Statuswechsel ausführen.
- **HIGH 2 — REST-`.../transitions/`-POST umgeht dasselbe Gate.** `WorkflowFacade.transition()` (`workflow_facade.py:143`) wird vom REST-Mixin (`workflow_transitions.py:604`) direkt gerufen; der Read-Gate in `_resolve_workflow_target` ersetzt keinen Write-Gate.
- **MEDIUM 3 — StakeholderNeed/Document/WorkItem:** `update`/`delete` prüfen nur RBAC (`stakeholder_need_service.py:299/328`, `:415/425`; `document_service.py:567/1114`; `work_item_service.py:458/627`), während `get` das Item-Read-Gate hat. Eine `none`-Regel versteckt das Objekt, verhindert aber nicht Änderung/Löschung per bekannter UUID.
- **MEDIUM 4 — `outdate()` ohne Item-Gate** (`workflow/services.py:602-712`), im Gegensatz zu `reactivate()` (`:760-784`); `review.reject` kann damit ein read-only Artefakt soft-löschen.
- **MEDIUM 5 — Webhooks laufen synchron im Outbox-Dispatcher** (`webhook_dispatcher.py:250-374`): 5×10 s + Backoff blockieren den Event-Worker.
- **MEDIUM 6 — Baseline-Rollback-Request ist ein Drei-Schritt-Write ohne `atomic`** (`baseline_rollback_service.py:720-731`).
- **MEDIUM 7 — SE-Metrik-Extraktorfehler werden still zu `null`** (`se_metrics/registry.py:303-312`).
- **MEDIUM 8 — TOTP-Signature-Gate ist ein Stub** (`signature_gate.py:171-181`): jede TOTP-Transition ist fail-closed, aber ohne differenzierte Meldung nicht nutzbar.
- LOW: `_verify_password` ohne Log; Delivery-Log-Fehler deaktiviert den Idempotenz-Guard; Export-/Backup-Pfade ohne Containment; UID-Lock im `pre_save`; `TenantContext` thread-local über async-Grenzen (Hypothese, kein Leak nachgewiesen).

**Gesund:** Outbox-Claim/Finalize, Workflow-Transition (Lock → Graph → CAS → History im selben Commit), Bulk-Update-Atomizität, Baseline-Rollback-Apply, Audit-Kopplung, RLS-Lebenszyklus.

---

## 4. API & MCP

Detail: [api-mcp.md](./2026-12-20/api-mcp.md).

**Live verifiziert:**
- Fehler-Envelope konsistent (`error.code/message/details/request_id`) über 400/403/404.
- `GET /api/v1/requirements/?page=99999` → 404 `NOT_FOUND` „Invalid page." (DRF-konform).
- `GET /api/v1/requirements/<unbekannt>/` → 404-Envelope.
- **MEDIUM — Existenz-Orakel:** `GET /api/v1/requirements/?workspace_id=<existiert, keine Rolle>` → `403 PERMISSION_DENIED`; dieselbe Anfrage mit einer **nicht existierenden** Workspace-UUID → `200` mit leerer Liste. Ein Aufrufer kann damit Workspace-Existenz unterscheiden. Empfehlung: unbekannte/nicht auflösbare Workspace-IDs im Gate einheitlich 403/404 beantworten (konsistent mit #2518/#2566).
- **HIGH — Tabellen-Vertragsbruch:** `TABLE_ITEM_TYPES` (`application/table_filter_dsl.py:106-115`) enthält 8 Typen; die Frontend-Union (`ArtifactTableView.tsx:47-48`) enthält zusätzlich `ChangeRequest` und `TestPlan`. Live: `/test-plans` und `/change-requests` rufen `/api/v1/artifacts/table/`, `/api/v1/saved-views/` und `/users/me/table-view-state/` mit diesen Typen → alle drei `400 VALIDATION_ERROR (Unknown item_type)`, die Seiten zeigen den Fehlertext statt Zeilen. Entweder die drei Backend-Endpunkte um die Typen erweitern (inkl. Entity-Specs/Workflow-Map) oder die Seiten auf ihre eigenen List-Endpunkte umstellen.
- OpenAPI: 471 Pfade, keine deprecated Operation, `spectacular --validate` ohne Schema-Fehler.
- MCP: `initialize` liefert Protokoll 2025-06-18 und `serverInfo`; ein JWT als MCP-Credential wird mit `bearer_not_supported` („MCP requires an API key …") abgelehnt — korrekt und selbsterklärend. `/mcp/` und `/mcp/sse/` sind erreichbar (SSE legacy, dokumentiert). `tools/list` und Manifest-Drift sind CI-gated; der Live-Nachweis scheiterte am API-Key-Limit (10 aktive Keys), nicht am Server.

**Statischer Vertragsreview (15 Befunde, 4 HIGH):**
- **HIGH 1/2 — MCP-Fehlervertrag:** `tools/call` verwirft `structuredContent.error_code` bei Tool-Ausführungsfehlern; sieben emittierte Codes fehlen in `ERROR_CODES`/`ERROR_CODE_MAP` und werden zu `-32603 INTERNAL_ERROR` (falsche Retry-/Alert-Semantik, keine Client-Unterscheidung).
- **HIGH 3 — `requirement.query`:** Das Schema bewirbt `status='outdated'`, der Service lehnt den Wert ab; MCP maskiert den Aufruferfehler als `INTERNAL_ERROR`.
- **HIGH 4 — `traceability.create_link`:** Die Antwort liefert `source_id`/`target_id` in einer anderen ID-Domäne als REST (nicht die Artifact-UUID) — Agenten verknüpfen still das falsche Objekt. Zusätzlich fehlen Pflichtfelder im `inputSchema` (MEDIUM 5).
- **MEDIUM 6:** `needs.*`/`test.*` lassen `artifact_id` weg, das REST liefert; **7:** `Idempotency-Key` ist implementiert, aber weder im OpenAPI noch in den Conventions; **8:** Legacy-Aliase ohne `deprecated`; **9:** `suggestions/capture` ohne Fehlervertrag; **10:** feldbezogene 400er nur teilweise strukturiert; **11:** MCP-`count` = Seitengröße vs. REST-Gesamtzahl; **12:** `tools/list` ohne Read/Write-Klassifikation.
- LOW 13–15: Manifest-Provenienz (`beta.12`, vom Drift-Gate nicht geprüft); `DELETE /requirements/{id}` empfiehlt `?status=outdated`, das 400 liefert; ETag auf GET, aber kein `If-None-Match`/`304`.

---

## 5. Plugins & Skills

Detail: [plugins-skills.md](./2026-12-20/plugins-skills.md).

- **HIGH 1 — `DOMAIN_MODEL.md` veraltet:** „15 Trace-Link-Typen", real 20 (`backend/link_types/builtin.py:113`); fünf gelistete Schlüssel sind Legacy (`parent-child`, `copy-of`, `implements`, `documents`, `traces`) und werden mit `ValidationError` abgelehnt, zehn reale fehlen (u. a. `mitigates`, `validates`, `references`). Das Dokument ist Anker aller Skills und liegt in 4 Paketen.
- **HIGH 2 — `risk-derivation` nutzt `traces`** (`docs/agent-templates/skills/risk-derivation/SKILL.md:33`), einen abgeschafften Typ; der Haupt-Workflow endet im 400.
- **HIGH 3 — Installer-Secret:** `merge_mcp_server` schreibt mit `open(path,"w")` ohne `chmod` (`install.sh:137-176`); die Antigravity-Config (mit Klartext-Key) und ihre `.bak`-Kopie entstehen als `0664`. `merge_config.py` und alle Relays machen es mit `0600`/`0700` richtig.
- **MEDIUM:** halluzinierte Tools `architecture.requirement_bundle` (artefakt-ableitung) und `custom_field.get/query` (DOMAIN_MODEL); `--refresh` hinterlässt `.bak`-Kopien im Skills-Verzeichnis (kumulativ, doppelte Skill-Namen); URL-Normalisierung deckt `/mcp/sse`, `/mcp/mcp`, `/api/v1/mcp` nicht ab; Doku sagt „never a literal key", Installer schreibt ihn; Antigravity-Listen-Modus wird nicht installiert; `--dry-run` bricht ohne Key ab; `tool-manifest.json` behauptet `1.9.0-beta.12` bei Release `beta.15`; relative Links in `document-projection` brechen im Paket; OpenCode-V1 legt den Key in `argv`; Dry-Run-Redaktion ist eine Pattern-Substitution (fail-open).
- LOW: `dist/agent-skills` ohne DOMAIN_MODEL; Hermes-Desktop-Paket ohne `files` (Tests drin, `dist/plugin.js` fehlt im Tarball); `verify.sh` meldet „OK" für nicht geprüfte Clients; `npm ci` ohne `--ignore-scripts`; 317/50-Tool-Zahlen in `reqogniloom_tools.py`; Antigravity-Relay nutzt Bearer gegen die Hausregel; `REQNILOOM_LISTEN_DIR` außerhalb der Konvention; kein Deinstallationspfad; `$ARGUMENTS` in einer Shell-Zeile.

**Gesund:** Skill-Sätze byte-identisch über 7 Oberflächen; 13 Versionsorte konsistent; keine Param-Abweichungen in Tool-Aufrufen; Claude-Capture-Hook (Queue/Lock/Timeouts/`0600`, `redirect:"error"`) ist die stärkste Komponente; Relay-Konstanten deckungsgleich; npm-Paket ohne `postinstall`; `render.py --check` grün.

---

## 6. Default-Prompts des Systems (LLM)

Detail: [prompts.md](./2026-12-20/prompts.md). Live-Validierung über alle 30 Slots: **3 invalid**.

- **HIGH F1 — `capture.extract` hat keinen Slot-Vertrag.** Die 5 Platzhalter `{create_types}`, `{update_types}`, `{field_contract}`, `{existing_artifacts}`, `{message_text}` sind weder in `prompt_slots.py` deklariert noch in `PROMPT_VARIABLE_DEFAULTS` registriert. Live: `valid=false`, 5× `PROMPT_UNKNOWN_VAR` — der ausgelieferte Fabrik-Default ist dauerhaft rot.
- **HIGH F2 — `interview.protocol.multi`:** analog 3 unbekannte Platzhalter (`{transcript}`, `{available_link_types}`, `{user_message}`); live `valid=false`.
- **MEDIUM — `bundle_compression`:** live `PROMPT_HARDOFF_VIOLATION` — der Slot ist Memory-HARD_OFF, referenziert aber `{memory_context}`, das per Vertrag leer ist.
- **HIGH F3 — Preview/Validate ignorieren die Prompt-Source:** `render_preview`/`validate_static` lösen Workspace→Global→Fabrik auf und überspringen die konfigurierte Git-/Local-Source (#2265); die Anzeige widerspricht der Produktion und der REST-Slot-Liste.
- **HIGH F4 — `interview.chat_turn`:** `{user_message}` ungefenced und ohne Untrusted-Data-Satz — die einzige Stelle, an der Nutzertext ohne Agenten-Vorfilter direkt Artefaktwerte schreibt.
- **MEDIUM F5/F6:** Der `*`-Pflichtvertrag im Capture-Prompt ist eine echte Teilmenge der durchgesetzten Pflichtfelder; „jedes `*`-Feld füllen" vs. „nichts erfinden" ist unaufgelöst. Weitere: `CAPTURE_MAX_ITEMS=5` schneidet still ab; `existing_artifacts` auf 200 gekürzt ohne Marker; `testcase_derive` lehrt das alte Step-Format; `decision_to_adr` ohne `decision`/Alternativen; `architecture_to_risk` ohne `mitigation_strategy`/`detection`; vier Prompts ohne Injection-Abwehr; `search_summary` mit Query vor der Guardrail.
- LOW: `{language}` doppeldeutig; zwei Slots umgehen den Resolver; `quality_*`-Kriterien als Prosa; `sysreq_to_arch_assign` ohne STRICT-JSON; Stage-3-Review ohne Sprachdirektive; `capture.extract` weder Memory-Slot noch HARD_OFF; keine Invariante „Platzhalter ⊆ deklariert ∪ config"; Mixed Naming; `Document.kind` doppelt; `_clamp_choice` verwandelt Enum-Fehler still in `medium`.

**Gesund:** Ein einzelner `re.sub`-Renderpfad (keine Rekursion/Backslash-Interpretation); Git-Pinning mit Provenienz und fail-closed; zentrale Memory-HARD_OFF-Policy; Capture-Injection-Abwehr mit Redaction vor Prompt/Persistenz; vollständige Capture-Typmatrix + Coverage-Test; `artifact_field_contract()` als gemeinsame Schnittstelle; promptfoo-Export mit Drift-Gates; `memory.extract` als Musterschüler.

---

## 7. System-/Agent-Prompts & Governance

Detail: [system-prompts.md](./2026-12-20/system-prompts.md).

- **HIGH 1 — DOMAIN_MODEL** (identisch mit §5.1): 15 statt 20 Link-Typen, 6 retired.
- **HIGH 2 — Version dreifach widersprüchlich:** `VERSION=1.9.0-beta.15`, `.meta-config/project.yaml` „Stand VERSION 1.9.0-beta.12", `.gemini/agents/*` „Stand VERSION 1.9.0-beta.11"; „Stand VERSION" ist von keinem Gate erfasst.
- **HIGH 3 — `docs/agent-templates/README.md` nennt 314 Tools/50 Präfixe** (real 375/51) und liegt außerhalb des Tool-Count-Gates.
- **HIGH 4 — Read-only-Rollen sind nur Konvention:** `prompt-governor`, `accessibility-specialist`, `explorer` haben `edit: allow`; `auto_commit mode: auto/file_count_threshold: 1` bei Audit-Rollen; kein getrackter Agent-Prompt als auditierbare Quelle.
- **MEDIUM:** `.claude/CLAUDE.md` als zweite auto-geladene Instruktion („Trust the index") ohne Präzedenz; Read-Deny gegen `CLAUDE.md`/`.claude`/`.gemini` bei unbeschränktem `bash` (Bypass); AGENTS.md verweist auf nicht existierendes `opencode.jsonc`/Serena-Registrierung; Agent Directory 55 Rollen vs. 57 Dateien; `test_doc_number_drift.py`-Kommentar nennt 50 Gruppen; `systemagents/reqogniloom-operator.md` mit BOM und nicht existierender Modell-ID `claude-sonnet-5`; 118 `.sync-backup`-Kopien mit Prompt-Inhalt; `backend/VERSION` fehlt im Stray-Guard; PromptBOM/Audit-Trail definiert, aber nie ausgeübt.
- LOW: Sprachregel „intern Deutsch" deckt nur 4 Dateien, 114 Agent-Prompts sind Englisch; Banned-Pattern-Scan trifft eigene Definitionstabellen; „Prompt Regression" ist ein LLM-freier Render-Test; `AGENTS.personal.md` behauptet einen fehlenden `instructions`-Key; `.gemini/skills` fehlen mcp-serena/tool-rtk.

**Gesund:** keine Secrets in Prompts/Skills; destruktive Git-Kommandos HARD REJECT; `.opencode`↔`.gemini` semantisch identisch; Skill-Parität gated; Zahlen-Drift-Gate real und breit (Ist-Werte stimmen: 20 Apps/31 ViewSets/36 Router/107 Services/105 Specs/375 Tools); Backend-Stray-Guard korrekt; Injection-Guardrail in 21/57 Rollen etabliert.

---

## 8. Priorisierter Fix-Plan

### P0 — vor dem nächsten Release (Sicherheit/Datenkorrektheit)
1. **Item-Permission-Seam schließen:** Gate in `WorkflowFacade.transition()` + `ArtifactLifecycleService.apply_transition()`; fehlende Gates in `stakeholder_need_service`, `document_service`, `work_item_service` (update/delete) und `workflow.services.outdate()`. Ein Test je Pfad: Item-Regel `read`/`none` → 403/404 für PATCH, DELETE, Transition, Bulk-Transition, MCP.
2. **TestPlan/ChangeRequest-Tabelle:** entweder `TABLE_ITEM_TYPES` + Entity-Specs + Workflow-Map backendseitig erweitern oder die beiden Seiten auf ihre eigenen Listen-Endpunkte umstellen; Regressionstest für `/test-plans` und `/change-requests` (kein 400, Zeilen sichtbar).
3. **Installer-Secret:** `merge_mcp_server` auf `mkstemp` + `chmod 0600` + atomisches Rename umstellen; `backup_file` für Configs mit Secrets ebenfalls `0600`. Test: Dateimodus nach `install.sh --client antigravity`.
4. **Dialog-Dismissibility:** ein `dismissible`-Schalter im `Dialog`, der Escape/×/Backdrop/Swipe gemeinsam gatet; die 6 Call-Sites migrieren.

### P1 — nächster Sweep
5. **DOMAIN_MODEL.md auf 20 Link-Typen** + Drift-Test gegen `BUILTIN_LINK_TYPES`; `risk-derivation` von `traces` auf `references`/`mitigates`.
6. **Prompt-Verträge:** Slot-Verträge für `capture.extract`/`interview.protocol.multi`, die 7 Variablen registrieren, `bundle_compression`-HARD_OFF auflösen, Fixtures + Invariante `placeholders ⊆ declared ∪ config`.
7. **MCP-Fehlervertrag:** `error_code` im isError-Result erhalten, die sieben Codes registrieren, `requirement.query`/`FilterError` korrigieren, `create_link`-IDs an REST angleichen, Pflichtfelder ins Schema; `artifact_id`-Parität für `needs.*`/`test.*`.
8. **Preview/Validate an die Source-Kette** binden; `interview.chat_turn` fences.
9. **`/baselines` im minimal-Preset** als Feature-Status statt 404 darstellen (oder Nav ausblenden).
10. **Doku-Zahlen:** `agent-templates/README.md` ins Tool-Count-Gate; „Stand VERSION" aus `VERSION` ableiten/asserten; `backend/VERSION` in den Stray-Guard.
11. **Webhook aus dem Outbox-Loop** in eine eigene Queue; Rollback-Request atomar; Metrik-Extraktor-Fehler loggen.

### P2 — Backlog
12. Not-Found-Zweige für `/architecture/:id`, `/needs/:id`, `/icds/:id`; SignatureDialog/FormField; i18n InterviewArtifactPane; Busy-Labels/`aria-busy`.
13. `--refresh`-Skills-Verschmutzung, URL-Normalisierung, `verify.sh`-Lüge, Manifest-Provenienz, halluzinierte Tool-Namen.
14. Read-only-Rollen technisch read-only (`edit: deny`), PromptBOM-Ablage, `.sync-backup`-Bereinigung, BOM/Modell-ID im Operator-Prompt; OpenAPI-Discoverability (`Idempotency-Key`, Alias-Deprecation) ausbauen.

---

## 9. Reproduktion (Auszug)

```bash
# Tabellen-Vertragsbruch (live)
curl -s "$API/api/v1/artifacts/table/?workspace_id=$WS&item_type=TestPlan&page=1&page_size=50" \
  -H "Authorization: Bearer $TOKEN"        # 400 Unknown item_type 'TestPlan'

# Prompt-Defaults (live, Container)
docker exec -i reqogniloom-backend-1 python manage.py shell <<'PY'
from application.ai_prompt_defaults import PROMPT_TEMPLATE_DEFAULTS
from application.prompt_validation_service import validate_prompt_template_static
r = validate_prompt_template_static(PROMPT_TEMPLATE_DEFAULTS["capture.extract"], "capture.extract")
print(r["valid"], r["unknown_placeholders"])   # False, 5 Platzhalter
PY

# Installer-Dateimodus (Sandbox-HOME)
HOME=/tmp/audit-home REQOGNILOOM_API_KEY=reqlo_SECRET \
  bash scripts/clients/install.sh --client antigravity --url https://reqlo.example.com/mcp/ --yes
stat -c '%a %n' /tmp/audit-home/.gemini/config/mcp_config.json   # 664
```

---

## 10. Anhang

- Domänenberichte: [UI/Dialoge](./2026-12-20/ui-dialogs.md) · [Server](./2026-12-20/server.md) · [API/MCP](./2026-12-20/api-mcp.md) · [Plugins/Skills](./2026-12-20/plugins-skills.md) · [LLM-Prompts](./2026-12-20/prompts.md) · [System-Prompts](./2026-12-20/system-prompts.md)
- Live-UI-Rohdaten: [live-ui.json](./2026-12-20/live-ui.json)
