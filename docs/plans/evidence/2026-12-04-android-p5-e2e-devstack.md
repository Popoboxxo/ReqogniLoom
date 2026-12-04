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
| Backend | `http://10.0.2.2:8001` (Dev-Stack; `ServerUrl` erlaubt HTTP nur für `10.0.2.2`); positiver Lauf gegen `origin/main` `a2f16fa8` mit 9 Capture-Labels |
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
| 5c | Capture (mit Key) | **PASS** (nach Backend-Rebuild, siehe §9) — Server `POST /api/v1/suggestions/capture/` → **200**, `created` 1; App meldet „1 Vorschlag/Vorschläge erstellt. Bitte im Web bestätigen"; Vorschlag im Inbox-Endpoint sichtbar. | `13`, `20`, `03-capture-created` (positiv) |
| 6 | Logout/Revoke | **PASS** — `Schlüssel widerrufen` → `Nicht eingerichtet…`; Server `DELETE /api/v1/api-keys/{id}/` → **204** | `17`, `21` |

## 3. Befund: veralteter Dev-Backend-Container (kein App-Bug) — **behoben**

> **Nachtrag 2026-12-04:** Der Container wurde aus `origin/main` `a2f16fa8` neu gebaut und meldet
> **9** Labels inkl. `android`/`android_auto`. Der positive Pfad ist in §9 belegt. Der Abschnitt
> bleibt als Ursachenprotokoll des ersten Laufs stehen.

Der Repo-Stand (`origin/main`) enthält die P2.1-Labels; der **damals laufende** Container nicht:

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
| AC-2 (Capture → Vorschlag) | **belegt** (2026-12-04, Backend `a2f16fa8`): Server- und App-Pfad erzeugen je einen Vorschlag, Inbox bestätigt beide (§9) |
| AC-3 (Bestätigung im Web) | Inbox **belegt**; Acceptance im Web/über REST nicht ausgeführt (menschliche Entscheidung, out of scope dieses Laufs) |
| AC-4 (Offline-Queue, genau einmal) | Client-seitig belegt (Queue-/Konfliktpfad, Idempotenz-Tests); 10-min-Flugmodus am Gerät offen |
| AC-5 (Konflikt sichtbar) | **belegt** — zwei E2E-Notizen landeten als Konflikte im Inbox-Bereich, nicht verworfen |
| AC-7 (Suche ≤ 5) | Pfad belegt (0 Treffer korrekt, `limit=5`); Trefferfall offen |
| AC-8/9/12 (Car) | nicht Teil dieses Laufs (AAOS-UI siehe P4-Evidenz) |
| AC-10 (kein Audio) | unverändert konstruktiv (kein Audio-Pfad im Code) |
| AC-11 (Logout/Revoke) | Revoke **belegt** (204 + lokale Löschung); vollständiger Logout-Wipe nicht erneut ausgeführt |

## 7. Offene Gaps

1. **Acceptance/Web-UI** eines erzeugten Vorschlags (AC-3) ist nicht ausgeführt; die Inbox ist belegt.
2. **STT-Eingabe** auf einem Gerät mit echtem Mikrofon; im Emulator nur `NO_SPEECH_DETECTED`.
3. **Projektion/DHU**, Mikrofon im projizierten Modus, Assistant, TTS auf Head-Unit — unverändert offen.
4. **Suchtreffer-Fall** mit einem nicht-`outdated` Artefakt; Latenz E4.
5. **10-min-Flugmodus** (AC-4) am Gerät; Gerätematrix (P5.1).
6. **Frische Dev-Tenants** brauchen zwei Laufzeit-Vorbedingungen für Capture: `capture.enabled=true` und ein funktionierendes LLM-Modell (siehe §9.4).

## 8. Belege

Lokaler Evidenzordner: `/home/hermes/repos/ReqogniLoom/.tmp/android-e2e/` mit `INDEX.md`,
`01`–`21` (PNG/XML/Logcat), `16-backend-clients.txt`, `18-verification.md`, `22-verification.md`.
Positiver Lauf: `/home/hermes/repos/ReqogniLoom/.tmp/android-e2e-positive/` (`REPORT.md`,
`00-*` API-Bodies, `01`–`04` UI-Belege). **Nicht committet** (Binaries/Logs/Key-Material bleiben
lokal). Reproduktion: `docs/android-testumgebung.md` §6 (Start/Boot/Belege) plus §2/§9 hier.

## 9. Positiver Capture-Pfad (2026-12-04, Backend `a2f16fa8`)

### 9.1 Server-Pfad (JWT + Agent-Key)

| Schritt | Ergebnis |
|---|---|
| Workspace | `38ffcea8-126f-44a0-a2e2-93e6342b44a0` (`e2e-isolated-1796…`) |
| Key anlegen (`POST /api/v1/api-keys/`) | **201** — `principal_type=agent`, `scope=author`, `capture_enabled=true`, Workspace-Fence, 30 Tage |
| Capture (`client="android"`) | **200** — `created: ["4b715044-…"]`, `skipped` alle 0 |
| Inbox (`GET /api/v1/suggestions/?workspace_id=…`) | Eintrag `kind=artifact_create`, `status=open`, `producer=suggestion.capture`, `client=android`, Ziel `Requirement` |
| Negativ-Label (`client="ios"`) | **400** — `VALIDATION_ERROR`, `details:[{"client":["\"ios\" is not a valid choice."]}]` (erwartet; nur ungültige Labels) |
| Key widerrufen (`DELETE /api/v1/api-keys/{id}/`) | **204**, anschließend `revoked=true` |

### 9.2 App-Pfad (`emulator-5554`, Debug-APK aus `origin/main`)

| Schritt | Ergebnis |
|---|---|
| Enrollment | UI „Capture-Schlüssel eingerichtet.", „Aktiv bis 2027-03-04"; Server **201** |
| STT-Probe (`Aufnehmen`) | UI „Keine Sprache erkannt."; Logcat `NO_SPEECH_DETECTED code -1` — Emulator-Mikrofon stumm, **kein Fake** |
| Manueller Textpfad (`Transkript` → `Senden`) | UI „1 Vorschlag/Vorschläge erstellt. Bitte im Web bestätigen — die App entscheidet nichts." |
| Inbox | Zähler **1 → 2**; neuer Eintrag `d730e71d-…`, `client=android`, Excerpt „App-Pfad: Sitzung nach 30 Minuten beenden." |
| Client-Label-Fehler | **nicht** angezeigt (Server akzeptiert `android` → 200); die Meldung bleibt nur für echte ungültige Labels (Unit-Test) |
| Revoke | UI „Capture-Schlüssel widerrufen." + „Nicht eingerichtet…"; Server **204** |

Damit sind **AC-2** (Server- und App-Pfad) und der Inbox-Teil von **AC-3** belegt; die
menschliche Acceptance im Web wurde nicht ausgeführt.

### 9.3 Evidence

`.tmp/android-e2e-positive/`: `REPORT.md`, `00-key-create.json`, `00-capture-response.json`,
`00-inbox-entry.json`, `00-negative-label-400.json`, `00-key-revoked.json`, `00-server-context.txt`,
`01-enroll.*`, `02-stt*` (inkl. „Keine Sprache erkannt."), `03-capture-created.*`,
`03-inbox-entry.json`, `04-revoked.*` — Secret-Scan clean, kein Key/JWT im Repo.

### 9.4 Laufzeit-Vorbedingungen (Dev-Tenant)

Ein frischer Dev-Tenant braucht für Capture zwei Einstellungen (beide ohne Code-Änderung):

1. **`capture.enabled=true`** für den Workspace (`PATCH …/workspaces/<id>/preference-values/`), sonst
   `409 CAPTURE_DISABLED`.
2. **Ein funktionierendes LLM-Modell.** Der Tenant stand auf dem deprecated `beam-free` ohne Key →
   `503 LLM_UNAVAILABLE` („Missing credentials … OPENAI_API_KEY"). Umgestellt auf `beam-contributor`
   mit Key über den verschlüsselten Produkt-Endpoint; der Key wurde nie ausgegeben oder gespeichert.

Rücknahme auf Wunsch: `capture.enabled` → `null`, `api_key` → leer, `model_name` → `beam-free`.
