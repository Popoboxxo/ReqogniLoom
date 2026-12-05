---
type: REQ
scope: REQ-L2-AND-006
status: Teilweise
date: 2026-12-04
author_agent: se-requirements
spec: docs/specs/2026-11-30-android-capture-app-design.md
spec_id: SPEC-android-capture-app
sources:
  - docs/specs/2026-11-30-android-capture-app-design.md
  - docs/plans/2026-11-30-android-capture-app.md
  - docs/plans/evidence/2026-12-03-android-p1-p3-implementation.md
  - android/README.md
open_adrs: []
---

# REQ-L2-AND-006: Barrierefreiheit, Zweisprachigkeit und Cleartext-Trennung (Debug/Release)

**Implementation State:** Teilweise Implementiert
**Test Status:** Teilweise (Cleartext-Trennung: Manifest, Network-Security-Config und ServerUrlTest fuer beide Build-Modi, Lint 0 Fehler; fuer Barrierefreiheit und i18n existieren keine Tests)
**Traceability:** REQ-L1-016, REQ-L1-093 (mitwirkend)
**Priority:** mandatory
**Verifikationsmethode:** Manifest-/Config-Inspektion und ServerUrlTest fuer die Cleartext-Regel; fuer Barrierefreiheit und i18n ist weder ein Compose-/TalkBack-Test noch ein Locale-Test vorhanden. Diese Teile sind bewusst als Luecke ausgewiesen und nicht als abgedeckt.
**Remarks:** Cleartext-Trennung ist umgesetzt und geprueft; Barrierefreiheit und Zweisprachigkeit sind offen. Offener Befund: `app/src/main/res/values/strings.xml` enthaelt nur `app_name`, es gibt keinen `values-de`-Satz, und die Car-Texte (`CarText`) sind hart deutsch. Ebenso fehlen `contentDescription`-Angaben und damit TalkBack-Beschriftungen.

## Beschreibung

Der Client MUSS den Grad der Klartext-Kommunikation strikt am Build-Typ trennen. Der
Release-Build verbietet Klartext-HTTP ausser fuer die Loopback- und Emulator-Hosts
(`localhost`, `127.0.0.1`, `[::1]`, `10.0.2.2`); `android:usesCleartextTraffic` steht im
Hauptmanifest auf `false` und die Network-Security-Config laesst Klartext nur fuer diese
Hosts zu. Der Debug-Build erlaubt Klartext fuer jeden Host, damit eine LAN-Dev-Instanz
erreichbar ist, und markiert jede so gebildete URL in der Oberflaeche als unsicher. Beide
Schalter sind noetig, weil ab API 24 die Network-Security-Config Vorrang vor
`usesCleartextTraffic` hat.

Der Client MUSS barrierefrei bedienbar sein: ikonische Bedienelemente tragen eine
`contentDescription`, Touch-Ziele der Primaeraktionen messen mindestens 48 dp, und
TalkBack-Ansagen beschreiben Zustandswechsel (Aufnahme, Uebertragung, Konflikt). Die
Oberflaeche MUSS zweisprachig sein (Deutsch und Englisch) und der Nutzerpraeferenz folgen;
kein englisches Literal in der deutschen Oberflaeche und umgekehrt.

## Akzeptanzkriterien

- [ ] Der Release-Build setzt `android:usesCleartextTraffic="false"` und erlaubt Klartext in der Network-Security-Config nur fuer `10.0.2.2`, `localhost` und `127.0.0.1` (pruefbar durch Manifest-/Config-Inspektion).
- [ ] `ServerUrl.parse` akzeptiert im Release-Modus `http://` nur fuer die Loopback-/Emulator-Hosts und im Debug-Modus fuer jeden Host (Test: ServerUrlTest, beide Modi).
- [ ] Jede im Debug-Build akzeptierte `http://`-URL wird in der Oberflaeche als unsicher markiert.
- [ ] Jedes ikonische Bedienelement traegt eine `contentDescription`, und die Touch-Ziele der Primaeraktionen messen mindestens 48 dp (offen: kein Compose- oder TalkBack-Test vorhanden).
- [ ] Zustandswechsel (Aufnahme laeuft, Uebertragung, Konflikt) werden fuer TalkBack angesagt (offen: keine `liveRegion`-Umsetzung nachgewiesen).
- [ ] Alle sichtbaren Texte liegen in DE und EN vor und folgen der Nutzerpraeferenz (offen: nur `app_name` in `values/strings.xml`, kein `values-de`, Car-Texte hart deutsch).
