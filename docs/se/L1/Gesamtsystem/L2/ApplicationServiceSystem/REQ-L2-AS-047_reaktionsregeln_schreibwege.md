---
type: REQ
scope: REQ-L2-AS-047
status: Proposed
date: 2026-12-22
author_agent: se-requirements
spec: docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md
spec_id: SPEC-reaction-rules
sources:
  - docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md
  - docs/superpowers/plans/2026-12-22-reaktionsregeln.md
open_adrs: [ADR-035]
---

# REQ-L2-AS-047: Reaktionsregeln — Ausführung auf Schreib- und Workflow-Pfaden, berechnete Attribute und Warnungen

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-009, REQ-L1-011 (mitwirkend), REQ-L1-025 (mitwirkend)
**Verifikationsmethode:** Unit-, Integrations- und Vertragstests (pytest) für alle Typen, Schreibwege, Aktionen, Freeze-Verhalten, Notschalter und Warn-Envelope.
**Remarks:** L1-Lücke: keine eigene L1-Anforderung für Reaktionsregeln; nächster Parent ist REQ-L1-009. Spec-Quelle: SPEC-reaction-rules §4.1, §4.3, §4.6, §4.7, §6.3–6.4, AC-01, AC-06…AC-10, AC-17, AC-18, AC-21.

## Beschreibung

Die Regel-Engine MUSS innerhalb derselben Transaktion des auslösenden Schreibvorgangs explizit aufgerufen werden (keine impliziten Django-Signale). Sie ist an allen produktiven Schreibwegen für Kern- und `custom_fields` angeschlossen: an den typisierten Create-/Update-Services, an den generischen Feldaktualisierungs-Seam, an Workflow-Übergänge (`transition`, `outdate`, `reactivate`) und an den Löschpfad (Einreihen der Aggregations-Neuberechnung vor dem Löschen). Ruft ein typisierter Service intern den generischen Seam auf, läuft die Engine je Artefakt und Transaktion genau einmal. Schreibwege, die keine Regeln ausführen, sind als Ausnahmeliste zu führen: CSV-Import, ReqIF-Import, Attribut-Migration und Baseline-Rollback. `bulk_update` führt Regeln wie normale Schreibvorgänge aus; bei `block` scheitert nur das betroffene Item. Ein nicht gelisteter, nicht angeschlossener Schreiber lässt den Vertragstest scheitern.

`attributes_changed`-Regeln laufen in Abhängigkeitsreihenfolge, `transition`-Regeln in der eingestellten Reihenfolge. Berechnete Werte werden in derselben Version wie die auslösende Änderung persistiert; die Versionshistorie nennt die Regel. Die Engine persistiert nicht selbst, sondern liefert ein Ergebnis (`changes`, `warnings`, `comments`); der Aufrufer schreibt über das Gateway. Ein Probelauf (`dry_run`) berechnet dasselbe Ergebnis ohne zu persistieren.

Aktionen wirken wie folgt: `set_value` setzt ein berechnetes Attribut. Nicht überschreibbare berechnete Attribute sind in der UI schreibgeschützt; ein abweichender Wert über REST oder MCP wird mit der vorhandenen Ablehnung für `editable="automation"` zurückgewiesen. Überschreibbare berechnete Attribute behalten einen manuellen Wert; die Herkunft `manual` wird am Artefakt in `manual_overrides` vermerkt, und „Zurück auf berechnet" setzt den berechneten Wert neu. Bei Goal und MainGoal, die je Version ein neues Artefakt anlegen, wird `manual_overrides` in die neue Version übernommen. `warn` liefert die Warnung in der Schreibantwort; `block` bricht den Schreibvorgang mit HTTP 400 `RULE_BLOCKED` unter Nennung des Regelnamens ab, ohne etwas zu speichern; `add_comment` legt in derselben Transaktion über einen System-Kommentarpfad einen Kommentar mit `author = NULL` und `rule_key` an (höchstens ein offener Kommentar je Regel und Item), auch an freigegebenen Items.

Ein Item gilt als freigegeben, wenn sein aktueller Workflow-Zustand `state_meta.freeze_on_enter` trägt. `set_value`-Regeln und Job-Neuberechnungen überspringen freigegebene Items unverändert; im Job erscheint das Item als übersprungen mit Kommentar „Neuberechnung nötig". Ein Lookup-Fehler bei der Freigabeprüfung wird fail-closed behandelt (Item überspringen, nie schreiben) und als Warnung `RULE_FREEZE_LOOKUP_FAILED` gemeldet. Kommentare sind an freigegebenen Items zulässig.

Der Notschalter `REACTION_RULES_ENABLED` (Standard: an) schaltet die gesamte Engine ab. Bei ausgeschaltetem Schalter erfolgt keine Regelauswertung; das Abschalten und jedes Überspringen wird pro Prozessstart und je Job sichtbar protokolliert. Ein Fehler beim Lesen der Regeln ist fail-open für den Schreibvorgang (Warnung `RULE_LOOKUP_FAILED`). Import-Ergebnisse weisen darauf hin, dass Regeln nicht ausgeführt wurden, und bieten die Neuberechnung an.

Schreibantworten von Create, Update und Transition tragen in REST und MCP einen additiven Top-Level-Schlüssel `warnings` in der Form `[{code, detail, rule}]`, der nur vorhanden ist, wenn die Liste nicht leer ist. Er ist write-only (nie in GET-Antworten) und in OpenAPI über eigene Antwort-Serializer dokumentiert; die übrige Antwortform der Entität bleibt unverändert.

## Akzeptanzkriterien

- [ ] Jeder produktive Schreiber aus dem Schreibweg-Inventar (Typ × REST/MCP × Create/Update/Transition/Delete) führt die Engine aus oder steht mit Begründung auf der Ausnahmeliste; ein nicht gelisteter, nicht angeschlossener Schreiber lässt den Vertragstest scheitern.
- [ ] `bulk_update` mit einer `block`-Regel lässt nur das betroffene Item scheitern; die übrigen Items werden gespeichert.
- [ ] Eine Regel „bei Änderung von `a` setze `b`" setzt `b` in genau einer neuen Version; die Historie nennt die Regel; eine Kette `a→b→c` läuft in Abhängigkeitsreihenfolge; ein erneuter interner Aufruf des generischen Seams führt die Engine nicht doppelt aus.
- [ ] Ein nicht überschreibbares berechnetes Attribut weist einen abweichenden Wert über REST/MCP mit der vorhandenen `editable="automation"`-Fehlerform ab; ein überschreibbares Attribut behält den manuellen Wert und führt das Feld in `manual_overrides`; „Zurück auf berechnet" rechnet neu; eine neue Goal-/MainGoal-Version übernimmt `manual_overrides`.
- [ ] Eine `block`-Regel bricht den Write mit HTTP 400 `RULE_BLOCKED` und Regelname ab, die Datenbank bleibt unverändert; `warn` erscheint als `{code, detail, rule}` in `warnings`; zweimaliges Auslösen von `add_comment` erzeugt genau einen offenen Kommentar mit `author = NULL` und `rule_key`.
- [ ] Bei einem freigegebenen Item (`state_meta.freeze_on_enter`) ändert `set_value` nichts und eine Job-Neuberechnung markiert es als übersprungen mit Kommentar „Neuberechnung nötig"; ein Lookup-Fehler schreibt nie und erzeugt `RULE_FREEZE_LOOKUP_FAILED`; ein Kommentar an einem freigegebenen Item ist zulässig.
- [ ] `dry_run` liefert Änderungen, Warnungen und Kommentare ohne zu persistieren.
- [ ] GET-Antworten enthalten kein Feld `warnings`; Create-/Update-/Transition-Antworten ohne Warnung enthalten den Schlüssel nicht; mit Warnung enthalten sie den additiven Schlüssel; OpenAPI dokumentiert `warnings` nur an den Schreibaktionen.
- [ ] Bei `REACTION_RULES_ENABLED = False` erfolgt keine Regelauswertung und ein sichtbarer Protokolleintrag wird geschrieben; ein Regel-Lesefehler lässt den Write mit Warnung `RULE_LOOKUP_FAILED` zu; ein Import-Ergebnis nennt „Regeln nicht ausgeführt" und bietet die Neuberechnung an.
