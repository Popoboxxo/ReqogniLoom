---
type: REQ
scope: REQ-L2-RF-216
status: Proposed
date: 2026-12-22
author_agent: se-requirements
spec: docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md
spec_id: SPEC-reaction-rules
sources:
  - docs/superpowers/specs/2026-12-22-reaktionsregeln-design.md
  - docs/superpowers/plans/2026-12-22-reaktionsregeln.md
open_adrs: [ADR-035]
---

# REQ-L2-RF-216: Reaktionsregeln — Verwaltung, Probelauf, Jobs und Integration in Artefakt-Editoren

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-017, REQ-L1-016 (mitwirkend), REQ-L1-093 (mitwirkend)
**Verifikationsmethode:** Vitest-Komponenten- und Interaktionstests sowie Playwright-E2E-Test für Regelanlage, Probelauf und berechnetes Feld.
**Remarks:** Spec-Quelle: SPEC-reaction-rules §8, §6.7, AC-20; UI folgt Tokens aus `styles/tokens.css`, `data-testid` an interaktiven Elementen und i18n DE/EN.

## Beschreibung

Das ReactFrontend MUSS in den Workspace-Einstellungen und in den Systemeinstellungen je einen Tab „Regeln" bereitstellen. Der System-Tab für mandantenweite Regeln ist ausschließlich für Mandanten-Admins sichtbar; der Workspace-Tab für Admins und Editoren des Workspace. Die Ansicht enthält: Regelliste, Editor mit IntelliSense für Felder, Funktionen und Linktypen (einschließlich erweiterter Attribute), sichtbare Zyklusfehler mit Weg, `workspace_issues`-Hinweise, editierbare Matrizen, Probelauf gegen ein gewähltes Item (zeigt Änderungen und Warnungen, speichert nichts), Regelprotokoll, Job-Liste mit Status, Zählern, `loop_detected`-Markierung sowie Aktionen zum Wiederholen und Abbrechen und die Aktion „Regeln jetzt nachrechnen" mit Fortschritt und Wiederaufnahme. Nach jeder Regel- oder Matrixänderung MUSS die Oberfläche „Regeln jetzt nachrechnen" anbieten. Der Regel-Editor weist darauf hin, dass berechnete Werte für jeden Leser des Ziel-Items sichtbar sind.

Die Artefakt-Editoren MÜSSEN Warnungen aus `warnings[]` der Schreibantworten anzeigen. Berechnete Attribute werden als schreibgeschützt dargestellt; überschreibbare berechnete Attribute kennzeichnen einen manuellen Wert und bieten „Zurück auf berechnet" an. Import-Ergebnisse (CSV, ReqIF, Attribut-Migration) zeigen den Hinweis „Regeln nicht ausgeführt" mit einer Aktion zum Nachrechnen.

Alle Texte liegen in Deutsch und Englisch vor; interaktive Elemente tragen `data-testid`, die Bedienung ist per Tastatur möglich, und bei 390 px Breite entsteht kein horizontales Seiten-Scrollen.

## Akzeptanzkriterien

- [ ] Der Tab „Regeln" existiert in den Workspace-Einstellungen und — nur für Mandanten-Admins sichtbar — in den Systemeinstellungen.
- [ ] Der Regel-Editor liefert IntelliSense-Vorschläge für Felder, Funktionen und Linktypen einschließlich erweiterter Attribute; Zyklusfehler werden mit Weg angezeigt; `workspace_issues` erscheinen sichtbar; Matrizen sind editierbar.
- [ ] Der Probelauf gegen ein gewähltes Item zeigt Änderungen und Warnungen und speichert nichts.
- [ ] Die Job-Liste zeigt Status, Zähler und `loop_detected`-Markierung und bietet Wiederholen und Abbrechen; das Regelprotokoll ist einsehbar; „Regeln jetzt nachrechnen" zeigt Fortschritt und Wiederaufnahme-Knopf.
- [ ] Nach einer Regel- oder Matrixänderung wird „Regeln jetzt nachrechnen" angeboten.
- [ ] Artefakt-Editoren zeigen Warnungen aus `warnings[]`; berechnete Attribute sind schreibgeschützt; überschreibbare berechnete Attribute zeigen `manual` und „Zurück auf berechnet".
- [ ] Der Import-Dialog (CSV/ReqIF/Migration) zeigt „Regeln nicht ausgeführt" und einen Knopf zum Nachrechnen.
- [ ] Alle Texte sind in DE und EN übersetzt; interaktive Elemente tragen `data-testid`; die Bedienung ist per Tastatur möglich; bei 390 px entsteht kein horizontales Seiten-Scrollen.
