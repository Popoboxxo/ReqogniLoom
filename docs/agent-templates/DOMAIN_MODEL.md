# ReqogniLoom Domain Model (shared reference)

Every role and process skill in this directory links here instead of restating these concepts —
if you're updating one of them, update it here once, not in five places.

## Workspace-ID prerequisite (read before any workspace tool call)

`workspace.get_context` reports the active preset, workflow states and role **only when a concrete
`workspace_id` is passed**; called without it the response carries no preset, and you must not
infer one from a previous session. Every `workspace.get_context` mention in the skills and roles
that link here therefore means `workspace.get_context(workspace_id=<the resolved id>)`.

Resolve that id before the call:

- Use the concrete id from the user/task/session context (workspace UUID, an artifact link, the
  orchestrating session) when one is available.
- Otherwise obtain it via `workspace.list` — **most thin plugin roles do not have that tool**;
  only the `reqogniloom-support` role and the main/orchestrating session do. If your role has no
  `workspace.list`, ask the user for the id or get it from the orchestrating role that has it.
  Never call `workspace.get_context` with a placeholder or an invented id.

## REQ-ID schema
`REQ-L0-*` (Stakeholder Needs) through `REQ-L3-*` (Component-level requirements); `REQ-L4` is
reserved for Presentation. V-Modell chain: L0 Stakeholder Needs -> L1 System Requirements ->
L2 Subsystems -> L3 Components -> L4 Presentation. Never invent an ID yourself — the relevant
`create` tool assigns it; read it back from the tool response.

## Trace-Link-Typen (20)
Quelle ist `BUILTIN_LINK_TYPES` (`backend/link_types/builtin.py`); die Liste hier ist per Drift-Test
(`scripts/tests/test_client_plugin_parity.py`) dagegen abgesichert. Verwende exakt diese
lower-case, kebab-case Schlüssel mit `traceability.create_link`/`traceability.query` — jeder andere
Wert wird mit einem 400 (`Unknown link type`) abgelehnt. `*` bedeutet „jeder Artefakttyp“.

| Schlüssel | Bedeutung (DE) | Erlaubte Paare |
|---|---|---|
| `derives-from` | Ableitung | 5 Paare (u. a. Requirement→Requirement, Requirement→StakeholderNeed, StakeholderNeed→Requirement, …) |
| `decomposes` | Zerlegung | Requirement→Requirement, ArchitectureElement→ArchitectureElement, Document→WorkItem, WorkItem→WorkItem |
| `refines` | Verfeinerung | Requirement→Requirement |
| `satisfies` | Erfüllung | Requirement→Goal, StakeholderNeed→Goal, Requirement→ArchitectureElement |
| `performs` | Funktionszuordnung | ArchitectureElement→ArchitectureElement:function |
| `realizes` | Realisierung | Requirement→Goal |
| `allocated-to` | Zuweisung | Requirement→ArchitectureElement |
| `grouped-in` | Gruppenzugehörigkeit | Requirement→Group |
| `verifies` | Verifikation | TestCase→Requirement, TestCase→ArchitectureElement |
| `validates` | Validierung | TestCase→StakeholderNeed |
| `decides` | Entscheidung | Adr→* |
| `mitigates` | Risikominderung | Risk→Requirement, Risk→ArchitectureElement |
| `blocks` | Blockade | Issue→* |
| `resolves` | Lösung | *→Issue |
| `threatens` | Bedrohung | Risk→* |
| `documented-in` | Dokumentation | 8 Paare (u. a. Requirement→Document, StakeholderNeed→Document, ArchitectureElement→Document, …) |
| `evidences` | Beleg | 9 Paare (u. a. Document:conclusion→Requirement, Document:conclusion→ArchitectureElement, Document:conclusion→StakeholderNeed, …) |
| `depends-on` | Abhängigkeit | WorkItem→WorkItem |
| `references` | Verweis | 17 Paare (u. a. *→GlossaryTerm, *→Diagram, *→Icd, …) |
| `diagram-ref` | Diagrammbezug | Diagram→* |

Abgeschaffte Schlüssel (nur noch für Bestandsdaten, **nicht** für neue Links): `parent-child`,
`implements`, `documents`, `traces`, `uses-term`, `copy-of`. Sie werden beim Lesen auf
`derives-from`/`allocated-to`/`references` abgebildet; neue Aufrufe mit diesen Werten schlagen fehl.
`satisfies`, `refines` und `realizes` sind dagegen wieder aktive Built-ins mit engeren Paaren.

**No `conflicts-with`/`supersedes` link type exists.** An earlier taxonomy draft assumed both;
the `LinkType` enum was deliberately never extended with them (explicit product decision, see
`backend/traceability/audit/rules/coverage_consistency.py` — the two SE-Auditor rules that would
check them, `CONS-P9`/`CONS-P10`, are registered but marked `deferred` and never fire). Model a
"conflicts with" relationship via a Risk/Issue artifact describing the conflict instead of a
dedicated link type. Model "supersedes" via the artifact's own workflow status (`Superseded`)
plus a `decides` TraceLink from the new artifact to the old one — this is exactly what
`AdrService.transition_status` does automatically for ADRs; the old artifact stays on record, it
is not deleted. Create links explicitly with `traceability.create_link` when a `create`/`update`
call's own parameters don't already cover the link you need.

## 3 Rigor-Presets
`minimal` / `standard` / `extended` share the same data model but differ in which fields are
mandatory (`mandatory_fields`), which workflow states/transitions exist, and which optional
governance features (e.g. CCB approval, baseline-linkage enforcement) are active. Call
`workspace.get_context(workspace_id)` at the start of any session to learn the active preset before
deciding how much detail an artifact needs (see "Workspace-ID prerequisite" above for how to
resolve the id) — never assume a fixed set of states or required fields across workspaces.

## 3 Baseline-Scopes
Document / Project / Global — all three are one entity (`Baseline`) distinguished by scope. An
element already captured in an active baseline represents a frozen snapshot; changing it produces
a field-level diff against that baseline rather than silently overwriting history. Use
`baseline.compare` to see the diff before mutating a baselined element.

## Custom fields
A workspace may add fields beyond the core schema for a given artifact type. `custom_field.get`/
`custom_field.query` discover which apply, in addition to whatever the active rigor preset's
`mandatory_fields` already requires.

## Documents, work items and review milestones

Three related but distinct concepts — none is an alias of another:

- **`Document`** is a long-form artifact with its own lifecycle (draft → released), body, kind
  (Spec/Plan/AuditReport/Review/Concept/Conclusion/Guide) and freeze fields. It is what a
  projection renders to Markdown when document projection is enabled.
- **`WorkItem`** is a node in a plan's working state (Phase/Step/Milestone/OpenPoint/Checkpoint),
  with resume, checkpoints, heartbeat and `blocked_reason`. It tracks *work*, not a formal review.
- **`Milestone`** is review planning: a target date, status, review type (SRR/PDR/CDR/TRR/ORR/
  OTHER), an audit snapshot and an optional bound `Baseline`. `milestone.bind_baseline` and
  `milestone.record_audit` are the two operations that connect it to governance.

`WorkItem` with kind `Milestone` and the `Milestone` entity have **no automatic coupling**: a work
item node never creates a review milestone, and a milestone never advances a work item. Create and
link them explicitly when a plan needs both.
