---
type: REQ
scope: REQ-L2-RA-029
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

# REQ-L2-RA-029: Reaktionsregeln — REST-API, Validierung, Probelauf und Job-Steuerung

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-006, REQ-L1-010 (mitwirkend), REQ-L1-011 (mitwirkend)
**Verifikationsmethode:** API- und Rollentests (pytest) sowie OpenAPI-Schema-Tests für Reaktionsregel-Endpunkte, Probelauf und Warn-Envelope.
**Remarks:** Spec-Quelle: SPEC-reaction-rules §6.7, §6.4, AC-18, AC-20; Endpunktgruppe ergänzt das bestehende REST-API-Inventar.

## Beschreibung

Der REST-Adapter MUSS unter `/api/v1/reaction-rules/` folgende Funktionen bereitstellen: CRUD für Reaktionsregeln, `POST validate/`, `POST {id}/dry-run/` mit `{item_id}` (liefert das Regel-Ergebnis ohne Persistenz), `GET jobs/`, `GET log/` (Regelprotokoll aus dem Audit-Log mit Regel, Item, Änderung und Fehler), `POST jobs/{id}/retry/`, `POST jobs/{id}/cancel/`, `POST recompute/` (startet „Regeln jetzt nachrechnen") und `GET capabilities/?workspace_id=&item_type=` (verfügbare Felder, Funktionen und Linktypen). Ein Probelauf liefert nur Werte, die der Aufrufer lesen darf, und speichert nichts. Die Fähigkeitsliste MUSS aus der aufgelösten Attributdefinition stammen und auch erweiterte sowie ausgeblendete Attribute enthalten.

Die Validierungsroute liefert Validierungsfehler, den Zykluspfad bei `RULE_CYCLE` und `workspace_issues` für Workspaces, deren Workflow-Definition die Zielzustände einer mandantenweiten Regel nicht kennt. Die Rollen- und Scope-Prüfung jeder Route folgt REQ-L2-AT-021; mandantenweite und Workspace-gebundene Regeln werden gegen den jeweiligen Scope autorisiert.

Schreibantworten von Create, Update und Transition tragen den additiven Top-Level-Schlüssel `warnings` (`[{code, detail, rule}]`) nur, wenn die Liste nicht leer ist; er ist write-only, erscheint nie in GET-Antworten und ist in OpenAPI über eigene Antwort-Serializer dokumentiert. Ein `block`-Verstoß liefert HTTP 400 `RULE_BLOCKED` mit dem Regelnamen, ohne zu speichern. Nicht überschreibbare berechnete Attribute werden mit der vorhandenen `editable="automation"`-Fehlerform abgewiesen.

## Akzeptanzkriterien

- [ ] Alle genannten Routen unter `/api/v1/reaction-rules/` sind vorhanden und liefern die beschriebenen Daten; unbekannte IDs ergeben 404.
- [ ] `POST {id}/dry-run/` mit `{item_id}` liefert Änderungen, Warnungen und Kommentare, speichert nichts und zeigt keine Werte, die der Aufrufer nicht lesen darf.
- [ ] `POST validate/` liefert `RULE_CYCLE` mit Zykluspfad, `RULE_DUPLICATE_TARGET`, `RULE_ACTION_NOT_ALLOWED` und `workspace_issues` je betroffenem Workspace.
- [ ] `GET capabilities/` enthält Felder, Funktionen und Linktypen aus der aufgelösten Attributdefinition einschließlich erweiterter und ausgeblendeter Attribute.
- [ ] Schreibantworten mit Warnung enthalten den additiven Schlüssel `warnings`; ohne Warnung fehlt er; GET-Antworten enthalten ihn nie; das OpenAPI-Schema dokumentiert ihn nur an Schreibaktionen und ist konform.
- [ ] Ein `block`-Verstoß liefert HTTP 400 `RULE_BLOCKED` mit Regelname; ein abweichender Wert auf einem nicht überschreibbaren berechneten Attribut liefert die vorhandene `editable="automation"`-Ablehnung.
- [ ] Die Rollenmatrix je Route entspricht REQ-L2-AT-021; unberechtigte Aufrufe werden abgewiesen und mandanten-/workspace-fremde Daten sind nicht erreichbar.
- [ ] Die Rollen-/Scope-Tests decken Workspace-Admin gegen mandantenweite Regel sowie Admin von Workspace A gegen Workspace B ab.
