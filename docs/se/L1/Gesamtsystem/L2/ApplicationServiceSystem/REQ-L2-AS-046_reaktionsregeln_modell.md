---
type: REQ
scope: REQ-L2-AS-046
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

# REQ-L2-AS-046: Reaktionsregeln — Deklaratives Regelmodell, Ausdruckssprache und Zyklusprüfung

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-009, REQ-L1-010 (mitwirkend), REQ-L1-011 (mitwirkend)
**Verifikationsmethode:** Unit- und Integrationstests (pytest) für Modellfelder, Parser und Ausdrucksauswertung, statische Zyklusprüfung, Effektivregelset, Workflow-Validierung und Invalidierung.
**Remarks:** L1-Lücke: keine eigene L1-Anforderung für Reaktionsregeln; nächster Parent ist REQ-L1-009 (konfigurierbarer Item-Lifecycle). Spec-Quelle: SPEC-reaction-rules §3, §4.2, §4.8, §5, §6.1–6.2, AC-02…AC-05, AC-16.

## Beschreibung

Das System MUSS konfigurierbare, deklarative Reaktionsregeln verwalten. Eine Regel besteht aus Auslöser, optionaler Bedingung und Aktionen und ist mandantengebunden (Row-Level-Security). Eine Regel gilt entweder für genau einen Workspace (`workspace` gesetzt) oder mandantenweit (`workspace = NULL`). Sie trägt mindestens Schlüssel (`key`), Name, Artefakttyp (`item_type`), Aktivzustand, Reihenfolge, Auslöser, Bedingung, Aktionen, Matrizen, Version und ein Feld `error` für strukturelle Fehler.

Auslöser sind `attributes_changed` (Liste von Attributen; wirkt auch beim Anlegen) und `transition` (Liste von Zielzuständen nach Namen, optional Ausgangszustände). Die feste Aktionsliste umfasst `set_value(attribut, ausdruck, überschreibbar)`, `warn(text)`, `block(text)`, `add_comment(text)` und `recompute_linked(linktyp, richtung, zieltyp)`. `set_value` und `recompute_linked` sind nur bei `attributes_changed` zulässig; `warn`, `block` und `add_comment` bei beiden Auslösern. Texte sind statisch (keine Wert-Interpolation). `add_comment` legt je Regel und Item höchstens einen offenen Kommentar an.

Die Ausdruckssprache MUSS Ausdrücke über Artefaktattribute erlauben: Arithmetik (`+ - * /`), Vergleiche, boolesche Operatoren (`&& || !`), `if`, `isEmpty`, `min`, `max`, `round`, `matrix(name, zeile, spalte)` sowie Aggregationen `sum|count|min|max(linked("linktyp", "richtung").feld)` mit Richtung `outgoing`/`incoming` und Linktyp-Schlüsseln aus dem Linktyp-Katalog. Der Parser ist geschlossen (kein `eval`), leitet die gelesenen Felder statisch ab und erzwingt Längen- und Tiefenlimits (Ausdruck ≤ 512 Zeichen, Tiefe ≤ 8, ≤ 50 Terme, ≤ 3 Aggregationen je Regel). Typ- und Divisionsfehler setzen keinen Wert, erzeugen eine Warnung und einen Protokolleintrag; leere Eingaben liefern ein leeres Ergebnis, sofern die Funktion Leere nicht ausdrücklich behandelt.

Das effektive Regelset für Workspace und Artefakttyp besteht aus allen aktiven mandantenweiten Regeln, deren `key` nicht von einer aktiven Workspace-Regel überschrieben wird, plus allen aktiven Workspace-Regeln. Eine aktive `set_value`-Regel darf je Artefakttyp und Workspace höchstens ein Zielattribut haben (`RULE_DUPLICATE_TARGET`); die Überschreibung einer mandantenweiten Regel mit gleichem `key` durch eine Workspace-Regel ist zulässig.

Beim Speichern einer Regel MUSS der Abhängigkeitsgraph über Knoten `(item_type, feld)` auf Zyklen geprüft werden. Kanten entstehen aus gelesenen zu gesetzten Feldern, aus `linked(...)`-Aggregationen über die erreichbaren Zieltypen des Linktyps (`allowed_pairs`-Obermenge) sowie aus `recompute_linked` zu den `set_value`-Zielen des Zieltyps. Ein Zyklus wird mit `RULE_CYCLE` abgelehnt; die Meldung nennt den Weg. Typübergreifende Zyklen sind zu erkennen.

Ziel- und Ausgangszustände einer `transition`-Regel werden gegen die Workflow-Definition des Workspace geprüft. Die Validierung liefert `workspace_issues` für Workspaces, deren Workflow-Definition einen Zielzustand nicht kennt; ein stiller No-Op ohne Hinweis ist unzulässig. Wird ein von einer Regel gelesenes oder gesetztes Attribut umbenannt, ausgeblendet, gelöscht oder per Attribut-Migration geändert, MUSS die betroffene Regel ein `error` erhalten. Eine fehlerhafte Regel wird bei Ausführung als `RULE_INVALID` gewarnt und blockiert den Schreibvorgang nicht.

## Akzeptanzkriterien

- [ ] Eine Regel speichert Auslöser (`attributes_changed` oder `transition`), optionale Bedingung, Aktionen, Matrizen, `key`, `item_type`, `active`, `order`, `version` und `error`; unbekannte Attribute werden mit `RULE_UNKNOWN_FIELD` abgelehnt.
- [ ] `set_value` und `recompute_linked` bei Auslöser `transition` werden mit `RULE_ACTION_NOT_ALLOWED` abgelehnt; `warn`, `block` und `add_comment` sind bei beiden Auslösern zulässig.
- [ ] Die Auswertung von `probability * impact` mit 3 und 4 ergibt 12; `a + 1` mit leerem `a` ergibt kein Ergebnis; Division durch 0 erzeugt einen Auswertungsfehler; ein Ausdruck über 512 Zeichen oder mehr als 50 Terme wird abgelehnt.
- [ ] `matrix(...)` liefert den Matrixwert; `sum(linked("derives-from", "incoming").cost)` über `[2, 3]` ergibt 5, über `[]` ergibt 0; ein unbekannter Linktyp wird abgelehnt.
- [ ] Regeln `a→b` und `b→a` werden mit `RULE_CYCLE` abgelehnt; die Meldung nennt den Weg `a → b → a`. Ein typübergreifender Zyklus `Requirement.a → (linked) → Risk.b → (linked) → Requirement.a` wird ebenfalls abgelehnt.
- [ ] Eine aktive Workspace-Regel mit gleichem `key` wie eine mandantenweite Regel ersetzt diese im effektiven Regelset vollständig; eine zweite aktive `set_value`-Regel mit anderem `key` auf dasselbe Attribut wird mit `RULE_DUPLICATE_TARGET` abgelehnt.
- [ ] `validate` einer mandantenweiten `transition`-Regel mit einem Zielzustand, den die Workflow-Definition eines Workspace nicht kennt, liefert einen `workspace_issues`-Eintrag für diesen Workspace.
- [ ] Umbenennen, Ausblenden, Löschen oder Migrieren eines von einer Regel referenzierten Attributs setzt an der betroffenen Regel `error`; das Speichern von Items bleibt möglich; die Ausführung einer fehlerhaften Regel erzeugt die Warnung `RULE_INVALID` und läuft weiter.
- [ ] Mehr als 3 Aggregationen je Regel werden beim Speichern abgelehnt.
