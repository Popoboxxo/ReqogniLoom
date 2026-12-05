---
type: REQ
scope: REQ-L2-AND-005
status: Teilweise
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
sources:
  - docs/specs/2026-11-30-android-capture-app-design.md
  - docs/plans/2026-11-30-android-capture-app.md
  - docs/plans/evidence/2026-12-03-android-p4-aaos.md
open_adrs: []
---

# REQ-L2-AND-005: Android-Auto- und AAOS-Oberflaeche mit TTS, einem Primaer-Tap und Assistant-Fallback

**Implementation State:** Teilweise Implementiert
**Test Status:** Teilweise (JVM: CarUxPolicyTest, CarTemplateTest, CarTextTest, CarAssistantFallbackTest; AAOS-Emulator: MessageTemplate gerendert; Projektion/DHU und Mikrofon im projizierten Modus unverifiziert, Spike S0 bleibt BLOCKED)
**Traceability:** REQ-L1-017, REQ-L1-016 (mitwirkend)
**Priority:** desired
**Verifikationsmethode:** JVM-Tests der Ux-Policy und der Template-/Textaufbereitung, Render-Nachweis auf einem AAOS-AVD; kein Nachweis auf einem Head-Unit, keine Projektionspruefung, kein instrumentierter Car-Test.
**Remarks:** Die AAOS-Flaeche ist umgesetzt; Projektion und DHU sind offen (Spike S0 BLOCKED). Es gibt kein L1-Requirement fuer alternative Client-Oberflaechen; REQ-L1-017 (GUI fuer manuelle Workflows) ist der naechstliegende Parent. Die Car-Texte sind derzeit hart deutsch (siehe REQ-L2-AND-006).

## Beschreibung

Der Client MUSS eine Car-Oberflaeche ueber die Car App Library bereitstellen, auf der alle
Flows per TTS und hoechstens einem primaeren Tap bedienbar sind; "Spaeter" ist immer als
sekundaere Aktion vorhanden. Die Flaeche rendert `ListTemplate` fuer Startoptionen,
`MessageTemplate`/`LongMessageTemplate` fuer Capture und Ergebnis sowie `PaneTemplate` fuer
die Interview-Frage. Es gibt keine Texteingabe und keine Liste mit mehr als fuenf Zeilen.

Bei aktiver `CarUxRestrictions` werden nur erlaubte Interaktionen angeboten: TTS, ein
primaerer Tap und "Spaeter"; die Zeilenauswahl entfaellt. Der Assistant-Fallback nutzt
denselben Capture-Contract (`client=android_auto`, `source=assistant`), sodass eine
wiederholte Ausloesung bei offenem Vorschlag dank Server-Dedup keinen zweiten Vorschlag
erzeugt.

Die Auslieferung ist auf den internen Play-Test-Track und MDM beschraenkt; ein
oeffentliches Listing ist nicht Teil der Anforderung.

## Akzeptanzkriterien

- [ ] Alle Car-Flows sind per TTS plus hoechstens einem primaeren Tap bedienbar; "Spaeter" ist immer als sekundaere Aktion vorhanden (Test: CarTemplateTest, CarTextTest).
- [ ] Bei `requiresDistractionOptimization=true` sind nur TTS, ein primaerer Tap und "Spaeter" erlaubt; die Zeilenauswahl entfaellt (Test: CarUxPolicyTest).
- [ ] Die Car-Flaeche bietet keine Texteingabe und keine Liste mit mehr als fuenf Zeilen.
- [ ] Der Assistant-Fallback sendet denselben Capture-Contract (`client=android_auto`, `source=assistant`) (Test: CarAssistantFallbackTest).
- [ ] Die Flaeche rendert auf einem AAOS-AVD (`ListTemplate`, `MessageTemplate`/`LongMessageTemplate`, `PaneTemplate`); Projektion und Head-Unit-Betrieb sind ausdruecklich nicht zugesichert, solange S0 nicht GO ist.
