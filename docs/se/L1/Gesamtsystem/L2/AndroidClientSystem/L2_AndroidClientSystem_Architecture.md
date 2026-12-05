---
type: ARCH
scope: l2-androidclientsystem-architecture
status: draft
date: 2026-12-04
author_agent: se-architect
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
---
# L2 AndroidClientSystem Architecture

> **Level:** L2 (Subsystem white-box)
> **System:** AndroidClientSystem
> **Parent:** L1_Gesamtsystem_Architecture.md
> **Datum:** 2026-12-04
> **Status:** entworfen (Implementierung vorhanden, Verweis in §6)

---

## 1. Verantwortlichkeit

Nativer Android-Client (Kotlin, Jetpack Compose) als **zweiter Client auf dem bestehenden
Funktionsumfang**. Er stellt eine frei konfigurierbare Server-Anbindung mit
Session-Cookies, Voice-Capture ueber `suggestion.capture`, ein mehrtypiges Interview mit
Offline-Turn-Puffer, eine auf fuenf Treffer begrenzte Suche und eine AAOS-Car-Oberflaeche
bereit. Es gibt keine neue Fachlogik, keinen neuen Endpunkt und keinen neuen Artefakttyp:
der Client konsumiert die bestehenden REST-Contracts unter `/api/v1/`.

Zwei Credentials bleiben strikt getrennt: die menschliche Session (httpOnly-Cookies) fuer
Suche, Interview und Key-Verwaltung (Acceptance bleibt in der Web-Inbox); der nutzergebundene Capture-Key
(`reqlo_…`, Agent-Prinzipal) ausschliesslich fuer `POST /suggestions/capture/`. Ein
Roh-Audio-Pfad existiert nicht.

---

## 2. Black-Box (Eingebettete Sicht)

### Externe Schnittstellen

| ID | Richtung | Gegenstelle | Typ | Vertrag |
|----|----------|-------------|-----|---------|
| IF-AND-EXT-IN-001 | eingehend | Telefon-/Tablet-Nutzer | Touch, Tastatur, Sprache | Compose-UI, systemeigene Spracherkennung |
| IF-AND-EXT-IN-002 | eingehend | Fahrzeug-Nutzer (AAOS) | Car-App-Templates, TTS | Templates der Car App Library, Plattform-TTS |
| IF-AND-EXT-OUT-001 | ausgehend | RestApiAdapterSystem | HTTPS/JSON + Cookies | Session-Cookies, `X-CSRFToken`; `/auth/login/`, `/auth/refresh/`, `/auth/me/`, `/search/`, `/interviews/…`, `/api-keys/` |
| IF-AND-EXT-OUT-002 | ausgehend | RestApiAdapterSystem | HTTPS/JSON + `X-API-Key` | `POST /suggestions/capture/`, eigener HTTP-Client ohne Cookie-Jar |
| IF-AND-EXT-OUT-003 | ausgehend | Android-Plattform | On-Device-STT | `SpeechRecognizer` liefert Text; kein Audio verlaesst das Geraet |

---

## 3. White-Box (Komponenten-Zerlegung)

### Komponenten

| Komp-ID | Name | Verantwortlichkeit | Domain |
|---------|------|--------------------|--------|
| COMP-AND-001 | NetworkClient | HTTP-Fassade, DTOs, Fehlermapping, Cookie-Jar, URL-Regeln, Host-Gate, CSRF- und API-Key-Interceptor | software |
| COMP-AND-002 | AuthSession | Login/Refresh/Bootstrap, Keystore-verschluesselte Stores, Host-Bindung (TOFU), Capture-Key-Enrollment/Revoke | software |
| COMP-AND-003 | OfflineQueue | Room-/SQLCipher-Queue, Zustandsmaschine, Idempotenz, Backoff, WorkManager-Drain | software |
| COMP-AND-004 | SpeechTranscriber | `SpeechRecognizer`-Wrapper, Zustandsmaschine, Transkript-Pipeline (kein Audio-Puffer) | software |
| COMP-AND-005 | CaptureFeature | Capture-Repository/ViewModel/Screen, Konfliktliste, Capture-Key-Bindung | software |
| COMP-AND-006 | InterviewFeature | Multi-Interview, Resume, Offline-Turn-Puffer, Konflikt-Halt | software |
| COMP-AND-007 | SearchFeature | Suche mit hartem Fuenf-Treffer-Limit, Detailansicht | software |
| COMP-AND-008 | CarSurface | Car-App-Templates, TTS, `CarUxRestrictions`-Gate, Assistant-Fallback | software |
| COMP-AND-009 | AppHost | Compose-Host, Navigation, manuelle DI, Server-Setup/Login/Settings, Manifeste und Theme | software |

### Interne Schnittstellen

| ID | Richtung | Quelle -> Ziel | Typ | Vertrag |
|----|----------|----------------|-----|---------|
| IF-AND-INT-001 | intern | COMP-AND-005..008 -> COMP-AND-001 | Kotlin | `ReqogniLoomApi`-Methoden liefern `ApiResult<T>` / `ApiFailure` |
| IF-AND-INT-002 | intern | COMP-AND-005..008 -> COMP-AND-002 | Kotlin | `AuthenticatedCaller.call { }` (Refresh-hoechstens-einmal), `CaptureKeyEnroller` |
| IF-AND-INT-003 | intern | COMP-AND-005..007 -> COMP-AND-003 | Kotlin | `QueueEngine.enqueueCapture/enqueueInterviewTurn`, `QueueSync` |
| IF-AND-INT-004 | intern | COMP-AND-005 -> COMP-AND-004 | Kotlin | `TranscriptPipeline`/`SpeechStateMachine` (Text, kein Audio) |
| IF-AND-INT-005 | intern | COMP-AND-009 -> COMP-AND-005..008 | Compose/Navigation | Screens und manuell injizierte Abhaengigkeiten |

### Komponentendiagramm (Mermaid)

```mermaid
flowchart TD
    subgraph AndroidClientSystem
        C009["COMP-AND-009: AppHost<br/>Compose, Navigation, DI, Manifeste"]
        C005["COMP-AND-005: CaptureFeature"]
        C006["COMP-AND-006: InterviewFeature"]
        C007["COMP-AND-007: SearchFeature"]
        C008["COMP-AND-008: CarSurface"]
        C001["COMP-AND-001: NetworkClient"]
        C002["COMP-AND-002: AuthSession"]
        C003["COMP-AND-003: OfflineQueue"]
        C004["COMP-AND-004: SpeechTranscriber"]
    end

    ext_phone["Telefon-/Tablet-Nutzer"] -->|IF-AND-EXT-IN-001| C009
    ext_car["Fahrzeug-Nutzer (AAOS)"] -->|IF-AND-EXT-IN-002| C008
    C009 -->|IF-AND-INT-005| C005
    C009 -->|IF-AND-INT-005| C006
    C009 -->|IF-AND-INT-005| C007
    C009 -->|IF-AND-INT-005| C008

    C005 -->|IF-AND-INT-004| C004
    C005 -->|IF-AND-INT-003| C003
    C006 -->|IF-AND-INT-003| C003

    C005 -->|IF-AND-INT-001| C001
    C006 -->|IF-AND-INT-001| C001
    C007 -->|IF-AND-INT-001| C001
    C009 -->|IF-AND-INT-001| C001
    C005 -->|IF-AND-INT-002| C002
    C009 -->|IF-AND-INT-002| C002
    C008 -->|IF-AND-INT-005| C005

    C001 -->|IF-AND-EXT-OUT-001| ext_rest["RestApiAdapterSystem (Session)"]
    C001 -->|IF-AND-EXT-OUT-002| ext_rest
    C004 -->|IF-AND-EXT-OUT-003| ext_platform["Android-Plattform (STT)"]
```

---

## 4. Zugeordnete REQ-L2

| REQ-L2 | Komponente |
|--------|-----------|
| REQ-L2-AND-001 | COMP-AND-001, COMP-AND-002, COMP-AND-009 |
| REQ-L2-AND-002 | COMP-AND-002, COMP-AND-003, COMP-AND-004, COMP-AND-005 |
| REQ-L2-AND-003 | COMP-AND-003, COMP-AND-006 |
| REQ-L2-AND-004 | COMP-AND-001, COMP-AND-007 |
| REQ-L2-AND-005 | COMP-AND-005, COMP-AND-008, COMP-AND-009 |
| REQ-L2-AND-006 | COMP-AND-001, COMP-AND-008, COMP-AND-009 |

---

## 5. Architektur-Entscheidungen (lokal)

**ADR-AND-01 — Zwei Credentials, zwei HTTP-Clients (kein gemeinsamer Cookie-Jar)**
*Entscheidung:* Die menschliche Session laeuft ueber den Cookie-Client; der Capture-Key
laeuft ueber einen separaten Client ohne Cookie-Jar und ausschliesslich gegen
`/suggestions/capture/`.
*Rationale:* Ein Agent-Prinzipal darf serverseitig nicht accept/reject; die Trennung auf
Client-Ebene macht ein versehentliches Mischen der Credentials unmoeglich und ist per
Contract-Test pruefbar (kein `Cookie`-Header auf dem Capture-Pfad).
*Verworfene Alternative:* Ein Client mit beiden Headern — abgelehnt, weil dann Session und
Agent-Credential in demselben Request-Kontext liegen und Acceptance-Sperren nur noch
serverseitig greifen.

**ADR-AND-02 — Kein Roh-Audio, nur On-Device-STT**
*Entscheidung:* Der Client erhaelt ausschliesslich Text aus dem On-Device-`SpeechRecognizer`;
es gibt keinen Audio-Puffer, keinen Upload und keinen Server-STT. Fehlt das Modell oder das
Mikrofon, erklaert die App die Lage und bietet Texteingabe an.
*Rationale:* Datenschutz (kein Audio verlaesst das Geraet), DSGVO-Vereinfachung und ein
konstruktiver Nachweis statt einer Messung. Die Spec-Entscheidung D2 (2026-12-03) hat die
fruehere AC-10-Fassung ersetzt.
*Verworfene Alternative:* whisper.cpp oder Server-STT — abgelehnt fuer v1 (Latenz, Kosten,
Audio-Transport).

**ADR-AND-03 — Host-Bindung als TOFU mit expliziter Bestaetigung**
*Entscheidung:* Der erste Kontakt speichert Host und SHA-256 des vorgelegten Zertifikats;
eine spaetere Abweichung blockiert jeden Request (`HostNotConfirmedException`) bis zur
Bestaetigung. Kein stilles Re-Pinning.
*Rationale:* Die Spec fordert Warnung plus Bestaetigung, kein Key-Pinning. Fail-closed ist
wichtiger als Bequemlichkeit.
*Verworfene Alternative:* Hartes Certificate-Pinning via eigenem `TrustManager` — abgelehnt
fuer v1, weil Rotation dann ohne App-Update bricht; die Grenze (der ausloesende Request war
bereits gesendet) ist dokumentiert.

**ADR-AND-04 — Module `core:*` / `feature:*` / `app`, terminal ohne L3**
*Entscheidung:* Vier `core`-Module (network, auth, queue, speech), vier `feature`-Module
(capture, interview, search, car) und ein `app`-Host. `core:*` hat keine
Compose-Abhaengigkeit; `feature:*` greift nicht direkt auf den Android-Kontext zu, sondern
nur ueber die injizierten Schnittstellen.
*Rationale:* Der Schnitt folgt den Slices und haelt S0/P1 von Car-Abhaengigkeiten frei; die
Zustandsmaschinen (Queue, Host-Bindung, URL-Regeln, Fehlermapping, STT) sind dadurch reines
Kotlin und auf der JVM testbar.
*Verworfene Alternative:* Eine monolithische `app`-Quelle — abgelehnt, weil dann weder die
Car-Abhaengigkeit isolierbar noch die Queue ohne Emulator testbar waere.
*Konsequenz:* Keine L3-Zerlegung; die Module sind Implementierungsdetail der L2-Komponenten,
keine eigenen Systeme.

**ADR-AND-05 — Queue als reine Zustandsmaschine, Room/WorkManager als Adapter**
*Entscheidung:* `QueueEngine` entscheidet ueber Enqueue, Senden, Retry, Konflikt und Wipe;
`RoomQueueStore` (SQLCipher) und `QueueSync` (WorkManager) sind Adapter.
*Rationale:* AC-4/AC-5/AC-6b (Idempotenz, Konfliktliste, Turn-Reihenfolge) werden so ohne
Emulator pruefbar; genau das deckt `QueueEngineTest` ab.
*Verworfene Alternative:* Logik direkt in WorkManager-/Room-Callbacks — abgelehnt wegen
fehlender JVM-Testbarkeit.

---

## 6. Implementierungs-Verweise

| Komponente | Implementierung |
|------------|-----------------|
| COMP-AND-001 | `android/core/network/src/main/java/dev/reqogniloom/android/core/network/` (`ApiClient`, `ReqogniLoomApi`, `ErrorMapping`, `HttpClients`, `PersistentCookieJar`, `ServerUrl`) |
| COMP-AND-002 | `android/core/auth/src/main/java/dev/reqogniloom/android/core/auth/` (`AuthRepository`, `HostBinding`, `SecretCipher`, `SessionStores`, `CaptureKeyEnroller`) |
| COMP-AND-003 | `android/core/queue/src/main/java/dev/reqogniloom/android/core/queue/` (`QueueEngine`, `QueueStore`, `RoomQueueStore`, `BackoffPolicy`, `QueueSync`) |
| COMP-AND-004 | `android/core/speech/src/main/java/dev/reqogniloom/android/core/speech/` (`OnDeviceSpeechTranscriber`, `SpeechStateMachine`, `TranscriptPipeline`) |
| COMP-AND-005 | `android/feature/capture/src/main/java/dev/reqogniloom/android/feature/capture/` (`CaptureRepository`, `CaptureNotices`, `CaptureScreen`) |
| COMP-AND-006 | `android/feature/interview/src/main/java/dev/reqogniloom/android/feature/interview/` (`InterviewRepository`, `InterviewScreen`) |
| COMP-AND-007 | `android/feature/search/src/main/java/dev/reqogniloom/android/feature/search/` (`SearchRepository`, `SearchScreen`) |
| COMP-AND-008 | `android/feature/car/src/main/java/dev/reqogniloom/android/feature/car/` (`ReqogniLoomCarAppService`, `CarUxPolicy`, `CarText`, `CarTts`) |
| COMP-AND-009 | `android/app/src/main/java/dev/reqogniloom/android/app/` (`AppContainer`, `AppNavHost`, `ServerSetupScreen`, `LoginScreen`); Manifeste `android/app/src/main/AndroidManifest.xml` und `android/app/src/debug/AndroidManifest.xml` |

**Nachweise und offene Punkte:** `android/README.md` (Status, Credential-Modell,
Cleartext-Tabelle), `docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md`,
`docs/plans/evidence/2026-12-03-android-p4-aaos.md`,
`docs/plans/evidence/2026-12-04-android-p5-e2e-devstack.md`,
`docs/plans/evidence/2026-11-30-s0-android-auto.md`, `docs/android-testumgebung.md`.
Unverifiziert bleiben: Projektion/DHU (S0 BLOCKED), Mikrofon im projizierten Modus,
On-Device-STT auf einem echten Geraet, Compose-/TalkBack-Tests, Gerätematrix.

---

*Erstellt durch se-architect-Agent | ReqogniLoom SE-Kaskade | 2026-12-04 (D-11)*
