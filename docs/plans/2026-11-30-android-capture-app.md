---
type: PLAN
title: "ReqogniLoom Android-Client mit Android-Auto-Darstellung — Umsetzungsplan"
status: implemented
implemented_on: 2026-12-04
se_requirements: "REQ-L2-AND-001…006 (docs/se/L1/Gesamtsystem/L2/AndroidClientSystem/)"
date: 2026-11-30
author_agent: planner
language: de
spec: "docs/specs/2026-11-30-android-capture-app-design.md"
spec_id: SPEC-android-capture-app
branch_basis: "feat/android-capture-app-spec (Plan-Branch), Code-Basis main c83d14e0 (VERSION 1.9.0-beta.9)"
---

# ReqogniLoom Android-Client mit Android-Auto-Darstellung — Umsetzungsplan

Stand: 2026-12-04 · Autor: `planner` · Status: **umgesetzt** (P1–P4/AAOS lokal grün, P5 teilweise;
Projektion/DHU bleibt BLOCKED, S0 ≠ GO)

Vorgänger-Spec: [`../specs/2026-11-30-android-capture-app-design.md`](../specs/2026-11-30-android-capture-app-design.md) — **APPROVED (2026-11-30)**, `spec-id: SPEC-android-capture-app`

> **Nachtrag 2026-12-04 (D-11):** Der Plan ist umgesetzt und die SE-Anforderungen sind angelegt —
> `REQ-L2-AND-001…006` in
> [`../se/L1/Gesamtsystem/L2/AndroidClientSystem/`](../se/L1/Gesamtsystem/L2/AndroidClientSystem/L2_AndroidClientSystem_Requirements.md).
> Die finale ID-Zuordnung weicht von §10 ab: **004 = Suche, 005 = Car-Surface, 006 = a11y/i18n/Cleartext-Trennung**;
> Datenschutz und „kein Roh-Audio" liegen in 002. Die Vorschlagstabelle in §10 bleibt als Planungsstand
> unverändert, die Zelle ist die maßgebliche Fassung.

**Goal:** Ein nativer Android-Client (Kotlin/Compose) als **zweiter Client auf dem bestehenden
Funktionsumfang**: Voice-Capture über `suggestion.capture`, mehrtypiges Interview mit Resume und
Offline-Turn-Queue, Suche ≤ 5 Treffer, optional Android-Auto-Darstellung per Car App Library.
Kein neues Fachfeature, keine neuen Endpunkte.

**Architecture:** Dünner Client gegen bestehende REST-Contracts. Zwei-Credential-Modell:
User-JWT (Menschliches: Suche, Interview, Accept/Reject, Key-Verwaltung) + nutzergebundener
Capture-Key (`principal_type="agent"`, `capture_enabled=true`, Write-Scope, `workspace_ids`-Fence,
kurzes `expires_at`) — ausschließlich für `POST /api/v1/suggestions/capture/`. Offline-Queue
(Room + SQLCipher, WorkManager) ist idempotent über `client_item_id → idempotency_key`.
Einzige additive Backend-Änderung: `CAPTURE_CLIENTS` um `android`/`android_auto`.

**Tech Stack:** Kotlin (JDK 17/21, Gradle Kotlin DSL), Jetpack Compose, AndroidX (Keystore,
Room, WorkManager, `SpeechRecognizer` on-device), Kotlinx Serialization + Ktor/Retrofit,
Car App Library (`androidx.car.app`), Play internal test track, kein iOS, kein öffentliches Listing.

**Spec:** `docs/specs/2026-11-30-android-capture-app-design.md` (maßgeblich).
`spec-id: SPEC-android-capture-app` — jede Task referenziert diesen Anker und AC-Nummern.

> **Hinweis zu `pipeline_stages`:** Dieser Plan wird schnittweise über den `orchestrator`
> dispatched (je Schnitt Gate → Review → CI → Merge), **nicht** als ein `plan-driven`-Lauf.
> Deshalb bewusst **kein** `pipeline_stages`-Frontmatter (gleiche Begründung wie
> `2026-11-19-trace-spine-footer-plan.md`): ein Feld ohne eindeutige `### Task N`-Zuordnung
> fiele zur Laufzeit in den `fallback_agent`. Die Tasks sind als `### Task <Slice>.<n>`
> gegliedert und einzeln dispatchbar. Wird ein Schnitt später in eine `plan-driven`-Pipeline
> gegeben, ist `pipeline_stages` **pro Schnitt** zu setzen (nicht global für diesen Plan).

> **Entscheidungen 2026-12-03 (D2/D3):** v1 hat **kein** Roh-Audio — kein Puffer, kein Upload;
> Voice-Capture nur on-device ab Android 12 mit installiertem Modell, sonst klare Meldung +
> Texteingabe. AC-4/AC-10 sind entsprechend gefasst. S0 wird auf einer geeigneten Maschine
> ausgeführt (Runbook in `docs/plans/evidence/2026-11-30-s0-android-auto.md`); **P4 bleibt bis zu
> einem dokumentierten GO gesperrt.** Maßgeblich: `docs/specs/2026-11-30-android-capture-app-design.md` §0.

## Global Constraints

- **Kein neues Fachfeature** (Spec §1.2). Keine neuen Endpunkte, keine neuen Artefakttypen,
  keine Änderung an Web-App oder MCP-Tool-Oberfläche.
- **Einzige Backend-Änderung:** `CAPTURE_CLIENTS` (`backend/application/capture_service.py:89`)
  um `"android"` und `"android_auto"` erweitern. Fehlerpfad bei unbekanntem Client bleibt
  `VALIDATION_ERROR`; `tool-manifest.json` bleibt unberührt (Client-Label, kein MCP-Tool).
- **Zwei Credentials, serverseitig getrennt:** Capture-Key ist Agent-Prinzipal →
  `suggestion_adapters._assert_human_decision` sperrt Accept/Reject. Key-Anlage **nur per JWT**,
  nie per Capture-Key (F21).
- **Kein Roh-Audio, nirgends (D2, 2026-12-03; AC-10).** v1 hat keinen Audio-Puffer und keinen
  Upload-Pfad: `SpeechRecognizer` liefert Text, sonst gibt es eine klare Meldung und Texteingabe.
  Kein whisper.cpp, kein Server-STT.
- **Offline nur Schreib-Queue** für Capture + Interview-Chat-Turns; kein Offline-Lesemodus,
  kein Offline-`formalize`, kein Offline-Prefetch von Fragen.
- **S0 ist ein Gate:** Ohne dokumentiertes S0-Ergebnis keine Car-Implementierung (P4).
  S0 ist ein Nachweis-Task, **kein** Implementierungs-Task.
- **Keine Implementierung vor Plan-Freigabe und S0** (Spec §11).
- Jeder Schnitt endet mit eigenem Gate; Branch-Policy `feat/`, `fix/`, `chore/`; Conventional Commits.

## File Structure (Vorschlag — wird in P1.1 festgeschrieben)

Ein neues Verzeichnis `android/` (bislang nicht vorhanden). Modulschnitt folgt den Slices, damit
S0 und P1 nicht durch Car-Abhängigkeiten blockiert werden:

- Create: `android/settings.gradle.kts`, `android/build.gradle.kts`, `android/gradle/libs.versions.toml` — Build, Version-Katalog
- Create: `android/app/` — Compose-Einstieg, Navigation, Theme
- Create: `android/core/network/` — HTTP-Client, Fehlermodell, Retry/Backoff
- Create: `android/core/auth/` — JWT-Refresh, Android Keystore, Host-Bindung
- Create: `android/core/queue/` — Room/SQLCipher-Queue, WorkManager, Idempotenz
- Create: `android/core/speech/` — `SpeechRecognizer`-Wrapper, Transkript-Pipeline
- Create: `android/feature/capture/`, `android/feature/interview/`, `android/feature/search/` — UI + ViewModels
- Create: `android/feature/car/` — Car App Library Templates (nur P4, eigenes Gradle-Modul, damit S0/P1–P3 ohne Car-Abhängigkeit bauen)
- Modify: `backend/application/capture_service.py` — `CAPTURE_CLIENTS` (+2 Labels)
- Modify: `backend/application/tests/test_capture_service.py` (bzw. bestehende Capture-Tests) — Client-Label-Akzeptanz/-Ablehnung
- Modify: `.github/workflows/ci.yml` — optionaler Android-Job (Unit + Lint), erst ab P1.1, nicht blockierend für den Server-Pfad
- Modify: `docs/plans/index.md`, `docs/features/mobile-and-pwa.md` — Index-Eintrag, Verweis auf den zweiten Client
- Create: `docs/plans/evidence/2026-11-30-s0-android-auto.md` — S0-Nachweis (E3/E4/Template-Machbarkeit)

> Modulzuschnitt und Paketnamen sind ein **Vorschlag**; P1.1 ist der Entscheidungspunkt. Kein
> Modul darf ohne Not mehrere Slices zugleich bedienen.

## 1. Schnittübersicht, Abhängigkeiten und Aufwand

Aufwände sind Größenordnungen (Personentage), keine Zusage; Referenz für die Schätzung ist
`effort-estimator` (Text-Referenz, hier nicht aufgerufen).

| Slice | Inhalt | Aufwand | Abhängig von | Gate |
|---|---|---|---|---|
| **S0** | Go/No-Go-Spike: Play-Kategorie (E3), Mikrofon im projizierten Modus (E4), Car-App-Library-Hello-World + DHU | 2–3 PT | — | **Gate:** GO/NO-GO dokumentiert, sonst P4 entfällt |
| **P1** | Phone-Fundament: Projekt, Server-URL + Host-Bindung, Login/Refresh, Keystore, API-Client, Fehlerbilder | 8–10 PT | S0 nicht erforderlich (parallel möglich) | Login gegen frei konfigurierte URL, kein Crash bei falscher URL |
| **P2** | Capture: On-Device-STT, `suggestion.capture` inkl. Key-Enrollment/Revoke, Vorschlag/Bestätigung/Inbox, Offline-Queue + Idempotenz + Konfliktliste | 10–12 PT | P1 | AC-2…AC-5, AC-10, AC-11 belegt |
| **P3** | Interview & Suche: Multi-Interview (start/state/chat/propose/formalize), Offline-Turn-Queue (max. 5, sequenziell), Suche ≤ 5, Detailansicht | 6–8 PT | P1, P2 (Queue-Infrastruktur) | AC-6a/6b, AC-7 belegt |
| **P4** | Car-Surface **(nur bei S0 = GO)**: Templates, TTS, ein Primär-Tap, „Später", `CarUxRestrictions`, Assistant-Fallback | 5–7 PT | S0 = GO, P2 + P3 | AC-8, AC-9, AC-12 belegt |
| **P5** | Härtung/Abnahme: Gerätematrix, Threat-Model-Nachweise, Datenschutz-Nachweis, AC-1…AC-12-Mapping | 4–6 PT | P1–P4 (bzw. P1–P3 bei NO-GO) | Abnahme-Matrix vollständig, offene Punkte benannt |

**Summe:** ~35–46 PT inkl. S0; ohne Car (NO-GO) ~28–36 PT.

## 2. Slice S0 — Go/No-Go-Spike (Gate vor jeder Car-Arbeit)

Ziel: Die drei Annahmen der Spec §6.3 belegen oder widerlegen. Ergebnis ist ein Dokument in
`docs/plans/evidence/2026-11-30-s0-android-auto.md` mit **GO** oder **NO-GO** und Belegen
(Screenshots, DHU-Logs, Policy-Zitate, Datum, Geräte/Play-Console-Stand).

**Testumgebung:** Der Aufbau der Phone-/Android-Auto-Umgebung (drei Stufen T1 JVM, T2 Emulator,
T3 DHU; CI-Skizze, Grenzen, offene Entscheidungen D1–D3) steht in
[`2026-12-02-android-test-environment.md`](2026-12-02-android-test-environment.md). S0.2/S0.3
nutzen daraus T3 (DHU) für die Car-Screens und T1 für die Template-Validierung; der DHU-Aufbau ist
Teil des S0-Gates.

### Task S0.1 — Play-Kategorie klären (E3)
**Ziel:** Belastbare Antwort, welche Android-Auto-Kategorie Google für eine Requirements-/Capture-App
akzeptiert (Messaging / IoT / keine).
**Dateien/Module:** `docs/plans/evidence/2026-11-30-s0-android-auto.md` (Create).
**Schritte:** (1) Offizielle Kategorien-/Policy-Seiten und Auto-App-Qualitätskriterien zitieren;
(2) Gegenprobe im Play-Console-Formular des internen Test-Tracks (Screenshot); (3) Ableitung, welche
Template-Familie daraus folgt; (4) Restrisiko R1 (Review-Ablehnung) notieren.
**Testkriterium:** Manuell — Dokument enthält Kategorie, Quelle, Datum, Screenshot, und eine
eindeutige Aussage „zulässig / nicht zulässig / unklar mit Fallback".
**Abhängigkeiten:** keine.
**DoD:** Eintrag in Spec-Risikotabelle E3 auf „beantwortet" gesetzt (nur Verweis, keine Spec-Änderung nötig).

### Task S0.2 — Mikrofon im projizierten Modus (E4)
**Ziel:** Klären, ob eine Car-App-Library-App im projizierten Modus das Mikrofon nutzen darf, oder
nur der Assistant-Weg zulässig ist (bzw. nur Parked).
**Dateien/Module:** Evidence-Dokument, Versuchsaufbau im Hello-World aus S0.3.
**Schritte:** (1) Policy-/API-Stand zu Audio-Input in Car Apps recherchieren und zitieren;
(2) Hello-World mit `SpeechRecognizer`-Aufruf im DHU (Desktop Head Unit) testen;
(3) Verhalten bei aktiver Fahrt-Simulation (Parked vs. Driving) festhalten;
(4) Ergebnis in drei Stufen: `erlaubt` / `nur Assistant` / `nur Parked`.
**Testkriterium:** Manuell im DHU — dokumentierter Versuch mit Ergebnis, Fehlercode und Screenshot;
bei „nur Assistant" ist der Fallback-Pfad (AC-12) als einzig gangbarer Car-Weg belegt.
**Abhängigkeiten:** S0.3 (Hello-World).
**DoD:** E4 beantwortet, Konsequenz für P4 explizit benannt.

### Task S0.3 — Car-App-Library-Hello-World + Template-Machbarkeit + DHU
**Ziel:** Belegen, dass Capture- und Interview-Flow mit `PaneTemplate`/`MessageTemplate` +
`LongMessageTemplate` + TTS grundsätzlich abbildbar sind, und die Toolchain (DHU) steht.
**Dateien/Module:** Wegwerf-Hello-World **außerhalb** des Repos oder unter `.tmp/s0-car-hello/`
(nicht Teil des Produkt-Builds); Evidence-Dokument.
**Schritte:** (1) Minimal-Projekt mit Car App Service + `PaneTemplate`/`MessageTemplate`;
(2) TTS-Ansage einer Frage; (3) ein Primär-Tap + sekundäre „Später"-Aktion;
(4) `ListTemplate` mit 5 Einträgen; (5) `CarUxRestrictions`-Verhalten bei Driving-Simulation;
(6) DHU-Anbindung dokumentieren.
**Testkriterium:** Manuell — DHU-Screenshots der vier Screens, TTS hörbar, kein Crash, keine
Template-Verletzung in den Logs.
**Abhängigkeiten:** keine (kann parallel zu S0.1/S0.2 starten).
**DoD:** Hello-World reproduzierbar startbar; Aufwandsannahme für P4 bestätigt oder korrigiert.

**Gate S0:** Dokument mit GO/NO-GO, drei Fragen beantwortet, Belege vorhanden. **GO** → P4 wird
verbindlich (E5–E7). **NO-GO** → P4 entfällt, Assistant-Fallback (AC-12) bleibt; P2/P3 werden
unverändert weitergeführt. Ohne dieses Dokument startet keine P4-Task.
**Ausführung (D3, 2026-12-03):** Der Spike wird auf einer Maschine mit Android SDK + DHU +
Play-Console-Zugang ausgeführt. Das vollständige, ausführbare Runbook (Pakete, AVD, ADB-Forward,
DHU/Xvfb, Fragen, Belegliste, GO/NO-GO-Vorlage) steht in
[`evidence/2026-11-30-s0-android-auto.md`](evidence/2026-11-30-s0-android-auto.md) §3–§6.

> **Gate-Anpassung 2026-12-03 (AAOS):** S0 bleibt für **Projektion/DHU** `BLOCKED`. Auf dem
> AAOS-AVD `auto-car` ist die Car-App-Library-**Oberfläche** verifiziert (Demo: `ListTemplate` mit
> 3 Zeilen → Tap → `MessageTemplate`; siehe `docs/android-testumgebung.md` §6a). Deshalb wird
> **P4 ausschließlich als AAOS-UI** umgesetzt (`android/feature/car`): Templates, TTS, ein
> Primär-Tap + „Später", `CarUxRestrictions`, Assistant-Contract. **Nicht** umgesetzt/belegt:
> Projektion, Mikrofon im projizierten Modus, Driving-Simulation auf einer Head-Unit,
> Play-Kategorie. Kein GO. Abweichung: der Start nutzt `ListTemplate` statt `PaneTemplate`, weil
> die Bibliothek 1.7.0 Klick-Listener auf Pane-Rows ablehnt.

## 3. Slice P1 — Phone-Fundament

Ziel: Eine installierbare App, die sich gegen eine frei konfigurierte Server-URL anmeldet,
Tokens sicher hält und verständliche Fehler zeigt. Kein Capture, kein Interview.

### Task P1.1 — Projekt-Skelett und Modulschnitt
**Ziel:** Baubares Kotlin/Compose-Projekt mit den Modulen aus „File Structure", ohne Car-Abhängigkeit.
**Dateien/Module:** `android/settings.gradle.kts`, `android/build.gradle.kts`,
`android/gradle/libs.versions.toml`, `android/app/`, `android/core/network/` (leer), README-Stub.
**Schritte:** (1) Gradle-Wrapper + Version-Katalog pinnen; (2) `app`-Modul mit leerem Compose-Screen;
(3) `assembleDebug` + `lint` lokal grün; (4) optionaler CI-Job, der **nicht** required ist.
**Testkriterium:** `./gradlew :app:assembleDebug :app:lintDebug` grün; APK installierbar auf dem
Referenzgerät/Emulator.
**Abhängigkeiten:** keine (parallel zu S0).
**DoD:** Modulschnitt im Plan-Header bestätigt oder korrigiert; keine Server-Dateien geändert.

### Task P1.2 — Server-URL-Konfiguration und Host-Bindung (AC-1)
**Ziel:** Frei konfigurierbare Basis-URL, gespeicherter Host + Zertifikats-Fingerprint, Warnung und
explizite Bestätigung bei Abweichung; kein Auto-Redirect.
**Dateien/Module:** `core/auth/` (Host-Binding-Store), `app/` (Settings-Screen).
**Schritte:** (1) URL-Eingabe + Validierung (Schema, TLS-Pflicht); (2) erster Verbindungsaufbau
speichert Host + SPKI-/Zert-Fingerprint; (3) Abweichung → blockierende Warnung mit bewusster
Bestätigung; (4) Fehlerfälle: DNS, TLS, 4xx/5xx, Timeout → verständliche Meldung, kein Crash.
**Testkriterium:** Unit-Tests für URL-Validierung und Fingerprint-Vergleich; Instrumented-Test für
„falsche URL → Meldung, kein Crash"; manuell: Host-Wechsel verlangt Bestätigung.
**Abhängigkeiten:** P1.1.
**DoD:** AC-1 im Abnahme-Mapping als „belegt (P1)" eingetragen.

### Task P1.3 — Login, Refresh, Keystore (User-JWT)
**Ziel:** `POST /api/v1/auth/login/` + `POST /api/v1/auth/refresh/` mit sicherer Ablage und
stillerm Refresh; Logout lokal.
**Dateien/Module:** `core/auth/` (TokenStore, Authenticator), `app/` (Login-Screen).
**Schritte:** (1) Login-Request/-Response abbilden (Cookie-/Bearer-Pfad gemäß Bestand prüfen);
(2) Tokens im Android Keystore, nie in Logs; (3) 401 → Refresh → Retry genau einmal, dann Logout;
(4) Logout löscht Tokens (Queue/Capture-Key folgen in P2).
**Testkriterium:** Unit-Tests für Refresh-Interception (MockWebServer); Instrumented-Test:
Login gegen Dev-Stack, App-Neustart behält Session.
**Abhängigkeiten:** P1.1, P1.2.
**DoD:** Kein Token in Logcat/Absturzbericht nachweisbar (Grep im Test-Log).

### Task P1.4 — API-Client-Grundgerüst und Fehlermodell
**Ziel:** Einheitlicher HTTP-Client mit typisierten Fehlern (`VALIDATION_ERROR`,
`PRODUCER_CONTEXT_REQUIRED`, `CAPTURE_DISABLED`, 401/403/409/5xx, Offline), Retry-/Backoff-Policy
nur für idempotente Leseoperationen.
**Dateien/Module:** `core/network/`.
**Schritte:** (1) Serialisierung + Fehler-Mapping auf ein sealed Result; (2) Timeouts/Retry;
(3) Request-Logging **ohne** Bodies/Tokens; (4) Test-Doubles für alle Fehlercodes.
**Testkriterium:** Unit-Tests je Fehlercode; MockWebServer-Vertragstest gegen die echten
Response-Shapes aus Spec §3.
**Abhängigkeiten:** P1.3.
**DoD:** Fehlermodell ist die einzige Stelle, die HTTP-Codes interpretiert.

### Task P1.5 — Fehlerbilder und Leerzustände
**Ziel:** Jede Fehlerklasse aus P1.4 hat eine verständliche deutsche Meldung mit nächster Aktion.
**Dateien/Module:** `app/` (Compose-Screens), `core/network/` (Mapping).
**Schritte:** (1) Meldungstexte je Fehlercode; (2) Retry-/Einstellungen-Aktion; (3) keine rohen
Server-Texte im UI.
**Testkriterium:** Screenshot-/Compose-Tests je Zustand; manuell: Offline-Start zeigt Queue-Hinweis
statt Crash.
**Abhängigkeiten:** P1.4.
**DoD:** Kein unbehandelter Fehlerzustand in der Navigation.

**Gate P1:** App installierbar, Login/Refresh gegen Dev-Stack stabil, falsche URL ohne Crash,
Host-Wechsel bestätigungspflichtig.

## 4. Slice P2 — Capture

Ziel: Sprachnotiz → Transkript → `suggestion.capture` → Vorschlag → Bestätigung im Web-Posteingang;
offline verlustfrei über eine idempotente Queue.

### Task P2.1 — Backend A1: `CAPTURE_CLIENTS` erweitern
**Ziel:** `"android"` und `"android_auto"` als gültige Client-Labels; unbekannte Labels bleiben
`VALIDATION_ERROR`.
**Dateien/Module:** `backend/application/capture_service.py:89`;
`backend/application/tests/` (bestehende Capture-Tests).
**Schritte:** (1) Labels ergänzen; (2) Test: beide Labels akzeptiert; (3) Test: unbekanntes Label
weiterhin `VALIDATION_ERROR` mit Client-Liste; (4) prüfen, dass kein Drift-Test/Manifest berührt ist.
**Testkriterium:** pytest grün (`backend/application/tests`), kein `tool-manifest.json`-Diff.
**Abhängigkeiten:** keine — **kann als erster PR vor P1 laufen**.
**DoD:** Einzige Backend-Änderung des gesamten Plans; kein neuer Endpunkt.

### Task P2.2 — Capture-Key-Enrollment und Revoke
**Ziel:** Nach Login legt der Nutzer per JWT einen Agent-Capture-Key an (`principal_type:"agent"`,
`capture_enabled:true`, Write-Scope, `workspace_ids`-Fence, `expires_at`), prüft Laufzeit bei
App-Start und widerruft ihn bei Logout/Re-Enrollment.
**Dateien/Module:** `core/auth/` (CaptureKeyStore), `feature/capture/` (Enrollment-Dialog).
**Schritte:** (1) `POST /api/v1/api-keys/` mit JWT; (2) Key nur im Keystore, nie geloggt;
(3) `expires_at`-Check bei Start → Re-Enrollment-Aufforderung; (4) Logout → `DELETE /api/v1/api-keys/{id}/`
und lokales Löschen; (5) Kein Write-Rollenrecht → Capture deaktiviert, Suche/Interview bleiben (R2).
**Testkriterium:** Instrumented-Test gegen Dev-Stack: Enrollment, Revoke, abgelaufener Key →
Capture fällt auf „nur lokale Queue" zurück; Unit-Test für Rollen-/Fence-Fehlerpfad.
**Abhängigkeiten:** P1.3.
**DoD:** Capture-Key wird an keiner Stelle außer dem Capture-Client verwendet (Code-Grep-Beleg).

### Task P2.3 — On-Device-STT und Transkript-Pipeline (D2: kein Audio)
**Ziel:** Aufnahme → on-device Transkript. **Kein** Roh-Audio wird gespeichert oder übertragen.
**Dateien/Module:** `core/speech/`.
**Schritte:** (1) ausschließlich `createOnDeviceSpeechRecognizer` +
`isOnDeviceRecognitionAvailable`, kein Netzwerk-Erkenner als Fallback; (2) Zustandsautomat
`idle → recording → transcribing → done/error`; (3) Fehlerpfad: kein On-Device-Modell oder keine
Erkennung → klare Meldung, Texteingabe, kein Upload; (4) der `AudioBuffer`-Seam bleibt als
Test-/Zukunftsschnitt und wird in v1 nicht befüllt.
**Testkriterium:** JVM-Test des Zustandsautomaten mit Fake-Recognizer (inkl. „kein Audio im
Erfolgsfall"); Code-Grep belegt: kein `AudioRecord`/`MediaRecorder`, kein Multipart.
**Abhängigkeiten:** P1.1.
**DoD:** AC-10 konstruktiv belegt (kein Audio-Pfad); AC-4-Text liegt ausschließlich in der Queue.

### Task P2.4 — Capture-Aufruf, Vorschlag, Bestätigung, Inbox (AC-2, AC-3)
**Ziel:** `POST /api/v1/suggestions/capture/` mit Capture-Key; `created` ≥ 1 → Typ + Titel zeigen;
`skipped` → Grund erklären und Text für manuelles Erfassen behalten. Bestätigung läuft über den
bestehenden Web-Posteingang (AC-3), nicht in der App.
**Dateien/Module:** `feature/capture/` (ViewModel, Screens), `core/network/` (Capture-Client).
**Schritte:** (1) Request mit `workspace_id`, `text`, `client:"android"`, `idempotency_key`;
(2) Ergebnis-Rendering je `created`/`skipped`-Grund; (3) Deep-Link/Hinweis „im Web bestätigen";
(4) `PRODUCER_CONTEXT_REQUIRED`/`CAPTURE_DISABLED` → Re-Enrollment- statt Fehlertext.
**Testkriterium:** MockWebServer-Contract-Tests je Response-Fall; E2E/manuell: Capture erscheint im
Web-Posteingang, Bestätigen erzeugt einen Entwurf, der in der Web-App sichtbar ist.
**Abhängigkeiten:** P2.1, P2.2, P2.3.
**DoD:** AC-2 und AC-3 belegt (AC-3 mit Web-Gegenprobe).

### Task P2.5 — Offline-Queue, Verschlüsselung, Idempotenz (AC-4)
**Ziel:** 10 Minuten Flugmodus verlieren kein Capture; nach Verbindung wird jedes genau einmal
übertragen.
**Dateien/Module:** `core/queue/` (Room + SQLCipher, WorkManager).
**Schritte:** (1) Schema gemäß Spec §4.5 (`client_item_id`, `kind`, `payload`,
`created_at`, `attempts`, `last_error`, `state`); (2) `queued → sending → done/conflict`;
(3) exponentielles Backoff; (4) `client_item_id` → `idempotency_key`; (5) Replay ausschließlich des
Texts (D2: kein Audio im Eintrag).
**Testkriterium:** Instrumented-Test: 10 Captures offline, dann online → genau 10 Requests, 10×
`done`, keine Duplikate; Unit-Test für Backoff/State-Machine.
**Abhängigkeiten:** P2.3, P2.4.
**DoD:** AC-4 belegt (Testprotokoll + Logauszug ohne Roh-Audio).

### Task P2.6 — Konfliktliste und Sichtbarkeit (AC-5, AC-11)
**Ziel:** `409`/`400` markiert den Eintrag als `conflict` und zeigt ihn sichtbar; kein stiller Drop.
Logout löscht JWT, Capture-Key und Queue und widerruft den Key serverseitig.
**Dateien/Module:** `feature/capture/` (Konflikt-Inbox), `core/queue/`, `core/auth/`.
**Schritte:** (1) Konfliktliste mit Grund + Roh-Transkript; (2) Aktionen: erneut senden / verwerfen /
Text kopieren; (3) Logout-Sequenz inkl. Revoke + lokalem Wipe (AC-11).
**Testkriterium:** Instrumented-Test: erzwungener 409 → Eintrag `conflict`, sichtbar, nach „erneut"
`done`; Logout-Test: Queue leer, Key serverseitig widerrufen.
**Abhängigkeiten:** P2.5.
**DoD:** AC-5 und AC-11 belegt.

**Gate P2:** Eine Sprachnotiz erzeugt online einen Vorschlag; offline geht nichts verloren; Konflikte
sind sichtbar; kein Roh-Audio auf Gerät oder Server.

## 5. Slice P3 — Interview und Suche

Ziel: Mehrtypiges Interview online mit Resume, offline gepufferte Chat-Turns (max. 5, sequenziell),
Suche mit ≤ 5 Treffern und Detailansicht.

### Task P3.1 — Interview starten und fortsetzen (AC-6a)
**Ziel:** `POST /api/v1/interviews/` mit `{workspace_id, session_kind:"multi"}` und Resume über
`GET /api/v1/interviews/{id}/state/` nach App-Neustart.
**Dateien/Module:** `feature/interview/`.
**Schritte:** (1) Start + Session-Liste; (2) `state`-Rendering (Phase, letzte Frage);
(3) Session-ID lokal persistieren; (4) Neustart → Resume ohne Datenverlust.
**Testkriterium:** Instrumented/MockWebServer: Start → Kill → Resume zeigt dieselbe Frage;
manuell gegen Dev-Stack.
**Abhängigkeiten:** P1.4.
**DoD:** AC-6a belegt.

### Task P3.2 — Chat-Turn, Propose, Formalize
**Ziel:** `POST /interviews/{id}/chat/` pro Turn, `GET .../propose/` und `POST .../formalize/` mit
`confirmed_proposal` — `formalize` **nur** am Schreibtisch/online, nie im Auto.
**Dateien/Module:** `feature/interview/`.
**Schritte:** (1) Chat-Turn + Antwort rendern; (2) Propose anzeigen; (3) `answer` **nicht** verwenden
(Multi wirft `ValidationError`); (4) Formalize-Aktion mit Bestätigungsdialog und Fehlerpfaden.
**Testkriterium:** Contract-Tests gegen die vier Endpunkte; manuell: formalize erzeugt Artefakt,
das im Web sichtbar ist.
**Abhängigkeiten:** P3.1.
**DoD:** Kein `answer`-Aufruf im Code (Grep-Beleg).

### Task P3.3 — Offline-Turn-Queue (AC-6b)
**Ziel:** Offline eingegebene Antworten werden als Chat-Turns gepuffert (max. 5), nach Verbindung
strikt sequenziell gesendet; die App erfindet offline keine neuen Fragen.
**Dateien/Module:** `core/queue/` (Kind `interview_turn`), `feature/interview/`.
**Schritte:** (1) Puffertiefe 5 mit sichtbarem Zähler; (2) „zur letzten Frage"-Hinweis; (3) Replay
Turn 1..n sequenziell, Antwort abwarten; (4) Konflikt stoppt die Session-Queue und verlangt
Nutzerentscheidung; (5) Puffer erschöpft → „weiter, wenn online", keine erfundene Frage.
**Testkriterium:** Instrumented-Test: 5 Turns offline → online → Reihenfolge belegt (Server-Log),
6. Turn offline abgewiesen; Konflikt-Test stoppt die Queue.
**Abhängigkeiten:** P2.5 (Queue-Infrastruktur), P3.2.
**DoD:** AC-6b belegt.

### Task P3.4 — Suche und Detailansicht (AC-7)
**Ziel:** `GET /api/v1/search/?workspace_id=…&q=…&limit=5` mit JWT; max. 5 Treffer, Tap öffnet
Detailansicht.
**Dateien/Module:** `feature/search/`.
**Schritte:** (1) Suchfeld (Tastatur im Stand) und Sprachsuche; (2) `limit=5` fest; (3) Trefferliste
+ Detailansicht (bestehende Felder, keine neue Fachlogik); (4) Latenz-/Leerzustand.
**Testkriterium:** Contract-Test; manuell: ≤ 5 Treffer, Detail öffnet, Latenz ≤ 2 s im typischen
Workspace (E4).
**Abhängigkeiten:** P1.4.
**DoD:** AC-7 belegt.

**Gate P3:** Interview online fortsetzbar, offline Turns verlustfrei und in Reihenfolge, Suche ≤ 5.

## 6. Slice P4 — Car-Surface (nur bei S0 = GO)

Ziel: Alle Flows per TTS + höchstens einem primären Tap; „Später" immer sekundär; keine Texteingabe,
keine Liste > 5.

### Task P4.1 — Car-Modul, Manifest, Start-/Capture-Template
**Ziel:** `feature/car/` mit Car App Service, `PaneTemplate` (Start: Sprachnotiz / Interview / Suchen)
und `MessageTemplate`/`LongMessageTemplate` für Capture-Zustand und Ergebnis.
**Dateien/Module:** `android/feature/car/`.
**Schritte:** (1) Car-Modul + `CarAppService`/`Session`; (2) Start-Template mit drei Aktionen;
(3) Capture-Zustand mit einem Primärknopf; (4) Ergebnis-Template „2 Punkte notiert. Prüfen am
Schreibtisch."; (5) Kategorie/Manifest gemäß S0.1.
**Testkriterium:** DHU: drei Screens erreichbar, kein Crash, Template-Validierung grün.
**Abhängigkeiten:** S0 = GO, P2.4.
**DoD:** S0-Aufwandsannahme bestätigt/korrigiert.

### Task P4.2 — Interview im Auto, TTS, „Später" (AC-8)
**Ziel:** Eine Frage per TTS, Antwort per Sprache, Primärknopf; „Später" als sekundäre Aktion lässt
die Session `in_progress`.
**Dateien/Module:** `feature/car/`, `core/speech/` (nur Lesen).
**Schritte:** (1) TTS der letzten Frage; (2) Aufnahme + `chat`-Turn; (3) „Später" → Session bleibt,
Resume über `state`; (4) Ergebnis-Template.
**Testkriterium:** DHU/manuell: Frage hörbar, ein Tap genügt, „Später" führt zurück; Car-Capture
≤ 45 s (E7).
**Abhängigkeiten:** P4.1, P3.2.
**DoD:** AC-8 im DHU-Protokoll belegt.

### Task P4.3 — `CarUxRestrictions`-Gate (AC-9)
**Ziel:** Bei aktiver Einschränkung nur erlaubte Interaktionen (TTS + ein Tap); keine langen Texte,
keine Listen > 5, keine Animationen.
**Dateien/Module:** `feature/car/`.
**Schritte:** (1) `CarUxRestrictionsManager` beobachten; (2) UI-Zustände degradieren statt crashen;
(3) Driving-Simulation im DHU.
**Testkriterium:** DHU: Driving-Simulation → nur erlaubte Aktionen, 0 Verstöße (E6).
**Abhängigkeiten:** P4.1.
**DoD:** AC-9 und E6 belegt.

### Task P4.4 — Assistant-Fallback und Dedupe-Nachweis (AC-12)
**Ziel:** Assistant-Fallback nutzt denselben Capture-Contract; wiederholte Auslösung erzeugt bei
offenem Vorschlag keinen zweiten (Server-Dedup), nach Acceptance ist derselbe Text erneut vorschlagbar.
**Dateien/Module:** `feature/car/` (Intent-/Fallback-Pfad), kein Backend.
**Schritte:** (1) Fallback-Einstieg auf `suggestion.capture` mit `client:"android_auto"`;
(2) Nachweis über zwei Auslösungen bei offenem Vorschlag; (3) Nachweis nach Acceptance.
**Testkriterium:** Contract-Test + manuell: 2. Aufruf → kein neuer Vorschlag; nach Accept → neuer
Vorschlag.
**Abhängigkeiten:** P2.4, P2.1.
**DoD:** AC-12 belegt; Fallback funktioniert auch bei NO-GO für die übrige App unverändert.

**Gate P4:** Car-Review-Kriterien E5–E7 adressiert; bei NO-GO entfällt der Slice vollständig und P5
prüft nur die Phone-Kriterien.

## 7. Slice P5 — Härtung und Abnahme

### Task P5.1 — Gerätematrix
**Ziel:** Belegte Läufe auf definierter Matrix (min. 1 Gerät je Android-Major, 1 Emulator, 1 Gerät
mit/ohne on-device-STT-Modell; Auto nur bei GO mit DHU + 1 Head-Unit).
**Dateien/Module:** `docs/plans/evidence/` (Testprotokoll), kein Produktcode.
**Schritte:** Matrix festlegen, Läufe protokollieren, Abweichungen als Issues erfassen.
**Testkriterium:** Manuell — Matrix vollständig, jeder Lauf mit Datum/Build/Gerät.
**Abhängigkeiten:** P1–P4.
**DoD:** Keine Zeile „nicht getestet" ohne benanntes Risiko.

### Task P5.2 — Threat-Model-Nachweise (Host-Bindung, Remote-Revoke, Wipe)
**Ziel:** Die vier Threat-Model-Antworten aus Spec §7.2 sind mit Tests belegt, nicht nur behauptet.
**Dateien/Module:** Tests in `core/auth/`, `core/queue/`; Evidence-Dokument.
**Schritte:** (1) Host-Bindung: Abweichung blockiert (Test); (2) Remote-Revoke: Key widerrufen →
Capture fällt auf Queue zurück; (3) Remote-Wipe: Logout/Revoke löscht Queue + Transkripte;
(4) MITM/TLS-Pflicht nachweisen (kein Klartext).
**Testkriterium:** Instrumented/Unit-Tests je Nachweis + Protokoll.
**Abhängigkeiten:** P2.6, P1.2.
**DoD:** Jede Zeile der Spalte „Was tust du dagegen?" hat einen Testverweis.

### Task P5.3 — Datenschutz-Nachweis (kein Audio, AC-10/D2)
**Ziel:** Nachweis, dass die App **keinen** Audio-Pfad besitzt: kein Puffer, kein Upload.
**Dateien/Module:** Evidence-Dokument, Instrumented-Test.
**Schritte:** (1) Code-Grep-Beleg (`AudioRecord|MediaRecorder|multipart|audio` → nur Doku/Tests);
(2) Dateisystem-Scan nach einer Sprachaufnahme auf dem Referenzgerät (keine Audiodatei);
(3) Server-Request-Dump: ausschließlich JSON-Textfelder; (4) Online- und Offline-Lauf.
**Testkriterium:** Beide Läufe belegt; kein Multipart-Body, keine Audiodatei, kein `audio_ref`.
**Abhängigkeiten:** P2.3, P2.5.
**DoD:** AC-10 konstruktiv und am Gerät belegt (kein Audio-Pfad).

### Task P5.4 — AC-Mapping, Doku, REQ-Vergabe
**Ziel:** AC-1…AC-12 vollständig auf Tasks/Tests abgebildet; `docs/features/mobile-and-pwa.md`
verweist auf den zweiten Client; REQ-Vorschläge `REQ-L2-AND-001…006` sind dem `requirements`-Agenten
übergeben (Vergabe erst nach Plan-Freigabe).
**Dateien/Module:** `docs/features/mobile-and-pwa.md`, `docs/plans/index.md` (Status), Abnahme-Matrix.
**Schritte:** (1) Matrix AC → Task → Testart → Beleg; (2) offene ACs/Risiken explizit listen;
(3) Doku-Absatz; (4) REQ-Übergabe dokumentieren.
**Testkriterium:** Matrix ohne Lücke; jede Zeile nennt Task und Belegort.
**Abhängigkeiten:** P1–P4 (bzw. P1–P3).
**DoD:** Abnahme-Review durch `validator`; Status im Plan-Index aktualisiert.

**Gate P5:** Abnahme-Matrix vollständig, Restpunkte benannt, kein AC als „erfüllt" ohne Beleg.

## 8. Teststrategie

Bestehende Suiten bleiben unverändert; der Android-Client ergänzt sie, er ersetzt nichts.

| Ebene | Bestehend (Referenz) | Neu für diesen Plan |
|---|---|---|
| Backend | `backend/**/tests` (pytest 9) — insbesondere Capture-Tests | Ein Testfall-Paar für `android`/`android_auto` und ein Negativfall für unbekannte Labels (P2.1). Keine weiteren Backend-Tests nötig. |
| API-Contract | OpenAPI (`/api/schema/`), bestehende Contract-Tests | MockWebServer-Contract-Tests gegen die in Spec §3 belegten Response-Shapes (Capture, Interview, Suche, Auth, API-Keys). |
| Frontend Web | Vitest | **Keine** Änderung. Nur Gegenprobe: bestätigter Vorschlag erscheint in der Web-App (AC-3). |
| E2E Web | `e2e/tests/*` (Playwright, 4 Shards) | Keine neuen Specs im Web-Baum. AC-3/AC-12 werden manuell gegen den Dev-Stack gegengeprüft, nicht als Web-E2E dupliziert. |
| Android Unit | — | JVM-Unit-Tests (JUnit/Kotest o. ä.): URL-/Fingerprint-Validierung, Fehler-Mapping, Queue-State-Machine, Backoff, Key-Expiry. |
| Android Instrumented | — | AndroidX-Test: Keystore-Ablage, Queue-Persistenz/Verschlüsselung, STT-State-Machine (Fake-Recognizer), Resume nach Prozess-Kill. |
| Android UI | — | Compose-Tests je Fehler-/Leerzustand; Screenshot-Vergleich optional, nicht Abnahmekriterium. |
| DHU (Auto) | — | Nur bei S0 = GO: Screenshots/Logs je Template, Driving-Simulation für `CarUxRestrictions`, TTS-Nachweis. |
| Manuell/ Gerät | — | Gerätematrix (P5.1), kein-Audio-Nachweis (P5.3), Host-Wechsel (AC-1), Latenzen E1/E4, Offline 10 min (AC-4). |

**Grundsatz:** Jede Task nennt genau eine primäre Testart. Ein AC ohne ausführbaren Beleg gilt als
offen; „manuell" ist zulässig, aber nur mit Protokolleintrag (Datum, Build, Gerät, Ergebnis).

## 9. Risiken und Entscheidungen

| ID | Punkt | Stand | Konsequenz im Plan |
|---|---|---|---|
| **E1** | Capture-Credential | **entschieden (a):** Agent-Capture-Key, `capture_enabled`, Fence, kurze Laufzeit; Acceptance serverseitig gesperrt | P2.2; Residualrisiko (Write-Scope erbt Eigentümerrollen) in P5.2 dokumentiert |
| **E2** | Speech-to-Text | **entschieden (a), durch D2 eingeschränkt:** on-device `SpeechRecognizer` only, **kein** Audio-Puffer, **kein** whisper.cpp; Server-STT bleibt v1.1-Option | P2.3; Geräte ohne On-Device-Modell nutzen Texteingabe |
| **E3** | Play-Kategorie | **S0-Gate** | S0.1; ohne Ergebnis keine P4-Task |
| **E4** | Mikrofon im projizierten Modus | **S0-Gate** | S0.2; „nur Assistant" ⇒ P4 reduziert auf Assistant-Fallback (P4.4) |
| **E7** | PKCE/Device-Enrollment | **später**; v1 = API-Key | P1.3/P2.2 bauen den Login so, dass ein späterer PKCE-Austausch das Credential-Modell nicht ändert |
| **R1** | Google-Review lehnt Car-Oberfläche ab | offen | NO-GO-Pfad ist vollständig definiert (P1–P3 + P5 ohne P4); Phone-App bleibt nutzbar |
| **R2** | STT-Qualität bei Fahrgeräuschen | offen | P5.1-Gerätematrix misst es; Fachwörterbuch/Server-Korrektur ist v1.1, nicht geplant |
| **R3** | Zwei Codebasen | bewusst akzeptiert | Dünner Client; Contracts geteilt; keine Duplizierung von Fachlogik (P1.4/P2.1 begrenzen die Fläche) |

**Zusätzlich zu beobachten:** Capture-Key-Enrollment setzt eine **Write-Rolle** in mindestens einem
Workspace voraus (Spec §4.1, R2) — reine Viewer können lesen/suchen/interviewen, aber nicht capturen.
Das ist eine Produktentscheidung, kein Planrisiko; P2.2 muss den Fall sauber erklären.

## 10. Traceability

Alle Tasks: `spec-id: SPEC-android-capture-app`. Zuordnung der REQ-Vorschläge aus Spec §10
(Vergabe durch `requirements` **nach** Plan-Freigabe):

| REQ-Vorschlag | Inhalt | Tasks | AC |
|---|---|---|---|
| `REQ-L2-AND-001` | Nativer Android-Client, frei konfigurierbare Server-URL | P1.1–P1.5 | AC-1 |
| `REQ-L2-AND-002` | Voice-Capture über `suggestion.capture` inkl. Typ-Vorschlag | S0.2, P2.1–P2.6 | AC-2, AC-3, AC-4, AC-5 |
| `REQ-L2-AND-003` | Mobiles Interview mit Resume und Offline-Queue | P3.1–P3.3 | AC-6a, AC-6b |
| `REQ-L2-AND-004` | Android-Auto-Darstellung (Car App Library) + Assistant-Fallback | S0.1–S0.3, P4.1–P4.4 | AC-8, AC-9, AC-12 |
| `REQ-L2-AND-005` | Suche und Push im Bestand | P3.4 | AC-7 |
| `REQ-L2-AND-006` | Datenschutz: nur Transkript, verschlüsselte Queue | P2.3, P2.5, P5.2, P5.3 | AC-4, AC-10, AC-11 |

**Finale Vergabe (2026-12-04, D-11):** `004` = Suche, `005` = Car-Surface/AAOS, `006` = Barrierefreiheit/i18n/Cleartext-Trennung; Datenschutz und „kein Roh-Audio" gehören zu `002`. Maßgeblich ist die SE-Zelle `docs/se/L1/Gesamtsystem/L2/AndroidClientSystem/`.

Vollständige AC-Abdeckung: AC-1 (P1.2), AC-2 (P2.4), AC-3 (P2.4), AC-4 (P2.5), AC-5 (P2.6),
AC-6a (P3.1), AC-6b (P3.3), AC-7 (P3.4), AC-8 (P4.2), AC-9 (P4.3), AC-10 (P2.3/P5.3),
AC-11 (P2.6), AC-12 (P4.4). **Kein AC ohne Task; keine Task ohne AC oder Gate-Bezug.**

## 11. Nicht-Ziele — ausdrücklich **nicht** geplant

- **Kein Merge von Artefakten** (Spec §1.3, gestrichen — kein Endpoint, kein Nutzen).
- **Kein Sprachdiagramm** (E8, v1.1).
- **Kein voller Offline-Lesemodus** — nur Schreib-Queue für Capture und Interview-Turns.
- **Kein iOS**, kein öffentliches Play-Listing (nur interner Test-Track + MDM).
- **Keine neuen Endpunkte, keine neuen Artefakttypen, kein neues Klassifikationsmodell.**
- **Keine Änderung an Web-App, PWA oder MCP-Tool-Oberfläche**; kein neues MCP-Tool.
- **Kein Server-STT**, keine Cloud-Transkription, kein Audio-Upload und **kein Audio-Puffer**
  (D2, 2026-12-03).
- **Kein Offline-`formalize`**, kein Offline-Prefetch von Interview-Fragen.
- **Kein PKCE-/Device-Authorization-Flow** (E7, später) — der Login wird nur so geschnitten, dass er
  später austauschbar ist.
- **Keine Car-Arbeit vor S0** — Kategorie/Mikrofon/Template sind Nachweis-Tasks, keine Features.

## 12. Reihenfolge, erster PR und Re-Planung

1. **Erster PR: P2.1** (`CAPTURE_CLIENTS`) — klein, unabhängig, einzige Backend-Änderung; entkoppelt
   Server-Freigabe von der App.
2. **Parallel: S0** (2–3 PT) und **P1** — S0 blockiert nur P4, nicht das Phone-Fundament.
3. **P2 → P3** sequenziell (P3 nutzt die Queue-Infrastruktur aus P2.5).
4. **P4 nur bei S0 = GO**; bei NO-GO direkt zu P5 mit reduziertem Abnahmeumfang.
5. **P5** zum Schluss; Evidence-Dokumente wachsen parallel mit (S0, P5.1–P5.3).

**Re-Planung (verbindlich):**
- Nach **S0**: P4-Aufwand und -Umfang an das Ergebnis anpassen oder P4 streichen.
- Nach **P1**: Modulschnitt und CI-Job bestätigen; Aufwand P2/P3 auf Basis der realen Client-Komplexität
  nachziehen.
- Nach **P2**: prüfen, ob P3 die Queue unverändert nutzen kann oder ein Schema-Update braucht.
- Nach **P4.1**: bestätigen, dass die Template-Wahl aus S0 tragfähig ist; sonst P4 neu schneiden.
- Der Plan ist **nicht eingefroren**: Annahmen, Reihenfolge und Aufwände werden an jedem Gate
  geprüft und im Dokument fortgeschrieben.

## Self-Review

- **Leitplanke eingehalten:** genau eine additive Backend-Änderung (P2.1), keine neuen Endpunkte,
  keine neuen Fachfeatures; S0 ist als Nachweis-Task (GO/NO-GO) modelliert, nicht als Implementierung.
- **Jede Task hat:** Ziel, Dateien/Module, Schritte, ein messbares Testkriterium, Abhängigkeiten, DoD.
- **Jede Task mappt auf eine Rolle:** `senior-developer` (S0-Begleitung, P1, P2.2–P2.5, P4),
  `developer` (P1.4/P1.5, P3.4, P5.4-Doku), `tester` (Unit/Instrumented-Anteile),
  `requirements` (REQ-Vergabe), `security-auditor` (P5.2-Review), `validator` (P5-Gate),
  `documenter` (Doku-Absatz). Manuelle Geräte-/DHU-Läufe sind als solche gekennzeichnet.
- **Keine Dateiüberlappung** innerhalb eines Slices außer bewusst geteilten Modulen
  (`core/queue/` in P2.5/P2.6/P3.3, `feature/car/` in P4.*) — dort sequenziell, nicht parallel.
- **AC-Abdeckung** AC-1…AC-12 vollständig (§10), inkl. AC-6a/6b getrennt.
- **Kein `pipeline_stages`** gesetzt, Begründung im Kopf (schnittweiser Dispatch, kein
  `plan-driven`-Lauf) — bewusst, um den `fallback_agent` zu vermeiden.
