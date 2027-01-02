"""The REST/MCP entity-surface contract table (issue #1080).

Why this module exists
----------------------
#1080 was found by a human QA run, not by CI: ``GET /api/v1/test-runs/``
answered 200 with two rows while ``tools/list`` advertised no tool that could
reach a TestRun — ``test.run_list`` was simply not there, and a direct
``test.run_list`` call answered ``-32601 not found in McpTestToolGroup``. The
TestRun was the *only* break; all nine comparable entities (Requirement,
StakeholderNeed, TestCase, Adr, Risk, Issue, GlossaryTerm, ArchitectureElement,
Goal) were symmetric across both transports.

The invariant that was missing is therefore narrow and cheap to state: **every
entity that REST exposes must be readable over MCP.** Not "the same tools" —
the two transports deliberately differ (MCP has ``traceability.vcrm``,
``context.change_impact``, ``test.derive_from_requirement``, none of which have
a REST route) — but *readable*. An entity you can list on one transport and
not the other is invisible to every agent, which is the whole point of MCP.

This module holds the table; ``test_entity_surface_parity.py`` is the executable
form, in the ratchet style of
``attribute_definitions/tests/test_transport_contract_matrix.py``:

* :data:`ENTITY_SPECS` — one row per entity: its REST collection and the MCP
  read tool(s) an agent must have.
* :data:`REST_ONLY_BY_DESIGN` — the entities that are REST-only *on purpose*,
  each with the reason and, where one exists, the decision that says so. A
  deliberate exclusion is a documented decision; an unlisted one is a gap.
* :data:`MCP_ONLY_BY_DESIGN` — the reverse, for the same reason.
* :data:`TOOL_REST_TWINS` (#2214) — the mapping spine: MCP tool -> the exact
  ``(METHOD, path)`` REST operation(s) exposing the same capability. Every pair
  is checked against the committed operations inventory *and* the live URLconf,
  so a renamed route fails instead of silently unmapping a tool.
* :data:`REST_WRITE_ONLY_BY_DESIGN` (#2214) — write operations that stay
  REST-only on purpose (credential paths, human-facing feeds, operator
  configuration), each with a reason and a tracker item.

Those four structures carry the three-bucket classification the write-side
ratchet (``test_rest_write_surface_parity.py``) and the tool-side one
(``test_entity_surface_parity.py``) both read: **MAPPED** (in
``TOOL_REST_TWINS``), **BY_DESIGN** (in one of the two exclusion lists) or
**OPEN** (measured, recorded in a committed baseline JSON with an ``#NNN``
marker). Nothing may be in two buckets and nothing may be in none.

Kept as data rather than as assertions because both directions of the check
are data questions: "does this tool exist" and "does this route exist" are
answered against the *live* registry and the *live* URLconf, not against a
hard-coded count that silently rots.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class _Spec:
    """One entity's two-transport surface.

    ``rest_collection`` is the collection path relative to ``/api/v1/``
    (trailing slash included — DRF's ``DefaultRouter`` requires it). It is
    resolved against the live URLconf, so a renamed or removed route fails
    here instead of silently dropping the entity from the matrix.

    ``mcp_reads`` are the tool names an agent needs to *read* the entity: a
    fetch-by-id and a list, because "I know it exists" and "show me all of
    them" are different questions and #1080 was precisely a list that was
    missing. Deliberately not the full tool set — write parity is covered by
    the per-group tests, and asserting it here would make every new write tool
    a matrix edit.

    ``needs_collection_tool`` requires that at least one ``mcp_reads`` entry
    can enumerate the entity *without* an object id. #1080's shape was a
    working fetch-by-id and no list, so a new entity that only has a fetch is
    the regression this catches. It is ``False`` only for a documented,
    pre-existing gap; the reason is mandatory in that case. No entity
    currently needs that exemption -- the last one, ``main_goal``, was closed
    by #1097 (``main_goal.query``).
    """

    rest_collection: str
    mcp_reads: tuple[str, ...]
    #: Human-readable name of the thing the REST collection and the MCP
    #: tools both speak about, used in assertion messages.
    entity: str = ""
    needs_collection_tool: bool = True
    #: Why the collection tool is missing. Mandatory iff
    #: ``needs_collection_tool`` is ``False``.
    collection_gap: str = ""


#: The entity-surface contract. Keys are stable ids; values carry the two
#: transport locations.
#:
#: Read-tool names are taken from the live ``tools/list`` catalogue
#: (``docs/agent-templates/tool-manifest.json``), verified by
#: ``test_entity_surface_parity.py`` against the live registry on every run —
#: so a name that no longer exists fails loudly here rather than rotting in the
#: table.
ENTITY_SPECS: dict[str, _Spec] = {
    "requirement": _Spec(
        "/api/v1/requirements/",
        ("requirement.get", "requirement.query"),
        "Requirement",
    ),
    "stakeholder_need": _Spec(
        "/api/v1/needs/",
        ("needs.read", "needs.query"),
        "StakeholderNeed",
    ),
    "architecture_element": _Spec(
        "/api/v1/architecture/",
        ("architecture.get", "architecture.query"),
        "ArchitectureElement",
    ),
    "test_case": _Spec(
        "/api/v1/testcases/",
        ("test.get", "test.query"),
        "TestCase",
    ),
    # #1080: the entity this matrix was written for. The four run tools live
    # in the ``test`` group rather than a ``test_run`` prefix -- see the
    # rationale in mcp_server/tools/tests.py's module docstring.
    "test_run": _Spec(
        "/api/v1/test-runs/",
        ("test.run_get", "test.run_list"),
        "TestRun",
    ),
    "adr": _Spec("/api/v1/adrs/", ("adr.read", "adr.query"), "Adr"),
    # SPEC-reaction-rules 6.7: admin/editor-readable rules; MCP v1 is read-only.
    "reaction_rule": _Spec(
        "/api/v1/reaction-rules/",
        ("reaction_rule.get", "reaction_rule.list"),
        "ReactionRule",
    ),
    # Issue #2329: the TestPlan strategy artifact.
    "test_plan": _Spec(
        "/api/v1/test-plans/", ("test_plan.read", "test_plan.query"), "TestPlan"
    ),
    "risk": _Spec("/api/v1/risks/", ("risk.read", "risk.query"), "Risk"),
    "issue": _Spec("/api/v1/issues/", ("issue.read", "issue.query"), "Issue"),
    "glossary_term": _Spec(
        "/api/v1/glossary/", ("glossary.read", "glossary.query"), "GlossaryTerm"
    ),
    "goal": _Spec("/api/v1/goals/", ("goal.read", "goal.query"), "Goal"),
    "main_goal": _Spec(
        "/api/v1/main-goals/",
        ("main_goal.read", "main_goal.query", "main_goal.list_versions"),
        "MainGoal",
        # GitHub #1097: this row used to be the module's recorded gap -- MCP
        # offered no ``main_goal.query``, so a MainGoal was reachable only by
        # an id (main_goal.read) or a lineage id (main_goal.list_versions),
        # while REST's ``GET /api/v1/main-goals/?workspace_id=`` enumerated a
        # workspace's main goals. #1097 added the collection tool, so the
        # ratchet is closed and the gap (needs_collection_tool=False) removed.
    ),
    "change_request": _Spec(
        "/api/v1/change-requests/",
        ("change_request.read", "change_request.query"),
        "ChangeRequest",
    ),
    "icd": _Spec("/api/v1/icds/", ("icd.read", "icd.query"), "Icd"),
    "diagram": _Spec(
        "/api/v1/diagrams/", ("diagram.get", "diagram.query"), "Diagram"
    ),
    # Plan F F2-T6 (ADR-026): the Document artifact's MCP group closes the
    # REST/MCP asymmetry F2-T5 recorded here.
    "document": _Spec(
        "/api/v1/documents/", ("document.read", "document.query"), "Document"
    ),
    # Plan F F3-T6 (#1374): the WorkItem artifact's MCP group closes the
    # REST/MCP asymmetry F3-T5 recorded here. This row tracks the two READ
    # tools only (that is what the parity ratchet checks); the lifecycle is
    # complete on both transports since P2.8 — ``DELETE /api/v1/work-items/
    # {id}/`` ↔ ``work_item.outdate`` and ``POST .../reactivate/`` ↔
    # ``work_item.reactivate``, pinned by
    # ``test_work_item_tool_group.py::test_rest_and_mcp_expose_the_same_work_item_lifecycle``.
    "work_item": _Spec(
        "/api/v1/work-items/", ("work_item.read", "work_item.query"), "WorkItem"
    ),
    # Plan B B6-T2 (#879): the Milestone planning entity, exposed on both
    # transports in the same task.
    "milestone": _Spec(
        "/api/v1/milestones/", ("milestone.get", "milestone.list"), "Milestone"
    ),
    "artifact": _Spec(
        "/api/v1/artifacts/",
        ("artifact.search", "artifact.get_tree"),
        "Artifact",
    ),
    "trace_link": _Spec(
        "/api/v1/tracelinks/",
        ("traceability.query", "traceability.query_links"),
        "TraceLink",
    ),
    "baseline": _Spec(
        "/api/v1/baselines/", ("baseline.list", "baseline.get"), "Baseline"
    ),
    "interview_session": _Spec(
        "/api/v1/interviews/", ("interview.list", "interview.get"), "InterviewSession"
    ),
    "comment": _Spec("/api/v1/comments/", ("comment.list",), "Comment"),
    "workspace": _Spec(
        "/api/v1/workspaces/", ("workspace.get_context", "workspace.list"), "Workspace"
    ),
    "link_type": _Spec(
        "/api/v1/workspaces/{workspace_id}/link-type-definitions/",
        ("link_type.list", "link_type.get"),
        "WorkspaceLinkType",
    ),
    # P1.8 / M-11: the tenant-wide global workflow defaults became readable on
    # MCP in the same change that added the group, so this row closes the
    # asymmetry the `/api/v1/workflows/` exclusion below used to cover for the
    # whole definition surface. `workflow_default.list` enumerates the tenant's
    # definitions, `workflow_default.get` fetches one (item_type, preset) — the
    # same two questions `GET /api/v1/workflow-defaults/` and its detail route
    # answer. The *workspace-level* definition editor remains REST-only by
    # design (see that exclusion).
    "workflow_default": _Spec(
        "/api/v1/workflow-defaults/",
        ("workflow_default.list", "workflow_default.get"),
        "GlobalWorkflowDefinition",
    ),
}


@dataclass(frozen=True)
class _Exclusion:
    """A collection/tool that exists on one transport only, with the reason.

    ``reason`` is mandatory and free-form: the value of the list is that the
    judgement is written down, so the next reader does not have to re-derive
    whether the asymmetry is intentional.
    """

    surface: str
    reason: str
    issue: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


#: REST collections deliberately NOT exposed over MCP.
#:
#: Every entry needs a reason. An entity that becomes agent-relevant must be
#: removed from this list *and* added to :data:`ENTITY_SPECS` in the same
#: change -- that is the discipline the list exists to force.
REST_ONLY_BY_DESIGN: tuple[_Exclusion, ...] = (
    _Exclusion(
        "/api/v1/api-keys/",
        "API-key management is a REST-only governance path by decision: MCP "
        "exposes no key-management tool, so a compromised MCP client cannot "
        "mint itself a key. See tool_registry._GOVERNANCE_TOOL_NAMESPACES "
        "and mcp_server/tools/base.py::write_mcp_audit's key-hashing note.",
        issue="#865",
    ),
    _Exclusion(
        "/api/v1/notifications/",
        "The notification feed is human-facing only; agents do not read a "
        "notification centre (Menschen-im-System spec section 5, rest_api/"
        "collaboration_views.py).",
        issue="",
    ),
    _Exclusion(
        "/api/v1/workflows/",
        "The *workspace-level* workflow definition editor is configuration of "
        "one workspace's operational state machine — an operator/UI surface "
        "rather than an agent resource — so it stays REST-only by design; the "
        "MCP surface reads item *state* through each entity's own tools. The "
        "tenant-wide *global defaults* are no longer part of this asymmetry: "
        "since P1.8/M-11 the workflow_default.* group exposes them on MCP "
        "(workflow_default.list/get plus the seven graph mutations), rendering "
        "the same graphs GET /api/v1/workflow-defaults/ serves, and they are "
        "listed against GlobalWorkflowDefinition in ENTITY_SPECS.",
        issue="",
    ),
    _Exclusion(
        "/api/v1/search/",
        "SearchViewSet is a REST-only convenience aggregate; the MCP "
        "equivalent is artifact.search, which is listed against Artifact.",
        issue="",
    ),
    _Exclusion(
        "/api/v1/metrics/",
        "KPI aggregation for dashboards. Since #1265 the same central "
        "statistics registry is served on MCP too, by the dedicated read-only "
        "metrics.catalog / metrics.get tools (plus the per-domain read tools "
        "traceability.coverage, context.test_coverage and workspace.coverage).",
        issue="",
    ),
    # Removed in #2214: an entry for "/api/v1/traceability/" used to sit here,
    # claiming the TraceabilityViewSet namespace was REST-only. It was never a
    # published collection (only the action sub-paths exist, e.g.
    # /api/v1/traceability/cycles/), and the actions are an alias of
    # /api/v1/tracelinks/, which IS classified -- traceability.query and
    # traceability.query_links are MAPPED. The old "_route_exists" helper
    # resolved the phantom path to the api/v1/ catch-all 404 view and reported
    # it as routed, so the stale claim survived until the helper was tightened
    # in the same issue.
)


#: MCP tools deliberately NOT exposed over REST.
#:
#: The mirror image, and the reason #1085 point 5 exists: ``traceability.vcrm``
#: and ``audit.se_audit`` are findable only in the MCP catalogue, so a reader
#: of the REST/OpenAPI docs never learns the capability exists. Recorded here
#: so the asymmetry is a decision, not an omission.
MCP_ONLY_BY_DESIGN: tuple[_Exclusion, ...] = (
    _Exclusion(
        "traceability.vcrm",
        "Verification Cross Reference Matrix export (requirement x component "
        "x testcase x result). MCP-only by design: it is an agent-facing "
        "aggregate with no CRUD entity, so it owns no REST collection and no "
        "OpenAPI operation mentioning ``vcrm`` -- REST docs cannot point at "
        "it. The PDF variant export_vcrm_pdf() is implemented and unit-tested "
        "but intentionally reachable from no transport (the MCP tool accepts "
        "``format=json|csv`` only); unused-by-design, not a gap. Documented "
        "in docs/api/MCP-SURFACE.md section 6 (MCP side) and "
        "docs/api/REST-CONVENTIONS.md section 5 (REST side).",
        issue="#1085",
    ),
    _Exclusion(
        "traceability.coverage",
        "Coverage aggregation for an agent deciding what to test next. "
        "MCP-only; no REST route.",
        issue="#1001",
    ),
    _Exclusion(
        "audit.se_audit",
        "SE-Auditor run over a workspace. MCP-only; the REST equivalents are "
        "the workspace audit dashboard views, not a VCRM-style named export.",
        issue="#1001",
    ),
    _Exclusion(
        "context.change_impact",
        "LLM-annotated blast-radius analysis built for agent context "
        "assembly. MCP-only by design (needs an LLM provider configured).",
        issue="",
    ),
    # ------------------------------------------------------------------
    # #2214: the remaining tools with no REST twin. The list is the result of
    # a measurement (every live tool vs. the committed operations inventory),
    # not a guess -- see TOOL_REST_TWINS for the tools that DO have one.
    #
    # Correction recorded here: test.derive_from_requirement used to be listed
    # in this section as "MCP-only: the write path is the AI derivation
    # surface". That was wrong -- POST /api/v1/requirements/{id}/derive-testcase/
    # is a published operation, so the tool is MAPPED (see TOOL_REST_TWINS).
    # ------------------------------------------------------------------
    _Exclusion(
        "context.query",
        "Hard+soft-edge context assembly for an agent (TraceLinks plus the "
        "derived Context Graph). MCP-only: the REST side publishes the "
        "individual edges (/api/v1/tracelinks/) and the graph *settings*, never "
        "the merged view.",
        issue="#377",
    ),
    _Exclusion(
        "context.related",
        "Semantically related artifacts from the Context Graph (soft, "
        "machine-derived edges). The graph is an agent-oriented projection with "
        "no REST representation; REST exposes only its configuration.",
        issue="#377",
    ),
    _Exclusion(
        "context.test_coverage",
        "Per-requirement verification coverage plus its gaps, shaped for agent "
        "context building. REST publishes workspace-wide reports "
        "(/requirements/coverage-report/, /needs/validation-coverage/) but no "
        "single-requirement coverage answer.",
        issue="#410",
    ),
    _Exclusion(
        "create_form_definition.export",
        "Serializes one level's create-dialog form definition as a portable "
        "document. REST reads the effective definition but publishes no export "
        "endpoint, so there is no operation to point at.",
        issue="#1263",
    ),
    _Exclusion(
        "create_form_definition.import",
        "Round-trips a previously exported create-form document into one level. "
        "MCP-only: REST's PATCH routes take the definition body directly and "
        "have no document-level import.",
        issue="#1263",
    ),
    _Exclusion(
        "events.dlq_list",
        "Dead-letter-queue inspection. Deliberately no REST route: DLQ rows are "
        "operational residue, and the MCP tool is the admin-only console for it.",
        issue="#2214",
    ),
    _Exclusion(
        "events.dlq_replay",
        "Replays one dead-lettered domain event. Same reason as events.dlq_list "
        "-- an operator recovery action with no REST route.",
        issue="#2214",
    ),
    _Exclusion(
        "memory.remember_interaction",
        "Explicit consolidation trigger (#1300); the automatic path is the "
        "interview outbox -> MemoryProjector, which has no REST endpoint.",
        issue="#1302",
    ),
    _Exclusion(
        "needs.get_traces",
        "Incoming/outgoing TraceLinks of one StakeholderNeed. REST answers the "
        "same question generically per artifact (/api/v1/tracelinks/ plus the "
        "traceability actions), not as a need-scoped aggregate.",
        issue="#2214",
    ),
    _Exclusion(
        "permissions.check",
        "Evaluates the caller's effective permission for one workspace/artifact. "
        "MCP-only: it is a self-diagnostic for an agent deciding whether to "
        "attempt a write; REST has the rule CRUD but no check route.",
        issue="#2214",
    ),
    _Exclusion(
        "requirement.acceptance_criteria.set",
        "Replaces the whole structured acceptance-criteria list. REST publishes "
        "the read route and a per-index PATCH; a whole-list replace exists only "
        "on MCP.",
        issue="#1288",
    ),
    _Exclusion(
        "requirement.check_consistency",
        "AI consistency check across a workspace's requirements. MCP-ONLY "
        "dispatch by design (#1362d): no REST endpoint starts the run; only the "
        "poll route (GET /api/v1/consistency-status/{task_id}/) is shared.",
        issue="#1362",
    ),
    _Exclusion(
        "requirement.suggest_level",
        "Persists an open V-model level suggestion derived from the allocation "
        "graph. MCP-only (#1289); REST exposes the resulting suggestion on the "
        "artifact, not a suggest trigger.",
        issue="#1289",
    ),
    _Exclusion(
        "requirement.validate",
        "AI validation of one requirement. MCP-ONLY (#1362d): there is "
        "deliberately no /api/v1/requirements/{id}/validate/ route.",
        issue="#1362",
    ),
    _Exclusion(
        "review.approve",
        "Decision verb over the workflow graph. REST has no approve action -- "
        "only the generic POST /<entity>/{id}/transitions/ endpoint, which "
        "artifact.transition already maps -- so the decision semantics live on "
        "MCP alone.",
        issue="#1356",
    ),
    _Exclusion(
        "review.reject",
        "Same as review.approve: a decision verb over the generic transitions "
        "endpoint, with no REST action of its own.",
        issue="#1356",
    ),
    _Exclusion(
        "review.request_changes",
        "Sends an item back to its initial state for rework. MCP-ONLY (#1356 "
        "addendum, #1362d): the UI offers approve/reject only, and REST has no "
        "request-changes route.",
        issue="#1356",
    ),
    _Exclusion(
        "tool.list_groups",
        "Lists the MCP tool groups with their tool counts. It describes the MCP "
        "catalogue itself, so it cannot have a REST twin.",
        issue="#2214",
    ),
    _Exclusion(
        "workspace.llm_system_prompt",
        "Renders a natural-language system prompt for an AI-agent session from "
        "the workspace's entity data. Agent-onboarding prose with no REST "
        "equivalent.",
        issue="#2214",
    ),
    _Exclusion(
        "workspace.resolve_references",
        "Resolves local human-readable ids (REQ-L1-007, NEED-003) to entities in "
        "one batch, built for commit messages and CI gates (#17). MCP-only.",
        issue="#17",
    ),
)



#: Operations (`(METHOD, path)`) that are deliberately REST-only: an MCP twin
#: would advertise a surface no agent can use, or would hand an agent a
#: credential/identity path it must never drive. Each entry carries a reason and
#: the issue that records the decision, exactly like :data:`REST_ONLY_BY_DESIGN`
#: does for whole collections.
@dataclass(frozen=True)
class _OperationExclusion:
    """One ``(METHOD, path)`` pair that stays REST-only, with its reason."""

    method: str
    path: str
    reason: str
    issue: str = ""

    @property
    def key(self) -> str:
        """``POST /api/v1/auth/login/`` — the stable baseline/error key."""
        return f"{self.method} {self.path}"


def _writes(
    *pairs: tuple[str, str], reason: str, issue: str = ""
) -> tuple[_OperationExclusion, ...]:
    """Group several write operations under one REST-only reason."""
    return tuple(
        _OperationExclusion(method=method, path=path, reason=reason, issue=issue)
        for method, path in pairs
    )


#: Write operations that are REST-only *on purpose* (#2214).
REST_WRITE_ONLY_BY_DESIGN: tuple[_OperationExclusion, ...] = (
    *_writes(
        ("POST", "/api/v1/reaction-rules/"),
        ("PUT", "/api/v1/reaction-rules/{rule_id}/"),
        ("PATCH", "/api/v1/reaction-rules/{rule_id}/"),
        ("DELETE", "/api/v1/reaction-rules/{rule_id}/"),
        ("POST", "/api/v1/reaction-rules/validate/"),
        ("POST", "/api/v1/reaction-rules/{rule_id}/dry-run/"),
        ("POST", "/api/v1/reaction-rules/jobs/{job_id}/retry/"),
        ("POST", "/api/v1/reaction-rules/jobs/{job_id}/cancel/"),
        ("POST", "/api/v1/reaction-rules/recompute/"),
        reason=(
            "SPEC-reaction-rules 6.7 / REQ-L2-MC-022: MCP v1 deliberately "
            "exposes reaction rules read-only (reaction_rule.list/get) because "
            "a rule can rewrite artifact content across a workspace; rule "
            "administration, validation, dry-run, job control and workspace "
            "recompute stay human-admin REST surfaces."
        ),
        issue="#2598",
    ),
    *_writes(
        ("POST", "/api/v1/api-keys/"),
        ("DELETE", "/api/v1/api-keys/{id}/"),
        # #2456: the capture right is a per-key privacy switch, toggled on the
        # same REST-only governance path (an MCP client must not be able to
        # grant itself the capture right either).
        ("PATCH", "/api/v1/api-keys/{id}/"),
        ("POST", "/api/v1/api-keys/purge-revoked/"),
        reason=(
            "API-key management is a REST-only governance path by decision: no "
            "MCP tool may mint or revoke a key, so a compromised MCP client "
            "cannot escalate its own credential (same decision as the "
            "/api/v1/api-keys/ entry in REST_ONLY_BY_DESIGN)."
        ),
        issue="#865",
    ),
    *_writes(
        ("POST", "/api/v1/system/prompt-sources/"),
        ("PATCH", "/api/v1/system/prompt-sources/{source_id}/"),
        ("DELETE", "/api/v1/system/prompt-sources/{source_id}/"),
        ("POST", "/api/v1/system/prompt-sources/{source_id}/test/"),
        ("POST", "/api/v1/system/prompt-sources/{source_id}/prompts/{slot_name}/import/"),
        reason=(
            "ADR-034 decision 7 ('Keine neuen MCP-Tools'): attaching a git "
            "prompt library is deployment configuration a human admin performs "
            "in the UI, and prompt content is the canonical persistent "
            "prompt-injection vector (REQ-043). An agent-callable write surface "
            "would let a compromised MCP client point the prompt authority at a "
            "repository it controls and thereby rewrite the instructions every "
            "later agent run is given — the attack surface the ADR declines to "
            "open. Agents keep reading prompts (including the git ref/SHA "
            "provenance) through the existing prompt_template.* tools, so the "
            "read capability is on MCP and only the configuration write is not."
        ),
        issue="#2265",
    ),
    *_writes(
        ("POST", "/api/v1/auth/login/"),
        ("POST", "/api/v1/auth/login/mfa/"),
        ("POST", "/api/v1/auth/logout/"),
        ("PATCH", "/api/v1/auth/me/"),
        ("POST", "/api/v1/auth/mfa/disable/"),
        ("POST", "/api/v1/auth/mfa/recovery-codes/regenerate/"),
        ("POST", "/api/v1/auth/mfa/totp/confirm/"),
        ("POST", "/api/v1/auth/mfa/totp/enroll/"),
        ("POST", "/api/v1/auth/password/change/"),
        ("POST", "/api/v1/auth/refresh/"),
        reason=(
            "Authentication, MFA/TOTP enrolment and session refresh are the "
            "human identity path. An MCP client authenticates with an API key, "
            "so an agent-callable login/enrol surface would be a second, weaker "
            "identity system reachable without a human."
        ),
        issue="#2214",
    ),
    *_writes(
        ("POST", "/api/v1/notifications/"),
        ("POST", "/api/v1/notifications/mark-all-read/"),
        ("DELETE", "/api/v1/notifications/{id}/"),
        ("PATCH", "/api/v1/notifications/{id}/"),
        ("POST", "/api/v1/notifications/{id}/read/"),
        reason=(
            "The notification feed is human-facing only (Menschen-im-System "
            "spec section 5). Agents report through artifacts and comments, not "
            "through a person's notification centre."
        ),
        issue="#2214",
    ),
    *_writes(
        ("POST", "/api/v1/workflows/"),
        ("POST", "/api/v1/workflows/definition/initialize/"),
        ("POST", "/api/v1/workflows/definition/reset/"),
        ("POST", "/api/v1/workflows/definition/states/"),
        ("DELETE", "/api/v1/workflows/definition/states/{state_id}/"),
        ("PATCH", "/api/v1/workflows/definition/states/{state_id}/"),
        ("POST", "/api/v1/workflows/definition/transitions/"),
        ("DELETE", "/api/v1/workflows/definition/transitions/{transition_id}/"),
        ("PATCH", "/api/v1/workflows/definition/transitions/{transition_id}/"),
        ("DELETE", "/api/v1/workflows/{id}/"),
        ("PATCH", "/api/v1/workflows/{id}/"),
        reason=(
            "The workspace-level workflow editor is operator configuration of "
            "the state machine the agents are then governed by: an agent that "
            "can edit the graph can widen its own transitions. The tenant-wide "
            "workflow_default.* group is the governed counterpart and *is* on "
            "MCP; the workspace override editor stays human-only."
        ),
        issue="#2214",
    ),
    *_writes(
        ("DELETE", "/api/v1/test-runs/{id}/"),
        ("DELETE", "/api/v1/testruns/{id}/"),
        reason=(
            "TestRuns are immutable audit records (#22): deleting one would "
            "erase the executed-results history a compliance audit reads, so "
            "the route answers 405 and points callers at POST .../close/. The "
            "capability to finish a run IS on MCP (test.run_complete), which "
            "is why the DELETE pair stays REST-only instead of being OPEN work."
        ),
        issue="#22",
    ),
    *_writes(
        ("DELETE", "/api/v1/goals/{id}/"),
        reason=(
            "Goals are immutable, lineage-versioned rows: DELETE answers 405 "
            "and points callers at POST .../outdate/ (#235, #739). The "
            "capability to archive a version IS on MCP (goal.outdate, mapped "
            "to that POST route), which is why the DELETE pair stays REST-only "
            "instead of being OPEN work."
        ),
        issue="#739",
    ),
    *_writes(
        ("POST", "/api/v1/memory/webhooks/honcho/"),
        ("POST", "/api/v1/memory/webhooks/{provider}/"),
        reason=(
            "Inbound provider webhooks authenticate with the provider's HMAC "
            "signature, a deployment secret that is never a caller credential. "
            "An MCP caller would always be rejected, so a tool would advertise a "
            "surface no agent can use."
        ),
        issue="#1302",
    ),
    *_writes(
        ("DELETE", "/api/v1/memory/me/"),
        ("POST", "/api/v1/memory/me/"),
        ("PUT", "/api/v1/memory/me/settings/"),
        reason=(
            "Self-service memory surface over the caller's OWN user memory plus "
            "its switches: a UI/self-service concern. The agent-facing memory "
            "surface is memory.* (workspace/artifact scope)."
        ),
        issue="#1302",
    ),
    *_writes(
        ("PUT", "/api/v1/workspaces/{workspace_id}/memory-settings/"),
        ("POST", "/api/v1/system/memory-settings/reset/"),
        reason=(
            "Per-workspace memory enable/disable and the deployment-global "
            "override reset are configuration switches (the reset is "
            "Django-superuser-only), not part of the agent-facing memory surface."
        ),
        issue="#1302",
    ),
    *_writes(
        ("POST", "/api/v1/search/saved/"),
        ("DELETE", "/api/v1/search/saved/{saved_id}/"),
        reason=(
            "Saved artifact searches (#2741) are a personal/workspace UI "
            "convenience layered over the agent-facing artifact.search filters; "
            "MCP clients can pass the same filters directly and do not need a "
            "persisted search CRUD surface."
        ),
        issue="#2741",
    ),
    *_writes(
        ("PATCH", "/api/v1/permission-defaults/"),
        ("PUT", "/api/v1/permission-defaults/"),
        ("POST", "/api/v1/permission-defaults/enforcement/flip/"),
        ("PATCH", "/api/v1/workspaces/{workspace_id}/permission-definition/"),
        ("PUT", "/api/v1/workspaces/{workspace_id}/permission-definition/"),
        ("POST", "/api/v1/workspaces/{workspace_id}/permission-definition/reset/"),
        reason=(
            "Security configuration: the tenant permission defaults, the "
            "enforcement flip and one workspace's permission-definition matrix. "
            "Same reasoning as API keys -- an MCP client must not be able to "
            "widen access defaults as a side effect of an agent task "
            "(docs/api/MCP-SURFACE.md section 3)."
        ),
        issue="#2214",
    ),
    *_writes(
        ("PUT", "/api/v1/attribute-defaults/{item_type}/{preset}/"),
        reason=(
            "Wholesale replacement of a tenant-wide preset attribute definition: "
            "the default every workspace inherits. Per-workspace editing *is* "
            "on MCP (attribute_definition.update); changing the shared default "
            "stays on the admin API (docs/api/MCP-SURFACE.md section 3)."
        ),
        issue="#2214",
    ),
    *_writes(
        ("POST", "/api/v1/workspaces/{id}/export/snapshot/"),
        ("POST", "/api/v1/workspaces/{id}/export/snapshot/zip/"),
        ("POST", "/api/v1/workspaces/{id}/import/csv/"),
        ("POST", "/api/v1/workspaces/{id}/import/reqif/"),
        ("POST", "/api/v1/workspaces/{id}/import/snapshot/"),
        reason=(
            "File transfer is transport-shaped: multipart uploads and streamed "
            "or base64 blobs do not fit JSON-RPC tool arguments, and a "
            "workspace-sized payload would blow the response budget (#2090). "
            "The same rows stay writable field-by-field over MCP."
        ),
        issue="#2090",
    ),
    *_writes(
        ("PATCH", "/api/v1/change-requests/{id}/impact-findings/{finding_id}/"),
        ("PATCH", "/api/v1/change-requests/{id}/impact-chains/{chain_id}/"),
        ("POST", "/api/v1/change-requests/{id}/waive-truncated-impact/"),
        ("PATCH", "/api/v1/changerequests/{id}/impact-findings/{finding_id}/"),
        ("PATCH", "/api/v1/changerequests/{id}/impact-chains/{chain_id}/"),
        ("POST", "/api/v1/changerequests/{id}/waive-truncated-impact/"),
        reason=(
            "Change-impact dispositions and the truncation waiver are human-only "
            "decisions by spec (2026-11-28 section 4.6 / AC-27): they require an "
            "interactive Bearer session plus an OTP for the waiver, which the "
            "API-key-only MCP transport can never satisfy. MCP exposes the "
            "read/trigger side instead (docs/api/MCP-SURFACE.md section 3)."
        ),
        issue="#2214",
    ),
    *_writes(
        ("PUT", "/api/v1/admin/banners/global/"),
        ("PUT", "/api/v1/workspaces/{workspace_id}/banner/"),
        ("POST", "/api/v1/admin/embeddings/align/"),
        ("POST", "/api/v1/admin/embeddings/reembed/"),
        ("DELETE", "/api/v1/admin/rate-limits/"),
        ("PUT", "/api/v1/admin/rate-limits/"),
        ("DELETE", "/api/v1/admin/rate-limits/global/"),
        ("PUT", "/api/v1/admin/rate-limits/global/"),
        ("POST", "/api/v1/admin/theme-palettes/"),
        ("DELETE", "/api/v1/admin/theme-palettes/{key}/"),
        ("PUT", "/api/v1/system/theme-default/"),
        ("PUT", "/api/v1/system/artifact-vector-settings/"),
        ("POST", "/api/v1/system/artifact-vector-settings/reset/"),
        ("PATCH", "/api/v1/llm-settings/"),
        ("PUT", "/api/v1/llm-settings/"),
        reason=(
            "Operator/deployment configuration (instance banners, embedding "
            "maintenance, rate limits, theme palettes, vector backend, LLM "
            "credentials). These are operator gates, not workspace content; the "
            "MCP admin.* group covers backup/restore only."
        ),
        issue="#2214",
    ),
    *_writes(
        ("PATCH", "/api/v1/users/me/display-preferences/"),
        ("PATCH", "/api/v1/users/me/notification-preferences/"),
        ("PATCH", "/api/v1/users/me/preferences/"),
        ("PUT", "/api/v1/users/me/table-view-state/"),
        ("PUT", "/api/v1/users/me/theme-preference/"),
        reason=(
            "Per-user UI state (display, notifications, theme, table view). It "
            "describes what a human wants to see on screen and has no meaning "
            "for an agent; the governed preference surface is the "
            "preference.* tools (user/workspace/global levels)."
        ),
        issue="#2214",
    ),
    # ------------------------------------------------------------------
    # #2214 wave 3, part 1: capabilities with READ semantics published under a
    # write verb. These are not writes, so no write-classified tool may ever
    # map them; the MCP twins that exist are deliberately READ-classified
    # (``_READ_ONLY_TOOL_NAMES``) because the call persists nothing. Renaming
    # the published route to a GET would be a breaking API change, so the
    # asymmetry is recorded here instead of removed.
    #
    # This also gives the tool-side gate
    # (``test_a_read_classified_tool_never_claims_a_write_operation_silently``)
    # its "recorded, not silent" half: a read tool naming one of these verbs is
    # a deliberate, written-down decision rather than an accident.
    # ------------------------------------------------------------------
    *_writes(
        ("POST", "/api/v1/filters/validate/"),
        reason=(
            "Parses a saved-view filter expression and reports the compiled "
            "result; no row is read and nothing is persisted "
            "(rest_api/filter_views.py::FilterValidateView — 'parse an "
            "expression, no rows read'). The MCP twin saved_view.apply is "
            "read-classified; the POST verb exists because the expression "
            "travels in a body."
        ),
        issue="#2214",
    ),
    *_writes(
        ("POST", "/api/v1/workspaces/{workspace_id}/audit/ai-review/"),
        reason=(
            "Runs the SE-Auditor and bundles its findings through the LLM "
            "adapter; read-only/advisory, nothing is persisted "
            "(AuditService.ai_review). The MCP twin audit.ai_review is "
            "read-classified. The POST verb is the run trigger, not a write."
        ),
        issue="#2214",
    ),
    *_writes(
        ("POST", "/api/v1/glossary/references/resolve/"),
        ("POST", "/api/v1/glossary/references/upgrade-to-head/"),
        reason=(
            "Reference resolution helpers with no persistence: resolve maps "
            "tokens to their pinned terms, and upgrade-to-head rewrites the "
            "*text supplied in the request body* to each term's current head "
            "and returns it (GlossaryReferenceService.upgrade_text_to_head "
            "returns ``(new_text, upgraded)``; no row is touched). Both MCP "
            "twins (glossary.reference_resolve, "
            "glossary.reference_upgrade_to_head) are read-classified."
        ),
        issue="#1266",
    ),
    *_writes(
        ("POST", "/api/v1/prompt-templates/slots/{name}/review/"),
        ("POST", "/api/v1/prompt-templates/slots/{name}/validate/"),
        ("POST", "/api/v1/prompt-templates/slots/{name}/render-preview/"),
        reason=(
            "The three prompt-template validation stages are previews: "
            "validate_static and render_preview perform no LLM call, and "
            "PromptValidationService.review is documented as 'advisory only — "
            "nothing is persisted and the saved template is never changed'. "
            "All three MCP twins are read-classified; the POST verb carries "
            "the body, it does not make the capability a write."
        ),
        issue="#2264",
    ),
    _OperationExclusion(
        method="POST",
        path="/api/v1/search/similar/",
        reason=(
            "Duplicate/related candidate lookup is a read-only similarity query "
            "whose title/description travel in a JSON body; nothing is persisted "
            "(SearchViewSet.similar). Agents use artifact.search for the same "
            "retrieval surface."
        ),
        issue="#2746",
    ),
    _OperationExclusion(
        method="POST",
        path="/api/v1/documents/projection-status/",
        reason=(
            "Batch read: compares client-computed repository hashes with the "
            "stored projection state and returns one row per document "
            "(DocumentProjectionService.status). The route ALSO accepts a "
            "legacy ``confirm`` object that records a written hash, but that "
            "capability has its own canonical route, "
            "POST /api/v1/documents/{id}/confirm-projection/, which the "
            "WRITE tool document.confirm_projection maps — so no write "
            "capability is unreachable from this entry. The PROJECTION-STATUS "
            "tool itself is read-classified and no longer accepts ``confirm`` "
            "(#2233 wave 2); renaming the published route would be breaking."
        ),
        issue="#2233",
    ),
    # ------------------------------------------------------------------
    # #2214 wave 3, part 2: baseline routes. Baselines are content-immutable,
    # so the generic PATCH/DELETE pair is a pure refusal stub and the only
    # removal path is the separate admin purge route.
    # ------------------------------------------------------------------
    _OperationExclusion(
        method="PATCH",
        path="/api/v1/baselines/{id}/",
        reason=(
            "Always 405: baselines are content-immutable, so there is no update "
            "capability behind the verb "
            "(views_trace_baseline.py::BaselineViewSet.partial_update — 'PATCH "
            "... always 405: baselines are immutable'). The one mutable field, "
            "the tag set, has its own route and write tool "
            "(PUT .../tags/ -> baseline.set_tags). A baseline.update tool "
            "would advertise an operation that can never succeed."
        ),
        issue="#868",
    ),
    _OperationExclusion(
        method="DELETE",
        path="/api/v1/baselines/{id}/",
        reason=(
            "Always 403 BASELINE_IMMUTABLE: the generic DELETE is a domain "
            "prohibition, not a deletion "
            "(views_trace_baseline.py::BaselineViewSet.destroy), and it names "
            "the one real removal path in its message — the admin-only, "
            "audited DELETE .../purge/ below. A baseline.delete tool would "
            "always fail, so the route stays REST-only."
        ),
        issue="#1199",
    ),
    _OperationExclusion(
        method="DELETE",
        path="/api/v1/baselines/{id}/purge/",
        reason=(
            "Irreversible hard delete of an append-only governance artifact: "
            "BaselineFacade.purge_baseline deletes the BaselineSnapshot and, by "
            "FK CASCADE, every delta entry — the trigger is bypassed under a "
            "transaction-local GUC, deliberately never with DISABLE TRIGGER "
            "(baseline/services.py::purge_baseline). The audit row it writes "
            "survives, but the baseline itself cannot be restored, so exposing "
            "it to an autonomous agent is not safe and not reversible. "
            "Administrators keep the audited REST route."
        ),
        issue="#1199",
    ),
)


# ---------------------------------------------------------------------------
# The mapping spine (#2214): MCP tool -> the REST operation(s) exposing the
# same capability.
#
# This is the ONE place the two transports are held against each other, and it
# exists because that map did not exist: every audit of "which MCP tool has a
# REST twin" had to be re-derived by hand, which is how a batch of REST routes
# ended up with no agent-reachable counterpart and nobody noticed.
#
# Every ``(METHOD, path)`` pair below is asserted against the committed
# operations inventory (``rest_api/tests/fixtures/openapi_operations_manifest.json``,
# drift-gated by test_schema_completeness_1388.py) and against the live URLconf,
# so a renamed route fails here instead of silently unmapping a tool.
# ---------------------------------------------------------------------------
TOOL_REST_TWINS: dict[str, tuple[tuple[str, str], ...]] = {
    "admin.backup_create": (("POST", "/api/v1/admin/backups/"),),
    "admin.backup_list": (("GET", "/api/v1/admin/backups/"),),
    "admin.restore": (("POST", "/api/v1/admin/restore/"),),
    "adr.create": (("POST", "/api/v1/adrs/"),),
    # Issue #2329: the generic CRUD group for TestPlan. AUD-043 retires the
    # duplicate ``delete`` spelling, so only ``outdate`` maps the DELETE route.
    "test_plan.create": (("POST", "/api/v1/test-plans/"),),
    "test_plan.outdate": (("DELETE", "/api/v1/test-plans/{id}/"),),
    "test_plan.query": (("GET", "/api/v1/test-plans/"),),
    "test_plan.reactivate": (("POST", "/api/v1/test-plans/{id}/reactivate/"),),
    "test_plan.read": (("GET", "/api/v1/test-plans/{id}/"),),
    "test_plan.update": (("PATCH", "/api/v1/test-plans/{id}/"),),
    "adr.outdate": (("DELETE", "/api/v1/adrs/{id}/"),),
    "adr.query": (("GET", "/api/v1/adrs/"),),
    "adr.reactivate": (("POST", "/api/v1/adrs/{id}/reactivate/"),),
    "adr.read": (("GET", "/api/v1/adrs/{id}/"),),
    "adr.supersede": (("POST", "/api/v1/adrs/{id}/supersede/"),),
    "adr.update": (("PATCH", "/api/v1/adrs/{id}/"),),
    "ai_derivation.decompose_requirement_next_level": (
        ("POST", "/api/v1/requirements/{id}/decompose-next-level/"),
    ),
    "ai_derivation.derive_adr_from_decision": (
        ("POST", "/api/v1/adrs/derive-from-decision/"),
    ),
    "ai_derivation.derive_glossary_from_workspace": (
        ("POST", "/api/v1/glossary/derive/"),
    ),
    "ai_derivation.derive_requirements_from_need": (
        ("POST", "/api/v1/needs/{id}/derive-requirements/"),
    ),
    "ai_derivation.derive_risks_from_architecture": (
        ("POST", "/api/v1/architecture/{id}/derive-risks/"),
    ),
    "ai_derivation.suggest_architecture_for_requirement": (
        ("POST", "/api/v1/requirements/{id}/suggest-architecture/"),
    ),
    "allocation.query": (("GET", "/api/v1/allocations/"),),
    "architecture.create": (("POST", "/api/v1/architecture/"),),
    "architecture.decompose": (
        ("POST", "/api/v1/workspaces/{workspace_id}/architecture/decompose/"),
    ),
    "architecture.decompose_commit": (
        ("POST", "/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/"),
    ),
    "architecture.get": (("GET", "/api/v1/architecture/{id}/"),),
    "architecture.link": (("POST", "/api/v1/trace-links/"),),
    # #2334: the REST DELETE parity aliases of the lifecycle outdate tools.
    "architecture.delete": (("DELETE", "/api/v1/architecture/{id}/"),),
    "architecture.outdate": (("DELETE", "/api/v1/architecture/{id}/"),),
    "architecture.query": (("GET", "/api/v1/architecture/"),),
    "architecture.reactivate": (("POST", "/api/v1/architecture/{id}/reactivate/"),),
    "architecture.release": (("POST", "/api/v1/architecture/{element_id}/release/"),),
    "architecture.update": (("PATCH", "/api/v1/architecture/{id}/"),),
    "artifact.bulk_transition": (("POST", "/api/v1/artifacts/bulk-transition/"),),
    "artifact.bulk_update": (("PATCH", "/api/v1/artifacts/bulk-update/"),),
    "artifact.create": (("POST", "/api/v1/artifacts/"),),
    "artifact.delete": (("DELETE", "/api/v1/artifacts/{id}/"),),
    "artifact.diff": (
        ("GET", "/api/v1/adrs/{id}/diff/"),
        ("GET", "/api/v1/architecture/{id}/diff/"),
        ("GET", "/api/v1/diagrams/{id}/diff/"),
        ("GET", "/api/v1/documents/{id}/diff/"),
        ("GET", "/api/v1/glossary/{id}/diff/"),
        ("GET", "/api/v1/goals/{id}/diff/"),
        ("GET", "/api/v1/icds/{id}/diff/"),
        ("GET", "/api/v1/issues/{id}/diff/"),
        ("GET", "/api/v1/main-goals/{id}/diff/"),
        ("GET", "/api/v1/maingoals/{id}/diff/"),
        ("GET", "/api/v1/needs/{id}/diff/"),
        ("GET", "/api/v1/requirements/{id}/diff/"),
        ("GET", "/api/v1/risks/{id}/diff/"),
        ("GET", "/api/v1/test-cases/{id}/diff/"),
        ("GET", "/api/v1/testcases/{id}/diff/"),
        ("GET", "/api/v1/work-items/{id}/diff/"),
    ),
    "artifact.get_tree": (("GET", "/api/v1/workspaces/{id}/tree/"),),
    "artifact.history": (
        ("GET", "/api/v1/adrs/{id}/workflow-history/"),
        ("GET", "/api/v1/architecture/{id}/workflow-history/"),
        ("GET", "/api/v1/diagrams/{id}/workflow-history/"),
        ("GET", "/api/v1/documents/{id}/workflow-history/"),
        ("GET", "/api/v1/glossary/{id}/workflow-history/"),
        ("GET", "/api/v1/goals/{id}/workflow-history/"),
        ("GET", "/api/v1/icds/{id}/workflow-history/"),
        ("GET", "/api/v1/issues/{id}/workflow-history/"),
        ("GET", "/api/v1/main-goals/{id}/workflow-history/"),
        ("GET", "/api/v1/maingoals/{id}/workflow-history/"),
        ("GET", "/api/v1/needs/{id}/workflow-history/"),
        ("GET", "/api/v1/requirements/{id}/workflow-history/"),
        ("GET", "/api/v1/risks/{id}/workflow-history/"),
        ("GET", "/api/v1/test-cases/{id}/workflow-history/"),
        ("GET", "/api/v1/testcases/{id}/workflow-history/"),
        ("GET", "/api/v1/work-items/{id}/workflow-history/"),
    ),
    "artifact.move": (("POST", "/api/v1/artifacts/{id}/move/"),),
    "artifact.search": (("GET", "/api/v1/artifacts/"),),
    "artifact.find_similar": (("POST", "/api/v1/search/similar/"),),
    "artifact.summary": (
        ("GET", "/api/v1/artifacts/{artifact_id}/summary/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/"),
    ),
    "artifact.transition": (
        ("POST", "/api/v1/adrs/{id}/transitions/"),
        ("POST", "/api/v1/architecture/{id}/transitions/"),
        ("POST", "/api/v1/change-requests/{id}/transitions/"),
        ("POST", "/api/v1/changerequests/{id}/transitions/"),
        ("POST", "/api/v1/diagrams/{id}/transitions/"),
        ("POST", "/api/v1/documents/{id}/transitions/"),
        ("POST", "/api/v1/glossary/{id}/transitions/"),
        ("POST", "/api/v1/goals/{id}/transitions/"),
        ("POST", "/api/v1/icds/{id}/transitions/"),
        ("POST", "/api/v1/issues/{id}/transitions/"),
        ("POST", "/api/v1/main-goals/{id}/transitions/"),
        ("POST", "/api/v1/maingoals/{id}/transitions/"),
        ("POST", "/api/v1/needs/{id}/transitions/"),
        ("POST", "/api/v1/requirements/{id}/transitions/"),
        ("POST", "/api/v1/risks/{id}/transitions/"),
        ("POST", "/api/v1/test-plans/{id}/transitions/"),
        ("POST", "/api/v1/test-cases/{id}/transitions/"),
        ("POST", "/api/v1/testcases/{id}/transitions/"),
        ("POST", "/api/v1/work-items/{id}/transitions/"),
        ("POST", "/api/v1/change-requests/{id}/transition/"),
        ("POST", "/api/v1/changerequests/{id}/transition/"),
    ),
    "artifact.transitions": (
        ("GET", "/api/v1/adrs/{id}/transitions/"),
        ("GET", "/api/v1/architecture/{id}/transitions/"),
        ("GET", "/api/v1/diagrams/{id}/transitions/"),
        ("GET", "/api/v1/documents/{id}/transitions/"),
        ("GET", "/api/v1/glossary/{id}/transitions/"),
        ("GET", "/api/v1/goals/{id}/transitions/"),
        ("GET", "/api/v1/icds/{id}/transitions/"),
        ("GET", "/api/v1/issues/{id}/transitions/"),
        ("GET", "/api/v1/main-goals/{id}/transitions/"),
        ("GET", "/api/v1/maingoals/{id}/transitions/"),
        ("GET", "/api/v1/needs/{id}/transitions/"),
        ("GET", "/api/v1/requirements/{id}/transitions/"),
        ("GET", "/api/v1/risks/{id}/transitions/"),
        ("GET", "/api/v1/test-plans/{id}/transitions/"),
        ("GET", "/api/v1/test-cases/{id}/transitions/"),
        ("GET", "/api/v1/testcases/{id}/transitions/"),
        ("GET", "/api/v1/work-items/{id}/transitions/"),
    ),
    "artifact.update": (("PATCH", "/api/v1/artifacts/{id}/"),),
    "artifact.versions": (
        ("GET", "/api/v1/adrs/{id}/versions/"),
        ("GET", "/api/v1/architecture/{id}/versions/"),
        ("GET", "/api/v1/diagrams/{id}/versions/"),
        ("GET", "/api/v1/documents/{id}/versions/"),
        ("GET", "/api/v1/glossary/{id}/versions/"),
        ("GET", "/api/v1/goals/{id}/versions/"),
        ("GET", "/api/v1/icds/{id}/versions/"),
        ("GET", "/api/v1/issues/{id}/versions/"),
        ("GET", "/api/v1/main-goals/{id}/versions/"),
        ("GET", "/api/v1/maingoals/{id}/versions/"),
        ("GET", "/api/v1/needs/{id}/versions/"),
        ("GET", "/api/v1/requirements/{id}/versions/"),
        ("GET", "/api/v1/risks/{id}/versions/"),
        ("GET", "/api/v1/test-cases/{id}/versions/"),
        ("GET", "/api/v1/testcases/{id}/versions/"),
        ("GET", "/api/v1/work-items/{id}/versions/"),
    ),
    "attribute_catalog.add_to_definition": (
        ("POST", "/api/v1/attribute-catalog/{entry_id}/add-to-definition/"),
    ),
    "attribute_catalog.create": (("POST", "/api/v1/attribute-catalog/"),),
    "attribute_catalog.deprecate": (
        ("POST", "/api/v1/attribute-catalog/{entry_id}/deprecate/"),
    ),
    "attribute_catalog.export": (("GET", "/api/v1/attribute-catalog/export/"),),
    "attribute_catalog.import": (("POST", "/api/v1/attribute-catalog/import/"),),
    "attribute_catalog.list": (("GET", "/api/v1/attribute-catalog/"),),
    "attribute_catalog.reorder": (
        ("POST", "/api/v1/attribute-defaults/{item_type}/{preset}/reorder/"),
        # A2 (#2233): the same handler also shapes ONE workspace's definition
        # (issue #1260); the twin used to name only the tenant-global path, so
        # the workspace route looked unmapped although the tool can call it.
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reorder/",
        ),
    ),
    "attribute_catalog.search": (("GET", "/api/v1/attribute-catalog/search/"),),
    "attribute_catalog.update": (
        ("PATCH", "/api/v1/attribute-catalog/{entry_id}/"),
        ("PUT", "/api/v1/attribute-catalog/{entry_id}/"),
    ),
    "attribute_definition.count_usages": (
        (
            "GET",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/usage/",
        ),
    ),
    "attribute_definition.create": (
        ("POST", "/api/v1/attribute-defaults/{item_type}/{preset}/"),
    ),
    "attribute_definition.create_workspace": (
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/",
        ),
    ),
    "attribute_definition.delete": (
        ("DELETE", "/api/v1/attribute-defaults/{item_type}/{preset}/"),
    ),
    "attribute_definition.delete_workspace": (
        (
            "DELETE",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/",
        ),
    ),
    "attribute_definition.export": (
        ("GET", "/api/v1/attribute-defaults/{item_type}/{preset}/export/"),
    ),
    "attribute_definition.export_workspace": (
        (
            "GET",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/export/",
        ),
    ),
    "attribute_definition.get": (
        ("GET", "/api/v1/attribute-defaults/{item_type}/{preset}/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/"),
    ),
    "attribute_definition.import": (
        ("POST", "/api/v1/attribute-defaults/{item_type}/{preset}/import/"),
    ),
    "attribute_definition.import_workspace": (
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/import/",
        ),
    ),
    "attribute_definition.list": (("GET", "/api/v1/attribute-defaults/"),),
    "attribute_definition.reset": (
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reset/",
        ),
    ),
    "attribute_definition.update": (
        ("PUT", "/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/"),
    ),
    "attribute_migration.apply": (
        ("POST", "/api/v1/attribute-migration/"),
        ("POST", "/api/v1/attribute-migration/apply/"),
    ),
    "attribute_migration.dry_run": (("POST", "/api/v1/attribute-migration/plan/"),),
    "attribute_migration.get_run": (
        ("GET", "/api/v1/attribute-migration/runs/{run_id}/"),
    ),
    "attribute_migration.list_runs": (("GET", "/api/v1/attribute-migration/runs/"),),
    "attribute_migration.plan": (("POST", "/api/v1/attribute-migration/plan/"),),
    "attribute_migration.rollback": (
        ("POST", "/api/v1/attribute-migration/runs/{run_id}/rollback/"),
    ),
    "audit.ai_review": (
        ("POST", "/api/v1/workspaces/{workspace_id}/audit/ai-review/"),
    ),
    "audit.query": (("GET", "/api/v1/workspaces/{workspace_id}/audit/"),),
    "audit.remediate": (
        ("POST", "/api/v1/workspaces/{workspace_id}/audit/remediate/"),
    ),
    "audit.waive_finding": (
        ("POST", "/api/v1/workspaces/{workspace_id}/audit/waivers/"),
    ),
    "audit.waivers": (("GET", "/api/v1/workspaces/{workspace_id}/audit/waivers/"),),
    "baseline.compare": (("GET", "/api/v1/baselines/diff/"),),
    "baseline.create": (
        ("POST", "/api/v1/baselines/"),
        ("POST", "/api/v1/workspaces/{workspace_pk}/baselines/"),
    ),
    "baseline.get": (("GET", "/api/v1/baselines/{id}/"),),
    "baseline.list": (
        ("GET", "/api/v1/baselines/"),
        ("GET", "/api/v1/workspaces/{workspace_pk}/baselines/"),
    ),
    "baseline.rollback_apply": (("POST", "/api/v1/baselines/{id}/rollback/"),),
    "baseline.rollback_preview": (("GET", "/api/v1/baselines/{id}/rollback-preview/"),),
    "baseline.rollback_request": (
        ("POST", "/api/v1/baselines/{id}/rollback-request/"),
    ),
    "baseline.set_tags": (("PUT", "/api/v1/baselines/{id}/tags/"),),
    "change_request.adopt_finding": (
        ("POST", "/api/v1/change-requests/{id}/impact-findings/{finding_id}/adopt/"),
        ("POST", "/api/v1/changerequests/{id}/impact-findings/{finding_id}/adopt/"),
    ),
    "change_request.analyze_impact": (
        ("POST", "/api/v1/change-requests/{id}/analyze-impact/"),
        ("POST", "/api/v1/changerequests/{id}/analyze-impact/"),
    ),
    "change_request.create": (
        ("POST", "/api/v1/change-requests/"),
        ("POST", "/api/v1/changerequests/"),
    ),
    "change_request.impact_context": (
        ("GET", "/api/v1/change-requests/{id}/impact-context/"),
        ("GET", "/api/v1/changerequests/{id}/impact-context/"),
    ),
    "change_request.impact_findings": (
        ("GET", "/api/v1/change-requests/{id}/impact-findings/"),
        ("GET", "/api/v1/changerequests/{id}/impact-findings/"),
    ),
    "change_request.impact_run": (
        ("GET", "/api/v1/change-requests/{id}/impact-runs/{run_id}/"),
        ("GET", "/api/v1/changerequests/{id}/impact-runs/{run_id}/"),
    ),
    "change_request.outdate": (
        ("DELETE", "/api/v1/change-requests/{id}/"),
        ("DELETE", "/api/v1/changerequests/{id}/"),
    ),
    "change_request.query": (
        ("GET", "/api/v1/change-requests/"),
        ("GET", "/api/v1/changerequests/"),
    ),
    "change_request.reactivate": (
        ("POST", "/api/v1/change-requests/{id}/reactivate/"),
        ("POST", "/api/v1/changerequests/{id}/reactivate/"),
    ),
    "change_request.read": (
        ("GET", "/api/v1/change-requests/{id}/"),
        ("GET", "/api/v1/changerequests/{id}/"),
    ),
    "change_request.submit_for_review": (
        ("POST", "/api/v1/change-requests/{id}/transitions/"),
        ("POST", "/api/v1/changerequests/{id}/transitions/"),
    ),
    "change_request.update": (
        ("PATCH", "/api/v1/change-requests/{id}/"),
        ("PATCH", "/api/v1/changerequests/{id}/"),
    ),
    "comment.create": (
        ("POST", "/api/v1/comments/"),
        ("POST", "/api/v1/artifacts/{artifact_id}/comments/"),
    ),
    "comment.delete": (("DELETE", "/api/v1/comments/{id}/"),),
    # #2298: the flat collection GET is no longer published (it answers 405 by
    # design); the capability lives on the per-artifact sub-route, which is
    # exactly what `comment.list` reads.
    "comment.list": (("GET", "/api/v1/artifacts/{artifact_id}/comments/"),),
    "comment.resolve": (("POST", "/api/v1/comments/{id}/resolve/"),),
    "create_form_definition.get": (
        ("GET", "/api/v1/system/create-form-config/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/create-form-config/"),
        ("GET", "/api/v1/users/me/create-form-config/"),
    ),
    "create_form_definition.set": (
        ("PATCH", "/api/v1/system/create-form-config/"),
        ("PATCH", "/api/v1/workspaces/{workspace_id}/create-form-config/"),
        ("PATCH", "/api/v1/users/me/create-form-config/"),
    ),
    "diagram.canvas_strokes": (
        ("POST", "/api/v1/diagrams/{id}/canvas-strokes/"),
        ("PUT", "/api/v1/diagrams/{id}/canvas-strokes/"),
    ),
    "diagram.create": (("POST", "/api/v1/diagrams/"),),
    "diagram.get": (("GET", "/api/v1/diagrams/{id}/"),),
    "diagram.delete": (("DELETE", "/api/v1/diagrams/{id}/"),),
    "diagram.outdate": (("DELETE", "/api/v1/diagrams/{id}/"),),
    "diagram.query": (("GET", "/api/v1/diagrams/"),),
    "diagram.reactivate": (("POST", "/api/v1/diagrams/{id}/reactivate/"),),
    "diagram.update": (
        ("PATCH", "/api/v1/diagrams/{id}/"),
        ("PUT", "/api/v1/diagrams/{id}/mermaid-source/"),
    ),
    "document.adopt": (("POST", "/api/v1/documents/{id}/adopt/"),),
    "document.confirm_projection": (
        ("POST", "/api/v1/documents/{id}/confirm-projection/"),
    ),
    "document.create": (("POST", "/api/v1/documents/"),),
    "document.diff": (("GET", "/api/v1/documents/{id}/diff/"),),
    "document.delete": (("DELETE", "/api/v1/documents/{id}/"),),
    "document.outdate": (("DELETE", "/api/v1/documents/{id}/"),),
    "document.project": (("GET", "/api/v1/documents/{id}/view/"),),
    "document.projection_status": (
        ("POST", "/api/v1/documents/projection-status/"),
        ("GET", "/api/v1/documents/{id}/projection/"),
    ),
    "document.query": (("GET", "/api/v1/documents/"),),
    "document.reactivate": (("POST", "/api/v1/documents/{id}/reactivate/"),),
    "document.read": (("GET", "/api/v1/documents/{id}/"),),
    "document.transition": (("POST", "/api/v1/documents/{id}/transitions/"),),
    "document.update": (("PATCH", "/api/v1/documents/{id}/"),),
    "document.versions": (("GET", "/api/v1/documents/{id}/versions/"),),
    "glossary.create": (("POST", "/api/v1/glossary/"),),
    "glossary.outdate": (("DELETE", "/api/v1/glossary/{id}/"),),
    "glossary.query": (("GET", "/api/v1/glossary/"),),
    "glossary.reactivate": (("POST", "/api/v1/glossary/{id}/reactivate/"),),
    "glossary.read": (("GET", "/api/v1/glossary/{id}/"),),
    "glossary.reference_insert": (("POST", "/api/v1/glossary/references/insert/"),),
    "glossary.reference_resolve": (("POST", "/api/v1/glossary/references/resolve/"),),
    "glossary.reference_upgrade_to_head": (
        ("POST", "/api/v1/glossary/references/upgrade-to-head/"),
    ),
    "glossary.update": (("PATCH", "/api/v1/glossary/{id}/"),),
    "goal.create": (("POST", "/api/v1/goals/"),),
    "goal.create_version": (("PATCH", "/api/v1/goals/{id}/"),),
    "goal.list_versions": (("GET", "/api/v1/goals/{id}/versions/"),),
    "goal.outdate": (("POST", "/api/v1/goals/{id}/outdate/"),),
    "goal.query": (("GET", "/api/v1/goals/"),),
    "goal.reactivate": (("POST", "/api/v1/goals/{id}/reactivate/"),),
    "goal.read": (("GET", "/api/v1/goals/{id}/"),),
    "goal.transition": (("POST", "/api/v1/goals/{id}/transitions/"),),
    "goal.update": (("PATCH", "/api/v1/goals/{id}/"),),
    "group.add_member": (("POST", "/api/v1/groups/{id}/members/"),),
    "group.create": (("POST", "/api/v1/groups/"),),
    "group.list": (("GET", "/api/v1/groups/"),),
    "group.members": (("GET", "/api/v1/groups/{id}/members/"),),
    "group.move_member": (("POST", "/api/v1/groups/{id}/members/move/"),),
    "group.remove_member": (("POST", "/api/v1/groups/{id}/members/remove/"),),
    "icd.create": (("POST", "/api/v1/icds/"),),
    "icd.delete": (("DELETE", "/api/v1/icds/{id}/"),),
    "icd.outdate": (("DELETE", "/api/v1/icds/{id}/"),),
    "icd.parameter_create": (("POST", "/api/v1/icds/{id}/parameters/"),),
    "icd.parameter_delete": (
        ("DELETE", "/api/v1/icds/{id}/parameters/{parameter_id}/"),
    ),
    "icd.parameter_update": (
        ("PATCH", "/api/v1/icds/{id}/parameters/{parameter_id}/"),
    ),
    "icd.query": (("GET", "/api/v1/icds/"),),
    "icd.reactivate": (("POST", "/api/v1/icds/{id}/reactivate/"),),
    "icd.read": (("GET", "/api/v1/icds/{id}/"),),
    "icd.update": (("PATCH", "/api/v1/icds/{id}/"),),
    "interview.abandon": (("POST", "/api/v1/interviews/{id}/abandon/"),),
    "interview.answer": (("POST", "/api/v1/interviews/{id}/answer/"),),
    "interview.chat": (("POST", "/api/v1/interviews/{id}/chat/"),),
    "interview.formalize": (("POST", "/api/v1/interviews/{id}/formalize/"),),
    "interview.get": (("GET", "/api/v1/interviews/{id}/"),),
    "interview.get_state": (("GET", "/api/v1/interviews/{id}/state/"),),
    "interview.grounding_context": (("GET", "/api/v1/interviews/{id}/grounding/"),),
    "interview.list": (("GET", "/api/v1/interviews/"),),
    "interview.propose": (("GET", "/api/v1/interviews/{id}/propose/"),),
    "interview.set_target": (("POST", "/api/v1/interviews/{id}/set_target/"),),
    "interview.start": (("POST", "/api/v1/interviews/"),),
    # Issue #2592: the generic workflow pair. Both name the same REST action
    # route — `GET` reads the allowed transitions, `POST` performs one — so the
    # twin is the route, not two different routes.
    "interview.transition": (("POST", "/api/v1/interviews/{id}/transitions/"),),
    "interview.transitions": (("GET", "/api/v1/interviews/{id}/transitions/"),),
    "issue.create": (("POST", "/api/v1/issues/"),),
    "issue.outdate": (("DELETE", "/api/v1/issues/{id}/"),),
    "issue.query": (("GET", "/api/v1/issues/"),),
    "issue.reactivate": (("POST", "/api/v1/issues/{id}/reactivate/"),),
    "issue.read": (("GET", "/api/v1/issues/{id}/"),),
    "issue.update": (("PATCH", "/api/v1/issues/{id}/"),),
    "link_type.create": (("POST", "/api/v1/link-type-defaults/"),),
    "link_type.delete": (("DELETE", "/api/v1/link-type-defaults/{key}/"),),
    "link_type.get": (
        ("GET", "/api/v1/link-type-defaults/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/link-type-definitions/"),
    ),
    "link_type.list": (
        ("GET", "/api/v1/link-type-defaults/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/link-type-definitions/"),
    ),
    "link_type.reset": (
        ("DELETE", "/api/v1/link-type-defaults/{key}/"),
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/reset/",
        ),
    ),
    "link_type.update": (
        ("PUT", "/api/v1/link-type-defaults/{key}/"),
        ("PUT", "/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/"),
    ),
    "main_goal.approve": (
        ("POST", "/api/v1/main-goals/{id}/approve/"),
        ("POST", "/api/v1/maingoals/{id}/approve/"),
    ),
    "main_goal.create_manual": (
        ("POST", "/api/v1/main-goals/"),
        ("POST", "/api/v1/maingoals/"),
    ),
    "main_goal.generate": (
        ("POST", "/api/v1/main-goals/generate/"),
        ("POST", "/api/v1/maingoals/generate/"),
    ),
    "main_goal.list_versions": (
        ("GET", "/api/v1/main-goals/{id}/versions/"),
        ("GET", "/api/v1/maingoals/{id}/versions/"),
    ),
    "main_goal.query": (
        ("GET", "/api/v1/main-goals/"),
        ("GET", "/api/v1/maingoals/"),
    ),
    "main_goal.read": (("GET", "/api/v1/main-goals/current/"),),
    "memory.ask": (("POST", "/api/v1/workspaces/{workspace_id}/memory/ask/"),),
    "memory.evidence_ask": (
        ("POST", "/api/v1/workspaces/{workspace_id}/memory/evidence-ask/"),
    ),
    "memory.derivation_health": (("GET", "/api/v1/system/memory/health/"),),
    "memory.retry_derivation": (
        ("POST", "/api/v1/system/memory/health/retry/"),
    ),
    "memory.reconcile_artifact_index": (
        ("POST", "/api/v1/system/artifact-vector-settings/reconcile/"),
    ),
    "memory.delete_workspace": (
        ("DELETE", "/api/v1/system/memory/workspaces/{workspace_id}/"),
        ("DELETE", "/api/v1/workspaces/{workspace_id}/memory/entries/"),
    ),
    "memory.digest": (
        ("GET", "/api/v1/workspaces/{workspace_id}/memory/digest/"),
        ("GET", "/api/v1/artifacts/{artifact_id}/memory/digest/"),
    ),
    "memory.entry_update": (("PATCH", "/api/v1/memory/entries/{entry_id}/"),),
    "memory.export": (("GET", "/api/v1/system/memory/entries/export/"),),
    "memory.forget": (("DELETE", "/api/v1/memory/entries/{entry_id}/"),),
    "memory.get": (("GET", "/api/v1/memory/entries/{entry_id}/"),),
    "memory.list": (
        ("GET", "/api/v1/workspaces/{workspace_id}/memory/entries/"),
        ("GET", "/api/v1/system/memory/entries/"),
    ),
    "memory.overview": (("GET", "/api/v1/system/memory/workspaces/"),),
    "memory.projection": (("GET", "/api/v1/system/memory/projection/"),),
    "memory.promote": (("POST", "/api/v1/memory/entries/{entry_id}/promote/"),),
    "memory.query": (("GET", "/api/v1/workspaces/{workspace_id}/memory/search/"),),
    "memory.session_summaries": (
        (
            "GET",
            "/api/v1/workspaces/{workspace_id}/memory/sessions/{session_id}/summaries/",
        ),
    ),
    "memory.settings": (("PUT", "/api/v1/system/memory-settings/"),),
    "memory.write": (
        ("POST", "/api/v1/workspaces/{workspace_id}/memory/entries/"),
        ("POST", "/api/v1/artifacts/{artifact_id}/memory/"),
        ("POST", "/api/v1/system/memory/entries/"),
    ),
    "metrics.catalog": (("GET", "/api/v1/metrics/catalog/"),),
    "metrics.get": (("GET", "/api/v1/metrics/"),),
    "milestone.bind_baseline": (("POST", "/api/v1/milestones/{id}/bind-baseline/"),),
    "milestone.create": (("POST", "/api/v1/milestones/"),),
    "milestone.delete": (("DELETE", "/api/v1/milestones/{id}/"),),
    "milestone.get": (("GET", "/api/v1/milestones/{id}/"),),
    "milestone.list": (("GET", "/api/v1/milestones/"),),
    "milestone.record_audit": (("POST", "/api/v1/milestones/{id}/record-audit/"),),
    "milestone.update": (("PATCH", "/api/v1/milestones/{id}/"),),
    "needs.accept_derived_requirements": (
        ("POST", "/api/v1/needs/{id}/derive-requirements/accept/"),
    ),
    "needs.create": (
        ("POST", "/api/v1/needs/"),
        ("POST", "/api/v1/workspaces/{workspace_pk}/needs/"),
    ),
    "needs.derive_requirements": (
        ("POST", "/api/v1/needs/{id}/derive-requirements/"),
        ("POST", "/api/v1/needs/{id}/derive/"),
    ),
    "needs.delete": (("DELETE", "/api/v1/needs/{id}/"),),
    "needs.outdate": (("DELETE", "/api/v1/needs/{id}/"),),
    "needs.query": (("GET", "/api/v1/needs/"),),
    "needs.reactivate": (("POST", "/api/v1/needs/{id}/reactivate/"),),
    "needs.read": (("GET", "/api/v1/needs/{id}/"),),
    "needs.update": (("PATCH", "/api/v1/needs/{id}/"),),
    "permissions.list": (("GET", "/api/v1/workspaces/{workspace_id}/permissions/"),),
    "permissions.revoke": (
        ("DELETE", "/api/v1/workspaces/{workspace_id}/permissions/"),
    ),
    "permissions.set_rule": (
        ("POST", "/api/v1/workspaces/{workspace_id}/permissions/"),
    ),
    "preference.get": (
        ("GET", "/api/v1/users/me/preference-values/effective/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/preference-values/effective/"),
    ),
    "preference.registry": (("GET", "/api/v1/preference-values/registry/"),),
    "preference.set": (("PATCH", "/api/v1/users/me/preference-values/"),),
    "preference.set_default": (
        ("PATCH", "/api/v1/workspaces/{workspace_id}/preference-values/"),
        ("PATCH", "/api/v1/system/preference-values/"),
    ),
    "prompt_template.create": (
        ("PUT", "/api/v1/prompt-templates/"),
        ("PUT", "/api/v1/prompt-templates/slots/{name}/"),
    ),
    "prompt_template.delete": (("DELETE", "/api/v1/prompt-templates/slots/{name}/"),),
    "prompt_template.get": (("GET", "/api/v1/prompt-templates/slots/"),),
    "prompt_template.list": (("GET", "/api/v1/prompt-templates/"),),
    "prompt_template.render_preview": (
        ("POST", "/api/v1/prompt-templates/slots/{name}/render-preview/"),
    ),
    "prompt_template.reset": (("POST", "/api/v1/prompt-templates/reset/"),),
    "prompt_template.review": (
        ("POST", "/api/v1/prompt-templates/slots/{name}/review/"),
    ),
    "prompt_template.slot_delete": (
        ("DELETE", "/api/v1/prompt-templates/slots/{name}/"),
    ),
    "prompt_template.update": (("PATCH", "/api/v1/prompt-templates/"),),
    "prompt_template.validate": (
        ("POST", "/api/v1/prompt-templates/slots/{name}/validate/"),
    ),
    "prompt_variable.clear": (("DELETE", "/api/v1/prompt-variables/{name}/"),),
    "prompt_variable.get": (("GET", "/api/v1/prompt-variables/"),),
    "prompt_variable.list": (("GET", "/api/v1/prompt-variables/"),),
    "prompt_variable.set": (("PUT", "/api/v1/prompt-variables/{name}/"),),
    "quality.assess": (("POST", "/api/v1/workspaces/{workspace_id}/quality/assess/"),),
    "quality.query": (
        ("GET", "/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/"),
    ),
    "requirement.accept_decomposition": (
        ("POST", "/api/v1/requirements/{id}/decompose-next-level/accept/"),
    ),
    "requirement.acceptance_criteria.check": (
        ("PATCH", "/api/v1/requirements/{id}/acceptance-criteria/{index}/"),
    ),
    "requirement.acceptance_criteria.get": (
        ("GET", "/api/v1/requirements/{id}/acceptance-criteria/"),
    ),
    "requirement.check_consistency_status": (
        ("GET", "/api/v1/consistency-status/{task_id}/"),
    ),
    "requirement.create": (("POST", "/api/v1/requirements/"),),
    "requirement.decompose": (
        ("POST", "/api/v1/requirements/{id}/decompose-next-level/"),
    ),
    "requirement.derive": (("POST", "/api/v1/requirements/{id}/derive/"),),
    "requirement.get": (("GET", "/api/v1/requirements/{id}/"),),
    "reaction_rule.get": (("GET", "/api/v1/reaction-rules/{rule_id}/"),),
    "reaction_rule.list": (("GET", "/api/v1/reaction-rules/"),),
    "requirement.delete": (("DELETE", "/api/v1/requirements/{id}/"),),
    "requirement.outdate": (("DELETE", "/api/v1/requirements/{id}/"),),
    "requirement.query": (("GET", "/api/v1/requirements/"),),
    "requirement.reactivate": (("POST", "/api/v1/requirements/{id}/reactivate/"),),
    "requirement.release": (
        ("POST", "/api/v1/requirements/{requirement_id}/release/"),
    ),
    "requirement.update": (("PATCH", "/api/v1/requirements/{id}/"),),
    "requirement_bundle.attribute_schema": (("GET", "/api/v1/attribute-schema/"),),
    "requirement_bundle.compression_status": (
        ("GET", "/api/v1/bundle-compression-status/{task_id}/"),
    ),
    "requirement_bundle.export": (
        ("GET", "/api/v1/architecture/{id}/requirement-bundle/"),
    ),
    "review.list_pending": (
        ("GET", "/api/v1/reviews/pending/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/reviews/pending/"),
    ),
    "risk.create": (("POST", "/api/v1/risks/"),),
    "risk.outdate": (("DELETE", "/api/v1/risks/{id}/"),),
    "risk.query": (("GET", "/api/v1/risks/"),),
    "risk.reactivate": (("POST", "/api/v1/risks/{id}/reactivate/"),),
    "risk.read": (("GET", "/api/v1/risks/{id}/"),),
    "risk.reset_override": (("POST", "/api/v1/risks/{id}/reset-override/"),),
    "risk.update": (("PATCH", "/api/v1/risks/{id}/"),),
    "saved_view.apply": (("GET", "/api/v1/saved-views/{id}/apply/"),),
    "saved_view.create": (("POST", "/api/v1/saved-views/"),),
    "saved_view.delete": (("DELETE", "/api/v1/saved-views/{id}/"),),
    "saved_view.list": (("GET", "/api/v1/saved-views/"),),
    "saved_view.update": (("PATCH", "/api/v1/saved-views/{id}/"),),
    "suggestion.accept": (
        ("POST", "/api/v1/suggestions/{suggestion_id}/accept/"),
        ("POST", "/api/v1/trace-links/{id}/confirm/"),
        ("POST", "/api/v1/tracelinks/{id}/confirm/"),
    ),
    "suggestion.capture": (("POST", "/api/v1/suggestions/capture/"),),
    "suggestion.list": (("GET", "/api/v1/suggestions/"),),
    "suggestion.reject": (
        ("POST", "/api/v1/suggestions/{suggestion_id}/reject/"),
        ("POST", "/api/v1/trace-links/{id}/discard/"),
        ("POST", "/api/v1/tracelinks/{id}/discard/"),
    ),
    "summary.get": (("GET", "/api/v1/workspaces/{workspace_id}/summaries/"),),
    "summary.refresh": (
        (
            "POST",
            "/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/",
        ),
    ),
    "test.create": (
        ("POST", "/api/v1/test-cases/"),
        ("POST", "/api/v1/testcases/"),
    ),
    "test.derive_from_requirement": (
        ("POST", "/api/v1/requirements/{id}/derive-testcase/"),
    ),
    "test.get": (
        ("GET", "/api/v1/test-cases/{id}/"),
        ("GET", "/api/v1/testcases/{id}/"),
    ),
    "test.link": (("POST", "/api/v1/trace-links/"),),
    "test.mark_reviewed": (
        ("POST", "/api/v1/test-cases/{id}/review/"),
        ("POST", "/api/v1/testcases/{id}/review/"),
    ),
    "test.delete": (
        ("DELETE", "/api/v1/test-cases/{id}/"),
        ("DELETE", "/api/v1/testcases/{id}/"),
    ),
    "test.outdate": (
        ("DELETE", "/api/v1/test-cases/{id}/"),
        ("DELETE", "/api/v1/testcases/{id}/"),
    ),
    "test.query": (
        ("GET", "/api/v1/test-cases/"),
        ("GET", "/api/v1/testcases/"),
    ),
    "test.reactivate": (
        ("POST", "/api/v1/test-cases/{id}/reactivate/"),
        ("POST", "/api/v1/testcases/{id}/reactivate/"),
    ),
    "test.run_complete": (
        ("POST", "/api/v1/test-runs/{id}/complete/"),
        ("POST", "/api/v1/testruns/{id}/complete/"),
        # A1 (#2233): ``close/`` is the documented human verb and an exact
        # alias of ``complete/`` (views_governance.TestRunViewSet.complete
        # delegates to the same ``_close_or_complete``); naming both routes
        # keeps the write twin complete without a second tool for one
        # capability.
        ("POST", "/api/v1/test-runs/{id}/close/"),
        ("POST", "/api/v1/testruns/{id}/close/"),
    ),
    "test.run_create": (
        ("POST", "/api/v1/test-runs/"),
        ("POST", "/api/v1/testruns/"),
    ),
    "test.run_get": (
        ("GET", "/api/v1/test-runs/{id}/"),
        ("GET", "/api/v1/testruns/{id}/"),
    ),
    "test.run_list": (
        ("GET", "/api/v1/test-runs/"),
        ("GET", "/api/v1/testruns/"),
    ),
    "test.run_report_results": (
        ("POST", "/api/v1/test-runs/{id}/results/"),
        ("POST", "/api/v1/test-runs/{id}/results/bulk/"),
        ("POST", "/api/v1/testruns/{id}/results/"),
        ("POST", "/api/v1/testruns/{id}/results/bulk/"),
    ),
    "test.run_update": (
        ("PATCH", "/api/v1/test-runs/{id}/"),
        ("PATCH", "/api/v1/testruns/{id}/"),
    ),
    "test.update": (
        ("PATCH", "/api/v1/test-cases/{id}/"),
        ("PATCH", "/api/v1/testcases/{id}/"),
    ),
    "traceability.bulk_create_link": (
        ("POST", "/api/v1/trace-links/bulk/"),
        ("POST", "/api/v1/tracelinks/bulk/"),
    ),
    "traceability.create_link": (
        ("POST", "/api/v1/trace-links/"),
        ("POST", "/api/v1/tracelinks/"),
    ),
    "traceability.delete_link": (
        ("DELETE", "/api/v1/trace-links/{id}/"),
        ("DELETE", "/api/v1/tracelinks/{id}/"),
    ),
    "traceability.query": (
        ("GET", "/api/v1/trace-links/{id}/"),
        ("GET", "/api/v1/tracelinks/{id}/"),
    ),
    "traceability.query_links": (
        ("GET", "/api/v1/trace-links/"),
        ("GET", "/api/v1/tracelinks/"),
    ),
    "traceability.suggest_links": (
        ("POST", "/api/v1/workspaces/{workspace_id}/traceability/suggest-links/"),
    ),
    "traceability.suggest_links_status": (
        ("GET", "/api/v1/traceability/suggest-links-status/{task_id}/"),
    ),
    "tree_display_config.get": (
        ("GET", "/api/v1/system/tree-display-config/"),
        ("GET", "/api/v1/workspaces/{workspace_id}/tree-display-config/"),
        ("GET", "/api/v1/users/me/tree-display-config/"),
    ),
    "tree_display_config.set": (
        ("PATCH", "/api/v1/system/tree-display-config/"),
        ("PATCH", "/api/v1/workspaces/{workspace_id}/tree-display-config/"),
        ("PATCH", "/api/v1/users/me/tree-display-config/"),
    ),
    "user.activate": (("POST", "/api/v1/users/{id}/activate/"),),
    "user.assign_role": (("POST", "/api/v1/workspaces/{workspace_id}/members/"),),
    "user.assign_tenant_admin": (("POST", "/api/v1/users/{id}/tenant-admin/"),),
    "user.create": (("POST", "/api/v1/users/"),),
    "user.deactivate": (("POST", "/api/v1/users/{id}/deactivate/"),),
    "user.list": (("GET", "/api/v1/users/"),),
    "user.reactivate_role": (
        ("POST", "/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/"),
    ),
    "user.revoke_tenant_admin": (("DELETE", "/api/v1/users/{id}/tenant-admin/"),),
    "user.suspend_role": (
        ("POST", "/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/"),
    ),
    "work_item.checkpoint": (("POST", "/api/v1/work-items/"),),
    "work_item.create": (("POST", "/api/v1/work-items/"),),
    "work_item.delete": (("DELETE", "/api/v1/work-items/{id}/"),),
    "work_item.outdate": (("DELETE", "/api/v1/work-items/{id}/"),),
    "work_item.query": (("GET", "/api/v1/work-items/"),),
    "work_item.reactivate": (("POST", "/api/v1/work-items/{id}/reactivate/"),),
    "work_item.read": (("GET", "/api/v1/work-items/{id}/"),),
    "work_item.resume": (("GET", "/api/v1/work-items/resume/"),),
    "work_item.set_progress": (("PATCH", "/api/v1/work-items/{id}/"),),
    "work_item.transition": (("POST", "/api/v1/work-items/{id}/transition/"),),
    "work_item.update": (("PATCH", "/api/v1/work-items/{id}/"),),
    "workflow_default.add_state": (
        ("POST", "/api/v1/workflow-defaults/{item_type}/{preset}/states/"),
    ),
    "workflow_default.add_transition": (
        ("POST", "/api/v1/workflow-defaults/{item_type}/{preset}/transitions/"),
    ),
    "workflow_default.delete_state": (
        ("DELETE", "/api/v1/workflow-defaults/{item_type}/{preset}/states/{state_id}/"),
    ),
    "workflow_default.delete_transition": (
        (
            "DELETE",
            "/api/v1/workflow-defaults/{item_type}/{preset}/transitions/{transition_id}/",
        ),
    ),
    "workflow_default.get": (
        ("GET", "/api/v1/workflow-defaults/{item_type}/{preset}/"),
    ),
    "workflow_default.initialize": (
        ("POST", "/api/v1/workflow-defaults/{item_type}/{preset}/initialize/"),
    ),
    "workflow_default.list": (("GET", "/api/v1/workflow-defaults/"),),
    "workflow_default.update_state": (
        ("PATCH", "/api/v1/workflow-defaults/{item_type}/{preset}/states/{state_id}/"),
    ),
    "workflow_default.update_transition": (
        (
            "PATCH",
            "/api/v1/workflow-defaults/{item_type}/{preset}/transitions/{transition_id}/",
        ),
    ),
    "workspace.clone": (("POST", "/api/v1/workspaces/{id}/clone/"),),
    "workspace.close": (("POST", "/api/v1/workspaces/{id}/close/"),),
    # #2214 wave 3: the six configuration writes REST published with no
    # agent-reachable twin.
    "workspace.context_graph_settings": (
        ("PUT", "/api/v1/workspaces/{workspace_id}/context-graph-settings/"),
    ),
    "workspace.create": (("POST", "/api/v1/workspaces/"),),
    "workspace.delete": (
        ("POST", "/api/v1/workspaces/{id}/delete/"),
        ("DELETE", "/api/v1/workspaces/{id}/"),
    ),
    "workspace.get_context": (("GET", "/api/v1/workspaces/{id}/"),),
    "workspace.get_preferences": (
        ("GET", "/api/v1/workspaces/{workspace_id}/preference-values/effective/"),
    ),
    "workspace.list": (("GET", "/api/v1/workspaces/"),),
    "workspace.reactivate": (("POST", "/api/v1/workspaces/{id}/reactivate/"),),
    "workspace.rebuild_context_graph": (
        ("POST", "/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/"),
    ),
    "workspace.set_preset": (("PATCH", "/api/v1/workspaces/{id}/preset/"),),
    "workspace.set_review_policy": (
        ("PUT", "/api/v1/workspaces/{workspace_id}/review-policy/"),
    ),
    "workspace.set_tiers": (("PUT", "/api/v1/workspaces/{id}/tiers/"),),
    "workspace.update": (("PATCH", "/api/v1/workspaces/{id}/"),),

}


def mapped_rest_operations() -> set[tuple[str, str]]:
    """Every ``(METHOD, path)`` pair the mapping claims, as a set."""
    return {
        (method, path)
        for pairs in TOOL_REST_TWINS.values()
        for method, path in pairs
    }


# ---------------------------------------------------------------------------
# The committed operations inventory (#2214)
#
# ``rest_api/tests/fixtures/openapi_operations_manifest.json`` is a drift-gated
# inventory of every published ``(path, method)`` pair: it is pinned to the live
# drf-spectacular schema in both directions by
# ``rest_api/tests/test_schema_completeness_1388.py``. That makes it the
# mechanical enumeration source for "which REST operations exist" — a
# hand-written list here would be a second, silently rotting copy.
# ---------------------------------------------------------------------------

OPERATIONS_MANIFEST_PATH = (
    Path(__file__).resolve().parents[2]
    / "rest_api"
    / "tests"
    / "fixtures"
    / "openapi_operations_manifest.json"
)

#: The HTTP methods that mutate state.
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


def load_operations_manifest() -> set[tuple[str, str]]:
    """Return the committed inventory as a set of ``(METHOD, path)`` pairs.

    Fails loudly when the file is missing or empty: a ratchet that silently
    measures nothing passes vacuously, which is the one failure mode this whole
    batch exists to remove.
    """
    if not OPERATIONS_MANIFEST_PATH.is_file():
        raise AssertionError(
            f"{OPERATIONS_MANIFEST_PATH} is missing. It is the committed "
            "inventory of every published (path, method) pair and the only "
            "enumeration source this ratchet measures against; regenerate it "
            "deliberately (see test_schema_completeness_1388.py)."
        )
    document = json.loads(OPERATIONS_MANIFEST_PATH.read_text(encoding="utf-8"))
    operations = document.get("operations")
    if not operations:
        raise AssertionError(
            f"{OPERATIONS_MANIFEST_PATH} holds no operations. A ratchet must "
            "never pass because it measured an empty set."
        )
    return {(str(method).upper(), path) for path, method in operations}


def load_write_operations() -> set[tuple[str, str]]:
    """The ``post``/``put``/``patch``/``delete`` subset, as ``{(METHOD, path)}``."""
    return {
        (method, path)
        for method, path in load_operations_manifest()
        if method in WRITE_METHODS
    }


def operations_of(tool_name: str) -> tuple[tuple[str, str], ...]:
    """The REST operations twin to *tool_name* (empty when unmapped)."""
    return TOOL_REST_TWINS.get(tool_name, ())


def rest_write_only_keys() -> set[str]:
    """``"METHOD /path"`` keys of the operations that stay REST-only."""
    return {exclusion.key for exclusion in REST_WRITE_ONLY_BY_DESIGN}


def rest_write_only_operations() -> set[tuple[str, str]]:
    """The same set as ``(METHOD, path)`` tuples."""
    return {
        (exclusion.method, exclusion.path)
        for exclusion in REST_WRITE_ONLY_BY_DESIGN
    }


__all__ = [
    "ENTITY_SPECS",
    "MCP_ONLY_BY_DESIGN",
    "REST_ONLY_BY_DESIGN",
    "REST_WRITE_ONLY_BY_DESIGN",
    "OPERATIONS_MANIFEST_PATH",
    "TOOL_REST_TWINS",
    "WRITE_METHODS",
    "load_operations_manifest",
    "load_write_operations",
    "mapped_rest_operations",
    "operations_of",
    "rest_write_only_keys",
    "rest_write_only_operations",
]
