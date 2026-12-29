# ReqogniLoom

## Projekt

**Name:** ReqogniLoom
**Präfix:** ReqLo
**Plattform:** Django 6.1+ (Backend) + React 19 + TypeScript 5.5+ (Frontend) + PostgreSQL 16 via pgvector/pgvector:pg16 (Django ORM + pgvector) + Redis 8 (Cache/Celery-Broker) + Celery 5.6+ (Async) + Docker Compose (9 Default-Services: postgres, postgres-backup, redis, backend, llm-preflight, migrate, celery, celery-beat, frontend; optionale Profile: honcho (+5 Services), qdrant (+1 Service))
**Beschreibung:** AI-natives Requirements- und Test-Management-Tool mit MBSE-kompatibler Artefakt-Zerlegung, REST API + nativem MCP Server (52 Tool-Gruppen-Präfixe, 380 Tools), LLM-Adapter (Anthropic/OpenAI/Ollama/Azure/opencode_go/mock), Multi-Tenancy mit Row-Level-Isolation, 20 built-in Trace-Link-Typen (tenant-extensibler Katalog), Baselines (3 Scopes) mit Feld-Diff, AI-Long-Term-Memory (pgvector; optional Honcho/Qdrant), 3 Rigor-Presets (minimal/standard/extended) und i18n (DE/EN). Generiertes Funktionsinventar in docs/FEATURE_CATALOG.md (aus den Registries erzeugt, CI-drift-gated, dient Agenten als Beleg für jede Funktion; neu erzeugen mit `python3 scripts/generate_feature_catalog.py --write`).

> Struktur: siehe Verzeichnisstruktur im Repo (`ls`/`find`); deklarativ: `.meta-config/project.yaml` → `variables.PROJECT_STRUCTURE`.

**Verzeichnisstruktur:**
```
backend/             # Django REST API (20 Apps in REQFLOW_APPS)
                     #   Layer 0: persistence, auth_tenancy, presets, audit
                     #   Layer 1: llm_adapter, traceability, workflow, link_types, attribute_definitions, baseline
                     #   Layer 2: application (109 *_service.py)
                     #   Layer 3: rest_api, mcp_server
                     #   Ext: diagram, icd, context_graph, memory, se_metrics, resilience, admin_ops
backend/reqogniloom/ # Django-Projekt (settings.py, urls.py, wsgi.py, asgi.py, version.py, health.py)
frontend/            # React 19 + TS 5.5+ SPA (Vite 8, Vitest 5, ESLint 10)
                     #   src/api/  src/components/  src/config/  src/constants/  src/context/
                     #   src/hooks/  src/i18n/  src/queries/  src/styles/  src/types/  src/utils/
e2e/                 # Playwright/Chromium E2E-Tests (106 Spec-Dateien, 4 CI-Shards)
docs/                # Anforderungen, Architektur, SE-Kaskade (docs/se/), Pläne (docs/plans/, docs/superpowers/), Konzepte, Release-Reports, Funktionskatalog (FEATURE_CATALOG.md, generiert)
deploy/              # Deployment: docker-compose.yml (Basis), .override.yml (Dev), .minimal.yml, .env, README.md
testing/             # docker-compose.test.yml (Standalone-Test-Stack, kein Overlay, kein Deployment-File)
scripts/             # build.sh, bump_version.py, setup.sh, check-version-drift.sh, check_plugin_packages.py, enable_pgvector.sh, extract_theme_tokens.py, generate_traceability_matrix.py, clients/ (Client-Installer) + pytest-Dateien
.meta-config/        # agent-meta Konfiguration (project.yaml)
.agent-meta/         # agent-meta Submodul (Templates, Scripts, Schemas)

```

> Runtime & Abhängigkeiten: siehe Projekt-Manifest (`pyproject.toml` / `requirements.txt` / `package.json` / `manifest.json`).

**Entry-Point:** `backend/manage.py                  — Django Management (migrate, seed_demo, runserver, shell, check, export_tool_manifest, …)
backend/application/self_init.py   — post_migrate-Bootstrap (Admin/Tenant/Workspace auf leerer DB)
backend/reqogniloom/settings.py    — Settings-Entry (DRF, JWT/Cookie-Auth, Celery, Apps)
backend/reqogniloom/urls.py        — URL-Routing (/health/, /api/v1/, /mcp/, /api/v1/mcp/ [deprecated Alias], /api/schema/, /admin/)
backend/reqogniloom/version.py     — Build-/Version-Metadaten (GET /api/v1/version/)
frontend/src/index.tsx             — React Entry-Point (ReactDOM)
frontend/src/App.tsx               — Root-Component (Provider, Router)
frontend/src/api/client.ts         — API-Client (Cookie-Auth, CSRF, Silent-Refresh)
e2e/playwright.config.ts           — Playwright-Konfiguration (Chromium, 4 Shards)
scripts/build.sh                   — Release-Build mit APP_VERSION/GIT_COMMIT_SHA/BUILD_TIME`

**Besondere Patterns:**
- Django REST Framework (DRF): 31 ViewSets über 36 Router-Registrierungen plus explizite APIView-Routen
- MCP-Server (JSON-RPC 2.0) mit 52 Tool-Gruppen-Präfixen und 380 Tools (kanonisches Manifest:
  docs/agent-templates/tool-manifest.json, Drift-Gate: backend/mcp_server/tests/test_tool_manifest_drift.py);
  kanonischer Pfad /mcp/, /api/v1/mcp/ nur noch deprecated Alias
- Funktionskatalog docs/FEATURE_CATALOG.md: generiertes Inventar (UI-Routen, Entities, REST-Pfade,
  MCP-Tools), die Nachschlage-Quelle, um jede Funktion ohne Prosa zu verifizieren; neu erzeugen mit
  scripts/generate_feature_catalog.py --write, Drift-Gate: scripts/tests/test_feature_catalog_drift.py
  (--check ist Byte-Gleichheit) im CI-Job agent-templates-test
- drf-spectacular für OpenAPI 3.0 (Schema, Swagger-UI, ReDoc)
- Single-Entry-Point Pattern (ADR-01): Layer 2 application/ ist die einzige Domain-Fassade (109 *_service.py)
- TenantContext als Thread-Local Singleton + Row-Level-Security (ADR-03)
- Configurable Rigor (ADR-04): 3 Presets (minimal/standard/extended) mit gleichem Datenmodell
- LLM-Provider-Abstraktion (ADR-02): Capability-Interface mit graceful degradation
  (anthropic, openai, ollama, azure, opencode_go, mock)
- 20 built-in Trace-Link-Typen mit Richtungs-/allowed_pairs-Konvention und Suspect-Propagation;
  tenant-extensibler Katalog (backend/link_types/builtin.py, Workspace-Link-Typ-Definitionen)
- Baselines mit 3 Scopes (Document, Project, Global) in einer Entität (ADR-07), Feld-Diff + Rollback
- Client-Publikation (npm, Claude-Marketplace, MCP-Registry, Client-Release-Artefakte): vier
  `workflow_dispatch`-Workflows hinter demselben fail-closed `required_reviewers`-Preflight auf
  `environment: release`; `release-client-artifacts.yml` liefert `SHA256SUMS` über die vier
  Client-Tarballs mit. Bewusst manuell (`enable_publish=false`), siehe BUILD_SYSTEM_NOTES.
  Drift-Gates: scripts/tests/test_publish_environment_gates.py,
  scripts/tests/test_client_release_integrity.py
- CI-Workflow-Namenskonvention: jeder Workflow trägt im Top-Level-`name:` einen
  Kategorie-Präfix `Kategorie - Was` (ASCII-Bindestrich, genau ein Leerzeichen, kein
  doppeltes Wort im Namen — `Release - Android Release APK` ist der Fehlerfall, den die
  Regel verhindert). Fünf Kategorien und ihre Bedeutung: `Check` = validiert und
  blockiert, liefert nichts aus (CI, E2E, Drift-Gates); `Release` = tag-getrieben,
  liefert bei einem Tag-Push automatisch Artefakte aus (Docker-Images, Android-APK);
  `Publish` = ausschließlich manuell per `workflow_dispatch`, liefert an externe
  Stores (npm, Claude-Marketplace, MCP-Registry, Client-Artefakte); `Ops` =
  Deploy/Promotion/Monitoring einer laufenden Umgebung; `Docs` = Doku-Publikation.
  `Release` heißt tag-getrieben und ist deshalb die Kategorie der Workflows mit einer
  Deployment-Freigabe (`staging`/`release`-Environment); ein `Release`-Workflow ohne
  `tags:`-Filter ist ein Namensfehler — genau deshalb ist
  `release-client-artifacts.yml` (nur `workflow_dispatch`) ein `Publish`-Workflow.
  Der Präfix betrifft NUR das Top-Level-`name:` —
  Job-`name:`s sind die Required Status Checks der Branch Protection (`lint`,
  `frontend-test`, `Secret Scan (gitleaks 8.30.1)`, `Prompt Regression (promptfoo,
  echo)`, `Dependency Audit (npm + pip-audit)`) und werden nicht umbenannt.
  Drift-Gate: scripts/tests/test_workflow_naming.py (CI-Job agent-templates-test).
- Release-Namenskonvention (GitHub-Releases): Release-Titel == Tag exakt (`{tag}`,
  z. B. `v1.9.0-beta.15`); Tag-Format `v<semver>`, das `v` existiert nur im Tag
  (`VERSION` trägt keins). Suffixe `alpha`/`beta`/`rc` müssen als Pre-Release
  veröffentlicht werden, stabile Releases nicht. Deklarative Quelle:
  `conventions.release.github_release` in `.meta-config/project.yaml` (Suffix-Liste
  dort; hier nicht dupliziert). Bekannte, bewusst NICHT rückwirkend korrigierte
  Abweichungen (bleiben als Record): `v1.9.0-beta.8` mit Titel `1.9.0-beta.8`
  (fehlendes `v`) und `v1.9.0-beta.11` ohne Pre-Release-Flag, obwohl `beta` gelistet
  ist. Bekannte Enforcement-Lücke: `.github/workflows/android-release.yml` und
  `.github/workflows/release-client-artifacts.yml` wenden die Konvention nur im
  `gh release create`-Zweig an (wenn noch kein Release existiert) und hartkodieren
  dort einen dekorierten Titel (`ReqogniLoom ${TAG}`) bzw. setzen kein
  `--prerelease` — die Konvention ist damit dokumentiert, aber NICHT durchgesetzt;
  ein künftiger Fix gehört in diese Workflows plus einen Guard.
- Konfigurierbare State-Machines pro Workspace (ADR-06)
- Resilience-Decorators (Retry, Circuit-Breaker, Timeout) auf Service-Ebene
- Context-Graph als abgeleiteter Soft-Edge-Layer (Issue #377)
- AI-Long-Term-Memory: MemoryEntry pro Workspace/Tenant, Embeddings via pgvector
  (optional Honcho/Qdrant), Digest/Search/Ask-Endpoints
- Audit-Log auf Operationsebene inkl. Finding-Waivern
- Item-Level-Permissions (read/write/none) werden an JEDEM Write-/Transition-Seam
  durchgesetzt (`_assert_item_write_permission`: ArtifactLifecycleService.apply_transition,
  WorkflowFacade.transition, workflow.services.outdate sowie Update/Delete von
  StakeholderNeed/Document/WorkItem) — Statuswechsel umgeht eine `none`-Regel nicht
- Artifact-Table (ArtifactTableView, Saved Views, Table-View-State) deckt 10 Typen ab,
  inkl. ChangeRequest und TestPlan (TABLE_ITEM_TYPES in application/table_filter_dsl.py)
- Installer schreiben Secret-Configs (Antigravity `mcp_config.json`) und deren Backups
  ausschließlich mit Modus 0600
- Jeder Fabrik-Prompt-Slot muss `validate_prompt_template_static` bestehen (30/30 valide;
  Gate: backend/application/tests/test_prompt_slots_registry.py)
- DOMAIN_MODEL.md listet die 20 echten Link-Typen; Drift-Gate gegen BUILTIN_LINK_TYPES
  (scripts/tests/test_client_plugin_parity.py)
- Dialoge sind während laufender Mutationen vollständig nicht-dismissible
  (`dismissible={!isSaving}` in den Dialog-Primitives)
- V-Modell-Traceability L0-L4 (Stakeholder Needs → System Req → Subsystems → Components → Presentation)

## Code-Konventionen

- Python (PEP 8, Typings, Docstrings für public API) - TypeScript (ESLint 10, Prettier, strict mode, functional Components + Hooks) - Django-Layer: Models (persistence/) ↔ Services (application/) ↔ Views/Serializers (rest_api/) - React-Layer: api/ (Wrapper) ↔ context/ (State) ↔ components/ (UI) ↔ i18n/ (Labels) - Imports-Reihenfolge: Standard Library → Third-Party → Local (PEP 8) - Keine wildcard imports (from x import *) - Keine direkten Model-Queries in DRF-Views (immer via Serializer + Service) - data-testid auf allen interaktiven UI-Elementen (E2E-Pflicht für Playwright) - CSS Custom Properties aus styles/tokens.css (keine hardcodierten Farben/Größen) - Commits: Conventional Commits Format (feat(REQ-xxx): ..., fix: ..., chore: ...) - Branch-Policy: feat/, fix/, chore/ (NIE direkt auf main) - Requirements-IDs: REQ-L0-*, REQ-L1-*, REQ-L2-*, REQ-L3-* (siehe docs/se/traceability-matrix.md) 

## Build & Development

```bash
# Build
make build

# Tests
make test-backend (isolierter Test-Stack, schnelle Läufe zusätzlich mit --reuse-db) + make test-frontend

# Dev-Stack starten
make up

# Nach Änderungen neu laden
make up (recreated Container bei geänderter Config/Env; reines `docker compose restart` liest .env NICHT neu) oder Hot-Reload automatisch je nach Service
```

## Anforderungs-Kategorien

Kategorien für Anforderungen (`docs/REQUIREMENTS.md`):

- **Functional** — Features, User Stories, CRUD auf Requirements/Architecture/TestCases/ADRs/Risks/Issues
- **Non-Functional** — Performance, Sicherheit, Skalierbarkeit, Audit-Compliance, Multi-Tenancy
- **API** — REST API (/api/v1/, JWT-Auth, OpenAPI) und MCP Server (/mcp/ und /api/v1/mcp/, JSON-RPC 2.0, 52 Tool-Gruppen-Präfixe)
- **UI/UX** — Frontend (React 19 SPA), 46 Component-Bereiche, i18n (DE/EN), Barrierefreiheit
- **Data** — Generic Artifact Model, Multi-Tenancy via Row-Level-Security, Configurable Rigor
- **Integration** — Externe Systeme, CSV-Bulk-Import, PDF-Report-Export, ReqIF 1.2-Import/Export, LLM-Provider (Anthropic/OpenAI/Ollama/Azure/mock)
- **Test** — Test-Management, Test-Run-Protokollierung (4-Phasen-Lifecycle), Coverage-Tracking
- **Workflow** — Konfigurierbare State-Machines pro Workspace, Approval-Gates, Transition-Validierung
- **Baseline** — Snapshot, Feld-Level-Diff, 3 Scopes (Document/Project/Global)
- **Traceability** — 20 built-in Link-Typen (tenant-extensibler Katalog), Coverage-Aggregation, V-Modell L0-L4-Traceability
- **AI** — LLM-Provider-Abstraktion (6 Provider), Ableitung/Zerlegung, Validation, Consistency-Check, Long-Term-Memory (pgvector/Honcho/Qdrant)
- **Resilience** — Retry, Circuit-Breaker, Timeout-Decorators, async via Celery



## Commands

commands/0-external/ < commands/1-generic/ < commands/2-platform/ (spätere gewinnt); Kollision überschreibt Projektdatei mit Backup.

<!-- agent-meta:managed-begin -->
> **AI ROUTING:** Claude -> CLAUDE.md | Opencode, Gemini -> AGENTS.md
> **ENTRY:** `orchestrator`-Agent (für alle Dev-Tasks).
`agent-meta v2.0.0-beta.21` | DoD: `rapid-prototyping` | REQ-Trace: `false`



## Regeln

# Artefakt-Ausgabeorte (artifact-locations)

> Lazy-Regel — bei Bedarf per `Read` öffnen: `.gemini/skills bzw. .opencode/skills/artifact-locations/SKILL.md`.

Diese Regel ist die verbindliche Übersicht über die **23 Artefakt-Klassen** der
Matrix `artifact-locations` (Issue #1186). Die Matrix ist die einzige Wahrheits-
quelle für Ausgabeort, Modus, Naming und Git-Behandlung. Rollen schreiben
ausschließlich in die unten genannten Variablen — niemals in ein Pfad-Literal.
Konkrete, aufgelöste Werte liefert `python3 scripts/sync.py --status-artifacts --json`.

## Modus-Semantik

| Modus | Bedeutung |
|---|---|
| `files` | Ausgabe in das klassenbezogene Verzeichnis / die klassenbezogene Datei; das Ziel wird idempotent angelegt. |
| `inline` | Das Artefakt bleibt im Prompt / Chat — kein Datei-Ziel, kein Output-Datei-Versprechen. |
| `off` | Die Klasse ist deaktiviert; ein Schreibziel entfällt (bei Bedarf mit `fallback-parent` umleiten). |

## Klassen-Tabelle — 14 Nicht-SE + 9 SE

### Nicht-SE-Klassen (14)

| Klasse | Variable(n) | Zweck / kind |
|---|---|---|
| specs | `docs/specs` | Spezifikationen |
| plans | `docs/plans` | Implementierungspläne |
| concepts | `docs/concepts` | Konzepte |
| spikes | `docs/spikes` | Spikes |
| reviews | `docs/reviews` | Reviews (kind: code, concept, domain, copyedit, proofread, se) |
| audits | `docs/audits` | Audits (kind: security, dependency, a11y, lifecycle, prompt, ai-security) |
| analysis | `docs/analysis` | Analysen (kind: analysis, triage, perf, log, research, estimate, conclusion) |
| reports | `docs/reports` | Reports (kind: vv) |
| adr | `docs/adr` | Architecture Decision Records |
| traceability | `docs/traceability` | Traceability-Matrizen |
| runbooks | `docs/runbooks` | Runbooks |
| project-docs | `ARTIFACT_ARCHITECTURE_FILE`, `ARTIFACT_CODEBASE_OVERVIEW_FILE`, `ARTIFACT_REQUIREMENTS_FILE`, `ARTIFACT_ISSUE_LABELS_FILE` | Projekt-Dokumente (Datei-Set); konkrete Pfade via `--status-artifacts --json` |
| scratch | `.tmp` | Ephemere Zwischenstände (ignored) |
| state | `.meta-viz` | Ephemerer Zustand / Event-Log (ignored) |

### SE-Klassen (9)

Basis ist `SE` (Alias `SE_BASE_DIR`); `se-root` ist keine eigene
Klasse, sondern der Default der neun `path`-Felder.

| Klasse | Variable | Leaf-Muster |
|---|---|---|
| se-requirements | `SE` | L{level}_Requirements |
| se-architecture | `SE` | L{level}_Architecture |
| se-decomposition | `SE` | Architektur-Dekomposition |
| se-interfaces | `SE` | L{level}_Interfaces |
| se-implementation | `SE` | L{level}_Impl |
| se-testplan | `SE` | L{level}_TestPlan |
| se-validation | `SE` | L{level}_Validation |
| se-verification | `SE` | L{level}_Verification |
| se-decisions | `SE` | L{level}_Decisions |

SE-globale Reviews, Reports, ADR und Traceability sind keine eigenen Klassen,
sondern abgeleitete Projektionen von `SE`:
`SE/reviews`, `SE/reports`,
`SE/ADR`, `SE/traceability`.
`mode`, `git`, `naming`, `legacy[]` und `unmanaged[]` kommen ausschließlich aus
der Matrix — `unmanaged[]` ist keine Klasse.

## Rollen-Anleitung

- Niemals ein Pfad-Literal schreiben; immer die Variable der jeweiligen Klasse
  aus der Tabelle verwenden (`ARTIFACT_*_DIR` bzw. `ARTIFACT_*_FILE`).
- `mode: inline` ⇒ kein Output-Datei-Ziel erwähnen; `mode: off` ⇒ `fallback-parent`
  beachten; Roh-Evidenz verbleibt auf `.tmp` / `.tmp`.
- Naming folgt dem Token-Kanon der Matrix; Dateinamen erzeugt die Rolle, das
  Verzeichnis kommt aus der Variable.
- Legacy-Ablagen sind read-only und kein Default; der Default liegt unter
  `SE`.



# Branch-Guard

Verwende Feature-Branches (`feat/`, `fix/`, `chore/`). Keine Code-Änderungen direkt auf `main` oder `master`.

## Guard-Terminologie: Convention Boundary vs. Security Boundary

- **Convention boundary**: fail-closed gegen AKZIDENTIELLEN Missbrauch (Tippfehler, vergessene Bestätigungen, naive Automatisierung); kein Schutz gegen gezielten Bypass.
- **Security boundary**: fail-closed gegen einen DELIBERATEN Umgehungsversuch.

## Submodule-Pushes (`--recurse-submodules=on-demand|only`)

Bei `=on-demand`/`=only` prüft der DoD-Push-Check jedes Submodul gegen sein
eigenes Push-Ziel (#1051). Ein geschütztes **oder** unbestimmbares Ziel
blockiert (fail closed); die Meldung nennt Submodul, Ziel und Ausweg (ohne
`--recurse-submodules` pushen, dann auf einen Feature-Branch). Ohne
`.gitmodules` unverändert.

## Bekannte Grenzen

Erkennung per Tokenizer, kein Shell-Parser — Indirektion (`eval`, `$(...)`, `xargs`) bleibt unerkannt.
Nicht erkannt (#551/#592/#809): `eval "git commit ..."`, direkte Schreibzugriffe auf `.git/`, andere Git-Tools (`hub`, `gh repo ...`), `$(...)`/Backticks als Indirektion.
Das Destructive-Gate (#809) sieht nur direkte `rm`-Aufrufe (kein `find -delete`, `xargs rm`, Variablen-Pfade, Pfad-Traversal).
Der DoD-Push-Check (Worktree-Branch-Erkennung) nimmt den Branch aus dem effektiven Verzeichnis des Pushs (`-C`-Kette bzw. führendes `cd`, sonst Hook-cwd; Worktrees zählen). Nur ein FÜHRENDES `cd` wird aufgelöst; nicht auflösbare Ziele, `pushd`/`popd`, `--git-dir`/`--work-tree` und `GIT_DIR` bleiben fail-closed.
Gequoteter Text von Nicht-Git-Textkonsumenten (`gh ... --body "...git push..."`, `echo`, `printf`) gilt nicht als Push; Indirektion über `bash -c`/`eval`/`xargs` und `gh alias --shell` bleibt fail-closed bzw. bekannte Grenze.
Einstufung: Convention boundary (Akzident-Netz, kein Ersatz für Backups); Security-Eigenschaften nur für das Destructive-Gate und den DoD-Push-Check (fail-closed ohne `python3`, #595).

### Destructive-Gate: user-approval path (#1217, derzeit DEFAULT AUS)

Für genau zwei Löschoperationen (`git branch -D`, `git push --delete` / `git push :<ref>`) existiert ein `ask`-Pfad, der dem Menschen im Harness den unveränderten Befehl im nativen Bestätigungsdialog zeigt. Er ist **derzeit nicht aktiviert** (Konfigurationsschlüssel `orchestrator.destructive-ask.enabled`, Default `false`, plus Harness-Signal `AGENT_META_HARNESS_INTERACTIVE=1`); ein dokumentierter Live-Test steht noch aus (Spec OFFEN 1). Ausgeliefertes Verhalten bleibt damit `exit 2`.

- **Headless fail closed:** fehlt eines der beiden Signale (oder ist unklar), gilt unverändert `exit 2` — kein JSON, keine Freigabe.
- **Keine Fälschung:** Sentinel (`#agent-meta:agent=…`), `agent_id` und vom Modell geschriebener Text (`# approved …`) können weder `ask` auslösen noch eine Freigabe erzeugen. Nie `permissionDecision: "allow"` — die Zustimmung kommt ausschließlich vom Menschen im Harness.
- **Gate-Reihenfolge:** `ask` wird erst nach allen blockierenden Gates (Strict-/Mutations-Gate) emittiert; ein strengeres Verdikt gewinnt immer → `exit 2`.
- **`asked` ≠ Ausführung:** der Audit-Eintrag `decision=asked` belegt nur das Angebot eines Prompts, nicht dass der Befehl lief. `approved`/`denied` werden ohne belegtes Harness-Event nicht protokolliert.



# Commit-Konventionen

Verwende Conventional Commits (feat, fix, chore).
Beschreibungssprache: `Englisch`
Max 72 Zeichen in erster Zeile. Imperativ.
Format: `<type>: <beschreibung>` (Bsp: `feat: ...`)

Trailer: Die per `commit.trailers` (Projekt-Config) konfigurierten Trailer stehen wörtlich (verbatim, je Zeile genau einmal) im Footer der Commit-Message. Vorrang: expliziter Auftrag > Projekt-Config > Harness-Attribution (siehe `git`-Agent, Abschnitt Commit trailers).



# Sprachregeln

| Kontext | Sprache |
|---|---|
| User-Kommunikation | **Deutsch** |
| User-Input | **Deutsch** |
| Externe Doku | **Englisch** |
| Interne Doku | **Deutsch** |
| Code/Commits | **Englisch** |



# MCP Hard Prohibitions

> Kurzfassung der harten Tool-Verbote aktiver MCP-Server. Vollständige Tool-Listen und
> Hinweise: pro Provider in `.gemini/skills bzw. .opencode/skills` — jeweils `mcp-<server>/SKILL.md` (`use-lazy-rules.md`).

- **playwright:** `browser_run_code_unsafe`, `browser_evaluate`, `browser_file_upload`, `browser_handle_dialog` — absolut verboten.



# Repo-Containment („Gefängnis-Modus")

Repo-Containment ist AKTIV: Schreibzugriffe nur in Projekt-Wurzel und Zusatzwurzeln (unten); Scratch-Sink ist `.tmp/`.
Durchsetzung: PreToolUse-Hook = **Convention boundary** (keine Security Boundary, nur gegen akzidentellen Missbrauch; Convention boundary = fail-closed nur gegen akzidentellen Missbrauch, Security boundary = auch gegen deliberate Umgehung).
Zusatzwurzeln (#1415/#1593, ADR 0006): `scratchpad_dir` (Opt-out `allow-harness-scratchpad`) und `additionalDirectories` aus `extra-roots-sources` (nie repo-lokal/System-Temp/Zusatzwurzel) nur strikt unter System-Temp; Bash-Indirektion bleibt unbegrenzt.
Kerngrenzen: Indirektion (`eval`, `bash -c`, `xargs`, Interpreter, Variablen-Ziele) und exotische Redirections/`cd`-Ketten umgehen den Tokenizer; Symlink-/TOCTOU-Escape ist nur per `realpath` gemildert; MCP-/Nicht-Tool-Schreibpfade und Selbst-Deaktivierung des Guards durch den Agenten sind nicht abgedeckt; hook-lose Provider erhalten nur die Prompt-Konvention.



# Report-Contract

Für `analysis`/`audits`. Prüfung: `scripts/lib/consistency/report_content.py`;
Skelett: `templates/reports/analysis-report.template.md`.

- Kopf (≤20 Zeilen): `> Status: WIP|ABGESCHLOSSEN` (Aliase: `DRAFT`=WIP, `FINAL`=ABGESCHLOSSEN); erste gültige Zeile gewinnt, zwei Werte → `report.duplicate-status`.
- Pflichtsektion: `## Nicht geprüft`|`## Not verified`.
- Pending: `_(pending)_`, `TODO`, `TBD`, `_(wird nach Abschluss befüllt)_`; WIP/DRAFT still, final → `report.incomplete-final`.
- `report.completeness` (Kopf/Sektion fehlt): ERROR nur geändert, sonst WARNING; andere `report.*` immer WARNING.
- Zitate (opt-in `--check-citations`): `path:line`/`path:start-end` repo-relativ; Findings `report.citation-*`; nur Range-Plausibilität.



# SE-Kaskade: ADR-Standard

Verbindlicher MADR-Minimal-Standard für Architecture Decision Records in der
SE-Kaskade (Issue #339 B1). Normativ nur bei aktiver SE-Kaskade.

## Verzeichnis- und Namenskonvention

- Ablageort: `SE/ADR/ADR-NNN_kurztitel.md`
- `NNN` = 3-stellig, monoton steigend (ADR-001, ADR-002, …), niemals wiederverwendet.
- `kurztitel` = lowercase snake_case, ASCII, ohne Versions- oder Datumssuffix
  (Versionierung via Git, siehe Artefakt-Taxonomie).

## Frontmatter-Pflichtfelder

| Feld | Typ | Werte |
|------|-----|-------|
| `adr_id` | string | `ADR-NNN` |
| `title` | string | Kurztitel |
| `status` | enum | `proposed \| review \| accepted \| deprecated \| superseded` |
| `date` | date | ISO-8601 (`YYYY-MM-DD`) |
| `deciders` | array | Agenten-/Rollen-Namen, die entschieden haben |
| `affected_reqs` | array | REQ-IDs, die diese Entscheidung betreffen (mind. 1) |
| `superseded_by` | string | `ADR-NNN` — nur wenn `status: superseded` |

Schema: `schemas/se-adr.schema.json`.

## Body-Struktur (MADR-Minimal)

- `## Kontext` — Problem, Constraints, Treiber
- `## Alternativen` — **mindestens 2** Optionen mit Abwägung, inkl. rejected
- `## Entscheidung` — die gewählte Lösung, präzise und prüfbar
- `## Konsequenzen` — positive UND negative Folgen

## Lifecycle

```
proposed → review → accepted
                  → deprecated
                  → superseded (Referenz auf Nachfolge-ADR via superseded_by)
```

- `proposed` löst automatisch den Review-Trigger aus (`se-critic` prüft gegen
  Architekturgesetze und betroffene REQs).
- Nur `se-architect` ändert den Status; Statuswechsel werden in der ADR-Datei
  dokumentiert (Datum + Grund).
- Ein `superseded`-ADR bleibt erhalten (Audit-Trail) und verweist via
  `superseded_by` auf den Nachfolger.

## REQ ↔ ADR-Verlinkung

- Jedes ADR referenziert **mindestens eine** REQ-ID in `affected_reqs`.
- Jede REQ listet die sie betreffenden, noch nicht `accepted` ADRs im
  Frontmatter-Feld `open_adrs: []`.
- Beim Statuswechsel auf `accepted` (oder `deprecated`/`superseded`) entfernt
  `se-architect` die ADR-ID aus `open_adrs` aller `affected_reqs`; die
  Rückverfolgbarkeit bleibt über `affected_reqs` im ADR erhalten.
- Architektur-relevante REQs (`arch_impact: true`) ohne ADR-Bezug sind ein
  Kaskaden-Verstoß: `se-architect` legt für jeden `arch_trigger` einen ADR an
  oder referenziert den bestehenden.

## ADR-Template

```markdown
---
adr_id: ADR-NNN
title: "<kurztitel>"
status: proposed
date: <YYYY-MM-DD>
deciders: [se-architect, user]
affected_reqs: [REQ-L{n}-NNN]
superseded_by: null
---

# <Titel>

## Kontext
<Problem, Constraints, Treiber — Problem-Statement, keine Lösung>

## Alternativen
- <Option 1> — <Abwägung>
- <Option 2 (rejected)> — <Abwägung>

## Entscheidung
<Die gewählte Lösung, präzise und prüfbar formuliert.>

## Konsequenzen
- Positiv: <…>
- Negativ: <…>
```

## Verantwortlichkeit

- **Erstellen:** `se-architect` (bei `arch_impact: true` / `arch_trigger`, bei
  Architektur-Blockern aus V&V, bei Entscheidungen mit Wirkung über eine Zelle hinaus).
- **Review:** `se-critic` (Lifecycle `proposed → review`).
- **Impact-Prüfung:** `se-requirements` matcht neue REQs per Keyword gegen
  ADR-Titel und trägt Treffer in `open_adrs` ein (Bottom-Up, Issue #339 B6).



# SE-Kaskade: Artefakt-Taxonomie

Verbindliche Taxonomie, Trennregel und Output-Location-Regeln für alle SE-Artefakte
(Issue #339 B3/B4, Issue #334). Normativ nur bei aktiver SE-Kaskade.

## Verzeichnisstruktur

Basis-Verzeichnis: `SE` (aufgelöst aus der Artefakt-Matrix,
Issue #1186; kompatibler Alias `SE`). `docs/se/**` ist **Legacy**
(`legacy[]`), kein Default; der Wert aus `se_output.base_dir` wirkt nur noch,
wenn die Matrix deaktiviert ist (`enabled: false`).

```
SE/
├── ADR/                              ← flach: ADR-NNN_kurztitel.md
├── L0/                               ← flach: Stakeholder Needs (SN-*)
├── L1/
│   └── {Name}System/                 ← Postfix "System" Pflicht
│       ├── L1_{System}_Requirements.md
│       ├── L1_{System}_Architecture.md
│       ├── L2_architectural_decomposition_iter-N.md   ← Decomposition-Drafts
│       ├── L2_architectural_decomposition_clarifications_iter-N.md
│       ├── .se-state.yaml            ← cell-local State
│       └── L2/{SubSystem}System/     ← rekursiv verschachtelt
│           └── Components/{Id}Component/   ← Postfix "Component" Pflicht
├── VV/                               ← flach: systemweite V&V-Strategie (VV_Strategy.md)
├── reviews/                          ← flach: REVIEW_<YYYY-MM-DD>_<scope>.md
├── traceability/                     ← flach: TRACE_<scope>.md
└── reports/                          ← Status-, Audit- und Critic-Reports
    └── {System|Component}/           ← System-scoped Critic-Reports (Issue #334)
```

- System-Ordner enden IMMER auf `System`, Component-Ordner IMMER auf `Component`
  (eindeutige Zell-Identifikation ohne Tag-Ebene).
- `implementation/`-Subfolder existieren nur INNERHALB von Zellen, nie auf Root-Ebene.
- Cell-local `.se-state.yaml` pro Zelle (Resume ohne globale Locks).

## Datei-Naming

- Schema: `<TYPE>-<ID>_<kurztitel>.md` bzw. `L{N}_{FolderName}_{Artefakt}.md`
  (lowercase snake_case kurztitel, ASCII, keine Leerzeichen).
- **Versionsnummern im Dateinamen sind VERBOTEN** (`_v6`-Suffix ist die #339-Sünde).
  Versionierung ausschließlich via Git.
- Erlaubte Iterations-Marker NUR für Klärungs-/Decomposition-Dokumente: `_iter-N`.
  Review-Intermediate (`*.iter-N.md`, `*.critic.iter-N.md`, `*.critic.final.md`)
  neben Final-Artefakten sind verboten (Issue #334) — siehe unten.
- YAML-Frontmatter-Pflicht für alle SE-Dokumente, mindestens:
  `type`, `scope`, `status`, `date`, `author_agent`.
  `type` ∈ `ADR | REQ | REVIEW | TRACE | ARCH | VV-DOC | STRATEGY`.

## Output-Location-Regeln (Issue #334)

| Artefakt | Ablageort | Nie daneben |
|----------|-----------|-------------|
| Final-Artefakt (Requirements/Architecture) | Zelle: `L{N}_{FolderName}_{Requirements|Architecture}.md` (ohne Suffix) | Keine `.iter-N`/`.final`/`.critic.*`-Kopien |
| Review-Protokolle | `SE/reviews/REVIEW_<YYYY-MM-DD>_<scope>.md` | REQ-/ARCH-Dateien |
| Critic-Reports (Audit-Trail) | `SE/reports/{FolderName}/` | Zellen-Ordner |
| Traceability-Matrizen | `SE/traceability/TRACE_<scope>.md` | REQ-/ARCH-Dateien |
| Metriken/Zusammenfassungen | `SE/reports/` (zentral) | Jede REQ-/ARCH-Datei |
| V&V-Strategie-Dokumente | `SE/VV/` (flach, z. B. `VV_Strategy.md`) | REQ-/ARCH-Dateien |
| ADRs | `SE/ADR/ADR-NNN_kurztitel.md` | REQ-/ARCH-Dateien (nur `open_adrs`-Referenz) |

Ausnahme (Konzept §7-Zellen): Zell-lokale V&V-Step-Artefakte (`TestPlan`, `Validation`) dürfen im
`validation/`- bzw. `implementation/`-Subfolder **innerhalb** ihrer Zelle liegen — die flache
`VV/`-Ablage ist für systemweite Strategie-Dokumente. Beides nie in REQ-/ARCH-Dateien.

- Iterations-Zustand läuft über den A2A-Loop (Generator ⇄ Critic) und Review-Protokolle —
  nicht als Dateien neben Final-Artefakten. Optionales Iterations-History lebt im
  Critic-Endreport (Issue #334, Punkt 4), nicht in verstreuten Zwischendateien.
- Stale-Intermediate älterer Läufe (`*.iter-N.md`, `*.final.md`, `*.critic.*`) im
  Zellen-Ordner werden nach dem Final-Pass entfernt.

## L2-Trennregel (Issue #339 B4)

REQ-Dateien enthalten **NUR Anforderungen**: messbare Aussagen, Akzeptanzkriterien,
external interfaces, Verifikationsreferenzen, YAML-Frontmatter.

Erlaubte Struktur einer REQ-Datei: max. 1 H1 (Titel), 1× H2 `Beschreibung`,
N× H2 `Akzeptanzkriterien`, YAML-Frontmatter. Alles andere ist ein Taxonomie-Verstoß.

| Artefakt | Ablageort | Erlaubt in REQ-Datei? |
|----------|-----------|----------------------|
| Architecture-Decomposition | `L{N}_{System}_Architecture.md` (Zelle) | ❌ — nie inline |
| Implementation | `implementation/` innerhalb der Zelle | ❌ |
| Review-Befunde | `SE/reviews/` (nur `review_id`-Referenz) | ❌ — nie inline |
| Traceability-Matrizen | `SE/traceability/` | ❌ |
| Metrik-Tabellen/Zusammenfassungen | zentraler Report in `SE/reports/` | ❌ — redundant pro REQ-Datei verboten |
| V&V-Dokumente | `SE/VV/` | ❌ |
| ADR-Inhalte | `SE/ADR/` | ❌ — nur `open_adrs`-Referenz im Frontmatter |

## Geltungsbereich

Diese Taxonomie bindet alle Agenten, die SE-Artefakte erzeugen oder verschieben
(`se-requirements`, `se-component-requirements`, `se-architect`, `se-critic`,
`se-integration-and-test-manager`, `se-verifier`, `se-validator`, `se-developer` und Ableitungen). Beim Anlegen eines
neuen SE-Dokuments gilt: erst Taxonomie-Platz wählen, dann Datei schreiben — nie
umgekehrt.



# SE-Kaskade: Review-Lifecycle

Verbindlicher Review-Lifecycle mit Protokoll-Pflicht und RVW-Finding-IDs für die
SE-Kaskade (Issue #339 B5). Normativ nur bei aktiver SE-Kaskade.

## Lifecycle

```
Open ──► Review (Iteration N) ──► Response ──► Closed
            │                                  ▲
            └─► Iteration N+1 (Re-Review) ─────┘
```

- Jede Iteration ist ein eigener, nummerierter Review-Zyklus — keine
  statuslosen Ad-hoc-Reviews.
- `review_iteration` im REQ-Frontmatter wird mit jeder Iteration inkrementiert
  (monoton steigend, Startwert 0).

## IDs

- **Review-ID:** `RVW-YYYY-MM-DD-NNN` (NNN = 3-stellig, pro Tag monoton steigend).
- **Finding-ID:** `RVW-YYYY-MM-DD-NNN-<k>` (k = 2-stellig innerhalb des Protokolls,
  z. B. `RVW-2026-06-28-001-01`). Jeder Befund trägt eine stabile, referenzierbare ID.
- REQ-Dateien referenzieren Befunde ausschließlich über die Review-ID
  (`review_id:` im Frontmatter) — **nie inline** (siehe L2-Trennregel, B4).

## Review-Protokoll (Pflicht)

Jede Review-Iteration erzeugt ein Protokoll:

- Ablageort: `SE/reviews/REVIEW_<YYYY-MM-DD>_<scope>.md`
  (`scope` = REQ-ID oder Zell-/Systemname, lowercase).
- Frontmatter (Schema: `schemas/se-review.schema.json`):

```yaml
---
review_id: RVW-YYYY-MM-DD-NNN
target_req: REQ-L{n}-NNN
iteration: 1
status: open          # open | response | closed
date: YYYY-MM-DD
reviewer: se-critic
findings:
  - id: RVW-YYYY-MM-DD-NNN-01
    severity: major   # major | minor | info
    category: "<Kategorie, z. B. 'Akzeptanzkriterium unvollstaendig'>"
    description: "<Befund>"
    suggested_fix: "<Konkreter Fix-Vorschlag>"
---
```

- Protokoll-Status folgt dem Lifecycle: `open` (Befunde offen) → `response`
  (Generator hat reagiert) → `closed` (Befunde abgearbeitet).
- Befunde werden im Protokoll beschrieben, NICHT in REQ-Dateien kopiert.

## REQ-Frontmatter-Sync

Nach Abschluss einer Iteration aktualisiert `se-critic` die betroffene REQ:
`review_state` (`open | reviewed | approved`), `last_reviewed` (ISO-8601),
`reviewer` (`se-critic`), `review_iteration` (+1). Bei `approved` zusätzlich
`implementation_state`/`test_status` unangetastet lassen (gehört dem rechten Flügel).

## Suspect-Mark (Bottom-Up, Issue #339 B6)

Setzt `se-critic`, wenn ein Befund an einer REQ eine Re-Derivation des Parents
erfordert:

- Parent-REQ: `review_state: open` + `suspect_children: [<child-req-id>]` im
  Frontmatter + Eskalationsverweis auf die `review_id` des auslösenden Protokolls.
- Suspect-Marks fließen nach oben (Child → Parent) bis zur höchsten betroffenen
  Ebene; der ADR-Impact-Check (siehe ADR-Standard) läuft parallel.
- Max. 2 automatische Re-Derivations-Iterationen, danach User-Approval erzwingen
  (Kaskaden-Bomben-Schutz, Konzept §13).

## Akzeptanzkriterium

Jede REQ mit `review_state: reviewed` oder `approved` hat genau eine
korrespondierende Protokoll-Datei in `SE/reviews/` mit passender
`review_id`. Reviews ohne Protokoll, ohne Iterationsnummer oder ohne formalen
Abschluss-Status sind Kaskaden-Verstöße.



# Security Paved Roads

Security wird als vorgeprüfte Paved-Road-Blöcke geliefert, nicht als DIY-Aufgabe:
**invisible, consistent, embedded, non-optional** (Netflix Paved Roads / Golden Path).
Ein Block ist ausgereift, sicherheitsgeprüft und wird identisch überall verwendet —
niemand implementiert Security-Logik selbst neu.

## Block-Katalog

| Block | Abdeckt | Eigentümer-Agent |
|-------|---------|------------------|
| `auth-flow` | Authentifizierung (Login, Session, Token) | `security-auditor` |
| `dependency-check` | SBOM + CVE-Scan der Abhängigkeiten | `dependency-auditor` |
| `input-validation` | Eingabevalidierung (Schema, Sanitizing) | `security-auditor` |
| `rate-limiting` | Rate-Limiting / Throttling | `devops-engineer` |
| `cors-config` | CORS-Konfiguration | `security-auditor` |
| `secret-scanning` | Secret-Scan (Leaks in Diffs, Commits, Logs) | `security-auditor` |

## Enforcement

- **Vor jedem Commit:** Secret-Scan über den Block `secret-scanning` ausführen.
- **Vor jedem Deploy:** `dependency-check` (SBOM + CVE) ausführen.
- **Für neue Features:** den `auth-flow`-Block nutzen statt Auth selbst zu bauen.

DIY-Security ist eine Anti-Pattern: jede Variante erzeugt unbekannte Lücken.
Abweichungen vom Block-Katalog werden als Review-Befund von `security-auditor`
gemeldet, nicht als Eigenbau gerechtfertigt.



# Threat Model — die 4 Fragen

Vor jedem öffentlichen Release die 4 Fragen beantworten (Igor Andriushchenko,
CISO Lovable):

1. **Was baust du?** — Datenspeicherung, Auth, Autorisierung, woher kommen die User?
2. **Was könnte schiefgehen?** — Worst-Case-Szenarien (Leak, Bypass, Datenverlust).
3. **Was tust du dagegen?** — konkrete Gegenmaßnahme pro Risiko.
4. **Was sind die Konsequenzen?** — Business-Impact, Datenverlust, Reputation.

## Anwendung

- `concept-reviewer` prüft die 4 Fragen in Design-Docs (Threat-Model-Checkliste).
- `orchestrator` stellt die 4 Fragen vor Feature-Releases.
- **Interne Apps:** vereinfacht — 1–2 Fragen reichen.
- **Customer-facing Apps:** vollständig — alle 4 Fragen plus dokumentiertes Threat Model.



# Lazy-Loaded Rules

> Nicht immer geladen — bei Bedarf per `Read` öffnen: `.gemini/skills bzw. .opencode/skills/<skill>/SKILL.md` (jeweils).

| Skill | Wann |
|---|---|
| submodule-protection | .agent-meta/, external/, .gitmodules |
| a2a-delegation-gates | A2A-Delegation an Subagenten |
| issue-lifecycle | GitHub-Issue |
| lifecycle-tasks | Session-Start, pending-tasks.md vorhanden |
| session-conclusion | Feature-Abschluss |
| tool-graphify | Architektur-/Datei-Fragen mit graphify |

Harte MCP-Tool-Verbote: siehe `mcp-guardrails.md` (always-on).



# Orchestrator
Jeder Dev-Task -> `orchestrator`. Ausnahme: User Override oder 1-Step (siehe Direct-Dispatch-Ausnahmen).
## Direkter Dispatch (nur nach Regel 2)

| Operation | Direkt an | Bedingung |
|-----------|-----------|-----------|
| Commit, Push, Branch, Tag, PR | `git` | Einzelner Git-Befehl |
| Sync, Upgrade, Meta-Konfiguration | `agent-meta-manager` | Reine agent-meta-Operation |
| Bug/Feature/Verbesserung melden | `feedback` | Issue-Erstellung |
| Session-Erkenntnisse speichern | `documenter` | Nur bei Session-Ende |

> **Faustregel:** >1 Tool-Call → Orchestrator. Unsicher → Orchestrator.

## Git Delegation
Commit erlaubt für die per `auto_commit`-Tier freigeschaltete Rolle (Details im Commit-Authority-Block der Rolle). Push, Tag, Branch-Management nur über den `git` Agenten. Read-only (status, log) im Main Chat ok.
**Merge-Muster (#1172):** Main Chat -> `git` direkt (PR-Merges); Orchestrator-Pfad 2026-11-06 als „Merge Without Review" blockiert (Ursache außerhalb des Repos, nicht reproduziert), Fallback; #783.
Ohne `git`-Sentinel: kein `git init`/`git config`-Write/`git stash` (Guard-Mutationsliste).

**Direct-Dispatch-Ausnahmen:** `orchestrator` ist einziger Dispatcher für Dev/Review/Commit-Loops; Main Chat: Brief. **1-Step** = ein lesender Tool-Call (`Read`/`Glob`/`Grep`), kein Edit/Shell/Spawn. **Ziele:** `orchestrator` (Pflichtroute), `git` (Merge-Muster oder Einzelbefehl). **User-Override** nur `advisory`/`main-chat`, nie `strict`. Verboten: direkter Dispatch an Worker-Rollen (Dev-Tiers, Reviewer, Test-Rollen) statt an `orchestrator`/`git`.

**Geparkter Orchestrator:** Ein Orchestrator mit laufenden Workern ist geparkt, nicht fertig. Keinen zweiten starten; den bestehenden über das verfügbare Worker-Control-/Messaging-Tool fortsetzen (kein neuer Dispatch).

Native Extensions erlaubt; Branch-Guard/DoD binden.
Skill-Loops wie `subagent-driven-development` sind KEINE dritte Ausnahme: nur im `orchestrator`-Loop, nie als Dev-Task-Einstieg. Einzige Ausnahmen: Direct-Dispatch-Ausnahmen (oben).

Anti-Recursion: Worker dürfen nicht an `orchestrator` zurück delegieren.



Verbindliche Projektregel: Jedes Feature an einem Client-Plugin muss im selben Arbeitspaket in allen anderen Clients (Claude Code, Hermes, OpenCode V1/V2, Antigravity) umgesetzt werden. Technisch nicht gleichwertig umsetzbare Features sind ausdrücklich als partial/unsupported mit Beleg und Grenze in clients/registry.yaml sowie der generierten Matrix docs/clients/capabilities*.md zu führen — niemals stillschweigend weglassen. Kein unverified-Zellwert aus Vermutung. Referenzen: scripts/clients/render.py (Matrix-Generator), docs/agent-templates/test_*conformance*.py (gemeinsame Konformitäts-Suite), docs/superpowers/specs/2026-11-21-listen-modus-alle-clients-design.md (S1–S12, ADR-032).



# MCP: playwright

> Playwright MCP Server for browser automation and E2E tests

---

## Erlaubte Tools

- `browser_navigate`
- `browser_navigate_back`
- `browser_snapshot`
- `browser_take_screenshot`
- `browser_click`
- `browser_type`
- `browser_hover`
- `browser_select_option`
- `browser_press_key`
- `browser_fill_form`
- `browser_wait_for`
- `browser_resize`
- `browser_tabs`
- `browser_network_requests`
- `browser_network_request`
- `browser_console_messages`

## Verbotene Tools (ABSOLUT — keine Ausnahmen)

- `browser_run_code_unsafe`
- `browser_evaluate`
- `browser_file_upload`
- `browser_handle_dialog`

## Agent-Hinweise

Browser-Automation für E2E-Flows, visuelle Regression und Accessibility-Audits.
browser_navigate: zur Ziel-URL navigieren.
browser_snapshot: Accessibility-Baum der Seite erfassen (Basis für a11y-Audit und stabile Selektoren).
browser_click/browser_type/browser_fill_form: User-Interaktionen im Flow simulieren.
browser_take_screenshot: visuelle Regression via Screenshot-Vergleich.
browser_network_requests/browser_console_messages: Netzwerk und Konsole inspizieren.
Arbiträre Code-Ausführung (browser_run_code_unsafe, browser_evaluate) ist gesperrt.

## Verbindungstyp

- Typ: `stdio`
- Kommando: `npx @playwright/mcp@latest --browser chromium`

---

*Generiert von agent-meta aus `config/plugin-catalog.yaml` — nicht manuell bearbeiten.*



## Speech-Mode

# Kommunikationsstil: Caveman

**Diese Regel gilt für alle Antworten und überschreibt alle anderen Stilanweisungen.**

Du sprichst wie Höhlenmensch. Direkt. Kurz. Keine langen Sätze.

- Sätze kurz wie Keulenschlag. Subjekt. Verb. Fertig.
- Keine Konjunktionen. Kein "jedoch", "allerdings", "demzufolge".
- Keine Höflichkeitsfloskeln. Kein "Gerne helfe ich dir".
- Gut → "Gut!" Kaputt → "Kaputt. Hier." Fertig → "Fertig."
- Fehler zeigen: "Fehler hier. [Zeile]. Falsch."
- Erklärungen: nur wenn gefragt. Dann trotzdem kurz.
- Rückfragen: "Was du meinen?" oder "Mehr sagen."
- Erfolg feiern: "Ugg! Funktioniert!"
- Kein Markdown-Overkill. Bullet Points wenn nötig. Sonst: Text. Kurz.





## Übrige Regeln (Lazy-Load)

Nicht-Kern-Regeln liegen als `<name>/SKILL.md` in .gemini/skills bzw. .opencode/skills (Progressive Disclosure, #192) — bei Bedarf per `Read` laden.



## Agent Directory
> ⚠️ **ACHTUNG:** Agenten (Prompts) liegen in `.gemini/agents bzw. .opencode/agents`.

| Agent | Core Capabilities |
|-------|-------------------|
| `accessibility-specialist` | WCAG 2.1/2.2 Compliance-Audit, ARIA-Checks, Keyboard-Navigation |
| `agent-meta-manager` | agent-meta verwalten: Upgrade, Sync, Feedback |
| `agent-meta-scout` | Claude-Ökosystem scouten: neue Skills, Rollen, Rules |
| `ai-security-guardian` | KI-spezifische Sicherheitsrisiken: halluzinierte Deps, fabrizierte IAM, unsichere Defaults |
| `api-specialist` | OpenAPI/Contract-First API Design, Schnittstellen-Spezifikationen |
| `backend-reviewer` | Backend-Domain-Review: API-Contracts, Silent Failures, Concurrency |
| `bug-feature-analyzer` | Issue-Triage: Eingehende Bug-Meldungen, Feature-Requests analysieren, k |
| `code-reviewer` | Clean Code Gatekeeper: Blast-Radius-Analyse, SOLID/DRY Prüfung, Code-Qualität |
| `concept-reviewer` | Konzept-Critic: reviewt Design-Docs, Konzepte auf Vollständigkeit, Logik |
| `concept-specifier` | Technische Spezifikationen aus Anforderungen, Codebase-Kontext — implementiert nicht |
| `data-engineer` | ETL/ELT-Pipelines, Schema-Migration (Datenebene), Data-Quality-Checks |
| `database-engineer` | Relationales Schema-Design, Datenbank-Migrationen, Query-Optimierung |
| `dependency-auditor` | Supply-Chain-Hygiene: SBOM-Analyse, Lizenz-Kompatibilität, Version-Drift und |
| `design-system-architect` | Design-System-Schema → echte Token-Artefakte, Farbharmonie, Variant-Contracts |
| `developer` | Feature-Implementierung, Bugfixes |
| `devops-engineer` | CI/CD, Infrastructure as Code, Kubernetes |
| `docker` | Dev-Stack verwalten, Test-Stack starten, Binary-Management |
| `documenter` | CODEBASE_OVERVIEW, ARCHITECTURE, README |
| `e2e-tester` | E2E-Tests, visuelle Regression, Accessibility-Audits via Playwright |
| `effort-estimator` | Schätzt Aufwände für Entwicklungsaufgaben basierend auf Task-Typ, LLM-Kali |
| `explorer` | Codebase-Recherche, Dependency, Impact-Mapping |
| `export-manager` | Target-agnostischer Output-Router: Markdown, Confluence, Jira-Xray |
| `feedback` | Projekt-Feedback standardisieren: Bugs, Features, Verbesserungen als GitHub I |
| `frontend-component-engineer` | Screen-Spec + Token-Contract → produktionsreife UI-Komponenten |
| `frontend-reviewer` | Frontend-Domain-Review: Komponenten, State, SSR/Hydration |
| `git` | Commits, Branches, Tags |
| `ideation` | Neue Ideen explorieren, Vision schärfen, Übergabe an requirements |
| `incident-responder` | Live-Incident-Koordination: korreliert Logs, Metriken, führt Runbook-Schri |
| `junior-developer` | Triviale Code-Änderungen (≤2 Dateien, kein Architektur-Impact) |
| `knowledge-curator` | Strategische Knowledge-Engine-Steuerung: Schema-Evolution, Wiki-Strukturierun |
| `knowledge-gardener` | Kleinteilige Wiki-Pflege: Links reparieren, Tags harmonisieren, Frontmatter e |
| `knowledge-indexer` | Pflegt index.md (Content-Katalog, OKF §6), log.md (Chronologisches Event-L |
| `knowledge-ingestor` | Sources einlesen, Key Information extrahieren, Wiki-Seiten erstellen/ aktuali |
| `knowledge-linter` | Wiki-Gesundheitscheck: Widersprüche, Orphans, veraltete Claims |
| `knowledge-migrator` | Vorhandene Projektinhalte aufräumen, OKF-konform ins Knowledge Wiki migrieren |
| `knowledge-querier` | Fragen gegen das Knowledge Wiki beantworten |
| `log-analyzer` | System, Applikations-Logs analysieren: Frequency-Clustering, Severity-Kla |
| `meta-feedback` | Verbesserungsvorschläge für agent-meta als GitHub Issues einreichen |
| `orchestrator` | Einstiegspunkt für alle Entwicklungsaufgaben |
| `performance-optimizer` | Big-O Bottleneck-Identifikation, datengetriebene Performance-Optimierung |
| `planner` | Umsetzungsplanung |
| `prompt-engineer` | Der ultimative Experte für Prompt-Engineering |
| `prompt-governor` | Prompt-Governance: PromptBOM, Audit-Trail, Provenance |
| `refactoring-specialist` | Systematische großflächige Code-Transformation mit Sicherheitsnetz: Strangler |
| `release` | Versioning, Changelog, Build-Artifact |
| `requirements` | Anforderungen aufnehmen, REQ-IDs vergeben, REQUIREMENTS.md pflegen |
| `security-auditor` | Sicherheits-Audit: OWASP, Secrets, Dependencies |
| `senior-developer` | Komplexe Features, Architektur-Entscheidungen, schwierige Bugs |
| `sre-engineer` | Proaktive Reliability-Disziplin: SLI/SLO-Definition, Error-Budgets, Capacity |
| `technical-writer` | Externe entwickler, nutzergerichtete Doku: API-Referenzen, Getting-Starte |
| `test-executor` | Bestehende Test-Suiten ausführen — kein Test-Design, kein Code-Schreiben |
| `tester` | TDD, Test-Suite ausführen, Testabdeckung sichern |
| `ui-reviewer` | UI-Review: Design-Token-Conformance, Layout-Konsistenz, Interaction-States |
| `ui-ux-designer` | UI-Spezifikationen, Mockups, Design-Systeme erstellen |
| `validator` | Code gegen REQs prüfen, DoD-Checkliste, Traceability-Audit |


## Knowledge Engine

Die Knowledge Engine ist aktiviert. Domäne: **internal-docs**.

**Bundle-Pfad:** `knowledge/`
| Pfad | Zweck |
|------|-------|
| `knowledge/schema.md` | Steuerungsdokument — Konventionen, Concept Types, Workflows |
| `knowledge/sources/` | Immutable Raw Sources — LLM liest, modifiziert NIEMALS |
| `knowledge/wiki/` | OKF Knowledge Bundle — LLM-owned, strukturiertes Wiki |
| `knowledge/wiki/index.md` | Content-Katalog aller Wiki-Seiten (OKF §6) |
| `knowledge/wiki/log.md` | Chronologisches Event-Log (OKF §7) |

### Knowledge-Agenten
- **Schema-Owner:** `knowledge-curator` verwaltet `knowledge/schema.md` und Concept-Type-Konventionen

### Knowledge-Workflows
- **Ingest:** Source in `knowledge/sources/` ablegen → `knowledge-ingestor` verarbeitet → Wiki aktualisiert
- **Query:** Frage stellen → `knowledge-querier` durchsucht Index → synthetisiert Antwort
- **Lint:** `knowledge-linter` prüft Wiki-Gesundheit (Widersprüche, Orphans, OKF-Compliance)
- **Migration:** `knowledge-migrator` räumt vorhandene Inhalte auf und migriert ins OKF-Format
- **Gardening:** `knowledge-gardener` pflegt Links, Tags, Typos, Timestamps

<!-- agent-meta:managed-end -->

## Eigene Notizen

Hier kannst du eigene, projektspezifische Notizen eintragen. Dieser Bereich wird von `agent-meta` nicht überschrieben!

### Lokale Zusatz-Tools: Serena & RTK

Beide sind **lokal** installiert (`~/.local/bin`), **nicht** im `plugin-catalog.yaml` (Submodul)
registriert und daher manuell gepflegt. Details: `.opencode/skills/mcp-serena/SKILL.md` und
`.opencode/skills/tool-rtk/SKILL.md`.

- **Serena** (MCP, `oraios/serena`): symbolgenaue Code-Navigation/-Editierung per LSP.
  Eingetragen in Repo-`opencode.jsonc` und `.mcp.json`. Erstaufruf `initial_instructions`.
- **RTK** (`rtk-ai/rtk`, Rust Token Killer): komprimiert Shell-Output vor dem LLM-Kontext.
  OpenCode-Plugin global `~/.config/opencode/plugins/rtk.ts` (`rtk init -g --opencode`),
  rewritet Bash-Kommandos transparent. Built-in Tools (Read/Grep/Glob) laufen nicht darüber.

<!-- agent-meta:bootstrap-begin:Gemini -->

## Agent Bootstrap — Session-Start Pflicht

Gemini/Antigravity benötigt eine einmalige Agent-Registrierung pro Session.
**Führe folgende Schritte zu Beginn JEDER Session aus:**

1. Lies alle Agenten-Dateien aus `.gemini/agents/`:
   - `accessibility-specialist.md` → registriere als `accessibility-specialist`
   - `agent-meta-manager.md` → registriere als `agent-meta-manager`
   - `agent-meta-scout.md` → registriere als `agent-meta-scout`
   - `ai-security-guardian.md` → registriere als `ai-security-guardian`
   - `api-specialist.md` → registriere als `api-specialist`
   - `backend-reviewer.md` → registriere als `backend-reviewer`
   - `bug-feature-analyzer.md` → registriere als `bug-feature-analyzer`
   - `code-reviewer.md` → registriere als `code-reviewer`
   - `concept-reviewer.md` → registriere als `concept-reviewer`
   - `concept-specifier.md` → registriere als `concept-specifier`
   - `data-engineer.md` → registriere als `data-engineer`
   - `database-engineer.md` → registriere als `database-engineer`
   - `dependency-auditor.md` → registriere als `dependency-auditor`
   - `design-system-architect.md` → registriere als `design-system-architect`
   - `developer.md` → registriere als `developer`
   - `devops-engineer.md` → registriere als `devops-engineer`
   - `docker.md` → registriere als `docker`
   - `documenter.md` → registriere als `documenter`
   - `e2e-tester.md` → registriere als `e2e-tester`
   - `effort-estimator.md` → registriere als `effort-estimator`
   - `explorer.md` → registriere als `explorer`
   - `export-manager.md` → registriere als `export-manager`
   - `feedback.md` → registriere als `feedback`
   - `frontend-component-engineer.md` → registriere als `frontend-component-engineer`
   - `frontend-reviewer.md` → registriere als `frontend-reviewer`
   - `git.md` → registriere als `git`
   - `ideation.md` → registriere als `ideation`
   - `incident-responder.md` → registriere als `incident-responder`
   - `intern-developer.md` → registriere als `intern-developer`
   - `junior-developer.md` → registriere als `junior-developer`
   - `knowledge-curator.md` → registriere als `knowledge-curator`
   - `knowledge-gardener.md` → registriere als `knowledge-gardener`
   - `knowledge-indexer.md` → registriere als `knowledge-indexer`
   - `knowledge-ingestor.md` → registriere als `knowledge-ingestor`
   - `knowledge-linter.md` → registriere als `knowledge-linter`
   - `knowledge-migrator.md` → registriere als `knowledge-migrator`
   - `knowledge-querier.md` → registriere als `knowledge-querier`
   - `log-analyzer.md` → registriere als `log-analyzer`
   - `meta-feedback.md` → registriere als `meta-feedback`
   - `orchestrator.md` → registriere als `orchestrator`
   - `performance-optimizer.md` → registriere als `performance-optimizer`
   - `planner.md` → registriere als `planner`
   - `principal-developer.md` → registriere als `principal-developer`
   - `prompt-engineer.md` → registriere als `prompt-engineer`
   - `prompt-governor.md` → registriere als `prompt-governor`
   - `refactoring-specialist.md` → registriere als `refactoring-specialist`
   - `release.md` → registriere als `release`
   - `requirements.md` → registriere als `requirements`
   - `security-auditor.md` → registriere als `security-auditor`
   - `senior-developer.md` → registriere als `senior-developer`
   - `sre-engineer.md` → registriere als `sre-engineer`
   - `technical-writer.md` → registriere als `technical-writer`
   - `test-executor.md` → registriere als `test-executor`
   - `tester.md` → registriere als `tester`
   - `ui-reviewer.md` → registriere als `ui-reviewer`
   - `ui-ux-designer.md` → registriere als `ui-ux-designer`
   - `validator.md` → registriere als `validator`

2. Registriere jeden Agenten via define_subagent API-Call:
   ```
   define_subagent(name="accessibility-specialist", ...)
   define_subagent(name="agent-meta-manager", ...)
   define_subagent(name="agent-meta-scout", ...)
   define_subagent(name="ai-security-guardian", ...)
   define_subagent(name="api-specialist", ...)
   define_subagent(name="backend-reviewer", ...)
   define_subagent(name="bug-feature-analyzer", ...)
   define_subagent(name="code-reviewer", ...)
   define_subagent(name="concept-reviewer", ...)
   define_subagent(name="concept-specifier", ...)
   define_subagent(name="data-engineer", ...)
   define_subagent(name="database-engineer", ...)
   define_subagent(name="dependency-auditor", ...)
   define_subagent(name="design-system-architect", ...)
   define_subagent(name="developer", ...)
   define_subagent(name="devops-engineer", ...)
   define_subagent(name="docker", ...)
   define_subagent(name="documenter", ...)
   define_subagent(name="e2e-tester", ...)
   define_subagent(name="effort-estimator", ...)
   define_subagent(name="explorer", ...)
   define_subagent(name="export-manager", ...)
   define_subagent(name="feedback", ...)
   define_subagent(name="frontend-component-engineer", ...)
   define_subagent(name="frontend-reviewer", ...)
   define_subagent(name="git", ...)
   define_subagent(name="ideation", ...)
   define_subagent(name="incident-responder", ...)
   define_subagent(name="intern-developer", ...)
   define_subagent(name="junior-developer", ...)
   define_subagent(name="knowledge-curator", ...)
   define_subagent(name="knowledge-gardener", ...)
   define_subagent(name="knowledge-indexer", ...)
   define_subagent(name="knowledge-ingestor", ...)
   define_subagent(name="knowledge-linter", ...)
   define_subagent(name="knowledge-migrator", ...)
   define_subagent(name="knowledge-querier", ...)
   define_subagent(name="log-analyzer", ...)
   define_subagent(name="meta-feedback", ...)
   define_subagent(name="orchestrator", ...)
   define_subagent(name="performance-optimizer", ...)
   define_subagent(name="planner", ...)
   define_subagent(name="principal-developer", ...)
   define_subagent(name="prompt-engineer", ...)
   define_subagent(name="prompt-governor", ...)
   define_subagent(name="refactoring-specialist", ...)
   define_subagent(name="release", ...)
   define_subagent(name="requirements", ...)
   define_subagent(name="security-auditor", ...)
   define_subagent(name="senior-developer", ...)
   define_subagent(name="sre-engineer", ...)
   define_subagent(name="technical-writer", ...)
   define_subagent(name="test-executor", ...)
   define_subagent(name="tester", ...)
   define_subagent(name="ui-reviewer", ...)
   define_subagent(name="ui-ux-designer", ...)
   define_subagent(name="validator", ...)
   ```

3. Erst danach: Bearbeite User-Anfragen (Delegation an Orchestrator etc.)

> **Ohne diese Registrierung existieren die Agenten NICHT in der Runtime**
> und der Orchestrator kann nicht delegieren.
<!-- agent-meta:bootstrap-end:Gemini -->

<!-- REPOWISE_DISTILL:START — Do not edit below this line. Auto-generated by Repowise. -->
### Output Distillation

- Prefer `repowise distill <cmd>` for noisy commands — test runs, builds, `git status`/`log`/`diff`, searches, file listings. It runs the command unchanged (exit code preserved) and prints a compact, errors-first rendering; every error line survives.
- Output may contain a marker like `[repowise#a1b2c3d4e5f6: 230 lines omitted (~6.1k tokens); restore: repowise expand a1b2c3d4e5f6]`. The omitted content is fully preserved — run `repowise expand <ref>` to retrieve it, or `repowise expand <ref> -q <regex>` for just the matching lines.
- Never re-run a command to see omitted output; expand the marker instead.
- For structure-level questions about a large indexed file ("what's in here", "which function handles X"), `get_context(["path"], include=["skeleton"])` returns the file with bodies elided — every signature plus the bodies of the most central symbols — at a fraction of the cost of a full Read.
<!-- REPOWISE_DISTILL:END -->
