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

## Risiken / Abhängigkeiten

- `agent.delegation_provider` existiert erst ab Hermes 0.22.5 → harte Degradation, kein
  `requires_hermes`-Zwang (unser Plugin hat auch Funktionen ohne das Seam).
- Delegations-Provider wählen nur Modelle/Profile – sie können dem Subagenten **keine** Skills
  oder Prompts injizieren. Die Beschreibung darf das nicht versprechen.
- Dashboard-Port braucht einen realen Hermes-Host zum Abnehmen; der Tab ist heute nur per Unit-Test
  und Stub-Host geprüft.

## Definition of Done

- A: Provider + Skill-Registrierung + Tests grün, `plugin.yaml`-Beschreibung aktualisiert,
  CHANGELOG-Eintrag, Doku in `integrations/hermes-agent-plugin/README.md`.
- B: Inventar vollständig, B1–B4 als Slices gemerged, Alt-Panel als deprecated markiert.
