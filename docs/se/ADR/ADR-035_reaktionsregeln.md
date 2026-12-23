---
adr_id: ADR-035
title: "Reaktionsregeln als deklaratives Regelmodell mit expliziter Engine"
status: accepted
date: "2026-12-22"
deciders: [senior-developer, user]
affected_reqs: [REQ-L2-AS-046, REQ-L2-AS-047, REQ-L2-AS-048, REQ-L2-AS-049, REQ-L2-AT-021, REQ-L2-RA-029, REQ-L2-MC-022, REQ-L2-RF-216, REQ-L1-010, REQ-L1-011, REQ-L1-098]
superseded_by: null
---

# ADR-035: Reaktionsregeln als deklaratives Regelmodell mit expliziter Engine

## Kontext

Prozessregeln wie „wenn Attribut `a` geändert wird, berechne `b` und warne
oder sperre" oder „beim Übergang in Zustand X kommentiere das Artefakt" sollen
ohne neues Release konfigurierbar sein, über UI, REST und MCP dasselbe
Verhalten zeigen und Fehländerungen nachvollziehbar halten. Auslöser sind
Attributänderungen (auch beim Anlegen), Workflow-Zustandswechsel und das
Anlegen/Entfernen/Ändern von Trace-Links; Aktionen müssen sich auf das
deklarative Modell begrenzen (Wert setzen, warnen, sperren, kommentieren,
verbundene Items neu rechnen). Ein „Skript in einer Sandbox" wurde ebenso
verworfen wie ein eigener Zeit-Auslöser, ausgehende HTTP-Aktionen, Regel-Import
oder Zustandskategorien.

Zusätzlich ist `Risk.severity` der erste reale Anwendungsfall: das Attribut wird
durch eine Regel berechnet, bleibt aber bewusst manuell überschreibbar (§13
Entscheidung 4+5 der Spec `SPEC-reaction-rules`). Das durchbricht den Vertrag
aus #1707, nach dem `editable="automation"` abweichende Client-Werte ablehnte.

## Alternativen

- **A (gewählt): Deklaratives Regelmodell mit fester Aktionsliste und eigener
  Ausdruckssprache.** Regeln sind als Daten gespeichert (Auslöser, Bedingung,
  Aktionen, Matrizen), die Ausdruckssprache ist ein geschlossener Parser mit
  Längen-/Tiefen-/Termlimits und statisch ableitbaren gelesenen Feldern. Zyklen
  sind schon beim Speichern prüfbar, die UI kann Felder, Funktionen und
  Linktypen vorschlagen. Preis: nur das, was die feste Aktionsliste kann.
- **B (verworfen): Skript in einer Sandbox (z. B. Starlark).** Fast alles wäre
  möglich, aber Zyklen entstehen erst zur Laufzeit, die Sandbox ist ein eigenes
  Sicherheitsrisiko, und ein Admin würde effektiv Code im Container ausführen.
- **C (verworfen): A jetzt, Skripte später als zusätzliche Aktion.** Wäre
  ausbaubar, verschiebt aber die Modellierung der Aktions- und Zyklusgrenzen
  und erhöht den Entwurfsaufwand jetzt ohne konkreten Bedarf.
- **Django-Signale statt einer expliziten Engine (verworfen).** Signale laufen
  unsichtbar außerhalb des sichtbaren Schreibpfads, kennen keinen
  Benutzerkontext und machen das Inventar der Schreibwege und die
  Transaktionsgrenze nicht prüfbar. Die Engine wird daher explizit vom
  Schreibvorgang in derselben Transaktion aufgerufen und liefert nur ein
  `RuleOutcome`; der Aufrufer persistiert.
- **Hook-Registrierung statt Layer-Import (gewählt gegen den einfachen Weg,
  Layer 1 direkt aus Layer 2 zu importieren).** `workflow` und `traceability`
  erhalten Registrierungs-Hooks (`register_transition_hook`,
  `register_link_hook`), die `ApplicationConfig.ready()` verdrahtet. Ein
  direkter Import von `application` aus den Layer-1-Modulen würde die
  Architekturrichtung verletzen und die Importzyklen weiter schließen.

## Entscheidung

Umgesetzt wird Ansatz A mit expliziter Engine, Hook-Registrierung und
deklarativem, mandantengebundenem Modell (`ReactionRule`, `ReactionJob`):

1. **Regelmodell:** `ReactionRule` mit `workspace` (NULL = mandantenweit),
   `key`, `name`, `item_type`, `active`, `order`, `trigger`
   (`attributes_changed` oder `transition`), optionaler `condition`, fester
   Aktionsliste (`set_value`, `warn`, `block`, `add_comment`,
   `recompute_linked`), `matrices`, `version` und `error`. Eine
   Workspace-Regel mit gleichem `key` ersetzt die mandantenweite Regel
   vollständig. Schreibrechte: Workspace-Regel nur Admin genau dieses
   Workspace, mandantenweite Regel nur Mandanten-Admin (strikte
   `is_tenant_admin`-Prüfung, nicht die Rollenvereinigung);
   Lesen Admin/Editor. `effective_rules` ist engine-intern und wird an jeder
   Transportgrenze (REST/MCP) erneut berechtigungs- und fence-geprüft.
2. **Auswertung:** Die Engine läuft explizit im Schreibpfad (typisierte
   Services, generischer Feld-Seam, Workflow-Transition-Hook, Löschpfad), mit
   Re-Entrancy-Schutz je Artefakt und Transaktion, aggregations- und
   querybudgetiert (≤ 3 Aggregationen, ≤ 500 verbundene Zeilen, ≤ 50 Abfragen).
   Sie schreibt nie selbst: `set_value`-Änderungen, Kommentare und
   `manual_overrides` werden vom Aufrufer über das Gateway bzw.
   `CommentService.create_system_comment` persistiert, `recompute_linked` und
   Aggregationsaktualisierungen laufen als `ReactionJob` nach Commit.
3. **Freigabe und Notschalter:** `freeze_on_enter` über
   `artifact_freeze.is_released` (fail-closed, Lookup-Fehler ⇒ überspringen)
   schützt freigegebene Items vor `set_value` und Job-Neuberechnung; ein
   globaler Notschalter (`REACTION_RULES_ENABLED`, Default an) schaltet die
   Engine ab. Importe, ReqIF, Attribut-Migration und Baseline-Rollback führen in
   v1 keine Regeln aus (dokumentierte Ausnahmeliste).
4. **Transporte:** REST unter `/api/v1/reaction-rules/` (CRUD, `validate/`,
   `{id}/dry-run/`, `jobs/`, `log/`, Job-Retry/Cancel, `recompute/`,
   `capabilities/`); MCP v1 ist bewusst nur lesend (`reaction_rule.list/get`).
   Der Probelauf speichert nichts und zeigt nur Werte, die der Aufrufer lesen
   darf. Warnungen sind ein additiver Top-Level-Schlüssel `warnings` in
   Schreibantworten.
5. **`Risk.severity`:** wird als mandantenweite Regel geliefert (gleiche Matrix
   wie `score_to_severity`). Abweichende Client-Werte werden als akzeptierte
   manuelle Overrides (`manual` in `Artifact.manual_overrides`) behandelt und
   nicht mehr abgelehnt; `Risk.severity` wird nullable, um „nicht bewertet"
   abzubilden. Das ist der bewusst gebrochene Vertrag aus #1707.

## Konsequenzen

- **Positiv:** Regeln sind ohne Release konfigurierbar, statisch auf Zyklen
  prüfbar und über UI/REST/MCP mit denselben Berechtigungsgrenzen nutzbar.
  Werteänderungen sind über Version/Historie und Regelprotokoll (aus dem
  Audit-Log) nachvollziehbar; der Notschalter und „Regeln jetzt nachrechnen"
  bieten einen Rückweg. Explizite Engine und Hooks halten die Schreibwege
  inventarisierbar und die Layer-Grenzen sauber.
- **Positiv:** `Risk.severity` folgt derselben Mechanik wie jede andere
  berechnete Eigenschaft; manuelle Overrides bleiben möglich und sind als
  solche markiert.
- **Negativ (bewusster Vertragsbruch #1707):** Ein abweichender
  `Risk.severity`-Wert über REST/MCP wird nicht mehr mit
  `editable="automation"` abgelehnt, sondern als manueller Override übernommen;
  `Risk.severity` ist nullable. Bestehende Clients/Tests, die die alte
  Ablehnung erwarten, müssen angepasst werden (Release-Note).
- **Folgen des Nullable-Schnitts (SPEC 7.4, A-04/A-05):** `Risk.severity`
  leer bedeutet „nicht bewertet"; es gibt keinen stillen `low`-Default mehr.
  Bei der Einführung bleiben vorhandene Werte erhalten, von der Matrix
  abweichende werden zusätzlich in `Artifact.manual_overrides` geführt — damit
  endet deren automatische Neuberechnung. Ein matrixkonformer Client-Wert gilt
  als berechnet, ein abweichender als manuell (ohne Begründungspflicht).
  Lesestellen behandeln die leere Severity bewusst: SE-Metriken führen sie als
  eigenen `unassessed`-Eimer (nie als `low`), Exporte schreiben eine leere
  Zelle, die Severity-Abfrage kann sie explizit selektieren, Sortierung folgt
  der PostgreSQL-NULL-Ordnung. `editable="automation"` bleibt als Fehlerform
  für alle übrigen, nicht überschreibbaren Regeln bestehen.
- **Negativ / akzeptiertes Restrisiko:** Regeln rechnen über alle Items des
  Workspace unabhängig vom lesenden Aufrufer. Berechnete Werte (auch
  Aggregationen) sind für jeden Leser des Ziel-Items sichtbar; der Probelauf
  zeigt nur, was der Aufrufer lesen darf, und der Regel-Editor weist auf diese
  Sichtbarkeit hin. Die statische Zyklusprüfung ist eine Obermenge
  (Fehlalarme möglich); die Laufzeit-Schleifenerkennung bleibt maßgeblich.
- **Negativ:** Frühere Versionsstände ohne die gemeinsame Feldquelle bleiben
  lückenhaft; ein Diff zeigt fehlende Felder einmalig als `added`. Neue
  MCP-Tools, Feature-Katalog und Tool-Manifest müssen über die Drift-Gates
  gepflegt werden.
