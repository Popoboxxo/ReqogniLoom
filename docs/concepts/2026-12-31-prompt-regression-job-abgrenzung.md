# Entscheidung: Abgrenzung des Jobs „Prompt Regression (promptfoo, echo)“

- **Datum:** 2026-12-31
- **Kontext:** Issue #2670 (F6 — dunkle und unechte Tests)
- **Status:** dokumentierte Entscheidung

## Entscheidung

Der CI-Job `prompt-regression` mit dem Anzeigenamen
`Prompt Regression (promptfoo, echo)` bleibt vorerst unter diesem Namen
bestehen und prüft **Prompt-Template-Konsistenz**, nicht Modellqualität.

## Begründung

1. Der Name `Prompt Regression (promptfoo, echo)` ist als Required Status Check
   in der Branch Protection von `main` gebunden. Eine Umbenennung ohne
   gleichzeitige Änderung der Branch Protection würde jeden PR blockieren.
2. Der Job rendert alle 32 Prompt-Slots über den echten Resolver mit dem
   deterministischen `echo`-Provider und prüft die in
   `backend/application/prompt_testing/cases/*.yaml` hinterlegten
   deterministischen Assertions (Inhalte, Platzhalter, Memory-Grenzen). Das ist
   eine wertvolle Templating- und Prompt-Vertragsprüfung, aber keine Aussage
   über LLM-Antwortqualität.
3. `LLM_PROVIDER=mock` bleibt der PR-Standard. Der optionale `--deep`-Pfad mit
   `llm-rubric` ist für manuelle Läufe gegen echte Provider reserviert und wird
   in CI bewusst abgelehnt (`--deep` ist bei gesetztem `CI` verboten).

## Golden-Runs

Aufgezeichnete Provider-Antworten als Fixture je Prompt-Slot werden **nicht**
in den blockierenden PR-Pfad aufgenommen. Gründe:

- Ohne stabilen Test-Endpunkt mit festen Modellversionen wären aufgezeichnete
  Antworten nicht reproduzierbar und würden Freitext-Drift als Testfehler
  maskieren.
- Der bestehende `echo`-Pfad prüft bereits die definierten Felder/Inhalte der
  gerenderten Prompts deterministisch.
- Der `deep_assert`-Pfad bleibt für bewusste Qualitätsläufe verfügbar.

## Folgearbeit (nicht Blocking für #2670)

- Nächtlicher Provider-Lauf gegen einen Test-Endpunkt mit festen Grenzwerten
  und Vergleich definierter Felder statt Freitext-Diff.
- Wenn Golden-Fixtures eingeführt werden, gehören sie in
  `backend/application/prompt_testing/fixtures/` und werden über einen eigenen,
  nicht-blockierenden Workflow ausgewertet.
