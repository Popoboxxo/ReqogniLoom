"""Git prompt-library REST endpoints (issue #2265 follow-up).

Admin surface for :class:`persistence.models.PromptGitSource` — the prompt
libraries that used to be configurable only through ``PROMPT_SOURCE_*``
environment variables:

  GET    /api/v1/system/prompt-sources/
  POST   /api/v1/system/prompt-sources/
  GET    /api/v1/system/prompt-sources/<id>/
  PATCH  /api/v1/system/prompt-sources/<id>/
  DELETE /api/v1/system/prompt-sources/<id>/
  POST   /api/v1/system/prompt-sources/<id>/test/
  GET    /api/v1/system/prompt-sources/<id>/prompts/
  GET    /api/v1/system/prompt-sources/<id>/prompts/<slot>/
  POST   /api/v1/system/prompt-sources/<id>/prompts/<slot>/import/[?workspace_id=]

Permissions: admin role on **every** method (read included — a repository URL,
its pin and the "a token is configured" flag are deployment-sensitive), plus
the ADMIN-tier API-key capability on mutations
(:class:`~rest_api.auth_enforcer.AdminScopeRequiredMixin`): whoever controls a
prompt library controls the prompt text of every later LLM derivation
(REQ-043), which is the same threat the prompt-template endpoints are gated on.

The access token is **write-only** end to end: it is accepted on write, stored
encrypted, and never serialized — a reader only learns ``auth_token_is_set``.
All persistence lives in
:class:`~application.prompt_source_service.PromptSourceService` (ADR-01: no ORM
in the REST layer).

req_id: REQ-L2-PT-001
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.prompt_source import PromptSourceError
from application.prompt_source_service import (
    PromptSourceService,
    sanitize_failure_message,
)
from auth_tenancy.models import ROLE_ADMIN
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from rest_api.auth_enforcer import AdminScopeRequiredMixin, get_auth_context
from rest_api.serializers import (
    UnknownFieldRejectionMixin,
    build_error_response,
    detect_lang,
)

# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------


class PromptSourceSerializer(serializers.Serializer):
    """Read view of one configured prompt library (secret-free)."""

    id = serializers.CharField()
    label = serializers.CharField()
    repo_url = serializers.CharField()
    ref = serializers.CharField()
    path = serializers.CharField()
    is_enabled = serializers.BooleanField()
    priority = serializers.IntegerField()
    auth_token_is_set = serializers.BooleanField(
        help_text="Whether an access token is stored. The token itself is never returned."
    )
    last_checked_at = serializers.CharField(allow_null=True)
    last_check_ok = serializers.BooleanField(allow_null=True)
    last_check_message = serializers.CharField(allow_blank=True)
    last_resolved_sha = serializers.CharField(allow_blank=True)
    created_at = serializers.CharField(allow_null=True)
    modified_at = serializers.CharField(allow_null=True)


class PromptSourceEnvFallbackSerializer(serializers.Serializer):
    """The ``PROMPT_SOURCE_*`` deployment configuration, secret-free."""

    mode = serializers.CharField()
    repo = serializers.CharField(allow_null=True, required=False)
    ref = serializers.CharField(allow_null=True, required=False)
    path = serializers.CharField(allow_null=True, required=False)
    local_dir = serializers.CharField(allow_null=True, required=False)
    cache_dir = serializers.CharField(allow_null=True, required=False)
    auth_configured = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(
        help_text="True while this tenant has no enabled source row."
    )
    error = serializers.CharField(allow_null=True, required=False)


class PromptSourceListSerializer(serializers.Serializer):
    """200 body of ``GET /api/v1/system/prompt-sources/``."""

    sources = PromptSourceSerializer(many=True)
    env_fallback = PromptSourceEnvFallbackSerializer()


class PromptSourceWriteSerializer(UnknownFieldRejectionMixin, serializers.Serializer):
    """Body of POST/PATCH.

    ``auth_token`` is write-only; an explicit empty string clears a stored
    token, omitting the key leaves it untouched. ``repo_url`` is a plain
    ``CharField`` on purpose — the real rule set (https only, no credentials in
    the URL, SSRF guard) lives in the service, so REST and any future caller
    are held to exactly one policy.
    """

    label = serializers.CharField(max_length=100, required=False)
    repo_url = serializers.CharField(max_length=2048, required=False)
    ref = serializers.CharField(max_length=255, required=False)
    path = serializers.CharField(max_length=255, required=False, allow_blank=True)
    auth_token = serializers.CharField(
        write_only=True, required=False, allow_blank=True, max_length=1024
    )
    is_enabled = serializers.BooleanField(required=False)
    priority = serializers.IntegerField(required=False)


class PromptSourceTestResultSerializer(serializers.Serializer):
    """200 body of the connection test (also returned when the test failed)."""

    ok = serializers.BooleanField()
    message = serializers.CharField(allow_blank=True)
    sha = serializers.CharField(allow_blank=True)
    slot_names = serializers.ListField(child=serializers.CharField())
    source = PromptSourceSerializer()


class PromptSourceLibraryEntrySerializer(serializers.Serializer):
    """One prompt offered by a library."""

    name = serializers.CharField()
    source_id = serializers.CharField()


class PromptSourceLibraryListSerializer(serializers.Serializer):
    """200 body of ``GET …/prompts/``."""

    prompts = PromptSourceLibraryEntrySerializer(many=True)
    count = serializers.IntegerField()


class PromptSourceLibraryBodySerializer(serializers.Serializer):
    """200 body of ``GET …/prompts/<slot>/``."""

    name = serializers.CharField()
    content = serializers.CharField()
    provenance = serializers.DictField()


class PromptSourceLibraryImportSerializer(serializers.Serializer):
    """200 body of ``POST …/prompts/<slot>/import/``.

    Mirrors ``PromptSourceService.import_library_slot``: the published slot state
    (the ``SettingsService.set_prompt_slot`` envelope), the library provenance
    the body was copied from, and the **advisory** static-validation findings
    that never block the import.
    """

    slot = serializers.DictField()
    imported_from = serializers.DictField()
    findings = serializers.ListField(child=serializers.DictField())


# ---------------------------------------------------------------------------
# Shared view plumbing
# ---------------------------------------------------------------------------


class _PromptSourceViewBase(AdminScopeRequiredMixin, APIView):
    """Admin gate plus the one error mapping every endpoint here shares."""

    def _forbidden(self, lang: str) -> Response:
        return Response(
            build_error_response(
                "PERMISSION_DENIED",
                lang,
                message="Admin role required to manage prompt libraries.",
            ),
            status=status.HTTP_403_FORBIDDEN,
        )

    def _context(self, request: Request):
        """Return ``(ctx, None)`` for an admin, ``(None, 403 response)`` else."""
        lang = detect_lang(request)
        ctx = get_auth_context(request)
        if not ctx.has_role(ROLE_ADMIN):
            return None, self._forbidden(lang)
        return ctx, None

    def _error(self, exc: Exception, lang: str) -> Response:
        """Map a service exception onto the project's error envelope.

        ``PromptSourceError`` carries its own stable ``code``
        (``PROMPT_SOURCE_REF_REQUIRED``, ``PROMPT_SOURCE_UNAVAILABLE``, …) so a
        client can tell "your pin is a branch" from "the repository is
        unreachable" without string matching. Mapped explicitly here instead of
        in ``rest_api.views_common``: that module's lookup is by exact type, and
        these errors are only ever raised behind this surface.
        """
        if isinstance(exc, NotFoundError):
            return Response(
                build_error_response("NOT_FOUND", lang, message=str(exc)),
                status=status.HTTP_404_NOT_FOUND,
            )
        if isinstance(exc, PermissionDeniedError):
            return Response(
                build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
                status=status.HTTP_403_FORBIDDEN,
            )
        if isinstance(exc, PromptSourceError):
            # sanitize_failure_message (security review, NEU-3): the connection
            # test was not the only route that surfaces a source failure — the
            # list, read and import routes raise the same exceptions, and git's
            # stderr differentiates "no such repository" from "authentication
            # failed" from "host unreachable". Collapsing a transport failure
            # here keeps every route from being a network oracle; a
            # configuration failure keeps its specific wording.
            return Response(
                build_error_response(
                    getattr(exc, "code", "PROMPT_SOURCE_ERROR"),
                    lang,
                    message=sanitize_failure_message(exc),
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
            status=status.HTTP_400_BAD_REQUEST,
        )

    def _validation_error(self, ser: serializers.Serializer, lang: str) -> Response:
        return Response(
            build_error_response(
                "VALIDATION_ERROR",
                lang,
                details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


class PromptSourceListView(_PromptSourceViewBase):
    """GET/POST /api/v1/system/prompt-sources/."""

    @extend_schema(
        # Explicit: the list GET and the detail GET below otherwise collide on
        # the same generated operationId and drf-spectacular disambiguates them
        # with a numeral suffix, which is not a stable client-facing name.
        operation_id="system_prompt_sources_list",
        responses={
            200: OpenApiResponse(
                response=PromptSourceListSerializer,
                description="Configured libraries plus the environment fallback.",
            ),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Return this tenant's prompt libraries and the env fallback state."""
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        return Response(PromptSourceService().list_sources(ctx))

    @extend_schema(
        request=PromptSourceWriteSerializer,
        responses={
            201: OpenApiResponse(response=PromptSourceSerializer),
            400: OpenApiResponse(description="Invalid URL, pin or duplicate label."),
            403: OpenApiResponse(description="Admin role required."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        """Create a prompt library."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        ser = PromptSourceWriteSerializer(data=request.data)
        if not ser.is_valid():
            return self._validation_error(ser, lang)
        try:
            created = PromptSourceService().create_source(
                ctx, dict(ser.validated_data)
            )
        except (ValidationError, PromptSourceError, PermissionDeniedError) as exc:
            return self._error(exc, lang)
        return Response(created, status=status.HTTP_201_CREATED)


class PromptSourceDetailView(_PromptSourceViewBase):
    """GET/PATCH/DELETE /api/v1/system/prompt-sources/<id>/."""

    @extend_schema(
        operation_id="system_prompt_sources_retrieve",
        responses={
            200: OpenApiResponse(response=PromptSourceSerializer),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such prompt library."),
        },
    )
    def get(
        self, request: Request, source_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        """Return one prompt library."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        try:
            return Response(PromptSourceService().get_source(ctx, source_id))
        except (NotFoundError, PermissionDeniedError) as exc:
            return self._error(exc, lang)

    @extend_schema(
        request=PromptSourceWriteSerializer,
        responses={
            200: OpenApiResponse(response=PromptSourceSerializer),
            400: OpenApiResponse(description="Invalid URL, pin or duplicate label."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such prompt library."),
        },
    )
    def patch(
        self, request: Request, source_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        """Update a prompt library (partial)."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        ser = PromptSourceWriteSerializer(data=request.data, partial=True)
        if not ser.is_valid():
            return self._validation_error(ser, lang)
        try:
            updated = PromptSourceService().update_source(
                ctx, source_id, dict(ser.validated_data)
            )
        except (
            NotFoundError,
            ValidationError,
            PromptSourceError,
            PermissionDeniedError,
        ) as exc:
            return self._error(exc, lang)
        return Response(updated)

    @extend_schema(
        request=None,
        responses={
            204: OpenApiResponse(description="Deleted."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such prompt library."),
        },
    )
    def delete(
        self, request: Request, source_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        """Delete a prompt library. Published templates are not touched."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        try:
            PromptSourceService().delete_source(ctx, source_id)
        except (NotFoundError, PermissionDeniedError) as exc:
            return self._error(exc, lang)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PromptSourceTestView(_PromptSourceViewBase):
    """POST /api/v1/system/prompt-sources/<id>/test/."""

    @extend_schema(
        request=None,
        responses={
            200: OpenApiResponse(
                response=PromptSourceTestResultSerializer,
                description=(
                    "Outcome of the connection test. A failed test is a 200 "
                    "with ok=false — it is the answer, not a request error."
                ),
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such prompt library."),
        },
    )
    def post(
        self, request: Request, source_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        """Resolve the pin, list the library and record the outcome."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        try:
            return Response(PromptSourceService().test_connection(ctx, source_id))
        except (NotFoundError, PermissionDeniedError) as exc:
            return self._error(exc, lang)


class PromptSourceLibraryView(_PromptSourceViewBase):
    """GET /api/v1/system/prompt-sources/<id>/prompts/."""

    @extend_schema(
        operation_id="system_prompt_sources_prompts_list",
        responses={
            200: OpenApiResponse(response=PromptSourceLibraryListSerializer),
            400: OpenApiResponse(description="The library is misconfigured/unreachable."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such prompt library."),
        },
    )
    def get(
        self, request: Request, source_id: UUID, *args: Any, **kwargs: Any
    ) -> Response:
        """List the prompts the library offers (names only)."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        try:
            prompts = PromptSourceService().list_library_slots(ctx, source_id)
        except (NotFoundError, PromptSourceError, PermissionDeniedError) as exc:
            return self._error(exc, lang)
        return Response({"prompts": prompts, "count": len(prompts)})


class PromptSourceLibraryBodyView(_PromptSourceViewBase):
    """GET /api/v1/system/prompt-sources/<id>/prompts/<slot>/."""

    @extend_schema(
        operation_id="system_prompt_sources_prompts_retrieve",
        responses={
            200: OpenApiResponse(response=PromptSourceLibraryBodySerializer),
            400: OpenApiResponse(description="The library is misconfigured/unreachable."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such library or prompt."),
        },
    )
    def get(
        self,
        request: Request,
        source_id: UUID,
        slot_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> Response:
        """Return one library prompt body plus its ref/SHA provenance."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        try:
            return Response(
                PromptSourceService().read_library_slot(ctx, source_id, slot_name)
            )
        except (NotFoundError, PromptSourceError, PermissionDeniedError) as exc:
            return self._error(exc, lang)


class PromptSourceLibraryImportView(_PromptSourceViewBase):
    """POST /api/v1/system/prompt-sources/<id>/prompts/<slot>/import/."""

    @extend_schema(
        request=None,
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Publish the library body as a workspace override; omitted "
                    "= the tenant-global template."
                ),
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=PromptSourceLibraryImportSerializer,
                description="The slot state after publishing the library body.",
            ),
            400: OpenApiResponse(
                description="Malformed workspace_id, or an unreachable library."
            ),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No such library or prompt."),
        },
    )
    def post(
        self,
        request: Request,
        source_id: UUID,
        slot_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> Response:
        """Publish a library prompt as an editable template version."""
        lang = detect_lang(request)
        ctx, denied = self._context(request)
        if denied is not None:
            return denied
        raw_workspace = request.query_params.get("workspace_id")
        workspace_id: UUID | None = None
        if raw_workspace:
            try:
                workspace_id = UUID(raw_workspace)
            except ValueError:
                return Response(
                    build_error_response(
                        "VALIDATION_ERROR",
                        lang,
                        message="'workspace_id' must be a valid UUID.",
                    ),
                    status=status.HTTP_400_BAD_REQUEST,
                )
        try:
            result = PromptSourceService().import_library_slot(
                ctx, source_id, slot_name, workspace_id=workspace_id
            )
        except (
            NotFoundError,
            ValidationError,
            PromptSourceError,
            PermissionDeniedError,
        ) as exc:
            return self._error(exc, lang)
        return Response(result)


__all__ = [
    "PromptSourceDetailView",
    "PromptSourceLibraryBodyView",
    "PromptSourceLibraryImportView",
    "PromptSourceLibraryView",
    "PromptSourceListView",
    "PromptSourceTestView",
]
