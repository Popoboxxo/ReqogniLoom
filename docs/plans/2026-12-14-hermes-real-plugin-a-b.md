---
type: PLAN
scope: hermes-plugin
status: in-umsetzung
date: 2026-12-14
author_agent: orchestrator
---
# Hermes als echtes ReqogniLoom-Plugin: Delegation + dynamische Skills (A) und Dashboard-Port (B)

## Ziel

Statt Agenten-Definitionen in ein Hermes-Profil zu **kopieren** („Copy-Agent"), liefert das
ReqogniLoom-Plugin seine Fähigkeiten **dynamisch über die Hermes-Plugin-API** aus – so wie
`advanced-delegation` der NousResearch-Plugins es vormacht:

- `ctx.register_delegation_provider(...)` – eine eigene `delegation.backend`-Art
- `ctx.register_skill(...)` – Skills direkt aus dem Plugin, ohne zweite Kopie im Profil
- `ctx.register_command(...)` / `ctx.register_cli_command(...)` – sichtbare Bedienung
- der bestehende `pre_llm_call`-Hook – Zuhören wie beim OpenCode-Plugin

Paket **B** zieht danach den Funktionsumfang des alten Desktop-Panels in den neuen
Dashboard-Tab (`dashboard/dist/index.js` + `dashboard/plugin_api.py`), sodass nur noch eine
Web/Desktop-Oberfläche existiert.

## Paket A – Delegation-Provider + dynamische Skills

### A1. Delegation-Provider `reqogniloom`

Vertrag (aus `agent/delegation_provider.py`, Hermes ≥ 0.22.5, wie `advanced-delegation`):

- `name` = `reqogniloom`, `display_name` = „ReqogniLoom", `summary`
- `task_parameters(config)` → `{option: {type: string, enum: [<Rollen>], description}}`
- `description(config)`
- `route_task(task, config)` → Route (`provider`/`model`/`base_url`/… + `label`) oder `{}` für die Elternroute

Die **Optionen sind unsere Agentenrollen**, nicht beliebige Modelle:

| Option | Rolle (aus `docs/agent-templates/`) |
|---|---|
| `requirements` | needs erfassen, Requirements ableiten/zerlegen |
| `architect` | Architektur, ICD, Zerlegung |
| `tester` | Testfälle/-pläne ableiten, Läufe berichten |
| `risk` | Risiken aus Architektur/Betrieb |
| `ccb` | ADRs, Issues, Change Requests, Baselines |
| `support` | Befunde klassifizieren und Issues filed |

Konfiguration (Hermes-eigenes `config.yaml`):

```yaml
delegation:
  backend: reqogniloom
  backends:
    reqogniloom:
      options:
        - name: tester
          provider: opencode-go
          model: <model>
          # description überschreibt optional den Rollen-Standardtext
      default: requirements
```

Regeln:

- Nur Rollen mit konfigurierter Route erscheinen als Enum (sonst `{}` – kein nutzloses Feld).
- `route_task` macht **kein** Netz-IO; Default ist `settings.default`, sonst `{}`.
- Fehlt das Hermes-Delegation-Seam, wird der Provider übersprungen und **einmal** gewarnt;
  Slash-Command, Hook und Dashboard laden weiter (gleiche Degradation wie `advanced-delegation`).
- Kein Provider-/Model-/Key-Wert wird je Tool-Parameter; nur Name + Beschreibung erreichen das Modell.

### A2. Dynamische Skill-Registrierung

- `ctx.register_skill(name, path, description)` für jedes kanonische Skill aus
  `dist/agent-skills/<name>/SKILL.md`.
- Quellenreihenfolge: `REQOGNILOOM_SKILLS_DIR` → `~/.hermes/skills/reqogniloom` (Installer-Ziel)
  → `<repo>/dist/agent-skills` (Checkout/Symlink-Install).
- **Keine neue Kopie**: registriert wird genau die Datei, die der Installer ohnehin pflegt.
- Ein kaputtes Skill darf das Plugin nicht kippen (try/except je Skill, Warnung).
- Ohne `register_skill` im Host: still überspringen.

### A3. Slash-Command-Erweiterung (zurückgestellt)

`/reqogniloom delegation [status]` zeigt Backend-Modus, konfigurierte Rollen-Routen
(nur Namen/Beschreibungen) und ob das Seam verfügbar ist. Keine Schreiboperation in v1.
**Zurückgestellt:** der Slash-Handler hat keinen Zugriff auf die Hermes-`config.yaml`; ein
Status-Kommando bräuchte erst `ctx.register_cli_command` mit Host-Config-Zugriff. A1/A2 sind
davon unabhängig umgesetzt.

### A4. Tests (Hermes-Plugin-Suite)

- Rollen-Katalog: nur konfigurierte Rollen im Enum; Beschreibungen lesbar.
- `route_task`: gewählte Option, Default, unbekannte Option → `{}`; nie Credentials im Rückgabewert.
- `register`: ohne `register_delegation_provider`/`register_skill` kein Fehler; mit Fake-ctx
  genau die erwarteten Aufrufe.
- Skill-Registrierung: Temp-Skills-Verzeichnis, Frontmatter-Name/Beschreibung, defekte Datei wird
  übersprungen.

## Paket B – Fachliches Dashboard in die neue Web/Desktop-UI

### B0. Inventar (vor dem Port) — Ergebnis 2026-12-14

Der Tab ist bereits weiter als angenommen (`dashboard/dist/index.js`, 2492 Zeilen, buildless):

| Alt (`integrations/hermes-plugin/reqogniloom/src`) | Neu (`dashboard/dist/index.js`) | Rest |
|---|---|---|
| `ConnectScreen` (Server-URL/Key) | `ServersPanel` mit Multi-Server-Registry, Health, Write-Gate | keiner (Alt-Felder nur abgleichen) |
| `RequirementsList` / `RequirementDetail` / `RequirementForm` | Artefaktliste + schema-getriebene `CreateFlow`/`LinkFlow`-Formulare, Tool-Konsole über den gesamten MCP-Katalog | Detail-Traceability-Panel prüfen |
| `InterviewListView` / `InterviewFormView` | Interview-Tabelle + `InterviewPanel` (chat, formalize, abandon) | Listendetail-Parität |
| `ReqogniLoomPanel` (Shell, Statusbar) | Tab-Shell (Read / Write / Tools / Servers / Admin) | Statusbar entfällt im Web-Tab |
| Review/Write-Bestätigung | `ReviewQueue` + Bestätigungs-Token in `plugin_api.py` | keiner |

Damit ist B **kein großer Port**, sondern ein Diff-Abgleich plus Ablösung des Alt-Panels.
Die Slices reduzieren sich auf:

### B1. Interview-Parität
Felder der Alt-Formulare gegen den `InterviewPanel` abgleichen (fehlende Felder ergänzen),
Tabelle und Chat auf denselben Datenstand bringen.

### B2. Requirement-Detail
Traceability-/Kommentar-Panel im Tab prüfen und ggf. ergänzen; die Formulare bleiben
schema-getrieben (keine handgeschriebenen Felder).

### B3. Server/Connect-Abgleich
Alt-Panel-Felder gegen `ServersPanel` abgleichen, doppelten Registry-Code vermeiden.

### B4. Alt-Panel ablösen
`integrations/hermes-plugin` als deprecated markieren (README), sobald B1–B3 abgeglichen sind;
der Tab ist die einzige Web/Desktop-Oberfläche.

### B5. Technische Entscheidung

Der Tab ist heute buildless (`dist/index.js` handgeschrieben). Für den Port wird ein
Vite-Build wie im Alt-Panel empfohlen (TypeScript + vorhandene `uiKit`-Muster), Ausgabe bleibt
`dashboard/dist/index.js` + `style.css`, Manifest unverändert. Fallback: weiterhin Plain-JS,
falls der Hermes-Dashboard-Host keinen ES-Modul-Bundle erlaubt (im Plan zu prüfen).

## Paket C – System weites Zuhören (Server, Dashboard und alle Clients)

### C0. Ist-Zustand

| Ebene | Zustand |
|---|---|
| Server | `POST /api/v1/suggestions/capture/` (`CaptureService`), Workspace-Schalter `capture.enabled`, `capture_enabled` am API-Key, Suggestion-Inbox |
| Clients | vier Relays teilen `~/.reqogniloom/listen` (oder Repo-Scope); Hooks: Hermes `pre_llm_call`, OpenCode `chat.message`/`session.hook("prompt")`, Claude-Code-Hooks, Antigravity-Hook |
| Dashboard-Tab | **keine** Zuhör-Oberfläche; der lokale Schalter ist nur per CLI erreichbar |

### C1. Zuhör-Karte im Dashboard-Tab

`dashboard/plugin_api.py` (läuft im Hermes-Dashboard, importiert bereits `reqogniloom_listen`):

- `GET /listen` → `{local_switch, scope, state_dir, workspace_id, server_switch, queue, captured, failed, last_success, last_error, api_key_capture_right}`
- `POST /listen` → `{action: "on" | "off", workspace_id?}`; schreibt über dieselben Funktionen wie die CLI (`save_switch`, `clear_pending`), unbekannte Action = 400.
- UI im Tab (Read-Ansicht): Checkbox/Schalter, Scope-Pfad, Queue-Zähler, Server-Schalter (ON/OFF/UNKNOWN), letzter Fehler und der Hinweis „beide Schalter an + Key mit `capture`-Recht".
- **Grenze, ehrlich beschrieben:** der lokale Schalter gilt für die Maschine, auf der der Dashboard-Host läuft. Ist der Client ein anderer Rechner, zeigt die Karte nur den Status (read-only) und den CLI-Hinweis.

### C2. Server-Schalter sichtbar machen

Die Karte zeigt `capture.enabled` des aktiven Workspace und verlinkt (wo vorhanden) auf die Haupt-UI-Sektion; kein neuer Server-Endpunkt nötig – die Preference-API existiert.

### C3. Tests

- `plugin_api`: `GET /listen` (isolierter `REQNILOOM_LISTEN_DIR`), `POST on/off` schreibt die Datei, unbekannte Action 400, kein Key im Response.
- Dashboard-Stub-Test (`plugin_ui_smoke.mjs`) für die gerenderte Karte.

## Paket D – Alle Artefakt-Typen im Capture

### D0. Definition

Maßstab ist die Registry, nicht ein Wunsch: `persistence.artifact_backing.ARTIFACT_TYPE_MODELS` (16 Artifact-gebundene Typen) plus die Workflow-Typen ohne eigene Tabelle. Jeder Typ ist entweder **Capture-Create-Typ** oder **dokumentiert ausgeschlossen**, und ein Test (`test_capture_type_coverage`) hält die Matrix gegen die Registry aktuell – ein neuer Artefakt-Typ kann dann nicht still fehlen.

| Typ | heute | Ziel |
|---|---|---|
| Requirement, StakeholderNeed, ArchitectureElement, TestCase, Adr, Risk, Issue, ChangeRequest, Goal, TestPlan | ✅ Create-Adapter | bleibt |
| GlossaryTerm | Adapter vorhanden, **nicht** in `CAPTURE_CREATE_TYPES` | D1: aufnehmen – der Prompt erzeugt es nur für **explizit definierte** Begriffe (#2484) |
| MainGoal | ✗ | D2: `create_manual(workspace_id, content)`; kein Ziel-Kontext, workspace-weit |
| Document | ✗ | D3: `kind` ist Pflicht – aus der Aussage ableiten (Spec/Plan/Concept/Guide/AuditReport/Review/Conclusion), sonst `Concept`; `body` aus der Aussage |
| Icd | ✗ | D4: nur wenn **zwei Architektur-Elemente** aus der Aussage (oder per Titel-Match) auflösbar sind; sonst bleibt der Vorschlag mit Begründung in der Inbox, statt still zu verpuffen |
| WorkItem | ✗ | D5: nur mit auflösbarem Dokument (`document_id`); sonst nicht anbieten |
| Diagram | ✗ | ausgeschlossen: ein Gesprächsbeitrag trägt keine Zeichen-Payload (Canvas/Mermaid-Baum); Diagramme entstehen im UI |
| Interview | ✗ | ausgeschlossen: eine Sitzung, kein Inhalt eines Beitrags |
| TraceLink | ✗ | ausgeschlossen: eine Beziehung, kein Artefakt (entsteht über `traceability.create_link`) |
| Baseline, TestRun, Milestone | ✗ | ausgeschlossen: keine Artifact-gebundenen Inhalts-Typen (Baseline = Snapshot, TestRun = Lauf, Milestone = Planungsobjekt) |

### D1. GlossaryTerm aufnehmen
`CAPTURE_CREATE_TYPES`/`_CAPTURE_CONTEXT_TYPES` ergänzen; Prompt-Regel „nur bei Definition" bleibt; Test: „X nennen wir Y, weil …" erzeugt genau einen Vorschlag, ein bloßes Substantiv keinen.

### D2. MainGoal
Adapter `_main_goal` über `MainGoalService.create_manual`; `allowed_fields_for` aus der Signatur; Kontext-Typ nur workspace-weit (kein `target_artifact_id`).

### D3. Document
Adapter `_document` über `DocumentService.create_document`; Pflichtfeld `kind` im Prompt; `body` = Aussage, `title` verbatim. Ohne `kind` wird ein Vorschlag nicht erzeugt (Validierungsfehler statt `null`-Zeile, Lehre aus #2487).

### D4. Icd
Eigener Adapter: erwartet `source_element_title`/`target_element_title` (oder IDs) und löst sie über die Architektur-Suche auf. Zwei nicht auflösbare Endpunkte ⇒ kein Create; der Vorschlag wird mit `reason` abgelehnt und bleibt in der Inbox sichtbar. Kein Platzhalter-Paar.

### D5. WorkItem
Nur wenn ein Dokument im Beitrag genannt und auflösbar ist; Adapter über `WorkItemService.create_work_item`.

### D6. Drift-Guard
`test_capture_type_coverage.py`: `CAPTURE_CREATE_TYPES | documented_exclusions == ARTIFACT_TYPE_MODELS.keys()`; jede Ausnahme hat eine Begründung im Test.

## Risiken / Abhängigkeiten

- `agent.delegation_provider` existiert erst ab Hermes 0.22.5 → harte Degradation, kein
  `requires_hermes`-Zwang (unser Plugin hat auch Funktionen ohne das Seam).
- Delegations-Provider wählen nur Modelle/Profile – sie können dem Subagenten **keine** Skills
  oder Prompts injizieren. Die Beschreibung darf das nicht versprechen.
- Dashboard-Port braucht einen realen Hermes-Host zum Abnehmen; der Tab ist heute nur per Unit-Test
  und Stub-Host geprüft.
- Icd/WorkItem hängen an fremden Ziel-IDs: lieber ein sichtbarer Inbox-Eintrag mit Begründung als ein
  falsch verknüpftes Artefakt.
- Der lokale Listen-Schalter gehört zu einer Maschine; ein Web-Dashboard auf einem anderen Host darf
  ihn nicht fernsteuern (read-only statt falschem Schalter).

## Definition of Done

- A: Provider + Skill-Registrierung + Tests grün, `plugin.yaml`-Beschreibung aktualisiert,
  CHANGELOG-Eintrag, Doku in `integrations/hermes-agent-plugin/README.md`.
- B: Inventar vollständig, B1–B4 als Slices gemerged, Alt-Panel als deprecated markiert.
