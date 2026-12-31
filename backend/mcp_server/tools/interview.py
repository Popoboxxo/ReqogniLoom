"""
MCP Tool Group for cross-host structured Interviews (Interview-Management-Engine spec §4).

Wraps InterviewService (Task 3) for interview.start / interview.get_state /
interview.answer / interview.list / interview.get /
interview.grounding_context (Task 5, structural + Task 6 AI-assisted
ranking) / interview.formalize (all 8 in-scope artifact types via
ARTIFACT_CREATION_ADAPTERS) /
interview.set_target (issue #540, confirms a grounding_context()
candidate as formalize()'s update target -- Requirement only: formalize()'s
grounded-update branch) /
interview.propose (multi-artifact plan Task 6, read-only pending-proposal
readout) /
interview.chat (issue #1164, server-generated conversational turn -- MCP
parity with REST's POST /api/v1/interviews/{id}/chat/).
"""
from __future__ import annotations

from typing import Any

from application.base import (
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ValidationError,
)
from application.interview_proposal_errors import ProposalValidationError
from application.interview_service import InterviewService
from mcp_server.tools.base import (
    BaseToolGroup,
    ToolResult,
    optional_int,
    require_param,
    require_uuid,
    resolve_engine_status,
    resolve_status_map,
    validation_error,
    write_mcp_audit,
)
from persistence.models import InterviewSession


def _proposal_error_result(exc: ProposalValidationError) -> ToolResult:
    """One MCP error shape for every rejected multi-artifact proposal (#1990).

    ProposalValidationError already carries its reason (``code``) inside
    ``details``, so propose/formalize answer the identical body REST's error
    envelope produces (same ``VALIDATION_ERROR`` transport code, same
    ``reason``/``item_index``/``field``/``fields`` payload). Keeping this in one
    helper is what stops the two handlers from drifting apart -- formalize used
    to drop code/details entirely and answer the bare message.
    """
    return ToolResult.error(
        "VALIDATION_ERROR", str(exc), details=dict(exc.details)
    )


def _session_to_dict(session: Any, status_map: dict[str, str] | None = None) -> dict:
    return {
        "id": str(session.id),
        "workspace_id": str(session.workspace_id),
        "artifact_type": session.artifact_type,
        "status": resolve_engine_status(
            "Interview", session.id, status_map=status_map
        ),
    }


class InterviewToolGroup(BaseToolGroup):
    """interview.* tool group (start/get_state/answer/list/get)."""

    _TOOL_MAP = {
        "interview.start": "_handle_start",
        "interview.get_state": "_handle_get_state",
        "interview.answer": "_handle_answer",
        "interview.list": "_handle_list",
        "interview.get": "_handle_get",
        "interview.grounding_context": "_handle_grounding_context",
        "interview.formalize": "_handle_formalize",
        "interview.set_target": "_handle_set_target",
        "interview.abandon": "_handle_abandon",
        "interview.propose": "_handle_propose",
        "interview.chat": "_handle_chat",
        # Issue #2592: the standard workflow surface every tracked type has.
        "interview.transitions": "_handle_transitions",
        "interview.transition": "_handle_transition",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "interview.start",
            "description": (
                "Start a new interview session in a workspace (write). Two "
                "modes: session_kind='single' drives one typed artifact and "
                "requires artifact_type; session_kind='multi' starts a "
                "type-less multi-artifact discovery session. Omitting "
                "artifact_type (without an explicit session_kind) starts the "
                "multi discovery mode -- the MCP equivalent of the UI's "
                "'I don't know yet which artifact type I need' entry; the "
                "pre-#1361 behaviour was a hard -32602 from the defaulted "
                "single mode instead. Omitting artifact_type while explicitly "
                "asking for session_kind='single' stays a clean validation "
                "error. Returns the new session_id plus its current interview "
                "state so the caller can immediately render the first question "
                "(multi sessions return state without phase/missing_fields, "
                "which do not exist in that mode)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "artifact_type": {
                        "type": "string",
                        "description": (
                            "Target artifact type, e.g. 'Requirement', 'Risk', "
                            "'TestCase'. Required when session_kind='single' "
                            "(the default whenever this property is set); "
                            "omit it (and session_kind) to start a multi "
                            "discovery session instead. Must be omitted for "
                            "an explicit session_kind='multi'."
                        ),
                    },
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "session_kind": {
                        "type": "string",
                        "enum": ["single", "multi"],
                        "description": (
                            "Interview mode: 'single' drives one typed artifact "
                            "via its per-type protocol; 'multi' lets the LLM "
                            "propose several possibly different-typed artifacts "
                            "(read them via interview.propose). When omitted it "
                            "is derived: 'single' if artifact_type is present, "
                            "else 'multi' (discovery)."
                        ),
                    },
                    "seed_context": {
                        "type": "object",
                        "description": (
                            "Optional pre-known field values to seed the session's "
                            "collected_fields with, e.g. when the caller already "
                            "knows some answers before the interview starts."
                        ),
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "interview.get_state",
            "description": (
                "Fetch the current progress of an interview session: phase, "
                "collected_fields, missing_fields and grounding_snapshot. "
                "Any host can call this to resume a session started elsewhere."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.answer",
            "description": (
                "Record an answer for one named protocol field (write). The field "
                "name is resolved across ALL phases of the session's protocol, not "
                "just the current one, so an already-collected field can be "
                "answered again."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                    "field": {"type": "string", "description": "Field name being answered."},
                    "value": {"description": "Answer value (type depends on the field's declared type)."},
                },
                "required": ["session_id", "field", "value"],
            },
        },
        {
            "name": "interview.list",
            "description": "List interview sessions in a workspace, optionally filtered by status.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "status": {
                        "type": "string",
                        "description": "Optional status filter: in_progress, completed, or abandoned.",
                    },
                },
                "required": ["workspace_id"],
            },
        },
        {
            "name": "interview.get",
            "description": "Fetch one interview session's summary (id, workspace, artifact_type, status) by id.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.grounding_context",
            "description": (
                "Structural (non-AI) grounding: find existing artifacts whose title "
                "overlaps the session's collected title, so the interview can flag "
                "possible duplicates before a new artifact is created. Only "
                "Requirement is wired up so far; other artifact types return no "
                "candidates for now. Refreshes and returns the session's "
                "grounding_snapshot."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.formalize",
            "description": (
                "Turn the session's collected answers into real artifact(s) (write). "
                "Single-kind sessions create one artifact of the session's "
                "artifact_type -- Requirement, ArchitectureElement, "
                "StakeholderNeed, Risk, TestCase, Adr, Issue or Goal -- "
                "through that type's production create service, so workflow "
                "state is initialized; or, if grounding set a target (the target "
                "must be a Requirement), updates the existing Requirement instead, "
                "re-checking at write time that the target still exists. Multi-kind sessions take "
                "a caller-confirmed proposal and create every item atomically; "
                "the proposal covers the same eight types (glossary terms are "
                "managed on the glossary surface, not proposed by an interview). "
                "Marks the session completed and returns resulting_artifact_ids."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                    # CR-05: REST parity. POST /api/v1/interviews/{id}/formalize/
                    # already forwarded `confirmed_proposal`; this tool's schema
                    # had no such property and its handler passed no third
                    # argument, so a multi-kind session over MCP ALWAYS failed
                    # with "confirmed_proposal is required for a multi-mode
                    # interview" -- the published multi path was permanently
                    # blocked. Deliberately OPTIONAL, not required: single-kind
                    # sessions must keep formalizing with session_id alone (the
                    # single path ignores this argument entirely, exactly as it
                    # ignores it over REST). Same list-of-{type, fields, links}
                    # shape and same VALIDATION_ERROR channel as REST.
                    "confirmed_proposal": {
                        "type": "array",
                        "description": (
                            "Required for multi-kind sessions: the caller-confirmed "
                            "proposal to create. One item per artifact, each "
                            '{"type": <one of Requirement | ArchitectureElement | '
                            'StakeholderNeed | Risk | TestCase | Adr | Issue | Goal>, '
                            '"fields": {...}, "links": [{"from": <item index>, '
                            '"to": <item index>, "type": <link type>}]}. All items are '
                            "created in ONE transaction; any failure rolls the whole "
                            "batch back. Ignored by single-kind sessions."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string"},
                                "fields": {"type": "object"},
                                "links": {"type": "array", "items": {"type": "object"}},
                            },
                            "required": ["type", "fields"],
                        },
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.set_target",
            "description": (
                "Pin an existing artifact (by artifact_id) as this session's "
                "formalize() target (write). Once set, formalize() updates "
                "that existing Requirement instead of creating a new one. "
                "Requirement only: formalize()'s grounded-UPDATE branch is "
                "Requirement-only (its CREATE branch supports all 8 in-scope "
                "types). Start a session without a target for the others. "
                "Re-validates that artifact_id resolves to a real Requirement "
                "right now. Returns the session's refreshed state."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                    "artifact_id": {
                        "type": "string",
                        "description": "UUID of the existing Requirement artifact to target.",
                    },
                },
                "required": ["session_id", "artifact_id"],
            },
        },
        {
            "name": "interview.abandon",
            "description": (
                "User-initiated cancel of an in_progress interview (write). "
                "Before this tool existed, the only path to the 'abandoned' "
                "state was a 30-day inactivity sweep -- a session the caller "
                "actively wants to stop had no way to be marked as such and "
                "kept showing up in in_progress lists indefinitely."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {"type": "string", "description": "UUID of the interview session."},
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.propose",
            "description": (
                "Get the current pending multi-artifact proposal for a "
                "session, if the LLM has emitted one (read-only). "
                "Returns {proposal, missing_fields}: missing_fields names the "
                "required fields an incomplete proposal still lacks (one entry "
                "per item: {item_index, artifact_type, fields}), so the caller "
                "can ask for them before calling interview.formalize."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "format": "uuid",
                        "description": "UUID of the interview session.",
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.chat",
            "description": (
                "Drive one server-generated conversational turn for an "
                "in_progress interview session (write). Persists the user "
                "message plus the assistant's reply to the session transcript "
                "and extracts any protocol fields the model recognised. "
                "Returns {reply, state}; multi-kind sessions may additionally "
                "return a pending artifact proposal (read it via "
                "interview.propose). Requires a resolvable LLM provider and "
                "raises VALIDATION_ERROR when none is available -- unlike the "
                "fail-open grounding path this path cannot degrade to a "
                "silent no-op."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "UUID of the interview session.",
                    },
                    "message": {
                        "type": "string",
                        "description": (
                            "Free-form user message for this turn. Optional; "
                            "omitted/empty starts the assistant's side of the "
                            "conversation from the session's current state."
                        ),
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.transitions",
            "description": (
                "Read an interview session's current workflow state and every "
                "transition allowed from it (read-only). Returns current_state, "
                "the workflow version to echo back as expected_version, the full "
                "states list and allowed_transitions[] with the EFFECTIVE "
                "change-reason and signature gates. The MCP twin of "
                "GET /api/v1/interviews/{id}/transitions/ and the same contract "
                "as artifact.transitions; call this before "
                "interview.transition instead of guessing state names."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "UUID of the interview session.",
                    },
                },
                "required": ["session_id"],
            },
        },
        {
            "name": "interview.transition",
            "description": (
                "Move ONE interview session into a workflow state (write, "
                "audited) -- the same engine every artifact uses, including the "
                "role, change-reason and signature gates (no second, "
                "interview-specific transition path). Returns previous_state, "
                "new_state and the post-transition workflow version. Discover "
                "the legal targets with interview.transitions. Distinct from "
                "interview.abandon, which is the domain action for the "
                "'abandoned' edge."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "session_id": {
                        "type": "string",
                        "description": "UUID of the interview session.",
                    },
                    "target_state": {
                        "type": "string",
                        "description": (
                            "Target state name as declared in the workspace's "
                            "'interview_default' workflow graph."
                        ),
                    },
                    "change_reason": {
                        "type": "string",
                        "description": (
                            "Reason recorded on the transition; required when "
                            "the workspace preset or the transition demands one."
                        ),
                    },
                    "credential": {
                        "type": "string",
                        "description": (
                            "Password/TOTP token for a signature-gated transition."
                        ),
                    },
                    "expected_version": {
                        "type": "integer",
                        "description": (
                            "Optional last-seen workflow version (from "
                            "interview.transitions). A stale value is refused as "
                            "CONFLICT instead of overwriting a concurrent change."
                        ),
                    },
                },
                "required": ["session_id", "target_state"],
            },
        },
    ]

    def __init__(self, service: InterviewService | None = None) -> None:
        self._service = service or InterviewService()

    def _handle_start(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        # #1361: artifact_type is optional since the multi-artifact mode; an
        # OMITTED artifact_type with no explicit session_kind is the MCP
        # equivalent of the UI's "I don't know yet" chooser and starts the
        # multi discovery session. Pre-fix, session_kind defaulted to
        # "single" unconditionally, so `interview.start {workspace_id}` -- a
        # call documented as valid by the schema's optional artifact_type --
        # failed with -32602 "artifact_type is required for a single-mode
        # interview". The explicit shapes keep their exact contract: an
        # explicit session_kind='single' without artifact_type is still the
        # service's clean ValidationError, and an explicit artifact_type (or
        # session_kind='single') still starts a single session. This
        # derivation is the MCP tool's contract only; REST's strict shape
        # check is unchanged (its client always sends both keys).
        artifact_type = params.get("artifact_type")
        workspace_id = require_uuid(params, "workspace_id")
        seed_context = params.get("seed_context")
        session_kind = params.get("session_kind")
        if not session_kind:
            session_kind = (
                InterviewSession.SESSION_KIND_MULTI
                if not artifact_type
                else InterviewSession.SESSION_KIND_SINGLE
            )

        try:
            session = self._service.start(
                auth_context,
                artifact_type,
                workspace_id,
                session_kind=session_kind,
                seed_context=seed_context,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        # AuditLog.op is a fixed vocabulary (audit/models.py OP_CHOICES) --
        # "start"/"answer" are not members. A session is a newly created
        # row, so this maps to the "create" operation (interview.answer
        # below maps to "update").
        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="InterviewSession",
            entity_id=session.id,
            tool_name="interview.start",
            api_key=api_key,
        )
        state = self._started_session_state(auth_context, session)
        return ToolResult.ok({**_session_to_dict(session), **state})

    def _started_session_state(self, auth_context, session: Any) -> dict:
        """State payload for a freshly started session.

        Multi-kind sessions deliberately bypass InterviewService.get_state():
        it resolves the per-artifact-type protocol via get_protocol(), which
        has no answer for a multi session's ``artifact_type=None``
        (ProtocolValidationError). Same Task-5 decision as
        InterviewService._generate_multi_chat_turn -- same state shape minus
        phase/missing_fields, which do not exist in multi mode. Single-kind
        sessions keep the unchanged get_state() call.
        """
        if session.session_kind == InterviewSession.SESSION_KIND_MULTI:
            return {
                "session_id": str(session.id),
                "status": resolve_engine_status("Interview", session.id),
                # Mirrors get_state()'s payload (final-review finding B2) so
                # the start response and every later state response agree.
                "session_kind": session.session_kind,
                "collected_fields": session.collected_fields,
                "grounding_snapshot": session.grounding_snapshot,
                "transcript": session.transcript,
            }
        return self._service.get_state(auth_context, session.id)

    def _handle_get_state(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        try:
            # H-98: load the session and serve it through the same state
            # producer interview.start uses. get_state() is protocol-driven
            # and has no answer for a multi session (artifact_type=None);
            # _started_session_state() bypasses the protocol for exactly
            # that kind and still returns get_state()'s payload unchanged
            # for a single-kind session.
            session = self._service.get(auth_context, session_id)
            state = self._started_session_state(auth_context, session)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        return ToolResult.ok(state)

    def _handle_answer(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        field = require_param(params, "field")
        if "value" not in params:
            return ToolResult.error(
                "VALIDATION_ERROR", "Required parameter 'value' is missing."
            )
        value = params.get("value")

        try:
            session = self._service.answer(auth_context, session_id, field, value)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="InterviewSession",
            entity_id=session.id,
            tool_name="interview.answer",
            api_key=api_key,
        )
        return ToolResult.ok(self._service.get_state(auth_context, session.id))

    def _handle_list(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        status = params.get("status")
        sessions = list(self._service.list_sessions(auth_context, workspace_id, status=status))
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance).
        status_map = resolve_status_map("Interview", [s.id for s in sessions])
        return ToolResult.ok({
            "sessions": [_session_to_dict(s, status_map) for s in sessions],
            "count": len(sessions),
        })

    def _handle_get(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        try:
            session = self._service.get(auth_context, session_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        return ToolResult.ok(_session_to_dict(session))

    def _handle_grounding_context(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        try:
            result = self._service.grounding_context(auth_context, session_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
        return ToolResult.ok(result)

    def _handle_formalize(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        # CR-05: forward the confirmed proposal so a multi-kind session is not
        # permanently un-formalizable over MCP. `params.get(...)` (never
        # `params[...]`) mirrors REST's `request.data.get(...)`: a single-kind
        # caller that omits the key must still reach the single path unchanged.
        confirmed_proposal = params.get("confirmed_proposal")
        try:
            result = self._service.formalize(auth_context, session_id, confirmed_proposal)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ProposalValidationError as exc:
            # #1990: same machine-readable body as interview.propose -- a
            # rejected proposal is a validation answer, never a bare message.
            return _proposal_error_result(exc)
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="InterviewSession",
            entity_id=session_id,
            tool_name="interview.formalize",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    def _handle_abandon(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        try:
            result = self._service.abandon(auth_context, session_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="InterviewSession",
            entity_id=session_id,
            tool_name="interview.abandon",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    def _handle_set_target(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        session_id = require_uuid(params, "session_id")
        artifact_id = require_uuid(params, "artifact_id")
        try:
            result = self._service.set_target(auth_context, session_id, artifact_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="InterviewSession",
            entity_id=session_id,
            tool_name="interview.set_target",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    def _handle_propose(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        """Read-only pending-proposal readout (multi-artifact plan Task 6).

        Mirrors _handle_get_state's shape: plain read, so no write_mcp_audit.

        Issue #1990: propose() re-validates the stored proposal before
        surfacing it. A rejected proposal carries a machine-readable reason
        (``ProposalValidationError.code``/``details``), returned as the
        ToolResult's ``details["reason"]`` so an agent can branch on it
        instead of parsing the human-readable message.

        P0.6: an incomplete proposal is NOT rejected -- the service returns
        ``{"proposal": ..., "missing_fields": [{item_index, artifact_type,
        fields}]}`` so the caller can ask for the missing fields. Only
        genuinely malformed proposals raise.
        """
        session_id = require_uuid(params, "session_id")
        try:
            result = self._service.propose(auth_context, session_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ProposalValidationError as exc:
            return _proposal_error_result(exc)
        except ValidationError as exc:
            return validation_error(exc)
        return ToolResult.ok(result)

    def _handle_chat(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        """Server-generated chat turn -- MCP parity with REST chat (issue #1164).

        ``message`` is optional (schema parity with REST's
        ``request.data.get("message", "")``): an absent/None value normalises
        to the empty string rather than reaching the service as None.

        The state dict inside the result is returned untouched. It is
        ``InterviewService.get_state()``'s payload, keyed ``session_id`` --
        the same key every other interview.* handler returns state under
        (start/get_state/answer/abandon/set_target), so it must NOT be renamed
        to REST's ``id`` here or this one tool would answer with a different
        state shape than its siblings. REST renames at its own facade because
        every REST action exposes ``id``.
        """
        session_id = require_uuid(params, "session_id")
        message = params.get("message") or ""
        try:
            result = self._service.generate_chat_turn(auth_context, session_id, message)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="InterviewSession",
            entity_id=session_id,
            tool_name="interview.chat",
            api_key=api_key,
        )
        return ToolResult.ok(result)

    def _handle_transitions(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        """Read the session's workflow state + allowed transitions (#2592).

        Read-only, so no ``write_mcp_audit`` (REQ-L2-MC-012: reads create no
        audit row). Same payload contract as ``artifact.transitions``; the
        identity translation lives in the service, not here.
        """
        session_id = require_uuid(params, "session_id")
        try:
            result = self._service.available_transitions(auth_context, session_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        return ToolResult.ok(result)

    def _handle_transition(
        self, *, params: dict[str, Any], auth_context, api_key: str
    ) -> ToolResult:
        """Perform one gated workflow transition on a session (#2592).

        Delegates to ``InterviewService.transition`` -- the same
        ``WorkflowFacade`` path REST's ``POST .../transitions/`` uses, so the
        gates (role, change_reason, signature) and the error codes cannot
        drift between the transports.
        """
        session_id = require_uuid(params, "session_id")
        target_state = str(require_param(params, "target_state"))
        change_reason = params.get("change_reason") or ""
        credential = params.get("credential") or ""
        expected_version = optional_int(params, "expected_version")

        try:
            result = self._service.transition(
                auth_context,
                session_id,
                target_state,
                change_reason=change_reason,
                credential=credential,
                expected_version=expected_version,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except PermissionDeniedError as exc:
            return ToolResult.error("PERMISSION_DENIED", str(exc))
        except OptimisticLockError as exc:
            return ToolResult.error("CONFLICT", str(exc))
        except ValidationError as exc:
            return validation_error(exc)

        write_mcp_audit(
            ctx=auth_context,
            operation="transition",
            entity_type="InterviewSession",
            entity_id=session_id,
            tool_name="interview.transition",
            api_key=api_key,
            details={
                "target_state": target_state,
                "previous_state": result.get("previous_state"),
                "new_state": result.get("new_state"),
            },
        )
        return ToolResult.ok(result)


__all__ = ["InterviewToolGroup"]
