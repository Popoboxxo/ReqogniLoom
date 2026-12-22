# Task 8 report: Workflow-Hook und Warn-Envelope

Status: DONE (not committed)

## Files changed

### Backend — workflow hook and rules
- `backend/workflow/services.py` — `TransitionHook`, `register_transition_hook(hook)`,
  `_run_transition_hook(...)`; hook invoked inside the existing transaction in
  `transition`, and inside a new `transaction.atomic()` in `outdate` / `reactivate`
  (outdate: `<workflow state> -> outdated`; reactivate: `outdated -> <workflow state>`;
  GlossaryTerm hook receives the real workflow state while the wire `new_state` stays `active`).
- `backend/application/apps.py` — registers `run_transition_rules` via
  `workflow.services.register_transition_hook`.
- `backend/application/reaction_rules/runner.py` — new `run_transition_rules(ctx, entity,
  item_type, from_state, to_state)` reusing `_store` (same persistence path for changes /
  `manual_overrides` / comments via `CommentService.create_system_comment`); `_store`
  records warnings into the envelope collector; records outcome warnings for write rules too.
- `backend/application/reaction_rules/envelope.py` (new) — per-request/tool-call warning
  ContextVar: `clear_warnings`, `record_warnings`, `take_warnings`, `attach_warnings`,
  `warning_payload`.
- `backend/application/artifact_field_names.py` (new) — leaf module holding
  `ARTIFACT_SYSTEM_FIELD_NAMES`; gateway re-exports it and `reaction_rules.writes` imports it
  from here (removes the `writes -> artifact_attribute_gateway` edge that pulled
  `reaction_rules.writes` into the R2S-009 import SCC).
- `backend/application/artifact_attribute_gateway.py` — imports the constant from the new leaf.
- `backend/application/reaction_rules/writes.py` — imports the constant from the new leaf.
- `backend/application/workflow_facade.py`, `document_service.py`, `work_item_service.py` —
  `RuleBlocked` is no longer flattened by the generic `except ValueError` branches (checked by
  `code == "RULE_BLOCKED"`, no engine import so the architecture gate stays green).
- `backend/application/bulk_update_service.py` — `_transition_error` maps `RuleBlocked` to
  per-entry `RULE_BLOCKED` with `details={"rule_name": ...}`.

### Backend — warning envelope + RULE_BLOCKED mapping
- `backend/rest_api/views_common.py` — `BaseEntityViewSet.initial` clears the warning bucket;
  `finalize_response` adds the additive top-level `warnings` key on 2xx POST/PUT/PATCH responses
  when non-empty (merges with the pre-existing duplicate-title `warnings` list).
- `backend/mcp_server/tools/base.py` — `BaseToolGroup.execute_tool` clears per call and adds
  `warnings` to successful dict `ToolResult.data` when non-empty (errors clear the bucket).
- `backend/mcp_server/tools/{review,cross_cutting,goals,requirements,tests,icd,generic,
  architecture,needs,diagram}.py` — `RuleBlocked` preserved through `ValidationError` /
  `ValueError` branches (`validation_error(exc)` / explicit ValidationError branch before
  `INVALID_STATE`).
- `backend/rest_api/icd_views.py` — ICD `destroy`/`reactivate` map `ValidationError`
  (incl. `RuleBlocked`) through `_service_error_response` instead of `_internal_error`.
- `backend/rest_api/diagram_views.py` — Diagram `destroy` maps `ValidationError` through
  `_service_error_response`.

### Backend — OpenAPI write-response serializers
- `backend/rest_api/serializers_write_envelope.py` (new) — `RuleWarningSerializer`,
  `write_response_serializer`, `transition_response_serializer` (dedicated class per write
  action; entity serializers untouched).
- `backend/rest_api/views_entity_core.py`, `views_governance.py`, `views_catalog.py`,
  `icd_views.py`, `diagram_views.py` — `@extend_schema` / `@extend_schema_view` declare
  `warnings` on create/update/transition/reactivate responses for all 16 artifact types; GET
  responses unchanged. `RuleWarning` component documented.
- `backend/rest_api/tests/fixtures/openapi_contract_snapshot.json` — regenerated: adds the new
  response component names and the truthful `409` response code on the transition routes.

### Frontend types
- `frontend/src/types/common.ts` — `RuleWarning`, `WriteWarnings`, `WriteResponse<T>`.
- Optional `warnings?: RuleWarning[]` on entity interfaces (`Requirement`, `StakeholderNeed`,
  `Adr`, `Goal`, `MainGoal`, `Risk`, `Issue`, `ArchitectureElement`, `TestCase`, `Document`,
  `GlossaryTerm`, `Diagram`, `WorkItem`) plus transition results in
  `frontend/src/types/workItems.ts`, `frontend/src/api/requirements.ts`,
  `frontend/src/api/workflow-transitions.ts` (`DocumentTransitionResult` inherits).

### Tests
- `backend/rest_api/tests/reaction_rules_write_paths.py` — `PENDING_TASKS` now empty;
  `WorkItemService.restore_work_item` moved to `CONNECTED` (Task 8), `_RESTORE` exception
  removed.
- `backend/rest_api/tests/reaction_rules_probes.py` — transition and reactivate cells/probes
  for every type × REST/MCP; `ContractEnv.transition_rule`; transition probe picks a non-gated
  target; reactivate probe handles Goal archive and lazy-initialised states; restore_work_item
  writer probe.
- `backend/rest_api/tests/test_reaction_rules_write_contract.py` — `reactivate` operation
  cells added; owner mapping; skip set updated (MainGoal reactivate); final
  `test_no_write_path_still_claims_its_task_is_pending` asserts `not PENDING_TASKS`.
- `backend/rest_api/tests/test_reaction_rules_warnings.py` (new, 13 tests) — transition warn in
  REST + MCP, block 400 / state unchanged / rollback (REST + MCP), outdate block rollback,
  reactivate warn, create/update warnings, clean write has no key, MCP write warnings, GET
  never has warnings, transition comment via system path, MCP review approve/reject and bulk
  transition `RULE_BLOCKED` mapping.
- `backend/rest_api/tests/test_schema_burndown_1388.py` — new test asserting `warnings`
  documented on every artifact create/update/transition/reactivate and absent on GET
  list/detail.

## Tests run

- `pytest rest_api/tests/test_reaction_rules_write_contract.py tests/test_architecture_contracts.py --reuse-db -q`
  → **254 passed, 7 skipped** (contract: 247 passed / 7 skipped; architecture contracts: 7 passed).
- Final combined affected batch (`test_reaction_rules_warnings.py`, `test_reaction_rules_writes.py`,
  `test_bulk_update_service*.py`, `test_reaction_engine.py`,
  `test_schema_burndown_1388.py`, `test_schema_completeness_1388.py`,
  `test_openapi_contract_snapshot.py`, `test_openapi.py`, `test_bulk_transition_view.py`,
  `test_bulk_transition_tool.py`) → **276 passed**.
- Earlier affected group (workflow outdate/reactivate, workflow facade, work_item/document
  services, MCP review/work_item/document/goal/cross_cutting/bulk transition, REST
  requirement/document/work_item/goal/bulk transition tests) → **479 passed**.
- MCP group (requirements/needs/architecture dispatch, icd/diagram/generic tool groups,
  openapi tests) → 286 run before snapshot regeneration: 284 passed, 2 snapshot failures; after
  fixture regeneration `test_openapi_contract_snapshot.py` → **3 passed**.
- Frontend: `prettier --check` on changed files clean; `eslint` on changed files clean;
  `vitest run src/api/workflow-transition-types.test.ts src/api/requirements-soft-delete.test.ts`
  → **11 passed**.
- `npm run typecheck` still reports pre-existing errors in
  `src/components/AllocationGraph/AllocationGraph.tsx` (`toArray`/implicit any on
  `NodeChange[]`) unrelated to these changes; no errors in changed files.

## Changed existing tests / fixtures
- `test_reaction_rules_write_contract.py`: added reactivate cells, updated expected skip set,
  added `PENDING_TASKS` empty assertion.
- `reaction_rules_write_paths.py`: removed Task 8 pending entry, moved
  `WorkItemService.restore_work_item` to connected.
- `backend/rest_api/tests/fixtures/openapi_contract_snapshot.json`: regenerated for the new
  write-response component schemas and the 409 on transition responses.

## Concerns / open items
- TDD order was only partly kept: the contract probe tests were written before the hook but
  the envelope tests were written after the core implementation and then tightened against
  failures (MCP review/bulk mapping caught real gaps).
- `warnings` on the pre-existing duplicate-title path of `RequirementViewSet.create` stays a
  `list[str]`; rule warnings are appended as `RuleWarning` objects to the same list. The
  OpenAPI schema documents `RuleWarning` items (legacy duplicate-title strings are not modelled
  as a union).
- Bulk transition REST/MCP per-item failures now report code `RULE_BLOCKED` with
  `details={"rule_name": ...}`; existing tests still pass, but this widens the documented
  per-entry code set (previously `VALIDATION_ERROR`).
- `BulkUpdateService._transition_error` docstring still mentions only the four original codes;
  the new RuleBlocked branch is documented inline there.
- No new migration was needed.
- Left untouched (pre-existing dirty): `dist/plugins/claude-code/reqogniloom/.mcp.json`,
  `backend/VERSION`.

## Fix round 1/1 (backend-reviewer: 4 Important, NO Critical — fixed only those)

### I1 — MainGoalViewSet.approve flattened RuleBlocked
- `backend/rest_api/views_governance.py`: `MainGoalViewSet.approve` now catches
  `(ValidationError, NotFoundError, PermissionDeniedError)` **before** the generic
  `ValueError` branch, so `RuleBlocked` reaches `_service_error_response` as HTTP 400
  `RULE_BLOCKED` with `details={"rule_name": ...}`.
- Regression test: `test_main_goal_approve_maps_rule_blocked` in
  `backend/rest_api/tests/test_reaction_rules_warnings.py`.

### I2 — IcdViewSet.reactivate OpenAPI response shape
- `backend/rest_api/icd_views.py`: both the class-level `@extend_schema_view(reactivate=...)`
  and the method decorator now use
  `write_response_serializer("IcdReactivateResponseSerializer", IcdDetailSerializer)`
  (flat ICD detail + optional `warnings`, not a transition envelope).
- `backend/rest_api/tests/test_schema_burndown_1388.py`: new
  `test_icd_reactivate_documents_icd_detail_and_warnings` asserts the ICD detail fields
  (`id`, `name`, `workspace_id`, `source_element_id`, `target_element_id`, `version`,
  `direction`, `status`) plus `warnings`, and that `previous_state` is absent.
- `backend/rest_api/tests/fixtures/openapi_contract_snapshot.json` regenerated.

### I3 — REST warning envelope centralized for all write views (APIViews + ViewSets)
- New `backend/rest_api/warning_middleware.py` (`WriteWarningEnvelopeMiddleware`):
  clears the reaction-rule warning bucket at the start of **every** request and drops
  leftovers in a `finally` backstop; `process_template_response` attaches the additive
  top-level `warnings` key to 2xx `dict` responses of POST/PUT/PATCH requests (ViewSets
  and plain `APIView`s alike, before DRF renders `Response.data`).
- Registered in `backend/reqogniloom/settings.py` `MIDDLEWARE` (after
  `MemoryInjectionLedgerMiddleware`), mirroring that established pattern.
- Removed the now-redundant `clear_warnings()`/`finalize_response()` override from
  `rest_api.views_common.BaseEntityViewSet` — one central owner instead of two.
- Added optional `warnings` to `BulkUpdateResponseSerializer`,
  `BulkTransitionResponseSerializer`, `ReleaseResultSerializer`,
  `RequirementReleaseResultSerializer`, `DecompositionCommitResultSerializer`; wrapped
  suggestion-accept and interview-formalize responses in dedicated warning-bearing
  serializers.
- Tests (`test_rest_bulk_update_and_bulk_transition_return_warnings`,
  `test_rest_release_returns_warnings`) assert a `warn` rule from the REST bulk-update,
  bulk-transition and requirement-release endpoints.

### I4 — OpenAPI documentation for special write actions
- Added dedicated write response serializers (`write_response_serializer` /
  dedicated receipt serializers) + `@extend_schema` on:
  - `GoalViewSet.outdate` (`GoalOutdateResponseSerializer` = Goal + warnings)
  - `MainGoalViewSet.approve` (`MainGoalApproveResponseSerializer`)
  - `MainGoalViewSet.generate` (`MainGoalGenerateResponseSerializer`)
  - `AdrViewSet.supersede` (`AdrSupersedeResponseSerializer`)
  - `ArtifactViewSet.create` / `partial_update`
    (`ArtifactCreateResponseSerializer` / `ArtifactUpdateResponseSerializer`)
  - `GlossaryTermViewSet.derive` 201 (`GlossaryDeriveWriteResponseSerializer`:
    `written`, `is_mock_fallback`, optional `failed`, `warnings`)
  - `AdrViewSet.derive_from_decision` 201 (`AdrDeriveWriteResponseSerializer`:
    `written`, `is_mock_fallback`, `warnings`)
- `test_schema_burndown_1388.py` now also covers every special write route from the
  finding (including bulk update/transition, release, decompose commit, suggestion
  accept, interview formalize) plus derive 201 responses.
- `openapi_contract_snapshot.json` regenerated.

### Fix-round test counts
- `test_reaction_rules_warnings.py`: **16 passed** (13 before + 3 new: MainGoal approve
  block, REST bulk/release warnings; total new tests 16).
- Affected REST/MCP/service group:
  `test_adr_views.py test_adr_viewset_rest.py test_artifact_viewset_rest.py
  test_bulk_transition_view.py test_bulk_update_api.py test_icd_views.py
  test_interview_views.py test_main_goal_views.py test_release_views.py
  test_suggestion_views.py test_ai_derivation_rest_parity_1358.py
  test_reaction_rules_warnings.py test_reaction_rules_writes.py`
  → **265 passed**.
- Schema group: `test_openapi_contract_snapshot.py test_schema_completeness_1388.py
  test_schema_burndown_1388.py` → **66 passed**.
- Contract + architecture + middleware tests:
  `test_reaction_rules_write_contract.py tests/test_architecture_contracts.py
  test_tenant_context_teardown.py reqogniloom/tests/test_cors_2339.py`
  → **268 passed, 7 skipped**.

### Fix-round concerns
- No migration. `warnings` on the duplicate-title Requirement create path remains the
  legacy `list[str]` merged with `RuleWarning` objects.
- Notice unrelated pre-existing `npm run typecheck` errors in `AllocationGraph.tsx`
  remain untouched; changed frontend files unchanged in this fix round.

## Fix round 2 — I5 (remaining rule-running write actions + derived schema gate)

### Changes
- `backend/rest_api/serializers_write_envelope.py` — new dedicated response shapes:
  `DerivedEntityReceiptSerializer`, `AcceptedDraftWriteResponseSerializer`
  (`created`, `count`, `proposal`, `warnings`), `RequirementDeriveWriteResponseSerializer`
  (`requirement`, `trace_link_ids`, `warnings`), `RiskDeriveWriteResponseSerializer`
  (`written`, `is_mock_fallback`, optional `failed`, `warnings`),
  `AcceptanceCriterionValueSerializer` + `RequirementAcceptanceCriterionWriteResponseSerializer`
  (`index`, `criterion`, `total`, `warnings`).
- `backend/rest_api/views_entity_core.py`:
  - `StakeholderNeedViewSet.derive_requirements_accept` (`POST /api/v1/needs/{id}/derive-requirements/accept/`)
    now documents 201 `AcceptedDraftWriteResponseSerializer` (previously fell back to the
    StakeholderNeed 200 schema).
  - `RequirementViewSet.decompose_next_level_accept` (`POST .../decompose-next-level/accept/`)
    201 uses `AcceptedDraftWriteResponseSerializer`.
  - `ArchitectureElementViewSet.derive_risks` (`POST .../derive-risks/`) 201 uses
    `RiskDeriveWriteResponseSerializer`; the 200 ephemeral preview stays warning-free.
  - `TestCaseViewSet.review` (`POST /api/v1/test-cases/{id}/review/` and alias
    `/testcases/{id}/review/`) 200 uses `_TEST_CASE_REVIEW_RESPONSE`
    (`TestCaseReviewResponseSerializer`).
  - `RequirementViewSet.acceptance_criteria_item` PATCH
    (`PATCH .../acceptance-criteria/{index}/`) 200 uses
    `RequirementAcceptanceCriterionWriteResponseSerializer`; GET schema untouched.
  - `RequirementViewSet.derive` (`POST /api/v1/requirements/{id}/derive/`, same class of
    rule-running write caught by the derived schema gate) 201 uses
    `RequirementDeriveWriteResponseSerializer`.
- `backend/rest_api/diagram_canvas_views.py` — write-only response variants
  `CanvasStrokeWriteResponseSerializer` (POST + PUT `/canvas-strokes/`) and
  `MermaidSourceWriteResponseSerializer` (PUT `/mermaid-source/`); GET keeps the
  read-only serializers without `warnings`.
- `backend/rest_api/tests/test_schema_burndown_1388.py`:
  - Removed the hand-written `_SPECIAL_WRITE_RESPONSES` allow-list.
  - New derived gate `test_every_rule_running_write_route_documents_warnings`: derives the
    REST write surface from the same parity sources as the contract test
    (`TOOL_REST_TWINS` + `REST_WRITE_ONLY_BY_DESIGN` + OPEN baseline), keeps routes on the
    rule item collections (+ generic `artifacts`) plus the cross-cutting artifact writers
    (`architecture.decompose_commit`, `interview.formalize`, `suggestion.accept`), and
    requires `warnings` on every body-bearing 2xx response except a fully commented negative
    classification (`_NON_RULE_WRITE_RESPONSES`: ephemeral previews, non-rule bookkeeping,
    405-by-design, async-queued release). Also asserts the negative list has no stale entries
    and the gate checked at least one response (no vacuous pass).
  - Added shape assertions for accept/decompose-accept/requirement-derive/risk-derive 201,
    review + acceptance-criterion PATCH, and canvas/mermaid write responses (write includes
    `warnings`, GET stays clean). Existing ICD reactivate (I2) test retained.
- `backend/rest_api/tests/fixtures/openapi_contract_snapshot.json` — regenerated.

### Tests (fresh)
- Target schema/warning/contract/architecture batch:
  `test_reaction_rules_warnings.py test_schema_burndown_1388.py
  test_schema_completeness_1388.py test_openapi_contract_snapshot.py
  test_reaction_rules_write_contract.py tests/test_architecture_contracts.py`
  → **343 passed, 7 skipped** (401s).
- `test_schema_burndown_1388.py` alone → **14 passed**.
- `test_openapi_contract_snapshot.py` → **3 passed**.

### Notes
- No migration; no production behaviour change beyond OpenAPI schemas (existing runtime
  middleware already attached `warnings` once rules warned).
- Uncommitted working tree remains on `feat/reaction-rules` (no commit, no push).

### I5-1 follow-up (tiny scoped fix, no commit)
- `backend/rest_api/serializers_governance.py` — new
  `DocumentAdoptWriteResponseSerializer` (`document` + optional `warnings`),
  matching the actual `{"document": ...}` response of `POST /api/v1/documents/{id}/adopt/`.
- `backend/rest_api/views_entity_core.py` — `DocumentViewSet.adopt` documents its 200 response
  with that serializer (runtime behavior unchanged; middleware already attaches warnings).
- `backend/rest_api/tests/test_schema_burndown_1388.py` — removed the
  `POST /api/v1/documents/{id}/adopt/` exclusion so the derived gate checks it; added
  `"maingoals": "main-goals"` to `_PATH_ALIASES`.
- `backend/rest_api/tests/fixtures/openapi_contract_snapshot.json` — regenerated (658 schemas).
- Affected tests rerun: `test_schema_burndown_1388.py`, `test_schema_completeness_1388.py`,
  `test_openapi_contract_snapshot.py`, `test_reaction_rules_warnings.py`,
  `test_reaction_rules_write_contract.py`, `tests/test_architecture_contracts.py`
  → **343 passed, 7 skipped** (5:34).
