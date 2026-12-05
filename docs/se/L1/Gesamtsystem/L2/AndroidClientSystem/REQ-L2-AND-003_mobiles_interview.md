---
type: REQ
scope: REQ-L2-AND-003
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

# REQ-L2-AND-003: Mobiles Interview mit Resume, Offline-Turn-Puffer und Konflikt-Halt

**Implementation State:** Implemented
**Test Status:** Teilweise (JVM: QueueEngineTest deckt 5-Turn-Limit, aelteste-zuerst-Replay und "a conflict on an interview turn stops the session queue" ab; der HTTP-Contract-Test gegen /interviews/{id}/state/ und /chat/ sowie ein Geraetetest stehen aus)
**Traceability:** REQ-L1-013, REQ-L1-002 (mitwirkend)
**Priority:** mandatory
**Verifikationsmethode:** JVM-Tests der Queue-Ordnung und des Konflikt-Halts; der Online-Turn selbst ist nur durch Code-Review belegt, ein Contract- oder Geraetetest existiert nicht.
**Remarks:** Multi-Sessions verbieten `answer`; jeder Turn geht ueber `chat`. Offline werden keine Fragen erfunden, sondern nur Antworten auf die zuletzt empfangene Frage gepuffert.

## Beschreibung

Der Client MUSS ein mehrtypiges Interview (`session_kind="multi"`) fuehren und nach einem
Prozess-Neustart online ueber `GET /api/v1/interviews/{id}/state/` fortsetzen koennen; eine
serverseitig geloeschte Session (`404`) faellt auf einen frischen Start zurueck, statt in
einer Sackgasse zu enden. Jeder Turn geht ueber `interview.chat`; `answer` wird bewusst nie
aufgerufen, weil der Multi-Modus Feldantworten mit einem Validierungsfehler ablehnt.

Offline eingegebene Antworten werden als Chat-Turns gepuffert (hoechstens fuenf pro Session)
und nach Verbindungsaufbau strikt sequenziell und aelteste-zuerst uebertragen. Ein Konflikt
(`409`/`400`) auf einem Turn stoppt die Session-Queue und verlangt eine menschliche
Entscheidung, damit spaetere Turns nicht gegen eine verschobene Frage laufen. Der Client
erfindet offline keine neuen Fragen und fuehrt kein Offline-`formalize` aus.

## Akzeptanzkriterien

- [ ] Nach einem App-Neustart setzt das Interview online ueber `GET /api/v1/interviews/{id}/state/` fort; eine `404` auf die persistierte Session-ID startet eine neue Session statt abzubrechen.
- [ ] Jeder Turn wird ueber `interview.chat` gesendet; `interview.answer` wird im Multi-Modus nie aufgerufen.
- [ ] Offline eingegebene Antworten werden gepuffert und nach Verbindungsaufbau strikt sequenziell und aelteste-zuerst uebertragen (Test: QueueEngineTest "interview turns replay oldest first").
- [ ] Pro Session werden hoechstens fuenf Offline-Turns gepuffert; der sechste wird abgelehnt, ohne eine Frage zu erfinden (Test: QueueEngineTest).
- [ ] Ein Konflikt auf einem Interview-Turn stoppt die Session-Queue und wird als Konflikt angezeigt (Test: QueueEngineTest "a conflict on an interview turn stops the session queue").
- [ ] Ohne Verbindung werden keine neuen Fragen erzeugt und kein `formalize` ausgefuehrt.
