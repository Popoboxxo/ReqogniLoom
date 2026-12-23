"""
COMP-MC-001 ProtocolHandler — MCP transport and JSON-RPC frame handling.

leaf_id : COMP-MC-001
req_id  : REQ-L2-MC-005 (transport), REQ-L2-MC-006 (API-key extraction),
          REQ-L2-MC-011 (structured error response)

Responsibilities:
- Receive MCP requests over stdio, SSE and HTTP transports.
- Validate JSON-RPC 2.0 frames (method, id, syntax) before dispatch.
- Extract API key from the request (header or params).
- Serialise ToolResult objects back to transport-specific response frames.
- Return structured error responses (REQ-L2-MC-011 format) on failure.

Interface contracts implemented:
  IF-MC-EXT-IN-001  — inbound: MCP-Protocol (JSON-RPC) from AI-Agent
  IF-MC-INT-001     — outbound: dispatch_request(frame) -> ToolResult via ToolRegistry
  IF-MC-EXT-OUT-001 — outbound: serialised JSON response to AI-Agent

Architecture:
  docs/se/L1/Gesamtsystem/L2/McpServerSystem/Components/
    COMP-MC-001_ProtocolHandler/
      L3_COMP-MC-001_ProtocolHandler_Architecture.md

ADR-L3-MC001-01: TransportAdapter pattern — ProtocolHandler stays transport-agnostic.
ADR-L3-MC001-02: JSON-RPC validation before ToolRegistry invocation (fail-fast).
ADR-L3-MC001-03: API-key forwarded to ToolRegistry inside the dispatch frame.

Numeric error-code reservation (``ERROR_CODE_MAP``):

* ``-32700…-32600`` and ``-32603`` are JSON-RPC 2.0 standard codes,
* ``-32000…-32019`` and ``-32020`` are already assigned (see the map's own
  comments), so the next free server-defined block starts at **-32021**.

The structured change-impact gate (design §4.5, plan S5.3) needs **ten**
consecutive codes, so the reserved block is **-32021…-32030** — the spec's
``-32021…-32027`` sketch was too small for the ten published codes. New codes
are appended at the end of that block; a code is never renumbered, because the
numeric value is part of the wire contract. ``test_change_impact_error_codes``
asserts that the whole map has no duplicate numeric value.

``-32031`` is ``RULE_BLOCKED`` (reaction rules); the next free code is ``-32032``.
"""
from __future__ import annotations

import json
import logging
import sys
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# MCP protocol version (REQ-108)
# ---------------------------------------------------------------------------
# Single source of truth for the negotiated MCP protocol revision. Kept as a
# module-level constant instead of a scattered string literal so a version bump
# touches exactly one line. See https://modelcontextprotocol.io/specification.
MCP_PROTOCOL_VERSION = "2025-06-18"

#: Every revision this server can speak, newest first. MCP negotiation is
#: "echo the client's revision when we support it, otherwise answer with ours"
#: — a client pinned to 2024-11-05 (spec section 8, risk 1) therefore keeps
#: working unchanged after the bump.
SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)


def negotiate_protocol_version(requested: object) -> str:
    """Return the revision to answer ``initialize`` with.

    Args:
        requested: ``params.protocolVersion`` exactly as received — any type,
            since it comes straight off the wire.

    Returns:
        *requested* when it is a supported revision string, else
        :data:`MCP_PROTOCOL_VERSION`.
    """
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return MCP_PROTOCOL_VERSION

# ---------------------------------------------------------------------------
# Error codes (REQ-L2-MC-011, JSON-RPC 2.0 compliant)
# ---------------------------------------------------------------------------

ERROR_CODES = {
    "AUTH_FAILED": "Authentication failed. API key missing or invalid.",
    "PERMISSION_DENIED": "Insufficient permissions for this operation.",
    "FEATURE_NOT_ENABLED": "This tool is not available in the active workspace preset.",
    "UNKNOWN_TOOL": "The requested tool is not registered.",
    "VALIDATION_ERROR": "Request parameters failed schema validation.",
    "LLM_NOT_CONFIGURED": "This tool requires an LLM provider which is not configured.",
    # #1148: the capability exists and a provider may be perfectly configured,
    # but the capability is intentionally gated off via LLM_CAPABILITIES. Kept
    # distinct from LLM_NOT_CONFIGURED so a client can tell an intentional
    # deployment gate apart from a genuinely missing provider — otherwise both
    # states sent the caller hunting for a broken provider. Like
    # LLM_NOT_CONFIGURED it is a tool-execution error, so it is deliberately
    # absent from _PROTOCOL_ERROR_CODES and surfaces on tools/call as
    # ``result.isError == true`` with this string ``error_code``; the numeric
    # ERROR_CODE_MAP entry below only applies on the direct-method dispatch path.
    "LLM_CAPABILITY_DISABLED": (
        "The requested AI capability is disabled in this deployment. The LLM "
        "provider itself may be configured — enable the capability via "
        "LLM_CAPABILITIES to use this tool."
    ),
    # #1416: the derive flows classify LLM failures by cause (mirrors the REST
    # taxonomy from #1165/#1240). A provider timeout and an unreachable
    # provider are retry-able upstream states, an unusable completion is an
    # upstream response fault, and the REQ-106 daily budget is a quota
    # refusal. All four are tool-execution errors — deliberately absent from
    # _PROTOCOL_ERROR_CODES, so on tools/call they surface as
    # ``result.isError == true`` with these string error_codes. The numeric
    # ERROR_CODE_MAP entries below keep the direct-method dispatch path from
    # collapsing them into -32603 (same reasoning as #1082).
    "LLM_TIMEOUT": (
        "The AI provider did not answer within the allotted time. Retry later."
    ),
    "LLM_UNAVAILABLE": (
        "The AI provider is temporarily unavailable. Retry later."
    ),
    "LLM_OUTPUT_INVALID": (
        "The AI provider answered with content that could not be processed. "
        "Retry later."
    ),
    "LLM_TOKEN_LIMIT_EXCEEDED": (
        "The tenant's daily AI token budget is exhausted. Retry later or raise "
        "TENANT_TOKEN_LIMIT_PER_DAY."
    ),
    "NOT_FOUND": "The requested resource was not found.",
    "INTERNAL_ERROR": "An internal server error occurred.",
    "PARSE_ERROR": "Failed to parse JSON-RPC request.",
    "INVALID_REQUEST": "Malformed JSON-RPC request frame.",
    # Distinct from AUTH_FAILED on purpose (issue #427): the credentials may be
    # perfectly valid while the SSE session they were bound to has expired or
    # been evicted. Collapsing both into AUTH_FAILED sent users hunting for a
    # token problem when the only fix is to re-open the SSE stream.
    "SESSION_EXPIRED": (
        "The MCP SSE session is unknown or has expired. This is not an "
        "authentication failure — reconnect to obtain a fresh session_id."
    ),
    # Multi-user management (Task 9): a mutation would leave a workspace or
    # tenant with zero active admins. Distinct from VALIDATION_ERROR/
    # PERMISSION_DENIED — the caller IS authorized, the request is otherwise
    # well-formed, but completing it would violate the last-admin invariant
    # (mirrors the REST layer's 409 CONFLICT for the same condition).
    "LAST_ADMIN": (
        "This action would leave a workspace or tenant with no active admin."
    ),
    # SYSTEMAUDIT-2026-08-27 finding A: the MCP transport endpoints are rate
    # limited (see mcp_server.throttling). Kept distinct from AUTH_FAILED and
    # PERMISSION_DENIED because the caller's credentials and permissions are
    # both fine — only the request *rate* was refused, and the correct client
    # reaction is to back off and retry, not to re-authenticate.
    "RATE_LIMITED": (
        "Rate limit exceeded for this MCP endpoint. Slow down and retry after "
        "the interval given in the Retry-After header."
    ),
    # #569: the three dedicated suppression error codes (spec §3.4.2 duty 4 /
    # AC-569-32). Distinct from VALIDATION_ERROR so a client can tell "your
    # justification was rejected" apart from "the request shape is wrong" and
    # from "the named finding is not blocking". These are tool-execution
    # errors, NOT protocol errors: they are deliberately absent from
    # ``_PROTOCOL_ERROR_CODES``, so on ``tools/call`` they surface as a
    # successful JSON-RPC result with ``result.isError == true`` and the
    # string ``error_code`` (spec §3.5/R3-02) — never as a numeric JSON-RPC
    # code. The numeric ``ERROR_CODE_MAP`` entry below is only visible on the
    # direct-method dispatch path.
    "WAIVER_REASON_REJECTED": (
        "The suppression justification does not meet the governance policy; "
        "state which deviation is accepted and why."
    ),
    "WAIVER_FINDING_NOT_BLOCKING": (
        "No blocking SE-Auditor finding matches this suppression request; "
        "re-run the auditor and suppress a finding it reports."
    ),
    "SUPPRESSION_EXPIRED": (
        "A suppression for this finding exists but has expired; re-granting "
        "is a separate governance decision that is not supported yet."
    ),
    # #1082: a state conflict the caller can act on — an attribute-definition
    # reset that would change nothing, a stale expected version. It was raised
    # as a string code by the tools without ever being registered here, so
    # ``ERROR_CODES[code]`` fell through to echoing the bare code as the
    # message and, worse, ``ERROR_CODE_MAP.get(code, -32603)`` collapsed it to
    # Internal error on the direct-method dispatch path — telling the client the
    # SERVER broke when the request was merely in conflict with current state.
    # Same reasoning as the suppression codes above: a tool-execution error, not
    # a protocol error, so it stays out of ``_PROTOCOL_ERROR_CODES`` and surfaces
    # on ``tools/call`` as ``result.isError == true`` with this string
    # ``error_code``.
    "CONFLICT": (
        "The request conflicts with the current state of the resource. Nothing "
        "was changed; read the current state and retry if the conflict resolves."
    ),
    # A lifecycle transition the item's current state does not permit (e.g.
    # reactivating an item that is not soft-deleted). Used by several tool
    # groups since #573, but never registered here — the same #1082 failure
    # mode: the bare code was echoed and the direct-dispatch path collapsed it
    # to -32603 (Internal error) instead of an actionable state error.
    "INVALID_STATE": (
        "The item is not in a state that permits this operation. Read its "
        "current state and use a valid transition."
    ),
    # Plan F F2-T6 (ADR-026): the two document-specific refusals the REST
    # surface already publishes (409 FIELD_FROZEN / 409 DOCUMENT_GATE_FAILED).
    # Same reasoning as CONFLICT: a caller-actionable state conflict, not an
    # internal error, so it must not collapse to -32603 on the direct-method
    # dispatch path.
    "FIELD_FROZEN": (
        "The document is released and one or more content fields are frozen; "
        "open a new revision before changing them."
    ),
    "DOCUMENT_GATE_FAILED": (
        "One or more release gates (G-1…G-4) are not satisfied; read the "
        "details and resolve them before releasing the document."
    ),
    # Issue #1823: a backing service (currently the Honcho memory engine) could
    # not be reached. A retryable upstream state, deliberately distinct from
    # INTERNAL_ERROR so a client does not conclude the server is broken. It was
    # already emitted as a bare string by the trace-suggest tool and is now the
    # shared answer for every unreachable memory write; registering it here
    # (and in ERROR_CODE_MAP) keeps the direct-method dispatch path from
    # collapsing it into -32603, the same #1082 failure mode.
    "SERVICE_UNAVAILABLE": (
        "A required backing service is temporarily unavailable. Retry later."
    ),
    # Design §4.5 (plan S5.3): the ten structured change-impact gate refusals.
    # Tool-execution errors, not protocol errors — deliberately absent from
    # ``_PROTOCOL_ERROR_CODES``, so on ``tools/call`` they surface as
    # ``result.isError == true`` with the string ``error_code``. The numeric
    # ``ERROR_CODE_MAP`` entries below keep the direct-method dispatch path
    # from collapsing them into -32603 (the #1082 failure mode).
    # A ``block`` reaction rule refused the write; the message names the rule.
    "RULE_BLOCKED": "A reaction rule of this workspace refused the write.",
    "CHANGE_IMPACT_MISSING": (
        "No completed change-impact analysis exists for this change request. "
        "Run the analysis before submitting."
    ),
    "CHANGE_IMPACT_STALE": (
        "The change-impact analysis is stale: the graph, change set or policy "
        "changed after it ran. Re-run the analysis."
    ),
    "CHANGE_IMPACT_OPEN_FINDINGS": (
        "The analysis reports open blocking findings; resolve or waive them "
        "before submitting."
    ),
    "CHANGE_IMPACT_INCOMPLETE": (
        "The analysis is incomplete: the change set is empty, the run was "
        "truncated, or the impact summary is missing."
    ),
    "CHANGE_IMPACT_RUNNING": (
        "A change-impact analysis is still running for this change request. "
        "Wait for it to finish before submitting."
    ),
    "CHANGE_IMPACT_TIMEOUT": (
        "The change-impact analysis exceeded its time budget and was marked "
        "failed. Run it again."
    ),
    "CHANGE_IMPACT_POLICY_FORBIDDEN": (
        "The requested change-impact parameters exceed the workspace policy "
        "ceiling."
    ),
    "CHANGE_IMPACT_POLICY_UNAVAILABLE": (
        "The structured change-impact feature could not be resolved for this "
        "workspace; the gate stays closed."
    ),
    "CHANGE_SET_FROZEN": (
        "The change set is frozen after submission. Open a new change-request "
        "revision to change its affected items."
    ),
    "CHANGE_IMPACT_RATE_LIMITED": (
        "The change-impact analysis rate limit for this workspace or API key "
        "is exhausted. Retry later."
    ),
}

# Protocol-level error codes (REQ-086 / MCP spec).
# These are transport/JSON-RPC concerns — malformed frames, unknown tools,
# authentication, authorization and preset gating. They are always reported
# as JSON-RPC errors, even for a ``tools/call`` request. Every other error
# code originates from the tool actually executing and is therefore a
# tool-execution error, which the MCP spec requires to be returned as a
# successful JSON-RPC response carrying ``isError: true`` in its result.
_PROTOCOL_ERROR_CODES = frozenset({
    "PARSE_ERROR",
    "INVALID_REQUEST",
    "UNKNOWN_TOOL",
    "AUTH_FAILED",
    "PERMISSION_DENIED",
    "FEATURE_NOT_ENABLED",
})

#: MCP capability methods served by internal pseudo-tools. Dispatching them
#: through ``ToolRegistry`` gives them the full auth/tenant/RBAC/preset chain
#: for free; their tool groups return an empty ``get_tool_schemas()``, so they
#: never appear in ``tools/list``. The handlers return the MCP-shaped payload
#: directly, which the non-``tools/call`` serialisation branch passes through
#: unwrapped.
_METHOD_TO_INTERNAL_TOOL: dict[str, str] = {
    "resources/list": "resource.list",
    "resources/read": "resource.read",
    "resources/templates/list": "resource.templates_list",
    "prompts/list": "prompt.list",
    "prompts/get": "prompt.get",
}

# JSON-RPC 2.0 Error Code Mapping
# See: https://www.jsonrpc.org/specification#error_object
# Standard codes: -32700 to -32603; Server-defined: -32000 to -32768
ERROR_CODE_MAP = {
    "PARSE_ERROR": -32700,           # JSON Parse error
    "INVALID_REQUEST": -32600,       # Invalid Request
    "UNKNOWN_TOOL": -32601,          # Method not found
    "VALIDATION_ERROR": -32602,      # Invalid params
    "INTERNAL_ERROR": -32603,        # Internal error
    "AUTH_FAILED": -32000,           # Server-defined: Authentication
    "PERMISSION_DENIED": -32001,     # Server-defined: Permission
    "FEATURE_NOT_ENABLED": -32002,   # Server-defined: Feature
    "LLM_NOT_CONFIGURED": -32003,    # Server-defined: LLM config
    "NOT_FOUND": -32004,             # Server-defined: Not found
    "SESSION_EXPIRED": -32005,       # Server-defined: SSE session gone (#427)
    "LAST_ADMIN": -32006,            # Server-defined: last-admin invariant (Task 9)
    "RATE_LIMITED": -32007,          # Server-defined: transport rate limit (audit A)
    # #569: dedicated suppression errors, next free server codes after
    # RATE_LIMITED. See the ERROR_CODES comment above for the wire behaviour.
    "WAIVER_REASON_REJECTED": -32008,     # Server-defined: justification rejected (#569)
    "WAIVER_FINDING_NOT_BLOCKING": -32009,  # Server-defined: no blocking finding (#569)
    "SUPPRESSION_EXPIRED": -32010,        # Server-defined: only an expired row (#569)
    # Next free server-defined code after SUPPRESSION_EXPIRED. #1082: an
    # attribute-definition reset that would change nothing. Without this entry
    # the direct-method dispatch path reported it as -32603 (Internal error).
    "CONFLICT": -32011,                 # Server-defined: state conflict (#1082)
    "INVALID_STATE": -32019,            # Server-defined: transition not permitted
    # Next free server-defined code after CONFLICT. #1148: a capability gated
    # off by LLM_CAPABILITIES. Without this entry the direct-method dispatch
    # path reported it as -32603 (Internal error) via the fallback in
    # ErrorFormatter.format_error — telling the client the server broke when the
    # gate is an intentional, caller-visible deployment decision.
    "LLM_CAPABILITY_DISABLED": -32012,  # Server-defined: LLM capability gated off (#1148)
    # #1416: cause-specific LLM failure codes for the derive flows. Next free
    # server-defined codes after LLM_CAPABILITY_DISABLED; see the ERROR_CODES
    # comment above for the wire behaviour.
    "LLM_TIMEOUT": -32013,              # Server-defined: provider timeout (#1416)
    "LLM_UNAVAILABLE": -32014,          # Server-defined: provider unreachable (#1416)
    "LLM_OUTPUT_INVALID": -32015,       # Server-defined: unusable completion (#1416)
    "LLM_TOKEN_LIMIT_EXCEEDED": -32016,  # Server-defined: REQ-106 daily budget (#1416)
    # Plan F F2-T6 (ADR-026): the document freeze/gate conflicts. Next free
    # server-defined codes after the #1416 LLM codes.
    "FIELD_FROZEN": -32017,            # Server-defined: released document frozen
    "DOCUMENT_GATE_FAILED": -32018,    # Server-defined: release gate not satisfied
    # Next free server-defined code (#1823): an unreachable backing service,
    # e.g. the memory engine. Same reasoning as CONFLICT/#1082 -- without an
    # entry the direct-dispatch path reports -32603 (Internal error).
    "SERVICE_UNAVAILABLE": -32020,     # Server-defined: backing service down (#1823)
    # Design §4.5 (plan S5.3): the ten structured change-impact gate refusals.
    # Contiguous block -32021…-32030 — the spec's -32021…-32027 sketch was too
    # small for ten codes (see the module docstring's reservation rule). Every
    # value is unique across this map (tested).
    "CHANGE_IMPACT_MISSING": -32021,           # Server-defined: no completed run
    "CHANGE_IMPACT_STALE": -32022,             # Server-defined: graph/policy changed
    "CHANGE_IMPACT_OPEN_FINDINGS": -32023,     # Server-defined: blocking findings open
    "CHANGE_IMPACT_INCOMPLETE": -32024,        # Server-defined: truncated / no summary
    "CHANGE_IMPACT_RUNNING": -32025,           # Server-defined: run pending/running
    "CHANGE_IMPACT_TIMEOUT": -32026,           # Server-defined: run timed out
    "CHANGE_IMPACT_POLICY_FORBIDDEN": -32027,  # Server-defined: policy ceiling
    "CHANGE_IMPACT_POLICY_UNAVAILABLE": -32028,  # Server-defined: policy unresolvable
    "CHANGE_SET_FROZEN": -32029,               # Server-defined: change set frozen
    "CHANGE_IMPACT_RATE_LIMITED": -32030,      # Server-defined: analyze rate limit
    "RULE_BLOCKED": -32031,                    # Server-defined: reaction rule refused
}


#: Explicit JSON-RPC numeric codes for *transport-level* error envelopes.
#:
#: ``ErrorFormatter.format_error`` uses :data:`ERROR_CODE_MAP` for frames the
#: handler produced. Transport rejections (views.py / throttling.py) happen
#: before a handler runs and historically carried only a string ``error_code``.
#: This map gives those envelopes the same integer ``error.code`` a client
#: already reads on handler errors (API-004). It is deliberately a separate,
#: explicit table: ``UNAUTHORIZED`` is a transport-only code with no
#: ``ERROR_CODE_MAP`` entry, and an accidental widening of the handler map
#: must not silently change the wire contract of a transport rejection.
TRANSPORT_ERROR_CODE_MAP: dict[str, int] = {
    "UNAUTHORIZED": -32000,
    "AUTH_FAILED": -32000,
    "SERVICE_UNAVAILABLE": -32020,
    "INVALID_REQUEST": -32600,
    "RATE_LIMITED": -32007,
    "SESSION_EXPIRED": -32005,
    "INTERNAL_ERROR": -32603,
}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


class ToolResult:
    """Wrapper for tool execution results (IF-MC-INT-006).

    Carries either a successful payload or an error code + message.
    """

    def __init__(
        self,
        *,
        success: bool,
        data: dict[str, Any] | None = None,
        error_code: str | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
        protocol_error: bool = False,
    ) -> None:
        self.success = success
        self.data = data or {}
        self.error_code = error_code
        self.message = message or (ERROR_CODES.get(error_code or "", "") if error_code else "")
        self.details = details
        #: True when the failure is a JSON-RPC protocol error (the call never
        #: reached the tool's domain logic) rather than a tool-execution
        #: failure. Under ``tools/call`` the former is serialised as a
        #: JSON-RPC error frame, the latter as a successful result carrying
        #: ``isError: true`` (MCP spec / REQ-086).
        self.protocol_error = protocol_error

    @classmethod
    def ok(cls, data: dict[str, Any]) -> ToolResult:
        """Construct a successful ToolResult."""
        return cls(success=True, data=data)

    @classmethod
    def invalid_params(cls, message: str) -> ToolResult:
        """Construct a tool-argument error that is a JSON-RPC protocol error.

        Issue #2334: a call that violates its argument contract (a missing
        required parameter, a malformed UUID, an unknown parameter) never
        reached the tool's domain logic, so answering HTTP 200 with
        ``result.isError`` let a client that checks the status or ``isError``
        read the failed call as a success. It maps to -32602 INVALID_PARAMS.

        The string ``error_code`` stays ``VALIDATION_ERROR`` so existing
        consumers keep their code; the MCP wire shape is decided by
        :attr:`protocol_error`.
        """
        return cls(
            success=False,
            error_code="VALIDATION_ERROR",
            message=message,
            protocol_error=True,
        )

    @classmethod
    def error(
        cls,
        error_code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Construct an error ToolResult."""
        return cls(
            success=False,
            error_code=error_code,
            message=message or ERROR_CODES.get(error_code, error_code),
            details=details,
        )


# ---------------------------------------------------------------------------
# JSON-RPC Validator (ADR-L3-MC001-02)
# ---------------------------------------------------------------------------


class JsonRpcValidator:
    """Validate JSON-RPC 2.0 frames before dispatch (REQ-L3-MC001-002)."""

    REQUIRED_FIELDS = ("jsonrpc", "method", "id")

    @classmethod
    def validate(cls, frame: Any) -> str | None:
        """Return an error code string if the frame is invalid, else None."""
        if not isinstance(frame, dict):
            return "INVALID_REQUEST"
        if frame.get("jsonrpc") != "2.0":
            return "INVALID_REQUEST"
        if not isinstance(frame.get("method"), str) or not frame["method"]:
            return "INVALID_REQUEST"
        # JSON-RPC 2.0 §6: a Request without "id" is a notification, and every
        # ``notifications/*`` method is one — not just the literal
        # ``notifications/initialized``. The dispatcher treats the whole prefix
        # as no-response, so validation must exempt the whole prefix too (API-003).
        if not frame["method"].startswith("notifications/") and "id" not in frame:
            return "INVALID_REQUEST"
        return None


# ---------------------------------------------------------------------------
# Error Formatter (REQ-L2-MC-011)
# ---------------------------------------------------------------------------


class ErrorFormatter:
    """Format structured error responses for MCP clients."""

    @staticmethod
    def format_error(
        error_code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a structured error dict (REQ-L2-MC-011, JSON-RPC 2.0 compliant).

        Returns error object with 'code' (int) and 'message' (str) per
        https://www.jsonrpc.org/specification#error_object
        """
        # Map error_code string to JSON-RPC numeric code
        rpc_code = ERROR_CODE_MAP.get(error_code, -32603)  # Default to Internal Error

        body: dict[str, Any] = {
            "code": rpc_code,
            "message": message or ERROR_CODES.get(error_code, error_code),
        }
        if details:
            body["details"] = details
        return body

    @staticmethod
    def format_jsonrpc_error(
        request_id: Any,
        error_code: str,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return a JSON-RPC 2.0 error response frame."""
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": ErrorFormatter.format_error(error_code, message, details),
        }

    @staticmethod
    def format_jsonrpc_result(request_id: Any, data: dict[str, Any]) -> dict[str, Any]:
        """Return a JSON-RPC 2.0 success response frame."""
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": data,
        }


# ---------------------------------------------------------------------------
# Transport adapters (ADR-L3-MC001-01)
# ---------------------------------------------------------------------------


class TransportAdapter(ABC):
    """Abstract transport interface. Concrete adapters implement read/write."""

    @abstractmethod
    def read_request(self) -> dict[str, Any] | None:
        """Read and parse one JSON-RPC request from the transport."""

    @abstractmethod
    def write_response(self, response: dict[str, Any]) -> None:
        """Serialise and write a JSON-RPC response frame to the transport."""

    def extract_api_key(self, frame: dict[str, Any], headers: dict[str, str] | None = None) -> str | None:
        """Extract API key from request frame or headers (ADR-L3-MC001-03).

        Priority:
          1. Authorization: Bearer <key> header
          2. X-API-Key HTTP header (HTTP/SSE transports)
          3. params.api_key (stdio transport only — see below)

        ``params.api_key`` is only honoured on the stdio transport. stdio has
        no header mechanism, so it legitimately needs the JSON-RPC body as
        its key channel. HTTP/SSE transports *do* have a header mechanism,
        and accepting the key from the request body there would expose it to
        the same logging/proxy/tracing risk the query-string fallback is
        already rejected for (REQ-018 / SYSTEM_AUDIT P-05) — so for those
        transports a body-only key is treated as no key at all.
        """
        if headers:
            auth_header = headers.get("HTTP_AUTHORIZATION") or headers.get("Authorization")
            if auth_header and auth_header.startswith("Bearer "):
                return auth_header[7:]

            key = headers.get("HTTP_X_API_KEY") or headers.get("X-API-Key")
            if key:
                return key
        if isinstance(self, StdioTransportAdapter):
            params = frame.get("params") or {}
            return params.get("api_key")
        return None


class StdioTransportAdapter(TransportAdapter):
    """stdio transport — reads newline-delimited JSON from stdin."""

    def __init__(self, stdin=None, stdout=None) -> None:
        self._stdin = stdin or sys.stdin
        self._stdout = stdout or sys.stdout

    def read_request(self) -> dict[str, Any] | None:
        line = self._stdin.readline()
        if not line:
            return None
        try:
            return json.loads(line.strip())
        except json.JSONDecodeError:
            return {"_parse_error": True}

    def write_response(self, response: dict[str, Any]) -> None:
        self._stdout.write(json.dumps(response) + "\n")
        self._stdout.flush()


class HttpTransportAdapter(TransportAdapter):
    """HTTP transport — reads from Django request body, writes to response dict."""

    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self._headers = headers or {}
        self._response: dict[str, Any] | None = None

    def read_request(self) -> dict[str, Any] | None:
        try:
            return json.loads(self._body)
        except (json.JSONDecodeError, ValueError):
            return {"_parse_error": True}

    def write_response(self, response: dict[str, Any]) -> None:
        self._response = response

    def get_response(self) -> dict[str, Any] | None:
        """Return the response written by write_response()."""
        return self._response

    def get_headers(self) -> dict[str, str]:
        """Return headers for API-key extraction."""
        return self._headers


class SseTransportAdapter(TransportAdapter):
    """SSE transport — same as HTTP for request reading; streaming on write.

    For this implementation the SSE stream is a single-request-per-connection
    pattern (no long-polling loop). Streaming multiplexing would require an
    async server and is out of scope for this synchronous Django implementation.
    """

    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self._headers = headers or {}
        self._events: list = []

    def read_request(self) -> dict[str, Any] | None:
        try:
            return json.loads(self._body)
        except (json.JSONDecodeError, ValueError):
            return {"_parse_error": True}

    def write_response(self, response: dict[str, Any]) -> None:
        self._events.append(response)

    def get_events(self) -> list:
        """Return the list of SSE events produced."""
        return self._events

    def get_headers(self) -> dict[str, str]:
        return self._headers


# ---------------------------------------------------------------------------
# ProtocolHandler (COMP-MC-001)
# ---------------------------------------------------------------------------


class ProtocolHandler:
    """Central request/response orchestration for MCP (COMP-MC-001).

    Coordinates JSON-RPC validation, API-key extraction, ToolRegistry dispatch
    and response serialisation. Remains transport-agnostic (ADR-L3-MC001-01).
    """

    def __init__(self, tool_registry: Any) -> None:
        """Initialise with a ToolRegistry instance (IF-MC-INT-001).

        Args:
            tool_registry: ToolRegistry instance used for dispatch.
        """
        self._registry = tool_registry

    def handle(
        self,
        adapter: TransportAdapter,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Handle one MCP request via *adapter* and return the response frame.

        Returns ``None`` for JSON-RPC notifications, which must not be
        answered (REQ-108).

        Steps (ADR-L3-MC001-02):
          1. Read request from transport adapter.
          2. Detect parse errors early.
          3. Validate JSON-RPC frame structure.
          4. Extract API key (ADR-L3-MC001-03).
          5. Dispatch to ToolRegistry.
          6. Serialise response.

        Args:
            adapter: Transport adapter providing read/write primitives.
            headers: Optional HTTP headers dict for API-key extraction.

        Returns:
            A JSON-RPC 2.0 response frame (dict).
        """
        frame = adapter.read_request()

        # Parse error path (pre-validation). ``_parse_error`` is a marker the
        # adapters set on a dict; a non-dict frame (a JSON array, string,
        # number or boolean from a syntactically valid body) must not be
        # probed with ``.get`` -- that is an invalid *request* frame, not a
        # parse error, and the validator below rejects it as INVALID_REQUEST
        # (JSON-RPC 2.0 §5, H-117 / #2518).
        if frame is None or (isinstance(frame, dict) and frame.get("_parse_error")):
            response = ErrorFormatter.format_jsonrpc_error(
                None, "PARSE_ERROR"
            )
            adapter.write_response(response)
            return response

        request_id = frame.get("id") if isinstance(frame, dict) else None

        # JSON-RPC structure validation (ADR-L3-MC001-02)
        validation_error = JsonRpcValidator.validate(frame)
        if validation_error:
            response = ErrorFormatter.format_jsonrpc_error(
                request_id, "INVALID_REQUEST",
                "Malformed JSON-RPC 2.0 request frame."
            )
            adapter.write_response(response)
            return response

        method: str = frame["method"]
        params: dict[str, Any] = frame.get("params") or {}
        
        # 1. Handle MCP lifecycle methods without API key validation (ping, initialize)
        if method == "ping":
            response = ErrorFormatter.format_jsonrpc_result(request_id, {})
            adapter.write_response(response)
            return response
            
        if method == "initialize":
            # ADR-017: serverInfo.version is the real app version from the same
            # resolver as GET /api/v1/version/ — not a hardcoded literal. The
            # import is function-local so this module stays stdlib-only at
            # import time (the Django-free/stdio transport imports it without
            # pulling reqogniloom celery/DRF); the resolver itself is light.
            from reqogniloom.version import get_app_version

            response = ErrorFormatter.format_jsonrpc_result(request_id, {
                "protocolVersion": negotiate_protocol_version(
                    params.get("protocolVersion")
                ),
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "prompts": {},
                },
                "serverInfo": {
                    "name": "ReqogniLoom",
                    "version": get_app_version()
                }
            })
            adapter.write_response(response)
            return response
            
        # JSON-RPC notifications (method prefix "notifications/") carry no id and
        # MUST NOT receive a response (MCP spec / JSON-RPC 2.0, REQ-108). We
        # acknowledge them by returning ``None`` — the transport layer maps this
        # to an empty 202 body and never writes a JSON-RPC frame back.
        if method.startswith("notifications/"):
            return None

        # API-key extraction (ADR-L3-MC001-03 / REQ-L2-MC-006)
        effective_headers: dict[str, str] = {}
        if headers:
            effective_headers = headers
        elif hasattr(adapter, "get_headers"):
            effective_headers = adapter.get_headers()  # type: ignore[attr-defined]

        api_key = adapter.extract_api_key(frame, effective_headers)

        if not api_key:
            response = ErrorFormatter.format_jsonrpc_error(
                request_id, "AUTH_FAILED",
                "API key is required. Provide X-API-Key header or params.api_key."
            )
            adapter.write_response(response)
            return response

        # Strip internal api_key from params before dispatching
        clean_params = {k: v for k, v in params.items() if k != "api_key"}

        # 2. Handle standard MCP methods (tools/list, tools/call)
        # issue #866: `tools/list` (standard) and `tools/filter` (custom) share
        # one implementation. Both accept optional `toolset`, `filter`
        # ({groups,names,search}) and `compact`; `tools/filter` additionally
        # returns `count`/`total`/`toolsets` so a client can discover the phase
        # presets and see what a filter saved. The catalogue is always
        # RBAC-gated first, so a filter only ever narrows.
        if method in ("tools/list", "tools/filter"):
            from mcp_server.tool_registry import McpAuthenticationError

            try:
                page = self._registry.list_tools_page(
                    api_key=api_key,
                    workspace_id=clean_params.get("workspace_id"),
                    toolset=clean_params.get("toolset"),
                    tool_filter=clean_params.get("filter"),
                    compact=bool(clean_params.get("compact", False)),
                )
                if method == "tools/filter":
                    payload = page
                else:
                    # Standard MCP tools/list shape: `tools` and the (absent)
                    # nextCursor are unchanged. The catalogue metadata is
                    # additive (issue #1593) so a client can tell that its own
                    # view is narrowed (``total`` vs ``catalogue_total``,
                    # ``hidden_by_scope``) instead of reading the filtered list
                    # as the complete server capability set.
                    payload = {
                        "tools": page["tools"],
                        "count": page["count"],
                        "total": page["total"],
                        "catalogue_total": page["catalogue_total"],
                        "hidden_by_scope": page["hidden_by_scope"],
                        # Additive key: an adapter that predates the D4 split
                        # (or a test fake) simply reports zero curation losses
                        # instead of turning tools/list into INTERNAL_ERROR.
                        "hidden_by_curation": page.get("hidden_by_curation", 0),
                        "filtered": page["filtered"],
                        "workspace_id": page["workspace_id"],
                    }
                response = ErrorFormatter.format_jsonrpc_result(request_id, payload)
            except McpAuthenticationError as exc:
                response = ErrorFormatter.format_jsonrpc_error(request_id, "AUTH_FAILED", str(exc))
            except ValueError as exc:
                # An unknown toolset / malformed filter is a caller error, not a
                # server defect — name it instead of the generic internal error.
                response = ErrorFormatter.format_jsonrpc_error(
                    request_id, "VALIDATION_ERROR", str(exc)
                )
            except Exception:
                logger.exception("Error listing tools")
                response = ErrorFormatter.format_jsonrpc_error(request_id, "INTERNAL_ERROR")
            adapter.write_response(response)
            return response

        tool_name = _METHOD_TO_INTERNAL_TOOL.get(method, method)
        tool_args = clean_params

        if method == "tools/call":
            tool_name = clean_params.get("name", "")
            tool_args = clean_params.get("arguments", {})
            if not tool_name:
                response = ErrorFormatter.format_jsonrpc_error(request_id, "INVALID_REQUEST", "Missing tool name in tools/call")
                adapter.write_response(response)
                return response

        # Dispatch to ToolRegistry (IF-MC-INT-001)
        try:
            result: ToolResult = self._registry.dispatch_request(
                tool_name=tool_name,
                params=tool_args,
                api_key=api_key,
            )
        except Exception:
            # fix #108 / SYSTEMAUDIT-2026-08-27 finding B (CWE-209): this is the
            # outermost net around dispatch, so ``exc`` is by definition an
            # exception nothing below mapped — IntegrityError, ProgrammingError,
            # KeyError and friends, whose ``str()`` carries SQL fragments,
            # table/column names or constraint names. The established policy
            # (tool_registry.dispatch_request, BaseToolGroup.execute_tool,
            # rest_api.views._service_error_response) is to log the real detail
            # and hand the client only the static message — which is exactly
            # what ``format_jsonrpc_error`` emits when no message is passed
            # (ERROR_CODES["INTERNAL_ERROR"]), the same call the ``tools/list``
            # handler above already makes.
            logger.exception("Unhandled error during MCP dispatch for tool=%s", tool_name)
            response = ErrorFormatter.format_jsonrpc_error(
                request_id, "INTERNAL_ERROR"
            )
            adapter.write_response(response)
            return response

        # Serialise ToolResult (IF-MC-EXT-OUT-001)
        if result.success:
            # Wrap the result in MCP standard content blocks if it was a standard call
            if method == "tools/call":
                text_content = result.data if isinstance(result.data, str) else json.dumps(result.data, indent=2)
                response_data = {
                    "content": [
                        {"type": "text", "text": text_content}
                    ]
                }
            else:
                response_data = result.data
            response = ErrorFormatter.format_jsonrpc_result(request_id, response_data)
        else:
            error_code = result.error_code or "INTERNAL_ERROR"
            # MCP spec (REQ-086 / F8.2): a tool-execution error must be
            # returned as a *successful* JSON-RPC response whose result
            # carries ``isError: true``. Protocol-level errors (auth,
            # unknown tool, malformed request, RBAC/preset gating) stay
            # JSON-RPC errors. The isError shape only applies to the
            # standard ``tools/call`` surface; direct-method dispatch keeps
            # the legacy JSON-RPC-error contract.
            # #2334: a tool-argument error (``protocol_error``) is a JSON-RPC
            # error too, even under ``tools/call`` -- the MCP ``isError`` shape
            # is for a failure *inside* the tool, not for a call that never
            # satisfied its argument contract.
            if (
                method == "tools/call"
                and not result.protocol_error
                and error_code not in _PROTOCOL_ERROR_CODES
            ):
                error_text = result.message or ERROR_CODES.get(error_code, error_code)
                response = ErrorFormatter.format_jsonrpc_result(
                    request_id,
                    {
                        "content": [
                            {"type": "text", "text": f"Error: {error_text}"}
                        ],
                        "isError": True,
                    },
                )
            else:
                response = ErrorFormatter.format_jsonrpc_error(
                    request_id,
                    error_code,
                    result.message,
                    result.details,
                )

        adapter.write_response(response)
        return response

    def handle_http_request(
        self,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Convenience wrapper for HTTP transport (Django view integration).

        Args:
            body: Raw request body bytes.
            headers: Django META-style or plain header dict.

        Returns:
            JSON-RPC 2.0 response frame, or ``None`` for notifications (REQ-108).
        """
        adapter = HttpTransportAdapter(body=body, headers=headers or {})
        return self.handle(adapter, headers=headers)


__all__ = [
    "ERROR_CODES",
    "MCP_PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOL_VERSIONS",
    "_METHOD_TO_INTERNAL_TOOL",
    "ErrorFormatter",
    "HttpTransportAdapter",
    "JsonRpcValidator",
    "ProtocolHandler",
    "SseTransportAdapter",
    "StdioTransportAdapter",
    "ToolResult",
    "TransportAdapter",
    "negotiate_protocol_version",
]
