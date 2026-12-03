---
type: STRATEGY
title: "Android-Client P1–P3: Umsetzungs- und Abnahme-Stand"
status: partial
date: 2026-12-03
author_agent: developer
plan: "docs/plans/2026-11-30-android-capture-app.md"
spec_id: SPEC-android-capture-app
---

# Android-Client P1–P3 — Umsetzungs- und Abnahme-Stand

Bezug: `docs/specs/2026-11-30-android-capture-app-design.md` (`SPEC-android-capture-app`),
`docs/plans/2026-11-30-android-capture-app.md`, `docs/plans/2026-12-02-android-test-environment.md`.

> **Ehrliche Einordnung (aktualisiert 2026-12-03):** Der Quellcode für P2.1, P1, P2 und P3 ist
> geschrieben **und lokal verifiziert**. Auf der Perf-Sandbox liefen
> `:core:network|auth|queue|speech:testDebugUnitTest :app:testDebugUnitTest :app:lintDebug
> :app:assembleDebug` → **BUILD SUCCESSFUL**, **60 Tests / 0 Fehler / 0 skipped**, Lint
> **0 Fehler** (47 Warnungen), Debug-APK **25 MB**; der Keystore-Instrumented-Test lief **1/1** auf
> AVD `auto2` (API 35). **Nicht** ausgeführt: die Backend-pytest-Fälle (P2.1) in dieser Sitzung,
> weitere Instrumented-Tests (Room/SQLCipher, Compose-UI, STT-Fake), Gerätematrix, E2E gegen den
> Dev-Stack und S0/DHU. „Belegt" heißt unten: durch den genannten Lauf verifiziert — sonst steht es
> ausdrücklich dabei.

## 0. Nutzerentscheidungen 2026-12-03

- **D2 — kein Roh-Audio in v1.** Kein Audio-Puffer, kein Upload; on-device `SpeechRecognizer`
  ausschließlich dort, wo das Gerät ihn anbietet (Android 12+ mit Modell), sonst klare Meldung +
  Texteingabe. AC-4/AC-10 sind in Spec §0/§5.2/§8 neu gefasst; die frühere „G1"-Lücke ist damit
  eine bewusste Scope-Entscheidung (siehe §5.0).
- **D3 — S0 wird auf einer geeigneten Maschine ausgeführt; P4 bleibt gated.** Das ausführbare
  Runbook liegt in `2026-11-30-s0-android-auto.md` §3–§5. Auf der Perf-Sandbox blockiert der
  Android-Auto-Stub jede Projektion (S0.2 nicht testbar, S0.3 blockiert, S0.1 braucht Play
  Console) → **S0 bleibt BLOCKED, nicht NO-GO**; kein P4-Code in diesem PR.

## 1. Schnitt-Status

| Schnitt | Inhalt | Zustand |
|---|---|---|
| **P2.1** | `CAPTURE_CLIENTS` + `android`/`android_auto`; MCP-Enum; Manifest-Enum; Service-/REST-/MCP-Tests | geschrieben; Backend-Tests geschrieben, in dieser Sitzung **nicht** ausgeführt (CI führt sie aus) |
| **S0** | Car-Hello-World + Runbook | Quellcode + Runbook vorhanden (`.tmp/s0-car-hello/`, gitignored); **Gate = BLOCKED**, nicht GO → siehe `2026-11-30-s0-android-auto.md` |
| **P1.1** | Gradle-Projekt, 8 Module, Version-Katalog, README | **gebaut** (BUILD SUCCESSFUL, 25 MB APK) |
| **P1.2** | Server-URL + Host-/Fingerprint-Bindung, TLS-Pflicht | Unit-Tests **grün** (ServerUrl 6, HostBinding 7) |
| **P1.3** | Login/Refresh/Logout, Keystore, Retry-once | Unit-Tests **grün** (AuthenticatedCaller 4, SessionStore 5); Keystore instrumented **1/1** |
| **P1.4** | HTTP-Fassade, typisiertes Fehlermodell, Retry/Backoff | Unit- + Contract-Tests **grün** (ErrorMapping 7, ApiContract 4, CookieJar 5) |
| **P1.5** | Deutsche Meldungen + nächste Aktion je Fehlerklasse | geschrieben (`UserFacingText`), im UI nicht durch Compose-Test abgedeckt |
| **P2.2** | Capture-Key-Enrollment/Revoke, Expiry-Check, Rollen-Fehlerpfad | geschrieben; Expiry/Redaktion unit-getestet |
| **P2.3** | On-Device-STT hinter Interface, Zustandsautomat, Fake-Recognizer | Unit-Tests **grün** (SpeechStateMachine 8) |
| **P2.4** | `suggestion.capture`, created/skipped-Rendering, kein Accept in der App | Contract-Test **grün**; Web-Gegenprobe offen (E2E) |
| **P2.5** | Queue (Room + SQLCipher + WorkManager), Idempotenz, Backoff | State-Machine-Tests **grün** (QueueEngine 10, Backoff 4) |
| **P2.6** | Konfliktliste, Resend/Discard, Logout-Wipe | unit-getestet (Konflikt/Resend/Clear); Instrumented-Wipe offen |
| **P3.1–P3.3** | Multi-Interview, Resume, Offline-Turn-Puffer (5, sequenziell) | Puffer-/Ordnungstests **grün**; Contract-/Gerätetest offen |
| **P3.4** | Suche ≤ 5, Detailansicht | Contract-Test **grün** (`limit=5`); Latenz-/Gerätetest offen |
| **P4** | Car-Surface | **nicht gebaut** (S0 ≠ GO) |
| **P5** | Matrix, Threat-Model, Doku | Matrix unten; Geräte-/DHU-/E2E-Läufe **offen** |

## 2. Dateien (Auszug)

| Bereich | Pfad |
|---|---|
| Backend P2.1 | `backend/application/capture_service.py`, `backend/mcp_server/tools/suggestion.py`, `docs/agent-templates/tool-manifest.json` |
| Tests P2.1 | `backend/application/tests/test_capture_service.py`, `backend/rest_api/tests/test_suggestion_capture_views.py` |
| Android Build | `android/settings.gradle.kts`, `android/build.gradle.kts`, `android/gradle/libs.versions.toml` |
| Netz/Fehler/Verträge | `android/core/network/src/main/java/.../{ApiResult,ErrorMapping,ServerUrl,PersistentCookieJar,HttpClients,ApiClient,Dto,ReqogniLoomApi}.kt` |
| Auth/Keystore/Bindung | `android/core/auth/.../{SecretCipher,SecureStore,SessionStores,CaptureKeyStore,HostBinding,AuthRepository,CaptureKeyEnroller}.kt` |
| Queue | `android/core/queue/.../{QueueModel,QueueStore,BackoffPolicy,QueueEngine,RoomQueueStore,QueueSync,QueuePayloadCodec}.kt` |
| STT | `android/core/speech/.../{SpeechModel,SpeechStateMachine,OnDeviceSpeechTranscriber,TranscriptPipeline}.kt` |
| Features | `android/feature/{capture,interview,search}/...` |
| App | `android/app/.../{ReqogniLoomApp,MainActivity,AppContainer,ApiQueueSender}.kt`, `android/app/.../ui/*` |
| CI | `.github/workflows/android.yml` (nicht required) |
| Doku | `android/README.md`, dieses Dokument |

## 3. Was die Tests behaupten (und was sie nicht tun)

**Lokaler Lauf 2026-12-03** (Perf-Sandbox, JDK 17, Gradle 8.11.1):
`gradle :core:network:testDebugUnitTest :core:auth:testDebugUnitTest
:core:queue:testDebugUnitTest :core:speech:testDebugUnitTest :app:testDebugUnitTest
:app:lintDebug :app:assembleDebug` → **BUILD SUCCESSFUL** (354 actionable tasks), **60 Tests,
0 Fehler, 0 errors, 0 skipped**, Lint **0 Fehler / 47 Warnungen**, APK 25 MB.
`:app:testDebugUnitTest` ist `NO-SOURCE` (keine App-Unit-Tests). Der Keystore-Instrumented-Test
lief separat auf AVD `auto2` (API 35): **1/1**.

| Suite | Prüft | Läuft auf | Anzahl / Ergebnis |
|---|---|---|---|
| `core/network/ServerUrlTest` | https-Pflicht, Loopback-Ausnahme, Pfad-Präfix, Ablehnungen | JVM | 6 · grün |
| `core/network/ErrorMappingTest` | 400/401/MFA/403/404/409/429/5xx → Kind, Code, Details, deutsche Meldung, Exception-Mapping | JVM | 7 · grün |
| `core/network/ApiContractTest` | echter OkHttp-Engine gegen MockWebServer: Capture-Body inkl. `client`/`idempotency_key`, `X-API-Key` **ohne** Cookie, Login-Cookies + `X-CSRFToken` beim Refresh, 409 als typisierter Konflikt, `limit=5` | JVM | 4 · grün |
| `core/network/CookieJarTest` | Cookie-Persistenz pro Pfad, Ersatz gleichen Namens, Expiry, `hasSessionCookies` | JVM | 5 · grün |
| `core/auth/HostBindingTest` | TOFU-Bindung, Host-/Fingerprint-Wechsel blockiert, Bestätigen/Ablehnen, Gate | JVM | 7 · grün |
| `core/auth/AuthenticatedCallerTest` | genau ein Refresh-Retry, kein Loop, Konflikt ohne Retry | JVM | 4 · grün |
| `core/auth/SessionStoreTest` | Cookie-Roundtrip, kaputter Blob, Key-Redaktion in `toString`, Expiry, Settings | JVM | 5 · grün |
| `core/auth/KeystoreSecretCipherTest` | echter Android-Keystore: Ciphertext ≠ Klartext, frischer IV, Roundtrip | Instrumented (API 35) | 1 · grün |
| `core/queue/QueueEngineTest` | Retry mit Backoff, kein Doppel-Send, DONE, Konflikt + Resend, 5-Turn-Puffer, Reihenfolge, Konflikt stoppt Session, Audio-Löschung, Wipe | JVM | 10 · grün |
| `core/queue/BackoffPolicyTest` | exponentiell, Cap, Jitter-Band | JVM | 4 · grün |
| `core/speech/SpeechStateMachineTest` | Erfolg löscht Audio, Fehler behält es, leerer Text = Fehler, Cancel löscht, Pipeline | JVM | 8 · grün |
| P2.1 (pytest) | beide neuen Labels akzeptiert; unbekanntes Label `VALIDATION_ERROR` mit Label-Liste ohne Modellaufruf; MCP-Enum == Service-Katalog | pytest | **nicht lokal ausgeführt** (CI) |

**Nicht vorhanden:** Instrumented-Tests jenseits des Keystore-Roundtrips (Room/SQLCipher,
Compose-UI, Fake-Recognizer im Emulator), Compose-Screenshot-Tests, E2E gegen den Dev-Stack,
Gerätematrix.

## 4. AC-Matrix (Stand: JVM + Keystore verifiziert, Rest offen)

| AC | Umsetzung | Beleg | Status |
|---|---|---|---|
| AC-1 | Freie URL, Validierung, Host-/Fingerprint-Warnung, keine Redirects (`followRedirects=false`) | `ServerUrlTest` (6), `HostBindingTest` (7) | **grün (JVM)**; Gerätetest offen |
| AC-2 | `created`→Typ/Titel-Hinweis; `skipped`→Grund; Text bleibt bei Ablehnung; kein stiller Verlust | `CaptureRepository.summarize`, `ApiContractTest` (4) | Contract grün; Web-Gegenprobe offen (AC-3) |
| AC-3 | Bestätigung nur im Web (App zeigt Hinweis, kein Accept-Aufruf) | Code-Grep: kein `suggestion.accept` in `android/` | strukturell; Web-E2E offen |
| AC-4 | Queue + `client_item_id`→`idempotency_key`, ein Retry sendet dieselbe ID; **nur Text, kein Audio-Puffer (D2)** | `QueueEngineTest` (10), `ApiQueueSender` | **grün (JVM)**; 10-min-Flugmodus am Gerät offen |
| AC-5 | 409/400 → `CONFLICT`, sichtbar, Resend/Discard | `QueueEngineTest`, `ConflictUi` | **grün (JVM)**; UI-Screenshot offen |
| AC-6a | Session-ID + letzte Frage persistiert, Resume über `GET /state/` | `InterviewRepository.resumeOrStart`, `SettingsStore` | Code + Settings-Test; Contract-/Gerätetest offen |
| AC-6b | max. 5 Turns, sequenziell, keine erfundene Frage, Turn statt `answer` | `QueueEngineTest`, Code-Grep: kein `answer(` | **grün (JVM)** |
| AC-7 | `limit=5` doppelt erzwungen, Detail-Dialog | `ApiContractTest`, `SearchRepository` | Contract grün; Latenz-/Gerätetest offen |
| AC-8 | Car-UI | — | **nicht im Scope (S0 ≠ GO)** |
| AC-9 | Car-UX-Restrictions | — | **nicht im Scope (S0 ≠ GO)** |
| AC-10 | **Konstruktiv (D2):** kein Audio-Pfad — kein `AudioRecord`/`MediaRecorder`, kein Multipart, kein Upload; `SpeechRecognizer` liefert nur Text | Code-Grep-Beleg + Request-Dump (P5.3) | konstruktiv erfüllt; Geräte-/Dump-Nachweis offen |
| AC-11 | Logout: Key-Revoke → Server-Logout → Cookies/Key/Queue löschen | `AuthRepository.logout`, `QueueEngineTest.clear`, `SessionStoreTest` | JVM grün (Wipe/Redaktion); Instrumented-Logout offen |
| AC-12 | Assistant-Fallback | — | **nicht im Scope (S0 ≠ GO)**; Server-Dedup bleibt unverändert |

## 5. Bewusste Abweichungen und Grenzen

0. **D2 (2026-12-03) — kein Roh-Audio, entschieden.** v1 hat keinen Audio-Puffer und keinen
   Upload-Pfad; `SpeechRecognizer` (on-device) liefert ausschließlich Text. Der `AudioBuffer`-Seam
   bleibt als Test-/Zukunftsschnitt, wird aber nicht befüllt. Ohne On-Device-Modell: klare Meldung +
   Texteingabe, **kein** Netzwerk-Erkenner. AC-10 ist damit konstruktiv erfüllt; AC-4 betrifft nur
   noch den Text. Die frühere „G1"-Lücke ist eine bewusste Scope-Entscheidung, kein Defekt.
   Maßgeblich: Spec §0/§5.2, Plan „Global Constraints"/P2.3.
1. **minSdk 26, On-Device-STT ab API 31.** Ältere Geräte bekommen eine klare Meldung, keinen
   stillen Netzwerk-Erkenner.
2. **Session = verschlüsselter Cookie-Jar**, kein Bearer-Feld — Begründung in
   `android/README.md` (Refresh liefert keinen Body-Token, `RefreshView`).
3. **`answer` wird nie aufgerufen** (Multi-Session wirft `ValidationError`) — per Code-Grep
   verifiziert (kein `answer(`, kein `suggestion.accept` im `android/`-Baum).
4. **Host-Bindung ist TOFU**, keine harte Pinne: der Request, der die Abweichung sieht, ist
   bereits gesendet; danach blockiert alles bis zur Bestätigung.
5. **`tool-manifest.json` musste mit.** Das MCP-`client`-Enum ist Teil des Manifests; der
   Drift-Test vergleicht `inputSchema` byteweise. Die zwei Enum-Werte wurden daher manuell
   identisch zur Generator-Ausgabe (2 Spaces, `ensure_ascii=False`) eingetragen. Der Plan-Hinweis
   „Manifest bleibt unberührt" gilt nur für die reine `CAPTURE_CLIENTS`-Änderung ohne MCP-Enum.
6. **Model-`help_text`** in `persistence/models.py` nennt die Labels noch ohne `android`; eine
   Änderung wäre eine Migration. Bewusst nicht angefasst.

## 6. Restliste (in Reihenfolge)

1. **~~Bauen und Tests ausführen~~ — erledigt (2026-12-03):** lokal `BUILD SUCCESSFUL`, 60 JVM-Tests
   grün, Lint 0 Fehler, APK 25 MB, Keystore-Instrumented 1/1. Offen bleiben nur die Backend-P2.1-
   pytest-Fälle (laufen in CI) und die CI-Bestätigung.
2. **Instrumented-Tests ausbauen (T2):** Room/SQLCipher-Queue, Compose-Screens (AC-1/AC-2/AC-5),
   `SpeechRecognizer`-Fake, Resume nach Prozess-Kill (AC-6a), Logout-Wipe (AC-11).
3. **E2E gegen Dev-Stack:** Capture → Vorschlag im Web-Posteingang (AC-3), Interview-Resume,
   Suche-Latenz (E4), 10-min-Flugmodus (AC-4).
4. **D2-Geräte-Nachweis:** Dateisystem-Scan + Request-Dump (P5.3); Code-Grep ist erledigt.
5. **S0 echt durchführen** (Play Console + DHU); erst dann P4.
6. **P5:** Gerätematrix, Threat-Model-Tests (Revoke/Wipe/MITM), AC-10-Dateisystem-Scan.
7. **REQ-Vergabe** `REQ-L2-AND-001…006` an `requirements`; `docs/plans/index.md` und
   `docs/features/mobile-and-pwa.md` verweisen bereits auf diesen Schnitt.
