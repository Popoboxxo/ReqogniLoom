---
type: REQ
scope: REQ-L2-AND-002
status: Implemented
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
sources:
  - docs/specs/2026-11-30-android-capture-app-design.md
  - docs/plans/2026-11-30-android-capture-app.md
  - docs/plans/evidence/2026-12-04-android-p5-e2e-devstack.md
  - android/README.md
open_adrs: []
---

# REQ-L2-AND-002: Voice-Capture ueber suggestion.capture mit Capture-Key und verschluesselter Offline-Queue

**Implementation State:** Implemented
**Test Status:** Teilweise (JVM: ApiContractTest "capture sends the capture key, the client label and the idempotency key", CaptureNoticesTest, QueueEngineTest, BackoffPolicyTest; instrumentiert: QueueDatabaseTest/SQLCipher; E2E gegen den Dev-Stack: Capture-Key-Enrollment/Revoke und positiver Capture-Pfad verifiziert; On-Device-STT im Emulator nicht verifizierbar, weil das Emulator-Mikrofon kein Audio liefert)
**Traceability:** REQ-L1-013, REQ-L1-002 (mitwirkend), REQ-L1-011 (mitwirkend)
**Priority:** mandatory
**Verifikationsmethode:** Contract-Test auf dem Capture-Endpunkt, JVM-Tests der Queue-Zustandsmaschine, instrumentierter SQLCipher-Test, E2E gegen den Dev-Stack; die Spracherkennung selbst ist nur ueber den Fehlerpfad belegt (Meldung + Texteingabe), nicht ueber ein echtes Mikrofon.
**Remarks:** Kein Roh-Audio-Pfad (Entscheidung D2, 2026-12-03): die App erhaelt ausschliesslich Text. Ein fehlendes On-Device-Modell oder fehlendes Mikrofon fuehrt zu einer Meldung und Texteingabe, nie zu einem Netzwerk-Recognizer.

## Beschreibung

Der Client MUSS eine Sprachnotiz (oder eine getippte Notiz) als Vorschlag ueber
`POST /api/v1/suggestions/capture/` einspeisen. Der Aufruf laeuft ausschliesslich mit dem
nutzergebundenen Capture-Key (`principal_type=agent`, `capture_enabled=true`,
Write-Scope, ein Workspace-Fence, 90 Tage Laufzeit) als `X-API-Key` und ueber einen
separaten HTTP-Client ohne Cookie-Jar, damit Session- und Agent-Credential nicht vermischt
werden. Der Key wird nur ueber die menschliche Session angelegt und kann ueber die Session
wieder widerrufen werden; Acceptance/Reject bleiben serverseitig gesperrt.

Jeder Capture erzeugt vor dem ersten Sendeversuch einen Idempotenz-Schluessel, den die
Offline-Queue wiederverwendet; ein Transportfehler mit anschliessendem Replay darf daher
keinen zweiten Vorschlag erzeugen. Offline (Transportfehler, 5xx, Timeout) wird der Text in
einer Room-Queue mit SQLCipher verschluesselt gepuffert und per WorkManager mit
exponentiellem Backoff nachgesendet. Serverseitige `skipped`-Gruende (`filtered`,
`redacted`, `duplicate`, `invalid`) und `409`/`400`-Konflikte werden sichtbar gemacht und
gehen nicht verloren.

Es existiert kein Audio-Pfad: die Erkennung laeuft on-device, der Server erhaelt
ausschliesslich Text, und es gibt keinen Puffer und keinen Upload fuer Roh-Audio.

## Akzeptanzkriterien

- [ ] `POST /api/v1/suggestions/capture/` wird mit `X-API-Key`, `client=android` und einem stabilen Idempotenz-Schluessel gesendet; der Capture-Client traegt keinen Session-Cookie (Test: ApiContractTest).
- [ ] Ein Capture-Key ist als Agent-Prinzipal angelegt (Write-Scope, genau ein Workspace-Fence, 90 Tage Laufzeit) und kann ueber die Session widerrufen werden; ein Viewer erhaelt `403` und die App erklaert das statt Capture vorzutaeuschen.
- [ ] Ein Transportfehler, `5xx` oder Timeout legt den Text verschluesselt in die Queue; nach Verbindungsaufbau wird jedes Capture genau einmal uebertragen (Idempotenz, Test: QueueEngineTest).
- [ ] Der Backoff ist exponentiell, gedeckelt und mit Jitter versehen, und ein nicht-retrybarer Fehler beendet den Durchlauf statt zu hämmern (Test: BackoffPolicyTest).
- [ ] `created >= 1` zeigt Typ und Titel des Vorschlags; jeder `skipped`-Grund wird benannt und der Text bleibt fuer manuelles Erfassen sichtbar (Test: CaptureNoticesTest).
- [ ] Ein `409`/`400` wird als Konflikt in der Konfliktliste angezeigt und nicht verworfen.
- [ ] Es existiert kein Roh-Audio-Puffer und kein Upload-Pfad: ohne On-Device-Modell erklaert die App die Lage und bietet Texteingabe an; der Server erhaelt ausschliesslich Text.
