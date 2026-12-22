# Reaktionsregeln Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins konfigurieren Regeln, die auf Attributänderungen und Statuswechsel reagieren (berechnen, warnen, sperren, kommentieren, Verbundene neu rechnen).

**Architecture:** Neues Paket `backend/application/reaction_rules/` (Ausdruck, Graph, Engine, Jobs). Die Engine liefert nur ein `RuleOutcome`; Artefakt-Services und generische Seams persistieren in ihrer Transaktion. Layer-1-Module (`workflow`, `traceability`) bekommen Hooks, die `ApplicationConfig.ready()` registriert. Kaskaden laufen als Celery-Job nach Commit.

**Tech Stack:** Django ORM + RLS, DRF, Celery, React 19, CodeMirror/Combobox wie im Filterfeld.

**Spec:** `docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md` (`spec-id: SPEC-reaction-rules`). Die Spec ist widerspruchsfrei; es gibt keine Nachträge. Der Plan wird erst nach `Status: APPROVED` der Spec ausgeführt.

## Global Constraints

- Branch `feat/reaction-rules` von `main`. PR #2598 ist gemergt. Migrationsnummern: jeweils **nächste freie Nummer** (zum Planzeitpunkt 0168 ff., Muster 0166/0167 für RLS), nie fest einplanen; vor jedem Migrations-Commit gegen `main` abgleichen.
- Kein `eval`, kein Skript, keine ausgehenden HTTP-Aktionen, keine Zeit-Auslöser.
- Grenzen: Ausdruck ≤ 512 Zeichen, Tiefe ≤ 8, ≤ 50 Terme (`filter_ast.DEFAULT_LIMITS`), ≤ 3 Aggregationen je Regel, ≤ 500 verbundene Zeilen je Aggregation, ≤ 50 Engine-Abfragen je Write, Kettentiefe ≤ 10, **Kaskadengrenze** 1000 Items je Kette. Davon getrennt: `recompute_workspace` ohne Obergrenze, in Blöcken (200) mit Wiederaufnahme.
- Schreibrechte: Workspace-Regel nur Admin dieses Workspace; **mandantenweite Regel nur Mandanten-Admin**. Lesen Admin/Editor. MCP nur lesend.
- Freigegeben = `state_meta.freeze_on_enter` (über `artifact_freeze.is_released`, fail-closed: Lookup-Fehler ⇒ überspringen, nie schreiben).
- Import (CSV/ReqIF), Attribut-Migration und Baseline-Rollback führen keine Regeln aus (dokumentierte Ausnahmeliste, Test-Fixture).
- Notschalter `REACTION_RULES_ENABLED` (Default an). Budgetwerte sind per Settings einstellbare Defaults. Keine Beispielregeln außer der Severity-Regel. Diese Vorgaben sind User-Entscheidungen (Spec §13).
- Services nehmen `ctx` (setzt Tenant-Kontext / RLS), nie rohe `tenant_id`.
- UI: i18n DE/EN, `data-testid`, Tokens aus `styles/tokens.css`, Klasse `btn-*` an Buttons, 390 px ohne horizontales Seiten-Scrollen.
- Backend-Tests: `docker compose --project-directory . -p reqogniloom-test -f testing/docker-compose.test.yml run --rm backend-test pytest <pfad> --reuse-db` (`--project-directory .` ist **erforderlich**: pinnt `build.context`, `env_file` und Volume-Pfade auf die Repo-Wurzel).
- **CI-Gates, die rot werden können** (Task 16 fasst die Erzeugungs-Schritte zusammen; jeder Task prüft seine betroffenen Gates selbst):

| Gate | Auslöser |
|---|---|
| `test_models_package_surface.py` | neue Modelle |
| `test_schema_burndown_1388.py` | neue Endpunkte, `warnings` in Schreibantworten |
| `test_rest_write_surface_parity.py` | neue Schreibrouten |
| `test_architecture_contracts.py` | Import-Zyklen, Layer-Verletzungen |
| `mcp_server/tests/test_tool_manifest_drift.py` | neue MCP-Tools `reaction_rule.list/get` → `manage.py export_tool_manifest` → `docs/agent-templates/tool-manifest.json` neu erzeugen |
| `scripts/tests/test_feature_catalog_drift.py` | neue UI-Route, REST-Pfade, MCP-Tools → `scripts/generate_feature_catalog.py --write` |
| `npm run format:check`, Ratchets, `mobile-overflow` | Frontend |
| Zähler Tool-Gruppen-Präfixe/`*_service.py` in `CLAUDE.md`/`AGENTS.md` | 52. Präfix, neue `*_service.py`: Agenten dürfen `AGENTS.md`/`CLAUDE.md` nicht ändern, **User führt `sync.py` aus** |

## Review Focus

- Regel liest oder setzt ein Attribut, das später umbenannt, ausgeblendet oder gelöscht wird: Regel erhält `error` (Task 11), Speichern von Items läuft weiter.
- Leere oder falsch getypte Eingaben, Division durch 0: kein Wert, eine Warnung, kein 500.
- Regel wird deaktiviert oder gelöscht, während ein Job wartet **oder läuft**: Job endet `cancelled`.
- Zwei gleichzeitige Änderungen an Quellen derselben Summe: Endwert stimmt.
- `block`-Regel bei Massenänderung: nur das betroffene Item scheitert, mit Regelname.
- Freeze-Lookup-Fehler: nie schreiben.
- Typübergreifender Zyklus wird beim Speichern erkannt.

---

### Task 1: Versionierung vollständig (A-01)

**Files:** Modify `backend/baseline/state_capture.py` (Hüllen-Erfassung als öffentliche Funktion extrahieren, zusätzlich Einzel-Artefakt-Variante mit einer Abfrage; Verhalten der Baselines unverändert), `backend/application/artifact_version_service.py` (`snapshot_fields`), `backend/application/artifact_diff_service.py` (`_ENTITY_FIELDS` **und `_entity_to_snapshot`**, von `getattr` auf die Hüllen-Quelle umstellen), `backend/application/document_service.py` (Zeilen ~172-176: eigenes `payload["custom_fields"]` entfällt), `backend/icd/icd_manager.py` (`_record_artifact_revision`, im Gleichschritt); Aufrufer von `ArtifactVersionService().record` bzw. Services ohne Aufruf (Liste per Grep erstellen); Test `backend/application/tests/test_version_payload_completeness.py`, Baseline-Regressionstests.

**Interfaces:** Produces: jeder Versions-`payload` enthält `custom_fields`, `owner`, `reporter`, `priority` (Actors als UUID-String) und alle editierbaren Kernfelder. `snapshot_fields(entity, item_type)` nutzt die gemeinsame Feldquelle (Baseline-Hülle) statt `getattr`; `owner`/`reporter`/`priority`/`custom_fields` liegen auf `Artifact` und werden über `.artifact` gelesen.

- [ ] **Step 1:** Tests, parametrisiert über **alle 16** Typen aus `_ENTITY_FIELDS` (Diagram, WorkItem, MainGoal eingeschlossen): `test_update_records_custom_fields_owner_priority`: nach Ändern von `custom_fields.x = "2"` ist `list_revisions(...)[-1]` abrufbar und `payload["custom_fields"]["x"] == "2"`, `payload["owner"]` ist `str` (kein Actor-Objekt, `json.dumps` gelingt), Schlüssel `priority` und `stakeholder` vorhanden (auf Schlüssel-Anwesenheit prüfen, `priority` darf `None` sein; `sort_key`, `lifecycle_status`, `artifact_parent_id` nicht im Payload). `test_entity_diff_does_not_show_filled_custom_fields_as_empty`: `diff_for_entity` eines Items mit gefüllten `custom_fields`/`owner`/`priority` zeigt sie nicht als leer (alle 16 Typen). Abfragezahl pro Write steigt um höchstens 1. `test_adr_decision_versioned`: `payload["decision"]` ist der neue Text. `test_diff_shows_new_fields_as_added_once`: Vergleich eines alten Standes (ohne `custom_fields`) mit einem neuen zeigt `custom_fields` einmalig als `added` (akzeptierte Folge); ICD-Revisionen bleiben konsistent. Baseline-Erfassung liefert identische Ergebnisse wie vor der Extraktion.
- [ ] **Step 2:** Lauf: FAIL.
- [ ] **Step 3:** Hülle extrahieren, `snapshot_fields` darauf umstellen; `_ENTITY_FIELDS` ergänzen; fehlende Typen rufen `record` in derselben Transaktion; `icd_manager` angleichen.
- [ ] **Step 4:** Lauf: PASS inkl. Baseline-/Diff-/ICD-Tests, `test_architecture_contracts.py`. Commit `fix: version custom fields, owner, priority and ADR decision`.

### Task 2: Ausdruckssprache

**Files:** Create `backend/application/reaction_rules/__init__.py`, `expression.py`, `capabilities.py`; Test `backend/application/tests/test_rule_expression.py`.

**Interfaces:** Produces (Spec 6.1):
```python
@dataclass(frozen=True)
class Expression:
    reads: frozenset[str]
    linked_reads: frozenset[tuple[str, str, str | None]]  # (link_type, direction, field)
    aggregations: int
def parse_expression(text: str, known_fields: Collection[str]) -> Expression   # raises FilterError
def evaluate(expr: Expression, values: Mapping[str, Any],
             linked: Callable[[str, str], list[Mapping[str, Any]]],
             matrices: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> Any     # raises EvaluationError
```
Eigener geschlossener Parser, Syntax kompatibel zu `cel@1`; `filter_dialect.py` bleibt unverändert. Fehlercodes und `position` wie `filter_ast` (`FilterError`/`FilterIssue`). Grenzen aus `filter_ast.DEFAULT_LIMITS` (512/8/`max_terms=50`) mitführen. `capabilities.py` baut Felder/Funktionen/Linktypen aus der aufgelösten Attributdefinition (inkl. `kind == "extended"`, ausgeblendet) — nicht aus `filter_dialect.build_capabilities`.

- [ ] **Step 1:** Tests: `probability * impact` mit 3, 4 → 12; `if(isEmpty(a), 0, a)`; `matrix("risk","low","high")`; `sum(linked("derives-from","incoming").cost)` über [2,3] → 5, über [] → 0 (Linktyp-Schlüssel mit Bindestrich aus `link_types/builtin.py`, Richtung `outgoing|incoming`); `a + 1` mit a=None → None; `a / 0` → `EvaluationError`; unbekanntes Feld → `FILTER_UNKNOWN_FIELD`; 513 Zeichen → `FILTER_LIMIT_EXCEEDED`; 4 Aggregationen → abgelehnt; `__import__("os")` → Fehler; `reads == {"probability","impact"}`; Capabilities enthalten ein erweitertes Attribut, das `build_capabilities` auslässt.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS. Commit `feat: rule expression language`.

### Task 3: Modell, Zyklusprüfung, Verwaltung

**Files:** Modify `backend/persistence/models/__init__.py`; Create Migration `<nächste>_reaction_rules.py` und `<nächste>_reaction_rules_rls.py` (Muster 0166/0167), `reaction_rules/graph.py`, `application/reaction_rule_service.py`; Test `test_reaction_rule_service.py`.

**Interfaces:** Produces (Spec 6.2):
- Gate (Paved Road, kein Eigenbau): mandantenweite Regel ⇒ `auth_tenancy.admin_gates.is_tenant_admin(ctx)` (strikt; nicht `is_admin_or_tenant_admin`, nicht `ctx.has_role("admin")` — Route trägt keinen `workspace_id`, AUD-013); Workspace-Regel ⇒ `admin`-Rolle mit genau diesem `workspace_id` im Scope. Test: Admin nur von WS-A ruft die Route ohne Workspace im Pfad auf und scheitert für mandantenweit.
- `ReactionRule(TenantScopedModel)` und `ReactionJob` (Task 9) liegen in `persistence/models/__init__.py`, nicht im Unterpaket `reaction_rules/`. `ReactionRule`: `workspace` (null = mandantenweit), `key`, `name`, `item_type`, `active`, `order`, `trigger`, `condition`, `actions`, `matrices`, `version`, `error`.
- `find_cycle(edges: Iterable[tuple[tuple[str, str], tuple[str, str]]]) -> list[tuple[str, str]] | None` — Knoten `(item_type, field)`; Kanten aus `Expression.reads`, `linked_reads` (Obermenge der Zieltypen aus `allowed_pairs` des Linktyps) und `recompute_linked`.
- `ReactionRuleService().create/update/delete/list(ctx, ...)`, `.effective_rules(ctx, workspace_id, item_type)` (Workspace ersetzt mandantenweit bei gleichem `key`), `.validate(ctx, payload)` (Zyklus, Aktions-/Auslöser-Verträglichkeit, `workspace_issues`).

- [ ] **Step 1:** Tests: `a→b, b→a` abgelehnt, Meldung nennt `a → b → a`; typübergreifend `Requirement.a → (linked) → Risk.b → (linked) → Requirement.a` abgelehnt; Workspace-Regel mit gleichem `key` wie mandantenweite Regel **erlaubt** (Override) und `effective_rules` liefert nur sie; zweite aktive `set_value`-Regel mit anderem `key` auf dasselbe Attribut abgelehnt; `set_value`/`recompute_linked` bei `transition` abgelehnt; Nicht-Admin → `PermissionDeniedError`; **Workspace-Admin darf keine mandantenweite Regel anlegen und `workspace` nicht auf `NULL` setzen**; Admin von WS-A darf nichts in WS-B; Mandanten-Admin darf mandantenweit; fremder Mandant sieht nichts; `validate` einer mandantenweiten `transition`-Regel mit Zielzustand, den WS-X nicht kennt, liefert `workspace_issues` für WS-X.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren; jede Änderung auditiert; Workflow-Prüfung über `workflow.services.get_workflow_json`. **Step 4:** PASS inkl. `test_models_package_surface.py`. Commit `feat: reaction rule model and cycle check`.

### Task 4: Engine und Freigabeprüfung

**Files:** Create `reaction_rules/engine.py`; Modify `backend/application/artifact_freeze.py` (neue Primitive `is_released`; `is_frozen(artifact)` wird `is_released(artifact) if artifact_type in _SUPPORTED_TYPES else None`, Verhalten der drei Aufrufer byte-gleich), `persistence/models` (`Artifact.manual_overrides: JSON list`), Migration `<nächste>` in `backend/persistence/migrations/`, `backend/application/models.py` (`Comment.rule_key`, nullable, Index über `artifact`, `rule_key`, `resolved`) plus Migration in `backend/application/migrations/`, `application/comment_service.py` (`create_system_comment`; Doppel-Kommentar-Sperre über den Index), `reqogniloom/settings.py` (`REACTION_RULES_ENABLED`, Budgets); Test `test_reaction_engine.py`, `test_artifact_freeze_released.py`.

**Interfaces:** Produces (Spec 6.3, 4.3, 4.7):
```python
@dataclass
class RuleWarning: code: str; detail: str; rule: str | None
@dataclass
class RuleOutcome: changes: dict[str, Any]; warnings: list[RuleWarning]; comments: list[str]
class RuleBlocked(ValidationError): rule_name: str
def apply_on_write(ctx, entity, item_type, changed: set[str], explicit: set[str], *, dry_run: bool = False) -> RuleOutcome
def apply_on_transition(ctx, entity, item_type, from_state: str, to_state: str, *, dry_run: bool = False) -> RuleOutcome
def reset_override(ctx, entity, attribute: str) -> RuleOutcome
# artifact_freeze.py
def is_released(artifact) -> FreezeInfo | None   # Artifact-Hülle (Engine übergibt entity.artifact); alle Typen; freeze_on_enter; wirft ArtifactFreezeLookupError
# comment_service.py
def create_system_comment(artifact_id, text, rule_key, ctx) -> Comment   # author NULL, nur Engine
```
Die Engine **persistiert nicht selbst**: sie liefert `changes`; Aufrufer schreiben über `ArtifactAttributeGateway` und legen Kommentare an. Re-Entrancy-Schutz je Artefakt und Transaktion. Budget-Zähler (Abfragen, Zeilen). Notschalter: aus ⇒ keine Auswertung, sichtbarer Log-/Protokolleintrag; Fehler beim Regel-Lesen fail-open mit Warnung `RULE_LOOKUP_FAILED`. Engine fängt `ArtifactFreezeLookupError` an der Aufrufstelle und überspringt (`RULE_FREEZE_LOOKUP_FAILED`).

- [ ] **Step 1:** Tests (DB-frei, wo möglich): a geändert → `changes` für b und x; Kette a→b→c in Abhängigkeitsreihenfolge; nicht überschreibbar + abweichender Wert → vorhandene `editable="automation"`-Ablehnung (Fehlerform unverändert); überschreibbar → Wert bleibt, `manual_overrides` enthält Feld, `reset_override` rechnet neu; `block` → `RuleBlocked` mit Regelname; `warn` in `warnings` mit Form `{code, detail, rule}`; `add_comment` zweimal → ein offener Kommentar, `author is None`, `rule_key` gesetzt, auch an freigegebenem Item; fehlerhafte Regel → Warnung `RULE_INVALID`, kein Fehler; `dry_run=True` ändert nichts; `is_released` für Document/TestPlan/Risk etc. True bei `freeze_on_enter`-Zustand; Lookup-Fehler → kein `set_value`, Warnung `RULE_FREEZE_LOOKUP_FAILED`; Aggregation mit 501 Zeilen → kein Wert, `RULE_BUDGET_EXCEEDED`; Notschalter aus → `RuleOutcome` leer plus Protokolleintrag; Performance-Test: Worst-Case-Write ≤ 50 Abfragen; `is_frozen`-Aufrufer-Tests unverändert grün.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS. Commit `feat: reaction engine`.

### Task 5: Schreibweg-Inventar und Vertragstest-Gerüst

**Files:** Create `docs/superpowers/plans/2026-12-22-reaktionsregeln-write-path-inventory.md` (Ergebnis des Inventars), `backend/rest_api/tests/reaction_rules_write_paths.py` (Ausnahmeliste als Fixture, Muster `entity_surface_matrix.REST_ONLY_BY_DESIGN`), Test `backend/rest_api/tests/test_reaction_rules_write_contract.py` (Gerüst, Erwartete Menge aus der **Schreibseite**: `TOOL_REST_TWINS` + `REST_WRITE_ONLY_BY_DESIGN` aus `backend/mcp_server/tests/entity_surface_matrix.py` plus OPEN-Baseline-JSON, dieselbe Quelle wie `test_rest_write_surface_parity.py` — nicht `REST_ONLY_BY_DESIGN`/`ENTITY_SPECS` (Leseseite). Bewusste Querabhängigkeit: Test in `rest_api/tests/` importiert aus `mcp_server/tests/`).

- [ ] **Step 1:** Inventar per Grep: `gateway.write`, `update_artifact`, `update_artifact_fields`, `create_artifact`, Importer (CSV), ReqIF, Suggestion-Apply, AI-Ableitung, Clone/Transfer, `capture_update`, `bulk_update_service`, Attribut-Migration, Baseline-Rollback. Je Pfad: *angeschlossen (Task 6–8)* oder *Ausnahme + Begründung*. Ergebnis in die Inventar-Datei.
- [ ] **Step 2:** Vertragstest-Gerüst: Typ × {REST, MCP} × {create, update, transition, delete}; erwartete Skip-Menge aus `TOOL_REST_TWINS` + `REST_WRITE_ONLY_BY_DESIGN` + OPEN-Baseline (Schreibseite); zusätzlich ein Test, der jeden produktiven Schreiber aus dem Inventar gegen Anschluss oder Ausnahmeliste prüft. Lauf: FAIL (nichts angeschlossen). Commit `test: reaction rule write-path contract scaffold`.

### Task 6: Anschluss — generische Seams und Referenz-Typen (Requirement, Risk)

**Files:** Modify `backend/application/artifact_fields_update.py` (`update_artifact_fields`), `backend/application/artifact_service.py` (`create_artifact`, `update_artifact`), `backend/application/requirement_service.py`, `backend/application/risk_service.py`, `backend/application/capture_update.py` (Prüfen: läuft über den Seam), `backend/application/bulk_update_service.py` (Dispatch Document/Requirement, prüfen); **Löschpfad:** `ArtifactService.delete_artifact` (`artifact_service.py:~753`) sowie `requirement_service`/`risk_service` `delete`: reiht die Aggregations-Neuberechnung als Job **vor** dem Löschen ein, Zielmenge aus den Links, solange sie existieren; Test: Vertragstest-Parameter für Requirement und Risk inkl. delete.

**Interfaces:** Consumes `apply_on_write`. Produces: Service persistiert `RuleOutcome.changes` über das Gateway in derselben Version; Re-Entrancy-Schutz verhindert Doppellauf, wenn ein typisierter Service intern `update_artifact_fields` aufruft; Schreibantworten tragen (nach Task 8) `warnings`.

- [ ] **Step 1:** Vertragstest für Requirement + Risk grün schalten: `warn` erscheint, `block` → 400 `RULE_BLOCKED` mit Regelname und DB unverändert; Engine läuft genau einmal je Write; `bulk_update_service` mit `block`-Regel: nur betroffenes Item scheitert; `capture_update`-Pfad löst Regeln aus.
- [ ] **Step 2:** FAIL. **Step 3:** anschließen. **Step 4:** PASS, `test_architecture_contracts.py` PASS. Commit `feat: run reaction rules on generic seams and reference types`.

### Task 7: Anschluss — übrige Typen

**Files:** Modify Create/Update der Services für StakeholderNeed, ArchitectureElement, TestCase, Adr, Issue, Goal/MainGoal (`manual_overrides` bei neuer Version übernehmen), Icd, GlossaryTerm, ChangeRequest, Document, TestPlan (plus Diagram/WorkItem, soweit im Inventar als Schreiber gelistet) und deren typeigene `delete`-Methoden (z. B. `stakeholder_need_service.py:~422`, `glossary_service.py:~395`; Löschpfad wie Task 6); Test: Vertragstest-Parameter für diese Typen inkl. delete.

- [ ] **Step 1:** Vertragstest für die verbleibenden Typen (abzüglich Skip-Menge). Zusatz: Goal-Version → `manual_overrides` bleibt erhalten.
- [ ] **Step 2:** FAIL. **Step 3:** anschließen (Muster aus Task 6). **Step 4:** PASS inkl. Ausnahmeliste-Test (kein nicht gelisteter Schreiber). Commit `feat: run reaction rules on remaining artifact services`.

### Task 8: Workflow-Hook und Warn-Envelope

**Files:** Modify `backend/workflow/services.py` (`register_transition_hook`, Aufruf in `transition`, `outdate`, `reactivate` innerhalb des bestehenden `atomic`), `backend/application/apps.py` (Registrierung in `ready()`), Antwort-Serializer/-Hüllen der Create/Update/Transition-Aktionen in `backend/rest_api/` (write-only `warnings`), MCP-Antwortform in `backend/mcp_server/`, Frontend-Typen (`frontend/src/types/`), OpenAPI-Extend-Schema; Test: Vertragstest Transition-Parameter, `test_schema_burndown_1388.py`.

**Interfaces:** Produces `workflow.services.register_transition_hook(hook: Callable[..., RuleOutcome])`; Schreibantworten: **additiver Top-Level-Schlüssel** `warnings: [RuleWarning{code, detail, rule}]` neben den unveränderten Entity-Feldern, **nur vorhanden, wenn nicht leer**; keine echte Hülle, Antwortform sonst unverändert; write-only (nur Create/Update/Transition, nie GET); dokumentiert über eine eigene Response-Serializer-Klasse je Schreibaktion mit `@extend_schema`.

- [ ] **Step 1:** Tests: `transition`-Regel `warn` erscheint in `warnings`, `block` → 400 und Zustand unverändert (Rollback); `outdate`/`reactivate` zählen als Wechsel; GET der Entität enthält kein `warnings`; Schreibantwort ohne Warnung enthält den Schlüssel nicht; bestehende Tests, die `response.data["id"]` lesen, bleiben unverändert grün; OpenAPI dokumentiert `warnings` nur an den Schreibaktionen; MCP-Schreibantwort enthält `warnings`.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren (Hook in `ready()`, Präzedenz `register_active_config_provider`). **Step 4:** PASS, Schema-Gate, `test_architecture_contracts.py`. Commit `feat: transition hook and warning envelope`.

### Task 9: Jobs und Kaskaden

**Files:** Create Model `ReactionJob` (Migration `<nächste>`, RLS), `reaction_rules/jobs.py`; Modify `application/tasks.py` (Celery-Task `application.run_reaction_job`, Beat-Task `application.sweep_reaction_jobs`), `traceability/services.py` (Hook `register_link_hook` in **allen fünf** Schreibern: `create_trace_link`, `update_trace_link`, `delete_trace_link`, `batch_create_trace_links`, `batch_delete_trace_links`), `reqogniloom/settings.py` (`CELERY_BEAT_SCHEDULE`-Eintrag für `application.sweep_reaction_jobs`, 5 s, Muster `dispatch-outbox-events`), `apps.py`; Test `test_reaction_jobs.py`.

**Interfaces:** Produces (Spec 6.5):
- `ReactionJob`: `rule`, `source_artifact`, `triggered_by`, `status` (`queued|running|succeeded|partial|failed|cancelled`), `total, changed, skipped, failed_count`, `errors` JSON, `loop_detected` bool, `resume_cursor`.
- `enqueue(ctx, rule, source_artifact_id) -> ReactionJob`, `run(job_id)`, `retry_failed(ctx, job_id)`, `cancel(ctx, job_id)`, `recompute_workspace(ctx, workspace_id, item_type, *, resume_job_id=None) -> ReactionJob` (Blöcke à 200, ohne Obergrenze, Wiederaufnahme).
- Start: `ReactionJob`-Zeile inline in der Transaktion, `transaction.on_commit` nur als Nudge, Beat-Sweeper für `queued`-Jobs.

- [ ] **Step 1:** Tests (Eager-Celery: `run(job_id)` explizit treiben, nicht auf wartende Jobs hoffen): Quelle geändert → Verbundene neu; Summe aktualisiert bei Link neu, Link gelöscht, Quelle outdated/reaktiviert/gelöscht (Löschen: Job wird vor dem Löschen eingereiht, Ziele aus den noch vorhandenen Links); auch über `batch_create_trace_links`/`batch_delete_trace_links`/`update_trace_link`; Raute A→B,C→D endet korrekt ohne `loop_detected`; echter Kreis → `loop_detected` am Job und im Regelprotokoll, endet; 1001 Items → `partial`; **`recompute_workspace` mit 3566 Items → `succeeded`**, jedes Item genau einmal, Abbruch nach Block 5 und Wiederaufnahme setzt am Cursor fort; doppeltes `enqueue` → ein Job; freigegebenes Ziel → `skipped` + Kommentar „Neuberechnung nötig“; Regel gelöscht → wartender Job `cancelled`; Regel gelöscht während `running` → Job endet spätestens beim nächsten Item `cancelled` (kooperative Prüfung); Sweeper nimmt `queued`-Job ohne Nudge; parallele Quelländerungen → Endsumme stimmt (Zeilensperre, kein Versionskonflikt unter Sperre; Fremdschreiber ohne Sperre → bis zu 3 Wiederholungen, dann Fehler am Item).
- [ ] **Step 2:** FAIL. **Step 3:** Besuchsmenge je Pfad, Ziel-Item per `select_for_update`. **Step 4:** PASS. Commit `feat: reaction jobs and linked recompute`.

### Task 10: REST, MCP-Lesen, Probelauf

**Files:** Create `rest_api/reaction_rule_views.py`, `mcp_server/tools/reaction_rule.py`; Modify `urls.py`, Fixtures, `mcp_server/tests/entity_surface_matrix.py` (Schreibrouten „REST-only by design“); Create `docs/se/ADR/ADR-035_reaktionsregeln.md` (MADR-Minimal, ≥ 2 Alternativen, Frontmatter `affected_reqs` von `requirements` zu füllen).

**Interfaces:** Produces (Spec 6.7) unter `/api/v1/reaction-rules/`: CRUD, `POST validate/`, `POST {id}/dry-run/ {item_id}` → `RuleOutcome` (nur lesbare Werte), `GET jobs/`, `GET log/` (Regelprotokoll: Regel, Item, Änderung, Fehler; aus dem Audit-Log), `POST jobs/{id}/retry|cancel/`, `POST recompute/`; `GET capabilities/?workspace_id=&item_type=` (über `reaction_rules/capabilities.py`). MCP `reaction_rule.list/get`.

- [ ] **Step 1:** Tests: Rollenmatrix je Route (inkl. Workspace-Admin vs. mandantenweit); Probelauf speichert nichts und liefert keine Werte ohne Leserecht; OpenAPI-Schema je Antwort.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS inkl. Paritäts- und Schema-Gates. Commit `feat: reaction rule API`.

### Task 11: Invalidierung bei Attribut- und Workflow-Änderungen

**Files:** Modify `backend/application/attribute_definition_service.py`, `backend/application/attribute_migration_service.py`, `backend/application/reaction_rule_service.py` (`revalidate_for_attribute`) (kein Hook im Workflow-Definitionspfad: Zustandsprobleme werden bei `validate` berechnet); Test `test_reaction_rule_invalidation.py`.

- [ ] **Step 1:** Tests: Attribut umbenannt/ausgeblendet/gelöscht oder per Migration geändert → betroffene Regel `error` gesetzt und Item-Speichern gelingt; Ausführung einer fehlerhaften Regel → Warnung `RULE_INVALID` und `error` lazy gesetzt; Workflow-Zustand umbenannt → `validate` liefert `workspace_issues`, kein stiller No-Op.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS, `test_architecture_contracts.py`. Commit `feat: revalidate reaction rules on attribute and workflow changes`.

### Task 12: Risk.severity als Regel

**Files:** Modify `backend/application/risk_service.py`, `backend/attribute_definitions/field_validation.py`, `backend/rest_api/mixins/workflow_transitions.py`, `backend/rest_api/views_governance.py`, `backend/application/artifact_update_adapters.py`, `backend/application/management/commands/repair_risk_severity_attribute.py`, `backend/persistence/models/__init__.py` (`Risk.severity` nullable), Migration Schema + Daten `<nächste>`, Bootstrap-Stage-Matrix; Tests anpassen: `rest_api/tests/test_risk_severity_1707.py`, `attribute_definitions/tests/test_risk_severity_1707.py`, `attribute_definitions/tests/test_bootstrap_relabel_1090.py`; neu `test_risk_severity_rule.py`.

**Voraussetzungen:** A-05 („nicht bewertet“ statt stillem low/low) und A-04 (Abgleich; mit ihm endet die automatische Neuberechnung) sind umgesetzt **oder werden hier zuerst/zusammen umgesetzt**. **Vertragsbruch #1707:** `editable="automation"` lehnte abweichende Client-Werte ab; nach E-5 sind sie akzeptierte manuelle Overrides. Das ist eine bewusste Änderung: Release-Note und ADR-035-Konsequenz; vom User entschieden (Spec §13, Entscheidung 4). Zusätzlich Leseseiten-Abgleich: `severity` wird an ca. 115 Stellen in 51 Dateien gelesen (`change_impact_engine.py`, `audit_service.py`, `issue_service.py`, Export-/Roundtrip-Tests, SE-Metriken); je Stelle festlegen, was eine leere Severity bedeutet (Sortierung, Export-Wert, Gate-Verhalten) und testen. Für andere Regeln bildet „nicht überschreibbar“ auf `editable="automation"` ab.

- [ ] **Step 1:** Tests: ausgelieferte Regel liefert für alle Wahrscheinlichkeit×Auswirkung-Paare dasselbe wie `Risk.score_to_severity`; Bestandswert ungleich Matrix → bleibt, `manual_overrides` enthält `severity`; gleich → berechnet; „nicht bewertet“ → Severity leer (nullable, Index `idx_risk_ws_severity` bleibt); neues erwartetes Verhalten der #1707-Tests (abweichender Client-Wert = `manual`).
- [ ] **Step 2:** FAIL. **Step 3:** Regel mandantenweit säen, Sonderlogik und `editable="automation"` an `severity` entfernen, Migration, bestehende Tests anpassen. **Step 4:** PASS. Commit `refactor: derive risk severity through a rule`.

### Task 13: UI — Liste und Editor

**Files:** Create `frontend/src/api/reaction-rules.ts`, `components/WorkspaceSettings/ReactionRules/{RuleList,RuleEditor}.tsx`; Modify `WorkspaceSettings.tsx`, `SystemSettings.tsx`, Locales; Tests Vitest.

**Interfaces:** Consumes Task 10. Ausdrucksfeld nutzt das Combobox-Muster aus `shared/FilterExpressionField`.

- [ ] **Step 1:** Vitest: Vorschläge für Felder/Funktionen/Linktypen (inkl. erweiterter Attribute); Zyklusfehler sichtbar; `workspace_issues` sichtbar; Matrix editierbar; Hinweis „Ergebnis sieht jeder Leser des Ziel-Items“; Mandanten-Tab nur für Mandanten-Admin.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS, `format:check`, Ratchets, `mobile-overflow`. Commit `feat: reaction rules list and editor`.

### Task 14: UI — Probelauf, Jobs, Protokoll

**Files:** Create `components/WorkspaceSettings/ReactionRules/{DryRunPanel,JobList,RuleLog}.tsx`; Locales; Tests Vitest.

- [ ] **Step 1:** Vitest: Probelauf zeigt Änderungen und speichert nichts; Job-Liste mit Status, Zählern, `loop_detected`-Markierung, Wiederholen/Abbrechen; Regelprotokoll; „Regeln jetzt nachrechnen“ mit Fortschritt und Wiederaufnahme-Knopf; nach Regel-/Matrixänderung wird das Nachrechnen angeboten.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS, Gates wie Task 13. Commit `feat: reaction rules dry-run, jobs and log UI`.

### Task 15: UI — Artefakt-Editor-Integration, Import-Hinweis, E2E

**Files:** Modify Artefakt-Editoren (`RequirementEditors` und die übrigen Typ-Editoren: Warnungen aus `warnings[]`, berechnetes Feld schreibgeschützt, „Zurück auf berechnet“), Import-Ergebnis-Dialoge (CSV/ReqIF/Migration); Test `e2e/tests/reaction-rules.spec.ts`, Vitest.

- [ ] **Step 1:** Vitest: berechnetes Feld schreibgeschützt; überschreibbares Feld zeigt `manual` und „Zurück auf berechnet“; Warnung nach Speichern sichtbar; Import-Ergebnis zeigt „Regeln nicht ausgeführt“ mit Knopf zum Nachrechnen. E2E: Regel anlegen, Item ändern, berechneten Wert sehen.
- [ ] **Step 2:** FAIL. **Step 3:** implementieren. **Step 4:** PASS, E2E PASS. Commit `feat: reaction rules in artifact editors`.

### Task 16: Release-Gates

**Files:** `docs/agent-templates/tool-manifest.json`, `docs/FEATURE_CATALOG.md`.

- [ ] **Step 1:** `manage.py export_tool_manifest` → Manifest neu erzeugen; `python3 scripts/generate_feature_catalog.py --write`.
- [ ] **Step 2:** `test_tool_manifest_drift.py`, `test_feature_catalog_drift.py`, `test_schema_burndown_1388.py`, `test_rest_write_surface_parity.py`, `test_architecture_contracts.py`, `test_models_package_surface.py` und die Frontend-Gates laufen grün. Commit `chore: regenerate tool manifest and feature catalog`.
- [ ] **Step 3:** Hinweis an den User: Tool-Gruppen-Präfix-Zähler (52) und `*_service.py`-Zähler in `CLAUDE.md`/`AGENTS.md` verlangen `sync.py` — vom User auszuführen.
