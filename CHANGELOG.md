# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.9.0-beta.18] — 2026-12-26

### Fixed
- fix(release): the `v1.9.0-beta.17` Docker CI gate exposed four pre-existing full-CI failures on `main` (#2664) — the `risk.reset_override` MCP tool is now exported to the tool manifest (380 tools, 52 prefixes, 207 write entries) with updated policy baselines and counts; the risk reset-override 200 response documents the additive reaction-rule `warnings`; import idempotency aborts receive the request fingerprint again so CSV/ReqIF failure paths return their 400/422 result envelopes instead of raising `TypeError` (500); the reaction-rule modules are recorded in the existing architecture import-cycle allowlist.
- fix(docs): remaining 379-tool references in `AGENTS.md`, `CLAUDE.md`, `README.md`, `docs/agent-templates/README.md`, `clients/registry.yaml` and `docs/api/MCP-SURFACE.md` updated to the 380-tool manifest, the MCP surface §2 table was regenerated, and reset-override reuses the existing `RiskUpdateResponseSerializer` schema so the OpenAPI contract snapshot stays stable (#2665).

## [1.9.0-beta.17] — 2026-12-26

### Added
- feat(reaction-rules): tenant-wide reaction rules are shipped end to end (#2603) — computed fields, hooks, jobs, UI and release gates, backed by the spec/plan/review/system-audit docs (#2599); the deferred minors from the reaction-rules backlog are closed in #2604.
- feat(prompts): prompt IntelliSense, git prompt libraries and an actor filter (#2598).
- feat(risk): manual overrides can be reset through the full stack — transport (#2632), risk editor action (#2634), serializer/facade guard (#2636), and the MCP `risk.reset_override` twin with parity fixtures (#2637).
- feat(mcp): the MCP surface now publishes 379 tools in 52 groups; `docs/FEATURE_CATALOG.md` and the generated surface docs are refreshed (#2635).

### Changed
- refactor(risk): `Risk.severity` is computed by the one shipped tenant-wide `risk_severity` reaction rule (same matrix as `Risk.score_to_severity`) and is nullable — empty means "nicht bewertet" (SPEC-reaction-rules 7.4, A-04/A-05). **Deliberate contract break (#1707):** a client-supplied severity that deviates from the matrix is no longer rejected via `editable="automation"` but accepted, kept and recorded in `Artifact.manual_overrides`; a matrix-conforming value counts as computed (an explicit empty severity on a service path clears the value). `editable="automation"` keeps refusing non-overridable computed fields for every other rule. Existing values stay; ones that deviate from the matrix are marked manual at introduction, which ends their automatic recomputation. Read surfaces treat an empty severity as "not assessed": SE metrics report an extra `unassessed` bucket instead of counting it as `low`, exports emit an empty cell, and the severity query can select the unassessed rows.
- chore(ci): the staging/production deploy workflow was removed (#2596); dependency floors and lockfiles were consolidated (#2631) plus Dependabot bumps for TypeScript, Playwright, React types, Vite, eslint, react-router-dom, tanstack-virtual, CodeQL action and Pages artifact.

### Fixed
- fix(audit): MEDIUM audit sweeps parts 2–4 are addressed — frontend accessibility/state fixes from #2520 and #2521 (metric history, localized settings labels, MFA heading, stale glossary terms, admin-banner markdown, reorder errors, in-flight workspace writes, CSS specificity/tokens, time/date formatting, review-view radio group, confirm/overlay behaviours, tooltips, touch targets, live regions, menu keyboard semantics, trace-link routes/pagination, comment drafts) and backend `application` fixes from #2522 (CSV formula neutralisation incl. newline/whitespace, capture rate-limit fields, command/log filters, change-impact anchor/hop handling) landed as tested PRs (#2645–#2656, #2662).
- fix(audit): low-severity audit batches (#2605, #2606, #2608, #2609, #2610), the deferred reaction-rule minors (#2604), unused-import/file-read cleanup (#2630) and the style/JS audit follow-ups (#2640, #2641) are applied; #2607 fixes the 429 fake logout and binds admin RBAC gates.
- fix(auth,import): API-key scope is enforced on document view and import fingerprinting aborts correctly on failures (#2644).
- fix(helper): removed shell-injection paths, stale verdict handling and ambiguous patch selection (#2642).
- fix(api): suggestion decision rows are locked and expired dedup is skipped (#2639); plugin HTTP error bodies are normalised in the MCP client (#2633); the gunicorn recycle threshold is raised for single-worker deploys (#2612).

## [1.9.0-beta.16] — 2026-12-21

### Added
- feat(workflow): interviews are first-class workflow items (#2592) — a session had the `interview_default` graph but could not move through it: transitions only happened as a side effect of formalize/abandon, there was no transitions surface in REST, MCP or the UI, and the engine state was not guaranteed at start. `start()` now registers the state in the session transaction, `GET|POST /interviews/{id}/transitions/` and `…/workflow-history/` reuse the generic workflow machinery, MCP gains `interview.transitions`/`interview.transition` (375 → 377 tools), and the detail pane renders the workflow status editor. The backfill covers interviews now, and its four application-model passes no longer run through the tenant-scoped manager (they raised `TenantContextNotSetError` outside a request).
- feat(shell): a throttled API answer is now visible instead of silent (#2578) — `api/client.ts` reports an exhausted 429 retry budget through a framework-free bus, and a shell-level dismissible notice names the cause and offers "retry" (which invalidates the active queries). Previously every affected route kept showing "Laden…" with no message and no way out.

### Changed
- chore(capture): the extractor's classification rules are unambiguous (#2503, #2504) — a reversal/withdrawal is "never an update" (it is a ChangeRequest plus the artifact that carries the new state), and a first-person wish stays a StakeholderNeed unless the same message states a verifiable obligation. Both are pinned by prompt-content assertions; the reported hit rates still need a fresh measurement, because #2577 fixed the undeclared placeholders that made the prompt ineffective when they were measured.
- feat(workflow): the transitions surface predicts the "separation of duties" refusal (#2503) — `GET …/transitions/` (REST and the MCP twin) now carries `allowed`/`reason` per transition, reusing the existing gate function instead of a copy, so a requestor sees why their own change request cannot be decided instead of burning a 403.

### Fixed
- fix(api): a `PATCH`/`POST /requirements/` that sends `acceptance_criteria` text together with the echoed empty `acceptance_criteria_items: []` no longer discards the text (#2590) — the edit form now omits an unchanged criteria list, and the server ignores an empty list next to a non-empty text while an empty list on its own still clears it.
- fix(outbox): a stale-claim reclaim no longer burns the publish retry budget (#2588) — `reclaim_count` (migration `application.0043`) tracks lost workers on its own budget (`MAX_RECLAIMS=20`), so a restart storm can no longer bury a healthy event in the DLQ after five reaps; the poison-message guard stays in place, `/health/ready` reports `outbox_reclaims`, and `manage.py requeue_outbox_dlq` drains the backlog idempotently (dry-run by default).
- fix(a11y): the placeholder-only inputs on `/system-settings` carry a programmatic label (#2579), including the delete-confirmation field of the same route.
- fix(a11y): the table/list select checkboxes meet WCAG 2.2 SC 2.5.8 (#2580) — the 24×24 floor moved onto a wrapping label while the 13 px glyph and the table row height stay unchanged.
- fix(a11y): the heading outline of `/`, `/traceability`, `/import`, `/settings`, `/system-settings` and `/attributes` no longer jumps h1→h3 (#2583) — section headings are `h2`, the nested levels were pulled along, and a new outline test pins "no skipped level" per file.
- fix(ui): the primary-fill ratchet counts the `background-color` long-hand exactly like the `background` shorthand (#2582) — 23 + 34 = 57 measured, so the long-hand is no longer an invisible escape hatch.
- fix(ui): the last hand-rolled page toast moved onto the shared `useToast()`/`<Toast>` primitive (#2585), and the hex scanner now strips trailing `//` comments, so an issue number no longer counts as a colour (17 → 14 occurrences, 3 → 2 files).
- fix(health): the Qdrant artifact-index probe no longer pins `/health/` to `warning` (#2587) — one `get_collection` per collection instead of `count` + `get_collection`, a bounded rotating 64-collection window, and a deadline-truncated run reports `complete=false` / `sparse_ready=unknown` instead of raising and publishing no numbers at all.
- docs(ui): `UI_STYLE_GUIDE.md` matches the enforced frontend state (#2581) — React 19, CSS Modules instead of inline-style examples, `--font-size-xs` documented as existing, and §10 documents the real `useToast()`/`<Toast>` API.

## [1.9.0-beta.15] — 2026-12-19

### Added
- feat(shell): the shell gates routes on the workspace bootstrap (#2341, #2569) — a route that needs a workspace renders only after the bootstrap has resolved, so a deep link no longer mounts a page against a half-initialised workspace.

### Changed
- refactor: repowise hotspot stabilization over 22 files (#2540), plus the memory backend contract (#2541), the shared ReqIF attribute contract (#2542) and the requirement delete dialog (#2543) extracted into their own modules; the PRs pin their contracts with tests.
- chore(deps): Dependabot consolidations and bumps — 11 bumps in one PR (#2562), `openai >=3.68` + `pyotp 2.12.5` (#2563, #2546, #2552), `jsdom 31.3.0` with adapted assertions (#2564, #2551), `@xyflow/react 13.1.0` including the padding migration (#2565, #2548), `anthropic 2.20.0` (#2550), `uvicorn` (#2547) and `github/codeql-action/upload-sarif` (#2544).

### Fixed
- fix(audit): the 205 HIGH findings of the code/API audit are swept (#2566, #2518) — frontend: list pages paint incrementally (#2514), a background refetch keeps the content visible (#2515), blocked/invalid create-dialog submits are explained (#2516), prompt overrides that differ from the inherited value are marked (#2517), stale test-case/memory/diagram responses are invalidated before they repaint, drafts and edits survive reloads, and swallowed errors are surfaced; backend: RBAC and tenant scoping where a list, assignment or derive path was ungated (`needs`, `issue`, `risk`, `workspace` preset switch, `context`, `baseline`, `adr`), MCP tools require every target parameter to agree on one workspace, webhooks refuse redirects and dead-letter permanent failures, the admin bootstrap and JWT decoding are hardened, `ReviewPolicy` uniqueness is nulls-not-distinct, and diagram/ICD/import/baseline writes keep their invariants (omitted canvas, partial payloads, short CSV rows).
- fix(audit): the MEDIUM sweep batches 1–13 (#2567, #2519) are applied across the REST API (bounded retries, empty-body parsing, followed key pages, normalized bulk errors, 409 rebase, real workflow state names, safe downloads, paged roster and milestones), admin (fresh previews, live progress), ADR (saved record passed, scoped detail cache, stable refresh, in-flight guards), allocation (selection sync, artifact id space, write guard, requested-workspace field gating) and architecture (real workspace, derive guards, list error), plus UI exclusive states, busy hints, form submit and typed errors.
- fix(e2e): the E2E triage findings are fixed (#2568) — the specs wait for the workspace bootstrap before interacting instead of racing it, the backend 500s they surfaced are fixed, the UI gets a real workspace guard and a contained connections overflow, and the SE test status is regenerated.
- fix(android): the Android HIGH queue is worked off (#2569, #2518) — the host binding fails closed when unreadable, credentials are redacted and a fingerprint sink is required, the transcript is durable before the audio file is deleted, the server-url policy test is variant-aware, recognizer and capture failures are contained, and a lost passphrase plus the car coroutines are guarded.

## [1.9.0-beta.14] — 2026-12-15

- fix(ui): a workspace prompt override now names the value it inherits from next to its origin badge, and the source badge can disclose the inherited body (#2506)
- feat(ui): the API-key settings manage the full issuance surface (#2501) — scope, principal/agent label, tool-group curation, workspace fence, capture right, workspace/expiry metadata in the list and a capture toggle that PATCHes the key
- fix(capture): the extraction contract marks required fields with a trailing `*` and the prompt forbids read-only fields (ids, `status`, `level`, `parent_id`, `version`, timestamps, owner/reporter) in a proposal (#2502) – a field the workspace requires is now filled in the same call instead of failing on accept, and the writable contract is the complete list.
- fix(capture): a first-person wish is captured as a `StakeholderNeed` first and never replaced by its derived `Requirement` (#2503), and a reversal is a `ChangeRequest` even when the earlier artifact is not in context, still emitting the artifact that carries the new state (#2505).
- docs(clients): the `artefakt-ableitung` skill maps `WorkItem`/`MainGoal` cues, lists what is not captured at all (`Milestone`, `Baseline`, `Diagram`, `RequirementBundle`, `TestRun`) and advises one complete typed create over create-then-update (#2504).

## [1.9.0-beta.13] — 2026-12-14

### Added
- feat(api-keys): an agent API key may be **global** (empty `workspace_ids` = the whole tenant) instead of being rejected as a missing fence; a non-empty fence must still be canonical UUIDs. The issuance UI replaces the checkbox wall with a scope choice ("Global" default, "Selected workspaces" with a searchable, bounded list) and no longer blocks agent keys on a workspace, so the server's own capture right and expiry rules stay the only requirements.
- feat(capture): `Icd` and `WorkItem` are capture types too (D4/D5) – an interface proposal resolves its two architecture elements from ids or titles (ambiguous/unresolvable endpoints refuse the create), a work item resolves its owning document, kind and title; the type-coverage guard now needs only `Diagram` as a documented gap.
- feat(hermes): the dashboard tab grows the missing read and interview surfaces (B1/B2) – an artifact browser (search + type-specific detail for 16 types) and interview start/answer next to chat/formalize/abandon; the old IDE panel is marked deprecated in favour of the tab.
- feat(hermes): the dashboard tab gets a listen card (C1/C2) — local switch on/off (with the explicit selected workspace, never guessed), active scope and state path, queue/captured/failed counters and the workspace `capture.enabled` switch read over MCP; the card states that it controls the machine running the dashboard, so a client elsewhere stays read-only.
- feat(capture): `MainGoal` and `Document` are capture create types too (D2/D3) — the extraction prompt names the overarching ambition and requires a `kind` for a versioned document, and both materialise through their production create services. A drift guard (`test_capture_type_coverage`) keeps `CAPTURE_CREATE_TYPES | CAPTURE_TYPE_GAPS` equal to `ARTIFACT_TYPE_MODELS`, so a new artifact type cannot silently miss chat capture; `Icd` and `WorkItem` are recorded gaps (D4/D5).
- feat(capture): a defined term can now be captured as a `GlossaryTerm` proposal (#2484) — the create adapter already existed but the type was withheld; the prompt's "only for an explicitly defined term" rule is what keeps the glossary from becoming a junk drawer, so the proposal is now materialisable. Plan for the remaining artifact types: `docs/plans/2026-12-14-hermes-real-plugin-and-capture-coverage.md` (package D, with a drift guard against `ARTIFACT_TYPE_MODELS`).
- feat(hermes): the Hermes plugin registers a real `reqogniloom` delegation backend and the canonical process skills through the host seams instead of copied agent definitions — `delegate_task` gains a per-task `option` enum of the ReqogniLoom agent roles (`requirements`, `architect`, `tester`, `risk`, `ccb`, `support`) routed to models from `delegation.backends.reqogniloom` (only names/descriptions reach the model), and `ctx.register_skill` points at the installer-maintained skill files; a Hermes core without `agent.delegation_provider` degrades with one warning. Plan: `docs/plans/2026-12-14-hermes-real-plugin-and-capture-coverage.md` (package A; B is planned).
- feat(capture): listen state can be scoped per repository — the relays (OpenCode, Claude Code, Antigravity, Hermes) resolve a repo-local `.reqogniloom/listen/listen.json` at the git root before the machine-wide `~/.reqogniloom/listen`, so one project can capture while another stays off and their queues never mix; `reqogniloom-listen on <workspace_id> --repo` creates the override, `off --repo` removes it (`REQNILOOM_LISTEN_DIR` still wins).
- feat(ui): the workspace capture switch has its own section in the LLM & Prompts tab instead of an unlabeled raw key in the appearance preference list — a checkbox for `capture.enabled` (ADR-032) with the inherited source and the reminder that the client-local listen switch and the key's capture right must be on too.
- feat(ui): the global search understands filter language and suggests it while typing (#2477) — "offene Anforderungen ohne Testfall" is parsed into type/status/coverage filters (DE and EN vocabulary), each interpretation is shown as a removable chip, and a Requirement-only sentence is answered from the real requirement list plus the coverage report instead of similarity search; other intents keep the search call with post-filters, and the suggestion rows share the existing combobox keyboard contract.
- feat(clients): the canonical skill set now ships `artefakt-ableitung` (#2486) — an everyday-language mapping from conversation signals ("kostet CPU", "fliegt raus", "rot heißt kein Release", "Events über WebSocket") to the right artifact type (Risk, ArchitectureElement, Icd, ChangeRequest, TestPlan, TestCase, Issue, Adr, StakeholderNeed, GlossaryTerm, Goal), packaged into Claude Code, Antigravity, OpenCode, npm, Codex and Hermes; the existing process-skill descriptions (risk-derivation, test-lifecycle, ccb-approval-and-baseline, vmodell-decomposition) also trigger on plain engineering talk, the skill and the capture prompt now spell out type PAIRS (Bug -> Issue AND Risk, wish -> StakeholderNeed AND testable Requirement, test description -> TestCase AND TestPlan) so structure types do not displace base types (#2488), and the client capability matrix no longer hardcodes a skill count.
- feat(ui): `/test-plans` gives the TestPlan artifact its first surface (#2448) — the generic artifact table (definition-driven columns, filters, saved views, inline edit) plus the workflow-transition dialog on the status column, so a plan an agent created is readable and approvable by a human.
- feat(ui): `/change-requests` lists Change Requests and opens the existing detail view (#2449); `/suggestions` and `/inbox` now resolve to the suggestion inbox instead of a 404 (#2450) — the inbox stays mounted inside the review surface (ADR-019 O6), aliased with `initialMode="suggestions"`.
- feat(capture): a captured message may now create `Risk`, `TestCase`, `Issue` and `Goal` proposals too (#2440) — the create-type list matches the types already offered as update context, so 8 of the 13 artifact types can be born from chat instead of Requirements only; types without a production create adapter stay out.
- fix(traceability): `manage.py check_artifact_backing --fix` repairs legacy rows without a backing `Artifact` (e.g. a `GlossaryTerm` with `artifact_id: null`, which could not be a TraceLink endpoint) instead of only reporting them; workspace-less rows stay skipped (#2454).
- fix(api-keys): `capture_enabled` is part of the key metadata (`GET /api/v1/api-keys/`, `.../<pk>/`) and togglable via `PATCH /api/v1/api-keys/<pk>/` (#2456) — owner-scoped like revoke, effective immediately (no cached claims), so the ADR-032 capture right no longer needs a database admin.
- fix(traceability): a `ChangeRequest` is wireable again (#2443) — `references` accepts it as a source (`ChangeRequest -> *`) and `documented-in` accepts `ChangeRequest -> Document`; both the built-in catalog and the stored tenant/workspace definitions (data migration `0018`) are updated, so existing installations get the pairs without a re-provision.
- fix(docs): the `test_plan.*` MCP group delivers 6 tools (create/read/update/outdate/reactivate/query), not 7 (#2433) — the `1.9.0-beta.12` section and its release report now state the real number, matching `docs/agent-templates/tool-manifest.json`
- fix(mcp): a missing, typo'd or malformed target id on a `*.delete`/`*.update` answers JSON-RPC `-32602 INVALID_PARAMS` (HTTP 400) instead of a `200` result flagged `isError`; a foreign but resolvable id keeps the `-32001`/`403` fence (#2434)
- fix(icd): `PATCH /api/v1/icds/{id}/` persists `name` (the manager merged every contract field except it, so the call answered `200` with a bumped version and the old name), and a payload that changes nothing no longer records a revision or advances the version counter (#2435)

### Fixed
- fix(release): re-pin the first-party images to the published `1.9.0-beta.14` digests and clear the stale `unpublished_version` exemption, so the registry gate stays green after the beta.14 image push.
- fix(capture): a proposal that names an architecture endpoint or owning document which does not resolve is dropped at capture time as `invalid` (D4/D5) instead of parking an unmaterialisable suggestion in the inbox — the same resolution the accept adapter runs, shared as `resolve_icd_fields`/`resolve_work_item_fields`, so no placeholder pair and no orphan work item can be created.
- feat(hermes): the dashboard artifact browser follows pages ("Load more", deduplicated) and shows comments and trace links for the opened artifact (`comment.list`/`traceability.query` on its backing Artifact id); O1 decided: the tab stays Plain-JS without a build step.
- ci(android): the debug APK's cleartext-HTTP permission is asserted on the built artifact (`aapt2` dump of `AndroidManifest.xml` and `res/xml/network_security_config.xml`) instead of trusting the two debug overlays to survive a refactor (SEC-04/DEV-13) — the debug APK for LAN dev stacks must keep `usesCleartextTraffic=true` and `cleartextTrafficPermitted=true`, while the release stays HTTPS-only.
- fix(release): re-pin the first-party images to the published `1.9.0-beta.13` digests (`scripts/release_digests.py resolve` against GHCR) and clear the stale `unpublished_version` exemption, so the registry gate in the agent-templates job stops failing on `main` after the beta.13 image push.
- refactor(ui): `ChangeRequestDetailView` is split into the transitions section, the addendum editor and the audit-findings table (repowise health finding, CCN 104 / 831 lines) — each is its own component with props, the container keeps every hook and request; no behaviour change, the 48 change-request tests stay green.
- fix(api): MainGoal responses carry a derived one-line `title` (#2492) — the type is the only artifact with no title column (it stores free-text `content`), so a generic list that reads `title` showed `null` and the row could not be addressed in review/audit; REST, MCP and the serializer now expose the first non-empty line (capped at 200 chars) next to the full `content`.
- fix(clients): the `ccb-approval-and-baseline` skill also triggers on everyday baseline requests (#2490) — "lege eine Baseline an", "friere den Stand ein", "Vergleichsstand" now map to `baseline.create` instead of requiring requirements jargon.
- docs(api): the `requirement_bundle` REST parity is documented on the architecture route (#2491) — `GET /api/v1/architecture/{element_id}/requirement-bundle/`, `/bundle-compression-status/{task_id}/` and `/attribute-schema/`; a `/requirement-bundles/` collection does not exist by design.
- fix(clients): the listen relay also reads the legacy `REQOGNILOOM_QS_PROVIDER_TOKEN` (#2442) — older installs exported that name, which the relay never read, so `/reqogniloom-listen` reported `Server switch: unknown`; `REQOGNILOOM_API_KEY` stays the documented variable. Publishing the npm package remains the external blocker (#1230).
- ci(client-smoke): a `negative_control` dispatch input proves the auth path fails closed (#2424) — with it on, a deliberately broken API key must be rejected by the MCP probe or the run goes red, so the acceptance criterion is reproducible instead of a manual claim.
- fix(icd): an ICD can no longer be persisted without a usable title (#2487) — `IcdManager.create_icd` trims and rejects blank/overlong names at the write boundary (mirroring PATCH), REST rejects whitespace-only names with 400, `ArtifactService.resolve_artifact_titles` resolves `Icd.name` (so TraceLink/traceability rows no longer render an empty/`null` title), and the UI marks legacy titleless rows as "Unbenannt"/"Untitled" and lets the new-version form edit the name via the existing PATCH path.
- fix(capture): the extraction prompt chooses the most specific artifact type instead of defaulting to Requirement/Glossary (#2480–#2484) — components/boundaries map to ArchitectureElement, hazards and maintenance burdens to Risk (plus Issue for observed symptoms), CI gates and acceptance strategy to TestPlan, and GlossaryTerm only for terms the message actually defines; TestPlan is now a capture create type. Icd/TestRun/Document stay out: no production create adapter exists for them (TestRun is not an artifact at all).
- fix(capture): a change statement (reversal, withdrawal, CAPA instruction) can be captured as a `ChangeRequest` (#2474) — the type gained a production create adapter (the same `create_change_request` REST/MCP use) and the extraction prompt tells the model to prefer a CCB record over silently rewriting an artifact; the prompt also lists enum options and guards multi-object messages.
- fix(ui): a workspace-scoped 403 revalidates the workspace list once instead of leaving the UI on an unreadable remembered workspace (#2472) — the active id is persisted while the list it is validated against may be a 30-minute session cache, so a stale selection now falls back to a readable workspace instead of producing permanent 403s.
- fix(attribute): `document.*` writes run the attribute-definition gate on **both** transports (#2469) — the MCP group never called `validate_artifact_write` and the REST ViewSet had no `attribute_item_type`, so a required or out-of-rule extended value was accepted there while every other artifact type rejected it.
- ci(client-smoke): the real-client smoke matrix provisions Claude Code (`@anthropic-ai/claude-code`) and Codex (`@openai/codex`) instead of only OpenCode; the Hermes leg is removed (no reproducible `hermes` installer in this repo) and Antigravity stays manual (#2424, E5 decided 2026-12-14: documented manual acceptance, no hosted runner has `pclmulqdq`).
- docs(clients): the Stage-2 checklist no longer asks to replace a `<host>` placeholder in `server.json` — it already uses the `{host}` URL template that the install provides (ENT-D6 = A) (#1230).
- fix(capture): the extraction prompt advertises every enum field with its catalogue options (e.g. `stakeholder [customer|end_user|operations|maintenance|regulator|supplier]`) and a `StakeholderNeed` proposal persists `stakeholder` on its backing Artifact through the shared gateway (#2457) — previously the field was rejected as unknown, so every captured need had `stakeholder=[]`.
- fix(mcp): a workspace-fenced API key's `tools/list` resolves roles inside its fence instead of hiding every write tool (#2467); `tool_groups: ["*"]` now means every group instead of the one tool an exact-prefix match left.
- fix(mcp): an unknown tool name suggests the nearest valid tools (or lists the group) instead of a bare "not found" (#2465).
- fix(api): `POST /workspaces/{id}/members/` accepts the GET shape `roles: [x]` when it carries exactly one role and rejects a multi-role echo with a clear message (#2464).
- fix(api-keys): reaching the active-key limit answers 400 with `details[0].active_keys` (id, name, created_at, last_used_at), so the caller can revoke the oldest key instead of being stuck (#2463).
- fix(traceability): a `derives-from` cycle rejection names the exact chain (Artifact ids) instead of a bare "Cycle detected" (#2460) — the link columns carry Artifact ids, not the entity ids a REST read returns, which is why a manual search for the entity ids finds nothing.
- fix(capture): the extraction prompt demands one proposal per distinct object (a "four bedrooms, two bathrooms and an office" sentence must not collapse into one artifact) and forbids Document artifacts for conversation notes (#2458, #2459).

## [1.9.0-beta.12] — 2026-12-13

### Added
- feat(test-plan): first-class `TestPlan` test-strategy artifact (#2329) — ISTQB CTAL-TM fields (test levels, entry/exit criteria, risk class, environments) as real model columns, n:m traceability to TestCases and Requirements through the generic `references` link type, and a `test_plan_default` workflow (`Entwurf → In Prüfung → Freigegeben → Archiviert`) that freezes content on approval; `TestPlanService`, `REST /api/v1/test-plans/`, the MCP `test_plan.*` group (6 tools), baseline capture/rollback, artifact indexing, and a `references` data migration for existing tenants and workspaces. The MCP catalogue exposes **375 tools in 51 tool-group prefixes** (was 366 in 50); no frontend surface in this cut
- feat(attribute): Requirement gains the PMBOK planning attributes `due_date` (date), `effort_hours` (number), `milestone_id` (reference), `budget_eur` (number) and `sprint` (text) as extended attributes in a new `planning` section — presets and workspace attribute definitions stay the steering mechanism, no model migration (#2330); a data migration merges them into existing global and workspace definitions
- feat(coverage): the requirement coverage report publishes a target and a verdict (#2331) — additive `target_ratio` (a 0…1 ratio, `percentage` stays 0…100) and `status_light` (`ok`/`warn`/`critical`, derived in one place for REST and MCP), plus `uncovered_requirement_ids`; the target comes from `WorkspaceThresholdConfig.traceability_coverage_min` when set, else `settings.COVERAGE_TARGET_RATIO` (default `0.8`) — and the traceability view shows the same traffic light, never colour-only
- feat(mcp): delete parity (#2334) — `architecture.delete`, `diagram.delete`, `document.delete`, `icd.delete`, `link_type.delete`, `needs.delete`, `requirement.delete`, `test.delete` and `work_item.delete` now exist next to their `outdate` twin, so every soft-deletable entity can be deleted by name; a tool-argument error answers JSON-RPC `-32602 INVALID_PARAMS` instead of a `200` result flagged `isError`
- feat(ui): the prompt editor shows where the effective prompt body comes from (#2347) — builtin, git-pinned (with ref and resolved commit) or local, plus the workspace override, so a rendered prompt is attributable without reading the API
- feat(ui): the test-case create dialog links a requirement inline (#2354) and the architecture create dialog offers element type and parent (#2353); the requirement picker in both keeps its first option active for keyboard users
- feat(ui): focus mode is discoverable from every page header instead of a hidden shortcut (#2348)
- docs: `docs/FEATURE_CATALOG.md` is generated from the workflow item types, artifact backing, both URLconfs, the MCP manifest and the navigation shell, and refuses to render on an unresolved reference, an undocumented router collection or MCP group, or an unclassified REST alias; `scripts/tests/test_feature_catalog_drift.py` is the drift gate (German prose, English identifiers)

### Changed
- **breaking** (API, #2351): `POST`/`PATCH /api/v1/testcases/` applies `linked_requirement_id` inside the TestCase transaction instead of a best-effort view-side follow-up. An unknown, cross-workspace, outdated or non-`Requirement` target now answers `400 VALIDATION_ERROR` with `details[0].field = "linked_requirement_id"` and writes **nothing**, where it used to answer `201` with no link and no signal. The response's `verifies_link_id` is removed and replaced by the read-only `linked_requirement_ids` list (always present, sorted, `[]` not null); sending `linked_requirement_ids` in a request body is rejected as read-only. PATCH semantics: omitted = unchanged, `null` = remove the Requirement-target `verifies` links, UUID = ensure exactly one (an anchored edge stays `409 ANCHORS_PRESENT`, an agent's own proposal stays `403 PERMISSION_DENIED`). `linked_requirement_id` accepts the Requirement id and, for backward compatibility with the old view, its artifact id. A link-only change does not bump the TestCase version/ETag. REST only: the MCP `test.create` counterpart (`linked_req_id`, `backend/mcp_server/tools/tests.py`) still swallows a failed link (201 with no edge) and does not validate the target type; aligning it with this contract is a separate MCP follow-up.
- **breaking** (deployment, #2339): `corsheaders`' `CORSMiddleware` is now actually wired into `MIDDLEWARE`, so the existing CORS settings reach `/api/` responses — and `CORS_ALLOWED_ORIGINS` is validated at startup: `*`, `null`, or an entry carrying a path or trailing slash now aborts boot with `ImproperlyConfigured` instead of being silently inert. `CORS_ALLOW_ALL_ORIGINS` is pinned to `False` and no longer env-configurable
- **breaking** (API, #2361, #2332): one `page_size` semantics across the API. `page_size < 1` and non-integers answer the canonical `400 VALIDATION_ERROR`; an over-large value is clamped to the endpoint ceiling and the applied size is echoed, so `page_size=0` no longer means "all rows" on some endpoints and "no rows" on others. `page` is validated by the paginator itself (no more `404 Invalid page.` for a malformed value), a non-paginated endpoint rejects `page`/`page_size` instead of ignoring them, and the allocation view paginates like the rest. In the same seam, a flat extended attribute is folded into `custom_fields` before any serializer runs (`400 Unknown field` for a definition-rendered form), and `actor` fields (`owner`/`reporter`) validate their wire shape instead of accepting a bare string or UUID and persisting nothing
- fix(api): the workspace list is scoped to the workspaces the caller can actually read (#2341) instead of every workspace of the tenant; the shell, banners and settings follow the scoped list, and a workspace bootstrap no longer remounts the shell
- fix(ai): provider, router, memory and event-bus timeouts are derived from one budget instead of disagreeing per layer (#2333) — documented in `docs/AI-TIMEOUT-BUDGET.md` and covered by an alignment test
- fix(api): the AI derivation endpoint schemas describe what the routes actually return (#2335) — request/response bodies, error paths and the goal surfaces are documented instead of guessed
- perf(ui): the traceability view stopped fanning out per node and the workspace list is cached for 30 minutes in `sessionStorage`, invalidated by the workspace-create path (#2342); trace labels are batched server-side and attribute definitions are cached per workspace (#2344); the OpenAPI document is served with `ETag`, `If-None-Match` and gzip (#2358)
- perf(api): `ArchitectureService` filters `status`/`search` in SQL instead of materialising the workspace (#2332/AUD-003), and the change-request list no longer issues one ORM query per row (AUD-002)
- refactor (AUD-001, AUD-013, AUD-014/015/017): memory self-service goes through `MemoryEntryService` so the active backend and the audit trail see the write; the four divergent admin gates collapse into one `auth_tenancy` helper with explicit variants; the seven-times-copied auth-context, nine-times-copied UUID coercion and six-times-hand-rolled tenant arming become shared primitives — the REST workflow mixin, the `ToolRegistry` workspace check and the test-run loop now go through service/lookup seams instead of direct ORM reads (AUD-005, AUD-006, AUD-004)
- test(e2e): the drag-allocate and trace-link specs are deterministic instead of order-dependent (#2326), and the E2E workspace pin invalidates the workspace-list cache before it pins a workspace
- ci(release): the four client-publish workflows (`npm`, Claude Marketplace, MCP Registry, client artifacts) run the same fail-closed `required_reviewers` preflight as the container and APK pipelines, `release-client-artifacts` publishes a `SHA256SUMS` over exactly the four tarballs and self-checks it, and the codex package carries `VERSION` in its snippet header like the other clients (ADR-017); the Android release APK moves behind the `release` environment, so a `v*` tag push no longer publishes an APK without an approved deployment
- chore(deps): Dependabot and batch updates for anthropic, cryptography, honcho-ai, pyotp, pypdf, eslint, prettier, promptfoo, react-router-dom, `@dagrejs/dagre`, `@codemirror/commands`, `actions/setup-node`, and the Hermes plugin upgraded to React 19 (Vitest 5, `@testing-library/dom`, `@vitejs/plugin-react`)
- docs: the 2026-12-09 code/API consistency audit (#2391) with the AUD findings it produced; the Android client is documented in `README.md` and the stale counts are refreshed from `scripts/generate_doc_counts.py`

### Fixed
- fix(api): an overloaded backend now answers with `503 SERVICE_UNAVAILABLE` + `Retry-After: 1` + `X-Request-ID` and the canonical JSON envelope instead of uvicorn's bare `text/plain` 503 (#2359); the effective concurrency ceiling, retry guidance and the SSE-slot caveat are documented in `deploy/README.md`, `.env.example` and `docs/api/REST-CONVENTIONS.md` §15
- fix(authz): `reactivate` enforces the item-level write permission (#2421) — a caller holding an explicit read (or none) rule on one artifact could restore, i.e. re-publish, that very artifact. The guard sits in `workflow.services.reactivate`, so REST and every MCP tool group inherit it, with the same verdicts as the delete path (`403 PERMISSION_DENIED` / `404 NOT_FOUND`)
- fix(api): a malformed `page` answers `400 VALIDATION_ERROR` with `details[0].field = "page"` instead of DRF's `404 Invalid page.` (#2423) — `?page=0` on `/requirements/<id>/history/` used to reach `AuditLogQuery` and answer `500`; a well-formed page beyond the last one keeps its `404`, and `?page=last` still resolves
- fix(api): database timeouts and connection failures map to a stable `503` envelope, the workspace-list query is bounded, and nginx returns the same JSON envelope for upstream `5xx` instead of an HTML error page (#2343)
- fix(auth): the session restore is bounded by a deadline and its failures are surfaced instead of swallowed (#2345), so a hanging refresh can no longer leave `AuthGate` in its restoring state
- fix(icd): `interface_type` is a validated free-text field of 128 characters instead of a choice field, so a comma in the value no longer answers `500` (#2352), with a data migration for existing rows
- fix(api): `verification_method` is returned for every requirement type, not just `SyReq` (#2350), so a read-back no longer drops the value other types carry
- fix(links): the forward V-model pairs are allowed and backfilled (#2349) — `derives-from` gains `StakeholderNeed → Requirement`, `satisfies` gains `Requirement → ArchitectureElement` (untagged), appended additively by a migration that skips customised workspaces and arms the tenant for RLS
- fix(ui): form-only widget attributes (markdown, rich text, …) no longer appear as table columns or in the column picker (#2346), which had duplicated the description column
- fix(ai): AI ranking on the interview grounding GET is an explicit `?rank=ai` opt-in (#2362) — the default `structural` never resolves a provider or spends tokens on a GET, and an unknown value answers `400` with `allowed_values` instead of degrading silently
- fix(clients): the MCP header snippets and plugin installs in `scripts/clients/` match what the servers accept (#2403) — verified per client (Claude Code, OpenCode, Hermes, Antigravity) instead of copied
- fix: the AUD-002/004/009/012/025 batch — the per-row change-request query, the test-run lookup loop that silently created results for unknown ids, `DEBUG`-only embedding logs, `TraceLinkManager.batch_delete` without a graph lock, and `_parse_timeframe_days` hardcoding `30` three times
- fix: the AUD-003/005/006/027 batch — in-Python filtering where SQL exists, direct `Workspace`/workflow-model reads from the MCP registry and the REST mixin, and `baseline/views.py` turning a missing tenant context into an empty `200`
- fix: the AUD-034/033/060 batch — `context.related`, `traceability.coverage` and `traceability.vcrm` are registered and enforced as read-only tools (a write-gated read), the deprecated `/health/` alias gains its no-slash form, and the memory CSV export neutralises spreadsheet formulas (`=`, `+`, `-`, `@`, TAB, CR) instead of shipping a CSV-injection payload to the admin who exports it
- fix: the AUD-035/042/043/045/018/031/032 batch — the two MCP query tools that only advertised `include_deleted` now honour `include_outdated`, `needs.update` no longer advertises the `status` it discards, the six entity groups (`adr`, `change_request`, `glossary`, `goal`, `issue`, `risk`) that advertised both `{prefix}.delete` and `{prefix}.outdate` publish only `outdate` again — the legacy `delete` spelling stays callable as a documented hidden alias for one release, `tracelinksApi.listForArtifact` walks every page instead of silently returning the first 25 links, dead exports and `EXEMPT_PATH_PREFIXES` are gone, and OpenAPI `info.version` no longer claims `0.1.0`
- fix(ui): frontend error extraction is one helper instead of five overlapping ones plus ad-hoc casts (AUD-047), `TestCase` is declared once instead of twice with diverging fields (AUD-048), and `useAllowedTransitions` surfaces a failed transition lookup instead of collapsing every error to "no transitions" (AUD-049)
- fix(api): the filter capabilities endpoint describes the table DSL it actually accepts (#2328) — operator, type and column capabilities come from the same dialect the query uses, so the column picker no longer offers a filter the backend rejects

## [1.9.0-beta.11] — 2026-12-08

### Added
- feat(mcp): the REST write surface is fully classified (#2233, #2214) — every published write operation is either an MCP tool twin or a documented REST-only decision, the parity ratchet went from **56 open** to **0**, and the MCP catalogue now exposes **366 tools in 50 tool-group prefixes** (was 318). New families: workspace configuration (`workspace.update/set_preset/set_tiers/set_review_policy/context_graph_settings/rebuild_context_graph`, ADMIN tier), `workspace.create/clone`, `change_request.adopt_finding`, `audit.remediate`, ICD lifecycle and parameter CRUD, artifact lifecycle (`artifact.transition/transitions/history/versions/diff`), glossary references, saved-view CRUD, `needs.accept_derived_requirements`, `requirement.accept_decomposition`, `document.confirm_projection`
- feat(mcp): one Mapping-Spine with three buckets replaces the ad-hoc tool/REST comparison (#2233 follow-up) — 342 MAPPED, 24 MCP-only-by-design, 0 open; `MCP-SURFACE.md` §2 is now **generated** from the manifest with a drift gate (#2318)
- feat(api): filter language layer with separated list axes (#2224, #2223)
- feat(ui): CodeMirror 6 editors for the Markdown field and the prompt editor (#2267, #2263)
- feat(ai): three-stage prompt validation (#2264) and pluggable prompt sources `builtin | git-pinned | local` with a mandatory git pin (#2265)
- feat(ui): artifact references and glossary references as inline chips (#2269, #2268)
- feat(ui): one binding list-toolbar slot contract across 16 list pages (#2222) and a named view-mode registry with full-width layouts (#2214)
- feat(ui): temporary focus mode for editor pages (#2216); table view fills the page and an empty detail no longer takes 60 % (#2212, #2218)
- feat(android): native capture client P1–P3 (#2198), AAOS car surface P4 (#2200), verified positive capture path (#2202) and debug/signed release APKs (#2203)
- feat(search): real similarity scores with a default relevance floor (#2260); memory search scores with a floor and no vector loss on alignment (#2211, #2261)
- feat(ui): no language FOUC on cold start (#2229)

### Changed
- refactor: the four hottest frontend modules were split without a public API change (#2300, #2303, #2305, #2306, #2307) — the `WorkspaceTree` component into three hooks, `ReviewsView` 1304 → 786 lines, `AttributeEditorPage` 1054 → 530, `CanvasEditor` 1478 → 602 with the Fabric event layer extracted
- chore: the prettier configuration now matches the tree and is enforced in CI (#2308) — 1211 unformatted files → 0, one mechanical commit recorded in `.git-blame-ignore-revs`
- perf(backend): list, search and allocation queries are pushed into SQL (#2232)
- fix(llm): the seed leaves the migration for a conditional bootstrap that never overwrites an operator row, env aliases are unified with a documented precedence, and any database-over-env override is surfaced in the log, `GET /llm-settings` and admin health (#276)
- refactor: `tier_compute` removed from the application import cycle (#2235); test-file counts are no longer merge-order dependent (#2236)
- chore: the partially implemented plans were completed and triaged (#2199)
- perf(e2e): sharded stacks against isolated databases and a 300 s service-startup budget under runner contention (#2174, #2277, #2285)
- fix(release): the pin state stays consistent across cut and publish (#2181)
- docs: the 2026-12-04 system audit with domain reports (#2204), AndroidClientSystem L2 requirements (#2226) and SE test status generated from real test evidence (#2227)
- chore(deps): Dependabot updates for openai, pypdf, anthropic, reportlab, uvicorn, jsdom, TypeScript, the GitHub actions, the node image and qdrant (90 PRs in the range)

### Fixed
- fix: five defects from the E2E campaign (#2294, #2295, #2297, #2298, #2299) and six more from the full-system campaign (#2309, #2310, #2312, #2313, #2314, #2316) followed by four papercuts (#2320, #2321, #2322, #2323). Notably: `POST /requirements/` with a `parent_id` entity id answers 201 instead of 500, `/health/` no longer starves behind an embedding backlog (beat now writes its own heartbeat and bulk embedding moved to its own queue), `Workspace.description` is readable and writable, and domain errors are classified by exact code instead of substring
- fix: the 2026-12-04 audit findings, round 1 and 2 (#2205, #2206, #2207, #2213, #2221)
- fix(ui): single scroll axis on the change-request detail and a real workflow status filter (#2228, #2225); inspector and spine footer flush in the height chain (#2217, #2215)
- fix(settings): tenant LLM scope, unsaved-changes guard and a dead option (#2234)
- fix(admin): embedding health checks the columns, not just the provider (#2210)
- fix(deploy): release image tags and the honcho model come from configuration (#2208, #1736)
- fix: audit papercuts across transitions, `/dashboard`, labels and memory slots (#2209, #2220, #2230, #2262)
- fix(indexing): retry, resume and an honest failure report (#2231)
- fix(ci): the Hermes plugin package is installed and tested (#2286)
- test(api): `X-Project-ID` and `X-User-ID` are pinned as decorative on both REST and MCP, mirroring the existing `X-Workspace-ID` tests (#2315)

### Removed
- remove: five published OpenAPI routes that were never capabilities (405 refusals on `MainGoal` update/delete, `Comment` patch, plus the structurally dead `MainGoal` reactivate) are no longer in the schema, while the runtime keeps answering 405 (#2233); the published operation count is 650

## [1.9.0-beta.10] — 2026-12-03

> `v1.9.0-beta.9` was prepared in this file but never tagged or published, so
> this cut also carries the `1.9.0-beta.9` scope below for anyone still on
> `v1.9.0-beta.8`.

### Added
- feat(change-impact, REQ-216): change-impact **effect chains** (#2120) — the analysis walks the workspace graph from a Change Request's change set, persists runs with findings and their effect chains, and reports staleness in the context read; explicit unsaved-change-set pre-analysis, a workspace policy that acts as a **ceiling** (depth/nodes/semantic/LLM can only be lowered, every clamp is reported), run retention/cleanup, and per-finding dispositions (`accepted`/`mitigated`/`rejected`/`waived`) with adopt/waive in the UI. MCP gains `change_request.analyze_impact`, `change_request.impact_context`, `change_request.impact_findings` and `change_request.impact_run` — the catalogue now exposes **318 tools in 50 tool-group prefixes** (was 314)
- feat(dashboard): tenant-wide workspace overview (#2139) — one `GET /api/v1/workspaces/overview/` returns per-workspace KPIs (open requirements, open issues, change requests awaiting approval, last activity) plus tenant totals, replacing the N-per-workspace fan-out; every "still open?" figure follows the workspace's own workflow graph instead of a hardcoded status literal

### Changed
- feat(workflow): Change Request transitions are **gated on a fresh impact analysis** (#2120) — the gate runs before rollback writes, is configurable per workspace, and is surfaced as a change-impact detail view with transition/disposition wiring in the UI; findings carry an advisory LLM rationale where the policy allows it
- perf(e2e): the suite is sharded against isolated stacks — `make test-e2e-sharded` starts `E2E_SHARDS` disposable projects (default 2, hard cap 4) with their own ports, redis, database and network, and fails hard on an empty shard instead of reporting a false green; `make test-e2e` remains the untouched single-stack certification run (#2174)
- perf(e2e): one login per run with session replay (`e2e/.auth/` strips the single-use refresh token), and the 24-route × 5-theme axe matrix split into one spec per theme so it shards natively (#2174)
- chore(quality): the frontend test tree is type-checked behind a per-file ratchet (`tsconfig.test.json`; the ambient Vitest/jest-dom/node types were missing, the real backlog is 124 errors in 57 files), and the doc-count guard now checks **every** count claim instead of one block of `project.yaml` (#2138)
- fix(deploy): `BACKEND_WORKERS` defaults to **1** — each gunicorn worker loads its own copy of the lazy embedding model, and the previous default of 4 was `OOMKilled` under embedding load; the count stays an env override, now with a startup warning naming the multiplication (#2137)
- fix(infra): the dev/minimal/wipe Compose project name is pinned to `reqogniloom` (`DEV_PROJECT` is the explicit knob), so an exported `COMPOSE_PROJECT_NAME` can no longer re-point `make up`/`make minimal`/`make wipe` — and `make wipe` (`down -v`) can no longer delete another stack's volumes (#2137)
- chore(deps): base images bumped to current pins (python, nginx, node, redis in `deploy/` and `testing/`, qdrant v1.20.2) and Honcho to v3.7.0, with the deploy-contract pins updated to match (#2157–#2163)
- chore: dropped the unused agent-meta volume variable (#2126); unreviewed agent-instruction files (`.github/copilot-instructions.md`, `backend/AGENTS.md`, `backend/CLAUDE.md`, stray `backend/scripts/clients/`) are gitignored behind a repo guard test so `git add -A` cannot track them (#2172)
- docs: re-triaged the specs/plans tree and archived the implemented ones (#2178), added the Android capture-app spec plus plan (#2141) and the S0 test-environment design (#2179), recorded the S0.2/S0.3 measurement basis for ADR-033 (#2133), and corrected the drifting counts in `CODEBASE_OVERVIEW` (#2140)

### Fixed
- fix(ui): the beta.8 UI/UX review batches (#2125, #2127, #2128, #2132) — a requirement deep link now opens the mobile detail pane, the workspace switcher gained search and keyboard navigation, the traceability view pages progressively instead of loading everything, global search applies a relevance floor and is announced, the inspector rail stays inside the viewport at 768px, mobile routes no longer overflow horizontally, touch targets are 44px on coarse pointers, WCAG AA contrast holds in every theme and mode, every route has a single `h1`, create fields validate on blur instead of on mount, the create/detail footers stay pinned on small screens, enum values go through one label registry, the login gained a password visibility toggle and sign-in help, and the active workspace is remembered across tabs and sessions
- fix(ui): a requirement deep link survives a session-expiry redirect — `onUnauthorized` carries the full path including search and hash, and the "select from list" placeholder is no longer rendered while a deep-link detail is still loading (#2142, via #2177)
- fix(backend): full backups stream `dumpdata` through gzip to a temp file, hashing as they write and publishing with `os.replace`, so peak memory is a buffer instead of several copies of the dataset; a single backup no longer OOM-kills the dev server, and `BACKEND_RELOAD=0` makes uvicorn PID 1 so an OOM exits the container and `restart:` can recover it (#2175, via #2177)
- fix(api): 429 handling bounds its retries and stops silently dropping a throttled write; `.env.example` no longer ships the production throttle and `DJANGO_ENV=production`, which had made the dev stack run the production limits (#2171)
- fix(asgi): a client-aborted request no longer ends in `RuntimeError: CurrentThreadExecutor already quit unexpectedly` — the finished thread executor is dropped before `request_finished` (#2171)
- fix(a11y): the AuthGate session-restore state is announced (`role="status"`, `aria-live="polite"`, translated message) and a `main` landmark exists from the first paint (#2171)
- fix(e2e): the auth, a11y and test-run specs are green — test-run row selection and button geometry restored, the admin password read from `E2E_ADMIN_PASSWORD`, the API-key lifecycle test paginates, and the test-run row action moved inside the list item (#2150)
- fix(e2e): both suite blockers closed — `DJANGO_ALLOWED_HOSTS` now wins over `ALLOWED_HOSTS` for dev overlays, and the synchronous backup/restore dry-run requests get a bounded 120 s budget instead of tripping the 15 s action timeout (#2145, #2147, via #2154)
- fix(e2e): the credential source is singular (`E2E_ADMIN_PASSWORD` through one resolver, no fallback literal, guarded by a test), the trace-link spec verifies the write instead of a panel wrapper, and Vite pre-bundles the heavy lazy dependencies and warms the route graph so a mid-run re-optimise cannot drop the session (#2148, #2170, #2144, via #2177)
- fix(admin-ops): backup creation logs per-phase timings (dumpdata, gzip, sha256, persist, total) on success and failure, so a slow backup says where the time went (#2151)
- fix(perf): embedding backfill batches its inference through `embed_batch()`/`generate_embeddings()` and caps torch/OpenMP/MKL threads, which had defaulted to one per host core (measured ~1997% of a 2005% cgroup budget with `/health/` timing out) (#2167)
- fix(frontend): preference reads are guarded against a stale overwrite (monotonic generation), and a cleared connection-view filter stays cleared across a renderer write (#2167)
- fix(api): NUL bytes in query parameters are rejected with a JSON 400 naming the offending parameter; the outdate agent guard answers 403; legacy TestCase `action`/`expected` steps are normalised on read (#2098)
- fix(openapi): transitions, test-run results and required workspace ids are documented, and empty memory/diagram forms validate on submit (#2099)
- fix(search): Qdrant similarity is repaired, the document reload path fixed and the MCP docs corrected (#2100)

### Security
- fix(deps): `ws` bumped to 8.23.0 (GHSA-37g9-w4hg-h9qr, unbounded automatic pong responses → memory-exhaustion DoS) via an overrides entry inside the declared major, and patched `cross-spawn`/`engine.io` pinned (#2171, #2167)
- chore(security): the SEC-001 gitleaks exception is now permanent by owner decision — the findings sit on an orphaned history root reachable only from tags, so there is no history rewrite and no rotation, and the time-boxed CI step that would have failed the gate after 2026-12-01 is gone (#2176)
- feat(release): first-party image digests are resolved from GHCR and gated, so a cut can no longer claim a version whose bytes were never published (#2099)

## [1.9.0-beta.9] — 2026-11-27

### Added
- feat(suggestion): `suggestion.capture` — one server-side call turns a user message into open proposals (ADR-032). Workspace switch `capture.enabled` (default off), secret redaction before storage and before the model call, a deterministic rule filter, idempotency/duplicate protection, exactly one stateless LLM call per message (no growing transcript), proposal validation through the existing interview gate, and a new `capture` right on API keys. REST `POST /api/v1/suggestions/capture/` and MCP `suggestion.capture` are thin adapters over the same service; the MCP catalogue now exposes **314 tools in 50 tool-group prefixes** (was 313)
- feat(suggestion): update proposals (`artifact_update`) — "anpassen, erweitern, korrigieren" of an existing artifact. Accepting one runs the shared update seam with the proposal's `base_version` as the optimistic lock, so a stale proposal answers `409 CONFLICT` instead of overwriting; a message that repeats an existing artifact is proposed as an update instead of a duplicate create
- feat(clients): the listen mode is delivered for Claude Code, Hermes, OpenCode (V1/V2) and Antigravity with one contract (`~/.reqogniloom/listen`, write-ahead queue, shared switch/status, fail-open). Claude Code is live end-to-end (hook + detached worker, on/off in a running session); the other three relays are live against a real server, their host-hook wiring is documented as `partial`
- feat(clients): every client now installs the same eight skills and its listen command (OpenCode command installed by the installer, Hermes gains the eight canonical skills); `scripts/tests/test_client_plugin_parity.py` guards the inventory in CI
- feat(goal): Goal updates go through the shared artifact-update seam, so `artifact_update` capture proposals can append a Goal version (optimistic lock against the addressed version)
- docs(adr): ADR-032 (proposed) records the capture right and the update operation as an addendum to ADR-019

### Fixed
- fix(search): `include_outdated=true` now also restores an outdated **semantic** hit of an embeddable type on the Qdrant/degraded path; the cross-type (non-embeddable) semantic leg remains documented as a limitation
- fix(claude-plugin): the capture hook queues only and starts a detached worker (survives `claude -p`), the worker's 60 s timeout outlasts the server LLM call, and `last_error` is cleared on success
- fix(interview): the single-mode factory extras are proven to be a subset of `artifact_field_contract`; the Requirement SE fields are explicitly elicitation preferences, not a second required list

## [1.9.0-beta.8] — 2026-11-26

Correction cut on top of `1.9.0-beta.7`. The feature scope is unchanged — everything listed under 1.9.0-beta.7 ships here as well. `v1.9.0-beta.7` was tagged but never published: two repository-level CI gates (below) only failed because the branch had not been through CI before the tag, so no image reached GHCR. This cut carries the same features plus the fixes that make the pipeline green.

### Changed
- Feature scope of `1.9.0-beta.7` unchanged: document reading/editing mode with a server-resolved write capability, workflow management for `Document` and `WorkItem`, the global workflow-defaults editor with the `workflow_default` MCP group, 313 MCP tools in 50 tool-group prefixes, REST/MCP parity (`change_reason`/`include_outdated` canonical, `reason`/`include_deleted` deprecated through `1.11.0`), production security/scope hardening and the P2.13 hard abort

### Fixed
- fix(hermes-plugin): classify `workflow_default.initialize` as a write, so the new global workflow-defaults tool runs behind the write gate (typed confirmation) instead of past it
- docs(plans): link the REST/MCP review remediation plan from the plan index and refresh its version/check date (doc-index freshness gate)
- test(e2e): the document reading view opens in read mode, so the spec now enters edit mode before driving inline writes and additionally asserts the read-first default; the stale spec failed on the `document-field-input-*`, `document-mode-batch` and `document-save-bar` locators

## [1.9.0-beta.7] — 2026-11-26

Closes the REST/MCP review remediation plan (`docs/plans/2026-11-25-rest-mcp-findings-umsetzungsplan.md`): 1 blocker, 16 major and 15 minor findings, plus the document/workflow feature work.

### Added
- feat(documents): explicit reading/editing mode — a document opens in the chaptered reading view and only switches into the editor through a read/edit toggle; the write capability is resolved server-side (`capabilities.can_write`), so the editor also closes when the role or the document-level permission is revoked on refetch
- feat(workflow): workflow management for `Document` and `WorkItem` — both entity types now have transition endpoints, workflow state, per-entity editor scopes and their own transition types in the REST and MCP surfaces
- feat(workflow): global workflow defaults editor (System Settings → Workflow Defaults, admin-only) plus a new `workflow_default` MCP tool group with 9 tools (list/get, state and transition add/update/delete, initialize)
- feat(mcp): `work_item.outdate`/`work_item.reactivate` — WorkItem soft-delete and restore parity with every other artifact type; the MCP catalogue now exposes **313 tools in 50 tool-group prefixes** (was 302 in 49)

### Changed
- refactor(rest_api): one transport-neutral `Document` field map (`application/document_payload.py`) consumed by REST and MCP, so the two serialisations can no longer drift
- REST/MCP parity: `change_reason` and `include_outdated` are the canonical soft-delete parameters; the deprecated `reason` and `include_deleted` aliases keep working — supported through `1.11.0` (inclusive), removal no earlier than `1.12.0`
- `document.query` filters `uid` server-side instead of client-side, and MCP handler errors are logged with their transport context instead of being masked
- refactor(frontend): `WorkflowEditorPage` split into workspace/global scopes with shared content, data and mutation hooks; duplicate `WorkflowTransitionResult` types collapsed into one

### Fixed
- fix(workflow): a create whose backing workflow state cannot be initialised is a hard failure (P2.13) — no document or work item exists without a workflow state, and the error is visible with its own code instead of a warning-only log line; `DocumentViewSet.transitions` no longer swallows exceptions
- fix(rest_api): OpenAPI now documents every `WorkflowDefinitionViewSet` action with its real serializers and 200/400/403/404 responses (review blocker), the reading view publishes 200/403/404, `reviews` list operations carry distinct `operationId`s, and the flat baseline list route answers 400 instead of 404 when the required `?workspace_id=` is missing (#1391)
- fix(mcp): write tools with an unresolvable target workspace return `PERMISSION_DENIED` instead of falling back to tenant roles (fail-closed), with a manifest-derived ratchet test
- fix(workflow): the workflow-definition cache is thread-safe

### Security
- Production configuration is fail-closed: no weak default admin password, `Secure` auth cookies, `localhost` rejected in CORS/CSRF origins, API-key pepper enforced, and `scripts/setup.sh` writes generated random secrets only into the local, ignored `.env`
- `HSTS`/`SSL-redirect`/`CSP` are real settings with documented preconditions instead of commented-out placeholders, backed by new production security checks and the `docs/runbooks/production-hardening.md` plus `secret-rotation.md` runbooks

## [1.9.0-beta.6] — 2026-11-24

### Added
- test(e2e): expand the browser smoke suite from 3 to 47 real checks with a shared session setup and smoke specs for core flows, domain routes, requirements and settings/dialogs; update the documented E2E spec count to 79 (#2060)
- test(api-keys): extend the RBAC role/auth-method matrix to credential endpoints — viewers manage only their own keys (foreign pk → 404), write-tier keys stay bounded by creator rights, and `/users/` plus `/permission-defaults/` remain admin-gated (#2058, #1731)

### Changed
- fix(mcp): first wave of open issues — MCP routing and group tools, bulk freeze, interview roundtrip/field elicitation, tool-policy classification (`submit_for_review` as a write tool), CI test-stack and installer mounts, plus corrected backend test-file counts (#2054)
- fix: second wave closing 44 bug issues across backend services, REST serializers/views, the MCP tool registry and schemas, frontend prompt settings/navigation, client artefacts and test mounts (#2055)
- fix(clients): normalize the base URL before appending `/mcp/`, flag OpenCode 2.3.x as unverified, and align tool descriptions plus manifest rebaselines (#1999, #1979, #2034, #2044; #2056)
- docs(mcp): document the ambiguous transport retry contract for clients (#2012; #2057)

### Fixed
- fix: 21.11 backlog sweep — make structured acceptance criteria authoritative (#1959), report authoritative embedding drift in health when opted in (#1977), exclude outdated items from VCRM by default (#1985) and align the documented backend test count (#2057)
- fix(mcp): enforce the admin API-key tier on tenant-wide audit reads (#2034), derive interview TestCase provenance from `session_kind` (#2044) and gate CCB review decisions in the first wave (#2054, #2056)
- fix(frontend): gate workspace-scoped first-load preference and lock requests on the real workspace identity instead of the loading flag, blocking calls during the auth-restore/offline window while the placeholder UUID is active, with Vitest regressions (#2059)

## [1.9.0-beta.5] — 2026-11-20

### Added
- feat(memory): provider-neutral memory backend registry with capability declarations, provider webhook/reconcile dispatch and tenant provisioning/teardown hooks (#1949)
- refactor(quality): repowise-driven quality fixes and a memory-abstraction assessment document (#1947)
- fix(system): align the provider webhook schema with the reconcile capability surface (#1948)
- feat(vector): pluggable artifact vector backends with a registry/capability layer (analogous to `memory.backends`), a `VectorWriteStore`/`VectorRecord` contract replacing the Qdrant-in-indexer coupling, an admin "System Settings → Vector Storage" surface with a DB override and diagnostic, W003/health visibility of the DB secret state, and migration `0155` (#1951)

### Changed
- chore(deps): dependency updates — nginx, python and gunicorn base images, honcho-ai 2.9.0, pypdf, dompurify, @dagrejs/dagre, @xyflow/react, react-dom 19.3.1, @types/node, @playwright/test 1.65.1 and @testing-library/react

- refactor(ui): route the remaining 115 error paths in 48 files through the shared `toUserErrorMessage` mapper, keep it mock-safe, and harden the legacy helper against transport leaks (#1953)
- refactor(ui): behaviour-preserving extractions from the repowise backlog — keyboard navigation out of `WorkspaceTree`, `TreeRow` label/chrome split, `ReviewsView` bulk-confirm flow and page-level `RequirementEditors` dialogs; no functional change (#1954, #1955, #1956, #1957)

### Fixed
- fix(ui): differentiate login errors (401/429/5xx/network), allow leaving MFA enrolment, fix Danger/Primary text contrast at 169 sites, honour the document language, fix tab ARIA, add memory success feedback and retry while removing ineffective Honcho fields, and give `VITE_API_BASE_URL` a default (#1950)
- fix(ui): add `--color-warning-text` across 5 themes (30 sites), fully translate `MismatchReviewTable`, centralise `toUserErrorMessage`, add a 404 page and unsaved-changes guard, restore focus, correct the login banner level, fix the scatter legend/swatch, improve table/pagination accessibility and surface secret status (#1952)

## [1.9.0-beta.4] — 2026-11-19

### Fixed
- fix(deps): restore the Docker backend image build — the torch CPU-wheel sha256 in `backend/requirements-torch.txt` is now a PEP 508 URL fragment (`#sha256=...`) instead of a `--hash=sha256:` flag, so pip's global `--require-hashes` mode is no longer activated and the `django-celery-beat @ git+...` VCS pin does not fail with `VcsHashUnsupported`; wheel hash verification is retained (DEP-005, #1945)

## [1.9.0-beta.3] — 2026-11-19

### Added
- feat(ui): horizontal trace spine footer spanning the full content width outside the navigation — chain glyphs, direction arrows, verification badges and a station popover (`role="dialog"`, ESC and focus return); at ≥5 stations the chain collapses behind `[+N weitere]` while the active station stays visible with `aria-current="step"` (#1943)
- feat(ui): two independent user display preferences for the footer and the inspector (`trace_footer_enabled` / `inspector_enabled`, Q1 keys `ui.trace_footer.enabled` / `ui.inspector.enabled`) with switches in UserProfileSettings; the derivation-chain RPC fires only while the footer is mounted, so switching it off makes no chain calls (#1943)
- feat(ui): per-module draggable tree width with persisted layout per ADR-030 — new device-local key `reqflow.splitview.treeWidth.v2.<moduleType>` and an accessible `tree-width-separator` (arrow ±16 px, Shift ±64 px, Home/End, Enter/double-click resets to the module default), restoring REQ-L1-084 / REQ-L3-RF009-001 without reviving the removed legacy contract (#1943)
- feat(ui): on-demand impact drawer (`impact-drawer`) on `/traceability` replacing the permanently empty impact column and the full-page `window.location.assign("/impact")` — opens on click, closes on ESC with focus return and `aria-modal="true"` (#1943)

### Changed
- The derivation chain moved out of the `<SplitView>` `spine` slot into a footer sibling; hosts no longer populate the slot, and the three competing breakpoint mechanisms are consolidated so `--bp-lg` now belongs to the inspector only (#1943)
- With both toggles on, footer and inspector both show links (the status quo since inspector M8); no new suppression logic was added (#1943)
- `ratio` now supplies the initial tree width and `minWidths` the clamp bounds; after the first drag the persisted `treeWidth` (px) is authoritative, clamped from `minWidths[0]` (380 px) to the measured `effMax` (ADR-030) (#1943)

### Fixed
- Mobile sheet coordination: footer sheet and inspector sheet may both be enabled but only one expands at a time, a single back button closes the top sheet, focus moves into the opened sheet and `aria-modal` is set only there (#1943)
- A11Y: stabilized axe sweeps after the footer rollout, kept ≥44 px hit targets and the mobile viewport across reflow; no existing ratchet baseline was raised (#1943)
- Stations whose chain is unresolved, still resolving or failed render as disabled and open no popover, so the footer produces no dead links (#1943)

## [1.9.0-beta.2] — 2026-11-16

### Added
- feat(table): the artifact table view is complete — `GET /api/v1/artifacts/table/` serves the frozen row shape through one query service over the eight table types with a typed filter DSL (page size capped at 100, constant query count, id tiebreak on every sort), `ArtifactTable` renders it beside the tree with a per-type column model, filter chips, virtualised rows and one bulk request for field edits or transitions, and a Playwright spec guards the flows instead of skipping silently (#1872, #1874, #1876, #1877)
- feat(table): bulk transition — `PATCH /api/v1/artifacts/bulk-transition/` runs up to 100 entries through the type's own transition service in one all-or-nothing transaction (400 for schema and size, 403 without a write role, 409 with `errors[]`), mirrored as the write-gated MCP tool `artifact.bulk_transition` (#1872)
- feat(table): saved views and per-user table state — workspace-scoped `saved-views/` collection with `apply/`, the caller's own `users/me/table-view-state/`, migrations `0151`/`0152` with RLS, and the read-only MCP tools `saved_view.list`/`saved_view.apply` (#1874, #1877)
- feat(mcp): protocol negotiation — the server echoes any supported client revision and otherwise answers with `2025-06-18`, `initialize` mints an `Mcp-Session-Id` bound to the API key in Redis (the existing binding store with its TTL and encryption), later requests echo it and `DELETE /mcp/` ends the session, a POST asking for `text/event-stream` answers with a single SSE message frame, and an unsupported `MCP-Protocol-Version` header is `400 INVALID_REQUEST` before the dispatcher (#1871)
- feat(mcp): `resources/*` and `prompts/*` are served — `resources/list`, `resources/templates/list` and `resources/read` expose artifacts as `reqogniloom://artifact/{id}` markdown with a membership check, `prompts/list` and `prompts/get` expose the workspace prompt templates; both route through the existing tool registry so auth, tenant isolation, RBAC and presets stay one path, and neither appears in `tools/list` (#1873)
- feat(mcp): API keys carry `tool_groups` and enforce `scope` — migration `0035` adds the curation list, `tools/list` is narrowed by it while `scope` stays the enforced gate, and the always-visible introspection tool `tool.list_groups` reports every group with its tool count (#1875)
- docs(mcp): the MCP modernisation plan is closed and `docs/api/MCP-SURFACE.md` now separates what `scope` enforces from what `tool_groups` only curates (#1878)

### Changed
- **Breaking:** `coverage_ratio` is now `coverage_percent` with its honest `0..100` range — `1 of 51` requirements no longer reads as `1.96` in a field documented as a proportion (#1886)
- **Breaking:** issue workflow states are lowercase (`open`, `in_progress`, `resolved`, `closed`, `wontfix`); display labels are unchanged, and a client sending `"In Progress"` gets a 400 that names a state it can actually express (#1885)
- **Breaking:** MCP negotiates `2025-06-18` as its newest revision; `2025-03-26` and `2024-11-05` keep being negotiated, so only a client that relied on a hard-coded revision sees a different answer (#1871)
- The allocation coverage route publishes a real read-only schema (`allocated_count`, `not_allocatable_count`, `coverage_percent`, unallocated requirement list) instead of declaring `ArchitectureElement` as its 200 payload (#1886)
- Audit findings carry the rule catalogue's `standard_ref` and title, resolved at read time; `ALLOC-P1` finally has one too (#1885)
- The MCP catalogue grows from 297 tools in 47 prefixes to **301 tools in 49 prefixes** — `artifact.bulk_transition`, `tool.list_groups`, `saved_view.list` and `saved_view.apply` (#1872, #1874, #1875)

### Fixed
- fix(memory): the workspace purge refuses an `entry_id` query parameter with 400 and names the single-entry route, instead of silently accepting it and deleting the whole scope (#1884)
- fix(memory): `projection-status` validates its body up front — an empty body is a 400 that names the field instead of a 500 from an uncaught `ValueError` (#1884)
- fix(table): `saved_view.apply` is classified as a read in the plugin manifest, and the apply route fences by workspace (404 for a foreign view instead of 400) (#1874, #1877)
- fix(table): sort, filter and column state stay honest across reloads, and the table speaks the real bulk contracts (#1877)
- test(e2e): the bulk-transition flow asserts the outcome instead of a bare 200, and the fixture seeds `acceptance_criteria` because the standard preset gates `approved` on it (#1877)
- test(mcp): the catalogue pins follow 297 → 298 → 301 and the read/write classifier matches the manifest flags (#1872, #1875)

## [1.9.0-beta.1] — 2026-11-16

### Added
- feat(summary): on-demand AI summary of one artifact plus its trace neighbours — `GET /api/v1/artifacts/{artifact_id}/summary/` and the MCP tool `artifact.summary`; every outcome is 200 with a closed degradation enum, only readable neighbours enter the prompt, `content_hash` dedupe never caches a degraded answer, and every paid run respects the flag, day budget, API-key throttle and prompt slot (`artifact_summary`) (#1792, #1833, #1834)
- feat(summary): one stored AI summary stand per `(workspace, artifact_type)` in `ArtifactSummary` with RLS, flag-gated periodic sweep, `stale` rule (`generated_at < now − 2 × interval`), REST read paths and the new `summary` MCP group (`summary.get`/`summary.refresh`, 47th prefix, 297 tools); each paid run writes exactly one audit entry without text or titles, and `docs/AI-SUMMARIES-OPERATIONS.md` documents env vars, cost and the manual prune (#1793, #1835–#1839)
- feat(ai): a single language resolution (`application/ai_language.py`) now drives every AI answer — agent/API-key, workspace and system-level preference, one prompt slot per feature — instead of per-feature language knobs (#1838)
- feat(inspector): tabbed artifact inspector M1–M8 — one shell with type-specific tabs for requirements, architecture elements and goals, plus the V6 level filter; the legacy sidebar is gone (#1762, #1822, #1827, #1828, #1829)
- feat(documents): editable document reading view R1–R7 — `GET /api/v1/documents/{id}/view/` returns head, fields with a write verdict and chapters derived from the markdown headings, carrying `ETag: "<version>"`; one edit policy (`document_edit_policy.resolve_field_permissions`) decides `editable`/`locked` in the order `PERMISSION` → `REPO_EXTERNAL` → `FIELD_FROZEN` so the UI never offers a write the service would reject (#1843, #1846, #1855)
- feat(api): transactional bulk update — `PATCH /api/v1/artifacts/bulk-update/` writes up to 100 artifacts in one transaction, all-or-nothing, naming the failing entry by `index` (400 for a malformed batch, 409 with `errors[]` for rejected content); the same body is the write-gated MCP tool `artifact.bulk_update` (#1854)
- feat(documents): instant and batch saving in the reading view — a single field is written with `If-Match`, a lost precondition surfaces as a field-level conflict with "reload", `409 FIELD_FROZEN` and `400 details[].field` stay field errors; the batch mode sends one bulk request and keeps the drafts when the server rejects any entry (#1859)
- feat(documents): `?format=markdown` export of the reading view (same chapters, order, numbering, `ETag` and 403/404, no editing marks) and a print stylesheet that drops shell chrome, action bar, save bar and the table of contents (#1856, #1861)
- feat(connection-view): the allocation view as two trees — requirement tree from `parent_id` and `sort_key` beside the architecture tree in one scroll container, a measured edge overlay that draws one line per cross-column allocation and never for a collapsed branch, every requirement row naming its target as text, and a checkbox selection that survives filter changes (#1848, #1852, #1853)
- feat(connection-view): `kind=requirement|element` on `GET /api/v1/workspaces/{id}/allocation-view/` (two targeted reads instead of one shared 500-row ceiling) and a `sort_key` on element rows (#1848)
- feat(connection-view): display preferences `ui.connection_view.show_edges` (default `true`) and `ui.connection_view.filters_expanded` (default `false`) as user-level preferences, written through the keepalive `PATCH` with a last-click-wins queue so a reload does not lose the toggle (#1851, #1857)
- feat(requirements): group management moved from the permanent nav column into a dialog, plus a row action "add to group" and drag-onto-group-folder as a membership add (not a move) (#1845, #1847, #1850)
- feat(allocation): allocation as an object beside the trace edge — configurable cardinality (`allocation.cardinality`: `single` default, `multiple` with `is_primary`; `allocation.conflict_severity`), the `ALLOC-P1` audit rule for multiple active allocations, relative tier naming with workspace overrides, and `tier_compute` resolving several allocations without a leading edge to `unresolved`; migration `0142` drops `uniq_tracelink_allocated_to_source` because the rule is now a workspace setting enforced in the service layer (#1670, #1794–#1799)
- feat(workflow): an explicit terminal `released` state with `freeze_on_enter` for requirements and architecture elements (transitions `approved → released`, `verified → released`, `released → deprecated`; `minimal` keeps no release path); migration `0026` adds it to existing definitions idempotently and moves no data row (#1670, #1800)
- feat(release): a workflow-driven release cascade for elements and requirements over REST, with content freeze, tier pin and allocation mirror, run asynchronously above 5,000 items, plus the `REL-P1` audit for divergent live/release tier pins (#1670, #1801–#1803, #1804, #1805, #1819, #1820)
- feat(testcases): typed Given/When/Then step model across model, REST, MCP, baselines and migration, with a typed step editor (#1564, #1806–#1808)
- feat(quality): event-driven auto-assessment behind a flag, advisory and non-blocking (#1578, #1809)
- feat(documents): document projection, status comparison and adoption over REST and MCP, a projection CLI with a CI template, and a document-steward agent role (#1374, #1811–#1814)
- feat(hermes-plugin): requirements views with an API/state layer and a hub entry in the desktop plugin (#1701, #1815–#1817)
- feat(search): optional AI summary over `artifact.search` results (#18, #1791)
- feat(clients): stdlib-only MCP probe for the `/mcp/` endpoint and a verified OpenCode 1/2 report (#1703, #1776, #1789, #1790)

### Changed
- **Breaking:** `/connections` now opens in `trees` mode when no `view` parameter is set; the former `?view=tree` stays a permanent alias for `architecture`, so saved views and bookmarks keep working unchanged (#1844, #1853)
- Allocation cardinality becomes a workspace preference: switching `multiple → single` is refused with 409 while any requirement still has more than one active allocation, and the rule is enforced in the service layer instead of a database constraint (#1796, #1798)
- refactor(frontend): 14 hotspot components split by responsibility across 10 iterations (#598, #1764–#1773)
- chore(deps): dependency refresh across backend and frontend plus the pinned GitHub Actions (#1717–#1726, #1777–#1788)
- chore(frontend): npm audit advisories cleared to 0; the `minimatch` chain is fixed by a nested override (`minimatch: ^11.0.8`) as a bridge until `@typescript-eslint` pins it (#1860)
- chore(backend): the 59 Ruff `F841` findings are gone — 9 in production code, 50 in tests, with two assertions tightened instead of silenced (#1862)
- chore(frontend): 31 of 74 hardcoded colour literals replaced by design tokens (74 → 43, 14 → 9 files) and the unused ASIL helpers removed on top (43 → 25) (#1863, #1866)
- ci: dependency advisories are gated in one job instead of two (#1865)
- docs: project docs refreshed for this release (`README`, `ARCHITECTURE`, `CODEBASE_OVERVIEW`, `MCP-SURFACE`, clients) (#1869), the 2026-11-15 code audit is recorded and its closed findings are tracked (#1832, #1867)

### Fixed
- fix(inspector): the comment panel receives the artifact UUID instead of an unrelated identifier and loads the thread again (#1763, #1818)
- fix(connection-view): element read failures are surfaced instead of being swallowed into an empty column (#1849)
- fix(connection-view): preference writes use `keepalive` so a reload during navigation does not drop the click (#1857)
- fix(memory): a Honcho write degradation is reported and readiness no longer claims a healthy backend (#1823, #1824, #1826)
- fix(rest): `page_size` is validated instead of accepted blindly, closing the V2/V4/V6 leftovers (#1761, #1821)
- fix(change-requests): the API exposes the backing `artifact_id` of a change request (#1864)
- fix(summary): the sweep records model provenance and arms RLS before it reads across tenants (#1793, #1840)
- test(e2e): the waterkettle Phase 1b count is deterministic (#1825, #1830)

### Removed
- The legacy artifact side bar, replaced by the tabbed inspector (#1829)
- `.woodpecker.yml` — the stale pipeline is dropped, CI runs on GitHub Actions only (#1868)
- The unused ASIL colour helpers in the frontend (#1866)

## [1.8.0-beta.29] — 2026-11-09

### Added
- feat(auth): `POST /api/v1/auth/password/change/` with current-password check, Django password validators and revocation of every other refresh family; profile UI block and `bootstrap_admin --reset-password` for the operator path (#1739)
- feat(permissions): item-level `ItemPermission` rules now gate update **and** delete on all eight artifact types through one shared service guard (#1716)
- feat(risk): `Risk.severity` is a writable `low|medium|high` enum with a configurable `automation` policy (computed-fields precursor); the former numeric ext twin is gone (#1707)
- feat(requirements): allocation filter (allocated/unallocated) in the list UI on top of the existing `?allocated=` contract (#1668)
- feat(deploy): TLS Caddy overlay (`deploy/docker-compose.tls.example.yml` + `Caddyfile.example`) and a documented production-TLS section (#1744)
- feat(perf): requirement/trace-link embeddings are enqueued via `transaction.on_commit` instead of running on the request thread (#1401)

### Changed
- **Breaking:** a password change revokes every other refresh session; the current cookie session stays valid, a bearer-only caller keeps its access token until TTL (#1739)
- **Breaking:** an item rule with level `read` or `none` blocks updates and deletes (403/404) even for editors (#1716)
- **Breaking:** `Risk.severity` is now user-writable by default; workspaces can opt into derived severity via `editable="automation"` (#1707)
- Compose: memory limits, Postgres shared memory, `TZ` and log rotation are env-driven and documented (`BACKEND_MEM_LIMIT`, `CELERY_MEM_LIMIT`, `MIGRATE_MEM_LIMIT`, `POSTGRES_SHM_SIZE`, `TZ`); Honcho model pins follow `HONCHO_LLM_MODEL`/`LLM_MODEL` (#1735/#1736/#1740/#1742/#1743)
- OpenCode 1 and 2 both use the Streamable HTTP `/mcp/` endpoint; SSE remains the documented V1 fallback (#1702)
- A malformed throttle rate is a startup `rest_api.E001` and a request-path 503 instead of a 500 (#1738)
- `.env.example` documents every Compose/settings key; a CI drift gate enforces it (#1737)

### Fixed
- fix(icd): the detail page no longer crashes on object-shaped contract lists; new non-string entries are rejected with 400 and a repair command exists (#1709)
- fix(ui): create/edit dialogs validate on submit and explain the missing field instead of showing a permanently disabled button (#1732)
- fix(a11y): the remaining `<th>` scope gaps and the SplitView `aria-valuemax` are fixed (#1406)
- fix(api-keys): the self-scoped list contract is pinned by a cross-user/tenant regression test (#1731)
- Issue housekeeping: #1660, #1661, #1663, #1381, #1386, #1662, #1741, #1378, #1410, #1408, #1418, #1400, #1402, #1403, #1404, #1409, #1412 closed with evidence (they were already fixed on `main`)

## [1.8.0-beta.28] — 2026-11-07

### Fixed
- fix(plugin): the Hermes plugin catalogue classifies `artifact.move` and `group.move_member` as writes — the `move` verb names the mutation, so reparenting/reordering no longer bypasses the confirmation dialog and the closed write gate.
- fix(ui): the allocation card graph imports React Flow's stylesheet. Without it `.react-flow__background` kept its default hit-testing, so the full-canvas background `<svg>` swallowed card clicks and the MiniMap/Controls lost their placement on `/connections?view=graph`.
- fix(a11y): the "show groups" toggle row renders a 24 px hit target (WCAG 2.2 SC 2.5.8), replacing the measured 464 x 19 px label row.

## [1.8.0-beta.27] — 2026-11-06

### Added
- feat(ordering): persistent sibling order via fractional `Artifact.sort_key` (collation C) with backfill migration `0132`; `POST /api/v1/artifacts/{id}/move/` and MCP `artifact.move`; sorted trees/lists; drag/keyboard reorder in both trees (P1, #1670)
- feat(allocation): hard N:1 Requirement -> ArchitectureElement allocation (partial unique index, generic duplicate write answers 409), one allocation service with `deallocate`, `Requirement.allocation_intent` (`allocated`/`not_allocatable`/`unassigned`), per-workspace tier ladder (`WorkspaceTier`, REST `/workspaces/{id}/tiers/`), leaf-relative tier computation, `--dry-run`/`--apply` backfill report (P2, ADR-027, #1670)
- feat(allocation): flat `GET /api/v1/workspaces/{id}/allocation-view/` and atomic `POST /api/v1/trace-links/bulk/`; Connection View with URL filters, saved views and tree/two-column/matrix renderers; interactive allocation card graph with configurable cards (P3/P5, #1670)
- feat(groups): visual `Group` artifact + `grouped-in` link (many-to-many), ordered membership via `TraceLink.sort_key`, REST `/api/v1/groups/…` (P6, #1670)
- feat(workflow): `state_meta.freeze_on_enter` freezes a Requirement/ArchitectureElement against move and (re-)allocation (409 `WORKFLOW_FROZEN`); frozen elements stay valid allocation targets (P4, #1670)
- feat(ui): `ui.connection_view.saved_views` (user) and `ui.allocation_graph.card_fields` (global/workspace/user, resolved user > workspace > global) are registered preferences; the ad-hoc localStorage fallbacks are gone and a failed save is surfaced instead of swallowed (P3/P5, #1670)

### Changed
- **Breaking:** requirement tiers are leaf-relative. `Requirement.level` remains the permanent integer alias, but its value now follows the workspace ladder; unallocated roots start on the first tier and deeper branches are no longer clamped to 4. ARCH-003, VERIF-P8 and TRACE-P1/P1b/P2/P3 evaluate the last tier like any other, CONS-P13 requires a `level_source` on every active requirement, and CONS-P12 reports unresolved tiers (ADR-027).
- **Breaking:** the TRACE-P5 "level 4 is out of scope" skip is retired — the deepest tier is audited like every other tier, so a previously silent L4 no longer passes the SE auditor (ADR-027).
- **Breaking:** a second `allocated-to` link for the same requirement is a conflict (409), not a silent second edge; the generic write path answers 409 too.
- **Breaking:** artifacts are ordered by the new `Artifact.sort_key` (fractional index, collation C) instead of the previous insertion order. Trees, lists, baselines and artifact diffs expose/capture `sort_key`, so a baseline taken before the field existed reports every artifact as position-changed and clients relying on the old order must re-read.

### Fixed
- fix(hierarchy): a cyclic requirement graph no longer acquires a plausible tier; cyclic nodes and their unresolved descendants stay `NULL`.
- fix(ordering): both classic trees show the workflow lock (icon + tooltip with the state name) and disable drag, Alt+Up/Down and the move dialog on a frozen row; a 409 shows the backend's state name verbatim (P4.4)
- fix(api): requirement payloads expose read-only `tier_name` next to `tier_key`; generic export, requirement bundle and ReqIF also emit `tier_key`/`tier_name` (`level` unchanged) (P2.7)


## [1.8.0-beta.26] — 2026-11-04

### Added
- feat(api): strict list-filter contract — unknown query parameters now answer 400; ADR/Risk/Issue/Glossary honour `status`/`search`, Requirements add `allocated`/`level`, and `requirement.query`/generic `*.query` accept `limit`/`offset` (#1668)
- feat(ops): `audit_orphan_artifacts` (report + soft-delete), `analyze_embedding_indexes`, and `repair_architecture_cycles` for pre-existing hierarchy cycles (#1410/#1399/#1660)
- feat(accessibility): 24 px resize handles (WCAG 2.2 SC 2.5.8), `scope`/`caption` on the affected tables, shared `.visually-hidden` utility (#1406)

### Changed
- **Breaking:** ICD `DELETE` is a soft-delete; `POST /api/v1/icds/{id}/reactivate/` restores it. A second ICD for the same element pair answers 409 (#1661/#1381)
- **Breaking:** unknown query parameters are rejected with 400 instead of silently ignored (#1668)
- Architecture detail reads answer 200 + `status="outdated"` after `DELETE`, matching every other artifact type (#1381)
- `BaselineGateWaiver.scope_artifact_id` is normalised from `""` to `NULL` (#1412)

### Fixed
- fix(architecture): a self-parent PATCH is rejected on every rigor tier; the cycle walker terminates on pre-existing cycles (#1660)
- fix(mcp): domain `ValidationError`/`NotFoundError`/`PermissionDeniedError`/`OptimisticLockError`/`IntegrityError` and workflow state errors are mapped centrally instead of masked as `INTERNAL_ERROR`; `INVALID_STATE` is registered on both dispatch paths (#1663)
- fix(data): `DomainEventOutbox`, `Icd` and `Diagram` now carry a real workspace FK, so a workspace delete cannot leave orphan rows behind (#1403)
- fix(memory): the projection samples before embedding and returns a partial result under a 25 s budget; the requirement write path caps a cold embedding call at 3 s (#1378/#1401)
- fix(search): Qdrant payload indexes + int8 quantization for the memory collections; `hnsw.ef_search=100` for the pgvector ANN paths (#1314/#1399)
- fix(release): the frontend `package.json`/lockfile are part of the version ratchet and a CI gate fails on carrier drift (#1662)

## [1.8.0-beta.25] — 2026-11-03

### Added
- feat(documents): Document artifact end to end — model + RLS, `document_default` workflow, `documented-in`/`evidences`/`depends-on` link types, freeze/gate service, REST with ETag/soft-delete, MCP `document.*`, events/search/tree/baseline/attribute and the DocumentsView (#1645–#1653)
- feat(work-items): agent working state — WorkItem model + RLS, tiered workflows, decomposition links, resume/checkpoint/heartbeat, REST/MCP, inline anchors I-1…I-5 with DOC-P7, events/DOC-P5/digest and the document panel (#1655–#1671)
- feat(milestones): Milestone planning — model/service, REST/MCP `milestone.*` (+6 tools), baselines view (#1672–#1674)
- feat(dx): `scripts/setup.sh` (env init, CHANGE-ME rotation, port pre-check, off-repo env backups), `make wipe` with verified off-host backup, `advisory.django_env`, pinned `mcp-publisher` (#1675/#1676)
- feat(clients): corrected/completed DE/EN client guides, Claude plugin `userConfig` + `claude plugin validate`, `server.json` host variable, OpenCode npm package builder, pinned `mcp-remote@0.16.0` + `opencode agent create` (#1678–#1681, #1697)
- fix(security): viewer cannot mint write-scoped API keys; rate-limit config is admin/approver-only; one truthful role catalogue per preset; REST/MCP agent-key fence parity (#1685–#1688)
- fix: `acceptance_criteria_items` persist on write; interview `artifact_type` normalization; audit tier/metrics timeframe enums; `requirement.query` requires `workspace_id`; `tools/list` filter metadata; `metrics.get` timeframe enum (#1689–#1693, #1696)
- fix(ui): explained disabled create actions and admin-gated `/attributes` (#1694)

### Changed
- **Breaking:** the Bluepencil review layer is removed (runtime, Compose profile, env vars, tests, docs); the default stack is back to 8 services plus the optional `honcho`/`qdrant` profiles (#1643)
- **Breaking:** memory legacy backend columns are dropped; `backend_options`/`backend_secrets_encrypted` are the only stores (flat REST fields remain derived) (#1683)
- **Breaking:** `UserDisplayPreference.show_readable_ids` is dropped; Q1 `ui.ids.show_readable` is the store (#1684)
- **Breaking:** `metrics?timeframe=` accepts only `P7D|P30D|P90D`; invalid values are rejected with 400 (#1692)
- Dependencies: Python 3.15-slim, Node 26.13, Redis 8, Honcho 3.5.0, honcho-ai 2.7.0, jsdom 30.1.3, openai ≥3.40, @xyflow/react 12.12 (#1467, #1541, #1545, #1546, #1620–#1622, #1624–#1626)

### Fixed
- xdist app-role creation is serialized cluster-wide (advisory lock + SQLSTATE cause), ending the 2222-setup-error race (#1654)
- plugin-package ratchet derives the independent POC version instead of a stale literal; the guard now runs in CI (#1682)
- Hermes desktop plugin has a source README (#1698)

## [1.8.0-beta.24] — 2026-11-01

> Supersedes `1.8.0-beta.23`, whose Docker images were not published by the tag pipeline.

### Fixed
- fix(ci): the env-secret diff scan is skipped on tag pushes (the null `before` SHA made it scan the entire history and fire on historical fixtures); the tag run now reaches the publish job (#1641)
- fix(db): the dedicated app-role migration tolerates a concurrent `CREATE ROLE` from another xdist worker (42710/23505) instead of aborting the whole shard (#1641)

## [1.8.0-beta.23] — 2026-11-01

> Docker images for this beta were not published; superseded by `1.8.0-beta.24`.

### Added
- feat(clients): OpenCode V2 (beta) client entry, `opencode.v2.json.snippet`, installer auto-detects the major version (#1638)
- feat(memory): Honcho full operation — consolidation/dream, derived search with a single context call, session summaries, native scopes behind a flag and signed webhooks (#1628–#1637)
- feat(memory): slot-level injection policy, user opt-out, `memory_injected`, prompt variables and settings UI (#1496–#1498, #1552–#1558)
- feat(search): Qdrant artifact index (versioned collection, hybrid with pgvector fallback, workspace scopes, recall set) and `?mode=hybrid|keyword|vector` on search (#1514, #1528–#1534, #1510)
- feat(quality): advisory quality assessment with REST/MCP, prompt slots, UI badge and QUAL audit rules (#1573–#1579)
- feat(traceability): `validates`, `performs`, `satisfies`, `blocks`/`resolves`/`threatens`, subtype-constrained pairs, function elements, validation coverage and the VCRM verification method (#1567–#1572, #1599)
- feat(baseline): tags API/UI, complete snapshot capture and additive CR-gated rollback (ADR-025) (#1606–#1619, #1627)
- feat(auth): staff TOTP two-factor authentication (enrollment, recovery, login, admin form, break-glass reset, cutover) (#1581–#1591)
- feat(import): native row import, SE-doc migration and markdown-heading-safe CSV import (#1603–#1605)
- feat(api): typed OpenAPI views and honest list query parameters (#1455, #1509, #1551)
- feat(ui): Q1 preference service on three levels, readable-ID visibility, collapsible nav groups, markdown toolbar and trace-link list (#1487–#1488, #1515–#1525)

### Changed
- fix(api)!: **Breaking** — `GET` on a soft-deleted architecture element now answers 200 with `status="outdated"` instead of 404 (#1484)
- fix(permissions)!: **Breaking** — editors can no longer change workspace-level tree/form display defaults; workspace admin is required (#1521)
- fix(diagram)!: **Breaking** — diagram create requires `workspace_id` (#1601)
- fix(api): `GET /api/v1/testcases/?status=<state>` filters instead of silently ignoring the parameter; an unknown state returns an empty page (#1509)
- fix(api): `DELETE` accepts `change_reason` as a query parameter (body still wins) (#1483)

### Fixed
- fix(data): per-workspace UID uniqueness and allocation on every create path (#1480, #1482)
- fix(reqif): embed imported requirements after commit (#1481)
- fix(auth): fence API-key workspace visibility like MCP (#1479)
- fix(api): real tracelink detail endpoint and workspace-delete cascade (#1478, #1485)
- fix(audit): ground-truth counts, stable paging, N+1 removal and deterministic list order (#1451, #1453, #1504)
- fix(events): warn once on database outages in the outbox poll (#1508)
- fix(llm): keep the Ollama embedding model loaded (#1507)
- fix(frontend): security headers on every nginx response; CVE bumps for dompurify, undici and zod (#1491–#1492, #1503)
- fix(a11y): 24px hit targets enforced by a ratchet; required-field contract and server maxlength (#1454, #1526–#1527)
- fix(deploy): bluepencil pinned image/mount, Qdrant snapshot/rebuild runbook (#1534–#1537)
- ci: prompt regression and secret scan on every pull request, hardened triggers/caching, E2E DB snapshot and xdist (#1500–#1503, #1589)

### Security
- Staff accounts can require TOTP; staff API keys created under an MFA session (#1581–#1591)
- Honcho webhooks are HMAC-SHA256 verified; derived search is peer-scoped (#1632, #1637)

## [1.8.0-beta.22] — 2026-10-20

### Added
- feat(health): report the effective artifact vector backend (#1437, PR #1447)
- feat(hermes): Hermes-Web-Plugin 1.0.0 with write operations, multi-server support and full MCP access (#1434)
- feat(se): W12 AI-derivation and approval lifecycle (#1358, #1368, #1360, #1359, PR #1413)
- feat(e2e): W16 E2E hardening (#1342–#1348, PR #1415)
- feat(adr): round-5 decision preparation D5–D7 (#1417)
- docs(concepts): document artifacts and WorkItem workflow (#1374, PR #1375)
- docs(audit): code-quality audit 2026-10-15 (#1355) and bugfix round-5 plan (#1369)
- ci(hermes): run the Hermes plugin dashboard bundle checks (#1435)

### Changed
- refactor(frontend): frontend audit phases 1–8 — untracked timeout cleanup and memo removal, centralized safe web-storage access, shared `useArtifactList`, `EditorPageShell`/`useInitialFormValues`, domain-split type barrel, decomposed `WorkspaceContext`/`ArtifactForm`, a11y rest and WorkspaceTree modules, plus phase 7/8 verification (#1426, #1427, #1428, #1429, #1430, #1431, #1440, #1441; status docs #1432, #1442)
- refactor(frontend): W17 lint modernization — Ruff autofix, BLE001/S110/F811 hand review, frontend a11y/`exhaustive-deps`/`no-explicit-any` rules (#1419, #1420, #1422)
- fix(security): W13c workspace-fence hardening (#1376, #1373, PR #1423)
- chore(release): W15 client, release and deploy chain (#1349, #1350, #1351, #1352, #1353, #1354, #1315, PR #1414)
- chore: initialize agent-meta v2.0.0-beta.1 setup (#1433)
- chore(deps-dev): bump `@typescript-eslint/parser` from 8.67.0 to 8.71.2 (#1328)
- docs(ui-audit): live UI audit on reuse, consistency and usability (#1445)

### Fixed
- fix(backend): bind outbox writes to the transaction and count unbound publishes (#1438, PR #1446)
- fix(deploy): require `image:` in frontend-replacing overlays, restoring the Bluepencil overlay contract (#1436, PR #1448)
- fix(ai): classify derive failures as 503/504/429 instead of a blanket 502 (#1416, PR #1424)
- fix(a11y): replace `aria-selected` with `aria-pressed` and enable `role-supports-aria-props` (#1421, PR #1425)
- fix(i18n): add 54 missing keys and lower the ratchets (#1363, PR #1370)
- fix(mcp): resolve review state and contract drift (#1356, #1361, #1362, PR #1372)
- fix(mcp): harden the workspace scope fence and parameter diagnostics (#1357, PR #1377)

## [1.8.0-beta.21] — 2026-10-15

### Added
- feat: configurable create-form definitions (#1263)
- feat: versioned glossary references in text fields (#1266)
- feat: accessible attribute drag-and-drop (#1260)
- feat: configurable navigation tree fields (#1257)
- feat: central statistics registry (#1265)
- feat: SE data model improvements (round 4 W9, #1311)
- feat: memory and MCP wave (round 4 W7, #1309)

### Fixed
- fix: ui and a11y consistency (round 4 W8, #1310)
- fix: api robustness (round 3 W6, #1305)
- fix: memory reliability, deploy restarts and capability docs (round 3 W5, #1304)
- fix: SE gates, auditor catalog and ICD anchoring (round 3 W4, #1303)
- fix: disambiguate artifact identity (round 3 W3, #1299)
- fix: design-system standards (round 3 W2, #1297)
- fix: detail form chrome (round 3 W1, #1294)
- fix: duplicate detection and bulk review approval (#1272)
- fix: meta tool-count drift and unified ratchet framework (#1271)

### Changed
- chore: round 4 housekeeping (#1307)
- chore: repo, plugin and docs wave (round 4 W10, #1312)
- chore: stop tracking frontend/dist build output (#1298)
- chore: dependency bumps across backend/frontend/deploy (#1318-1330)

## [1.8.0-beta.20] — 2026-10-11

> **This beta is explicitly NOT an external production or QA release.** It is an
> internal pre-release cut on `fix/repowise-code-health`, whose head is
> `eeb0978c`, merged into `origin/main` as `acf7cf41` (PR #1237). It bundles the
> merged code-health round (PRs #1236 and #1237 — refactoring, REST defect
> repair and test backfill) plus the bugfix-hub REST contract consistency
> (#1177). The remaining merges since `1.8.0-beta.19` are summarised under
> *Also merged since `1.8.0-beta.19`*. **This cut performs no fresh suite run of
> its own** — the verification figures in this section are the ones recorded by
> the individual merges (e.g. `rest_api` 2844 passed and `openapi` 14 passed on
> `eeb0978c`); the cut itself only advances the version carriers and adds this
> section. Nothing here constitutes a production, staging or QA deployment
> approval.

### Added
- **Code-health round — 5 new MCP tool-group dispatch suites (#1237):** dedicated
  dispatch coverage for the `requirements`, `architecture`, `needs`, `test case`
  and `ai derivation` tool groups (`a21512ce`, `eaca17de`, `790b8ca6`,
  `675c0009`, `b5edb8af`), on top of the cross-cutting dispatch suite added in
  #1236 (`77289b81`)
- **Code-health round — REST error-path and coverage backfill (#1236/#1237):**
  architecture element and trace link error paths (`fc0b08d4`), ai action,
  baseline and import error paths (`c345ec55`), core view-set coverage
  (`7924dd04`) and trace-graph/requirement view hot spots (`6ef634ed`)
- **REST contract consistency (#1177, bugfix-hub bundle B4):**
  - `GET /api/v1/reviews/` — the collection root for the pending-review queue,
    previously a `404`; it delegates to the same `ReviewQueueService` and returns
    the same `StandardPagination` envelope as `/api/v1/reviews/pending/`.
  - `GET /openapi.json` (alias `GET /api/openapi.json`) — the OpenAPI document as
    JSON (`SpectacularJSONAPIView`). `/api/schema/` stays the YAML entry point;
    the no-slash `GET /api/schema` is now routed explicitly (APPEND_SLASH is
    disabled project-wide, CR-03).

### Fixed
- **3 REST HTTP 500 defects repaired (#1236, `f6e9c0d7`; each fix ships a
  regression test):**
  - `PATCH /api/v1/workflows/<uuid>/` called `WorkflowFacade.transition` with
    nonexistent parameter names (`entity_id`/`entity_type`); the artifact is now
    resolved via `ArtifactService` (like `WorkflowTransitionsMixin`) and the
    facade is called with its real signature.
  - `DELETE /api/v1/requirements/<id>/` raised `WorkflowDefinitionError` into
    the generic handler; it is now mapped to `400 VALIDATION_ERROR` like the
    neighbouring error paths.
  - `PATCH /api/v1/workspaces/<uuid>/preset/` leaked `Workspace.DoesNotExist` as
    a `500`; it now returns `404 NOT_FOUND` via the retrieve-style pattern.
- **Documented import request bodies restored (#1237, `eeb0978c`):** the import
  view split had moved the `@extend_schema` block onto the extracted
  `_parse_reqif_request`, so drf-spectacular no longer attached the requestBody
  to `POST /workspaces/{id}/import/reqif/` (INT-06 finding 078). The ReqIF
  `@extend_schema` block is back on the view and the CSV multipart schema is
  declared explicitly on `post`. Verified against the generated schema: both
  paths document `multipart/form-data` with `file` and `entity_type`.

### Changed
- **Code-health round — 13 files refactored (#1236/#1237):** hotspot, god-class
  and cyclomatic-complexity reduction across `rest_api`, `application`,
  `workflow`, `mcp_server`, `llm_adapter`, `auth_tenancy` and `frontend`
  (requirement patch/baseline diff/list, bundle query/baseline create, csv/reqif
  import and tracelink list views, icd view retrieve/diff, interview proposal/
  formalization/chat-turn paths, glossary and traceability views, settings
  service, definition store, dispatch registry, mock provider). Behaviour-
  preserving; no API contract change intended.
- **Code-health round — views coverage raised from ~69% to ~85%:** as recorded
  by the individual merges of the round.
- **Multi-word REST paths unified on canonical kebab-case (#1177):**
  backward-compatible aliases were added so both spellings resolve to the same
  `ViewSet` — `/api/v1/test-cases/` + `/testcases/`, `/trace-links/` +
  `/tracelinks/`, `/test-runs/` + `/testruns/`, `/main-goals/` + `/maingoals/`,
  `/change-requests/` + `/changerequests/`. Documented in
  `docs/api/REST-CONVENTIONS.md` §7. No existing client breaks.
- **`GET /api/v1/users/` envelope transition recorded (#1177 / INT-05):** the
  list endpoint returns the `{count, …, results}` envelope rather than a bare
  array; the change shipped with its in-repo consumers
  (`frontend/src/api/users.ts` requests `?page_size=100`, and
  `e2e/tests/user-management.spec.ts` accepts the envelope) and is now documented
  as a completed breaking transition in `docs/api/REST-CONVENTIONS.md` §6.

### Also merged since `1.8.0-beta.19`
Summary only — see the individual PR records for detail:
- **#1203** Hermes plugin listen mode (opt-in dashboard gate, per-workspace tab)
- **#1205/#1206/#1207** beta.19 bugfix bundles (goals version-diff endpoint,
  review counts/required-field gates, import counts and per-row error dedupe,
  baseline admin/global-scope handling, tenant-scoped LLM settings, bounded DB
  connections returning `503` JSON, re-import identity columns, clearer Hermes
  unset-base-URL error, deploy doc correction)
- **#1208/#1209/#1210** implementation plans, adjacent bugs, and ADR-020 for the
  Qdrant vector backend
- **#1211** Hermes MCP consolidation (plugin and skill driven through the MCP
  stack, dead TS plugin and build carriers removed); **#1212** optional Qdrant
  vector backend for memory; **#1213** generic suggestion lifecycle (ADR-019)
  with accept/reject binding and the suggestion inbox on the reviews page
- **#1214–#1224** Dependabot batch (`openai`, `anthropic`, `cryptography`,
  `@codemirror/{state,commands}`, `mermaid`, `jsdom`,
  `@tanstack/react-query`; `actions/attest-build-provenance`,
  `anchore/sbom-action`, `sigstore/cosign-installer`)
- **#1225** full-system-integration test merge (CI contract)
- **#1226** integrations stability (`memory.ask`/#1156 capture coverage gaps,
  scoped iterative ANN memory queries, review-workflow spec hardening, workflow
  cascade plus workspace FK)
- **#1227** close-out (Hermes stale line reference, degraded memory search when
  every scope errors, DB-level cascade for `we_item_state`)
- **#1228** RLS hardening (enforcement and SECURITY DEFINER owners, pre-auth
  gaps, hardened token writes); **#1231** API-key cleanup fails loudly under RLS
  (#1095/#1089)
- **#1229** stage-2 store artifacts and workflows publish-ready (#1171)
- **#1232** static `data-testid` check; **#1233** in-process API-key roles
  (#1102); **#1234** MCP `resolve-references` (#17); **#1235** admin-login
  lockout decision (#1135)
- **#1236/#1237** the code-health round detailed above

### Release plumbing
- All distribution version carriers advanced to `1.8.0-beta.20` (`VERSION`,
  `frontend/package.json`, `frontend/package-lock.json`, both `dist` plugin
  manifests, `.claude-plugin/marketplace.json`, `server.json`, `.env.example`
  (`REQOGNILOOM_VERSION`), both compose files' image tags, the site
  badge/footer, `systemagents/reqogniloom-operator.md`, the tool-surface doc
  snapshots, and the generated `docs/agent-templates/tool-manifest.json`
  `generated_from`). `integrations/hermes-agent-plugin/plugin.yaml` is
  intentionally **unchanged**: per ADR-017 the POC plugin keeps its own SemVer
  (`0.2.0`), and its `minServerVersion` is bumped only when the plugin adopts
  newer server features — never synced to the repo `VERSION` in a release cut.

## [1.8.0-beta.19] — 2026-10-05

> **This beta is explicitly NOT an external production or QA release.** It is an
> internal pre-release cut prepared on `release/v1.8.0-beta.19`, whose base is
> `origin/main` = `49e34a4b` (PR #1175). It bundles the 2026-10 bugfix round
> (Welle 0–4), the Dependabot batch #1119–#1127 and the decision records D1–D6.
> **This cut performs no fresh suite run of its own** — the verification figures
> in this section are the ones recorded by the individual merges; the cut itself
> only advances the version carriers and adds this section. Nothing here
> constitutes a production, staging or QA deployment approval.

### Added
- **Dependabot batch (#1119–#1127):** backend `honcho-ai` 2.5.1 (#1119, code
  migrated from `ConclusionScope` to `ConclusionsView`, `015ad7ac`), `anthropic`
  (#1121), `openai` (#1123), `uvicorn` (#1125); frontend `dompurify` 3.4.16
  (#1120), `@testing-library/dom` (#1122), `@testing-library/jest-dom` (#1124),
  `@tanstack/react-query` 5.104.0 (#1126), `jsdom` 30.1.1 (#1127, which required
  upgrading Vitest 4 → 5.x, `10fb4da7`)
- **`memory.ask` MCP tool (REQ-192, #1154, PR #1175, `f5facbf0`):** natural-language
  query over long-term memory. Adds `MemoryBackend.ask()` with a Honcho dialectic
  backend implementation (`peer.chat`), exposed through the `memory_entry_service`
  facade and a write-gated MCP tool (read-only/Viewer keys cannot drive LLM spend).
  Backends without a dialectic API (default pgvector) degrade gracefully to a
  structured unsupported result instead of an HTTP 500. The canonical tool manifest
  was regenerated (220 tools)
- **D4 — staged RLS coverage (#1136, PR #1174):** SECURITY-DEFINER pre-auth path plus
  `as_*` worker tables carrying `tenant_id`; enforcement defaults **OFF** (staged
  rollout). Includes the revised coverage spec (`3de3506a`, `a3c24418`, `6c419013`)
- **Bugfix round 2026-10 — Welle 0 (CI/release blocker, #1145, PR #1158,
  `a0bf1816`):** pin the image SHA to the tag commit and fail closed
- **Bugfix round 2026-10 — Welle 1 (beta.18 bugs, #1146/#1147/#1148/#1149/#1150/#1151,
  PR #1159, `26ec4180`):** resolve the beta.18 backend, MCP and LLM bugs
- **Bugfix round 2026-10 — Welle 2 (security residuals, #1129/#1130, PR #1160,
  `69164358`):** goal optimistic locking (`expected_version`) and bounded-Redis TLS
  DNS (`rediss://`) handling
- **Bugfix round 2026-10 — Welle 3 (dev/test/data, #1112/#1115/#1116, PR #1161,
  `30d69c4c`):** dev migrate role, E2E auth helper and attribute reconcile
- **Bugfix round plan (PR #1162, `22ee1bf0`/`107a2173`):** the `docs/audit/2026-10/`
  implementation plan for the round

### Fixed
- **D1 — item-permissions fenced by workspace membership (#1131, PR #1167,
  `9f1d51e1`):** the item-permissions route now returns **403** for a foreign
  workspace instead of a misleading `200 []`
- **D2 — import hardening (#1128, PR #1168):** a keyed HMAC fingerprint replaces the
  unkeyed SHA-256, `IMPORT_CONTRACT_V2` defaults **on** (with deprecation/Sunset and a
  hard tenant cap), and a `crypto.randomUUID` feature-detect guard with a secure
  fallback closes the browser-compatibility gap (`2cc79fa4`, `c5659506`, `9a963014`)
- **D3 — DB-backed brute-force lockout for Django admin login (#1135, PR #1172,
  `a70e88a9`):** admin login is now locked out after repeated failures

### Changed
- **D6 — deployment-state spike (#1153):** root-cause analysis only, no code fix
  (the decision is config-key versus upstream defect; see
  `docs/audit/2026-10/bugfix-round-plan.md`). The dependent `memory.ask` (#1154,
  REQ-192) is delivered above
- **ADRs ADR-011 (authorization axis Workspace/Tenant), ADR-013 (collection-route
  authorization) and ADR-014 (import success semantics / idempotency) finalised
  (`1f274584`)**
- **Release plumbing:** all distribution version carriers advanced to
  `1.8.0-beta.19` (`VERSION`, `frontend/package.json`, `frontend/package-lock.json`,
  the Hermes plugin `package.json`/`hermes-plugin.json`/`package-lock.json`, both
  `dist` plugin manifests, `.env.example`, both compose files' image tags, the site
  badge/footer, and the generated `docs/agent-templates/tool-manifest.json`
  `generated_from`)

## [1.8.0-beta.18] — 2026-10-03

> **This beta is explicitly NOT an external production or QA release.** It is an
> internal pre-release cut prepared on `release/v1.8.0-beta.18`, whose base is
> `origin/main` = `e2229ac8` (PR #1140, the W4 close-out). It carries the
> security, resilience and data hardening produced by the 2026-09 audit waves
> W1–W4 and their `accepted` ADRs `ADR-010` … `ADR-018`. The hardening waves and
> their ADRs were integrated as the pull requests below; the cut itself adds the
> version carriers and the W4 close-out evidence. **The verification numbers in
> this section were measured in the W4 close-out on `main` — this cut performs no
> fresh suite run of its own** (see *Verification*). Hardening-, policy- and
> evidence residues remain open and are listed under *Known open points*. Nothing
> here constitutes a production, staging or QA deployment approval.

### Added
- **W1 — P0 hardening wave (PR #1134, merge `feab1087`; ADR-010…ADR-014):** the health contract (`/health/live` + `/health/ready`, ADR-010), the explicit authorization axis Workspace/Tenant (ADR-011), backup truth (ADR-012), collection-route authorization (ADR-013) and import success semantics / idempotency (ADR-014)
- **W2 — P1 core wave (PR #1137, merge `3983a3c5`; ADR-015):** SEC-04/08, RES-04/05/06, DATA-05…09, INT-02…06, PLUG-02/03 and DOC-01/03/06. Adds **ADR-015** — Celery queue topology with four queues and distinct routing keys (`4498983c`, `fix(res-04,res-06): distinct celery routing keys`)
- **W3 — P2 wave (PR #1139, merge `1e5d7574`; ADR-015…ADR-018):** accepts **ADR-016** (preset SSOT and the `refines` hierarchy edge, `59ab6c32`), **ADR-017** (plugin/server version SSOT, `18a272de`) and **ADR-018** (i18n contract: inline default only with a monotonically decreasing ratchet, `0cdb201c`)
- **W4 — audit close-out on `main` (PR #1140, merge `e2229ac8`):** documentation and evidence only — the W4 close-out report (`b1a8eeb0`), the live re-test evidence (`d1ed53b5`) and the atomic restore-smoke evidence (`8e45a87f`) covering the four confirmed audit criticals plus restore, secret-scan and ADR-status proof
- **Test surface hygiene (W2/W3):** distinct Celery routing keys per queue, self-consistent MCP server version sourcing (ADR-017), a fail-closed downgrade gate on persistence error (`aeaf9605`) and a decomposition default restricted to hierarchy link types (`78ca816c`)
- **Release plumbing:** all 12 distribution version carriers advanced to `1.8.0-beta.18` (`VERSION`, `frontend/package.json`, `frontend/package-lock.json`, the Hermes plugin `package.json`/`hermes-plugin.json`/`package-lock.json`, both `dist` plugin manifests, `.env.example`, both compose files' image tags, and the site badge/footer)

### Fixed
- **AUD-2026-09-030 — MCP hung on a Redis outage (RES-01/02; ADR-010):** the MCP endpoint now answers within budget instead of timing out. Live re-test with Redis stopped: `401` in **1.52 s** on the cold request (the 1.5 s DNS budget) and **0.025 s** warm (cooldown path), versus `HTTP 000` / `curl exit 28` after 8 s before the fix. Redis was restored and the stack ended healthy
- **AUD-2026-09-031 — `/health/` reported false-green while Redis was down (ADR-010):** `/health/ready` now fails closed with **503** (`cache` down) while `/health/live` stays **200**; before the fix `/health/` returned `200 ok` despite the outage
- **AUD-2026-09-221 — rate limit ran before authentication (cache amplification; ADR-010):** the MCP IP backstop now runs *before* AuthN and the per-key bucket is only created after a successful authentication. Live test: five distinct invalid credentials produced five `401`s and **0** per-key buckets (only the intentionally IP-keyed backstop grew); before the fix the per-key bucket grew on a `401` (24 B → 61 B at 1 → 5 requests)
- **AUD-2026-09-120 — one publish was delivered to four Celery queues (RES-04; ADR-015):** each queue now owns its routing key, so a message lands in exactly one queue. Controlled test with producers paused: 10 unrouted publishes landed **only** in `default` (+10), with `llm`/`events`/`memory` at 0
- **CI/restore-smoke blockers (W4, `77cb2ac7`, `dec384b6`):** `deploy/verify-restore.sh` had no exec bit and its Compose invocation required a present `.env`; the CI step now materialises `.env` and invokes the script explicitly. `npm audit`/`undici` resolved via an `undici ^8.11.2` override plus in-range security bumps (`brace-expansion`, `dompurify`), and the Playwright CI now starts Celery worker + beat and waits bounded on `/health/ready` before the E2E shards
- **E2E list-envelope drift (W4, `1d076854`):** the paginated-list assertions for the INT-05 endpoints were made envelope-tolerant and a strict-mode selector in the baseline view was corrected

### Changed
- **Health endpoint contract:** `/health/live` (liveness) and `/health/ready` (readiness, fail-closed) are the canonical probes; `/health/` remains as a **deprecated alias** that mirrors `/health/ready` and carries `Deprecation: true` + `Sunset: Thu, 01 Apr 2027 00:00:00 GMT`
- **Celery queue topology (ADR-015):** the four declared queues (`default`, `llm`, `events`, `memory`) now carry distinct routing keys on the shared direct exchange, replacing the previous shared-delivery behaviour
- **Cache resilience bounds:** `CACHES["default"]` uses a 2 s socket-connect timeout, a 5 s socket timeout and the bounded-DNS pool with a 1.5 s DNS budget (`CACHE_UNHEALTHY_COOLDOWN` 2.0 s); the fail-open path for rate limiting is explicit in the logs
- **Import/ReqIF idempotency and workspace fence (ADR-011/014):** a cross-tenant request is a proper `403` in the shared JSON envelope, and import success semantics are pinned to an idempotent contract

### Known open points
- **#1136 — extend RLS coverage (pre-auth plus webhook/outbox tables) with a staged rollout (DATA-07-Rest): OPEN, decision pending.** Needs a scope/policy decision
- **#1138 — decide the traceability anchor for plugin versioning (ADR-017 gap / 002-02): OPEN.** A `requirements` decision
- **Further open audit issues #1128–#1133:** import-idempotency hardening (#1128), `expected_version` parity for MCP goal transitions and `main_goal.approve` (#1129), Redis TLS (`rediss://`) / frozen-server read stalls (#1130), the intra-tenant 403-vs-404 existence oracle (#1131), Celery beat preloading the embedding model (~407 MiB RSS; #1132) and self-seeding MCP live-stack API-key role tests (#1133)
- **Residual W3 concept-review findings — not blocking:** `017-R2-01` (the plugin-manifest build generation is a stated mechanic; the committed `hermes-plugin.json` must be pinned to generation or explicitly declared hand-maintained) and `018-R2-01` (the i18n deadline budget enforces a decrease *until* the deadline but defines no follow-up target / re-arm)
- **O1 (Low) — readiness-probe latency during an outage ~9.2 s:** `/health/ready` blocks ~9.2 s while Redis is down (sequential bounded dependency probes). Fail-closed behaviour is correct; a probe timeout < 9 s also reports non-200. Latency item, not a correctness defect
- **O2 (Low, hygiene) — residual broker binding `default→events`:** the live broker's `_kombu.binding.default` set has a fifth member outside the declared `task_queues`; the controlled test found no duplicate delivery. Verify exactly four members on the next broker restart
- **ADR-001…ADR-004 remain `proposed`** (out of scope for these waves)
- **Traceability gap `open_adrs` (AUD-2026-09-333):** 0/835 REQs carry machine-readable `open_adrs`, so the REQ↔ADR link is not machine-checkable. Deliberately left to `requirements`

### Verification
The numbers below were **measured in the W4 close-out on `main` (`1e5d7574`)**. **This cut does not run its own suite** — the W4 commits add only documentation/evidence, and the version carriers change no code. All figures are traceable to `docs/audit/2026-09/review/W4_CLOSEOUT.md` and its evidence files `…/evidence/W4_LIVE_RETEST.md` and `…/evidence/W4_RESTORE_SMOKE.txt`:

- **Backend:** `10341 passed, 13 skipped, 1 xfailed` — exit 0, Compose service `backend-test`, 37m37s. That is **+157** passing tests over the 10184 W1 baseline, with no new failures
- **Frontend:** `251/251` test files and `2423/2423` tests passed, exit 0, container with **Node 22.17.0**. A host run under Node 26 is invalid (experimental global `localStorage` shadows `jsdom`) and is an environment artefact, not a regression
- **E2E (Playwright/Chromium):** CI green on the merged `#1139` head — all 4 shards, **32/32 checks**. A local shard-1 run showed dev-stack state artefacts (`98 passed / 5 failed / 3 skipped`), not a `main` regression
- **Restore smoke (ADR-012, DATA-01):** `ALL CASES PASSED (15/15 tables, 0 errors, rollback verified)`, exit 0; 15 COPY blocks, all row counts identical source vs. restored target, pgvector column restored as `vector(3)`, and a deliberately injected error rolled the single transaction back to 0 tables
- **Secret scan:** gitleaks 8.30.1 — **0 findings** on the working tree **and** across the full **3843-commit** history
- **ADR status:** ADR-010…ADR-018 are all `accepted` and not superseded; no orphaned `open_adrs` entries in `docs/se/**`
- **DoD preset `rapid-prototyping`:** all preset gates are `false`, so the green suites, restore smoke, secret scan and live verification above were run **beyond** the required minimum

## [1.8.0-beta.17] — 2026-09-27

> **This beta is explicitly NOT an external production or QA release.** It is an
> internal pre-release cut prepared on `release/v1.8.0-beta.17` (base
> `2c4709b0` = PR #1111 merged onto the decision-waves branch, which already
> contains the QA sweep of PR #1105). Unlike beta.16, **the regression suite is
> green at this cut** (see *Verification*), and the four decision waves W1–W4
> shipped below are complete. **W5 is not decided** and one **upgrade-path gap**
> is open for already-bootstrapped instances (see *Known open points*). Nothing
> here constitutes a production, staging or QA deployment approval.

### Added
- **Decision record — the 2026-09 product decisions as five accepted ADRs (PR #1111, `1f710c41`):** `ADR-005` (derive `Requirement.level`), `ADR-006` (person fields and free text), `ADR-007` (SE rules at the baseline gate), `ADR-008` (MoE / MoP / TPM are *not* modelled), `ADR-009` (notifications move into the assistant). Each carries context, at least two weighed alternatives, a checkable decision and consequences
- **W1 — `Requirement.level` is derived from the hierarchy instead of being written (PR #1111, `7cfa5b5b`; ADR-005):** the level is recomputed on every hierarchy change along *all* affected paths; a root without a parent stays `1`, an explicit `NULL` stays `NULL` rather than being silently defaulted, and derived levels are never persisted as client input
- **W2 — person fields become first-class and free text becomes a declared choice (PR #1111, `37aeb084`; ADR-006):** `Artifact.stakeholder` is a multi-select with catalogue options, `Adr.deciders` and `Issue.assignee` are `Actor` relations (M2M) instead of loose strings, and `origin_link` is removed. Adds migration `0102` with the RLS policies for the touched tables
- **W3 — the audit-rule vocabulary is decided and enforced (PR #1111, `e7b8f249`; ADR-007):** the four `REQ_MUST_HAVE_*` rules are mapped onto the audit-rule vocabulary with a documented source convention (ADR plus REQ link), and the SE rules are enforced at the **baseline gate**
- **W4 — notifications move into the assistant (PR #1111, `23a7e46d`; ADR-009):** the sidebar `NotificationBell` is removed and the feed lives in the assistant entry point (`InterviewWidget` + `NotificationFeed` + `useNotificationFeed`), reachable from the profile settings
- **QA sweep — 24 findings triaged and closed (PR #1105, `2bee5093` in beta.16's branch line):** including AI derivations made reviewable (#1089), ctrl+s save and copy-system-id in the UI (#1087, #1094), AI action collection on the design system (#1092, #1091, #1093), a translated attribute catalogue instead of a translated field name (#1090), and honest migration scope with a real rollback (#1082, #1083)
- **Test-run listing over MCP (PR #1080):** `test.run_list` is exposed for the `TestRun` entity
- **Release plumbing:** all 12 distribution version carriers advanced to `1.8.0-beta.17` (`VERSION`, `frontend/package.json`, `frontend/package-lock.json`, the Hermes plugin `package.json`/`hermes-plugin.json`/`package-lock.json`, both `dist` plugin manifests, `.env.example`, both compose files' image tags, and the site badge/footer)

### Fixed
- **A foreign workspace answered `500` with an HTML error page instead of `403` JSON (PR #1077):** the workspace fence is now decided before the view builds a response, so a cross-tenant request is a proper `403` in the shared error envelope
- **The error envelope is unified across every REST adapter (PR #1081):** including a pinned regression test for the canonical envelope in `auth_tenancy`
- **Subtype entities could not be resolved as tracelink endpoints (PR #1075):** subtype links now resolve to their entity instead of failing the traversal
- **A broken deployment could be reported as a success (PR #1074):** the deploy step fails closed instead of reporting a healthy rollout
- **CI — unused ESLint directive and stale overlay pins (PR #1111, `0fcb2027`):** an `eslint-disable` for a rule the config never enables only surfaced with a fresh `node_modules` and broke the lint gate; the two #985 dismissal pins still clicked the removed `notification-bell-toggle`, and are now re-pointed at the assistant overlay. Verified against a live stack (6/6 green)
- **Docs — MCP surface counts and capability claims corrected against beta.16 reality (PR #1085, `b30767f2`, `98b1c9a8`, `23ffed8d`):** the README and the capability-tier and error-shape claims no longer overstate the surface

### Changed
- **REST breaking change — `Requirement.level` is server-derived and read-only (PR #1111; ADR-005):** a client that still sends `level` on create or update is ignored on that field, not rejected; the value is recomputed from the hierarchy. Clients must stop treating `level` as writable input
- **REST breaking change — the ADR-006 field kinds (PR #1111; ADR-006):** `Artifact.stakeholder` is a **list** rather than a string, `Adr.deciders` and `Issue.assignee` are `Actor` relations, and `origin_link` no longer exists. See *Known open points* for what this means on an already-bootstrapped instance
- **Changelog maintenance:** the stale `## [Unreleased]` duplicate of beta.16's CR-08 entry was cleared, and its content stays released under beta.16

### Known open points
- **Upgrade path for ADR-006 field kinds on an already-bootstrapped instance — OPEN, measured, not guessed.** `bootstrap_attribute_definitions` without `--reset` only *appends* missing attributes: it never changes the `field_kind` of an existing attribute and never removes one. On an instance bootstrapped before this cut, the stored definitions were measured after the upgrade and still hold `stakeholder` as `text`, `deciders` and `assignee` as `text`, and `origin_link` still present. A **fresh** instance is correct (proven by the green E2E shards, which run against a fresh database). The only path to the new field kinds today is `--reset`, which rewrites the stored definition and therefore discards admin customizations. A proper value migration is tracked as a follow-up; it is the AWMS value-migration gap (#940) in a second location
- **W5 — baseline rollback semantics: additive versus CCB — NOT DECIDED (#50):** open question from the same decision round. The recommendation on record is additive now with an optional CCB gate later, but the decision was not taken, so no W5 code is in this cut
- **A moved overlay can lose its dismissal path silently:** the #985 pins had pointed at a removed component for a full cycle, which is how a real regression class can pass review. The pins are kept rather than deleted for that reason; a static check for `data-testid`s that no longer exist would close the class
- **The E2E workspace helper is order-dependent:** `getWorkspaceId` resolves `items[0]` from the workspace list, so on a developer database littered with leftover `e2e-*` workspaces it can pick a test leftover whose workflow has no `draft → in_review` edge. Measured: 6 local failures that are absent in CI on a fresh database. Not a product defect, but it makes local E2E runs untrustworthy

### Verification
Measured on this cut, not copied from a claim:

- **CI on `0fcb2027`: 14/14 checks green** — `lint`, `frontend-test`, `backend-test` sets 1–4, all four `e2e` shards, plus the actionlint, agent-template, requirements-drift and Hermes-plugin gates
- **Backend:** `10015 passed, 13 skipped, 1 xfailed`, plus 4 errors confined to `test_mcp_api_key_roles.py`, which needs a live stack; the same files pass in the CI backend sets
- **Frontend:** `250/250` test files green on the final full run; an earlier run in the same cycle showed 3 intermittent failures that did not reproduce
- **Static checks:** `ruff --select=F821,F822` clean; `npx tsc -p tsconfig.build.json --noEmit` clean; `npm run lint` (which includes `--report-unused-disable-directives`) reproduced with a fresh `npm install` exactly as CI runs it — 0 errors, 290 warnings
- **Targeted E2E:** `overlay-dismissal.spec.ts` 6/6 green against a live stack after the re-point

## [1.8.0-beta.16] — 2026-09-26

> **This beta is explicitly NOT an external production or QA release.** It is an
> internal pre-release cut prepared on `release/v1.8.0-beta.16` (base
> `origin/main` = `73892571`). The audit waves W0/W1/W2 shipped below are
> **partially** implemented — their exit criteria are **not** fully met (see
> *Known open points*), W3–W5 have **not** started, and the regression suite is
> **not green** at this cut (see *Verification*). Nothing here constitutes a
> production, staging or QA deployment approval.

### Added
- **W0 — evidence/decision baseline and the W0/W1 security slice (PR #1070, `82f13395`):** hardens the W0/W1 security boundaries. W0 is **partially** implemented — the evidence baseline and the W0/W1 slice are in place, the W0 exit criteria are **not** fully met
- **W1 close-out — RLS exit evidence, legacy API-key inventory, negative tests (PR #1071, `f85407f7`):** tenant-isolation coverage assertions, a migration arming RLS on the baseline delta-index entry, projector RLS arming checks, and a strictly read-only management command that inventories legacy API keys without exposing or mutating secret material. The actionlint gate is pinned to a digest-resolved image and the one real finding it reported is fixed, and W1 negative tests now fail when a security control regresses
- **W1 review round — workspace-fence hardening (PR #1071, `7012a7c2`):** a real bug is fixed whereby the workspace-fence rule was `if not workspace_ids`, so a fence of non-canonical entries previously passed as set; the fence is now decided by canonical UUID round-trip. The actionlint job switches to implicit workflow discovery with job-scoped `permissions: contents: read`, `context_graph/tests` joins the CI matrix, future-facing rotation classification is pinned per contract rule, and the RLS exemption justifications are made honest about Django-admin exposure and guarded by a claim marker
- **Interview formalization audit and outbox events (PR #1073, `14fc05e5`):** single formalize, multi formalize and `abandon()` now write an `AuditEntry`, and `abandon()` emits an `INTERVIEW_ABANDONED` outbox event. A swallowed transition now logs a warning and is recorded as `workflow_transition_applied`, so success and failure stay distinguishable. Adds migration `0027` (single `AlterField` on `event_type`, no data migration)
- **MCP/REST multi-interview parity (PR #1073, `14fc05e5`):** `confirmed_proposal` is added to the `interview.formalize` MCP schema and forwarded, so REST and MCP share one multi-interview contract — the published MCP multi-formalize path is no longer permanently blocked. Single-MCP without a proposal keeps working
- **Documentation — system audit and improvement plan (PR #1069, `988294b6`, `66e21f56`, `e3df119e`; status addendum `49edead8`):** the 2026-09 system audit improvement plan, the architecture-boundary and frontend accessibility audit reports, and a dated W0–W2 implementation-status section. The status section states explicitly that green tests alone never mark a track `VERIFIZIERT`
- **Release plumbing:** all 12 distribution version carriers advanced to `1.8.0-beta.16` (`VERSION`, `frontend/package.json`, `frontend/package-lock.json`, the Hermes plugin `package.json`/`hermes-plugin.json`/`package-lock.json`, both `dist` plugin manifests, `.env.example`, both compose files' image tags, and the site badge/footer)

### Fixed
- **Workflow transition business-graph validation ran outside the row lock (CR-08; PR #1073, `6f145c87`):** no caller forwarded `expected_version`, so two racing transitions could both validate their edge against a stale `current_state` and the loser wrote a never-validated history edge. Validation and write now share one lock, `expected_version` is forwarded through `WorkflowFacade.transition` and the REST/MCP callers, and a stale revision yields `409` instead of a misleading `400` — or, as before the fix, `500`
- **Interview formalization had no lock, constraint or idempotency guard (CR-05/CR-06/CR-07; PR #1073, `14fc05e5`):** the status check ran unlocked, so two concurrent callers could both formalize. `_lock_in_progress_session()` is now extracted from the already-correct multi path and used by the single path and by `abandon()`, so `abandon()` can no longer flip a just-formalized session via the declared `completed -> abandoned` edge
- **Global definition propagation was neither atomic nor orphan-safe (CR-09/CR-10; PR #1073, `d4d912bf`):** `_persist()` committed the global definition row outside any surrounding transaction and only then propagated to the derived per-workspace rows, so a failing propagation left global and derived truth diverged. Both now run in one `transaction.atomic()`, proven by fault injection before and after the derived write
- **Global `delete_state` had no live-item gate (CR-09; PR #1073, `d4d912bf`):** deleting a state propagated into every inheriting non-customized workspace, including workspaces holding live items in that state. A fail-closed `OrphanedStateError` gate now raises and maps to HTTP `409`, held with the write in one transaction with `select_for_update` on the global definition. The gate is a single condition — rolling it back is one call, not a schema step. The provisioning repair refuses to orphan a live item and names every row it did not repair; a customized row is never touched
- **Bluepencil host identity bridge (PR #1055, `3caff390`):** the review sidecar now gets a host identity bridge, so annotation anchors resolve against the right host
- **Login timeout cause was lost (PR #1055, `e3db334a`, `94a3737a`):** the timeout error cause is now preserved, including under ES2020

### Changed
- **REST breaking change — `expected_version` / `If-Match` on `POST /api/v1/<entity>/{id}/transitions/` is now enforced (CR-08; PR #1073, `6f145c87`):** a client-supplied revision was previously read by the view and then silently dropped, so requests that carried `expected_version` or an `If-Match` header and received `200` are now answered **`409 CONFLICT`** when the item's workflow revision has moved on. Clients that relied on the old silently-ignored behaviour (or that send a stale revision without checking) must handle `409` — re-read the item and retry. Omitting the revision is unchanged and stays last-writer-wins. On this route the tag denotes the **workflow revision** (`version`, now returned by both the GET and the POST response of `transitions/`), *not* the entity ETag that `If-Match` carries on `PATCH` and that answers `412`
- **Global default endpoints answer `409` on a refused orphaning delete (PR #1073, `d4d912bf`):** clients of the global default-state endpoints must handle a new `409` where a delete would orphan a live item
- **Project metadata refresh (PR #1072, `22aeae4e`):** `.meta-config/project.yaml` only — no product behaviour change
- **Two migrations added:** `backend/application/migrations/0027_alter_domaineventoutbox_event_type.py` and `backend/baseline/migrations/0010_baseline_delta_index_entry_rls.py`. `makemigrations --check --dry-run` reports no pending changes

### Known open points
W0/W1/W2 are **partially** implemented; no track is `VERIFIZIERT`. Still open:

- **D1 constraint** — the `UniqueConstraint(session, artifact)` on `InterviewSessionArtifact` is **deliberately deferred** and recorded as a named follow-up (Interview-Formalize-Constraint)
- **Correlation field** — **open**. The W2 exit criterion "Tenant, Workspace, Actor, Version **and correlation**" is not met because the correlation field is missing
- **W2 negative test 6** (chat/provider outage) — **missing entirely**
- **CR-13** — **untouched**: no test, no implementation
- **CR-17**, **CR-22**, **CR-26** — **unchanged open**. W2 closed none of them
- **`pl_user`** — **unchanged open**, recorded as a prioritized follow-up
- **Service-wrapper `expected_version` gap** — **open**
- **Orphan-gate residual window** — **open**, deliberately not closed and instead documented in the code
- **Error/status semantics** — the W2 criterion "same versioned error/status semantics" across REST, MCP **and UI** is **not** met: the UI layer was not touched
- **W3** (contract/SE-SSOT and integration contracts), **W4** (CI, release, resilience, operations) and **W5** (UX, accessibility, external maturity decision) — **not started**. No wave abort was triggered and no global release stop criterion was hit: W2 is neither stopped nor complete

### Verification
Measured on this cut, not copied from a claim:

- **Backend** (`pytest`, backend test service): `9687 passed, 12 skipped, 1 xfailed, 4 errors` in `2017.55s`, exit `1`. All 4 errors are in `mcp_server/tests/test_mcp_api_key_roles.py::TestMcpApiKeyRolePropagation` and are a **live-stack test precondition**, not an assertion failure: that module drives a real HTTP server (its own docstring says so) and its `seeded_workspace_id` fixture requires a seeded `Demo Workspace`. An earlier revision of this block attributed the failure to pre-existing tenant drift; that explanation is **disproven and withdrawn** — the login JWT used by the fixture (`_get_bearer_token()`, `test_mcp_api_key_roles.py:125-146`, `SYSTEM_ADMIN_USERNAME`/`SYSTEM_ADMIN_PASSWORD`) reaches the demo tenant `7a539397-…` as well, so there is no tenant mismatch. The verified cause is **pagination**: the fixture reads only `data.get("results", [])` (`:296`), i.e. **page 1 only**, of a list that `StandardPagination` serves with `PAGE_SIZE: 25` ordered by `-modified_at` (`backend/reqogniloom/settings.py:536-537`). `next(..., None)` at `:298-300` therefore returns `None` and `assert seeded` fails at `:301` with a misleading `is bootstrap_admin/seed_demo loaded?` message. A read-only REST probe during the full run measured `count=377` with `Demo Workspace` (`6d20f0b9-d2cf-46a0-b916-79f8b417210f`, the same workspace ID recorded in `docs/se/reports/RELEASE_v1.8.0-beta.11.md:230`) on **page 4**. Caveat, stated rather than hidden: those counts belong to the long-lived, E2E-mutated dev database of that run and are **not** reproducible on its present state — re-probed during this verification the workspace table of the live dev database holds **0 rows** (postgres restarted, `seed_demo` not re-run since), so the stable, reproducible part of this finding is the *failure class* and its code path, not the row counts. This weakness is not new: it is documented as KI-1 since `RELEASE_v1.8.0-beta.11.md:226-235`, re-confirmed as "weiterhin vorhanden" in `RELEASE_v1.8.0-beta.12.md:282-285`, and tracked in `docs/se/reports/KNOWN_TEST_GATE_REDS.md` §2 — which for a *different* run attributes the reds of the same class to the dev database's 10-active-API-key cap combined with an unchecked `DELETE` in `_revoke_all_active_keys()`. Both descriptions concern a non-reproducible dev database; neither is a product defect. `seed_demo`/`bootstrap_admin` change nothing here (the workspace, when present, already exists) and a fresh test database is ineffective, because the test runs against the live stack rather than the test database. **The module is deliberately skipped in CI:** `pytestmark` carries `pytest.mark.skipif(bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")))` (`test_mcp_api_key_roles.py:79-90`) and the `integration` marker is "nicht Teil der Unit-Suite" (`backend/pyproject.toml:18`). Proof — a targeted run of that module with `CI=true` reports `collected 8 items` → `8 skipped`, exit `0`; the same run without `CI=true` reports `4 passed, 4 errors`, exit `1`. The test file has no commit in `v1.8.0-beta.15..HEAD`
- **Frontend** (`vitest`, frontend test service): `2201 passed, 3 failed` of 2204 in 237 files (`2 failed | 235 passed`), exit `1`. All failures are `Test timed out in 5000ms` in filesystem-scanning ratchets (`design-tokens.test.ts`, `link-type-consumers.test.ts`). **Non-determinism, measured:** the same full run was executed twice and produced **2 failures in 1 file** on one pass and **3 failures in 2 files** on the other — same cause, changing shape, i.e. load-induced and last-order-dependent rather than a fixed defect. The scanned scope is essentially unchanged across the delta: the `.tsx`/`.ts` set the ratchets walk grew from **599 to 604 files (+0.83 %)** between `v1.8.0-beta.15` and this base commit, so the timeouts are not explained by scan growth. Running the two files **in isolation at the default 5000 ms timeout** (no `--testTimeout` override) gives `19 passed`, exit `0`, with `design-tokens.test.ts` at `4763 ms` — i.e. already within ~5 % of the default budget, which is why the full run tips it over. Neither file, nor `frontend/src/styles/tokens.css`, has a commit in `v1.8.0-beta.15..HEAD`
- **Authoritative gate — CI on the release base commit `73892571`:** **green.** 2 workflow runs on that commit, 14 check-runs, **14/14 conclusion `success`**, 0 failed, 0 pending: `CI Pipeline` (run `36229673123`) and `Playwright E2E Tests` (run `36229673118`), covering `lint`, `Workflow Lint (actionlint)`, `backend-test` set-1..set-4, `frontend-test`, `e2e` (1)–(4), `Hermes IDE Plugin`, `Agent Templates & Distribution` and `Backend Requirements Drift Check`. This is the binding release condition, and the backend/frontend reds above are outside it: the failing module is CI-skipped by design, and the two frontend ratchets run under different load in CI (`docs/se/reports/KNOWN_TEST_GATE_REDS.md:37-38`)
- **Green gates (local):** `manage.py check` (0 issues), `makemigrations --check --dry-run` (no changes detected), both compose `config -q` validations, `git diff --check`, the version-carrier consistency check (12 files / 22 occurrences, all `1.8.0-beta.16`) and the pre-release gate dispatcher (exit `0`, with `action-pin-validation` really executed and all action pins verified upstream; `artifact-freshness` and `docker-image-scan` self-skipped for missing prerequisites)
- **Release build:** `make build` / `scripts/build.sh` produced **no image**, and this is **true by construction rather than by accident**: `deploy/docker-compose.yml` contains **0 `build:` sections** — it only pins prebuilt images (`pgvector/pgvector:pg16`, `redis:7-alpine`, `ghcr.io/popoboxxo/reqogniloom-backend:1.8.0-beta.16`, `ghcr.io/popoboxxo/reqogniloom-frontend:1.8.0-beta.16`, …), while the 5 `build:` sections live in the dev overlay `deploy/docker-compose.override.yml`, which `scripts/build.sh:80-92` **deliberately excludes** (documented reason: the override merges the frontend's *development* target instead of the release image, and legacy `docker-compose` v1 cannot parse its `!override` merge tag). The script therefore reports `No services to build`. The canonical release build is the tag-triggered `.github/workflows/docker-publish.yml` (`on.push.tags: ['v*.*.*']`, `:15-18`) with its fail-closed Trivy gate (`severity: CRITICAL,HIGH`, `exit-code: '1'`, `ignore-unfixed: true`, `:144-156`); images are pushed only after that scan succeeds. **No image was built for this cut, so no image digest is documented.** As the maximum reachable QS build, the frontend `tsc -p tsconfig.build.json` type-check plus a production `vite build` bundle both succeeded (exit `0`)
- **`make test` is not a release gate.** By project convention the authoritative release condition is the CI run on the release base commit, not a local `make test`: the local verification table of the previous release contains no `make test` row (`docs/se/reports/RELEASE_v1.8.0-beta.15.md:145-152`), `docs/se/reports/KNOWN_TEST_GATE_REDS.md:37-38` states that the authoritative gate (CI) is unaffected by any of the listed local reds, and `Makefile:22-24` documents `make test` as running unit + integration tests only, never Playwright E2E. The local full-run reds documented above are consequently reported as known, non-attributable Reds — not as a release blocker

## [1.8.0-beta.15] — 2026-09-23

### Added
- **Validation as a first-class pillar (PR #1035; #399, #402, #424, #272):** TestCases now carry provenance — `origin` (`manual` | `ai_generated`) and `reviewed`, written exclusively through `POST /api/v1/testcases/{id}/review/` — and one shared `counts_as_verification_evidence` predicate makes coverage, precondition rule 6 and VERIF-P8 ignore an unreviewed AI-generated TestCase, so an AI draft can no longer produce a false green. `goals_enabled` now defaults to `true` and the Extended-only VAL-P1 rule requires every active StakeholderNeed to satisfy at least one active Goal (doubly gated, advisory, never able to block a baseline build). Editing a baselined artifact records drift instead of failing: `GET /api/v1/artifacts/{id}/baseline-membership/`, an additive `baseline_drift` summary on retrieve and an `affected_item_ids` change-request prefill. The requirement→test coverage report (`GET /api/v1/requirements/coverage-report/`) gains `pending_ai_review` and `scenario_kind`, `verification_method` joins the Extended approval gate, and a manual trace link to a soft-deleted endpoint is refused (system writers unaffected)
- **SE-auditor finding waivers and suppression (PR #1037; #569):** findings get a stable `finding_key`, a `BaselineGateWaiver` entity with optional `expires_at` (migration 0009) and scope-aware matching with decision-time expiry. REST exposes `POST`/`GET /api/v1/workspaces/<id>/audit/waivers/` plus a strict `include_suppressed` filter on `GET .../audit/`; MCP adds `audit.waive_finding` (write, ADMIN tier) and `audit.waivers` (read, approval authority) with the dedicated error codes `-32008`/`-32009`/`-32010`. The SPA gains the third per-finding action *Waive* (justification required), a show-suppressed filter, a suppressed badge and a waivers panel that keeps expired waivers distinguishable from active ones
- **Empty-state create guidance (PR #1039; #27, #28, #29):** the ICD list, the custom-fields editor and the trace-link panel now explain how to create the first item instead of rendering an unexplained blank area (DE/EN parity)

### Fixed
- **TRACE-P1 no longer goes silent on a cyclic hierarchy (PR #1030; #1021):** the traceability rule reports on cyclic hierarchies again instead of producing an empty result
- **Embedding dimensions in image deployments (PR #1029; #1018, #1019):** shared embedding-column catalog introspection, an idempotent `align_embedding_dimensions` management command applied by `honcho-migrate`, and a dimension-mismatch signal surfaced on `/health/`; `deploy/README.md` documents the resize path for image deployments
- **`seed_demo` bootstraps attribute definitions (PR #1038; #29):** a database populated only through `seed_demo` no longer has zero global attribute definitions — the same shared bootstrap step as `self_init` is reused, and the idempotency regression now compares a canonical content signature (attribute and workflow definitions, versions) instead of row counts alone
- **Accessible trace-link dropdown (PR #1033; #318, #876):** the trace-link type dropdown is keyboard-accessible and migrated onto design tokens
- **bluepencil browser assets re-vendored to alpha.2 (PR #1032; #988):** vendoring only, byte-identical and SHA-256-pinned

### Changed
- **No static inline styles left in the SPA (PRs #1040–#1047; #876):** a new `local/no-static-inline-style` rule at error level closed the gap that the colour rule and the `STYLE_BRACE` ratchet left open (a new non-colour inline style passed both), and the seven follow-up stages migrated every remaining carrier onto co-located CSS modules. `STYLE_BRACE_BASELINE` dropped 705 → 3 (all three comment-only) and the frozen exemption list went 70 → 0, so the rule now guards all of `src`
- **E2E hardening and tenant predicates (PR #1034; #947, #433):** the waterkettle fixture is idempotent (the created diagram/ICD ids are returned, so the cleanup loops are no longer dead code), generic selectors and an always-true version assertion were removed, and the explicit `tenant_id` defence-in-depth predicate in the architecture-tree bundle gained a mutation-probed regression test
- **Frontend build artifacts ignored (PR #1036):** `frontend/tsconfig*.tsbuildinfo` and `frontend/vite.config.{js,d.ts}` are no longer tracked working-tree noise

## [1.8.0-beta.14] — 2026-09-21

### Added
- **Unified workspace memory store (RFC #1002):** the platform's long-term memory now lives in a single `mem_memory_entry` table under row-level-security instead of split stores; every create path writes a provenance record (scope, owner, workspace, artifact link, source) so the `user`, `workspace` and `artifact` scopes share one persistence and retrieval contract (PR #1020)
- **Memory service, policy and transport surface (RFC #1002):** the `MemoryEntryService` façade (ADR-01) is now reachable over REST and MCP — six `memory.*` tools (`memory.write`, `memory.get`, `memory.digest`, `memory.query`, `memory.list`, `memory.forget`) and sixteen `/api/v1/` routes covering workspace entries/search/digest, artifact memory/digest, global entry detail/promote, the self-service `memory/me/`, workspace and system memory settings, the system workspace overview and projection, and entry export. Writes are rate-limited through `MEMORY_WRITE_RATE_LIMIT_PER_HOUR` (default 60); the active backend is selected by `MEMORY_BACKEND` (`pgvector` default, `honcho` optional) (PR #1022)
- **Artifact-scope memory and prompt injection (RFC #1002):** artifacts now own memory, and `prompt_resolver` feeds the resolved entries into the prompt through `memory/context_builder.py`, which emits the sections `Artifact context:`, `Workspace context:` and `User context:` in artifact-first order and fails open when memory is unavailable (PR #1023)
- **Memory UI (RFC #1002):** a workspace memory view and an artifact memory panel expose the entries, the consolidated digests and a degraded-backend banner in the SPA (PR #1024)
- **Honcho backend — sessions, deriver and `digest` (RFC #1002 F6):** the optional `honcho` profile gains its session/deriver wiring and the consolidated `digest` capability behind `MEMORY_BACKEND=honcho` (PR #1025)

### Fixed
- **Degraded memory signalling (RFC #1002):** `backend/memory/health.py` returns one envelope `{backend, ok, detail, degraded, digest_available}` on every memory response, the same state surfaces as the `memory_backend` component of `GET /api/v1/admin/health/`, and the UI banner reports an unavailable backend instead of a false `ok` (PRs #1022, #1024)

### Changed
- **MCP tool catalogue corrected to 215:** the documented tool count across the distribution and the docs now reflects the real 215-tool catalogue, and `.playwright-mcp/` is ignored so local browser-tool state cannot leak into the repository (PR #1026)
- **`x-opencode-session` header and container-DNS runbook:** the `opencode_go` provider attaches the `x-opencode-session` header only when `LLM_OPENCODE_SESSION` is set (unset ⇒ no header, the default), and `deploy/README.md` documents how to fix LLM calls that fail with `ConnectError` from the backend container's DNS (PR #1027)
- **Release reporting (v1.8.0-beta.13):** the beta.13 release report is finalised with the shipped tag, pre-release and GHCR publish evidence (PR #1017)

## [1.8.0-beta.13] — 2026-09-20

### Added
- **Local readable `uid` for every artifact (#932):** Eight artifact models documented an *auto-generated* `uid` that no code ever produced. A per-`(workspace, item_type)` monotonic `UidSequence` now allocates `{PREFIX}-{NNN}` on every create path (atomic against the `(workspace, uid)` constraint and non-recycling); a client-supplied `uid` is answered with `400` instead of being silently dropped; the eight "import key" help texts are corrected; the Needs/Architecture trees render the `uid` (the UUID short hash stays a legacy fallback); and an AWMS `value_strategy: sequence` plan backfills rows created before the feature (PRs #1005, #1011, #1013)
- **ReqIF identity separated from the local `uid` (#1003):** the external ReqIF identity moved onto dedicated `Artifact.reqif_*` fields with partial unique constraints; import matches on them and export prefers the stored identifier, so a round-trip keeps both the local identifier and the source key (PR #1004)
- **INCOSE/IEEE 29148 requirement attributes (#871, #583):** `Requirement.rationale` and `Requirement.source` are real model columns now, carried end to end (serializer, REST create/patch, service, MCP) and merged into existing attribute definitions; `owner`/`priority` remain Artifact-level system fields and `acceptance_criteria`/`verification_method` stay stage-mandatory from the standard preset (PR #1014)
- **`satisfies` / `realizes` / `refines` in the trace-link catalog (#950):** the three SE validation/satisfaction semantics are built-ins again — `satisfies` is the coverage-relevant Requirement → Goal edge, `realizes` the Requirement → Goal realization claim, `refines` Requirement → Requirement; migration `0008` seeds them per tenant, and the frontend label fallback follows (PR #1010)
- **AWMS value-migration catalog completed (#930):** `deprecate_attribute`, `export_scope` and `import_scope` now run through the one engine (PR #1012)
- **Environment-configurable default link types (#989):** `DEFAULT_TRACE_LINK_TYPE` / `DEFAULT_DECOMPOSITION_LINK_TYPE` decide what a new workspace starts with and act as the empty-column fallback (PR #1009)
- **MCP surface:** coverage/VCRM/SE-auditor tools (#410) and a filtered, compact tool catalogue (#866) (PRs #1001, #1000)
- **Marketing site:** interactive GitHub Pages one-pager (#979)

### Fixed
- **Admin backups are gzip-compressed (#823):** `admin.backup_create` stores `<id>.json.gz` (Django's `loaddata` reads it transparently; existing uncompressed dumps still restore) (PR #1008)
- **Deployment robustness (#918):** the compose default image tag was four betas stale (`1.8.0-beta.8` → current), `.env.example` gained the operational variables the compose supports — including the README's *first stumbling block* `CSRF_COOKIE_SECURE` — `redis` got a named volume for its already-enabled AOF (queue/cache no longer vanish on recreate), and `bluepencil` is marked DEBUG/QS-only on every surface (PR #1015)
- **beta.12 QA bundle (#996)** across API, health, UI and bluepencil, plus the change-reason refusal surfaced at the field (`#995`)
- **Notification popover is dismissible (#985)** (PR #992)
- **UI consistency:** control standard applied to workspace settings (#986) and requirement trace links unified with derived labels and allocation (#998)

### Changed
- **E2E hardening (#947):** state-dependent and flaky Playwright specs stabilized (PR #997)

## [1.8.0-beta.12] — 2026-09-18

### Added
- **Collaboration — Comments & Notifications (Menschen im System, collaboration half):** Artifact comments and a user notification feed are now first-class citizens: new `Comment` and `Notification` models with row-level-security policies, a `CommentService` with the `comment_added` trigger, and a `NotificationService` with notifications for assignment (bound to the artifact attribute gateway), workflow `transition_pending`, `suspect_flagged` and `comment_added`. Adds a user-global notification-preference opt-out (four switches, no RLS by design), REST endpoints for artifact comments, the notification feed and self-service preferences, an MCP `comment.*` tool group, and a frontend `CommentPanel`, notification bell and profile preference section with DE/EN translations. Unimplemented comment/notification viewset routes now return 405 instead of 500 (PR #956)
- **Definition-Driven Requirement Create Dialog:** The requirement create dialog now renders the same definition-driven field structure as the edit dialog through the existing `ArtifactForm` machinery — no second renderer. Extended attributes land in the `custom_fields` carrier, the required gate only counts actually rendered/editable fields (a hidden mandatory field no longer blocks creation), required enums initialize with `default ?? options[0]` so gate and UI agree, `editable:false` fields are omitted, and an empty or failed attribute list falls back to the legacy minimal dialog. The `req-new-title-input` / `req-new-save-btn` E2E contract is preserved on both paths (PR #974; #583)
- **Optional Bluepencil Review Layer (Self-Hosted Sidecar):** An opt-in review/annotation layer can now be attached behind a global server flag plus a client-side runtime probe. The sidecar is a vendored, dependency-free `dist/server.js` served behind the `bluepencil` Compose profile (`make bluepencil` / `make bluepencil-down`), the browser bundle loads from a versioned, SHA256-verified path, and the existing `data-testid` convention doubles as the default annotation anchor. Strictly opt-in: the app probes nothing unless `VITE_BLUEPENCIL_ENABLED=1` is set alongside the `bluepencil` Compose profile — the loader flag is read at startup, so the frontend service must be restarted after a change — and logout tears the layer down. The integration plan documents the deliberate limit (no user auth, no tenant isolation → QS/demo only) and the production path (Option A, DRF `ReviewNote` with JWT + RLS) (PRs #972, #975)
- **ETag/If-Match Optimistic Locking & Runtime-Configurable Rate Limits:** Requirement, TestCase and Baseline updates support `If-Match` with `412` on stale versions (the existing `expected_version` `409` path is unchanged) and the Requirement UI is wired to it; REST and MCP rate limits are now runtime-configurable per tenant and deployment, with audit and cache handling (PR #959; #868, #923, #944, #35)

### Fixed
- **Security, API-Contract, Audit-Governance & UI/a11y Bulk:** Granular API-key scopes (`read_only < author < admin`, REST + MCP, legacy `read`/`write` aliases kept) with all governance surfaces moved to the admin tier; agent self-approval beyond the proposed state now yields `403` and agent self-confirm/discard returns `403` instead of `500`; one consistent free-text sanitization policy (markup rejected with `400`, text treated as data); read-only and unknown fields rejected with `400` instead of being silently dropped; key scope checked before the key limit; SE-auditor calibration (TRACE-P2 warning instead of blocker, ARCH-003 aggregated from 683 to 28 findings), preset `mandatory_fields` warnings scoped to real consumers, per-blocker waivers with mandatory justification, structured JSON-RPC errors for `audit.ai_review`, and failed audit runs can no longer render as consistent; `test_type` unified as single source of truth with `verifies` links counting as coverage. The accompanying UI/a11y/i18n wave aligns admin create dialogs with the design system, adds accessible names, unifies create actions, migrates pseudo-modals to the shared `Dialog` primitive, announces dynamic validation via `aria-live`, and restores missing i18n keys (PR #958; #865, #913, #914, #820, #915, #916, #917, #581, #912, #821, #951, #952, #816, #953, #886, #889, #954, #955, #797, #873, #677, #925)
- **CWE-209 Sweep, Scoping, Auth & UI Consistency Bulk:** 42 response sites no longer leak exception text to the client, backed by a guard test that fails on new leaks; `permissions.check` uses a structural discriminator instead of a debug string; the login-body token is deprecated behind `AUTH_LOGIN_INCLUDE_BODY_TOKEN`; `/health` now really probes the memory/embedding backend (`503 degraded` instead of a false `ok`); `suggest_architecture_for_requirement` fixes case-sensitive, object-blind UUID matching; and the UI wave synchronizes navigation state, clarifies list identifiers, groups requirement-form attributes into SE sections, unifies token-based badges, and balances the responsive KPI grid and smartphone bottom-sheet dialogs (PR #959; #697, #722, #696, #911, #825, #665, #666, #668, #807, #804, #803, #675, #809, #806, #874)
- **Unknown-Field Rejection Completed & Derivation Rationale Persisted:** `UnknownFieldRejectionMixin` now covers the remaining top-level write serializers and the raw write routes without a serializer, all returning the same `400 {"error": {"code": "VALIDATION_ERROR", ...}}` envelope, backed by a discovery guard test. The actor-generated `rationale` is no longer discarded on derivation: MCP tool authoring and `architecture.decompose_commit` persist it to the `custom_fields` carrier for both the architecture element and its requirement (PR #961; #851, #583)
- **Preset Change Re-Materializes Workspace Attribute Definitions:** `workspace_definition_store.resolve()` no longer returns a stale definition for the wrong preset — non-customized definitions are re-materialized on preset change, compatible customizations are fully preserved (including sections/flows), and incompatible ones raise an explicit `AttributeDefinitionConflictError` instead of silently running on the old definition. The conflict is surfaced actionably on REST (`409 CONFLICT`, including export), MCP (`VALIDATION_ERROR`) and as a fail-closed approval gate; no migration required (PR #973; #960)

### Changed
- **Dependency Updates:** Nine Dependabot bumps: `psycopg2-binary >=2.9.13,<3.0`, `django >=6.1.1,<6.2`, `whitenoise >=6.12.0,<7.0`, `anthropic >=1.5.0,<2.0`, `numpy >=2.5.3,<3.0`, `eslint 10.9.1→10.10.0`, `@tanstack/react-virtual 3.14.11→3.14.12`, `lucide-react 1.28.0→1.46.0`, and `react-dom` / `@types/react-dom` (PRs #962, #963, #964, #965, #966, #967, #969, #970, #971)

## [1.8.0-beta.11] — 2026-09-14

### Added
- **Attribute System v3 — Transport Parity & Gateway Seam (WS1):** REST and MCP `custom_fields` write/read parity for the wired artifact types, an `icd` MCP tool group behind the new `ArtifactAttributeGateway`, artifact-type discovery and section coverage, plus a REST/MCP transport contract-matrix ratchet that pins the behaviour (PRs #943, #945; #935)
- **Attribute System v3 — Identity & System Fields (WS2):** New `Actor` entity and `ActorService` with a gateway adapter; `owner`, `reporter` and `priority` wired as system fields across the remaining artifact types (Adr, Issue, CR, …); new `ActorPicker` and system-field rendering; `uid` degraded to an import key while `id` is exposed as a system field (PR #945; #936)
- **Attribute System v3 — Display Engine (WS3):** Display properties (`copyable`/`reveal`/`mask`/`format`) added to the attribute schema, a `RevealValue` wrapper and a generalized `ArtifactId`, plus id display-property backfill and mask/a11y fixes (PR #945; #937)
- **Attribute System v3 — Layout Engine (WS4):** A 12-column layout flow schema with a matching renderer/editor, and a defined empty-vs-absent contract for flows (PR #945; #938)
- **Attribute System v3 — Central Attribute Catalog (WS5):** A central attribute-catalog backend and UI entry, with capped catalog text fields and length validation (PR #945; #942)
- **Attribute System v3 — AWMS Value Migration (WS7):** A migration engine and interfaces plus the first AWMS migration plans, including pinned dry-run actor safety (PR #945; #940)
- **Attribute System v3 — Specification & ADR-004:** The attribute usability contract, the v3 specification with 3-stage matrix, the ADR-004 carrier model, and documentation of staged system-field visibility (PRs #931, #943, #945; #934)

### Fixed
- **Attribute v3 Hardening:** The workflow-status editor stays interactive under `workflow-editable`, malformed workspace preset blobs are normalized to a valid tier, the Risk `owner_name` PATCH and the AWMS actor fallback are corrected, catalog text fields are capped/validated, and N+1 status resolution on list paths is avoided (PR #945)
- **Preset `mandatory_fields` Scoped per Item Type:** Mandatory fields are now resolved per workspace/item-type definition instead of a flat workspace list, fixing the beta.10 QA finding where 22 preset mandatory fields silently matched no attribute (#912) (PR #943)
- **B1 API-Contract & B4 Embedding Bugfix Bundle:** `test_type` is accepted again in the TestCase create contract (#864), the trace-link picker is de-duplicated by artifact id (#832), `artifact.search` relevance scores are normalized to [0,1] (#827), the embedding dimension is environment-configurable (#826), missing embeddings are generated lazily for similar-search (#847), Celery-beat liveness is reported via heartbeat (#822), and the Honcho embedding config/health probe is parametrized (#911) (PR #933)
- **E2E Visual-Regression Stability:** Visual-regression snapshots are stabilized against CI drift (PR #910)

### Changed
- **Attribute System v3 — Staged Rollout (WS6):** The 3-stage attribute matrix is rolled out (priority and MoSCoW retained for the Need type only), with the staged system-field visibility documented (PR #945; #939)
- **MCP Tool Manifests Regenerated:** Regenerated for the system-field schemas, the `attribute_migration` tools and the Risk system fields (PRs #943, #945)
- **Test Infrastructure & CI:** Backend-test timeout raised for cold set-3 MCP installs, non-prod throttle rates pinned in test settings, the attribute-definitions suite added to the backend test matrix, and backend fixtures mounted into the frontend-test job (PRs #933, #943)
- **Frontend Package Version Synchronized:** `frontend/package.json` and `frontend/package-lock.json` now track the repository `VERSION`; both had stayed at `1.0.0` through earlier betas despite the distribution versioning rule requiring exact agreement

## [1.8.0-beta.10] — 2026-09-11

### Added
- **Attribute Definition v2 — Create/Delete, Sections, Export/Import:** Custom attribute definitions can now be created and deleted at both Global and Workspace scope through one shared validation path (snake_case, uniqueness, no collision with a real Django model field) that the existing edit flow already used. Adds a table/list-view toggle, an options editor for enum/multi-enum attributes with a `count_usages` safety check before removal, per-attribute origin badges + type icons, `sections[]` with visibility toggling and a half/full CSS-Grid layout (stored in `definition_json`, no migration, lazily materialized), and export/import of definitions at both scopes with skip/overwrite/rename collision handling plus a REST + MCP surface (PRs #901, #902, #905)
- **AI Proposal State (Rule 0):** Agent-authored workflow items (MainGoals, Requirements, TraceLinks, …) are created in a new `proposed` state and can never be confirmed by the same agent — enforced across direct transitions, `outdate()`, bulk-confirm, and both hard-delete paths. Trace-link proposals are now exposed over REST (list/confirm/discard), including the previously unserialized `proposed_by`/`proposed_at` fields, and the frontend review queue gained an AI-proposals mode with bulk confirm (PR #904)
- **Agent API-Key Identity & Scoping:** `ApiKey` now carries agent identity, scope and expiry fields; read-scoped keys are denied writes, workspace-restricted keys are fenced out of other workspaces, and audit entries record the caller's real `actor_type` instead of a hardcoded `user` (PR #904)

### Fixed
- **Interview Engine — Formalization, Provenance, Transcript & Surface:** `formalize()` now dispatches through the `ARTIFACT_CREATION_ADAPTERS` registry for all 8 in-scope artifact types instead of Requirement only, fixing real crashes for ArchitectureElement and Risk; interview provenance is shown on every artifact detail view for single- and multi-kind sessions; `InterviewSession.transcript_summary` plus a sliding-window compressor caps prompt growth after 10 turns (fixing transcript data loss with the default mock provider); and `/interviews?start=multi` is now a real discovery entry point while the floating widget is reduced to a launcher (PR #903)
- **API-Key Scope Bypass:** Enforced key scope on ~25 REST views that used `RbacPermission`/`HasOperationPermission` without checking it, and closed the same bypass on the MCP tool-registry's RBAC-exempt paths; `main_goal.approve` now resolves its target state by meaning instead of list position (PR #904)
- **Attribute Definition Round-Trip and Guards:** Export/import no longer drops `sections[]`, import runs the same name validation as create (including the core-field-collision guard), workspace-scoped create/delete return 403 (not 500) for a foreign workspace, `count_usages` correctly counts multi-enum option usages, a required attribute inside a hidden section no longer blocks artifact creation, and renaming/deleting a section keeps its visibility/layout state in sync (PR #905)

### Changed
- **Agent-Meta v1.1.0 Upgrade:** Upgraded the agent-meta framework to v1.1.0, tuned auto-commit roles and thresholds, and untracked generated provider directories (PRs #906, #908, #909)

### Known Issues
- Multi-mode interview sessions do not yet trigger transcript compression (the compressor call site is single-mode only); multi-mode assistant chat entries also display the raw fenced JSON proposal block alongside the parsed proposal card (cosmetic) — both documented as non-blocking follow-ups in PR #903
- Cascading delete of a non-proposed artifact can still remove attached `proposed` trace links — a deliberate non-fix in PR #904
- Two minor attribute-definition UX polish items were deferred (option removal keyed by value instead of index; raw `exc.message` instead of `extractErrorMessage` in two dialogs) — PR #905

## [1.8.0-beta.9] — 2026-09-11

### Added
- **Native Codex CLI Package:** New distribution artifact at `dist/codex/` enabling command-line access to ReqogniLoom capabilities via the Codex protocol. OpenCode integration now surfaced and documented in release checklist (PR #900)

### Fixed
- **Link-Types Migration 0081 Legacy Data Handling:** Migration now correctly grandfathers existing real-world trace links that predate the eight-type catalog system, preventing deployment failures on existing databases with legacy link data (PR #896)
- **Frontend Container Restart Loop on Non-Root Execution:** Removed tmpfs mount that shadowed the nginx cache directory in non-root deployments, fixing persistent restart loops during production deploys (PR #897)

### Changed
- **Release Automation:** Hermes IDE plugin version now automatically synchronized to repo VERSION during release process; tag-schema-consistency validation added to pre-release checklist to prevent deploy-automation breakage from malformed version tags (PR #899, PR #898)

### Dependencies
- Dependency updates: dompurify, @tanstack/react-virtual, @xyflow/react, react-router-dom, openai, gunicorn, reportlab, pypdf, sentence-transformers, github/codeql-action, and transitive pins (PRs #833–#843)

## [1.8.0-beta.8] — 2026-09-10

### Fixed
- **Backend Docker Image Size Regression:** Reduced backend image size from 9.23GB to 2.56GB (72% reduction). Root cause: duplicate CUDA torch installation from two separate `pip install --prefix=/install` invocations that did not share resolved-package state. Fixed by consolidating into a single `pip install` pass with explicit CPU-torch index URL, eliminating redundant nvidia package bloat while maintaining pytest/pytest-django and embedding smoke test functionality (PR #892)

## [1.8.0-beta.7] — 2026-09-10

### Added
- **Tenant-Configurable Trace Link Types Catalog:** Replaced hardcoded 14/15 trace-link types with an open, extensible `link_types` catalog app, allowing tenants to define custom link-type names, symbols, and semantics within project policies (PR #891). **Breaking wire-contract change:** old 14-type names (`parent-child`, `derives-from`, etc.) are no longer directly embedded; migration provided for existing deployments
- **Attribute Definition System & Definition-Driven Artifact Forms:** New `attribute_definitions` app enabling per-workspace definition of custom artifact fields with type, validation, and UI hints; artifact forms now render fields dynamically from attribute schemas instead of hardcoded layouts. Enables flexible schema extension without schema migration (PR #888)
- **Data Model Consolidation — One Artifact, One Diff World:** Unified generic artifact persistence layer across all content types (Requirements, Tests, Architecture, etc.), eliminating parallel domain-specific models. Single `Artifact` entity with configurable rigor presets, unified diff engine, and consolidated trace-link handling. Baseline and version-control semantics simplified (PR #880)
- **SystemAudit Follow-Up Specs:** 11 specification documents for post-beta features, including architecture views (Document, Role-based), table editing, MCP modernization, GitHub-Jira integration, interview engine improvements, and AI suggestion workflows (PRs #852–#863)

### Fixed
- **P0 Security & Robustness Hardening:** CSRF token enforcement across all state-changing endpoints; secure HttpOnly/SameSite cookie configuration; role-gated UI elements (Viewer/Editor permissions); traceability relationship cardinality guards; MCP tool audit declarations (stdio-only API-key parameter); AI decomposition robustness improvements; exception handling leaks in tool registration (PR #844)

### Changed
- **Release Infrastructure:** Added project-specific pre-release checklist to prevent recurring CI gate failures (VERSION-embedded artifact regeneration, Docker CVE scanning, GitHub Actions pin auditing); GitHub Release creation now mandatory (PR #819)

## [1.8.0-beta.6] — 2026-09-02

### Fixed
- **Bugfix Batch — 17 Issues Resolved:** Comprehensive batch of 17 bug fixes across REST API, MCP tooling, and E2E test infrastructure. Four self-found regressions were caught by E2E suite during QA (PR #817)

### Changed
- **Deploy Documentation & Compose Consolidation:** Optimized deployment instructions and consolidated Docker Compose files for clarity (PR #812)

## [1.8.0-beta.5] — 2026-08-31

### Fixed
- **Docker Backend Image Trivy CVE Gate:** Resolved CRITICAL and HIGH vulnerability findings in backend Docker image CI pipeline (Fixes #791). Root causes: stale duplicate setuptools metadata from two independent builder-stage pip installs without visibility; outdated pip vendoring vulnerable msgpack; unpinned msgpack transitive dependency. Fixes: removed pip from runtime image (build-time only), unified single pip install, ensured proper cache invalidation, removed pip/setuptools/msgpack SBOM poisoning (#791)

## [1.7.0] — 2026-08-23

### Added
- **System & Workspace Banners:** Admins can now publish dismissible notice banners at two scopes — a single global banner managed by System Admins in System Settings, and a single per-workspace banner managed by the Workspace Admin (or a System Admin) in Workspace Settings. Four severity levels (Neutral, Info, Warning, Critical), Markdown rendering via `react-markdown`, activate/deactivate toggle, session-scoped dismissal that is invalidated whenever an admin edits the banner, and a "dismissible" flag (Critical banners default to non-dismissible but can be configured otherwise). Banners are also shown on the public login page (#712 design, #713 implementation)

### Fixed
- **RBAC/Tenant Permission Matrix:** The Viewer role could incorrectly create API keys, and the `permissions.check` MCP tool did not accurately reflect the real RBAC matrix (Fixes #716, PR #723). The reported last-admin-guard bypass (#708) was investigated and could not be reproduced against current code; an analysis comment was left on the issue, which remains open for re-verification rather than closed as fixed
- **MCP Requirement Creation — XSS Sanitization Regression:** Fixed a regression where input sanitization was bypassed when creating requirements via MCP, reopening an XSS vector (Fixes #709, PR #721). The inconsistent UUID error-handling report (#710) was left open as a product decision requiring input rather than a code fix; an analysis comment was left on the issue
- **LLM Settings — Key Precedence & Error Classification:** A DB-stored LLM key no longer incorrectly overrides a configured environment key; authentication failures and transient/network failures are now classified distinctly, with clearer circuit-breaker diagnostics (Fixes #714, PR #717)
- **Baseline Creation — Document Scope Validation:** `baseline.create` with `scope=document` no longer raises an internal `ValueError`; it now returns a proper validation error (Fixes #715, PR #725). A related malformed-UUID 500 response leak was split out into follow-up issue #724
- **Editor Forms:** Fixed a race condition on the `changeReason` field during a concurrent background refetch (Fixes #700); custom field values no longer leak between different entities when switching the active selection (Fixes #673); forms left via the workspace tree now correctly show an "unsaved changes" warning instead of silently discarding edits (Fixes #672) (PR #728)
- **System Health UI:** The Celery Beat "unknown" status no longer reads like a dead service — it now carries an explanatory hint that this state is by design (Fixes #706, PR #726)
- **Minor UI Fixes:** Multiple "Create Need" buttons sharing the same accessible name are now distinguishable (Fixes #678); `InterviewWidget` no longer crashes in private/incognito browsing modes where `localStorage` access throws (Fixes #679) (PR #727)

### Changed
- **Dependency Updates:** `dagre` 3.0.0 → 3.1.1 (PR #640); Anthropic SDK `<1.0,>=0.120.2` → `>=0.122.0` (PR #639); `reqif` `<0.1,>=0.0.53` → `>=0.1.0` (PR #637); `pytest-django` `<5.0,>=4.13.0` → `>=4.14.0` (PR #635). Five further dependency PRs with major-version jumps (Django 5→6, ESLint 9→10 ×2, a React bump, gunicorn 21→26) were rebased but deliberately left open — each needs its own migration effort and is not part of this release

### Known Issues
- #708: Last-admin-guard-bypass report — verified not reproducible against current code; issue stays open for monitoring/re-verification, not closed as fixed
- #682: Pre-existing E2E infrastructure issue, unrelated to application code in this release
- #707: Theming inconsistency — needs a dedicated redesign, out of scope for this release
- #722 / #724: Non-blocking follow-ups from the bugfix batch (RBAC architecture findings; a related baseline malformed-UUID 500 leak) — tracked for a future release, not release blockers
- See [`docs/archive/audits/UMSETZUNGSPLAN_POST-1.7.0-BACKLOG.md`](docs/archive/audits/UMSETZUNGSPLAN_POST-1.7.0-BACKLOG.md) for the full prioritized backlog of remaining open bug/audit issues

## [1.7.0-beta.5] — 2026-08-23

### Added
- **Multi-User Workspace Management:** Tenant admins can now suspend, reactivate, and assign roles to workspace members via new `/users/` REST endpoints and MCP tool group; includes role transition guards, last-admin invariants at both workspace and tenant scope, and comprehensive audit logging (#686)
- **Workspace Members UI:** New admin settings panel for managing workspace member lifecycle (activate, suspend, reactivate, role assignment) with permission matrix tests validating REST/MCP consistency (#686)
- **TenantRole Model:** New persistent model representing tenant-level roles (e.g., tenant-admin); backfill migration for existing multi-user tenants (#686)
- **Multi-Artifact Discovery Interview Design Spec (docs only, not yet implemented):** Design for a new interview mode that helps users determine which artifact(s) they need from a described problem, and creates multiple artifacts of the same or mixed types in one confirmed, atomic batch with cross-links and provenance back to the interview (#699)

### Fixed
- **Review Findings Remediation (17-task plan):** Comprehensive accessibility, security, i18n, and consistency fixes including:
  - WCAG §4.1.2 (form label coverage): Added missing `htmlFor`/`id` linkage across 8+ input fields (#698)
  - Keyboard Navigation (WCAG §2.1.1): Trace-link entries now focusable `<button>` elements; WorkflowEditor canvas keyboard-accessible; tree-expand toggles have `aria-label` (#698)
  - Contrast Failures (WCAG §1.4.11): Fixed sitewide contrast in `.buildVersion`, `.presetBadge`, `.langNotice`, and Bauhaus/Sepia `text-muted` (#698)
  - Hardcoded English UI Text: Translated `EnforcementFlipDialog` and 10+ additional strings to German; app now respects `navigator.language` (#698)
  - Button Styling & Semantic HTML: Unified primary-button styling; migrated 5 create-forms to Dialog primitive; removed nested interactive elements (#698)
  - Trace-Link Dialog UX: Source picker now unified searchable list (not plain `<select>`); disabled state has tooltip (#698)
  - MCP Security: Restricted `params.api_key` acceptance to stdio transport only; added missing audit operation declarations (#698)
  - Exception Handling: Stopped leaking raw exception detail from MCP `/tools/list` (#698)

- **E2E Infrastructure & CI (PR #701):** Visual-regression baseline repair and test stabilization:
  - Linux baseline screenshots: Added missing baseline images for visual-regression tests in CI-matching environment (#701)
  - Dashboard/workspace-create snapshots: Stabilized and regenerated visual baselines to match CI rendering (#701)
  - Fixed 3 pre-existing, unrelated E2E test failures that had left `main`'s CI red since 2026-08-20: `artifact-diff.spec.ts` (ArtifactInspector auto-collapse below 1600px viewport hid asserted panels; a rare `RequirementForm` save-refetch race occasionally flaked one test, root cause tracked separately in #700) and `diagram-node-graph.spec.ts` (seeded demo workspace's German locale rendered the empty-state hint differently than the test expected) (#701)

- **Backend/Frontend Hygiene:** ORM import cleanup, dead code removal, timing-safe comparisons, MCP tools ratchet ceiling adjustments (#701 series)
- **Traceability View:** Fixed long traceability IDs truncation; removed dead category filter (#701 series)
- **Architecture & Glossary Empty States:** Aligned toolbar styling with sibling pages (#701 series)
- **Layout & Component Fixes:** Resolved clipping/overlap issues across 7 components; artifact inspector defaults to collapsed <1600px (#701 series)

### Changed
- **MCP Tool Restrictions:** `params.api_key` parameter now only accepted on stdio transport; other transports (HTTP, SSE) must use header-based auth (#698)
- **Preset Resolution:** Gated preset resolution to prevent spoofing; use uncached tier for Approver gate validation (#698)

### Security
- **MCP Tool Restriction:** API key parameter locked to stdio transport, closing potential surface for cross-transport token leakage (#698)
- **CORS Origin Mirroring:** Removed auto-mirroring behavior, now validates against configured allowed origins (#698)

## [1.7.0-beta.4] — 2026-08-22

### Fixed
- **E2E Test Helpers:** `createRequirementViaQuickForm` now fills a title field before clicking save (regression from prior title-required validation fix) (#687); waterkettle TestRun helpers updated to match GH-584's backend auto-completion behavior — tests no longer expect intermediate `in_progress` state or manual close-button interaction (#690)
- **E2E UI Assertions:** 10 assertions hardcoding English UI strings now accept German variants (app follows `navigator.language`); improved test robustness for bilingual deployments (#688)
- **E2E Spec Stability:** `needs-cross-boundary.spec.ts` added stable `data-testid` to form inputs to satisfy Playwright strict-mode checks (#689); `toothbrush-syseng.spec.ts` now skips gracefully with clear reason when required seed data is missing instead of failing hard (#691)
- **E2E Documentation & Defaults:** Fixed `BACKEND_URL` default from `8000` to `8001` across all E2E specs/helpers to match `docker-compose.yml` (#691); README.md updated with correct URLs
- **E2E Infrastructure:** Raised `/traceability` view loading-state timeout from 10s to 30s to reduce flakiness under full-suite sequential load (#692); removed unresolved git-merge-conflict markers from `.gitignore` (#693)

### Known Issues
- #504: Two pre-existing E2E shard failures (`artifact-diff.spec.ts` timeout on diff panel PUT response; `diagram-node-graph.spec.ts` unrelated infrastructure timeout) persist in CI but are unrelated to application or E2E framework changes in this release — not a regression from beta.3
- Baseline on 1.7.0-beta.3; no new application bugs introduced

## [1.7.0-beta.3] — 2026-08-20

### Added
- **Interview Workflow Integration:** Interview sessions are now workflow-tracked and reachable from the UI via a new `/interviews` route, sidebar entry, and CTA buttons on artifact list pages (#590 area work, PR #641)
- **Non-Atomic Requirement Hint:** Requirement titles containing "and"/"or" now surface a non-blocking `atomicity_warning` on the REST response, per IEEE 29148 §5.2.4 (#45)
- **API-Key Hygiene:** `MAX_ACTIVE_API_KEYS_PER_USER` is now environment-configurable instead of a fixed constant; new `cleanup_revoked_api_keys` management command purges old revoked keys (dry-run by default) (#606)
- **i18n Coverage Ratchet:** New source-scanning test catches translation keys referenced in code but missing from both locale files, frozen at the current baseline so the gap can only shrink (#619)
- **Audit Findings Pagination:** `GET /api/v1/workspaces/<id>/audit/` now accepts `?limit=&offset=` to page through findings past the existing 500-finding cap (backend/REST only — dashboard UI consumption is a follow-up) (#622)
- **Hermes IDE Plugin Port:** Ported to the current `@hermes/plugin-sdk` contract (ESM `dist/plugin.js`, `{id, name, register(ctx)}`) — code-complete and merged; a live load-test in a real Hermes desktop app is still outstanding (#599, PR #633)

### Fixed
- **Login over HTTP:** `AUTH_COOKIE_SECURE` now defaults to `False` for the local/dev docker-compose path, fixing every fresh quickstart login being silently rejected by the browser over plain HTTP (#589)
- **Trace-Link Query Performance:** Removed an N+1 query in `trace_link_manager`'s cycle/adjacency checks (#629)
- **MCP Audit Vocabulary:** Closed 17 call sites where an undeclared `operation` value caused `write_mcp_audit()` to silently write zero audit rows (#626)
- **Mermaid Editor:** Status bar now reflects the live client-side parse instead of a stale server-side preview (#259)
- **Workflow Seeding:** `seed_demo` and `bootstrap_admin` now provision default workflow definitions, matching `self_init`'s existing behavior (#41)
- **Workflow Editor Responsive Layout:** Header no longer overflows horizontally on narrow viewports (#596, partial — the `/audit` large-DOM concern in the same report is a deliberate cap-vs-pagination trade-off, not a regression)
- **`/prompts` Route:** Redirects into the Settings LLM tab instead of silently bouncing to the dashboard (#609)
- **i18n Locale Gaps:** Added missing `impact.*`/`nav.*` keys so English UI no longer falls back to German placeholder text (#54); 9 further confirmed leaks fixed under the new coverage ratchet (settings hints, needs/adrs/risks/issues delete-failure messages) (#619)
- **Artifact Inspector Layout:** Defaults to collapsed below 1600px viewport width (applies to all 10 artifact types sharing the component); Save-button/title-heading overlap fixed in the requirement editor header (#419)
- **Trace-Link Create Dialog:** Source picker unified with the target picker's searchable list instead of a plain unfiltered `<select>`; disabled submit button now has a tooltip explaining what's missing (#53)
- **Accessibility:** Need-form field labels linked via `htmlFor`/`id`; trace-link entries in the Traceability view are now keyboard-focusable `<button>`s that navigate to the linked artifact instead of inert text; tree-expand/collapse toggle buttons have `aria-label` (#425)
- **AI Review Timeout:** `audit.ai_review` already converted a hung/slow LLM provider into a clean error (#342) — added a regression test pinning that behavior (#312)

### Security
- **react-router-dom 6.30.4 → 7.18.2:** Resolves 2 moderate CVEs (GHSA-wrjc-x8rr-h8h6, GHSA-337j-9hxr-rhxg) (#261)

### Known Issues
- #414: Traceability/Impact views still expose both Artifact-id and entity-id inconsistently in most places; the trace-link navigation fix in this release (#425) resolves one instance of the pattern, not the underlying architectural issue
- #504: Two pre-existing E2E shard failures (`review-workflow.spec.ts`, `stakeholder-needs.spec.ts`) could not be re-verified live in the environment this release was prepared in (seeded admin credentials rejected at the API level, unrelated to application code); static review confirms the referenced #412 fix is present in source
- Baseline on 1.7.0-beta.2; no new regressions identified against it

## [1.7.0-beta.2] — 2026-08-17

### Fixed
- Interview widget TypeError: guard against missing grounding_snapshot.candidates when artifact type is clicked in interview assistant (#602)
- Diff UI dropdowns and app-wide scroll containment: fixed empty version dropdowns (Versions-Filter schloss einzige Version aus) and systemwide scroll overflow in NavigationShell (#603)

### Known Issues
- None new in this beta
- Baseline on 1.6.0 stable; all beta.1 issues resolved

## [1.7.0-beta.1] — 2026-08-16

### Added
- **Centralized Prompt Variable Catalog:** Unified configuration system for AI prompt variables across REST API and MCP, enabling dynamic prompt slot configuration without code changes (#600)
- **Prompt Variable REST/MCP CRUD:** New `/api/v1/prompt-variables/` endpoints and `prompt_variable` MCP tool group for catalog management (#600)
- **Workspace Settings UI:** New prompt variable management section in workspace configuration panel (#600)
- **Architecture Decompose Safeguards:** Migrated decompose breadth/depth constraints into configurable catalog variables with absolute blast-radius ceiling enforcement; AI decomposition now respects upper bounds from catalog (#600)
- **Prompt Variable Auto-Injection:** Config variables automatically injected into prompt slots at request time; per-slot variable display and placeholder validation in UI (#600)
- **Prompt Resolver Consolidation:** Unified prompt reading across AI derivation service, interviews, and MCP context generation via PromptVariableService (#600)

### Fixed
- Scope-lookup precedence corrections in PromptVariableService.set_variable (#600)
- Stale {n} placeholder migration in existing need_to_sysreq rows (#600)
- Config variable resolution performance: resolve max_requirements_per_need once per request (#600)

### Known Issues
- None new in this beta
- Baseline on 1.6.0 stable; all beta.3 issues resolved

## [1.6.0] — 2026-08-16

Promotion from beta.3 after comprehensive testing and stabilization. Beta.3 known issues resolved; 123 commits adding interview management, goals redesign, architecture improvements, and numerous bugfixes.

### Added
- **Interview Management Engine:** Complete lifecycle for structured requirement interviews with state machine, protocol configuration, AI-assisted grounding ranking, and formalize operation (#543, #540, #541, #542, #544)
- **Interview Management Hermes Plugin:** Web-based interview conductor for Claude Code plugin ecosystem with workspace selection, form rendering, and typed field submission (#546, #547, #548)
- **Interview Management Web Widget:** Native React UI component for hosting interview workflows within ReqogniLoom (#549)
- **Interview MCP Tool Group:** REST API and MCP facades for interview.start, interview.answer, interview.formalize, interview.list, interview.get, interview.set_target with full RBAC (#543)
- **Goals UI Redesign:** Complete overhaul with action toolbar, multi-select, search/filter, modal create, archive functionality, and ArtifactInspector version-history wiring (#564, #565, #566)
- **Architecture Drag-and-Drop Reparenting:** WorkspaceTree now supports tree node drag-drop for efficient architecture element reorganization (#550)
- **UI List Virtualization:** Adr, Risk, Issue, and TestCase list views now virtualized via WorkspaceTree for improved performance on large artifact sets (#553)
- **MCP RBAC Test Coverage:** Regression tests ensuring RBAC enforcement on MCP tool calls (#538)

### Fixed
- **LLM Provider:** Honor configured model_name in Ollama, OpenCode, Mock, and Azure adapters; prevent silent fallback to provider default (#559)
- **Cache Race Condition:** AiDerivationService cache key now threaded through service layer instead of instance state, fixing concurrent LLM request collisions (#561)
- **Baseline/Diff Service:** Register Goal and MainGoal artifact types in diff service to enable field-level diffs (#563)
- **Test Runner:** Decouple test runner from base compose service images to enable independent source mounts (#562)
- **Baseline Override:** Add justification field for SE-Auditor override on blocked baseline finalization (#554)
- **TypeScript Errors:** Resolve remaining tsc errors in CanvasEditor and related components (#557); add QueryClientProvider wrapper for CanvasEditor tests (#555)
- **MCP Admin Audit Gap:** Register missing audit operation names for MCP admin tools (#556)
- **UI Scrollbar Affordance:** Add visible scrollbar to sidebar navigation (#551)
- **LLM Derivation:** Stop silently discarding unusable LLM derivation output; prevent empty draft inflation (#552)
- **Action Label Consistency:** Standardize create-action button labels across artifact lists (#558)
- **Baseline Styles:** Extract BaselinesView override panel styles to CSS module for improved maintainability (#560)
- **Hermes Plugin Build:** Add postbuild guard against inlined React in Hermes plugin bundle (#547)
- **Tenant Context Teardown:** Guard tenant context cleanup in LLM worker to prevent stale reference crashes (#528)
- **Glossary & MCP:** Glossary soft-delete visibility and MCP get_context UUID crash fixes (#474)
- **Draft Reload & i18n:** Goal/MainGoal panel draft reloading after backend refresh and i18n label consistency (#565, #566)

### Known Issues
- #393: MOE/MOP/TPM (Measures of Effectiveness, Performance, Production) metrics not yet integrated into reporting dashboard — feature planned for next release
- Multiple SE Methodology findings from architecture review (open for prioritization in upcoming planning)
- No regressions from beta.3; both beta.2 known issues (#455, #456) remain resolved

## [1.6.0-beta.3] — 2026-08-13

### Security
- Fixed cross-tenant baseline data leak (ADR-03 Row-Level-Security isolation) (#464)
- Fixed cross-tenant ICD read/mutate leak in architecture element access control (#466)
- Enforce admin role validation on AttributeVisibilityConfigService CRUD operations (#470)
- Fixed authentication error handling: missing credentials now return 401 instead of 403 (#476)

### Breaking Changes
- TestCase status field now lowercase to match other entity naming conventions (#481)
- Deleted requirements are now readable via standard entity endpoints, reversing previous silent-remove behavior (#482)

### Added
- Requirement Bundle Export UI panel for streaming/downloading compressed artifact bundles (#463)
- Hermes IDE Plugin Connector MVP: lean connector with workspace selection, requirements list/detail, and auth flow (#507)
- Volatility metric now resolves requirement titles for improved reporting (#480)

### Fixed
- **SE Methodology & Data Integrity:** Multiple audit-driven fixes from security bughunt campaign
  - Prevent silent SE field loss on PATCH/MCP requirement operations (#486)
  - SE-metrics dashboard no longer reports false-safe zeros for uninitialized metrics (#487)
  - Make Risk/Issue trace-linkable and add acceptance_criteria field support (#488)
  - Correct trace-hierarchy classification for derives-from links (#489)
  - SE-auditor gate now fail-closed; reject baselines with unverified BLOCKER findings (#490)
  - Enforce human review gate for extended-tier workspace baselines (#491)
  - Correct trace-link type documentation to match 15-type enum (#493)
  - Display requirement level (V-model L0–L4) in UI artifact headers (#494)
  - Keep TraceLinks alive across TestCase/Issue/Risk soft-delete + reactivate; exclude outdated TestCases from coverage calculation (#484, PR #509)
- **Baseline:** Fix `TypeError` in `baseline/tests/test_diff_value_based_398.py` after `DiffEngine.diff()` gained a required `tenant_id` parameter (#464 follow-up); adds explicit cross-tenant isolation regression test (#483, PR #508)
- **MCP & API Transport:** Enable SSE transport via ASGI; REST API bundle/schema consistency aligned (#485, #477, #462)
- **Plugin Marketplace:** Write Claude Code plugin marketplace.json to correct path (#492)
- **Permission & Auth:** Workspace-scope admin checks for permissions.revoke and events.dlq_* operations (#467); enforce REQ-106 token budget and audit trail for 3 LLM copilot flows (#471)
- **UI State Management:** RequirementForm now resyncs state on requirement selection change (#472, #473); CustomFieldsEditor no longer updates parent state during render (#475); dashboard controls no longer stuck disabled on unbounded requests (#479)
- **Other Fixes:** Glossary soft-delete visibility and MCP get_context UUID crash (#474); ArchitectureElement update conflict handling (#469); TransitionValidator cache invalidation on workflow edits (#465); bundle compression no longer misreports mock output (#478); ICD/PDF-export E2E regressions fixed (#503); stale plugin distributions regenerated (#502); Hermes plugin auth error handling (#507)

### Known Issues
- None new in this release
- Resolved from beta.2: #455 (SSE transport 500, fixed via #485), #456 (plugin marketplace.json path, fixed via #492)

## [1.6.0-beta.2] — 2026-08-09

### Added
- Regenerated MCP plugin distributions (Claude Code, OpenCode, Antigravity) with the Requirement Bundle Export/Compression tools (#457)
- Renamed `requirements-architect` role to `requirements-architecture-manager` with new bundle-export tool access (#457)
- Renamed internal `reqflow` operator agent to `reqogniloom-operator` (#457)

### Known Issues
- #455: SSE transport (/mcp/sse/) returns HTTP 500 under local dev server — HTTP transport works as a workaround
- #456: Claude Code plugin build writes marketplace.json to the wrong path

## [1.6.0-beta.1] — 2026-08-09

### Security
- Fixed 3 security findings in BundleCompressionService: token budget bypass vulnerability, cross-tenant data leak in caching layer, cache poisoning on LLM provider switching (#436)

### Added
- BundleCompressionService: compressed and asynchronous artifact export via REST API and MCP (#436)
- Async requirement bundle export pipeline with token-aware compression (#436)

## [1.5.0] — 2026-08-05

> Note: a `v1.4.0` git tag exists in this repo's history (on commit `faafc354`,
> 2026-08-03) but the `VERSION` file was never bumped to match at that point -
> this release corrects the drift and is versioned relative to the actual
> last file-tracked version (1.3.0), not the stray tag.

### Breaking Changes
- **SE Governance:** Baseline creation now enforces SE-Auditor review gate for BLOCKER findings; baseline snapshots with unverified critical issues cannot be finalized (#367)
- **Workflow:** Change control board (CCB) approval flow now requires distinct approvers (same-person approval rejected); verification evidence now mandatory for transitioned-to-verified state (#367)

### Security
- Fixed stored XSS vulnerability in diagram SVG preview via attribute sanitization injection (#351)
- Backend/API/MCP: patched custom field and baseline scoping security gaps (#354)

### Added
- MCP connection info panel in workspace settings showing real-time connection status and endpoint details (#358)
- SE-conformance enforcement: mandatory field validation gates on baseline creation and requirement state transitions (#367)
- SE-Auditor blocking gate: prevents baseline finalization when BLOCKER audit findings are unresolved (#367)
- Verification evidence requirement: enforces artifact evidence submission for verified workflow state (#367)
- UI-Konzept full rollout (Phases 0–8): complete design-system implementation across all artifact types
  - Phase 0–1: shared primitives (Dialog, ListToolbar, cards, buttons)
  - Phase 2: ADR/Risk/Issue/TestCase form layouts
  - Phase 3: Requirements + Trace-Spine visual refinement
  - Phase 4a: tree keyboard navigation
  - Phase 4b: RequirementTreeNode + virtualization
  - Phase 5: remaining routes (remaining artifact pages)
  - Phase 6: Diagrams layout per E2 decision
  - Phase 7: enforcement gates UI (7.1, 7.2, 7.3, 7.5)
  - Phase 8: theming primitives and IBM Plex typography
- IBM Plex font family integration for improved visual hierarchy and multilingual support

### Fixed
- 2 CRITICAL AI/LLM bugs: fixed write-mode persistence data loss and workspace-wide LLM tool timeouts causing 500 errors (#361)
- 3 HIGH bugs: requirement save data corruption, LLM provider dropdown safety, MCP schema/search accuracy (#367)
- Goal state transitions now driven dynamically; completed goal MCP lifecycle integration (#357)
- Header font-family and summary display inconsistencies identified by live audit (#356)
- UI component count unification and non-artifact page header inconsistencies (#348)
- 25 remaining audit-2026-07 UI/backend issues resolved (#347)
- GoalsTree false-positive entry in tree-implementation ratchet (#334)
- Deployment example documentation drift corrected (#335)

### Changed
- SE governance model: baseline scope now enforces artifact-level conformance on finalization
- Workflow engine: added ChangeRequestAffectedItem model for enhanced change-control traceability (#367, migration 0014)
- Goal transitions: refactored to use dynamic state-machine evaluation for improved reliability

### Infrastructure
- Added database migration 0014 for ChangeRequestAffectedItem model supporting change-control linkage

## [1.3.0] — 2026-08-02

### Security
- Fixed rate-limiting and login-throttle DoS vulnerability; added XSS sanitizer (#269)
- Patched pytest CVE-2025-71176 (predictable temporary directories)
- Patched pypdf CVEs (36 vulnerability fixes)
- Patched brace-expansion dependency CVE

### Added
- MCP tools: `goal.query` and `goal.delete` for goal management (#216)
- Shared Dialog primitive component and architecture legend for consistent dialogs across UI
- Goals page rebuilt as SplitView with tree/detail layout for improved navigation

### Fixed
- MCP dispatch RLS test coverage: added missing `@pytest.mark.django_db` marks for integration tests (#222, #310)
- MCP tool registry database marking and migration to application services (#124, #288)
- MCP validation: return proper validation errors for missing required fields in adr/risk creation
- Critical MCP bugs: resolved traceability.create_link edge cases and race conditions
- Goal/MainGoal detail tool inconsistencies and state management (#270, #285)
- ICD (Integrated Architecture Diagram) delete operation, mermaid UUID crash, and auto-save stale closure (#286)
- Workspace deletion 500 error on confirm and silent no-op on success (#265)
- RBAC role-rejection error code comparison (#214)
- Preset policy service incorrectly using tenant_id instead of workspace_id (#215)
- Critical data-loss bug: PATCH requests losing fields due to status echo and silent field ignoring (#263)
- LLM provider configuration: prevent DB-seeded mock from overriding .env-supplied config (#276)
- Requirements endpoint search query parameter wiring (#267)
- Stale Playwright E2E selectors and fixtures causing false E2E failures (#284)
- Row-Level-Security (RLS) policies for new goal/adr/change-request synthetic views (#217, #282)

### Changed
- Backend test suite restructured: split into parallel test matrix (4 independent sets) for faster CI feedback
- Create-need button moved into ListToolbar for cleaner Goals page layout
- Version stamping: resolved drift between Docker image labels and runtime app version (#266)

### Infrastructure
- PostgreSQL pgvector extension now provisioned via init hook with proper permissions (#306)
- Nginx proxy configuration: added missing SSE buffering and upload size headers for large artifact uploads (#90, #300)
- CI self-detection false positive fixed; parallel test execution now reliable

## [1.0.1] — 2026-07-26

### Added
- GHCR image publishing CI pipeline for containerized releases
- docker-compose.ghcr.yml: Full 8-service example using GHCR registry
- docker-compose.minimal.yml: New 6-service reduced deployment example
- Unraid deployment documentation migrated from Codeberg to GHCR registry

## [1.0.0] — 2026-07-23

### Changed
- Complete product rebranding: ReqFlow → ReqogniLoom (Prefix: ReqLo)
- Django project package renamed from `reqflow` to `reqogniloom` (BREAKING)
- API key prefix changed from `rf_` to `reqlo_` (BREAKING)
- JWT issuer and audience identifiers updated to ReqogniLoom (BREAKING)
- Auth cookie name updated (BREAKING)

### Added
- Configurable app display name in frontend (allows easy whiteboarding for custom deployments)

### Fixed
- Multiple critical deployment and container runtime issues resolved
- Nginx PID redirect to /tmp for non-root container compatibility
- MCP generic CRUD response serialization for datetime/date/Decimal values
- WorkflowEngineDefinition auto-provisioning on workspace create
- TraceLink query routing fixed (missing list_incoming/list_outgoing)

### Notes
- **BREAKING CHANGE ADVISORY**: Existing ReqFlow instances must migrate:
  - Session tokens will be invalidated (users must re-login)
  - API keys must be regenerated with new `reqlo_` prefix
  - JWT tokens using old issuer/audience will be rejected
  - Custom cookies referencing old names must be updated

## [0.2.0] — 2026-07-19

### Added
- Admin system health dialog showing real-time status of all backend components
  (database, cache, Celery workers) and recent audit log entries
- `GET /api/v1/version/` endpoint exposing the deployed git commit SHA
- Backend version (git commit SHA) displayed inside the System Health Dialog
- Application version injected at build/release time and surfaced end-to-end
  across frontend and backend (including the login page)

### Fixed
- Auth cookie `Secure` flag decoupled from `DEBUG` setting — cookies are now
  always secure in production regardless of `DEBUG` state
- Default `WorkflowEngineDefinition` is provisioned automatically on workspace
  create/clone, preventing missing-workflow errors on fresh workspaces
- LoginPage version fallback text now uses an i18n key instead of a hardcoded string

### Changed
- Release lifecycle hooks configured to automate version injection during builds

### Docs
- Documented E2E testing gap for stale host/session drift (no code change)

## [0.1.0] — initial baseline

Initial public state of the repository.
