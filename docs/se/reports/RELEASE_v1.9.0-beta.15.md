---
type: STRATEGY
scope: release-v1-9-0-beta-15
status: draft
date: 2026-12-19
author_agent: release
---
# Release-Bericht v1.9.0-beta.15

> **Status: Beta-Cut (Draft).** Kein Prod-/Staging-/QA-Freigabe. Der Cut ist
> **vorbereitet**, nicht veröffentlicht: Carrier-Bump, Changelog und Report
> liegen vor, Tag und Push sind **nicht** erfolgt.
> Funktionaler Schwerpunkt ist die Abarbeitung der Audit-Befunde (205 HIGH,
> MEDIUM-Batches 1–13), die E2E-Triage, die Android-HIGH-Queue und die
> Dependabot-Konsolidierungen.

## 1. Release-Ziel

`v1.9.0-beta.15` bündelt 16 gemergte PRs (49 Commits) auf `main` seit
`v1.9.0-beta.14`:

- **Audit-Sweep HIGH** (#2566, Issue #2518): 205 HIGH-Befunde der Code-/API-
  Konsistenzprüfung, überwiegend Berechtigungs-, Tenant-Scoping- und
  Invarianten-Lücken in Backend und Frontend (Details Abschnitt 3).
- **Audit-Sweep MEDIUM, Batches 1–13** (#2567, Issue #2519): REST-API,
  Admin, ADR, Allocation, Architecture und UI.
- **E2E-Triage** (#2568): Bootstrap-Race der Specs, die dadurch gefundenen
  Backend-500er und UI-Fixes, regenerierter SE-Teststatus.
- **Android-HIGH-Queue + Bootstrap-Gate** (#2569): fail-closed Host-Binding,
  Credential-Redaktion, durable Transcript, enthaltene Recognizer-/Capture-
  Fehler, Car-Coroutinen; dazu `feat(shell)`: Routen hängen an der
  Workspace-Bootstrap (#2341).
- **Dependabot-Konsolidierung** (#2562–#2565, #2544, #2547, #2550): elf
  Bumps in einem PR, `openai`/`pyotp`, `jsdom`, `@xyflow/react` 13 mit
  Padding-Migration, `anthropic`, `uvicorn`, `codeql-action`.
- **Refactor-Wartung** (#2540–#2543): Repowise-Hotspot-Stabilisierung über
  22 Dateien, Memory-Backend-Contract, ReqIF-Attribut-Contract,
  Requirement-Delete-Dialog.

Der MCP-Katalog bleibt bei **375 Tools in 51 Gruppen-Präfixen**, die
E2E-Suite bei **104 Spec-Dateien** (Drift-Gate grün, Abschnitt 7).

## 2. Release-Cutoff und Basis

| Feld | Wert |
|---|---|
| Schnitt-Branch | `release/v1.9.0-beta.15` (von `origin/main` abzuzweigen) |
| Basis-Commit | `81151d2bb` — `fix: android HIGH queue and workspace bootstrap gate (#2569)` |
| Direkter Vorgänger | `v1.9.0-beta.14`, Tag auf `3280efbe7`, 2026-12-15 |
| Cut-Datum | 2026-12-19 |
| Umfang | 49 Commits, 16 PRs, 595 Dateien, +33.606/−8.724 Zeilen |
| CI-Basis | Run `50541168384` („Check - CI Pipeline") auf `81151d2bb`: **success** (22m16s); Run `50541168333` („Check - Dependency Audit (Extended)"): **success** |

Der Cut enthält gegenüber `origin/main` **keinen** inhaltlichen Commit: der
Bump verschiebt nur Version und Dokumentation. Die CI-Evidenz ist deshalb die
CI von `main` selbst, nicht ein separater Lauf auf dem Release-Branch.

Der lokale Checkout (`fix/medium-audit-sweep`, HEAD `faffa7561`) hat denselben
Tree wie `origin/main` (`git diff HEAD origin/main` ist leer, der Branch ist
vollständig gemergt); gemessen wird trotzdem gegen `origin/main`.

## 3. Enthaltene Änderungen

Vollständig im CHANGELOG-Block `[1.9.0-beta.15]` (Englisch, Keep a Changelog),
gegliedert in `Added` / `Changed` / `Fixed`. Schwerpunkte nach Bereich:

| Bereich | Inhalt | Referenzen |
|---|---|---|
| Audit HIGH (Backend) | RBAC-/Tenant-Scoping für `needs`, `issue`, `risk`, Workspace-Preset-Wechsel, `context`, `baseline`, `adr`; Admin-Bootstrap und JWT-Decoding gehärtet; Webhooks verweigern Redirects und dead-lettern permanente Fehler; `ReviewPolicy`-Eindeutigkeit NULLS NOT DISTINCT; Diagramm-/ICD-/Import-/Baseline-Invarianten | #2566, #2518 |
| Audit HIGH (Frontend) | Listen zeichnen inkrementell (#2514), Inhalt bleibt beim Refetch sichtbar (#2515), Create-Dialog erklärt Blockaden (#2516), Prompt-Overrides markiert (#2517); stale TestCase-/Memory-/Diagramm-Antworten invalidiert, Entwürfe überleben Reloads, geschluckte Fehler sichtbar | #2566, #2518 |
| Audit MEDIUM | REST (Retries, leere Bodies, Key-Pages, Bulk-Fehler, 409-Rebase, echte State-Namen, sichere Downloads, Roster/Milestones paginiert), Admin-Previews, ADR-Cache/Guards, Allocation, Architecture, UI-Zustände/Fehlertypen | #2567, #2519 |
| E2E-Triage | Specs warten auf den Workspace-Bootstrap, Backend-500er behoben, Workspace-Guard, Connections-Overflow, SE-Teststatus regeneriert | #2568 |
| Shell | Routen hängen an der Workspace-Bootstrap statt an halb initialisiertem Zustand | #2341, #2569 |
| Android | Host-Binding fail-closed, Credential-Redaktion + Fingerprint-Sink, Transcript vor Audio-Löschung, variantenbewusster Server-URL-Test, enthaltene Recognizer-/Capture-Fehler, verlorene Passphrase und Car-Coroutinen | #2569, #2518 |
| Dependencies | 11 Bumps konsolidiert (#2562), `openai>=3.68` + `pyotp 2.12.5` (#2563), `jsdom 31.3.0` (#2564), `@xyflow/react 13.1.0` + Padding-Migration (#2565), `anthropic 2.20.0` (#2550), `uvicorn` (#2547), `codeql-action/upload-sarif` (#2544) | siehe links |
| Refactor | Repowise-Hotspots 22 Dateien (#2540), Memory-Backend-Contract (#2541), ReqIF-Attribut-Contract (#2542), Requirement-Delete-Dialog (#2543) | siehe links |

## 4. Versions-Carrier

Der Bump lief über `python3 scripts/bump_version.py --version 1.9.0-beta.15`
(nie auf `main`; der Checkout liegt auf `fix/medium-audit-sweep`), Exit 0.

- **17 Dateien geschrieben** (16 Versions-Carrier + `deploy/first-party-release.json`):
  `VERSION`, `frontend/package.json` + Lockfile, `.env.example`, `site/index.html`,
  `docs/CODEBASE_OVERVIEW.md`, `docs/api/MCP-SURFACE.md`,
  `systemagents/reqogniloom-operator.md`, die vier Hermes-Desktop-Plugin-Versionsstellen
  (in drei Dateien: `integrations/hermes-plugin/reqogniloom/{package.json,package-lock.json,hermes-plugin.json}`),
  `dist/plugins/**` (Claude Code, Antigravity), `dist/npm/reqogniloom-opencode/package.json`,
  `.claude-plugin/marketplace.json`, `server.json`.
- **2 Client-Artefakte neu gerendert:** `docs/clients/hermes.md`,
  `docs/clients/hermes.de.md` (18 weitere unverändert).
- **1 Payload über den Builder erzeugt:** `dist/codex/config.toml.snippet`
  (`dist/codex/build_codex_package.py`, kein Hand-Edit) — der bekannte
  Sonderfall aus dem beta.12-Report ist inzwischen im Bump-Schritt verdrahtet.
- **Bewusst nicht gebumpt:** die Image-Pins in `deploy/docker-compose*.yml`
  und `REQOGNILOOM_VERSION` in `.env.example` bleiben auf `1.9.0-beta.14`
  (Tag *und* Digest passen zusammen). `deploy/first-party-release.json` trägt
  den Cut als `unpublished_version: 1.9.0-beta.15`. Grund: seit #2135
  entscheidet der Digest über die Bytes, ein Cut darf den Pin deshalb nicht auf
  ein noch nicht publiziertes Tag heben. Nach dem Publish löst
  `python3 scripts/release_digests.py resolve --version 1.9.0-beta.15` den Pin
  auf und leert `unpublished_version`.
- Diff-Prüfung: ausschließlich die Versionszeichenkette
  `1.9.0-beta.14` → `1.9.0-beta.15` sowie `"unpublished_version": null →
  "1.9.0-beta.15"`; keine fremde Änderung (`git diff` zeilenweise geprüft).

## 5. Changelog

`CHANGELOG.md` erhält `## [1.9.0-beta.15] — 2026-12-19` direkt unter
`## [Unreleased]`; `[Unreleased]` bleibt leer. Der Block nutzt
Keep-a-Changelog-Kategorien (`Added`, `Changed`, `Fixed`). Der Block
`[1.9.0-beta.14]` bleibt unverändert.

## 6. Upgrade-Hinweise

### 6.1 Migrationen (5 neue)

| App | Migration | Inhalt |
|---|---|---|
| `auth_tenancy` | `0006_backfill_permission_defaults` | Global-/Workspace-Permission-Definition anlegen und aus der Code-Matrix backfillen; das Reverse ist bewusst ein No-op |
| `baseline` | `0015_alter_baselinesnapshot_created_at` | `created_at` erhält `default=timezone.now` (expliziter Wert wird respektiert) |
| `memory` | `0011_backfill_backend_options` | Legacy-Flat-Spalten nach `backend_options`/`backend_secrets_encrypted` kopieren; strikte Entschlüsselung bricht bei nicht entschlüsselbarem Ciphertext ab statt einen API-Key still zu verwerfen |
| `persistence` | `0164_quality_assessment_trigger_enum_values` | Check-Constraint um `auto_transition`/`auto_create`/`auto_periodic` erweitert |
| `persistence` | `0165_review_policy_nulls_not_distinct` | Tenant-globale `ReviewPolicy`-Duplikate deduplizieren (neueste Zeile gewinnt, FKs umgebogen) und Constraint mit `NULLS NOT DISTINCT` neu anlegen |

Vor einem Rollout auf einer Kopie prüfen: `ReviewPolicy`-Zeilen pro Tenant
vor/nach (erwartet: keine Duplikate mehr), `memories`-Konfiguration nach dem
Backfill, zweiter Lauf idempotent.

### 6.2 Verhaltensänderungen (Härtung)

Diese Änderungen sind keine als **breaking** markierten API-Änderungen, können
aber bisher erfolgreiche Aufrufe scheitern lassen, weil eine fehlende Prüfung
nachgezogen wurde:

1. **RBAC/Tenant-Scoping** (#2566, #2567): Listen, Assignment, Update, Delete
   und Derive auf `needs`, `issue`, `risk`, `workspace`-Preset, `context`,
   `baseline` und `adr` prüfen jetzt Item-Permissions und Tenant-Kontext.
   Ein Aufrufer ohne Recht bekommt `403`/`404` statt Daten.
2. **MCP-Workspace-Übereinstimmung** (#2566): ein Tool-Aufruf, dessen
   Zielparameter auf verschiedene Workspaces zeigen, wird abgewiesen.
3. **Webhooks** (#2566): Redirects werden verweigert, permanente Fehler landen
   in der Dead-Letter-Queue.
4. **`ReviewPolicy`** (#2566): die Eindeutigkeit gilt jetzt auch für
   `workspace_id IS NULL`; die Migration dedupliziert vorher.
5. **Permission-Definitionen** (#2566): das Reverse der Backfill-Migration ist
   ein No-op; ein Rollback der Migration stellt die alten Zeilen nicht wieder
   her.

### 6.3 Build / Image-Tags

`bash scripts/build.sh` (bzw. `make build`) stampft
`APP_VERSION=1.9.0-beta.15`, `GIT_COMMIT_SHA` und `BUILD_TIME` in das
Backend-Image. Ergebnis siehe Abschnitt 7.1. Der Build lief **vor** dem
Release-Commit, deshalb nennt `GIT_COMMIT_SHA` den aktuellen Checkout-HEAD
`faffa7561`; für das getaggte Artefakt ist der Publish-Job in
`.github/workflows/docker-publish.yml` maßgeblich.

## 7. Verifikation

| Gate | Befehl / Quelle | Ergebnis |
|---|---|---|
| Bump-eigene Gates | `bump_version.py` → `check_plugin_packages.py --expect-version 1.9.0-beta.15`, `clients/render.py --check` | **PASS** (12 Sources, 13 Versionsorte, 2 unabhängige POC-Manifeste; 20 Client-Artefakte) |
| Versions-/Pin-Drift | `pytest dist/test_full_regeneration.py scripts/tests/test_deploy_image_pins.py scripts/tests/test_doc_number_drift.py scripts/tests/test_release_compose.py -q` | **PASS** — 38 passed |
| `git diff --check` | lokal | **PASS** |
| CI-Basis | Run `50541168384` auf `81151d2bb` | **success** (CI Pipeline, 22m16s); Dependency Audit `50541168333` **success** |
| Release-Build | `make build` | siehe 7.1 |
| Deployment-Drift | `scripts/check-version-drift.sh` | **nicht anwendbar** — der Skript-Vergleich deployed Commit vs. `origin/main` braucht eine erreichbare `/api/v1/version/`-URL; in diesem Cut gibt es kein Deployment. Die Carrier-/Pin-Drift decken die Gates oben ab |

### 7.1 Build-Ergebnis

`make build` wurde gestartet (Log außerhalb der Versionierung:
`.tmp/build-1.9.0-beta.15.log`), lief aber **nicht durch**: der Backend-Build
stand beim Layer-Export („unpacking to
ghcr.io/popoboxxo/reqogniloom-backend:1.9.0-beta.15"), die Frontend-Images
wurden nicht gebaut, und der Lauf wurde ohne Exit-Zeile abgebrochen (kein
Fehler des Codes — der Lauf wurde extern beendet). Es gibt deshalb **kein
belastbares Build-Ergebnis**: das Backend-Tag ist unvollständig, ein
Frontend-Image fehlt. Der Build ist vor dem Tag erneut auszuführen:

```bash
make build
```

Erst danach dürfen Image-IDs/Größen in diesen Report übernommen werden. Der
Build läuft vor dem Release-Commit, `GIT_COMMIT_SHA` würde also
`faffa7561` nennen; für das getaggte Artefakt gilt der Publish-Job.

## 8. Risiken und Residuen

- **Pins sind absichtlich „unpubliziert"**: `deploy/first-party-release.json`
  trägt `unpublished_version: 1.9.0-beta.15`, die Compose-Pins nennen
  weiter `1.9.0-beta.14`. Ein Resolve-Lauf ist **Pflicht** nach dem Publish,
  sonst schlägt das Registry-Gate an, sobald das Tag publiziert ist.
- **Der HIGH-Sweep ist groß** (391 Dateien im #2566-Commit): die
  Berechtigungs-Nachziehungen können Aufrufer treffen, die sich auf die
  bisher fehlende Prüfung verlassen haben. Die CI-E2E-Shards sind das
  maßgebliche Regression-Gate.
- **Kein vollständiger Backend-/Frontend-Suitenlauf in dieser Session**:
  geprüft wurden die release-spezifischen Gates (Abschnitt 7). `make
  test-backend` / `make test-frontend` auf dem Release-Branch sind vor dem
  Merge Pflicht.
- **`@xyflow/react` 13** migriert Padding-Properties; die Diagramm-Layouts
  sind durch Frontend-Tests gepinnt, visuelle Abweichungen bleiben aber
  möglich.
- **Build vor dem Release-Commit**: `GIT_COMMIT_SHA` im lokalen Image zeigt
  auf `faffa7561`, nicht auf den Release-Commit. Für das getaggte Artefakt
  gilt der Publish-Job.
- **Stray-Datei im Checkout**: eine leere, untracked `backend/VERSION`
  (root-owned) liegt im Arbeitsbaum. Kein Code referenziert sie (verifiziert
  per Grep); sie darf nicht mit committet werden.
- **Veraltete Versionsangabe außerhalb des Bumps**: `.meta-config/project.yaml`
  nennt weiterhin `Stand VERSION 1.9.0-beta.12` (bereits vor diesem Cut
  veraltet; nicht Teil der Carrier-Liste und nicht vom Drift-Test geprüft).
  Bewusst nicht in diesem Cut angefasst.
- **Dependabot-Major (`jsdom 31`, `@xyflow/react 13`)**: Assertions wurden
  angepasst (#2551); ein grüner Lauf auf `main` deckt sie ab.

## 9. Nächste Schritte (nach diesem Cut)

1. Release-Branch von `origin/main` anlegen: `release/v1.9.0-beta.15`.
2. Die 22 Dateien dieses Cuts committen:
   `chore(release): prepare 1.9.0-beta.15`.
3. CI auf dem Release-Branch abwarten; bei Grün nach `main` mergen.
4. `git tag v1.9.0-beta.15` auf den Merge-Commit setzen und pushen — das
   startet `docker-publish.yml` (Staging-Approval) und `android-release.yml`
   (Release-Environment-Approval).
5. Nach dem Publish: `python3 scripts/release_digests.py resolve --version
   1.9.0-beta.15`, dann `check`.
6. GitHub-Pre-Release `v1.9.0-beta.15`: Titel **exakt** der Tag
   (`v1.9.0-beta.15`), als Pre-Release (nicht `latest`) mit den Notizen aus
   `CHANGELOG.md`.

---

*Erstellt durch den `release`-Agenten am 2026-12-19. Interne Doku (Deutsch),
keine Secrets. Gemessen: Bump-/Client-Gates, Pin-/Doc-Count-/Dist-Tests,
`git diff --check`, CI-Lauf `50541168384`. Kein Commit/Tag/Push durch diesen
Report.*
