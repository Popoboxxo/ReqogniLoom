# Plan-Index

Dieser Index listet jedes Plan-Dokument in `docs/plans/` und `docs/plans/Archive/` samt Implementierungsstatus,
geprüft gegen `origin/main` am 2026-11-04 und aktualisiert gegen `main` am 2026-12-03. Er spiegelt `docs/superpowers/plans/index.md`.
**Stand:** `1.9.0-beta.10` (die `VERSION` am HEAD) · **Letzte Prüfung:** 2026-12-03. Jede `*.md` der obersten Ebene ist hier verlinkt; `scripts/tests/test_doc_index_freshness.py` überwacht das in CI.

Evidenzgrad: Die Backlog-Pläne A–G wurden auf PR-/Commit-Ebene verifiziert (Commit-Subject auf `origin/main` plus
Existenz des benannten Ergebnisses), nicht Zeile für Zeile. Punkte ohne Nachweis im Repository sind
als UNVERIFIED markiert. Die unten genannten GitHub-Issues wurden durch diesen Archivierungsschritt NICHT geschlossen.

- **`Archive/`** — Pläne, deren eigener Umfang umgesetzt ist. Zur historischen Referenz behalten; kein weiterer Code-Aufwand erwartet
  (offene Housekeeping-Issues sind pro Eintrag gelistet).
- **Dieses Verzeichnis (oberste Ebene)** — Pläne mit echter offener Arbeit sowie laufende Koordinations- und Entscheidungsdokumente.

## Oberste Ebene — offene Arbeiten
## [2026-11-30-android-capture-app.md](2026-11-30-android-capture-app.md)
**Proposal (2026-11-30, frontmatter `status: proposed`) — Umsetzungsplan zur freigegebenen Spec
`SPEC-android-capture-app`; nichts implementiert.** Sechs Schnitte in Abhängigkeitsreihenfolge:
**S0** Go/No-Go-Spike (Play-Kategorie E3, Mikrofon im projizierten Modus E4, Car-App-Library-Hello-World + DHU) als **Gate vor jeder Car-Arbeit**, **P1** Phone-Fundament (Kotlin/Compose, Server-URL + Host-Bindung, Login/Refresh, Keystore, Fehlermodell), **P2** Capture (On-Device-STT, `suggestion.capture` mit Capture-Key-Enrollment/Revoke, Vorschlag/Bestätigung/Inbox, Offline-Queue + Idempotenz + Konfliktliste), **P3** Interview & Suche (Multi-`start`/`state`/`chat`/`propose`/`formalize`, Offline-Turn-Queue max. 5 sequenziell, Suche ≤ 5 Treffer), **P4** Car-Surface nur bei S0=GO (Templates, TTS, ein Primär-Tap, „Später", `CarUxRestrictions`, Assistant-Fallback), **P5** Härtung/Abnahme (Gerätematrix, Threat-Model-Nachweise, kein-Audio-Nachweis, AC-1…AC-12-Mapping). Aufwand ~35–46 PT (ohne Car ~28–36). Einzige Backend-Änderung: `CAPTURE_CLIENTS` um `android`/`android_auto` (P2.1, empfohlener erster PR). Trace: `SPEC-android-capture-app`, REQ-Vorschläge `REQ-L2-AND-001…006`. Nicht geplant: Merge, Sprachdiagramm, voller Offline-Lesemodus, iOS, öffentliches Play-Listing, PKCE.

## [2026-12-02-android-test-environment.md](2026-12-02-android-test-environment.md)
**Proposal (2026-12-02, `status: proposed`) — S0-Vorbereitung, kein Produktcode.** Beantwortet, wie Phone + Android Auto reproduzierbar getestet werden: **T1** JVM/`androidx.car.app:app-testing` (deterministisch, PR-CI), **T2** Phone-Emulator (`google_apis`-Image, `android-emulator-runner`, `connectedDebugAndroidTest`), **T3** Android Auto über das Desktop Head Unit (DHU, `extras;google;auto`, ADB-Port 5277, Xvfb; nightly/self-hosted, nicht required). Enthält die Zuordnung zu S0.2/S0.3/P1–P5, eine CI-Skizze und die offenen Entscheidungen D1–D3 (KVM-Runner, Required-Status von T3, Verbleib des Hello-Worlds). Grenzen: DHU-Interaktion ist begrenzt skriptbar; Mikrofon im projizierten Modus bleibt manuell (S0.2/E4). Plan: [`2026-11-30-android-capture-app.md`](2026-11-30-android-capture-app.md), Spec: `SPEC-android-capture-app`.

## [2026-11-26-interview-und-listen-modus.md](2026-11-26-interview-und-listen-modus.md)
**Proposal (2026-11-26, frontmatter `status: proposed`).** Zwei Kanäle, ein Vertrag: das explizite Interview fragt je Artefakttyp die Felder ab, die der Typ wirklich braucht (Feldvertrag aus Attribut-Definition + `create_X`-Signatur), sodass ein Vorschlag unverändert übernehmbar ist; parallel extrahiert der Server beim Zuhören Vorschläge aus Nutzernachrichten — anlegen **und** anpassen/erweitern/korrigieren. Behebt die Live-Befunde B1 (Risk-Vorschlag ohne `probability`/`impact`, irreführendes „invalid fields"), B2 (#2081 `interview.chat` fehlt im Rollen-Agenten), B3 (kein Hook), B4 (kein `suggestion.capture`, `artifact_create` dormant), B5 (kein Update-Vorschlag) und B6 (`artifact.search` liefert Veraltetes ohne `include_outdated`). Pakete P0–P7; erster PR = P0+P1 (kein neuer Endpunkt, keine Migration). Offene Entscheidungen D1–D13.

## [2026-11-25-rest-mcp-findings-umsetzungsplan.md](2026-11-25-rest-mcp-findings-umsetzungsplan.md)
**Umgesetzt mit Restpunkten (2026-11-25, frontmatter `status: umgesetzt_mit_restpunkten`).** Vollständiger Umsetzungsplan für den REST/MCP-Review: 1 Blocker, 16 Major und 15 Minor in 27 Arbeitspaketen (P0.1 OpenAPI-Vollständigkeit `WorkflowDefinitionViewSet`, P1.1 Produktions-Sicherheitsdefaults/Secrets, P1.2 MCP-Workspace-Scope fail-closed, P1.3 API-Key-Pepper, P1.8 globale Workflow-Defaults inkl. MCP-Gruppe `workflow_default`, P2.13 Hartabbruch bei fehlgeschlagener Workflow-Initialisierung). Ausgeliefert in `1.9.0-beta.7`; die Deprecation-Aliasse `reason`/`include_deleted` laufen bis `1.11.0` (Entfernung frühestens `1.12.0`).
## [2026-11-24-ui-e2e-master-plan.md](2026-11-24-ui-e2e-master-plan.md)
**Proposal (2026-11-24, frontmatter `status: proposed`).** Masterplan fuer exhaustives UI-E2E-Testing: aus Code generierter State-Space-Katalog (Routes, Artefakte, Workflow-States, Rollen, Presets, Dialoge via `data-testid`), Model-Based Testing + All-Pairs + Vollfaktor nur fuer kritische Triple, Action-Dispatcher mit ausschliesslich browser-getriggerten Aktionen, fuenf Schichten (L0 Vitest bis L5 Random-Walk), Screenshot-/Axe-/Network-Beweise pro Zelle und eine gemessene Abdeckungsmatrix als CI-Gate. 5 Phasen, ca. 16–26 Arbeitstage; empfohlener erster PR: P0 (Generator + Matrix + Dispatcher) + P1 (alle 31 Dialoge/Buttons). Basis: 47 Smoke-Checks aus PR #2060.


## [mobile-baseline-2026-11.md](mobile-baseline-2026-11.md)
**Supporting baseline (M0) — code-derived findings, no rendered measurements.** The M4–M8 checklist behind the mobile/PWA plan; M6–M9 is merged (`4aa5f956`, `fbb95e86`, `fe9ae303`; docs `c27d172a`), structural gates are green and rendered device evidence is still outstanding. Plan: [`../superpowers/plans/2026-11-16-mobile-pwa.md`](../superpowers/plans/2026-11-16-mobile-pwa.md).

## [2026-11-15-draft-spec-triage.md](2026-11-15-draft-spec-triage.md)
**Triage record (2026-11-15) — status recommendations only, no code changes.** Checks four `draft`/`proposed` specs against `origin/main` `dea467b4` and recommends `umgesetzt`/`teilweise umgesetzt`/`überholt`/`offen` per spec.

## [2026-11-10-proposals-triage.md](2026-11-10-proposals-triage.md)
**Triage record (2026-11-14) — investigation only, no implementation, no issues.** Assesses proposals V4 (admin memory status page) and V6 (allocation/level filter) against `origin/main` `0d8bdbc4`; findings only.

## [2026-11-03-bugfix-cluster-plan.md](2026-11-03-bugfix-cluster-plan.md)
**In-progress bugfix cluster plan (2026-11-03, frontmatter `status: in_progress`).** 20 issues in 10 clusters plus 14 new findings, based on `origin/main` `f64b31e3` (`v1.8.0-beta.25`).

## [2026-11-08-bugfix-cluster-beta29.md](2026-11-08-bugfix-cluster-beta29.md)
**Open — plan written, nothing implemented.** Bugfix release for `1.8.0-beta.28` → `1.8.0-beta.29`. Four core clusters (four PRs): **C1** deploy/prod hardening (#1735, #1736, #1737, #1738, #1740, #1742, #1743, #1744 plus the minimal-compose drift and the new compose-config/`.env.example`/bump gates), **C2** auth and permissions (#1739 password change with session revocation, password policy on user creation, #1716 ItemPermission on write paths, #1731 confirmed by design and closed), **C3** API/UI contracts (#1707 risk severity as a writable enum with an `automation` edit policy as the computed-fields precursor, #1709 ICD detail crash, #1732 submit validation instead of disabled buttons across 18 forms/files, #1668 remaining UI filter, #1406 accessibility), **C4** verification/closing/release (11 issues fixed on `main` need evidence-backed closure, plus CI gates for typecheck/`manage.py check`/migrations and dead-stub removal). Two independent PRs that also ship in `beta.29`: **C5** performance/data (#1401 embeddings off the request path, #1412 normalisation, #1399/#1411 measurement-only) and **C6** clients/OpenCode 2 (#1702 `/mcp/` instead of SSE, #1705 CI leg, #1706 legacy setting). `#1247`, `#1669/#1670`, `#1703/#1704` and feature issues are explicitly out of scope. The plan carries the consolidated review protocol in §13 (three rounds, final verdict **APPROVED with minor fixes**; all findings are applied).

## [2026-11-08-navigationsbaum-und-verbindungsansicht.md](2026-11-08-navigationsbaum-und-verbindungsansicht.md)
**Superseded (2026-11-15) by [`../superpowers/plans/Archive/2026-11-15-navigation-trees.md`](../superpowers/plans/Archive/2026-11-15-navigation-trees.md) — do not execute as written.** The successor keeps the substance but replaces the **slice sequence**: S0 decides D4/O5 first (`trees` becomes the default, decided 2026-11-15), then S0 · G · V2 · V, and inside V it adds the `trees` mode **additively** before removing the assistant list and flipping the default, instead of shipping V as one PR. The successor is now **fully implemented and archived (2026-12-03)**; the text stays as design detail only. Content of the old plan: **(G)** move the requirement group administration out of the navigation column into a modal dialog, plus a per-row "add to group" action and a drag-to-group drop; **(V2)** split the `allocation-view` read object by row kind (`kind=requirement|element`, fixing the shared 500-row cap and the ineffective `element_subtree` filter) and expose the artifact `sort_key` on element rows; **(V)** add the `trees` connection view — requirement tree and architecture tree in one scroll container, allocation edges in the gutter, selection in the rows, collapsed filter bar, two new user preferences. Spec: [`../superpowers/specs/Archive/2026-11-08-navigationsbaum-und-verbindungsansicht-design.md`](../superpowers/specs/Archive/2026-11-08-navigationsbaum-und-verbindungsansicht-design.md).

## [2026-09-18-ui-dialog-und-button-konsolidierung.md](2026-09-18-ui-dialog-und-button-konsolidierung.md)
**Open — mostly superseded in practice; T-22 done, T-30 deliberately superseded (re-checked 2026-12-03).** UI consolidation plan from the 2026-09 audit (dialog footers, one button standard, attribute labels and order). The button block was effectively delivered through the design-system ratchet (violations ceiling 0). **T-22 is done (2026-12-03):** `WorkflowEditor/ConfirmDialog.tsx` is deleted and both real call sites (`WorkflowEditorContent` ×2, `EnforcementFlipDialog`) use `shared/ConfirmDialog`, preserving the `workflow-confirm-*` testids (`77` tests green). **T-30 is superseded by #1090:** the raw-name symptom was fixed by the definition-label chain in `FieldShell.tsx` (localized label → `label.en` → visible data-gap marker), not by an i18n override; adding one now would create a second translation layer over the workspace's own labels. Still genuinely open: the `artifactForm.field.*` keys (only 3 exist; `MarkdownTabGroup` can still render a raw name — that is T-31), the section-order curation (T-40) and the final acceptance. Checkboxes in the file are not maintained (136 open vs 8 checked).

## [UI_AUDIT_UMSETZUNGSPLAN_2026-10-20.md](UI_AUDIT_UMSETZUNGSPLAN_2026-10-20.md)
**Open — not started.** Execution plan for the 2026-10-19 UI audit (reuse, consistency, usability): P0 quick wins (comment ID bug, clipboard fallback, loading gates), tabs primitive, sidebar and inspector rebuild, tree move and hierarchy trees, attribute catalog. Only the audit and plan exist on main (PRs #1445, #1452); spot checks show none of the fixes are implemented yet.

## [2026-10-04-one-click-client-installation.md](2026-10-04-one-click-client-installation.md)
**Open.** Concept for one-command MCP + roles/skills installation per provider harness. Stage 1 (registry, installer/verifier, DE/EN client docs, CI drift gate) is implemented; Stage 2 (store/registry/npm publication, waves W1-W5) is drafted but unpublished and depends on external accounts tracked in #1230. Stage-1 residue (provider data-call proof) is self-reported, not independently verified.

## [2026-10-05-bugfix-hub-integrationen.md](2026-10-05-bugfix-hub-integrationen.md)
**Closed out — no open code or verification work (re-checked 2026-12-03).** Work plan for the external-boundary bug bundles B0-B5 (REST/MCP parity, provider robustness, plugin runtime, API contract, Honcho memory). All bundle issues are closed; the Honcho dialectic header (#1153) was closed **not-planned** on 2026-11-10 after the code-side header injection had already landed, and its follow-up regression #1247 was closed completed on 2026-11-20. The B5 memory/suggestion deliverables exist on main. The stage-2 publication belongs to the one-click plan and is not part of this scope. **Not done:** a live dialectic call against a real Honcho provider — no such run exists in this repo, and none is claimed here.

## [2026-10-21-plan-a-memory-und-suche.md](2026-10-21-plan-a-memory-und-suche.md)
**Code-complete; all nine linked issues already closed (re-checked 2026-12-03).** All 29 PRs of the memory and search plan (embedding provenance, backend-neutral settings, three-level memory injection with HARD_OFF, Qdrant artifact index with hybrid query and pgvector fallback, Honcho dream/derived search/summaries/webhooks, search mode and recall set) are on main (verified at PR/commit level). The nine issues the plan wanted closed after acceptance checking — #1317 #1336 #1337 #1339 #1314 #1334 #1316 #18 #1378 — are **all already `completed`** (2026-11-08…11-13), as are #1248, #1414, and the #1247 regression (2026-11-20); #1153 is `not planned`. There is nothing left to close. What remains is the live T1 proof of `memory.ask` (UNVERIFIED, user gate U-3 — needs a QS instance plus explicit user approval and has **not** been run) and the user-run Qdrant probe window (U-4).

## [2026-10-21-plan-d-deployment-dx.md](2026-10-21-plan-d-deployment-dx.md)
**Open for external work only.** All 15 repo PRs are merged (nginx security headers, promptfoo regression net, env-secret scan, setup/wipe tooling, client documentation, mcp-publisher pin, server.json host template, OpenCode npm package, seed_demo guard). The BluePencil hub/layer work package was overtaken by the removal of BluePencil from the repo (commit 1ad7ef17, 2026-11-02). Left: user-run publication gates tracked in #1230, the required-check setting for `prompt-regression` (UNVERIFIED), and issue housekeeping (#587, #1418 now moot).

## [2026-10-21-plan-g-qa-haertung.md](2026-10-21-plan-g-qa-haertung.md)
**Open, mostly delivered.** QA hardening for uid/workspace-FK integrity, deterministic list ordering and index, quiet outbox/compose behaviour, base-image digest pins, required/length/24px form fixes and the katex override are merged (about 17 of 20 PRs, verified at PR/commit level). **G5.2 is mostly done (re-checked 2026-12-03):** the NotFound page exists at `frontend/src/components/NavigationShell/NotFoundPage.tsx` with the `path="*"` route and a test, and the dialog focus-return is implemented via `Dialog`/`useFocusTrap` `triggerRef` with a regression test in `GoalsPage.test.tsx` — but **two G5.2 sub-items are still missing**: the `data-testid="artifact-not-found"` guard on detail routes with an unknown id (0 grep hits) and the ADR-create success toast (`adr.created` exists in no locale). Still unconfirmed: G5.3 doc clarifications (UNVERIFIED); PR 10 (async create embedding) is conditional and unconfirmed. 14 QA issues remain open (e.g. #1381, #1386, #1399-#1403, #1404, #1406-#1412) and need check-and-close or follow-up.

## Oberste Ebene — laufende Koordination und Entscheidungsdokumente (keine Pläne)

These three files are NOT implementation plans. They stay at top level because the plans that reference them are still open.

## [2026-10-21-backlog-umsetzung-index.md](2026-10-21-backlog-umsetzung-index.md)
**Live coordination index, not a plan.** Cross-plan index for the backlog plans A-G (waves, merge queues, migration-number reservations, shared DoD rules). Written against `b175c970`; almost all of its sequencing is now historical because the plans landed. Still referenced by plans A, D and G. Archive together with the last of them.

## [2026-10-21-entscheidungen-offen.md](2026-10-21-entscheidungen-offen.md)
**Live decision register, not a plan.** Register of the 54 user decisions the A-G plans needed, with options, recommendations and blocked work packages. The blocking ones were decided on 2026-10-22 and 2026-10-26 and are reflected in code; what stays open are a handful of user gates (U-1 required CI check, U-4 Qdrant probe window, U-5 publication accounts, U-6, ENT-F5 follow-up) and decisions made moot by the BluePencil removal. Archive with the plans.

## [2026-10-21-korrekturauftraege.md](2026-10-21-korrekturauftraege.md)
**One-shot work order, exhausted; kept next to the plans it corrected.** Stage-2 work order listing the 112 plan-specific and 11 shared correction orders (KA-*) derived from the technical and security cross-reviews of plans A-G. All were applied to the plans before implementation; the document has no remaining function beyond history and no live task.

## Archive/ — umgesetzt


## [Archive/2026-11-27-ap0-claude-hooks-evidence.md](Archive/2026-11-27-ap0-claude-hooks-evidence.md)
Evidence record, `status: done`. AP0 probe results for Claude Code 2.1.332 fully recorded (hook determinism, payload/env, async/HTTP behaviour, exit-code semantics); nothing left to implement. Archived 2026-12-02.

## [Archive/2026-11-21-artifact-transfer-plan.md](Archive/2026-11-21-artifact-transfer-plan.md)
Fully implemented, `status: done` (re-checked 2026-12-02). The completion note R6 records the five implementation packages (ZIP snapshot, full workspace clone, restore test incl. pgvector, type × format matrix, per-format E2E); the ReqIF export/import routes and `workspace_snapshot_service`/`import_service` are on main. Final CI ran in the delivery PR.

## [Archive/2026-11-19-trace-spine-footer-plan.md](Archive/2026-11-19-trace-spine-footer-plan.md)
All 4 slices implemented and on main (re-checked 2026-12-02): `TraceSpineFooter.tsx` + `useDerivationChain`, the two independent user toggles, the expand-past-5-stations behaviour, the per-module resizable tree (ADR-030) and the impact drawer on `/traceability`. The earlier "final PR/merge pending" note is stale — the code is in `main`.

## [Archive/2026-10-06-adr-019-umsetzungsplan-vorschlags-schleife.md](Archive/2026-10-06-adr-019-umsetzungsplan-vorschlags-schleife.md)
All planned features are implemented. ADR-019 is accepted and WP1-WP7 exist on main: Suggestion entity with RLS migrations, service and adapter registry, `suggestion.*` MCP tools and manifest entries, REST endpoints, the `suggest_links` producer, and the Reviews inbox UI. Deferred by design: other producers, retention, TraceLink field deprecation.

## [Archive/2026-10-07-umsetzungsplaene-1155-1201-1202-1204.md](Archive/2026-10-07-umsetzungsplaene-1155-1201-1202-1204.md)
All four lead topics are implemented. The suggestion loop (#1155) shipped via ADR-019, Hermes now talks to the server over MCP only (#1201/#1202), and Qdrant is an optional vector backend behind a vector port with a compose profile (#1204, ADR-020/022). All referenced issues are closed. Not re-checked at WP granularity: the individual WP-H* UI details of the Hermes dashboard tab (UNVERIFIED; covered by closed #1201/#1202).

## [Archive/2026-10-15-frontend-audit-fixes.md](Archive/2026-10-15-frontend-audit-fixes.md)
All phases 0-8 are implemented and merged (PRs #1426-#1431, #1440, #1441): timer-leak and memo fixes, safeStorage consolidation, list/form scaffolding reuse, type-barrel split, god-component decomposition, WCAG fixes with an axe smoke gate, and design-system ratchet burn-down. The ratchet ceilings have since reached zero.

## [Archive/2026-10-21-plan-b-se-modell.md](Archive/2026-10-21-plan-b-se-modell.md)
**Archived on PR/commit-level evidence — verified at PR/commit level, not line by line.** Every PR-B1..PR-B20b has a commit or deliverable on main: SE attributes filled by seed and interview, `validates` link type and validation coverage and VCRM method, the function element with `performs`/`satisfies` in the catalog, ADR-004 accepted, advisory quality assessment (model, prompts, REST/MCP, audit rules, UI badge), and Milestone as the only B6 entity. Issues still open: #879 (Milestone model/API/UI is merged in PRs #1672-#1674, the issue was not closed). The operational QS seed-backfill step is not repo evidence (UNVERIFIED).

## [Archive/2026-10-21-plan-c-ui-ux.md](Archive/2026-10-21-plan-c-ui-ux.md)
**Archived on PR/commit-level evidence — verified at PR/commit level, not line by line.** PR-C1..PR-C16 were all found as commits: ErrorBoundary no longer leaks raw errors, buttons follow the size/radius token standard with a per-route E2E gate, the three-level preference service (REST, MCP, generic settings UI) carries readable-ID visibility with a contract migration, the markdown toolbar, inspector fixes, TestCase trace panel, profile/review i18n and collapsible sidebar groups. Issues still open: #186 and #85 (plan prescribes close with comment), #946 (replaced by BluePencil, which has since been removed from the repo), and #598, #1094, #1287, #801 (deliverables merged, verify and close). No missing code work found.

## [Archive/2026-10-21-plan-e-security-api.md](Archive/2026-10-21-plan-e-security-api.md)
All planned features are implemented except E2.5, which was decided against and is documented in code (`rest_api/conditional_requests.py`: those families support body `expected_version` -> 409 only). The API-key fence, the honest API contract (If-Match, OpenAPI conditional declarations, typed schema with a zero-fallback ratchet, list-parameter declarations) and TOTP two-factor for staff (models, login step, enrollment API, break-glass reset, enforcement cutover command, UI) are on main. Archived on PR/commit-level evidence — verified at PR/commit level, not line by line. Operator step outside the repo: switching MFA to `required` after `mfa_enforce_cutover`.

## [Archive/2026-10-21-plan-f-dokumente-baselines.md](Archive/2026-10-21-plan-f-dokumente-baselines.md)
**Archived on PR/commit-level evidence — verified at PR/commit level, not line by line.** All planned features of F1-F4 are implemented: central link validation and issue/risk link types, linkable diagrams, lossless row import, baseline capture completeness, baseline tags, additive rollback via change request (ADR-025), the Document artifact with lifecycle/freeze/REST/MCP/UI, and WorkItem with inline anchors and resume state. Archived for its own PR scope only. Issue still open: #1374, which stays open for the separate F5 projection/adoption package (ENT-F5=a, not yet specified).
