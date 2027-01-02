"""admin_ops — REST adapter for the artifact vector store configuration.

Endpoints:

    GET /api/v1/system/artifact-vector-settings/
        System-Admin only. Returns the effective configuration: the stored
        selector override, the resolved backend, every registered backend's
        schema/effective values/override flags, and the read-only diagnostic
        (requested/active/reason) the health surface also publishes.

    PUT /api/v1/system/artifact-vector-settings/
        Django superuser only (the row is deployment-global, mirroring
        ``/system/memory-settings/``). Partial update; ``vector_backend: null``
        clears the override so ``ARTIFACT_VECTOR_BACKEND`` wins again.

    POST /api/v1/system/artifact-vector-settings/reset/
        Django superuser only. Clears the selector and every backend override.

All business logic lives in
:class:`application.artifact_vector_settings_service.ArtifactVectorSettingsService`;
this module only gates, validates shape and transports.
"""
from __future__ import annotations

from typing import Any

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.artifact_vector_settings_service import (
    ArtifactVectorSettingsService,
    ArtifactVectorSettingsValidationError,
)
from auth_tenancy.admin_gates import is_django_superuser, is_tenant_admin
from auth_tenancy.rest import HasOperationPermission
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers import build_error_response, detect_lang


class BackendSettingFieldSerializer(serializers.Serializer):
    name = serializers.CharField()
    type = serializers.CharField()
    env_var = serializers.CharField(allow_null=True, required=False)
    label_key = serializers.CharField(required=False)
    choices = serializers.ListField(child=serializers.CharField(), required=False)
    min_value = serializers.FloatField(allow_null=True, required=False)
    max_length = serializers.IntegerField(allow_null=True, required=False)
    default = serializers.JSONField(allow_null=True, required=False)


class VectorBackendPayloadSerializer(serializers.Serializer):
    schema = BackendSettingFieldSerializer(many=True)
    values = serializers.DictField()
    is_override = serializers.DictField(child=serializers.BooleanField())
    secrets_set = serializers.DictField(child=serializers.BooleanField())
    capabilities = serializers.DictField()


class ArtifactVectorSettingsResponseSerializer(serializers.Serializer):
    vector_backend = serializers.CharField(allow_null=True, required=False)
    vector_backend_is_override = serializers.BooleanField(required=False)
    effective_vector_backend = serializers.CharField()
    available_backends = serializers.ListField(child=serializers.CharField())
    backends = serializers.DictField(child=VectorBackendPayloadSerializer())
    diagnostic = serializers.DictField(child=serializers.CharField())
    # Issue #2738: recorded index completeness SLO snapshot (typed dict; the
    # service owns the contract, this documents its presence only).
    index_completeness = serializers.DictField(required=False)


class ArtifactVectorSettingsWriteSerializer(serializers.Serializer):
    """Partial-update payload; field-level validation lives in the service."""

    vector_backend = serializers.CharField(
        required=False, allow_null=True, allow_blank=True
    )
    backend_options = serializers.DictField(required=False)
    backend_secrets = serializers.DictField(required=False)


class SystemArtifactVectorSettingsView(APIView):
    """``/api/v1/system/artifact-vector-settings/`` — GET System-Admin, PUT superuser."""

    permission_classes = [HasOperationPermission]

    @extend_schema(
        tags=["admin"],
        summary="Read the effective artifact vector-store configuration",
        responses={
            200: ArtifactVectorSettingsResponseSerializer,
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Tenant-Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except NotAuthenticated:
            return Response(
                build_error_response("AUTHENTICATION_REQUIRED", lang),
                status=status.HTTP_401_UNAUTHORIZED,
            )
        if not is_tenant_admin(ctx):
            return Response(
                build_error_response("PERMISSION_DENIED", lang),
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(ArtifactVectorSettingsService().get_effective_settings())

    @extend_schema(
        tags=["admin"],
        summary="Apply a partial artifact vector-store override",
        request=ArtifactVectorSettingsWriteSerializer,
        responses={
            200: ArtifactVectorSettingsResponseSerializer,
            400: OpenApiResponse(description="Invalid override value."),
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Django superuser required."),
        },
    )
    def put(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
        except NotAuthenticated:
            return Response(
                build_error_response("AUTHENTICATION_REQUIRED", lang),
                status=status.HTTP_401_UNAUTHORIZED,
            )
        if not is_django_superuser(ctx.user_id):
            return Response(
                build_error_response("PERMISSION_DENIED", lang),
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = ArtifactVectorSettingsWriteSerializer(data=request.data, partial=True)
        if not ser.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = ArtifactVectorSettingsService().update_settings(
                dict(ser.validated_data), user_id=ctx.user_id
            )
        except ArtifactVectorSettingsValidationError as exc:
            return Response(
                build_error_response("VALIDATION_ERROR", lang, details=exc.details),
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(result)


class SystemArtifactVectorSettingsResetView(APIView):
    """``POST /api/v1/system/artifact-vector-settings/reset/`` — superuser only."""

    permission_classes = [HasOperationPermission]

    @extend_schema(
        tags=["admin"],
        summary="Clear every artifact vector-store override (fall back to env)",
        request=None,
        responses={
            200: ArtifactVectorSettingsResponseSerializer,
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Django superuser required."),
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
        if not is_django_superuser(ctx.user_id):
            return Response(
                build_error_response("PERMISSION_DENIED", lang),
                status=status.HTTP_403_FORBIDDEN,
            )
        result = ArtifactVectorSettingsService().reset_settings(user_id=ctx.user_id)
        return Response(result)


class ArtifactVectorReconcileRequestSerializer(serializers.Serializer):
    """Bounded artifact-index reconcile trigger (#2738/#2751)."""

    dry_run = serializers.BooleanField(required=False, default=False)
    max_entities = serializers.IntegerField(required=False, min_value=1, max_value=5000)
    workspace_id = serializers.UUIDField(required=False, allow_null=True)
    async_mode = serializers.BooleanField(required=False, default=True)


class SystemArtifactVectorReconcileView(APIView):
    """``POST /api/v1/system/artifact-vector-settings/reconcile/``.

    System-Admin/superuser only. Triggers a bounded, idempotent artifact index
    reconcile (or dry-run scan). Dry-run runs synchronously and returns the
    report. Non-dry-run enqueues the existing Celery task when possible;
    otherwise returns an explicit rejected reason (no hidden long sync).
    """

    permission_classes = [HasOperationPermission]

    @extend_schema(
        tags=["admin"],
        summary="Trigger bounded artifact index reconcile/reindex (System-Admin)",
        request=ArtifactVectorReconcileRequestSerializer,
        responses={
            200: OpenApiResponse(
                description="Reconcile report or queued/accepted/rejected status.",
                response=OpenApiTypes.OBJECT,
            ),
            400: OpenApiResponse(description="Invalid request."),
            401: OpenApiResponse(description="No valid credential."),
            403: OpenApiResponse(description="Django superuser required."),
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
        # Operational write; matches artifact-vector settings write/reset.
        if not is_django_superuser(ctx.user_id):
            return Response(
                build_error_response("PERMISSION_DENIED", lang),
                status=status.HTTP_403_FORBIDDEN,
            )
        ser = ArtifactVectorReconcileRequestSerializer(data=request.data or {})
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
        dry_run = bool(data.get("dry_run", False))
        max_entities = data.get("max_entities")
        workspace_id = data.get("workspace_id")
        async_mode = bool(data.get("async_mode", True))

        from application.artifact_index_reconcile import (
            DEFAULT_MAX_ENTITIES,
            reconcile_artifact_index_task,
            reconcile_index,
        )
        from application.vector_backends import (
            get_vector_backend_plugin,
            resolve_artifact_vector_backend_name,
        )

        backend_name = resolve_artifact_vector_backend_name()
        plugin = get_vector_backend_plugin(backend_name)
        if plugin is None or not plugin.capabilities.indexing_required:
            return Response(
                {
                    "accepted": False,
                    "status": "unsupported",
                    "reason": "external_index_not_required" if plugin is not None else "unknown_backend",
                    "backend": backend_name,
                    "dry_run": dry_run,
                },
                status=status.HTTP_200_OK,
            )

        effective_max = int(max_entities) if max_entities is not None else DEFAULT_MAX_ENTITIES

        if dry_run:
            report = reconcile_index(
                tenant_id=ctx.tenant_id,
                workspace_id=workspace_id,
                max_entities=effective_max,
                dry_run=True,
                actor=f"user:{ctx.user_id}",
            )
            return Response(
                {
                    "accepted": True,
                    "status": report.get("status", "dry_run"),
                    "dry_run": True,
                    "backend": backend_name,
                    "report": report,
                },
                status=status.HTTP_200_OK,
            )

        if async_mode:
            try:
                task = reconcile_artifact_index_task.delay(
                    tenant_id=str(ctx.tenant_id) if ctx.tenant_id is not None else None,
                    workspace_id=str(workspace_id) if workspace_id is not None else None,
                    max_entities=effective_max,
                )
            except Exception as exc:  # noqa: BLE001 - broker unavailable -> explicit reject
                return Response(
                    {
                        "accepted": False,
                        "status": "rejected",
                        "reason": "queue_unavailable",
                        "detail": type(exc).__name__,
                        "backend": backend_name,
                        "dry_run": False,
                    },
                    status=status.HTTP_200_OK,
                )
            return Response(
                {
                    "accepted": True,
                    "status": "queued",
                    "task_id": str(getattr(task, "id", "")),
                    "backend": backend_name,
                    "dry_run": False,
                    "max_entities": effective_max,
                },
                status=status.HTTP_200_OK,
            )

        # Synchronous bounded run (explicitly requested). Still bounded.
        report = reconcile_index(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            max_entities=effective_max,
            dry_run=False,
            actor=f"user:{ctx.user_id}",
        )
        return Response(
            {
                "accepted": report.get("status") not in {"failed", "locked"},
                "status": report.get("status"),
                "dry_run": False,
                "backend": backend_name,
                "report": report,
            },
            status=status.HTTP_200_OK,
        )
