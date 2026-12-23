---
type: REQ
scope: REQ-L2-AS-048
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

# REQ-L2-AS-048: Reaktionsregeln — Aggregationen, Reaktionsjobs und Ressourcenbudget

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-009, REQ-L1-097 (mitwirkend), REQ-L1-099 (mitwirkend)
**Verifikationsmethode:** Integrations- und Lasttests (pytest) für Aggregationsaktualisierung, Job-Lebenszyklus, Wiederaufnahme, Parallelität, Schleifenerkennung und Budgetgrenzen.
**Remarks:** L1-Lücke: keine eigene L1-Anforderung für Reaktionsregeln; nächster Parent ist REQ-L1-009. Spec-Quelle: SPEC-reaction-rules §4.2, §4.4, §4.5, §6.5, AC-11…AC-15.

## Beschreibung

Regeln mit `linked(...)`-Aggregationen müssen aktuell bleiben. Sie werden neu berechnet, wenn sich ein gelesenes Feld eines verbundenen Items ändert, ein Link entsteht oder wegfällt (über alle Link-Schreibwege: Anlegen, Ändern, Löschen und Batch-Anlegen/-Löschen) oder ein Item outdated, reaktiviert oder gelöscht wird — jeweils als Job. Die Aktion `recompute_linked` ist für Regeln ohne Aggregation vorgesehen.

Ein Reaktionsjob (`ReactionJob`) trägt Auslöser (Regel, Item, Benutzer), Status `queued|running|succeeded|partial|failed|cancelled`, Zähler für gesamt/geändert/übersprungen/fehlgeschlagen, Fehler je Item, ein Flag `loop_detected` und einen Wiederaufnahme-Cursor. Die Job-Zeile wird inline in der Transaktion des auslösenden Vorgangs angelegt; die asynchrone Ausführung startet nach dem Commit und wird durch einen periodischen Sweeper (≤ 5 s Takt) für liegengebliebene `queued`-Jobs ergänzt. Für dieselbe Regel und dasselbe Item wird kein doppelter wartender Job angelegt. Die Neuberechnung ist idempotent und rechnet immer aus dem aktuellen Stand. Fehlgeschlagene Items können wiederholt werden; wartende Jobs werden sofort abgebrochen, laufende kooperativ je Item. Löschen oder Deaktivieren einer Regel bricht deren wartende und laufende Jobs ab (`cancelled`).

Eine ausgelöste Kette ist auf höchstens 1000 Items begrenzt; darüber endet der Job als `partial` mit Hinweis. Davon getrennt ist „Regeln jetzt nachrechnen": Es verarbeitet den Bestand in Blöcken (Standard 200 Items je Aufgabe) ohne Obergrenze, meldet Fortschritt und setzt nach einem Abbruch oder Fehler am letzten Cursor fort; jedes Item wird genau einmal gerechnet. Beim Schreiben eines Ziel-Items wird die Zeile gesperrt; unter der Sperre entsteht kein Versionskonflikt. Ein Konflikt durch einen Fremdschreiber außerhalb der Sperre wird bis zu dreimal wiederholt, danach als Fehler am Item gemeldet.

Zur Laufzeit gilt die Schleifenerkennung über Items hinweg: `loop_detected` wird nur gesetzt, wenn dasselbe Paar (Item, Regel) auf demselben Pfad erneut vorkommt; Rauten sind erlaubt. Eine Kettentiefe über 10 beendet den Zweig, ein neuer Wert gleich dem alten stoppt die Kette. `loop_detected` wird sichtbar am Job, im Regelprotokoll und in der Job-Liste gemeldet und nie still gekappt.

Für den synchronen Schreibpfad gelten harte Budgets je Regel und Schreibvorgang: Ausdruck ≤ 512 Zeichen, Tiefe ≤ 8, ≤ 50 Terme; ≤ 3 Aggregationen je Regel; ≤ 500 verbundene Zeilen je Aggregation; ≤ 50 Datenbankabfragen der Engine je Write. Die Werte sind per Settings änderbare Defaults. Eine Überschreitung zur Laufzeit setzt keinen Wert, erzeugt die Warnung `RULE_BUDGET_EXCEEDED` mit Protokolleintrag und lässt den Write weiterlaufen. Statische Grenzen (Aggregationen, Länge, Tiefe) werden beim Speichern abgelehnt.

## Akzeptanzkriterien

- [ ] Eine `sum(...)`-Aggregation wird nach Änderung eines verbundenen Quell-Items, nach Entstehen oder Wegfall eines Links (alle fünf Link-Schreibwege) sowie nach Outdate/Reaktivierung/Löschung einer Quelle per Job neu berechnet; die Summe stimmt; parallele Quelländerungen führen zur korrekten Endsumme.
- [ ] Eine Raute A→B, A→C, B→D, C→D erzeugt kein `loop_detected`; ein echter Kreis setzt `loop_detected` am Job, im Regelprotokoll und in der Job-Liste und beendet sich.
- [ ] 1001 Items in einer Kette ergeben `partial` mit Hinweis; `recompute_workspace` mit 3566 Items endet `succeeded`, rechnet jedes Item genau einmal und setzt nach Abbruch am Cursor fort.
- [ ] Doppeltes Einreihen für dieselbe Regel und dasselbe Item erzeugt einen Job; Löschen einer Regel bricht wartende und laufende Jobs ab; der Sweeper nimmt einen `queued`-Job ohne Nudge auf.
- [ ] Mehr als 500 verbundene Zeilen je Aggregation setzen keinen Wert und erzeugen `RULE_BUDGET_EXCEEDED` bei erfolgreichem Write; der Worst-Case-Write bleibt unter dem Abfragebudget von 50; die Budget-Defaults sind per Settings änderbar.
- [ ] Gleichzeitige Schreibvorgänge auf dasselbe Ziel-Item nutzen eine Zeilensperre; ein Konflikt eines Fremdschreibers wird bis zu dreimal wiederholt und danach als Item-Fehler gemeldet.
- [ ] Das Regelprotokoll (`GET log/`) nennt Regel, Item, Änderung und Fehler aus dem Audit-Log; Folgeschreibvorgänge werden mit Auslöser und Regel auditiert.
