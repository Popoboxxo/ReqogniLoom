# Spezifikations-Index

Dieser Index listet jedes Design-/Spezifikationsdokument in diesem Verzeichnisbaum samt Implementierungsstatus,
belegt gegen den Quellcode (nicht gegen die Eigenangaben der Spezifikation). Spiegelt die Struktur von
`docs/superpowers/plans/index.md` — eine Spezifikation und ihre zugehörigen Umsetzungspläne werden
unabhängig verfolgt, da eine Spezifikation ersetzt/entschieden werden kann, ohne dass sich ihr späteres Plan-Dokument ändert, und
umgekehrt ebenso.

- **`Archive/`** — Spezifikationen, deren voller Umfang umgesetzt und verifiziert ist. Zur historischen Referenz
- **Dieses Verzeichnis (oberste Ebene)** — Spezifikationen mit echter offener Arbeit oder explizit zurückgestellt/teilweise ersetzt. Status erneut geprüft gegen `origin/main` am 2026-11-04.

## Oberste Ebene — offene Arbeiten

## [2026-11-28-change-artefakt-wirkketten-design.md](2026-11-28-change-artefakt-wirkketten-design.md)
**Implemented (PR #2120, open) — retention/GC (plan S7.9) included.** Turns the change request into a structured impact node: separates the committed change set from the discovered impact set, adds persisted `ChangeImpactRun`/`ChangeImpactFinding`/`ChangeImpactChain` records with effect chains over the existing trace/allocation/decomposition graph, a global + per-workspace impact policy, a `structured_change_impact` preset feature that gates `draft → submitted` at extended rigor, a single `change_request.impact_context` read (P1-3), and structured `criteria-list` acceptance criteria plus a verification method in the need→sysreq derivations (P1-2). Best-practice basis: ISO 15288/29148, ASPICE SUP.10, INCOSE, Bohner/Arnold, Clarkson/Eckert, Jarratt. All decisions D1–D18/O1/O3 are taken; D4 allows both a finding-level default and a per-chain override, D8b keeps the verification method per requirement. Two review rounds are complete and the closure fixes are folded in (explicit gate marker, two-level content fingerprint, persistence/0158 migration, workspace/item fences, REST-only human-only dispositions, error-code transport, UI role/state/transition contracts); the implementation is on the branch and includes S7.9 retention/GC. Review record: [`../../reviews/2026-11-28-change-artefakt-wirkketten-review.md`](../../reviews/2026-11-28-change-artefakt-wirkketten-review.md). Plan: [`../plans/2026-11-28-change-artefakt-wirkketten.md`](../plans/2026-11-28-change-artefakt-wirkketten.md).

## [2026-11-21-listen-modus-alle-clients-design.md](2026-11-21-listen-modus-alle-clients-design.md)
**Server core implemented, per-client adapters open (re-checked 2026-12-02).** `suggestion.capture` and `CAPTURE_CLIENTS` exist in `application/capture_service.py`, and `dist/opencode/listen_relay.mjs` exists; the per-client adapters/conformance suite (Claude Code, Codex, Kimi, Antigravity, Hermes migration) and the open decisions D1–D11 remain. Listen mode: automatic capture of requirements, architecture and decisions from a conversation, queued as suggestions for human review, working functionally the same in every client (Claude Code, Codex, OpenCode V1/V2, Kimi Code, Antigravity, Hermes). Evidence-based status of the server (no single capture call, no suggestion kind for free-text artifacts), of the Hermes listen mode (never run live, defects H1–H8) and of the hook surface of each client (documentation only, no hook executed). Target architecture: one server call `suggestion.capture` plus thin per-client adapters, equivalence tiers A/B/C, conformance scenarios S1–S12, decisions D1–D11. Plan: [`../plans/2026-11-21-listen-modus-alle-clients-draft.md`](../plans/2026-11-21-listen-modus-alle-clients-draft.md).

## [2026-11-16-vergleichswerkzeug-gap-analyse-design.md](2026-11-16-vergleichswerkzeug-gap-analyse-design.md)
**Draft — analysis and improvement proposals, nothing implemented.** Functional comparison against an external requirements tool (abbreviated VWZ): capability matrix, exact semantics from its source, proposals V1–V14, concept need K1 (execution status of the `verifies` link as a configurable sub-workflow), decisions E1–E11. Open decisions are tracked in the plan [`../plans/2026-11-16-vergleichswerkzeug-nachweis-und-vertraege-draft.md`](../plans/2026-11-16-vergleichswerkzeug-nachweis-und-vertraege-draft.md). Updates the deferred concept [`../plans/2026-08-08-vwz-interop-and-inspiration-concept.md`](../plans/2026-08-08-vwz-interop-and-inspiration-concept.md).

## [2026-11-16-mobile-pwa-design.md](2026-11-16-mobile-pwa-design.md)
**Accepted 2026-11-16; largely implemented (M0–M9), with documented residual limits.** Turns the 2026-11-16 request ("make the site usable on a phone and installable as a pseudo-app on Android") into a binding mobile/PWA contract. All questions were asked and answered one by one on 2026-11-16: full PWA (installable **and** service worker), offline **app shell only** (no artifact data cached), Workbox via `vite-plugin-pwa` with a prompt-to-update banner, legacy-SplitView repair instead of migrating the 17 callers (migration stays open as O1), "RL" monogram icon from the wordmark, **no** Play-Store package, and iOS verified in emulation only (documented as such). Findings (all code-level, `origin/main` `fe34e583`): the mobile branch of the legacy `SplitView` is broken because one state (`isResponsiveCollapsed`) means both "is mobile" and "which pane", so tapping "Detail" on a phone renders the two-column desktop layout; its mobile tab labels are hardcoded English; shell/editors size against `100vh`; the connection view's two trees are a fixed two-column grid with no narrow state; tables/matrices have 520 px minimum widths; three hover-only action layers; and there is no manifest, icon set, theme-color or service worker at all (B1–B5). Binding decisions E4/E5/E8/E9/E10 were adopted as recommendations without a separate question. Installability baseline is per web.dev/MDN (manifest with 192/512 icons, HTTPS, `standalone`; no service-worker requirement — the SW is an explicit extra for the shell). Plan: [`../plans/2026-11-16-mobile-pwa.md`](../plans/2026-11-16-mobile-pwa.md) (M0–M9, ≈10.75 days); requirements REQ-209…REQ-215 (REQ-211/212/215 `Teilweise`).

  **Evidence:** the M6–M9 follow-up is **merged** in `main` — `4aa5f956` (feat(mobile): finish responsive shell and installable PWA), `fbb95e86` (fix(mobile): make mobile entry list-first and repair CI gates), `fe9ae303` (test(mobile): skip empty seeded list routes in E2E smoke); docs merge `c27d172a`. Earlier evidence `a9dd6a49`, `dc03bb19`, `1dba30c4` marks the starting point. Structural gates and static/mocked tests are green; **rendered evidence outstanding** (Stand bei Schnitt, not re-verified). Residual limits: no touch pan/zoom, no filter sheet below 640 px, no generic sticky bulk bar, inspector sheet only below 640 px, iOS emulation only, no rendered E2E/Lighthouse, manual Android install proof pending.

## [2026-11-04-ordnung-allokation-design.md](2026-11-04-ordnung-allokation-design.md)
**Accepted — P0–P6 implemented on `main`, P7 is a separate later sub-spec.** Sort order (`Artifact.sort_key` with backfill and the lexicographic key), the single `ArtifactService.move` (REST `POST /api/v1/artifacts/{id}/move/`, MCP `artifact.move`) plus `GET /api/v1/workspaces/{id}/tree/` (`rest_api/views.py:8249`), N:1 allocation enforced by a partial unique index over one allocation service, `Requirement.level`/`level_source` derived from the allocation, the `allocation-view` read object (B9) feeding the connection view with tree, matrix and card-graph renderers (P3/P5), `freeze_on_enter` for requirements and elements (P4) and groups as artifacts (P6) all exist. P7 ("Reife und Beständigkeit": per-workspace rigor control, change-request path, per-element release, baseline freezing) is explicitly its own later sub-spec and is not built. Residual drift recorded by the 2026-11-15 triage (E4): §5 promises MCP `allocation.view`, but the tool registry has `allocation.query` and `artifact.get_tree` and no `allocation.view`. **Update 2026-11-15:** §4.4 carries a pointer to the decision that the connection view's default becomes `Bäume` (see the navigation-trees entry below); §6.2 follows with that default flip, not before — the P-list itself is unchanged.

## [2026-11-01-opencode-v2-support-design.md](2026-11-01-opencode-v2-support-design.md)
**Open — design draft, superseded in parts by the 2026-11-03 spike.** Design for supporting OpenCode V1 and V2 in parallel. Its "Stand 2026-11-03" section replaces §3 and §4: one shared Streamable HTTP config (V1 form, URL `…/mcp/`) carries both versions, so the second registry entry, V2 snippet, merge tool and version autodetect fall away. Unproven points are tracked in #1702–#1706. The valid implementation plan is [`../plans/2026-11-01-opencode-v2-support.md`](../plans/2026-11-01-opencode-v2-support.md) (tasks not started).

## [2026-10-21-backlog-umsetzungsplaene-design.md](2026-10-21-backlog-umsetzungsplaene-design.md)
**Open — umbrella strategy, status "proposed", mixed progress.** Strategy for the 67-issue backlog. Several work packages have landed (promptfoo, 2FA, quality assessment, documents and work items, client docs, key-principal fixes), but A4 Honcho expansion, the BluePencil image (#1418), ErrorBoundary (#598), inspector trace-links (#801), F4/F5 baselines and projection (#1374) and the manual publication steps remain. Not every work package was checked individually, so it is not archived. Track progress through `docs/plans/2026-10-21-backlog-umsetzung-index.md`, not this spec.

## [2026-09-03-menschen-im-system-design.md](2026-09-03-menschen-im-system-design.md)
**Partly implemented, partly superseded — kept at top level because a residual is pending.** Comments and notifications (models, REST, `comment.*` MCP tools, inspector panel, notification feed, user preferences) are done (PR #956; archived plan: [`../plans/Archive/2026-09-03-menschen-im-system-collaboration.md`](../plans/Archive/2026-09-03-menschen-im-system-collaboration.md)); the owner/assignee half was overtaken by the central `Artifact.owner`/`reporter` Actor attribution of Attribut v3 / AWMS. What remains is the AWMS contract step that drops `Risk.owner_name`/`owner_user` and `Issue.assignee_id`, plus the unverified `assign` audit entry on owner changes.

## [2026-09-03-github-jira-integration-design.md](2026-09-03-github-jira-integration-design.md)
**Open — not implemented.** There is no `ExternalRef` entity, no webhook receiver, no `integration.*` tool group and no `external_trigger` on workflow transitions; the only trace is a code comment in `link_types/builtin.py`. The three stages (link-only, inbound sync, outbound and agent) are all still open; a plan exists (`plans/2026-09-03-github-jira-integration.md`) but is unstarted.

## [2026-09-03-mcp-modernisierung-design.md](2026-09-03-mcp-modernisierung-design.md)
**Implemented except one metadata nit and two unrecorded verifications (re-checked 2026-12-03).** The plan `../plans/2026-09-03-mcp-modernisierung.md` reports phases A/B/D/E landed: protocol `2025-06-18` (with negotiation), `Mcp-Session-Id` mint/echo/`DELETE`, SSE-on-POST, `MCP-Protocol-Version` validation, `resources/*`/`prompts/*`, and `ApiKey.scope` + `tool_groups` curation with `tool.list_groups`. The **CORS residual is fixed**: `CORS_EXPOSE_HEADERS = ["ETag", "Mcp-Session-Id"]` and `_apply_cors_headers` emits `Access-Control-Expose-Headers`, so a browser can read the session header (the allow list already carried it). Still open: `hidden_by_scope` counts curation-hidden tools as well, and neither the full touched-suite run nor the real-client (Claude Code / OpenCode) smoke test is recorded anywhere in the repo. The earlier sentence in this entry claiming the server "still negotiates 2024-11-05 / has no resources or Mcp-Session-Id" was a stale duplicate of the plan text and is withdrawn.

## [2026-09-03-dokumentensicht-design.md](2026-09-03-dokumentensicht-design.md)
**Superseded by [2026-11-04-dokumentensicht-neu-design.md](2026-11-04-dokumentensicht-neu-design.md).** Naming note (2026-11-02, ENT-F2 = b): the view is called **`DocumentView`**; the artifact named `Document` is specified in [2026-11-02-f2-document-design.md](Archive/2026-11-02-f2-document-design.md). This file stays as the design record of the old read-only view; nothing of it is built.

## [2026-11-04-dokumentensicht-neu-design.md](2026-11-04-dokumentensicht-neu-design.md)
**Implemented except the ADR status (re-checked 2026-12-02); spec stays `draft` because ADR-026 is still `proposed`.** R1–R4 and R7.1 were already present; R5/R6 now exist too (`DocumentReadingView.tsx` `draft.saveField`, `onSaveAll`) and R7.2's print stylesheet and E2E (`document-reading-view.spec.ts`, `@media print`) exist. Only the ADR-026 status/decision remains outside this spec. Re-checked 2026-11-15 against the working tree: there is **no** `DocumentView` model and no migration — the editable reading view sits on the existing `Document` (`application/document_reading_service.py`, `GET /api/v1/documents/{id}/view/` with `ETag`), per-field write verdicts come from `application/document_edit_policy.py` (`fields[].editable/locked`, `capabilities.read_only_reason`), the batch path is `PATCH /api/v1/artifacts/bulk-update/` through `application/bulk_update_service.py` plus MCP `artifact.bulk_update` (tool count 297), and the Markdown export is `?format=markdown` on the same route. The UI renders the chapters with a table of contents (`DocumentReadingView.tsx`, `DocumentReadingChapters.tsx`) and saves per field and as a collected batch (`draft.saveField`, `onSaveAll`); the print stylesheet and `document-reading-view.spec.ts` exist. Only the ADR-026 status (still `proposed`) and the spec status line remain. Operator reference: [`../../features/document-reading-view.md`](../../features/document-reading-view.md). Editable `DocumentView` (chapters from subtree, filter or list; read, edit-immediately and collect modes; Markdown export; MCP `document_view.*`). The spec originally waited for #1670 P1 (`sort_key`), #1670 P4 (freeze) and slice 1 of the Tabellenansicht plan (filter DSL, `bulk-update`); the 2026-11-15 triage chose direction **E1(b)** instead, so the plan [`../plans/2026-11-15-document-view-on-document.md`](../plans/2026-11-15-document-view-on-document.md) builds the editable reading view **on the existing `Document` artifact** (one `DocumentReadingService` read object, an existing write path per field plus `artifacts/bulk-update` for the collect mode) rather than on a new `DocumentView` model — it supersedes §4.1 of this spec in part. The spec stays `draft` only until ADR-026 is accepted.

## [2026-09-03-rollenbasierte-sichten-design.md](2026-09-03-rollenbasierte-sichten-design.md)
**Open — not implemented apart from the `audience: basic | expert` attribute flag and its editor toggle.** Navigation role gating is still the hardcoded `NAV_ITEMS.requires` array, there are no `NavigationVisibility` tables or editor, and the form does not collapse expert sections or offer an expert mode. The reference to issue #848 is stale (closed, different title).

## Archive/ — vollständig umgesetzt

## [Archive/2026-11-08-navigationsbaum-und-verbindungsansicht-design.md](Archive/2026-11-08-navigationsbaum-und-verbindungsansicht-design.md)
Implemented (archived 2026-12-03, together with the plan). `trees` is the default connection view; the `tree`→`architecture` alias never writes the default as a parameter; the Requirements route's group admin panel is a dialog with a per-row "add to group" action and drag-to-group; element rows carry `sort_key`; the connection view renders both trees in one scroll container with allocation edges. D4/O5 = option (a) is realised including its third condition, the one-time `trees-default-notice` persisted as `ui.connection_view.trees_notice_seen` (added 2026-12-03, `161` frontend tests + `31` preference-registry tests green). Residual limits, unchanged and documented: no tree virtualisation (server cap 500 per row kind), edges only for mounted rows. Plan: [`../plans/Archive/2026-11-15-navigation-trees.md`](../plans/Archive/2026-11-15-navigation-trees.md).


## [Archive/2026-09-03-tabellenansicht-design.md](Archive/2026-09-03-tabellenansicht-design.md)
Implemented (re-checked 2026-12-02) by the successor plan `../plans/Archive/2026-11-04-tabellenansicht-neu.md`: filter DSL, bulk update/transition, saved views and the table UI all exist on main. The earlier "not implemented" status was stale.

## [Archive/2026-11-10-allokation-objekt-release-design.md](Archive/2026-11-10-allokation-objekt-release-design.md)
Implemented (`status: accepted`; Phase E / ADR-028; the residual items were closed as #1804/#1805). Archived 2026-12-02.

## [Archive/2026-11-14-ai-artifact-summaries-design.md](Archive/2026-11-14-ai-artifact-summaries-design.md)
Implemented (re-checked 2026-12-02): `artifact.summary` (#1792) and the type-roster summaries (#1793) are present in the service, the MCP surface and the UI. Plan: [`../plans/Archive/2026-11-15-ai-summaries-implementation.md`](../plans/Archive/2026-11-15-ai-summaries-implementation.md).

## [Archive/2026-07-12-frontend-feedback-strategie-design.md](Archive/2026-07-12-frontend-feedback-strategie-design.md)
All planned features are implemented.
- **Impact-Graph-Visualisierung (C1):** `frontend/src/components/ImpactView.tsx` and `impact-preset.ts`.
- **Traces for Risks and Issues (C2, C3):** `RiskEditors.tsx`/`IssueEditors.tsx` integrate `TraceLinkPanel`/`TraceSpine`.
- **TestRun Assignments (C4, C5):** `TestRunsList.tsx`'s `selectedTestCaseIds`, `TestRunDetailEditor.tsx` loads assigned `TestCase` results.
- **Custom Fields (C6):** `CustomFieldDefinition` across backend models, serializers, views, and frontend forms.
- **Glossary Synonyms (C10):** `synonyms = models.JSONField()` on the glossary models.
- **Editable User Profile (C11):** `first_name`/`last_name` update logic in `frontend/src/components/UserProfileSettings/ProfileSection.tsx`.
- **Tags for Issues (B4):** `tags = serializers.JSONField()` backend + `tags?: string[]` frontend.

## [Archive/2026-07-23-reqogniloom-status-unification-design.md](Archive/2026-07-23-reqogniloom-status-unification-design.md)
All planned features are implemented.
- **Status Model Unification:** `is_outdated_equivalent` populated in `backend/workflow/definition_store.py` and migrations.
- **WorkspaceGoal:** `Goal`/`MainGoal` models in `backend/application/models.py`.
- **Context Generators:** `context.test_coverage`, `context.change_impact`, `workspace.llm_system_prompt` in `backend/mcp_server/tools/cross_cutting.py`.
- **Review Endpoints:** `backend/mcp_server/tools/review.py`.

## [Archive/2026-07-30-ziele-und-hauptziel-design.md](Archive/2026-07-30-ziele-und-hauptziel-design.md)
All planned features are implemented.
- **Goal and MainGoal Models:** implemented with trace properties in `backend/application/models.py`.
- **Prompt Template Integration:** `goal_aggregate` present in `prompt_slots.py`, `models.py`, `settings_views.py`, AI derivation services.
- **MCP and REST Integration:** `goal.read` in `backend/mcp_server/tools/goals.py`; REST endpoints in `main_goal_service.py`.

## [Archive/2026-08-08-requirement-bundle-export-design.md](Archive/2026-08-08-requirement-bundle-export-design.md)
All planned features are implemented.
- **Separated Services:** `RequirementBundleQueryService` (`requirement_bundle_service.py`), `BundleCompressionService` (`bundle_compression_service.py`).
- **MCP Tools:** `requirement_bundle.export` and schema endpoints in `backend/mcp_server/tools/requirement_bundle.py`.
- **Prompt Template:** `bundle_compression` references in `bundle_compression_service.py` and related AI tests.

## [Archive/2026-08-14-interview-management-hermes-plugin-design.md](Archive/2026-08-14-interview-management-hermes-plugin-design.md)
All planned features are implemented. `InterviewListView.tsx`/`InterviewFormView.tsx` present, `mcpClient.ts` handles JSON-RPC, `interview_protocol.py` implements `ProtocolField`'s `type`/`choices`.

## [Archive/2026-08-14-interview-management-web-widget-design.md](Archive/2026-08-14-interview-management-web-widget-design.md)
All planned features are implemented. `InterviewSession.transcript` JSONField exists, `POST /api/v1/interviews/{id}/chat/` in `interview_views.py`, `InterviewWidget` mounted in `NavigationShell.tsx`, `AiPromptsSection.tsx` auto-discovers `interview.protocol.<type>` slots.

## [Archive/2026-08-21-multi-user-management-design.md](Archive/2026-08-21-multi-user-management-design.md)
All planned features are implemented (2026-08-23). Matches 1:1 the already-verified implementation plan (`docs/superpowers/plans/Archive/2026-08-21-multi-user-management.md`): `TenantRole` model, last-admin invariant at both workspace and tenant scope, `UserAccountService`, shared REST/MCP RBAC-matrix test. No scope in the spec beyond what the plan covers.

## [Archive/2026-08-23-system-workspace-banners-design.md](Archive/2026-08-23-system-workspace-banners-design.md)
All planned features are implemented (2026-08-23, PR #713). Matches the already-verified implementation plan (`docs/superpowers/plans/Archive/2026-08-23-system-workspace-banners.md`). One deliberate deviation: the spec's Data Model section describes a new standalone `banners` Django app, but the model was actually placed in the existing `admin_ops` app (`backend/admin_ops/models.py`) — a documented, architecturally-justified filing decision in the plan itself ("Layer 0, alongside `admin_ops`/`audit`"), not a scope gap.

## [Archive/2026-09-03-attribute-definition-design.md](Archive/2026-09-03-attribute-definition-design.md)
All planned features are implemented (PR #888, merged). Matches the already-verified implementation plan (`docs/superpowers/plans/Archive/2026-09-03-attribute-definition.md`).

## [Archive/2026-09-03-datenmodell-konsolidierung-design.md](Archive/2026-09-03-datenmodell-konsolidierung-design.md)
All planned features are implemented (PR #880, merged). Matches the already-verified implementation plan (`docs/superpowers/plans/Archive/2026-09-03-datenmodell-konsolidierung.md`).

## [Archive/2026-09-03-traceability-semantik-design.md](Archive/2026-09-03-traceability-semantik-design.md)
All planned features are implemented (PR #891, open — CI green, mergeable, awaiting human merge). Matches the already-verified implementation plan (`docs/superpowers/plans/Archive/2026-09-03-traceability-semantik.md`).

## [Archive/2026-08-13-hermes-ide-plugin-design.md](Archive/2026-08-13-hermes-ide-plugin-design.md)
All items resolved (2026-09-11). Item 1 (Requirements Views and APIs) was never built and is superseded by the interview-management approach (see the archived `interview-management-*-design.md` entries). Item 2 (Status bar item) was resolved by PR #633 (merged 2026-08-20), which added the explicit `ctx.register({ id: "reqogniloom.status", area: "statusBar.right", ... })` call in `activate.ts`. Note: the corresponding plan (`docs/superpowers/plans/2026-08-13-hermes-ide-plugin-requirements-mvp.md`) stays at top level deliberately — superseded, not implemented as written.

## [Archive/2026-08-20-multi-palette-theming-design.md](Archive/2026-08-20-multi-palette-theming-design.md)
All planned features are implemented, and the structural gap (**#707**) that previously kept this spec (and its three phase plans) out of Archive/ is resolved by [the theme-presets plan](../plans/Archive/2026-08-24-theme-presets.md) (PR #745) — palette and light/dark mode are now two independent, freely combinable axes. `gh issue view 707` confirms `state: CLOSED` (re-verified 2026-09-11).

## [Archive/2026-09-03-ki-vorschlag-als-zustand-design.md](Archive/2026-09-03-ki-vorschlag-als-zustand-design.md)
All planned features are implemented (PR #904, merged 2026-09-11, CHANGELOG [1.8.0-beta.10]). Agent-authored workflow items (MainGoals, Requirements, TraceLinks, …) enter a `proposed` state that the same agent can never confirm; `ApiKey` gains agent identity, scope and expiry; `proposed_by`/`proposed_at` are exposed over REST and the review queue gained an AI-proposals mode with bulk confirm. Matches the archived implementation plan (`Archive/2026-09-03-ki-vorschlag-als-zustand.md`). One non-blocking spec inconsistency remains (confirming a link nulls `TraceLink.proposed_by`/`proposed_at`, destroying link provenance) — recorded, not a scope gap.

## [Archive/2026-09-03-interview-engine-fix-design.md](Archive/2026-09-03-interview-engine-fix-design.md)
All planned features are implemented (PR #903, merged 2026-09-11, CHANGELOG [1.8.0-beta.10]). `formalize()` dispatches through the `ARTIFACT_CREATION_ADAPTERS` registry for all 8 in-scope artifact types; interview provenance shows on every artifact detail view; `InterviewSession.transcript_summary` + a sliding-window compressor cap prompt growth; `/interviews?start=multi` is a real discovery entry point. Matches the archived implementation plan (`Archive/2026-09-03-interview-engine-fix.md`). The earlier GlossaryTerm blocker was resolved by datenmodell-konsolidierung (PR #880).

## [Archive/2026-09-11-attribute-definition-v2-design.md](Archive/2026-09-11-attribute-definition-v2-design.md)
All planned features are implemented (spec/plan PRs #901/#902, implementation PR #905, merged 2026-09-11, CHANGELOG [1.8.0-beta.10]). Adds create/delete of custom attribute definitions at Global and Workspace scope through the shared validation path, a table/list toggle, an options editor with a `count_usages` safety check, origin badges + type icons, `sections[]` with visibility toggling and a half/full CSS-Grid layout, and export/import with skip/overwrite/rename collision handling plus REST + MCP surface. Matches the archived implementation plan (`Archive/2026-09-11-attribute-definition-v2.md`). The catalog concept (v2 spec §5) remains an explicitly out-of-scope future extension.
## [Archive/2026-07-25-phase6-agent-templates-design.md](Archive/2026-07-25-phase6-agent-templates-design.md)
Fully implemented, decided against on one point only (2026-08-20). The five downstream agent templates, BOOTSTRAP.md, README and the optional Claude Code review-policy hook live under `docs/agent-templates/`, guarded by CI tests that check every listed tool against the tool manifest. The single deviation is that the requirements role ships as `requirements-architecture-manager.md` instead of `requirements-architect.md`; the user chose to keep that name.

## [Archive/2026-08-14-interview-management-engine-design.md](Archive/2026-08-14-interview-management-engine-design.md)
All planned features are implemented (the earlier "Not implemented / CI gap" entry was stale). The `InterviewSession` model, the seven `interview.*` MCP tools with REST facade, formalize/grounding/auto-abandon logic and the interview skill exist, and the CI freshness gap is closed by `dist/test_full_regeneration.py`, which the `agent-templates-test` job runs. Semantic grounding uses an LLM ranking prompt rather than the pgvector similarity the spec mentioned; it stays optional and never blocks. Not verified: a role-level (`SET ROLE`) RLS test specifically for `InterviewSession`.

## [Archive/2026-08-16-prompt-variable-catalog-design.md](Archive/2026-08-16-prompt-variable-catalog-design.md)
All three phases are implemented: the `PromptVariable` catalog with one shared resolver, the content-driven architecture decompose (`max_breadth`/`max_depth`), the catalog UI with unknown-placeholder warnings, and the promptfoo pipeline (`export_promptfoo_configs`, per-slot case files, `prompt-regression` CI job using the `echo` provider). Deviations are recorded in spec section 6.1. Issue #587 is still open on GitHub only because nobody closed it; the byte-identical snapshot test exists but was not run during the review.

## [Archive/2026-11-02-f2-document-design.md](Archive/2026-11-02-f2-document-design.md)
All planned features are implemented (PRs #1647-#1653; the earlier "F2-T2..T8 remain open" entry was stale). The `Document` artifact with workflow presets, the three document link types, `DocumentService` with freeze and release gates G-1..G-4, `/api/v1/documents/` with ETag and soft-delete contract, the `document.*` MCP tools, events, indexer, baseline capture and the Documents UI all exist on main. The acceptance-criteria checkboxes in the spec are still unchecked. Umbrella issue #1374 stays open for F4 baselines and F5 projection, which this spec excludes.

## [Archive/2026-11-02-f3-workitem-design.md](Archive/2026-11-02-f3-workitem-design.md)
All planned features are implemented (PRs #1656-#1671; the earlier "F3-T2..T9 remain open" entry was stale). The `WorkItem` artifact, tiered workflow presets, `depends-on` and decomposition link pairs, `WorkItemService` with resume/checkpoint/heartbeat, `/api/v1/work-items/`, the eight `work_item.*` MCP tools, the inline-anchor register with rules I-1..I-5, events, the `DOC-P5`/`DOC-P7` audit rules and the Work Items UI are on main. Not individually verified: that the MCP tool descriptions quote the Honcho/Loom boundary verbatim (spec section 12). Umbrella issue #1374 stays open for F4 and F5.
