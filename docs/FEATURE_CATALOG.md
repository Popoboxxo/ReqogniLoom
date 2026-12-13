# Feature Catalog — verifiable function & artifact inventory

> **Generated file — do not edit.** `docs/FEATURE_CATALOG.md` is rendered by
> `scripts/generate_feature_catalog.py` from the repository's own registries;
> `scripts/tests/test_feature_catalog_drift.py` fails CI when the page and
> those registries disagree. Regenerate with
> `python3 scripts/generate_feature_catalog.py --write`.
>
> Purpose: let a human or an agent confirm, for **any** function, artifact type,
> endpoint or tool of this system, that it exists and where it is verified —
> without trusting prose. Nothing here is estimated.

## 1. How to verify a row

Every claim in this file is checkable with one lookup. Pick a row, then walk
the column that corresponds to what you doubt:

| Doubt about | Check it against |
|-------------|------------------|
| An entity or preset (§3) | `backend/workflow/item_types.py` (preset key), `backend/persistence/artifact_backing.py` (backing), `backend/rest_api/urls.py` (collection) |
| A REST path (§3, §4, §5) | §5.1 router collections, §5.2 explicit `path()` routes, §5.3 routes of an included URLconf, §5.4 `@action` routes. A path that is in none of them is declared by neither the URLconf nor a ViewSet; the runtime authority next to it is the OpenAPI document (`/api/v1/schema/`) |
| An MCP tool (§3, §6) | §6 lists every tool in `docs/agent-templates/tool-manifest.json`; confirm a single tool with `grep '"name": "<prefix>.<tool>"' docs/agent-templates/tool-manifest.json` |
| A UI route (§2, §4) | `frontend/src/components/NavigationShell/NavigationShell.tsx`; §2 splits the table into page routes, deep-link templates and excluded entries, and a §4 reference is the **raw** `<Route path=...>` template |
| That a function works | run the `*.py` pointer from the "Verified by" column: `python3 -m pytest <file>.py -q` |

Checklist for a new function or artifact type:

1. Locate it in §3 (entity) or §4 (function). **A missing row is a bug in this
   page, not proof the feature does not exist** — regenerate and see §8.
2. Confirm its REST path appears verbatim in §5 — as a collection, a `path()`
   route, an included-URLconf route or a `@action` route.
3. Confirm its MCP tools appear in §6, or that the cell says `—`. `—` means
   "this row has no MCP capability"; it never means "not enumerated" — a
   surface that exists but is missing from the page is a bug in the page.
4. Run the referenced `*.py` pointer; a green run plus steps 2–3 is the
   evidence. Pointers that are not `*.py` are documentation or configuration
   and cannot run — they carry "(no test)".
5. If the page *should* have changed and did not, the registries and this file
   have drifted: run `python3 scripts/generate_feature_catalog.py --check`.

## 2. Inventory totals

| Fact | Value | Derived from |
|------|------:|--------------|
| Workflow item types with a dedicated preset | 15 | `WORKFLOW_ITEM_TYPES` |
| Tier-driven workflow item types | 2 | `TIER_DRIVEN_ITEM_TYPES` |
| Artifact-backed entity types | 16 | `ARTIFACT_TYPE_MODELS` |
| REST router collections (canonical) | 31 | `rest_api/urls.py` |
| REST router registrations (incl. legacy aliases) | 36 | `rest_api/urls.py` |
| REST `path()` routes (§5.2) | 187 | `rest_api/urls.py` |
| REST routes from included URLconfs (§5.3) | 1 | `rest_api/urls.py` + the included URLconf |
| ViewSet `@action` decorator sites | 144 | `@action(...)` in `backend/rest_api/**` |
| Materialised `@action` routes (§5.4) | 182 | decorators × router prefix |
| ... of those declared in a base class | 41 | inheritance closure |
| ViewSets with action routes | 29 | decorators × router prefix |
| MCP tool groups (prefixes) | 51 | `tool-manifest.json` |
| MCP tools | 375 | `tool-manifest.json` |
| UI page routes | 33 | `NavigationShell.tsx` |
| UI deep-link templates (with `:param`) | 17 | `NavigationShell.tsx` |
| UI entries excluded from the page count | 10 | `NavigationShell.tsx` |

A `@action` site is one decorator; one site can become several routes, because
every ViewSet that inherits it serves its own copy. Both figures are reported
for exactly that reason — 144 sites do not mean 144 routes.

### 2.1 The shell's route buckets

The shell file holds more `<Route>` entries than it has pages, so the buckets
are listed separately. Only the first two are addressable pages; a §4
reference always names the raw template of this table.

**Pages** (33): `/`, `/adrs`, `/architecture`, `/attributes`, `/audit`, `/baselines`, `/connections`, `/data-transfer`, `/diagrams`, `/documents`, `/glossary`, `/goals`, `/icds`, `/impact`, `/import`, `/interviews`, `/issues`, `/memory`, `/metrics`, `/needs`, `/profile`, `/requirements`, `/reviews`, `/risks`, `/settings`, `/settings/link-types`, `/system-settings`, `/system-settings/link-types`, `/test-runs`, `/testcases`, `/traceability`, `/user-management`, `/workflows`

**Deep-link templates** (17): `/adrs/:id`, `/architecture/:id`, `/attributes/:entityType`, `/change-requests/:id`, `/diagrams/:id`, `/diagrams/:id/canvas`, `/diagrams/:id/graph`, `/diagrams/:id/mermaid`, `/documents/:id`, `/icds/:id`, `/interviews/:id`, `/issues/:id`, `/needs/:id`, `/requirements/:id`, `/risks/:id`, `/testcases/:id`, `/workflows/:entityType`

**Excluded entries** (10):

| Entry | Why it is not a page |
|-------|----------------------|
| `*` | Catch-all |
| `/*` | Catch-all |
| `/dashboard` | Redirect |
| `/impact-analysis` | Redirect |
| `/login` | public (Login) |
| `/prompts` | Redirect |
| `/se-auditor` | Redirect |
| `/test-cases` | Redirect |
| `/trace-links` | Redirect |
| `/workspace-settings` | Redirect |

### 2.2 Navigation entries that are not always visible

Derived from `NAV_ITEMS` × `PRESET_VISIBILITY`
(`frontend/src/types/workspace.ts`). An entry that is absent here is visible
in every preset and carries no role gate.

| Route | Visible in the presets | Role gate | Workspace flag |
|-------|------------------------|-----------|----------------|
| `/adrs` | `extended`, `standard` | — | — |
| `/attributes` | `extended`, `minimal`, `standard` | `admin` | — |
| `/baselines` | `extended`, `standard` | — | — |
| `/diagrams` | `extended`, `standard` | — | — |
| `/goals` | `extended`, `minimal`, `standard` | — | `goals_enabled` |
| `/icds` | `extended`, `standard` | — | — |
| `/import` | `extended`, `standard` | — | — |
| `/issues` | `extended`, `standard` | — | — |
| `/metrics` | `extended`, `standard` | — | — |
| `/reviews` | `extended` | — | — |
| `/risks` | `extended`, `standard` | — | — |
| `/settings` | `extended`, `minimal`, `standard` | `admin` | — |
| `/settings/link-types` | `extended`, `minimal`, `standard` | `admin` | — |
| `/system-settings` | `extended`, `minimal`, `standard` | `admin` | — |
| `/testcases` | `extended`, `standard` | — | — |

## 3. Artifact & entity types

One row per workflow-tracked or artifact-backed entity, plus the
cross-cutting stores that own neither a workflow preset nor a backing row
(memory entries, quality verdicts, prompt slots, preference values, attribute
definitions). `Soft-delete` is derived: a type can be outdated only if it
owns a backing `Artifact` row, because the outdate escape hatch sets a flag
on that row (`workflow.services.outdate`).

| Entity | Workflow preset | Artifact-backed | Soft-delete | REST collection | MCP group | Note |
|--------|-----------------|:---------------:|:-----------:|-----------------|-----------|------|
| **Artifact** | — | no | n/a | `/api/v1/artifacts/` | `artifact` (14) | generic artifact row behind every specialized table |
| **Requirement** | `minimal` / `standard` / `extended` (tier-driven) | yes | yes | `/api/v1/requirements/` | `requirement` (18) | V-model cascade level is derived, not stored |
| **StakeholderNeed** | `need_default` | yes | yes | `/api/v1/needs/` | `needs` (10) | also mounted under a workspace |
| **ArchitectureElement** | `architecture_default` | yes | yes | `/api/v1/architecture/` | `architecture` (11) | single-root tree, ordered |
| **TestCase** | `testcase_default` | yes | yes | `/api/v1/test-cases/` | `test` (16) | shares the `test` group with TestRun |
| **TestRun** | — | no | n/a | `/api/v1/test-runs/` | `test` (16) | four-phase lifecycle, aggregate status |
| **TestPlan** | `test_plan_default` | yes | yes | `/api/v1/test-plans/` | `test_plan` (6) | ISTQB CTAL-TM test strategy |
| **Adr** | `adr_default` | yes | yes | `/api/v1/adrs/` | `adr` (7) | — |
| **Risk** | `risk_default` | yes | yes | `/api/v1/risks/` | `risk` (6) | — |
| **Issue** | `issue_default` | yes | yes | `/api/v1/issues/` | `issue` (6) | — |
| **Goal** | `goal_default` | yes | yes | `/api/v1/goals/` | `goal` (9) | lineage-versioned, immutable versions |
| **MainGoal** | `main_goal_default` | yes | yes | `/api/v1/main-goals/` | `main_goal` (6) | aggregates approved goals |
| **Document** | `document_default` | yes | yes | `/api/v1/documents/` | `document` (14) | freeze on release state |
| **WorkItem** | `work_item_<tier>` (tier-driven) | yes | yes | `/api/v1/work-items/` | `work_item` (11) | state-bearing node inside a document |
| **Diagram** | `diagram_default` | yes | yes | `/api/v1/diagrams/` | `diagram` (8) | immutable version per update |
| **Icd** | `icd_default` | yes | yes | `/api/v1/icds/` | `icd` (10) | contract revisions + parameters |
| **GlossaryTerm** | `glossary_term_default` | yes | yes | `/api/v1/glossary/` | `glossary` (9) | referenced by version-pinned tokens |
| **ChangeRequest** | `ccb_approval` | yes | yes | `/api/v1/change-requests/` | `change_request` (12) | CCB approval workflow |
| **Interview** | `interview_default` | no | n/a | `/api/v1/interviews/` | `interview` (11) | structured elicitation sessions |
| **Milestone** | — | no | n/a | `/api/v1/milestones/` | `milestone` (7) | planned review; hard delete |
| **TraceLink** | — | no | n/a | `/api/v1/trace-links/` | `traceability` (9) | 20 built-in types, tenant-extensible |
| **Baseline** | — | no | n/a | `/api/v1/baselines/` | `baseline` (8) | document / project / global scope |
| **Comment** | — | no | n/a | `/api/v1/comments/` | `comment` (4) | artifact comments |
| **Notification** | — | no | n/a | `/api/v1/notifications/` | — | no MCP counterpart by design |
| **Suggestion** | — | no | n/a | `/api/v1/suggestions/` | `suggestion` (4) | durable proposal inbox |
| **SavedView** | — | no | n/a | `/api/v1/saved-views/` | `saved_view` (5) | stored table view + apply |
| **Group** | — | no | n/a | `/api/v1/groups/` | `group` (6) | ordered visual requirement group |
| **Workspace** | — | no | n/a | `/api/v1/workspaces/` | `workspace` (16) | tenancy/config boundary |
| **WorkflowDefinition** | — | no | n/a | `/api/v1/workflows/` | — | per-workspace state machine; the MCP group `workflow_default` edits the tenant-wide defaults, not this row (§4 WF-02) |
| **ApiKey** | — | no | n/a | `/api/v1/api-keys/` | — | credential for REST and MCP |
| **User** | — | no | n/a | `/api/v1/users/` | `user` (9) | tenant member; roles per workspace |
| **MemoryEntry** | — | no | n/a | `/api/v1/memory/me/` | `memory` (16) | workspace/user/artifact tier on pgvector; no workflow, no backing artifact |
| **QualityAssessment** | — | no | n/a | `/api/v1/workspaces/{workspace_id}/quality/assess/` | `quality` (2) | advisory LLM verdict; written by the assess action |
| **PromptTemplate** | — | no | n/a | `/api/v1/prompt-templates/` | `prompt_template` (10) | versioned slot per tenant and workspace |
| **PromptVariable** | — | no | n/a | `/api/v1/prompt-variables/` | `prompt_variable` (4) | config/data variable of the prompt layer |
| **PreferenceValue** | — | no | n/a | `/api/v1/preference-values/registry/` | `preference` (4) | user < workspace < global resolution |
| **AttributeDefinition** | — | no | n/a | `/api/v1/attribute-defaults/` | `attribute_definition` (13) | global default + workspace override per item type |
| **AttributeCatalogEntry** | — | no | n/a | `/api/v1/attribute-catalog/` | `attribute_catalog` (9) | reusable attribute block |

`GlossaryTerm` footnote: its `artifact` column is nullable and
`workflow.services._set_lifecycle_status` is a silent no-op when it is NULL.
A glossary term without a backing artifact therefore keeps a state that no
soft-delete can move; "Soft-delete = yes" holds for the terms that were
created with one.

## 4. Function areas

Grouped by domain. `REST` lists only paths this module can resolve in §5 —
URLconf entries and `@action` routes alike. `—` means the row has **no REST
capability** (MCP-only, UI-only or service-internal); it does not mean "not
enumerated". `Verified by` names the files that back the row and marks the
non-`*.py` ones with "(no test)".

### A1 · Requirements & Needs

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `RQ-01` | **Requirement lifecycle & versioning** | CRUD, workflow state, optimistic locking, field diff, revision history and the release transition for requirements. | `/api/v1/requirements/`, `/api/v1/requirements/{pk}/history/`, `/api/v1/requirements/{pk}/diff/`, `/api/v1/requirements/{pk}/versions/`, `/api/v1/requirements/{pk}/transitions/`, `/api/v1/requirements/{pk}/workflow-history/`, `/api/v1/requirements/{requirement_id}/release/` | `requirement` (18) | `/requirements` | `backend/rest_api/tests/test_requirement_viewset_rest.py`, `backend/application/tests/test_requirement_service.py`, `backend/mcp_server/tests/test_requirements_tool_group_dispatch.py` |
| `RQ-02` | **Requirement hierarchy & AI decomposition** | Parent/child cascade with derived V-model level, plus next-level decomposition drafts, their accept step and the workspace-wide consistency check. | `/api/v1/requirements/`, `/api/v1/requirements/{pk}/decompose-next-level/`, `/api/v1/requirements/{pk}/decompose-next-level/accept/`, `/api/v1/requirements/{pk}/derive/`, `/api/v1/consistency-status/{task_id}/` | `requirement` (18), `ai_derivation` (6) | `/requirements` | `backend/rest_api/tests/test_requirement_decompose_accept_1368.py`, `backend/rest_api/tests/test_requirement_level_readonly_1086.py`, `backend/application/tests/test_decompose_parent_coupling.py` |
| `RQ-03` | **Stakeholder needs & derivation** | Need CRUD and the derivation of system requirements from a need, including the accept step and the validation-coverage report. | `/api/v1/needs/`, `/api/v1/workspaces/{workspace_pk}/needs/`, `/api/v1/needs/{pk}/derive-requirements/`, `/api/v1/needs/{pk}/derive-requirements/accept/`, `/api/v1/needs/validation-coverage/` | `needs` (10) | `/needs` | `backend/rest_api/tests/test_stakeholder_need_viewset_rest.py`, `backend/rest_api/tests/test_need_derive_requirements_accept_1095.py`, `backend/mcp_server/tests/test_needs_tool_group_dispatch.py` |
| `RQ-04` | **Requirement bundle export** | Every requirement allocated to an architecture subtree, optionally LLM-compressed. Query parameters: `depth`, `filter_mode`, `fields`, `output_format` (the MCP twin calls it `format`), `mode=compressed`, `async`; a compressed run answers a task id for the polling route. | `/api/v1/architecture/{element_id}/requirement-bundle/`, `/api/v1/attribute-schema/`, `/api/v1/bundle-compression-status/{task_id}/` | `requirement_bundle` (3) | — | `backend/rest_api/tests/test_requirement_bundle_export.py`, `backend/application/tests/test_requirement_bundle_service.py`, `backend/mcp_server/tests/test_requirement_bundle_tool_group.py` |
| `RQ-05` | **Requirement grouping & allocation** | Ordered visual groups and the flat requirement/allocation read used by the allocation views. | `/api/v1/groups/`, `/api/v1/allocations/`, `/api/v1/requirements/{pk}/allocation/`, `/api/v1/requirements/{pk}/acceptance-criteria/`, `/api/v1/requirements/{pk}/acceptance-criteria/(?P<index>\d+)/` | `group` (6), `allocation` (1) | `/requirements` | `backend/rest_api/tests/test_groups_api.py`, `backend/rest_api/tests/test_allocation_bulk.py`, `backend/mcp_server/tests/test_group_allocation_tools.py` |

### A2 · Architecture & MBSE

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `AR-01` | **Architecture element tree** | Single-root ordered element tree with re-parenting, field diff, version list, allocation coverage and the ADR-028 release cascade. | `/api/v1/architecture/`, `/api/v1/architecture/{pk}/diff/`, `/api/v1/architecture/{pk}/versions/`, `/api/v1/architecture/{pk}/allocation-coverage/`, `/api/v1/architecture/{element_id}/release/`, `/api/v1/architecture/{element_id}/release-impact/`, `/api/v1/architecture/{element_id}/release-status/{task_id}/` | `architecture` (11) | `/architecture` | `backend/rest_api/tests/test_architecture_element_viewset_rest.py`, `backend/persistence/tests/test_architecture_element_hierarchy.py`, `backend/mcp_server/tests/test_architecture_tool_group_dispatch.py` |
| `AR-02` | **Architecture decomposition copilot** | Staged AI decomposition drafts (children + derived requirements) and the all-or-nothing commit. | `/api/v1/workspaces/{workspace_id}/architecture/decompose/`, `/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/` | `architecture` (11) | `/architecture` | `backend/rest_api/tests/test_architecture_decompose_caps.py`, `backend/application/tests/test_architecture_decompose.py`, `backend/mcp_server/tests/test_architecture_decompose_tool.py` |
| `AR-03` | **Interface control documents** | ICD contract revisions with direction, pre/postconditions, invariants and structured parameters; similar-ICD lookup and the workflow transitions. | `/api/v1/icds/`, `/api/v1/icds/{pk}/parameters/`, `/api/v1/icds/{pk}/parameters/(?P<parameter_id>[0-9a-fA-F-]{36})/`, `/api/v1/icds/{pk}/similar/`, `/api/v1/icds/{pk}/diff/`, `/api/v1/icds/{pk}/versions/` | `icd` (10) | `/icds` | `backend/rest_api/tests/test_icd_views.py`, `backend/icd/tests/test_icd_parameter_service.py`, `backend/mcp_server/tests/test_icd_tools.py` |
| `AR-04` | **Diagrams** | Immutable diagram versions for block/flow/context/canvas/mermaid/node-graph payloads, incl. canvas strokes, mermaid source/preview and the version diff. | `/api/v1/diagrams/`, `/api/v1/diagrams/{pk}/canvas-strokes/`, `/api/v1/diagrams/{pk}/mermaid-source/`, `/api/v1/diagrams/{pk}/mermaid-preview/`, `/api/v1/diagrams/{pk}/diff/`, `/api/v1/diagrams/{pk}/versions/` | `diagram` (8) | `/diagrams`, `/diagrams/:id/canvas`, `/diagrams/:id/mermaid`, `/diagrams/:id/graph` | `backend/rest_api/tests/test_diagram_crud_views.py`, `backend/diagram/tests/test_node_graph_renderer.py`, `backend/mcp_server/tests/test_diagram_tool_group.py` |

### A3 · Traceability

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `TR-01` | **Trace links & link-type catalog** | Create/delete links over a 20-type built-in catalog with per-workspace overrides and allowed-pair validation. | `/api/v1/trace-links/`, `/api/v1/link-type-defaults/`, `/api/v1/workspaces/{workspace_id}/link-type-definitions/` | `traceability` (9), `link_type` (6) | `/traceability` | `backend/rest_api/tests/test_tracelink_crud_rest.py`, `backend/link_types/tests/test_catalog.py`, `backend/mcp_server/tests/test_link_type_tool_group.py` |
| `TR-02` | **Traceability graph, coverage & VCRM** | Graph queries over TraceLinks: `impact`, `path`, `cycles` and `resolve`. Requirement coverage, validation coverage and the VCRM export are **MCP-only by design** (`traceability.coverage`, `traceability.vcrm`); the REST namespace has actions but no list/retrieve, so there is no REST endpoint for them. | `/api/v1/traceability/impact/`, `/api/v1/traceability/path/`, `/api/v1/traceability/cycles/`, `/api/v1/traceability/resolve/` | `traceability` (9), `context` (4) | `/traceability`, `/connections`, `/impact` | `backend/traceability/tests/test_coverage_calculator.py`, `backend/traceability/tests/test_vcrm_report_generator.py`, `backend/mcp_server/tests/test_traceability_query_links_1098.py` |
| `TR-03` | **Ranked link suggestions** | Turn SE-Auditor missing-link findings into ranked, persisted suggestions a human accepts or rejects. | `/api/v1/workspaces/{workspace_id}/traceability/suggest-links/`, `/api/v1/traceability/suggest-links-status/{task_id}/` | `traceability` (9), `suggestion` (4) | — | `backend/application/tests/test_traceability_suggest_service.py`, `backend/mcp_server/tests/test_suggest_links_async_1197.py` |
| `TR-04` | **Artifact tree, search & bulk write** | Generic artifact access: tree, move, baseline membership, server-side table query, filtered bulk edit and bulk transition. | `/api/v1/artifacts/`, `/api/v1/artifacts/bulk-update/`, `/api/v1/artifacts/bulk-transition/`, `/api/v1/artifacts/table/`, `/api/v1/artifacts/{pk}/move/`, `/api/v1/artifacts/{pk}/baseline-membership/`, `/api/v1/filters/dialects/`, `/api/v1/filters/capabilities/`, `/api/v1/filters/validate/` | `artifact` (14) | — | `backend/rest_api/tests/test_artifact_viewset_rest.py`, `backend/rest_api/tests/test_bulk_transition_view.py`, `backend/mcp_server/tests/test_artifact_lifecycle_tools.py` |

### A4 · Testing

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `TE-01` | **Test case management** | TestCase CRUD with Given/When/Then steps, scenario kind, AI-origin review flag, requirement linking, version diff and the review toggle. | `/api/v1/test-cases/`, `/api/v1/test-cases/{pk}/review/`, `/api/v1/test-cases/{pk}/diff/`, `/api/v1/test-cases/{pk}/versions/` | `test` (16) | `/testcases` | `backend/application/tests/test_test_service.py`, `backend/rest_api/tests/test_testcase_status_lowercase_453.py`, `backend/mcp_server/tests/test_test_case_tool_group_dispatch.py` |
| `TE-02` | **Test run execution** | Test runs with per-test-case result rows, bulk result reporting, the derived aggregate status and the close/complete transitions. | `/api/v1/test-runs/`, `/api/v1/test-runs/{pk}/results/`, `/api/v1/test-runs/{pk}/results/bulk/`, `/api/v1/test-runs/{pk}/complete/`, `/api/v1/test-runs/{pk}/close/` | `test` (16) | `/test-runs` | `backend/test_runs/tests/test_results_endpoint.py`, `backend/rest_api/tests/test_test_run_lifecycle_403.py`, `backend/application/tests/test_test_run_service.py` |
| `TE-03` | **Test plans** | Test-strategy artifact (ISTQB CTAL-TM) with its own workflow preset and REST/MCP surface. | `/api/v1/test-plans/` | `test_plan` (6) | — | `backend/rest_api/tests/test_test_plan_views.py`, `backend/application/tests/test_test_plan_service.py`, `backend/mcp_server/tests/test_test_plan_tool_group.py` |

### A5 · Baselines & change control

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `BL-01` | **Baselines, tags & diff** | Immutable snapshots in three scopes, structural comparison (`baselines/diff/`), the operator-scope preview from the included URLconf, an additive rollback preview and tag maintenance. | `/api/v1/baselines/`, `/api/v1/baselines/diff/`, `/api/v1/baselines/scope-preview/`, `/api/v1/baselines/{pk}/rollback-preview/`, `/api/v1/baselines/{pk}/tags/`, `/api/v1/workspaces/{workspace_pk}/baselines/` | `baseline` (8) | `/baselines` | `backend/rest_api/tests/test_baseline_views.py`, `backend/baseline/tests/test_diff_value_based_398.py`, `backend/mcp_server/tests/test_baseline_tool_group.py` |
| `BL-02` | **Baseline gates & per-finding waivers** | Blocking SE-Auditor findings stop a baseline unless individually waived with a written reason; the purge path deletes a baseline, the rollback request routes a restore through the CCB. | `/api/v1/baselines/`, `/api/v1/baselines/{pk}/purge/`, `/api/v1/baselines/{pk}/rollback-request/`, `/api/v1/baselines/{pk}/rollback/`, `/api/v1/audit/rules/` | `baseline` (8), `audit` (6) | `/baselines` | `backend/application/tests/test_baseline_gate_waivers_821.py`, `backend/rest_api/tests/test_baseline_audit_gate_override_513.py` |
| `CC-01` | **Change requests & impact analysis** | CCB-style change control with a change set, the graph-walk impact analysis (`analyze-impact/`), the approver impact context and the per-finding dispositions. | `/api/v1/change-requests/`, `/api/v1/change-requests/{pk}/analyze-impact/`, `/api/v1/change-requests/{pk}/impact-context/`, `/api/v1/change-requests/{pk}/impact-findings/`, `/api/v1/change-requests/{pk}/impact-runs/(?P<run_id>[^/.]+)/`, `/api/v1/change-requests/{pk}/transition/`, `/api/v1/change-requests/{pk}/transitions/` | `change_request` (12) | `/change-requests/:id` | `backend/rest_api/tests/test_change_request_api.py`, `backend/application/tests/test_change_impact_service.py`, `backend/mcp_server/tests/test_change_request_analyze_impact_tool.py` |
| `CC-02` | **Review milestones** | Planned formal reviews (SRR/PDR/CDR/TRR/ORR) with an optional baseline binding (`bind-baseline/`), a frozen audit snapshot (`record-audit/`) and a hard delete. | `/api/v1/milestones/`, `/api/v1/milestones/{pk}/bind-baseline/`, `/api/v1/milestones/{pk}/record-audit/` | `milestone` (7) | `/baselines` | `backend/rest_api/tests/test_milestone_views_879.py`, `backend/mcp_server/tests/test_milestone_tool_group_879.py` |

### A6 · Governance & review

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `GV-01` | **Pending review queue** | Items one hop away from a human approval gate, plus the approve/reject/request-changes decisions. | `/api/v1/reviews/`, `/api/v1/reviews/pending/`, `/api/v1/workspaces/{workspace_id}/reviews/pending/` | `review` (4) | `/reviews` | `backend/rest_api/tests/test_review_pending_1089.py`, `backend/mcp_server/tests/test_review_tool_group.py` |
| `GV-02` | **Suggestion inbox** | Durable open proposals from capture or AI runs; a human accepts or rejects each one. Rendered inside the reviews page. | `/api/v1/suggestions/`, `/api/v1/suggestions/capture/`, `/api/v1/suggestions/{suggestion_id}/accept/`, `/api/v1/suggestions/{suggestion_id}/reject/` | `suggestion` (4) | `/reviews` | `backend/rest_api/tests/test_suggestion_views.py`, `backend/mcp_server/tests/test_suggestion_tool_group.py` |
| `GV-03` | **Advisory quality assessment** | LLM quality verdict for a Requirement/Adr/TestCase/Risk plus its assessment history. | `/api/v1/workspaces/{workspace_id}/quality/assess/`, `/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/` | `quality` (2) | — | `backend/rest_api/tests/test_quality_views_378.py`, `backend/application/tests/test_quality_service_378.py`, `backend/mcp_server/tests/test_quality_tool_group_378.py` |
| `GV-04` | **SE-Auditor rules, run & waivers** | Rule catalogue, per-workspace audit run, automatic remediation, AI refactoring packages and waivers. | `/api/v1/audit/rules/`, `/api/v1/workspaces/{workspace_id}/audit/`, `/api/v1/workspaces/{workspace_id}/audit/remediate/`, `/api/v1/workspaces/{workspace_id}/audit/ai-review/`, `/api/v1/workspaces/{workspace_id}/audit/waivers/` | `audit` (6) | `/audit` | `backend/rest_api/tests/test_audit_rules_and_filters_1262.py`, `backend/rest_api/tests/test_audit_waivers_569_rest.py`, `backend/mcp_server/tests/test_audit_tool_group.py` |
| `GV-05` | **Audit log & event dead-letter queue** | Operation-level audit trail query and replay of failed domain events (MCP-only surface). | — | `audit` (6), `events` (2) | — | `backend/audit/tests/test_writer.py`, `backend/application/tests/test_audit_service.py`, `backend/mcp_server/tests/test_audit_tool_group.py` |
| `GV-06` | **RBAC, item permissions & enforcement** | Four workspace roles, item-level read/write/none rules, tenant-wide defaults and the mismatch log. | `/api/v1/workspaces/{workspace_id}/permissions/`, `/api/v1/permission-defaults/`, `/api/v1/permission-defaults/enforcement/`, `/api/v1/permission-defaults/enforcement/flip/`, `/api/v1/workspaces/{workspace_id}/permission-definition/`, `/api/v1/workspaces/{workspace_id}/permission-definition/reset/`, `/api/v1/permission-mismatches/` | `permissions` (4) | — | `backend/auth_tenancy/tests/test_item_permission_rest.py`, `backend/rest_api/tests/test_rbac_role_auth_matrix.py`, `backend/mcp_server/tests/test_permissions_tool_group.py` |

### A7 · Workflow & configuration

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `WF-01` | **Workflow definitions & transitions** | Per-workspace state machines (states and transitions), allowed-transition listing, gated transitions and the outdate/reactivate escape hatch on every workflow-backed entity. | `/api/v1/workflows/`, `/api/v1/workflows/definition/`, `/api/v1/workflows/definition/states/`, `/api/v1/workflows/definition/states/(?P<state_id>[^/]+)/`, `/api/v1/workflows/definition/transitions/`, `/api/v1/workflows/definition/transitions/(?P<transition_id>[^/]+)/`, `/api/v1/workflows/definition/initialize/`, `/api/v1/workflows/definition/reset/`, `/api/v1/requirements/{pk}/transitions/`, `/api/v1/requirements/{pk}/reactivate/` | `artifact` (14) | `/workflows` | `backend/rest_api/tests/test_workflow_definition_views_rest.py`, `backend/workflow/tests/test_available_transitions.py`, `backend/workflow/tests/test_outdate_reactivate.py` |
| `WF-02` | **Global workflow defaults** | Tenant-wide default graphs (states, transitions, gates) that non-customized workspaces inherit. | `/api/v1/workflow-defaults/` | `workflow_default` (9) | `/workflows` | `backend/rest_api/tests/test_global_default_smoke.py`, `backend/workflow/tests/test_global_definition_store_atomicity.py`, `backend/mcp_server/tests/test_workflow_default_tool_group.py` |
| `WF-03` | **Attribute definitions & catalog** | Per-type attribute schema (global defaults, workspace overrides), the reusable catalog and schema discovery. | `/api/v1/attribute-catalog/`, `/api/v1/attribute-defaults/`, `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/`, `/api/v1/attribute-schema/` | `attribute_catalog` (9), `attribute_definition` (13) | `/attributes` | `backend/rest_api/tests/test_attribute_catalog_views.py`, `backend/rest_api/tests/test_attribute_definition_views.py`, `backend/mcp_server/tests/test_attribute_definition_tools.py` |
| `WF-04` | **Attribute value migration (AWMS)** | Declarative migration plans: dry run, apply with before-images and a rollback to a previous run. | `/api/v1/attribute-migration/plan/`, `/api/v1/attribute-migration/apply/`, `/api/v1/attribute-migration/runs/`, `/api/v1/attribute-migration/runs/{run_id}/rollback/` | `attribute_migration` (6) | — | `backend/rest_api/tests/test_attribute_migration_views.py`, `backend/attribute_definitions/tests/test_migration_plans.py`, `backend/mcp_server/tests/test_attribute_migration_tools.py` |
| `WF-05` | **Create-form & tree-display configuration** | Per-type dialog and navigation-tree field selection on three levels (user / workspace / global). | `/api/v1/users/me/create-form-config/`, `/api/v1/system/create-form-config/`, `/api/v1/workspaces/{workspace_id}/create-form-config/`, `/api/v1/users/me/tree-display-config/`, `/api/v1/system/tree-display-config/`, `/api/v1/workspaces/{workspace_id}/tree-display-config/` | `create_form_definition` (4), `tree_display_config` (2) | — | `backend/rest_api/tests/test_create_form_config_views.py`, `backend/rest_api/tests/test_tree_display_config_views.py`, `backend/mcp_server/tests/test_create_form_config_tool_group.py` |
| `WF-06` | **Saved views & table state** | Named, re-runnable table views (private or workspace-shared) plus the caller's own per-table layout. | `/api/v1/saved-views/`, `/api/v1/saved-views/{pk}/`, `/api/v1/saved-views/{pk}/apply/`, `/api/v1/users/me/table-view-state/`, `/api/v1/artifacts/table/` | `saved_view` (5) | — | `backend/rest_api/tests/test_saved_view_views.py`, `backend/application/tests/test_table_query_service.py`, `backend/mcp_server/tests/test_saved_view_tools.py` |
| `WF-07` | **Preference values** | Registry of known preference keys with user < workspace < global resolution on three levels. | `/api/v1/preference-values/registry/`, `/api/v1/users/me/preference-values/`, `/api/v1/users/me/preference-values/effective/`, `/api/v1/workspaces/{workspace_id}/preference-values/`, `/api/v1/workspaces/{workspace_id}/preference-values/effective/`, `/api/v1/system/preference-values/`, `/api/v1/users/me/preferences/` | `preference` (4) | `/profile` | `backend/rest_api/tests/test_preference_value_views.py`, `backend/mcp_server/tests/test_preference_tool_group.py` |

### A8 · AI, memory & prompts

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `AI-01` | **AI derivation** | LLM drafts as REST endpoints: needs→requirements (with accept), requirement decomposition (with accept), architecture suggestion, test-case derivation, risks from an architecture element, ADRs from free text and glossary terms from the workspace. | `/api/v1/needs/{pk}/derive-requirements/`, `/api/v1/needs/{pk}/derive-requirements/accept/`, `/api/v1/requirements/{pk}/decompose-next-level/`, `/api/v1/requirements/{pk}/decompose-next-level/accept/`, `/api/v1/requirements/{pk}/suggest-architecture/`, `/api/v1/requirements/{pk}/derive-testcase/`, `/api/v1/architecture/{pk}/derive-risks/`, `/api/v1/adrs/derive-from-decision/`, `/api/v1/glossary/derive/` | `ai_derivation` (6) | `/requirements`, `/needs`, `/architecture` | `backend/rest_api/tests/test_ai_derivation_rest_parity_1358.py`, `backend/application/tests/test_ai_derivation_service.py`, `backend/mcp_server/tests/test_ai_derivation_tool_group.py` |
| `AI-02` | **AI summaries** | On-demand artifact summary, per-type workspace rosters, manual refresh and degradation reporting. | `/api/v1/artifacts/{artifact_id}/summary/`, `/api/v1/workspaces/{workspace_id}/summaries/`, `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/`, `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/` | `summary` (2) | — | `backend/rest_api/tests/test_artifact_summary_1792.py`, `backend/application/tests/test_artifact_summary_service.py`, `backend/mcp_server/tests/test_summary_tools.py` |
| `AI-03` | **Long-term memory** | Workspace/user/artifact memory tiers on pgvector, semantic query, digest, ask and GDPR export/delete. | `/api/v1/memory/me/`, `/api/v1/workspaces/{workspace_id}/memory/entries/`, `/api/v1/workspaces/{workspace_id}/memory/search/`, `/api/v1/workspaces/{workspace_id}/memory/digest/`, `/api/v1/workspaces/{workspace_id}/memory/ask/`, `/api/v1/artifacts/{artifact_id}/memory/`, `/api/v1/system/memory/entries/`, `/api/v1/system/memory/projection/`, `/api/v1/system/memory/workspaces/` | `memory` (16) | `/memory` | `backend/memory/tests/test_memory_rest.py`, `backend/application/tests/test_memory_settings_service.py`, `backend/mcp_server/tests/test_memory_tool_group.py` |
| `AI-04` | **Prompt templates & variables** | Versioned prompt slots with workspace overrides, a variable catalog and the three offline validation stages. | `/api/v1/prompt-templates/`, `/api/v1/prompt-templates/slots/`, `/api/v1/prompt-templates/slots/{name}/validate/`, `/api/v1/prompt-templates/slots/{name}/render-preview/`, `/api/v1/prompt-templates/slots/{name}/review/`, `/api/v1/prompt-variables/`, `/api/v1/prompt-variables/{name}/` | `prompt_template` (10), `prompt_variable` (4) | `/settings` | `backend/rest_api/tests/test_prompt_template_slots.py`, `backend/rest_api/tests/test_prompt_validation_2264.py`, `backend/mcp_server/tests/test_prompt_template_tool_group.py` |
| `AI-05` | **LLM, review-policy & context-graph settings** | Tenant LLM settings, per-workspace AI review policy, the derived Context Graph and admin embedding maintenance. | `/api/v1/llm-settings/`, `/api/v1/workspaces/{workspace_id}/review-policy/`, `/api/v1/workspaces/{workspace_id}/context-graph-settings/`, `/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/`, `/api/v1/system/artifact-vector-settings/` | — | `/settings` | `backend/rest_api/tests/test_review_policy_views.py`, `backend/rest_api/tests/test_context_graph_settings_views.py`, `backend/llm_adapter/tests/test_provider_contracts.py` |

### A9 · Documents & collaboration

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `DC-01` | **Documents & reading view** | Markdown document artifact with numbered chapters, per-field edit locks, a freeze on release, the reading view, version diff and the projection sighting (adopt / confirm-projection). | `/api/v1/documents/`, `/api/v1/documents/{pk}/view/`, `/api/v1/documents/{pk}/diff/`, `/api/v1/documents/{pk}/versions/`, `/api/v1/documents/{pk}/projection/`, `/api/v1/documents/{pk}/adopt/`, `/api/v1/documents/{pk}/confirm-projection/`, `/api/v1/documents/projection-status/` | `document` (14) | `/documents` | `backend/rest_api/tests/test_document_views.py`, `backend/application/tests/test_document_service.py`, `backend/mcp_server/tests/test_document_tool_group.py` |
| `DC-02` | **Work items** | Progress-bearing nodes inside a document, with resume hints, blocked reason, a tier-driven workflow and the diff/version read. Rendered inside the reading view of a document. | `/api/v1/work-items/`, `/api/v1/work-items/resume/`, `/api/v1/work-items/{pk}/transition/`, `/api/v1/work-items/{pk}/diff/`, `/api/v1/work-items/{pk}/versions/` | `work_item` (11) | `/documents/:id` | `backend/rest_api/tests/test_work_item_views.py`, `backend/application/tests/test_work_item_service.py`, `backend/mcp_server/tests/test_work_item_tool_group.py` |
| `DC-03` | **Comments & notifications** | Artifact comment threads plus the caller's own notification feed and delivery preferences. | `/api/v1/comments/`, `/api/v1/artifacts/{artifact_id}/comments/`, `/api/v1/notifications/`, `/api/v1/users/me/notification-preferences/` | `comment` (4) | — | `backend/rest_api/tests/test_comment_endpoints.py`, `backend/rest_api/tests/test_notification_endpoints.py`, `backend/mcp_server/tests/test_comment_tool_group.py` |

### A10 · Search & discovery

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `SR-01` | **Hybrid artifact search** | Lexical, full-text and embedding search across artifact types, RRF-fused, with an absolute relevance score. The surface is the shell's search overlay, not a page of its own. | `/api/v1/search/` | `artifact` (14) | `GlobalSearch` (`frontend/src/components/NavigationShell/SidebarNavigation.tsx`) | `backend/rest_api/tests/test_search_views.py`, `backend/application/tests/test_search_service.py`, `backend/application/tests/test_search_semantic_fusion.py` |

### A11 · Glossary & terminology

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `GL-01` | **Glossary terms & references** | Term catalog with version-pinned reference tokens (resolve / insert / upgrade-to-head) and the LLM derivation of terms from a workspace. | `/api/v1/glossary/`, `/api/v1/glossary/references/resolve/`, `/api/v1/glossary/references/insert/`, `/api/v1/glossary/references/upgrade-to-head/`, `/api/v1/glossary/{pk}/diff/`, `/api/v1/glossary/derive/` | `glossary` (9) | `/glossary` | `backend/rest_api/tests/test_glossary_references_1266.py`, `backend/application/tests/test_glossary_service.py`, `backend/mcp_server/tests/test_glossary_reference_tools.py` |

### A12 · Goals & strategy

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `GO-01` | **Goals & MainGoal** | Lineage-versioned goals and the approved-goal aggregate (MainGoal) that summarizes a workspace, incl. the current/main-goal read, generation and the approve gate. | `/api/v1/goals/`, `/api/v1/goals/{pk}/outdate/`, `/api/v1/goals/{pk}/reactivate/`, `/api/v1/main-goals/`, `/api/v1/main-goals/current/`, `/api/v1/main-goals/generate/`, `/api/v1/main-goals/{pk}/approve/` | `goal` (9), `main_goal` (6) | `/goals` | `backend/rest_api/tests/test_goal_views_rest.py`, `backend/rest_api/tests/test_main_goal_views.py`, `backend/mcp_server/tests/test_goal_tools.py` |

### A13 · Decision & issue records

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `RC-01` | **ADRs** | Architecture decision records with the supersede link, derive-from-decision, the workflow states and the diff/version read. | `/api/v1/adrs/`, `/api/v1/adrs/{pk}/supersede/`, `/api/v1/adrs/{pk}/diff/`, `/api/v1/adrs/{pk}/versions/`, `/api/v1/adrs/derive-from-decision/` | `adr` (7) | `/adrs` | `backend/rest_api/tests/test_adr_viewset_rest.py`, `backend/application/tests/test_adr_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |
| `RC-02` | **Risks** | Risk register with probability/impact, mitigation strategy and trace links to what it threatens. | `/api/v1/risks/` | `risk` (6) | `/risks` | `backend/rest_api/tests/test_risk_issue_change_request_views_rest.py`, `backend/application/tests/test_risk_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |
| `RC-03` | **Issues** | Tracked defects/improvements with severity, tags, assignees and a lowercase workflow vocabulary. | `/api/v1/issues/` | `issue` (6) | `/issues` | `backend/rest_api/tests/test_issue_tags.py`, `backend/application/tests/test_issue_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |

### A14 · Interview-driven elicitation

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `IV-01` | **Interviews** | Guided elicitation sessions (single- or multi-artifact) driven turn by turn: answer, chat, state, grounding, propose, set_target, formalize and abandon. | `/api/v1/interviews/`, `/api/v1/interviews/{pk}/answer/`, `/api/v1/interviews/{pk}/chat/`, `/api/v1/interviews/{pk}/state/`, `/api/v1/interviews/{pk}/grounding/`, `/api/v1/interviews/{pk}/propose/`, `/api/v1/interviews/{pk}/set_target/`, `/api/v1/interviews/{pk}/formalize/`, `/api/v1/interviews/{pk}/abandon/`, `/api/v1/interviews/by-artifact/(?P<artifact_id>[^/.]+)/` | `interview` (11) | `/interviews`, `/interviews/:id` | `backend/rest_api/tests/test_interview_views.py`, `backend/application/tests/test_interview_service.py`, `backend/mcp_server/tests/test_interview_tool_group.py` |

### A15 · Import & export

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `IX-01` | **CSV bulk import & export** | Workspace-scoped CSV import/export for the transferable artifact types, with strict value semantics. | `/api/v1/workspaces/{pk}/import/csv/`, `/api/v1/workspaces/{pk}/export/csv/` | — | `/import` | `backend/rest_api/tests/test_csv_import.py`, `backend/rest_api/tests/test_csv_export.py`, `backend/application/tests/test_import_service.py` |
| `IX-02` | **ReqIF 1.2 import & export** | Requirements-interchange round trip including requirements, test cases and ICDs. | `/api/v1/workspaces/{pk}/export/reqif/`, `/api/v1/workspaces/{pk}/import/reqif/` | — | `/data-transfer` | `backend/rest_api/tests/test_reqif_import.py`, `backend/rest_api/tests/test_reqif_export.py`, `backend/application/tests/test_reqif_export_service.py` |
| `IX-03` | **Snapshots & generic export** | Full workspace snapshot export/import, on-demand ZIP export with polling, and per-entity export. | `/api/v1/workspaces/{pk}/export/snapshot/`, `/api/v1/workspaces/{pk}/import/snapshot/`, `/api/v1/workspaces/{pk}/export/entity/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/status/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/download/` | — | `/data-transfer` | `backend/rest_api/tests/test_snapshot_endpoints.py`, `backend/rest_api/tests/test_generic_export.py`, `backend/application/tests/test_workspace_snapshot_service.py` |

### A16 · Administration & operations

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `OP-01` | **Backups & restore** | Admin-only artifact-level backup/restore with a captcha confirmation and an audit record. | `/api/v1/admin/backups/`, `/api/v1/admin/restore/` | `admin` (3) | `/system-settings` | `backend/admin_ops/tests/test_rest.py`, `backend/admin_ops/tests/test_checked_restore_p7.py`, `backend/mcp_server/tests/test_admin_tool_group.py` |
| `OP-02` | **System health, banners, themes & rate limits** | Infra snapshot, global/workspace banners, theme palettes and runtime-configurable throttles. | `/api/v1/admin/health/`, `/api/v1/admin/rate-limits/`, `/api/v1/admin/rate-limits/global/`, `/api/v1/admin/banners/global/`, `/api/v1/workspaces/{workspace_id}/banner/`, `/api/v1/admin/theme-palettes/`, `/api/v1/users/me/theme-preference/`, `/api/v1/system/theme-default/` | — | `/system-settings` | `backend/admin_ops/tests/test_health_rest.py`, `backend/admin_ops/tests/test_banner_rest.py`, `backend/admin_ops/tests/test_theme_palette_rest.py` |
| `OP-03` | **Users, workspaces & members** | Tenant user lifecycle, tenant-admin grants, workspace lifecycle and member role suspend/reactivate, plus the workspace governance reads and the lifecycle actions (`overview/`, `tree/`, `tiers/`, `locks/`, `preset/`, `clone/`, `close/`, `reactivate/`). | `/api/v1/users/`, `/api/v1/users/{pk}/activate/`, `/api/v1/users/{pk}/deactivate/`, `/api/v1/users/{pk}/tenant-admin/`, `/api/v1/workspaces/`, `/api/v1/workspaces/overview/`, `/api/v1/workspaces/{pk}/tree/`, `/api/v1/workspaces/{pk}/tiers/`, `/api/v1/workspaces/{pk}/locks/`, `/api/v1/workspaces/{pk}/preset/`, `/api/v1/workspaces/{pk}/clone/`, `/api/v1/workspaces/{pk}/close/`, `/api/v1/workspaces/{pk}/reactivate/`, `/api/v1/workspaces/{workspace_id}/members/`, `/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/`, `/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/` | `user` (9), `workspace` (16) | `/user-management`, `/settings` | `backend/rest_api/tests/test_user_management_views.py`, `backend/auth_tenancy/tests/test_workspace_members_mutations.py`, `backend/mcp_server/tests/test_users_tool_group.py` |
| `OP-04` | **SE metrics** | Registered metric catalog and the cached per-workspace computation with a volatility timeframe. | `/api/v1/metrics/`, `/api/v1/metrics/catalog/` | `metrics` (2) | `/metrics` | `backend/rest_api/tests/test_metrics_views.py`, `backend/se_metrics/tests/test_registry_1265.py`, `backend/mcp_server/tests/test_metrics_tool_group.py` |
| `OP-05` | **PDF report & allocation view** | Server-rendered PDF report for a workspace (`?layout=...`, reportlab) and the flat allocation view the connection view renders its cards from. | `/api/v1/workspaces/{pk}/reports/pdf/`, `/api/v1/workspaces/{pk}/allocation-view/` | — | `/connections` | `backend/rest_api/tests/test_pdf_report_endpoint.py`, `backend/application/tests/test_allocation_view.py`, `backend/rest_api/tests/test_page_size_semantics_2361.py` |

### A17 · Authentication & tenancy

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `AU-01` | **Login, MFA & session** | Cookie JWT login (two-step with TOTP), silent refresh, logout, password change and MFA enrolment. | `/api/v1/auth/login/`, `/api/v1/auth/login/mfa/`, `/api/v1/auth/logout/`, `/api/v1/auth/refresh/`, `/api/v1/auth/me/`, `/api/v1/auth/password/change/`, `/api/v1/auth/mfa/status/`, `/api/v1/auth/mfa/totp/enroll/`, `/api/v1/auth/mfa/totp/confirm/`, `/api/v1/auth/mfa/disable/`, `/api/v1/auth/mfa/recovery-codes/regenerate/` | — | `/profile` | `backend/rest_api/tests/test_auth_login.py`, `backend/rest_api/tests/test_mfa_views_1308.py`, `backend/rest_api/tests/test_auth_refresh.py` |
| `AU-02` | **API keys** | Per-agent API keys with workspace fence, granular scopes and tool-group curation. | `/api/v1/api-keys/` | — | `/user-management` | `backend/auth_tenancy/tests/test_api_key_rest.py`, `backend/rest_api/tests/test_api_key_tool_groups_rest.py`, `backend/auth_tenancy/tests/test_api_key_granular_scopes_865.py` |
| `AU-03` | **Tenancy & row-level security** | Thread-local tenant context with RLS on every tenant-scoped table and the accessible-workspace resolution. | `/api/v1/workspaces/` | — | — | `backend/persistence/tests/test_rls_coverage.py`, `backend/auth_tenancy/tests/test_tenant_context.py`, `backend/persistence/tests/test_tenant_isolation.py` |

### A18 · Clients & integrations

| ID | Function | What it does | REST | MCP group | UI route | Verified by |
|----|----------|--------------|------|-----------|----------|-------------|
| `CI-01` | **MCP transports & tool catalogue** | Streamable HTTP and SSE transports, stdio bridge, protocol negotiation and the tool-group catalogue. | — | `tool` (1) | — | `backend/mcp_server/tests/test_mcp_canonical_route_1292.py`, `backend/mcp_server/tests/test_streamable_http_session.py`, `backend/mcp_server/tests/test_introspection_tool_group.py` |
| `CI-02` | **Client installers** | One page per supported MCP client, rendered from one registry so the config artefacts cannot drift. | — | — | — | `clients/registry.yaml` (no test), `scripts/clients/render.py`, `scripts/tests/test_client_plugin_parity.py` |
| `CL-01` | **Android client** | Native Kotlin/Jetpack Compose second client on the same `/api/v1/` surface: quick capture into the suggestion inbox, multi-kind interviews with an offline turn queue, search, and an Android Automotive surface. | — | — | — | `android/README.md` (no test), `.github/workflows/android.yml` (no test), `android/settings.gradle.kts` (no test) |

## 5. Complete REST route inventory

Four derived sources: the router registrations (§5.1), the explicit `path()`
routes (§5.2), the patterns of URLconfs included into the REST namespace
(§5.3) and the `@action` decorators of the ViewSets (§5.4). Every route below
is mounted under `/api/v1/`.

### 5.1 Router collections

The `list`/`retrieve` column is read off the view classes: a registered
collection does not automatically offer a listing endpoint.

| Collection | ViewSet | Kind | `list` / `retrieve` |
|------------|---------|------|---------------------|
| `/api/v1/adrs/` | `AdrViewSet` | collection | `list`, `retrieve` |
| `/api/v1/api-keys/` | `ApiKeyViewSet` | collection | `list`, `retrieve` |
| `/api/v1/architecture/` | `ArchitectureElementViewSet` | collection | `list`, `retrieve` |
| `/api/v1/artifacts/` | `ArtifactViewSet` | collection | `list`, `retrieve` |
| `/api/v1/baselines/` | `BaselineViewSet` | collection | `list`, `retrieve` |
| `/api/v1/change-requests/` | `ChangeRequestViewSet` | collection | `list`, `retrieve` |
| `/api/v1/comments/` | `CommentViewSet` | collection | `list`, `retrieve` |
| `/api/v1/diagrams/` | `DiagramViewSet` | collection | `list`, `retrieve` |
| `/api/v1/documents/` | `DocumentViewSet` | collection | `list`, `retrieve` |
| `/api/v1/glossary/` | `GlossaryTermViewSet` | collection | `list`, `retrieve` |
| `/api/v1/goals/` | `GoalViewSet` | collection | `list`, `retrieve` |
| `/api/v1/groups/` | `GroupViewSet` | collection | `list` |
| `/api/v1/icds/` | `IcdViewSet` | collection | `list`, `retrieve` |
| `/api/v1/interviews/` | `InterviewViewSet` | collection | `list`, `retrieve` |
| `/api/v1/issues/` | `IssueViewSet` | collection | `list`, `retrieve` |
| `/api/v1/main-goals/` | `MainGoalViewSet` | collection | `list`, `retrieve` |
| `/api/v1/metrics/` | `MetricsViewSet` | collection | `list` |
| `/api/v1/milestones/` | `MilestoneViewSet` | collection | `list`, `retrieve` |
| `/api/v1/needs/` | `StakeholderNeedViewSet` | collection | `list`, `retrieve` |
| `/api/v1/notifications/` | `NotificationViewSet` | collection | `list`, `retrieve` |
| `/api/v1/requirements/` | `RequirementViewSet` | collection | `list`, `retrieve` |
| `/api/v1/risks/` | `RiskViewSet` | collection | `list`, `retrieve` |
| `/api/v1/search/` | `SearchViewSet` | collection | `list` |
| `/api/v1/test-cases/` | `TestCaseViewSet` | collection | `list`, `retrieve` |
| `/api/v1/test-plans/` | `TestPlanViewSet` | collection | `list`, `retrieve` |
| `/api/v1/test-runs/` | `TestRunViewSet` | collection | `list`, `retrieve` |
| `/api/v1/trace-links/` | `TraceLinkViewSet` | collection | `list`, `retrieve` |
| `/api/v1/traceability/` | `TraceabilityViewSet` | collection | *actions only* |
| `/api/v1/work-items/` | `WorkItemViewSet` | collection | `list`, `retrieve` |
| `/api/v1/workflows/` | `WorkflowDefinitionViewSet` | collection | `list`, `retrieve` |
| `/api/v1/workspaces/` | `WorkspaceViewSet` | collection | `list`, `retrieve` |
| `/api/v1/changerequests/` | `ChangeRequestViewSet` | legacy alias | `list`, `retrieve` |
| `/api/v1/maingoals/` | `MainGoalViewSet` | legacy alias | `list`, `retrieve` |
| `/api/v1/testcases/` | `TestCaseViewSet` | legacy alias | `list`, `retrieve` |
| `/api/v1/testruns/` | `TestRunViewSet` | legacy alias | `list`, `retrieve` |
| `/api/v1/tracelinks/` | `TraceLinkViewSet` | legacy alias | `list`, `retrieve` |

### 5.2 Explicitly declared routes

| Route | Handler |
|-------|---------|
| `/api/v1/admin/backups/` | `BackupListCreateView` |
| `/api/v1/admin/banners/global/` | `GlobalBannerView` |
| `/api/v1/admin/embeddings/align/` | `EmbeddingAlignView` |
| `/api/v1/admin/embeddings/reembed/` | `EmbeddingReembedView` |
| `/api/v1/admin/embeddings/status/` | `EmbeddingStatusView` |
| `/api/v1/admin/health/` | `SystemHealthView` |
| `/api/v1/admin/rate-limits/` | `RateLimitsView` |
| `/api/v1/admin/rate-limits/global/` | `GlobalRateLimitsView` |
| `/api/v1/admin/restore/` | `AdminRestoreView` |
| `/api/v1/admin/theme-palettes/` | `ThemePaletteListView` |
| `/api/v1/admin/theme-palettes/{key}/` | `ThemePaletteDetailView` |
| `/api/v1/admin/theme-palettes/{key}/export/` | `ThemePaletteExportView` |
| `/api/v1/allocations/` | `AllocationListView` |
| `/api/v1/architecture/{element_id}/release-impact/` | `ElementReleaseImpactView` |
| `/api/v1/architecture/{element_id}/release-status/{task_id}/` | `ElementReleaseStatusView` |
| `/api/v1/architecture/{element_id}/release/` | `ElementReleaseView` |
| `/api/v1/artifacts/{artifact_id}/comments/` | `ArtifactCommentsView` |
| `/api/v1/artifacts/{artifact_id}/memory/` | `ArtifactMemoryView` |
| `/api/v1/artifacts/{artifact_id}/memory/digest/` | `ArtifactMemoryDigestView` |
| `/api/v1/artifacts/{artifact_id}/summary/` | `ArtifactSummaryView` |
| `/api/v1/artifacts/bulk-transition/` | `ArtifactBulkTransitionView` |
| `/api/v1/artifacts/bulk-update/` | `ArtifactBulkUpdateView` |
| `/api/v1/artifacts/table/` | `TableQueryView` |
| `/api/v1/attribute-catalog/` | `AttributeCatalogListView` |
| `/api/v1/attribute-catalog/{entry_id}/` | `AttributeCatalogDetailView` |
| `/api/v1/attribute-catalog/{entry_id}/add-to-definition/` | `AttributeCatalogAddToDefinitionView` |
| `/api/v1/attribute-catalog/{entry_id}/deprecate/` | `AttributeCatalogDeprecateView` |
| `/api/v1/attribute-catalog/export/` | `AttributeCatalogExportView` |
| `/api/v1/attribute-catalog/import/` | `AttributeCatalogImportView` |
| `/api/v1/attribute-catalog/search/` | `AttributeCatalogSearchView` |
| `/api/v1/attribute-defaults/` | `AttributeDefaultsListView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/` | `AttributeDefaultsDetailView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/export/` | `AttributeDefaultsExportView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/import/` | `AttributeDefaultsImportView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/reorder/` | `AttributeDefaultsReorderView` |
| `/api/v1/attribute-migration/` | `AttributeMigrationApplyView` |
| `/api/v1/attribute-migration/apply/` | `AttributeMigrationApplyView` |
| `/api/v1/attribute-migration/plan/` | `AttributeMigrationPlanView` |
| `/api/v1/attribute-migration/runs/` | `AttributeMigrationRunListView` |
| `/api/v1/attribute-migration/runs/{run_id}/` | `AttributeMigrationRunDetailView` |
| `/api/v1/attribute-migration/runs/{run_id}/rollback/` | `AttributeMigrationRollbackView` |
| `/api/v1/attribute-schema/` | `AttributeSchemaView` |
| `/api/v1/audit/rules/` | `AuditRuleCatalogView` |
| `/api/v1/auth/login/` | `LoginView` |
| `/api/v1/auth/login/mfa/` | `LoginMfaView` |
| `/api/v1/auth/logout/` | `LogoutView` |
| `/api/v1/auth/me/` | `MeView` |
| `/api/v1/auth/mfa/disable/` | `MfaDisableView` |
| `/api/v1/auth/mfa/recovery-codes/regenerate/` | `MfaRecoveryCodesRegenerateView` |
| `/api/v1/auth/mfa/status/` | `MfaStatusView` |
| `/api/v1/auth/mfa/totp/confirm/` | `MfaConfirmView` |
| `/api/v1/auth/mfa/totp/enroll/` | `MfaEnrollView` |
| `/api/v1/auth/password/change/` | `PasswordChangeView` |
| `/api/v1/auth/refresh/` | `RefreshView` |
| `/api/v1/bundle-compression-status/{task_id}/` | `BundleCompressionStatusView` |
| `/api/v1/consistency-status/{task_id}/` | `ConsistencyStatusView` |
| `/api/v1/diagrams/{pk}/canvas-strokes/` | `CanvasStrokeView` |
| `/api/v1/diagrams/{pk}/mermaid-preview/` | `MermaidPreviewView` |
| `/api/v1/diagrams/{pk}/mermaid-source/` | `MermaidSourceView` |
| `/api/v1/filters/capabilities/` | `FilterCapabilitiesView` |
| `/api/v1/filters/dialects/` | `FilterDialectsView` |
| `/api/v1/filters/validate/` | `FilterValidateView` |
| `/api/v1/link-type-defaults/` | `LinkTypeDefaultsListView` |
| `/api/v1/link-type-defaults/{key}/` | `LinkTypeDefaultsDetailView` |
| `/api/v1/llm-settings/` | `LlmSettingsView` |
| `/api/v1/memory/entries/{entry_id}/` | `MemoryEntryDetailView` |
| `/api/v1/memory/entries/{entry_id}/promote/` | `MemoryEntryPromoteView` |
| `/api/v1/memory/me/` | `MemorySelfServiceView` |
| `/api/v1/memory/me/settings/` | `MemorySelfServiceSettingsView` |
| `/api/v1/memory/webhooks/{provider}/` | `MemoryProviderWebhookView` |
| `/api/v1/memory/webhooks/honcho/` | `HonchoWebhookView` |
| `/api/v1/permission-defaults/` | `GlobalPermissionDefinitionView` |
| `/api/v1/permission-defaults/enforcement/` | `EnforcementStatusView` |
| `/api/v1/permission-defaults/enforcement/flip/` | `EnforcementFlipView` |
| `/api/v1/permission-mismatches/` | `PermissionMismatchListView` |
| `/api/v1/preference-values/registry/` | `PreferenceRegistryView` |
| `/api/v1/prompt-templates/` | `PromptTemplateView` |
| `/api/v1/prompt-templates/reset/` | `PromptTemplateResetView` |
| `/api/v1/prompt-templates/slots/` | `PromptTemplateSlotListView` |
| `/api/v1/prompt-templates/slots/{name}/` | `PromptTemplateSlotDetailView` |
| `/api/v1/prompt-templates/slots/{name}/render-preview/` | `PromptTemplateSlotRenderPreviewView` |
| `/api/v1/prompt-templates/slots/{name}/review/` | `PromptTemplateSlotReviewView` |
| `/api/v1/prompt-templates/slots/{name}/validate/` | `PromptTemplateSlotValidateView` |
| `/api/v1/prompt-variables/` | `PromptVariableListView` |
| `/api/v1/prompt-variables/{name}/` | `PromptVariableDetailView` |
| `/api/v1/public/banners/login/` | `PublicLoginBannerView` |
| `/api/v1/requirements/{pk}/history/` | `RequirementHistoryView` |
| `/api/v1/requirements/{requirement_id}/release/` | `RequirementReleaseView` |
| `/api/v1/reviews/` | `ReviewsPendingView` |
| `/api/v1/reviews/pending/` | `ReviewsPendingAliasView` |
| `/api/v1/saved-views/` | `SavedViewCollectionView` |
| `/api/v1/saved-views/{pk}/` | `SavedViewDetailView` |
| `/api/v1/saved-views/{pk}/apply/` | `SavedViewApplyView` |
| `/api/v1/schema/` | `SpectacularAPIView` |
| `/api/v1/schema/swagger-ui/` | `SpectacularSwaggerView` |
| `/api/v1/suggestions/` | `SuggestionListView` |
| `/api/v1/suggestions/{suggestion_id}/accept/` | `SuggestionAcceptView` |
| `/api/v1/suggestions/{suggestion_id}/reject/` | `SuggestionRejectView` |
| `/api/v1/suggestions/capture/` | `SuggestionCaptureView` |
| `/api/v1/system/artifact-vector-settings/` | `SystemArtifactVectorSettingsView` |
| `/api/v1/system/artifact-vector-settings/reset/` | `SystemArtifactVectorSettingsResetView` |
| `/api/v1/system/create-form-config/` | `CreateFormConfigGlobalView` |
| `/api/v1/system/memory-settings/` | `SystemMemorySettingsView` |
| `/api/v1/system/memory-settings/reset/` | `SystemMemorySettingsResetView` |
| `/api/v1/system/memory/entries/` | `SystemMemoryEntriesListView` |
| `/api/v1/system/memory/entries/export/` | `SystemMemoryEntriesExportView` |
| `/api/v1/system/memory/projection/` | `SystemMemoryProjectionView` |
| `/api/v1/system/memory/workspaces/` | `SystemMemoryWorkspaceOverviewView` |
| `/api/v1/system/memory/workspaces/{workspace_id}/` | `SystemMemoryWorkspaceDeleteView` |
| `/api/v1/system/preference-values/` | `GlobalPreferenceLevelView` |
| `/api/v1/system/theme-default/` | `TenantThemeDefaultView` |
| `/api/v1/system/tree-display-config/` | `TreeDisplayConfigGlobalView` |
| `/api/v1/traceability/suggest-links-status/{task_id}/` | `TraceabilitySuggestLinksStatusView` |
| `/api/v1/users/` | `UserViewSet` |
| `/api/v1/users/{pk}/activate/` | `UserViewSet` |
| `/api/v1/users/{pk}/deactivate/` | `UserViewSet` |
| `/api/v1/users/{pk}/tenant-admin/` | `UserViewSet` |
| `/api/v1/users/me/create-form-config/` | `CreateFormConfigUserView` |
| `/api/v1/users/me/display-preferences/` | `DisplayPreferenceView` |
| `/api/v1/users/me/notification-preferences/` | `NotificationPreferenceView` |
| `/api/v1/users/me/preference-values/` | `UserPreferenceLevelView` |
| `/api/v1/users/me/preference-values/effective/` | `UserEffectivePreferenceView` |
| `/api/v1/users/me/preferences/` | `UserPreferenceView` |
| `/api/v1/users/me/table-view-state/` | `UserTableViewStateView` |
| `/api/v1/users/me/theme-preference/` | `UserThemePreferenceView` |
| `/api/v1/users/me/tree-display-config/` | `TreeDisplayConfigUserView` |
| `/api/v1/workflow-defaults/` | `GlobalWorkflowDefinitionListView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/` | `GlobalWorkflowDefinitionDetailView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/initialize/` | `GlobalWorkflowInitializeView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/states/` | `GlobalWorkflowStatesView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/states/{state_id}/` | `GlobalWorkflowStateDetailView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/transitions/` | `GlobalWorkflowTransitionsView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/transitions/{transition_id}/` | `GlobalWorkflowTransitionDetailView` |
| `/api/v1/workspaces/{pk}/export/csv/` | `CsvExportView` |
| `/api/v1/workspaces/{pk}/export/entity/` | `GenericEntityExportView` |
| `/api/v1/workspaces/{pk}/export/reqif/` | `ReqifExportView` |
| `/api/v1/workspaces/{pk}/export/snapshot/` | `SnapshotExportView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/` | `ZipSnapshotExportStartView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/download/` | `ZipSnapshotExportDownloadView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/status/` | `ZipSnapshotExportStatusView` |
| `/api/v1/workspaces/{pk}/import/csv/` | `CsvImportView` |
| `/api/v1/workspaces/{pk}/import/reqif/` | `ReqifImportView` |
| `/api/v1/workspaces/{pk}/import/snapshot/` | `SnapshotImportView` |
| `/api/v1/workspaces/{workspace_id}/architecture/decompose/` | `WorkspaceArchitectureDecomposeView` |
| `/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/` | `WorkspaceArchitectureDecomposeCommitView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/` | `WorkspaceAttributeDefinitionView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/export/` | `WorkspaceAttributeDefinitionExportView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/import/` | `WorkspaceAttributeDefinitionImportView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reorder/` | `WorkspaceAttributeDefinitionReorderView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reset/` | `WorkspaceAttributeDefinitionResetView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/usage/` | `AttributeUsageView` |
| `/api/v1/workspaces/{workspace_id}/audit/` | `WorkspaceAuditView` |
| `/api/v1/workspaces/{workspace_id}/audit/ai-review/` | `WorkspaceAuditAiReviewView` |
| `/api/v1/workspaces/{workspace_id}/audit/remediate/` | `WorkspaceAuditRemediateView` |
| `/api/v1/workspaces/{workspace_id}/audit/waivers/` | `WorkspaceAuditWaiverView` |
| `/api/v1/workspaces/{workspace_id}/banner/` | `WorkspaceBannerView` |
| `/api/v1/workspaces/{workspace_id}/context-graph-settings/` | `ContextGraphSettingsView` |
| `/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/` | `ContextGraphRebuildView` |
| `/api/v1/workspaces/{workspace_id}/create-form-config/` | `CreateFormConfigWorkspaceView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/` | `WorkspaceLinkTypeListView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/` | `WorkspaceLinkTypeDetailView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/reset/` | `WorkspaceLinkTypeResetView` |
| `/api/v1/workspaces/{workspace_id}/members/` | `WorkspaceMembersView` |
| `/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/` | `WorkspaceMemberRoleTransitionView` |
| `/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/` | `WorkspaceMemberRoleTransitionView` |
| `/api/v1/workspaces/{workspace_id}/memory-settings/` | `WorkspaceMemorySettingsView` |
| `/api/v1/workspaces/{workspace_id}/memory/ask/` | `WorkspaceMemoryAskView` |
| `/api/v1/workspaces/{workspace_id}/memory/digest/` | `WorkspaceMemoryDigestView` |
| `/api/v1/workspaces/{workspace_id}/memory/entries/` | `WorkspaceMemoryEntriesView` |
| `/api/v1/workspaces/{workspace_id}/memory/search/` | `WorkspaceMemorySearchView` |
| `/api/v1/workspaces/{workspace_id}/memory/sessions/{session_id}/summaries/` | `WorkspaceMemorySessionSummariesView` |
| `/api/v1/workspaces/{workspace_id}/permission-definition/` | `WorkspacePermissionDefinitionView` |
| `/api/v1/workspaces/{workspace_id}/permission-definition/reset/` | `WorkspacePermissionResetView` |
| `/api/v1/workspaces/{workspace_id}/permissions/` | `ItemPermissionViewSet` |
| `/api/v1/workspaces/{workspace_id}/preference-values/` | `WorkspacePreferenceLevelView` |
| `/api/v1/workspaces/{workspace_id}/preference-values/effective/` | `WorkspaceEffectivePreferenceView` |
| `/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/` | `QualityHistoryView` |
| `/api/v1/workspaces/{workspace_id}/quality/assess/` | `QualityAssessView` |
| `/api/v1/workspaces/{workspace_id}/review-policy/` | `ReviewPolicyView` |
| `/api/v1/workspaces/{workspace_id}/reviews/pending/` | `WorkspaceReviewsPendingView` |
| `/api/v1/workspaces/{workspace_id}/summaries/` | `WorkspaceSummaryListView` |
| `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/` | `WorkspaceSummaryDetailView` |
| `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/` | `WorkspaceSummaryRefreshView` |
| `/api/v1/workspaces/{workspace_id}/traceability/suggest-links/` | `WorkspaceTraceabilitySuggestLinksView` |
| `/api/v1/workspaces/{workspace_id}/tree-display-config/` | `TreeDisplayConfigWorkspaceView` |
| `/api/v1/workspaces/{workspace_pk}/baselines/` | `BaselineViewSet` |
| `/api/v1/workspaces/{workspace_pk}/needs/` | `StakeholderNeedViewSet` |

### 5.3 Included URLconfs

`include()` mounts a second URLconf below the same prefix; its patterns are
routes of their own and would otherwise be invisible. The router mount
`path("", include(router.urls))` is not listed here — its routes are §5.1.

- `/api/v1/baselines/` → `baseline.urls`:
  - `/api/v1/baselines/scope-preview/`

### 5.4 ViewSet `@action` routes

Derived from the decorators: `detail=True` inserts `{pk}/`, the `url_path`
becomes the final segment, and a ViewSet that inherits an action serves its
own copy. `Declared in` names the class that carries the decorator, so an
inherited route is recognisable. A route marked *(regex)* keeps a regular
expression in its path.

| Route | ViewSet | HTTP | Declared in |
|-------|---------|------|-------------|
| `/api/v1/adrs/derive-from-decision/` | `AdrViewSet` | `post` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/diff/` | `AdrViewSet` | `get` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/reactivate/` | `AdrViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/adrs/{pk}/supersede/` | `AdrViewSet` | `post` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/transitions/` | `AdrViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/adrs/{pk}/versions/` | `AdrViewSet` | `get` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/workflow-history/` | `AdrViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/architecture/{pk}/allocation-coverage/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/derive-risks/` | `ArchitectureElementViewSet` | `post` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/diff/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/reactivate/` | `ArchitectureElementViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/architecture/{pk}/requirement-bundle/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/transitions/` | `ArchitectureElementViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/architecture/{pk}/versions/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/workflow-history/` | `ArchitectureElementViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/artifacts/{pk}/baseline-membership/` | `ArtifactViewSet` | `get` | `ArtifactViewSet` |
| `/api/v1/artifacts/{pk}/move/` | `ArtifactViewSet` | `post` | `ArtifactViewSet` |
| `/api/v1/baselines/diff/` | `BaselineViewSet` | `get` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/purge/` | `BaselineViewSet` | `delete` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback-preview/` | `BaselineViewSet` | `get` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback-request/` | `BaselineViewSet` | `post` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback/` | `BaselineViewSet` | `post` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/tags/` | `BaselineViewSet` | `put` | `BaselineViewSet` |
| `/api/v1/change-requests/{pk}/analyze-impact/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-chains/(?P<chain_id>[^/.]+)/` *(regex)* | `ChangeRequestViewSet` | `patch` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-context/` | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/` | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/(?P<finding_id>[^/.]+)/` *(regex)* | `ChangeRequestViewSet` | `patch` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/(?P<finding_id>[^/.]+)/adopt/` *(regex)* | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-runs/(?P<run_id>[^/.]+)/` *(regex)* | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/reactivate/` | `ChangeRequestViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/change-requests/{pk}/transition/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/transitions/` | `ChangeRequestViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/change-requests/{pk}/waive-truncated-impact/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/workflow-history/` | `ChangeRequestViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/comments/{pk}/resolve/` | `CommentViewSet` | `post` | `CommentViewSet` |
| `/api/v1/diagrams/{pk}/diff/` | `DiagramViewSet` | `get` | `DiagramViewSet` |
| `/api/v1/diagrams/{pk}/reactivate/` | `DiagramViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/diagrams/{pk}/transitions/` | `DiagramViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/diagrams/{pk}/versions/` | `DiagramViewSet` | `get` | `DiagramViewSet` |
| `/api/v1/diagrams/{pk}/workflow-history/` | `DiagramViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/documents/projection-status/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/adopt/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/confirm-projection/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/diff/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/projection/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/reactivate/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/transitions/` | `DocumentViewSet` | `get,post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/versions/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/view/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/workflow-history/` | `DocumentViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/derive/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/insert/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/resolve/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/upgrade-to-head/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/diff/` | `GlossaryTermViewSet` | `get` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/reactivate/` | `GlossaryTermViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/{pk}/transitions/` | `GlossaryTermViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/{pk}/versions/` | `GlossaryTermViewSet` | `get` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/workflow-history/` | `GlossaryTermViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/goals/{pk}/diff/` | `GoalViewSet` | `get` | `GoalViewSet` |
| `/api/v1/goals/{pk}/outdate/` | `GoalViewSet` | `post` | `GoalViewSet` |
| `/api/v1/goals/{pk}/reactivate/` | `GoalViewSet` | `post` | `GoalViewSet` |
| `/api/v1/goals/{pk}/transitions/` | `GoalViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/goals/{pk}/versions/` | `GoalViewSet` | `get` | `GoalViewSet` |
| `/api/v1/goals/{pk}/workflow-history/` | `GoalViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/groups/{pk}/members/` | `GroupViewSet` | `get,post` | `GroupViewSet` |
| `/api/v1/groups/{pk}/members/move/` | `GroupViewSet` | `post` | `GroupViewSet` |
| `/api/v1/groups/{pk}/members/remove/` | `GroupViewSet` | `post` | `GroupViewSet` |
| `/api/v1/icds/{pk}/diff/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/parameters/` | `IcdViewSet` | `get,post` | `IcdViewSet` |
| `/api/v1/icds/{pk}/parameters/(?P<parameter_id>[0-9a-fA-F-]{36})/` *(regex)* | `IcdViewSet` | `patch,delete` | `IcdViewSet` |
| `/api/v1/icds/{pk}/reactivate/` | `IcdViewSet` | `post` | `IcdViewSet` |
| `/api/v1/icds/{pk}/similar/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/transitions/` | `IcdViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/icds/{pk}/versions/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/workflow-history/` | `IcdViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/interviews/by-artifact/(?P<artifact_id>[^/.]+)/` *(regex)* | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/abandon/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/answer/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/chat/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/formalize/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/grounding/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/propose/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/set_target/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/state/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/issues/{pk}/diff/` | `IssueViewSet` | `get` | `IssueViewSet` |
| `/api/v1/issues/{pk}/reactivate/` | `IssueViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/issues/{pk}/transitions/` | `IssueViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/issues/{pk}/versions/` | `IssueViewSet` | `get` | `IssueViewSet` |
| `/api/v1/issues/{pk}/workflow-history/` | `IssueViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/main-goals/current/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/generate/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/approve/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/diff/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/reactivate/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/transitions/` | `MainGoalViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/main-goals/{pk}/versions/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/workflow-history/` | `MainGoalViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/metrics/catalog/` | `MetricsViewSet` | `get` | `MetricsViewSet` |
| `/api/v1/milestones/{pk}/bind-baseline/` | `MilestoneViewSet` | `post` | `MilestoneViewSet` |
| `/api/v1/milestones/{pk}/record-audit/` | `MilestoneViewSet` | `post` | `MilestoneViewSet` |
| `/api/v1/needs/validation-coverage/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive-requirements/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive-requirements/accept/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/diff/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/reactivate/` | `StakeholderNeedViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/needs/{pk}/transitions/` | `StakeholderNeedViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/needs/{pk}/versions/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/workflow-history/` | `StakeholderNeedViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/notifications/mark-all-read/` | `NotificationViewSet` | `post` | `NotificationViewSet` |
| `/api/v1/notifications/{pk}/read/` | `NotificationViewSet` | `post` | `NotificationViewSet` |
| `/api/v1/requirements/coverage-report/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/similar/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/acceptance-criteria/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/acceptance-criteria/(?P<index>\d+)/` *(regex)* | `RequirementViewSet` | `get,patch` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/allocation/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/decompose-next-level/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/decompose-next-level/accept/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/derive-testcase/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/derive/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/diff/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/reactivate/` | `RequirementViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/requirements/{pk}/suggest-architecture/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/transitions/` | `RequirementViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/requirements/{pk}/versions/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/workflow-history/` | `RequirementViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/diff/` | `RiskViewSet` | `get` | `RiskViewSet` |
| `/api/v1/risks/{pk}/reactivate/` | `RiskViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/transitions/` | `RiskViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/versions/` | `RiskViewSet` | `get` | `RiskViewSet` |
| `/api/v1/risks/{pk}/workflow-history/` | `RiskViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/test-cases/{pk}/diff/` | `TestCaseViewSet` | `get` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/reactivate/` | `TestCaseViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-cases/{pk}/review/` | `TestCaseViewSet` | `post` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/transitions/` | `TestCaseViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-cases/{pk}/versions/` | `TestCaseViewSet` | `get` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/workflow-history/` | `TestCaseViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/reactivate/` | `TestPlanViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/transitions/` | `TestPlanViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/workflow-history/` | `TestPlanViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/test-runs/{pk}/close/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/complete/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/results/` | `TestRunViewSet` | `get,post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/results/bulk/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/trace-links/bulk/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/trace-links/cycles/` | `TraceLinkViewSet` | `get` | `TraceLinkViewSet` |
| `/api/v1/trace-links/impact/` | `TraceLinkViewSet` | `get` | `TraceLinkViewSet` |
| `/api/v1/trace-links/path/` | `TraceLinkViewSet` | `get` | `TraceLinkViewSet` |
| `/api/v1/trace-links/similar/` | `TraceLinkViewSet` | `get` | `TraceLinkViewSet` |
| `/api/v1/trace-links/{pk}/confirm/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/trace-links/{pk}/discard/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/traceability/cycles/` | `TraceabilityViewSet` | `get` | `TraceabilityViewSet` |
| `/api/v1/traceability/impact/` | `TraceabilityViewSet` | `get` | `TraceabilityViewSet` |
| `/api/v1/traceability/path/` | `TraceabilityViewSet` | `get` | `TraceabilityViewSet` |
| `/api/v1/traceability/resolve/` | `TraceabilityViewSet` | `get` | `TraceabilityViewSet` |
| `/api/v1/work-items/resume/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/diff/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/reactivate/` | `WorkItemViewSet` | `post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/transition/` | `WorkItemViewSet` | `post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/transitions/` | `WorkItemViewSet` | `get,post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/versions/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/workflow-history/` | `WorkItemViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/workflows/definition/` | `WorkflowDefinitionViewSet` | `get` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/initialize/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/reset/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/states/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/states/(?P<state_id>[^/]+)/` *(regex)* | `WorkflowDefinitionViewSet` | `patch,delete` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/transitions/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/transitions/(?P<transition_id>[^/]+)/` *(regex)* | `WorkflowDefinitionViewSet` | `patch,delete` | `WorkflowDefinitionViewSet` |
| `/api/v1/workspaces/overview/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/allocation-view/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/clone/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/close/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/delete/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/locks/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/preset/` | `WorkspaceViewSet` | `patch` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/reactivate/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/reports/pdf/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/tiers/` | `WorkspaceViewSet` | `get,put` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/tree/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |

## 6. Complete MCP tool inventory

Every tool in `docs/agent-templates/tool-manifest.json`, grouped by the prefix
before the first dot. Tools are called as `<prefix>.<tool>`.

| Group | Tools | Names |
|-------|------:|-------|
| `admin` | 3 | `admin.backup_create`, `admin.backup_list`, `admin.restore` |
| `adr` | 7 | `adr.create`, `adr.outdate`, `adr.query`, `adr.reactivate`, `adr.read`, `adr.supersede`, `adr.update` |
| `ai_derivation` | 6 | `ai_derivation.decompose_requirement_next_level`, `ai_derivation.derive_adr_from_decision`, `ai_derivation.derive_glossary_from_workspace`, `ai_derivation.derive_requirements_from_need`, `ai_derivation.derive_risks_from_architecture`, `ai_derivation.suggest_architecture_for_requirement` |
| `allocation` | 1 | `allocation.query` |
| `architecture` | 11 | `architecture.create`, `architecture.decompose`, `architecture.decompose_commit`, `architecture.delete`, `architecture.get`, `architecture.link`, `architecture.outdate`, `architecture.query`, `architecture.reactivate`, `architecture.release`, `architecture.update` |
| `artifact` | 14 | `artifact.bulk_transition`, `artifact.bulk_update`, `artifact.create`, `artifact.delete`, `artifact.diff`, `artifact.get_tree`, `artifact.history`, `artifact.move`, `artifact.search`, `artifact.summary`, `artifact.transition`, `artifact.transitions`, `artifact.update`, `artifact.versions` |
| `attribute_catalog` | 9 | `attribute_catalog.add_to_definition`, `attribute_catalog.create`, `attribute_catalog.deprecate`, `attribute_catalog.export`, `attribute_catalog.import`, `attribute_catalog.list`, `attribute_catalog.reorder`, `attribute_catalog.search`, `attribute_catalog.update` |
| `attribute_definition` | 13 | `attribute_definition.count_usages`, `attribute_definition.create`, `attribute_definition.create_workspace`, `attribute_definition.delete`, `attribute_definition.delete_workspace`, `attribute_definition.export`, `attribute_definition.export_workspace`, `attribute_definition.get`, `attribute_definition.import`, `attribute_definition.import_workspace`, `attribute_definition.list`, `attribute_definition.reset`, `attribute_definition.update` |
| `attribute_migration` | 6 | `attribute_migration.apply`, `attribute_migration.dry_run`, `attribute_migration.get_run`, `attribute_migration.list_runs`, `attribute_migration.plan`, `attribute_migration.rollback` |
| `audit` | 6 | `audit.ai_review`, `audit.query`, `audit.remediate`, `audit.se_audit`, `audit.waive_finding`, `audit.waivers` |
| `baseline` | 8 | `baseline.compare`, `baseline.create`, `baseline.get`, `baseline.list`, `baseline.rollback_apply`, `baseline.rollback_preview`, `baseline.rollback_request`, `baseline.set_tags` |
| `change_request` | 12 | `change_request.adopt_finding`, `change_request.analyze_impact`, `change_request.create`, `change_request.impact_context`, `change_request.impact_findings`, `change_request.impact_run`, `change_request.outdate`, `change_request.query`, `change_request.reactivate`, `change_request.read`, `change_request.submit_for_review`, `change_request.update` |
| `comment` | 4 | `comment.create`, `comment.delete`, `comment.list`, `comment.resolve` |
| `context` | 4 | `context.change_impact`, `context.query`, `context.related`, `context.test_coverage` |
| `create_form_definition` | 4 | `create_form_definition.export`, `create_form_definition.get`, `create_form_definition.import`, `create_form_definition.set` |
| `diagram` | 8 | `diagram.canvas_strokes`, `diagram.create`, `diagram.delete`, `diagram.get`, `diagram.outdate`, `diagram.query`, `diagram.reactivate`, `diagram.update` |
| `document` | 14 | `document.adopt`, `document.confirm_projection`, `document.create`, `document.delete`, `document.diff`, `document.outdate`, `document.project`, `document.projection_status`, `document.query`, `document.reactivate`, `document.read`, `document.transition`, `document.update`, `document.versions` |
| `events` | 2 | `events.dlq_list`, `events.dlq_replay` |
| `glossary` | 9 | `glossary.create`, `glossary.outdate`, `glossary.query`, `glossary.reactivate`, `glossary.read`, `glossary.reference_insert`, `glossary.reference_resolve`, `glossary.reference_upgrade_to_head`, `glossary.update` |
| `goal` | 9 | `goal.create`, `goal.create_version`, `goal.list_versions`, `goal.outdate`, `goal.query`, `goal.reactivate`, `goal.read`, `goal.transition`, `goal.update` |
| `group` | 6 | `group.add_member`, `group.create`, `group.list`, `group.members`, `group.move_member`, `group.remove_member` |
| `icd` | 10 | `icd.create`, `icd.delete`, `icd.outdate`, `icd.parameter_create`, `icd.parameter_delete`, `icd.parameter_update`, `icd.query`, `icd.reactivate`, `icd.read`, `icd.update` |
| `interview` | 11 | `interview.abandon`, `interview.answer`, `interview.chat`, `interview.formalize`, `interview.get`, `interview.get_state`, `interview.grounding_context`, `interview.list`, `interview.propose`, `interview.set_target`, `interview.start` |
| `issue` | 6 | `issue.create`, `issue.outdate`, `issue.query`, `issue.reactivate`, `issue.read`, `issue.update` |
| `link_type` | 6 | `link_type.create`, `link_type.delete`, `link_type.get`, `link_type.list`, `link_type.reset`, `link_type.update` |
| `main_goal` | 6 | `main_goal.approve`, `main_goal.create_manual`, `main_goal.generate`, `main_goal.list_versions`, `main_goal.query`, `main_goal.read` |
| `memory` | 16 | `memory.ask`, `memory.delete_workspace`, `memory.digest`, `memory.entry_update`, `memory.export`, `memory.forget`, `memory.get`, `memory.list`, `memory.overview`, `memory.projection`, `memory.promote`, `memory.query`, `memory.remember_interaction`, `memory.session_summaries`, `memory.settings`, `memory.write` |
| `metrics` | 2 | `metrics.catalog`, `metrics.get` |
| `milestone` | 7 | `milestone.bind_baseline`, `milestone.create`, `milestone.delete`, `milestone.get`, `milestone.list`, `milestone.record_audit`, `milestone.update` |
| `needs` | 10 | `needs.accept_derived_requirements`, `needs.create`, `needs.delete`, `needs.derive_requirements`, `needs.get_traces`, `needs.outdate`, `needs.query`, `needs.reactivate`, `needs.read`, `needs.update` |
| `permissions` | 4 | `permissions.check`, `permissions.list`, `permissions.revoke`, `permissions.set_rule` |
| `preference` | 4 | `preference.get`, `preference.registry`, `preference.set`, `preference.set_default` |
| `prompt_template` | 10 | `prompt_template.create`, `prompt_template.delete`, `prompt_template.get`, `prompt_template.list`, `prompt_template.render_preview`, `prompt_template.reset`, `prompt_template.review`, `prompt_template.slot_delete`, `prompt_template.update`, `prompt_template.validate` |
| `prompt_variable` | 4 | `prompt_variable.clear`, `prompt_variable.get`, `prompt_variable.list`, `prompt_variable.set` |
| `quality` | 2 | `quality.assess`, `quality.query` |
| `requirement` | 18 | `requirement.accept_decomposition`, `requirement.acceptance_criteria.check`, `requirement.acceptance_criteria.get`, `requirement.acceptance_criteria.set`, `requirement.check_consistency`, `requirement.check_consistency_status`, `requirement.create`, `requirement.decompose`, `requirement.delete`, `requirement.derive`, `requirement.get`, `requirement.outdate`, `requirement.query`, `requirement.reactivate`, `requirement.release`, `requirement.suggest_level`, `requirement.update`, `requirement.validate` |
| `requirement_bundle` | 3 | `requirement_bundle.attribute_schema`, `requirement_bundle.compression_status`, `requirement_bundle.export` |
| `review` | 4 | `review.approve`, `review.list_pending`, `review.reject`, `review.request_changes` |
| `risk` | 6 | `risk.create`, `risk.outdate`, `risk.query`, `risk.reactivate`, `risk.read`, `risk.update` |
| `saved_view` | 5 | `saved_view.apply`, `saved_view.create`, `saved_view.delete`, `saved_view.list`, `saved_view.update` |
| `suggestion` | 4 | `suggestion.accept`, `suggestion.capture`, `suggestion.list`, `suggestion.reject` |
| `summary` | 2 | `summary.get`, `summary.refresh` |
| `test` | 16 | `test.create`, `test.delete`, `test.derive_from_requirement`, `test.get`, `test.link`, `test.mark_reviewed`, `test.outdate`, `test.query`, `test.reactivate`, `test.run_complete`, `test.run_create`, `test.run_get`, `test.run_list`, `test.run_report_results`, `test.run_update`, `test.update` |
| `test_plan` | 6 | `test_plan.create`, `test_plan.outdate`, `test_plan.query`, `test_plan.reactivate`, `test_plan.read`, `test_plan.update` |
| `tool` | 1 | `tool.list_groups` |
| `traceability` | 9 | `traceability.bulk_create_link`, `traceability.coverage`, `traceability.create_link`, `traceability.delete_link`, `traceability.query`, `traceability.query_links`, `traceability.suggest_links`, `traceability.suggest_links_status`, `traceability.vcrm` |
| `tree_display_config` | 2 | `tree_display_config.get`, `tree_display_config.set` |
| `user` | 9 | `user.activate`, `user.assign_role`, `user.assign_tenant_admin`, `user.create`, `user.deactivate`, `user.list`, `user.reactivate_role`, `user.revoke_tenant_admin`, `user.suspend_role` |
| `work_item` | 11 | `work_item.checkpoint`, `work_item.create`, `work_item.delete`, `work_item.outdate`, `work_item.query`, `work_item.reactivate`, `work_item.read`, `work_item.resume`, `work_item.set_progress`, `work_item.transition`, `work_item.update` |
| `workflow_default` | 9 | `workflow_default.add_state`, `workflow_default.add_transition`, `workflow_default.delete_state`, `workflow_default.delete_transition`, `workflow_default.get`, `workflow_default.initialize`, `workflow_default.list`, `workflow_default.update_state`, `workflow_default.update_transition` |
| `workspace` | 16 | `workspace.clone`, `workspace.close`, `workspace.context_graph_settings`, `workspace.create`, `workspace.delete`, `workspace.get_context`, `workspace.get_preferences`, `workspace.list`, `workspace.llm_system_prompt`, `workspace.reactivate`, `workspace.rebuild_context_graph`, `workspace.resolve_references`, `workspace.set_preset`, `workspace.set_review_policy`, `workspace.set_tiers`, `workspace.update` |

## 7. Service & transport endpoints

Top-level URLconf (`backend/reqogniloom/urls.py`) — everything that is not
part of the `/api/v1/` REST surface. A `re_path` row is a regular-expression
route: `re_path ^api/v1/` is the JSON 404 for unclaimed API paths, which is
why it has to stay last in the URLconf.

| Endpoint | Handler |
|----------|---------|
| `/admin/` | `admin.site.urls` |
| `/api/openapi.json` | `CachedOpenApiJsonView` |
| `/api/schema` | `SpectacularAPIView` |
| `/api/schema/` | `SpectacularAPIView` |
| `/api/schema/redoc/` | `SpectacularRedocView` |
| `/api/schema/swagger-ui/` | `SpectacularSwaggerView` |
| `/api/v1/` | `include(rest_api.urls)` |
| `/api/v1/mcp/` | `include(mcp_server.urls)` |
| `/api/v1/version/` | `VersionView` |
| `/health` | `HealthAliasView` |
| `/health/` | `HealthAliasView` |
| `/health/live` | `HealthLivenessView` |
| `/health/live/` | `HealthLivenessView` |
| `/health/ready` | `HealthReadinessView` |
| `/health/ready/` | `HealthReadinessView` |
| `/mcp/` | `include(mcp_server.urls)` |
| `/openapi.json` | `CachedOpenApiJsonView` |
| `re_path ^api/v1/` | `api_not_found` |

## 8. Known gaps

Stated so that a missing row is never mistaken for a missing feature.

1. **`@action` routes are enumerated statically, with limits.** §5.4
   materialises 182 routes from 144 decorator sites, 41 of them declared in a base class. Inheritance is resolved over the
   classes of `backend/rest_api` only; an action inherited from a class
   outside that package would be missed. A `url_path` that itself contains a
   regex keeps its raw pattern. The authoritative runtime list stays the
   generated OpenAPI document: `GET /api/v1/schema/` (or `/openapi.json`),
   also available offline via `manage.py spectacular`.
2. **The `test` group covers two entities.** `TestCase` tools are named
   `test.*`; `TestRun` tools use a `run_` infix (`test.run_create`,
   `test.run_report_results`, ...). Both rows point at the same prefix.
3. **Search lives in the `artifact` group.** There is no `search.*` prefix;
   the tool is `artifact.search`.
4. **REST-only surfaces.** Import/export, authentication, notifications and
   most admin operations have no MCP counterpart by design; their rows show
   `—` in the MCP column rather than a guess.
5. **`/api/v1/mcp/` is a deprecated alias.** The canonical MCP path is `/mcp/`;
   the alias answers with `Deprecation`/`Sunset` headers.
6. **The route buckets are not the whole UI.** `/login` is a public route in
   the same shell file (excluded from the page count), `/*` is the
   authenticated wrapper around the route table, and a component the shell
   renders without a URL of its own (the global search overlay) is named in
   §4 as `Symbol` (`file`) instead of as a route.
7. **A test pointer is not a test result.** §4 names the file that covers a
   row; it does not claim the suite is green right now. A pointer that is not
   `*.py` cannot run at all and is marked "(no test)".
