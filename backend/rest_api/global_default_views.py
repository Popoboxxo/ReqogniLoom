"""REST endpoints for the Workflow & Permission global-default model.

Implements the contract in
``docs/api/workflow-permissions-global-default.openapi.yaml`` (REQ-178..187):

* Global workflow definitions (tenant-wide, per item_type+preset) — list,
  retrieve, initialize, state/transition CRUD (admin-only).
* Global permission definition (tenant singleton) + guarded enforcement flip.
* Workspace permission definition override + reset-to-default.
* Permission-decision mismatch review log (read-only).

All endpoints reuse the project error envelope (``build_error_response``) and the
same admin gate pattern as :class:`LlmSettingsView` (``ctx.has_role(ROLE_ADMIN)``
resolved tenant-wide).
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from django.utils.dateparse import parse_datetime
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
)
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.workflow_facade import WorkflowFacade, global_graph_payload
from auth_tenancy.models import ROLE_ADMIN, GlobalPermissionDefinition
from auth_tenancy.services.permission_definition import (
    DEFAULT_MISMATCH_WINDOW_DAYS,
    MismatchCountStaleError,
    NoGlobalSourceError,
    PermissionDefinitionService,
    assignable_roles_for_preset,
    permission_catalog_for_preset,
    restore_non_assignable_roles,
)
from auth_tenancy.services.permission_matrix import MatrixValidationError
from rest_api.auth_enforcer import get_auth_context
from rest_api.query_params import parse_page, parse_page_size
from rest_api.serializers import build_error_response, detect_lang

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _require_admin(request: Request):
    """Return ``(ctx, lang)`` or a 403 Response when the caller is not admin."""
    lang = detect_lang(request)
    ctx = get_auth_context(request)
    if not ctx.has_role(ROLE_ADMIN):
        return Response(
            build_error_response(
                "PERMISSION_DENIED",
                lang,
                message="Admin role required.",
            ),
            status=status.HTTP_403_FORBIDDEN,
        )
    return ctx, lang


def _require_workspace_membership(
    ctx: Any, workspace_id: str, lang: str
) -> Response | None:
    """Return a 403 Response unless *ctx* holds an active role in the workspace.

    GitHub #1077. The workspace permission-definition routes resolve the
    workspace straight into
    :meth:`PermissionDefinitionService.get_or_create_workspace`, which
    ``get_or_create``s a row keyed on the ``workspace_id`` from the URL. A
    ``workspace_id`` outside the caller's standing therefore never fails an
    authorization check — it fails the foreign-key constraint, which surfaces
    as an unmapped ``InternalError``, i.e. an HTML 500 that also confirms to a
    prober whether the id exists at all (two disclosure problems in one
    response).

    The guard mirrors the neighbouring ``GET /workspaces/{id}/members/`` route
    (auth_tenancy/rest_workspace_members.py), which answers
    ``403 PERMISSION_DENIED`` from the same
    :meth:`AuthorizationService.active_roles_for` predicate, and reuses the
    canonical envelope so a client sees one error shape (#1081).

    Deliberately NOT the ``_assert_workspace_in_tenant`` 404 convention of
    ``/workspaces/{id}/audit/``: that route's non-disclosure 404 is its own
    documented contract, whereas this route has a long-standing 403-permission
    semantics. What must not leak — that the workspace exists, or that the
    caller is/isn't a member of it — is not leaked by either: both answer a
    single, context-free 403 for every non-member.

    Args:
        ctx: The caller's :class:`AuthContext`.
        workspace_id: The raw ``workspace_id`` URL kwarg.
        lang: Response language for the envelope.

    Returns:
        A 403 ``Response`` when the caller is not a member, else ``None``.
    """
    from auth_tenancy.services.authorization import AuthorizationService

    if not AuthorizationService().active_roles_for(
        user_id=ctx.user_id, workspace_id=UUID(str(workspace_id))
    ):
        return Response(
            build_error_response(
                "PERMISSION_DENIED",
                lang,
                message="You are not a member of this workspace.",
            ),
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


def _validation(lang: str, message: str, *, code: str = "VALIDATION_ERROR") -> Response:
    return Response(
        build_error_response(code, lang, message=message),
        status=status.HTTP_400_BAD_REQUEST,
    )


def _unknown_item_type(item_type: str, lang: str) -> Response | None:
    """R-F2-2: an unknown ``{item_type}`` path segment is a 404, not a 200/400.

    Before Plan F F2-T2 the detail route answered ``200`` with an empty graph
    for any string, so a typo silently looked like an uninitialised workflow
    and ``initialize``/``states`` created permanent orphan rows nothing would
    ever match. The known set is the canonical workflow item-type registry plus
    the tier-driven ``Requirement``.
    """
    from workflow.item_types import KNOWN_WORKFLOW_ITEM_TYPES

    if item_type in KNOWN_WORKFLOW_ITEM_TYPES:
        return None
    return Response(
        build_error_response(
            "NOT_FOUND",
            lang,
            message=f"Unknown workflow item type: {item_type!r}",
        ),
        status=status.HTTP_404_NOT_FOUND,
    )


def _map_workflow_error(exc: Exception, lang: str) -> Response:
    """Map a workflow-definition error to a precise HTTP status."""
    from workflow.services import (
        OrphanedStateError,
        StateReferencedError,
        WorkflowDefinitionError,
    )

    # CR-09b: a global delete that would strand live items in a non-customized
    # inheriting workspace is a CONFLICT (the admin has to move the items
    # first), not a plain validation error. OrphanedStateError is a subclass of
    # WorkflowDefinitionError, so it MUST be matched here explicitly — without
    # this line the base-class branch below would silently degrade it to a
    # 400 and the client could not distinguish "retry after moving items" from
    # "malformed request". Same mapping the per-workspace edit endpoints use
    # (rest_api/views.py::_edit_error_response).
    if isinstance(exc, (OrphanedStateError, StateReferencedError)):
        return Response(
            build_error_response("CONFLICT", lang, message=str(exc)),
            status=status.HTTP_409_CONFLICT,
        )
    if isinstance(exc, WorkflowDefinitionError):
        msg = str(exc)
        # "already initialized" is a conflict, not a validation error.
        if "already initialized" in msg:
            return Response(
                build_error_response("CONFLICT", lang, message=msg),
                status=status.HTTP_409_CONFLICT,
            )
        return _validation(lang, msg)
    # #697 (CWE-209): an unmapped exception here is a driver/SQL/plumbing
    # failure — its str() must not reach the client. Log it and answer with the
    # canonical localised 500 message instead (same shape as icd_views).
    logger.exception("Unmapped error in a global workflow-definition endpoint")
    return Response(
        build_error_response("INTERNAL_SERVER_ERROR", lang),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


def _serialize_global_graph(
    obj: Any,
    *,
    tenant_id: str,
    item_type: str,
    preset: str,
    propagated: int | None = None,
) -> dict[str, Any]:
    """Serialize a GlobalWorkflowDefinition (or empty graph) — WorkflowGraphGlobal.

    Thin delegation to :func:`application.workflow_facade.global_graph_payload`,
    the single source of the shape shared with the MCP ``workflow_default.*``
    group (P1.8). The output is unchanged byte for byte.
    """
    return global_graph_payload(
        obj,
        tenant_id=tenant_id,
        item_type=item_type,
        preset=preset,
        propagated=propagated,
    )


# ---------------------------------------------------------------------------
# Contract serializers (#1388)
# ---------------------------------------------------------------------------
#
# Contract-only: every handler below hand-builds its response dict (see
# ``_serialize_global_graph`` / ``_serialize_global_permission`` /
# ``_serialize_workspace_permission`` / ``_serialize_mismatch``) and keeps
# doing so. The serializers transcribe those dicts for the generated
# document — nothing here runs on a request path.


class WorkflowTransitionDefinitionSerializer(serializers.Serializer):
    """One transition row of a global workflow graph."""

    from_state = serializers.CharField()
    to_state = serializers.CharField()
    allowed_roles = serializers.ListField(child=serializers.CharField())
    requires_change_reason = serializers.BooleanField()
    signature_gate = serializers.BooleanField()
    change_impact_gate = serializers.BooleanField()
    change_impact_refresh = serializers.BooleanField()
    change_set_freeze = serializers.BooleanField()


class GlobalWorkflowGraphSerializer(serializers.Serializer):
    """A global workflow definition, or the empty graph for an uninitialised one.

    ``states`` stays a free-form list: the stored ``workflow_json`` rows are
    the WorkflowEngine's own state documents, not this module's shape.
    """

    scope = serializers.CharField()
    tenant_id = serializers.CharField()
    item_type = serializers.CharField()
    preset = serializers.CharField()
    initialized = serializers.BooleanField()
    initial_state = serializers.CharField(required=False, allow_null=True)
    states = serializers.ListField(child=serializers.JSONField())
    transitions = WorkflowTransitionDefinitionSerializer(many=True)
    updated_at = serializers.DateTimeField(required=False, allow_null=True)
    #: Per-state metadata (``{state: {"freeze_on_enter": bool}}``) — emitted by
    #: ``global_graph_payload`` on both transports and read by the editor.
    state_meta = serializers.DictField(required=False)
    #: Additive: how many inheriting workspaces the mutation propagated to.
    propagated_workspace_count = serializers.IntegerField(required=False)


class GlobalWorkflowDefinitionListResponseSerializer(serializers.Serializer):
    """``GET /workflow-defaults/``."""

    workflow_defaults = GlobalWorkflowGraphSerializer(many=True)


class GlobalPermissionDefinitionSerializer(serializers.Serializer):
    """Tenant-wide permission matrix (``_serialize_global_permission``).

    ``permission_json`` is the RBAC matrix itself — a nested document owned by
    ``auth_tenancy.services.permission_matrix``, so it stays free-form here.
    """

    tenant_id = serializers.CharField()
    permission_json = serializers.JSONField()
    enforcement_mode = serializers.CharField()
    updated_at = serializers.DateTimeField(required=False, allow_null=True)
    #: Additive on a successful write: how many workspaces were propagated.
    propagated_workspace_count = serializers.IntegerField(required=False)


class GlobalPermissionWriteSerializer(serializers.Serializer):
    """Body of ``PUT``/``PATCH /permission-defaults/``.

    ``permission_json`` is required by the handler (a missing key is a 400).
    ``enforcement_mode`` is deliberately absent: it is not editable here and a
    body carrying it is rejected with ``ENFORCEMENT_MODE_NOT_EDITABLE_HERE``.
    """

    permission_json = serializers.JSONField()


class WorkspacePermissionDefinitionSerializer(serializers.Serializer):
    """One workspace's permission definition (``_serialize_workspace_permission``).

    ``permission_json`` is the preset-truthful catalogue: only the roles the
    workspace's preset can actually assign (#1592). ``assignable_roles`` names
    that role set explicitly so a client does not have to infer it from the
    payload keys.
    """

    workspace_id = serializers.CharField()
    permission_json = serializers.JSONField()
    assignable_roles = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    is_customized = serializers.BooleanField()
    source_global_id = serializers.CharField(required=False, allow_null=True)
    updated_at = serializers.DateTimeField(required=False, allow_null=True)


class WorkspacePermissionWriteSerializer(serializers.Serializer):
    """Body of ``PUT``/``PATCH …/permission-definition/``."""

    permission_json = serializers.JSONField()


class EnforcementStatusSerializer(serializers.Serializer):
    """``GET /permission-defaults/enforcement/`` — phase + shadow readiness."""

    enforcement_mode = serializers.CharField()
    pending_mismatch_count = serializers.IntegerField()
    mismatch_window_days = serializers.IntegerField()
    last_mismatch_at = serializers.DateTimeField(required=False, allow_null=True)
    ready_for_authoritative = serializers.BooleanField()
    advisory_note = serializers.CharField()


class EnforcementFlipRequestSerializer(serializers.Serializer):
    """Body of ``POST /permission-defaults/enforcement/flip/``."""

    enforcement_mode = serializers.ChoiceField(
        choices=[
            GlobalPermissionDefinition.ENFORCEMENT_SHADOW,
            GlobalPermissionDefinition.ENFORCEMENT_AUTHORITATIVE,
        ]
    )
    #: Echo of the count the caller inspected; a stale value answers 409.
    confirm_pending_mismatch_count = serializers.IntegerField(
        required=False, allow_null=True
    )


class WorkflowStateCreateRequestSerializer(serializers.Serializer):
    """Body of ``POST …/workflow-defaults/{item_type}/{preset}/states/``."""

    name = serializers.CharField()


class WorkflowStateRenameRequestSerializer(serializers.Serializer):
    """Body of ``PATCH …/states/{state_id}/``."""

    name = serializers.CharField(required=False)
    freeze_on_enter = serializers.BooleanField(required=False, allow_null=True)


class WorkflowTransitionCreateRequestSerializer(serializers.Serializer):
    """Body of ``POST …/workflow-defaults/{item_type}/{preset}/transitions/``."""

    from_state = serializers.CharField()
    to_state = serializers.CharField()
    allowed_roles = serializers.ListField(
        child=serializers.CharField(), required=False
    )
    requires_change_reason = serializers.BooleanField(required=False)
    signature_gate = serializers.BooleanField(required=False)
    change_impact_gate = serializers.BooleanField(required=False)
    change_impact_refresh = serializers.BooleanField(required=False)
    change_set_freeze = serializers.BooleanField(required=False)


class WorkflowTransitionUpdateRequestSerializer(serializers.Serializer):
    """Body of ``PATCH …/transitions/{transition_id}/``.

    All rule fields are optional-and-nullable, and both transports treat them
    identically: the store keeps the stored value when the key is ``None``, so
    an omitted key and an explicit ``null`` both leave the stored value
    unchanged.
    """

    allowed_roles = serializers.ListField(
        child=serializers.CharField(), required=False, allow_null=True
    )
    requires_change_reason = serializers.BooleanField(
        required=False, allow_null=True
    )
    signature_gate = serializers.BooleanField(required=False, allow_null=True)
    change_impact_gate = serializers.BooleanField(required=False, allow_null=True)
    change_impact_refresh = serializers.BooleanField(required=False, allow_null=True)
    change_set_freeze = serializers.BooleanField(required=False, allow_null=True)


class PermissionMismatchRowSerializer(serializers.Serializer):
    """One shadow-phase permission-decision mismatch (``_serialize_mismatch``)."""

    id = serializers.CharField()
    workspace_id = serializers.CharField(required=False, allow_null=True)
    subject_identifier = serializers.CharField()
    subject_type = serializers.CharField(required=False, allow_null=True)
    capability = serializers.CharField()
    artifact_id = serializers.CharField(required=False, allow_null=True)
    legacy_decision = serializers.CharField()
    new_decision = serializers.CharField()
    context_json = serializers.JSONField(required=False, allow_null=True)
    created_at = serializers.DateTimeField(required=False, allow_null=True)


class PermissionMismatchListResponseSerializer(serializers.Serializer):
    """``GET /permission-mismatches/`` — the offset-pagination envelope."""

    count = serializers.IntegerField()
    next = serializers.CharField(required=False, allow_null=True)
    previous = serializers.CharField(required=False, allow_null=True)
    results = PermissionMismatchRowSerializer(many=True)


# ---------------------------------------------------------------------------
# 1. Global workflow definitions (REQ-178)
# ---------------------------------------------------------------------------


class GlobalWorkflowDefinitionListView(APIView):
    """GET /workflow-defaults/ — list tenant global workflow definitions."""

    @extend_schema(
        operation_id="workflow_defaults_list",
        description=(
            "List tenant-wide global workflow definitions. Explicit list id to "
            "keep it distinct from the {item_type}/{preset} detail route (#1388)."
        ),
        parameters=[
            OpenApiParameter(
                "item_type", type=str, location=OpenApiParameter.QUERY
            ),
            OpenApiParameter(
                "preset", type=str, location=OpenApiParameter.QUERY
            ),
        ],
        responses={
            200: GlobalWorkflowDefinitionListResponseSerializer,
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, _lang = gate
        item_type = request.query_params.get("item_type")
        preset = request.query_params.get("preset")
        rows = WorkflowFacade().list_global_definitions(
            ctx, item_type=item_type, preset=preset
        )
        return Response(
            {
                "workflow_defaults": [
                    _serialize_global_graph(
                        row,
                        tenant_id=row.tenant_id,
                        item_type=row.item_type,
                        preset=row.preset,
                    )
                    for row in rows
                ]
            }
        )


class GlobalWorkflowDefinitionDetailView(APIView):
    """GET /workflow-defaults/{item_type}/{preset}/ — one definition or empty."""

    @extend_schema(
        summary="Read one global workflow definition (or the empty graph)",
        responses={
            200: GlobalWorkflowGraphSerializer,
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(
                description=(
                    "Unknown workflow item type in the path (R-F2-2). An "
                    "uninitialised (item_type, preset) pair is NOT a 404 — it "
                    "answers the empty graph with initialized=false."
                )
            ),
        },
    )
    def get(
        self, request: Request, item_type: str, preset: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, _lang = gate
        unknown = _unknown_item_type(item_type, _lang)
        if unknown is not None:
            return unknown
        obj = WorkflowFacade().get_global_definition(
            ctx, item_type=item_type, preset=preset
        )
        return Response(
            _serialize_global_graph(
                obj, tenant_id=ctx.tenant_id, item_type=item_type, preset=preset
            )
        )


class GlobalWorkflowInitializeView(APIView):
    """POST /workflow-defaults/{item_type}/{preset}/initialize/."""

    @extend_schema(
        summary="Initialize the global default workflow for an item type/preset",
        request=None,
        responses={
            201: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="Invalid item type or preset."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Already initialized."),
        },
    )
    def post(
        self, request: Request, item_type: str, preset: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        try:
            obj = WorkflowFacade().initialize_global_definition(
                ctx, item_type=item_type, preset=preset
            )
        except Exception as exc:  # noqa: BLE001 — mapped precisely
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj, tenant_id=ctx.tenant_id, item_type=item_type, preset=preset
            ),
            status=status.HTTP_201_CREATED,
        )


class GlobalWorkflowStatesView(APIView):
    """POST /workflow-defaults/{item_type}/{preset}/states/."""

    @extend_schema(
        summary="Add a state to the global default workflow",
        request=WorkflowStateCreateRequestSerializer,
        responses={
            201: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="'name' is missing or empty."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Workflow-definition conflict."),
        },
    )
    def post(
        self, request: Request, item_type: str, preset: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        name = (request.data.get("name") or "").strip()
        if not name:
            return _validation(lang, "name is required")
        try:
            obj, count = WorkflowFacade().add_global_state(
                ctx, item_type=item_type, preset=preset, name=name
            )
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            ),
            status=status.HTTP_201_CREATED,
        )


class GlobalWorkflowStateDetailView(APIView):
    """PATCH/DELETE /workflow-defaults/{item_type}/{preset}/states/{state_id}/."""

    @extend_schema(
        summary="Rename one state of the global default workflow",
        request=WorkflowStateRenameRequestSerializer,
        responses={
            200: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="'name' is missing or empty."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Workflow-definition conflict."),
        },
    )
    def patch(
        self,
        request: Request,
        item_type: str,
        preset: str,
        state_id: str,
        **kwargs: Any,
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        state_name = unquote(state_id)
        new_name = (request.data.get("name") or "").strip()
        freeze_given = "freeze_on_enter" in request.data
        freeze_value = request.data.get("freeze_on_enter")
        if not new_name and not freeze_given:
            return _validation(lang, "name or freeze_on_enter is required")
        try:
            if new_name:
                obj, count = WorkflowFacade().rename_global_state(
                    ctx,
                    item_type=item_type,
                    preset=preset,
                    old_name=state_name,
                    new_name=new_name,
                )
                state_name = new_name
            if freeze_given:
                obj, count = WorkflowFacade().set_global_state_freeze(
                    ctx,
                    item_type=item_type,
                    preset=preset,
                    state=state_name,
                    freeze=bool(freeze_value),
                )
            if not new_name and not freeze_given:  # pragma: no cover - guarded above
                return _validation(lang, "nothing to change")
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            )
        )

    @extend_schema(
        summary="Delete one state of the global default workflow",
        responses={
            200: GlobalWorkflowGraphSerializer,
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="State still referenced / items stranded."),
        },
    )
    def delete(
        self,
        request: Request,
        item_type: str,
        preset: str,
        state_id: str,
        **kwargs: Any,
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        try:
            obj, count = WorkflowFacade().delete_global_state(
                ctx, item_type=item_type, preset=preset, name=unquote(state_id)
            )
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            )
        )


class GlobalWorkflowTransitionsView(APIView):
    """POST /workflow-defaults/{item_type}/{preset}/transitions/."""

    @extend_schema(
        summary="Add a transition to the global default workflow",
        request=WorkflowTransitionCreateRequestSerializer,
        responses={
            201: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="from_state/to_state missing or invalid."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Workflow-definition conflict."),
        },
    )
    def post(
        self, request: Request, item_type: str, preset: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        from_state = request.data.get("from_state")
        to_state = request.data.get("to_state")
        if not from_state or not to_state:
            return _validation(lang, "from_state and to_state are required")
        try:
            obj, count = WorkflowFacade().add_global_transition(
                ctx,
                item_type=item_type,
                preset=preset,
                from_state=from_state,
                to_state=to_state,
                allowed_roles=request.data.get("allowed_roles"),
                requires_change_reason=bool(
                    request.data.get("requires_change_reason", False)
                ),
                signature_gate=bool(request.data.get("signature_gate", False)),
                change_impact_gate=bool(
                    request.data.get("change_impact_gate", False)
                ),
                change_impact_refresh=bool(
                    request.data.get("change_impact_refresh", False)
                ),
                change_set_freeze=bool(
                    request.data.get("change_set_freeze", False)
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            ),
            status=status.HTTP_201_CREATED,
        )


class GlobalWorkflowTransitionDetailView(APIView):
    """PATCH/DELETE .../transitions/{transition_id}/ ('<from>__<to>')."""

    @staticmethod
    def _split(transition_id: str, lang: str):
        decoded = unquote(transition_id)
        parts = decoded.split("__")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return _validation(lang, "transition id must be '<from>__<to>'")
        return parts[0], parts[1]

    @extend_schema(
        summary="Update one transition of the global default workflow",
        request=WorkflowTransitionUpdateRequestSerializer,
        responses={
            200: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="Malformed transition id or body."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Workflow-definition conflict."),
        },
    )
    def patch(
        self,
        request: Request,
        item_type: str,
        preset: str,
        transition_id: str,
        **kwargs: Any,
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        parsed = self._split(transition_id, lang)
        if isinstance(parsed, Response):
            return parsed
        from_state, to_state = parsed
        try:
            obj, count = WorkflowFacade().update_global_transition(
                ctx,
                item_type=item_type,
                preset=preset,
                from_state=from_state,
                to_state=to_state,
                allowed_roles=request.data.get("allowed_roles"),
                requires_change_reason=request.data.get("requires_change_reason"),
                signature_gate=request.data.get("signature_gate"),
                change_impact_gate=request.data.get("change_impact_gate"),
                change_impact_refresh=request.data.get("change_impact_refresh"),
                change_set_freeze=request.data.get("change_set_freeze"),
            )
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            )
        )

    @extend_schema(
        summary="Delete one transition of the global default workflow",
        responses={
            200: GlobalWorkflowGraphSerializer,
            400: OpenApiResponse(description="Malformed transition id."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Workflow-definition conflict."),
        },
    )
    def delete(
        self,
        request: Request,
        item_type: str,
        preset: str,
        transition_id: str,
        **kwargs: Any,
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        unknown = _unknown_item_type(item_type, lang)
        if unknown is not None:
            return unknown
        parsed = self._split(transition_id, lang)
        if isinstance(parsed, Response):
            return parsed
        from_state, to_state = parsed
        try:
            obj, count = WorkflowFacade().delete_global_transition(
                ctx,
                item_type=item_type,
                preset=preset,
                from_state=from_state,
                to_state=to_state,
            )
        except Exception as exc:  # noqa: BLE001
            return _map_workflow_error(exc, lang)
        return Response(
            _serialize_global_graph(
                obj,
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=preset,
                propagated=count,
            )
        )


# ---------------------------------------------------------------------------
# 3. Global permission definition (REQ-181/186/187)
# ---------------------------------------------------------------------------


def _serialize_global_permission(obj: Any) -> dict[str, Any]:
    return {
        "tenant_id": str(obj.tenant_id),
        "permission_json": obj.permission_json,
        "enforcement_mode": obj.enforcement_mode,
        "updated_at": obj.modified_at,
    }


class GlobalPermissionDefinitionView(APIView):
    """GET/PUT/PATCH /permission-defaults/ (tenant singleton, admin-only)."""

    @extend_schema(
        summary="Read the tenant-wide permission matrix",
        responses={
            200: GlobalPermissionDefinitionSerializer,
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, _lang = gate
        obj = PermissionDefinitionService().get_or_create_global(ctx.tenant_id)
        return Response(_serialize_global_permission(obj))

    @extend_schema(
        summary="Replace the tenant-wide permission matrix",
        request=GlobalPermissionWriteSerializer,
        responses={
            200: GlobalPermissionDefinitionSerializer,
            400: OpenApiResponse(description="Missing/invalid permission_json, or enforcement_mode supplied."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def put(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self._write(request, partial=False)

    @extend_schema(
        summary="Merge into the tenant-wide permission matrix",
        request=GlobalPermissionWriteSerializer,
        responses={
            200: GlobalPermissionDefinitionSerializer,
            400: OpenApiResponse(description="Missing/invalid permission_json, or enforcement_mode supplied."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def patch(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return self._write(request, partial=True)

    def _write(self, request: Request, *, partial: bool) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body = request.data if isinstance(request.data, dict) else {}
        # enforcement_mode is NOT editable via this endpoint — a routine matrix
        # edit must never cut over enforcement (guarded flip endpoint only).
        if "enforcement_mode" in body:
            return _validation(
                lang,
                "enforcement_mode is not editable here; use "
                "/permission-defaults/enforcement/flip/.",
                code="ENFORCEMENT_MODE_NOT_EDITABLE_HERE",
            )
        if "permission_json" not in body:
            return _validation(lang, "permission_json is required")
        matrix = body["permission_json"]
        svc = PermissionDefinitionService()
        try:
            if partial:
                obj, propagated = svc.patch_global(ctx, matrix)
            else:
                obj, propagated = svc.replace_global(ctx, matrix)
        except MatrixValidationError as exc:
            return _validation(lang, str(exc))
        data = _serialize_global_permission(obj)
        data["propagated_workspace_count"] = propagated
        return Response(data)


class EnforcementStatusView(APIView):
    """GET /permission-defaults/enforcement/ — phase + shadow readiness."""

    @extend_schema(
        summary="Read the enforcement phase and shadow readiness",
        parameters=[
            OpenApiParameter(
                "window_days",
                type=int,
                location=OpenApiParameter.QUERY,
                default=DEFAULT_MISMATCH_WINDOW_DAYS,
                description="Mismatch look-back window in days (clamped to 1..365).",
            ),
        ],
        responses={
            200: EnforcementStatusSerializer,
            400: OpenApiResponse(description="window_days is not an integer."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        try:
            window_days = int(
                request.query_params.get("window_days", DEFAULT_MISMATCH_WINDOW_DAYS)
            )
        except (TypeError, ValueError):
            return _validation(lang, "window_days must be an integer")
        window_days = max(1, min(window_days, 365))

        svc = PermissionDefinitionService()
        obj = svc.get_or_create_global(ctx.tenant_id)
        count, last = svc.pending_mismatch_count(
            ctx.tenant_id, window_days=window_days
        )
        ready = count == 0
        note = (
            "No unreviewed mismatches in the window — safe to flip."
            if ready
            else (
                f"{count} unreviewed mismatch(es) in the last {window_days} days. "
                f"Review via GET /permission-mismatches/ before flipping."
            )
        )
        return Response(
            {
                "enforcement_mode": obj.enforcement_mode,
                "pending_mismatch_count": count,
                "mismatch_window_days": window_days,
                "last_mismatch_at": last,
                "ready_for_authoritative": ready,
                "advisory_note": note,
            }
        )


class EnforcementFlipView(APIView):
    """POST /permission-defaults/enforcement/flip/ — guarded phase transition."""

    @extend_schema(
        summary="Flip the enforcement phase (guarded transition)",
        request=EnforcementFlipRequestSerializer,
        responses={
            200: GlobalPermissionDefinitionSerializer,
            400: OpenApiResponse(
                description="Unknown enforcement_mode or non-integer confirm count."
            ),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(
                description="Confirmed mismatch count is stale (re-fetch and re-confirm)."
            ),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body = request.data if isinstance(request.data, dict) else {}
        target_mode = body.get("enforcement_mode")
        valid = {
            GlobalPermissionDefinition.ENFORCEMENT_SHADOW,
            GlobalPermissionDefinition.ENFORCEMENT_AUTHORITATIVE,
        }
        if target_mode not in valid:
            return _validation(
                lang, f"enforcement_mode must be one of {sorted(valid)}"
            )
        confirm = body.get("confirm_pending_mismatch_count")
        if confirm is not None:
            try:
                confirm = int(confirm)
            except (TypeError, ValueError):
                return _validation(
                    lang, "confirm_pending_mismatch_count must be an integer"
                )
        try:
            obj = PermissionDefinitionService().flip_enforcement(
                ctx,
                target_mode=target_mode,
                confirm_pending_mismatch_count=confirm,
            )
        except MismatchCountStaleError as exc:
            return Response(
                build_error_response(
                    "MISMATCH_COUNT_STALE",
                    lang,
                    message=(
                        f"Confirmed count does not match the current pending "
                        f"mismatch count ({exc.current_count}). Re-fetch and "
                        f"re-confirm."
                    ),
                    details=[
                        {
                            "field": "confirm_pending_mismatch_count",
                            "current_count": exc.current_count,
                        }
                    ],
                ),
                status=status.HTTP_409_CONFLICT,
            )
        return Response(_serialize_global_permission(obj))


# ---------------------------------------------------------------------------
# 4. Workspace permission definition (REQ-182/183)
# ---------------------------------------------------------------------------


def _workspace_preset(workspace_id: Any) -> str:
    """Resolve the workspace's active rigor preset through the public facade."""
    from presets.services import get_preset

    return get_preset(str(workspace_id)).preset


def _serialize_workspace_permission(obj: Any, *, preset: str) -> dict[str, Any]:
    """Serialize the workspace definition as the preset's truthful catalogue.

    The stored ``permission_json`` stays the full matrix (writing it unchanged
    is what keeps a preset switch lossless); the response only advertises the
    roles the active preset can assign (#1592).
    """
    return {
        "workspace_id": str(obj.workspace_id),
        "permission_json": permission_catalog_for_preset(
            obj.permission_json, preset=preset
        ),
        "assignable_roles": list(assignable_roles_for_preset(preset)),
        "is_customized": obj.is_customized,
        "source_global_id": (
            str(obj.source_global_id) if obj.source_global_id else None
        ),
        "updated_at": obj.modified_at,
    }


class WorkspacePermissionDefinitionView(APIView):
    """GET/PUT/PATCH /workspaces/{workspace_id}/permission-definition/.

    GitHub #1077: every verb first asserts workspace membership and answers
    ``403 PERMISSION_DENIED`` for a foreign / non-member workspace, so a
    missing permission cannot reach the FK constraint as a 500.
    """

    @extend_schema(
        summary="Read the workspace's permission definition",
        responses={
            200: WorkspacePermissionDefinitionSerializer,
            403: OpenApiResponse(
                description="Admin role required, or caller is not a member of the workspace."
            ),
        },
    )
    def get(
        self, request: Request, workspace_id: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        denied = _require_workspace_membership(ctx, workspace_id, lang)
        if denied is not None:
            return denied
        obj = PermissionDefinitionService().get_or_create_workspace(
            ctx.tenant_id, workspace_id
        )
        return Response(
            _serialize_workspace_permission(
                obj, preset=_workspace_preset(workspace_id)
            )
        )

    @extend_schema(
        summary="Replace the workspace's permission definition",
        request=WorkspacePermissionWriteSerializer,
        responses={
            200: WorkspacePermissionDefinitionSerializer,
            400: OpenApiResponse(description="Missing or invalid permission_json."),
            403: OpenApiResponse(
                description="Admin role required, or caller is not a member of the workspace."
            ),
        },
    )
    def put(
        self, request: Request, workspace_id: str, **kwargs: Any
    ) -> Response:
        return self._write(request, workspace_id, partial=False)

    @extend_schema(
        summary="Merge into the workspace's permission definition",
        request=WorkspacePermissionWriteSerializer,
        responses={
            200: WorkspacePermissionDefinitionSerializer,
            400: OpenApiResponse(description="Missing or invalid permission_json."),
            403: OpenApiResponse(
                description="Admin role required, or caller is not a member of the workspace."
            ),
        },
    )
    def patch(
        self, request: Request, workspace_id: str, **kwargs: Any
    ) -> Response:
        return self._write(request, workspace_id, partial=True)

    def _write(
        self, request: Request, workspace_id: str, *, partial: bool
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        denied = _require_workspace_membership(ctx, workspace_id, lang)
        if denied is not None:
            return denied
        body = request.data if isinstance(request.data, dict) else {}
        if "permission_json" not in body:
            return _validation(lang, "permission_json is required")
        matrix = body["permission_json"]
        svc = PermissionDefinitionService()
        preset = _workspace_preset(workspace_id)
        if not partial and isinstance(matrix, dict):
            # GET exposes only the preset's assignable roles; a caller echoing
            # that payload must not fail validation because the non-assignable
            # rows are absent. Supplied roles are left untouched.
            stored = svc.get_or_create_workspace(ctx.tenant_id, workspace_id)
            matrix = restore_non_assignable_roles(
                matrix, stored.permission_json, preset=preset
            )
        try:
            if partial:
                obj = svc.patch_workspace(ctx, workspace_id, matrix)
            else:
                obj = svc.replace_workspace(ctx, workspace_id, matrix)
        except MatrixValidationError as exc:
            return _validation(lang, str(exc))
        return Response(_serialize_workspace_permission(obj, preset=preset))


class WorkspacePermissionResetView(APIView):
    """POST /workspaces/{workspace_id}/permission-definition/reset/.

    Same membership gate as :class:`WorkspacePermissionDefinitionView` (#1077).
    """

    @extend_schema(
        summary="Reset the workspace's permission definition to the global default",
        request=None,
        responses={
            200: WorkspacePermissionDefinitionSerializer,
            403: OpenApiResponse(
                description="Admin role required, or caller is not a member of the workspace."
            ),
            409: OpenApiResponse(description="No global default exists to inherit from."),
        },
    )
    def post(
        self, request: Request, workspace_id: str, **kwargs: Any
    ) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        denied = _require_workspace_membership(ctx, workspace_id, lang)
        if denied is not None:
            return denied
        try:
            obj = PermissionDefinitionService().reset_workspace(ctx, workspace_id)
        except NoGlobalSourceError as exc:
            return Response(
                build_error_response("NO_GLOBAL_SOURCE", lang, message=str(exc)),
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            _serialize_workspace_permission(
                obj, preset=_workspace_preset(workspace_id)
            )
        )


# ---------------------------------------------------------------------------
# 5. Permission-decision mismatch log (REQ-187, read-only)
# ---------------------------------------------------------------------------


def _subject_type(subject_identifier: str) -> str | None:
    if ":" in subject_identifier:
        return subject_identifier.split(":", 1)[0]
    return None


def _serialize_mismatch(row: Any) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "workspace_id": str(row.workspace_id) if row.workspace_id else None,
        "subject_identifier": row.subject_identifier,
        "subject_type": _subject_type(row.subject_identifier),
        "capability": row.capability,
        "artifact_id": str(row.artifact_id) if row.artifact_id else None,
        "legacy_decision": row.legacy_decision,
        "new_decision": row.new_decision,
        "context_json": row.context_json,
        "created_at": row.created_at,
    }


class PermissionMismatchListView(APIView):
    """GET /permission-mismatches/ — paginated shadow-phase mismatch log."""

    @extend_schema(
        summary="List shadow-phase permission-decision mismatches",
        parameters=[
            OpenApiParameter("page", type=int, location=OpenApiParameter.QUERY, default=1),
            OpenApiParameter(
                "page_size", type=int, location=OpenApiParameter.QUERY, default=25
            ),
            OpenApiParameter("workspace_id", type=str, location=OpenApiParameter.QUERY),
            OpenApiParameter("capability", type=str, location=OpenApiParameter.QUERY),
            OpenApiParameter("subject_type", type=str, location=OpenApiParameter.QUERY),
            OpenApiParameter(
                "subject_identifier", type=str, location=OpenApiParameter.QUERY
            ),
            OpenApiParameter(
                "since",
                type=str,
                location=OpenApiParameter.QUERY,
                description="ISO-8601 lower bound on created_at.",
            ),
            OpenApiParameter(
                "until",
                type=str,
                location=OpenApiParameter.QUERY,
                description="ISO-8601 upper bound on created_at.",
            ),
        ],
        responses={
            200: PermissionMismatchListResponseSerializer,
            400: OpenApiResponse(description="page/page_size are not integers."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        params = request.query_params

        try:
            # The ``page`` counterpart of the shared page-size semantics: a
            # value that cannot be a page number is a 400 naming the field
            # (``list_mismatches`` used to clamp ``page < 1`` to 1 silently).
            page = parse_page(params.get("page", 1))
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": "page", "errors": [str(exc)]}],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            # #2361: one page-size semantics across the API.
            page_size = parse_page_size(params.get("page_size", 25), maximum=100)
        except ValueError as exc:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": "page_size", "errors": [str(exc)]}],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        since = parse_datetime(params.get("since")) if params.get("since") else None
        until = parse_datetime(params.get("until")) if params.get("until") else None

        total, rows = PermissionDefinitionService().list_mismatches(
            ctx.tenant_id,
            workspace_id=params.get("workspace_id"),
            capability=params.get("capability"),
            subject_type=params.get("subject_type"),
            subject_identifier=params.get("subject_identifier"),
            since=since,
            until=until,
            page=page,
            page_size=page_size,
        )
        return Response(
            {
                "count": total,
                "next": None,
                "previous": None,
                "results": [_serialize_mismatch(r) for r in rows],
            }
        )


__all__ = [
    "EnforcementFlipView",
    "EnforcementStatusView",
    "GlobalPermissionDefinitionView",
    "GlobalWorkflowDefinitionDetailView",
    "GlobalWorkflowDefinitionListView",
    "GlobalWorkflowInitializeView",
    "GlobalWorkflowStateDetailView",
    "GlobalWorkflowStatesView",
    "GlobalWorkflowTransitionDetailView",
    "GlobalWorkflowTransitionsView",
    "PermissionMismatchListView",
    "WorkspacePermissionDefinitionView",
    "WorkspacePermissionResetView",
]
