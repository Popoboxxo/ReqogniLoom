"""REST surface for comments and notifications (Menschen-im-System spec §4/§5).

Layer 3 only: every read and write is delegated to a Layer-2 service
(ADR-01). This module deliberately contains no ORM access — the rest_api
ratchet enforces that.

Notifications have intentionally **no** MCP counterpart: agents do not read a
notification center, so the notification feed is a human-facing surface only.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    set_override,
)
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from application.comment_service import CommentService
from application.notification_service import NotificationService
from persistence.errors import NotFoundError, PermissionDeniedError, ValidationError
from rest_api.auth_enforcer import get_auth_context
from rest_api.serializers import (
    CommentSerializer,
    NotificationListResponseSerializer,
    NotificationSerializer,
    build_error_response,
    detect_lang,
)
from rest_api.views import BaseEntityViewSet, _service_error_response

logger = logging.getLogger(__name__)


def _method_not_allowed(request: Request, message: str) -> Response:
    """Return a clean 405 for a registered route this ViewSet does not implement.

    ``BaseEntityViewSet`` declares the full CRUD surface so every subclass and
    the DRF router share one interface, but a ViewSet that implements only a
    subset would otherwise fall through to the base ``NotImplementedError``
    stub, which DRF surfaces as an HTML 500 (the #235 regression class). A
    route the resource genuinely does not support must answer 405 instead.
    """
    return Response(
        build_error_response("VALIDATION_ERROR", detect_lang(request), message=message),
        status=status.HTTP_405_METHOD_NOT_ALLOWED,
    )


class ArtifactCommentsView(APIView):
    """``/api/v1/artifacts/<artifact_id>/comments/`` — list and create.

    ``artifact_id`` arrives as a :class:`uuid.UUID` (the route in
    ``rest_api/urls.py`` uses Django's ``<uuid:...>`` path converter), so the
    two handlers coerce with ``UUID(str(...))``. ``UUID(uuid_obj)`` raises
    ``AttributeError``, which the outer ``except Exception`` turned into an
    unhandled 500 on *every* real request to this endpoint (the unit tests
    called the view with a plain string through ``APIRequestFactory``, so the
    gap was invisible); found while adding the #820 comment regression tests.

    The class is a plain ``APIView``, so it has no ``serializer_class`` for
    drf-spectacular to discover — the shapes are therefore declared explicitly
    on each handler. Both handlers do run :class:`CommentSerializer`, so there
    was never a reason for this view to sit on the untyped allowlist.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="include_resolved",
                type=bool,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Include resolved comments (default true). Pass ``false`` "
                    "to list only the open ones."
                ),
            ),
        ],
        responses={200: CommentSerializer(many=True)},
    )
    def get(self, request: Request, artifact_id: str, **kwargs: Any) -> Response:
        """List an artifact's comments, oldest first."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            include_resolved = request.query_params.get("include_resolved", "true").lower() != "false"
            rows = CommentService().list_for_artifact(
                UUID(str(artifact_id)), ctx, include_resolved=include_resolved
            )
            return Response(CommentSerializer(rows, many=True).data)
        except Exception as exc:
            logger.exception("ArtifactCommentsView.get: unhandled exception")
            return _service_error_response(exc, lang)

    @extend_schema(
        request=CommentSerializer,
        responses={201: CommentSerializer},
    )
    def post(self, request: Request, artifact_id: str, **kwargs: Any) -> Response:
        """Create a comment on the artifact."""
        lang = detect_lang(request)
        serializer = CommentSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                build_error_response(
                    "VALIDATION_ERROR",
                    lang,
                    details=[{"field": k, "errors": v} for k, v in serializer.errors.items()],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            ctx = get_auth_context(request)
            comment = CommentService().create_comment(
                artifact_id=UUID(str(artifact_id)),
                text=serializer.validated_data["text"],
                ctx=ctx,
            )
            return Response(CommentSerializer(comment).data, status=status.HTTP_201_CREATED)
        except Exception as exc:
            logger.exception("ArtifactCommentsView.post: unhandled exception")
            return _service_error_response(exc, lang)


class CommentViewSet(BaseEntityViewSet):
    """``/api/v1/comments/<pk>/`` — resolve and delete.

    Listing and creating comments happen on the artifact sub-route
    (``ArtifactCommentsView``), so the flat collection/detail CRUD routes the
    router wires from ``BaseEntityViewSet`` are explicitly unsupported (405)
    rather than unhandled (500).
    """

    serializer_class = CommentSerializer

    # #2298: the router wires this GET, but the view answers 405 by design
    # (comments are listed per artifact). Publish nothing instead of a
    # contract that can never be satisfied; the 405 behaviour is unchanged.
    @extend_schema(exclude=True)
    def list(self, request: Request, **kwargs: Any) -> Response:
        """GET /api/v1/comments/ — not a supported route."""
        return _method_not_allowed(
            request,
            "Comments are listed per artifact at /api/v1/artifacts/<artifact_id>/comments/.",
        )

    def create(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/comments/ — not a supported route."""
        return _method_not_allowed(
            request,
            "Comments are created per artifact at /api/v1/artifacts/<artifact_id>/comments/.",
        )

    # #2298: registered route, deliberately 405 — never publish it.
    @extend_schema(exclude=True)
    def retrieve(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """GET /api/v1/comments/<pk>/ — not a supported route."""
        return _method_not_allowed(
            request,
            "A single comment is not exposed. List the artifact's comments instead.",
        )

    # #2298: registered route, deliberately 405 — never publish it. Comments are
    # immutable (the resolve action is the only mutation), so a published PATCH
    # would advertise an operation that can never succeed.
    @extend_schema(exclude=True)
    def partial_update(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """PATCH /api/v1/comments/<pk>/ — comments are immutable."""
        return _method_not_allowed(
            request,
            "Comments cannot be edited. POST .../resolve/ to mark one resolved.",
        )

    @action(detail=True, methods=["post"])
    def resolve(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """POST /api/v1/comments/<pk>/resolve/ — mark the comment resolved."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            comment = CommentService().resolve_comment(UUID(str(pk)), ctx)
            return Response(CommentSerializer(comment).data)
        except Exception as exc:
            logger.exception("CommentViewSet.resolve: unhandled exception")
            return _service_error_response(exc, lang)

    def destroy(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """DELETE /api/v1/comments/<pk>/ — author or admin only."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            CommentService().delete_comment(UUID(str(pk)), ctx)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Exception as exc:
            logger.exception("CommentViewSet.destroy: unhandled exception")
            return _service_error_response(exc, lang)


#: Fallback when ``?limit=`` is absent or unparsable. The service clamps the
#: effective value to 200 regardless.
DEFAULT_NOTIFICATION_LIMIT = 50

#: 200 body of ``GET /api/v1/notifications/``. ``many=False`` is mandatory:
#: drf-spectacular's list-view heuristic answers "list" for the ViewSet
#: ``list`` action and would otherwise publish an *array* of envelopes instead
#: of the single ``{notifications, unread_count}`` object the handler answers
#: (#2298). Same escape hatch as ``metrics_views._METRICS_RESPONSE``.
_NOTIFICATION_LIST_RESPONSE = NotificationListResponseSerializer()
set_override(_NOTIFICATION_LIST_RESPONSE, "many", False)


class NotificationViewSet(BaseEntityViewSet):
    """``/api/v1/notifications/`` — the caller's own notification feed.

    Not paginated: this is a capped feed for a dropdown, not a browsable
    collection. The list response carries the unread count so the bell needs a
    single round trip.

    The feed is read-only: notifications are generated by the system, never
    created or mutated through the CRUD surface, so ``create``/``retrieve``/
    ``partial_update``/``destroy`` answer 405 instead of falling through to the
    base ``NotImplementedError`` stub (500).
    """

    serializer_class = NotificationSerializer

    #: #2298: the feed never paginates — it is a capped dropdown list. Keeping
    #: the inherited ``StandardPagination`` made the OpenAPI document wrap the
    #: ``{notifications, unread_count}`` envelope in a second pagination object
    #: (``PaginatedNotificationListResponseList``), promising a paged
    #: collection that does not exist. ``None`` changes nothing at runtime: the
    #: handler builds the body literally.
    pagination_class = None

    def create(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/notifications/ — notifications are system-generated."""
        return _method_not_allowed(
            request,
            "Notifications are generated by the system and cannot be created.",
        )

    # #2298: registered route, deliberately 405 — never publish it.
    @extend_schema(exclude=True)
    def retrieve(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """GET /api/v1/notifications/<pk>/ — not a supported route."""
        return _method_not_allowed(
            request,
            "A single notification is not exposed. List the feed instead.",
        )

    def partial_update(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """PATCH /api/v1/notifications/<pk>/ — use the read action instead."""
        return _method_not_allowed(
            request,
            "Notifications cannot be edited. POST .../read/ to mark one read.",
        )

    def destroy(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """DELETE /api/v1/notifications/<pk>/ — not a supported route."""
        return _method_not_allowed(
            request,
            "Notifications cannot be deleted.",
        )

    @extend_schema(
        responses={
            200: _NOTIFICATION_LIST_RESPONSE,
            401: OpenApiResponse(description="Authentication required."),
        },
        description=(
            "The caller's own notification feed plus the unread count. Not "
            "paginated: a capped dropdown feed, not a browsable collection."
        ),
    )
    def list(self, request: Request, **kwargs: Any) -> Response:
        """GET /api/v1/notifications/ — own notifications plus the unread count."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            unread_only = request.query_params.get("unread_only", "").lower() == "true"
            try:
                limit = int(request.query_params.get("limit", DEFAULT_NOTIFICATION_LIMIT))
            except (TypeError, ValueError):
                limit = DEFAULT_NOTIFICATION_LIMIT

            service = NotificationService()
            rows = service.list_for_user(ctx, unread_only=unread_only, limit=limit)
            return Response(
                {
                    "notifications": NotificationSerializer(rows, many=True).data,
                    "unread_count": service.unread_count(ctx),
                }
            )
        except Exception as exc:
            logger.exception("NotificationViewSet.list: unhandled exception")
            return _service_error_response(exc, lang)

    @action(detail=True, methods=["post"])
    def read(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """POST /api/v1/notifications/<pk>/read/ — mark one notification read."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            row = NotificationService().mark_read(UUID(str(pk)), ctx)
            return Response(NotificationSerializer(row).data)
        except Exception as exc:
            logger.exception("NotificationViewSet.read: unhandled exception")
            return _service_error_response(exc, lang)

    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request: Request, **kwargs: Any) -> Response:
        """POST /api/v1/notifications/mark-all-read/ — mark the whole feed read."""
        lang = detect_lang(request)
        try:
            ctx = get_auth_context(request)
            return Response({"marked": NotificationService().mark_all_read(ctx)})
        except Exception as exc:
            logger.exception("NotificationViewSet.mark_all_read: unhandled exception")
            return _service_error_response(exc, lang)


__all__ = [
    "DEFAULT_NOTIFICATION_LIMIT",
    "ArtifactCommentsView",
    "CommentViewSet",
    "NotificationViewSet",
]
