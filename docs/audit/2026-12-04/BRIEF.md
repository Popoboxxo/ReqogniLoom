# System-Audit 2026-12-04 — gemeinsame Anweisung

**Baseline:** `main` = `a274309a` (nach #2203). Audit-Worktree: `<repo>/.tmp/wt-audit`.
**Auftrag:** unabhängiges, evidenzbasiertes Review des Gesamtsystems. **Read-only** — keine Fixes, keine Commits, keine Änderungen an Code/Config. Nur den eigenen Bericht schreiben.
**Ausgabe:** pro Domäne genau eine Datei unter `.tmp/audit-2026-12-04/<domain>.md`.

## Severity

- **critical** — Ausnutzbar ohne Vorbedingung, Datenverlust/-leck, Auth-Bypass, RLS-Lücke, Remote-Code/SSRF mit Wirkung.
- **high** — Sicherheitslücke mit Vorbedingung, Dateninkonsistenz, Crash/Deadlock im Kernpfad, Release-Blocker.
- **medium** — Fehler in Randpfaden, fehlende Validierung, Performance-/Skalierungsrisiko, Testlücke mit Regressionspotenzial.
- **low** — Wartbarkeit, Doku-Drift, kleine UX-/Konsistenzfehler.
- **info** — Beobachtung/Empfehlung ohne Handlungsdruck.

## Finding-Schema (verbindlich)

```
### AUD-2026-12-04-<DOMAIN>-NN — <kurzer Titel>
- Severity: critical|high|medium|low|info
- Confidence: high|medium|low
- Area: <Modul/Datei>
- Evidence: `pfad:zeile` + konkreter Befehl/Output (kein „könnte")
- Impact: <was passiert, warum>
- Recommendation: <konkreter Fix>
- Effort: S|M|L
- Status: open|already-fixed|regression
```

## Regeln

1. **Keine Spekulation.** Jedes Finding braucht `datei:zeile` oder reproduzierbaren Output. Unbelegtes → `Confidence: low` + `UNVERIFIED` im Text.
2. **Nicht doppeln.** Gehört ein Befund primär zu einer anderen Domäne, kurz unter „Cross-Domain" nennen, nicht als eigenes Finding.
3. **Bestehende Audits gegenprüfen:** `docs/audit/2026-11-16-deep-dive-findings.md` (186 Findings) und `docs/audit/2026-11-15-code-audit.md`. Vermerke, welche dortigen Findings noch offen sind (`Status: regression/open`).
4. **Fokus auf hohes Risiko:** Auth/RLS/Tenant-Isolation, MCP-Tool-Scope, Capture/Change-Impact, Uploads/SSRF, Secrets, Release-/Signing-Pipeline, Android (Cleartext, Keystore, Offline-Queue), E2E-Flakes, Migrationen/Indizes, große/zyklische Module.
5. **Belege sammeln, nicht fixen.** Am Ende: `## Coverage & Grenzen` (was geprüft, was nicht, warum) und `## Cross-Domain` (max. 10 Zeilen).
6. Nutze vorhandene Automatik: `repowise` (get_health/get_dead_code/get_context), `gh` für CI, `pytest`/`npm`/`ruff`/`eslint` nur lesend. Keine langen Voll-Suiten, wenn CI auf `main` grün ist — sag, was du stattdessen geprüft hast.
7. Sprache: Deutsch; Code-/Pfadreferenzen Englisch. Keine Secrets/Passwörter in den Bericht.

## Domänen

- `security` — Auth, RLS/Tenancy, MCP-Scope, Secrets, SSRF/Uploads, Android-Cleartext/Keystore, Signing, Prompt-Injection.
- `backend` — Service-Layer, Transaktionen/Concurrency, Contracts, Fehlerpfade, N+1, Layer-Verstöße.
- `frontend` — React-State/Datenfluss, Query-Cache, Performance, Contracts, i18n, Fehlerzustände.
- `a11y` — WCAG 2.1/2.2, Keyboard/Fokus, ARIA, Kontrast, Touch-Ziele.
- `database` — Schema, Migrationen, Indizes, Constraints, RLS-Policies, Datenintegrität.
- `devops` — CI/CD, Release-/Signing-Workflows, Compose, Healthchecks, Deploy, APK-Pipeline.
- `dependencies` — pip/npm/Docker/Actions, CVEs, Lizenzen, Pins, Drift.
- `android` — Kotlin/Compose, Offline-Queue/SQLCipher, Keystore, Car-Surface, Tests, Cleartext-Separation.
- `docs-se` — REQUIREMENTS/SE-Traceability, ADR-Lifecycle, Doku-Wahrheit, fehlende Tests zu REQs.

## Automatische Metriken (repowise, Index `0ddef6e7`, 3 Tage alt — richtungsweisend, nicht maßgeblich)

- **Größe:** 4855 Dateien, ~1,65 Mio. Zeilen, 5 Pakete (Monorepo), **1 statischer Import-Zyklus**.
- **Health:** Durchschnitt 8,31; Hotspot-Health 6,9. Schlechteste Produktionsdateien: `backend/application/import_service.py` (1824 nloc, CCN 40), `backend/application/reqif_import_service.py` (1990 nloc, CCN 43), `scripts/clients/render.py` (873 nloc, CCN 40), `backend/attribute_definitions/management/commands/bootstrap_attribute_definitions.py` (1194 nloc, CCN 28), `frontend/src/components/shared/WorkspaceTree/workspace-tree.tsx` (CCN 99), `ChangeRequestDetailView.tsx` (CCN 96), `useArtifactFormState.ts` (CCN 87), `AttributeEditorPage.tsx` (CCN 82).
- **Findings:** 2097 Top-Findings (davon 555 Test-Findings), 771 Maintainability, 250 Performance.
- **Dead Code:** 109 Findings (65 unreachable files, 44 unused exports), ~7883 Zeilen; **0** automatisch sicher löschbar. Vorsicht: Django-`apps.py`/`urls.py` und runtime-geladene Dateien sind erwartbare False Positives.
- **Sicherheitsanalyse** ist im repowise-Plan nicht enthalten → Domäne `security` muss manuell prüfen.

## Report-Template

```
# <Domäne> — Audit 2026-12-04
## Scope & Methode
## Findings
### AUD-...-01 ...
...
## Cross-Domain
## Coverage & Grenzen
```
