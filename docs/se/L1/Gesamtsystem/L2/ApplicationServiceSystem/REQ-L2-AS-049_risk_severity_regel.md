---
type: REQ
scope: REQ-L2-AS-049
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

# REQ-L2-AS-049: Risk.severity als ausgelieferte Reaktionsregel mit manueller Überschreibung

**Implementation State:** Not Implemented
**Test Status:** Missing
**Priority:** mandatory
**Traceability:** REQ-L1-029, REQ-L1-009 (mitwirkend), REQ-L1-011 (mitwirkend)
**Verifikationsmethode:** Unit- und Integrationstests (pytest) für Matrix-Gleichheit, Overrides, Nullable-Verhalten und Leseseiten; Migrations- und Regressionstests.
**Remarks:** Bewusster Vertragsbruch #1707 (dokumentiert in Release-Note und ADR-035): `Risk.severity` akzeptiert abweichende Client-Werte als manuellen Override. Es wird keine weitere Beispielregel ausgeliefert. Spec-Quelle: SPEC-reaction-rules §7.4, AC-19, §13 Entscheidungen 3–5.

## Beschreibung

Als erste und einzige ausgelieferte Reaktionsregel MUSS eine mandantenweite Regel für `Risk.severity` bereitstehen. Sie ersetzt die bisherige Berechnung `score_to_severity` und die Automatik-Schreibsperre (`editable="automation"`) für `severity`. Die Regel verwendet dieselbe Matrix aus Wahrscheinlichkeit und Auswirkung und liefert für alle Wahrscheinlichkeit×Auswirkung-Paare dasselbe Ergebnis wie `score_to_severity`.

`Risk.severity` wird nullable: „nicht bewertet" führt zu einer leeren Severity. Vorhandene Severity-Werte bleiben bei der Einführung erhalten; weichen sie von der Matrix ab, gelten sie als manuell überschrieben und werden in `manual_overrides` geführt. Ein Client-Wert, der von der Matrix abweicht, wird als manueller Override akzeptiert und bleibt bestehen (ohne Begründungspflicht); die automatische Berechnung überschreibt ihn nicht. Ein manueller Override kann über die bestehende „Zurück auf berechnet"-Funktion aufgehoben werden. Die Matrix der Regel ist in der Regel-Oberfläche editierbar; eine Regel- oder Matrixänderung lässt bestehende berechnete Werte nicht automatisch neu laufen.

Alle Lesestellen von `Risk.severity` (Sortierung, Export, Gate-Verhalten, Auswertungen) müssen eine leere Severity bewusst behandeln. Der Index `idx_risk_ws_severity` bleibt bestehen. Der bewusste Vertragsbruch (#1707) ist in Release-Note und ADR-035 dokumentiert; für alle übrigen Regeln bleibt „nicht überschreibbar" auf die vorhandene `editable="automation"`-Fehlerform abgebildet.

## Akzeptanzkriterien

- [ ] Die ausgelieferte Severity-Regel liefert für alle Wahrscheinlichkeit×Auswirkung-Paare dasselbe Ergebnis wie `Risk.score_to_severity`.
- [ ] `Risk.severity` ist nullable und im Index `idx_risk_ws_severity` weiterhin indexiert; „nicht bewertet" ergibt eine leere Severity.
- [ ] Ein abweichender `severity`-Wert über REST/MCP wird akzeptiert, bleibt bestehen und wird in `manual_overrides` aufgenommen; ein matrixkonformer Wert wird berechnet und nicht als manuell geführt.
- [ ] Bestehende, von der Matrix abweichende Severity-Werte bleiben bei der Einführung erhalten und sind als `manual` gekennzeichnet.
- [ ] „Zurück auf berechnet" entfernt den manuellen Override und setzt den berechneten Wert neu.
- [ ] Jede Lesestelle (Sortierung, Export, Gates, Auswertungen) behandelt eine leere Severity definiert und getestet; es entsteht kein Fehler durch `NULL`.
- [ ] Es wird außer der Severity-Regel keine weitere Beispielregel ausgeliefert.
