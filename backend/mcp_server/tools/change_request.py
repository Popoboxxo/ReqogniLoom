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
from uuid import UUID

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
            "change_request.analyze_impact": "_handle_analyze_impact",
            "change_request.adopt_finding": "_handle_adopt_finding",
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
                "name": "change_request.analyze_impact",
                "description": (
                    "Start (or reuse) a change-impact analysis for a Change "
                    "Request (write, Editor+): walks the workspace graph from "
                    "the change set and persists the run with its findings. "
                    "The workspace policy is a ceiling — max_depth/max_nodes "
                    "can only lower it and include_semantic/include_llm only "
                    "be requested where the policy allows it; every narrowed "
                    "parameter is listed in policy.clamped (warning "
                    "'policy_clamped'). 'force' re-runs an identical graph and "
                    "requires the approver or admin role, at most once per "
                    "Change Request per hour (CHANGE_IMPACT_RATE_LIMITED). "
                    "expected_change_set_version is the Change Request's "
                    "optimistic-lock counter; a stale value answers CONFLICT "
                    "and starts no run. Same fields, codes and roles as "
                    "POST /api/v1/change-requests/{id}/analyze-impact/."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "UUID of the Change Request to analyse.",
                        },
                        "workspace_id": {
                            "type": "string",
                            "description": (
                                "UUID of the owning workspace (required: the "
                                "call is gated against this workspace and the "
                                "analysis budget is charged to it)."
                            ),
                        },
                        "root_item_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Explicit artifact roots for a draft "
                                "pre-analysis. Omitted: the change set. A "
                                "pre-analysis is not gate eligible."
                            ),
                        },
                        "max_depth": {
                            "type": "integer",
                            "description": (
                                "Traversal depth; clamped down to the policy "
                                "ceiling, never above it."
                            ),
                        },
                        "max_nodes": {
                            "type": "integer",
                            "description": (
                                "Visited-node cap; clamped down to the policy "
                                "ceiling, never above it."
                            ),
                        },
                        "include_semantic": {
                            "type": "boolean",
                            "description": (
                                "Opt in to semantic edges; only effective if "
                                "the policy allows semantic edges."
                            ),
                        },
                        "include_llm": {
                            "type": "boolean",
                            "description": (
                                "Opt in to advisory LLM annotation; only "
                                "effective if the policy allows it."
                            ),
                        },
                        "force": {
                            "type": "boolean",
                            "description": (
                                "Create a new run even when an identical one "
                                "exists. Approver/admin only; at most once per "
                                "Change Request per hour."
                            ),
                        },
                        "expected_change_set_version": {
                            "type": "integer",
                            "description": (
                                "Last-seen ChangeRequest.version; a stale value "
                                "answers CONFLICT and starts no run."
                            ),
                        },
                    },
                    "required": ["id", "workspace_id"],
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
            {
                "name": "change_request.adopt_finding",
                "description": (
                    "Adopt one change-impact finding into the change set "
                    "(write, Editor+). Upserts the finding's artifact as an "
                    "affected item with origin 'analysis', change_action "
                    "'modify' and a freshly captured before-state. Idempotent: "
                    "re-adopting answers created=false without a second row; a "
                    "contradicting existing row (a 'remove' decision) answers "
                    "CONFLICT; from 'submitted' on the change set is frozen "
                    "(CHANGE_SET_FROZEN). expected_version is the last-seen "
                    "ChangeRequest.version (a stale value answers CONFLICT). "
                    "The MCP twin of "
                    "POST /api/v1/change-requests/{id}/impact-findings/"
                    "{finding_id}/adopt/ — same fields, codes and Editor+ "
                    "gate. The finding is named by change_request_id plus "
                    "finding_id, not by workspace_id, so the dispatcher "
                    "resolves the owning workspace from the Change Request."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "change_request_id": {
                            "type": "string",
                            "description": "UUID of the Change Request.",
                        },
                        "finding_id": {
                            "type": "string",
                            "description": (
                                "UUID of the change-impact finding to adopt."
                            ),
                        },
                        "expected_version": {
                            "type": "integer",
                            "description": (
                                "Last-seen ChangeRequest.version (stale -> "
                                "CONFLICT), mirroring the REST "
                                "'expected_version' body key."
                            ),
                        },
                    },
                    "required": ["change_request_id", "finding_id"],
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
        try:
            page = int(params.get("findings_page") or 1)
            page_size = int(params.get("findings_page_size") or 25)
        except (TypeError, ValueError):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "findings_page and findings_page_size must be integers.",
            )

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
        try:
            page = int(params.get("page") or 1)
            page_size = int(params.get("page_size") or 25)
        except (TypeError, ValueError):
            return ToolResult.error(
                "VALIDATION_ERROR",
                "page and page_size must be integers.",
            )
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

    # ------------------------------------------------------------------
    # S4.9 / S5.8 — the manual analysis trigger (write)
    # ------------------------------------------------------------------

    def _handle_analyze_impact(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """change_request.analyze_impact — start (or reuse) an analysis run.

        The Layer-2 service owns every rule (policy ceiling, ``force``
        authority, rate budget, optimistic version, audit); this handler only
        validates the published shape and re-logs the audit entry through the
        MCP trail (``mcp_audit_handoff``), exactly like
        ``change_request.submit_for_review``. Domain refusals therefore reach
        ``BaseToolGroup.execute_tool`` unchanged and keep their dedicated codes
        (``CHANGE_IMPACT_RATE_LIMITED``, ``CHANGE_IMPACT_POLICY_FORBIDDEN``,
        ``CONFLICT``, ``PERMISSION_DENIED``) instead of collapsing into
        ``VALIDATION_ERROR``.
        """
        allowed = self.schema_param_names("change_request.analyze_impact")
        if allowed:
            reject_unknown_params(
                params, allowed, "change_request.analyze_impact"
            )

        cr_id = require_uuid(params, "id")
        workspace_id = require_uuid(params, "workspace_id")

        root_item_ids = params.get("root_item_ids")
        if root_item_ids is not None:
            if not isinstance(root_item_ids, list):
                raise ParameterError("'root_item_ids' must be an array of UUIDs")
            for value in root_item_ids:
                try:
                    UUID(str(value))
                except (TypeError, ValueError):
                    raise ParameterError(
                        f"'root_item_ids' contains a non-UUID value: {value!r}"
                    ) from None

        force = params.get("force")
        if force is not None and not isinstance(force, bool):
            raise ParameterError("'force' must be a boolean")
        include_semantic = params.get("include_semantic")
        if include_semantic is not None and not isinstance(include_semantic, bool):
            raise ParameterError("'include_semantic' must be a boolean")
        include_llm = params.get("include_llm")
        if include_llm is not None and not isinstance(include_llm, bool):
            raise ParameterError("'include_llm' must be a boolean")
        for name in ("max_depth", "max_nodes", "expected_change_set_version"):
            value = params.get(name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                raise ParameterError(f"'{name}' must be an integer")

        from application.change_impact_analyze_service import (
            ChangeImpactAnalyzeService,
        )

        # Suppress the service's own audit entry: this MCP entry becomes the
        # single audit trail for the operation (Codeberg #313).
        with mcp_audit_handoff():
            payload = ChangeImpactAnalyzeService().analyze(
                cr_id,
                auth_context,
                workspace_id=workspace_id,
                root_item_ids=root_item_ids,
                max_depth=params.get("max_depth"),
                max_nodes=params.get("max_nodes"),
                include_semantic=include_semantic,
                include_llm=include_llm,
                force=bool(force),
                expected_change_set_version=params.get(
                    "expected_change_set_version"
                ),
            )

        run = (payload or {}).get("run") or {}
        policy = (payload or {}).get("policy") or {}
        write_mcp_audit(
            ctx=auth_context,
            operation="impact.analyze",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            tool_name="change_request.analyze_impact",
            api_key=api_key,
            details={
                "workspace_id": str(workspace_id),
                "run_id": run.get("id"),
                "roots_source": run.get("roots_source"),
                "root_item_ids": run.get("root_item_ids"),
                "force": bool(force),
                "policy": policy.get("effective"),
                "clamped": policy.get("clamped"),
                "truncated": run.get("truncated"),
            },
        )
        return ToolResult.ok(payload)


    # ------------------------------------------------------------------
    # S5.6 / AC-27 — adopt a finding into the change set (write, Editor+)
    # ------------------------------------------------------------------

    def _handle_adopt_finding(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """change_request.adopt_finding — adopt a finding into the change set.

        The MCP twin of ``POST /api/v1/change-requests/{id}/impact-findings/
        {finding_id}/adopt/`` (``impact_adopt_finding``). Unlike the three
        human-session-gated disposition/waiver writes, ``adopt_finding`` only
        requires Editor+ (``_assert_write``), so it is genuinely agent-usable
        and is the one operation of that family exposed over MCP (AC-27).

        The Layer-2 service owns every rule (tenant/workspace fence, freeze,
        idempotent upsert, contradicting-row conflict, optimistic lock,
        audit); this handler only validates the published shape. Domain
        refusals therefore propagate to ``BaseToolGroup.execute_tool`` and keep
        their dedicated codes (``CONFLICT``, ``CHANGE_SET_FROZEN``,
        ``NOT_FOUND``, ``PERMISSION_DENIED``) instead of collapsing into
        ``VALIDATION_ERROR``.

        The response mirrors REST exactly: ``{"created": bool, "affected_item":
        {…}}`` where ``affected_item`` carries the same ten fields as
        ``ChangeRequestViewSet._affected_item_dto``.
        """
        allowed = self.schema_param_names("change_request.adopt_finding")
        if allowed:
            reject_unknown_params(
                params, allowed, "change_request.adopt_finding"
            )

        cr_id = require_uuid(params, "change_request_id")
        finding_id = require_uuid(params, "finding_id")
        expected_version = params.get("expected_version")
        if expected_version is not None and (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
        ):
            raise ParameterError("'expected_version' must be an integer")

        from application.change_impact_disposition_service import (
            ChangeImpactDispositionService,
        )

        # Suppress the service's own 'update' audit entry so this MCP entry is
        # the single audit trail for the operation (Codeberg #313), mirroring
        # ``change_request.analyze_impact``.
        with mcp_audit_handoff():
            row, created = ChangeImpactDispositionService().adopt_finding(
                cr_id,
                finding_id,
                auth_context,
                expected_version=expected_version,
            )

        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="ChangeRequest",
            entity_id=cr_id,
            tool_name="change_request.adopt_finding",
            api_key=api_key,
            details={
                "adopted_finding_id": str(finding_id),
                "affected_item_id": str(row.id),
                "artifact_id": str(row.item_id),
                "origin": row.origin,
                "change_action": row.change_action,
                "created": created,
            },
        )
        return ToolResult.ok(
            {"created": created, "affected_item": _affected_item_dto(row)}
        )


def _affected_item_dto(row: Any) -> dict[str, Any]:
    """Serialise an adopted affected-item row for the MCP response.

    Field-for-field identical to ``ChangeRequestViewSet._affected_item_dto``
    (``rest_api/views_governance.py``); duplicated here because ``mcp_server``
    must not import the ``rest_api`` layer (its twin is asserted by the REST
    contract test). Returns only JSON-native values so the payload needs no
    further encoding.
    """
    return {
        "id": str(row.id),
        "item_id": str(row.item_id),
        "entity_type": row.entity_type,
        "change_action": row.change_action,
        "origin": row.origin,
        "version_before": row.version_before,
        "state_before": row.state_before,
        "rationale": row.rationale or "",
        "removed_reason": row.removed_reason or "",
        "version": row.version,
    }


__all__ = ["ChangeRequestToolGroup", "SUBMIT_TARGET_STATE"]
