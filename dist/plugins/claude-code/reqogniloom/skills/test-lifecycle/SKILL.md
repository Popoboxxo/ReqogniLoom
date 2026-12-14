---
name: test-lifecycle
description: 'Use when creating or linking test cases, deriving tests from requirements, or recording test-run results in a ReqogniLoom workspace. Also triggers when someone describes testing in plain language ("wir testen das mit …", "Fall: …", "12 grün, 2 rot") — a test strategy/CI gate belongs to TestPlan, an individual check to TestCase.'
---

# Test Lifecycle

See [DOMAIN_MODEL.md](../../DOMAIN_MODEL.md) for the REQ-ID schema and trace-link types referenced
below.

> **Workspace-ID prerequisite:** every `workspace.get_context` call below passes a concrete
> `workspace_id` (from the session context, or obtained via `workspace.list` — which most thin
> plugin roles lack, so get the id from the orchestrating role that has it or ask the user).
> See DOMAIN_MODEL.md → "Workspace-ID prerequisite". Never call it without the id.

## Workflow

1. `workspace.get_context(workspace_id)` — learn the active rigor preset (it changes which fields a test case
   must carry before linking to a requirement).
2. Find the requirement you're testing with `requirement.get`/`requirement.query`, and check
   `traceability.query` to see whether a test case already covers it — don't create duplicates.
3. Create the test case with `test.create`; refine with `test.update`. `test.get` fetches a single
   test case by ID and `test.query` searches by criteria — use either before creating, to confirm
   you're editing the right existing case rather than duplicating it.
4. Link it to the requirement with `test.link` — this always creates a `verifies` TraceLink
   (ReqogniLoom has no dedicated `tests` link type; `test.link` doesn't take a link-type parameter
   at all, the type is fixed).
5. When it's time to execute: `test.run_create` starts a run, `test.run_report_results` records
   outcomes per test case (`passed`/`failed`/`blocked`/`skipped` — this also advances the run's
   lifecycle phase and, on a passing result, is expected to add a `verifies` link back to the
   requirement), `test.run_get` checks current status without re-submitting results. The 4-phase
   lifecycle is `created` -> `in_progress` -> `completed`/`failed` -> `archived`.
6. `test.derive_from_requirement` asks the LLM adapter to propose a test-case skeleton from a
   requirement's acceptance criteria — use it as a starting draft, always review before
   `test.create`/`test.update`.
7. `artifact.search` finds related test cases or requirements by free text when you don't have an
   exact ID.
