---
name: ccb-approval-and-baseline
description: 'Use when recording architectural decisions (ADRs), tracking issues, running a Change Control Board approval, or creating a baseline in a ReqogniLoom workspace. Also triggers on everyday wording: a decision between alternatives or a change/withdrawal of one ("wir nehmen X statt Y", "fliegt raus", "statt X jetzt Y" -> ChangeRequest), and a request to freeze a state ("lege eine Baseline an", "friere den Stand ein", "Vergleichsstand", "snapshot for comparison") -> baseline.create with the current scope.'
---

# CCB Approval and Baseline Management

See [DOMAIN_MODEL.md](../../DOMAIN_MODEL.md) for the REQ-ID schema, trace-link types, and baseline
scopes referenced below.

> **Workspace-ID prerequisite:** every `workspace.get_context` call below passes a concrete
> `workspace_id` (from the session context, or obtained via `workspace.list` — which most thin
> plugin roles lack, so get the id from the orchestrating role that has it or ask the user).
> See DOMAIN_MODEL.md → "Workspace-ID prerequisite". Never call it without the id.

## Workflow

1. `workspace.get_context(workspace_id)` — learn the active state machine and rigor preset; a workspace defines
   its own set of legal transitions for requirements/architecture (e.g.
   `draft -> in_review -> approved -> baselined`) — never assume a fixed chain.
2. Record decisions with `adr.create`/`adr.update`; `adr.read` fetches a single ADR by ID when you
   need to check its current content before revising it. Use `adr.outdate` (reversible via
   `adr.reactivate`) for a decision that's no longer active but wasn't wrong when
   made; a superseded decision gets a new ADR, and
   the old one's status moves to `Superseded` with a `decides` TraceLink recorded from the new ADR
   to the old one (ReqogniLoom has no dedicated `supersedes` link type — `decides` is the
   established equivalent for ADR-to-ADR supersession). The old one stays on record either way.
   Track work items the same way: `issue.create`
   opens one, `issue.read` fetches a single issue by ID. The same lifecycle applies to
   `issue.outdate`/`issue.reactivate` for issue tracking —
   `issue.update` refines an existing issue record (e.g. status, severity) without touching its
   lifecycle state.
3. For a change that needs Change Control Board sign-off: `change_request.create` records what's
   changing and against which baseline, `change_request.update` refines the description/scope
   while it's still pending, and `change_request.read`/`change_request.query` fetch one by ID or
   search by criteria (e.g. to find one you started earlier without its exact ID) — check
   `baseline.get`/`baseline.compare` first to confirm you're evaluating against the right one;
   `baseline.list` finds the baseline to compare against when you don't already have its ID.
   ReqogniLoom enforces separation of duties server-side: you cannot approve a Change Request you
   created yourself, and `review.approve` against your own `change_request.create` is expected to
   be rejected, not something this skill pre-checks.
4. `review.list_pending` shows the approval queue; act on each with `review.approve`,
   `review.reject`, or `review.request_changes` (sends it back for rework without a final verdict).
5. Once a Change Request is approved, apply it with `requirement.update`/`architecture.update`/
   `diagram.update` (or `diagram.create` if the approved change introduces a new diagram) — first
   look up the current diagram with `diagram.get` (by ID) or `diagram.query` (by criteria) so you
   know what you're updating. `diagram.*` is the visual layer of the same architecture domain,
   update both when an approved change affects a diagram representation. Use
   `diagram.outdate`/`diagram.reactivate` the same way as ADRs/issues above when a diagram is
   superseded rather than wrong. A rejected or erroneous Change Request is tracked
   via `review.reject` or `change_request.outdate`/`change_request.reactivate`, never hard-deleted,
   mirroring the ADR philosophy above.
6. Once a batch of approved changes is stable, `baseline.create` snapshots the affected elements —
   deciding when a batch is baseline-worthy is a judgment call here, not something that happens
   automatically on approval.
7. Use `traceability.query` to see the existing link graph before changing an element,
   `traceability.suggest_links` to find candidate ADR/requirement/issue relationships you may have
   missed, and `traceability.create_link` to record one explicitly (e.g. a `decides` link
   between ADR versions when a supersession relationship needs to be captured by hand).
8. `artifact.search` locates the requirement/architecture/ADR/issue/Change Request you need when
   you don't have an exact ID.

## Change-impact review (before you approve)

- `change_request.impact_context` is the ONE read a reviewer needs: CR header, change set (with
  `lock_version`/revision/status), effective impact policy, latest analysis, findings with their
  effect chains, impact statistics, requirement coverage, test evidence and the typed warnings.
  The audit section stays empty and warns `audit_section_hidden` unless you hold the approver or
  admin role; item-level read rules are applied (`item_hidden` counts what was omitted).
- Run `change_request.analyze_impact` before `change_request.submit_for_review` when no fresh run
  exists for the current change set. In the `extended` preset the submit gate refuses a missing or
  stale run and a run with open findings or an incomplete traversal
  (`CHANGE_IMPACT_MISSING` / `CHANGE_IMPACT_STALE` / `CHANGE_IMPACT_OPEN_FINDINGS` /
  `CHANGE_IMPACT_INCOMPLETE`); under `standard` and `minimal` the same call does not block.
- `change_request.impact_findings` reads one page of the latest run's visible findings (filter by
  `disposition`); `change_request.impact_run` reads a single run — status, counters, fingerprints,
  truncation, error and provenance.
- `change_request.adopt_finding` adopts one finding's artifact into the change set (Editor+;
  idempotent re-adopt answers `created=false`, a contradicting `remove` row answers `CONFLICT`,
  a frozen change set `CHANGE_SET_FROZEN`). It is the one human-facing change-impact write that
  needs no human session, so it IS an MCP tool.
- Dispositions and the truncation waiver are **REST-only and human-only**: they require an
  interactive bearer session (the waiver additionally an OTP) and are **not** exposed over MCP.
  Adopt is deliberately not in this group. Settle a *disposition* from the UI, never by claiming
  an MCP call did it.
