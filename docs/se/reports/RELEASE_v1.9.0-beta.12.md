---
type: STRATEGY
scope: release-v1-9-0-beta-12
status: draft
date: 2026-12-13
author_agent: release
---
# Release-Bericht v1.9.0-beta.12

> **Status: Beta-Cut (Draft).** Kein Prod-/Staging-/QA-Freigabe. Der Cut ist
> **vorbereitet**, nicht veröffentlicht: Branch, Carrier-Bump, Changelog und
> Build liegen vor, Tag und Push sind **nicht** erfolgt.
> Funktionaler Schwerpunkt ist das neue `TestPlan`-Artefakt plus die
> Schließung der Audit-Befunde AUD-001 bis AUD-060 aus der
> Code-/API-Konsistenzprüfung vom 2026-12-09.

## 1. Release-Ziel

`v1.9.0-beta.12` bündelt 62 gemergte PRs (davon 11 Dependabot) auf `main`:

- **neues Artefakt:** `TestPlan` (ISTQB CTAL-TM) — Modell + RLS, Service,
  REST `/api/v1/test-plans/`, MCP-Gruppe `test_plan.*` (7 Tools),
  Workflow-Preset `test_plan_default`, `references`-Linkpaare, Baseline- und
  Indexer-Anbindung (#2329). Der MCP-Katalog steht damit bei **375 Tools in
  51 Gruppen-Präfixen**.
- **Requirement-Planungsattribute** (`due_date`, `effort_hours`,
  `milestone_id`, `budget_eur`, `sprint`) als Extended Attributes im neuen
  Abschnitt `planning` (#2330), inkl. Datenmigration für bestehende globale
  und Workspace-Definitionen.
- **Coverage-Ziel und Ampel** im Coverage-Report (`target_ratio`,
  `status_light`, `uncovered_requirement_ids`, #2331).
- **Audit-Remediation 2026-12:** die Befunde AUD-001, -002, -003, -004, -005,
  -006, -009, -012, -013, -014/015/017, -018, -025, -027, -031, -032, -033,
  -034, -035, -042, -043, -045, -047, -048, -049, -060 sind geschlossen.
- **Härtung:** CORS-Middleware tatsächlich verdrahtet (#2339), einheitliche
  `page_size`-/`page`-Semantik (#2361), herabgesetzte Workspace-Liste
  (#2341), React-Fan-out-Reduktion (#2342, #2344), OpenAPI-Cache (#2358),
  AI-Timeout-Budget (#2333), Item-Permission auf `reactivate` (#2421),
  fail-closed Publish-Preflight für die Client-Pipelines und den APK-Job.
- **Doku/Tooling:** generierter `docs/FEATURE_CATALOG.md` mit Drift-Gate,
  Android-Abschnitt im README, korrigierte Zählungen, `SHA256SUMS` für die
  vier Client-Tarballs.

Kein neues Frontend-Fenster für `TestPlan` (das Issue ist als Backend/API
geschnitten, kein Screen spezifiziert). Die Frontend-Arbeit dieses Cuts ist
Traceability-Ampel, Prompt-Provenance, Create-Dialoge, Fokus-Modus und
Fehlerbehandlung.

## 2. Release-Cutoff und Basis

| Feld | Wert |
|---|---|
| Schnitt-Branch | `release/v1.9.0-beta.12` (von `main` abgezweigt) |
| Basis-Commit | `6060b12ca` — Merge PR #2426 (`chore/meta-config-publish-facts`) |
| Direkter Vorgänger | `v1.9.0-beta.11`, Tag auf `fec9953`, 2026-12-08 |
| Cut-Datum | 2026-12-13 |
| Umfang | 177 Commits, 62 PR-Merges, 503 Dateien, +33.020/−4.333 Zeilen |
| CI-Basis | Run `49082448984` (CI Pipeline) auf `6060b12ca`: **success** — lint, 4 Backend-Sets, frontend-test, Secret Scan (gitleaks 8.30.1), Dependency Audit, Prompt Regression, Agent Templates & Distribution, Hermes Plugin (NPM + Agent), Restore Smoke, nginx-Header, Workflow-Lint, Release-Gate-Wiring, **E2E-Shards 1–7** |

Der Cut enthält **keinen** neuen Commit gegenüber `main`; er verschiebt nur
Version und Dokumentation. Damit ist die CI-Evidenz die CI von `main` selbst,
nicht ein separater Lauf auf dem Release-Branch.

## 3. Enthaltene Änderungen

Vollständig im CHANGELOG-Block `[1.9.0-beta.12]` (Englisch, Keep a Changelog),
gegliedert in `Added` / `Changed` / `Fixed`. Schwerpunkte nach Bereich:

| Bereich | Inhalt | Referenzen |
|---|---|---|
| Test-Strategie | `TestPlan`-Artefakt, 7 MCP-Tools, Workflow-Preset, Baseline/Indexer, `references`-Paare | #2329, #2417 |
| Attribute | Planungsattribute + Datenmigration; flache Extended-Writes werden in `custom_fields` gefaltet, `actor`-Felder validiert | #2330, #2332 |
| Traceability | Coverage-Ziel/Ampel; Vorwärts-V-Modell-Linkpaare + Backfill-Migration; `references`-Katalog | #2331, #2349 |
| API-Verträge | `page`/`page_size` vereinheitlicht, TestCase-`linked_requirement_id` transaktional, AI-Endpoint-Schemas, Overload-503, DB-Timeout-503 | #2351, #2359, #2335, #2343, #2361, #2423 |
| MCP | Delete-Parität (9 neue `delete`-Tools), `-32602 INVALID_PARAMS`, Read-only-Klassifikation korrigiert, `include_outdated` durchgesetzt, doppelte `delete`/`outdate`-Paare bereinigt | #2334, AUD-034/-035/-043 |
| Security/AuthZ | CORS-Middleware aktiv + Startup-Validierung, Admin-Gates konsolidiert, Item-Permission auf `reactivate`, Memory-Selbstbedienung über Service, CSV-Formel-Neutralisierung | #2339, AUD-001/-013/-060, #2421 |
| Performance | Workspace-Liste gecacht, Traceability-Fan-out, Trace-Label-Batching, Attribut-Schema-Cache, OpenAPI-ETag/gzip, SQL-Pushdown | #2342, #2344, #2358, AUD-002/-003 |
| Release/CI | fail-closed `required_reviewers`-Preflight für 4 Client-Workflows, `SHA256SUMS`, Codex-Version, APK hinter `release`-Environment | #2422, #2425 |
| Doku | Feature-Katalog + Drift-Gate, Audit-Report 2026-12-09, Android-README, Zählungs-Refresh | #2391, #2419, #2420 |

## 4. Versions-Carrier

Der Bump lief über `python3 scripts/bump_version.py --version 1.9.0-beta.12`
auf dem Release-Branch (nie auf `main`), Exit 0.

- 16 Carrier geschrieben, 2 Client-Artefakte neu gerendert
  (`docs/clients/hermes.md`, `docs/clients/hermes.de.md`), 18 unverändert:
  `VERSION`, `frontend/package.json` + Lockfile, `.env.example`,
  `site/index.html`, `docs/CODEBASE_OVERVIEW.md`, `docs/api/MCP-SURFACE.md`,
  `systemagents/reqogniloom-operator.md`, die vier Hermes-Desktop-Plugin-
  Stellen, `dist/plugins/**`, `dist/npm/reqogniloom-opencode/package.json`,
  `.claude-plugin/marketplace.json`, `server.json`.
- **Bewusst nicht gebumpt:** die Image-Pins in `deploy/docker-compose*.yml`
  und `.env.example` bleiben auf `1.9.0-beta.11` (Tag *und* Digest passen
  zusammen). `deploy/first-party-release.json` trägt den Cut als
  `unpublished_version: 1.9.0-beta.12`. Grund: seit #2135 entscheidet der
  Digest über die Bytes, ein Cut darf den Pin deshalb nicht auf ein noch
  nicht publiziertes Tag heben — sonst behauptet der Pin einen Release,
  dessen Images es nicht gibt. Nach dem Publish löst
  `scripts/release_digests.py resolve --version 1.9.0-beta.12` den Pin auf
  und leert `unpublished_version` (Präzedenz: PR #2327 für beta.11).
- Diff-Prüfung: ausschließlich die Versionszeichenkette
  `1.9.0-beta.11` → `1.9.0-beta.12` plus `"unpublished_version": null →
  "1.9.0-beta.12"`; keine fremde Änderung.
- **Nachgezogen mit dem vom Gate genannten Builder:**
  `dist/codex/config.toml.snippet` (eine Kommentarzeile mit der Version).
  Das `dist`-Gate (`dist/test_full_regeneration.py`) meldete nach dem Bump
  exakt:

  ```
  AssertionError: dist/codex/config.toml.snippet is stale — re-run
  dist/codex/build_codex_package.py and commit the result.
  ```

  Ursache ist eine Lücke in der Tooling-Kette, nicht im Cut: der Codex-
  Snippet wird von `dist/codex/build_codex_package.py` aus `VERSION`
  abgeleitet, steht aber weder in der Render-Liste von
  `scripts/clients/render.py` noch in `VERSION_COUPLED` von
  `scripts/check_plugin_packages.py` — er kam mit #2425 dazu, nachdem die
  Carrier-Liste zuletzt erweitert wurde. Der Snippet wurde mit dem
  dokumentierten Builder neu erzeugt (kein Hand-Edit), danach ist das Gate
  grün. Ein Nachtrag in der Carrier-/Render-Liste ist der eigentliche Fix
  und gehört in einen eigenen PR (Abschnitt 8).

## 5. Changelog

`CHANGELOG.md` erhält `## [1.9.0-beta.12] — 2026-12-13` direkt unter
`## [Unreleased]`. Die drei noch offenen `[Unreleased]`-Einträge (#2330,
#2351, #2359) sind in den neuen Block übernommen, `[Unreleased]` ist wieder
leer. Zwei zusätzliche **breaking**-Punkte sind markiert: die
CORS-Startup-Validierung (#2339, Deployment-Konfiguration) und die
`page_size`-Semantik (#2361). Der Block `[1.9.0-beta.11]` bleibt unverändert.

## 6. Upgrade-Hinweise

### 6.1 Migrationen (8 neue)

| App | Migration | Inhalt |
|---|---|---|
| `persistence` | `0162_testplan`, `0163_test_plan_rls_policy` | `TestPlan`-Tabelle + FORCE RLS |
| `application` | `0042_alter_domaineventoutbox_event_type` | Event-Type-Choices um TestPlan |
| `workflow` | `0029_seed_test_plan_workflow_definitions` | Preset `test_plan_default` |
| `link_types` | `0016_widen_vmodel_link_pairs_2349`, `0017_merge_test_plan_pairs` | Vorwärts-V-Modell-Paare; `references`-Paare für TestPlan |
| `attribute_definitions` | `0014_requirement_planning_attributes` | Planungsattribute in globale/Workspace-Definitionen |
| `icd` | `0016_alter_icd_interface_type` | `interface_type` 128 Zeichen, Text |

Alle Link-Typ-Migrationen fassen nur `is_customized=False`-Workspaces an und
armen den Tenant pro Zeile (FORCE RLS). Vor einem Rollout auf einer Kopie
prüfen: Paarlisten (`allowed_pairs`) vor/nach, Zeilenzahl unverändert,
zweiter Lauf idempotent.

### 6.2 Verhaltensänderungen (breaking)

1. **`linked_requirement_id`** (#2351): ein ungültiges Ziel antwortet jetzt
   `400 VALIDATION_ERROR` und schreibt nichts; `verifies_link_id` ist durch
   `linked_requirement_ids` ersetzt.
2. **CORS** (#2339): `CORS_ALLOWED_ORIGINS` mit `*`, `null`, Pfad oder
   Trailing-Slash bricht den Start ab. Wer sich bisher auf die (inerte)
   Wildcard-Konfiguration verlassen hat, muss exakte Origins eintragen.
3. **`page_size`/`page`** (#2361): `page_size=0` bedeutet nicht mehr
   „unpaginiert“; nicht-paginierte Endpunkte weisen `page`/`page_size` mit
   `400` ab, statt sie zu ignorieren.
4. **Workspace-Liste** (#2341): liefert nur noch lesbare Workspaces.
5. **MCP** (AUD-043): `adr|change_request|glossary|goal|issue|risk.delete`
   wird nicht mehr beworben, bleibt aber als versteckter Alias aufrufbar.

### 6.3 Build / Image-Tags

`bash scripts/build.sh` (bzw. `make build`) stampft
`APP_VERSION=1.9.0-beta.12`, `GIT_COMMIT_SHA` und `BUILD_TIME` in das
Backend-Image. Ergebnis dieses Laufs siehe Abschnitt 7. Der Build lief **vor**
dem Release-Commit, deshalb nennt `GIT_COMMIT_SHA` den Basis-Commit
`6060b12ca`; für das getaggte Artefakt ist der Publish-Job in
`.github/workflows/docker-publish.yml` maßgeblich (er baut auf dem
Tag-Commit und liefert SBOM/Provenance/Signatur).

## 7. Verifikation

| Gate | Befehl / Quelle | Ergebnis |
|---|---|---|
| Bump-eigene Gates | `bump_version.py` → `check_plugin_packages.py --expect-version 1.9.0-beta.12`, `clients/render.py --check` | **PASS** (12 Sources, 13 Versionsorte, 20 Artefakte) |
| Compose-Syntax | `python3 -c "import yaml; yaml.safe_load(open('deploy/docker-compose.yml'))"` | **PASS** |
| Doc-Count-Drift | `pytest scripts/tests/test_doc_number_drift.py -q` | **PASS** |
| Client-Artefakte | `python3 scripts/clients/render.py --check` | **PASS** (20 Artefakte) |
| Repo-Gate-Suite (CI-Job „Agent Templates & Distribution") | `pytest docs/agent-templates dist scripts/…` (die exakte Liste aus `.github/workflows/ci.yml`) | **PASS** — 449 passed; ein Lauf zeigte danach einen Flake (`test_claude_listen_hook.py::test_detached_worker_delivers_without_a_second_prompt`), der allein wiederholt 17/17 grün ist |
| `git diff --check` | lokal | **PASS** |
| Release-Build | `bash scripts/build.sh` | siehe Abschnitt 7.1 |
| CI-Basis | Run `49082448984` auf `6060b12ca` | **success** (inkl. E2E-Shards 1–7) |

### 7.1 Build-Ergebnis

Der Build wurde lokal ausgeführt (`scripts/build.sh`, Log außerhalb der
Versionierung: `.tmp/build-1.9.0-beta.12.log`) und lief durch
(„Build completed"). Ergebnis:

| Image | ID | Größe |
|---|---|---|
| `ghcr.io/popoboxxo/reqogniloom-backend:1.9.0-beta.12` | `23ce94a7f1ca` | 3,4 GB |
| `ghcr.io/popoboxxo/reqogniloom-frontend:1.9.0-beta.12` | `03c34fe61b3c` | 153 MB |

`docker image inspect` auf dem Backend-Image bestätigt die gestempelten
Werte: `APP_VERSION=1.9.0-beta.12`,
`GIT_COMMIT_SHA=6060b12ca03cd0a3ab166b4ecdffb410a5665752`,
`BUILD_TIME=2026-12-13T08:10:33Z`. Gepusht wurde nichts; die Images sind
lokale Belege, keine veröffentlichten Artefakte, und ihre IDs sind **nicht**
die späteren GHCR-Digests.

## 8. Risiken und Residuen

- **`TestPlan` hat keine UI.** Anlegen, Pflegen und Verlinken geht über REST
  und MCP; die Navigation kennt den Typ nicht. Bewusst (Issue-Schnitt), aber
  ein Nutzer, der im Frontend danach sucht, findet nichts.
- **MCP-Parität von `linked_requirement_id` fehlt weiterhin** (#2351):
  `test.create` verschluckt einen fehlgeschlagenen Link. Im Changelog als
  offener Folgeschritt benannt.
- **Pin-Zustand ist absichtlich „unpubliziert“**: `deploy/first-party-release.json`
  trägt `unpublished_version: 1.9.0-beta.12`, die Compose-Pins nennen
  weiter `1.9.0-beta.11`. Ein Resolve-Lauf ist **Pflicht** nach dem Publish,
  sonst schlägt das Registry-Gate an, sobald das Tag publiziert ist.
- **CORS-Validierung ist ein Start-Gate**: eine bestehende `.env` mit
  Wildcard oder Trailing-Slash verhindert den Container-Start. Bewusst
  fail-closed, aber ein Upgrade-Stolperstein.
- **Build vor dem Release-Commit**: `GIT_COMMIT_SHA` im lokalen Image zeigt
  auf `6060b12ca`, nicht auf den Release-Commit. Für das getaggte Artefakt
  gilt der Publish-Job.
- **E2E-Zahl unverändert** (103 Spec-Dateien); der Cut fügt keine Spec hinzu,
  ändert aber drei (`connection-trees`, `focus-mode`, `tracelink-creation`).
- **Zwei vorbestehende, nicht CI-gewirete Skript-Tests** bleiben lokal rot
  (`test_license_notices.py`, `test_npm_lock_metadata.py` — fehlende
  Lizenz-Metadaten im Lockfile). Kein Gate dieses Cuts hängt daran; der
  Zustand ist seit `beta.8` unverändert.
- **Tooling-Lücke: der Codex-Snippet ist kein registrierter Carrier.**
  `scripts/bump_version.py` hat ihn nach dem Bump von #2425 nicht
  mitgeschrieben; `dist/test_full_regeneration.py` fing das ab. Bis der
  Snippet in die Render-Liste von `scripts/clients/render.py` (bzw.
  `VERSION_COUPLED`) aufgenommen ist, muss jeder Cut
  `python3 dist/codex/build_codex_package.py` nachziehen — sonst ist die
  `dist`-Suite rot. Empfehlung: eigener `fix(release)`-PR, der den Builder
  aus `render.py` aufruft, damit derselbe Fehler nicht wiederkehrt.
- **`test_claude_listen_hook.py` ist flaky.** Der Test
  `test_detached_worker_delivers_without_a_second_prompt` fiel in einem von
  zwei Suiten-Läufen über eine fehlende `listen-status.json` im
  `tmp_path` und war im Einzellauf 17/17 grün (Timing des abgesetzten
  Workers). Kein Bezug zu diesem Cut, aber bei der Bewertung „grün" zu
  bedenken.

## 9. Nächste Schritte (nach diesem Cut)

1. Release-Branch committen (ohne Tag/Push): `chore(release): prepare
   1.9.0-beta.12`.
2. CI auf dem Release-Branch abwarten; bei Grün den Branch nach `main`
   mergen.
3. `git tag v1.9.0-beta.12` auf den Merge-Commit setzen und pushen — das
   startet `docker-publish.yml` (Staging-Approval) und
   `android-release.yml` (Release-Environment-Approval).
4. Nach dem Publish: `scripts/release_digests.py resolve --version
   1.9.0-beta.12`, damit Pins und `unpublished_version` dem publizierten
   Stand folgen (Präzedenz PR #2327).
5. GitHub-Pre-Release `v1.9.0-beta.12` (nicht `latest`) mit den Notizen aus
   `CHANGELOG.md`.
6. Follow-up `fix(release)`: `dist/codex/build_codex_package.py` in den
   Render-Schritt von `scripts/bump_version.py` aufnehmen (bzw. den Snippet in
   `VERSION_COUPLED` registrieren), damit der Carrier nicht wieder veraltet.
7. Follow-up: `test_claude_listen_hook.py` gegen den Timing-Flake härten.

---

*Erstellt durch den `release`-Agenten am 2026-12-13. Interne Doku (Deutsch),
keine Secrets. Gemessen: Bump-/Client-Gates, Compose-Syntax, Doc-Count-Drift,
`git diff --check`, lokaler Release-Build, CI-Lauf `49082448984`. Kein
Commit/Tag/Push durch den Bericht; die Image-Digests sind bewusst nicht
erfunden, sondern folgen dem Publish-Schritt.*
