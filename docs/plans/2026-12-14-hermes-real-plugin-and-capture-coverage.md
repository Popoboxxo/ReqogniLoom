---
type: PLAN
scope: hermes-plugin-and-capture
status: in_progress
date: 2026-12-14
author_agent: orchestrator
---
# Hermes als echtes ReqogniLoom-Plugin und vollständige Capture-Typ-Abdeckung (A–D)

## Ziel

Statt Agenten-Definitionen in ein Hermes-Profil zu **kopieren** („Copy-Agent"), liefert das
ReqogniLoom-Plugin seine Fähigkeiten **dynamisch über die Hermes-Plugin-API** aus – so wie
`advanced-delegation` der NousResearch-Plugins es vormacht:

- `ctx.register_delegation_provider(...)` – eine eigene `delegation.backend`-Art
- `ctx.register_skill(...)` – Skills direkt aus dem Plugin, ohne zweite Kopie im Profil
- `ctx.register_command(...)` / `ctx.register_cli_command(...)` – sichtbare Bedienung
- der bestehende `pre_llm_call`-Hook – Zuhören wie beim OpenCode-Plugin

Danach: **B** gleicht das fachliche Dashboard mit der neuen Web/Desktop-UI ab, **C** macht das
Zuhören vom Dashboard aus bedienbar, **D** schließt die Artefakt-Typ-Lücke im Capture.

## Status je Paket

| Paket | Stand |
|---|---|
| A | **umgesetzt** (A1, A2, A4) mit PR #2497; A3 zurückgestellt |
| B | **B1–B4 umgesetzt** (Interview-Start/-Antwort, Artefakt-Browser mit Paging/Kommentaren/Traces, Server-Abgleich dokumentiert, Alt-Panel deprecated); O1 entschieden: kein Build |
| C | **umgesetzt** (C1–C3: Listen-Karte im Tab, Server-Schalter, Tests) |
| D | **vollständig umgesetzt** (D1–D6: GlossaryTerm, MainGoal, Document, Icd, WorkItem, Drift-Guard) |

---

## Paket A – Delegation-Provider + dynamische Skills

### A1. Delegation-Provider `reqogniloom` (umgesetzt)

Vertrag (Hermes ≥ 0.22.5, Muster `advanced-delegation`): `name`, `display_name`, `summary`,
`task_parameters(config)` → `{option: {type: string, enum, description}}`, `description(config)`,
`route_task(task, config)` → Route (`provider`/`model`/`base_url`/… + `label`) oder `{}`.

Der Rollen-Katalog ist ein **eigener Katalog** des Plugins, der auf die Agenten-Templates zeigt:

| Option | Zweck | Nächstes Template |
|---|---|---|
| `requirements` | Bedarf erfassen, Requirements ableiten/zerlegen | `requirements-architecture-manager` |
| `architect` | Architektur, ICD, Zerlegung | (kein eigenes Template – Architekturarbeit teilen sich requirements-architecture-manager und quality-auditor) |
| `tester` | Testfälle/-pläne ableiten, Läufe berichten | `test-engineer` |
| `risk` | Risiken aus Architektur/Betrieb | `risk-analyst` |
| `ccb` | ADRs, Issues, Change Requests, Baselines | `change-manager` |
| `support` | Befunde klassifizieren, Issues filed | `reqogniloom-support` |

**Lücke:** `quality-auditor` (Audit) und `document-steward` (Dokumentprojektion) haben keine
Rolle im Katalog; `architect` hat kein eigenes Template. Offen, ob der Katalog erweitert oder
das Mapping dokumentiert bleibt.

Konfiguration:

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

### A2. Dynamische Skill-Registrierung (umgesetzt, korrigiert)

- `ctx.register_skill(name, path, description)` für jedes kanonische Skill aus
  `dist/agent-skills/<name>/SKILL.md`.
- Quellenreihenfolge: `REQOGNILOOM_SKILLS_DIR` → `<repo>/dist/agent-skills` (Checkout/Symlink-Install).
- **Bewusst nicht** `~/.hermes/skills`: Der Installer legt die Skills flach neben alle anderen
  Hermes-Skills, und der Host lädt dieses Verzeichnis selbst – eine erneute Registrierung würde
  sie duplizieren (und fremde Nutzer-Skills mitnehmen). Ein Standalone-Install ohne Repo hat
  daher nichts zu registrieren; das Laden durch den Host bleibt.
- **Keine neue Kopie**: registriert wird die kanonische Staging-Datei, keine zweite Ablage.
- Ein kaputtes Skill darf das Plugin nicht kippen (try/except je Skill, Warnung).
- Ohne `register_skill` im Host: still überspringen.

### A3. Slash-Command-Erweiterung (zurückgestellt)

`/reqogniloom delegation [status]` soll Backend-Modus, konfigurierte Rollen-Routen (nur
Namen/Beschreibungen) und die Seam-Verfügbarkeit zeigen.
**Zurückgestellt:** Der Handler bekommt kein Config-Objekt; die `config.yaml` zu lesen wäre
möglich (er liest bereits Dateien unter `HERMES_HOME`), wird aber bewusst nicht getan. Ein
sauberer Status bräuchte `ctx.register_cli_command` mit Host-Config-Zugriff.

### A4. Tests (umgesetzt)

- Rollen-Katalog: nur konfigurierte Rollen im Enum; Beschreibungen lesbar.
- `route_task`: gewählte Option, Default, unbekannte Option → `{}`; nie Credentials im Rückgabewert.
- `register`: ohne `register_delegation_provider`/`register_skill` kein Fehler; mit Fake-ctx
  genau die erwarteten Aufrufe.
- Skill-Registrierung: Temp-Skills-Verzeichnis, Frontmatter-Name/Beschreibung, defekte Datei wird
  übersprungen.

---

## Paket B – Fachliches Dashboard in die neue Web/Desktop-UI

### B0. Inventar (erledigt 2026-12-14)

Der Tab (`dashboard/dist/index.js`, 2492 Zeilen, **buildless** Plain-JS) hat die Views
**Overview / Write / Tools / Servers / Admin** und die Komponenten `StatCard`, `SchemaForm`,
`ConfirmPanel`, `ResultPanel`, `ToolConsole`, `CreateFlow`, `LinkFlow`, `ReviewQueue`,
`MemoryPanel`, `InterviewPanel`, `BaselinePanel`, `ServersPanel`, `AdminPanel`.

| Alt (`integrations/hermes-plugin/reqogniloom/src`) | Neu (`dashboard/dist/index.js`) | Rest |
|---|---|---|
| `ConnectScreen` (Server-URL/Key) | `ServersPanel` (Multi-Server, Health, Write-Gate) | Alt-Felder abgleichen |
| `RequirementsList` | `ArtifactBrowser`-Suche (B2, erste Scheibe) | Paging/Traceability |
| `RequirementDetail` | typ-spezifisches Detail im `ArtifactBrowser` | Kommentar-/Traceability-Panel |
| `RequirementForm` | `CreateFlow`/`LinkFlow` + `SchemaForm` | Feldabgleich |
| `InterviewListView` / `InterviewFormView` | Interview-Tabelle + `InterviewPanel` (chat, formalize, abandon) | B1 |
| `ReqogniLoomPanel` (Shell, Statusbar) | Tab-Shell | Statusbar entfällt im Web-Tab |
| Review/Write-Bestätigung | `ReviewQueue` + Bestätigungs-Token in `plugin_api.py` | keiner |

Der Tab ist also **kein vollständiger Ersatz**: Artefaktliste und -detail fehlen. „Kein großer
Port" gilt damit nicht mehr für B2.

### B1. Interview-Parität (umgesetzt)
`InterviewPanel` bietet zusätzlich Interview-Start (Typauswahl, expliziter Workspace) und das
Antworten auf ein Protokollfeld – vorher nur Chat/Formalize/Abandon.

### B2. Artefaktliste und -detail (umgesetzt)
`ArtifactBrowser` in der Overview: Suche über `artifact.search` mit **Paging** („Load more",
Dedupe über die Seiten), Detail über den typ-spezifischen Read-Tool (16 Typen, Fallback
`artifact.get_tree`) plus **Kommentar- und Trace-Panel** (`comment.list` / `traceability.query`
auf der im Detail veröffentlichten Artifact-ID). Die Tool-Namen prüft `plugin_ui_smoke.mjs`
gegen das Manifest (46 Namen).

### B3. Server/Connect-Abgleich (umgesetzt, dokumentiert)
`ServersPanel` ist eine Obermenge des Alt-`ConnectScreen` (Multi-Server, Health, Keys,
Aktivierung, Write-Gate); kein doppelter Registry-Code – der Tab nutzt `reqogniloom_registry` gemeinsam
mit dem Slash-Command.

### B4. Alt-Panel ablösen (Dokumentation umgesetzt, Entfernung offen)
Das Panel-README ist als deprecated markiert (Verweis auf den Dashboard-Tab). Die Entfernung bleibt
eine eigene Entscheidung, weil `scripts/clients/install.sh`, CI-Jobs, Dependabot,
`scripts/check_plugin_packages.py` und `clients/registry.yaml` das Paket referenzieren.

### O1. Entscheidung: kein Build-Schritt für den Tab (2026-12-15)

Entschieden: **Option 1 – Plain-JS bleibt.** Begründung:

- `dashboard/dist/index.js` ist heute Quelle (keine Build-Konfiguration), von `node --check`, dem
  UI-Smoke-Test und dem Manifest geprüft; ein Vite/TS-Umzug wäre eine Neufassung von ~2700 Zeilen,
  kein Refactoring.
- Ein Build macht `dist/index.js` zum generierten Artefakt: Regeneration, Drift-Check, CI-Job,
  `.gitignore`-Regeln und die Registry-Doku („no build step") müssten mitziehen – ein eigenes
  Arbeitspaket ohne funktionalen Gewinn für den Host.
- Der Host lädt einen fertigen Bundle; Plain-JS erfüllt das.

Wiederaufnahme nur, wenn der Tab TypeScript braucht (z. B. wegen geteilter Typen mit `plugin_api.py`).
Bis dahin editieren B-Slices die Datei direkt.

---

## Paket C – System weites Zuhören (Server, Dashboard und alle Clients)

### C0. Ist-Zustand

| Ebene | Zustand |
|---|---|
| Server | `POST /api/v1/suggestions/capture/` (`CaptureService`), Workspace-Schalter `capture.enabled`, `capture_enabled` am API-Key, Suggestion-Inbox |
| Clients | vier Relays teilen `~/.reqogniloom/listen` (oder Repo-Scope); Hooks: Hermes `pre_llm_call`, OpenCode `chat.message`/`session.hook("prompt")`, Claude-Code-Hooks, Antigravity-Hook |
| Dashboard-Tab | **keine** Zuhör-Oberfläche; der lokale Schalter ist nur per CLI erreichbar |

### C1. Zuhör-Karte im Dashboard-Tab

`dashboard/plugin_api.py` (die `reqogniloom_listen`-Importe müssen ergänzt werden – die Datei
importiert heute nur Registry, Tools und Client):

- `GET /listen` → `{local_switch, scope, state_dir, workspace_id, server_switch, queue, captured, failed, last_success, last_error}`
- `POST /listen` → `{action: "on" | "off", workspace_id}`; `on` **verlangt** eine explizite
  `workspace_id` (wie die CLI – Capture rät nie ein Ziel), `off` ignoriert sie. Schreibt über
  `save_switch`/`clear_pending`, unbekannte Action = 400.
- **Autorisation:** Die Plugin-API hat keine eigene Auth – nur die Host-Dashboard-Session. Da der
  Schalter Nutzernachrichten an den Server sendet, gilt: die Karte ist nur für Rollen mit
  Schreibrecht im Workspace bedienbar (Server prüft die Rolle für den Workspace-Schalter; die
  lokale Datei liegt auf der Host-Maschine). Threat-Model-Kurzfassung (intern): Missbrauch durch
  fremde Dashboard-Nutzer → Host-Auth + Workspace-Rolle; Verlust/Leak der Queue → 7-Tage-Retention,
  `off` löscht Ungesendetes; falsche Maschine → read-only.
- UI in der **Overview**-Ansicht: Schalter, Scope-Pfad, Queue-Zähler, Server-Schalter
  (ON/OFF/UNKNOWN), letzter Fehler und der Hinweis „beide Schalter an + Key mit `capture`-Recht".
- **Grenze, ehrlich beschrieben:** der lokale Schalter gilt für die Maschine, auf der der
  Dashboard-Host läuft. Ist der Client ein anderer Rechner, zeigt die Karte nur den Status
  (read-only) und den CLI-Hinweis.

### C2. Server-Schalter sichtbar machen

Die Karte zeigt `capture.enabled` des aktiven Workspace; ein Verweis auf die Haupt-UI-Sektion
(LLM & Prompts → Zuhören) ersetzt einen doppelten Editor. Kein neuer Server-Endpunkt nötig.

### C3. Tests

- `plugin_api`: `GET /listen` (isolierter `REQNILOOM_LISTEN_DIR`), `POST on/off` schreibt die Datei,
  `on` ohne `workspace_id` = 400, unbekannte Action 400, kein API-Key im Response.
- Dashboard-Stub-Test (`plugin_ui_smoke.mjs`) für die gerenderte Karte.

### C4. Definition of Done

- Karte in der Overview, Routen getestet, Doku im Plugin-README, keine Secrets in der Antwort.
- Auf einem Host ohne erreichbare Listen-Datei degradiert die Karte auf UNKNOWN statt 500.

---

## Paket D – Alle Artefakt-Typen im Capture

### D0. Definition

Maßstab ist die Registry `persistence.artifact_backing.ARTIFACT_TYPE_MODELS` (16 Artifact-gebundene
Typen). Jeder Typ ist entweder **Capture-Create-Typ** oder ein **dokumentierter Gap** in
`CAPTURE_TYPE_GAPS` (Grund + Issue), und der Guard (D6) prüft genau diese Vereinigung. Typen, die
gar keine Artifact-gebundenen Inhalte sind (Interview, TraceLink, Baseline, TestRun, Milestone),
stehen als Prosa darunter – sie werden nicht in die Gleichung gezwungen.

| Typ | heute | Ziel |
|---|---|---|
| Requirement, StakeholderNeed, ArchitectureElement, TestCase, Adr, Risk, Issue, ChangeRequest, Goal, TestPlan | ✅ Create-Adapter | bleibt |
| GlossaryTerm | ✅ seit D1 (PR #2497) | bleiben; Prompt nur für **explizit definierte** Begriffe (#2484) |
| MainGoal | ✅ seit D2 | `create_manual(workspace_id, content, ctx)`; create-only (kein Kontext: der Loader liest title/version) |
| Document | ✅ seit D3 | `kind` ist Pflicht – der Prompt leitet es ab, sonst kein Vorschlag |
| Icd | ✅ seit D4 | Endpunkte per ID/Titel; nicht auflösbar oder mehrdeutig ⇒ Validierungsfehler beim Accept |
| WorkItem | ✅ seit D5 | Dokument per ID/Titel, `kind` und `title` Pflicht |
| Diagram | Gap (dokumentiert, einziger Eintrag in `CAPTURE_TYPE_GAPS`) | ausgeschlossen: ein Gesprächsbeitrag trägt keine Zeichen-Payload; Diagramme entstehen im UI |

Keine Artifact-gebundenen Inhalte: **Interview** (Sitzung), **TraceLink** (Beziehung),
**Baseline** (Snapshot), **TestRun** (Lauf), **Milestone** (Planungsobjekt) – sie entstehen über
eigene Aktionen, nicht als Capture-Vorschlag.

### D1. GlossaryTerm (umgesetzt)
`CAPTURE_CREATE_TYPES` ergänzt; `_CAPTURE_CONTEXT_TYPES` bleibt **unverändert** – GlossaryTerm wird
nie als Kontext geladen, also darf der Prompt es nicht als Update-Ziel anbieten. Der
Regressionstest hält die Prompt-Regel „nur bei Definition" fest.

### D2. MainGoal
Adapter `_main_goal` über `MainGoalService.create_manual(workspace_id=…, content=…, ctx=…)`;
`allowed_fields_for` aus der Signatur. **Create-only** (kein Kontext-Typ): der Kontext-Loader liest
`id/title/version`, `MainGoal` hat aber `content`/`sequence_number`. Zusätzlich gated
`Workspace.goals_enabled` die Anlage – ein Vorschlag in einem Workspace ohne Goals scheitert
sichtbar beim Accept.

### D3. Document
Adapter `_document` über `DocumentService.create_document`; Pflichtfeld `kind`
(Spec/Plan/AuditReport/Review/Conclusion/Concept/Guide) im Prompt; `body` = Aussage,
`title` verbatim. Ohne `kind` wird kein Vorschlag erzeugt (Validierungsfehler statt `null`-Zeile,
Lehre aus #2487).

### D4. Icd (umgesetzt)
Eigener Adapter: erwartet `source_element_id`/`target_element_id` oder
`source_element_title`/`target_element_title` und löst sie über die Architektur-Suche auf (IDs
werden gegen den Workspace geprüft). Die Auflösung läuft **auch beim Capture**
(`resolve_icd_fields`): nicht auflösbar oder mehrdeutig ⇒ das Proposal wird als `invalid`
verworfen, statt die Inbox zu blockieren. Kein Platzhalter-Paar, gleicher Endpunkt beidseitig
abgelehnt.

### D5. WorkItem (umgesetzt)
Dokument per `document_id` oder `document_title` (auch beim Capture aufgelöst, sonst `invalid`);
`kind` und `title` bleiben Pflichtfelder der Signatur – fehlt eines, entsteht kein Vorschlag.

### D6. Drift-Guard
`test_capture_type_coverage.py`: `CAPTURE_CREATE_TYPES | set(CAPTURE_TYPE_GAPS) ==
ARTIFACT_TYPE_MODELS.keys()`, jede Gap mit Begründung, `Diagram` als bewusste Ausnahme. Der Test
existiert noch nicht und wird Teil von D6.

### D7. Definition of Done
- Guard grün; pro neuem Typ ein Capture-Test (Vorschlag entsteht / entsteht bewusst nicht).
- Prompt-Regeln für `kind`, Endpunkt-Auflösung und Dokumentbezug getestet.
- `docs/FEATURE_CATALOG.md` nur regenerieren, wenn eine Route/Entity dazukommt.

---

## Risiken / Abhängigkeiten

- `agent.delegation_provider` erst ab Hermes 0.22.5 → harte Degradation, kein `requires_hermes`-Zwang.
- Delegations-Provider wählen nur Modelle/Profile – sie können Subagenten **keine** Skills oder
  Prompts injizieren.
- `goals_enabled`: MainGoal-/Goal-Vorschläge sind in Workspaces ohne Goal-Feature nicht anlegbar.
- Capture-Grenzen: höchstens 5 Vorschläge und 8000 Zeichen pro Nachricht – Typ-Vielfalt konkurriert
  mit diesen Grenzen.
- Icd/WorkItem hängen an fremden Ziel-IDs: lieber nicht anbieten als falsch verknüpfen.
- Der lokale Listen-Schalter gehört zu einer Maschine; ein Web-Dashboard auf einem anderen Host
  darf ihn nicht fernsteuern (read-only statt falschem Schalter).
- B4/Build-Migration: das Alt-Panel wird heute aktiv ausgeliefert – Ablösung ohne alle
  Berührungspunkte (Installer, CI, Dependabot, Ratchet, Registry-Doku) bricht die Client-Distribution.
- Eine Build-Migration für den Tab macht `dist/index.js` zum generierten Artefakt; ohne
  Drift-Check würde die „generated artifacts are regenerated"-Regel verletzt.

## Definition of Done

- **A:** Provider + Skill-Registrierung + Tests grün, `plugin.yaml` aktualisiert,
  CHANGELOG-Eintrag, README-Abschnitt. (Erledigt; A3 zurückgestellt.)
- **B:** O1 entschieden, B1–B3 als Slices gemerged, B4-Ablöseentscheidung getroffen und alle
  Berührungspunkte behandelt oder dokumentiert.
- **C:** Listen-Karte mit Tests, Autorisation dokumentiert, Degradation auf UNKNOWN.
- **D:** Drift-Guard grün, D2/D3/D4/D5 mit Tests und Prompt-Regeln, Gap-Liste begründet.
