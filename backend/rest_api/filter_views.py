"""REST surface for the exchangeable filter language (issue #2224).

Three read-only/parse-only routes, no ORM line in this module (ADR-01 — the
ratchet in ``rest_api/tests/test_architecture.py`` measures it):

    GET  /api/v1/filters/dialects/
    GET  /api/v1/filters/capabilities/?workspace_id=&item_type=
    POST /api/v1/filters/validate/

Contract:

* ``dialects`` — ``{"dialects": [{id, label, status}], "default": "cel@1"}``.
  ``status`` is ``"default"`` for the dialect every endpoint uses unless the
  caller names another one.
* ``capabilities`` — the field/operator matrix derived from the workspace's
  resolved attribute definition, plus the parser limits. The builder offers
  only these fields/operators.
* ``validate`` — ``{"valid": true, "issues": []}`` or
  ``{"valid": false, "issues": [{code, message, position, length}, …]}``. A bad
  expression is a **200** with ``valid: false`` (it is the subject of the
  request, not a request error); only a malformed body or an unknown
  workspace/item type is a 400.

Every filter rejection carries a stable ``FILTER_*`` code and a 0-based
character position so the UI can point at the offending token. No code path
answers 500 for a broken expression.
"""
from __future__ import annotations

from typing import Any

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.base import ValidationError
from application.filter_ast import FilterError
from application.filter_dialect import DEFAULT_DIALECT_ID
from application.filter_service import FilterService
from rest_api.auth_enforcer import get_auth_context
from rest_api.query_params import parse_workspace_id
from rest_api.serializers import build_error_response, detect_lang
from rest_api.views_common import _service_error_response

__all__ = [
    "FilterCapabilitiesResponseSerializer",
    "FilterCapabilitiesView",
    "FilterDialectSerializer",
    "FilterDialectsResponseSerializer",
    "FilterDialectsView",
    "FilterFieldSerializer",
    "FilterIssueSerializer",
    "FilterLimitsSerializer",
    "FilterValueSuggestionSerializer",
    "FilterValidateRequestSerializer",
    "FilterValidateView",
    "FilterValidationResponseSerializer",
    "filter_error_response",
]


def filter_error_response(exc: FilterError, lang: str) -> Response:
    """Map a :class:`FilterError` to the canonical 400 envelope.

    The ``details`` list is the structured issue list (code/message/position),
    so a client can highlight the offending token. The envelope ``code`` is the
    first issue's code — a single-code client keeps working unchanged.
    """
    return Response(
        build_error_response(
            exc.code,
            lang,
            details=[issue.to_dict() for issue in exc.issues],
            message=exc.issues[0].message if exc.issues else None,
        ),
        status=status.HTTP_400_BAD_REQUEST,
    )


class FilterDialectSerializer(serializers.Serializer):
    """One registered filter dialect, as published by the registry."""

    id = serializers.CharField(help_text="Dialect id, e.g. 'cel@1'.")
    label = serializers.CharField(help_text="Human-readable dialect name.")
    status = serializers.CharField(
        help_text="'default' for the dialect every endpoint uses, else 'available'."
    )


class FilterDialectsResponseSerializer(serializers.Serializer):
    """Body of ``GET /api/v1/filters/dialects/``."""

    dialects = FilterDialectSerializer(many=True)
    default = serializers.CharField(help_text="Id of the default dialect.")


class FilterValueSuggestionSerializer(serializers.Serializer):
    """One suggested right-hand-side value for a field."""

    value = serializers.CharField(
        help_text="Literal to insert into the expression (quoted by the editor)."
    )
    label = serializers.CharField(help_text="Human-readable label.")
    id = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="Underlying id, for actor values; absent for enums/states.",
    )
    aliases = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text=(
            "Every other spelling that resolves to the same entry (username, "
            "e-mail). Published so the set the editor offers is exactly the set "
            "the server accepts."
        ),
    )


class FilterFieldSerializer(serializers.Serializer):
    """One filterable field: its type and the operators the dialect accepts."""

    name = serializers.CharField()
    type = serializers.CharField(help_text="Attribute value type.")
    kind = serializers.CharField(help_text="'core', an attribute kind, or 'pseudo'.")
    operators = serializers.ListField(child=serializers.CharField())
    values = FilterValueSuggestionSerializer(
        many=True,
        required=False,
        help_text=(
            "Advisory value suggestions for the editor's completion: workflow "
            "states, enum options, boolean literals or the workspace actor set. "
            "Empty for free-text fields. The parser/compiler stay the authority, "
            "so a stale suggestion cannot widen what a filter reaches."
        ),
    )


class FilterLimitsSerializer(serializers.Serializer):
    """Parser ceilings applied before any ORM path is derived."""

    max_expression_length = serializers.IntegerField()
    max_depth = serializers.IntegerField()
    max_terms = serializers.IntegerField()


class FilterCapabilitiesResponseSerializer(serializers.Serializer):
    """Body of ``GET /api/v1/filters/capabilities/``."""

    item_type = serializers.CharField()
    dialect = serializers.CharField(help_text="Id of the dialect in effect.")
    dialects = FilterDialectSerializer(many=True)
    fields = FilterFieldSerializer(many=True)
    limits = FilterLimitsSerializer()


class FilterIssueSerializer(serializers.Serializer):
    """One structured problem with a filter expression."""

    code = serializers.CharField(help_text="Stable FILTER_* code.")
    message = serializers.CharField()
    position = serializers.IntegerField(
        help_text="0-based character offset of the offending token."
    )
    length = serializers.IntegerField(
        help_text="Span length; 0 when the position marks a single character."
    )


class FilterValidationResponseSerializer(serializers.Serializer):
    """Body of ``POST /api/v1/filters/validate/``.

    A rejected expression is a 200 with ``valid: false``: the expression is the
    subject of the request, not a malformed request.
    """

    valid = serializers.BooleanField()
    issues = FilterIssueSerializer(many=True)


class FilterValidateRequestSerializer(serializers.Serializer):
    """Body of ``POST /api/v1/filters/validate/``."""

    workspace_id = serializers.UUIDField()
    item_type = serializers.CharField(default="Requirement")
    filter = serializers.CharField(allow_blank=False, max_length=512)
    dialect = serializers.CharField(required=False, allow_blank=True)

    def validate_dialect(self, value: str) -> str:
        return value or DEFAULT_DIALECT_ID


class FilterDialectsView(APIView):
    """``GET /api/v1/filters/dialects/`` — the registered languages."""

    @extend_schema(
        tags=["filters"],
        summary="List the registered filter dialects",
        responses={200: FilterDialectsResponseSerializer},
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return Response(
            {"dialects": FilterService().dialects(), "default": DEFAULT_DIALECT_ID}
        )


class FilterCapabilitiesView(APIView):
    """``GET /api/v1/filters/capabilities/?workspace_id=&item_type=``."""

    @extend_schema(
        tags=["filters"],
        summary="Field/operator matrix for one artifact type",
        parameters=[
            OpenApiParameter(
                "workspace_id",
                OpenApiTypes.UUID,
                OpenApiParameter.QUERY,
                required=True,
                description="Workspace whose attribute definition is used.",
            ),
            OpenApiParameter(
                "item_type",
                OpenApiTypes.STR,
                OpenApiParameter.QUERY,
                required=True,
                description="One of the eight table item types.",
            ),
        ],
        responses={
            200: FilterCapabilitiesResponseSerializer,
            400: OpenApiResponse(
                description="Missing/invalid workspace_id or item_type."
            ),
            403: OpenApiResponse(description="The caller has no read role."),
        },
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        workspace_id, error = parse_workspace_id(
            request.query_params.get("workspace_id"), lang
        )
        if error is not None:
            return error
        item_type = request.query_params.get("item_type") or "Requirement"
        try:
            ctx = get_auth_context(request)
            payload = FilterService().capabilities(ctx, workspace_id, item_type)
        except FilterError as exc:
            return filter_error_response(exc, lang)
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001 — mapped uniformly
            return _service_error_response(exc, lang)
        return Response(payload)


class FilterValidateView(APIView):
    """``POST /api/v1/filters/validate/`` — parse an expression, no rows read."""

    @extend_schema(
        tags=["filters"],
        summary="Validate a filter expression (no query executed)",
        request=FilterValidateRequestSerializer,
        responses={
            200: FilterValidationResponseSerializer,
            400: OpenApiResponse(description="Malformed request body."),
            403: OpenApiResponse(description="The caller has no read role."),
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        ser = FilterValidateRequestSerializer(data=request.data)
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
        try:
            ctx = get_auth_context(request)
            payload = FilterService().validate(
                ctx,
                data["workspace_id"],
                data.get("item_type") or "Requirement",
                data["filter"],
                data.get("dialect"),
            )
        except ValidationError as exc:
            return _service_error_response(exc, lang)
        except Exception as exc:  # noqa: BLE001 — mapped uniformly
            return _service_error_response(exc, lang)
        return Response(payload)
