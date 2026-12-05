"""admin_ops — REST adapter for embedding-dimension maintenance (GitHub #2210).

Endpoints:

``GET /api/v1/admin/embeddings/status/``
    Admin role. The same aggregation the ``embedding_state`` health row uses:
    configured provider vs. configured width vs. the *actual* pgvector column
    widths, plus the NULL-embedding backlog per column. Read-only.

``POST /api/v1/admin/embeddings/align/``
    ``{"dry_run": true}`` — admin role, returns the resize plan and how many
    stored vectors a real run would discard, changes nothing.
    ``{"dry_run": false, "confirm": "ALIGN"}`` — additionally requires a Django
    superuser, because the resize is deployment-wide DDL. Writes one audit
    entry.

``POST /api/v1/admin/embeddings/reembed/``
    ``{"dry_run": true}`` — admin role, per-model pending counts, changes
    nothing. ``{"dry_run": false, "confirm": "REEMBED"}`` re-embeds the next
    batch (NULL vectors only, or everything with ``"force": true``) inside the
    caller's tenant and writes one audit entry. The action is idempotent and
    resumable; ``limit`` (default 200, max 1000) bounds one call.

Guards (defence in depth — the RBAC gate runs first and is not re-implemented
here):

* :class:`HasOperationPermission` with ``Operation.WORKSPACE_CONFIG`` — the same
  admin-only gate ``SystemHealthView`` uses.
* An explicit ``confirm`` token for every apply. Without it the view answers
  ``400 VALIDATION_ERROR`` and runs nothing, so a client cannot trigger DDL or a
  bulk recomputation by sending ``{}``.
* ``align`` apply additionally requires a Django superuser, mirroring
  ``/system/artifact-vector-settings/`` (deployment-global write).

All business logic lives in :mod:`admin_ops.embedding_status` and
:mod:`admin_ops.embedding_maintenance`; this module only gates, validates shape
and transports.
"""
from __future__ import annotations

from typing import Any

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from admin_ops.embedding_maintenance import (
    ALIGN_CONFIRMATION_TEXT,
    REEMBED_CONFIRMATION_TEXT,
    EmbeddingActionError,
    align_apply,
    align_preview,
    reembed_apply,
    reembed_preview,
)
from admin_ops.embedding_status import collect_embedding_status
from admin_ops.schema_serializers import (
    AlignResponseSerializer,
    EmbeddingStatusResponseSerializer,
    ReembedResponseSerializer,
)
from auth_tenancy.rest import HasOperationPermission
from auth_tenancy.services import Operation
from persistence.models import User
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers import build_error_response, detect_lang


def _is_superuser(user_id: Any) -> bool:
    """Whether *user_id* is a Django superuser (deployment-level write gate)."""
    try:
        user = User.objects.filter(id=user_id).first()
    except Exception:  # noqa: BLE001 - a lookup failure must never grant access
        return False
    return bool(user and user.is_superuser)


class AlignRequestSerializer(serializers.Serializer):
    """``POST /admin/embeddings/align/`` body."""

    dry_run = serializers.BooleanField(required=False, default=True)
    confirm = serializers.CharField(required=False, allow_blank=True, default="")
    change_reason = serializers.CharField(required=False, allow_blank=True, default="")


class ReembedRequestSerializer(serializers.Serializer):
    """``POST /admin/embeddings/reembed/`` body."""

    dry_run = serializers.BooleanField(required=False, default=True)
    force = serializers.BooleanField(required=False, default=False)
    limit = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    confirm = serializers.CharField(required=False, allow_blank=True, default="")
    change_reason = serializers.CharField(required=False, allow_blank=True, default="")


class EmbeddingStatusView(APIView):
    """``GET /api/v1/admin/embeddings/status/`` — admin-only read."""

    permission_classes = [HasOperationPermission]
    required_operation = Operation.WORKSPACE_CONFIG

    @extend_schema(
        tags=["admin"],
        summary="Embedding provider vs. storage dimension status",
        responses={
            200: EmbeddingStatusResponseSerializer,
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            get_auth_context(request)
        except NotAuthenticated:
            return Response(
                build_error_response("AUTHENTICATION_REQUIRED", lang),
                status=status.HTTP_401_UNAUTHORIZED,
            )
        return Response(collect_embedding_status(scoped_counts=True))


class EmbeddingAlignView(APIView):
    """``POST /api/v1/admin/embeddings/align/`` — preview (admin) / apply (superuser)."""

    permission_classes = [HasOperationPermission]
    required_operation = Operation.WORKSPACE_CONFIG

    @extend_schema(
        tags=["admin"],
        summary="Preview or apply the embedding column width alignment",
        request=AlignRequestSerializer,
        responses={
            200: AlignResponseSerializer,
            400: OpenApiResponse(description="Confirmation token missing/wrong."),
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Admin/superuser required."),
            409: OpenApiResponse(description="Resize refused (ownership, etc.)."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except NotAuthenticated:
            return Response(
                build_error_response("AUTHENTICATION_REQUIRED", lang),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        ser = AlignRequestSerializer(data=request.data)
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

        if data["dry_run"]:
            return Response(align_preview())

        if not _is_superuser(ctx.user_id):
            return Response(
                build_error_response(
                    "PERMISSION_DENIED",
                    lang,
                    message=(
                        "Aligning the embedding columns is deployment-wide DDL and "
                        "requires a Django superuser."
                    ),
                ),
                status=status.HTTP_403_FORBIDDEN,
            )
        if data["confirm"] != ALIGN_CONFIRMATION_TEXT:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=(
                        f"Alignment discards every stored vector. Re-send with "
                        f'confirm="{ALIGN_CONFIRMATION_TEXT}" to proceed.'
                    ),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = align_apply(
                actor_id=str(ctx.user_id),
                change_reason=data["change_reason"],
            )
        except EmbeddingActionError as exc:
            return Response(
                build_error_response("CONFLICT", lang, message=exc.detail),
                status=status.HTTP_409_CONFLICT,
            )
        return Response(result)


class EmbeddingReembedView(APIView):
    """``POST /api/v1/admin/embeddings/reembed/`` — preview/apply (admin)."""

    permission_classes = [HasOperationPermission]
    required_operation = Operation.WORKSPACE_CONFIG

    @extend_schema(
        tags=["admin"],
        summary="Preview or run the next embedding backfill batch",
        request=ReembedRequestSerializer,
        responses={
            200: ReembedResponseSerializer,
            400: OpenApiResponse(description="Confirmation token missing/wrong."),
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Admin role required."),
            409: OpenApiResponse(description="Dimension drift — align first."),
            503: OpenApiResponse(description="Embedding provider unavailable."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except NotAuthenticated:
            return Response(
                build_error_response("AUTHENTICATION_REQUIRED", lang),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        ser = ReembedRequestSerializer(data=request.data)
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

        if data["dry_run"]:
            return Response(
                reembed_preview(force=data["force"], limit=data.get("limit"))
            )

        if data["confirm"] != REEMBED_CONFIRMATION_TEXT:
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message=(
                        "Re-embedding writes vectors. Re-send with "
                        f'confirm="{REEMBED_CONFIRMATION_TEXT}" to proceed.'
                    ),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = reembed_apply(
                actor_id=str(ctx.user_id),
                force=data["force"],
                limit=data.get("limit"),
                change_reason=data["change_reason"],
            )
        except EmbeddingActionError as exc:
            code = (
                "SERVICE_UNAVAILABLE"
                if exc.code == "PROVIDER_UNAVAILABLE"
                else "CONFLICT"
            )
            http_status = (
                status.HTTP_503_SERVICE_UNAVAILABLE
                if code == "SERVICE_UNAVAILABLE"
                else status.HTTP_409_CONFLICT
            )
            return Response(
                build_error_response(code, lang, message=exc.detail),
                status=http_status,
            )
        return Response(result)


__all__ = [
    "AlignRequestSerializer",
    "EmbeddingAlignView",
    "EmbeddingReembedView",
    "EmbeddingStatusView",
    "ReembedRequestSerializer",
]
