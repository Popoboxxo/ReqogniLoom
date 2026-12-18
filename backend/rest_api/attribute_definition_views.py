"""REST endpoints for attribute definitions (spec section 5).

Shaped after ``rest_api/global_default_views.py``: the same admin gate, the same
``build_error_response`` envelope, the same "a missing global reads as
``initialized: false`` instead of 404" contract so the UI can offer an
Initialize affordance.

No ORM in this module by design (ADR-01, enforced by
``rest_api/tests/test_architecture.py::test_no_new_direct_orm_access``): every
read and write goes through ``AttributeDefinitionService``.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.attribute_definition_service import (
    AttributeDefinitionNotFound,
    AttributeDefinitionService,
    AttributeSchemaError,
)
from attribute_definitions.schema import (
    AttributeDefinitionConflictError,
    AttributeDefinitionVersionConflict,
)
from auth_tenancy.models import ROLE_ADMIN
from presets.exceptions import CrossTenantWorkspaceError
from rest_api.attribute_config_schema_serializers import (
    AttributeBlockSerializer,
    AttributeDefinitionDocumentSerializer,
    AttributeDefinitionListSerializer,
    AttributeDefinitionUpdateRequestSerializer,
    AttributeDefinitionVersionSerializer,
    AttributeReorderRequestSerializer,
    AttributeUsageResponseSerializer,
    GlobalAttributeDefinitionSerializer,
    WorkspaceAttributeDefinitionSerializer,
)
from rest_api.auth_enforcer import AdminScopeRequiredMixin, get_auth_context
from rest_api.serializers import build_error_response, detect_lang


# #865 follow-up: every mutating view below is admin-only by *role* (see
# ``_require_admin``) but declares the ADMIN-tier API-key scope through
# ``AdminScopeRequiredMixin`` as well — the REST sibling of the
# ``attribute_definition`` MCP namespace, so an AUTHOR-tier key cannot reshape
# the tenant-wide attribute schema through this transport. Reads are unchanged.
def _require_admin(request: Request):
    """Return ``(ctx, lang)`` or a 403 Response when the caller is not admin."""
    lang = detect_lang(request)
    ctx = get_auth_context(request)
    if not ctx.has_role(ROLE_ADMIN):
        return Response(
            build_error_response("PERMISSION_DENIED", lang, message="Admin role required."),
            status=status.HTTP_403_FORBIDDEN,
        )
    return ctx, lang


def _validation(lang: str, message: str) -> Response:
    return Response(
        build_error_response("VALIDATION_ERROR", lang, message=message),
        status=status.HTTP_400_BAD_REQUEST,
    )


def _not_found(lang: str, message: str) -> Response:
    return Response(
        build_error_response("NOT_FOUND", lang, message=message),
        status=status.HTTP_404_NOT_FOUND,
    )


def _forbidden(lang: str, message: str) -> Response:
    return Response(
        build_error_response("PERMISSION_DENIED", lang, message=message),
        status=status.HTTP_403_FORBIDDEN,
    )


def _conflict(lang: str, message: str, current: dict[str, Any] | None = None) -> Response:
    """409 envelope for an optimistic-lock/definition conflict (REQ-L2-RA-009).

    ``current`` is the server's payload at the moment the write was refused
    (feature #1260, requirement 2: "409 mit Server-Stand"), so a client can
    rebase instead of re-fetching blindly. It is a top-level sibling of
    ``error`` rather than a ``details`` entry: ``details`` is a list of
    field-level validation messages and would misdescribe a whole-document
    precondition failure.
    """
    body = build_error_response("CONFLICT", lang, message=message)
    if current is not None:
        body["current"] = current
    return Response(body, status=status.HTTP_409_CONFLICT)


def _read_attributes(request: Request, lang: str) -> tuple[list[dict[str, Any]] | None, Response | None]:
    """Extract and shape-check the ``attributes`` list of a PUT body."""
    payload = request.data if isinstance(request.data, dict) else {}
    attributes = payload.get("attributes")
    if not isinstance(attributes, list):
        return None, _validation(lang, "Body must be an object with an 'attributes' list.")
    return attributes, None


def _read_sections(
    request: Request, lang: str
) -> tuple[list[dict[str, Any]] | None, Response | None]:
    """Extract the optional ``sections`` list of a PUT body (Task 8).

    ``None`` (key absent) is a valid, common result — it means "leave the
    row's current sections unchanged", not an error. Only a present-but-
    wrong-shaped value is rejected.
    """
    payload = request.data if isinstance(request.data, dict) else {}
    if "sections" not in payload:
        return None, None
    sections = payload["sections"]
    if not isinstance(sections, list):
        return None, _validation(lang, "'sections', if present, must be a list.")
    return sections, None


def _read_section_flow(
    request: Request, lang: str
) -> tuple[list[dict[str, Any]] | None, Response | None]:
    """Extract the optional ``section_flow`` list of a PUT body (WS4 #938).

    Same contract as :func:`_read_sections`: absent means "leave the row's
    current flow unchanged"; only a present-but-wrong-shaped value is a 400.
    """
    payload = request.data if isinstance(request.data, dict) else {}
    if "section_flow" not in payload:
        return None, None
    section_flow = payload["section_flow"]
    if not isinstance(section_flow, list):
        return None, _validation(lang, "'section_flow', if present, must be a list.")
    return section_flow, None


def _read_reorder_body(
    request: Request, lang: str
) -> tuple[dict[str, Any] | None, Response | None]:
    """Extract ``{name, section, after?, version?}`` from a reorder body.

    ``after`` (the attribute the moved one must follow) and ``version`` (the
    optimistic-lock precondition) are both optional: omitting ``after`` moves
    the attribute to the front of the target section, omitting ``version``
    skips the optimistic-lock check. A present-but-mistyped value is a 400 —
    ``require_param``-style coercion would turn a client bug into a 500.
    """
    payload = request.data if isinstance(request.data, dict) else {}
    name = payload.get("name")
    section = payload.get("section")
    if not isinstance(name, str) or not name.strip():
        return None, _validation(lang, "Body must carry a non-empty 'name'.")
    if not isinstance(section, str) or not section.strip():
        return None, _validation(lang, "Body must carry a non-empty 'section'.")
    parsed: dict[str, Any] = {"name": name.strip(), "section": section.strip()}

    after = payload.get("after")
    if after is not None:
        if not isinstance(after, str) or not after.strip():
            return None, _validation(lang, "'after', if present, must be a non-empty string.")
        parsed["after"] = after.strip()

    version = payload.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, int):
            return None, _validation(lang, "'version', if present, must be an integer.")
        parsed["expected_version"] = version
    return parsed, None


class AttributeDefaultsListView(APIView):
    """GET /attribute-defaults/ — list the tenant's global attribute defaults."""

    @extend_schema(
        operation_id="attribute_defaults_list",
        description=(
            "List the tenant-wide global attribute defaults. Explicit list id "
            "to keep it distinct from the detail route's retrieve (#1388)."
        ),
        parameters=[
            OpenApiParameter(
                "item_type",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Restrict to one item type (e.g. 'Requirement').",
            ),
            OpenApiParameter(
                "preset",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Restrict to one rigor preset.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=AttributeDefinitionListSerializer,
                description="Every matching global default.",
            ),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, _lang = gate
        definitions = AttributeDefinitionService().list_global(
            ctx,
            item_type=request.query_params.get("item_type") or None,
            preset=request.query_params.get("preset") or None,
        )
        return Response({"definitions": definitions}, status=status.HTTP_200_OK)


class AttributeDefaultsDetailView(AdminScopeRequiredMixin, APIView):
    """GET/PUT /attribute-defaults/{item_type}/{preset}/ — one global default."""

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description=(
                    "The global default. A missing row answers `initialized: "
                    "false` instead of 404, so the UI can offer Initialize."
                ),
            ),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, item_type: str, preset: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, _lang = gate
        return Response(
            AttributeDefinitionService().get_global(ctx, item_type, preset),
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=AttributeDefinitionUpdateRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description="The global default after the write.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — structural violation, an "
                "unknown key, or a core-lock/locked violation."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
        },
    )
    def put(self, request: Request, item_type: str, preset: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        attributes, error = _read_attributes(request, lang)
        if error is not None:
            return error
        sections, sections_error = _read_sections(request, lang)
        if sections_error is not None:
            return sections_error
        section_flow, section_flow_error = _read_section_flow(request, lang)
        if section_flow_error is not None:
            return section_flow_error
        try:
            payload = AttributeDefinitionService().update_global(
                ctx, item_type, preset, attributes, sections, section_flow
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        request=AttributeBlockSerializer,
        responses={
            201: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description="The global default including the new attribute.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — the block is malformed or not "
                "kind='extended'."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
        },
    )
    def post(self, request: Request, item_type: str, preset: str) -> Response:
        """Create one new ``kind="extended"`` attribute on the global default."""
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        attribute = request.data if isinstance(request.data, dict) else {}
        try:
            payload = AttributeDefinitionService().create_global(
                ctx, item_type, preset, attribute
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        return Response(payload, status=status.HTTP_201_CREATED)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "name",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Name of the attribute to remove.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description="The global default after the removal.",
            ),
            400: OpenApiResponse(
                description="Missing 'name', or the attribute cannot be deleted."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
        },
    )
    def delete(self, request: Request, item_type: str, preset: str) -> Response:
        """Delete one attribute (``?name=``) from the global default."""
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        name = request.query_params.get("name")
        if not name:
            return _validation(lang, "Query parameter 'name' is required.")
        try:
            payload = AttributeDefinitionService().delete_global(
                ctx, item_type, preset, name
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        return Response(payload, status=status.HTTP_200_OK)


class WorkspaceAttributeDefinitionView(AdminScopeRequiredMixin, APIView):
    """GET/PUT /workspaces/{id}/attribute-definitions/{item_type}/.

    GET is open to every tenant member on purpose: applying the configuration to
    your own data is exactly what a non-admin needs it for. PUT is admin-only.
    """

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description=(
                    "The workspace's resolved definition, including the "
                    "per-attribute `origins` map."
                ),
            ),
            403: OpenApiResponse(
                description="The workspace belongs to another tenant."
            ),
            404: OpenApiResponse(
                description="No global default for the workspace's preset."
            ),
            409: OpenApiResponse(description="CONFLICT — the row is inconsistent."),
        },
    )
    def get(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        lang = detect_lang(request)
        ctx = get_auth_context(request)
        try:
            payload = AttributeDefinitionService().resolve(ctx, item_type, workspace_id)
        except AttributeDefinitionConflictError as exc:
            return Response(
                build_error_response("CONFLICT", lang, message=str(exc)),
                status=status.HTTP_409_CONFLICT,
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except CrossTenantWorkspaceError as exc:
            # The workspace exists but belongs to another tenant. Without this
            # handler the gate's correctly-raised exception falls through to an
            # uncaught 500 — the same trap as SYSTEMAUDIT-2026-08-27 AP-6 M-1.
            # 403 matches the established mapping in ``rest_api/views.py``
            # (``_EXC_TO_HTTP[CrossTenantWorkspaceError]``).
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        request=AttributeDefinitionUpdateRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The workspace definition after the write.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — structural or core-lock violation."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No definition for that key."),
        },
    )
    def put(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        attributes, error = _read_attributes(request, lang)
        if error is not None:
            return error
        sections, sections_error = _read_sections(request, lang)
        if sections_error is not None:
            return sections_error
        section_flow, section_flow_error = _read_section_flow(request, lang)
        if section_flow_error is not None:
            return section_flow_error
        try:
            payload = AttributeDefinitionService().update_workspace(
                ctx, item_type, workspace_id, attributes, sections, section_flow
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        except CrossTenantWorkspaceError as exc:
            # H-167: same trap as get() above (and SYSTEMAUDIT AP-6 M-1) — the
            # workspace gate raises this for a foreign workspace, so without a
            # handler it would surface as an uncaught 500. 403 matches
            # ``_EXC_TO_HTTP[CrossTenantWorkspaceError]`` in rest_api/views.py.
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)

    @extend_schema(
        request=AttributeBlockSerializer,
        responses={
            201: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The workspace definition including the new attribute.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — the block is malformed or not "
                "kind='extended'."
            ),
            403: OpenApiResponse(
                description="Admin role required, or the workspace is foreign."
            ),
            404: OpenApiResponse(description="No definition for that key."),
        },
    )
    def post(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        """Create one workspace-only attribute (no global counterpart)."""
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        attribute = request.data if isinstance(request.data, dict) else {}
        try:
            payload = AttributeDefinitionService().create_workspace(
                ctx, item_type, workspace_id, attribute
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        except CrossTenantWorkspaceError as exc:
            # create_workspace resolves the workspace's preset through the
            # gate, which raises for a foreign-tenant id. Same guard (and same
            # reason) as WorkspaceAttributeDefinitionView.get — without it a
            # PresetError (NOT a ValueError) falls through to an uncaught 500.
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_201_CREATED)

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "name",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Name of the attribute to remove.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The workspace definition after the removal.",
            ),
            400: OpenApiResponse(
                description="Missing 'name', or the attribute cannot be deleted."
            ),
            403: OpenApiResponse(
                description="Admin role required, or the workspace is foreign."
            ),
            404: OpenApiResponse(description="No definition for that key."),
        },
    )
    def delete(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        """Delete one attribute (``?name=``) from the workspace's definition."""
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        name = request.query_params.get("name")
        if not name:
            return _validation(lang, "Query parameter 'name' is required.")
        try:
            payload = AttributeDefinitionService().delete_workspace(
                ctx, item_type, workspace_id, name
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        except CrossTenantWorkspaceError as exc:
            # Same guard as post() above — delete_workspace resolves the
            # preset through the gate too.
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


class AttributeUsageView(APIView):
    """GET /workspaces/{id}/attribute-definitions/{item_type}/usage/?name=&option=.

    Read-only probe the delete/option-removal confirmation flows call before
    showing their warning (Task 5). Admin-only, same gate as every other
    mutation-adjacent endpoint on this resource.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "name",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Attribute name to count usages for.",
            ),
            OpenApiParameter(
                "option",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Optional option value; counts only artifacts holding it."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=AttributeUsageResponseSerializer,
                description="How many artifacts reference the attribute/option.",
            ),
            400: OpenApiResponse(description="Missing 'name'."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        name = request.query_params.get("name")
        if not name:
            return _validation(lang, "Query parameter 'name' is required.")
        count = AttributeDefinitionService().count_usages(
            ctx, item_type, workspace_id, name, request.query_params.get("option")
        )
        return Response({"count": count}, status=status.HTTP_200_OK)


class WorkspaceAttributeDefinitionResetView(AdminScopeRequiredMixin, APIView):
    """POST /workspaces/{id}/attribute-definitions/{item_type}/reset/."""

    @extend_schema(
        request=None,
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The workspace definition re-copied from the global default.",
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No definition for that key."),
            409: OpenApiResponse(
                description=(
                    "CONFLICT — the row is not customized or already equals its "
                    "source, so there is nothing to reset (#1082)."
                )
            ),
        },
    )
    def post(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        try:
            payload = AttributeDefinitionService().reset_workspace(
                ctx, item_type, workspace_id
            )
        except AttributeDefinitionConflictError as exc:
            # #1082: a no-op reset (row not customized and already equal to its
            # source) is a 409, not a 500. ``AttributeDefinitionConflictError``
            # is a plain ValueError, so without this handler it fell through to
            # DRF's unhandled-exception path. Same envelope as
            # WorkspaceAttributeDefinitionView.get / ...ExportView.
            return Response(
                build_error_response("CONFLICT", lang, message=str(exc)),
                status=status.HTTP_409_CONFLICT,
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


def _read_on_collision(request: Request, payload: dict[str, Any]) -> str:
    """``on_collision`` (Task 10): a query param wins over a same-named key in
    the body, defaulting to ``"skip"`` — the plan's own spec explicitly wants
    both accepted (``?on_collision=`` OR the body carrying it alongside the
    exported document)."""
    return request.query_params.get("on_collision") or payload.get("on_collision") or "skip"


class AttributeDefaultsReorderView(AdminScopeRequiredMixin, APIView):
    """POST /attribute-defaults/{item_type}/{preset}/reorder/ (feature #1260).

    Body: ``{"name": <attribute>, "section": <target section>,
    "after": <attribute it must follow, optional>,
    "version": <optimistic-lock precondition, optional>}``.

    Answers 200 with the reordered global default, or 409 with the current
    server payload in ``current`` when ``version`` is stale.
    """

    @extend_schema(
        request=AttributeReorderRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description="The reordered global default.",
            ),
            400: OpenApiResponse(description="VALIDATION_ERROR — malformed body."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
            409: OpenApiResponse(
                description=(
                    "CONFLICT — a stale `version`; `current` carries the server "
                    "payload so the client can rebase."
                )
            ),
        },
    )
    def post(self, request: Request, item_type: str, preset: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body, error = _read_reorder_body(request, lang)
        if error is not None:
            return error
        try:
            payload = AttributeDefinitionService().reorder_attribute(
                ctx, item_type, preset=preset, **body
            )
        except AttributeDefinitionVersionConflict as exc:
            return _conflict(lang, str(exc), exc.current)
        except AttributeDefinitionConflictError as exc:
            return _conflict(lang, str(exc))
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        return Response(payload, status=status.HTTP_200_OK)


class AttributeDefaultsExportView(APIView):
    """GET /attribute-defaults/{item_type}/{preset}/export/ (Task 10)."""

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=AttributeDefinitionVersionSerializer,
                description=(
                    "A versioned document that the matching .../import/ route "
                    "accepts."
                ),
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
        },
    )
    def get(self, request: Request, item_type: str, preset: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        try:
            payload = AttributeDefinitionService().export_definition(
                ctx, item_type, preset=preset
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


class AttributeDefaultsImportView(AdminScopeRequiredMixin, APIView):
    """POST /attribute-defaults/{item_type}/{preset}/import/ (Task 10)."""

    @extend_schema(
        request=AttributeDefinitionVersionSerializer,
        parameters=[
            OpenApiParameter(
                "on_collision",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "skip|overwrite|rename. Wins over a same-named body key; "
                    "defaults to 'skip'."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=GlobalAttributeDefinitionSerializer,
                description="The global default after the merge.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — bad schema_version or entries."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No global default for that key."),
        },
    )
    def post(self, request: Request, item_type: str, preset: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body = request.data if isinstance(request.data, dict) else {}
        try:
            payload = AttributeDefinitionService().import_definition(
                ctx, item_type, body, preset=preset,
                on_collision=_read_on_collision(request, body),
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        return Response(payload, status=status.HTTP_200_OK)


class WorkspaceAttributeDefinitionReorderView(AdminScopeRequiredMixin, APIView):
    """POST /workspaces/{id}/attribute-definitions/{item_type}/reorder/ (#1260).

    Same body/response contract as :class:`AttributeDefaultsReorderView`, on the
    workspace's resolved (materialized) definition instead of the global
    default.
    """

    @extend_schema(
        request=AttributeReorderRequestSerializer,
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The reordered workspace definition.",
            ),
            400: OpenApiResponse(description="VALIDATION_ERROR — malformed body."),
            403: OpenApiResponse(
                description="Admin role required, or the workspace is foreign."
            ),
            404: OpenApiResponse(description="No definition for that key."),
            409: OpenApiResponse(
                description=(
                    "CONFLICT — a stale `version`; `current` carries the server "
                    "payload so the client can rebase."
                )
            ),
        },
    )
    def post(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body, error = _read_reorder_body(request, lang)
        if error is not None:
            return error
        try:
            payload = AttributeDefinitionService().reorder_attribute(
                ctx, item_type, workspace_id=workspace_id, **body
            )
        except AttributeDefinitionVersionConflict as exc:
            return _conflict(lang, str(exc), exc.current)
        except AttributeDefinitionConflictError as exc:
            return _conflict(lang, str(exc))
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        except CrossTenantWorkspaceError as exc:
            # Same guard as every other workspace-scoped view here: the preset
            # gate raises for a foreign-tenant id, which must not fall through
            # to an uncaught 500.
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


class WorkspaceAttributeDefinitionExportView(APIView):
    """GET /workspaces/{id}/attribute-definitions/{item_type}/export/ (Task 10)."""

    @extend_schema(
        responses={
            200: OpenApiResponse(
                response=AttributeDefinitionVersionSerializer,
                description=(
                    "A versioned document that the matching .../import/ route "
                    "accepts."
                ),
            ),
            403: OpenApiResponse(
                description="Admin role required, or the workspace is foreign."
            ),
            404: OpenApiResponse(description="No definition for that key."),
            409: OpenApiResponse(description="CONFLICT — inconsistent row."),
        },
    )
    def get(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        try:
            payload = AttributeDefinitionService().export_definition(
                ctx, item_type, workspace_id=workspace_id
            )
        except AttributeDefinitionConflictError as exc:
            return Response(
                build_error_response("CONFLICT", lang, message=str(exc)),
                status=status.HTTP_409_CONFLICT,
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except CrossTenantWorkspaceError as exc:
            # Same guard as WorkspaceAttributeDefinitionView.get — see its
            # comment for why this must not fall through to a 500.
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


class WorkspaceAttributeDefinitionImportView(AdminScopeRequiredMixin, APIView):
    """POST /workspaces/{id}/attribute-definitions/{item_type}/import/ (Task 10)."""

    @extend_schema(
        request=AttributeDefinitionVersionSerializer,
        parameters=[
            OpenApiParameter(
                "on_collision",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "skip|overwrite|rename. Wins over a same-named body key; "
                    "defaults to 'skip'."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=WorkspaceAttributeDefinitionSerializer,
                description="The workspace definition after the merge.",
            ),
            400: OpenApiResponse(
                description="VALIDATION_ERROR — bad schema_version or entries."
            ),
            403: OpenApiResponse(
                description="Admin role required, or the workspace is foreign."
            ),
            404: OpenApiResponse(description="No definition for that key."),
        },
    )
    def post(self, request: Request, workspace_id: UUID, item_type: str) -> Response:
        gate = _require_admin(request)
        if isinstance(gate, Response):
            return gate
        ctx, lang = gate
        body = request.data if isinstance(request.data, dict) else {}
        try:
            payload = AttributeDefinitionService().import_definition(
                ctx, item_type, body, workspace_id=workspace_id,
                on_collision=_read_on_collision(request, body),
            )
        except AttributeDefinitionNotFound as exc:
            return _not_found(lang, str(exc))
        except AttributeSchemaError as exc:
            return _validation(lang, "; ".join(exc.errors))
        except CrossTenantWorkspaceError as exc:
            return _forbidden(lang, str(exc))
        return Response(payload, status=status.HTTP_200_OK)


__all__ = [
    "AttributeDefaultsDetailView",
    "AttributeDefaultsExportView",
    "AttributeDefaultsImportView",
    "AttributeDefaultsListView",
    "AttributeDefaultsReorderView",
    "AttributeUsageView",
    "WorkspaceAttributeDefinitionExportView",
    "WorkspaceAttributeDefinitionImportView",
    "WorkspaceAttributeDefinitionReorderView",
    "WorkspaceAttributeDefinitionResetView",
    "WorkspaceAttributeDefinitionView",
]
