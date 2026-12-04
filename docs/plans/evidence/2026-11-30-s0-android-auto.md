---
type: STRATEGY
title: "S0 — Go/No-Go-Spike Android Auto (Evidence + Runbook)"
status: blocked
date: 2026-12-03
author_agent: developer
decision: D3 (2026-12-03) — run on a suitable machine, P4 stays gated
plan: "docs/plans/2026-11-30-android-capture-app.md"
spec_id: SPEC-android-capture-app
---

# S0 — Android-Auto Go/No-Go: Evidence + ausführbares Runbook

Plan §2, tasks S0.1–S0.3. Testumgebung: `docs/plans/2026-12-02-android-test-environment.md`
(Stufen T1 JVM, T2 Emulator, T3 DHU).

> ## Ergebnis: `BLOCKED` — **kein GO, aber auch kein NO-GO**
>
> Der Spike wurde **nicht ausgeführt**: Es gibt keine DHU-Screenshots, keine TTS-Aufnahme und
> keinen Policy-Beleg. Das Gate §6.3 der Spec ist damit **nicht erfüllt**.
>
> **Warum auf der Perf-Sandbox nicht ausführbar (2026-12-03):** Das Play-Image liefert nur den
> Android-Auto-**Stub** (`com.google.android.projection.gearhead`, `AndroidAutoStubPrebuilt`,
> `versionName …-stub`); es gibt keinen Head-Unit-Server. `dhu.sh` verweigert den Start (Exit 2),
> der Connect endet mit „Failed to read from transport - disconnect". Echte Projektion braucht ein
> **Google-Konto mit echtem Android Auto** oder **AAOS** — beides fehlt hier. Damit gilt:
>
> - **S0.1 (Play-Kategorie):** braucht **Play-Console-Zugang** — offen.
> - **S0.2 (Mikrofon im projizierten Modus):** ohne echte Projektion **nicht testbar** — offen.
> - **S0.3 (Car-App-Library + DHU):** durch den **Stub blockiert** — offen. Die Car-UI ist auf dem
>   AAOS-AVD `auto-car` **verifiziert** (Demo: `ListTemplate` → `MessageTemplate`); das belegt die
>   Template-Fläche, nicht die Projektion.
>
> **Status:** S0 = **BLOCKED (nicht NO-GO)**. **D3:** Ausführung der Projektionsfragen auf einer
> geeigneten Maschine nach §3. **P4 bleibt für Projektion/Head-Unit gated**; die **AAOS-UI-Fläche**
> wird umgesetzt (siehe Nachtrag). Der Assistant-Fallback (AC-12) bleibt der einzige zugelassene
> Car-Weg für die Projektion. Details zur Instanz:
> [`../android-testumgebung.md`](../../android-testumgebung.md) §9, Maschinen-Wahrheit
> `~/android/ENVIRONMENT.yaml`.
>
> **Nachtrag 2026-12-03 — AAOS-UI verifiziert:** Auf dem AAOS-AVD `auto-car` rendert die Car App
> Library (Demo `de.duchrow.autodemo`: `ListTemplate` mit 3 Zeilen, Tap auf Zeile 2 öffnet
> `MessageTemplate` mit Back). Das ist ein verifizierter **UI-Flächen**-Nachweis, **kein** GO:
> Projektion/DHU, Mikrofon im projizierten Modus und die Play-Kategorie bleiben offen. P4 wird
> daher **nur für die AAOS-Oberfläche** umgesetzt (Feature `feature:car`), nicht für Projektion.

## 1. Was existiert, was fehlt

| Artefakt | Zustand |
|---|---|
| Hello-World-Quellcode (Car App Service, `Pane`/`Message`/`LongMessage`/`List`, TTS-Hook, `CarUxRestrictions`-Probe) | **vorhanden** unter `.tmp/s0-car-hello/` (gitignored, nicht Teil des Produkt-Builds) |
| Ausführbares Runbook (Pakete, AVD, ADB, DHU/Xvfb, Belege, GO/NO-GO-Vorlage) | **vorhanden**, §3–§5 dieses Dokuments — für eine Maschine mit echtem Android Auto |
| Kompiliernachweis (`gradle :app:assembleDebug`) | **fehlt** (Spike-Quelle, kein Produktbuild) |
| DHU-Screenshots der vier Screens | **fehlen** — auf dieser Instanz **nicht erzeugbar** (Stub, §9 des Runbooks) |
| TTS-Hörbarkeitsnachweis über Projektion | **fehlt** — nur auf echter Head-Unit/AAOS möglich |
| `CarUxRestrictions`-Driving-Simulation (E6) | **fehlt** — DHU nicht nutzbar |
| Play-Console-Kategoriegegenprobe (S0.1) | **fehlt** — kein Play-Console-Zugang |
| Mikrofon-Ergebnis im projizierten Modus (S0.2) | **fehlt** — ohne Projektion nicht testbar |
| Car-UI auf AAOS (`auto-car`) | **möglich**, aber **kein** S0-Beleg für Projektion/Kategorie |

## 2. Die drei S0-Fragen

### S0.1 Play-Kategorie (E3)

**Frage:** Welche Android-Auto-Kategorie akzeptiert Google für eine Requirements-/Capture-App?
**Erwartung (Hypothese, KEIN Beleg):** Google führt ein geschlossenes Kategorienset (Media,
Messaging, Navigation, POI, IoT, Wetter, EV). „Messaging" ist Mensch-zu-Mensch-Kommunikation,
„IoT" Gerätesteuerung — eine Requirements-App fällt voraussichtlich in keine Kategorie. Die im
Spike-Manifest gesetzte `androidx.car.app.category.IOT` ist daher **wahrscheinlich nicht
zulassungsfähig**; die Assistant-Route (AC-12) wäre der einzige Car-Weg.
**Beleg:** Zitat der offiziellen Kategorie-/Qualitätsseite (URL + wörtliches Zitat + Datum) und
Screenshot des Play-Console-Formulars im internen Test-Track.

### S0.2 Mikrofon im projizierten Modus (E4)

**Frage:** Darf eine Car-App-Library-App im projizierten Modus das Mikrofon nutzen — oder nur der
Assistant, oder nur Parked?
**Erwartung (Hypothese):** `SpeechRecognizer.isOnDeviceRecognitionAvailable` ist im Emulator
typischerweise `true`; die Host-Audio-Route ist die eigentliche Frage. Erwartet wird „nur
Assistant" oder „nur Parked".
**Beleg:** DHU-Lauf mit der Logcat-Zeile aus `MicProbe.describeAvailability`, dem
Erkennungsergebnis bzw. Fehlercode, einmal Parked und einmal Driving.

### Status auf der Perf-Sandbox (2026-12-03)

- **S0.1:** offen — ohne Play-Console-Zugang keine Kategorie-Gegenprobe.
- **S0.2:** **nicht testbar** — es gibt keine Telefon-Projektion (Stub), also weder Parked- noch
  Driving-Versuch.
- **S0.3:** **blockiert** — DHU verbindet nicht (Stub). Die Car-UI ist auf dem AAOS-AVD `auto-car`
  sichtbar, belegt aber weder Projektion noch Template-Zulassung.
- **Ergebnis bleibt `BLOCKED`, nicht `NO-GO`.**

### S0.3 Template-Machbarkeit

**Frage:** Sind Capture- und Interview-Flow mit `PaneTemplate`/`MessageTemplate`/
`LongMessageTemplate` + TTS, einem Primär-Tap und „Später" abbildbar?
**Erwartung (Hypothese):** ja; der Quellcode ist geschrieben, aber **nicht kompiliert**.
**Beleg:** `gradle :app:assembleDebug` grün, DHU-Screenshot je Screen, keine Template-Warnung in
`adb logcat -s CarAppService`.

## 3. Runbook (Maschine mit Android SDK + DHU + Play Console)

> **Diese Instanz (Perf-Sandbox) kann §3.5–§3.8 nicht ausführen:** Der Android-Auto-Stub im
> Play-Image verhindert jede Projektion; das DHU bricht mit „Failed to read from transport" ab.
> Das Runbook gilt für eine Maschine mit echtem Android Auto (Google-Konto) oder einer Head-Unit.
> Auf der Sandbox sind nur `screencap`/`logcat` und der AAOS-AVD `auto-car` als UI-Fläche nutzbar —
> siehe [`../android-testumgebung.md`](../../android-testumgebung.md) §9.

Alle Pfade relativ zum Repo-Root. `SDK` ist `$ANDROID_HOME` (z. B. `/usr/local/lib/android/sdk`
oder `$HOME/Android/Sdk`).

### 3.0 Voraussetzungen

- JDK 17 oder 21 (`java -version`), Gradle 8.9+ (oder den Wrapper erzeugen).
- Android SDK **cmdline-tools** (für `sdkmanager`/`avdmanager`), `adb`.
- Ein Play-Console-Konto mit Zugriff auf den **internen Test-Track** der App.
- Optional, aber empfohlen: eine echte Head-Unit oder ein Telefon mit Android Auto; für den
  Basisnachweis genügt Emulator + DHU.
- Linux mit X11 oder Xvfb für das DHU (es ist eine Desktop-Anwendung).

> **Geteilte Testinstanz:** Wird S0 auf der Perf-Sandbox ausgeführt, gelten zusätzlich die harten
> Regeln aus [`../android-testumgebung.md`](../../android-testumgebung.md) §7: keine fremden
> Emulatoren killen, kein `-wipe-data`, Gradle und Emulator nie gleichzeitig, `sg kvm` bei
> fehlender Gruppe. Ein eigener, dedizierter Emulator ist für den Spike vorzuziehen.

### 3.1 SDK-Pakete installieren

```bash
export SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
export PATH="$SDK/cmdline-tools/latest/bin:$SDK/platform-tools:$SDK/emulator:$PATH"

yes | sdkmanager --licenses
sdkmanager \
  "platform-tools" \
  "platforms;android-35" \
  "build-tools;35.0.0" \
  "emulator" \
  "system-images;android-35;google_apis;x86_64" \
  "extras;google;auto"
```

`extras;google;auto` liefert das **Desktop Head Unit** (`$SDK/extras/google/auto/desktop-head-unit`).
`google_apis` (nicht `google_apis_playstore`) enthält die Android-Auto-App und erlaubt
`adb root`/Sideload.

### 3.2 Spike bauen und installieren

```bash
cd .tmp/s0-car-hello
gradle :app:assembleDebug          # oder: gradle wrapper --gradle-version 8.11.1 && ./gradlew :app:assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Erwartung: `BUILD SUCCESSFUL`, `Success`. Schlägt der Build fehl, ist das ein **S0.3-Befund**
(API-Form) — Fehler in §6 prüfen, Fix committen, erneut bauen.

### 3.3 Emulator starten

```bash
avdmanager create avd -n s0car -k "system-images;android-35;google_apis;x86_64" -d pixel_6
emulator -avd s0car -no-snapshot -no-audio -gpu swiftshader_indirect &
adb wait-for-device
adb shell getprop ro.build.version.sdk      # erwartet 35
```

### 3.4 Android Auto im Emulator vorbereiten

1. Settings → About → „Build number" 7× (Developer options).
2. Android-Auto-App öffnen → „Version" 10× → Developer settings.
3. „Unknown sources" aktivieren (der Spike ist nicht Play-signiert).
4. In den Developer settings die **Application mode** auf „Developer" stellen, falls vorhanden.

### 3.5 DHU starten (headless über Xvfb)

```bash
adb forward tcp:5277 tcp:5277
mkdir -p /tmp/s0-evidence
xvfb-run -a -s "-screen 0 1280x720x24" \
  "$SDK/extras/google/auto/desktop-head-unit" > /tmp/s0-evidence/dhu.log 2>&1 &
sleep 5
# Kontrolle: DHU hat die Projektion übernommen
adb shell dumpsys activity activities | grep -i car || true
```

Mit Display statt Xvfb: einfach `"$SDK/extras/google/auto/desktop-head-unit"` starten.
Im DHU-App-Launcher „S0 Car Hello" öffnen.

### 3.6 Screens abgehen (S0.3 + AC-8-Vorprobe)

| Schritt | Aktion | Erwartung |
|---|---|---|
| 1 | Start-Screen | `PaneTemplate` mit drei Zeilen, kein Template-Fehler |
| 2 | „Sprachnotiz" antippen | `MessageTemplate`, ein Primärknopf, „Später" vorhanden |
| 3 | „Aufnehmen" antippen | TTS-Ansage hörbar, danach Ergebnis-Screen |
| 4 | „Interview fortsetzen" | `PaneTemplate` + TTS der Frage, „Antworten"/„Später" |
| 5 | „Suchen" | `ListTemplate` mit genau 5 Einträgen, keine Texteingabe |

### 3.7 `CarUxRestrictions` / Driving-Simulation (E6)

1. Im DHU die **Driving mode**-Simulation aktivieren (DHU-Menü; je nach Version „Driving" /
   „Parked" Umschalter).
2. Die Screens erneut abgehen: erwartet wird TTS + höchstens ein Primär-Tap, keine Liste > 5,
   keine Animation.
3. `adb logcat -d | grep -i -E "CarUxRestrictions|requiresDistraction"` sichern.

### 3.8 Mikrofon-Probe (S0.2, manuell)

1. Auf dem Capture-Screen die angezeigte Zeile `S0.2-Probe: …` fotografieren/loggen
   (`describeAvailability`).
2. „Aufnehmen" drücken, ein Wort sprechen, Ergebnis/Fehlercode notieren.
3. Den Versuch **Parked** und **Driving** wiederholen.
4. Ergebnis in genau eine der drei Stufen einordnen: `erlaubt` / `nur Assistant` / `nur Parked`.

### 3.9 Belege einsammeln

```bash
EV=/tmp/s0-evidence
adb logcat -d > "$EV/logcat.txt"
for s in start capture interview result search driving; do
  adb exec-out screencap -p > "$EV/$s.png"
done
adb shell screenrecord --time-limit 20 /sdcard/s0-tts.mp4 || true
adb pull /sdcard/s0-tts.mp4 "$EV/" 2>/dev/null || true
```

Play-Console-Beleg (S0.1): Screenshot des Kategorie-Formulars + kopierte Policy-URL/Zitat mit
Datum in `$EV/play-console.md` ablegen.

### 3.10 Aufräumen

```bash
adb forward --remove tcp:5277
adb emu kill
pkill -f desktop-head-unit || true
```

## 4. Belegliste (Pflicht für das Gate)

| # | Beleg | Ablage | Bestehenskriterium |
|---|---|---|---|
| 0 | **AAOS-UI** (verifiziert 2026-12-03) | `~/android/ENVIRONMENT.yaml` `aaos_demo`, `docs/android-testumgebung.md` §6a | Demo `de.duchrow.autodemo`: ListTemplate 3 Zeilen → MessageTemplate; belegt **keine** Projektion |
| 1 | Kategorie-Zitat + URL + Datum | `$EV/play-console.md` | wörtliches Zitat, Datum, eindeutige Aussage zulässig/nicht/unklar |
| 2 | Play-Console-Screenshot | `$EV/play-console.png` | Formular zeigt die gewählte Kategorie |
| 3 | Build-Nachweis | Logauszug | `BUILD SUCCESSFUL`, keine Warnung zu Template-APIs |
| 4 | Start-Screen | `$EV/start.png` | drei Zeilen, kein Crash |
| 5 | Capture-Screen | `$EV/capture.png` | ein Primärknopf, „Später" |
| 6 | Interview + TTS | `$EV/interview.png`, `$EV/s0-tts.mp4` | Frage hörbar, ein Tap genügt |
| 7 | Ergebnis-Screen | `$EV/result.png` | Text passt, „Später"/„Fertig" |
| 8 | Suche | `$EV/search.png` | exakt 5 Einträge |
| 9 | Driving-Simulation | `$EV/driving.png`, Logcat | nur erlaubte Interaktionen, 0 Verstöße |
| 10 | Mikrofon-Ergebnis | `$EV/logcat.txt` + Notiz | eine der drei Stufen, mit Fehlercode |
| 11 | Template-Logs | `$EV/logcat.txt` | keine `CarAppService`-Template-Warnung |

## 5. GO/NO-GO-Vorlage (ausfüllen, nicht vorab ankreuzen)

```markdown
### S0-Ergebnis — <Datum>, <Gerät/Emulator>, <SDK-Version>, <DHU-Version>

| Frage | Ergebnis | Beleg |
|---|---|---|
| S0.1 Kategorie | zulässig / nicht zulässig / unklar | <URL + Zitat + Datum>, play-console.png |
| S0.2 Mikrofon | erlaubt / nur Assistant / nur Parked | logcat-Zeile, Fehlercode |
| S0.3 Templates | machbar / nicht machbar | build.log, vier Screenshots, keine Warnungen |

**Entscheidung:** GO / NO-GO / BLOCKED (Beleg fehlt)
**Begründung (3 Sätze):** …
**Restrisiko R1 (Google-Review):** …
**Konsequenz:** GO → P4.1–P4.4 starten (E5–E7 verbindlich). NO-GO → P4 entfällt,
Assistant-Fallback (AC-12) bleibt, P1–P3/P5 unverändert.
```

Entscheidungsregel: **GO nur wenn** alle drei Fragen belegt sind, der Build grün ist, alle vier
Screens ohne Template-Warnung laufen und die Driving-Simulation 0 Verstöße zeigt. Jede Lücke ⇒
**NO-GO** (bzw. `BLOCKED`, solange ein Beleg fehlt).

## 6. Bekannte API-Risiken des Spike-Quellcodes

Zwei Stellen sind versionsabhängig und **müssen** vom ersten echten Build bestätigt werden
(im Code als `TODO(spike)` markiert):

1. `AppManager.createTtsAnnouncement(text)` — Überladung unterscheidet sich zwischen
   Car-App-Library-Versionen.
2. `CarUxRestrictionsManager.addListener { … }` — Listener-Registrierung und
   `isRequiresDistractionOptimization` sind in neueren Versionen umbenannt/deprecated.

Beides ist der Grund, warum der Spike vor P4 existiert.

## 7. Was dieses Dokument **nicht** behauptet

- Kein GO, kein NO-GO — nur `BLOCKED` mit ausführbarem Verfahren.
- Keine Screenshots, keine Policy-Zitate, keine TTS-Aufnahme.
- Keine Aussage über die Play-Review-Chance (R1 bleibt offen).

## 8. Entscheidungsprotokoll

| Datum | Entscheidung | Quelle |
|---|---|---|
| 2026-11-30 | S0 ist Gate vor P4; ohne Dokument kein P4 | Plan §2 |
| 2026-12-03 | **D3:** S0 wird auf geeigneter Maschine ausgeführt; Runbook §3; P4 bleibt gesperrt | Nutzerentscheidung |
| 2026-12-03 | **Instanz-Befund:** DHU auf der Perf-Sandbox nicht nutzbar (AA-Stub); S0.2 nicht testbar, S0.3 blockiert, S0.1 braucht Play Console → **S0 bleibt BLOCKED, nicht NO-GO** | `~/android/ENVIRONMENT.yaml`, `docs/android-testumgebung.md` §9 |
| — | S0-Ergebnis GO/NO-GO | **offen** |
