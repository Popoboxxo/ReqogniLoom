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

> **Ehrliche Einordnung:** Der Quellcode für P2.1, P1, P2 und P3 ist geschrieben.
> In der Umgebung dieses Schnitts gab es **kein JDK, kein Android SDK, kein Gradle, keinen
> Emulator und kein DHU** — es wurde **nichts kompiliert, kein Test ausgeführt, kein Screenshot
> erzeugt**. Jede Zeile „belegt" unten bezieht sich auf vorhandenen, aber **unverifizierten**
> Code. Grün ist erst, was `gradle … testDebugUnitTest` bzw. die CI tatsächlich gezeigt hat.

## 0. Nutzerentscheidungen 2026-12-03

- **D2 — kein Roh-Audio in v1.** Kein Audio-Puffer, kein Upload; on-device `SpeechRecognizer`
  ausschließlich dort, wo das Gerät ihn anbietet (Android 12+ mit Modell), sonst klare Meldung +
  Texteingabe. AC-4/AC-10 sind in Spec §0/§5.2/§8 neu gefasst; die frühere „G1"-Lücke ist damit
  eine bewusste Scope-Entscheidung (siehe §5.0).
- **D3 — S0 wird auf einer geeigneten Maschine ausgeführt; P4 bleibt gated.** Das ausführbare
  Runbook liegt in `2026-11-30-s0-android-auto.md` §3–§5. Kein P4-Code in diesem PR.

## 1. Schnitt-Status

| Schnitt | Inhalt | Zustand |
|---|---|---|
| **P2.1** | `CAPTURE_CLIENTS` + `android`/`android_auto`; MCP-Enum; Manifest-Enum; Service-/REST-/MCP-Tests | geschrieben, nicht ausgeführt |
| **S0** | Car-Hello-World + Runbook | Quellcode + Runbook vorhanden (`.tmp/s0-car-hello/`, gitignored); **Gate = BLOCKED**, nicht GO → siehe `2026-11-30-s0-android-auto.md` |
| **P1.1** | Gradle-Projekt, 8 Module, Version-Katalog, README | geschrieben, nicht gebaut |
| **P1.2** | Server-URL + Host-/Fingerprint-Bindung, TLS-Pflicht | geschrieben, Unit-Tests geschrieben |
| **P1.3** | Login/Refresh/Logout, Keystore, Retry-once | geschrieben, Unit-Tests geschrieben |
| **P1.4** | HTTP-Fassade, typisiertes Fehlermodell, Retry/Backoff | geschrieben, Unit- + Contract-Tests geschrieben |
| **P1.5** | Deutsche Meldungen + nächste Aktion je Fehlerklasse | geschrieben (`UserFacingText`), nicht im UI getestet |
| **P2.2** | Capture-Key-Enrollment/Revoke, Expiry-Check, Rollen-Fehlerpfad | geschrieben |
| **P2.3** | On-Device-STT hinter Interface, Zustandsautomat, Fake-Recognizer | geschrieben, Unit-Tests geschrieben |
| **P2.4** | `suggestion.capture`, created/skipped-Rendering, kein Accept in der App | geschrieben, Contract-Test geschrieben |
| **P2.5** | Queue (Room + SQLCipher + WorkManager), Idempotenz, Backoff | geschrieben, State-Machine-Tests geschrieben |
| **P2.6** | Konfliktliste, Resend/Discard, Logout-Wipe | geschrieben |
| **P3.1–P3.3** | Multi-Interview, Resume, Offline-Turn-Puffer (5, sequenziell) | geschrieben, Puffer-/Ordnungstests geschrieben |
| **P3.4** | Suche ≤ 5, Detailansicht | geschrieben, Contract-Test geschrieben |
| **P4** | Car-Surface | **nicht gebaut** (S0 ≠ GO) |
| **P5** | Matrix, Threat-Model, Doku | Matrix unten; Geräte-/DHU-Läufe **offen** |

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

| Suite | Prüft | Läuft auf |
|---|---|---|
| `core/network/ServerUrlTest` | https-Pflicht, Loopback-Ausnahme, Pfad-Präfix, Ablehnungen | JVM |
| `core/network/ErrorMappingTest` | 400/401/MFA/403/404/409/429/5xx → Kind, Code, Details, deutsche Meldung, Exception-Mapping | JVM |
| `core/network/ApiContractTest` | echter OkHttp-Engine gegen MockWebServer: Capture-Body inkl. `client`/`idempotency_key`, `X-API-Key` **ohne** Cookie, Login-Cookies + `X-CSRFToken` beim Refresh, 409 als typisierter Konflikt, `limit=5` | JVM |
| `core/auth/HostBindingTest` | TOFU-Bindung, Host-/Fingerprint-Wechsel blockiert, Bestätigen/Ablehnen, Gate | JVM |
| `core/auth/AuthenticatedCallerTest` | genau ein Refresh-Retry, kein Loop, Konflikt ohne Retry | JVM |
| `core/auth/SessionStoreTest` | Cookie-Roundtrip, kaputter Blob, Key-Redaktion in `toString`, Expiry, Settings | JVM |
| `core/queue/QueueEngineTest` | Retry mit Backoff, kein Doppel-Send, DONE, Konflikt + Resend, 5-Turn-Puffer, Reihenfolge, Konflikt stoppt Session, Audio-Löschung, Wipe | JVM |
| `core/queue/BackoffPolicyTest` | exponentiell, Cap, Jitter-Band | JVM |
| `core/speech/SpeechStateMachineTest` | Erfolg löscht Audio, Fehler behält es, leerer Text = Fehler, Cancel löscht, Pipeline | JVM |
| P2.1 (pytest) | beide neuen Labels akzeptiert; unbekanntes Label `VALIDATION_ERROR` mit Label-Liste ohne Modellaufruf; MCP-Enum == Service-Katalog | pytest, **nicht ausgeführt** |

**Nicht vorhanden:** Instrumented-Tests (Keystore-Roundtrip, Room/SQLCipher, Compose-UI, echtes
`SpeechRecognizer`), Compose-Screenshot-Tests, E2E gegen den Dev-Stack.

## 4. AC-Matrix (Stand: unverifiziert)

| AC | Umsetzung | Beleg | Status |
|---|---|---|---|
| AC-1 | Freie URL, Validierung, Host-/Fingerprint-Warnung, keine Redirects (`followRedirects=false`) | `ServerUrlTest`, `HostBindingTest` | geschrieben, nicht ausgeführt |
| AC-2 | `created`→Typ/Titel-Hinweis; `skipped`→Grund; Text bleibt bei Ablehnung; kein stiller Verlust | `CaptureRepository.summarize`, `ApiContractTest` | geschrieben |
| AC-3 | Bestätigung nur im Web (App zeigt Hinweis, kein Accept-Aufruf) | Code-Grep: kein `suggestion.accept` in `android/` | strukturell |
| AC-4 | Queue + `client_item_id`→`idempotency_key`, ein Retry sendet dieselbe ID; **nur Text, kein Audio-Puffer (D2)** | `QueueEngineTest` (gleiche ID über Retries), `ApiQueueSender` | geschrieben |
| AC-5 | 409/400 → `CONFLICT`, sichtbar, Resend/Discard | `QueueEngineTest`, `ConflictUi` | geschrieben |
| AC-6a | Session-ID + letzte Frage persistiert, Resume über `GET /state/` | `InterviewRepository.resumeOrStart`, `SettingsStore` | geschrieben |
| AC-6b | max. 5 Turns, sequenziell, keine erfundene Frage, Turn statt `answer` | `QueueEngineTest`, Code-Grep: kein `answer(` | geschrieben |
| AC-7 | `limit=5` doppelt erzwungen, Detail-Dialog | `ApiContractTest`, `SearchRepository` | geschrieben |
| AC-8 | Car-UI | — | **nicht im Scope (S0 ≠ GO)** |
| AC-9 | Car-UX-Restrictions | — | **nicht im Scope (S0 ≠ GO)** |
| AC-10 | **Konstruktiv (D2):** kein Audio-Pfad — kein `AudioRecord`/`MediaRecorder`, kein Multipart, kein Upload; `SpeechRecognizer` liefert nur Text | Code-Grep-Beleg + Request-Dump (P5.3) | geschrieben (statisch); Geräte-Nachweis offen |
| AC-11 | Logout: Key-Revoke → Server-Logout → Cookies/Key/Queue löschen | `AuthRepository.logout`, `QueueEngineTest.clear` | geschrieben, nicht instrumentiert |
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
3. **Session = verschlüsselter Cookie-Jar**, kein Bearer-Feld — Begründung in
   `android/README.md` (Refresh liefert keinen Body-Token, `RefreshView`).
4. **`answer` wird nie aufgerufen** (Multi-Session wirft `ValidationError`) — Code-Grep-Beleg
   offen, siehe Restliste.
5. **Host-Bindung ist TOFU**, keine harte Pinne: der Request, der die Abweichung sieht, ist
   bereits gesendet; danach blockiert alles bis zur Bestätigung.
6. **`tool-manifest.json` musste mit.** Das MCP-`client`-Enum ist Teil des Manifests; der
   Drift-Test vergleicht `inputSchema` byteweise. Die zwei Enum-Werte wurden daher manuell
   identisch zur Generator-Ausgabe (2 Spaces, `ensure_ascii=False`) eingetragen. Der Plan-Hinweis
   „Manifest bleibt unberührt" gilt nur für die reine `CAPTURE_CLIENTS`-Änderung ohne MCP-Enum.
7. **Model-`help_text`** in `persistence/models.py` nennt die Labels noch ohne `android`; eine
   Änderung wäre eine Migration. Bewusst nicht angefasst.

## 6. Restliste (in Reihenfolge)

1. **Bauen und Tests ausführen:** `cd android && gradle :app:testDebugUnitTest :app:lintDebug
   :app:assembleDebug`; Backend `pytest backend/application/tests/test_capture_service.py
   backend/rest_api/tests/test_suggestion_capture_views.py backend/mcp_server/tests/test_tool_manifest_drift.py`.
   Erwartbar sind Compile-Fixes (Car-frei, aber Version-/API-Details).
2. **Instrumented-Tests (T2):** Keystore-Cipher-Roundtrip, Room/SQLCipher-Queue, Compose-Screens
   (AC-1/AC-2/AC-5), `SpeechRecognizer`-Fake, Resume nach Prozess-Kill (AC-6a).
3. **E2E gegen Dev-Stack:** Capture → Vorschlag im Web-Posteingang (AC-3), Interview-Resume,
   Suche-Latenz (E4), 10-min-Flugmodus (AC-4).
4. **D2 ist entschieden und in Spec/Plan/README eingearbeitet;** offen bleibt der Geräte-Nachweis
   (Dateisystem-Scan + Request-Dump, P5.3) und der Code-Grep-Beleg im PR.
5. **S0 echt durchführen** (Play Console + DHU); erst dann P4.
6. **P5:** Gerätematrix, Threat-Model-Tests (Revoke/Wipe/MITM), AC-10-Dateisystem-Scan.
7. **REQ-Vergabe** `REQ-L2-AND-001…006` an `requirements`; `docs/plans/index.md` und
   `docs/features/mobile-and-pwa.md` verweisen bereits auf diesen Schnitt.
