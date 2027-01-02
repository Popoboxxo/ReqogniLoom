# MCP Surface Reference

The agent-facing catalogue of the native ReqogniLoom MCP server (`POST /mcp/`,
JSON-RPC 2.0). This document exists because the tool surface changed faster
than the prose describing it, and every drift cost a QA run
([#1085](https://github.com/Popoboxxo/ReqogniLoom/issues/1085),
[#1080](https://github.com/Popoboxxo/ReqogniLoom/issues/1080)).

**The machine-readable catalogue is authoritative.**
[`docs/agent-templates/tool-manifest.json`](../agent-templates/tool-manifest.json)
carries the full contract of every tool (name, prefix, read/write
classification, description, `inputSchema`). Regenerate it with
`python3 backend/manage.py export_tool_manifest`. The table below is the
human-readable summary of the same data, plus the facts the JSON cannot state
(which tools are deliberately absent, and which capabilities exist only here).

**Related:** [REST cross-cutting conventions](REST-CONVENTIONS.md) ·
generated OpenAPI at `GET /api/schema/` and `/api/schema/swagger-ui/` ·
[Feature Catalog](../FEATURE_CATALOG.md) (artifact types, function areas, every REST
route and every tool on this surface, each with the test file that verifies it)

---

## 1. Catalogue size

| Figure | Value |
|--------|-------|
| Tools | **385** |
| Tool-group prefixes | **52** |
| Version | `v1.9.0-beta.18` (`VERSION`, `1.9.0-beta.18`; vermessener Code-Checkout: `1.9.0-beta.18`, der `VERSION`-Datei-Stand dieses Checkouts) — the `workflow_default` group (`workflow_default.list`/`get` plus the seven graph mutations — the 50th prefix, P1.8/M-11: the tenant-wide workflow defaults on the same facade REST serves) was the newest tool-surface change at the `1.9.0-beta.18` cut; the three `prompt_template` validation stages ([#2264](https://github.com/Popoboxxo/ReqogniLoom/issues/2264)) and the five generic `artifact.*` lifecycle tools ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233)) came after it and are the current newest, preceded by the `saved_view` group (`saved_view.list`/`saved_view.apply`, the 49th prefix, slice 3 of the Tabellenansicht plan), which was preceded by the `tool` group (`tool.list_groups` — the 48th prefix, MCP-Modernisierung Phase D), which was preceded by `artifact.bulk_update` (R3.2) and `artifact.bulk_transition` ([#1872](https://github.com/Popoboxxo/ReqogniLoom/issues/1872)), neither adding a prefix; before them the `summary` group (`summary.get`/`summary.refresh` — the 47th prefix, issue [#1793](https://github.com/Popoboxxo/ReqogniLoom/issues/1793), S6) was the newest; before it the `allocation` group (`allocation.query` — the 45th prefix) and the `group` group (`group.create`/`list`/`members`/`add_member`/`remove_member`/`move_member` — the 46th prefix) are the newest tool-surface change; before them the `milestone` group (Plan B B6-T2 / #879: `milestone.create`/`get`/`list`/`update`/`bind_baseline`/`record_audit` — the 44th prefix) was the newest; before it the `work_item` group (Plan F F3-T6 / #1374: `work_item.create`/`read`/`query`/`update`/`transition`/`set_progress`/`checkpoint`/`resume` — the 43rd prefix) was the newest; before that the `document` group (Plan F F2-T6 / ADR-026: `document.create`/`read`/`query`/`update`/`transition`/`versions`/`diff`/`outdate`/`reactivate` — the 42nd prefix) was the newest; before that `memory.session_summaries` (Plan A T-A4-5) was the newest; before it the three baseline-rollback tools (`baseline.rollback_preview`/`rollback_request`/`rollback_apply`, Plan F F4.4) were; before them the baseline tag tool `baseline.set_tags` (Plan F F4.2) was; before it the Q1 three-level preference group `preference` (`preference.registry`/`preference.get`/`preference.set`/`preference.set_default`, Plan C T-C2-4) is the newest tool-surface change; before it the create-dialog form-definition group `create_form_definition` (`create_form_definition.get`/`create_form_definition.set`/`create_form_definition.export`/`create_form_definition.import`, [#1263](https://github.com/Popoboxxo/ReqogniLoom/issues/1263)); before that the navigation-tree configuration group `tree_display_config` (`tree_display_config.get`/`tree_display_config.set`, [#1257](https://github.com/Popoboxxo/ReqogniLoom/issues/1257)); before that the central statistics group `metrics` (`metrics.catalog`/`metrics.get`, [#1265](https://github.com/Popoboxxo/ReqogniLoom/issues/1265)); the ADR-019 WP3 `suggestion` group (`suggestion.list`/`suggestion.accept`/`suggestion.reject`) and `traceability.suggest_links` becoming a write tool preceded it; `interview.chat` ([#1164](https://github.com/Popoboxxo/ReqogniLoom/issues/1164)), `traceability.query_links` ([#1098](https://github.com/Popoboxxo/ReqogniLoom/issues/1098)), `main_goal.query` ([#1097](https://github.com/Popoboxxo/ReqogniLoom/issues/1097)) and `traceability.suggest_links_status` ([#1197](https://github.com/Popoboxxo/ReqogniLoom/issues/1197)) preceded them; `memory.ask` (REQ-192, [#1154](https://github.com/Popoboxxo/ReqogniLoom/issues/1154)) preceded those. The **259** figure on top of all of that adds the session-summaries read (`memory.session_summaries`, Plan A T-A4-5), the advisory quality-assessment group (`quality.assess`, `quality.query`, Plan B B5-T3, [#378](https://github.com/Popoboxxo/ReqogniLoom/issues/378)), the Q1 three-level preference group (`preference.registry`/`preference.get`/`preference.set`/`preference.set_default`, Plan C T-C2-4), the navigation-tree display configuration (`tree_display_config.get`, `tree_display_config.set`, [#1257](https://github.com/Popoboxxo/ReqogniLoom/issues/1257)), the central statistics tools (`metrics.catalog`, `metrics.get`, [#1265](https://github.com/Popoboxxo/ReqogniLoom/issues/1265)), the structured acceptance-criteria tools (`requirement.acceptance_criteria.get`/`set`/`check`, `requirement.suggest_level`, [#1288](https://github.com/Popoboxxo/ReqogniLoom/issues/1288)) the memory administration surface (`memory.admin`, [#1290](https://github.com/Popoboxxo/ReqogniLoom/issues/1290)/[#1301](https://github.com/Popoboxxo/ReqogniLoom/issues/1301)/[#1302](https://github.com/Popoboxxo/ReqogniLoom/issues/1302)) the baseline tag tool (`baseline.set_tags`, Plan F F4.2) and the additive-rollback trio (`baseline.rollback_preview`/`rollback_request`/`rollback_apply`, Plan F F4.4) |
| Measured at | the `1.9.0-beta.18` tool surface (code checkout `1.9.0-beta.18`) plus the `work_item` soft-delete pair (P2.8: `work_item.outdate`/`work_item.reactivate`, 2 tools, no new prefix), the `workflow_default` group (`workflow_default.list`/`get` plus the seven graph mutations, 9 tools, the 50th prefix, P1.8/M-11), the `saved_view` group (`saved_view.list`/`saved_view.apply`, 2 tools, the 49th prefix, slice 3 of the Tabellenansicht plan), the `tool` group (`tool.list_groups`, one tool, the 48th prefix, phase D of the modernisation plan), `artifact.bulk_transition` ([#1872](https://github.com/Popoboxxo/ReqogniLoom/issues/1872), one tool) and `artifact.bulk_update` (R3.2, one tool — neither adds a prefix), plus the `summary` group (`summary.get`/`summary.refresh`, 2 tools, the 47th prefix, issue [#1793](https://github.com/Popoboxxo/ReqogniLoom/issues/1793), S6), the `allocation` group (`allocation.query`, 1 tool, the 45th prefix) and the `group` group (`group.create`/`list`/`members`/`add_member`/`remove_member`/`move_member`, 6 tools, the 46th prefix), plus the `milestone` group (Plan B B6-T2 / #879, 6 tools, the 44th prefix), plus the `work_item` group (Plan F F3-T6 / #1374 plus the P2.8 soft-delete pair, 10 tools, the 43rd prefix), plus the `document` group (Plan F F2-T6 / ADR-026, 9 tools, the 42nd prefix), plus the create-dialog form-definition group (`create_form_definition.get`/`create_form_definition.set`/`create_form_definition.export`/`create_form_definition.import`, [#1263](https://github.com/Popoboxxo/ReqogniLoom/issues/1263)), the navigation-tree configuration group (`tree_display_config.get`/`tree_display_config.set`, [#1257](https://github.com/Popoboxxo/ReqogniLoom/issues/1257)), the central statistics group (`metrics.catalog`/`metrics.get`, [#1265](https://github.com/Popoboxxo/ReqogniLoom/issues/1265)): ADR-019 WP3 (`suggestion` group, `traceability.suggest_links` write), the structured acceptance-criteria field type (#1288) the memory administration surface (#1290/#1301/#1302), the baseline tag tool `baseline.set_tags` (Plan F F4.2), the additive-rollback trio (`baseline.rollback_preview`/`rollback_request`/`rollback_apply`, Plan F F4.4) the session-summaries read (`memory.session_summaries`, Plan A T-A4-5), plus the five generic `artifact.*` lifecycle tools ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233): `artifact.transitions`, `artifact.transition`, `artifact.history`, `artifact.versions`, `artifact.diff` — 5 tools, one of them a write, no new prefix) the workspace create/clone twins (`workspace.create`, `workspace.clone` — 2 write tools, no new prefix) `audit.remediate` (the Adopt path, one write tool, no new prefix) and `change_request.adopt_finding` (the change-impact adopt write, one tool, no new prefix), plus the #2233 wave-2 write-parity batch (22 new write capabilities, no new prefix: `document.confirm_projection`; `icd.outdate`/`icd.reactivate`/`icd.parameter_create`/`update`/`delete`; `test.run_update`; `comment.delete`; `milestone.delete`; `memory.entry_update`; `adr.supersede`; `prompt_template.reset`/`slot_delete`; `requirement.release`; `architecture.release`; `traceability.bulk_create_link`/`delete_link`; `diagram.canvas_strokes`; `artifact.create`/`update`/`delete`) |
| Source of truth | `docs/agent-templates/tool-manifest.json`, `tool_count` field |

History of the number, so a future reader can tell an intentional change from a
stale copy:

| Claim | Where it appeared | Verdict |
|-------|-------------------|---------|
| 172 tools / 30 groups | `docs/SYSTEMAUDIT_2026-09-02_GROB.md` (audit snapshot) | historical, left as an audit record |
| 212 / 35 | beta.13 documentation | wrong, never re-measured |
| 215 | a docs PR that copied the previous figure instead of measuring | wrong |
| 218 / 35 | measured on `v1.8.0-beta.16` @ `9eb2fc58` ([#1080](https://github.com/Popoboxxo/ReqogniLoom/issues/1080)) | correct for that commit |
| 219 / 35 | after `test.run_list` ([#1080](https://github.com/Popoboxxo/ReqogniLoom/issues/1080)) | correct until `memory.ask` |
| 220 / 35 | after `memory.ask` (REQ-192, [#1154](https://github.com/Popoboxxo/ReqogniLoom/issues/1154)) | correct until `interview.chat` / `traceability.query_links` |
| 222 / 35 | after `interview.chat` ([#1164](https://github.com/Popoboxxo/ReqogniLoom/issues/1164)) and `traceability.query_links` ([#1098](https://github.com/Popoboxxo/ReqogniLoom/issues/1098)) | correct until `main_goal.query` |
| 223 / 35 | after `main_goal.query` ([#1097](https://github.com/Popoboxxo/ReqogniLoom/issues/1097)) | correct until `traceability.suggest_links_status` |
| 224 / 35 | after `traceability.suggest_links_status` ([#1197](https://github.com/Popoboxxo/ReqogniLoom/issues/1197)) | correct until the ADR-019 `suggestion` group |
| 228 / 36 | after the ADR-019 WP3 `suggestion` group (`suggestion.list`, `suggestion.accept`, `suggestion.reject` — the 36th prefix) and `traceability.suggest_links` becoming **write** (it now persists a proposal + receipt, [#1155](https://github.com/Popoboxxo/ReqogniLoom/issues/1155)), and `workspace.resolve_references` ([#17](https://github.com/Popoboxxo/ReqogniLoom/issues/17)) | correct until the acceptance-criteria + memory-administration tools |
| **239 / 36** | after the structured acceptance-criteria field type (#1288: `requirement.acceptance_criteria.get`/`set`/`check`, `requirement.suggest_level`) and the memory administration surface (#1290/#1301/#1302: `memory.admin`) | superseded by the `metrics` group |
| **241 / 37** | after the central statistics group (`metrics.catalog`, `metrics.get` — the 37th prefix, [#1265](https://github.com/Popoboxxo/ReqogniLoom/issues/1265)) | correct until the navigation-tree configuration group |
| **244 / 38** | after the navigation-tree configuration group (`tree_display_config.get`, `tree_display_config.set`, [#1257](https://github.com/Popoboxxo/ReqogniLoom/issues/1257)) and the attribute reorder tool (`attribute_catalog.reorder`, feature [#1260](https://github.com/Popoboxxo/ReqogniLoom/issues/1260)), which moves one attribute inside/into a section — no new prefix | superseded by the create-dialog form-definition group |
| **248 / 39** | after the create-dialog form-definition group (`create_form_definition.get`/`create_form_definition.set`/`create_form_definition.export`/`create_form_definition.import`, feature [#1263](https://github.com/Popoboxxo/ReqogniLoom/issues/1263)) — the 39th prefix | superseded by the Q1 preference group |
| **252 / 40** | after the Q1 three-level preference group (`preference.registry`, `preference.get`, `preference.set`, `preference.set_default` — the 40th prefix, Plan C T-C2-4) | superseded by the quality-assessment group |
| **254 / 41** | after the advisory quality-assessment group (`quality.assess`, `quality.query` — the 41st prefix, Plan B B5-T3, [#378](https://github.com/Popoboxxo/ReqogniLoom/issues/378)) | correct until the baseline tag tool |
| **255 / 41** | after `baseline.set_tags` (Plan F F4.2) — metadata-only tag replacement on a baseline; no new prefix | correct until the rollback tools |
| **258 / 41** | after the additive-rollback trio (`baseline.rollback_preview`, `baseline.rollback_request`, `baseline.rollback_apply`, Plan F F4.4 / ADR-025) — plans, opens and executes a baseline rollback; no new prefix | superseded by the session-summaries read |
| **259 / 41** | after `memory.session_summaries` (Plan A T-A4-5) — reads one session's engine summaries; no new prefix | superseded by the `document` group |
| **268 / 42** | after the `document` group (Plan F F2-T6 / ADR-026: `document.create`/`read`/`query`/`update`/`transition`/`versions`/`diff`/`outdate`/`reactivate` — the 42nd prefix) | superseded by the `work_item` group |
| **276 / 43** | after the `work_item` group (Plan F F3-T6 / #1374: `work_item.create`/`read`/`query`/`update`/`transition`/`set_progress`/`checkpoint`/`resume` — the 43rd prefix) | superseded by the `milestone` group |
| **282 / 44** | after the `milestone` group (Plan B B6-T2 / #879: `milestone.create`/`get`/`list`/`update`/`bind_baseline`/`record_audit` — the 44th prefix) | superseded by `artifact.move` |
| **283 / 44** | after `artifact.move` — reparents and/or reorders a Requirement or ArchitectureElement; no new prefix | superseded by the `allocation` and `group` groups |
| **294 / 46** | after `artifact.summary` (issue [#1792](https://github.com/Popoboxxo/ReqogniLoom/issues/1792), S3) — an on-demand AI summary of one artifact plus its readable trace neighbours; the MCP twin of `GET /api/v1/artifacts/<artifact_id>/summary/`; no new prefix — superseding the **293 / 46** state of the `document.project`/`document.projection_status`/`document.adopt` pair (Phase G / #1374 S3) | superseded by the `summary` group |
| **296 / 47** | after the `summary` group (issue [#1793](https://github.com/Popoboxxo/ReqogniLoom/issues/1793), S6: `summary.get` reads the last stored per-scope AI summary, `summary.refresh` runs one scope now — the 47th prefix) | superseded by `artifact.bulk_update` |
| **297 / 47** | after `artifact.bulk_update` (R3.2 of the document-view plan: one transactional batch write for the editable document/table view, the MCP twin of `PATCH /api/v1/artifacts/bulk-update/`; no new prefix) | superseded by `artifact.bulk_transition` |
| **298 / 47** | after `artifact.bulk_transition` (slice 2 of the Tabellenansicht plan: one workflow state for many rows, each through the workspace's graph, partial success; the MCP twin of `POST /api/v1/artifacts/bulk-transition/`; no new prefix) | superseded by the `tool` group |
| **299 / 48** | after the `tool` group (`tool.list_groups` — always-visible catalogue introspection, MCP-Modernisierung Phase D, the 48th prefix; no other tool in that phase added a new prefix) | superseded by the `saved_view` group |
| **302 / 49** | after the `saved_view` group (slice 3 of the Tabellenansicht plan: `saved_view.list` lists a workspace's saved table views, `saved_view.apply` runs one server-side and returns its rows — a read-only pair, no write tool; the MCP twins of the saved-view REST endpoints) — the 49th prefix — plus #2016's `change_request.submit_for_review` (one write tool, no new prefix) | superseded by the `workflow_default` group |
| **311 / 50** | after the `workflow_default` group (P1.8/M-11: `workflow_default.list`/`get` plus the seven graph mutations — initialize, add/update/delete state, add/update/delete transition — the 50th prefix; the MCP twins of `/api/v1/workflow-defaults/`, rendering through the same `application.workflow_facade.global_graph_payload` helper the REST view delegates to) | superseded by the `work_item` soft-delete pair |
| **313 / 50** | after `work_item.outdate` and `work_item.reactivate` (P2.8: the WorkItem lifecycle is now complete on both transports — `DELETE /api/v1/work-items/{id}/` ↔ `work_item.outdate`, `POST /api/v1/work-items/{id}/reactivate/` ↔ `work_item.reactivate`; no new prefix). The same release renames the soft-delete audit parameter canonically to `change_reason` with `reason` as a deprecated alias (P1.10/M-14, see §7.2) | superseded by `suggestion.capture` |
| **314 / 50** | after `suggestion.capture` (ADR-032, plan P2/P3: "text in, suggestions out" — one stateless call turns a captured user message into open proposals, plus the `capture` key right; the MCP twin of `POST /api/v1/suggestions/capture/`; no new prefix) | superseded by the REQ-216 impact read tools |
| **317 / 50** | after the REQ-216 S2 impact read surface (`change_request.impact_context` / `change_request.impact_findings` / `change_request.impact_run` — three read-only tools, no new prefix; the MCP twins of the CR impact-context/detail REST routes) | superseded by the S4.9 analysis trigger |
| **318 / 50** | after `change_request.analyze_impact` (spec 2026-11-28 §4.6 / plan S4.9+S5.8+S7.8: the **write** trigger of the structured change-impact analysis — one tool, no new prefix; the MCP twin of `POST /api/v1/change-requests/{id}/analyze-impact/`, with the policy as a ceiling, `force` restricted to approver/admin at 1/CR/hour and a workspace-scoped daily budget) | superseded by the prompt-validation stages |
| **321 / 50** | after the three prompt-validation stages of issue [#2264](https://github.com/Popoboxxo/ReqogniLoom/issues/2264) (`prompt_template.validate`, `prompt_template.render_preview`, `prompt_template.review` — three read-only tools on the existing `prompt_template` prefix; the MCP twins of `POST /api/v1/prompt-templates/slots/<name>/validate|render-preview|review/`) | superseded by the #2233 lifecycle tools |
| **326 / 50** | after the generic `artifact.*` lifecycle tools of issue [#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233) (`artifact.transitions`, `artifact.transition`, `artifact.history`, `artifact.versions`, `artifact.diff` — four read tools plus one write tool on the existing `artifact` prefix; the MCP twins of the per-entity `…/{id}/transitions/`, `…/{id}/workflow-history/`, `…/{id}/versions/` and `…/{id}/diff/` REST routes, plus the requirement audit trail `/requirements/{id}/history/`) | superseded by the workspace create/clone twins |
| **328 / 50** | after the `workspace.create` and `workspace.clone` twins of the workspace lifecycle (issue [#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233) follow-up: `workspace.create` is the MCP twin of `POST /api/v1/workspaces/`, `workspace.clone` of `POST /api/v1/workspaces/{pk}/clone/` — one write tool each on the existing `workspace` prefix, no new prefix; both go through `WorkspaceService.create_workspace`/`clone_workspace`, so the REST role gate (Editor or above) is the same) | superseded by `audit.remediate` |
| **329 / 50** | after `audit.remediate` (issue [#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233) follow-up: the **write** Adopt path — apply the automatic remediation for one SE-Auditor finding and re-audit it; the MCP twin of `POST /api/v1/workspaces/{workspace_id}/audit/remediate/`, gated at Editor+ like REST and deliberately not a governance tool; no new prefix) | superseded by `change_request.adopt_finding` |
| 330 / 50 | after `change_request.adopt_finding` (issue [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214), spec 2026-11-28 §4.6 / AC-27 narrowed: the one human-facing change-impact write that needs **no** human session — Editor+ via `_assert_write`; the MCP twin of `POST /api/v1/change-requests/{id}/impact-findings/{finding_id}/adopt/`, idempotent, `CONFLICT` on a contradicting row, `CHANGE_SET_FROZEN` after `submitted`; no new prefix) | superseded by the glossary reference tools |
| 333 / 50 | after the three glossary reference-maintenance tools of issue [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214): `glossary.reference_resolve` and `glossary.reference_upgrade_to_head` (reads — the service only SELECTs and the bulk upgrade rewrites the *returned* text) plus `glossary.reference_insert` (write — it creates the usage `TraceLink`). The MCP twins of `POST /api/v1/glossary/references/resolve/`, `.../insert/` and `.../upgrade-to-head/`, all three on the existing `glossary` prefix (shared with the generic CRUD group via prefix fallthrough, the `AdminToolGroup` mechanism for `workspace.*`), no new prefix | superseded by the saved_view write tools |
| **336 / 50** | after the three saved-view write tools of issue [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214): `saved_view.create`, `saved_view.update` and `saved_view.delete`, the MCP twins of `POST /api/v1/saved-views/` and `PATCH`/`DELETE /api/v1/saved-views/{id}/` (owner or workspace admin; a stale `expected_version` is `CONFLICT`, another user's private view is `NOT_FOUND`, a view of another workspace is `NOT_FOUND` when the call names it). All three require `workspace_id`, so the dispatcher narrows the caller's roles to it; no new prefix | superseded by the #2233 wave-2 write tools |
| **358 / 50** | after the #2233 wave-2 REST⇄MCP write parity batch (22 new write capabilities, no new prefix): `document.confirm_projection` (split out of the READ-classified `document.projection_status`, which no longer accepts `confirm`), the five ICD tools (`icd.outdate`, `icd.reactivate`, `icd.parameter_create`/`update`/`delete`), `test.run_update`, `comment.delete`, `milestone.delete`, `memory.entry_update`, `adr.supersede`, `prompt_template.reset`/`slot_delete` (with the previously declared but unpublished `prompt_template.delete` now live as its alias), `requirement.release`, `architecture.release`, `traceability.bulk_create_link`/`delete_link`, `diagram.canvas_strokes`, and the generic `artifact.create`/`update`/`delete`. All are MAPPED to their REST twins; `DELETE /api/v1/test-runs/{id}/` (and its `testruns` alias) is declared REST-only by design because the route is a 405 immutable-audit stub | superseded by the #2214 wave-3 batch |
| **366 / 50** | after the #2214 wave-3 REST⇄MCP write parity batch (8 new write capabilities, no new prefix): the six workspace-configuration writes (`workspace.update`, `workspace.set_preset`, `workspace.set_tiers`, `workspace.set_review_policy`, `workspace.context_graph_settings`, `workspace.rebuild_context_graph` — the MCP twins of `PATCH /api/v1/workspaces/{id}/`, `PATCH …/preset/`, `PUT …/tiers/`, `PUT …/review-policy/` and `PUT`/`POST …/context-graph-settings/[[rebuild/]]`, all ADMIN tier) and the two accept halves of the AI previews (`needs.accept_derived_requirements`, `requirement.accept_decomposition` — the MCP twins of `POST /api/v1/needs/{id}/derive-requirements/accept/` and `POST /api/v1/requirements/{id}/decompose-next-level/accept/`, both content writes; no server-side human gate exists on either route, and `ai_derivation.*` already reached the same persisted state, so hiding them would have been theatre). The same wave emptied the write-side OPEN bucket: 7 pure refusals were unpublished from the schema instead of documented, and 11 operations were recorded REST-only by design (8 read capabilities behind a POST/PUT verb plus the three baseline routes — two refusal stubs and the irreversible admin purge) | superseded by the `test_plan` group |
| **375 / 51** | after the `test_plan` group (issue [#2329](https://github.com/Popoboxxo/ReqogniLoom/issues/2329): the test-strategy artifact's CRUD tools `test_plan.create`, `test_plan.read`, `test_plan.query`, `test_plan.update`, `test_plan.outdate`, `test_plan.reactivate` — the 51st prefix; the MCP twins of `/api/v1/test-plans/` and its detail actions) and AUD-043 (the duplicate `{prefix}.delete` spellings of `adr`/`change_request`/`glossary`/`goal`/`issue`/`risk` and `test_plan` are retired in favour of `{prefix}.outdate`: 382 -> 375) | superseded by the interview workflow tools |
| **377 / 51** | after the interview workflow tools (issue [#2592](https://github.com/Popoboxxo/ReqogniLoom/issues/2592): `interview.transitions` and `interview.transition` — the generic read/write pair every workflow-tracked type has, on the existing `interview` prefix; the MCP twins of `GET`/`POST /api/v1/interviews/{id}/transitions/`, delegating to the same `WorkflowFacade` the per-entity routes use, so the role/change-reason/signature gates cannot drift; no new prefix) | superseded by the reaction-rule read tools |
| **379 / 52** | after the read-only `reaction_rule` group (SPEC-reaction-rules 6.7 / REQ-L2-MC-022: `reaction_rule.list` and `reaction_rule.get`, the MCP twins of `GET /api/v1/reaction-rules/` and `GET /api/v1/reaction-rules/{rule_id}/`; writes stay REST-only in v1, so no write tool) | superseded by `risk.reset_override` |
| **381 / 52** | after `risk.reset_override` ([#2632](https://github.com/Popoboxxo/ReqogniLoom/issues/2632): the MCP twin of `POST /api/v1/risks/{id}/reset-override/`, one write tool on the existing `risk` prefix; clears one manual automation override and recomputes the value through the reaction rule) | superseded by #2740/#2751 |
| **385 / 52** | after #2740 `artifact.find_similar` and the #2751 memory ops-console tools (`memory.derivation_health`, `memory.retry_derivation`, `memory.reconcile_artifact_index`) — four new tools on existing prefixes | **current** |

### How to re-derive the number

Do not copy a number from prose. Measure it, and record the version and the
commit alongside the result.

**Live, against a running instance** (needs a `reqlo_*` API key whose user has
write + governance capability — a Viewer key legitimately sees fewer tools,
because `tools/list` hides what the caller may not execute):

```bash
curl -s -X POST "$MCP_URL" \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $KEY" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
| python3 -c '
import sys, json
tools = json.load(sys.stdin)["result"]["tools"]
groups = {}
for t in tools:
    groups.setdefault(t["name"].split(".", 1)[0], []).append(t["name"])
print(len(tools), "tools /", len(groups), "groups")
for g in sorted(groups):
    print(f"{g} {len(groups[g])}")
'
```

**Offline, from the registry** — no key, no server, no database. This is the
form the CI guard uses:

```bash
cd backend && python3 manage.py export_tool_manifest --out /tmp/tool-manifest.json
python3 -c '
import json
m = json.load(open("/tmp/tool-manifest.json"))
groups = {}
for t in m["tools"]:
    groups.setdefault(t["name"].split(".", 1)[0], []).append(t["name"])
print(m["tool_count"], "tools /", len(groups), "groups")
'
```

Both forms must agree. Three guards keep them that way, so the number in this
document cannot silently rot:

| Guard | What it pins |
|-------|--------------|
| `backend/mcp_server/tests/test_tool_manifest_drift.py` | committed manifest ↔ live registry, field by field (`is_write`, `prefix`, `description`, `inputSchema`, `tool_count`) |
| `backend/mcp_server/tests/test_entity_surface_parity.py` | the documented tool-count figure (committed `tool_count` == live registry count), and that every REST-exposed entity is readable over MCP |
| `backend/mcp_server/tests/test_export_tool_manifest.py` | the manifest's own shape invariants |

If you add or remove a tool, run all three; if the count moves, update the
table in §1 and §2 **in the same change**, with the new version and commit.

---

## 2. Tool groups

52 prefixes, 385 tools. Tools are called as `<prefix>.<tool_name>`.

| Group | Tools | Names |
|-------|------:|-------|
| `admin` | 3 | `admin.backup_create`, `admin.backup_list`, `admin.restore` |
| `adr` | 7 | `adr.create`, `adr.outdate`, `adr.query`, `adr.reactivate`, `adr.read`, `adr.supersede`, `adr.update` |
| `ai_derivation` | 6 | `ai_derivation.decompose_requirement_next_level`, `ai_derivation.derive_adr_from_decision`, `ai_derivation.derive_glossary_from_workspace`, `ai_derivation.derive_requirements_from_need`, `ai_derivation.derive_risks_from_architecture`, `ai_derivation.suggest_architecture_for_requirement` |
| `allocation` | 1 | `allocation.query` |
| `architecture` | 11 | `architecture.create`, `architecture.decompose`, `architecture.decompose_commit`, `architecture.delete`, `architecture.get`, `architecture.link`, `architecture.outdate`, `architecture.query`, `architecture.reactivate`, `architecture.release`, `architecture.update` |
| `artifact` | 15 | `artifact.bulk_transition`, `artifact.bulk_update`, `artifact.create`, `artifact.delete`, `artifact.diff`, `artifact.find_similar`, `artifact.get_tree`, `artifact.history`, `artifact.move`, `artifact.search`, `artifact.summary`, `artifact.transition`, `artifact.transitions`, `artifact.update`, `artifact.versions` |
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
| `interview` | 13 | `interview.abandon`, `interview.answer`, `interview.chat`, `interview.formalize`, `interview.get`, `interview.get_state`, `interview.grounding_context`, `interview.list`, `interview.propose`, `interview.set_target`, `interview.start`, `interview.transition`, `interview.transitions` |
| `issue` | 6 | `issue.create`, `issue.outdate`, `issue.query`, `issue.reactivate`, `issue.read`, `issue.update` |
| `link_type` | 6 | `link_type.create`, `link_type.delete`, `link_type.get`, `link_type.list`, `link_type.reset`, `link_type.update` |
| `main_goal` | 6 | `main_goal.approve`, `main_goal.create_manual`, `main_goal.generate`, `main_goal.list_versions`, `main_goal.query`, `main_goal.read` |
| `memory` | 20 | `memory.ask`, `memory.delete_workspace`, `memory.derivation_health`, `memory.digest`, `memory.entry_update`, `memory.evidence_ask`, `memory.export`, `memory.forget`, `memory.get`, `memory.list`, `memory.overview`, `memory.projection`, `memory.promote`, `memory.query`, `memory.reconcile_artifact_index`, `memory.remember_interaction`, `memory.retry_derivation`, `memory.session_summaries`, `memory.settings`, `memory.write` |
| `metrics` | 2 | `metrics.catalog`, `metrics.get` |
| `milestone` | 7 | `milestone.bind_baseline`, `milestone.create`, `milestone.delete`, `milestone.get`, `milestone.list`, `milestone.record_audit`, `milestone.update` |
| `needs` | 10 | `needs.accept_derived_requirements`, `needs.create`, `needs.delete`, `needs.derive_requirements`, `needs.get_traces`, `needs.outdate`, `needs.query`, `needs.reactivate`, `needs.read`, `needs.update` |
| `permissions` | 4 | `permissions.check`, `permissions.list`, `permissions.revoke`, `permissions.set_rule` |
| `preference` | 4 | `preference.get`, `preference.registry`, `preference.set`, `preference.set_default` |
| `prompt_template` | 10 | `prompt_template.create`, `prompt_template.delete`, `prompt_template.get`, `prompt_template.list`, `prompt_template.render_preview`, `prompt_template.reset`, `prompt_template.review`, `prompt_template.slot_delete`, `prompt_template.update`, `prompt_template.validate` |
| `prompt_variable` | 4 | `prompt_variable.clear`, `prompt_variable.get`, `prompt_variable.list`, `prompt_variable.set` |
| `quality` | 2 | `quality.assess`, `quality.query` |
| `reaction_rule` | 2 | `reaction_rule.get`, `reaction_rule.list` |
| `requirement` | 18 | `requirement.accept_decomposition`, `requirement.acceptance_criteria.check`, `requirement.acceptance_criteria.get`, `requirement.acceptance_criteria.set`, `requirement.check_consistency`, `requirement.check_consistency_status`, `requirement.create`, `requirement.decompose`, `requirement.delete`, `requirement.derive`, `requirement.get`, `requirement.outdate`, `requirement.query`, `requirement.reactivate`, `requirement.release`, `requirement.suggest_level`, `requirement.update`, `requirement.validate` |
| `requirement_bundle` | 3 | `requirement_bundle.attribute_schema`, `requirement_bundle.compression_status`, `requirement_bundle.export` |
| `review` | 4 | `review.approve`, `review.list_pending`, `review.reject`, `review.request_changes` |
| `risk` | 7 | `risk.create`, `risk.outdate`, `risk.query`, `risk.reactivate`, `risk.read`, `risk.reset_override`, `risk.update` |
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

### The `requirement_bundle` group (REST parity lives on the architecture route)

`requirement_bundle.export` is the MCP twin of
`GET /api/v1/architecture/{element_id}/requirement-bundle/` — the bundle is scoped to an
architecture element subtree, so there is deliberately no standalone
`/api/v1/requirement-bundles/` resource (a probe against it answers 404, #2491).
`requirement_bundle.compression_status` polls
`GET /api/v1/bundle-compression-status/{task_id}/`, and
`requirement_bundle.attribute_schema` mirrors `GET /api/v1/attribute-schema/`.
Coverage matrices that only probe REST should read these three routes, not a
`requirement-bundles` collection.

### The `workflow_default` group (tenant-wide workflow defaults, P1.8/M-11)

The MCP twin of the REST `/api/v1/workflow-defaults/` surface. Nine tools over
`application.workflow_facade.WorkflowFacade` — the *same* Layer-2 facade the
REST views call — and every one of them is **tenant-wide administration**, not a
workspace resource: a global default is keyed by `(tenant, item_type, preset)`
and is the template every non-customized workspace definition of that preset
inherits, so a mutation propagates into all of them.

| Tool | Kind | Mirrors |
|------|------|---------|
| `workflow_default.list` | read | `GET /api/v1/workflow-defaults/` (optional `item_type`/`preset` filters) |
| `workflow_default.get` | read | `GET /api/v1/workflow-defaults/{item_type}/{preset}/` |
| `workflow_default.initialize` | write | `POST …/initialize/` |
| `workflow_default.add_state` | write | `POST …/states/` |
| `workflow_default.update_state` | write | `PATCH …/states/{state}/` (rename and/or `freeze_on_enter`) |
| `workflow_default.delete_state` | write | `DELETE …/states/{state}/` |
| `workflow_default.add_transition` | write | `POST …/transitions/` |
| `workflow_default.update_transition` | write | `PATCH …/transitions/{from}__{to}/` |
| `workflow_default.delete_transition` | write | `DELETE …/transitions/{from}__{to}/` |

* **Admin only.** Every handler re-asserts `auth_context.has_role("admin")` and
  answers `PERMISSION_DENIED` otherwise — the same gate as REST's
  `_require_admin`. The whole namespace is a governance namespace
  (`GROUP_SPECS`), so neither reads nor writes reach an AUTHOR-tier key's
  catalogue. No tool accepts a `workspace_id`; see §7.1.
* **Reads are total.** An uninitialised `(item_type, preset)` pair answers the
  *empty graph* (`initialized: false`, no states, no transitions) — that is not
  an error. Only an unknown `item_type` (outside
  `workflow.item_types.KNOWN_WORKFLOW_ITEM_TYPES`) is `NOT_FOUND`, the same
  rule REST applies.
* **Mutations mirror REST semantics.** The same `WorkflowDefinitionError`
  mapping applies locally in the handler (no `rest_api` import): a referenced or
  orphaned state is `CONFLICT`, "already initialized" is `CONFLICT`, everything
  else definition-related is `VALIDATION_ERROR`. An omitted
  `allowed_roles`/`requires_change_reason`/`signature_gate` on
  `update_transition` keeps the stored value — the REST PATCH handler passes the
  fields through unchanged, so both transports behave identically.
* **The three change-impact markers are read-only over MCP.** `change_impact_gate`,
  `change_impact_refresh` and `change_set_freeze` are part of a transition's
  *stored* rule metadata, so every read carries them (`workflow_default.get`, and
  the graph `workflow_default.list` renders). They are **written only through the
  REST workflow-definition editor**: `workflow_default.add_transition` /
  `update_transition` do not declare them in the published `inputSchema` and
  never read them out of `params`, so a marker sent to those tools is inert
  (ignored, not an error). Pinned by
  `backend/mcp_server/tests/test_workflow_default_transition_markers_readonly.py`.
* **One graph shape.** The payload comes from
  `application.workflow_facade.global_graph_payload`, which the REST
  `_serialize_global_graph` delegates to; the only MCP-side transform is the
  transport one (the row's `modified_at` datetime → ISO string, exactly what
  DRF's JSONRenderer emits on REST).
* **`propagated_workspace_count` is additive.** Every mutation returns how many
  inheriting workspaces the change was copied into; `initialize` has no derived
  rows yet and therefore omits the key. Clients read it as optional.

### Prefixes that share one tool group

Three prefixes are served by a single group instance, so a tool's prefix is not
always its module: `traceability` + `artifact` + `context` are one
`CrossCuttingToolGroup`, and `audit` + `events` are one `AuditToolGroup`
(REQ-129). The registration table is
`backend/mcp_server/tool_registry.py::ToolRegistry._ensure_groups`.

---

## 3. What is deliberately *not* in the catalogue

Agents hit these limits; they are decisions, not gaps in progress. Adding one
means a new tool, not a new namespace.

| Absent | Why | What exists instead |
|--------|-----|---------------------|
| `comment.query` | The comment tool group has one read shape: list the comments of one artifact. There is no free-text or filter query over comments. | `comment.list` (`artifact_id`) |
| `testcase.*` | There is no `testcase` prefix. The TestCase entity lives in the `test` group. | `test.get`, `test.query`, `test.create`, `test.update`, `test.link`, `test.mark_reviewed`, `test.outdate`, `test.reactivate`, `test.derive_from_requirement` |
| any API-key management tool | Key lifecycle is a REST-only governance path; MCP exposes no `api_key.*` / `permissions.key.*` group, so a compromised MCP client cannot mint itself a key. | REST `POST/GET/DELETE /api/v1/api-keys/` |
| notification tools | The notification feed is human-facing. | REST `GET /api/v1/notifications/` |
| change-impact dispositions, `adopt`, truncation waiver | Spec 2026-11-28 §4.6 / AC-27: these are human-only decisions — they require an interactive Bearer session (`api_key_id is None`, plus `otp` for the waiver), which the API-key-only MCP transport can never satisfy. MCP stays read-only here. | REST `PATCH .../impact-findings/{finding_id}/`, `PATCH .../impact-chains/{chain_id}/`, `POST .../impact-findings/{finding_id}/adopt/`, `POST .../waive-truncated-impact/`; MCP exposes the read/trigger side (`change_request.impact_context`/`impact_findings`/`impact_run`/`analyze_impact`) |
| import/export tools (CSV, ReqIF, snapshot, PDF report) | File transfer is transport-shaped: multipart uploads and streamed/base64 blobs do not fit JSON-RPC tool arguments, and a workspace-sized payload would blow the response budget (#2090). | REST `workspaces/{id}/import/*`, `workspaces/{id}/export/*`; the same rows are writable field-by-field via `requirement.*`/`architecture.*`/`artifact.bulk_update` |
| `llm-settings` | Tenant-wide provider configuration. An MCP caller must not be able to point the deployment's LLM traffic at another endpoint as a side effect of an agent task. | REST `GET/PATCH /api/v1/llm-settings/` (admin) |
| `attribute-defaults` | The tenant-wide preset defaults are a governance surface. Per-workspace editing *is* exposed over MCP; changing the default every workspace inherits is reserved to the admin API. | REST `/api/v1/attribute-defaults/`; MCP `attribute_definition.*` (workspace scope) |
| `permission-defaults` | Security configuration — same reasoning as API keys: an MCP client must not widen access defaults. | REST `/api/v1/permission-defaults/` (admin) |
| `auth` | Interactive session flow (cookies, MFA challenge), not representable over an API key. | REST `/api/v1/auth/*`; MCP callers authenticate with `X-API-Key` |
| `system` health/version/diagnostics | Operational metadata for humans and probes, not agent work. | REST `/health/`, `/api/v1/version/` |

Two gaps the entity-surface parity ratchet
(`backend/mcp_server/tests/entity_surface_matrix.py`) recorded when it was
written for [#1080](https://github.com/Popoboxxo/ReqogniLoom/issues/1080) are
now closed and no longer belong in this table: workspace-wide MainGoal
enumeration, closed by [#1097](https://github.com/Popoboxxo/ReqogniLoom/issues/1097)
(`main_goal.query`), and workspace-wide TraceLink enumeration, closed by
[#1098](https://github.com/Popoboxxo/ReqogniLoom/issues/1098)
(`traceability.query_links`).

One more absence worth stating explicitly, because the opposite claim is the one
in circulation: **`memory.write` does exist.** See §4.


---

## 4. The `memory` group in full

`memory.write` **does exist** and has existed since RFC #1002. Writing is not
restricted to the background projector: `memory.write` is the explicit,
caller-driven write path, and `memory.forget` the explicit delete path. An
earlier QA note claiming "`memory.write` does not exist (writing only via
projectors)" was wrong; correcting it here so the next reader does not repeat
it.

| Tool | Class | Purpose |
|------|-------|---------|
| `memory.ask` | write (LLM) | Natural-language question answered from one scope's memory |
| `memory.delete_workspace` | write (System-Admin) | DSGVO delete of every memory tier a workspace owns, through the active backend |
| `memory.digest` | read | Consolidated digest of one scope |
| `memory.export` | write (System-Admin) | DSGVO export of the tenant's live memory entries across both team-owned tiers (JSON; the REST twin also offers CSV) |
| `memory.forget` | write | Delete a memory entry (ownership/admin-gated) |
| `memory.get` | read | One entry by id |
| `memory.list` | read | Recent entries for a workspace / user-tenant scope |
| `memory.overview` | write (System-Admin) | Per-workspace memory overview in the active tenant: enabled flag, per-tier counts, contributors, last consolidation |
| `memory.projection` | write (System-Admin) | 2-D PCA projection + similarity clustering of the scoped memory embeddings |
| `memory.promote` | write | Promote the caller's own user-scoped memory into a workspace (Editor+); the original is kept and marked `superseded_by` the new entry |
| `memory.query` | read | Semantic search over a workspace or user-tenant memory |
| `memory.remember_interaction` | write | Enqueue the consolidation pipeline (LLM fact extraction + de-duplication) for one interaction text |
| `memory.session_summaries` | read | Engine summaries (`short`/`long`) of ONE session — only this workspace's peer or the caller's own user peer, every other session is `NOT_FOUND` |
| `memory.settings` | write (System-Admin) | View the deployment-global effective memory configuration, with a `<field>_is_override` flag per field |
| `memory.write` | write | **Create an entry explicitly**, with `scope` = `workspace` \| `user` \| `artifact` |

`memory.write` parameters: `content` (required), `scope` (required; one of
`workspace` / `user` / `artifact`), `workspace_id`, `artifact_id`,
`confidence` (default `1.0`), `change_reason`. Scope `artifact` without an
`artifact_id` is rejected rather than silently landing in the workspace scope.

`memory.digest` additionally answers *whether the engine derives at all*
([#1155](https://github.com/Popoboxxo/ReqogniLoom/issues/1155) AP-B5.1):
besides `digest`, `generated_at`, `backend`, `degraded` the response carries
`derivation_status` (one of `ok` / `none` / `failed` / `unsupported` /
`unknown`) and `derived_count` (exact count or `null` — never a fabricated
total). `degraded` says whether *this read* worked; `derivation_status` says
what the *Deriver* did for the scope. The two are independent on purpose: a
scope can answer perfectly (`degraded: false`) while its deriver is losing
work (`derivation_status: "failed"`). Note what `ok` does and does not claim:
it means the scope **has produced** derived output, **not** that the deriver
is currently healthy — a Zen-Go quota death (HTTP 429) on a scope with earlier
output keeps reading `ok`, because the SDK exposes no per-unit error flag and
the server counts the dead units as processed; only a provable
`queue_status` accounting gap surfaces as `failed`. `pgvector` always answers
`unsupported`/`null`. The same pair rides on the REST digest bodies
(`.../memory/digest/`), and the scope-less capability (`unsupported` for
pgvector, `unknown` for honcho — the envelope has no scope to probe) is added
to the memory response envelope
(`backend`/`ok`/`detail`/`degraded`/`digest_available`/`ask_available`/
`derivation_status`) that `memory.list`/`memory.query`/`memory.forget` and
the admin health row all carry. There is no dedicated `memory.health` MCP
tool; the envelope is the health surface on this group.

`memory.ask` ([#1154](https://github.com/Popoboxxo/ReqogniLoom/issues/1154),
REQ-192) parameters: `query` (required; at most 10000 characters), `workspace_id`
(required; also the scope id when no artifact is named), `artifact_id`
(optional; narrows the question to that artifact's scope), `reasoning_level`
(optional; one of
`minimal` / `low` / `medium` / `high` / `max`). It delegates to the active
backend's dialectic surface (`MemoryBackend.ask`): on Honcho the question is
answered through `peer.chat`, scoped to the scope's session; on `pgvector`,
which has no generative engine, the answer is a defined degradation
(`degraded: true`, empty `answer`) rather than an error or an HTTP 500. The
response mirrors the digest shape plus a degradation hint: `answer`,
`generated_at`, `backend`, `degraded`, `detail`. Like the digest it is
RBAC-gated by the same read matrix and never raises — but unlike the digest it
is **write-gated**: it invokes a generative LLM call, so a read-only/Viewer key
must not be able to drive LLM spend (same rule as `interview.grounding_context`).

The REST mirror now exists ([#1155](https://github.com/Popoboxxo/ReqogniLoom/issues/1155)
Aspekt 1): `POST /api/v1/workspaces/{workspace_id}/memory/ask/` (view
`WorkspaceMemoryAskView`, route name `workspace-memory-ask`) delegates to the
same `MemoryEntryService.ask`, takes the same `query` / `artifact_id` /
`reasoning_level` body and returns the same five keys, and is WRITE-gated
identically — closing the MCP↔REST asymmetry this tool used to have. The
REST-side contract is written out in
[REST conventions § 9](REST-CONVENTIONS.md#9-memoryask-on-rest--a-write-gated-read-with-an-explicit-degradation-state).

Writes are rate-limited per `(tenant, user)` via
`MEMORY_WRITE_RATE_LIMIT_PER_HOUR` (default `60`; `0` = unlimited). The active
backend is selected by `MEMORY_BACKEND` (`pgvector` default, `honcho`
optional).

### 4.1 Backend capability matrix (#1251)

The three memory backends answer different questions. This matrix is the single
place that names what each can and cannot do, so an `ask`/`digest` that "does
nothing" reads as intended degradation, not a bug:

| Backend (`MEMORY_BACKEND`) | Per-scope `derivation_status` | `memory.ask` | `memory.digest` (scope) | External dependency |
|---|---|---|---|---|
| `pgvector` (**default**) | `unsupported` — no deriver at all | `ask_available = false`: defined degradation (`degraded: true`, empty `answer`), never an error | facts-based digest; `derivation_status: "unsupported"`, `derived_count: null` | none beyond Postgres/pgvector |
| `honcho` (optional profile) | `ok` / `none` / `failed` / `unknown` — the Deriver probe | `ask_available = true`: the server-side dialectic engine (`peer.chat`, scoped to the session); `degraded: false` on success, `true` on engine/transport failure | deriver-backed digest with `derivation_status` + `derived_count` | Honcho server (`HONCHO_BASE_URL`) **plus** an external LLM (Zen-Go) and an embedding endpoint |
| `qdrant` (optional profile) | `unsupported` — no deriver | `ask_available = false`: **always** `degraded: true` with `detail: "no dialectic engine"` | facts-based digest; `derivation_status: "unsupported"` | Qdrant service (`QDRANT_BASE_URL`); **no auto-fallback** to pgvector (ADR-020 §4) |

The scope-less envelope capability has no scope to probe and reports only the
capability: `unsupported` for `pgvector` and `qdrant`, `unknown` for `honcho`.
The same matrix, with the deploy-side settings, is in
[`deploy/README.md`](../../deploy/README.md).

---

## 5. The `test` group and the TestRun lifecycle

`test` is one group covering two entities: **TestCase** and **TestRun**. The
run tools use a `run_` infix rather than a separate `test_run` prefix, because
the registry already shares one group instance across the prefixes of an entity
family (`traceability`/`artifact`/`context`, `audit`/`events`) and a second
prefix would split one lifecycle across two namespaces while duplicating its
schemas in `tools/list`.

| Tool | Class | Purpose |
|------|-------|---------|
| `test.run_create` | write | Create a run; optional `test_case_ids` seed `not_run` result rows |
| `test.run_list` | read | **List a workspace's runs, newest first** (added in [#1080](https://github.com/Popoboxxo/ReqogniLoom/issues/1080)) |
| `test.run_get` | read | One run plus its per-TestCase result rows |
| `test.run_report_results` | write | Record results (bulk or single object) |
| `test.run_complete` | write | Finalize a run explicitly (`close_test_run`) |

Before #1080 the TestRun entity existed over REST (`GET /api/v1/test-runs/`)
but no tool could *find* one over MCP — only `test.run_get`, which needs an id
the caller already held. A run created by CI, or by another agent, was
therefore invisible. `test.run_list` closes that.

### The four-phase lifecycle

The documented phases are `created → in_progress → completed/failed →
archived`. The model's own vocabulary is narrower, and the tools report what the
model stores rather than the prose:

| Phase | `TestRun.status` | Written by |
|-------|------------------|------------|
| created / started | `in_progress` | `test.run_create` |
| running | `in_progress` | `test.run_report_results`, while any result is still `not_run` |
| completed / failed | `passed` / `failed` / `partial` | derived from the recorded results by `test.run_report_results`; `test.run_complete` re-derives the same aggregate when it closes a run that has results |
| archived | `closed` | `test.run_complete` on a run with **no** results — a deliberate human verdict |

There is deliberately no `created`, `completed` or `archived` value on
`TestRun.status`; `passed`/`failed`/`partial` already say *how* a run ended.
`passed`/`failed`/`partial` are **derived**: re-reporting a result after a run
finalized re-derives them. `closed` is the one status a later result post does
not overwrite — the result rows are still recorded.

`test.run_list` rows carry the observable evidence of that state: `status`,
`result_summary` (`total` / `passed` / `failed` / `blocked` / `not_run`),
`finished_at` (null while `in_progress`), plus `id`, `workspace_id`, `name`,
`uid`, `ci_job_id`, `version`, `created_at`, `updated_at`. A list row is the
same shape a `test.run_get` body returns, and the same shape
`GET /api/v1/test-runs/{id}/` returns.

Parameters: `workspace_id` (required — the dispatcher narrows the caller's
roles to it and answers `PERMISSION_DENIED` for a workspace they hold no role
in), `status` (optional filter, one of the five values above), `limit`
(optional, 1–500, default 100; applied in the query, so a large workspace is
not materialised whole).

---

## 6. VCRM — a capability with no REST route

`traceability.vcrm` exports the **Verification Cross Reference Matrix**
(COMP-TE-004, [#410](https://github.com/Popoboxxo/ReqogniLoom/issues/410)):
requirement × component × test case × result, per workspace.

| | |
|---|---|
| MCP tool | `traceability.vcrm` |
| Parameters | `workspace_id` (required), `format` = `json` (default) \| `csv` |
| JSON result | the matrix rows plus `row_count` |
| CSV result | `csv` (the mandatory CSV export) plus `row_count` |
| REST route | **none** |
| OpenAPI operations mentioning `vcrm` | **0** |

A full-text search of the generated OpenAPI schema for `vcrm` returns no hits:
no route, view, serializer or OpenAPI source under `backend/rest_api/**`
mentions `vcrm` (the only case-insensitive hits are two prose comments in
`rest_api/tests/`). That is exactly the trap
[#1085](https://github.com/Popoboxxo/ReqogniLoom/issues/1085) point 5 reports: a
reader who searches the REST documentation never finds the capability. This
section is the canonical answer to "where does VCRM live".

Implementation: `backend/traceability/vcrm_report_generator.py` (Layer 1,
`VCRMReportGenerator`), re-exported through
`backend/traceability/services.py` (`generate_vcrm`, `export_vcrm_csv`,
`export_vcrm_pdf`).

**`export_vcrm_pdf` is unused by design.** `export_vcrm_pdf(workspace_id,
baseline_id?)` is implemented and unit-tested, but **no transport reaches it**:
the MCP tool accepts `format` = `json` \| `csv` only, and there is no REST route.
The absence is a decision, not a gap — adding `format: "pdf"` would change the
`traceability.vcrm` contract and the canonical `tool-manifest.json`, and the PDF
is a human-presentation artifact with no agent-readable payload. It stays an
intentionally-unreachable helper, recorded in the surface matrix
(`backend/mcp_server/tests/entity_surface_matrix.py`, `MCP_ONLY_BY_DESIGN`).
COMP-TE-004 lists `export_vcrm_pdf()` as part of the interface; this paragraph
is the authoritative note that nothing calls it.

Same shape, same reason: `traceability.coverage` and `audit.se_audit` (from
[#1001](https://github.com/Popoboxxo/ReqogniLoom/issues/1001)) are also
MCP-only. That MCP-only status is now stated from the REST side as well — see
[REST conventions § 5](REST-CONVENTIONS.md#5-vcrm-is-mcp-only), so a reader of
the REST docs learns the capability exists instead of only finding it here.

### 6.1 The three-bucket model (and where it lives)

"Has this tool a REST twin?" used to be answered by reading both surfaces by
hand, one tool at a time — which is how a batch of REST routes ended up with no
agent-reachable counterpart while every individual test stayed green. Since
[#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214) the answer is
data, in ONE module:

**`backend/mcp_server/tests/entity_surface_matrix.py`** is the authoritative
classification. Every live MCP tool is in exactly one bucket:

| Bucket | Meaning | Authoritative structure |
|--------|---------|-------------------------|
| **MAPPED** | The tool has a REST twin; the exact `(METHOD, path)` operation(s) are named. | `TOOL_REST_TWINS` |
| **MCP_ONLY_BY_DESIGN** | No REST twin, on purpose, with a reason and a tracker item. | `MCP_ONLY_BY_DESIGN` |
| **OPEN** | Measured, but no twin recorded yet. | `mcp_tool_route_baseline.json` |

The mirror question — "has every REST write operation an MCP tool?" — uses the
same spine in the other direction, over the `post`/`put`/`patch`/`delete` subset
of the drift-gated operations inventory
(`rest_api/tests/fixtures/openapi_operations_manifest.json`):

| Bucket | Meaning | Authoritative structure |
|--------|---------|-------------------------|
| **MAPPED** | A live, `is_write`-classified tool names the operation. | `TOOL_REST_TWINS` |
| **REST_ONLY_BY_DESIGN** | Genuinely agent-hostile: credentials, notifications, the workspace workflow editor, provider webhooks, operator configuration. | `REST_WRITE_ONLY_BY_DESIGN` |
| **OPEN** | Measured, no twin recorded yet. | `rest_write_surface_baseline.json` |

Two gates enforce it, both registered in the shared ratchet framework
(`mcp_server/tests/ratchet_framework.py`, the one table of re-baseline entry
points):

* `mcp_server/tests/test_entity_surface_parity.py` — the tool side
  (`$MCP_TOOL_ROUTE_REBASELINE`);
* `mcp_server/tests/test_rest_write_surface_parity.py` — the write side
  (`$REST_WRITE_SURFACE_REBASELINE`).

Both fail when a tool or a write operation is in no bucket, in two buckets, or
when a baselined OPEN entry no longer reproduces. The OPEN buckets are
*measurements*: they only shrink by classifying an entry into MAPPED or
BY_DESIGN, and a new entry there is a regression that has to be justified.
Counts as measured at #2214 wave 3: 366 in total — 342 MAPPED, 24 MCP-only, 0 OPEN;
356 write operations — 270 MAPPED, 86 REST-only, 0 OPEN. The 26 write operations
that were still OPEN after wave 2 were resolved in four groups: 7 pure refusals
unpublished from the schema (``MainGoal`` PATCH/DELETE on both router prefixes,
``Comment`` PATCH and ``MainGoal``'s structurally dead ``reactivate``), 8 mapped
to new write tools, 8 read capabilities behind a write verb recorded REST-only,
and 3 baseline routes (two refusal stubs plus the irreversible admin purge).
Re-derive them from the two baselines rather than trusting this sentence.

---

## 7. Read/write classification

`tools/list` is role- and capability-filtered: a caller sees exactly the tools
it may execute.

| Key tier (`ApiKey.scope`) | Sees |
|---------------------------|-------|
| `read_only` | read tools only |
| `author` | + content writes; the governance namespaces hidden |
| `admin` (also the legacy `write` tier) | everything |

The **governance namespaces** (ADMIN tier) are `admin`, `user`, `permissions`,
`workspace`, `events`, `baseline`, `prompt_template`, `prompt_variable`,
`link_type`, `attribute_definition`, `attribute_catalog`,
`attribute_migration`, `workflow_default` — plus one tool-level exception,
`audit.waive_finding`.
`audit` itself is *not* a governance namespace: `audit.se_audit` is a
read-only SE-Auditor run that any workspace member may call, so only the waiver
(the act that accepts a known deviation) is lifted to ADMIN. The authoritative
set is `mcp_server.tool_registry._GOVERNANCE_TOOL_NAMESPACES` /
`_GOVERNANCE_TOOL_NAMES`.

Until [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214) that
sentence was documentation only: `audit.se_audit` was missing from the
fail-closed read allowlist (`_READ_ONLY_TOOL_NAMES`), so the registry treated
the run as a **write** — a read-tier API key was refused and the write-RBAC gate
ran on a call that persists nothing (`AuditService.run_audit` enumerates
findings, loads suppressions for decision-time matching and returns a report).
The tool is now declared read-only, and
`test_tool_registry_policy_consolidation.py` pins the allowlist so the next
omission fails instead of silently re-gating a documented read tool. The
neighbouring POST-shaped read capabilities (`audit.ai_review`,
`document.projection_status`, `glossary.reference_resolve`,
`prompt_template.review` / `validate` / `render_preview`) were already correct;
they are listed in `REST_WRITE_ONLY_BY_DESIGN` precisely because a POST verb
does not make a capability a write — the reason and the service evidence sit
with the entry, and
`test_a_read_classified_tool_never_claims_a_write_operation_silently` keeps a
read tool from reaching one of those verbs unrecorded.

Note that `baseline.list` / `baseline.get` / `baseline.compare` /
`baseline.rollback_preview` stay READ-tier; the mutating baseline tools —
`baseline.create` (whose gate override/waiver is an approval-authority act),
`baseline.set_tags`, `baseline.rollback_request` and `baseline.rollback_apply`
(which restores content across the whole workspace) — are governance. Executing
a rollback is additionally human-only: an agent principal is refused with
`-32001` (`PERMISSION_DENIED`) by the service itself, before any database work. Similarly `review.*`, `interview.*` and the ADR-019
`suggestion.accept` / `suggestion.reject` are ordinary content writes, not
governance (`suggestion.list` is read). `suggestion.capture` (ADR-032) is also a
content write, but it is gated by its own API-key right (`capture_enabled`)
instead of the agent-producer rule: it may only *propose*, never decide — a
`capture` key still gets `PERMISSION_DENIED` on `suggestion.accept`.
`traceability.suggest_links` is a
**write** tool: it now persists an M2 proposal link plus a durable `Suggestion`
receipt (ADR-019 WP5), where it used to be a read-only advisory ranking.

`tools/list` also narrows, never widens: both `tools/list` and the custom
`tools/filter` accept `toolset` (a named phase preset), `filter`
(`{groups, names, search}`) and `compact`. The named toolsets are `core`,
`authoring`, `verification`, `auditing`, `admin` and `ai`. The catalogue is
always RBAC-gated *before* filtering, so a filter can only ever narrow it.

Both methods report how much of the catalogue the caller is seeing
(additive since [#1593](https://github.com/Popoboxxo/ReqogniLoom/issues/1593);
`tools` and `nextCursor` are unchanged):

| Field | Meaning |
|-------|---------|
| `total` | The caller's own RBAC-gated catalogue size — what a client-side filter saves against |
| `catalogue_total` | Every tool the registry holds, before role/capability gating |
| `hidden_by_scope` | `catalogue_total` minus what the key's role/capability scope allows: tools the scope hid (counted **before** `tool_groups` curation) |
| `hidden_by_curation` | Tools the key's own `tool_groups` curation removed from what its scope allowed. Always `0` for an uncurated key. `catalogue_total = total + hidden_by_scope + hidden_by_curation` |
| `filtered` | `true` when the response is narrower than `catalogue_total` (key scope, curation or a named filter) |
| `workspace_id` | The workspace roles were resolved against; `null` = tenant-wide aggregate |
| `count` | Number of entries in `tools` |
| `toolsets` | `tools/filter` only: the named toolsets and their prefixes |

So a scope-fenced read-only key answers
`{"total": N, "catalogue_total": M, "hidden_by_scope": M-N, "hidden_by_curation": 0, "filtered": true, ...}`:
the list is not the complete capability set, and an unlisted tool means "not
visible to this key" — it is still *known* to the server, so `tools/call` on it
answers `PERMISSION_DENIED` (`-32001`), never `-32601` (see §7's error-shape
note below).

`tools/call` still works for any tool the key's scope and role permit,
regardless of the filter — `ApiKey.tool_groups` is catalogue curation, not a
security boundary. §10 states both filters side by side, including how they
appear on the API-key REST surface.

Two error shapes worth distinguishing when diagnosing a `tools/call`:

* an **unknown** tool name answers JSON-RPC `-32601` (`UNKNOWN_TOOL`);
* a **known** tool the caller's key or role may not use answers
  `PERMISSION_DENIED` with a message naming the role or the capability tier —
  not `-32601`. A `-32601` therefore always means "no such tool", never "not
  allowed".

---

## 7.1 Workspace scope of write tools (fail-closed)

A write tool must be **scopeable to a workspace** before it runs. This is a
security requirement, not a convenience: a call that cannot be attributed to a
workspace used to be authorised against the caller's *tenant-wide* union of
roles, so an Editor in workspace A could mutate an object living in workspace B
(security finding #4,
`.tmp/security-audit-rest-mcp-2026-11-25.md`).

Every write tool is classified by exactly one of four mechanisms. The
authoritative sets are `mcp_server.workspace_scope.TENANT_SCOPED_WRITE_TOOLS`
and `_TOOL_TARGETS`, plus `tool_registry._INSTANCE_LEVEL_TOOLS`; the ratchet
`mcp_server/tests/test_mcp_workspace_scope.py::test_every_write_tool_is_classified`
fails the build when a tool falls through all four.

| # | Mechanism | What it means |
|---|-----------|---------------|
| a | `workspace_id` is **required** in the published `inputSchema` | The dispatcher narrows the caller's roles to that workspace and gates there. Omitting it stays a `VALIDATION_ERROR` (the handler's request-shape defect, #1374) — the tool cannot be called without naming its workspace. |
| b | an entry in `_TOOL_TARGETS` | The call names its target object (a scalar id, a list such as `artifact.bulk_transition`'s `ids`, or a nested path such as `architecture.decompose_commit`'s `draft.root_element_id`); the gate resolves the workspace that owns that row. |
| c | listed in `TENANT_SCOPED_WRITE_TOOLS` | Deliberately tenant- or instance-wide, justified entry by entry (tenant configuration catalogues, tenant user administration, task-status polls, `MemoryPolicy`-owned memory writes). A tool that also accepts an optional `workspace_id` is still narrowed to it whenever the caller supplies one. |
| d | listed in `_INSTANCE_LEVEL_TOOLS` | Declared instance-level in `GROUP_SPECS` (`admin.backup_create`, `admin.restore`) — narrower would be the #37 bug. |

**What happens when nothing resolves.** A write tool whose call resolves no
workspace — and that is not covered by (a)–(d) — is denied before any handler
runs. *Which* error the caller gets depends on why nothing resolved:

* a **missing or malformed** target parameter answers `VALIDATION_ERROR`,
  naming the parameter the tool expects and the parameter keys it actually
  received — for example `suggestion_id` sent where `id` is required (#1357),
  or an id that is not a UUID. This diagnosis runs on **both** denial paths
  (the API-key workspace fence and the unscoped-write gate below);
* a **well-formed** target that resolves to no row (unknown or deleted) or to a
  workspace the caller holds no role in answers `PERMISSION_DENIED` with the
  scope text:

> Tool '<name>' could not be scoped to a workspace. Name the target object (or
> its workspace_id) so the call can be authorized; an unresolvable write target
> is denied.

Neither answer echoes ids or values: the validation text repeats parameter
*keys* only, the scope text names only the tool. Echoing the value would turn
the denial into an existence oracle for the very objects the caller may not
touch.

Ordering matters and is documented in `ToolRegistry._authorize_tool_call`: the
API-key workspace fence runs **before** this gate. When the fence denies because
*no target could be resolved*, it applies the same parameter diagnosis — so a
fenced key is not forced back onto debugging its API key — and answers
`VALIDATION_ERROR` instead of the scope text. A target that *was* resolved but
lies outside the key's fence keeps the generic `PERMISSION_DENIED`: the
parameters are not the problem there. The write-scope gate runs in addition to —
never instead of — the key-capability tier gate and the RBAC matrix.

**Read tools are unchanged.** Resolution stays fail-soft for reads: an unknown
id still answers `NOT_FOUND`, and a read tool is never denied *because* it could
not be scoped (its own classification ratchet,
`test_every_read_tool_is_classified`, already requires every read tool to be
scoped one way or another).

> **One-release note.** Unresolvable write targets are now **denied** where they
> previously fell through to the tenant-wide role union (and, for an unknown id,
> were reported as `NOT_FOUND` by the handler). A call that names no target — or
> names one that is not a UUID — now answers `VALIDATION_ERROR` naming the
> expected parameter; a well-formed target that resolves to nothing, or to a
> workspace the caller holds no role in, answers `PERMISSION_DENIED` with the
> scope text. Clients that send a write tool without its target object should
> name the object (or its workspace, for the tools that require one) — see the
> table above for which mechanism applies to the tool in question.

---

## 7.2 Soft-delete audit reason: `change_reason` is canonical, `reason` is deprecated (P1.10)

Every soft-delete tool records an audit reason, and REST already spelled it
`change_reason` (`DELETE /api/v1/requirements/{id}/?change_reason=…`). The MCP
tools did not: some advertised `reason`, others `change_reason`, so a client had
to know which transport it was talking to and the two audit trails were not
comparable (finding M-14).

**Canonical parameter: `change_reason`.** The deprecated alias `reason` is still
accepted: supported through `1.11.0` (inclusive); removal no earlier than
`1.12.0`.

| Call | Result |
|------|--------|
| `change_reason` only | ✓ used |
| `reason` only | ✓ used (deprecated alias) — an old client keeps working unchanged |
| both, different values | `change_reason` wins; the alias is ignored (never merged, never an error) |
| both, `change_reason` blank (`""`) | the alias applies — a blank value counts as "not supplied" |

The resolved string is trimmed and recorded on the deletion's domain
`AuditEntry` — the `change_reason` column of the entry the same service writes
for the REST `DELETE`. Five groups additionally write an MCP *provenance* entry
(tool name + API-key hash, REQ-L2-MC-012): `requirement`, `architecture`,
`needs`, `test` and `diagram` repeat the resolved reason under that entry's
`details.change_reason`, so an auditor filtering by tool name still reads it.
`adr`, `risk`, `issue`, `glossary`, `change_request`, `document`, `goal` and
`work_item` record it once, on the domain entry. Both keys stay optional in the
`inputSchema`; whether a reason is *required* is a workspace-preset decision
(`change_reason: mandatory` in the extended tier), and a missing one answers
`VALIDATION_ERROR` — not a schema rejection.

**Affected tool family — every `*.outdate` tool:**

`adr.outdate`, `risk.outdate`, `issue.outdate`, `glossary.outdate`,
`change_request.outdate` (the generic CRUD group), `requirement.outdate`,
`architecture.outdate`, `needs.outdate`, `diagram.outdate`, `test.outdate`,
`document.outdate`, `goal.outdate` and
`work_item.outdate`.

`*.reactivate` tools stay reason-less: restoring a soft-deleted row needs no
justification (the service records its own `"restored"` revision). This is
deliberately out of scope for P1.10 and pinned by
`backend/mcp_server/tests/test_soft_delete_change_reason_alias.py`.

---


## 8. LLM capability IDs are not MCP tool names (#1251)

The four names in `LLM_CAPABILITIES` (`.env.example`) look like MCP tools but are
**LLM capability IDs** that gate the AI-provider router
(`backend/llm_adapter/router.py`). They are not callable over MCP. This distinction
ends the recurring "`check_consistency` is missing as a tool" confusion:

| LLM capability ID (`LLM_CAPABILITIES`) | Dispatch | MCP tool(s) that drive it |
|---|---|---|
| `validate_artifact` | sync | `requirement.validate` |
| `decompose_requirement` | async (Celery) | `requirement.decompose` |
| `check_consistency` | async (Celery) | `requirement.check_consistency` (+ `requirement.check_consistency_status`) |
| `derive_requirements` | async (Celery) | *(legacy)* — no active tool: the current derivation tools (`needs.derive_requirements`, `ai_derivation.derive_requirements_from_need`) go through the `ai_derivation` service, which routes **outside** `CapabilityRouter` and is therefore **not** gated by `LLM_CAPABILITIES` |

A capability that is gated off answers the distinct error code
`LLM_CAPABILITY_DISABLED` ("Set `LLM_CAPABILITIES` to include it") — deliberately
**not** `UNKNOWN_TOOL`, because the tool exists and the provider may be configured;
the capability is simply disabled. The authoritative MCP tool names are always in
[`tool-manifest.json`](../agent-templates/tool-manifest.json), never in
`LLM_CAPABILITIES`.

---

## 9. Canonical path and authentication (#1292)

Two URL prefixes answer the MCP transport. Only one is canonical:

| Path | Status | Notes |
|------|--------|-------|
| `/mcp/` | **canonical** | What every shipped client config points at (ARCH-L1-003). |
| `/api/v1/mcp/` | **deprecated alias** | Historical mounting under the REST prefix. Kept working for existing configs; every response carries `Deprecation: true`, `Sunset` (removal date) and `Link: </mcp/>; rel="alternate"` so a client or proxy can migrate without reading this page. |

**Do not point a new integration at `/api/v1/mcp/`.** The alias is deprecated and
scheduled for removal after its `Sunset` date (**2027-04-01** by default;
overridable via the `MCP_LEGACY_PATH_SUNSET` Django setting). It is not a second,
supported transport.

### Authentication matrix

The MCP transport takes an **API key** (`reqlo_…`) — never a JWT. The credential
may be sent in either of two headers:

| Header | Form | Result |
|--------|------|--------|
| `X-API-Key` | `X-API-Key: reqlo_…` | ✓ accepted — **preferred**: a dedicated header is the least likely to be logged verbatim by a proxy, and it cannot be confused with the REST `Authorization` scheme |
| `Authorization` | `Authorization: Bearer reqlo_…` | ✓ accepted (the form Codex CLI and Kimi Code use, because their transports only carry a bearer token) |
| `Authorization` | `Authorization: Bearer <JWT>` | ✗ `401` with `bearer_not_supported` — intentional: the MCP server is API-key-only (REQ-L2-MC-006, REQ-052); a REST JWT is a different credential type, not a bad key |
| query string | `?api_key=reqlo_…` | ✗ never accepted — a query string leaks the long-lived key into proxy/access logs, browser history and `Referer` (REQ-018) |
| body (`params.api_key`) | on HTTP/SSE | ✗ never accepted — body keys are the same logging/proxy exposure as query keys. **stdio** is the one transport with no header mechanism, so `params.api_key` is honoured there only |

An invalid or absent key answers `AUTH_FAILED` (`401`); the `bearer_not_supported`
message is the specific sub-case where the presented credential is a JWT.

The same rule is enforced at the SSE handshake (`GET /mcp/sse/`): the key is
resolved from the header, bound server-side to the session, and never carried in
the `/mcp/messages/?session_id=…` URL.

---

## 10. API-key filters: `scope` vs. `tool_groups`

Two fields on an `ApiKey` change what this server answers. They look alike and
their force differs completely; reading `tool_groups` as a security feature is
the mistake this section exists to prevent.

| Field | Effect on `tools/list` | Effect on `tools/call` | Security boundary? |
|-------|------------------------|------------------------|--------------------|
| `scope` — `read_only`/`read`, `author`, `admin`/`write` | Tools above the key's tier are hidden | Tools above the key's tier are **refused** (`PERMISSION_DENIED`, `-32001`) | **yes** |
| `tool_groups` — list of group prefixes | Only the listed groups (plus `tool.list_groups`) are advertised | **none** — every tool the role and `scope` permit stays callable by name | **no** |

Authoritative code: `backend/mcp_server/api_key_policy.py` (`ApiKeyPolicy`),
`backend/mcp_server/tool_registry.py` (`list_tools` and `dispatch_request`),
`backend/auth_tenancy/services/authorization.py` (the one tier table),
`backend/rest_api/api_key_serializers.py` (the REST contract).

### 10.1 What `scope` enforces

`scope` is an ordered capability tier, not a read/write bit:

| Tier | `scope` values | May perform |
|-----:|----------------|-------------|
| 0 | `read_only`, legacy `read` | `read` |
| 1 | `author` | `read`, `write`, `workflow_transition` |
| 2 | `admin`, legacy `write` | everything, incl. `workspace_config`, `assign_role`, `workflow_approval` (the governance operations) |

Three properties matter for a client author:

1. **Two enforcement points, one gate.** `tools/list` hides what the tier cannot
   execute (`ApiKeyPolicy.is_read_only`, itself a mirror of
   `scope_denial_reason(scope, WRITE)`), and `dispatch_request` refuses the rest.
   A read-scoped key therefore cannot reach a write tool *even if it knows the
   name* — the refusal is `PERMISSION_DENIED` (`-32001`), never `UNKNOWN_TOOL`.
2. **Above every RBAC exemption.** The scope gate runs *before* the bootstrap and
   tenant-admin exemptions, so a read-scoped key owned by an admin or used for
   tenant bootstrap still cannot write. `scope` can only narrow what the role
   matrix allows, never widen it.
3. **Fail-closed.** An unrecognised `scope` maps to tier `-1` and denies every
   operation; only a credential that carries **no** scope at all (a REST JWT
   bearer session) is exempt from the key gate.

The refusal text names the required tier, e.g. for a read-scoped key:
`API key is read-only (scope='read'); operation 'write' requires scope='author' or higher.`
The same function backs REST (`rest_api.auth_enforcer.RbacPermission`,
`auth_tenancy.rest.HasOperationPermission`), so REST and MCP cannot drift apart.

### 10.2 What `tool_groups` curates

`tool_groups` is a **manifest filter only** — a token-cost lever, not an
authorisation rule:

- It is applied as the *last* step of `list_tools`, and there is deliberately no
  counterpart in `dispatch_request`. A curated key loses no capability; it sees a
  smaller menu.
- An empty list (the default) means "every group", i.e. exactly the behaviour
  every pre-existing key already has.
- `tool.list_groups` is exempt (`_ALWAYS_VISIBLE_TOOLS`) and is never filtered by
  `tool_groups`: a client whose catalogue was narrowed must still be able to learn
  which groups exist.
- The group names are **not** validated when the key is created. A typo therefore
  yields a manifest that contains only `tool.list_groups` — the key itself stays
  fully capable. `tool.list_groups` is the discovery path for the correct
  spellings.

### 10.3 On the API-key REST surface

Both fields are readable and writable on `POST /api/v1/api-keys/`
(`ApiKeyCreateSerializer`), and readable on `GET /api/v1/api-keys/` and
`GET /api/v1/api-keys/<pk>/` (`ApiKeyMetadataSerializer`):

| Field | Type / default | Contract |
|-------|----------------|----------|
| `scope` | `read_only` \| `author` \| `admin` (aliases `read` \| `write`), default `write` | **Security boundary.** Required for agent keys. Invalid value → `400 VALIDATION_ERROR` naming the five accepted names. |
| `tool_groups` | list of prefix strings, default `[]` | **Curation only.** Invalid shape (not a list) → `400 VALIDATION_ERROR`. |

Two guards sit on the creation path so a key cannot outgrow its creator:
mutations of `/api/v1/api-keys/` require the **ADMIN** tier
(`required_scope_operation`), and a requested tier above read-only additionally
requires effective `write` in at least one addressed workspace (#1608) — no
silent downgrade, the request is refused with `403 PERMISSION_DENIED`.

The published OpenAPI component (`GET /api/schema/`) carries the same warning in
the field descriptions, so a client generator sees it without reading this page.

### 10.4 What happens when a key combines both

The two filters intersect for `tools/list` and do not intersect for `tools/call`:

```
tools/list  = role-allowed  ∩  scope-allowed  ∩  tool_groups      + tool.list_groups
tools/call  = role-allowed  ∩  scope-allowed                      (tool_groups silent)
```

A key with `scope=read` and `tool_groups=["requirement"]` therefore sees the read
tools of the `requirement` group plus `tool.list_groups`; a `requirement.create`
call is refused `PERMISSION_DENIED` for the *scope*, while an
`artifact.search` call **succeeds** even though its group was never advertised —
curation hides, scope forbids.

The two hidden reasons are reported separately since the D4 split (2026-12-03):
`hidden_by_scope` counts only what the role or capability scope removed,
`hidden_by_curation` only what the key's own `tool_groups` removed, and
`catalogue_total = total + hidden_by_scope + hidden_by_curation` holds for every
key. `filtered` remains the honest "this reply is not the whole catalogue" flag;
`catalogue_total` is the registry size.

---

## 11. Protocol revision, transports, sessions, `resources/*` and `prompts/*`

### 11.1 Negotiation

- The server speaks **`2025-06-18`** (`MCP_PROTOCOL_VERSION`) and additionally
  accepts `2025-03-26` and `2024-11-05` (`SUPPORTED_PROTOCOL_VERSIONS`).
- `initialize` **echoes a requested revision it supports** and answers with its
  own newest otherwise — a client pinned to `2024-11-05` keeps working unchanged.
  Any non-string `params.protocolVersion` falls back to the newest revision.
- `initialize` needs no credential: it is part of the lifecycle, answered before
  API-key extraction. `ping` likewise.
- `capabilities` advertises `tools`, `resources` **and** `prompts`.
  `serverInfo.version` is the real application version from the same resolver as
  `GET /api/v1/version/` (ADR-017), never a hardcoded literal.
- `notifications/*` — including `notifications/initialized` — get no JSON-RPC
  frame back; the HTTP transport answers `202` with an empty body.

### 11.2 The `MCP-Protocol-Version` request header

After `initialize`, a Streamable-HTTP client sends the negotiated revision on
every request. The header is **optional** here, but a value this server cannot
speak is rejected before dispatch: HTTP `400` with
`error.error_code = "INVALID_REQUEST"` naming the offending value and the
supported list (a client bug, not an auth or routing problem).

### 11.3 Streamable HTTP on `POST /mcp/`

- **Response shape.** JSON by default. If `Accept` contains `text/event-stream`,
  the same response is returned as a single `event: message` frame with
  `Cache-Control: no-cache`. A client sending `*/*` keeps getting JSON.
- **Sessions.** A successful `initialize` that carried a credential mints an
  `Mcp-Session-Id` (uuid4) and binds it server-side to that API key in Redis.
  Follow-up requests may then present the session id **instead of** the
  credential header; an explicitly sent `X-API-Key`/`Authorization` always wins,
  so a session can never downgrade a credential. An anonymous or failed
  `initialize` mints nothing. The header is echoed on every response that
  presented one.
- **Termination.** `DELETE /mcp/` with `Mcp-Session-Id` answers `204` (and
  advertises `DELETE` in `Access-Control-Allow-Methods`); `400` without the
  header, `404` for an unknown session.
- **No server-initiated stream.** `GET /mcp/` is a discovery document
  (`transports: ["http", "sse"]`, app version); with
  `Accept: text/event-stream` it answers `405` instead of a stream that would
  immediately close and make SDK clients reconnect-loop.
- **A session is an optimisation.** If the Redis write fails during the mint, the
  `initialize` still succeeds — the caller can keep sending its credential.
- **Legacy SSE is unchanged** and remains the fallback path:
  `GET /mcp/sse/` (stream) + `POST /mcp/messages/?session_id=…` (202, the reply
  is published onto the stream). The key is bound to the session at the
  handshake and never appears in the message URL.

### 11.4 `resources/*`

| Method | Serves | Payload |
|--------|--------|---------|
| `resources/list` | a bounded page of artifact resources | `resources: [{uri, name, description, mimeType}]`, `nextCursor` when the page was full |
| `resources/read` | one artifact rendered as Markdown | `contents: [{uri, mimeType: "text/markdown", text}]` |
| `resources/templates/list` | the parameterised URI | `resourceTemplates: [{uriTemplate: "reqogniloom://artifact/{id}", …}]` |

- URI scheme: `reqogniloom://artifact/{id}`, `{id}` being the backing
  `Artifact` primary key.
- `resources/list` is capped server-side at **`limit` default 100, maximum 200**;
  `cursor` is a numeric offset and `nextCursor` is the next offset as a string.
  The listing is limited to the workspaces where the caller holds an active role
  (an unbounded tenant enumeration would be exactly the context-cost explosion
  this surface avoids). A workspace-fenced key passes `workspace_id`.
- `resources/read` narrows on top of the dispatcher's gates: an artifact of a
  workspace the caller has no role in answers `PERMISSION_DENIED`, an unknown or
  foreign-tenant id answers `NOT_FOUND` (no existence oracle).
- The renderer is `application.artifact_markdown.render_artifact_markdown(
  artifact_id, ctx)` — one implementation for every artifact type. Today
  `resources/read` is its only caller; it is the seam the Dokumentensicht is meant
  to consume, so its signature is the contract to keep stable.

### 11.5 `prompts/*`

| Method | Serves | Payload |
|--------|--------|---------|
| `prompts/list` | the active `PromptTemplate`s visible to the caller | `prompts: [{name, description, arguments: []}]` |
| `prompts/get` | one template body | `description`, `messages: [{role: "user", content: {type: "text", text}}]` |

`prompts/get` takes `name` (plus optional `workspace_id`) and returns the
template **verbatim**: `arguments` is deliberately `[]`, because deriving an
argument list from the `{{…}}` placeholder catalogue would duplicate
`application/prompt_variables.py` into a second, silently diverging copy.
Substitution stays in `application/prompt_resolver`. An unknown name answers
`NOT_FOUND`.

Management is not part of this capability: `prompt_template.create`/`update` and
`prompt_variable.*` remain the (governance-gated) write tools.

### 11.6 Why neither appears in `tools/list`

Both capabilities are dispatched as **internal pseudo-tools**
(`resource.list`/`resource.read`/`resource.templates_list`, `prompt.list`/
`prompt.get`) through `ToolRegistry.dispatch_request`, so they inherit the full
API-key, tenant/RLS, role and preset chain with no second auth path. Their tool
groups return an empty `get_tool_schemas()`, which keeps them out of `tools/list`,
out of the manifest and out of `tool.list_groups`.

Two consequences worth knowing: `resource.*`/`prompt.*` are implementation
names, not part of the advertised catalogue — the documented path is the MCP
method (`resources/read`, not `tools/call` with `resource.read`), and a failure
on these methods comes back as a JSON-RPC **error** (e.g. `-32004 NOT_FOUND`)
rather than as a `tools/call` result with `isError: true`.

