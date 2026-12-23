"""REST surface for the ADR-019 generic suggestion inbox (WP4).

Routes, one service, one contract — the REST twin of the MCP
``suggestion.*`` tool group (WP3), both a thin adapter over the Layer-2 facade
``application.suggestion_service.SuggestionService`` (ADR-01):

    GET  /api/v1/suggestions/?workspace_id=<uuid>
    POST /api/v1/suggestions/<suggestion_id>/accept/
    POST /api/v1/suggestions/<suggestion_id>/reject/

``SuggestionService`` owns the lifecycle; this module does no domain work. It
resolves the authenticated ``AuthContext``, maps the service's exception
taxonomy onto the canonical error envelope (REQ-L2-RA-009) and returns the
serialized receipt. Accept/reject delegate to the existing per-kind domain path
(for ``trace_link`` the M2 ``confirm_proposed_link`` / ``discard_proposed_link``)
and never reimplement a state transition (ADR-019 Decision 2, Zusage 7(b)/(e)).

Scoping and permissions
-----------------------

* **Tenant** — the service arms the thread-local tenant context from ``ctx`` and
  reads through the tenant-scoped manager (RLS at the DB layer), so a foreign
  tenant's suggestion ids and workspace ids are simply absent, never a leak.
* **Workspace** — ``workspace_id`` is mandatory on the list (the flat
  ``?workspace_id=`` convention every other unscoped list endpoint uses) and
  scopes the caller's roles to it. On accept/reject the workspace is **derived
  from the suggestion row**, not from the request: the ``resource_scope``
  classification of ``SuggestionAcceptView``/``SuggestionRejectView``
  (``entity_key="suggestion"``, ``id_kwargs=("suggestion_id",)``) makes the
  object the authority, so a caller without a role in the suggestion's
  workspace is denied and a foreign tenant's id resolves to nothing (404). The
  views therefore do **not** parse a ``?workspace_id=`` scope hint — see
  ``suggestion_service``/``resource_scope`` for the resolution.
* **Role** — the global ``RbacPermission`` gate maps GET to ``Operation.READ``
  and POST to ``Operation.WRITE``, so a ``viewer`` may read the inbox but only an
  ``editor``/``approver``/``admin`` may accept/reject. The service re-asserts
  both, so the two transports cannot drift.

Error taxonomy (review finding ADR-019 ``003-01``, mirrored by MCP)
-------------------------------------------------------------------

The two ADR-019 anchors are registered in the shared
``rest_api.views._EXC_TO_HTTP``/``_EXC_TO_CODE`` map, but
:func:`_suggestion_error` deliberately **does not delegate** to
``rest_api.views._service_error_response``: that helper dispatches on the
*exact* exception type, so a ``ValidationError`` subclass such as
``SuggestionKindNotEnabledError`` (a dormant kind decided by mistake) would
degrade to a 500. ``_suggestion_error`` instead orders its ``isinstance``
checks so the two anchors win over their generic parent — the same policy
``rest_api.review_views._queue_error`` uses. The codes/statuses below are kept
in sync with the shared map by hand:

* ``AgentSelfConfirmError`` -> **403** ``PERMISSION_DENIED`` — an agent may not
  accept/reject its own proposal (Zusage 7(c)).
* ``ProducerContextRequiredError`` -> **409** ``PRODUCER_CONTEXT_REQUIRED`` —
  a non-agent/non-API-key production attempt fails closed (Zusage 7(f)).
* ``PermissionDeniedError`` -> 403, ``NotFoundError`` -> 404, any other
  ``ValidationError`` -> 400.
"""
from __future__ import annotations

import logging
from typing import Any

from drf_spectacular.utils import (
    OpenApiParameter,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ProducerContextRequiredError,
    ValidationError,
)
from application.capture_errors import (
    CaptureDisabledError,
    CaptureRateLimitedError,
    CaptureTextTooLongError,
    WorkspaceForbiddenError,
)
from application.capture_update import CaptureConflictError
from application.reaction_rules.engine import RULE_BLOCKED, RuleBlocked
from application.suggestion_service import SuggestionService
from application.trace_link_service import AgentSelfConfirmError
from rest_api.auth_enforcer import get_auth_context
from rest_api.query_params import parse_workspace_id
from rest_api.serializers_write_envelope import write_response_serializer
from rest_api.serializers import (
    StandardPagination,
    SuggestionCaptureSerializer,
    SuggestionSerializer,
    build_error_response,
    detect_lang,
)

logger = logging.getLogger(__name__)


def _suggestion_error(exc: Exception, lang: str) -> Response:
    """Map a service exception onto the canonical error envelope.

    Mirrors ``rest_api.review_views._queue_error`` and the MCP
    ``SuggestionToolGroup`` mapping. ``AgentSelfConfirmError`` and
    ``ProducerContextRequiredError`` are checked first because they are the two
    ADR-019 taxonomy anchors (403/409) — and because
    ``ProducerContextRequiredError`` is a ``ValidationError`` subclass that must
    not be swallowed by the generic 400 branch below.

    The capture taxonomy (ADR-032) is checked before its generic parents for the
    same exact-type reason: every one of those types is a ``ValidationError`` or
    ``PermissionDeniedError`` subclass, so without its own branch it would answer
    the parent's code and the client could not tell "switch is off" from "bad
    request".
    """
    if isinstance(exc, AgentSelfConfirmError):
        return Response(
            build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
            status=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, ProducerContextRequiredError):
        return Response(
            build_error_response(
                "PRODUCER_CONTEXT_REQUIRED", lang, message=str(exc)
            ),
            status=status.HTTP_409_CONFLICT,
        )
    if isinstance(exc, WorkspaceForbiddenError):
        return Response(
            build_error_response("WORKSPACE_FORBIDDEN", lang, message=str(exc)),
            status=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, CaptureTextTooLongError):
        return Response(
            build_error_response(
                "TEXT_TOO_LONG",
                lang,
                message=str(exc),
                details=getattr(exc, "details", None),
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    if isinstance(exc, CaptureRateLimitedError):
        return Response(
            build_error_response(
                "RATE_LIMITED",
                lang,
                message=str(exc),
                details=getattr(exc, "details", None),
            ),
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    if isinstance(exc, CaptureDisabledError):
        return Response(
            build_error_response("CAPTURE_DISABLED", lang, message=str(exc)),
            status=status.HTTP_409_CONFLICT,
        )
    if isinstance(exc, CaptureConflictError):
        # Plan P3: a stale ``base_version`` is a lost precondition — the human
        # must re-read the artifact, nothing was overwritten.
        return Response(
            build_error_response(
                "CONFLICT",
                lang,
                message=str(exc),
                details=getattr(exc, "details", None),
            ),
            status=status.HTTP_409_CONFLICT,
        )
    # ADR-032: "no usable provider" is the contract code LLM_UNAVAILABLE. The
    # type lives in the derivation module (it is not a ValidationError), so it
    # is imported locally rather than pulling that module into every import of
    # this one.
    from application.ai_derivation_service import LlmProviderUnavailableError

    if isinstance(exc, LlmProviderUnavailableError):
        return Response(
            build_error_response("LLM_UNAVAILABLE", lang, message=str(exc)),
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if isinstance(exc, PermissionDeniedError):
        return Response(
            build_error_response("PERMISSION_DENIED", lang, message=str(exc)),
            status=status.HTTP_403_FORBIDDEN,
        )
    if isinstance(exc, NotFoundError):
        return Response(
            build_error_response("NOT_FOUND", lang, message=str(exc)),
            status=status.HTTP_404_NOT_FOUND,
        )
    if isinstance(exc, ValidationError):
        # #2441: a validation failure may name the offending field (e.g. the
        # Requirement.type enum). Keep the canonical detail shape
        # (``details[0].field``) so a client can highlight the input instead of
        # parsing the message.
        code = RULE_BLOCKED if isinstance(exc, RuleBlocked) else "VALIDATION_ERROR"
        field = getattr(exc, "field", None)
        details = getattr(exc, "details", None)
        if field is not None:
            allowed = details.get("allowed") if isinstance(details, dict) else None
            entry: dict[str, Any] = {"field": field, "errors": [str(exc)]}
            if allowed is not None:
                entry["allowed"] = allowed
            details = [entry]
        return Response(
            build_error_response(
                code, lang, message=str(exc), details=details
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    # #697 (CWE-209): an unmapped failure's str() can carry SQL fragments.
    # The real cause goes to the log; the client gets the canonical localised
    # message — same policy as rest_api.review_views._queue_error.
    logger.exception("Suggestion request failed")
    return Response(
        build_error_response("INTERNAL_SERVER_ERROR", lang),
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


class SuggestionListView(APIView):
    """GET /api/v1/suggestions/ — the open suggestion inbox of a workspace.

    Query parameters:
        ``workspace_id`` (required, UUID) — the workspace whose inbox is read.
        ``page`` / ``page_size`` — standard offset pagination (25 default,
        100 max), the same ``StandardPagination`` envelope as ``/reviews/``.

    Responses: 200 with the ``count/next/previous/page_size/max_page_size/
    results`` envelope; 400 on a missing/malformed ``workspace_id``; 403
    without at least the ``viewer`` role. A foreign tenant's workspace answers
    an empty page, not a 404 — the tenant-scoped read simply cannot see it.

    Pagination and the row shape are declared, not inferred (#1388/F6): the
    class is a plain ``APIView``, so ``pagination_class`` alone would not make
    drf-spectacular emit the envelope. The ``many=True`` response serializer
    is what turns the paginator into the published envelope; ``page``/
    ``page_size`` are then contributed by ``StandardPagination`` itself
    (``get_schema_operation_parameters``), exactly like every other paginated
    route.
    """

    pagination_class = StandardPagination

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Workspace UUID whose open suggestion inbox is read.",
            ),
        ],
        responses={200: SuggestionSerializer(many=True)},
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        lang = detect_lang(request)
        workspace_id, error = parse_workspace_id(
            request.query_params.get("workspace_id"), lang
        )
        if error is not None:
            return error

        try:
            items = SuggestionService().list_open(
                workspace_id, get_auth_context(request)
            )
        except Exception as exc:  # noqa: BLE001 — mapped in _suggestion_error
            return _suggestion_error(exc, lang)

        paginator = self.pagination_class()
        page = paginator.paginate_queryset(items, request, view=None)
        results = page if page is not None else items
        if page is None:
            return Response(results)
        return paginator.get_paginated_response(results)


class SuggestionAcceptView(APIView):
    """POST /api/v1/suggestions/<suggestion_id>/accept/ — accept a suggestion.

    Delegates to ``SuggestionService.accept``: the per-kind adapter runs the
    real domain transition (for ``trace_link`` the M2 confirm) and only then
    stamps the receipt ``accepted`` with the server-set ``decided_by``/
    ``decided_at``. Idempotent for an already accepted suggestion.

    The workspace is derived from the suggestion row (object-derived
    authority, see the module docstring); no ``?workspace_id=`` scope hint is
    parsed here.

    Responses: 200 with the serialized receipt; 403 when an agent accepts its
    own proposal (``AgentSelfConfirmError``) or lacks the write role; 404 for a
    suggestion that does not exist in this tenant.
    """

    @extend_schema(
        request=None,
        responses={
            200: write_response_serializer(
                "SuggestionAcceptResponseSerializer", SuggestionSerializer
            )
        },
    )
    def post(
        self, request: Request, suggestion_id: str, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        try:
            result = SuggestionService().accept(
                suggestion_id, get_auth_context(request)
            )
        except Exception as exc:  # noqa: BLE001 — mapped in _suggestion_error
            return _suggestion_error(exc, lang)
        return Response(result)


class SuggestionRejectView(APIView):
    """POST /api/v1/suggestions/<suggestion_id>/reject/ — reject a suggestion.

    Delegates to ``SuggestionService.reject``: the per-kind adapter runs the
    existing discard path (for ``trace_link`` the M2 discard removes the
    *proposal link*, never the linked artifacts, Zusage 7(e)) and then stamps
    the receipt ``rejected``. The optional ``reason`` is read from the JSON body
    (falling back to ``?reason=``) and is stored as the audit ``change_reason``.

    Responses: 200 with the serialized receipt; 403 for an agent rejecting its
    own proposal or a caller without the write role; 404 for an unknown
    suggestion.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="reason",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Optional rejection reason. The JSON body's ``reason`` wins "
                    "when both are supplied."
                ),
            ),
        ],
        request=inline_serializer(
            name="SuggestionRejectBody",
            fields={
                "reason": serializers.CharField(
                    required=False,
                    allow_blank=True,
                    help_text="Stored as the audit change_reason.",
                )
            },
        ),
        responses={200: SuggestionSerializer},
    )
    def post(
        self, request: Request, suggestion_id: str, *args: Any, **kwargs: Any
    ) -> Response:
        lang = detect_lang(request)
        reason = _parse_reason(request)
        try:
            result = SuggestionService().reject(
                suggestion_id, get_auth_context(request), reason=reason
            )
        except Exception as exc:  # noqa: BLE001 — mapped in _suggestion_error
            return _suggestion_error(exc, lang)
        return Response(result)


class SuggestionCaptureView(APIView):
    """POST /api/v1/suggestions/capture/ — "text in, suggestions out".

    The REST twin of the MCP ``suggestion.capture`` tool (ADR-032). Both call
    ``application.capture_service.CaptureService.capture``; neither filters,
    redacts, dedups or prompts on its own, so the two transports cannot drift
    (listen-mode spec G3/G4).

    The credential rule is the *capture* right (decision D2), not the agent
    producer context: an API key with ``capture_enabled`` and a write-capable
    scope may call this, and still may not accept a suggestion.

    Responses: 200 with ``{created, skipped, request_id}``; 400 on a malformed
    body or ``TEXT_TOO_LONG``; 403 ``WORKSPACE_FORBIDDEN`` when the caller may
    not act in the workspace; 409 ``CAPTURE_DISABLED`` when the workspace switch
    is off and ``PRODUCER_CONTEXT_REQUIRED`` when the key lacks the right; 429
    ``RATE_LIMITED`` for either quota; 503 ``LLM_UNAVAILABLE`` when no usable
    provider is configured.
    """

    @extend_schema(
        request=SuggestionCaptureSerializer,
        responses={
            200: inline_serializer(
                name="SuggestionCaptureResult",
                fields={
                    "created": serializers.ListField(
                        child=serializers.UUIDField(),
                        help_text="Ids of the created open suggestions.",
                    ),
                    "skipped": inline_serializer(
                        name="SuggestionCaptureSkipped",
                        fields={
                            "duplicate": serializers.IntegerField(),
                            "filtered": serializers.IntegerField(),
                            "invalid": serializers.IntegerField(),
                            "redacted": serializers.IntegerField(),
                        },
                    ),
                    "request_id": serializers.CharField(),
                },
            )
        },
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        from application.capture_service import CaptureService

        lang = detect_lang(request)
        serializer = SuggestionCaptureSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    message="Invalid capture request.",
                    details=[
                        {field: [str(item) for item in errors]}
                        for field, errors in serializer.errors.items()
                    ],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = serializer.validated_data

        try:
            result = CaptureService().capture(
                get_auth_context(request),
                workspace_id=data["workspace_id"],
                text=data["text"],
                client=data["client"],
                source_session=data.get("source_session") or "",
                message_id=data.get("message_id") or "",
                idempotency_key=data.get("idempotency_key") or "",
            )
        except Exception as exc:  # noqa: BLE001 — mapped in _suggestion_error
            return _suggestion_error(exc, lang)
        return Response(result)


def _parse_reason(request: Request) -> str:
    """Read the optional rejection reason from the JSON body or ``?reason=``.

    The body wins; an empty/blank value falls back to the query parameter so a
    client may send either. The value is never trusted for anything but the
    audit ``change_reason`` — it does not influence the domain transition.
    """
    reason = ""
    data = getattr(request, "data", None)
    if isinstance(data, dict):
        reason = str(data.get("reason") or "").strip()
    if not reason:
        reason = str(request.query_params.get("reason") or "").strip()
    return reason


__all__ = [
    "SuggestionAcceptView",
    "SuggestionCaptureView",
    "SuggestionListView",
    "SuggestionRejectView",
]
