---
type: REQ
scope: REQ-L2-AND-004
status: Teilweise
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
sources:
  - docs/specs/2026-11-30-android-capture-app-design.md
  - docs/plans/2026-11-30-android-capture-app.md
  - docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md
open_adrs: []
---

# REQ-L2-AND-004: Suche im Bestand mit hartem Fuenf-Treffer-Limit und Detailansicht

**Implementation State:** Implemented
**Test Status:** Teilweise (JVM: ApiContractTest "search always asks for at most five hits" und SearchRepository-Truncation; die Detailansicht und die Latenz sind nur durch Code-Review belegt, ein Compose- oder Geraetetest fehlt)
**Traceability:** REQ-L1-020, REQ-L1-006 (mitwirkend)
**Priority:** mandatory
**Verifikationsmethode:** Contract-Test auf dem Such-Endpunkt plus JVM-Test der Client-Truncation; kein UI-Test der Ergebnisliste und kein Latenztest gegen ein grosses Workspace.
**Remarks:** Das Limit wird doppelt erzwungen: der Request sendet immer `limit=5`, und der Client kuerzt eine Antwort, die das ignoriert.

## Beschreibung

Der Client MUSS die bestehende Volltextsuche (`GET /api/v1/search/`) gegen den gewaehlten
Workspace nutzen und pro Anfrage hoechstens fuenf Treffer anzeigen (Fahrer-Sicherheit,
Spec §4.4). Das Limit wird doppelt durchgesetzt: der Request sendet immer `limit=5` und der
Client kuerzt eine laengere Antwort. Anfragen unter zwei Zeichen werden nicht gesendet.
Ein Treffer oeffnet eine Detailansicht mit Typ und Titel des Artefakts.

Die Suche laeuft mit der menschlichen Session (Cookie-Client), nicht mit dem Capture-Key.
Fehler werden typisiert angezeigt: ein `429` als Ratenbegrenzung, ein fehlender Workspace
als `not_configured`, ein degradiertes Suchergebnis als `degraded` statt als leere Antwort.
Es gibt keine Offline-Suche und keinen Offline-Prefetch.

## Akzeptanzkriterien

- [ ] Der Request an `GET /api/v1/search/` sendet immer `limit=5`; eine Antwort mit mehr Treffern wird clientseitig auf fuenf gekuerzt (Test: ApiContractTest).
- [ ] Eine Anfrage mit weniger als zwei Zeichen erzeugt keinen Netzwerkaufruf und eine leere Trefferliste.
- [ ] Die Suche verwendet die menschliche Session; ohne gewaehlten Workspace erscheint `not_configured` statt einer leeren Erfolgsmeldung.
- [ ] Ein Treffer oeffnet die Detailansicht mit Artefakttyp und Titel.
- [ ] Ein `429` wird als Ratenbegrenzung, ein degradiertes Ergebnis als `degraded` angezeigt (kein stiller leerer Treffer).
