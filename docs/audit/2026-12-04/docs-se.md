# docs-se — Audit 2026-12-04

## Scope & Methode

Baseline `main` = `a274309a`, Audit-Worktree `.tmp/wt-audit`. Read-only: keine Code-/Config-Änderung, nur dieser Bericht.

Geprüft:

- **Doc-Guards (read-only, Worktree-Root):** `test_doc_index_freshness`, `test_normative_path_refs`, `test_internal_doc_language`, `test_doc_number_drift`, `test_se_frontmatter_coverage` → **24 passed**. Zusätzlich `test_adr_naming`, `test_se_review_lifecycle`, `test_se_mobile_requirements`, `docs/agent-templates/test_doc_surface_consistency.py` → **26 passed** (`python3 -m pytest … -q`).
- **Traceability-Generator:** `python3 scripts/generate_traceability_matrix.py --check` (exit 1) und `--stdout` (Diff gegen eingecheckte Datei).
- **Inventar-Abgleich:** `scripts/generate_doc_counts.py` (318 Tools / 50 Präfixe, 20 Apps, 30 ViewSets / 35 Registrationen, 103 Service-Dateien, 99 E2E-Specs, 1201 Backend-Testdateien) gegen `CODEBASE_OVERVIEW`/`AGENTS.md`/`project.yaml`/`MCP-SURFACE`.
- **SE-Kaskade:** L0/L1/L2/L3-Requirements, ADR-Lifecycle (33 ADRs), Review-Protokolle (`docs/se/reviews`, `docs/se/reports`), Tests/Verifikation je REQ, `schemas/se-*.json`.
- **Doku-Wahrheit:** `docs/plans`, `docs/superpowers/{plans,specs}`, `docs/specs`, `docs/features`, `docs/CODEBASE_OVERVIEW.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, README/CHANGELOG, `docs/audit/2026-11-16-deep-dive-findings.md`.
- **Rezent:** #2178 (docs re-archive, `042a2711`), #2199 (partial plans, `d1f08095`), ADR-026-Acceptance (`fb4753d6`), Android-Capture (`android/`, PRs #2202/#2203), `docs/android-testumgebung.md`.
- **Code-Gegenprobe** wo Doku eine Code-Aussage trifft (z. B. `ApplicationService`, Testdateien für „Missing"-REQs, `android/*.kt`).

Nicht geprüft: CI-Lauf auf GitHub (`gh` im Sandbox-Image nicht installiert); keine Vollläufe von pytest/Playwright (nur gezielte Guards).

---

## Findings

### AUD-2026-12-04-DOCS-SE-01 — Traceability-Matrix-Freshness-Check ist strukturell kaputt und nicht in CI
- Severity: medium
- Confidence: high
- Area: `scripts/generate_traceability_matrix.py`, `docs/se/traceability-matrix.md`, `.github/workflows/ci.yml`
- Evidence:
  - `python3 scripts/generate_traceability_matrix.py --check` → `docs/se/traceability-matrix.md is stale — run: …` (**REAL_EXIT=1**).
  - `--stdout` gegen die eingecheckte Datei diffed **nur** den Frontmatter-Block (`743` vs `736` Zeilen, 1 Hunk: die 7 YAML-Zeilen fehlen in der Generator-Ausgabe). Der Inhalt (127 Requirement-/18 Architektur-Dokumente) ist aktuell.
  - Ursache: `scripts/generate_traceability_matrix.py:1101` schreibt `render()` ohne Frontmatter; Commit `910fd4a6` („docs(se): enforce frontmatter …") hat per `scripts/add_se_frontmatter.py` genau diese 7 Zeilen an `docs/se/traceability-matrix.md:1-8` ergänzt (`git show 910fd4a6 -- docs/se/traceability-matrix.md`).
  - `scripts/tests/test_se_frontmatter_coverage.py:184` verlangt Frontmatter für **jedes** `docs/se/**/*.md`; `traceability-matrix.md` ist nicht in `FROZEN_LEGACY_ALLOWLIST`. Regenerieren (`python3 …` ohne `--check`) entfernt den Frontmatter und macht den Frontmatter-Guard rot → die beiden Guards sind unvereinbar.
  - Kein CI-Aufruf: `grep -rn 'generate_traceability_matrix' .github/` → leer.
  - `docs/audit/2026-11-16-deep-dive-findings.md:709` behauptet dagegen: „`python3 scripts/generate_traceability_matrix.py --check` reports 'up to date'."
- Impact: Der einzige automatisierte Drift-Nachweis für die SE-Traceability-Matrix ist dauerhaft rot und deshalb faktisch tot; die Matrix kann nur per Hand gepflegt werden. Die Audit-Behauptung „up to date" ist nicht reproduzierbar.
- Recommendation: Generator um den Frontmatter-Block erweitern (oder `traceability-matrix.md` von der Frontmatter-Pflicht ausnehmen) und `--check` in `ci.yml` aufnehmen. Testfall: `--check` nach Regeneration grün, Frontmatter-Guard ebenfalls grün.
- Effort: S
- Status: regression

### AUD-2026-12-04-DOCS-SE-02 — SE-Requirement-Inventar meldet „Test Status: Missing / keine Tests" für implementierte, getestete REQs
- Severity: medium
- Confidence: high
- Area: `docs/se/L1/Gesamtsystem/L1_Gesamtsystem_Requirements.md`
- Evidence: 11 L1-REQs stehen auf `Implementation State: Implemented` **und** `Test Status: Missing`, u. a.:
  - `:178` REQ-L1-007 (Presets) → `:188` „Implementierung gefunden, aber keine Tests." / `:189` `Missing`; tatsächlich existieren `backend/presets/tests/test_preset_registry.py`, `test_feature_gate_service.py`, `test_services_facade.py`.
  - `:372` REQ-L1-015 (Mandantenfähigkeit) → `:383` `Missing`; tatsächlich `backend/persistence/tests/test_tenant_isolation.py`, `backend/se_metrics/tests/test_tenant_isolation.py`.
  - `:617` REQ-L1-025 (ACID) → `:626-627` „keine Tests"/`Missing`; tatsächlich `atomic_transaction`/Rollback-Tests, z. B. `backend/rest_api/tests/test_requirement_level_readonly_1086.py:138` (`test_create_rejection_is_atomic`), `backend/workflow/tests/test_global_definition_store_atomicity.py`.
  - Weitere betroffen: REQ-L1-006 (OpenAPI: `backend/rest_api/tests/test_openapi*.py`), REQ-L1-011, -013, -014, -016, -017, -026, -030.
- Impact: Das formale Test-Coverage-Inventar der SE-Kaskade ist nachweislich falsch. Wer Freigaben/Release-Gates auf `Test Status` stützt, entscheidet auf Basis falscher Daten; die 11 REQs sehen ungetestet aus, obwohl Tests existieren.
- Recommendation: `Test Status`/`Review Findings` für die 11 REQs gegen die realen Testdateien nachziehen (oder als generiertes Feld aus einer Test-Mapping-Quelle ableiten). Ein Guard, der „Implemented + Missing" gegen vorhandene Testdateien prüft, verhindert Rückfall.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-03 — Coverage-Report nennt für 597/644 Zeilen keine Verifikationsquelle; „Covered" ist unbelegt
- Severity: medium
- Confidence: high
- Area: `docs/se/test_coverage_report.md`, `docs/se/V_AND_V_STRATEGY.md`
- Evidence:
  - `docs/se/test_coverage_report.md:14` Spalte „Verifikiert durch / Methode"; Zählung über alle `| REQ-L…`-Zeilen: **597 × „Not Specified"**, 47 Nennungen abstrakter IDs (`L1-SystemAcceptanceTest-043`, `L2-BL-Test-010`, …), keine pytest-Node-IDs/Dateipfade. `:16` REQ-L1-001 `Covered | Not Specified`.
  - `docs/se/V_AND_V_STRATEGY.md:12` bezeichnet die `Test Status`-Felder als „backbone" der Coverage.
  - `docs/se/L1/.../L1_Gesamtsystem_Requirements.md`: 30 × `Covered`, aber 86/97 REQ-Blöcke ohne `Verifikationsmethode`; Standalone-Komponenten-REQs nennen Tests nur als Freitext (`REQ-L2-RF-209:18` „strukturelle SplitView-Tests", ohne Datei/ID).
- Impact: „Covered" ist nicht falsifizierbar; die Kaskade kann weder Audit noch VCRM mit echtem Testbezug speisen. Zusammen mit DOCS-SE-02 entsteht ein Bild, das weder Abdeckung noch Lücken verlässlich zeigt.
- Recommendation: Pro REQ mindestens eine maschinenlesbare Testreferenz (Datei::Testname oder TestCase-UID/TraceLink `verifies`) verlangen; der Report sollte daraus generiert werden statt aus einem Freitextfeld.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-04 — Review-Protokoll-Schema validiert keinen einzigen vorhandenen Protokoll-Datensatz
- Severity: medium
- Confidence: high
- Area: `schemas/se-review.schema.json`, `docs/se/reviews/*`, `docs/se/reports/concept-review-*`, `AGENTS.md`
- Evidence:
  - `schemas/se-review.schema.json:68` verlangt `target_req`; `AGENTS.md:418` dokumentiert `target_req: REQ-L{n}-NNN`.
  - `jsonschema.validate` gegen alle 4 Dateien in `docs/se/reviews/` → **4/4 FAIL** „'target_req' is a required property"; sie nutzen `target_adr` (`REVIEW_2026-11-02_adr-026.md:3`).
  - 4 weitere Protokolle liegen als `docs/se/reports/concept-review-ADR-0*.md` mit `review_id: RVW-…` und `status: final` — `final` ist nicht im Schema-Enum `open|response|closed`. Damit scheitern **8/8** Protokolle am dokumentierten Schema.
  - Output-Location-Regel (AGENTS.md, Artefakt-Taxonomie) verlangt Review-Protokolle unter `docs/se/reviews/REVIEW_<date>_<scope>.md`; die vier `concept-review-*` liegen in `reports/`.
- Impact: Das normative Review-Format ist nicht das gelebte Format; eine Schema-Validierung würde entweder alle Protokolle ablehnen oder müsste ignoriert werden. Die formale Review-Nachweiskette ist damit nicht prüfbar.
- Recommendation: Schema um `target_adr`/`target_files` und `status: final` erweitern (oder Protokolle auf das Schema migrieren), die vier ADR-016/018/019-Reviews nach `docs/se/reviews/` verschieben und einen Validator in CI aufnehmen.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-05 — Fünf akzeptierte ADRs ohne Review-Protokoll, drei ohne dokumentierten Statuswechsel
- Severity: medium
- Confidence: medium
- Area: `docs/se/ADR/ADR-027…031`
- Evidence:
  - Status `accepted`: ADR-027 (`:4`), ADR-028 (`:4`), ADR-029 (`:4`), ADR-030 (`:4`), ADR-031 (`:4`).
  - Kein Protokoll: `grep -rln 'ADR-02[7-9]\|ADR-03[01]' docs/ | grep -i review` → leer; `docs/se/reviews/` enthält nur ADR-004/025/026/f3-workitem.
  - Kein `## Statuswechsel`/Lifecycle-Log in ADR-027, ADR-029, ADR-031 (ADR-028 `:103-105` und ADR-030 `:115-117` haben eins). Der ADR-Standard verlangt „Statuswechsel werden in der ADR-Datei dokumentiert".
  - ADR-029 `:6` `deciders: [developer]` — der Standard verlangt `se-architect` (plus User) als Status-Owner.
- Impact: Der ADR-Lifecycle (proposed → review → accepted, se-critic-Review, dokumentierter Statuswechsel) ist für die neueren Entscheidungen nicht eingehalten; die Akzeptanz ist nicht auditierbar.
- Recommendation: Für ADR-027…031 Review-Protokolle unter `docs/se/reviews/` anlegen (oder begründet als „pre-standard" kennzeichnen), Statuswechsel-Logs nachziehen und `deciders` bei ADR-029 korrigieren.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-06 — ADR-032/ADR-033 stehen auf `proposed`, obwohl ihre Features ausgeliefert sind; „Review steht aus" ist überholt
- Severity: medium
- Confidence: high
- Area: `docs/se/ADR/ADR-032…`, `docs/se/ADR/ADR-033…`, Tool-Manifest
- Evidence:
  - `docs/se/ADR/ADR-032_capture_recht_und_update_vorschlaege.md:4` `status: proposed`, `:159-161` „Review durch concept-reviewer steht aus"; `suggestion.capture`/`suggestion.list` sind im Manifest (`docs/agent-templates/tool-manifest.json`, 318 Tools) vorhanden und auf `main`.
  - `docs/se/ADR/ADR-033_change_impact_analysis_als_artefakt.md:4` `status: proposed`, `:331` „Review durch concept-reviewer steht aus"; `change_request.analyze_impact` ist im Manifest, der Gate ist laut `docs/plans/index.md` (Change-Artefakt-Eintrag, „S7 closed 2026-12-03") aktiv.
  - Eine Sechs-Rollen-Review-Matrix existiert bereits: `docs/reviews/2026-11-28-change-artefakt-wirkketten-review.md:1-14` (concept-reviewer u. a.).
- Impact: Zwei getroffene und implementierte Architekturentscheidungen sind formal „proposed"; die Lifecycle-Aussage widerspricht Code und Review-Lage. Das ist derselbe Fehlertyp, der bei ADR-026 erst am 2026-12-03 per Nutzerentscheid geschlossen wurde.
- Recommendation: ADR-032/033 auf `accepted` (oder `review`) mit datiertem Statuswechsel setzen und die Review-Matrix als Nachweis referenzieren; alternativ explizit begründen, warum sie proposed bleiben.
- Effort: S
- Status: open

### AUD-2026-12-04-DOCS-SE-07 — `CODEBASE_OVERVIEW` und L1-Architektur beschreiben ein `application/services/`-Paket und eine `ApplicationService`-Klasse, die es nie gab
- Severity: medium
- Confidence: high
- Area: `docs/CODEBASE_OVERVIEW.md`, `docs/se/L1/Gesamtsystem/L1_Gesamtsystem_Architecture.md`
- Evidence:
  - `docs/CODEBASE_OVERVIEW.md:413` „Central Facade mit 16 Domain Services"; `:415` „Exportierte API (21 Services — 13 Core + 3 v1.1 + 2 v1.2)" (Summe = 18 ≠ 21); `:417` `from application.services import (`; `:461` „18 im `services/` Subpackage"; `:1157` „Alle höheren Schichten … greifen auf `ApplicationService` zu".
  - Gegenprobe: `ls backend/application/services` → „No such file or directory"; `git ls-files 'backend/application/services/*' | wc -l` → **0**; `git log --all --oneline -- 'backend/application/services/*'` → **0 Zeilen** (nie existiert); `grep -rn 'class ApplicationService' backend/` → kein Treffer (nur Kommentare in `workflow/transition_validator.py:8` u. a.).
  - `docs/se/L1/Gesamtsystem/L1_Gesamtsystem_Architecture.md:116,136` wiederholen die `ApplicationService`-Fassade; real importiert `backend/rest_api/views.py` z. B. `application.document_service`, `application/change_request_service` direkt.
- Impact: Das zentrale Architektur-Dokument („IST-Zustand, code-genau") und die formale L1-Architektur beschreiben eine nicht existierende Importstruktur. Neue Mitwirkende/Agenten, die der Anleitung folgen, importieren ins Leere. Zusätzlich ist die Service-Zahl intern widersprüchlich (16/18/21).
- Recommendation: Abschnitt auf die reale Struktur (per-Domain `*_service.py`, 103 Service-Dateien laut `generate_doc_counts`) umschreiben, `ApplicationService`-Beispiele entfernen oder als historische Fassade kennzeichnen; Service-Zahl auf eine Quelle stützen.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-08 — Android-Client ist implementiert, aber Spec-Index sagt „nichts implementiert", Plan bleibt `proposed`, REQ-L2-AND-* wurden nie angelegt
- Severity: medium
- Confidence: high
- Area: `docs/specs/index.md`, `docs/plans/2026-11-30-android-capture-app.md`, `android/`
- Evidence:
  - `docs/specs/index.md:10` „**APPROVED (2026-11-30), Plan folgt; nichts implementiert.**" — dagegen `find android -name '*.kt' | wc -l` → **78**, `android/app/src/main/java/dev/reqogniloom/android/app/` (MainActivity, AppNavHost, CarGateways, Capture), CI `android.yml`/`android-release.yml`, PRs #2202/#2203 auf `main`.
  - `docs/plans/2026-11-30-android-capture-app.md:4` `status: proposed`, `:15` „Status: Entwurf zur Freigabe", obwohl P1–P5 umgesetzt sind.
  - `:512-518` listet `REQ-L2-AND-001…006` nur als „REQ-Vorschläge … sind dem requirements-Agenten [zu übergeben]"; `grep -rn 'REQ-L2-AND' docs/se/L1` → keine Definition. `P5.4` (`:458-467`) fordert „REQ-Vergabe" und Statusupdate — beides fehlt.
- Impact: Der größte neu gemergte Client (78 Kotlin-Dateien) hat **null** Requirements in der SE-Kaskade und keinen TraceLink; die Doku behauptet zugleich „nichts implementiert". Damit ist der jüngste Feature-Block nicht REQ-rückverfolgbar (DoD-Frage des Audits).
- Recommendation: `REQ-L2-AND-001…006` als echte REQ-Dateien in einer Android-Zelle anlegen (oder im ReactFrontendSystem/neuer L2), Planstatus/Index auf „implemented" ziehen und Tests/Belege verlinken.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-09 — `docs/REQUIREMENTS.md` ist als „historisch" deklariert, enthält aber 34 `Proposed`/17 `Backlog`; ADR-033 verweist auf nicht-kaskadierte REQ-216…218
- Severity: medium
- Confidence: high
- Area: `docs/REQUIREMENTS.md`, `docs/se/ADR/ADR-033…`
- Evidence:
  - Header `docs/REQUIREMENTS.md:3-5`: „historisches Archiv … neue Anforderungen gehören in die SE-Kaskade"; `:11` behauptet „188 Legacy-Anforderungen".
  - Zählung der Tabelle: **215** Datenzeilen (IDs 1–218, Lücken 11/168/175); Status (Spalte 5): 151 `Done`, **34 `Proposed`**, **17 `Backlog`**, 5 `Teilweise`.
  - `docs/se/ADR/ADR-033…:7` `affected_reqs: [REQ-216, REQ-217, REQ-157, REQ-218]`; REQ-216…218 existieren nur in `docs/REQUIREMENTS.md:369-371`, in `docs/se/L1` nicht.
  - Bereits bekannt: `docs/audit/2026-11-16-deep-dive-findings.md:694` (DOC-003, „seven current requirements live only in a file marked non-authoritative"); der Fix-Slice S6.3 ist laut `docs/plans/index.md:20` und Audit-Status „nicht gemergt".
- Impact: Genau der in DOC-003 beschriebene Autoritätskonflikt besteht weiter (nicht nur für 209–215, sondern für 34 Proposed-REQs). Ein akzeptiertes/proposed ADR verweist auf REQs, die die autoritative Kaskade nicht kennt.
- Recommendation: REQ-216…218 (und die übrigen Proposed-Kandidaten) als REQ-L2/L3-Blöcke überführen und `REQ-216` etc. per `legacy_id` verlinken; Zählung „188" korrigieren oder entfernen. Damit ist S6.3 abzuschließen.
- Effort: L
- Status: open

### AUD-2026-12-04-DOCS-SE-10 — L1-Architektur und Interface-Registry sind gegenüber der Requirement-/System-Inventur stark veraltet
- Severity: medium
- Confidence: high
- Area: `docs/se/L1/Gesamtsystem/L1_Gesamtsystem_Architecture.md`, `docs/se/interface-registry.md`
- Evidence:
  - `L1_Gesamtsystem_Architecture.md:12` nennt als Quelle „REQ-L1-001 … REQ-L1-032, **approved**"; die Datei hat heute **97** L1-REQs (`grep -c '^### REQ-L1-'`) und `status: draft` (`:4`). Nur 36 verschiedene `REQ-L1-*` werden in der Architektur referenziert.
  - `:136` „Implementiert über **40 Tools in fünf Gruppen** (Requirements, Architecture, Tests, Übergreifend, GenericCrud)" — aktuell **318 Tools / 50 Präfixe** (`tool-manifest.json`).
  - `docs/se/interface-registry.md:11` „L1 (13 Subsysteme) + L2 (62 Komponenten)", `:12` „108 Schnittstellen", `:16` „L2-Architekturen … (12 Dateien)" — real: **20** L2-Systeme, **110** Komponenten-Verzeichnisse, **18** L2-Architekturdateien (`ls -d docs/se/L1/Gesamtsystem/L2/*System` etc.).
- Impact: Die formale Architektur-/Interface-Sicht beschreibt einen Stand von 2026-06; die SE-Kaskade wirkt vollständiger, als sie ist. Architektur-Reviews und Impact-Analysen, die darauf aufsetzen, übersehen 61 L1-REQs und den gesamten MCP-Zuwachs.
- Recommendation: L1-Architektur auf den aktuellen REQ-Bestand und die 318/50-MCP-Oberfläche aktualisieren (oder als historischen Stand kennzeichnen); Interface-Registry neu generieren und Zahl der Subsysteme/Komponenten aus dem Verzeichnisbaum ableiten.
- Effort: L
- Status: open

### AUD-2026-12-04-DOCS-SE-11 — `docs/superpowers`-Indizes driften; der Index-Freshness-Guard deckt sie nicht ab
- Severity: low
- Confidence: high
- Area: `docs/superpowers/plans/index.md`, `docs/superpowers/specs/index.md`, `scripts/tests/test_doc_index_freshness.py`
- Evidence:
  - `docs/superpowers/plans/index.md:3` behauptet „listet jedes Plan-/Scoping-Dokument in diesem Verzeichnisbaum"; es fehlen **14 von 30** Top-Level-Seiten, u. a. `2026-11-04-ordnung-allokation.md`, `2026-11-05-backlog-sweep.md`, `2026-11-10-phase-a…h-*.md`, `2026-11-10-plan-review.md`, `2026-11-12-inspector-redesign-implementation.md`.
  - `docs/superpowers/specs/index.md` fehlt `2026-11-10-inspector-redesign-design.md` (1/13).
  - `scripts/tests/test_doc_index_freshness.py` prüft nur `docs/plans` und `docs/features` (`PLANS_DIR`, `FEATURES_DIR`), nicht `docs/superpowers/*`.
- Impact: Zwei der drei vom Brief genannten Plan-/Spec-Indizes sind unvollständig und werden nie geprüft; Leser finden Pläne nur per `find`.
- Recommendation: Die 14+1 Einträge ergänzen und `test_doc_index_freshness.py` auf `docs/superpowers/plans` und `docs/superpowers/specs` ausweiten.
- Effort: S
- Status: open

### AUD-2026-12-04-DOCS-SE-12 — Tote Markdown-Links in lebenden Dokumenten; der #2178-Commit behauptet „all moved-file references repointed"
- Severity: low
- Confidence: high
- Area: `README.md`, `CHANGELOG.md`, `docs/ops/DATA_LIFECYCLE.md`, `docs/plans/*`, `docs/superpowers/specs/*`, `docs/se/ADR/ADR-019…`
- Evidence (Auflösung existiert nicht):
  - `README.md:1653`, `CHANGELOG.md:988` → `docs/UMSETZUNGSPLAN_POST-1.7.0-BACKLOG.md`.
  - `docs/ops/DATA_LIFECYCLE.md:6,7,108,109` → `../../se/ADR/ADR-012…`/`-014`/`-031` (löst zu `se/ADR/…` außerhalb `docs/` auf; korrekt wäre `../se/ADR/…`).
  - `docs/plans/2026-11-08-navigationsbaum-und-verbindungsansicht.md:4,21` → nicht-archivierte Pfade; die Dateien liegen unter `docs/superpowers/{plans,specs}/Archive/`.
  - `docs/plans/evidence/2026-11-30-s0-android-auto.md:38,107,122` → `../android-testumgebung.md` (korrekt `../../android-testumgebung.md`).
  - `docs/plans/2026-11-15-draft-spec-triage.md:179` → `../plans/2026-11-10-backlog-roadmap.md` (Datei liegt in `docs/superpowers/plans/`).
  - `docs/se/ADR/ADR-019…:472,475` → `../plans/Archive/…` (korrekt `../../plans/Archive/…`).
  - `docs/superpowers/specs/2026-09-03-menschen-im-system-design.md:7-9` u. a. → archivierte Sibling-Specs.
  - Gesamtscan: **18 Dateien** mit toten `*.md`-Links (davon mehrere live, nicht `Archive/`). #2178-Commit `042a2711` behauptet „All moved-file references were repointed; doc guards pass" — die Guards prüfen keine Linkziele (`test_normative_path_refs.py` nur `AGENTS.md`/`REQUIREMENTS.md`).
- Impact: Nutzer-/Entwickler-Doku führt ins Leere; die Re-Archive-Behauptung ist nicht durch einen Guard gedeckt. Besonders `README`/`CHANGELOG` sind release-nah.
- Recommendation: Die genannten Links reparieren und einen repo-weiten Markdown-Link-Check (nur `docs/**`, `README`, `CHANGELOG`, Archiv ausgenommen) in CI aufnehmen.
- Effort: S
- Status: open

### AUD-2026-12-04-DOCS-SE-13 — `open_adrs`-Aussagen in ADR-026 und neun weiteren ADRs sind faktisch falsch
- Severity: low
- Confidence: high
- Area: `docs/se/ADR/ADR-026`, `ADR-010/011/012/013/014/015/018/019/020`
- Evidence:
  - `docs/se/ADR/ADR-026_document_artefakt.md:29-32`: „repo-weit tragen nur `docs/se/L0/SN_*.md` und `docs/se/L1/Gesamtsystem/L1_Gesamtsystem_Requirements.md` das Feld, jeweils `[]`".
  - Realität: `grep -rl '^open_adrs:' docs/ | wc -l` → **128** (126 unter `docs/se/L1`, 2 unter `docs/se/L0`); 0 ADRs.
  - Weitere ADRs behaupten „existiert repo-weit nicht (0/835 REQs)": `ADR-011:99`, `ADR-015:77`, `ADR-019:449` (ebenso ADR-010/012/013/014/018/020).
- Impact: Der Lifecycle-Log einer akzeptierten ADR (und die Begründung mehrerer anderer) beruht auf einer überholten Bestandsaufnahme; die REQ↔ADR-Rückverfolgbarkeit wirkt schlechter dokumentiert als sie ist.
- Recommendation: Aussagen auf „Feld existiert, aktuell überall `[]`" korrigieren; optional `open_adrs`-Konsistenz maschinell prüfen (jede nicht-`[]`-Referenz muss auf ein nicht-`accepted`-ADR zeigen).
- Effort: S
- Status: open

### AUD-2026-12-04-DOCS-SE-14 — Drei ADRs referenzieren SE-Requirements, die es nicht gibt
- Severity: low
- Confidence: high
- Area: `docs/se/ADR/ADR-019`, `ADR-024`, `ADR-032`
- Evidence:
  - `ADR-024_memory_injektion_ablagen.md:7` `affected_reqs: [REQ-L2-PT-001, REQ-192]` — `REQ-L2-PT-001` ist in `docs/se/L1` nirgends als Heading definiert (kein `PromptTemplateSystem`/`PT`-Zelle).
  - `ADR-019_generischer_vorschlag_lebenszyklus.md:7` und `ADR-032_capture_recht_und_update_vorschlaege.md:7` führen `REQ-L2-RV-001` — keine `RV`-Zelle/Definition in `docs/se/L1`.
  - Skript-Abgleich aller `affected_reqs`: 143 auflösbar, 3 nicht (die obigen; Legacy-`REQ-NNN`/`AUD-`/`SEC-` ausgenommen).
- Impact: Die im ADR-Standard verlangte REQ-Rückverfolgbarkeit zeigt für drei ADRs auf Phantome; ein Impact-Report über `affected_reqs` verliert diese Kanten.
- Recommendation: `REQ-L2-PT-001`/`REQ-L2-RV-001` als echte L2-Requirements anlegen (Prompt-Template- bzw. Review-/Suggestion-Zelle) oder die ADR-Referenzen auf existierende REQs umbiegen.
- Effort: M
- Status: open

### AUD-2026-12-04-DOCS-SE-15 — Versions-/Zahlen-Snapshots in Doku und Release-Historie sind eingefroren oder widersprüchlich (info/low)
- Severity: low
- Confidence: high
- Area: `docs/ARCHITECTURE.md`, `docs/CODEBASE_OVERVIEW.md`, `docs/se/reports/RELEASE_*`
- Evidence:
  - `docs/ARCHITECTURE.md:7-10` „Stand 1.9.0-beta.2 … HEAD = aac32bb2 (2026-11-17)" — aktuell `cat VERSION` = `1.9.0-beta.10` (Tag `v1.9.0-beta.10`); die Datei wurde nach `aac32bb2` noch in `5f6afca1` geändert, der als Datenquelle genannte Commit ist also nicht der letzte eigene.
  - `docs/CODEBASE_OVERVIEW.md:74` „Test-Coverage: 1042 Tests" vs. `:1102` „1200 Testdateien" und real **1201** `test_*.py` — 1042 Tests bei 1201 Dateien ist unmöglich; der Header (`:5`) sagt zudem „Testzahlen sind Dateizahlen".
  - `docs/se/reports/` enthält Release-Reports bis `RELEASE_v1.9.0-beta.8.md`; für `beta.7`, `beta.9` (kein Tag) und das aktuelle `beta.10` fehlen Reports.
  - `docs/features/index.md:6` sowie `docs/se/L1/Gesamtsystem/.se-state.yaml` (Stand 2026-06-28, „commit on feat/se-implementation") sind ebenfalls alte Snapshots.
- Impact: Kein Release-Blocker, aber Versions-/Zahlenangaben sind als Wahrheitsquelle unzuverlässig; das `.se-state.yaml` zeigt einen Resume-Pfad auf einen längst überholten Branch.
- Recommendation: ARCHITECTURE/features-Index auf beta.10 heben oder explizit als historischen Snapshot markieren; „1042 Tests" entfernen; Release-Report für beta.10 nachziehen (oder Prozess dokumentieren, dass Reports nur bei Minor-Releases entstehen).
- Effort: S
- Status: open

---

## Cross-Domain

- **devops:** `generate_traceability_matrix.py --check` ist nicht in `.github/workflows/ci.yml` verdrahtet (DOCS-SE-01); Release-Reports enden bei beta.8 (DOCS-SE-15).
- **backend:** `ApplicationService`/`application.services` existiert nicht; `rest_api/views.py` importiert per-Domain-Services (DOCS-SE-07) — ggf. Architektur-Doku-Ownership beim Backend.
- **android:** Android-Client ohne SE-REQs (DOCS-SE-08); Cleartext/Keystore selbst nicht geprüft (security/android).
- **frontend:** `docs/features/index.md` und `docs/features/mobile-and-pwa.md` tragen beta.2/2026-11-16-Snapshots (DOCS-SE-15).
- **dependencies:** `tool-manifest.json` `generated_from: "reqogniloom==unknown"` — Provenienz ohne Version; nicht als eigenes Finding gewertet.
- **database:** keine docs-se-spezifischen Befunde; RLS-/Migrationswahrheit gehört zur DB-Domäne.

## Coverage & Grenzen

- **Abgedeckt:** alle fünf geforderten Doc-Guards (grün), SE-Traceability-Generator (`--check`/`--stdout`), ADR-Lifecycle (33 ADRs), Review-Protokolle/Schema, SE-Requirement-Teststatus gegen reale Testdateien, Inventar-Zahlen (`generate_doc_counts`), Indizes `docs/plans`/`docs/superpowers`/`docs/specs`/`docs/features`, Dead-Link-Scan über `docs/**` + Root-Docs, ADR-026-Acceptance/`open_adrs`/`affected_reqs`, #2178/#2199/Android-Docs, Audit-Report-Konsistenz.
- **Nicht abgedeckt:** (1) kein GitHub-CI-Status (`gh` nicht installiert) — Aussagen zu „CI grün" stützen sich nur auf lokale Guards; (2) keine Vollläufe von pytest/Vitest/Playwright — Testexistenz per Datei-/Symbolsuche, nicht per Ausführung; (3) nicht jede der 215 `REQUIREMENTS.md`-Zeilen inhaltlich gegen Code geprüft (nur Status-/ID-Struktur und die neuen 209–218); (4) Archiv-Pläne in `docs/superpowers/*/Archive` nicht einzeln auf „wirklich vollständig" verifiziert (Stichprobe); (5) L2/L3-Zellinhalte (110 Komponenten) nicht zeilenweise auf Taxonomie geprüft — nur Stichprobe der Standalone-REQ-Dateien (konform); (6) `docs/se/reports/deep_audit/*` nicht vollständig gegen den Code nachgeprüft.
- **Bestehende Audits gegengeprüft:** DOC-003 (`2026-11-16-deep-dive-findings.md:694`) ist weiter offen und breiter als dokumentiert (DOCS-SE-09); DOC-008 (Zahlen) ist für die vom Guard geprüften Zahlen geschlossen, für „1042 Tests" und Service-Zahlen nicht; DOC-010 (Review-Lifecycle) ist für ADR-025/026 geschlossen, für ADR-027…033 offen (DOCS-SE-05/06). DOC-005 („Status nur in Statusfeldern") ist in `REQUIREMENTS.md` eingehalten.
