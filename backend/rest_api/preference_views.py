"""
COMP-RA-001 — UserWorkspacePreference REST endpoints (REQ-L1-027).

Endpoints:
  GET  /api/v1/users/me/preferences/?workspace_id=<uuid>
      Return the authenticated user's preference for the given workspace.
      200 with empty defaults on first access (get-or-create semantics, REQ-137).

  PATCH /api/v1/users/me/preferences/
      Merge caller-supplied visibility overrides into the preference row.
      Body: {"workspace_id": "<uuid>", "optional_artifact_visibility": {...}}
      Creates the row on first access (get-or-create semantics).

Authentication: Bearer token (global default).
Permissions:    Any authenticated user (RBAC READ/WRITE via RbacPermission).

``workspace_id`` is resolved through ``WorkspaceService`` before anything is
read or written: an unknown workspace, or one of another tenant, answers
``404 NOT_FOUND`` instead of silently storing a preference row for it (H-62).
"""
from __future__ import annotations

from typing import Any

from django.db import IntegrityError
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.workspace_service import WorkspaceService
from auth_tenancy.services import PreferenceService
from persistence.errors import NotFoundError
from rest_api.auth_enforcer import get_auth_context
from rest_api.query_params import parse_workspace_id
from rest_api.serializers import (
    UnknownFieldRejectionMixin,
    build_error_response,
    detect_lang,
)

# ---------------------------------------------------------------------------
# Serializer
# ---------------------------------------------------------------------------


class UserWorkspacePreferenceSerializer(serializers.Serializer):
    """Read serializer — exposes the preference fields."""

    id = serializers.UUIDField(read_only=True)
    user_id = serializers.UUIDField(read_only=True)
    workspace_id = serializers.UUIDField(read_only=True)
    optional_artifact_visibility = serializers.JSONField(read_only=True)


class PreferenceUpdateSerializer(
    UnknownFieldRejectionMixin, serializers.Serializer
):
    """Write serializer — validates PATCH body for visibility overrides.

    ``UnknownFieldRejectionMixin`` (#851) rejects request keys no declared
    field accepts instead of the DRF default of silently dropping them.
    """

    workspace_id = serializers.UUIDField()
    optional_artifact_visibility = serializers.JSONField(required=True)

    def validate_optional_artifact_visibility(self, value: Any) -> dict:
        if not isinstance(value, dict):
            raise serializers.ValidationError("Must be a JSON object.")
        # Only bool values are allowed
        for k, v in value.items():
            if not isinstance(k, str):
                raise serializers.ValidationError(f"Key must be a string: {k!r}")
            if not isinstance(v, bool):
                raise serializers.ValidationError(
                    f"Value for '{k}' must be a boolean, got {type(v).__name__}"
                )
        return value


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------


def _workspace_not_found(workspace_id: Any, lang: str) -> Response:
    """404 envelope for a workspace the caller's tenant cannot resolve."""
    return Response(
        build_error_response(
            "NOT_FOUND",
            lang,
            message=f"Workspace {workspace_id} not found",
        ),
        status=status.HTTP_404_NOT_FOUND,
    )


class UserPreferenceView(APIView):
    """GET/PATCH /api/v1/users/me/preferences/ (REQ-L1-027).

    GET requires ``?workspace_id=<uuid>`` query parameter.
    PATCH requires ``workspace_id`` and ``optional_artifact_visibility`` in body.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._svc = PreferenceService()

    # ---- GET ----------------------------------------------------------

    @extend_schema(
        summary="Read the caller's preference for one workspace",
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Workspace whose preference row is read.",
            ),
        ],
        responses={
            200: UserWorkspacePreferenceSerializer,
            400: OpenApiResponse(
                description="`workspace_id` missing or not a valid UUID."
            ),
            404: OpenApiResponse(description="Workspace not found."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        workspace_id, error = parse_workspace_id(
            request.query_params.get("workspace_id"),
            lang,
        )
        if error is not None:
            return error

        # H-62: a syntactically valid UUID is not a workspace. Resolve it in the
        # caller's tenant first so a foreign/unknown id cannot create a row.
        ctx = get_auth_context(request)
        try:
            WorkspaceService().get_workspace(workspace_id, ctx)

            # REQ-137: use get_or_create so first access returns 200 with empty
            # defaults instead of 404, consistent with PATCH which already uses
            # get_or_create. Kept inside the try: a workspace hard-deleted
            # between the resolution above and this insert would otherwise
            # escape as an FK IntegrityError (HTTP 500) instead of the
            # documented 404 (see _workspace_not_found).
            pref = self._svc.get_or_create_preference(
                user_id=ctx.user_id, workspace_id=workspace_id, ctx=ctx
            )
        except NotFoundError:
            return _workspace_not_found(workspace_id, lang)
        except IntegrityError:
            # The workspace row vanished after it was resolved (concurrent
            # hard delete): the preference insert violates its FK. Answer the
            # endpoint's documented NOT_FOUND contract, never a 500.
            return _workspace_not_found(workspace_id, lang)
        return Response(UserWorkspacePreferenceSerializer(pref).data)

    # ---- PATCH --------------------------------------------------------

    @extend_schema(
        summary="Merge visibility overrides into the caller's workspace preference",
        request=PreferenceUpdateSerializer,
        responses={
            200: UserWorkspacePreferenceSerializer,
            400: OpenApiResponse(description="Invalid body or unknown field."),
            404: OpenApiResponse(description="Workspace not found."),
        },
    )
    def patch(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        ser = PreferenceUpdateSerializer(data=request.data)
        if not ser.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = ser.validated_data
        ctx = get_auth_context(request)
        # H-62: same resolution as GET, before the row is created or merged.
        try:
            WorkspaceService().get_workspace(data["workspace_id"], ctx)
            pref = self._svc.update_visibility(
                user_id=ctx.user_id,
                workspace_id=data["workspace_id"],
                overrides=data["optional_artifact_visibility"],
                ctx=ctx,
            )
        except NotFoundError:
            return _workspace_not_found(data["workspace_id"], lang)
        except IntegrityError:
            # Same concurrent-hard-delete race as GET: never a 500.
            return _workspace_not_found(data["workspace_id"], lang)
        return Response(UserWorkspacePreferenceSerializer(pref).data)


__all__ = ["UserPreferenceView"]
