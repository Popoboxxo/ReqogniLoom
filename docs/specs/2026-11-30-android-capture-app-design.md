# ReqogniLoom Android-Client mit Android-Auto-Darstellung — Spec

> Status: **APPROVED (2026-11-30), Amendment D2/D3 (2026-12-03)** — Freigabe auf Nutzeranweisung
> („durchlaufe die Pipeline") nach Review-Iteration 3 (`APPROVE_WITH_CHANGES`, R1–R4 eingearbeitet).
> Implementierung erst nach Plan und Spike S0; der Nachtrag §0 ändert den Audio-Scope (D2) und
> hält P4 hinter dem S0-Gate (D3).
>
> Trace-Anker: `spec-id: SPEC-android-capture-app`
>
> Grundlage: Brainstorming nach `.agent-meta/rules/1-generic/brainstorming-gate.md` (Fragen einzeln,
> 2–3 Ansätze mit Trade-offs, Abschnittsabnahme) und `.agent-meta/rules/1-generic/spec-plan-workflow.md`.
> Klassifikation: **Architectural** (neue Client-Subsystem-Grenze, Auth-/Contract-Erweiterung,
> plattformspezifische Oberfläche). Damit gilt: Systemdesign → Spec → Review → Approval → Plan.
>
> Review-Historie: Iteration 1 (2026-11-30) = `REJECT` (2 Blocker: F1 Offline-Interview vs.
> Multi-Modus, F2 Doppel-Credential ungelöst; dazu F3–F15). Iteration 2 = `APPROVE_WITH_CHANGES`
> (F1/F2 geschlossen; F16 major: User-Key durfte accept/reject; F17–F21 minor). Diese Fassung
> arbeitet F16–F21 ein: Capture-Key jetzt `principal_type: "agent"` mit Workspace-Fence und
> kurzer Laufzeit, Acceptance serverseitig gesperrt.

## 0. Nachtrag 2026-12-03 — Nutzerentscheidungen D2/D3

Dieser Nachtrag ändert **nur** den Audio-Scope und den S0-Vollzug; alle anderen Zusagen
bleiben unverändert. Er ist maßgeblich, wo der ältere Text abweicht.

- **D2 — kein Roh-Audio in v1.** Es gibt **keinen** Audio-Puffer und **keinen** Audio-Upload.
  Spracherkennung läuft ausschließlich on-device und nur dort, wo das Gerät sie anbietet
  (`SpeechRecognizer.createOnDeviceSpeechRecognizer`, Android 12+/API 31+ mit installiertem
  Modell). Fehlt sie, zeigt die App eine klare Meldung und bietet Texteingabe an; sie weicht
  **nicht** auf einen Netzwerk-Erkenner aus. whisper.cpp und Server-STT sind ausdrücklich
  **nicht** v1. AC-4 und AC-10 sind entsprechend neu gefasst (§8); AC-10 ist damit trivial
  erfüllt (kein Pfad, auf dem Audio das Gerät verlässt).
- **D3 — S0 wird auf einer geeigneten Maschine ausgeführt; P4 bleibt gated.** Der Spike ist
  vorbereitet (Runbook in `docs/plans/evidence/2026-11-30-s0-android-auto.md`), aber **nicht
  gelaufen**. Ohne dokumentiertes GO startet P4 nicht.


## 1. Problem / Ziel / Nicht-Ziele

### 1.1 Problem

Requirements-Arbeit verliert Zeit außerhalb des Schreibtischs: Ideen, Kundenaussagen und
Interview-Antworten entstehen im Auto, im Zug oder zwischen Terminen und werden später
rekonstruiert. Die PWA-Installation auf Android ist unzuverlässig — dokumentiert in
`docs/features/mobile-and-pwa.md`: andere Android-Browser erzeugen nur eine Browser-Verknüpfung,
ein Nachweis auf echtem Gerät steht aus (REQ-L2-RF-213/215, Status „Teilweise"). Gleichzeitig
bleibt das Auto-Display als Nutzungsfläche vollständig ungenutzt.

### 1.2 Ziel

Eine native Android-App (Kotlin) als **zweiter Client auf dem bestehenden Funktionsumfang**:

1. **Quick Capture** — voice-first: Sprachnotiz → Transkript → KI-Vorschlag für Artefakttyp
   (`StakeholderNeed`/`Requirement`/`Issue`/…) → Bestätigung → bestehender Entwurf.
2. **Geführtes Interview** — mehrtypige Interview-Session (`session_kind="multi"`), fortsetzbar,
   offline mit gepufferten Chat-Turns.
3. **Suche + Push** — bestehende Artefakt-Suche und Schnell-Erfassung von Ideen/Anforderungen.
4. **Android-Auto-Darstellung** — Car App Library (Templates), Assistant als Fallback.
5. **Offline-Queue** — idempotent für Capture und Interview-Turns.

Leitplanke (Nutzerentscheidung): **kein neues Fachfeature.** Der Client bewegt sich im
Funktionsumfang des Bestands; er ergänzt die PWA, ersetzt sie nicht.

### 1.3 Nicht-Ziele (v1)

- Kein Merge von Artefakten (kein Endpoint, kein Nutzen) — **gestrichen**.
- Keine neuen Artefakttypen, kein neues Klassifikationsmodell.
- Kein Sprachdiagramm (v1.1-Kandidat).
- **Kein Roh-Audio-Puffer und kein Audio-Upload** (D2, 2026-12-03) — v1 hält und überträgt nur Text.
- Kein voller Offline-Lesemodus (nur Schreib-Queue).
- Kein iOS, kein öffentliches Play-Listing.
- Keine Änderung der Web-App oder der MCP-Tool-Oberfläche.

### 1.4 Erfolgskriterien (getrennt nach Oberfläche)

**Phone (verbindlich ab v1):**

| # | Kriterium | Zielwert |
|---|---|---|
| E1 | Capture-Dauer (Sprache → bestätigter Entwurf), online | ≤ 30 s |
| E2 | Verlorene Captures bei 10 min Offline-Nutzung | 0 |
| E3 | Interview nach App-Neustart fortsetzbar (online) | 100 % |
| E4 | Suchtreffer-Latenz (typischer Workspace) | ≤ 2 s |

**Auto (verbindlich erst nach Spike S0, siehe §6.3):**

| # | Kriterium | Zielwert |
|---|---|---|
| E5 | Android-Auto-Review | bestanden |
| E6 | Verstöße gegen `CarUxRestrictions` | 0 |
| E7 | Car-Capture (TTS + 1 Tap) | ≤ 45 s |

Die Car-Kriterien sind **Gate nach dem Spike**, nicht Teil der v1-Abnahme vor S0. Fällt S0 negativ
aus, bleibt die Phone-App vollständig nutzbar und die Auto-Oberfläche entfällt (Assistant-Fallback).

## 2. Klassifikation, Leitplanken und verworfene Alternativen

| Aspekt | Entscheidung |
|---|---|
| Nutzung | Beides, **Fahrer zuerst** (voice-first), Touch nur für Beifahrer/Stand |
| Auto-Pfad | **Car App Library zuerst**, Assistant-Fallback |
| Server | **Frei konfigurierbare URL** (Cloud + Self-Hosted), Host-Bindung (§7) |
| Vertrieb | **Play interner Test-Track** (Auto) + MDM (Phone) |
| Audio | **Nur Transkript**; **kein Roh-Audio-Puffer und kein Upload** (D2, 2026-12-03, §5.2) |
| Capture-Modell | **Bestehender Entwurf**, Typ per KI-Vorschlag |
| Credentials | **Zwei-Credential-Modell**: JWT (Mensch) + nutzergebundener Capture-Key (`principal_type=agent`, Geräte-Label) |
| Offline | **Queue für Capture + Interview-Turns**, idempotent |

### 2.1 Warum native (und nicht PWA/Hybrid)

| Option | Vorteile | Nachteile | Entscheidung |
|---|---|---|---|
| **Native Kotlin + Car App Library** | Offline-Queue, Hintergrund-Sync, Share-Intent, echtes Auto-Display, Keystore | zweite Codebasis, Play-Review | **gewählt** |
| PWA + Assistant-Sprachintents | kein zweiter Codebaum, sofort verfügbar | kein Auto-Display, keine verlässliche Hintergrund-Aufnahme, Installationsproblem bleibt | verworfen (deckt Ziel nicht) |
| Hybrid (Native Shell + WebView) | weniger UI-Duplikat | WebView ist im Auto nicht zulässig, Offline/Audio weiterhin nativ | verworfen |
| Do nothing | kein Aufwand | tote Zeit bleibt ungenutzt, PWA-Problem bleibt | verworfen |

**Konflikt, bereits aufgelöst:** „Car App Library" und „kein Play" schließen sich aus; die
Auto-Oberfläche wird über einen **internen Play-Test-Track** verteilt (kein öffentliches Listing).

## 3. Ist-Stand: Wiederverwendbare Bausteine (belegt)

Die zentrale Erkenntnis: Der Server kann den Kern bereits. Die App ist überwiegend ein
**dünner Client**, keine neue Fachlogik.

### 3.1 `suggestion.capture` — „Text rein, Vorschläge raus" (ADR-032)

| Aspekt | Befund |
|---|---|
| Service | `backend/application/capture_service.py::CaptureService.capture` |
| REST | `POST /api/v1/suggestions/capture/` (`SuggestionCaptureView`) |
| MCP | `suggestion.capture` (`backend/mcp_server/tools/suggestion.py`) |
| Eingabe | `workspace_id`, `text`, `client`, optional `source_session`, `message_id`, `idempotency_key` |
| Ausgabe | `{created: [uuid], skipped: {duplicate, filtered, invalid, redacted}, request_id}` |
| Eigenschaften | Redaction, Regel-Filter, Idempotenz, Quota, ein zustandsloser LLM-Call, Vorschlag statt Schreiben |
| Persistenz | Nur redigierter, längenbegrenzter Auszug + SHA-256 — **kein Rohtext** |
| Credential | **API-Key only** (`backend/application/base.py::require_capture_context`): `AuthMethod.API_KEY` + `api_key_id`, Write-Scope, `ApiKey.capture_enabled` |

**Empirisch geprüft (2026-11-30, Dev-Stack):** menschliche JWT-Session → **409
`PRODUCER_CONTEXT_REQUIRED`**; `capture.enabled=false` (Default) → **409 `CAPTURE_DISABLED`**.
Acceptance ist menschlich (`suggestion.accept` verweigert Agenten) — „Vorschlag erzeugen ≠
Vorschlag entscheiden".

### 3.2 Interview (mehrtypig)

| Aspekt | Befund |
|---|---|
| Start | `POST /api/v1/interviews/` mit `{workspace_id, session_kind: "multi"}` → **201** (mit JWT geprüft) |
| Zustand | `GET /api/v1/interviews/{id}/state/` |
| Dialog | `POST /api/v1/interviews/{id}/chat/` (eine Server-Turn) |
| Felder | `POST /api/v1/interviews/{id}/answer/` — **nur Single-Modus**; Multi wirft `ValidationError` („use chat()") |
| Vorschlag | `GET /api/v1/interviews/{id}/propose/` |
| Formalisieren | `POST /api/v1/interviews/{id}/formalize/` mit `confirmed_proposal` |
| Typen | `Requirement`, `ArchitectureElement`, `StakeholderNeed`, `Risk`, `TestCase`, `Adr`, `Issue`, `Goal` |

Die Multi-Session ist **genau die gewünschte KI-Typbestimmung** — aber sitzungsgebunden und
**ohne Feldprotokoll**. Offline werden deshalb ausschließlich **Chat-Turns** gepuffert (§4.3).

### 3.3 Suche

`GET /api/v1/search/?workspace_id=<uuid>&q=<text>&limit=<n>` → `{results, total_count, page, limit,
query, mode, mode_used, vector_backend, degraded, degraded_reason}`. Mit JWT geprüft (200).

### 3.4 Auth

`POST /api/v1/auth/login/` (JWT) und `POST /api/v1/auth/refresh/` existieren; API-Keys über
`/api/v1/api-keys/`. Jeder authentifizierte, rollenhaltende Nutzer darf **eigene** Keys per
**JWT** anlegen/lesen/widerrufen (`api_key_views.py:75`, RBAC-Fix #716) — Voraussetzung für das
Enrollment in §4.1. Die Key-**Mutation über einen API-Key** verlangt dagegen den ADMIN-Tier
(`required_scope_operation`); für den JWT-Enrollment-Pfad ist das irrelevant, aber der Capture-Key
darf nie zur Key-Verwaltung dienen (F21). Ein Authorization-Code-/PKCE-Flow existiert nicht (E7).

### 3.5 Mobile-Baseline

Die PWA-Baseline (REQ-209…215) liefert Manifest, Service Worker, mobile Layouts und
Playwright-Geräteprofile. Sie bleibt die Referenz für Verhalten, nicht für die native UI.

## 4. Interface Contracts

> Nur additive Änderungen. Bestehende Signaturen bleiben unverändert.

### 4.1 Authentifizierung: Zwei-Credential-Modell (entschieden)

Die App hält **zwei** Credentials mit serverseitig getrennten Rechten:

| Credential | Erzeugung | Verwendung | Speicherung |
|---|---|---|---|
| **User-JWT** | `POST /auth/login/`, `POST /auth/refresh/` | Suche, Interview, Suggestions lesen/accept/reject, API-Key-Verwaltung, alles Menschliche | Android Keystore |
| **Capture-Key** | Nutzer legt ihn nach Login **per JWT** über `POST /api/v1/api-keys/` an: `principal_type: "agent"`, `capture_enabled: true`, Write-Scope, `workspace_ids`-Fence, kurzes `expires_at`, Name `android-capture-<user>` | **ausschließlich** `POST /suggestions/capture/` | Android Keystore, nie in Logs |

Begründung: `suggestion.capture` verlangt fail-closed einen `api_key_id` (§3.1); Acceptance
verlangt fail-closed einen Menschen. Beide Anforderungen bleiben unverändert. Der Key wird
bewusst als **Agent-Prinzipal** angelegt: `suggestion_adapters._assert_human_decision` verweigert
jedem `actor_type == "agent"` das Annehmen/Ablehnen. Die Trennung „Vorschlag erzeugen ≠
Vorschlag entscheiden" ist damit **serverseitig erzwungen**, nicht nur Client-Konvention (F16).

Regeln:

- Enrollment ist **nutzerinitiiert** (expliziter Dialog), nicht automatisch im Hintergrund;
  Key-**Anlage** ausschließlich per JWT, nie per Capture-Key (F21).
- `workspace_ids` begrenzt den Key auf die Workspaces des Nutzers; `expires_at` ist kurz
  (z. B. 90 Tage) und wird beim App-Start geprüft.
- Der Key wird beim Logout gelöscht und serverseitig widerrufen (`DELETE /api/v1/api-keys/{id}/`).
- Fehlt der Key (widerrufen/abgelaufen), fällt Capture auf „nur lokale Queue" zurück und fordert
  Re-Enrollment an; Suche/Interview funktionieren weiter über JWT.
- **Residualrisiko (dokumentiert, korrigiert):** Der Key hat einen Write-Scope (für
  `suggestion.capture` erforderlich) und ist ein Agent-Prinzipal, der die **Rollen des
  Eigentümers erbt**. Ein Leak erlaubt im gefenceten Workspace daher Lesen/Suchen,
  Interview-Turns und allgemeine Schreiboperationen im Rahmen der Eigentümer-Rollen —
  **aber keine Suggestion-Acceptance** (`_assert_human_decision`). Mitigation: Fence auf genau
  einen Workspace, kurze Laufzeit, sofortiger Revoke.
- **Vorbedingung (R2):** Enrollment setzt eine **Write-Rolle** in mindestens einem adressierten
  Workspace voraus (Agent-Keys brauchen einen Write-Scope; #1608 verbietet einen Tier über den
  eigenen Rechten). Reine Viewer können lesen/suchen/interviewen (JWT), aber **nicht capturen**.
- **Quota:** `CAPTURE_CALLS_PER_HOUR` gilt pro `(Workspace, Key)`. **Ein Key pro Nutzer**, Gerät
  ist nur Namens-Label (F19); Zweitgeräte nutzen denselben Key, damit das Budget zusammenbleibt.
- **Offen (E7):** PKCE/Device-Authorization ersetzt später den Login-Flow; das Credential-Modell
  bleibt gleich.

### 4.2 Capture

Bestehend: `POST /api/v1/suggestions/capture/` (siehe 3.1).

**Additive Änderung A1:** `CAPTURE_CLIENTS` (`backend/application/capture_service.py:89`) um
`"android"` und `"android_auto"` erweitern. Fehlerpfad bei unbekanntem Client bleibt
`VALIDATION_ERROR`. Keine Auswirkung auf `tool-manifest.json` (Client-Label, kein MCP-Tool);
der bestehende Drift-/Contract-Test bleibt unverändert.

### 4.3 Interview

Bestehende Contracts aus 3.2. Verbindliche Client-Regeln:

- **Online:** `chat` pro Turn; `state` zum Resume; `formalize` nur am Schreibtisch.
- **Offline:** es werden **Chat-Turns** (Nutzertext) gepuffert — **niemals** `answer`, weil der
  Multi-Modus Feldantworten mit `ValidationError` ablehnt. Replay strikt sequenziell
  (Turn 1 senden → Antwort abwarten → Turn 2 senden). Puffertiefe: **max. 5 Turns**; alle
  beziehen sich auf dieselbe zuletzt empfangene Frage, d. h. N Antworten ergeben N Chat-Turns
  in Reihenfolge (F20). Die App weist darauf hin, dass die nächste Frage erst online kommt.
- **Fragen-Prefetch:** nur online; die App hält die zuletzt empfangene Frage und erlaubt offline
  weitere Antworten „zur letzten Frage". Ist der Puffer erschöpft, sagt die App „weiter, wenn
  online" — sie erfindet keine Fragen.
- `formalize` wird nie offline oder im Auto ausgelöst.

### 4.4 Suche

Bestehender Contract aus 3.3. Der Client zeigt maximal 5 Treffer pro Screen (Fahrer-Sicherheit),
Beifahrer/Stand darf scrollen.

### 4.5 Offline-Queue

| Feld | Zweck |
|---|---|
| `client_item_id` (UUID) | Idempotenz-Schlüssel → `idempotency_key` |
| `kind` | `capture` \| `interview_turn` |
| `payload` | Transkript, Workspace-ID, Quelle (`phone`/`car`), bei Interview: `session_id` + Turn-Index |
| `created_at`, `attempts`, `last_error` | Retry-Steuerung (WorkManager, exponentielles Backoff) |
| `state` | `queued → sending → done / conflict` |

Konfliktregel: Serverantwort gewinnt; ein `409`/`400` markiert den Eintrag als `conflict` und
zeigt ihn in der Inbox — **kein stiller Drop**. Interview-Turns werden nur in Reihenfolge
gesendet; ein Konflikt stoppt die Session-Queue und verlangt eine Nutzerentscheidung.

## 5. Datenfluss

### 5.1 Quick Capture (online)

```
Mikrofon → STT (on-device) → Text (kein Audio gespeichert, kein Upload)
  → POST /suggestions/capture/ {workspace_id, text, client:"android", idempotency_key}  [Capture-Key]
  → Vorschlag (Typ + Titel + Excerpt)
  → Nutzer bestätigt → POST /suggestions/{id}/accept/                                   [User-JWT]
  → bestehender Entwurf (Need/Requirement/Issue)
```

### 5.2 Quick Capture (offline)

On-Device-STT braucht kein Netz; der Offline-Fall ist deshalb ein reiner **Text**-Fall:

```
Mikrofon → STT (on-device) → Transkript → Queue-Eintrag (client_item_id, payload.text, state=queued)
  → Replay mit idempotency_key → 200: done | 409/400: conflict (sichtbar)
```

- **Kein Roh-Audio-Puffer, kein Upload (D2, 2026-12-03).** Die App schreibt nie Audio auf den
  Datenträger und besitzt keinen Multipart-/Upload-Pfad. `SpeechRecognizer` liefert ausschließlich
  Text. Scheitert die Erkennung oder fehlt das On-Device-Modell, zeigt die App eine klare Meldung
  und bietet Texteingabe an — kein stiller Verlust, aber auch kein erfundener Erfolg.
- **Gerätevoraussetzung:** Voice-Capture ab Android 12 (API 31) mit installiertem On-Device-Modell.
  Ältere Geräte und Geräte ohne Modell nutzen die Tastatur; die Queue funktioniert dort unverändert.
- **Konsequenz für E2/AC-4:** Die Queue hält den bereits erkannten Text. Ein Gerät ohne
  On-Device-Modell kann nicht per Sprache erfassen — das ist eine dokumentierte Grenze, keine
  stille Datenverlust-Lücke.
- Der Server erhält ausschließlich Text; **AC-10 ist konstruktiv erfüllt** (kein Audio-Pfad im
  Code, kein Multipart-Body).

### 5.3 Interview (Auto/offline)

```
online:  POST /interviews/ {session_kind:"multi"} → session_id + erste Frage
         → TTS liest Frage → Fahrer antwortet → POST /chat/ → nächste Frage
offline: letzte Frage bleibt sichtbar; Antworten werden als Chat-Turns gepuffert
         → bei Verbindung: Replay Turn 1..n sequenziell
„Später": Session bleibt in_progress; Resume über GET /state/ (online)
```

### 5.4 Suche

```
Suchbegriff (Sprache oder Tastatur im Stand)
  → GET /search/?workspace_id=…&q=…      [User-JWT]
  → max. 5 Treffer, ein Tap öffnet das Artefakt (nur Beifahrer/Stand)
```

## 6. Android-Auto-Konzept

### 6.1 Templates und Flows

| Screen | Template | Inhalt |
|---|---|---|
| Start | `PaneTemplate` | „Sprachnotiz", „Interview fortsetzen", „Suchen" |
| Capture | `MessageTemplate`/`LongMessageTemplate` | Aufnahmezustand, ein Primärknopf |
| Interview | `PaneTemplate` + TTS | eine Frage, Primärknopf + „Später" |
| Ergebnis | `LongMessageTemplate` | „2 Punkte notiert. Prüfen am Schreibtisch." |
| Suche | `ListTemplate` | max. 5 Treffer, keine Freitext-Eingabe |

### 6.2 Sicherheit

- Keine Texteingabe, keine langen Fließtexte, keine Listen > 5, keine Animationen.
- `CarUxRestrictions` beachten; bei Einschränkung nur TTS + ein Tap.
- Kamera/Scannen nur im Stand (Parked), nie während der Fahrt.
- Keine Benachrichtigung, die zum Lesen verlangt.

### 6.3 Go/No-Go-Spike S0 (vor jeder Car-Implementierung)

S0 muss belegen:

1. **Kategorie:** Welche Android-Auto-Kategorie akzeptiert Google für eine Requirements-/Capture-App?
2. **Mikrofon:** Darf eine Car-App-Library-App im projizierten Modus das Mikrofon nutzen, oder ist
   nur der Assistant-Weg zulässig?
3. **Template-Machbarkeit:** Capture- und Interview-Flow mit `PaneTemplate`/`MessageTemplate` + TTS.

Ergebnis: `GO` (Car-Kriterien E5–E7 werden verbindlich) oder `NO-GO` (Assistant-Fallback; E5–E7
entfallen, E1–E4 bleiben). Ohne S0-Ergebnis keine Car-Abnahme.

## 7. Datenschutz, Sicherheit und Threat Model

### 7.1 Datenminimierung

- **Nur Transkript (D2):** Es gibt keinen Roh-Audio-Puffer. Die on-device Erkennung liefert Text;
  ohne On-Device-Modell wird nicht erkannt (klare Meldung, Texteingabe) und nichts hochgeladen.
- Offline-Queue (Text) verschlüsselt (Android Keystore/Room-SQLCipher).
- Tenant-Isolation und Audit bleiben unverändert; die App ist ein weiterer Client.

### 7.2 Threat Model — die 4 Fragen

| Frage | Antwort |
|---|---|
| **Was baust du?** | Mobiler Client mit zwei Credentials (User-JWT, Agent-Capture-Key), lokaler Offline-Queue (nur Transkripte, kein Audio), frei konfigurierbarer Server-URL und Auto-Oberfläche. |
| **Was könnte schiefgehen?** | Diebstahl von JWT oder Capture-Key, bösartige Server-URL (Phishing/Exfiltration), Geräteverlust mit lokalen Transkripten, Quota-Missbrauch, MITM, versehentliche Auto-Bedienung. |
| **Was tust du dagegen?** | Beide Credentials im Keystore; TLS Pflicht; **Host-Bindung** (beim ersten Verbinden gespeicherter Host + Zertifikats-Fingerprint, Warnung und explizite Bestätigung bei Abweichung); kein Auto-Redirect; Remote-Revoke beider Credentials; Remote-Wipe der Queue; Verschlüsselung at rest; Capture-Key als **Agent-Prinzipal** (kann serverseitig nicht accept/reject), Workspace-Fence, kurze Laufzeit; Quota pro Key; `CarUxRestrictions`-Gate. |
| **Was sind die Konsequenzen?** | Leak vertraulicher Requirements, Verlust der Tenant-Isolation, DSGVO-Verstoß, Reputationsschaden. Deshalb fail-closed: ohne Host-Bestätigung keine Übertragung. |

### 7.3 Geräteverlust

- Remote-Logout widerruft JWT-Session und Capture-Key; beim nächsten Kontakt löscht die App Queue
  und lokale Transkripte.
- Ohne Kontakt bleibt die Queue verschlüsselt und ist ohne Keystore nicht lesbar.
- Logout löscht Token, Key und Queue lokal (AC-11).

## 8. Acceptance Criteria (nummeriert, testbar)

1. **AC-1** Anmeldung gegen eine frei konfigurierte Server-URL; falsche URL → verständliche
   Meldung, kein Crash. Ein Host-Wechsel verlangt explizite Bestätigung (§7.2).
2. **AC-2** Eine Sprachnotiz ruft `suggestion.capture` auf. Bei `created` ≥ 1 zeigt die App Typ und
   Titel; bei `skipped` (`filtered`/`redacted`/`duplicate`/`invalid`) erklärt sie den Grund und
   behält den Text für manuelles Erfassen — kein stiller Verlust.
3. **AC-3** Die Bestätigung eines Vorschlags erzeugt einen bestehenden Entwurf; die Web-App zeigt
   ihn unmittelbar.
4. **AC-4** Bei 10 Minuten Flugmodus bleiben alle Captures in der Queue (nur Text). Nach
   Verbindungsaufbau wird jedes Capture genau einmal übertragen (Idempotenz). Es existiert kein
   Roh-Audio-Puffer: die on-device Erkennung ist netzunabhängig; fehlt sie, erklärt die App das und
   bietet Texteingabe an (D2).
5. **AC-5** Ein Konflikt (409/400) wird sichtbar als `conflict` angezeigt und geht nicht verloren.
6. **AC-6a** Ein Interview lässt sich nach App-Neustart online über `GET /interviews/{id}/state/`
   fortsetzen.
   **AC-6b** Offline eingegebene Antworten werden als Chat-Turns gepuffert und nach Verbindung
   strikt sequenziell übertragen; die App erfindet offline keine neuen Fragen.
7. **AC-7** Die Suche liefert ≤ 5 Treffer und öffnet das Artefakt in der Detailansicht.
8. **AC-8** Auf dem Auto-Display sind alle Flows per TTS + **höchstens einem primären Tap**
   bedienbar; „Später" ist immer als sekundäre Aktion vorhanden. Keine Texteingabe, keine Liste > 5.
9. **AC-9** Bei aktiver `CarUxRestrictions` werden nur erlaubte Interaktionen angeboten.
10. **AC-10** Es existiert **kein** Audio-Pfad: die App speichert kein Roh-Audio und sendet keins
    (kein Multipart, kein Upload-Endpunkt). Der Server erhält ausschließlich Text. Der Nachweis ist
    konstruktiv (Code-Grep + Request-Dump), unabhängig vom Sync-Zeitpunkt (D2; ersetzt F17).
11. **AC-11** Logout löscht JWT, Capture-Key und lokale Queue und widerruft den Key serverseitig.
12. **AC-12** Der Assistant-Fallback nutzt denselben Capture-Contract; **solange der erste
    Vorschlag offen ist** (oder kürzlich verworfen wurde), erzeugt eine wiederholte Auslösung
    dank Server-Dedup keinen zweiten Vorschlag für identischen Text. Nach Acceptance ist
    derselbe Text erneut vorschlagbar (F18).

## 9. Offene Fragen und Risiken

| ID | Offener Punkt | Optionen | Stand |
|---|---|---|---|
| **E1** | Capture-Credential | (a) Capture-Key pro Nutzer als **Agent-Prinzipal** mit `capture_enabled`; (b) ADR-032-Erweiterung für Menschen; (c) nur Interview-Multi | **entschieden: (a)**; Acceptance ist serverseitig gesperrt (F16). (b) bleibt spätere UX-Option. Quota pro `(Workspace, Key)` (E1a). |
| **E2** | Speech-to-Text | (a) on-device (`SpeechRecognizer`/whisper.cpp); (b) Server-STT; (c) Hybrid | **entschieden: (a), eingeschränkt durch D2:** nur on-device `SpeechRecognizer`, **kein** Audio-Puffer, **kein** whisper.cpp in v1. Server-STT bleibt v1.1-Option. |
| **E3** | Play-Kategorie für Android Auto | Messaging / IoT / keine | **Spike S0**, danach Gate |
| **E4** | Mikrofon im projizierten Modus | erlaubt / nur Assistant / nur Parked | **Spike S0**, danach Gate |
| **E5** | Offline-Konflikte | last-write-wins / Konfliktliste / manuell | entschieden: Konfliktliste (AC-5) |
| **E6** | LLM-Latenz im Interview | Prefetch / statischer Fallback / Timeout | entschieden: kein Offline-Prefetch; online-Turn + Puffer (AC-6b) |
| **E7** | PKCE-/Device-Enrollment | neuer Endpoint / API-Key / Login wie Web | v1: API-Key (E1a); PKCE später |
| **E8** | Sprachdiagramm | v1.1 | zurückgestellt |
| **R1** | Google-Review lehnt Car-Oberfläche ab | — | Assistant-Fallback, Phone-App bleibt |
| **R2** | STT-Qualität bei Fahrgeräuschen | — | Fachwörterbuch, Server-Korrektur optional |
| **R3** | Zwei Codebasen (Web + Android) | — | bewusst: dünner Client, Contracts geteilt |

## 10. Trace-Anker, Ablage und REQ-Vorschläge

- `spec-id: SPEC-android-capture-app`
- Ablage: `docs/specs/` (agent-meta-Default `spec_plan_scaffold.py:20`); Index: `docs/specs/index.md`.
- Plan (nach Approval): `docs/plans/2026-11-30-android-capture-app.md`, referenziert diesen
  `spec-id` und wird im `docs/plans/index.md` geführt.
- Testumgebung (S0-Vorbereitung): `docs/plans/2026-12-02-android-test-environment.md` — T1
  JVM/`app-testing`, T2 Phone-Emulator, T3 DHU; enthält CI-Skizze und die offenen Entscheidungen
  D1–D3.
- Vorgeschlagene Anforderungen (nach Approval zu vergeben):
  - `REQ-L2-AND-001` — Nativer Android-Client mit frei konfigurierbarer Server-URL
  - `REQ-L2-AND-002` — Voice-Capture über `suggestion.capture` inkl. Typ-Vorschlag
  - `REQ-L2-AND-003` — Mobiles Interview mit Resume und Offline-Queue
  - `REQ-L2-AND-004` — Android-Auto-Darstellung (Car App Library) und Assistant-Fallback
  - `REQ-L2-AND-005` — Suche und Push im Bestand
  - `REQ-L2-AND-006` — Datenschutz: nur Transkript, verschlüsselte Queue

## 11. Nächster Schritt

1. **Approved** (2026-11-30) — Review-Iteration 3 abgeschlossen, R1–R4 eingearbeitet.
2. Plan (`writing-plans`) unter `docs/plans/2026-11-30-android-capture-app.md`, referenziert
   `spec-id: SPEC-android-capture-app`; Eintrag in `docs/plans/index.md`.
3. Spike S0 (E3/E4) vor der Car-Implementierung. Keine Implementierung vor Plan und S0.
