---
type: STRATEGY
title: "Android-P4 — Car-Surface auf AAOS (Umsetzungs- und Abnahme-Stand)"
status: partial
date: 2026-12-03
author_agent: developer
plan: "docs/plans/2026-11-30-android-capture-app.md"
spec_id: SPEC-android-capture-app
---

# Android-P4 — Car-Surface auf AAOS

Bezug: Spec `SPEC-android-capture-app`, Plan §6 (P4), Runbook
`docs/android-testumgebung.md` §6a, Maschinen-Wahrheit `~/android/ENVIRONMENT.yaml` (`aaos_demo`).

> **Gate:** S0 bleibt für **Projektion/DHU** `BLOCKED` (Android-Auto-Stub, kein Google-Konto).
> Auf dem AAOS-AVD `auto-car` ist die Car-App-Library-**Oberfläche** verifiziert (Demo
> `de.duchrow.autodemo`: `ListTemplate` mit 3 Zeilen, Tap → `MessageTemplate` mit Back). P4 wird
> daher **ausschließlich als AAOS-UI** umgesetzt. **Kein GO**, keine Projektions-Behauptung.

## 1. Umfang und Umsetzung

| P4-Task | Umsetzung | Status |
|---|---|---|
| P4.1 Car-Modul, Manifest, Start/Capture | `android/feature/car`: `CarAppService`, `CarHomeScreen` (**`ListTemplate`** mit zwei Zeilen; 1.7.0 verbietet Klick-Listener auf `PaneTemplate`-Rows, daher Abweichung von der Spec-Tabelle), `CarCaptureScreen` (`MessageTemplate` → `LongMessageTemplate`) | implementiert |
| P4.2 Interview, TTS, „Später" | `CarInterviewScreen`: TTS der letzten Frage, ein Primär-Tap („Antworten"), „Später" lässt die Session `in_progress` | implementiert |
| P4.3 `CarUxRestrictions` | `CarUxPolicy` (restricted ⇒ TTS + ein Tap + „Später", keine Rows) + `CarRestrictionProvider`. Auf AAOS liest `AaosCarRestrictionProvider` den echten `android.car.drivingstate.CarUxRestrictionsManager` (optionale SDK-Library `android.car.jar` via `useLibrary`), reflektiv nur bei `FEATURE_AUTOMOTIVE` geladen; auf dem Phone bleibt „restricted" der Default. | implementiert; Live-Signal auf AAOS verdrahtet, auf einer Head-Unit ungeprüft |
| P4.4 Assistant-Fallback | `CarAssistantFallback`: `EXTRA_TEXT` → gleicher Capture-Vertrag (`client=android_auto`, `source=assistant`); Dedupe bleibt serverseitig | Contract implementiert/getestet; Assistant-Registrierung nicht (kein Google-Konto) |

Manifest (verifiziert am Demo): `uses-feature` automotive + `car.templates_host`,
`meta-data com.android.automotive` → `@xml/automotive_app_desc` mit `<uses name="template"/>`,
`CarAppActivity` (`MAIN`/`LAUNCHER`), **`meta-data androidx.car.app.minCarApiLevel` auf
`<application>`** (nicht am Service — die Bibliothek liest `ApplicationInfo.metaData`; sonst
Host-Fehler „Min API level not declared in manifest"). **Abweichung:** im
ReqogniLoom-Modul stehen beide `uses-feature` auf `required="false"`, damit die Phone-App
installierbar bleibt; die Demo ist car-only und setzt `true`. `android:distractionOptimized` ist im
compileSdk 35 kein öffentliches Attribut (AAPT) und wird weggelassen; der Zustand kommt aus
`android.car`. `createHostValidator()` ist public, `minSdk` der App ist 29
(`app-automotive:1.4.0`).

## 2. Tests

**Lokal 2026-12-04:** `gradle … :feature:car:testDebugUnitTest :app:testDebugUnitTest
:app:lintDebug :app:assembleDebug` → **BUILD SUCCESSFUL**, **77 JVM-Tests / 0 Fehler**
(core: network 22, auth 16, queue 14, speech 8; feature:car 17), Lint **0 Fehler / 50 Warnungen**,
APK 47 MB. Instrumented auf `auto2`: **4/4** (Keystore 1, Queue 2, Compose 1). AAOS auf `auto-car`:
Template gerendert (siehe §3).

| Ebene | Inhalt |
|---|---|
| JVM/pure | `CarUxPolicyTest` (restricted: TTS + 1 Tap + Später, keine Rows), `CarTextTest` (Singular/Plural, Queue-Hinweis, kein erfundener Frage-Text) |
| Robolectric + `androidx.car.app:app-testing` | `CarTemplateTest` (`TestCarContext` → `onCreateSession` → `setCarContextInternal` → `onGetTemplate`; restricted ⇒ `MessageTemplate`, unrestricted ⇒ `ListTemplate`; `createHostValidator` public), `CarAssistantFallbackTest` (Intent-Extra, gleicher Vertrag, leerer Text ohne Gateway-Aufruf) |
| Instrumented | Keystore (1), **Room/SQLCipher-Queue** (2), **Compose** `ServerSetupScreenTest` (1, AC-1) |

## 3. Was auf welchem Emulator lief

- **auto2 (API 35):** Instrumented-Suite **4/4 grün** — `KeystoreSecretCipherTest` (1),
  `QueueDatabaseTest` (2, SQLCipher-Queue inkl. `nextDue`/`openInGroup`), `ServerSetupScreenTest`
  (1, AC-1: ungültige URL → Meldung, kein Crash). Kein Kill/Wipe, Instanz wiederverwendet.
- **auto-car (AAOS API 33):** eigener Start (`MEM=2048`, `sg kvm`), **Boot 135 s**, APK installiert,
  `CarAppActivity` resumed. Erster Lauf: Host-Fehler „Min API level not declared in manifest" →
  Ursache: das Meta-Data muss unter `<application>` stehen (die Bibliothek liest
  `ApplicationInfo.metaData`), nicht am Service. Nach dem Fix rendert **unser** Template:
  Titel „ReqogniLoom", Text „Notiz aufnehmen …", Aktionen „Sprachnotiz" und „Später" (restricted
  `MessageTemplate`), Screenshot 48.805 B, **0 Fehler** im Logcat; Host: `Min Car Api Level: [1]`,
  `Host negotiated api: [7]`, `AppLifecycleEvent: ON_RESUME`. Beide Emulatoren blieben laufen,
  `emulator-5554` unberührt.

## 4. Offene Gaps (ehrlich)

1. **Projektion/DHU** bleibt blockiert (Stub, kein Google-Konto) → S0.2/S0.3-Projektion offen.
2. **Mikrofon im projizierten Modus** ungetestet; die Car-Screens nutzen die on-device STT des
   Telefons über `CarVoiceInput` (Fake in Tests, echtes `SpeechRecognizer` nur am Gerät).
3. **Driving-Simulation/`CarUxRestrictions` auf einer Head-Unit** nicht verfügbar; die Policy ist
   JVM-getestet, das Host-Verhalten nicht. Das Live-Signal kommt auf AAOS aus
   `android.car.drivingstate.CarUxRestrictionsManager` (optionale Library); auf dem Phone bleibt
   der sichere Default „restricted".
4. **Play-Kategorie (S0.1)** weiter offen (kein Play-Console-Zugang).
5. **Assistant-Registrierung** nicht möglich (kein Google-Konto); nur der Contract ist belegt.
6. **TTS auf einer echten Head-Unit** nicht belegt. Die Bibliothek 1.7.0 hat keine TTS-API; die
   App nutzt `android.speech.tts.TextToSpeech` (auf AAOS über die Car-Audio-Route), was auf einer
   Head-Unit/Projektion ungeprüft ist.

## 5. S0-Status (unverändert)

**S0 = BLOCKED, nicht NO-GO.** AAOS-UI verifiziert; Projektion blockiert. P4 ist als AAOS-UI
umgesetzt, nicht als GO für die Car-Projektion.
