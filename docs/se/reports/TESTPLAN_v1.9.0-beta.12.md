---
type: VV-DOC
scope: testplan-v1-9-0-beta-12
status: draft
date: 2026-12-13
author_agent: release
---
# Testplan v1.9.0-beta.12

> **Geltungsbereich: interner Beta-Cut.** Keine Produktions-, Staging- oder
> QA-Freigabe. **Dieser Cut führt keinen eigenen Vollsuite-Lauf durch** — die
> Evidenz ist der grüne CI-Lauf `49082448984` auf dem Basis-Commit
> `6060b12ca` (dem `main`-Stand, auf dem der Release-Branch aufsetzt) plus die
> lokal ausgeführten Release-Gates. Angekreuzt ist nur, was tatsächlich lief;
> alles andere bleibt leer und ist in Abschnitt 6 begründet.

## 1. Prüfgegenstand

Delta `v1.9.0-beta.11` (`fec9953`, 2026-12-08) → `6060b12ca` (2026-12-13):
177 Commits, 62 PR-Merges (11 davon Dependabot), 503 Dateien,
+33.020/−4.333 Zeilen, **8 neue Migrationen**.

Prüfschwerpunkte dieses Cuts (Details: `RELEASE_v1.9.0-beta.12.md` §3):

| Schwerpunkt | Risiko, das der Test adressiert |
|---|---|
| `TestPlan` als neues Artefakt (#2329) | RLS-Isolation, Workflow-Gates, Link-Paare, Baseline-Rollback, MCP-Vertrag |
| Planungsattribute (#2330) | Datenmigration in bestehende Definitionen, kein Modellbruch |
| Coverage-Ziel/Ampel (#2331) | eine Ableitung für REST **und** MCP, keine 0 %-Fehldeutung |
| `page`/`page_size` (#2361) | ein Vertrag über alle paginierten Endpunkte |
| Attribute-Write (#2332) | Definition und Schreibpfad widersprechen sich nicht mehr |
| TestCase-Link (#2351) | Ungültiges Ziel schreibt nichts statt 201 ohne Link |
| CORS (#2339) | Start-Gate statt inerter Konfiguration |
| `reactivate` (#2421) | Item-Permission auf dem Restore-Pfad |
| V-Modell-Linkpaare (#2349) | Backfill-Migration ohne Katalog-Drift |
| Audit-Batches | keine stille Fehlerpfade, keine Layer-Bypässe |

### 1.1 Nicht im Scope

- Ein separater Vollsuite-Lauf auf dem Release-Branch (Abschnitt 6.1)
- Eine visuelle/UX-Abnahme des `TestPlan`-Artefakts (es gibt keine UI)
- Upgrade-Probe der acht Migrationen auf einer Produktionskopie (Abschnitt 6.2)
- Image-Digest-/Provenance-Nachweis (folgt dem Publish, Abschnitt 6.4)

## 2. Relevante Suiten

| Suite | Kommando | Was sie in diesem Cut abdeckt |
|---|---|---|
| Backend-Matrix (pytest, 4 Sets) | `make test-backend` (isoliert), schnell: `--reuse-db`; CI-Jobs `backend-test (set-1-core … set-4-features)` | TestPlan-Service/-Views/-Tools, Attribute-Write- und Page-Semantik, Coverage-Ampel, V-Modell-Paare, CORS, Timeout-Budget, DB-Timeout-Envelope, Reactivate-Guard, Audit-Batches. MCP-Set zusätzlich: Delete-Parität, `-32602`, Read-only-Klassifikation |
| Frontend (Vitest) | `make test-frontend` | Coverage-Badge/-Summary, Prompt-Provenance, Architecture-Create, Requirement-Picker, Workspace-List-Cache, `useAllowedTransitions`, Fehler-Extraktion, nginx-API-Fehlerpolitik |
| E2E (Playwright, 7 Shards) | `npm run test:e2e` in `e2e/`; CI `E2E gate (1–7)` | `focus-mode`, `connection-trees`, `tracelink-creation` (geändert), Drag-Allocate-Determinismus (#2326), Workspace-Pin vs. Listen-Cache |
| Drift-Gates | `pytest scripts/tests/test_doc_number_drift.py`, `test_feature_catalog_drift.py`, `test_tool_manifest_drift.py`, `scripts/clients/render.py --check`, `scripts/check_plugin_packages.py` | Zählungen, Feature-Katalog, 375/51-Manifest, Client-Artefakte nach dem Bump |
| Dependency Audit | CI-Job `Dependency Audit` (`npm audit --audit-level=high` + `pip-audit --strict`) | 11 Dependabot-Merges (anthropic, cryptography, honcho-ai, pyotp, pypdf, eslint, prettier, promptfoo, react-router-dom, dagre, `@codemirror/commands`, setup-node) |
| Repo-Gates | CI-Job `Agent Templates & Distribution`, `Release gate wiring` | Publish-Environment-Preflight, `SHA256SUMS`-Integrität, Android-Gate-Form, Client-Paket-Parität |

## 3. Neue Tests dieses Cuts

34 neue Backend-Testdateien, 11 neue Frontend-Testdateien, 0 neue E2E-Specs
(drei bestehende geändert).

### 3.1 TestPlan (#2329)

- `backend/application/tests/test_test_plan_service.py` — CRUD, Workflow,
  Freeze bei Freigabe, Outdate/Reactivate
- `backend/rest_api/tests/test_test_plan_views.py` — `/api/v1/test-plans/`,
  unbekannte Felder, Workspace-Fence
- `backend/mcp_server/tests/test_test_plan_tool_group.py` — die 7
  `test_plan.*`-Tools
- `backend/link_types/tests/test_test_plan_link_types_2329.py` — die
  `references`-Paare in beide Richtungen
- `backend/workflow/tests/test_test_plan_workflow_presets.py`,
  `test_seed_test_plan_workflow_definitions_migration.py` — Preset
  `test_plan_default` und seine Seed-Migration
- `backend/application/tests/test_test_plan_event_migration.py` — die
  Event-Type-Erweiterung
- `backend/persistence/tests/…` via `0163_test_plan_rls_policy` — RLS-Policy

### 3.2 API-Verträge

- `rest_api/tests/test_attribute_write_contract_2332.py` — flache
  Extended-Felder, `actor`-Wire-Form, feldgenaue 400
- `rest_api/tests/test_page_size_semantics_2361.py` — paginierte vs.
  nicht-paginierte Endpunkte, Clamp, `page=0`, OpenAPI-Parameter
- `rest_api/tests/test_ai_derivation_openapi_2335.py` — Schema ↔ Laufzeit
- `reqogniloom/tests/test_overload_response_2359.py`,
  `rest_api/tests/test_db_timeout_envelope_2343.py` — 503-Envelope
- `rest_api/tests/test_openapi_caching_2358.py` — ETag/`If-None-Match`/gzip
- `reqogniloom/tests/test_openapi_metadata_version.py` — `info.version`
  (AUD-031)

### 3.3 Traceability & Coverage

- `traceability/tests/test_coverage_status_2331.py` — `ok`/`warn`/`critical`,
  Workspace-Schwelle vs. Default, leere Workspace = `ok`
- `traceability/tests/test_vmodel_link_pairs_2349.py`,
  `link_types/tests/test_backfill_vmodel_pairs_2349.py`,
  `rest_api/tests/test_tracelink_openapi_matrix_2349.py` — Vorwärts-Paare und
  ihr Backfill

### 3.4 Security / AuthZ / Primitives

- `reqogniloom/tests/test_cors_2339.py` — Header tatsächlich gesetzt,
  `*`/`null`/Pfad brechen den Start ab
- `auth_tenancy/tests/test_admin_gates.py`,
  `test_rest_primitive_helpers.py` — konsolidierte Gates (AUD-013/-014)
- `persistence/tests/test_identifiers.py`, `test_tenant_scoped.py` —
  UUID-/Tenant-Primitiven (AUD-015/-017)
- `rest_api/tests/test_reactivate_item_permission_guard.py`,
  `mcp_server/tests/test_reactivate_item_permission_guard.py` — Restore-Pfad
- `mcp_server/tests/test_delete_tool_parity_2334.py` — Delete-Parität + Alias

### 3.5 Migrationen

- `attribute_definitions/tests/test_migration_0014_planning_attributes.py`
- `icd/tests/test_icd_interface_type_2352.py`,
  `rest_api/tests/test_icd_interface_type_2352_views.py`
- `workflow/tests/…` (TestPlan-Seed, s. o.)

### 3.6 Frontend

- `test/CoverageStatusBadge.test.tsx`, `test/useCoverageSummary.test.tsx`
- `components/WorkspaceSettings/PromptSourceBadge.test.tsx`
- `components/ArchitectureEditors/use-architecture-create.test.tsx`
- `utils/workspaceListCache.test.ts`, `context/WorkspaceTreeStateContext.test.tsx`
- `hooks/use-allowed-transitions.test.ts`, `api/errors.test.ts`,
  `api/tracelinks.test.ts`, `queries/attributeDefinitions.test.ts`
- `test/nginx-api-error-policy.test.ts`

## 4. Vorbedingungen für einen Nachlauf

```
make up
curl -s http://127.0.0.1:8001/health/live      # 200
curl -s http://127.0.0.1:8001/health/ready     # 200
docker compose -f deploy/docker-compose.yml --project-directory . exec -T backend python manage.py migrate
python3 scripts/generate_doc_counts.py          # SSOT für die Zählungen
```

Der MCP-Katalog muss 375 Tools in 51 Gruppen melden
(`docs/agent-templates/tool-manifest.json`, Drift-Gate
`backend/mcp_server/tests/test_tool_manifest_drift.py`).

## 5. Abnahme-Checkliste

- [x] Carrier gesetzt: `VERSION` = `1.9.0-beta.12`; 16 Carrier + 2
      gerenderte Client-Artefakte, Diff ausschließlich Versionsstrings +
      `unpublished_version`
- [x] Carrier-Ratchet: `scripts/check_plugin_packages.py --expect-version
      1.9.0-beta.12` → OK (12 Sources, 13 Versionsorte)
- [x] Client-Artefakte: `scripts/clients/render.py --check` → 20 Artefakte OK
- [x] Compose-Syntax: `yaml.safe_load(deploy/docker-compose.yml)` → OK
- [x] Doc-Count-Drift: `pytest scripts/tests/test_doc_number_drift.py -q` →
      PASS
- [x] `git diff --check` → PASS
- [x] Repo-Gate-Suite (CI-Job „Agent Templates & Distribution", exakte
      Kommandoliste aus `ci.yml`) → **449 passed**; der Codex-Snippet wurde
      nach dem dort gemeldeten Stale-Befund mit
      `python3 dist/codex/build_codex_package.py` neu erzeugt (kein
      Hand-Edit), danach `dist/test_full_regeneration.py` grün
- [x] Release-Build: `bash scripts/build.sh` → siehe
      `RELEASE_v1.9.0-beta.12.md` §7.1
- [x] `CHANGELOG.md` enthält `## [1.9.0-beta.12] — 2026-12-13` mit
      Added/Changed/Fixed, `[Unreleased]` wieder leer
- [x] Drei Breaking-Punkte markiert (`linked_requirement_id`, CORS-Start-Gate,
      `page_size`)
- [x] Release- und Testplan-Bericht liegen unter `docs/se/reports/`
- [x] CI-Basis belegt: Run `49082448984` (`6060b12ca`) success, inkl.
      4 Backend-Sets, Frontend, 7 E2E-Shards, Secret Scan, Dependency Audit
- [ ] Eigener Vollsuite-Lauf auf dem Release-Branch — *nicht gelaufen; die
      CI-Basis ist `main`, der Branch ändert keinen Code (Abschnitt 6.1)*
- [ ] Upgrade-Probe der 8 Migrationen auf einer DB-Kopie — *offen
      (Abschnitt 6.2)*
- [ ] `TestPlan`-UI-Abnahme — *entfällt, es gibt keine UI*
- [ ] Image-Digest-/SBOM-Nachweis — *folgt dem Publish (Abschnitt 6.4)*

## 6. Bekannte Grenzen

### 6.1 Kein eigener Suite-Lauf auf dem Branch

Der Release-Branch fügt gegenüber `6060b12ca` nur Versionsstrings und drei
Dokumente hinzu (`CHANGELOG.md`, dieser Bericht, der Release-Bericht). Ein
Vollsuite-Lauf würde denselben Code prüfen wie die CI auf `main`; er ist
deshalb nicht dupliziert. Wer den Branch dennoch absichern will, fährt
`make test-backend`, `make test-frontend` und `npm run test:e2e`.

### 6.2 Migrationen sind ungetestet gegen Bestandsdaten

Acht Migrationen sind neu. Die Unit-/Migrations-Tests decken Struktur und
Idempotenz, **nicht** eine echte Bestandsdatenbank. Vor einem Rollout auf
einer Kopie prüfen:

1. `TestPlan`: Tabelle + FORCE-RLS-Policy vorhanden, Tenant-Isolation in
   beiden Richtungen.
2. `link_types 0016/0017`: `allowed_pairs` vor/nach vergleichen,
   Zeilenzahl unverändert, nur `is_customized=False` angefasst, zweiter Lauf
   ohne Änderung.
3. `attribute_definitions 0014`: Planungsattribute in globalen **und**
   Workspace-Definitionen vorhanden, bestehende Werte unberührt.
4. `icd 0016`: bestehende `interface_type`-Werte bleiben lesbar (jetzt Text,
   128 Zeichen).
5. Reverse (`migrate <app> <vorherige>`) auf der Kopie prüfen, bevor
   irgendetwas Produktives angefasst wird.

### 6.3 Die CORS-Validierung ist ein Start-Gate, kein Test-Gate

`test_cors_2339.py` belegt, dass `*`, `null` und Pfad-Einträge den Start
abbrechen. Das heißt: eine bestehende `.env`, die bisher „funktioniert“ hat,
kann nach dem Upgrade den Container nicht starten. Das ist gewollt
(fail-closed), muss aber im Rollout eingeplant sein.

### 6.4 Kein Image-/Digest-Nachweis in diesem Cut

Der lokale Build erzeugt Images mit `APP_VERSION=1.9.0-beta.12` und
`GIT_COMMIT_SHA=6060b12ca` (Basis-Commit, gebaut vor dem Release-Commit).
Verbindliche Digests, SBOM und Provenance liefert erst
`.github/workflows/docker-publish.yml` nach Staging-Approval; der Resolve-
Schritt (`scripts/release_digests.py`) folgt danach.

### 6.5 E2E-Zählung unverändert

103 Spec-Dateien vor und nach dem Cut. Der Cut ändert drei Specs
(`connection-trees`, `focus-mode`, `tracelink-creation`) und pinnt den
Workspace-Cache im Init-Skript; die E2E-Abdeckung wächst damit nicht, sie
wird nur stabiler.

### 6.6 Der Codex-Snippet ist (noch) kein registrierter Carrier

Der Bump-Lauf meldete „20 Artefakte, 18 unverändert", ließ
`dist/codex/config.toml.snippet` aber veraltet, weil `#2425` ihn eingeführt
hat, ohne ihn in die Render-Liste von `scripts/clients/render.py` bzw. in
`VERSION_COUPLED` aufzunehmen. `dist/test_full_regeneration.py` fängt das ab;
der Snippet wurde mit `python3 dist/codex/build_codex_package.py` neu
erzeugt. Bis zum Tooling-Fix muss jeder Cut diesen Builder nachziehen — sonst
ist die `dist`-Suite rot, obwohl mit den Carriern alles stimmt.

### 6.7 `test_claude_listen_hook.py` ist flaky

`test_detached_worker_delivers_without_a_second_prompt` fiel in einem von
zwei Läufen der Repo-Gate-Suite (fehlende `listen-status.json` im
`tmp_path`) und war im Einzellauf 17/17 grün — ein Timing-Flake des
abgesetzten Workers, ohne Bezug zu diesem Cut. Ein einzelner grüner Lauf
dieser Datei ist kein belastbarer Nachweis; für CI zählt der Job-Status.

## 7. Freigabe-Urteil

Beta-tauglich im Sinne eines Feature- und Härtungs-Cuts: die CI-Basis ist
vollständig grün (inklusive sieben E2E-Shards), die Release-Gates des Bumps
sind lokal grün, der Build läuft, und die drei Breaking-Punkte sind benannt
und migriert. **Nicht** abgedeckt: ein eigener Vollsuite-Lauf auf dem Branch,
die Upgrade-Probe der acht Migrationen gegen Bestandsdaten, eine UI-Abnahme
von `TestPlan` (existiert nicht) und der Image-Digest-Nachweis. Keine
Produktions-, Staging- oder QA-Freigabe.

---

*Erstellt durch den `release`-Agenten am 2026-12-13. Interne Doku (Deutsch),
keine Secrets. Keine erfundenen Häkchen und keine erfundenen Pass-Zahlen:
jedes **[x]** ist auf einen lokal ausgeführten Befehl oder den CI-Lauf
`49082448984` zurückführbar; Zahlen zu Testdateien stammen aus
`scripts/generate_doc_counts.py`, alles Übrige ist als „nicht gelaufen“
geführt. Kein Commit/Tag/Push durch den Autor.*
