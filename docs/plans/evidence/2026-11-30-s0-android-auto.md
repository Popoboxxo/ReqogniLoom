---
type: STRATEGY
title: "S0 — Go/No-Go-Spike Android Auto (Evidence)"
status: blocked
date: 2026-12-03
author_agent: developer
plan: "docs/plans/2026-11-30-android-capture-app.md"
spec_id: SPEC-android-capture-app
---

# S0 — Android-Auto Go/No-Go: Evidence

Plan §2, tasks S0.1–S0.3. Testumgebung: `docs/plans/2026-12-02-android-test-environment.md`
(Stufen T1 JVM, T2 Emulator, T3 DHU).

> ## Ergebnis: `BLOCKED` — **kein GO**
>
> Der Spike wurde in einer Umgebung ohne JDK, ohne Android SDK, ohne Emulator und ohne
> Desktop Head Unit (DHU) geschrieben. Es gibt **keinen** DHU-Screenshot, keine
> TTS-Aufnahme, keinen Emulator-Lauf und keinen Play-Console-Auszug. Damit ist das Gate
> §6.3 der Spec **nicht erfüllt**.
>
> Konsequenz nach Plan §2 („Gate S0") und §12: **P4 (Car-Surface) wird nicht gebaut.**
> P1–P3 und P5 (reduziert) laufen unverändert weiter; der Assistant-Fallback (AC-12)
> bleibt der einzige zugelassene Car-Weg, solange S0 nicht mit echten Belegen auf GO
> gedreht wird.

## 1. Was existiert, was fehlt

| Artefakt | Zustand |
|---|---|
| Hello-World-Quellcode (Car App Service, `Pane`/`Message`/`LongMessage`/`List`, TTS-Hook, `CarUxRestrictions`-Probe) | **vorhanden**, unter `.tmp/s0-car-hello/` (gitignored, nicht Teil des Produkt-Builds) |
| Runbook mit exakten Kommandos (SDK-Pakete, AVD, `adb forward`, DHU-Start, Logcat/Screenshot-Ablage) | **vorhanden** in `.tmp/s0-car-hello/README.md` |
| Kompiliernachweis (`gradle :app:assembleDebug`) | **fehlt** — kein JDK/Android SDK in dieser Umgebung |
| DHU-Screenshots der vier Screens | **fehlen** |
| TTS-Hörbarkeitsnachweis | **fehlt** |
| `CarUxRestrictions`-Driving-Simulation (E6) | **fehlt** |
| Play-Console-Kategoriegegenprobe (S0.1) | **fehlt** — kein Console-Zugang |
| Mikrofon-Ergebnis im projizierten Modus (S0.2) | **fehlt** — hängt am DHU-Lauf |

## 2. Die drei S0-Fragen — Stand (nichts davon ist „belegt")

### S0.1 Play-Kategorie (E3)

**Erwartung (Hypothese, KEIN Beleg):** Google führt für Android Auto ein geschlossenes
Kategorienset (u. a. Media, Messaging, Navigation, POI, IoT, Wetter, EV). Eine
Requirements-/Capture-App fällt in keine dieser Kategorien; „Messaging" ist für
Mensch-zu-Mensch-Kommunikation definiert, „IoT" für Gerätesteuerung. Die im Spike-Manifest
gesetzte Kategorie `androidx.car.app.category.IOT` ist daher **voraussichtlich nicht
zulassungsfähig**, und die Assistant-Route (AC-12) wäre der einzige gangbare Car-Weg.

**Was zur Belegung fehlt:** Zitat der aktuellen Kategorie-/Qualitätsseite mit Datum, plus
Screenshot des Play-Console-Formulars im internen Test-Track.

### S0.2 Mikrofon im projizierten Modus (E4)

**Erwartung (Hypothese):** `SpeechRecognizer.isOnDeviceRecognitionAvailable` liefert im
Emulator mit `google_apis`-Image typischerweise `true`, aber die *Host*-Audio-Route im
projizierten Modus ist die eigentliche Frage. Erwartet wird „nur Assistant" oder „nur
Parked"; der Spike enthält deshalb bewusst **keinen** Server-STT-Pfad.

**Was zur Belegung fehlt:** DHU-Lauf mit Logcat-Zeile aus `MicProbe.describeAvailability`
plus Erkennungsergebnis/Fehlercode bei simulierter Fahrt.

### S0.3 Template-Machbarkeit

**Erwartung (Hypothese):** Capture- und Interview-Flow sind mit `MessageTemplate` /
`LongMessageTemplate` / `PaneTemplate` + TTS abbildbar; ein Primär-Tap und „Später" als
sekundäre Aktion sind in allen Screens vorhanden. Der Quellcode ist geschrieben, aber
**nicht kompiliert**.

**Was zur Belegung fehlt:** `gradle :app:assembleDebug` grün, DHU-Screenshots je Screen,
keine Template-Warnung in `adb logcat -s CarAppService`.

## 3. Exakte Kommandos für den echten Lauf

```bash
# Toolchain
export ANDROID_SDK_ROOT="$HOME/Android/Sdk"
export PATH="$ANDROID_SDK_ROOT/cmdline-tools/latest/bin:$ANDROID_SDK_ROOT/platform-tools:$PATH"
sdkmanager --licenses
sdkmanager "platform-tools" "platforms;android-35" "build-tools;35.0.0" \
           "system-images;android-35;google_apis;x86_64" "extras;google;auto"

# Build (JDK 17/21 erforderlich)
cd .tmp/s0-car-hello && gradle :app:assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk

# Emulator + DHU
avdmanager create avd -n s0car -k "system-images;android-35;google_apis;x86_64" -d pixel_6
emulator -avd s0car -no-snapshot -no-audio &
adb wait-for-device
adb forward tcp:5277 tcp:5277
"$ANDROID_SDK_ROOT/extras/google/auto/desktop-head-unit" &

# Belege
mkdir -p /tmp/s0-evidence
adb logcat -d > /tmp/s0-evidence/logcat.txt
adb exec-out screencap -p > /tmp/s0-evidence/start.png   # je Screen wiederholen
```

Android-Auto-Entwicklermodus im Emulator: Settings → About → „Build number" 7×, dann
Android-Auto-App → „Version" 10× → Developer settings → „Unknown sources" aktivieren.

## 4. Bekannte API-Risiken des Spike-Quellcodes

Zwei Stellen sind versionsabhängig und **müssen** vom ersten echten Build bestätigt werden
(im Code als `TODO(spike)` markiert):

1. `AppManager.createTtsAnnouncement(text)` — Überladung unterscheidet sich zwischen
   Car-App-Library-Versionen.
2. `CarUxRestrictionsManager.addListener { … }` — Listener-Registrierung und
   `isRequiresDistractionOptimization` sind in neueren Versionen umbenannt/deprecated.

Beides ist genau der Grund, warum der Spike vor P4 existiert: Diese Fehler wären sonst im
Produktmodul teuer.

## 5. Entscheidung und Fortschreibung

- **Gate:** `BLOCKED` (nicht `GO`). P4 startet nicht.
- **P4-Restumfang bei späterem GO:** Tasks P4.1–P4.4 unverändert; Aufwandsschätzung
  5–7 PT bleibt unbestätigt.
- **P4 bei erwartetem NO-GO:** entfällt vollständig; AC-8/AC-9 bleiben offen und werden in
  der Abnahmematrix (`2026-12-03-android-p1-p3-implementation.md`) als „nicht im Scope,
  NO-GO" geführt; AC-12 wird über den serverseitigen Dedupe-Vertrag belegt (P3/P5), nicht
  über eine Car-UI.
- **Wer den Gate drehen kann:** eine Person mit Play-Console-Zugang (S0.1), einem
  Gerät/Emulator mit Android Auto (S0.2) und einem DHU-fähigen Rechner (S0.3).
- Das Dokument wird **nicht** auf `GO` geändert, ohne die Belege aus §1 zu ergänzen.
