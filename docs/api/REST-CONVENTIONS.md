# REST Cross-Cutting Conventions

Contracts that hold across the whole `/api/v1/` surface, rather than for one
endpoint. Each of them is something a client has to know and that the generated
OpenAPI schema does not state well enough on its own — either because it is
about *two* requests interacting, or because the honest answer is "this fails,
and that is correct".

**Related:** [MCP surface reference](MCP-SURFACE.md) · generated OpenAPI at
`GET /openapi.json` (JSON), `GET /api/schema/` (YAML, JSON via `Accept`) and
`/api/schema/swagger-ui/` — see §8.

---

## 1. Optimistic locking on `PATCH` — two paths, not one

A `PATCH` can be made conditional in **two** independent ways. The second one
(`expected_version` in the request body) predates the first and is documented
nowhere else; both must be known to use the feature correctly.

| Path | Where | Accepted shape | Stale answer |
|------|-------|----------------|--------------|
| **HTTP precondition** | `If-Match` request header | `*` or one or more **strong** entity-tags, e.g. `If-Match: "7"` / `"7", "8"` | `412 PRECONDITION_FAILED` |
| **Body field** | `expected_version` in the JSON body | integer ≥ 1 | `409 CONFLICT` |

### Precedence

`If-Match` wins. If both are present and disagree, the header is authoritative —
the standard HTTP mechanism is the only one an intermediary (cache, proxy,
gateway) can reason about, and it is the one the version is checked against
inside the service's row-locked transaction. Supplying a body
`expected_version` that contradicts the header is a client bug that the server
resolves in the header's favour rather than failing on.

### `If-Match` decision matrix (GH-1396)

The header is parsed into an explicit result; there is no "unparseable, so
pretend it was absent" fallback. **400** means the field-value is not a valid
`If-Match`, so the precondition could not be evaluated at all. **412** means it
was evaluated and does not hold.

| Header value | Answer |
|---|---|
| absent | no assertion — the body `expected_version` fallback applies |
| present but blank / whitespace | `400 INVALID_IF_MATCH` |
| `*` | `200` — existence check; no revision comparison, body field ignored |
| single strong tag equal to the current `ETag` | `200` |
| single strong tag not equal | `412 PRECONDITION_FAILED` |
| `W/"7"` (weak validator) | `412` — `If-Match` uses *strong* comparison (RFC 9110 § 13.1.1), so a weak tag can never match |
| `w/"7"` (lowercase prefix) | same as `W/"7"` — ABNF literals are case-insensitive, so this is a weak tag → `412`, not `400` |
| unquoted / unbalanced / garbage (`7`, `"7`, `garbage`) | `400 INVALID_IF_MATCH` |
| `"a,b"` (comma inside the quotes) | one opaque tag — the field is scanned, not split on commas — so a numeric `ETag` makes it a `412`, never a `400` |
| non-ASCII `obs-text` (`0x80`–`0xFF`) inside a tag | legal `etagc`, so still one tag rather than `400` |
| list (`"7", "8"`) | `200` when **any** strong tag equals the current `ETag`, else `412`; weak entries never match |
| list with a malformed entry | `400 INVALID_IF_MATCH` |
| `,` (a value that reduces to zero tags) | `400 INVALID_IF_MATCH` — a documented deviation, see below |

Two further rules the table implies:

* The comparison is against the resource's own current `ETag`, not against a
  re-parsed integer — so the `Baseline` route's ISO-timestamp tag compares
  correctly. When a list matches, the matching revision is still forwarded so
  the authoritative compare stays inside the service's row lock.
* Tags compare as opaque strings: `"07"` is not `"7"` and does not match it.

**One documented deviation.** RFC 9110 § 5.6.1 makes an *empty list* valid; here
a field-value that reduces to zero tags — a lone `,`, `,,`, or a blank header —
answers `400 INVALID_IF_MATCH` instead of acting as an empty list that matches
nothing (`412`). Empty *elements* remain legal padding (`"7",,"8"` is two tags);
only a value with no tag at all is rejected. The reason is client-side: `400`
tells the caller the header is useless, where `412` would advise re-reading a
representation that can never satisfy it. Do not rely on the RFC's empty-list
form against this API.

### Omitting both

A `PATCH` with neither header nor body field is **last-writer-wins**. That is
not an oversight: it is the behaviour for callers that do not track versions.

### Which resources — conditional requests are opt-in

Seven resources support them **on `PATCH`**:

| Resource | `ETag` on GET/PATCH | `If-Match` on PATCH | `412` declared |
|----------|--------------------|---------------------|----------------|
| `/api/v1/requirements/{id}/` | yes | yes | yes |
| `/api/v1/documents/{id}/` | yes (also on `POST /documents/` → `201`) | yes | yes |
| `/api/v1/work-items/{id}/` | yes (also on `POST /work-items/` → `201`) | yes | yes |
| `/api/v1/milestones/{id}/` | yes (also on `POST /milestones/` → `201`); both domain `POST` actions (`bind-baseline`, `record-audit`) emit the new tag and accept `expected_version` in the body (stale → `409`) | yes | yes |
| `/api/v1/test-cases/{id}/` (legacy alias `testcases`) | yes | yes | yes (`testcases` too) |
| `/api/v1/workspaces/{id}/` | yes | yes | yes |
| `/api/v1/baselines/{id}/` | yes — a `created_at` timestamp, not a counter | yes — evaluated *before* the `405` | yes |

`Document` is the one workflow-backed type whose **`POST .../transitions/`**
also honours the *entity* `ETag`: `DocumentService.transition_status` compares
`expected_version` against `Document.version`, so a stale strong tag answers
`412` and a stale body field `409`. Every other entity's `transitions/` POST
guards the `WorkflowItemState` revision (see the action table below), and the
Document `GET .../transitions/` therefore reports the entity revision as
`version` while preserving the workflow revision as `workflow_version`.

**On `PATCH`**, the six core artifact families below do not support conditional
requests: their `PATCH` emits no `ETag` and ignores `If-Match`. It still accepts
the `expected_version` **body** field (stale → `409 CONFLICT`), which is the
older, non-HTTP half of the same guarantee. Glossary terms and the legacy
`changerequests` spelling behave the same way. This is a statement about
`PATCH` only — the `POST` actions in the next subsection *do* evaluate
`If-Match`.

| Resource | `ETag` | `If-Match` on `PATCH` | `expected_version` |
|----------|--------|-----------------------|--------------------|
| `/api/v1/architecture/{id}/` | — | ignored | yes |
| `/api/v1/needs/{id}/` | — | ignored | yes |
| `/api/v1/adrs/{id}/` | — | ignored | yes |
| `/api/v1/risks/{id}/` | — | ignored | yes |
| `/api/v1/issues/{id}/` | — | ignored | yes |
| `/api/v1/change-requests/{id}/` (alias `/changerequests/{id}/`) | — | ignored | yes |
| `/api/v1/glossary/{id}/` | — | ignored | yes |
| `POST .../transitions/` | workflow revision in the response | yes, but means the **workflow** revision | yes, but means the **entity** version |
| `goal`, `main-goal` | — | see the action table below | not enforced (lineage-versioned; updates append a version) |
| `test-runs` | — | not declared — sending it is an unknown field (`400`) | — |

The `ETag` value is the entity's `version` counter, quoted (`"7"`) — the very
counter `expected_version` compares against, so the two can never disagree
about which revision is current. Entities without a `version` counter fall back
to a timestamp tag; that is the `Baseline` case.

A `PATCH` on a workspace that changes nothing the user recognises still advances
the counter: `version` is a concurrency token, not a content revision number
(see the note on `AuditableModel.version`).

### `POST` actions that evaluate `If-Match` (400/409 — never `412`)

Five `POST` actions evaluate the header even though their resource's `PATCH` is
not conditional. They guard the **workflow** revision, not the entity `ETag`, so
their answers differ from the `412` above:

| Action | `If-Match` | malformed value | lost precondition | `412` |
|--------|-----------|-----------------|-------------------|-------|
| `POST /api/v1/adrs/{id}/supersede/` | optional | `400 INVALID_IF_MATCH` | `409 CONFLICT` | never declared |
| `POST /api/v1/goals/{id}/outdate/` | optional | `400 INVALID_IF_MATCH` | `409 CONFLICT` | never declared |
| `POST /api/v1/goals/{id}/reactivate/` | optional | `400 INVALID_IF_MATCH` | `409 CONFLICT` | never declared |
| `POST /api/v1/main-goals/{id}/approve/` | optional | `400 INVALID_IF_MATCH` | `409 CONFLICT` | never declared |
| `POST /api/v1/change-requests/{id}/transition/` (alias `/changerequests/{id}/transition/`) | optional | `400 INVALID_IF_MATCH` | `409 CONFLICT` | never declared |

They emit no `ETag`: the guarded value is the `WorkflowItemState` revision,
which is only discoverable from the `version` key of that resource's
`transitions/` GET/POST response (see [`transitions/` is a different
lock](#transitions-is-a-different-lock)). Same header name as `PATCH`, different
lock, different status.

The single source of truth is `backend/rest_api/conditional_requests.py`:
`CONDITIONAL_REQUEST_OPERATIONS` for the `PATCH` contract and
`CONDITIONAL_ACTION_OPERATIONS` for these actions. The gate test
(`test_conditional_request_contract_1397.py`) asserts that every one of these
action paths declares **no** `412`, and that it either declares an `If-Match`
parameter or is explicitly named in that map — no silent middle ground. That is
why none of them declares `412`: the runtime never answers it on these routes.

### No `412` without `If-Match` (`#1397`)

The `412` a generated client retries on is only meaningful together with the
request header that produces it, so the contract pairs them:

* the OpenAPI document declares `412` on exactly the four `PATCH` operations
  above — five path entries, because `TestCaseViewSet` is routed twice — and
  declares an **optional** `If-Match` header parameter on exactly the same five;
* no operation outside that set declares `412`, and no other `PATCH` operation
  declares `If-Match`. Both directions are a contract bug: a `412` on a route
  that ignores the header advertises a failure a client cannot avoid, and an
  `If-Match` parameter on a `PATCH` that ignores it advertises protection the
  server does not give. The five `POST` actions documented above are the
  deliberate exception on the *input* side: they read `If-Match` (workflow
  revision) but answer `409`, so they are named in `CONDITIONAL_ACTION_OPERATIONS`
  and must never declare `412`.

The single source of truth is `backend/rest_api/conditional_requests.py`
(`CONDITIONAL_REQUEST_OPERATIONS`, `CONDITIONAL_ACTION_OPERATIONS`,
`UNSUPPORTED_CONDITIONAL_FAMILIES`); it also produces the conditional-request
paragraph of the published schema description.
`backend/rest_api/tests/test_conditional_request_contract_1397.py` regenerates
the schema in-process and fails if the document and that module disagree. Adding
an entry to `CONDITIONAL_REQUEST_OPERATIONS` requires the route to actually
evaluate the header (`ETagMixin.check_if_match` /
`ETagMixin.resolve_expected_version`) **and** to emit the `ETag` its clients
condition against.

**Why only these four.** They are the only resources whose `ETag` derives from a
monotonic `version` counter (or, for the immutable `Baseline`, a stable
timestamp) that `expected_version` already compares against — an `ETag` and a
body field therefore can never disagree about which revision is current.
Retro-fitting `ETag`/`If-Match` onto the six core artifact families would add a
write precondition to six ViewSets with no client demand: a stale header would
start refusing writes that answered `200` before. That is a behaviour change,
not a contract-honesty fix, so those families remain explicitly *not*
conditional. For the same reason `UNSUPPORTED_CONDITIONAL_FAMILIES` enumerates
those six families (plus glossary terms and the `changerequests` alias) and
makes **no** claim about the whole API: 36 other `PATCH` operations declare
neither `412` nor `If-Match` and are covered by the inverse gate instead.

### `transitions/` is a different lock

`POST /api/v1/<entity>/{id}/transitions/` accepts `expected_version` and
`If-Match` too, and they mean the **workflow** revision
(`WorkflowItemState.version`), not the entity's `ETag`. Both revisions are
included in the GET and POST responses so the value is discoverable. A stale
value answers **`409 CONFLICT`**, deliberately different from the `412` a
stale `If-Match` on `PATCH` answers — same header, two different things, two
different status codes, on two routes of the same resource. An intermediary
that normalises 412 to 409 (or vice versa) will mis-handle one of them.

The header is parsed by the same parser as on `PATCH`, with the same
`400 INVALID_IF_MATCH` for a blank/malformed value; only the *mismatch* answer
differs (409 here, 412 there). A tag list is compared against the workflow
revision on this route. The dedicated special routes (`/adrs/{pk}/supersede/`,
`/change-requests/{pk}/transition/`, …) share that mapping but cannot resolve
the current workflow revision up front, so they treat a tag list as a
mismatch.

Two further traps on that route:

* the workflow revision is **not derivable**. Nothing in the workflow graph,
  the item's fields or the entity ETag reveals it; the only sources are the
  `version` key of the GET and POST responses. A client must be *handed* one.
* the transition response embeds the refreshed entity, which keeps **its own**
  version under its own key (e.g. `body["requirement"]["version"]`). That is
  the number for a subsequent `PATCH`; the top-level `body["version"]` is the
  workflow revision. Two different numbers with two different meanings in one
  response.

Omitting both on `transitions/` stays supported and is last-writer-wins. A
non-numeric revision is a `400`, not a permanent `409`.

---

## 2. Read-only fields on `PATCH` → `400 VALIDATION_ERROR`

Server-owned and privilege-shaped fields cannot be set through `PATCH`. This is
correct, deliberate behaviour — these keys used to be dropped by the serializer
without a word while the request still answered `200`, so a cross-workspace move
or a mass-assignment attempt *looked* like it had succeeded
([#269](https://github.com/Popoboxxo/ReqogniLoom/issues/269) finding 5).

| Field | `PATCH` answer |
|-------|---------------|
| `workspace_id` | **`400 VALIDATION_ERROR`** — `'workspace_id' is read-only and cannot be set via PATCH.` |
| `id`, `uid`, `version` | `400` — same rule |
| `artifact_id`, `tenant_id`, `created_at`, `updated_at`, `created_by_id`, `modified_by_id` | `400` — same rule |
| `is_admin` | `400` — same rule |
| `status` | `400` with a *different* message: `status cannot be changed via PATCH; use POST .../transitions/ with a target_state instead.` A `status` that is a verbatim echo of the current value is accepted and ignored, so a client may round-trip what it read. |
| any key the serializer does not declare | `400` — `Unknown field '<key>'.` |

`workspace_id` is the one worth calling out, because it is the natural thing to
send when a client holds a stale workspace handle: an entity cannot be moved
between workspaces with `PATCH`. `change_reason` and `custom_fields` are
additionally accepted on every entity regardless of whether the serializer
declares them, because the detail panels send them on every save.

This applies to the workflow-backed entity ViewSets — `Requirement`,
`StakeholderNeed`, `ArchitectureElement`, `TestCase`, `Adr`, `Risk`, `Goal`,
`MainGoal`, `Issue`, `ChangeRequest`, `GlossaryTerm`.

---

## 3. Baselines: `workspace_id` is not optional

**Use the nested route.** It cannot be called without the workspace, so it
cannot be called wrong:

```
GET  /api/v1/workspaces/{workspace_id}/baselines/
POST /api/v1/workspaces/{workspace_id}/baselines/
```

The flat route exists for backward compatibility (older frontend and MCP
callers use the query parameter) and requires the parameter explicitly:

```
GET  /api/v1/baselines/?workspace_id={workspace_id}
POST /api/v1/baselines/           # workspace_id in the body
```

Calling the flat list route **without** `workspace_id` answers **`404`**, not
`400`. That is misleading — it reads as "baselines do not exist" rather than
"you forgot a parameter" — and it is a real defect in the response, tracked
alongside the misleading-message theme in
[#460](https://github.com/Popoboxxo/ReqogniLoom/issues/460).

Root cause, for whoever fixes it: `BaselineViewSet.list` runs the **preset gate
first**, and the gate's workspace fallback is
`request.query_params["workspace_id"] or str(auth_ctx.tenant_id)` — with no
query parameter it feeds the **tenant id in where a workspace id belongs**, the
feature lookup finds no such workspace, and the gate raises `Http404`. The
parameter validation (`parse_workspace_id`, which does produce a proper
`400 VALIDATION_ERROR`) only runs afterwards. Reordering the two would change
which of two simultaneous errors a caller sees, so the fix has to be in the
gate's fallback, not in the ordering.

**Do not work around it.** There is no tenant-wide baseline list: baselines are
workspace-scoped, and the preset gate is per workspace. Pass the workspace.

Baselines are additionally **immutable**: `PATCH` answers `405`, and a baseline
is finished by creating a new one. Its `ETag` is a `created_at` timestamp
rather than a version counter, for that reason — and the `If-Match` precondition
is evaluated *before* the immutability answer, so a stale tag on a baseline
`PATCH` answers `412` (the resource changed under the client) while a current
tag or no header answers `405`. A malformed header is the same
`400 INVALID_IF_MATCH` as everywhere else.

### Preset-gated endpoints — documented, never silently opened

Some routes exist only where the workspace's active **rigor preset** enables
their feature key. The runtime check is `PresetGateMixin` +
`preset_endpoint_key`; baselines (`preset_endpoint_key = "baselines"`) are the
worked example:

| Preset | `baselines` | `GET /api/v1/baselines/?workspace_id=…` |
|--------|-------------|------------------------------------------|
| `minimal` | off | `404` |
| `standard` | on | `200` |
| `extended` | on | `200` |

A preset-disabled route answers **`404`**, not `403` — the endpoint does not
exist for that workspace, so its absence must share the status, the `NOT_FOUND`
error code and the envelope shape of an unknown route or unknown id. It does
share those three things, but **not** the same `message`:

* the preset gate (1), an unknown/foreign workspace (2) and the flat route's
  missing `workspace_id` answer the generic route-miss text — *"The requested
  API endpoint does not exist."* (`rest_api/not_found.py`, GH-443);
* an unknown baseline id (3) answers *"Baseline not found"*
  (`BaselineNotFoundError`, forwarded by `_service_error_response`).

So the response is *not* byte-identical across the causes, and a 404 here means
**"not available here"**, never **"does not exist"**: the same baseline id can
answer 404 under `minimal` and resolve under `standard`, or 404 for a foreign
tenant and resolve for its owner. Do not treat a 404 as proof of absence and do
not rely on the message being the same for all three causes. The flat collection
route adds one more cause: a missing `workspace_id` makes the gate fall back to
the caller's tenant id, resolves no workspace, and therefore answers `404` in
**every** preset (see above).

Two rules follow:

* **The schema states the gate.** Since #1380 the generated OpenAPI description
  of `/api/v1/baselines/` (`GET` and `POST`) and `/api/v1/baselines/{id}/`
  (`GET`) names the preset condition and carries a dedicated `404` response
  describing all three causes; `GET /api/v1/baselines/` declares
  `workspace_id` as a **required** query parameter. A generated client can
  therefore see that the call may legitimately 404 without the resource being
  absent, and can supply the parameter the gate needs.
* **A gate is never silently opened to make the schema true.** The honest fix
  for "the document advertises an endpoint that 404s" is to document the
  condition, not to remove the gate. Changing a preset gate is a product
  decision that goes through the preset registry (`presets/registry.py`), never
  a side effect of an API-contract change.

---

## 4. TraceLink endpoints: which UUID `source_id` / `target_id` expects

`POST /api/v1/tracelinks/` takes `source_id`, `target_id` and `link_type`.
**`pl_tracelink` has no `source_type` / `target_type` column** — endpoint types
are resolved through the union table `pl_artifact`, and the row stores
**Artifact UUIDs**.

Every specialized table owns its own primary key *and* a backing `Artifact` row
with a **different** primary key. Both ids are valid inputs; the server
resolves either one and stores the Artifact UUID.

| You pass | What the server resolves | Stored as |
|----------|--------------------------|-----------|
| the **sub-type entity id** — what `GET /api/v1/requirements/` returns as `id` | the entity's `artifact_id` | the Artifact UUID |
| the **backing Artifact id** — what existing TraceLink rows and `GET /api/v1/artifacts/{id}/` return | itself, unchanged | the Artifact UUID |

The two forms are interchangeable, and passing the sub-type id is usually
easier: the id you just read from the entity's own `GET` is the id you send.
A client never has to look up the `artifact_id` separately.

```bash
# Both of these create the same link.
curl -X POST "$API/api/v1/tracelinks/?workspace_id=$WS" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"source_id": "<Requirement.id>",       "target_id": "<ArchitectureElement.id>", "link_type": "decomposes"}'

curl -X POST "$API/api/v1/tracelinks/?workspace_id=$WS" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"source_id": "<Requirement.artifact_id>", "target_id": "<ArchitectureElement.artifact_id>", "link_type": "decomposes"}'
```

The response's `source_id` / `target_id` are always the **Artifact** UUIDs,
whatever you sent. Read them from the response if you need to chain further
calls.

Resolution is registry-driven (`persistence/artifact_backing.py`,
`ARTIFACT_TYPE_MODELS`) and tenant-scoped: each probe reads a subtype table's
own primary key through its tenant-filtering manager, so a foreign-tenant id
matches nothing and answers `404 NOT_FOUND` without leaking existence.

### Cross-reference: #1075

Until [#1075](https://github.com/Popoboxxo/ReqogniLoom/issues/1075) landed, the
resolution was a hand-maintained probe list. It listed `Requirement`,
`ArchitectureElement`, `TestCase`, `StakeholderNeed`, `Adr`, `Goal`, `MainGoal`,
`Risk` and `Issue` — and **not** `Icd`, which is why an ICD that
`GET /api/v1/icds/{id}/` returned as `200` was a `404` link endpoint. The same
divergence affects every artifact-backed type; ICD only exposed it first because
its serializer returns no `artifact_id` field at all.

**The contract documented above is the post-#1075 contract**, and it is the
stable one: the resolution is registry-driven, so a newly added artifact-backed
type resolves without anyone remembering to add it to a list. If you are reading
this on a build older than #1075, treat "Icd resolves" as not yet true and pass
`artifact_id` instead.

### Reading links: `source_id` is an Artifact id, not an entity `id` (#1270)

A link's `source_id` / `target_id` are **Artifact** UUIDs — the same space as an
entity's `artifact_id`, **not** its `id`. Joining a Requirement's `id` against a
link's `source_id` matches nothing and silently yields wrong coverage (a QA run
read "100 % orphans" instead of ~0.7 %). Link reads therefore also expose the
unambiguous, read-only aliases `source_artifact_id` / `target_artifact_id`; the
original keys keep their values.

| Field | Value |
|-------|-------|
| `source_id` / `target_id` | the stored Artifact UUIDs (backward compatible) |
| `source_artifact_id` / `target_artifact_id` | the same values, unambiguous names |

Join trace links against `artifact_id` (or `source_artifact_id`), never against
an entity's `id`.

### The three identifiers, and when each is stable (#1261)

| Identifier | Scope | Use it for | Survives ReqIF re-import? |
|------------|-------|------------|----------------------------|
| `uid` (e.g. `REQ-001`) | workspace-local, human-readable | display, prose, traceability docs | **no** — reassigned on import into another workspace |
| `id` | the entity row's primary key | the entity's own API paths (`/requirements/{id}/`) | no |
| `artifact_id` | the canonical Artifact UUID | TraceLink endpoints, cross-workspace references, exports | **yes** |
| `global_uuid` | read-only alias of `artifact_id` (#1261) | display the stable UUID as an attribute | **yes** |

`global_uuid` can be displayed but never set. The workspace-local `uid` is the
human-readable label; the global UUID is the durable reference. See
[#1270](https://github.com/Popoboxxo/ReqogniLoom/issues/1270) and
[#1094](https://github.com/Popoboxxo/ReqogniLoom/issues/1094).

### Allowed link pairs: the matrix is part of the contract (#2349)

`POST /api/v1/trace-links/` validates `link_type` against the workspace's
link-type catalog, so an unsupported endpoint pair is a `400` whose message
names the allowed pairs. That matrix is also published in the OpenAPI
description of the `TraceLinkRequest.link_type` property (generated from
`backend/link_types/builtin.py`), and
`GET /api/v1/workspaces/{workspace_id}/link-type-definitions/` returns the
effective per-workspace catalog. A pair side without a sub-type tag matches
every `Typ:Subtag` of that type; `*` matches anything.

The V-model chain is expressible in both directions:

| Edge | Link type | Allowed since |
|------|-----------|---------------|
| `StakeholderNeed -> Requirement` | `derives-from` | #2349 |
| `Requirement -> StakeholderNeed` | `derives-from` | always (existing data, AI derivation) |
| `Requirement -> ArchitectureElement` (subsystem, component, function, ...) | `satisfies` | #2349 (was `:function` only, #877) |

---

## 5. VCRM is MCP-only

The **Verification Cross Reference Matrix** (COMP-TE-004,
[#410](https://github.com/Popoboxxo/ReqogniLoom/issues/410)) is available
**only through MCP**, as the tool `traceability.vcrm`. There is deliberately no
REST counterpart:

| | |
|---|---|
| MCP tool | `traceability.vcrm` |
| Parameters | `workspace_id` (required), `format` = `json` (default) \| `csv` |
| REST route | **none** |
| OpenAPI operations mentioning `vcrm` | **0** |

No route, view, serializer or OpenAPI source under `backend/rest_api/**`
mentions `vcrm` (the only case-insensitive hits are two prose comments in
`rest_api/tests/`), so no REST route and no generated OpenAPI operation
mentions it. A client searching only the REST documentation will not find the
capability — that is the trap
[#1085](https://github.com/Popoboxxo/ReqogniLoom/issues/1085) point 5 reports.

VCRM is an agent-facing aggregate (requirement × component × test case ×
result), not a CRUD entity, so it owns no REST collection. The canonical
description of where VCRM lives is
[MCP surface reference § 6](MCP-SURFACE.md#6-vcrm--a-capability-with-no-rest-route),
which also records that the PDF variant `export_vcrm_pdf()` is implemented and
tested but intentionally reachable from no transport (unused-by-design). This
section is the REST-side statement of the same decision, so the asymmetry is
visible from both documents and neither contradicts the other.

VCRM is one entry in a larger, *measured* classification, and a REST reader
should know it exists rather than concluding the docs are incomplete:
**`backend/mcp_server/tests/entity_surface_matrix.py`** is the authoritative
map of which MCP tool has which REST twin, which tools and write operations are
single-transport **by design** (with the reason and the issue), and which are
still **OPEN** (measured, not yet classified). Both directions are gated:
`test_entity_surface_parity.py` classifies the whole tool catalogue,
`test_rest_write_surface_parity.py` classifies every `post`/`put`/`patch`/
`delete` operation in the drift-gated operations inventory. See
[MCP surface reference § 6.1](MCP-SURFACE.md#61-the-three-bucket-model-and-where-it-lives)
for the bucket tables and the current counts. A route that appears in neither
`TOOL_REST_TWINS` nor `REST_WRITE_ONLY_BY_DESIGN` and is not in the OPEN
baseline fails CI — so "no MCP tool yet" is a recorded state, never an
oversight.

---

## 6. List responses: one pagination envelope

Every list/collection endpoint under `/api/v1/` — the workflow-backed entity
ViewSets, `/users/`, `/api-keys/`, `/reviews/`, `/reviews/pending/`,
`/link-type-defaults/` and the workspace-scoped link types — answers with the
same offset envelope:

```json
{
  "count": 42,
  "next": "…?page=3",
  "previous": "…?page=1",
  "page_size": 25,
  "max_page_size": 100,
  "results": [ /* … */ ]
}
```

`page` (1-based) and `page_size` (default 25, hard-capped at 100) are the query
parameters. The effective `page_size` and the ceiling `max_page_size` are echoed
so a client can tell a *capped* page from a *short last* page.

Both parameters fail the same way. A value that cannot be used at all answers
**400 `VALIDATION_ERROR`** with a `page` / `page_size` entry in `error.details`
(never a silent default, never a silent clamp to 1):

* `page_size`: `0`, negative and non-numeric values.
* `page`: `0`, negative, non-numeric and empty values.

A value above the `page_size` ceiling is clamped to it and the applied value is
echoed. A **well-formed but out-of-range `page`** — `?page=999` on a one-page
result — is *not* malformed: it answers **404** (`{"detail": "Invalid page."}`
via `rest_api.serializers.StandardPagination`) because the request asks for data
that does not exist. `?page=last` resolves to the final page. Neither status is
ever a 500.

Endpoints that are
not paginated at all (e.g. `/admin/theme-palettes/`, `/audit/rules/`,
`/admin/rate-limits/global/`) declare no pagination parameters and reject
`page`/`page_size` with the same 400 instead of ignoring them.

The endpoints that page themselves instead of using `StandardPagination`
(`/search/`, `/requirements/<id>/history/`, the workspace memory list and
`/permission-mismatches/`) parse `page` through the same shared helper
(`rest_api.query_params.parse_page`), so an unusable page answers the same 400
with the same `details` entry.

### `/users/` — a completed breaking transition

`GET /api/v1/users/` used to return a **bare JSON array** and ignored
`page`/`page_size`, unlike every other list endpoint. It now returns the
envelope above (audit finding INT-05, AUD-2026-09-074). This is a **breaking
change** for a client that assumed an array:

* The in-repo consumers were migrated with it — `frontend/src/api/users.ts`
  requests `?page_size=100` and reads `results`, and
  `e2e/tests/user-management.spec.ts` accepts the envelope.
* A consumer that still reads the response body as a top-level array must switch
  to `body.results`. `count`/`next`/`previous` stay additive for clients that
  already read them.

---

## 7. Path spelling: canonical kebab-case, aliases keep working

Multi-word collection paths use **kebab-case** as the canonical spelling. Every
resource whose spelling was historically mixed is registered under **both**
forms — the canonical path and a backward-compatible alias — so no existing
client breaks and new clients have a single rule:

| Canonical (kebab-case) | Backward-compatible alias |
|------------------------|---------------------------|
| `/api/v1/test-cases/` | `/api/v1/testcases/` |
| `/api/v1/trace-links/` | `/api/v1/tracelinks/` |
| `/api/v1/test-runs/` | `/api/v1/testruns/` |
| `/api/v1/main-goals/` | `/api/v1/maingoals/` |
| `/api/v1/change-requests/` | `/api/v1/changerequests/` |

Both spellings resolve to the **same** `ViewSet` and the **same** objects —
neither is a separate implementation, a second serializer or a second service.
New clients should use the canonical column; the alias column is frozen (it
exists for compatibility and is not a place to add new routes). §1 names the
canonical spelling and the tests cover both forms resolving identically.

---

## 8. OpenAPI access points and content types

The generated OpenAPI 3 document is reachable four ways. All are **public** (no
Bearer token / tenant context required):

| URL | Format | `Content-Type` |
|-----|--------|----------------|
| `GET /openapi.json` | JSON | `application/vnd.oai.openapi+json` |
| `GET /api/openapi.json` | JSON | `application/vnd.oai.openapi+json` |
| `GET /api/schema/` | YAML by default; JSON with `Accept: application/json` | `application/vnd.oai.openapi` (YAML) / `application/vnd.oai.openapi+json` (JSON) |
| `GET /api/schema` | same as `/api/schema/` | same |

`/openapi.json` is the canonical machine-readable document for SDK generators
that cannot consume YAML. `/api/openapi.json` is an alias — it matches the path
the auth middleware's exemption list (`auth_tenancy.middleware`) already carries,
and the path the SE requirements name. `/api/schema/` is kept unchanged as the
YAML entry point.

Because `APPEND_SLASH` is disabled project-wide (CR-03), the non-trailing
`/api/schema` had no redirect to fall back on and used to 404; it is therefore
routed explicitly and now answers directly.

The `Content-Type` is set on both renderers, so a strict client (one that refuses
to parse a body whose media type it does not recognise) can consume the document
without a special case.

### `operationId` renames (`#1388`)

drf-spectacular derives an `operationId` from the path tokens plus the action;
path variables are stripped, so a collection route and its detail route tokenise
to the same prefix and both fell back to `retrieve`. The collision resolver then
appended `_2` to whichever path sorted **second** — an order-dependent artefact,
not a stable identifier. Eight collection operations carried an explicit,
method-shaped id from that fix:

| Old (colliding, order-dependent) | New (stable) | Operation |
|---|---|---|
| `attribute_catalog_retrieve` / `attribute_catalog_retrieve_2` | `attribute_catalog_list` | `GET /api/v1/attribute-catalog/` |
| `attribute_defaults_retrieve` / `attribute_defaults_retrieve_2` | `attribute_defaults_list` | `GET /api/v1/attribute-defaults/` |
| `attribute_migration_runs_retrieve` / `attribute_migration_runs_retrieve_2` | `attribute_migration_runs_list` | `GET /api/v1/attribute-migration/runs/` |
| `diagrams_retrieve` / `diagrams_retrieve_2` | `diagrams_list` | `GET /api/v1/diagrams/` |
| `icds_retrieve` / `icds_retrieve_2` | `icds_list` | `GET /api/v1/icds/` |
| `interviews_retrieve` / `interviews_retrieve_2` | `interviews_list` | `GET /api/v1/interviews/` |
| `requirements_acceptance_criteria_retrieve` / `requirements_acceptance_criteria_retrieve_2` | `requirements_acceptance_criteria_list` | `GET /api/v1/requirements/{id}/acceptance-criteria/` |
| `workflow_defaults_retrieve` / `workflow_defaults_retrieve_2` | `workflow_defaults_list` | `GET /api/v1/workflow-defaults/` |

P2.11 (`m-3`) extended the same rule to the review queue, whose three
routes all publish `*_retrieve`-shaped ids while being list operations:

| Old (misleading) | New (stable) | Operation |
|---|---|---|
| `reviews_retrieve` | `reviews_list` | `GET /api/v1/reviews/` |
| `reviews_pending_retrieve` | `reviews_pending_list` | `GET /api/v1/reviews/pending/` |
| `workspaces_reviews_pending_retrieve` | `workspaces_reviews_pending_list` | `GET /api/v1/workspaces/{workspace_id}/reviews/pending/` |

The left column is the whole old pair, not two names a client could rely on: the
un-suffixed id belonged to the collection only because of sort order, and `_2`
belonged to the detail for the same reason. No deliberately assigned identifier
broke — the only thing that changed is that the collection method now says
`list` (what it always did) and the detail keeps the un-suffixed `retrieve`.
Generated clients that pinned a `_2` name should re-generate; the table maps
both sides.

---

## 9. `memory.ask` on REST — a write-gated read with an explicit degradation state

`POST /api/v1/workspaces/{workspace_id}/memory/ask/` (view
`WorkspaceMemoryAskView`, route name `workspace-memory-ask`) is the REST mirror
of the MCP tool `memory.ask`
([MCP surface reference § 4](MCP-SURFACE.md#4-the-memory-group-in-full)).
Before [#1155](https://github.com/Popoboxxo/ReqogniLoom/issues/1155) Aspekt 1 the
capability existed only over MCP; this route closes that asymmetry. Both
transports delegate to the same `MemoryEntryService.ask`, so they share one
validation, one `MemoryPolicy` and one answer shape — the REST body is not a
second implementation.

### Request

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `query` | string | **yes** | Non-blank; at most 10000 characters (`MAX_ASK_QUERY_CHARS`). |
| `artifact_id` | UUID | no | Aims the question at that artifact's scope; the service resolves the owning workspace itself, so the workspace path segment is still required. |
| `reasoning_level` | string | no | One of `minimal` / `low` / `medium` / `high` / `max` (`VALID_REASONING_LEVELS`). |

A missing or blank `query`, an unknown `reasoning_level` or a malformed
`artifact_id` answers **`400 VALIDATION_ERROR`** before any backend call.

### Response

```json
{
  "answer": "…",
  "generated_at": "2026-10-06T12:34:56.789012+00:00",
  "backend": "honcho",
  "degraded": false,
  "detail": ""
}
```

Field-for-field the MCP payload; `generated_at` is ISO-8601. `derivation_status`
does **not** appear here: it is a `MemoryDigest`-only signal and the MCP tool
does not emit it either, so adding it on REST alone would break the mirror.

### Authorization is the WRITE gate

The route is a `POST`, so the default `RbacPermission` maps it to
`Operation.WRITE` and fails closed: a Viewer-role member is denied **`403`
before the handler runs**, and an API key on the `read_only` capability tier is
denied independently of RBAC. The MCP tool is write-gated the same way
(`_WRITE_TOOL_PREFIXES`) — the call drives a generative LLM, so "it only reads"
is not a reason to let a read-only credential spend tokens. Inside the service
`MemoryPolicy` additionally fences the workspace/artifact scope.

### No `memory.write` rate limit — deliberately

`memory.ask` is **not** charged to the `memory.write` fixed-window limiter
(`memory.ratelimit`, `MEMORY_WRITE_RATE_LIMIT_PER_HOUR`, default `60`): that
counter is a writes-per-hour quota guarding the persistence + embedding budget,
while `ask` stores nothing. Charging it would silently redefine an
admin-configured knob and let question-asking starve legitimate writes. The MCP
path enforces no such limit either, so a REST-only limit would be asymmetric
across transports and trivially bypassed through the other one. Cost is bounded
instead by the WRITE gate, the transport throttles and `MEMORY_ASK_TIMEOUT`. A
dedicated ask quota, if ever wanted, belongs in `MemoryEntryService.ask` so both
transports inherit it.

### F9: `degraded` and an empty `answer` are different states

`degraded` is the field to inspect before trusting `answer`:

* `degraded: true` — the engine could not answer (no dialectic surface on this
  backend, unreachable engine, unknown scope). `detail` names the cause as
  `engine_error:<ClassName>`, `unknown_scope:<ClassName>` or
  `"no dialectic engine"`, and never carries user data.
* `degraded: false` with an empty `answer` — a genuine "nothing known".

`ask` never raises and never answers `500` for a backend-side failure; a failing
backend degrades into the flag, exactly like `digest`. On `pgvector`, which has
no generative engine, this degradation is the normal shape, not an error.

---

## 10. Hard `DELETE` stays — the detail UI offers an outdated transition instead

`DELETE /api/v1/{resource}/{id}/` remains on every workflow-backed artifact type
(requirements, needs, adrs, risks, issues, testcases, architecture) and on the
MCP surface. It is a **soft** delete: the row survives and moves to the
workflow's outdated-equivalent state (`state_meta: {…: {is_outdated_equivalent:
true}}`, e.g. `deprecated`, `Superseded`, `wontfix`, `Closed`), and the list
endpoints hide it unless the caller opts in with `?include_outdated=true`
(`?include_deleted=true` is the deprecated alias — see the horizon table below).

The endpoints exist for **admin / data-hygiene / automation** callers (scripts,
migrations, MCP agents) that decide server-side to retire an artifact. They are
deliberately **no longer offered from the artifact detail UI** (decision D6):
the detail form's destructive button is gone and has been replaced by a
"Veralten" action that runs the artifact's own workflow transition to the
outdated-equivalent target. Consequences:

* Retiring an artifact from the UI now goes through `POST
  /api/v1/{resource}/{id}/transitions/` (role / `change_reason` / signature
  gates enforced by the WorkflowEngine), not through `DELETE`.
* A `DELETE` is still a valid API/MCP call and behaves exactly as before — the
  visibility change is purely client-side.
* List visibility is uniform across artifact types: `?include_outdated=true`
  reveals outdated rows, and every artifact list offers the same opt-in toggle
  plus an "outdated" row badge.

### `include_outdated` is canonical — `include_deleted` is a deprecated alias

`DELETE` is a soft delete, so the state a row lands in is the workflow engine's
**outdated** state — not "deleted". The query parameter names that state, and
only that name is guaranteed:

| Parameter | Status | Horizon |
|-----------|--------|---------|
| `?include_outdated=true` | **canonical** — use this | none (permanent) |
| `?include_deleted=true` | *deprecated* alias, accepted for compatibility | **supported through `1.11.0` (inclusive); removal no earlier than `1.12.0`** — deprecated as of `1.9.0` (`VERSION` 1.9.0-beta.6) |

* **Precedence:** when a client sends both, `include_outdated` wins, so a
  caller mid-migration can send both without the alias silently overriding the
  intent. An unparseable value on *either* key is still a `400
  VALIDATION_ERROR` at the transport boundary.
* **No other difference:** both keys resolve to the same parser
  (`parse_include_outdated`) and the same result; the alias is a wire-name
  alias, not a second code path.
* **Removal is a breaking change** and is announced in the release notes for the
  version that drops it — never silently. Until then, clients that still send
  `include_deleted` keep working unchanged.
* The MCP surface has always used `include_outdated`; it exposes no alias.

### Search: outdated hits are excluded by default (P6 / D13)

`GET /api/v1/search/` and MCP `artifact.search` now exclude hits whose backing
artifact is outdated when `include_outdated` is omitted/false — before P6 most
types returned them. `?include_outdated=true` / MCP `include_outdated: true`
restores them; each hit then carries `status` (projected workflow status,
`outdated` here) and `outdated` (bool), which are present on every hit.
`total_count` counts only the hits returned. No alias was introduced *for the
behaviour change*: the endpoint accepts the shared parser's pre-existing
`include_deleted` alias, declared deprecated in OpenAPI, and an unparseable
value on either spelling answers `400`. Limitation: on Qdrant and on the
degraded pgvector fallback the semantic leg discards outdated rows before this
filter, so `include_outdated=true` restores an outdated hit there only when a
keyword leg also matched it.

---

## 11. Suggestion inbox — agent-keyed writes, `409 PRODUCER_CONTEXT_REQUIRED`

The suggestion inbox (`GET /api/v1/suggestions/`, accepted/rejected via
`POST /api/v1/suggestions/{id}/accept/` / `.../reject/`) is the human-readable
side of the ADR-019 loop. In the UI it is the **"Suggestions" mode of
`ReviewsView`** — there is no second page or route. Two facts a client (and a
human reviewer) has to know:

* **Suggestions are produced by an agent, never by the human UI.** Producing a
  proposal requires an authenticated **`reqlo_*` API key that resolves to
  `actor_type="agent"`**: an agent-principal key with a write-capable scope, or
  a user-principal plugin key issued with the explicit `author` scope. A
  user-principal key with the legacy `write` or `admin` scope stays
  `actor_type="user"` and is **refused** by `require_producer_context` (the M2
  proposal stamp requires an agent actor). A human bearer token or session has
  no key id and is refused **fail-closed** with `409 PRODUCER_CONTEXT_REQUIRED`,
  as is a read-only key. That is by design (Zusage 7(f)): an unstamped,
  unreviewed proposal must never be attributed to a person. The MCP side raises
  the same error (`suggestion` tool group), so the guarantee is
  transport-independent. Deciding (accept/reject) still requires a human/user
  key — an agent key may never confirm its own proposal.
* **The inbox is already reachable** — it is the mode toggle on the review
  surface (`reviews-suggestions-mode-toggle`), with an accompanying hint that
  names the agent path. An **empty inbox is expected** on a workspace that no
  agent has proposed into; it is not a broken feature.

An agent may not accept or reject **its own** proposal: that answers
`403 PERMISSION_DENIED` (`AgentSelfConfirmError`). Accept/reject require the
`WRITE` operation (editor/approver/admin); reading the inbox is `READ`
(viewer included).

---

## 12. Multi-field validation errors — one problem speaks, many problems list

An endpoint that validates several fields at once must never force a caller
into one round trip per mistake. `POST /api/v1/api-keys/` is the reference
implementation
([#1439](https://github.com/Popoboxxo/ReqogniLoom/issues/1439)): it used to
answer the *next* missing field each time, so `{"principal_type": "agent"}`
took three requests to enumerate.

The rule is deliberately two-sided, so the single-error messages every existing
client (and test) depends on stay stable:

| Problems found | `error.message` | `error.details` |
|----------------|-----------------|-----------------|
| exactly **one** | that problem's historical message, byte-identical | one entry for it |
| **two or more** | `"Request validation failed."` | one entry per problem, ordered deterministically |

`error.code` is `VALIDATION_ERROR` in both cases. The envelope keys are
unchanged (§2, REQ-L2-RA-009): `{"error": {"code", "message", "details"}}`,
with `details` a list. This route's error body does not add the optional
`request_id` the canonical schema declares (ADR-014 §1) — the published
`ApiKeyValidationError` component declares it nullable for structural parity
with `ErrorBody`, but the runtime body omits it.

Each multi-problem detail names the field, a machine-readable reason, the
human-readable message — and carries `errors`, the project-wide detail shape
that generic clients actually read (`details[i].errors[0]`):

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "details": [
      {"field": "name", "code": "required", "message": "Field 'name' is required.", "errors": ["Field 'name' is required."]},
      {"field": "scope", "code": "required", "message": "Agent API keys require an explicit valid scope.", "errors": ["Agent API keys require an explicit valid scope."]},
      {"field": "workspace_ids", "code": "required", "message": "Agent API keys require at least one canonical workspace UUID.", "errors": ["Agent API keys require at least one canonical workspace UUID."]},
      {"field": "expires_at", "code": "required", "message": "Agent API keys require a strictly future timezone-aware expires_at.", "errors": ["Agent API keys require a strictly future timezone-aware expires_at."]}
    ]
  }
}
```

`code` is one of `required`, `invalid` or `unknown_field` (an enum in the
published schema). Detail order is the request field's declaration order
(`name`, `principal_type`, `scope`, `workspace_ids`, `expires_at`,
`agent_label`); unknown request keys come first, alphabetically.

**Two published detail variants.** A lone unknown field keeps its historical
body `{"message": "Unknown field '<key>'.", "details": [{"field": "<key>",
"errors": ["Unknown field '<key>'."]}]}` — a bare `{field, errors}` entry with
no `code`/`message`. A mixed response renders it as an ordinary additive
`{field, code, message, errors}` entry. The 400 schema therefore declares
`details.items` as a `oneOf` of `ApiKeyValidationErrorDetail` (all four
properties required) and `ApiKeyLegacyValidationErrorDetail` (`field` and
`errors` only) — one route, one status, two legitimate item shapes, both
documented.

Implementation: `rest_api.api_key_serializers.ApiKeyCreateSerializer`
accumulates DRF's per-field errors *and* the agent-key cross-field rules
(scope, workspace fence, future timezone-aware expiry), and
`build_api_key_create_error_response` is the single place the one-vs-many
message rule lives. The agent rules themselves are imported from
`auth_tenancy.services.authentication` (shared with the service, so the two
layers cannot drift); the service keeps its own check as defence in depth.

---

## 13. Views without a serializer — the marked fallback and its allowlist

drf-spectacular can only describe an operation when the view (or a decorator)
exposes a serializer. For a plain `APIView`/`ViewSet` without one, the stock
`AutoSchema` logs `unable to guess serializer … Ignoring view for now` and
emits `200: {"description": "No response body"}` — the path stays, but the
contract is empty. That is the defect
[#1388](https://github.com/Popoboxxo/ReqogniLoom/issues/1388) fixed: **124
views** were published that way (123 after #1439 typed `ApiKeyViewSet`).

### The policy — a permissive schema is honest, a missing path is a lie

`rest_api.schema.ReqLoAutoSchema` (registered as DRF's
`DEFAULT_SCHEMA_CLASS`) replaces the empty body with an explicit fallback:

```
type: object
additionalProperties: true
x-reqlo-untyped: true
```

The operation keeps its real path, method, parameters, security, tags and the
common error responses. The fallback says only what is true: "any JSON object".
It does **not** claim the endpoint has no body, and it does not invent fields.

The same schema class supplies the missing `string` type for path parameters
whose converter and model cannot be introspected (`{id}` on a `ViewSet` without
`queryset`), so `could not derive type of path parameter` is not emitted.

### The allowlist is the gate

Every view that legitimately reaches the fallback must be listed — with a
reason — in `rest_api.schema.UNTYPED_VIEW_ALLOWLIST`. The pair is bidirectional:
`rest_api/tests/test_schema_completeness_1388.py` fails when

* a view used the fallback but is not listed (a new untyped view slipped in),
* a listed view no longer falls back (a serializer was added — remove the
  entry), or
* an entry has no non-empty reason.

Typed by #1388 itself: `SystemHealthView`, the theme-palette/preference views,
the global/workspace/login banners, the tenant/global rate-limit views and the
workspace memory-search endpoint. They publish real serializers and must stay
out of the allowlist.

### Rule for a new endpoint

**A view without a serializer must be added to the allowlist deliberately.**
In order of preference:

1. Ship a DRF serializer or an explicit `@extend_schema(request=…,
   responses=…)`; nothing else to do.
2. If the payload genuinely has no static shape (hand-built service dict,
   streaming/file response, protocol document), add the view to
   `UNTYPED_VIEW_ALLOWLIST` with a one-line reason and let the fallback apply.

Never silence a serializer-guess error by dropping the operation: a client
cannot call a path that is absent from the document.

### Known limits

* The fallback does not learn the exact success status. A `POST` on a plain
  `APIView` is documented as `200` even where the view answers `201`; type the
  view (step 1) if the status matters to a generated client.
* `DELETE` on a fallback view keeps the conventional `204` (no body).
* `PATCH /api/v1/baselines/{id}/` is the one operation without a 2xx: baselines
  are immutable and the route always answers `405` by design.

---

## 14. Change-impact routes: conditional writes and gate errors

The structured change-impact surface (spec 2026-11-28, ADR-033, PR #2120) adds
nested `ChangeRequest` actions under `/api/v1/change-requests/{id}/` (legacy
alias `/api/v1/changerequests/{id}/` — both spellings reach the same view). The
generic §1 grammar applies unchanged; this section only says which guard each
route uses and which codes it may answer.

### 14.1 Conditional writes — three kinds

| Route | Method | Guarded value | `If-Match` mismatch | stale `expected_version` |
|---|---|---|---|---|
| `impact-findings/{finding_id}/` | `PATCH` | finding `version` (`ETag` emitted) | `412 PRECONDITION_FAILED` | `409 CONFLICT` |
| `impact-chains/{chain_id}/` | `PATCH` | chain `version` (`ETag` emitted) | `412` | `409` |
| `impact-findings/{finding_id}/adopt/` | `POST` | `ChangeRequest.version` (`ETag` emitted) | `412` | `409` |
| `waive-truncated-impact/` | `POST` | `ChangeRequest.version` (`ETag` emitted) | `412` | `409` |

Both spellings of each route are documented and gated identically. The two
disposition `PATCH`es are the only nested (`{id}` + `{finding_id}` /
`{chain_id}`) entries in `CONDITIONAL_REQUEST_OPERATIONS`; the two `POST`
actions are the only entity-`ETag` entries in
`CONDITIONAL_POST_ENTITY_OPERATIONS` (`backend/rest_api/conditional_requests.py`).
Unlike the workflow-revision `POST` actions in §1, these two emit an `ETag` and
really answer `412`.

A malformed `If-Match` stays `400 INVALID_IF_MATCH` (same parser and grammar as
§1); an absent header falls back to the body field; both absent means
last-writer-wins.

**Body keys.** The disposition `PATCH`es accept exactly `disposition`, `note`,
`expected_version`; `disposition` is required, `note` is required for
`mitigated`/`waived`/`rejected`, and `disposition: null` on a chain clears the
override (the chain inherits the finding disposition again). `adopt` accepts
only `expected_version`. The waiver accepts `run_id`, `reason`, `expires_at`,
`expected_version` — all three content fields required; `expires_at` must be a
future ISO-8601 datetime at most 30 days out. Unknown body keys are a `400`,
never a silent no-op.

### 14.2 `GET` reads — no conditional contract

`impact-context/`, `impact-findings/` (page/page_size/disposition filter) and
`impact-runs/{run_id}/` are plain reads: no `ETag`, no `If-Match`. The findings
page uses the §6 envelope (`count`/`next`/`previous`/`page_size`/
`max_page_size`/`results`) with page-size default 25 and maximum 100.

### 14.3 Error catalog

All gate refusals are `409` except `POLICY_FORBIDDEN` (`400`) and
`RATE_LIMITED` (`429`). They are dedicated `ValidationError` subclasses in
`backend/application/base.py`, registered in `_EXC_TO_HTTP`, `_EXC_TO_CODE` and
`_ERROR_MESSAGES` (de/en) as well as the MCP catalogues.

| Code | HTTP | Meaning | Client action |
|---|---|---|---|
| `CHANGE_IMPACT_MISSING` | 409 | No completed run (`details.reason` = `never`/`failed`). | Run `analyze-impact`. |
| `CHANGE_IMPACT_STALE` | 409 | Graph/change set/policy changed since the run. | Re-run the analysis. |
| `CHANGE_IMPACT_OPEN_FINDINGS` | 409 | Blocking findings open (`details.finding_ids`/`count`). | Set a disposition or adopt. |
| `CHANGE_IMPACT_INCOMPLETE` | 409 | Empty change set, truncated run, or missing summary. | Fill the set, re-run, or waive truncation. |
| `CHANGE_IMPACT_RUNNING` | 409 | A run is `pending`/`running` (`details.run_id`/`status`). | Poll `impact-runs/{run_id}/`. |
| `CHANGE_IMPACT_TIMEOUT` | 409 | The run exceeded its budget; the watchdog marked it `failed`. | Re-run. |
| `CHANGE_IMPACT_POLICY_FORBIDDEN` | 400 | Call parameters exceed the policy and were not clamped. | Lower the parameters. |
| `CHANGE_IMPACT_POLICY_UNAVAILABLE` | 409 | The preset/feature lookup is unresolvable; fail-closed. | Fix the workspace policy; retrying does not open the gate. |
| `CHANGE_SET_FROZEN` | 409 | Change-set write after `submitted`. | Open a new change-request revision. |
| `CHANGE_IMPACT_RATE_LIMITED` | 429 | Workspace/key day budget or `force` limit (1/CR/hour) exhausted. | Retry after the window. |

`bulk-transition` is the one documented deviation: it keeps its four-code
envelope and surfaces an impact refusal as `VALIDATION_ERROR` with
`details.change_impact_code` (spec §4.5). `analyze-impact` is additionally
throttled by the DRF scope `change_impact_analyze` (default `200/day`, plus the
workspace-scoped budget). Two 429 sources exist and the code names them: the
per-caller DRF throttle answers the generic `RATE_LIMITED`, while the
workspace/day budget and the `force` limit raise
`CHANGE_IMPACT_RATE_LIMITED`.

## 15. Overload responses: `503 SERVICE_UNAVAILABLE`

When the backend's concurrency bound is reached (`BACKEND_THREADS`, mapped onto
uvicorn's `limit_concurrency`, #1166), the request is answered by the ASGI
server itself — before Django or DRF runs — with the canonical envelope
(#2359, `backend/reqogniloom/overload.py`):

```http
HTTP/1.1 503 Service Unavailable
Content-Type: application/json
Retry-After: 1
X-Request-ID: <uuid>
Cache-Control: no-store
Connection: close

{"error": {"code": "SERVICE_UNAVAILABLE",
           "message": "A required service is temporarily unavailable.",
           "details": [], "request_id": "<uuid>"}}
```

- `X-Request-ID` mirrors an incoming header only when it is a UUID (the same
  rule as `RequestIdMiddleware`); otherwise a fresh one is generated. It is
  always repeated in `error.request_id`.
- This is deliberate backpressure, not a defect: clients should retry with
  exponential backoff and jitter. `Retry-After` is a lower bound, not a
  guarantee.
- `503` rather than `429`: no rate limit was hit, the server is temporarily at
  capacity (RFC 9110 §15.6.4). The same code is used by the database-saturation
  path of `DatabaseUnavailableMiddleware`.
- Long-lived MCP/SSE connections hold a slot for their whole lifetime, so the
  bound also limits concurrent streams.
- The CORS middleware never runs on this path, so a cross-origin browser client
  cannot read the envelope (it sees an opaque network error); same-origin
  clients can.
