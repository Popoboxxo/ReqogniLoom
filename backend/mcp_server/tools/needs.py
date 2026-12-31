"""
MCP Tool Group for Stakeholder Needs.
"""
import logging
from typing import Any

from application.ai_derivation_service import AiDerivationService
from application.base import NotFoundError, ValidationError
from application.requirement_service import RequirementService
from application.stakeholder_need_service import StakeholderNeedService
from auth_tenancy.context import AuthContext
from mcp_server.tools.ai_derivation import (
    _MODE_POLICY_SCHEMA_PROPERTIES,
    ACCEPTED_DRAFTS_SCHEMA_PROPERTY,
    accepted_drafts,
    derive_requirements_from_need,
    write_accepted_draft_audits,
)
from mcp_server.tools.base import (
    BaseToolGroup,
    validation_error,
    ToolResult,
    artifact_custom_fields,
    coerce_bool,
    optional_uuid,
    reject_unknown_params,
    require_param,
    require_uuid,
    soft_delete_reason,
    soft_delete_reason_properties,
    validate_artifact_write,
    workspace_query_required,
    write_mcp_audit,
)
from mcp_server.tools.system_fields import (
    add_system_fields,
    apply_system_fields,
    schema_for,
    system_field_values,
)
from application.reaction_rules.writes import (
    rule_write,
    sent_names,
)

# ADR-006: this group serves exactly one item type, so the advertised field set
# is resolved once here instead of per instance (its tool schemas are a
# class-level constant). Carries the Artifact-level system fields plus the
# need's own carrier field ``stakeholder``.
_STAKEHOLDER_NEED_FIELD_SCHEMA = schema_for("StakeholderNeed")

logger = logging.getLogger(__name__)


def _need_to_dict(n: Any) -> dict:
    result = {
        "id": str(n.id),
        # Epic #934 WS1: ``uid`` is a visible read-only attribute on the
        # StakeholderNeed definition (the REST serializer returns it); the MCP
        # projection omitted it.
        "uid": getattr(n, "uid", None),
        "workspace_id": str(n.workspace_id),
        "title": n.title,
        "description": n.description,
        "category": n.category,
        "status": n.status,
        "moscow_priority": n.moscow_priority,
        "version": n.version,
        # REQ-L2-AS-037 / Epic #934 WS1: extended attributes live on the
        # backing Artifact; without this the MCP write is invisible on read.
        "custom_fields": artifact_custom_fields(n),
    }
    # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
    add_system_fields(result, n)
    return result


class StakeholderNeedsToolGroup(BaseToolGroup):
    """Stakeholder Needs tool group (10 tools)."""

    _TOOL_MAP = {
        "needs.read": "_handle_read",
        "needs.query": "_handle_query",
        "needs.create": "_handle_create",
        "needs.update": "_handle_update",
        "needs.get_traces": "_handle_get_traces",
        "needs.derive_requirements": "_handle_derive",
        "needs.accept_derived_requirements": "_handle_accept_derived_requirements",
        "needs.outdate": "_handle_outdate",
        # #2334: REST DELETE parity; same soft-delete service as needs.outdate
        # (`StakeholderNeedService.delete`), so it is an alias.
        "needs.delete": "_handle_outdate",
        "needs.reactivate": "_handle_reactivate",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "needs.read",
            "description": "Fetch a single StakeholderNeed by ID.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.query",
            "description": "List StakeholderNeeds for a workspace.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the workspace."},
                    "include_outdated": {
                        "type": "boolean",
                        "description": (
                            "If true, include outdated (soft-deleted) needs. "
                            "include_outdated is the canonical key in MCP and "
                            "in REST; the historical include_deleted is still "
                            "accepted as a deprecated alias. Defaults to false."
                        ),
                    },
                    "include_deleted": {
                        "type": "boolean",
                        "deprecated": True,
                        "description": (
                            "Deprecated alias of 'include_outdated': supported "
                            "through 1.11.0 (inclusive); removal no earlier "
                            "than 1.12.0. Ignored when 'include_outdated' is "
                            "supplied."
                        ),
                    },
                },
                "required": workspace_query_required(),
            },
        },
        {
            "name": "needs.create",
            "description": "Create a new StakeholderNeed (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {"type": "string", "description": "UUID of the target workspace."},
                    "title": {"type": "string", "description": "Need title."},
                    "description": {"type": "string", "description": "Need description."},
                    "category": {"type": "string", "description": "Need category."},
                    "moscow_priority": {
                        "type": "string",
                        "description": "MoSCoW priority (Must/Should/Could/Won't).",
                    },
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map) defined by this workspace's attribute definition."
                        ),
                    },
                    # Attribut v3 WS2 (#936) + ADR-006: the Artifact-level
                    # system fields and the need's own carrier field
                    # (``stakeholder``), both in wire form.
                    **_STAKEHOLDER_NEED_FIELD_SCHEMA,
                },
                "required": ["workspace_id", "title"],
            },
        },
        {
            "name": "needs.update",
            "description": "Update an existing StakeholderNeed (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "category": {"type": "string"},
                    # AUD-042: `status` is deliberately NOT advertised here.
                    # It is read-only (REQ-143, the WorkflowEngine owns the
                    # lifecycle state); the handler still tolerates a
                    # client-sent value and reports it in
                    # `ignored_read_only_fields` for old clients.
                    "moscow_priority": {"type": "string"},
                    "change_reason": {"type": "string", "description": "Reason for the change."},
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map). Replaces the stored map."
                        ),
                    },
                    # Attribut v3 WS2 (#936) + ADR-006: the Artifact-level
                    # system fields and the need's own carrier field
                    # (``stakeholder``), both in wire form.
                    **_STAKEHOLDER_NEED_FIELD_SCHEMA,
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.get_traces",
            "description": "List incoming and outgoing TraceLinks for a StakeholderNeed.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.derive_requirements",
            "description": (
                "Propose system requirement drafts for a StakeholderNeed (LLM). "
                "Synchronous — mode='preview' (default) returns drafts only; "
                "mode='write' persists each draft as a Requirement and links "
                "it back to the need via a 'derives-from' trace link. "
                "Equivalent to ai_derivation.derive_requirements_from_need "
                "(fix #112 — this tool used to dispatch an async task that "
                "sent the LLM only the need's UUID, persisted nothing, and "
                "had no reachable task-status endpoint)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                    "n": {
                        "type": "integer",
                        "description": (
                            "Optional upper bound on requirement drafts. Omit to "
                            "use the workspace's configured "
                            "max_requirements_per_need (default 3)."
                        ),
                    },
                    **_MODE_POLICY_SCHEMA_PROPERTIES,
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.accept_derived_requirements",
            "description": (
                "Persist the accepted drafts of a derive-requirements preview "
                "(write, audited). The MCP twin of "
                "POST /api/v1/needs/{id}/derive-requirements/accept/ (#1095, "
                "#1358): each draft becomes one child Requirement linked to the "
                "need through a 'derives-from' trace link and is born 'proposed' "
                "where the workspace's workflow supports it, so it lands in the "
                "pending-review queue. Send exactly the drafts you reviewed — the "
                "preview is re-derived nowhere. Body: {id, drafts: [{title, "
                "description, rationale, acceptance_criteria?, "
                "verification_method?}]}."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the stakeholder need.",
                    },
                    "drafts": ACCEPTED_DRAFTS_SCHEMA_PROPERTY,
                },
                "required": ["id", "drafts"],
            },
        },
        {
            "name": "needs.outdate",
            "description": "Soft-delete a StakeholderNeed via the workflow engine's outdate escape hatch (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.delete",
            "description": (
                "Soft-delete a StakeholderNeed (write) — the MCP twin of "
                "DELETE /api/v1/needs/{id}/. Alias of needs.outdate: the row is "
                "kept as outdated and needs.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "needs.reactivate",
            "description": "Restore an outdated StakeholderNeed to its previous state (write).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the stakeholder need."},
                },
                "required": ["id"],
            },
        },
    ]

    def __init__(
        self,
        service: StakeholderNeedService | None = None,
        ai_derivation_service: AiDerivationService | None = None,
        requirement_service: RequirementService | None = None,
    ) -> None:
        self._service = service or StakeholderNeedService()
        # fix #112: needs.derive_requirements delegates to the same
        # AiDerivationService/RequirementService pair the working
        # ai_derivation.derive_requirements_from_need tool uses, instead of
        # the broken StakeholderNeedService.derive_requirements_async path
        # (UUID-only prompt, no persistence, unreachable task status).
        self._ai_derivation_service = ai_derivation_service or AiDerivationService()
        self._requirement_service = requirement_service or RequirementService()

    def _handle_read(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(params, ["id", "workspace_id"], "needs.read")
        need_id = require_uuid(params, "id")
        try:
            need = self._service.get(auth_context, need_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        return ToolResult.ok({"need": _need_to_dict(need)})

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """needs.query — list StakeholderNeeds, optionally filtered by workspace."""
        reject_unknown_params(
            params,
            ["workspace_id", "include_outdated", "include_deleted"],
            "needs.query",
        )
        workspace_id = optional_uuid(params, "workspace_id")
        if not workspace_id:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "Parameter 'workspace_id' is required for needs.query.",
            )
        # AUD-035: ``include_outdated`` is the canonical key; the historical
        # ``include_deleted`` stays a deprecated alias and is only consulted
        # when the canonical key is absent (an explicit False wins).
        include_outdated = params.get("include_outdated")
        if include_outdated is None:
            include_outdated = coerce_bool(params.get("include_deleted"), default=False)
        else:
            include_outdated = coerce_bool(include_outdated, default=False)
        needs = self._service.list_by_workspace(
            auth_context, workspace_id, include_deleted=include_outdated
        )
        return ToolResult.ok({
            "needs": [_need_to_dict(n) for n in needs],
            "count": len(needs),
        })

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(
            params,
            [
                "workspace_id",
                "title",
                "description",
                "category",
                "moscow_priority",
                "custom_fields",
                "owner",
                "reporter",
                "priority",
                "stakeholder",
            ],
            "needs.create",
        )
        title = require_param(params, "title")
        workspace_id = require_uuid(params, "workspace_id")
        description = params.get("description", "")
        category = params.get("category", "")
        moscow_priority = params.get("moscow_priority")
        # REQ-L2-AS-037 / Epic #934 WS1: StakeholderNeedService.create already
        # accepts custom_fields; the handler used to drop it.
        custom_fields = params.get("custom_fields")

        # Ledger gap #1 / issue #881: same central gate as
        # StakeholderNeedViewSet.create.
        definition_error = validate_artifact_write(
            auth_context, "StakeholderNeed", workspace_id, dict(params), None
        )
        if definition_error is not None:
            return definition_error

        try:
            with rule_write(sent=sent_names(params)):
                need = self._service.create(
                    ctx=auth_context,
                    workspace_id=workspace_id,
                    title=title,
                    description=description,
                    category=category,
                    moscow_priority=moscow_priority,
                    custom_fields=custom_fields,
                )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    "StakeholderNeed", need, system_field_values(params), auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
            
        return ToolResult.ok({"need": _need_to_dict(need)})

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(
            params,
            [
                "id",
                "workspace_id",
                "title",
                "description",
                "category",
                "moscow_priority",
                "status",
                "change_reason",
                "custom_fields",
                "owner",
                "reporter",
                "priority",
                "stakeholder",
            ],
            "needs.update",
        )
        need_id = require_uuid(params, "id")
        change_reason = params.get("change_reason", "Update via MCP")
        
        # Use Unset magic value if not provided.
        # REQ-143: `status` is deliberately excluded — the WorkflowEngine is the
        # single source of truth for the lifecycle state. A client-sent `status`
        # is ignored (not an error) and the response reflects the true value.
        # Issue #2004: report that ignored field back instead of dropping it
        # silently — additive only, the persisted need is unchanged.
        ignored_read_only: list[str] = []
        if "status" in params:
            ignored_read_only.append("status")

        kwargs = {}
        for f in ["title", "description", "category", "moscow_priority", "custom_fields"]:
            if f in params:
                kwargs[f] = params[f]
        # Attribut v3 WS2 (#936): owner/reporter/priority are Artifact-level and
        # never reach StakeholderNeedService.update(); they still have to be
        # part of the definition gate so an unresolvable actor is rejected
        # before the service call.
        system_values = system_field_values(params)

        try:
            # Ledger gap #1 / issue #881: same central gate as
            # StakeholderNeedViewSet.partial_update. workspace_id is not part
            # of this tool's params, so it is resolved via a lookup first.
            existing_need = self._service.get(ctx=auth_context, need_id=need_id)
            definition_error = validate_artifact_write(
                auth_context,
                "StakeholderNeed",
                existing_need.workspace_id,
                {**kwargs, **system_values},
                {"__exists__": True},
            )
            if definition_error is not None:
                return definition_error

            with rule_write(sent=sent_names(params)):
                need = self._service.update(
                    ctx=auth_context,
                    need_id=need_id,
                    change_reason=change_reason,
                    **kwargs,
                )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    "StakeholderNeed", need, system_values, auth_context
                )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValidationError as exc:
            return validation_error(exc)
            
        return ToolResult.ok({
            "need": _need_to_dict(need),
            "ignored_read_only_fields": ignored_read_only,
        })

    def _handle_get_traces(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        reject_unknown_params(params, ["id", "workspace_id"], "needs.get_traces")
        need_id = require_uuid(params, "id")
        from application.trace_link_service import TraceLinkService

        # Validate need exists. ADR-01 (#124): the tenant-scoped lookup lives in
        # StakeholderNeedService.get(), which runs the exact same
        # select_related("artifact") query and exposes artifact_id on the DTO —
        # no behaviour change, only the layering violation goes. The lookup is
        # kept in its own try block so that a NotFoundError raised further down
        # by TraceLinkService still maps to INTERNAL_ERROR, exactly as it did
        # when this was a StakeholderNeed.DoesNotExist catch.
        try:
            need_dto = self._service.get(ctx=auth_context, need_id=need_id)
        except NotFoundError:
            return ToolResult.error("NOT_FOUND", f"StakeholderNeed {need_id} not found.")

        artifact_id = need_dto.artifact_id
        try:
            trace_service = TraceLinkService()
            # query_trace_links returns NeighborResult objects whose neighbor is
            # exposed as `entity_id` (not source_id/target_id). Upstream = incoming
            # (links pointing at this artifact), downstream = outgoing.
            incoming = trace_service.query_trace_links(
                entity_id=artifact_id, direction="upstream", ctx=auth_context
            )
            outgoing = trace_service.query_trace_links(
                entity_id=artifact_id, direction="downstream", ctx=auth_context
            )

            return ToolResult.ok({
                "source_need": str(need_id),
                "incoming_traces": [{"source": str(t.entity_id), "type": t.link_type} for t in incoming],
                "outgoing_traces": [{"target": str(t.entity_id), "type": t.link_type} for t in outgoing],
            })
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("needs.get_traces failed")
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")

    def _handle_derive(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Derive system requirement drafts from this stakeholder need (LLM).

        fix #112: delegates to the shared
        :func:`mcp_server.tools.ai_derivation.derive_requirements_from_need`
        implementation — the same context-building (real need title/text,
        not just the UUID), persistence and mode/policy semantics as
        ``ai_derivation.derive_requirements_from_need`` — instead of the
        previous ``StakeholderNeedService.derive_requirements_async`` path,
        which sent the LLM only the need's UUID, never persisted a result,
        and returned a task_id with no reachable status endpoint. The tool's
        public parameter stays ``id`` (unchanged, backward compatible); it is
        forwarded internally as ``need_id`` for the shared implementation.
        """
        reject_unknown_params(params, ["id", "n", "mode", "policy"], "needs.derive_requirements")
        need_id = require_uuid(params, "id")
        shared_params = dict(params)
        shared_params["need_id"] = str(need_id)
        return derive_requirements_from_need(
            service=self._ai_derivation_service,
            requirement_service=self._requirement_service,
            params=shared_params,
            auth_context=auth_context,
            api_key=api_key,
        )

    def _handle_accept_derived_requirements(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """needs.accept_derived_requirements — persist accepted preview drafts.

        Mirrors ``POST /api/v1/needs/{id}/derive-requirements/accept/``
        (#1095/#1358): the domain work is
        :meth:`AiDerivationService.persist_derived_requirements`, so this
        handler is transport only (ADR-01). The payload shape is validated here
        the same way the REST view validates it (#851) — unknown keys are
        rejected rather than silently dropped — and every value check the
        service can do better (empty title, batch cap, string types) stays
        there.

        There is no server-side human gate on the route, so an agent can reach
        the same persisted state through
        ``ai_derivation.derive_requirements_from_need(mode='write')``; the tool
        exposes the reviewed-drafts path rather than a second capability.
        """
        reject_unknown_params(params, ["id", "drafts"], "needs.accept_derived_requirements")
        need_id = require_uuid(params, "id")
        drafts = accepted_drafts(params)

        result = self._ai_derivation_service.persist_derived_requirements(
            auth_context, need_id=need_id, drafts=drafts
        )
        write_accepted_draft_audits(
            result=result,
            auth_context=auth_context,
            api_key=api_key,
            tool_name="needs.accept_derived_requirements",
            details={"source_need_id": str(need_id)},
        )
        return ToolResult.ok(result)

    def _handle_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """needs.delete — alias for needs.outdate (soft-delete)."""
        reject_unknown_params(params, ["id", "workspace_id", "change_reason", "reason"], "needs.delete")
        return self._handle_outdate(
            params=params, auth_context=auth_context, api_key=api_key, _tool_name="needs.delete"
        )

    def _handle_outdate(
        self,
        *,
        params: dict[str, Any],
        auth_context: AuthContext,
        api_key: str,
        _tool_name: str = "needs.outdate",
    ) -> ToolResult:
        """needs.outdate — soft-delete through StakeholderNeedService (write, audited).

        P1.10: routed through ``StakeholderNeedService.delete`` — the same call
        REST's ``DELETE /api/v1/needs/{id}/`` makes — instead of the raw
        ``workflow.services.outdate`` escape hatch, which ignores its ``reason``
        argument since Phase 4. The service writes the ``AuditEntry`` carrying
        the resolved reason. Domain errors are mapped centrally by
        ``BaseToolGroup.execute_tool``.
        """
        reject_unknown_params(params, ["id", "workspace_id", "change_reason", "reason"], _tool_name)
        need_id = require_uuid(params, "id")
        reason: str = soft_delete_reason(params)

        try:
            need = self._service.get(auth_context, need_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        # Preset gate: ``StakeholderNeedService`` only enforces the
        # change_reason policy when a ``preset_policy_service`` is injected
        # (its constructor defaults to None), so the MCP surface checks it here
        # rather than let a mandated reason go unrecorded (§7.2 of
        # docs/api/MCP-SURFACE.md).
        from application.preset_policy_service import get_preset_policy_service

        if not reason and get_preset_policy_service().is_change_reason_required(
            str(need.workspace_id)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "change_reason is required by preset policy."
            )

        self._service.delete(auth_context, need_id, change_reason=reason)

        write_mcp_audit(
            ctx=auth_context,
            # #573: "outdate" is not a declared AuditEntry.op, so this write
            # was silently dropped. Soft-delete is audited as "delete" by every
            # sibling service (RequirementService.delete_requirement,
            # TestService, AdrService, ...), so the MCP tool follows that
            # convention. StakeholderNeedService.delete — the REST pendant —
            # writes the same entry since #1483.
            operation="delete",
            entity_type="StakeholderNeed",
            entity_id=need_id,
            tool_name=_tool_name,
            api_key=api_key,
            # REQ-L2-MC-012 provenance the domain entry does not carry; the
            # resolved reason rides along for audit-trail comparability.
            details={"change_reason": reason},
        )
        return ToolResult.ok({"id": str(need_id), "status": "outdated"})

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """needs.reactivate — restore a previously outdated StakeholderNeed (write, audited)."""
        reject_unknown_params(params, ["id", "workspace_id"], "needs.reactivate")
        need_id = require_uuid(params, "id")

        try:
            need = self._service.get(auth_context, need_id)
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

        from workflow.services import reactivate

        try:
            result = reactivate(
                item_id=need_id,
                item_type="StakeholderNeed",
                workspace_id=need.workspace_id,
                ctx=auth_context,
            )
        except ValidationError as exc:
            return validation_error(exc)
        except ValueError as exc:
            return ToolResult.error("INVALID_STATE", str(exc))

        write_mcp_audit(
            ctx=auth_context,
            # #573: same op the REST pendant writes
            # (POST /needs/{id}/reactivate/ -> WorkflowFacade.reactivate).
            operation="transition",
            entity_type="StakeholderNeed",
            entity_id=need_id,
            tool_name="needs.reactivate",
            api_key=api_key,
        )
        return ToolResult.ok({"id": str(need_id), "status": result.new_state})


__all__ = ["StakeholderNeedsToolGroup"]
