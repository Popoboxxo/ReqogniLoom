---
name: risk-derivation
description: 'Use when identifying risks and linking them to the requirements or architecture elements they threaten in a ReqogniLoom workspace, manually or LLM-assisted from architecture. Also triggers when someone describes everyday risk signals such as a failure, outage, data loss, overload or a cost/maintenance burden ("kann ausfallen", "kostet CPU", "geht verloren", "merkt niemand", "Altlast") that should be recorded as a Risk.'
---

# Risk Derivation

See [DOMAIN_MODEL.md](../../DOMAIN_MODEL.md) for the REQ-ID schema and trace-link types referenced
below.

> **Workspace-ID prerequisite:** every `workspace.get_context` call below passes a concrete
> `workspace_id` (from the session context, or obtained via `workspace.list` — which most thin
> plugin roles lack, so get the id from the orchestrating role that has it or ask the user).
> See DOMAIN_MODEL.md → "Workspace-ID prerequisite". Never call it without the id.

## Workflow

1. `workspace.get_context(workspace_id)` — learn the active rigor preset (it affects which fields a risk record
   must carry, e.g. `extended` typically requires a documented likelihood/impact/mitigation
   triad).
2. Use `requirement.get`/`requirement.query` and `architecture.get`/`architecture.query` to
   understand the element you're assessing; `diagram.get`/`diagram.query` show its visual layout
   for additional context.
3. `artifact.search` and `traceability.query` surface risks that may already exist for a given
   element — don't duplicate.
4. `ai_derivation.derive_risks_from_architecture` asks the LLM adapter to propose candidate risks
   for a given architecture element — use it to seed a review pass, not as a final risk record;
   always assess likelihood/impact/mitigation yourself before recording anything.
5. Create the risk with `risk.create` (likelihood, impact, mitigation, and the linked
   requirement/architecture IDs); refine with `risk.update` as assessment matures, and `risk.read`
   fetches a single risk by ID when you already know which one you're revisiting. Risk-to-entity
   linking for the primary threatened element is driven by fields on the risk itself; use
   `traceability.create_link` directly (link_type `references` — the generic, unrestricted association;
   ReqogniLoom has no dedicated `related-to`/`conflicts-with` link type) when a risk needs an
   additional relationship beyond that primary one, and record the nature of the relationship in
   the risk's own description. `risk.outdate` is for a risk record created in
   error only, never as a way to "close" a risk that turned out real and mitigated — a mitigated
   risk stays on record with its mitigation documented.
6. Re-check `traceability.query` after any create/update to confirm the resulting link graph
   matches your intent.
