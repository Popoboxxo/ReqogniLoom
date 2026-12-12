"""Generic MCP Tool Group for standard CRUD entities."""
import inspect
import logging
import re
import uuid
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from application.artifact_attribute_gateway import artifact_system_fields
from application.artifact_fields_update import assert_artifact_not_outdated
from application.base import NotFoundError, ValidationError
from auth_tenancy.context import AuthContext
from django.db.models import QuerySet
from mcp_server.tools.base import (
    BaseToolGroup,
    ToolResult,
    parse_pagination,
    reject_unknown_params,
    require_uuid,
    resolve_engine_status,
    resolve_status_map,
    soft_delete_reason,
    soft_delete_reason_properties,
    validate_artifact_write,
)
from mcp_server.tools.system_fields import (
    SYSTEM_FIELD_NAMES,
    apply_system_fields,
    schema_for,
    system_field_values,
    system_fields_enabled,
)
from workflow.state_reader import STATUS_TRACKED_ITEM_TYPES

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# inputSchema introspection (#345 Finding 1)
#
# The create/update schemas used to advertise only ``workspace_id`` / ``id``
# with ``additionalProperties: true``, while the wrapped service required up
# to three more fields — a client that trusted the schema got a 400. Deriving
# the schema from the service signature keeps it honest by construction: it
# cannot drift when a service adds, renames or defaults a parameter.
# ---------------------------------------------------------------------------

_JSON_TYPE_BY_NAME: dict[str, str] = {
    "str": "string",
    "uuid": "string",
    "datetime": "string",
    "date": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "list": "array",
    "sequence": "array",
    "dict": "object",
    "mapping": "object",
}

_OPTIONAL_RE = re.compile(r"^(?:typing\.)?Optional\[(.+)\]$")

# Enumerated free-form fields whose accepted values live in the model's
# TextChoices — resolved from the model so the schema cannot drift. ``status``
# is deliberately absent from the *update* schema (it is workflow-managed,
# see ``_fields_from_signature``'s update-name guard and ``_handle_update``),
# but it IS advertised for entities below on `{prefix}.create` (#374): the
# service accepts an initial ``status`` there, so the enum values are useful
# to document up front instead of leaving clients to guess.
_ENUM_FIELDS_BY_PREFIX: dict[str, dict[str, str]] = {
    "risk": {
        "probability": "Probability",
        "impact": "Impact",
        "category": "Category",
        # #1707: ``severity`` is a writable enum now, so the generated
        # ``risk.create``/``risk.update`` schemas must advertise the values
        # instead of leaving clients to guess.
        "severity": "Severity",
    },
    "issue": {"severity": "Severity", "category": "Category"},
}


# ---------------------------------------------------------------------------
# Per-prefix descriptions (R2A-004)
#
# A bare ``"Delete a {prefix} entity (write)."`` template produces broken
# English ("Delete a adr entity"), says nothing about what the entity *is*, and
# mislabeled ``delete`` as a hard delete: the five services actually soft-delete
# through ``workflow.services.outdate()``. The table below supplies a label,
# a plural and a one-clause semantic gloss per entity; the sentences are built
# with "the <label>" so they stay grammatical for every prefix. Every generated
# description is >= 40 characters and carries the lifecycle semantics.
# ---------------------------------------------------------------------------
_ENTITY_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "adr": {
        "label": "ADR",
        "plural": "ADRs",
        "meaning": "architectural decision record",
    },
    "risk": {
        "label": "Risk",
        "plural": "Risks",
        "meaning": "project risk register entry",
    },
    "issue": {
        "label": "Issue",
        "plural": "Issues",
        "meaning": "tracked work item",
    },
    "glossary": {
        "label": "Glossary Term",
        "plural": "Glossary Terms",
        "meaning": "terminology catalogue entry",
    },
    "change_request": {
        "label": "Change Request",
        "plural": "Change Requests",
        "meaning": "change-control record",
    },
    "test_plan": {
        "label": "Test Plan",
        "plural": "Test Plans",
        "meaning": "test strategy object",
    },
}


def _indefinite_article(word: str) -> str:
    """Return ``"a"``/``"an"`` for *word*'s first letter (grammar ratchet)."""
    return "an" if word[:1].lower() in "aeiou" else "a"


def _entity_description(prefix: str, action: str) -> str:
    """Return a grammatical, meaningful description for a generic tool.

    Falls back to a title-cased prefix for an entity added without a table
    entry, so a new generic group can never emit the old placeholder text.
    """
    info = _ENTITY_DESCRIPTIONS.get(prefix, {})
    label = info.get("label", prefix.replace("_", " ").title())
    plural = info.get("plural", f"{label}s")
    meaning = info.get("meaning", f"{label.lower()} entity")
    if action == "fetch":
        return (
            f"Fetch a single {label} by UUID (read-only). The {label} is "
            f"{_indefinite_article(meaning)} {meaning}; use {prefix}.query to "
            "discover IDs first."
        )
    if action == "create":
        return (
            f"Create a new {label} (write). Pass workspace_id plus the "
            f"{meaning} fields flat at the top level of params — this tool "
            "does NOT take a nested `data` object."
        )
    if action == "update":
        return (
            f"Update the {label} (write). Only the fields you send are changed; "
            "they are passed flat at the top level of `params` — this tool "
            "does NOT take a nested `data` object. `status` is workflow-managed: "
            f"use {prefix}.outdate / {prefix}.reactivate or the REST workflow "
            "transitions endpoint instead."
        )
    if action == "delete":
        return (
            f"Soft-delete the {label} through its backing service (write). "
            "The row is retained and marked outdated by the workflow engine "
            "(it is not removed); trace links and audit history are preserved. "
            f"It is hidden from default {prefix}.query results — use "
            f"include_outdated=true to find it and {prefix}.reactivate to "
            f"restore it. This is the id-only legacy alias: use "
            f"{prefix}.outdate to supply a change_reason (that tool also "
            "enforces the preset's change-reason gate)."
        )
    if action == "outdate":
        return (
            f"Soft-delete the {label} through the workflow engine's outdate "
            f"escape hatch (write). The record stays visible to {prefix}.query "
            f"with include_outdated=true and can be restored via {prefix}.reactivate."
        )
    if action == "reactivate":
        return (
            f"Restore an outdated {label} to its previous workflow state (write). "
            f"This reverses the soft-delete performed by {prefix}.outdate; a "
            "hard-deleted record cannot be restored."
        )
    if action == "list":
        return (
            f"List {plural} in a workspace (read-only). Supports status/search "
            "filters and pagination; set include_outdated to include soft-deleted "
            f"{plural}."
        )
    raise ValueError(f"Unknown generic tool action: {action}")


def _annotation_text(annotation: Any) -> str:
    """Return an annotation as source-like text.

    All wrapped services use ``from __future__ import annotations``, so
    ``inspect.signature`` hands back strings; real objects are still handled
    for services that do not.
    """
    if annotation is inspect.Parameter.empty:
        return ""
    if isinstance(annotation, str):
        return annotation
    return getattr(annotation, "__name__", None) or str(annotation)


def _json_type_from_annotation(annotation: Any) -> str | None:
    """Map a parameter annotation to a JSON Schema type, or None if unknown."""
    text = _annotation_text(annotation).strip()
    if not text:
        return None
    match = _OPTIONAL_RE.match(text)
    if match:
        text = match.group(1).strip()
    # "str | None" / "UUID | str"
    if "|" in text:
        parts = [p.strip() for p in text.split("|") if p.strip() not in ("None", "NoneType")]
        if len(parts) != 1:
            return None
        text = parts[0]
    base = text.split("[", 1)[0].strip().rsplit(".", 1)[-1]
    return _JSON_TYPE_BY_NAME.get(base.lower())


def _enum_values(prefix: str, field: str) -> list[str] | None:
    """Return the model's TextChoices values for a known enum field."""
    choices_attr = _ENUM_FIELDS_BY_PREFIX.get(prefix, {}).get(field)
    if choices_attr is None:
        return None
    try:
        from application import models as application_models

        model = getattr(application_models, prefix.capitalize())
        return list(getattr(model, choices_attr).values)
    except Exception:  # noqa: BLE001 — defensive  # pragma: no cover - never break tools/list
        return None


def _fields_from_signature(
    method: Callable[..., Any], *, prefix: str, skip: frozenset[str]
) -> tuple[dict[str, Any], list[str], bool]:
    """Derive (properties, required, accepts_extra) from a service method.

    ``ctx``/``self`` are injected by the tool group, never sent by the client.
    A parameter without a default is required; a scalar default is published
    as the JSON Schema ``default`` so callers can see e.g. that
    ``issue.create``'s ``severity`` falls back to "medium".
    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    accepts_extra = False

    for name, param in inspect.signature(method).parameters.items():
        if name in ("self", "ctx") or name in skip:
            continue
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            accepts_extra = True
            continue
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            continue
        # `status` is workflow-managed and rejected by `_handle_update`;
        # never advertise it as an updatable field.
        if name == "status" and "update" in getattr(method, "__name__", ""):
            continue

        field: dict[str, Any] = {}
        json_type = _json_type_from_annotation(param.annotation)
        if json_type is not None:
            field["type"] = json_type

        enum_values = _enum_values(prefix, name)
        if enum_values:
            field["enum"] = enum_values

        is_required = param.default is inspect.Parameter.empty
        if is_required:
            required.append(name)
            field["description"] = f"Required. '{name}' as validated by the {prefix} service."
        else:
            field["description"] = f"Optional. '{name}' as accepted by the {prefix} service."
            if isinstance(param.default, (str, int, float, bool)):
                field["default"] = param.default

        properties[name] = field

    return properties, required, accepts_extra


def _resolve_method(service: Any, prefix: str, action: str) -> Callable[..., Any]:
    """Resolve a service's create/update/delete method.

    Services expose either an entity-specific method (AdrService.create_adr,
    IssueService.delete_issue, ...) or a generic one (GlossaryService.create).
    """
    method = getattr(service, f"{action}_{prefix}", None) or getattr(service, action, None)
    if method is None:
        raise AttributeError(
            f"{service.__class__.__name__} exposes neither '{action}_{prefix}' nor '{action}'"
        )
    return method


def _resolve_id_param(method: Callable[..., Any]) -> str:
    """Find the required, non-``ctx`` parameter an update/delete method
    expects for the entity ID (e.g. ``adr_id``, ``term_id``)."""
    for name, param in inspect.signature(method).parameters.items():
        if name in ("self", "ctx") or param.default is not inspect.Parameter.empty:
            continue
        return name
    raise TypeError(f"Could not resolve ID parameter for {method!r}")


def _resolve_list_method(service: Any, prefix: str) -> Callable[..., Any]:
    """Resolve a service's list method for ``{prefix}.query``.

    Services expose the entity list under differing names: plural
    entity-specific (``list_adrs``, ``list_risks``, ``list_issues``),
    workspace-scoped generic (``GlossaryService.list_by_workspace``), or a
    bare generic ``list``. Tried in that order.
    """
    for candidate in (f"list_{prefix}s", f"list_{prefix}", "list_by_workspace", "list"):
        method = getattr(service, candidate, None)
        if method is not None:
            return method
    raise AttributeError(
        f"{service.__class__.__name__} exposes no recognizable list method for prefix '{prefix}'"
    )


class GenericCrudToolGroup(BaseToolGroup):
    """Generic tool group for standard CRUD operations."""

    def __init__(self, prefix: str, service_class: Any, item_type: str | None = None):
        self.prefix = prefix
        self._service = service_class()
        # Workflow item_type string (e.g. "Adr", "GlossaryTerm") passed to
        # workflow.services.outdate()/reactivate() — PascalCase, distinct
        # from the lowercase `prefix` used for tool-name routing. Defaults
        # to prefix.capitalize() (works for adr/risk/issue); entities whose
        # workflow item_type doesn't match their prefix 1:1 (e.g. glossary
        # -> "GlossaryTerm") must pass it explicitly at registration.
        self._item_type = item_type or prefix.capitalize()
        # Resolved once so the handlers below don't need per-entity branching.
        self._read_method = _resolve_method(self._service, prefix, "get")
        self._create_method = _resolve_method(self._service, prefix, "create")
        self._update_method = _resolve_method(self._service, prefix, "update")
        self._delete_method = _resolve_method(self._service, prefix, "delete")
        self._list_method = _resolve_list_method(self._service, prefix)
        self._read_id_param = _resolve_id_param(self._read_method)
        self._update_id_param = _resolve_id_param(self._update_method)
        self._delete_id_param = _resolve_id_param(self._delete_method)
        # Dynamically define the TOOL_MAP for this instance
        self._TOOL_MAP = {
            f"{prefix}.read": "_handle_read",
            f"{prefix}.create": "_handle_create",
            f"{prefix}.update": "_handle_update",
            f"{prefix}.delete": "_handle_delete",
            f"{prefix}.outdate": "_handle_outdate",
            f"{prefix}.reactivate": "_handle_reactivate",
            f"{prefix}.query": "_handle_query",
        }
        # #345 Finding 1: create/update schemas are derived from the wrapped
        # service signature so `tools/list` states the real contract.
        create_props, create_required, create_extra = _fields_from_signature(
            self._create_method, prefix=prefix, skip=frozenset({"workspace_id"})
        )
        update_props, update_required, update_extra = _fields_from_signature(
            self._update_method, prefix=prefix, skip=frozenset({self._update_id_param})
        )
        # `workspace_id` / `id` are consumed by the handlers themselves, so
        # they are declared here rather than taken from the signature.
        create_props = {
            "workspace_id": {
                "type": "string",
                "description": "Required. UUID of the target workspace.",
            },
            **create_props,
        }
        create_required = ["workspace_id"] + create_required
        update_props = {
            "id": {
                "type": "string",
                "description": f"Required. UUID of the {prefix} entity.",
            },
            **update_props,
        }
        update_required = ["id"] + update_required

        # Attribut v3 WS2 (#936): advertise the Artifact-level system fields for
        # the item types whose transports carry them, so a client sees them up
        # front and the handler can persist them. ADR-006: the same fragment
        # also carries the item type's own carrier fields (``deciders`` for Adr,
        # ``assignee`` for Issue), resolved per item type — an item type must
        # not advertise a field its definition does not declare.
        self._system_fields_enabled = system_fields_enabled(self._item_type)
        if self._system_fields_on:
            field_schema = schema_for(self._item_type)
            create_props.update(field_schema)
            update_props.update(field_schema)

        # Instance-level JSON schemas (prefix is only known at construction).
        self._TOOL_SCHEMAS = [
            {
                "name": f"{prefix}.read",
                "description": _entity_description(prefix, "fetch"),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": f"UUID of the {prefix} entity."},
                    },
                    "required": ["id"],
                },
            },
            {
                "name": f"{prefix}.create",
                "description": _entity_description(prefix, "create"),
                "inputSchema": {
                    "type": "object",
                    "properties": create_props,
                    "required": create_required,
                    "additionalProperties": create_extra,
                },
            },
            {
                "name": f"{prefix}.update",
                "description": _entity_description(prefix, "update"),
                "inputSchema": {
                    "type": "object",
                    "properties": update_props,
                    "required": update_required,
                    "additionalProperties": update_extra,
                },
            },
            {
                "name": f"{prefix}.delete",
                "description": _entity_description(prefix, "delete"),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": f"UUID of the {prefix} entity."},
                    },
                    "required": ["id"],
                },
            },
            {
                "name": f"{prefix}.outdate",
                "description": _entity_description(prefix, "outdate"),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": f"UUID of the {prefix} entity."},
                        **soft_delete_reason_properties(),
                    },
                    "required": ["id"],
                },
            },
            {
                "name": f"{prefix}.reactivate",
                "description": _entity_description(prefix, "reactivate"),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": f"UUID of the {prefix} entity."},
                    },
                    "required": ["id"],
                },
            },
            {
                "name": f"{prefix}.query",
                "description": _entity_description(prefix, "list"),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace_id": {
                            "type": "string",
                            "description": "UUID of the target workspace.",
                        },
                        "include_outdated": {
                            "type": "boolean",
                            "description": "If true, include outdated (soft-deleted) entities. Defaults to false.",
                        },
                        "uid": {
                            "type": "string",
                            "description": (
                                "Optional local readable identifier (e.g. "
                                "'ADR-004'). When supplied, only the entity "
                                "carrying this uid is returned (#1147). "
                                "Entities without a uid column (glossary, "
                                "change_request) match nothing."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": "Only rows in this workflow state (or 'outdated').",
                        },
                        "search": {
                            "type": "string",
                            "description": "Case-insensitive match on title, description or uid.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Page size (default 50, max 500).",
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Rows to skip (default 0).",
                        },
                    },
                    "required": ["workspace_id"],
                },
            },
        ]

        # #2233: ``adr.supersede`` is the one ADR capability the generic CRUD
        # map cannot express — the generic ``transitions`` route has no
        # ``superseded_by_id`` parameter, so REQ-L3-ADR-005 was unreachable
        # from MCP. It is declared here (not in a second group) because the
        # ``adr`` prefix already owns the ADR lifecycle.
        if prefix == "adr":
            self._TOOL_MAP[f"{prefix}.supersede"] = "_handle_supersede"
            self._TOOL_SCHEMAS.append(
                {
                    "name": f"{prefix}.supersede",
                    "description": (
                        "Mark an ADR as superseded and record its successor "
                        "(write, audited). Delegates to AdrService."
                        "transition_status, so the workspace's own workflow "
                        "gates (role, change_reason, signature) still apply; a "
                        "'decides' TraceLink records which decision replaced "
                        "it. A stale expected_version is refused with CONFLICT."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "UUID of the ADR to supersede.",
                            },
                            "superseded_by_id": {
                                "type": "string",
                                "description": "Required. UUID of the successor ADR.",
                            },
                            "change_reason": {
                                "type": "string",
                                "description": (
                                    "Reason recorded on the transition; required "
                                    "when the workspace preset demands one."
                                ),
                            },
                            "credential": {
                                "type": "string",
                                "description": (
                                    "Password/TOTP token for a signature-gated "
                                    "transition."
                                ),
                            },
                            "expected_version": {
                                "type": "integer",
                                "description": (
                                    "Last-seen workflow version. A stale value "
                                    "is refused with CONFLICT."
                                ),
                            },
                        },
                        "required": ["id", "superseded_by_id"],
                    },
                }
            )
    
    @staticmethod
    def _jsonify(value: Any) -> Any:
        """Coerce a single value into a JSON-serializable form.

        UUID/datetime/date/Decimal are not JSON-serializable by ``json.dumps``
        and would crash the MCP response encoder (e.g. ``Issue.due_date``).
        """
        if isinstance(value, uuid.UUID):
            return str(value)
        # datetime is a subclass of date; check it first for full ISO precision.
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        return value

    def _to_dict(
        self, obj: Any, *, status_map: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Convert object to dict dynamically.

        ``status`` (present for Adr/Risk/Issue/ChangeRequest; absent for
        GlossaryTerm, which has no ``status`` column at all -- see
        ``lifecycle_status``) is resolved from the workflow-engine seam
        instead of the ORM row's own column -- Datenmodell-Konsolidierung
        Phase 1, mirrors
        ``rest_api.mixins.workflow_state.WorkflowStateSerializerMixin``.

        Task 12: the ``status`` column is dropped from Adr/Risk/Issue/
        ChangeRequest, so ``obj.__dict__`` (Django only populates it with
        real fields) no longer carries a ``"status"`` key for them either --
        detecting "does this item_type have a status concept" via ``"status"
        in data`` would now silently and permanently omit the key from every
        response for these four types instead of resolving it, since the key
        would never be there to trigger the branch. Checking membership in
        ``STATUS_TRACKED_ITEM_TYPES`` instead keeps the behaviour independent
        of what columns still happen to exist on the model.
        """
        if hasattr(obj, "__dict__"):
            data = {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
            # Coerce non-JSON-serializable values (UUID/datetime/date/Decimal).
            data = {k: self._jsonify(v) for k, v in data.items()}
            if self._item_type in STATUS_TRACKED_ITEM_TYPES:
                data["status"] = resolve_engine_status(
                    self._item_type,
                    getattr(obj, "id", None),
                    status_map=status_map,
                )
            # REQ-L2-AS-037 / Epic #934 WS1: ``custom_fields`` lives on the
            # backing Artifact, not on the entity model, so building the dict
            # from ``obj.__dict__`` made every extended attribute written via
            # this tool group unreadable (spec section 9). Mirror
            # ``rest_api.views._artifact_custom_fields``: prefer a DTO's own
            # ``custom_fields`` field, else the backing Artifact's map.
            custom_fields = getattr(obj, "custom_fields", None)
            if not isinstance(custom_fields, dict):
                artifact = getattr(obj, "artifact", None)
                custom_fields = getattr(artifact, "custom_fields", None)
            if isinstance(custom_fields, dict):
                data["custom_fields"] = self._jsonify(custom_fields)
            # #2009: ``affected_item_ids`` is a relation, not a model column,
            # so it is never part of ``obj.__dict__``. Without this the MCP
            # change_request.read/create/update responses silently dropped the
            # impact set even though the REST serializer now returns it.
            # Stored ``item_id`` values are Artifact UUIDs (the same ids the
            # service accepts on write, alongside entity ids).
            if hasattr(obj, "affected_items"):
                data["affected_item_ids"] = [
                    str(item_id)
                    for item_id in obj.affected_items.order_by("created_at").values_list(
                        "item_id", flat=True
                    )
                ]
            # Attribut v3 WS2 (#936): Artifact-level system fields in actor wire
            # form, mirroring the REST DTO builders.
            if self._system_fields_on:
                data.update(artifact_system_fields(obj))
            return data
        return {"id": str(getattr(obj, "id", ""))}

    @property
    def _system_fields_on(self) -> bool:
        """Whether this group carries the Artifact-level system fields.

        ``getattr`` guarded because unit tests build a group via ``__new__`` and
        set attributes by hand, bypassing ``__init__``.
        """
        return bool(getattr(self, "_system_fields_enabled", False))

    def _system_field_values(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return the Artifact-level system-field values present in *params*.

        Empty for item types whose transports do not carry them, so ``Risk``'s
        legacy free-text ``owner`` keeps flowing to ``RiskService`` unchanged.
        """
        if not self._system_fields_on:
            return {}
        return system_field_values(params)

    def _schema_required_names(self, tool_name: str) -> list[str]:
        """Return the ``required`` names from *tool_name*'s inputSchema.

        Mirrors :meth:`schema_param_names` (which returns the property names).
        A group built without ``__init__`` publishes no schemas, so it has no
        required names and callers fall back to a signature-free message.
        """
        try:
            schemas = self.get_tool_schemas()
        except RuntimeError:
            return []
        for schema in schemas:
            if schema.get("name") == tool_name:
                return list(schema.get("inputSchema", {}).get("required", []))
        return []

    def _type_error_validation_message(
        self, tool_name: str, params: dict[str, Any]
    ) -> str:
        """Build a client-safe validation message for a service ``TypeError``.

        A ``TypeError`` from the wrapped service means a required field was
        omitted or an undeclared one was forwarded. Name the offending field(s)
        from the published schema rather than echoing ``str(exc)``, which leaks
        the Python call signature (``AdrService.create_adr() missing 1 required
        positional argument: 'description'`` — issue #1995). When no field can
        be derived from the schema, return a stable generic message; the
        exception itself is logged server-side by the caller.
        """
        required = self._schema_required_names(tool_name)
        missing = [name for name in required if name not in params]
        if missing:
            return f"Missing required field(s) for {tool_name}: {', '.join(missing)}."
        allowed = self.schema_param_names(tool_name)
        if allowed:
            invalid = sorted(k for k in params if k not in allowed)
            if invalid:
                return f"Invalid field(s) for {tool_name}: {', '.join(invalid)}."
        return f"Missing or invalid field for {tool_name}; check the tool's inputSchema."

    def _handle_read(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.read")
        if self._system_fields_on:
            # ADR-006 system fields (e.g. goal_id) are transported through the
            # read tools by the identity/carrier-field contracts. They are not
            # part of the service method signature, so add them to the strict
            # allowlist explicitly — previously unknown params were ignored.
            allowed = list(dict.fromkeys([*allowed, *SYSTEM_FIELD_NAMES, "goal_id"]))
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.read")
        obj_id = require_uuid(params, "id")
        try:
            obj = self._read_method(ctx=auth_context, **{self._read_id_param: obj_id})
            return ToolResult.ok({"data": self._to_dict(obj)})
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))

    def _handle_create(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.create")
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.create")
        workspace_id = require_uuid(params, "workspace_id")
        split_names = SYSTEM_FIELD_NAMES if self._system_fields_on else ()
        kwargs = {
            k: v
            for k, v in params.items()
            if k not in ("workspace_id", *split_names)
        }
        system_values = self._system_field_values(params)
        # Ledger gap #1 / issue #881: the same central gate the REST ViewSets
        # already run (mirrors AdrViewSet.create et al.).
        definition_error = validate_artifact_write(
            auth_context, self._item_type, workspace_id, dict(params), None
        )
        if definition_error is not None:
            return definition_error
        try:
            obj = self._create_method(ctx=auth_context, workspace_id=workspace_id, **kwargs)
            try:
                apply_system_fields(self._item_type, obj, system_values, auth_context)
            except ValidationError as exc:
                return ToolResult.error("VALIDATION_ERROR", str(exc))
            except NotFoundError as exc:
                return ToolResult.error("NOT_FOUND", str(exc))
            return ToolResult.ok({"data": self._to_dict(obj)})
        except TypeError as exc:
            # #268: a required field missing from `params` (e.g. `description`
            # for Adr, `probability`/`impact` for Risk) surfaces here as a
            # Python TypeError from the service call's missing positional
            # argument. Left uncaught, that used to fall through to the bare
            # `except Exception` below as an opaque INTERNAL_ERROR (HTTP 500)
            # instead of an actionable client-facing validation error —
            # mirrors the TypeError handling in `_handle_update` (#83 Bug 1).
            # #1995: name the field from the published schema instead of
            # echoing str(exc), which leaks the Python call signature to the
            # client. The original exception is kept in the server-side log.
            logger.warning("%s.create service TypeError: %s", self.prefix, exc)
            return ToolResult.error(
                "VALIDATION_ERROR",
                self._type_error_validation_message(f"{self.prefix}.create", params),
            )

    def _handle_update(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        # `status` is allowed through the strict check so the explicit
        # workflow-managed error below keeps its actionable message.
        allowed = self.schema_param_names(f"{self.prefix}.update")
        if allowed:
            reject_unknown_params(
                params, [*allowed, "status"], f"{self.prefix}.update"
            )
        obj_id = require_uuid(params, "id")
        split_names = SYSTEM_FIELD_NAMES if self._system_fields_on else ()
        kwargs = {
            k: v
            for k, v in params.items()
            if k not in ("id", *split_names)
        }
        system_values = self._system_field_values(params)
        # #83 Bug 2: `status` is a workflow-managed field for every entity
        # this generic group serves (Adr, Risk, Issue, GlossaryTerm, ...) —
        # it can only move through `{prefix}.outdate` / `{prefix}.reactivate`
        # (soft-delete/restore) or the REST workflow `transitions/` endpoint
        # (WorkflowEngine-gated), mirroring the REST PATCH rejection in
        # WorkflowTransitionsMixin._validate_patch_payload (QA-123). Unlike the
        # REST guard — which since #263 tolerates an unchanged status echo
        # because the UI resends the whole form — this one rejects `status`
        # outright: MCP callers pass explicit kwargs, so there is no
        # whole-object echo to accommodate here. Forwarding
        # it here used to hit the update method's missing parameter and
        # surface as an opaque "INTERNAL_ERROR: ...got an unexpected keyword
        # argument 'status'" instead of an actionable message.
        if "status" in kwargs:
            return ToolResult.error(
                "VALIDATION_ERROR",
                f"'status' cannot be changed via {self.prefix}.update; use "
                f"{self.prefix}.outdate / {self.prefix}.reactivate for "
                "lifecycle changes, or the REST workflow transitions "
                "endpoint (POST /api/v1/<entity>/{id}/transitions/) for a "
                "state-machine-gated status change.",
            )
        try:
            # Ledger gap #1 / issue #881: same central gate as REST's PATCH
            # path (WorkflowTransitionsMixin._validate_patch_payload). The
            # workspace id is resolved via the same lookup ``_handle_outdate``
            # uses, so a failing lookup here surfaces through the existing
            # bare ``except Exception`` below exactly as it did before this
            # validation call was added.
            workspace_id = self._resolve_workspace_id(obj_id=obj_id, auth_context=auth_context)
            # #2019: a soft-deleted (outdated) artifact must not be changed
            # through this generic MCP path either. Use the same shared guard
            # the REST/bulk seam runs, before the typed service can bump the
            # entity version. This covers every entity served by this group
            # (Adr, Risk, Issue, GlossaryTerm, ChangeRequest) — no ADR-only
            # special case.
            try:
                assert_artifact_not_outdated(
                    self._resolve_artifact_id(obj_id=obj_id, auth_context=auth_context)
                )
            except ValidationError as exc:
                return ToolResult.error("VALIDATION_ERROR", str(exc))
            # Attribut v3 WS2 (#936): owner/reporter/priority are Artifact-level
            # and never reach the wrapped update method, but the definition gate
            # must see them so an unresolvable actor is rejected before the call.
            definition_error = validate_artifact_write(
                auth_context,
                self._item_type,
                workspace_id,
                {**kwargs, **system_values},
                {"__exists__": True},
            )
            if definition_error is not None:
                return definition_error
            obj = self._update_method(ctx=auth_context, **{self._update_id_param: obj_id}, **kwargs)
            try:
                apply_system_fields(self._item_type, obj, system_values, auth_context)
            except ValidationError as exc:
                return ToolResult.error("VALIDATION_ERROR", str(exc))
            except NotFoundError as exc:
                return ToolResult.error("NOT_FOUND", str(exc))
            return ToolResult.ok({"data": self._to_dict(obj)})
        except TypeError as exc:
            # Any other unexpected/misnamed field: surface a clear, actionable
            # message instead of letting it fall through to a bare
            # INTERNAL_ERROR (#83 Bug 1 root cause pattern).
            # #1995: derive the offending field from the published schema,
            # never from the raw Python TypeError text (call-signature leak).
            logger.warning("%s.update service TypeError: %s", self.prefix, exc)
            return ToolResult.error(
                "VALIDATION_ERROR",
                self._type_error_validation_message(f"{self.prefix}.update", params),
            )

    def _handle_delete(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.delete")
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.delete")
        obj_id = require_uuid(params, "id")
        # Domain errors (NotFound/Validation/OptimisticLock/Integrity) are
        # mapped centrally by BaseToolGroup.execute_tool (#1663, N2-N4).
        self._delete_method(ctx=auth_context, **{self._delete_id_param: obj_id})
        # These services soft-delete via workflow.services.outdate() (Phase 4
        # D-3, GH-443/GH-484): the row is kept and flagged outdated. Keep the
        # historic ``status: "deleted"`` value for backward compatibility and
        # add ``mode: "soft"`` to disclose the real, reversible semantics (#1983).
        return ToolResult.ok({"status": "deleted", "mode": "soft"})

    def _resolve_workspace_id(self, *, obj_id: uuid.UUID, auth_context: AuthContext) -> uuid.UUID:
        """Fetch the entity and read its ``workspace_id`` — the same
        resolution the entity services use internally before calling
        ``workflow.services.outdate()`` (e.g. ``AdrService.delete_adr``).
        """
        obj = self._read_method(ctx=auth_context, **{self._read_id_param: obj_id})
        return obj.workspace_id

    def _resolve_artifact_id(
        self, *, obj_id: uuid.UUID, auth_context: AuthContext
    ) -> uuid.UUID | None:
        """Return the entity's backing ``Artifact`` id, or ``None`` for a
        legacy unbacked row. Used by the shared outdated guard in
        :meth:`_handle_update` (#2019).
        """
        obj = self._read_method(ctx=auth_context, **{self._read_id_param: obj_id})
        return getattr(obj, "artifact_id", None)

    def _handle_outdate(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.outdate")
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.outdate")
        obj_id = require_uuid(params, "id")
        reason = soft_delete_reason(params)

        workspace_id = self._resolve_workspace_id(obj_id=obj_id, auth_context=auth_context)
        # Preset gate: the five wrapped services' deletes do not consult the
        # workspace's change_reason policy, so the MCP surface enforces it here
        # rather than let a mandated reason go unrecorded (§7.2 of
        # docs/api/MCP-SURFACE.md).
        from application.preset_policy_service import get_preset_policy_service

        if not reason and get_preset_policy_service().is_change_reason_required(
            str(workspace_id)
        ):
            return ToolResult.error(
                "VALIDATION_ERROR", "change_reason is required by preset policy."
            )
        # Domain errors are mapped centrally by BaseToolGroup.execute_tool. The
        # service's ``delete_*`` is the documented path (P1.10): it enforces the
        # item-level write rule (#1716), records the reason and writes the
        # ``AuditEntry`` — the raw ``workflow.services.outdate`` escape hatch
        # does none of that and ignores its ``reason`` argument since Phase 4.
        self._delete_method(
            ctx=auth_context,
            **{self._delete_id_param: obj_id},
            change_reason=reason,
        )
        return ToolResult.ok({"id": str(obj_id), "status": "outdated"})

    def _handle_reactivate(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.reactivate")
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.reactivate")
        obj_id = require_uuid(params, "id")
        from workflow.services import reactivate

        try:
            workspace_id = self._resolve_workspace_id(obj_id=obj_id, auth_context=auth_context)
            result = reactivate(
                item_id=obj_id,
                item_type=self._item_type,
                workspace_id=workspace_id,
                ctx=auth_context,
            )
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except ValueError as exc:
            return ToolResult.error("INVALID_STATE", str(exc))
        except Exception:
            # #697 (CWE-209): mask the unmapped cause, log it server-side.
            logger.exception("%s.reactivate failed", self.prefix)
            return ToolResult.error("INTERNAL_ERROR", "An internal error occurred.")
        return ToolResult.ok({"id": str(obj_id), "status": result.new_state})

    def _handle_query(self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str) -> ToolResult:
        allowed = self.schema_param_names(f"{self.prefix}.query")
        if allowed:
            reject_unknown_params(params, allowed, f"{self.prefix}.query")
        workspace_id = require_uuid(params, "workspace_id")
        include_outdated = bool(params.get("include_outdated", False))
        status = params.get("status") or None
        search = params.get("search") or None
        limit, offset = parse_pagination(params)
        # #1147 B3: a client-supplied `uid` used to be silently discarded —
        # the handler never read it, so a caller narrowing by local readable
        # identifier got the whole workspace back and could not tell. Apply it
        # as a post-list filter (the wrapped list methods do not accept a uid
        # kwarg). Entities without a uid column simply match nothing, which is
        # the honest result of filtering on an identifier they do not carry.
        uid_filter = params.get("uid")
        if uid_filter is not None:
            uid_filter = str(uid_filter).strip() or None

        list_kwargs: dict[str, Any] = {
            "workspace_id": workspace_id,
            "ctx": auth_context,
            "include_deleted": include_outdated,
        }
        # The five generic services do not share one filter keyword:
        # ChangeRequest uses ``status_filter``; Glossary/Adr/Risk/Issue use
        # ``status``. Deriving the call from the real signature keeps the
        # handler honest without a per-entity branch.
        sig = inspect.signature(self._list_method)
        if status:
            if "status" in sig.parameters:
                list_kwargs["status"] = status
            elif "status_filter" in sig.parameters:
                list_kwargs["status_filter"] = status
        if search and "search" in sig.parameters:
            list_kwargs["search"] = search

        # Domain errors (ValidationError from a bad filter, NotFoundError from a
        # vanished workspace) are mapped centrally by BaseToolGroup.
        rows = self._list_method(**list_kwargs)
        if uid_filter is not None:
            all_rows = [
                r for r in rows if str(getattr(r, "uid", "") or "") == uid_filter
            ]
            total = len(all_rows)
            results = all_rows[offset : offset + limit]
        elif isinstance(rows, QuerySet):
            total = rows.count()
            results = list(rows[offset : offset + limit])
        else:
            total = len(rows)
            results = rows[offset : offset + limit]

        # Batch-resolve status for the whole page in one query instead of
        # one engine lookup per row (N+1 avoidance).
        status_map = resolve_status_map(
            self._item_type, [getattr(r, "id", None) for r in results]
        )
        # #1147 B1: every query response now carries `count` alongside its
        # list key, so an agent can read the size without len()-ing the
        # list. The generic group keeps its canonical key `items`; the
        # entity-specific groups keep their own list keys — the invariant
        # this issue asks for is `count` on every query, not a single
        # shared key name across unrelated handlers.
        return ToolResult.ok({
            "items": [self._to_dict(r, status_map=status_map) for r in results],
            "count": len(results),
            "total_count": total,
            "limit": limit,
            "offset": offset,
        })

    def _handle_supersede(
        self, *, params: dict[str, Any], auth_context: AuthContext, api_key: str
    ) -> ToolResult:
        """adr.supersede — mark an ADR as superseded with a successor link.

        Only registered for the ``adr`` prefix (see ``__init__``). Delegates to
        ``AdrService.transition_status``, the same seam REST's dedicated
        ``/supersede/`` action uses, so the workflow engine stays the sole
        authority for the role / change-reason / signature gates.
        """
        try:
            reject_unknown_params(
                params,
                [
                    "id",
                    "superseded_by_id",
                    "change_reason",
                    "credential",
                    "expected_version",
                ],
                f"{self.prefix}.supersede",
            )
            adr_id = require_uuid(params, "id")
            superseded_by_id = require_uuid(params, "superseded_by_id")
        except ValueError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))

        try:
            item = self._service.transition_status(
                adr_id,
                "Superseded",
                auth_context,
                change_reason=params.get("change_reason") or "",
                superseded_by_id=superseded_by_id,
                credential=params.get("credential") or "",
                expected_version=params.get("expected_version"),
            )
        except ValidationError as exc:
            return ToolResult.error("VALIDATION_ERROR", str(exc))
        except NotFoundError as exc:
            return ToolResult.error("NOT_FOUND", str(exc))
        except Exception as exc:  # noqa: BLE001 — mapped centrally when possible
            from mcp_server.tools.base import map_tool_exception

            mapped = map_tool_exception(exc)
            if mapped is None:
                raise
            code, message = mapped[0], mapped[1]
            return ToolResult.error(code, message)

        return ToolResult.ok({
            "adr": self._to_dict(item),
            "superseded_by_id": str(superseded_by_id),
        })
