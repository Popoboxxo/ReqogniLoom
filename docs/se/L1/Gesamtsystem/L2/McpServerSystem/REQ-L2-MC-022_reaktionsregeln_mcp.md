---
type: REQ
scope: REQ-L2-MC-022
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

# REQ-L2-MC-022: Reaktionsregeln — MCP-Lesetools und Warnungen in MCP-Schreibantworten

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-005, REQ-L1-010 (mitwirkend)
**Verifikationsmethode:** MCP-Tool- und Berechtigungstests (pytest) sowie Manifest-Drift-Test für die neuen Tools.
**Remarks:** Spec-Quelle: SPEC-reaction-rules §6.7 (MCP v1 nur lesend: `reaction_rule.list/get`), §6.4, AC-18; die Schreib-Tools für Regeln sind bewusst nicht Teil von v1.

## Beschreibung

Der MCP-Server MUSS in Version 1 genau die Lesetools `reaction_rule.list` und `reaction_rule.get` für Reaktionsregeln bereitstellen. Schreibende MCP-Tools für Reaktionsregeln (Anlegen, Ändern, Löschen, Validieren, Probelauf, Job-Aktionen) gehören nicht zu v1. Lesetools unterliegen denselben Berechtigungs- und Mandantengrenzen wie die REST-API: Admin und Editor eines Workspace dürfen Regeln und das effektive Regelset lesen, Viewer werden abgewiesen; mandantenweite Regeln sind innerhalb desselben Mandanten sichtbar, fremde Mandanten und Workspaces bleiben isoliert.

MCP-Schreibantworten für Artefakte (Create, Update, Transition) tragen analog zur REST-API den additiven Top-Level-Schlüssel `warnings` in der Form `[{code, detail, rule}]`, nur vorhanden, wenn die Liste nicht leer ist. MCP-Leseergebnisse enthalten nie den Schlüssel `warnings`. Ein `block`-Regelverstoß über ein MCP-Schreibwerkzeug wird als Tool-Fehler mit dem Regelnamen gemeldet und speichert nichts.

Die neuen Tools sind im MCP-Tool-Manifest und im Tool-Gruppen-Katalog registriert; der Manifest-Drift-Test bleibt grün.

## Akzeptanzkriterien

- [ ] Die MCP-Tools `reaction_rule.list` und `reaction_rule.get` sind registriert, liefern Reaktionsregeln im erwarteten Format und sind im Tool-Manifest enthalten.
- [ ] Es gibt in v1 kein MCP-Tool zum Anlegen, Ändern, Löschen, Validieren oder Ausführen von Reaktionsregeln oder Job-Aktionen.
- [ ] `reaction_rule.list` und `reaction_rule.get` beachten dieselben Leseberechtigungen und Mandanten-/Workspacegrenzen wie die REST-API; Viewer und fremde Mandanten werden abgewiesen, fremde Daten sind nicht sichtbar.
- [ ] MCP-Schreibantworten (Create, Update, Transition) mit Warnung tragen den additiven Schlüssel `warnings` in der Form `[{code, detail, rule}]`; ohne Warnung fehlt der Schlüssel.
- [ ] MCP-Leseantworten enthalten nie einen `warnings`-Schlüssel.
- [ ] Ein `block`-Regelverstoß über ein MCP-Schreibwerkzeug liefert einen Tool-Fehler mit Regelname und speichert nichts.
- [ ] Der Manifest-Drift-Test (`test_tool_manifest_drift.py`) ist mit dem aktualisierten Tool-Manifest grün.
