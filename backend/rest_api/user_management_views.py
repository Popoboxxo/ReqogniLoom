"""
Multi-user management — REST adapter (multi-user management design spec).

Endpoints:
    GET  /api/v1/users/                       — list users (tenant-scoped, tenant-admin)
    POST /api/v1/users/                       — create user (tenant-admin)
    POST /api/v1/users/<uuid:pk>/activate/    — activate (tenant-admin)
    POST /api/v1/users/<uuid:pk>/deactivate/  — deactivate (tenant-admin, last-admin protected)
    POST   /api/v1/users/<uuid:pk>/tenant-admin/ — grant tenant-admin (tenant-admin)
    DELETE /api/v1/users/<uuid:pk>/tenant-admin/ — revoke tenant-admin (tenant-admin, last-admin protected)

Thin HTTP-translation layer: delegates all logic to
:class:`UserAccountService` / :class:`AuthorizationService` (ADR-01, no
model access from views).
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from application.base import ServiceBase
from audit.models import AuditEntry
from auth_tenancy.context import AuthContext
from auth_tenancy.errors import PermissionDenied
from auth_tenancy.rest import HasOperationPermission
from auth_tenancy.services import AuthorizationService
from auth_tenancy.services.authorization import LastAdminError
from auth_tenancy.services.user_account import UserAccountService
from rest_api.serializers import StandardPagination, build_error_response

# No `from persistence.models import User` here on purpose (ADR-01 / REQ-066):
# this module must stay free of direct model access/imports, so the "user"
# objects below are typed loosely (``Any``) and reached exclusively through
# `UserAccountService` (see rest_api/tests/test_architecture.py). Absence of a
# row after a service call is caught via `ObjectDoesNotExist` — the common
# base class of every `Model.DoesNotExist`, so no model import is needed for
# that either.


def _user_to_dict(user: Any, *, is_tenant_admin: bool = False) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "username": user.username,
        "email": user.email,
        "is_active": user.is_active,
        "is_tenant_admin": is_tenant_admin,
    }


class TenantUserSerializer(serializers.Serializer):
    """Row shape returned by every :class:`UserViewSet` action (#1388/F5).

    Mirrors :func:`_user_to_dict` exactly — the five columns the view emits,
    including the computed ``is_tenant_admin`` flag. Declared here (not as a
    view ``serializer_class``) because the create body has a different shape;
    both are wired per handler with ``@extend_schema``.
    """

    id = serializers.UUIDField(read_only=True)
    username = serializers.CharField(read_only=True)
    email = serializers.EmailField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    is_tenant_admin = serializers.BooleanField(read_only=True)


class TenantUserCreateSerializer(serializers.Serializer):
    """Request body for ``POST /api/v1/users/`` (tenant-admin only)."""

    username = serializers.CharField()
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)


def _err(code: str, message: str, http_status: int) -> Response:
    """Build an error Response in the single project-wide envelope.

    Delegates to :func:`rest_api.serializers.build_error_response`
    (REQ-L2-RA-009), so the body is::

        {"error": {"code": ..., "message": ..., "details": []}}

    Until the 2026-08-27 system audit (P1 item 13) this helper emitted a flat
    ``{"error": "<code>", "message": ...}`` body — one of three competing error
    shapes across the REST surface. Only the nesting changed here; every
    ``code`` literal and message passed by the call sites below is untouched,
    so ``LAST_ADMIN``/``PERMISSION_DENIED``/... still identify the same cases.

    ``message`` is always passed explicitly rather than resolved from
    ``build_error_response``'s catalog: several codes used here (``LAST_ADMIN``,
    ``authentication_required``) are not in ``_ERROR_MESSAGES``, and the
    service-supplied text (e.g. ``LastAdminError``'s scope/identifier sentence,
    which the SPA parses) must survive verbatim.
    """
    return Response(
        build_error_response(code=code, message=message), status=http_status
    )


class UserViewSet(ViewSet):
    """REST ViewSet for tenant-admin user lifecycle management.

    Deliberately does not declare ``required_operation``: the workspace-scoped
    RBAC matrix (Admin/Editor/Viewer/Approver via :class:`UserRole`) does not
    apply here — a tenant-admin need not hold any workspace role. Every action
    below performs its own tenant-admin check via
    :meth:`AuthorizationService.is_tenant_admin` (:class:`TenantRole`), so
    ``HasOperationPermission`` is used purely as an authentication gate
    (mirrors ``WorkspaceMembersView`` / ``BackupListCreateView``).
    """

    permission_classes = [HasOperationPermission]

    #: INT-05 (AUD-2026-09-074): the list route used to return a bare array and
    #: ignored ``page``/``page_size``; it now uses the project-wide
    #: ``StandardPagination`` envelope like every other list route.
    pagination_class = StandardPagination

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._accounts = UserAccountService()
        self._authz = AuthorizationService()

    @staticmethod
    def _auth_context(request: Request) -> AuthContext | None:
        return getattr(request, "auth_context", None)

    @extend_schema(responses={200: TenantUserSerializer(many=True)})
    def list(self, request: Request, **kwargs: Any) -> Response:
        ctx = self._auth_context(request)
        if ctx is None:
            return _err("authentication_required", "Not authenticated", status.HTTP_401_UNAUTHORIZED)
        if not self._authz.is_tenant_admin(user_id=ctx.user_id, tenant_id=ctx.tenant_id):
            return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
        users = list(self._accounts.list_for_tenant(tenant_id=ctx.tenant_id))

        # INT-05 (AUD-2026-09-074): paginated via ``StandardPagination``. The
        # paginator is resolved *outside* any broad ``try/except`` so its own
        # exceptions propagate with their own status (``InvalidPageNumber`` 400
        # for ``page=0``/``abc``, ``NotFound`` 404 for a page beyond the last
        # one) rather than being swallowed into a 500 (the AUD-2026-09-073
        # mechanism).
        paginator: StandardPagination = self.pagination_class()
        page = paginator.paginate_queryset(users, request, view=self)
        if page is not None:
            # Per-row tenant-admin flag so the UI can render "Grant"/"Revoke"
            # correctly (rather than blindly offering both actions on every
            # row). N+1 `is_tenant_admin` calls, not a batched query — mirrors
            # the single-user-at-a-time pattern already used by every other
            # action in this ViewSet, and tenant user rosters are small
            # (multi-user management is not built for thousands of users per
            # tenant). Applied to the current page only, keeping the cost
            # O(page_size) instead of O(N).
            rows = [
                _user_to_dict(
                    u,
                    is_tenant_admin=self._authz.is_tenant_admin(user_id=u.id, tenant_id=ctx.tenant_id),
                )
                for u in page
            ]
            return paginator.get_paginated_response(rows)

        return Response(
            [
                _user_to_dict(
                    u,
                    is_tenant_admin=self._authz.is_tenant_admin(user_id=u.id, tenant_id=ctx.tenant_id),
                )
                for u in users
            ],
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=TenantUserCreateSerializer,
        responses={201: TenantUserSerializer},
    )
    def create(self, request: Request, **kwargs: Any) -> Response:
        ctx = self._auth_context(request)
        if ctx is None:
            return _err("authentication_required", "Not authenticated", status.HTTP_401_UNAUTHORIZED)
        is_admin = self._authz.is_tenant_admin(user_id=ctx.user_id, tenant_id=ctx.tenant_id)

        username = (request.data or {}).get("username")
        email = (request.data or {}).get("email")
        password = (request.data or {}).get("password")
        if not username or not email or not password:
            return _err("VALIDATION_ERROR", "username, email and password are required.", status.HTTP_400_BAD_REQUEST)

        try:
            user = self._accounts.create(
                actor_is_tenant_admin=is_admin,
                actor_tenant_id=ctx.tenant_id,
                tenant_id=ctx.tenant_id,
                username=username,
                email=email,
                password=password,
            )
        except PermissionDenied:
            return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
        except ValueError as exc:
            # `UserAccountService.create` documents `ValueError` as its
            # validation-failure contract (bad/duplicate username/email,
            # weak password). Anything else (DB errors, `Tenant.DoesNotExist`,
            # programming bugs) is NOT masked as a 400 here (fix round 1 /
            # I-3) — it propagates to the framework's normal 500 handler
            # instead of leaking raw internal exception text to the client.
            return _err("VALIDATION_ERROR", str(exc), status.HTTP_400_BAD_REQUEST)

        # Fix round 3 (C-4): the REST transport writes zero audit rows for
        # user-management actions, unlike MCP's `write_mcp_audit` calls in
        # `mcp_server/tools/users.py` — mirrors that tool's op/entity shape
        # exactly so a single audit query answers "who did this" across both
        # surfaces.
        ServiceBase._audit(
            ctx,
            operation=AuditEntry.OP_USER_CREATE,
            entity_type="User",
            entity_id=user.id,
            details={"username": user.username, "email": user.email},
        )

        return Response(_user_to_dict(user), status=status.HTTP_201_CREATED)

    def _resolve_user_pk(self, pk: str | UUID | None) -> UUID | None:
        """Coerce ``pk`` to a :class:`UUID`.

        The URL routes for this ViewSet use the ``<uuid:pk>`` path converter
        (see ``urls.py``), which already hands the view a ``UUID`` instance —
        unlike the DRF router's default lookup (used e.g. by ``ApiKeyViewSet``),
        which yields a plain string. Handle both so this stays correct
        regardless of how the route is wired.
        """
        if not pk:
            return None
        if isinstance(pk, UUID):
            return pk
        try:
            return UUID(pk)
        except (ValueError, AttributeError, TypeError):
            return None

    @extend_schema(request=None, responses={200: TenantUserSerializer})
    def activate(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        ctx = self._auth_context(request)
        if ctx is None:
            return _err("authentication_required", "Not authenticated", status.HTTP_401_UNAUTHORIZED)
        target_id = self._resolve_user_pk(pk)
        if target_id is None:
            return _err("NOT_FOUND", "Invalid user id.", status.HTTP_404_NOT_FOUND)
        is_admin = self._authz.is_tenant_admin(user_id=ctx.user_id, tenant_id=ctx.tenant_id)
        try:
            self._accounts.activate(
                actor_is_tenant_admin=is_admin,
                actor_tenant_id=ctx.tenant_id,
                target_user_id=target_id,
            )
        except PermissionDenied:
            return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
        except ObjectDoesNotExist:
            return _err("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
        ServiceBase._audit(
            ctx,
            operation=AuditEntry.OP_USER_ACTIVATE,
            entity_type="User",
            entity_id=target_id,
        )
        try:
            user = self._accounts.get(user_id=target_id)
        except ObjectDoesNotExist:
            return _err("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
        target_is_admin = self._authz.is_tenant_admin(user_id=target_id, tenant_id=ctx.tenant_id)
        return Response(_user_to_dict(user, is_tenant_admin=target_is_admin), status=status.HTTP_200_OK)

    @extend_schema(request=None, responses={200: TenantUserSerializer})
    def deactivate(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        ctx = self._auth_context(request)
        if ctx is None:
            return _err("authentication_required", "Not authenticated", status.HTTP_401_UNAUTHORIZED)
        target_id = self._resolve_user_pk(pk)
        if target_id is None:
            return _err("NOT_FOUND", "Invalid user id.", status.HTTP_404_NOT_FOUND)
        is_admin = self._authz.is_tenant_admin(user_id=ctx.user_id, tenant_id=ctx.tenant_id)
        try:
            self._accounts.deactivate(
                actor_is_tenant_admin=is_admin,
                actor_tenant_id=ctx.tenant_id,
                target_user_id=target_id,
            )
        except PermissionDenied:
            return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
        except LastAdminError as exc:
            return _err("LAST_ADMIN", str(exc), status.HTTP_409_CONFLICT)
        except ObjectDoesNotExist:
            return _err("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
        ServiceBase._audit(
            ctx,
            operation=AuditEntry.OP_USER_DEACTIVATE,
            entity_type="User",
            entity_id=target_id,
        )
        try:
            user = self._accounts.get(user_id=target_id)
        except ObjectDoesNotExist:
            return _err("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
        target_is_admin = self._authz.is_tenant_admin(user_id=target_id, tenant_id=ctx.tenant_id)
        return Response(_user_to_dict(user, is_tenant_admin=target_is_admin), status=status.HTTP_200_OK)

    @extend_schema(
        methods=["POST"],
        request=None,
        responses={
            200: inline_serializer(
                name="TenantAdminGrantResponse",
                fields={"granted": serializers.BooleanField()},
            )
        },
    )
    @extend_schema(
        methods=["DELETE"],
        request=None,
        responses={
            200: inline_serializer(
                name="TenantAdminRevokeResponse",
                fields={"revoked": serializers.BooleanField()},
            )
        },
    )
    def tenant_admin(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """Combined handler for POST (grant) / DELETE (revoke), routed as
        one action since both share the same URL (see urls.py)."""
        ctx = self._auth_context(request)
        if ctx is None:
            return _err("authentication_required", "Not authenticated", status.HTTP_401_UNAUTHORIZED)
        target_id = self._resolve_user_pk(pk)
        if target_id is None:
            return _err("NOT_FOUND", "Invalid user id.", status.HTTP_404_NOT_FOUND)
        is_admin = self._authz.is_tenant_admin(user_id=ctx.user_id, tenant_id=ctx.tenant_id)

        if request.method == "POST":
            try:
                self._authz.assign_tenant_admin(
                    actor_is_tenant_admin=is_admin,
                    target_user_id=target_id,
                    tenant_id=ctx.tenant_id,
                    assigned_by_user_id=ctx.user_id,
                )
            except PermissionDenied:
                return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
            except ObjectDoesNotExist:
                return _err("NOT_FOUND", "User not found.", status.HTTP_404_NOT_FOUND)
            ServiceBase._audit(
                ctx,
                operation=AuditEntry.OP_USER_ASSIGN_TENANT_ADMIN,
                entity_type="TenantRole",
                entity_id=target_id,
            )
            return Response({"granted": True}, status=status.HTTP_200_OK)

        try:
            self._authz.revoke_tenant_admin(
                actor_is_tenant_admin=is_admin, target_user_id=target_id, tenant_id=ctx.tenant_id
            )
        except PermissionDenied:
            return _err("PERMISSION_DENIED", "tenant-admin role required.", status.HTTP_403_FORBIDDEN)
        except LastAdminError as exc:
            return _err("LAST_ADMIN", str(exc), status.HTTP_409_CONFLICT)
        ServiceBase._audit(
            ctx,
            operation=AuditEntry.OP_USER_REVOKE_TENANT_ADMIN,
            entity_type="TenantRole",
            entity_id=target_id,
        )
        return Response({"revoked": True}, status=status.HTTP_200_OK)


__all__ = ["UserViewSet"]
