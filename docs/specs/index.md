# Spec-Index

Dieser Index listet die Design-/Spezifikationsdokumente in `docs/specs/` (agent-meta-Default
`spec_plan_scaffold.py`: `docs/specs`). Er ist bewusst schlank; die historischen
`docs/superpowers/specs/` bleiben als Archiv bestehen.

## Oberste Ebene — offene Arbeiten

## [2026-11-30-android-capture-app-design.md](2026-11-30-android-capture-app-design.md)
**APPROVED (2026-11-30), Plan folgt; nichts implementiert.** Nativer Android-Client (Kotlin) im
bestehenden Funktionsumfang: voice-first Capture über `suggestion.capture` (ADR-032),
mehrtypiges Interview (`session_kind="multi"`), Suche/Push, Offline-Queue und Android-Auto-
Darstellung (Car App Library, interner Play-Test-Track, Assistant-Fallback). Entscheidungen:
Fahrer zuerst + Beifahrer-Touch, frei konfigurierbare Server-URL mit Host-Bindung,
Zwei-Credential-Modell (User-JWT + Capture-Key als Agent-Prinzipal mit `capture_enabled`,
Workspace-Fence und kurzer Laufzeit),
nur Transkript (Audio nur lokal bis STT-Erfolg), Capture wird bestehender Entwurf mit
KI-Typvorschlag, kein Merge. Belege: `suggestion.capture` ist API-Key-only (409
`PRODUCER_CONTEXT_REQUIRED` bei JWT), `answer` ist im Multi-Modus verboten, Interview-Start
und Suche funktionieren mit JWT. Offen: Spike S0 (Play-Kategorie + Mikrofon im projizierten
Modus), PKCE. Trace: `SPEC-android-capture-app`.
