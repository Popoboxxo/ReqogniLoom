---
type: STRATEGY
title: "Android-P5 — E2E gegen den Dev-Stack (Emulator auto2)"
status: partial
date: 2026-12-04
author_agent: developer
plan: "docs/plans/2026-11-30-android-capture-app.md"
spec_id: SPEC-android-capture-app
---

# Android-P5 — E2E gegen den Dev-Stack

Bezug: Spec `SPEC-android-capture-app`, Plan §7 (P5), Runbook
`docs/android-testumgebung.md`, P1–P3-Evidenz `2026-12-03-android-p1-p3-implementation.md`,
P4/AAOS `2026-12-03-android-p4-aaos.md`.

> **Gate:** Projektion/DHU bleibt `BLOCKED` (S0 ≠ GO). Dieser Lauf prüft den **Phone-Client** auf
> dem Emulator gegen den laufenden Dev-Stack — keine Projektion, kein Assistant, kein Head-Unit.

## 1. Aufbau und Methode

| | |
|---|---|
| Gerät | `emulator-5554` (AVD `auto2`, Android 15 / API 35), **nur diese Instanz**, kein Kill/Wipe; `emulator-5556` unberührt |
| App | `dev.reqogniloom.android`, `0.1.0-phone-foundation` (Debug), `pm clear` vor dem Lauf |
| Backend | `http://10.0.2.2:8001` (Dev-Stack; `ServerUrl` erlaubt HTTP nur für `10.0.2.2`) |
| Steuerung | `uiautomator dump` + Bounds + `adb shell input tap/text`; Belege je Schritt `screencap`, XML-Dump, `logcat` |
| Belege | `/home/hermes/repos/ReqogniLoom/.tmp/android-e2e/` (20+ Schritte, `INDEX.md`, ~8 MB) — **nicht committet** (kein Binary-Ort im Repo) |
| Credentials | Dev-Admin aus `.env` nur als Shell-Variable; nie ausgegeben, nie gespeichert; Passwortfeld maskiert (`text='•••••'`) |

## 2. Ergebnis je Schritt

| # | Schritt | Ergebnis | Beleg (lokal) |
|---|---|---|---|
| 1 | Server-URL `http://10.0.2.2:8001` eintragen | **PASS** — `Server einrichten` → `Speichern` → `Anmelden`, Hinweis „unverschlüsseltes HTTP — nur für die lokale Entwicklung" | `01`, `02` |
| 2 | Login (Dev-Admin) | **PASS** — `Anmelden` → Home mit `Sprachnotiz`, `Interview fortsetzen`, `Suchen`, `Einstellungen` | `03`, `04` |
| 3 | Workspace | **PASS** — erster Workspace `e2e-isolated-1796…` selektiert, als `Workspace: …` persistiert | `05` |
| 4 | Suche | **PASS (0 Treffer)** — `Keine Treffer` für `e` und `PERF`; korrekt, weil der einzige Treffer `REQ-001` `outdated` ist (Server `GET /api/v1/requirements/…` → 200) | `06` |
| 5a | On-Device-STT | **blocked (Umgebung)** — `Keine Sprache erkannt.`; Logcat: `SodaSpeechRecognizer` startet, `NO_SPEECH_DETECTED` (Code -1). Das Modell **ist** installiert; das Emulator-Mikrofon liefert kein Audio. Kein Fake-Transkript. | `08`, `09` |
| 5b | Capture-Key-Enrollment | **PASS** — `Schlüssel einrichten` → `Capture-Schlüssel eingerichtet.` / `Aktiv bis 2027-03-04`; Server `POST /api/v1/api-keys/` → **201** | `12` |
| 5c | Capture (mit Key) | **blocked (Umgebung)** — Server `POST /api/v1/suggestions/capture/` → **400**; Ursache: der **laufende** Dev-Backend-Container ist 41 h alt und kennt `android`/`android_auto` nicht (siehe §3). | `13`, `20` |
| 6 | Logout/Revoke | **PASS** — `Schlüssel widerrufen` → `Nicht eingerichtet…`; Server `DELETE /api/v1/api-keys/{id}/` → **204** | `17`, `21` |

## 3. Befund: veralteter Dev-Backend-Container (kein App-Bug)

Der Repo-Stand (`origin/main`) enthält die P2.1-Labels; der **laufende** Container nicht:

| Quelle | `CAPTURE_CLIENTS` |
|---|---|
| Repo `backend/application/capture_service.py` | 9 Labels inkl. `android`, `android_auto` |
| laufender Container (`docker exec …`) | 7 Labels (ohne `android`, `android_auto`), Container `Up 41 hours` (2026-12-02) |

Damit ist der 400 eine **Umgebungs-Staleness**, kein Client-Fehler: die App sendet das im Contract
vorgesehene Label (`android` bzw. `android_auto`). Reproduktion/Behebung für den Operator:

```bash
# Beweis (read-only)
docker exec <backend-container> python -c \
  "from application.capture_service import CAPTURE_CLIENTS; print(sorted(CAPTURE_CLIENTS))"
# Behebung: Container aus dem aktuellen Stand neu bauen/starten (Dev-Stack)
cd /home/hermes/repos/ReqogniLoom && make up      # recreated Container bei geänderter Config/Code
```

Nach dem Rebuild ist AC-2 erneut zu prüfen (Vorschlag erzeugen → Web-Posteingang). **Nicht** in
diesem Lauf behauptet.

## 4. Gefundene und behobene App-Probleme (mit Tests)

Der E2E-Lauf hat drei reale Client-Probleme aufgedeckt; alle sind behoben und getestet:

1. **Irreführende Queue-Meldung.** Ohne Capture-Key meldete die App „Offline gespeichert … Wird bei
   Verbindung übertragen", obwohl das Gerät online war. Jetzt trägt `CaptureOutcome.Queued` einen
   `QueueReason` (`OFFLINE`/`CAPTURE_KEY_MISSING`/`MANUAL`); die Meldung nennt den echten Grund.
   `CaptureNoticesTest` (4 Tests), on-device verifiziert: „Lokal gespeichert (1 …), weil der
   Capture-Schlüssel fehlt …".
2. **Server-Details als Liste wurden verschluckt.** Der Capture-Endpunkt liefert
   `details: [{"client": [...]}]`; der Mapper machte daraus Index-Keys, sodass die Client-Label-Meldung
   nie griff und stattdessen „Bitte kürzen" erschien. `ErrorMapping.readDetails` entpackt
   Feld-Dicts in Listen; `ErrorMappingTest` deckt die exakte Server-Form (+2 Tests). On-device:
   „Der Server akzeptiert das Client-Label nicht. App- und Server-Version prüfen."
3. **Settings listete alle Workspaces ungebremst.** 366 Zeilen schoben die Capture-Key-Sektion aus
   dem Sichtbereich (der erste E2E-Lauf hielt sie deshalb für nicht vorhanden). Die Sektion steht
   jetzt **vor** der Liste; die Liste ist auf 25 Zeilen begrenzt und hat ein Suchfeld
   (`WorkspaceFilter`, 3 Tests). On-device ohne Scrollen sichtbar verifiziert.

**Lokaler Build nach den Fixes:** `BUILD SUCCESSFUL`, Lint **0 Fehler**, APK ~46,5 MB; Testzahlen
siehe §5.

## 5. Testzahlen (lokal, 2026-12-04)

| Modul | Tests |
|---|---|
| core:network | 25 |
| core:auth | 16 |
| core:queue | 14 |
| core:speech | 8 |
| feature:capture | 4 (neu) |
| feature:car | 17 |
| app | 3 (neu) |
| **Summe** | **87** (0 Fehler, 0 skipped) |

Lint: **0 Fehler**, 50 Warnungen (nur Versions-/Manifest-Hinweise).

## 6. AC-Abdeckung aus diesem Lauf

| AC | Stand |
|---|---|
| AC-1 (freie URL, kein Crash) | **belegt** (Schritt 1) |
| AC-2 (Capture → Vorschlag) | **blockiert** durch veralteten Backend-Container; Client-Pfad und Fehlerbild belegt, Neulauf nach Rebuild offen |
| AC-3 (Bestätigung im Web) | nicht ausgeführt (kein `created` erzeugt) |
| AC-4 (Offline-Queue, genau einmal) | Client-seitig belegt (Queue-/Konfliktpfad, Idempotenz-Tests); 10-min-Flugmodus am Gerät offen |
| AC-5 (Konflikt sichtbar) | **belegt** — zwei E2E-Notizen landeten als Konflikte im Inbox-Bereich, nicht verworfen |
| AC-7 (Suche ≤ 5) | Pfad belegt (0 Treffer korrekt, `limit=5`); Trefferfall offen |
| AC-8/9/12 (Car) | nicht Teil dieses Laufs (AAOS-UI siehe P4-Evidenz) |
| AC-10 (kein Audio) | unverändert konstruktiv (kein Audio-Pfad im Code) |
| AC-11 (Logout/Revoke) | Revoke **belegt** (204 + lokale Löschung); vollständiger Logout-Wipe nicht erneut ausgeführt |

## 7. Offene Gaps

1. **Dev-Backend rebuild** und AC-2/AC-3-Neulauf (Vorschlag → Web-Posteingang).
2. **STT-Eingabe** auf einem Gerät mit echtem Mikrofon; im Emulator nur `NO_SPEECH_DETECTED`.
3. **Projektion/DHU**, Mikrofon im projizierten Modus, Assistant, TTS auf Head-Unit — unverändert offen.
4. **Suchtreffer-Fall** mit einem nicht-`outdated` Artefakt; Latenz E4.
5. **10-min-Flugmodus** (AC-4) am Gerät; Gerätematrix (P5.1).

## 8. Belege

Lokaler Evidenzordner: `/home/hermes/repos/ReqogniLoom/.tmp/android-e2e/` mit `INDEX.md`,
`01`–`21` (PNG/XML/Logcat), `16-backend-clients.txt`, `18-verification.md`, `22-verification.md`.
**Nicht committet** (Binaries/Logs bleiben lokal). Reproduktion: `docs/android-testumgebung.md`
§6 (Start/Boot/Belege) plus die Schritte aus §2.
