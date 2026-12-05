# Spec-Index

Dieser Index listet die Design-/Spezifikationsdokumente in `docs/specs/` (agent-meta-Default
`spec_plan_scaffold.py`: `docs/specs`). Er ist bewusst schlank; die historischen
`docs/superpowers/specs/` bleiben als Archiv bestehen.

## Oberste Ebene — offene Arbeiten

## [2026-11-30-android-capture-app-design.md](2026-11-30-android-capture-app-design.md)
**APPROVED (2026-11-30), umgesetzt (2026-12-04).** Implementierung: `android/` (Kotlin/Compose, `core:network|auth|queue|speech`, `feature:capture|interview|search|car`, `app`). SE-Traceability: Zelle [`docs/se/L1/Gesamtsystem/L2/AndroidClientSystem/`](../se/L1/Gesamtsystem/L2/AndroidClientSystem/L2_AndroidClientSystem_Requirements.md) mit `REQ-L2-AND-001…006` (001 Session/Auth, 002 Capture+Queue, 003 Interview, 004 Suche, 005 Car-Surface/AAOS, 006 a11y/i18n/Cleartext-Trennung). Offen und in den Anforderungen als Luecke ausgewiesen: Projektion/DHU (S0 BLOCKED), Mikrofon im projizierten Modus, On-Device-STT auf echtem Geraet, Compose-/TalkBack-Tests, Gerätematrix. Nativer Android-Client (Kotlin) im
bestehenden Funktionsumfang: voice-first Capture über `suggestion.capture` (ADR-032),
mehrtypiges Interview (`session_kind="multi"`), Suche/Push, Offline-Queue und Android-Auto-
Darstellung (Car App Library, interner Play-Test-Track, Assistant-Fallback). Entscheidungen:
Fahrer zuerst + Beifahrer-Touch, frei konfigurierbare Server-URL mit Host-Bindung,
Zwei-Credential-Modell (User-JWT + Capture-Key als Agent-Prinzipal mit `capture_enabled`,
Workspace-Fence und kurzer Laufzeit),
nur Transkript, kein Roh-Audio (On-Device-STT, kein Puffer/Upload; D2 vom 2026-12-03), Capture wird bestehender Entwurf mit
KI-Typvorschlag, kein Merge. Belege: `suggestion.capture` ist API-Key-only (409
`PRODUCER_CONTEXT_REQUIRED` bei JWT), `answer` ist im Multi-Modus verboten, Interview-Start
und Suche funktionieren mit JWT. Offen: Spike S0 (Play-Kategorie + Mikrofon im projizierten
Modus), PKCE. Trace: `SPEC-android-capture-app`.
