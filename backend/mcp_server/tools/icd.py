"""MCP tool group for Interface Control Documents (``icd.*``).

Epic #934 WS1 ("Transport-Parität REST+MCP"): Icd used to have **no** MCP tool
group at all, so its extended attributes were reachable only through REST. This
group closes that gap and makes Icd a first-class MCP artifact type:

  icd.create — create an ICD (write, attribute-definition gated)
  icd.read   — read one ICD incl. its ``custom_fields``
  icd.update — update an ICD's contract / extended attributes (write)
  icd.query  — list the ICDs of a workspace

Every write routes through the same central gate as the REST ViewSet
(``mcp_server.tools.base.validate_artifact_write`` ->
``ArtifactAttributeGateway.validate`` ->
``AttributeDefinitionService.validate_artifact_fields``, Epic #934 / WS1 #935),
and every read exposes the extended map via ``artifact_custom_fields`` (the map
lives on the backing ``Artifact``), so W / R / V / Round-Trip hold identically
on both transports.

WS1 wiring note: this group's **validation** flows through the gateway (via
``validate_artifact_write``). Its **read** and the service-managed
**persistence** (revision creation, custom_fields write, audit) stay direct on
purpose — routing reads through ``gateway.read`` would add a definition resolve
whose ``AttributeDefinitionNotFound`` would break a read that works today before
the bootstrap has run. See ``artifact_attribute_gateway``'s module docstring.

Modelled on ``needs.py`` (write/read shape) and ``attribute_definition.py``
(static schemas). No ORM access in this module (ADR-01): the tenant-scoped
queries live in the :mod:`icd.services` facade.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from application.base import ValidationError
from auth_tenancy.context import AuthContext
from icd.icd_parameter_service import (
    IcdParameterCreateDTO,
    IcdParameterNotFoundError,
    IcdParameterUpdateDTO,
)
from icd.models import (
    Icd,
    IcdParameter,
    IcdParameterDataType,
    IcdParameterDirection,
)
from icd.services import (
    IcdCreateDTO,
    IcdUpdateDTO,
    create_icd,
    create_icd_parameter,
    delete_icd,
    delete_icd_parameter,
    get_icd,
    list_icd_parameters,
    list_icds,
    reactivate_icd,
    update_icd,
    update_icd_parameter,
)
from mcp_server.protocol_handler import ToolResult
from mcp_server.tools.base import (
    BaseToolGroup,
    validation_error,
    artifact_custom_fields,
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
from application.reaction_rules.writes import (
    rule_write,
    sent_names,
)

#: The item type Icd is keyed by in the resolved AttributeDefinition (the same
#: key ``IcdViewSet.attribute_item_type`` uses).
_ITEM_TYPE = "Icd"

#: Updatable wire fields, in the order the update handler forwards them.
_UPDATE_FIELDS = (
    "name",
    "direction",
    "interface_type",
    "semantic_description",
    "preconditions",
    "postconditions",
    "invariants",
    "custom_fields",
)

#: The structured-parameter vocabulary the REST serializer enforces.
_PARAMETER_DATA_TYPES: tuple[str, ...] = tuple(IcdParameterDataType.values)
_PARAMETER_DIRECTIONS: tuple[str, ...] = tuple(IcdParameterDirection.values)

#: Wire fields of one interface parameter, in serialization order.
_PARAMETER_FIELDS = (
    "name",
    "description",
    "unit",
    "data_type",
    "direction",
    "min_value",
    "max_value",
    "nominal_value",
    "tolerance",
    "ordering",
)


def _parameter_to_dict(parameter: IcdParameter) -> dict[str, Any]:
    """Serialize an ``IcdParameter`` row like the REST ``IcdParameterSerializer``."""
    return {
        "id": str(parameter.id),
        "icd_id": str(parameter.icd_id),
        "name": parameter.name,
        "description": parameter.description,
        "unit": parameter.unit,
        "data_type": parameter.data_type,
        "direction": parameter.direction,
        "min_value": (
            str(parameter.min_value) if parameter.min_value is not None else None
        ),
        "max_value": (
            str(parameter.max_value) if parameter.max_value is not None else None
        ),
        "nominal_value": parameter.nominal_value,
        "tolerance": parameter.tolerance,
        "ordering": parameter.ordering,
        "created_at": (
            parameter.created_at.isoformat() if parameter.created_at else None
        ),
        "updated_at": (
            parameter.modified_at.isoformat() if parameter.modified_at else None
        ),
    }


def _parse_decimal(params: dict[str, Any], name: str) -> Decimal | None:
    """Parse an optional numeric parameter bound (``None`` = unchanged/absent)."""
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError(
            f"Invalid {name} {raw!r}; expected a decimal number."
        ) from exc


def _ensure_parameter_on_icd(
    icd_id: Any, parameter_id: Any, tenant_id: Any
) -> None:
    """Reject a parameter id that does not belong to the named ICD.

    The REST update/delete routes address a parameter by its id alone (the ICD
    in the path is not re-checked by the service), so a caller could otherwise
    edit a parameter of a *different* ICD it can reach in the same tenant. The
    metadata tool keeps the pair consistent with one service read.
    """
    parameter_ids = {
        str(row.id) for row in list_icd_parameters(icd_id, tenant_id)
    }
    if str(parameter_id) not in parameter_ids:
        raise IcdParameterNotFoundError(
            f"IcdParameter {parameter_id} not found on ICD {icd_id}"
        )


def _icd_to_dict(
    icd: Icd, status_map: dict[str, str] | None = None
) -> dict[str, Any]:
    """Serialize an Icd ORM row for the MCP read/create/update responses.

    Mirrors ``IcdViewSet.retrieve`` field-for-field (plus ``workspace_id`` and
    ``created_at``) so the contract matrix's ``_find_key``/``custom_fields``
    extraction behaves identically on both transports.

    Pass a pre-batched *status_map* (:func:`resolve_status_map`) from
    ``icd.query`` so a page of N ICDs resolves its ``status`` in one engine
    query instead of N. The single-item read/create/update paths leave it
    ``None`` and :func:`resolve_engine_status` keeps its per-item fallback.
    """
    result = {
        "id": str(icd.id),
        "workspace_id": str(icd.workspace_id),
        "name": icd.name,
        "source_element_id": str(icd.source_element_id),
        "target_element_id": str(icd.target_element_id),
        "direction": icd.direction,
        "interface_type": icd.interface_type,
        "semantic_description": icd.semantic_description,
        "preconditions": list(icd.preconditions or []),
        "postconditions": list(icd.postconditions or []),
        "invariants": list(icd.invariants or []),
        "current_revision": icd.current_revision,
        # Epic #934 WS1: ``status`` is a visible system attribute on every
        # bootstrapped definition (``editable="workflow"``) and is resolved
        # from the workflow engine, mirroring IcdViewSet.retrieve.
        "status": resolve_engine_status("Icd", icd.id, status_map=status_map),
        # REQ-L2-AS-037 / Epic #934 WS1: extended attributes live on the
        # backing Artifact; without this the MCP write is invisible on read.
        "custom_fields": artifact_custom_fields(icd),
        "created_at": icd.created_at.isoformat() if icd.created_at else None,
    }
    # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
    add_system_fields(result, icd)
    return result


class IcdToolGroup(BaseToolGroup):
    """MCP tool group for the ``icd.*`` namespace."""

    _TOOL_MAP = {
        "icd.create": "_handle_create",
        "icd.read": "_handle_read",
        "icd.update": "_handle_update",
        "icd.query": "_handle_query",
        "icd.outdate": "_handle_outdate",
        # #2334: REST DELETE parity; same soft-delete service as icd.outdate
        # (``delete_icd``), so it is an alias.
        "icd.delete": "_handle_outdate",
        "icd.reactivate": "_handle_reactivate",
        "icd.parameter_create": "_handle_parameter_create",
        "icd.parameter_update": "_handle_parameter_update",
        "icd.parameter_delete": "_handle_parameter_delete",
    }

    _TOOL_SCHEMAS = [
        {
            "name": "icd.create",
            "description": (
                "Create an Interface Control Document (ICD) at revision 1 with "
                "a 'decomposes' TraceLink between its source and target "
                "architecture elements (write)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the target workspace.",
                    },
                    "name": {"type": "string", "description": "ICD name."},
                    "source_element_id": {
                        "type": "string",
                        "description": "UUID of the source ArchitectureElement.",
                    },
                    "target_element_id": {
                        "type": "string",
                        "description": "UUID of the target ArchitectureElement.",
                    },
                    "direction": {
                        "type": "string",
                        "description": "unidirectional (default) or bidirectional.",
                    },
                    "interface_type": {
                        "type": "string",
                        "description": "Interface classification, e.g. 'provides'.",
                    },
                    "semantic_description": {"type": "string"},
                    "preconditions": {"type": "array", "items": {"type": "string"}},
                    "postconditions": {"type": "array", "items": {"type": "string"}},
                    "invariants": {"type": "array", "items": {"type": "string"}},
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map) defined by this workspace's attribute definition."
                        ),
                    },
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **SYSTEM_FIELD_SCHEMA,
                },
                "required": [
                    "workspace_id",
                    "name",
                    "source_element_id",
                    "target_element_id",
                ],
            },
        },
        {
            "name": "icd.read",
            "description": (
                "Fetch a single Interface Control Document by ID, including its "
                "contract and extended attributes (read-only)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the ICD."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "icd.update",
            "description": (
                "Update an Interface Control Document's contract (records a new "
                "revision) and/or its extended attributes (write). Omitted "
                "fields keep their current value."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the ICD."},
                    "name": {"type": "string", "description": "New ICD name."},
                    "direction": {"type": "string"},
                    "interface_type": {"type": "string"},
                    "semantic_description": {"type": "string"},
                    "preconditions": {"type": "array", "items": {"type": "string"}},
                    "postconditions": {"type": "array", "items": {"type": "string"}},
                    "invariants": {"type": "array", "items": {"type": "string"}},
                    "custom_fields": {
                        "type": "object",
                        "additionalProperties": True,
                        "description": (
                            "Extended user-defined attributes (flat key/value "
                            "map). Replaces the stored map."
                        ),
                    },
                    # Attribut v3 WS2 (#936): Artifact-level system fields.
                    **SYSTEM_FIELD_SCHEMA,
                },
                "required": ["id"],
            },
        },
        {
            "name": "icd.query",
            "description": (
                "List the Interface Control Documents of a workspace "
                "(read-only)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "type": "string",
                        "description": "UUID of the workspace.",
                    },
                },
                "required": workspace_query_required(),
            },
        },
        {
            "name": "icd.outdate",
            "description": (
                "Soft-delete an ICD via the workflow engine's outdate escape "
                "hatch (write). The row, its parameters and its contract "
                "history stay available; status becomes 'outdated'. Restore "
                "with icd.reactivate."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the ICD."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "icd.delete",
            "description": (
                "Soft-delete an ICD (write) — the MCP twin of DELETE "
                "/api/v1/icds/{id}/. Alias of icd.outdate: the row, its "
                "parameters and its contract history stay available; status "
                "becomes 'outdated' and icd.reactivate restores it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the ICD."},
                    **soft_delete_reason_properties(),
                },
                "required": ["id"],
            },
        },
        {
            "name": "icd.reactivate",
            "description": (
                "Restore a soft-deleted ICD to its previous workflow state "
                "(write)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "UUID of the ICD."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "icd.parameter_create",
            "description": (
                "Add one structured interface parameter (unit, data type, "
                "direction, bounds, tolerance) to a live ICD contract revision "
                "(write, audited)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the ICD the parameter belongs to.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Required. Parameter name (max 200 chars).",
                    },
                    "description": {"type": "string"},
                    "unit": {"type": "string"},
                    "data_type": {
                        "type": "string",
                        "enum": list(_PARAMETER_DATA_TYPES),
                        "description": "Defaults to 'other'.",
                    },
                    "direction": {
                        "type": "string",
                        "enum": list(_PARAMETER_DIRECTIONS),
                        "description": "Defaults to 'input'.",
                    },
                    "min_value": {"type": ["number", "string", "null"]},
                    "max_value": {"type": ["number", "string", "null"]},
                    "nominal_value": {"type": "string"},
                    "tolerance": {"type": "string"},
                    "ordering": {"type": "integer"},
                },
                "required": ["id", "name"],
            },
        },
        {
            "name": "icd.parameter_update",
            "description": (
                "Update one structured interface parameter of an ICD (write, "
                "audited). Omitted fields keep their current value."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the ICD the parameter belongs to.",
                    },
                    "parameter_id": {
                        "type": "string",
                        "description": "UUID of the interface parameter.",
                    },
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "unit": {"type": "string"},
                    "data_type": {
                        "type": "string",
                        "enum": list(_PARAMETER_DATA_TYPES),
                    },
                    "direction": {
                        "type": "string",
                        "enum": list(_PARAMETER_DIRECTIONS),
                    },
                    "min_value": {"type": ["number", "string", "null"]},
                    "max_value": {"type": ["number", "string", "null"]},
                    "nominal_value": {"type": "string"},
                    "tolerance": {"type": "string"},
                    "ordering": {"type": "integer"},
                },
                "required": ["id", "parameter_id"],
            },
        },
        {
            "name": "icd.parameter_delete",
            "description": (
                "Delete one structured interface parameter of an ICD (write, "
                "audited). The delete is final; the contract revision history "
                "is unaffected."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "description": "UUID of the ICD the parameter belongs to.",
                    },
                    "parameter_id": {
                        "type": "string",
                        "description": "UUID of the interface parameter.",
                    },
                },
                "required": ["id", "parameter_id"],
            },
        },
    ]

    # ---- Handlers ---------------------------------------------------------

    def _handle_read(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        icd_id = require_uuid(params, "id")
        try:
            icd = get_icd(icd_id, auth_context.tenant_id)
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")
        return ToolResult.ok({"icd": _icd_to_dict(icd)})

    def _handle_query(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        icds = list_icds(workspace_id, auth_context.tenant_id)
        # Batch-resolve status for the whole page in one query instead of one
        # engine lookup per row (N+1 avoidance -- mirrors architecture.query
        # and rest_api.icd_views._icd_status_map's rationale).
        status_map = resolve_status_map("Icd", [icd.id for icd in icds])
        return ToolResult.ok({
            "icds": [_icd_to_dict(icd, status_map) for icd in icds],
            "count": len(icds),
        })

    def _handle_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        workspace_id = require_uuid(params, "workspace_id")
        name = require_param(params, "name")
        source_element_id = require_uuid(params, "source_element_id")
        target_element_id = require_uuid(params, "target_element_id")

        # Ledger gap #1 / issue #881: the same central gate the REST
        # ``IcdViewSet.create`` runs whenever the payload carries extended
        # attributes. It stays fed with the whole payload (so the definition's
        # required-attribute check keeps working), minus ``interface_type``:
        # #2352 made that field free text (max 128) and the ICD contract
        # validator owns it on BOTH transports. The definition still derives an
        # enum for it from the model's legacy ``IcdType`` choices, so letting it
        # through made MCP reject values REST accepts (#2438).
        definition_fields = dict(params)
        definition_fields.pop("interface_type", None)
        definition_error = validate_artifact_write(
            auth_context, _ITEM_TYPE, workspace_id, definition_fields, None
        )
        if definition_error is not None:
            return definition_error

        payload = IcdCreateDTO(
            tenant_id=auth_context.tenant_id,
            workspace_id=workspace_id,
            name=str(name).strip(),
            source_element_id=source_element_id,
            target_element_id=target_element_id,
            direction=params.get("direction") or "unidirectional",
            interface_type=params.get("interface_type") or "",
            semantic_description=params.get("semantic_description") or "",
            preconditions=params.get("preconditions") or [],
            postconditions=params.get("postconditions") or [],
            invariants=params.get("invariants") or [],
            created_by_id=str(auth_context.user_id) if auth_context.user_id else None,
            custom_fields=params.get("custom_fields"),
            ctx=auth_context,
        )
        try:
            with rule_write(sent=sent_names(params)):
                result = create_icd(payload)
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    _ITEM_TYPE, result.icd, system_field_values(params), auth_context
                )
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        return ToolResult.ok({"icd": _icd_to_dict(result.icd)})

    def _handle_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        icd_id = require_uuid(params, "id")

        try:
            existing = get_icd(icd_id, auth_context.tenant_id)
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")

        # Only fields the caller actually sent are forwarded: ``None`` means
        # "keep the current value" in ``IcdUpdateDTO``/``update_icd``. The gate
        # sees exactly the changed fields, matching the update semantics of the
        # REST PATCH path.
        #
        # Attribut v3 WS2 (#936): owner/reporter/priority are Artifact-level and
        # applied through the gateway below, but the definition gate must see
        # them too so an unresolvable actor is rejected before the service call.
        system_values = system_field_values(params)
        # #1986: ``IcdUpdateDTO`` has only the contract fields in _UPDATE_FIELDS.
        # Merging owner/reporter/priority into ``changed_fields`` used to pass
        # ``priority=`` to the dataclass, which has no such field -> TypeError
        # (uncaught by the (ValueError, ValidationError) handler below). Keep the
        # two maps separate: the definition gate still sees every sent field,
        # while the DTO receives only fields it can actually carry. Priority is
        # persisted through apply_system_fields() after the service call.
        changed_fields = {
            field: params[field] for field in _UPDATE_FIELDS if field in params
        }
        # #2438: same rule as the create path -- the whole changed payload goes
        # to the definition gate except ``interface_type``, which the ICD
        # contract validator owns as free text (128) on both transports while
        # the definition still carries the legacy ``IcdType`` enum.
        definition_fields = {**changed_fields, **system_values}
        definition_fields.pop("interface_type", None)
        definition_error = validate_artifact_write(
            auth_context,
            _ITEM_TYPE,
            existing.workspace_id,
            definition_fields,
            {"__exists__": True},
        )
        if definition_error is not None:
            return definition_error

        payload = IcdUpdateDTO(
            modified_by_id=str(auth_context.user_id) if auth_context.user_id else None,
            **changed_fields,
            ctx=auth_context,
        )
        try:
            with rule_write(sent=sent_names(params)):
                result = update_icd(
                    icd_id=icd_id, payload=payload, tenant_id=auth_context.tenant_id
                )
                # Attribut v3 WS2 (#936): owner/reporter/priority live on Artifact.
                apply_system_fields(
                    _ITEM_TYPE, result.icd, system_values, auth_context
                )
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        return ToolResult.ok({"icd": _icd_to_dict(result.icd)})

    # ---- Soft-delete / restore (#1381) -----------------------------------

    def _handle_outdate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Soft-delete an ICD; the row and its contract history stay."""
        icd_id = require_uuid(params, "id")
        try:
            delete_icd(
                icd_id,
                auth_context.tenant_id,
                ctx=auth_context,
                change_reason=soft_delete_reason(params),
            )
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        return ToolResult.ok({"id": str(icd_id), "status": "outdated"})

    def _handle_reactivate(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Restore a soft-deleted ICD to its previous workflow state."""
        icd_id = require_uuid(params, "id")
        try:
            icd = reactivate_icd(
                icd_id, auth_context.tenant_id, ctx=auth_context
            )
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        return ToolResult.ok({"icd": _icd_to_dict(icd)})

    # ---- Structured interface parameters (REQ-L2-ICD-002) ----------------

    def _parameter_values(
        self, params: dict[str, Any]
    ) -> tuple[dict[str, Any], ToolResult | None]:
        """Validate the enumerable/typed parameter fields the caller sent."""
        values: dict[str, Any] = {}
        for field in ("name", "description", "unit", "nominal_value", "tolerance"):
            if field in params:
                values[field] = str(params[field] or "")
        if "data_type" in params:
            data_type = str(params["data_type"])
            if data_type not in _PARAMETER_DATA_TYPES:
                return {}, ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Invalid data_type '{data_type}'. Valid: "
                    f"{list(_PARAMETER_DATA_TYPES)}",
                )
            values["data_type"] = data_type
        if "direction" in params:
            direction = str(params["direction"])
            if direction not in _PARAMETER_DIRECTIONS:
                return {}, ToolResult.error(
                    "VALIDATION_ERROR",
                    f"Invalid direction '{direction}'. Valid: "
                    f"{list(_PARAMETER_DIRECTIONS)}",
                )
            values["direction"] = direction
        try:
            if "min_value" in params:
                values["min_value"] = _parse_decimal(params, "min_value")
            if "max_value" in params:
                values["max_value"] = _parse_decimal(params, "max_value")
        except ValidationError as exc:
            return {}, ToolResult.error("VALIDATION_ERROR", str(exc))
        if "ordering" in params:
            try:
                values["ordering"] = int(params["ordering"])
            except (TypeError, ValueError):
                return {}, ToolResult.error(
                    "VALIDATION_ERROR", "'ordering' must be an integer."
                )
        return values, None

    def _handle_parameter_create(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Add one structured parameter to the ICD's live contract revision."""
        icd_id = require_uuid(params, "id")
        try:
            name = require_param(params, "name")
        except ValueError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        values, error = self._parameter_values(params)
        if error is not None:
            return error
        try:
            parameter = create_icd_parameter(
                IcdParameterCreateDTO(
                    icd_id=icd_id,
                    name=str(name),
                    unit=values.get("unit", ""),
                    data_type=values.get("data_type", "other"),
                    direction=values.get("direction", "input"),
                    description=values.get("description", ""),
                    min_value=values.get("min_value"),
                    max_value=values.get("max_value"),
                    nominal_value=values.get("nominal_value", ""),
                    tolerance=values.get("tolerance", ""),
                    ordering=values.get("ordering", 0),
                ),
                tenant_id=auth_context.tenant_id,
            )
        except Icd.DoesNotExist:
            return ToolResult.error("NOT_FOUND", f"ICD {icd_id} not found.")
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        write_mcp_audit(
            ctx=auth_context,
            operation="create",
            entity_type="IcdParameter",
            entity_id=parameter.id,
            tool_name="icd.parameter_create",
            api_key=api_key,
            details={"icd_id": str(icd_id)},
        )
        return ToolResult.ok({"parameter": _parameter_to_dict(parameter)})

    def _handle_parameter_update(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Update one structured parameter; omitted fields keep their value."""
        icd_id = require_uuid(params, "id")
        parameter_id = require_uuid(params, "parameter_id")
        values, error = self._parameter_values(params)
        if error is not None:
            return error
        fields = {
            field: values[field] for field in _PARAMETER_FIELDS if field in values
        }
        if not fields:
            return ToolResult.error(
                "VALIDATION_ERROR",
                "No updatable field supplied; name at least one of "
                f"{list(_PARAMETER_FIELDS)}.",
            )
        try:
            _ensure_parameter_on_icd(icd_id, parameter_id, auth_context.tenant_id)
            parameter = update_icd_parameter(
                parameter_id,
                IcdParameterUpdateDTO(**fields),
                tenant_id=auth_context.tenant_id,
            )
        except IcdParameterNotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        write_mcp_audit(
            ctx=auth_context,
            operation="update",
            entity_type="IcdParameter",
            entity_id=parameter_id,
            tool_name="icd.parameter_update",
            api_key=api_key,
            details={"icd_id": str(icd_id), "fields": sorted(fields)},
        )
        return ToolResult.ok({"parameter": _parameter_to_dict(parameter)})

    def _handle_parameter_delete(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """Delete one structured parameter of an ICD."""
        icd_id = require_uuid(params, "id")
        parameter_id = require_uuid(params, "parameter_id")
        try:
            _ensure_parameter_on_icd(icd_id, parameter_id, auth_context.tenant_id)
            delete_icd_parameter(parameter_id, tenant_id=auth_context.tenant_id)
        except IcdParameterNotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except (ValueError, ValidationError) as exc:
            return validation_error(exc)
        write_mcp_audit(
            ctx=auth_context,
            operation="delete",
            entity_type="IcdParameter",
            entity_id=parameter_id,
            tool_name="icd.parameter_delete",
            api_key=api_key,
            details={"icd_id": str(icd_id)},
        )
        return ToolResult.ok(
            {"id": str(parameter_id), "icd_id": str(icd_id), "deleted": True}
        )


__all__ = ["IcdToolGroup"]
