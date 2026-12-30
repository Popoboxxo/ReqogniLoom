"""
COMP-MC-005 TestToolGroup — 5 test.* MCP tools.

leaf_id : COMP-MC-005
req_id  : REQ-L2-MC-003 (5 Test Tools),
          REQ-L2-MC-009 (direct ApplicationService access),
          REQ-L2-MC-012 (MCP audit trail)

Tools implemented:
  test.get      — fetch single TestCase by ID
  test.query    — list TestCases with optional workspace filter
  test.create   — create a new TestCase, optionally with TraceLink (write, audited)
  test.update   — update TestCase fields including execution_status (write, audited)
  test.link     — create a 'verifies' TraceLink between TestCase and Requirement (write, audited)
  test.derive_from_requirement — SysEng 2.0 N5: propose a TestCase draft (title,
                  description, steps) for a Requirement via the LLM adapter.
                  Draft/Accept pattern (REQ-L2-AI-001), now with mode="write"
                  support (Phase 3, REQ-L2-AI-003): mode="preview" (default)
                  returns the draft only; mode="write" persists it as a
                  TestCase and creates a 'verifies' TraceLink back to the
                  source Requirement (write, audited). #424: the persisted row
                  is marked origin="ai_generated"/reviewed=False.
  test.mark_reviewed — #424: set the in-content review flag of a TestCase, the
                  only write path for it (write, audited). Independent of the
                  workflow lifecycle state.
  test.run_list   — #1080: list the TestRuns of a workspace (read). The run
                  lifecycle was observable only by an id the caller had kept
                  from its own test.run_create; a run produced by CI, or by
                  another agent, was unreachable, so the entity existed over
                  REST (GET /api/v1/test-runs/) but not over MCP.

Interface contracts implemented:
  IF-MC-INT-004  — inbound: execute_tool(tool_name, params, auth_context) -> ToolResult
  IF-MC-EXT-OUT-003 — outbound: ApplicationService (TestService, TraceLinkService,
                       AiDerivationService)

Architecture:
  docs/se/L1/Gesamtsystem/L2/McpServerSystem/Components/
    COMP-MC-005_TestToolGroup/
      L3_COMP-MC-005_TestToolGroup_Architecture.md

ADR-L3-MC005-01: test.create auto-links to linked_req_id via 'verifies' TraceLink.
ADR-L3-MC005-02: Test-status written via test.update as data field.
ADR-L3-MC005-03: TraceLinks only via test.link, test.create, or (Phase 3)
  test.derive_from_requirement's mode="write" path.

REQ-L2-MC-007: because mode="write" makes test.derive_from_requirement capable
of mutation, it is registered in mcp_server.tool_registry's
_WRITE_TOOL_PREFIXES (Phase 3). That RBAC gate is name-based (not mode-aware),
so — mirroring the same deliberate restriction documented in
mcp_server/tools/ai_derivation.py — a Viewer can no longer call this tool at
all, including mode="preview".

#1080 — why the TestRun tools live in the ``test`` group and not in a second
``test_run`` prefix: ``ToolRegistry._ensure_groups`` already registers one group
instance per prefix and shares a single instance across the prefixes of one
entity family (``traceability``/``artifact``/``context`` -> one
CrossCuttingToolGroup, ``audit``/``events`` -> one AuditToolGroup, REQ-129).
TestRun is the execution record of a TestCase, its four sibling tools already
live in this group, and a second prefix would be a second group instance for
one entity — duplicating its schemas in ``tools/list`` (the exact REQ-129
defect) and splitting one lifecycle across two namespaces.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from application.ai_derivation_service import AiDerivationService, LlmResponseError
from application.services import (
    NotFoundError,
    PermissionDeniedError,
    TestRunService,
    TestService,
    TraceLinkService,
    ValidationError,
)
from application.test_run_service import _UNSET
from application.test_steps import normalize_steps, validate_steps
from application.test_service import (
    normalize_test_type,
    read_execution_status,
    strip_legacy_execution_status,
)
#: Issue #1564: typed step schema shared by write surfaces. ``step_type`` and
#: ``text`` are required; ``id`` is optional (the service assigns a stable one).
#: The legacy ``{step, expected_result}`` form stays accepted at runtime — the
#: description says so, the schema cannot express "either shape" cleanly.
_STEP_LIST_SCHEMA: dict[str, Any] = {
    "type": "array",
    "description": (
        "Typed Given/When/Then steps ({id?, step_type, text}). The legacy "
        "{step, expected_result} form is still accepted and normalised."
    ),
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "step_type": {
                "type": "string",
                "enum": ["given", "when", "then", "and", "but"],
            },
            "text": {"type": "string"},
        },
        "required": ["step_type", "text"],
    },
}

from auth_tenancy.context import AuthContext
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.ai_derivation import (
    _MODE_POLICY_SCHEMA_PROPERTIES,
    _parse_mode_policy,
)
from mcp_server.tools.base import (
    coerce_bool,
    BaseToolGroup,
    validation_error,
    ParameterError,
    artifact_custom_fields,
    mcp_audit_handoff,
    optional_uuid,
    reject_unknown_params,
    require_param,
    require_uuid,
    resolve_engine_status,
    resolve_status_map,
    soft_delete_reason,
    soft_delete_reason_properties,
    validate_artifact_write,
    workspace_query_required,
    write_mcp_audit,
)
from mcp_server.tools.system_fields import (
    SYSTEM_FIELD_SCHEMA,
    add_system_fields,
    apply_system_fields,
    system_field_values,
)
from persistence.models import (
    ScenarioKind,
    TestCase,
    TestCaseOrigin,
    TestCaseType,
    TestRun,
)
from traceability.types import LinkType
from application.reaction_rules.writes import (
    rule_write,
    sent_names,
)

logger = logging.getLogger(__name__)

_VALID_STATUSES = frozenset({"Passed", "Failed", "Not Run"})
_VALID_RUN_RESULT_STATUSES = frozenset({"passed", "failed", "blocked", "not_run"})

#: #424: the client-writable ``origin`` vocabulary. ``unknown`` is deliberately
#: not exposed (system/migration-only) — mirrors the REST serializer's choices,
#: not ``TestCaseOrigin.values``.
_VALID_CLIENT_ORIGINS = (TestCaseOrigin.MANUAL.value, TestCaseOrigin.AI_GENERATED.value)

#: #402: the ``scenario_kind`` vocabulary (nominal | off_nominal).
_VALID_SCENARIO_KINDS = tuple(value for value, _label in ScenarioKind.choices)

#: Real ``TestCase.test_type`` column values (migration 0041, lowercase
#: ``TestCaseType``). The resolved attribute definition exposes exactly these
#: as the ``test_type`` enum options, so MCP must accept them — the legacy
#: TitleCase set (``TestService.VALID_TEST_TYPES``) only ever tagged
#: ``artifact.artifact_type`` and rejected the definition's own value.
_VALID_MODEL_TEST_TYPES = frozenset(value for value, _label in TestCaseType.choices)

#: TestCase *lifecycle* states — a different axis from the execution statuses
#: above. Derived from the model so it cannot drift from
#: ``testcase_default``'s preset states; ``"outdated"`` is the soft-delete
#: state written by ``workflow.services.outdate`` outside that list. Used only
#: to produce a better error message when a caller confuses the two (GH-453).
_LIFECYCLE_STATES = frozenset(
    {choice.value for choice in TestCase.Status} | {"outdated"}
)

#: ``TestRun.status`` vocabulary — the *aggregate* axis of the test-run
#: lifecycle, derived from the model so it cannot drift from it.
#:
#: The four documented phases are ``created -> in_progress -> completed/failed
#: -> archived``; the model spells the last two ``passed``/``failed``/
#: ``partial`` (derived) and ``closed`` (a human verdict on a run with no
#: results), and has no ``created``/``archived``/``completed`` value at all —
#: see ``rest_api.views.TestRunViewSet.complete`` and
#: ``TestRunService._compute_aggregate_status``. Exposing the model's own
#: choices is what an agent can actually filter on.
_VALID_RUN_STATUSES = tuple(value for value, _label in TestRun._meta.get_field("status").choices)

#: ``test.run_list`` page ceiling. The REST list is paginated (default 50, max
#: 500); an MCP caller has no page cursor, so the handler slices server-side
#: instead of materialising every run of the workspace into the response.
_RUN_LIST_DEFAULT_LIMIT = 100
_RUN_LIST_MAX_LIMIT = 500


def _test_case_to_dict(
    tc: Any, status_map: dict[str, str] | None = None
) -> dict[str, Any]:
    """Serialise a TestCase ORM object to a dict.

    GH-453: ``status`` and ``version`` are included, matching
    ``_requirement_to_dict`` (mcp_server/tools/requirements.py) and
    ``_need_to_dict`` (mcp_server/tools/needs.py). TestCase was the only
    workflow-backed entity whose MCP payload omitted the lifecycle state
    entirely, so an agent asking "list every draft item" could not evaluate
    test cases at all — the case mismatch this issue is about was only the
    second half of the problem. Additive: existing keys are unchanged.

    The value is the raw lowercase state (``"draft"``/``"ready"``/
    ``"approved"``/``"deprecated"``, or ``"outdated"`` for soft-deleted rows),
    i.e. the same vocabulary the REST ``TestCaseSerializer`` returns.

    #1975: ``status`` is the workflow lifecycle; ``execution_status`` is the
    separate Passed/Failed/Not Run result carried in the artifact's
    ``custom_fields``. A pre-fix ``[execution_status:...]`` text prefix is
    stripped from ``description`` on read so the two never get confused again.
    """
    result: dict[str, Any] = {
        "id": str(tc.id),
        # Epic #934 WS1: ``uid`` is a visible read-only attribute on the
        # TestCase definition (the REST serializer returns it); the MCP
        # projection omitted it.
        "uid": getattr(tc, "uid", None),
        "title": tc.title,
        "description": strip_legacy_execution_status(tc.description),
        "status": resolve_engine_status("TestCase", tc.id, status_map=status_map),
        # #1975: additive — the real execution-status carrier, exposed so a
        # caller never has to parse it out of free text.
        "execution_status": read_execution_status(tc),
        "version": tc.version,
        # Issue #1564: always the typed shape, legacy rows normalised on read.
        "steps": normalize_steps(tc.steps) if hasattr(tc, "steps") else [],
        # #424: provenance and in-content review flag. Additive; `reviewed` is
        # how a caller tells whether an ai_generated test case already counts
        # as verification evidence.
        "origin": getattr(tc, "origin", TestCaseOrigin.MANUAL),
        "reviewed": bool(getattr(tc, "reviewed", False)),
        "scenario_kind": getattr(tc, "scenario_kind", ScenarioKind.NOMINAL),
        # REQ-L2-AS-037 / Epic #934 WS1: extended attributes live on the
        # backing Artifact and must round-trip through test.get/test.query.
        "custom_fields": artifact_custom_fields(tc),
    }
    if hasattr(tc, "artifact") and tc.artifact:
        result["workspace_id"] = str(tc.artifact.workspace_id)
        # `test_type` is the canonical lowercase ``TestCaseType`` column
        # (migration 0041) and is what the resolved definition exposes. The
        # fallback reads the deprecated "TestCase:<Type>" artifact tag, which
        # only pre-0093 rows still carry (#816) — kept so old rows keep
        # round-tripping a value instead of reporting NULL.
        model_test_type = getattr(tc, "test_type", None)
        artifact_type = tc.artifact.artifact_type or ""
        if isinstance(model_test_type, str) and model_test_type:
            result["test_type"] = model_test_type
        elif ":" in artifact_type:
            result["test_type"] = artifact_type.split(":", 1)[1]
    # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
    add_system_fields(result, tc)
    return result


def _test_run_result_summary(tr: Any) -> dict[str, int]:
    """Per-status result tallies for a TestRun — the REST ``_result_summary``.

    Mirrors ``rest_api.views._result_summary`` (REQ-L2-AS-030) so a client can
    read the same counters on both transports. ``tr.results`` is a reverse FK:
    on a prefetched run the related manager is already populated, otherwise this
    issues one query, so a page of N runs costs N queries and never more.
    """
    results = list(getattr(tr, "results").all()) if hasattr(tr, "results") else []
    return {
        "total": len(results),
        "passed": sum(1 for r in results if r.status == "passed"),
        "failed": sum(1 for r in results if r.status == "failed"),
        "blocked": sum(1 for r in results if r.status == "blocked"),
        "not_run": sum(1 for r in results if r.status == "not_run"),
    }


def _test_run_to_dict(tr: Any) -> dict[str, Any]:
    """Serialise a TestRun ORM object to the shared MCP/REST wire shape.

    #1080: extracted from the four inline dicts the ``test.run_*`` handlers
    each built, so ``test.run_list`` rows are byte-for-byte the same shape as a
    ``test.run_get`` body and as ``GET /api/v1/test-runs/{id}/``. Purely
    additive for the existing handlers — every key they already returned is
    still here, plus ``uid``, ``result_summary``, ``version``, ``created_at``
    and ``updated_at``.
    """
    return {
        "id": str(tr.id),
        "workspace_id": str(tr.workspace_id),
        "name": tr.name,
        # #932: local readable identifier, NULL for pre-0093 rows.
        "uid": getattr(tr, "uid", None),
        "status": tr.status,
        "ci_job_id": getattr(tr, "ci_job_id", ""),
        # #1269: version of the artifact under test this run executed against.
        "tested_artifact_version": getattr(tr, "tested_artifact_version", None),
        "started_at": tr.started_at.isoformat() if tr.started_at else None,
        "finished_at": tr.finished_at.isoformat() if tr.finished_at else None,
        # The lifecycle's observable evidence: a run is "in_progress" while
        # anything is not_run, and the derived terminal value otherwise.
        "result_summary": _test_run_result_summary(tr),
        "version": getattr(tr, "version", None),
        "created_at": tr.created_at.isoformat() if tr.created_at else None,
        "updated_at": tr.modified_at.isoformat() if tr.modified_at else None,
    }


def _resolve_create_test_type(params: dict[str, Any]) -> str:
    """Resolve ``test.create``'s test type from ``test_type``/``type`` (#1151).

    Both spellings go through :func:`normalize_test_type` so they are validated
    identically: the canonical lowercase ``TestCaseType`` values and the
    deprecated TitleCase alias (``"Unit"`` -> ``"unit"``) are accepted, anything
    else is rejected with the same message regardless of which key carried it.

    ``test_type`` is canonical; ``type`` is a documented deprecated alias. When
    both are given and normalise to different values the call is refused rather
    than silently preferring one. Returns the canonical (lowercase) value; if
    neither key is present the service's own documented default applies, which
    is expressed by returning the legacy-default sentinel ``"Unit"`` (the
    service normalises it to ``"unit"``).
    """
    canonical: str | None = None
    source_param: str | None = None
    for param_name in ("test_type", "type"):
        raw = params.get(param_name)
        if raw is None:
            continue
        try:
            normalised = normalize_test_type(raw)
        except ValidationError as exc:
            raise ParameterError(str(exc)) from None
        if canonical is not None and normalised != canonical:
            raise ParameterError(
                f"Conflicting test type: '{source_param}'={params[source_param]!r} "
                f"and '{param_name}'={raw!r} normalise to different values."
            )
        canonical = normalised
        source_param = param_name
    # No key named at all: return the documented legacy default ("Unit"), which
    # the service normalises to the canonical "unit" (#953).
    return canonical if canonical is not None else "Unit"


def _parse_run_list_limit(params: dict[str, Any]) -> int:
    """Read and validate ``test.run_list``'s ``limit`` parameter.

    Absent (or ``null``) means :data:`_RUN_LIST_DEFAULT_LIMIT`. Raises
    ``ParameterError`` — which ``BaseToolGroup.execute_tool`` maps to
    ``VALIDATION_ERROR`` — for a non-integer, a bool (``True`` is an ``int``
    in Python but never a page size), or a value outside 1..max. A *string*
    digit sequence is accepted, because an MCP client that serialises a
    typed schema incorrectly is a client bug we should not turn into a
    500; ``limit="20"`` costs nothing to honour.
    """
    raw = params.get("limit")
    if raw is None or raw == "":
        return _RUN_LIST_DEFAULT_LIMIT
    if isinstance(raw, bool):
        raise ParameterError("Parameter 'limit' must be an integer.")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ParameterError(
            f"Parameter 'limit' must be an integer, got {raw!r}."
        ) from None
    if not 1 <= value <= _RUN_LIST_MAX_LIMIT:
        raise ParameterError(
            f"Parameter 'limit' must be between 1 and {_RUN_LIST_MAX_LIMIT}, got {value}."
        )
    return value


class McpTestToolGroup(BaseToolGroup):
    """COMP-MC-005 — Test tool group (16 tools)."""
    __test__ = False

    _TOOL_MAP = {
        "test.get": "_handle_get",
        "test.query": "_handle_query",
        "test.create": "_handle_create",
        "test.update": "_handle_update",
        "test.link": "_handle_link",
        "test.run_create": "_handle_run_create",
        "test.run_list": "_handle_run_list",
        "test.run_get": "_handle_run_get",
        "test.run_report_results": "_handle_run_report_results",
        "test.run_complete": "_handle_run_complete",
        "test.run_update": "_handle_run_update",
        "test.derive_from_requirement": "_handle_derive_from_requirement",
        "test.mark_reviewed": "_handle_mark_reviewed",
        "test.outdate": "_handle_outdate",
        # #2334: REST DELETE parity; same soft-delete service as test.outdate
        # (`TestService.delete_test_case`), so it is an alias.
        "test.delete": "_handle_delete",
        "test.reactivate": "_handle_reactivate",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "test.get",
            "description": (
                "Fetch a single TestCase by ID. The returned 'status' is the "
                "lifecycle state: draft|ready|approved|deprecated, or "
                "'outdated' for a soft-deleted test case. Change it via "
                "review/workflow transitions, not test.update. "
                "'execution_status' is the MANUAL Passed/Failed/Not Run "
                "annotation stored in the artifact's custom_fields; it is NOT "
                "the run outcome. Recording a result with "
                "test.run_report_results does not write it — the last-run "
                "outcome lives on TestRunResult (read it with test.run_get), "
                "and test.run_list / workspace.get_context derive their "
                "pass/fail counts from the most recent result."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the test case."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "test.query",
            "description": (
                "List TestCases in a workspace. Each entry carries 'status', "
                "the lifecycle state: draft|ready|approved|deprecated, or "
                "'outdated' for a soft-deleted test case. These values are "
                "lowercase, matching requirement and stakeholder-need status "
                "values, so one case-sensitive comparison works across "
                "entity types."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "include_outdated": {
                        "type": "boolean",
                        "description": "If true, include outdated (soft-deleted) test cases. Defaults to false.",
                    },
                },
                "required": workspace_query_required(),
            },
        },
        {
            "name": "test.create",
            "description": "Create a TestCase, optionally auto-linked to a requirement (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the target workspace."},
                    "title": {"type": "string", "description": "Test case title."},
                    "description": {"type": "string", "description": "Test case description."},
                    "steps": _STEP_LIST_SCHEMA,
                    "test_type": {
                        "type": "string",
                        "enum": sorted(_VALID_MODEL_TEST_TYPES),
                        "description": (
                            "Canonical TestCase.test_type column value (lowercase, "
                            "matches the attribute definition's enum options). "
                            "The deprecated TitleCase `type` alias is normalised "
                            "to this canonical form."
                        ),
                    },
                    # #1151: `type` used to advertise NO enum and looked like the
                    # primary field, so `type:"Acceptance"` was rejected while
                    # `test_type:"acceptance"` worked — two fields for one piece
                    # of information with different validation. It is kept as a
                    # deprecated alias but now carries the exact same enum and is
                    # validated through the same code path (see _handle_create).
                    "type": {
                        "type": "string",
                        "enum": sorted(_VALID_MODEL_TEST_TYPES),
                        "deprecated": True,
                        "description": (
                            "Deprecated alias of `test_type` (#816, #1151). "
                            "Accepts exactly the same values and is validated "
                            "identically; prefer `test_type`."
                        ),
                    },
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map) defined by this workspace's attribute definition."
                        ),
                    },
                    # #424: provenance. Optional; the default stays `manual` on
                    # purpose — test.create creates a *caller-named* test case
                    # (interactive client, not an LLM artefact). `unknown` is
                    # not offered (system/migration-only) and `reviewed` is not
                    # an input at all: it moves via test.mark_reviewed.
                    "origin": {
                        "type": "string",
                        "enum": list(_VALID_CLIENT_ORIGINS),
                        "description": (
                            "Provenance of the content. Defaults to 'manual'. "
                            "'ai_generated' marks LLM-produced content, which "
                            "starts unreviewed and does not count as "
                            "verification evidence until test.mark_reviewed."
                        ),
                    },
                    # #402: off-nominal categorisation.
                    "scenario_kind": {
                        "type": "string",
                        "enum": list(_VALID_SCENARIO_KINDS),
                        "description": "'nominal' (default) or 'off_nominal'.",
                    },
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **SYSTEM_FIELD_SCHEMA,
                    "linked_req_id": {
                        "type": "string",
                        "description": "Optional requirement UUID to create a 'verifies' TraceLink.",
                    },
                },
                "required": ["workspace_id", "title"],
            },
        },
        {
            "name": "test.update",
            "description": (
                "Update TestCase fields including execution_status (write, "
                "audited). NOTE: the 'status' key here is the EXECUTION "
                "status (Passed|Failed|Not Run) — not the lifecycle status "
                "returned by test.get/test.query "
                "(draft|ready|approved|deprecated). Prefer the explicit "
                "'execution_status' key; move the lifecycle state with the "
                "review/workflow transition tools instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the test case."},
                    "data": {
                        "type": "object",
                        "description": (
                            "Fields to update (title, description, steps, "
                            "test_type, custom_fields, execution_status). "
                            "'status' is accepted as a legacy alias for "
                            "execution_status."
                        ),
                        "properties": {
                            "title": {"type": "string"},
                            "description": {"type": "string"},
                            "steps": _STEP_LIST_SCHEMA,
                            "test_type": {
                                "type": "string",
                                "enum": sorted(_VALID_MODEL_TEST_TYPES),
                                "description": "Real lowercase TestCase.test_type value.",
                            },
                            "custom_fields": {
                                "type": "object",
                                "additionalProperties": True,
                                "description": (
                                    "Extended user-defined attributes (flat "
                                    "key/value map). Replaces the stored map."
                                ),
                            },
                            # #402: off-nominal categorisation (editable).
                            "scenario_kind": {
                                "type": "string",
                                "enum": list(_VALID_SCENARIO_KINDS),
                                "description": "'nominal' or 'off_nominal'.",
                            },
                            "execution_status": {
                                "type": "string",
                                "enum": sorted(_VALID_STATUSES),
                            },
                            # Attribut v3 WS2 (#936): Artifact-level system
                            # fields are applied through the gateway.
                            **SYSTEM_FIELD_SCHEMA,
                        },
                    },
                },
                "required": ["id"],
            },
        },
        {
            "name": "test.link",
            "description": "Create a 'verifies' TraceLink between a TestCase and a Requirement (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "test_id": {"type": "string", "description": "UUID of the test case."},
                    "req_id": {"type": "string", "description": "UUID of the requirement."},
                },
                "required": ["test_id", "req_id"],
            },
        },
        {
            "name": "test.run_create",
            "description": "Create a TestRun (write, audited).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the target workspace."},
                    "name": {"type": "string", "description": "Test run name."},
                    "ci_job_id": {"type": "string", "description": "Optional CI job identifier."},
                    "tested_artifact_version": {
                        "type": "string",
                        "description": (
                            "#1269: optional version identifier (commit SHA, "
                            "release tag, build number) of the artifact under "
                            "test this run executed against."
                        ),
                    },
                    "test_case_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of test case UUIDs to include.",
                    },
                },
                "required": ["workspace_id", "name"],
            },
        },
        {
            "name": "test.run_list",
            "description": (
                "List the TestRuns of a workspace, most recent first (read). "
                "#1080: the TestRun entity used to be reachable over MCP only "
                "by an id the caller already held (test.run_get) — a run "
                "created by CI or by another agent was invisible, while "
                "GET /api/v1/test-runs/ listed it. Each row carries 'status' "
                "— in_progress|passed|failed|partial|closed, the four-phase "
                "lifecycle's observable axis — plus 'result_summary' "
                "(total/passed/failed/blocked/not_run) and 'finished_at' "
                "(null while the run is still in_progress). Use "
                "test.run_get for the per-result rows."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace whose runs to list.",
                    },
                    "status": {
                        "type": "string",
                        "enum": list(_VALID_RUN_STATUSES),
                        "description": (
                            "Optional aggregate-status filter. Omit to return "
                            "every run of the workspace."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": _RUN_LIST_MAX_LIMIT,
                        "description": (
                            f"Maximum number of runs to return (default "
                            f"{_RUN_LIST_DEFAULT_LIMIT}, max "
                            f"{_RUN_LIST_MAX_LIMIT}). Applied in the query, so "
                            "a large workspace is not materialised whole."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "test.run_get",
            "description": (
                "Fetch a TestRun with its results by ID. The per-test-case "
                "run outcome lives in 'results[].status' (passed|failed|"
                "blocked|not_run); a TestCase's 'execution_status' "
                "(test.get) is a separate manual annotation and is not "
                "updated by reporting a result."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "UUID of the test run."},
                },
                "required": ["run_id"],
            },
        },
        {
            "name": "test.run_report_results",
            "description": (
                "Add result(s) to a TestRun (write, audited). Honours the "
                "four-phase lifecycle: results are upserted per "
                "(run, test_case), and the run's aggregate 'status' is then "
                "re-derived — in_progress while any result is still "
                "not_run, then passed (all passed) / failed (any failed) / "
                "partial (any blocked). A run explicitly finalised as "
                "'closed' by test.run_complete keeps that status; its result "
                "rows are still recorded. A single result object is accepted "
                "in place of a one-element array. This writes the run's "
                "TestRunResult rows only: the TestCase's own "
                "'execution_status' (test.get) is a separate manual "
                "annotation and stays unchanged, while run_list/"
                "workspace.get_context count pass/fail from the latest "
                "result."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "UUID of the test run."},
                    "results": {
                        "type": "array",
                        "description": (
                            "List of result entries. A single result object "
                            "(not wrapped in an array) is also accepted."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "test_case_id": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "description": "One of passed|failed|blocked|not_run.",
                                },
                                "message": {"type": "string"},
                                "duration_ms": {"type": "integer"},
                            },
                            "required": ["test_case_id"],
                        },
                    },
                },
                "required": ["run_id", "results"],
            },
        },
        {
            "name": "test.run_complete",
            "description": (
                "Finalize a TestRun (write, audited): recomputes the "
                "aggregate status from its recorded results (passed if all "
                "results passed, failed if any failed, partial if any is "
                "blocked/not_run, closed if it has no results at all) and "
                "sets finished_at. GH-403: closes the gap where the "
                "advertised created -> in_progress -> completed/failed "
                "lifecycle had no MCP tool to leave in_progress."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "UUID of the test run."},
                },
                "required": ["run_id"],
            },
        },
        {
            "name": "test.run_update",
            "description": (
                "Update TestRun metadata (write, audited): name, ci_job_id "
                "and/or tested_artifact_version. Omitted fields keep their "
                "current value. The run's lifecycle status and recorded "
                "results are NOT editable — finish a run with "
                "test.run_complete."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "UUID of the test run."},
                    "name": {"type": "string", "description": "New run name (max 255)."},
                    "ci_job_id": {
                        "type": "string",
                        "description": "New CI job identifier (max 255).",
                    },
                    "tested_artifact_version": {
                        "type": ["string", "null"],
                        "description": (
                            "Version identifier of the artifact under test "
                            "(commit SHA, release tag, build number)."
                        ),
                    },
                },
                "required": ["run_id"],
            },
        },
        {
            "name": "test.derive_from_requirement",
            "description": (
                "SysEng 2.0 N5: propose a TestCase draft (title, description, "
                "steps) for a Requirement via the LLM adapter. mode='preview' "
                "(default) returns the draft only — marked `ephemeral: true`, "
                "persists nothing; mode='write' (canonical persistence path) "
                "persists it as "
                "a TestCase and links it back to the requirement via a "
                "'verifies' trace link."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "requirement_id": {
                        "type": "string",
                        "description": "UUID of the source requirement.",
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["requirement_id"],
            },
        },
        {
            "name": "test.mark_reviewed",
            "description": (
                "#424: set the in-content review flag of a TestCase (write, "
                "audited). A test case with origin='ai_generated' starts "
                "unreviewed and does not count as verification evidence or "
                "test coverage until this flag is set. Independent of the "
                "workflow lifecycle state (test.get's 'status'). Idempotent. "
                "'reviewed' changes are the only way to make an AI-generated "
                "test case count."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "test_case_id": {
                        "type": "string",
                        "description": "UUID of the test case.",
                    },
                    "reviewed": {
                        "type": "boolean",
                        "description": "Target review state. Defaults to true.",
                    },
                    "change_reason": {
                        "type": "string",
                        "description": "Optional rationale, recorded on the audit trail.",
                    },
                },
                "required": ["test_case_id"],
            },
        },
        {
            "name": "test.outdate",
            "description": "Soft-delete a TestCase via the workflow engine's outdate escape hatch (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the test case."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "test.delete",
            "description": (
                "Soft-delete a TestCase (write) — the MCP twin of DELETE "
                "/api/v1/test-cases/{id}/. Alias of test.outdate: the row is kept as "
                "outdated and test.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the test case."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "test.reactivate",
            "description": "Restore an outdated TestCase to its previous state (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the test case."},
                },
                "required": ["id"],
            },
        },
    ]

    def __init__(
        self,
        service: TestService | None = None,
        trace_service: TraceLinkService | None = None,
        run_service: TestRunService | None = None,
        ai_derivation_service: AiDerivationService | None = None,
    ) -> None:
        self._service = service or TestService()
        self._trace_service = trace_service or TraceLinkService()
        self._run_service = run_service or TestRunService()
        self._ai_derivation_service = ai_derivation_service or AiDerivationService()

    # ------------------------------------------------------------------
    # test.get
    # ------------------------------------------------------------------

    def _handle_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.get — fetch a single TestCase by UUID."""
        tc_id = require_uuid(params, "id")
        try:
            tc = self._service.get_test_case(tc_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        return ToolResult.ok({"test_case": _test_case_to_dict(tc)})

    # ------------------------------------------------------------------
    # test.query
    # ------------------------------------------------------------------

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.query — list TestCases by workspace."""
        workspace_id = optional_uuid(params, "workspace_id")
        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for test.query.",
            )
        include_outdated = coerce_bool(params.get("include_outdated", False))
        try:
            test_cases = list(
                self._service.list_test_cases(
                    workspace_id, auth_context, include_deleted=include_outdated
                )
            )
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance).
        status_map = resolve_status_map(
            "TestCase", [tc.id for tc in test_cases]
        )
        return ToolResult.ok({
            "test_cases": [_test_case_to_dict(tc, status_map) for tc in test_cases],
            "count": len(test_cases),
        })

    # ------------------------------------------------------------------
    # test.create
    # ------------------------------------------------------------------

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.create — create a TestCase, optionally with 'verifies' TraceLink.

        ADR-L3-MC005-01: If linked_req_id is provided, automatically creates
        a 'verifies' TraceLink in the same logical operation.
        """
        title = require_param(params, "title")
        workspace_id = require_uuid(params, "workspace_id")
        # #816 / #953 / #1151: `test_type` is the canonical (lowercase)
        # ``TestCase.test_type`` value; `type` is a deprecated alias. Both are
        # resolved through ONE validation path (_resolve_create_test_type), so
        # the same value is accepted (or rejected) identically regardless of
        # which key carried it — the competing-fields defect #1151 reported.
        try:
            test_type = _resolve_create_test_type(params)
        except ParameterError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        description: str = params.get("description", "")
        linked_req_id = optional_uuid(params, "linked_req_id")
        # Issue #1976: `steps` is declared in the input schema and the service
        # supports it, but the handler never forwarded it — a create silently
        # dropped every step the caller sent. Validate the shape at the MCP
        # boundary (same normaliser/validator the service uses) so a malformed
        # payload is a VALIDATION_ERROR, then forward the typed steps.
        steps = params.get("steps")
        typed_steps = None
        if steps is not None:
            try:
                typed_steps = normalize_steps(steps)
                validate_steps(typed_steps)
            except ValidationError as exc:
                return validation_error(exc)
        # REQ-L2-AS-037: TestService.create_test_case already accepts
        # custom_fields; the handler used to drop it.
        custom_fields = params.get("custom_fields")
        # #424: provenance. Optional; the default stays `manual` on purpose —
        # test.create creates a caller-named test case (interactive client).
        # `reviewed` is NOT read from params: it is set via test.mark_reviewed.
        origin = params.get("origin") or TestCaseOrigin.MANUAL
        if origin not in _VALID_CLIENT_ORIGINS:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Invalid origin '{origin}'. Valid: "
                f"{list(_VALID_CLIENT_ORIGINS)}",
            )
        # #402: off-nominal categorisation.
        scenario_kind = params.get("scenario_kind") or ScenarioKind.NOMINAL
        if scenario_kind not in _VALID_SCENARIO_KINDS:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Invalid scenario_kind '{scenario_kind}'. Valid: "
                f"{list(_VALID_SCENARIO_KINDS)}",
            )

        # Ledger gap #1 / issue #881: same central gate as
        # TestCaseViewSet.create.
        definition_error = validate_artifact_write(
            auth_context, "TestCase", workspace_id, dict(params), None
        )
        if definition_error is not None:
            return definition_error

        # #1151: both input spellings are already resolved onto the canonical
        # lowercase value by _resolve_create_test_type, so a single forward
        # through `test_type` validates and applies them identically.
        try:
            # Codeberg #313: suppress create_test_case's single internal
            # _audit() call for the same entity — write_mcp_audit below is
            # the sole entry.
            with rule_write(sent=sent_names(params)):
                with mcp_audit_handoff():
                    tc = self._service.create_test_case(
                        workspace_id=workspace_id,
                        title=str(title),
                        ctx=auth_context,
                        description=description,
                        test_type=test_type,
                        steps=typed_steps,
                        custom_fields=custom_fields,
                        origin=origin,
                        scenario_kind=scenario_kind,
                    )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    "TestCase", tc, system_field_values(params), auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TestCase",
            entity_id=tc.id,
            tool_name="test.create",
            api_key=api_key,
        )

        trace_link_id: str | None = None
        if linked_req_id:
            try:
                # Codeberg #313: suppress create_trace_link's single
                # internal _audit() call for the same TraceLink —
                # write_mcp_audit below is the sole entry.
                with mcp_audit_handoff():
                    tl = self._trace_service.create_trace_link(
                        source_id=tc.artifact_id,
                        target_id=linked_req_id,
                        link_type="verifies",
                        ctx=auth_context,
                    )
                trace_link_id = str(tl.id) if hasattr(tl, "id") else None
                write_mcp_audit(
                    ctx=auth_context,
                    operation="create",
                    entity_type="TraceLink",
                    entity_id=UUID(trace_link_id) if trace_link_id else tc.id,
                    tool_name="test.create",
                    api_key=api_key,
                    details={
                        "source_id": str(tc.artifact_id),
                        "target_id": str(linked_req_id),
                        "link_type": "verifies",
                    },
                )
            except Exception as exc:  # noqa: BLE001 — best-effort verifies-link; logged warning
                logger.warning("TraceLink creation failed in test.create: %s", exc)

        response_data: dict[str, Any] = {"test_case": _test_case_to_dict(tc)}
        if trace_link_id:
            response_data["trace_link_id"] = trace_link_id
        return ToolResult.ok(response_data)

    # ------------------------------------------------------------------
    # test.update
    # ------------------------------------------------------------------

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.update — update TestCase fields including execution_status.

        ADR-L3-MC005-02: status written as 'status' field in data dict.
        """
        tc_id = require_uuid(params, "id")
        data: dict[str, Any] = params.get("data") or {}
        # Attribut v3 WS2 (#936): owner/reporter/priority live on the Artifact;
        # the nested `data` object carries them for this group. Applied inside
        # each branch's try block (below) so a rejected value maps to
        # VALIDATION_ERROR instead of the dispatcher's blanket INTERNAL_ERROR.
        system_values = system_field_values(data)

        # Handle execution_status update path
        status = data.get("status") or data.get("execution_status")
        if status:
            if status not in _VALID_STATUSES:
                # GH-453: test.get/test.query now return the *lifecycle*
                # status, so "read a test case, send it back" lands here with
                # a lifecycle value. Say so explicitly instead of only listing
                # the execution statuses, which reads like the caller invented
                # the value.
                hint = ""
                if status in _LIFECYCLE_STATES:
                    hint = (
                        f" '{status}' is the lifecycle status returned by "
                        "test.get/test.query, which test.update cannot "
                        "change — use the review/workflow transition tools "
                        "for that."
                    )
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Invalid status '{status}'. Valid: {sorted(_VALID_STATUSES)}."
                    f"{hint}",
                )
            try:
                # Codeberg #313: suppress update_test_status's single
                # internal _audit() call for the same entity —
                # write_mcp_audit below is the sole entry.
                with rule_write(sent=sent_names(data)):
                    with mcp_audit_handoff():
                        tc = self._service.update_test_status(
                            test_case_id=tc_id,
                            execution_status=status,
                            ctx=auth_context,
                        )
                    apply_system_fields("TestCase", tc, system_values, auth_context)
            except NotFoundError as exc:
                return ToolResult.error("NOT_FOUND", str(exc))
            except ValidationError as exc:
                return validation_error(exc)
            except PermissionDeniedError as exc:
                return ToolResult.error("PERMISSION_DENIED", str(exc))
        else:
            # General field update
            try:
                # Ledger gap #1 / issue #881: same central gate as
                # TestCaseViewSet.partial_update. workspace_id is not part of
                # this tool's params, so it is resolved via a lookup first.
                existing_tc = self._service.get_test_case(tc_id, auth_context)
                changed_fields = {
                    name: data[name]
                    for name in (
                        "title", "description", "steps", "test_type",
                        "custom_fields", "scenario_kind",
                    )
                    if name in data
                }
                changed_fields.update(system_values)
                definition_error = validate_artifact_write(
                    auth_context,
                    "TestCase",
                    getattr(getattr(existing_tc, "artifact", None), "workspace_id", None),
                    changed_fields,
                    {"__exists__": True},
                )
                if definition_error is not None:
                    return definition_error

                # Only forward optional fields the caller actually sent: both
                # use an `_UNSET` sentinel, so an absent key must not clear the
                # stored value.
                optional_kwargs: dict[str, Any] = {}
                if "test_type" in data:
                    optional_kwargs["test_type"] = data["test_type"]
                if "custom_fields" in data:
                    optional_kwargs["custom_fields"] = data["custom_fields"]
                # #402: `scenario_kind` is editable; `origin`/`reviewed` are
                # deliberately not accepted here (`origin` is write-once,
                # `reviewed` moves via test.mark_reviewed).
                if "scenario_kind" in data:
                    optional_kwargs["scenario_kind"] = data["scenario_kind"]

                # Codeberg #313: suppress update_test_case's single internal
                # _audit() call for the same entity — write_mcp_audit below
                # is the sole entry.
                with rule_write(sent=sent_names(data)):
                    with mcp_audit_handoff():
                        tc = self._service.update_test_case(
                            test_case_id=tc_id,
                            ctx=auth_context,
                            title=data.get("title"),
                            description=data.get("description"),
                            steps=data.get("steps"),
                            **optional_kwargs,
                        )
                    apply_system_fields("TestCase", tc, system_values, auth_context)
            except NotFoundError as exc:
                return ToolResult.error("NOT_FOUND", str(exc))
            except ValidationError as exc:
                return validation_error(exc)
            except PermissionDeniedError as exc:
                return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="TestCase",
            entity_id=tc.id,
            tool_name="test.update",
            api_key=api_key,
        )
        return ToolResult.ok({"test_case": _test_case_to_dict(tc)})

    # ------------------------------------------------------------------
    # test.link
    # ------------------------------------------------------------------

    def _handle_link(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.link — create a 'verifies' TraceLink between TestCase and Requirement.

        ADR-L3-MC005-03: Link type is always 'verifies' for test→requirement links.
        """
        test_id = require_uuid(params, "test_id")
        req_id = require_uuid(params, "req_id")

        # Fetch the TestCase to get its artifact_id
        try:
            tc = self._service.get_test_case(test_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        try:
            # Codeberg #313: suppress create_trace_link's single internal
            # _audit() call for the same TraceLink — write_mcp_audit below
            # is the sole entry.
            with mcp_audit_handoff():
                tl = self._trace_service.create_trace_link(
                    source_id=UUID(str(tc.artifact_id)),
                    target_id=req_id,
                    link_type="verifies",
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        trace_link_id = str(tl.id) if hasattr(tl, "id") else str(test_id)

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TraceLink",
            entity_id=UUID(trace_link_id),
            tool_name="test.link",
            api_key=api_key,
            details={
                "source_id": str(tc.artifact_id),
                "target_id": str(req_id),
                "link_type": "verifies",
            },
        )
        return ToolResult.ok({
            "trace_link": {
                "id": trace_link_id,
                "test_case_id": str(test_id),
                "requirement_id": str(req_id),
                "link_type": "verifies",
            }
        })


    # ------------------------------------------------------------------
    # test.run_create
    # ------------------------------------------------------------------

    def _handle_run_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_create — create a TestRun."""
        # Issue #459 (finding 1): a client-supplied but unrecognised parameter
        # (e.g. a singular "test_case_id" typo for the documented array
        # "test_case_ids") used to be silently dropped — the run was still
        # created, just without the intended test cases attached. Reject it
        # explicitly instead, naming the allowed parameters.
        # The allow-list is derived from the published inputSchema rather than
        # duplicated here, so a new schema property can never turn a
        # documented call into a VALIDATION_ERROR.
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_create"),
            tool_name="test.run_create",
        )
        workspace_id = require_uuid(params, "workspace_id")
        name = require_param(params, "name")
        ci_job_id: str = params.get("ci_job_id", "")
        # #1269: optional artifact revision the run is pinned to.
        tested_artifact_version = params.get("tested_artifact_version")
        test_case_ids_raw = params.get("test_case_ids", [])
        if test_case_ids_raw is None:
            test_case_ids_raw = []
        if not isinstance(test_case_ids_raw, list):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "test_case_ids must be a list of valid UUIDs.",
            )

        try:
            test_case_ids = [UUID(str(tc)) for tc in test_case_ids_raw]
        except (ValueError, AttributeError, TypeError):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "test_case_ids must be a list of valid UUIDs.",
            )

        try:
            # Codeberg #313: suppress create_test_run's single internal
            # _audit() call for the same entity — write_mcp_audit below is
            # the sole entry.
            with mcp_audit_handoff():
                tr = self._run_service.create_test_run(
                    workspace_id=workspace_id,
                    name=str(name),
                    ctx=auth_context,
                    ci_job_id=str(ci_job_id),
                    test_case_ids=test_case_ids,
                    tested_artifact_version=tested_artifact_version,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="TestRun",
            entity_id=tr.id,
            tool_name="test.run_create",
            api_key=api_key,
        )

        return ToolResult.ok({
            "test_run": _test_run_to_dict(tr),
        })

    # ------------------------------------------------------------------
    # test.run_list
    # ------------------------------------------------------------------

    def _handle_run_list(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_list — list a workspace's TestRuns, newest first (#1080).

        Scoping mirrors ``test.query`` and every other workspace-scoped read:
        ``workspace_id`` is **required** in the published inputSchema, so the
        dispatcher narrows the caller's roles to that workspace and answers
        ``PERMISSION_DENIED`` for a workspace they hold no role in (see
        ``mcp_server.workspace_scope``), and
        ``TestRunService.list_test_runs`` additionally arms the tenant context
        before its query — a foreign-tenant run is invisible either way.
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_list"),
            tool_name="test.run_list",
        )
        workspace_id = require_uuid(params, "workspace_id")
        status = params.get("status")
        if status is not None and str(status) not in _VALID_RUN_STATUSES:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"Invalid status '{status}'. Valid: {list(_VALID_RUN_STATUSES)}",
            )
        limit = _parse_run_list_limit(params)

        try:
            runs = self._run_service.list_test_runs(workspace_id, auth_context)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        if status is not None:
            runs = runs.filter(status=str(status))
        # Slice before materialising: TestRunService returns a lazy QuerySet
        # precisely so a caller can LIMIT/OFFSET instead of loading every run.
        runs = list(runs[:limit])
        return ToolResult.ok(
            {
                "test_runs": [_test_run_to_dict(tr) for tr in runs],
                "count": len(runs),
            }
        )

    # ------------------------------------------------------------------
    # test.run_get
    # ------------------------------------------------------------------

    def _handle_run_get(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_get — fetch a TestRun by UUID."""
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_get"),
            tool_name="test.run_get",
        )
        run_id = require_uuid(params, "run_id")
        try:
            tr = self._run_service.get_test_run(run_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        results = [
            {
                "id": str(r.id),
                "test_case_id": str(r.test_case_id) if r.test_case_id else None,
                "test_case_title": r.test_case_title,
                "status": r.status,
                "message": r.message,
                "duration_ms": r.duration_ms,
            }
            for r in tr.results.all()
        ]

        return ToolResult.ok({
            # #1080: shared shape with test.run_list's rows, so a caller can
            # list runs, pick one and read it without reconciling two shapes.
            "test_run": _test_run_to_dict(tr),
            "results": results,
            "result_count": len(results),
        })

    # ------------------------------------------------------------------
    # test.run_report_results
    # ------------------------------------------------------------------

    def _handle_run_report_results(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_report_results — add results to a TestRun (bulk).

        REQ-L2-MC-013: accepts run_id + list of results.
        Each result entry: {test_case_id, status, message?, duration_ms?}
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_report_results"),
            tool_name="test.run_report_results",
        )
        run_id = require_uuid(params, "run_id")
        results_raw = params.get("results", [])

        # Accept a single result object as well as a list (REQ-L2-MC-013).
        if isinstance(results_raw, dict):
            results_raw = [results_raw]

        if not results_raw or not isinstance(results_raw, list):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'results' must be a non-empty array.",
            )

        # Validate each entry
        normalized: list[dict] = []
        for entry in results_raw:
            if not isinstance(entry, dict):
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "Each result entry must be an object.",
                )
            tc_id = entry.get("test_case_id")
            if not tc_id:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "Each result entry must have a 'test_case_id'.",
                )
            status = entry.get("status", "not_run")
            if status not in _VALID_RUN_RESULT_STATUSES:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Invalid status '{status}'. Valid: {sorted(_VALID_RUN_RESULT_STATUSES)}",
                )
            normalized.append({
                "test_case_id": str(tc_id),
                "status": status,
                "message": entry.get("message", ""),
                "duration_ms": entry.get("duration_ms"),
            })

        try:
            # Codeberg #313: suppress add_results_bulk's single internal
            # _audit() call (one batch-level "update"/TestRun entry, not
            # per-result) — write_mcp_audit below is the sole entry.
            with mcp_audit_handoff():
                created = self._run_service.add_results_bulk(
                    test_run_id=run_id,
                    results=normalized,
                    ctx=auth_context,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="TestRun",
            entity_id=run_id,
            tool_name="test.run_report_results",
            api_key=api_key,
            details={"count": len(created)},
        )

        return ToolResult.ok({
            "recorded": len(created),
            "results": [
                {
                    "id": str(r.id),
                    "test_case_id": str(r.test_case_id) if r.test_case_id else None,
                    "test_case_title": r.test_case_title,
                    "status": r.status,
                }
                for r in created
            ],
        })

    # ------------------------------------------------------------------
    # test.run_complete
    # ------------------------------------------------------------------

    def _handle_run_complete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_complete — finalize a TestRun (GH-403).

        Delegates to the same ``TestRunService.close_test_run`` the REST
        ``POST /api/v1/test-runs/{id}/close/`` (and ``/complete/`` alias)
        endpoints already use, so MCP and REST callers observe identical
        aggregate-status semantics.
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_complete"),
            tool_name="test.run_complete",
        )
        run_id = require_uuid(params, "run_id")
        try:
            with mcp_audit_handoff():
                tr = self._run_service.close_test_run(
                    test_run_id=run_id, ctx=auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="TestRun",
            entity_id=tr.id,
            tool_name="test.run_complete",
            api_key=api_key,
            details={"status": tr.status},
        )

        return ToolResult.ok({
            "test_run": _test_run_to_dict(tr),
        })

    def _handle_run_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.run_update — PATCH /api/v1/test-runs/{id}/ metadata.

        Only the three mutable columns the REST ``TestRunViewSet.partial_update``
        forwards are accepted; ``None`` means "leave unchanged" in
        ``TestRunService.update_test_run``. The lifecycle status and the
        recorded results stay immutable (finish a run with
        ``test.run_complete``).
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.run_update"),
            tool_name="test.run_update",
        )
        run_id = require_uuid(params, "run_id")
        name = params.get("name")
        if name is not None:
            name = str(name)
            if not name.strip():
                return ToolResult.error(
                    "VALIDATION_ERROR", "'name' must not be empty."
                )
            if len(name) > 255:
                return ToolResult.error(
                    "VALIDATION_ERROR", "'name' must be at most 255 characters."
                )
        ci_job_id = params.get("ci_job_id")
        if ci_job_id is not None:
            ci_job_id = str(ci_job_id)
            if len(ci_job_id) > 255:
                return ToolResult.error(
                    "VALIDATION_ERROR",
                    "'ci_job_id' must be at most 255 characters.",
                )
        if "tested_artifact_version" in params:
            tested_artifact_version = params["tested_artifact_version"]
            if tested_artifact_version is not None:
                tested_artifact_version = str(tested_artifact_version)
                if len(tested_artifact_version) > 255:
                    return ToolResult.error(
                        "VALIDATION_ERROR",
                        "'tested_artifact_version' must be at most 255 characters.",
                    )
        else:
            tested_artifact_version = _UNSET
        if (
            name is None
            and ci_job_id is None
            and "tested_artifact_version" not in params
        ):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "No updatable field supplied; name at least one of name, "
                "ci_job_id, tested_artifact_version.",
            )
        try:
            with mcp_audit_handoff():
                tr = self._run_service.update_test_run(
                    test_run_id=run_id,
                    ctx=auth_context,
                    name=name,
                    ci_job_id=ci_job_id,
                    tested_artifact_version=tested_artifact_version,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="TestRun",
            entity_id=tr.id,
            tool_name="test.run_update",
            api_key=api_key,
        )
        return ToolResult.ok({"test_run": _test_run_to_dict(tr)})

    def _handle_derive_from_requirement(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.derive_from_requirement — propose (or persist) a TestCase draft.

        Draft/Accept pattern (REQ-L2-AI-001), extended with mode/policy
        (Phase 3, REQ-L2-AI-003): mode="preview" (default, unchanged Phase-2
        behaviour) returns the draft only; mode="write" persists it as a
        TestCase via TestService.create_test_case and creates the 'verifies'
        TraceLink back to the source requirement via
        AiDerivationService._write_derived_entity.
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.derive_from_requirement"),
            tool_name="test.derive_from_requirement",
        )
        requirement_id = require_uuid(params, "requirement_id")
        mode, policy = _parse_mode_policy(params)

        try:
            preview = self._ai_derivation_service.derive_testcase_from_requirement(
                auth_context, requirement_id
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except LlmResponseError as exc:
            # #1416: forward the cause-specific code classified at the service
            # seam (LLM_TIMEOUT / LLM_UNAVAILABLE / LLM_TOKEN_LIMIT_EXCEEDED /
            # LLM_OUTPUT_INVALID) instead of collapsing every cause into
            # INTERNAL_ERROR — same mapping as AiDerivationToolGroup.
            return ToolResult.error(exc.error_code, str(exc))

        if mode == "preview":
            return ToolResult.ok(preview)

        try:
            req = self._ai_derivation_service._get_requirement(requirement_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        workspace_id = req.artifact.workspace_id
        draft = preview["draft"]

        # The TestCase model already has a structured JSONField `steps`
        # (list of {step, expected_result}) — see persistence.models.TestCase
        # — so the draft's steps are persisted as-is via TestService, no
        # folding into `description` needed.
        try:
            result = self._ai_derivation_service._write_derived_entity(
                ctx=auth_context,
                workspace_id=workspace_id,
                item_type="TestCase",
                create_fn=lambda: self._service.create_test_case(
                    workspace_id=workspace_id,
                    title=draft["title"],
                    ctx=auth_context,
                    description=draft["description"],
                    steps=draft["steps"],
                    # #424 producer P3: this is the productive LLM persistence
                    # path (the draft comes from the LLM adapter), so the row is
                    # marked AI-generated and unreviewed. Leaving the service
                    # default (`manual`) here was the false-green root cause:
                    # mock/LLM-derived test cases counted as full coverage.
                    origin="ai_generated",
                    reviewed=False,
                ),
                # SE endpoint semantics fix TestCase as the link *source* for
                # 'verifies' (traceability.types.SE_LINK_SEMANTICS), so the
                # new TestCase — not the requirement — must be the source.
                source_entity_id=requirement_id,
                source_item_type="Requirement",
                link_type=LinkType.VERIFIES.value,
                policy=policy,
                new_entity_is_link_source=True,
            )
        except ValidationError as exc:
            return validation_error(exc)
        except NotFoundError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            # #626: this tool creates exactly one new TestCase -- reuse
            # "create", the REST pendant (was the undeclared
            # "derive_from_requirement", silently rejected by full_clean()).
            operation="create",
            entity_type="TestCase",
            entity_id=UUID(result["id"]),
            tool_name="test.derive_from_requirement",
            api_key=api_key,
            details={"source_requirement_id": str(requirement_id), "policy": policy},
        )
        # Systemaudit 2026-08-27 item 11: mode="preview" forwards the
        # service's dict verbatim (so its `is_mock_fallback` reaches the
        # client for free), but this write-mode response is a fixed literal
        # that would silently drop the flag — and knowing that the TestCase
        # just persisted came from the mock fallback rather than a real
        # provider matters more, not less, than knowing it about a draft.
        # `.get` with a default keeps this tolerant of a service double that
        # returns only `draft`.
        return ToolResult.ok(
            {
                "written": result,
                "is_mock_fallback": bool(preview.get("is_mock_fallback", False)),
            }
        )

    # ------------------------------------------------------------------
    # test.mark_reviewed (#424)
    # ------------------------------------------------------------------

    def _handle_mark_reviewed(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.mark_reviewed — set the in-content review flag (#424).

        The only write path for ``reviewed`` (test.update does not accept it).
        Idempotent: a call that does not change the stored value bumps no
        version and writes no second revision, but is still audited.
        """
        reject_unknown_params(
            params,
            allowed=self.schema_param_names("test.mark_reviewed"),
            tool_name="test.mark_reviewed",
        )
        tc_id = require_uuid(params, "test_case_id")
        reviewed = params.get("reviewed", True)
        if not isinstance(reviewed, bool):
            return ToolResult.error(
                "VALIDATION_ERROR", "Parameter 'reviewed' must be a boolean."
            )
        change_reason: str = params.get("change_reason") or ""

        try:
            # Codeberg #313: suppress mark_reviewed's single internal _audit()
            # call for the same entity — write_mcp_audit below is the sole entry.
            with mcp_audit_handoff():
                tc = self._service.mark_reviewed(
                    tc_id,
                    auth_context,
                    reviewed=reviewed,
                    change_reason=change_reason,
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="TestCase",
            entity_id=tc_id,
            tool_name="test.mark_reviewed",
            api_key=api_key,
            details={"reviewed": bool(tc.reviewed)},
        )
        return ToolResult.ok(
            {"id": str(tc.id), "reviewed": bool(tc.reviewed), "version": tc.version}
        )

    # ------------------------------------------------------------------
    # test.outdate / test.delete
    # ------------------------------------------------------------------

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.delete — REST DELETE parity alias for test.outdate (M-2118)."""
        return self._handle_outdate(
            params=params,
            auth_context=auth_context,
            api_key=api_key,
            tool_name="test.delete",
        )

    def _handle_outdate(
        self,
        *,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
        tool_name: str = "test.outdate",
    ) -> ToolResult:
        """test.outdate — soft-delete through TestService (write, audited).

        P1.10: routed through ``TestService.delete_test_case`` — the same call
        REST's ``DELETE /api/v1/tests/{id}/`` makes — instead of the raw
        ``workflow.services.outdate`` escape hatch, which ignores its ``reason``
        argument since Phase 4. The service enforces the item-level write rule
        (#1716) and writes the ``AuditEntry`` carrying the resolved reason.
        """
        tc_id = require_uuid(params, "id")
        reason: str = soft_delete_reason(params)

        try:
            tc = self._service.get_test_case(tc_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        # Preset gate: unlike Requirement/StakeholderNeed, TestService's delete
        # does not consult the workspace's change_reason policy, so the MCP
        # surface enforces it here rather than let a mandated reason go
        # unrecorded (§7.2 of docs/api/MCP-SURFACE.md).
        from application.preset_policy_service import get_preset_policy_service

        if not reason and get_preset_policy_service().is_change_reason_required(
            str(tc.artifact.workspace_id)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "change_reason is required by preset policy."
            )

        # Domain errors are mapped centrally by BaseToolGroup.execute_tool.
        self._service.delete_test_case(tc_id, auth_context, change_reason=reason)

        write_mcp_audit(
            ctx=auth_context,
            # #626: reuse "delete", the REST pendant for a soft-delete (was
            # the undeclared "outdate", silently rejected by full_clean()).
            operation="delete",
            entity_type="TestCase",
            entity_id=tc_id,
            tool_name=tool_name,
            api_key=api_key,
            # REQ-L2-MC-012 provenance the domain entry does not carry; the
            # resolved reason rides along for audit-trail comparability.
            details={"change_reason": reason},
        )
        return ToolResult.ok({"id": str(tc_id), "status": "outdated"})

    # ------------------------------------------------------------------
    # test.reactivate
    # ------------------------------------------------------------------

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """test.reactivate — restore a previously outdated TestCase (write, audited)."""
        tc_id = require_uuid(params, "id")

        try:
            tc = self._service.get_test_case(tc_id, auth_context)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))

        from workflow.services import reactivate

        try:
            result = reactivate(
                item_id=tc_id,
                item_type="TestCase",
                workspace_id=tc.artifact.workspace_id,
                ctx=auth_context,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        except ValueError as exc:
            return ToolResult.error("INVALID_STATE", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            # #626: reuse "transition" (was the undeclared "reactivate",
            # silently rejected by full_clean()) -- same convention as #573.
            operation="transition",
            entity_type="TestCase",
            entity_id=tc_id,
            tool_name="test.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(tc_id), "status": result.new_state})


# Backward-compatible alias (canonical public name)
TestToolGroup = McpTestToolGroup

__all__ = ["McpTestToolGroup", "TestToolGroup"]
