"""MCP tool group for Change Requests, including the CCB submit step (REQ-157).

The generic CRUD surface (``change_request.read/query/create/update/delete/
outdate/reactivate``) comes from :class:`GenericCrudToolGroup`. This subclass
adds the one workflow move that used to have no discoverable MCP entry point
(issue #2016): ``draft -> submitted``, the editor-gated CCB submission step of
the ``ccb_approval`` graph in ``workflow/definition_store.py``.

``change_request.update`` deliberately rejects a ``status`` kwarg (see
``generic.py``), so without this tool an agent could only reach ``submitted``
through the undiscoverable ``artifact.bulk_transition`` workaround. The
handler goes through ``ChangeRequestService.transition_status`` (ADR-01 single
entry point), which itself delegates to ``WorkflowFacade.transition`` and keeps
all CCB governance gates -- role checks, change_reason requirement, separation
of duties -- intact.
"""
from __future__ import annotations

from typing import Any

from auth_tenancy.context import AuthContext
from mcp_server.tools.base import (
    ParameterError,
    ToolResult,
    mcp_audit_handoff,
    reject_unknown_params,
    require_param,
    require_uuid,
    write_mcp_audit,
)
from mcp_server.tools.generic import GenericCrudToolGroup

#: The editor/admin-gated first hop of the CCB graph: ``draft -> submitted``.
SUBMIT_TARGET_STATE = "submitted"


class ChangeRequestToolGroup(GenericCrudToolGroup):
    """Change Request CRUD plus the ``change_request.submit_for_review`` step."""

    def __init__(self) -> None:
        from application.change_request_service import ChangeRequestService

        super().__init__(
            "change_request", ChangeRequestService, item_type="ChangeRequest"
        )
        self._TOOL_MAP = {
            **self._TOOL_MAP,
            "change_request.submit_for_review": "_handle_submit_for_review",
            "change_request.impact_context": "_handle_impact_context",
            "change_request.impact_findings": "_handle_impact_findings",
            "change_request.impact_run": "_handle_impact_run",
        }
        self._TOOL_SCHEMAS = [
            *self._TOOL_SCHEMAS,
            {
                "name": "change_request.impact_context",
                "description": (
                    "Read the approver impact context of a Change Request "
                    "(read-only): CR header, change set with "
                    "lock_version/revision/status, effective impact policy "
                    "with per-key source, latest analysis, findings with "
                    "their effect chains, impact statistics, requirement "
                    "coverage, test evidence and the typed warnings, in ONE "
                    "call. The audit section is empty unless the caller holds "
                    "the approver or admin role (warning "
                    "'audit_section_hidden'). Item-level read rules are "
                    "applied; hidden rows are omitted and counted as "
                    "'item_hidden'. Same fields as "
                    "GET /api/v1/change-requests/{id}/impact-context/."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "UUID of the Change Request.",
                        },
                        "workspace_id": {
                            "type": "string",
                            "description": (
                                "UUID of the owning workspace (required: the "
                                "call is gated against this workspace)."
                            ),
                        },
                        "findings_page": {
                            "type": "integer",
                            "description": (
                                "1-based page of the embedded findings "
                                "section (default 1)."
                            ),
                        },
                        "findings_page_size": {
                            "type": "integer",
                            "description": (
                                "Findings per page (default 25, max 100)."
                            ),
                        },
                    },
                    "required": ["id", "workspace_id"],
                },
            },
            {
                "name": "change_request.impact_findings",
                "description": (
                    "List one page of the visible change-impact findings of "
                    "the latest analysis run (read-only). Envelope: "
                    "{count, next, previous, page, page_size, max_page_size, "
                    "results} — default 25, max 100, 'count' is the filtered "
                    "total of the visible projection and 'next'/'previous' "
                    "are page numbers. Same fields as "
                    "GET /api/v1/change-requests/{id}/impact-findings/."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "UUID of the Change Request.",
                        },
                        "workspace_id": {
                            "type": "string",
                            "description": "UUID of the owning workspace (required).",
                        },
                        "page": {
                            "type": "integer",
                            "description": "1-based page number (default 1).",
                        },
                        "page_size": {
                            "type": "integer",
                            "description": "Rows per page (default 25, max 100).",
                        },
                        "disposition": {
                            "type": "string",
                            "enum": [
                                "open",
                                "accepted",
                                "mitigated",
                                "rejected",
                                "waived",
                            ],
                            "description": "Filter on the finding disposition.",
                        },
                    },
                    "required": ["id", "workspace_id"],
                },
            },
            {
                "name": "change_request.impact_run",
                "description": (
                    "Read one change-impact analysis run (read-only): status, "
                    "counters, fingerprints, truncation, error and "
                    "provenance. A run of another change request or workspace "
                    "answers NOT_FOUND. The run stores only 'policy_hash' (not "
                    "the typed policy), so no policy object is returned. Same "
                    "fields as "
                    "GET /api/v1/change-requests/{id}/impact-runs/{run_id}/."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "UUID of the Change Request.",
                        },
                        "workspace_id": {
                            "type": "string",
                            "description": "UUID of the owning workspace (required).",
                        },
                        "run_id": {
                            "type": "string",
                            "description": "UUID of the analysis run to read.",
                        },
                    },
                    "required": ["id", "workspace_id", "run_id"],
                },
            },
            {
                "name": "change_request.submit_for_review",
                "description": (
                    "Submit a Change Request for CCB review (write): performs "
                    "the editor-gated 'draft -> submitted' transition of the "
                    "ccb_approval workflow. Requires a change_reason. Further "
                    "decisions (under_review/approved/rejected) stay behind "
                    "their approver gates; use review.approve/reject for those."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "UUID of the Change Request to submit.",
                        },
                        "workspace_id": {
                            "type": "string",
                            "description": "UUID of the owning workspace.",
                        },
                        "change_reason": {
                            "type": "string",
                            "description": (
                                "Required rationale for the submission; the "
                                "CCB 'draft -> submitted' transition demands "
                                "a non-empty reason."
                            ),
                        },
                        "expected_version": {
                            "type": "integer",
                            "description": (
                                "Optional last-seen workflow revision (CR-08). "
                                "A stale value is refused as a version "
                                "conflict instead of overwriting the winner."
                            ),
                        },
                    },
                    "required": ["id", "workspace_id", "change_reason"],
                },
            },
        ]

    def _handle_submit_for_review(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Move a draft Change Request to ``submitted`` via the CCB service.

        Domain errors (not found, wrong state, missing reason, denied roles,
        version conflict) propagate to ``BaseToolGroup.execute_tool``, which
        maps them to the canonical MCP error codes. Only a successful move is
        audited here.
        """
        # ``change_request`` is a strict prefix: reject undeclared kwargs so a
        # typo cannot silently become a no-op (#1376 / API-008).
        allowed = self.schema_param_names("change_request.submit_for_review")
        if allowed:
            reject_unknown_params(
                params, allowed, "change_request.submit_for_review"
            )

        cr_id = require_uuid(params, "id")
        workspace_id = require_uuid(params, "workspace_id")
        change_reason = require_param(params, "change_reason")
        expected_version = params.get("expected_version")

        # Codeberg #313: suppress the service/facade's own audit entry so this
        # MCP entry is the single audit trail for the operation.
        with mcp_audit_handoff():
            cr = self._service.transition_status(
                cr_id=cr_id,
                target_status=SUBMIT_TARGET_STATE,
                ctx=auth_context,
                change_reason=change_reason,
                expected_version=expected_version,
            )

        write_mcp_audit(
            ctx=auth_context,
            operation="transition",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            tool_name="change_request.submit_for_review",
            api_key=api_key,
            details={"change_reason": change_reason, "workspace_id": str(workspace_id)},
        )
        return ToolResult.ok(
            {"item_id": str(cr_id), "new_state": SUBMIT_TARGET_STATE, "version": cr.version}
        )

    # ------------------------------------------------------------------
    # P1-3 impact reads (spec 2026-11-28 §4.6/§4.7, plan slice S2).
    #
    # Read-only: neither tool writes an audit entry (the closed set of audited
    # operations is the write/mutation set). `workspace_id` is required in all
    # three schemas so the MCP dispatch gate narrows the caller's roles to that
    # workspace; the service then fences the change request's *own* workspace
    # membership independently, so a mismatching `workspace_id` can never widen
    # visibility (AC-22).
    # ------------------------------------------------------------------

    def _handle_impact_context(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """change_request.impact_context — the one-read approval context."""
        allowed = self.schema_param_names("change_request.impact_context")
        if allowed:
            reject_unknown_params(params, allowed, "change_request.impact_context")

        cr_id = require_uuid(params, "id")
        require_uuid(params, "workspace_id")
        page = int(params.get("findings_page") or 1)
        page_size = int(params.get("findings_page_size") or 25)

        from application.change_request_impact_context_service import (
            ChangeRequestImpactContextService,
        )

        payload = ChangeRequestImpactContextService().build(
            cr_id,
            auth_context,
            findings_page=page,
            findings_page_size=page_size,
        )
        return ToolResult.ok(payload)

    def _handle_impact_findings(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """change_request.impact_findings — one page of the visible findings."""
        allowed = self.schema_param_names("change_request.impact_findings")
        if allowed:
            reject_unknown_params(params, allowed, "change_request.impact_findings")

        cr_id = require_uuid(params, "id")
        require_uuid(params, "workspace_id")
        page = int(params.get("page") or 1)
        page_size = int(params.get("page_size") or 25)
        disposition = params.get("disposition")
        if disposition is not None and not isinstance(disposition, str):
            raise ParameterError("'disposition' must be a string")

        from application.change_request_impact_context_service import (
            ChangeRequestImpactContextService,
        )

        payload = ChangeRequestImpactContextService().list_findings(
            cr_id,
            auth_context,
            page=page,
            page_size=page_size,
            disposition=disposition,
        )
        return ToolResult.ok(payload)

    def _handle_impact_run(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """change_request.impact_run — one analysis run of the change request."""
        allowed = self.schema_param_names("change_request.impact_run")
        if allowed:
            reject_unknown_params(params, allowed, "change_request.impact_run")

        cr_id = require_uuid(params, "id")
        require_uuid(params, "workspace_id")
        run_id = require_uuid(params, "run_id")

        from application.change_request_impact_context_service import (
            ChangeRequestImpactContextService,
        )

        payload = ChangeRequestImpactContextService().get_run(
            cr_id, run_id, auth_context
        )
        return ToolResult.ok(payload)


__all__ = ["ChangeRequestToolGroup", "SUBMIT_TARGET_STATE"]
