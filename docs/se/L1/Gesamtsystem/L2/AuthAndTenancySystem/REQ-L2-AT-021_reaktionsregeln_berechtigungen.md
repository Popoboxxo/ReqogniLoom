---
type: REQ
scope: REQ-L2-AT-021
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

# REQ-L2-AT-021: Reaktionsregeln — Administrationsberechtigung für mandantenweite und Workspace-Regeln

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-010, REQ-L1-098 (mitwirkend)
**Verifikationsmethode:** Berechtigungs- und Isolationstests (pytest) für Rollen, Workspace-Scope, Mandanten-Scope und Job-Aktionen.
**Remarks:** Spec-Quelle: SPEC-reaction-rules §3 „Wer darf schreiben", §6.2, AC-05, §13; verschärft das Rollenmodell für Regelverwaltung und -jobs.

## Beschreibung

Das System MUSS die Verwaltung von Reaktionsregeln strikt nach Geltungsbereich berechtigen. Mandantenweite Regeln (`workspace = NULL`) dürfen nur von einem Mandanten-Admin angelegt, geändert, gelöscht oder aktiviert werden; die Prüfung MUSS die strikte Mandanten-Admin-Eigenschaft verwenden und darf nicht über die Vereinigung beliebiger Workspace-Rollen erfolgen. Workspace-Regeln dürfen nur von einem Admin genau des Workspace geschrieben werden, dem die Regel gehört. Ein Workspace-Admin darf keine mandantenweite Regel anlegen und auch nicht indirekt erzeugen, indem er beim Update oder Anlegen `workspace = NULL` setzt. Ein Admin von Workspace A darf keine Regel in Workspace B schreiben oder ändern.

Lesen dürfen Regeln und das effektive Regelset nur Admin und Editor des jeweiligen Workspace; Viewer haben keinen Regel-Lesezugriff. Job-Liste, Regelprotokoll und Job-Aktionen (Wiederholen, Abbrechen, „Regeln jetzt nachrechnen") folgen denselben Berechtigungsgrenzen: Workspace-Admin für Workspace-Regeln, Mandanten-Admin für mandantenweite Regeln. Regel- und Jobdaten sind mandantengebunden und per Row-Level-Security isoliert; ein Mandant darf Regel- oder Jobdaten eines anderen Mandanten weder lesen noch ändern.

Verstöße werden als Berechtigungsfehler (`PermissionDeniedError`) abgewiesen; es entstehen keine Regel- oder Jobdatensätze.

## Akzeptanzkriterien

- [ ] Ein Mandanten-Admin darf eine mandantenweite Regel anlegen, ändern, löschen und aktivieren; ein Workspace-Admin wird dabei mit `PermissionDeniedError` abgewiesen.
- [ ] Ein Workspace-Admin darf eine mandantenweite Regel weder anlegen noch per Update `workspace` auf `NULL` setzen; der Versuch wird abgelehnt und nichts gespeichert.
- [ ] Ein Admin von Workspace A darf eine Regel in Workspace B weder anlegen noch ändern noch löschen; die Abweisung erfolgt mit `PermissionDeniedError`.
- [ ] Ein Admin genau des eigenen Workspace darf Workspace-Regeln dieses Workspace anlegen, ändern, löschen und aktivieren.
- [ ] Admin und Editor eines Workspace dürfen Regeln und das effektive Regelset lesen; Viewer werden abgewiesen.
- [ ] Job-Aktionen (Wiederholen, Abbrechen, Nachrechnen) und das Regelprotokoll beachten die Berechtigungsgrenze des Regel-Scopes (Workspace-Admin vs. Mandanten-Admin).
- [ ] Ein fremder Mandant kann Regel-, Job- und Protokolldaten weder lesen noch schreiben.
