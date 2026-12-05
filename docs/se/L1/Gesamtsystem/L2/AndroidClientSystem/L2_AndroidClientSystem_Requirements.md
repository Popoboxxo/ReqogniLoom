---
type: REQ
scope: l2-androidclientsystem-requirements
status: draft
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
open_adrs: []
---
# L2 AndroidClientSystem Requirements

> **Level:** L2 (Subsystem-Anforderungen)
> **System:** AndroidClientSystem
> **Parent:** L1_Gesamtsystem_Requirements.md
> **Datum:** 2026-12-04
> **Status:** formalisiert (6 Anforderungen, Implementierung vorhanden)
> **Designation:** Terminal (keine L3-Zerlegung, keine `Components/`-Unterverzeichnisse)

Dieses Dokument ist der Zell-Index. Die sechs Anforderungen liegen taxonomiekonform als
Einzeldateien mit je einer H1, eigenem YAML-Frontmatter und den Abschnitten
`## Beschreibung` / `## Akzeptanzkriterien` in diesem Verzeichnis; die normativen Texte und
Akzeptanzkriterien stehen dort, nicht hier. Grundlage ist die freigegebene Spec
`docs/specs/2026-11-30-android-capture-app-design.md` (`spec-id: SPEC-android-capture-app`)
und der Umsetzungsplan `docs/plans/2026-11-30-android-capture-app.md`.

---

## Traceability

- Abgeleitet von: REQ-L1-033 (Session/Auth, primaer fuer 001), REQ-L1-013 (LLM-Capabilities, primaer fuer 002/003), REQ-L1-020 (Volltextsuche, primaer fuer 004), REQ-L1-017 (GUI fuer manuelle Workflows, primaer fuer 005), REQ-L1-016 (zweisprachige UI, primaer fuer 006)
- Mitwirkend: REQ-L1-010 (RBAC), REQ-L1-011 (Audit), REQ-L1-002 (Requirements-CRUD), REQ-L1-006 (maschinenlesbare API), REQ-L1-093 (A11y-Baseline)
- Ziel: terminal (keine L3-Zerlegung)

**Bekannte L1-Luecke:** Es gibt kein L1-Requirement fuer alternative Client-Oberflaechen
(weder fuer einen nativen Mobile-Client noch fuer Car-Surfaces) und keines fuer
Suggestion-Capture (ADR-032). Die naechstliegenden Parents sind REQ-L1-017 bzw.
REQ-L1-013; eine spaetere L1-Ergaenzung ist Aufgabe von `se-requirements`, nicht dieser Zelle.

---

## Externe Schnittstellen (Systemgrenze)

| ID | Richtung | Typ | Beschreibung |
|----|----------|-----|--------------|
| IF-AND-EXT-IN-001 | input | UI | Nutzerinteraktion auf Telefon/Tablet (Touch, Tastatur, Sprache) |
| IF-AND-EXT-IN-002 | input | UI | Nutzerinteraktion im Fahrzeug (AAOS-Display, TTS-Ausgabe, ein Primaer-Tap) |
| IF-AND-EXT-OUT-001 | output | HTTPS/JSON | REST-Aufrufe gegen `/api/v1/` mit Session-Cookies (Login, Refresh, `me`, Suche, Interview, Key-Verwaltung) |
| IF-AND-EXT-OUT-002 | output | HTTPS/JSON | `POST /api/v1/suggestions/capture/` mit `X-API-Key` (Capture-Key, kein Cookie) |
| IF-AND-EXT-OUT-003 | output | Plattform | On-Device-`SpeechRecognizer` (Text, kein Audio-Upload) |

## Anforderungsuebersicht

| REQ-L2 | Titel | Datei | Impl. State | Test Status |
|--------|-------|-------|-------------|-------------|
| REQ-L2-AND-001 | Native Client-Session mit Server-URL-Bindung, httpOnly-Cookie und CSRF | [REQ-L2-AND-001_native_client_session.md](REQ-L2-AND-001_native_client_session.md) | Implemented | Covered |
| REQ-L2-AND-002 | Voice-Capture ueber `suggestion.capture` mit Capture-Key und verschluesselter Offline-Queue | [REQ-L2-AND-002_voice_capture.md](REQ-L2-AND-002_voice_capture.md) | Implemented | Teilweise |
| REQ-L2-AND-003 | Mobiles Interview mit Resume, Offline-Turn-Puffer und Konflikt-Halt | [REQ-L2-AND-003_mobiles_interview.md](REQ-L2-AND-003_mobiles_interview.md) | Implemented | Teilweise |
| REQ-L2-AND-004 | Suche im Bestand mit hartem Fuenf-Treffer-Limit und Detailansicht | [REQ-L2-AND-004_suche_trefferlimit.md](REQ-L2-AND-004_suche_trefferlimit.md) | Implemented | Teilweise |
| REQ-L2-AND-005 | Android-Auto- und AAOS-Oberflaeche mit TTS, einem Primaer-Tap und Assistant-Fallback | [REQ-L2-AND-005_android_auto_flaeche.md](REQ-L2-AND-005_android_auto_flaeche.md) | Teilweise Implementiert | Teilweise |
| REQ-L2-AND-006 | Barrierefreiheit, Zweisprachigkeit und Cleartext-Trennung (Debug/Release) | [REQ-L2-AND-006_a11y_i18n_cleartext.md](REQ-L2-AND-006_a11y_i18n_cleartext.md) | Teilweise Implementiert | Teilweise |

## Traceability-Matrix: REQ-L2-AND → REQ-L1

| REQ-L2-AND | Primaere REQ-L1 | Mitwirkende REQ-L1 |
|------------|-----------------|---------------------|
| REQ-L2-AND-001 | REQ-L1-033 | REQ-L1-010, REQ-L1-006 |
| REQ-L2-AND-002 | REQ-L1-013 | REQ-L1-002, REQ-L1-011 |
| REQ-L2-AND-003 | REQ-L1-013 | REQ-L1-002 |
| REQ-L2-AND-004 | REQ-L1-020 | REQ-L1-006 |
| REQ-L2-AND-005 | REQ-L1-017 | REQ-L1-016 |
| REQ-L2-AND-006 | REQ-L1-016 | REQ-L1-093 |

## Zusammenfassung

| Metrik | Wert |
|--------|------|
| Anzahl REQ-L2-AND | 6 |
| Mandatory | 5 |
| Desired | 1 (REQ-L2-AND-005) |
| `Implementation State: Implemented` | 4 (001–004) |
| `Implementation State: Teilweise Implementiert` | 2 (005, 006) |
| `Test Status: Covered` | 1 (001) |
| `Test Status: Teilweise` | 5 (002–006, jeweils mit benannter Luecke) |
| Ohne jeden automatisierten Test | 0 — aber 003/004/005 ohne Contract-/Geraetetest und 006 ohne a11y-/i18n-Test |
| Abgedeckte REQ-L1 (primaer) | REQ-L1-013, REQ-L1-016, REQ-L1-017, REQ-L1-020, REQ-L1-033 |

**Test-Ehrlichkeit:** Kein Akzeptanzkriterium ist als abgedeckt markiert, fuer das keine
Testdatei oder kein dokumentierter Nachweis existiert. On-Device-STT, Projektion/DHU,
Compose-UI, Barrierefreiheit und i18n sind offene, benannte Luecken (siehe
`docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md`,
`2026-12-03-android-p4-aaos.md`, `2026-12-04-android-p5-e2e-devstack.md`).

**ID-Vergabe:** Die Spec (§10) und der Plan (§10) fuehren `REQ-L2-AND-001…006` als
Vorschlaege. Die finale Zuordnung lautet: 001 Session/Auth, 002 Capture, 003 Interview,
004 Suche, 005 Car-Surface, 006 a11y/i18n/Cleartext-Trennung. Datenschutz und
"kein Roh-Audio" sind Teil von 002, nicht von 006.

---

*Erstellt durch se-requirements-Agent | ReqogniLoom SE-Kaskade L1→L2 | 2026-12-04 (D-11)*
