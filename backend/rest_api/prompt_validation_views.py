"""REST surface for the three prompt-validation stages (issue #2264).

Sibling of ``rest_api.settings_views.PromptTemplateSlotListView`` /
``PromptTemplateSlotDetailView`` — same admin gate, same ``?workspace_id=``
scope parameter, same slot names — but read-only: every endpoint here validates
or previews a body and writes nothing.

  POST /api/v1/prompt-templates/slots/<name>/validate/
  POST /api/v1/prompt-templates/slots/<name>/render-preview/
  POST /api/v1/prompt-templates/slots/<name>/review/

``validate`` and ``render-preview`` are deterministic and offline (no LLM).
``review`` is the optional stage-3 agent: it degrades to
``{"status": "unavailable", "reason": ...}`` instead of failing when no real
provider is configured.

req_id: REQ-L2-PT-001
"""
from __future__ import annotations

from typing import Any

from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.base import NotFoundError, ValidationError
from application.prompt_validation_service import PromptValidationService
from auth_tenancy.models import ROLE_ADMIN
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers import (
    UnknownFieldRejectionMixin,
    build_error_response,
    detect_lang,
)
from rest_api.settings_views import _PromptSlotAdminMixin


# ---------------------------------------------------------------------------
# Request serializers
# ---------------------------------------------------------------------------


class PromptValidateRequestSerializer(
    UnknownFieldRejectionMixin, serializers.Serializer
):
    """Body of ``POST .../slots/<name>/validate/``.

    ``content`` omitted means "validate the effective body this tenant or
    workspace currently renders"; supplying it validates an unsaved editor
    buffer.
    """

    content = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        help_text="Body to validate; omitted = the effective body.",
    )


class PromptRenderPreviewRequestSerializer(
    UnknownFieldRejectionMixin, serializers.Serializer
):
    """Body of ``POST .../slots/<name>/render-preview/``.

    ``fixtures="workspace"`` fills the slot's data variables from real
    workspace artifacts (read-only) plus curated samples; ``variables`` always
    wins over a fixture. ``scope`` selects the body to preview
    (effective|workspace|global|factory).
    """

    fixtures = serializers.ChoiceField(
        choices=["none", "workspace"],
        required=False,
        default="none",
        help_text="Fixture set: none (explicit/config values only) or workspace.",
    )
    variables = serializers.JSONField(
        required=False,
        default=dict,
        help_text="Explicit {variable: value} map; wins over fixtures and config.",
    )
    scope = serializers.ChoiceField(
        choices=["effective", "workspace", "global", "factory"],
        required=False,
        default="effective",
        help_text="Which body level to preview.",
    )

    def validate_variables(self, value: Any) -> dict[str, Any]:
        """Reject a non-object ``variables`` value with a 400."""
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError(
                "'variables' must be a JSON object."
            )
        return value


class PromptReviewRequestSerializer(
    UnknownFieldRejectionMixin, serializers.Serializer
):
    """Body of ``POST .../slots/<name>/review/``."""

    content = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        help_text="Body to review; omitted = the effective body.",
    )
    timeout = serializers.FloatField(
        required=False,
        min_value=1.0,
        max_value=120.0,
        help_text="Per-call provider timeout in seconds.",
    )


# ---------------------------------------------------------------------------
# Response serializers (schema only; the views return the service dict)
# ---------------------------------------------------------------------------


class PromptFindingSerializer(serializers.Serializer):
    """One stage-1 finding."""

    code = serializers.CharField(
        help_text=(
            "PROMPT_UNKNOWN_VAR | PROMPT_SLOT_VAR_MISMATCH | "
            "PROMPT_HARDOFF_VIOLATION | PROMPT_UNBALANCED | "
            "PROMPT_MISSING_REQUIRED | PROMPT_DUPLICATE_VAR | "
            "PROMPT_TOO_LONG | PROMPT_CONTRACT_MISSING"
        )
    )
    severity = serializers.ChoiceField(choices=["error", "warning"])
    message = serializers.CharField()
    variable = serializers.CharField(required=False, allow_null=True)
    field = serializers.CharField(required=False, allow_null=True)
    position = serializers.IntegerField(required=False, allow_null=True)


class PromptStaticValidationSerializer(serializers.Serializer):
    """200 body of ``.../validate/`` (stage 1)."""

    slot = serializers.CharField()
    content = serializers.CharField()
    source = serializers.ChoiceField(
        choices=["provided", "workspace", "global", "factory"],
        help_text="Where the validated body came from.",
    )
    valid = serializers.BooleanField(
        help_text="True when no error-severity finding was reported."
    )
    findings = PromptFindingSerializer(many=True)
    counts = serializers.DictField(child=serializers.IntegerField())
    placeholders = serializers.ListField(child=serializers.CharField())
    data_variables = serializers.ListField(child=serializers.CharField())
    config_variables = serializers.ListField(child=serializers.CharField())
    unknown_placeholders = serializers.ListField(
        child=serializers.CharField(),
        help_text="PROMPT_UNKNOWN_VAR + PROMPT_SLOT_VAR_MISMATCH names.",
    )
    hard_off = serializers.BooleanField(
        help_text="Whether the slot is memory HARD_OFF."
    )


class PromptPreviewWarningSerializer(serializers.Serializer):
    """One stage-2 warning (unfilled variable or a stage-1 finding)."""

    code = serializers.CharField()
    message = serializers.CharField()
    variable = serializers.CharField(required=False, allow_null=True)


class PromptRenderPreviewSerializer(serializers.Serializer):
    """200 body of ``.../render-preview/`` (stage 2)."""

    slot = serializers.CharField()
    scope = serializers.ChoiceField(choices=["workspace", "global", "factory"])
    fixtures = serializers.ChoiceField(choices=["none", "workspace"])
    rendered = serializers.CharField(
        help_text="The substituted prompt text a human can eyeball."
    )
    unfilled = serializers.ListField(
        child=serializers.CharField(),
        help_text="Placeholders no value was supplied for.",
    )
    token_estimate = serializers.IntegerField()
    token_estimate_method = serializers.CharField()
    warnings = PromptPreviewWarningSerializer(many=True)
    resolved_variables = serializers.DictField(
        help_text="The values used for the render, keyed by placeholder name."
    )
    validation = PromptStaticValidationSerializer()


class PromptReviewIssueSerializer(serializers.Serializer):
    """One issue reported by the stage-3 review agent."""

    code = serializers.CharField()
    severity = serializers.CharField()
    message = serializers.CharField()
    suggestion = serializers.CharField(allow_blank=True)


class PromptReviewSerializer(serializers.Serializer):
    """200 body of ``.../review/`` (stage 3, always advisory)."""

    status = serializers.ChoiceField(
        choices=["ok", "unavailable"],
        help_text="'unavailable' is a normal degraded answer, not an error.",
    )
    available = serializers.BooleanField()
    degraded = serializers.BooleanField()
    reason = serializers.CharField(required=False, allow_null=True)
    message = serializers.CharField(allow_blank=True)
    provider = serializers.CharField(allow_blank=True)
    model = serializers.CharField(allow_blank=True)
    score = serializers.FloatField(required=False, allow_null=True)
    summary = serializers.CharField(allow_blank=True)
    issues = PromptReviewIssueSerializer(many=True)
    timeout_seconds = serializers.FloatField(required=False, allow_null=True)


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


class _PromptValidationViewBase(_PromptSlotAdminMixin, APIView):
    """Shared admin gate, workspace parsing and error translation."""

    def _forbidden(self, lang: str) -> Response:  # noqa: D102 - see mixin
        return Response(
            build_error_response(
                "PERMISSION_DENIED",
                lang,
                message="Admin role required to validate prompt templates.",
            ),
            status=status.HTTP_403_FORBIDDEN,
        )

    def _validation_error(self, lang: str, exc: ValidationError) -> Response:
        return Response(
            build_error_response("VALIDATION_ERROR", lang, message=str(exc)),
            status=status.HTTP_400_BAD_REQUEST,
        )

    def _not_found(self, lang: str, exc: NotFoundError) -> Response:
        return Response(
            build_error_response("NOT_FOUND", lang, message=str(exc)),
            status=status.HTTP_404_NOT_FOUND,
        )

    @staticmethod
    def _serializer_errors(lang: str, ser: serializers.Serializer) -> Response:
        return Response(
            build_error_response(
                "VALIDATION_ERROR",
                lang,
                details=[{"field": k, "errors": v} for k, v in ser.errors.items()],
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )


class PromptTemplateSlotValidateView(_PromptValidationViewBase):
    """POST /api/v1/prompt-templates/slots/<name>/validate/ (issue #2264, stage 1).

    Deterministic static rules: unknown placeholders, slot-contract mismatches,
    memory HARD_OFF violations, unbalanced/typo'd delimiters, duplicates, size
    and the prompt-contract heuristic. Read-only and LLM-free; the response is
    advisory, so this never blocks a save.
    """

    @extend_schema(
        request=PromptValidateRequestSerializer,
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Workspace whose overrides/config variables apply.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=PromptStaticValidationSerializer,
                description="Structured stage-1 findings.",
            ),
            400: OpenApiResponse(description="Malformed request or workspace_id."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="Unknown slot with no factory default."),
        },
    )
    def post(self, request: Request, name: str, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        ctx = get_auth_context(request)
        if not ctx.has_role(ROLE_ADMIN):
            return self._forbidden(lang)
        try:
            workspace_id = self._parse_workspace_id(request)
        except ValueError:
            return self._bad_workspace_id(lang)

        ser = PromptValidateRequestSerializer(data=request.data)
        if not ser.is_valid():
            return self._serializer_errors(lang, ser)

        try:
            result = PromptValidationService().validate_static(
                ctx,
                slot_name=name,
                content=ser.validated_data.get("content"),
                workspace_id=workspace_id,
            )
        except NotFoundError as exc:
            return self._not_found(lang, exc)
        except ValidationError as exc:
            return self._validation_error(lang, exc)
        return Response(result)


class PromptTemplateSlotRenderPreviewView(_PromptValidationViewBase):
    """POST /api/v1/prompt-templates/slots/<name>/render-preview/ (stage 2).

    Render the template against a fixture set and return the substituted text,
    the resolved values, the still-unfilled placeholders and a token estimate.
    No LLM call; nothing is persisted.
    """

    @extend_schema(
        request=PromptRenderPreviewRequestSerializer,
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Workspace for the preview scope and fixtures.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=PromptRenderPreviewSerializer,
                description="Rendered text plus resolved values and warnings.",
            ),
            400: OpenApiResponse(description="Malformed request or workspace_id."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="No body at the requested scope."),
        },
    )
    def post(self, request: Request, name: str, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        ctx = get_auth_context(request)
        if not ctx.has_role(ROLE_ADMIN):
            return self._forbidden(lang)
        try:
            workspace_id = self._parse_workspace_id(request)
        except ValueError:
            return self._bad_workspace_id(lang)

        ser = PromptRenderPreviewRequestSerializer(data=request.data)
        if not ser.is_valid():
            return self._serializer_errors(lang, ser)

        try:
            result = PromptValidationService().render_preview(
                ctx,
                slot_name=name,
                variables=ser.validated_data.get("variables") or {},
                fixtures=ser.validated_data.get("fixtures", "none"),
                scope=ser.validated_data.get("scope", "effective"),
                workspace_id=workspace_id,
            )
        except NotFoundError as exc:
            return self._not_found(lang, exc)
        except ValidationError as exc:
            return self._validation_error(lang, exc)
        return Response(result)


class PromptTemplateSlotReviewView(_PromptValidationViewBase):
    """POST /api/v1/prompt-templates/slots/<name>/review/ (stage 3, optional).

    Advisory LLM review of the prompt quality. Never runs in the save path,
    never changes stored content and never blocks: with no real provider (the
    deployment default is ``mock``) the response is
    ``{"status": "unavailable", "reason": "mock_provider", ...}``.
    """

    @extend_schema(
        request=PromptReviewRequestSerializer,
        parameters=[
            OpenApiParameter(
                "workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Workspace whose override applies to the reviewed body.",
            ),
        ],
        responses={
            200: OpenApiResponse(
                response=PromptReviewSerializer,
                description="Verdict, or a typed degraded answer.",
            ),
            400: OpenApiResponse(description="Malformed request or workspace_id."),
            403: OpenApiResponse(description="Admin role required."),
            404: OpenApiResponse(description="Unknown slot with no factory default."),
        },
    )
    def post(self, request: Request, name: str, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        ctx = get_auth_context(request)
        if not ctx.has_role(ROLE_ADMIN):
            return self._forbidden(lang)
        try:
            workspace_id = self._parse_workspace_id(request)
        except ValueError:
            return self._bad_workspace_id(lang)

        ser = PromptReviewRequestSerializer(data=request.data)
        if not ser.is_valid():
            return self._serializer_errors(lang, ser)

        try:
            result = PromptValidationService().review(
                ctx,
                slot_name=name,
                content=ser.validated_data.get("content"),
                workspace_id=workspace_id,
                timeout=ser.validated_data.get("timeout"),
            )
        except NotFoundError as exc:
            return self._not_found(lang, exc)
        except ValidationError as exc:
            return self._validation_error(lang, exc)
        return Response(result)


__all__ = [
    "PromptFindingSerializer",
    "PromptPreviewWarningSerializer",
    "PromptRenderPreviewRequestSerializer",
    "PromptRenderPreviewSerializer",
    "PromptReviewIssueSerializer",
    "PromptReviewRequestSerializer",
    "PromptReviewSerializer",
    "PromptStaticValidationSerializer",
    "PromptTemplateSlotRenderPreviewView",
    "PromptTemplateSlotReviewView",
    "PromptTemplateSlotValidateView",
    "PromptValidateRequestSerializer",
]
