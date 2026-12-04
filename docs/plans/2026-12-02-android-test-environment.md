---
type: PLAN
title: "Android-Testumgebung: Phone + Android Auto (S0-Vorbereitung)"
status: proposed
date: 2026-12-02
author_agent: planner
language: de
spec: "docs/specs/2026-11-30-android-capture-app-design.md"
spec_id: SPEC-android-capture-app
plan: "docs/plans/2026-11-30-android-capture-app.md"
---

# Android-Testumgebung: Phone + Android Auto (S0-Vorbereitung)

Stand: 2026-12-02 · Status: Entwurf · Bezug:
[`2026-11-30-android-capture-app.md`](2026-11-30-android-capture-app.md) (Plan, `status: proposed`) und
[`../specs/2026-11-30-android-capture-app-design.md`](../specs/2026-11-30-android-capture-app-design.md)
(`SPEC-android-capture-app`, APPROVED).

Dieses Dokument beantwortet **eine** Frage: wie eine Testumgebung aussieht, in der der native
Android-Client **und** seine Android-Auto-Darstellung reproduzierbar geprüft werden können — bevor
Produktcode entsteht. Es ergänzt den S0-Spike (Tasks S0.2/S0.3) und liefert die Testbasis für
P1–P5. Es ist **kein** Implementierungsplan für die App.

> **Konkrete Testinstanz:** Aufbau, Startskripte, Boot-Checks, `sg kvm`, Belege und bekannte Fallen
> der Perf-Sandbox (`172.20.5.64`, AVDs `auto2`/`auto-car`) stehen repo-weit in
> [`../android-testumgebung.md`](../android-testumgebung.md). Dieses Dokument beschreibt die
> *Stufen* (T1–T3); das Runbook beschreibt den *Betrieb*. Kein sandbox-lokaler Pfad wird mehr
> vorausgesetzt.

## 1. Ist-Stand

- Im Repository existiert **kein** Android-Modul (kein Gradle, kein Kotlin, kein Manifest).
- Die CI läuft ausschließlich auf `ubuntu-latest` (30 Jobs); es gibt kein Android SDK, keinen
  Emulator und keinen Gradle-Job.
- Der Android-Plan verlangt bereits Instrumented-Tests (P1–P3) und **DHU-Nachweise** (S0.2, S0.3,
  P4, P5), aber nur als *manuelle* Protokolle. Eine Umgebung, die das automatisiert, fehlt.

## 2. Zielbild: drei Stufen

Die Stufen sind bewusst getrennt, weil sie unterschiedlich teuer, unterschiedlich deterministisch
und unterschiedlich CI-tauglich sind. Jede Stufe deckt einen anderen Teil des Plans ab.

### Stufe T1 — Host/JVM (deterministisch, PR-CI)

**Werkzeug:** JVM-Unit-Tests + `androidx.car.app:app-testing` (`SessionController`,
`CarAppService`-Harness). Kein Emulator, kein SDK-Image.

**Deckt ab:** Template-Rendering (Pane/Message/List), Session-Lifecycle, `CarUxRestrictions`-
Auswertung, den „ein Primär-Tap + Später"-Contract, Netzwerk-/Queue-Logik (MockWebServer) und den
STT-Zustandsautomat mit **Fake-Recognizer** (Plan P2.5).

**Grenze:** prüft keine echte Projektion und kein echtes Mikrofon. Genau dafür existieren T2/T3.

**Aufwand:** ~1–2 Tage nach dem P1-Skelett. **CI-Kosten:** Sekunden.

### Stufe T2 — Phone-Emulator (instrumented, PR-CI)

**Werkzeug:** Headless AVD aus einem gepinnten System-Image
(`system-images;android-35;google_apis;x86_64`), gestartet über
`reactivecircus/android-emulator-runner` mit `connectedDebugAndroidTest`, KVM-beschleunigt und
ohne Fenster (`-no-window -no-audio -gpu swiftshader_indirect`).

**Deckt ab:** Compose-UI, Login/Refresh, Keystore, Server-URL + Host-Bindung, Offline-Queue,
Interview-/Such-Flows — die Instrumented-Testkriterien aus P1–P3.

**Lokal ausführen:** AVD `auto2`, `sg kvm`, Boot-Check und Belegkommandos stehen in
[`../android-testumgebung.md`](../android-testumgebung.md) §5/§6; Maschinen-Wahrheit ist
`~/android/ENVIRONMENT.yaml` (Spiegel: [`../android-testumgebung.yaml`](../android-testumgebung.yaml)).

**Grenze:** **kein** projiziertes Android Auto. Auf der geteilten Perf-Sandbox ist T2 voll nutzbar;
die Car-App-Library-Oberfläche lässt sich dort nur auf dem **AAOS-AVD `auto-car`** (API 33) nativ
prüfen, nicht als Telefon-Projektion.

**Aufwand:** ~2–3 Tage; **CI:** +8–12 min pro Lauf.

### Stufe T3 — Android Auto über das Desktop Head Unit (DHU), nightly

> **Auf der Perf-Sandbox NICHT nutzbar (2026-12-03).** Das Play-Image liefert nur den
> Android-Auto-Stub (`com.google.android.projection.gearhead`, `AndroidAutoStubPrebuilt`,
> `versionName …-stub`); es gibt keinen Head-Unit-Server. `dhu.sh` verweigert den Start (Exit 2),
> nur `--transport-test`/`--gui` sind erlaubt, und der Connect endet mit
> „Failed to read from transport - disconnect". Echte Projektion braucht ein **Google-Konto mit
> echtem Android Auto** oder **AAOS**; beides fehlt hier. UI-Belege laufen über `screencap` +
> `logcat`, die Car-UI über den AAOS-AVD `auto-car`. Siehe
> [`../android-testumgebung.md`](../android-testumgebung.md) §9.
>
> **AAOS-UI ist verifiziert (2026-12-03/04):** Auf `auto-car` rendert die Car App Library
> (Demo `de.duchrow.autodemo`: `ListTemplate` → Tap → `MessageTemplate`) **und** der
> ReqogniLoom-Client selbst (restricted `MessageTemplate`, „Sprachnotiz"/„Später"). Das belegt die
> Template-Fläche, **nicht** die Projektion; S0 bleibt für S0.2/S0.3-Projektion blockiert. Details:
> [`../android-testumgebung.md`](../android-testumgebung.md) §6a.

**Werkzeug (nur auf einer Maschine mit echtem AA):** `extras;google;auto` (DHU),
`adb forward tcp:5277 tcp:5277`, DHU unter Xvfb.

**Deckt ab (wenn verfügbar):** die S0.3-Screens, P4-Screens, AC-8 und die Driving-Simulation
(`CarUxRestrictions`) aus P5.

**Grenzen — ehrlich benannt:**

- Auf dieser Instanz **blockiert** (Stub, kein Google-Konto); T3 bleibt eine Dokumentation für eine
  geeignete Maschine, kein lauffähiger CI-Job.
- Das DHU ist eine Desktop-Anwendung und braucht ein Display (Xvfb); begrenzt skriptbar.
- **Mikrofon im projizierten Modus** (S0.2 / E4) ist ohne Projektion **nicht testbar**; für
  STT-Tests gilt der Fake-Recognizer aus T1/T2, nicht ein echtes Mikrofon.
- **AAOS** simuliert *nicht* projiziertes Android Auto, ist aber die einzige Car-App-Library-UI-
  Fläche auf dieser Box (`auto-car`).

> **Ausführbares S0-Verfahren (D3, 2026-12-03):** Die konkreten Kommandos, die drei Fragen, die
> Belegliste und die GO/NO-GO-Vorlage stehen in
> [`evidence/2026-11-30-s0-android-auto.md`](evidence/2026-11-30-s0-android-auto.md) §3–§5. Ohne
> dort dokumentiertes GO bleibt P4 gesperrt.

**Aufwand:** ~3–5 Tage; **deutlich flakier** als T1/T2. **Nicht** als Required-Check.

## 3. Zuordnung zu den Plan-Tasks

| Plan-Task | T1 | T2 | T3 |
|---|---|---|---|
| S0.2 Mikrofon im projizierten Modus | — | — | **blockiert** (keine Projektion auf dieser Instanz) |
| S0.3 Hello-World + Templates + DHU | Template-Validierung | — | **Projektion blockiert** (AA-Stub); **AAOS-UI verifiziert** (`auto-car`) |
| P1 Phone-Fundament | Unit | Instrumented | — |
| P2 Capture (STT, Queue, Konflikt) | Fake-Recognizer, Queue | Instrumented | — |
| P3 Interview & Suche | Unit (Verträge) | Instrumented | — |
| P4 Car-Surface (falls S0=GO) | Template-/Session-Contract | — | **gesperrt**; AAOS-UI als Vorprobe |
| P5 Härtung/Abnahme | — | Gerätematrix-Emulator | Driving-Simulation **nicht verfügbar** |

## 4. CI-Integration (Skizze, nicht angelegt)

```yaml
# .github/workflows/android.yml — Entwurf
android-unit:                       # T1, required sobald das Modul existiert
  runs-on: ubuntu-latest
  steps:
    - uses: actions/setup-java@v4   # temurin 17
    - uses: android-actions/setup-android@v3
    - run: sdkmanager --licenses <<< "y"
    - run: ./gradlew :app:testDebugUnitTest

android-instrumented:               # T2, required
  runs-on: ubuntu-latest
  steps:
    - uses: actions/setup-java@v4
    - uses: android-actions/setup-android@v3
    - run: sdkmanager --licenses <<< "y"
    - run: sdkmanager "platform-tools" "platforms;android-35" \
             "build-tools;35.0.0" "system-images;android-35;google_apis;x86_64"
    - uses: reactivecircus/android-emulator-runner@v2
      with:
        api-level: 35
        target: google_apis
        arch: x86_64
        script: ./gradlew connectedDebugAndroidTest

android-auto-dhu:                   # T3, nightly / self-hosted, NICHT required
  # On the perf sandbox this CANNOT run: only the Android-Auto stub is present
  # (no head-unit server) — see §2 T3 and docs/android-testumgebung.md §9.
  # The sketch applies to a runner with a real Android Auto device/head unit.
  if: github.event_name == 'schedule'
  runs-on: [self-hosted, linux, kvm]  # oder ubuntu-latest, wenn /dev/kvm vorhanden ist
  steps:
    - run: sdkmanager --licenses <<< "y"
    - run: sdkmanager "extras;google;auto" "system-images;android-35;google_apis;x86_64"
    - run: adb forward tcp:5277 tcp:5277
    - run: xvfb-run -a "$ANDROID_HOME/extras/google/auto/desktop-head-unit" &
    - run: ./gradlew connectedDebugAndroidTest -Pandroid.testInstrumentationRunnerArguments.class=…CarSmoke
```

**Gate für T2:** ein Probe-PR, der den Job einmal grün zeigt. **Gate für T3:** der S0-Spike
reproduziert die vier Screens lokal; erst danach wird der nightly-Job gebaut.

**Lokale Ausführung (T1–T3):** Die verifizierte Testinstanz (AVDs `auto2`/`auto-car`,
`start-all.sh`, `sg kvm`, Boot-Check über `sys.boot_completed`, Belege, DHU-Grenzen) ist in
[`../android-testumgebung.md`](../android-testumgebung.md) beschrieben — nicht in einem
sandbox-lokalen Runbook.

## 5. Risiken und offene Entscheidungen

| Risiko | Wirkung | Gegenmaßnahme |
|---|---|---|
| Kein `/dev/kvm` auf dem Runner | Emulator startet nicht/langsam | Spike prüft es; sonst Larger-/Self-hosted-Runner |
| DHU-Interaktion nicht deterministisch | rote Nightly-Runs ohne Produktfehler | nur Screenshot-/Smoke-Assertions, Retries, nicht required |
| Google-APIs-Image ändert sich | Image-Drift | Image-Version im Repo pinnen (wie Backend/Frontend) |
| Mikrofon im projizierten Modus | E4 unbeantwortet | manueller S0.2-Versuch, kein Automatisierungsversprechen |
| Zwei Codebasen (Web/Android) | getrennte Testwelten | Verträge über die bestehende REST/MCP-Surface teilen |

**Offene Entscheidungen für den S0-Spike:**

- **D1:** Reicht `ubuntu-latest` mit KVM, oder braucht T3 einen self-hosted Runner?
- **D2:** Wird T3 überhaupt Required-nah (z. B. „nightly must pass before a release"), oder bleibt
  es Beweismittel?
- **D3:** Wird der S0-Hello-World nach dem Spike gelöscht (Plan sagt `.tmp/s0-car-hello/`) oder als
  `android/`-Skelett weitergeführt?

## 6. DoD dieses Dokuments

- [ ] S0-Spike startet T1 und T3 lokal reproduzierbar (Screenshots + Logs im Evidence-Dokument).
- [ ] T2-Job ist auf einem Probe-PR einmal grün und als Required-Check vorgeschlagen.
- [ ] Entscheidung D1–D3 dokumentiert; P4-Gate (S0) verweist auf dieses Dokument.

## 7. Trace

- Spec: `SPEC-android-capture-app` — `docs/specs/2026-11-30-android-capture-app-design.md`
- Plan: `docs/plans/2026-11-30-android-capture-app.md` — S0.2, S0.3, P4, P5
- REQ-Vorschläge: `REQ-L2-AND-001…006`
