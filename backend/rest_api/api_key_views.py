"""
COMP-RA-001 — ApiKeyViewSet (REQ-L3-AT001-003).

REST endpoints for API key lifecycle (create / list / revoke).

Architecture:
  Uses AuthenticationService from auth_tenancy for all operations.
  Standardised auth error handling via AuthTenancyAuthentication.

Error shape:
  Every failure uses the single project-wide envelope built by
  ``rest_api.serializers.build_error_response`` (REQ-L2-RA-009)::

      {"error": {"code": "...", "message": "...", "details": []}}

  This module previously emitted a flat ``{"error": "<code>", "message": ...}``
  body, which was one of three competing error shapes in the REST surface
  (systemaudit 2026-08-27, P1 item 13). The ``code`` string literals and the
  human-readable messages are unchanged — only the nesting is.

Endpoints:
  GET    /api/v1/api-keys/         — list keys (metadata only)
  GET    /api/v1/api-keys/<pk>/    — retrieve one key (metadata only)
  POST   /api/v1/api-keys/         — create key (plaintext returned ONCE)
  DELETE /api/v1/api-keys/<pk>/    — revoke key
  POST   /api/v1/api-keys/purge-revoked/ — delete the caller's revoked keys
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from auth_tenancy.errors import AuthenticationFailed
from auth_tenancy.resource_scope import api_key_scope_creation_denial
from auth_tenancy.services import Operation, UserProfileService
from auth_tenancy.services.authentication import (
    ApiKeyLimitError,
    ApiKeyPolicyError,
    AuthenticationService,
)
from auth_tenancy.services.mfa import MfaService
from rest_api.api_key_serializers import (
    ApiKeyCreateResponseSerializer,
    ApiKeyCreateSerializer,
    ApiKeyErrorResponseSerializer,
    ApiKeyMetadataSerializer,
    ApiKeyPurgeResponseSerializer,
    ApiKeyUpdateSerializer,
)
from rest_api.serializers import (
    StandardPagination,
    build_error_response,
    detect_lang,
)

#: Request keys ``POST /api/v1/api-keys/`` understands is now defined by
#: :class:`rest_api.api_key_serializers.ApiKeyCreateSerializer`; it rejects
#: everything else instead of letting ``request.data.get(...)`` drop it (#916).
#: ``agent_identity`` was the dangerous case: it does not exist
#: (``principal_type`` + ``agent_label`` are the real fields), so the key
#: silently became a ``user`` principal.


class ApiKeyViewSet(ViewSet):
    """REST ViewSet for API key lifecycle management.

    list:    GET  /api/v1/api-keys/         — metadata-only listing
    retrieve:GET  /api/v1/api-keys/<pk>/    — metadata for one key
    create:  POST /api/v1/api-keys/         — create, plaintext returned once
    partial_update: PATCH /api/v1/api-keys/<pk>/ — toggle the capture right (#2456)
    destroy: DEL  /api/v1/api-keys/<pk>/    — revoke key
    purge_revoked: POST /api/v1/api-keys/purge-revoked/ — delete revoked keys

    Authentication: Bearer token (AuthTenancyAuthentication via DRF default classes).
    Permissions:  MINTING a key (POST) is workspace governance and requires the
                  ``admin`` RBAC role (#2601); listing/reading/revoking/updating
                  stays self-service for every role holding READ (#716). Keys
                  are scoped to the user — list/create return only the
                  authenticated user's keys.  Tenant isolation is implicit via
                  AuthenticationService which filters by user_id.

    RBAC gate (fix #716, tightened by #2601): a caller only ever
    creates/lists/reads/revokes THEIR OWN keys (see the ``user_id``-filtered
    service calls below), never another user's or a workspace's data.
    ``READ`` stays the operation for the self-service actions (even a Viewer may
    list and revoke their own credentials; an authenticated user with NO role
    anywhere remains denied because ``AuthorizationService.decide_access``
    denies READ for an empty role set). Creating a key, however, mints a new
    credential and is therefore admin governance (``ASSIGN_ROLE``, the same
    operation the capability gate below uses) instead of a content write:
    the QA matrix (#2601) showed editor/approver minting keys although the
    workspace permission definition reserves that capability for admins.
    Read-scoped keys remain bounded by the creator's own rights (#1608).

    Capability gate (#865): the ViewSet additionally declares
    ``required_scope_operation`` so that the *API-key scope* tier for
    create/revoke is ADMIN while the RBAC requirement for the self-service
    actions stays READ. The two are independent gates; see the property's
    docstring.
    """

    #: RBAC-matrix operation for the self-service actions. ``create`` narrows it
    #: further through the property below (#2601) instead of lowering the whole
    #: ViewSet to READ.
    _SELF_SERVICE_OPERATION = Operation.READ

    @property
    def required_operation(self) -> Operation:
        """RBAC-matrix operation for this request (#716, #2601).

        POST mints a credential, so it needs ``ASSIGN_ROLE`` (admin-only in the
        RBAC matrix, and the same operation the capability gate declares).
        Everything else keeps the historical self-service ``READ``: a caller
        manages only their own keys, and revoking/reading one's own credential
        must stay possible for every role.

        Read via ``getattr(self, "request", None)`` for the same reason as
        :attr:`required_scope_operation`: the permission classes look the
        attribute up with ``getattr(view, ..., None)``, which would swallow an
        ``AttributeError`` raised inside a property and silently fail open.
        """
        request = getattr(self, "request", None)
        if request is not None and request.method == "POST":
            return Operation.ASSIGN_ROLE
        return self._SELF_SERVICE_OPERATION

    #: INT-05 (AUD-2026-09-074): the endpoint used to return a bare array and
    #: ignored ``page``/``page_size`` entirely. It now uses the project-wide
    #: ``StandardPagination`` envelope, matching every other list route.
    pagination_class = StandardPagination

    @property
    def required_scope_operation(self) -> Operation | None:
        """Capability gate for the key's own scope (#865): governance on mutations.

        ``required_operation`` above keeps the self-service RBAC exemption for
        reads/revokes (#716); minting is admin-only since #2601. The capability
        gate is a separate question, and here the answer is governance —
        creating or revoking an API key is key management, and an API key may
        as well escalate itself:
        an AUTHOR-tier key could otherwise POST ``{"scope": "admin"}`` and mint
        a wider credential than itself (or revoke every key its owner holds).
        Mutations therefore require the ADMIN tier; reads stay readable by any
        tier.

        Read via ``getattr(self, "request", None)`` because
        ``RbacPermission``/``HasOperationPermission`` look this property up with
        ``getattr(view, ..., None)``, which would swallow an ``AttributeError``
        raised inside it and silently fail open.
        """
        request = getattr(self, "request", None)
        if request is not None and request.method in ("POST", "DELETE", "PUT", "PATCH"):
            return Operation.ASSIGN_ROLE
        return None

    # Uses global DEFAULT_AUTHENTICATION_CLASSES (AuthTenancyAuthentication)
    # and DEFAULT_PERMISSION_CLASSES (RbacPermission) from settings; the
    # ``required_operation`` property above overrides RbacPermission's
    # per-HTTP-method default per request (see rest_api.auth_enforcer.
    # RbacPermission.has_permission).
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._authn = AuthenticationService()

    # -- helpers -----------------------------------------------------------

    def _get_user_id(self, request: Request) -> str | None:
        """Extract the authenticated user's UUID from the auth context."""
        ctx = getattr(request, "auth_context", None)
        if ctx is None:
            return None
        return str(ctx.user_id)

    def _get_tenant_id(self, request: Request) -> str | None:
        """Extract the authenticated user's tenant UUID from the auth context."""
        ctx = getattr(request, "auth_context", None)
        if ctx is None:
            return None
        return str(ctx.tenant_id)

    # -- list (GET /api/v1/api-keys/) --------------------------------------

    @extend_schema(
        summary="List the caller's own API keys (self-scoped by design)",
        description=(
            "Returns only the caller's own keys — never another user's, even "
            "within the same tenant (#1716 / #1731). This is the deliberate "
            "self-service rule from #716: a Viewer may manage their own "
            "credentials, but the tenant's credential landscape is not "
            "readable through this route."
        ),
        responses=ApiKeyMetadataSerializer(many=True),
    )
    def list(self, request: Request, **kwargs: Any) -> Response:
        """Return metadata-only listing of the authenticated user's API keys.

        INT-05 (AUD-2026-09-074): paginated via ``StandardPagination``. The
        paginator is a DRF property resolved here; it raises ``InvalidPageNumber``
        (400) for a ``page`` that cannot be a page number (``page=0``,
        ``page=abc``, negative) and DRF's ``NotFound`` (404) only for a
        well-formed page beyond the last one. Both must therefore run *outside*
        any broad ``try/except`` that would turn them into a 500 (the
        AUD-2026-09-073 mechanism). The service call below cannot raise
        ``NotFound`` for a missing resource (a user's own key list is simply
        empty), so it stays inside its own narrow guard.
        """
        user_id = self._get_user_id(request)
        if user_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        from uuid import UUID
        keys = self._authn.list_api_keys(user_id=UUID(user_id))

        # PEP 8: resolved lazily to avoid a circular import at module load.
        paginator: StandardPagination = self.pagination_class()
        page = paginator.paginate_queryset(keys, request, view=self)
        if page is not None:
            return paginator.get_paginated_response(list(page))
        return Response(keys, status=status.HTTP_200_OK)

    # -- retrieve (GET /api/v1/api-keys/<pk>/) -----------------------------

    @extend_schema(
        summary="Read one of the caller's own API keys",
        description=(
            "Returns metadata for a key owned by the caller. A key belonging "
            "to another user (in this or another tenant) answers 404 — the "
            "lookup is scoped to the caller's own keys (#1731)."
        ),
        responses=ApiKeyMetadataSerializer,
    )
    def retrieve(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """Return metadata for a single API key owned by the caller.

        Mirrors :meth:`list` — the plaintext is never returned; it is only
        available once at creation time. Keys belonging to other users (and
        therefore other tenants) are never exposed: the lookup is scoped to the
        authenticated user's keys, so a foreign key id yields 404.

        Returns 200 with the key metadata, 404 if the key does not exist or is
        not owned by the caller, 401 if unauthenticated.
        """
        user_id = self._get_user_id(request)
        if user_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not pk:
            return Response(
                build_error_response(code="NOT_FOUND", message="Key ID is required."),
                status=status.HTTP_404_NOT_FOUND,
            )

        from uuid import UUID
        try:
            key_uuid = UUID(pk)
        except (ValueError, AttributeError):
            return Response(
                build_error_response(code="NOT_FOUND", message="Invalid key ID."),
                status=status.HTTP_404_NOT_FOUND,
            )

        keys = self._authn.list_api_keys(user_id=UUID(user_id))
        match = next((k for k in keys if k.get("id") == str(key_uuid)), None)
        if match is None:
            return Response(
                build_error_response(code="NOT_FOUND", message="Key not found."),
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(match, status=status.HTTP_200_OK)

    # -- create (POST /api/v1/api-keys/) -----------------------------------

    @extend_schema(
        request=ApiKeyCreateSerializer,
        responses={
            201: ApiKeyCreateResponseSerializer,
            400: OpenApiResponse(
                response=ApiKeyErrorResponseSerializer,
                description=(
                    "Validation failed. Exactly one problem keeps that "
                    "problem's own message; two or more answer "
                    "'Request validation failed.' with one details entry per "
                    "field (declaration order). A lone unknown field keeps its "
                    "historical {field, errors} detail entry."
                ),
            ),
        },
    )
    def create(self, request: Request, **kwargs: Any) -> Response:
        """Create a new API key and return its plaintext exactly once.

        Request body:
          { "name": "my-api-key-label" }

        Response (201):
          {
            "id": "<uuid>",
            "name": "my-api-key-label",
            "plaintext": "reqlo_<40 chars>",   // ONLY shown here, never again
            "warning": "Save this key now — it will not be shown again.",
            "principal_type": "user",
            "agent_label": "",
            "scope": "write"
          }

        Errors:
          400 — every field problem in ONE response (#1439): a missing or blank
                ``name``, an unknown request field (#916), an unknown scope
                value (#865), a malformed ``workspace_ids``/``expires_at``, and
                all agent-key lifecycle rules (scope, workspace fence, future
                timezone-aware expiry) are collected by
                :class:`~rest_api.api_key_serializers.ApiKeyCreateSerializer`.
                A single problem keeps its historical message; two or more
                answer ``"Request validation failed."`` with one ``details``
                entry per problem.
          400 — max active keys reached (service-level, unchanged)
          401 — not authenticated
          403 — read-scoped key (#917)
          403 — AUTHOR-tier key (#865): creating a key is key management and
                requires an ADMIN-scoped key, see ``required_scope_operation``
          403 — ``MFA_STEP_UP_REQUIRED_FOR_KEY`` (WP E3.6): a staff owner under
                ``MFA_STAFF_ENFORCEMENT=required`` whose session has no
                ``"otp"`` in ``amr``. Distinct from the 409 ``MFA_REQUIRED``
                (disable refuses to remove the factor).
          403 — ``PERMISSION_DENIED`` when the requested ``scope`` exceeds the
                creator's own effective rights (#1608): any tier above
                read-only requires ``write`` in at least one addressed
                workspace (the key's fence, or every workspace the owner holds
                a role in). Read-only scopes stay available to every role.
          400 — ``VALIDATION_ERROR`` with an ``expires_at`` field error when the
                same staff owner supplies no strictly future, timezone-aware
                ``expires_at`` (provisional ENT-E8 = A).

        Order (#917): the scope gate is a DRF permission check, so it runs
        before this view body and before validation. A read-scoped key
        therefore always gets 403 ``read-only``, never the 400
        "max active keys" — see ``RbacPermission`` (it evaluates the
        HTTP-method operation as well, so a lowered ``required_operation``
        never lowers the capability gate).

        The service-level agent rules in ``AuthenticationService.create_api_key``
        stay as defence in depth (#1439): the serializer answers first, the
        service still refuses a bad configuration if a caller reaches it
        another way.
        """
        user_id = self._get_user_id(request)
        tenant_id = self._get_tenant_id(request)
        if user_id is None or tenant_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # WP E3.6: a staff key implicitly carries its owner's authority for as
        # long as it lives, so creating one is a second-factor-protected action
        # under ``MFA_STAFF_ENFORCEMENT=required``. A password-only session (or
        # an API key, whose ``amr`` is empty by construction) must not be able
        # to mint a credential that outlives the second factor that is supposed
        # to guard it. Enforced here for the precise error code; the service
        # repeats the expires_at half as defence in depth.
        ctx = getattr(request, "auth_context", None)
        owner = UserProfileService().get_current_user(ctx) if ctx is not None else None
        if owner is not None and MfaService().step_up_required(
            owner, getattr(ctx, "amr", ())
        ):
            return Response(
                build_error_response(
                    "MFA_STEP_UP_REQUIRED_FOR_KEY",
                    lang=detect_lang(request),
                ),
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = ApiKeyCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                serializer.error_response_body(),
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = serializer.validated_data

        # #1608: the key may not carry a capability tier above its creator's own
        # effective rights — a Viewer must not be able to mint an ADMIN-tier
        # credential. This endpoint is the only surface that issues credentials
        # for an authenticated caller, so the bound lives here: the service has
        # no actor and cannot tell a self-service request from seeding/ops code
        # (see AuthenticationService.create_api_key's "Scope bound" note).
        scope_denial = api_key_scope_creation_denial(
            user_id=UUID(user_id),
            tenant_id=UUID(tenant_id),
            scope=data["scope"],
            workspace_ids=data["workspace_ids"],
        )
        if scope_denial is not None:
            return Response(
                build_error_response(code="PERMISSION_DENIED", message=scope_denial),
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            result = self._authn.create_api_key(
                user_id=UUID(user_id),
                tenant_id=UUID(tenant_id),
                name=data["name"],
                principal_type=data["principal_type"],
                agent_label=data["agent_label"],
                scope=data["scope"],
                workspace_ids=data["workspace_ids"],
                expires_at=data["expires_at"],
                tool_groups=data["tool_groups"],
                capture_enabled=data.get("capture_enabled", False),
            )
        except ApiKeyPolicyError as exc:
            # WP E3.6: a policy rejection names the offending field, so the 400
            # carries the project-wide {"field", "errors"} detail entry instead
            # of a bare message the client cannot place.
            details = (
                [{"field": exc.field, "errors": [str(exc)]}] if exc.field else []
            )
            return Response(
                build_error_response(
                    code="VALIDATION_ERROR", message=str(exc), details=details
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ApiKeyLimitError as exc:
            # #2463: the limit is not a dead end -- name the keys that occupy it
            # so the caller can revoke the oldest one and retry.
            return Response(
                build_error_response(
                    code="VALIDATION_ERROR",
                    message=str(exc),
                    details=[
                        {
                            "field": "keys",
                            "errors": [str(exc)],
                            "active_keys": exc.active_keys,
                        }
                    ],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ValueError as exc:
            return Response(
                build_error_response(code="VALIDATION_ERROR", message=str(exc)),
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "id": str(result.api_key_id),
                "name": result.name,
                "plaintext": result.plaintext,
                "warning": "Save this key now — it will not be shown again.",
                "principal_type": data["principal_type"],
                "agent_label": data["agent_label"],
                "scope": "write" if data["scope"] is None else data["scope"],
                # MCP-Modernisierung 6.2: catalogue curation only, echoed back
                # so a client can show what it just configured.
                "tool_groups": list(result.tool_groups),
            },
            status=status.HTTP_201_CREATED,
        )

    # -- partial_update (PATCH /api/v1/api-keys/<pk>/) ---------------------

    @extend_schema(
        request=ApiKeyUpdateSerializer,
        responses={
            200: ApiKeyMetadataSerializer,
            400: OpenApiResponse(
                response=ApiKeyErrorResponseSerializer,
                description="Unknown field or a non-boolean 'capture_enabled'.",
            ),
            404: OpenApiResponse(
                response=ApiKeyErrorResponseSerializer,
                description="Key not found or not owned by the caller.",
            ),
        },
    )
    def partial_update(
        self, request: Request, pk: str | None = None, **kwargs: Any
    ) -> Response:
        """Update the one mutable key property: the capture right (#2456).

        ``capture_enabled`` is a privacy switch (ADR-032), so its owner must be
        able to flip and audit it without a DB admin. Ownership is enforced by
        the service; a foreign or missing key answers 404 like
        :meth:`retrieve`/:meth:`destroy` so existence is never disclosed.

        Returns 200 with the updated metadata, 400 for an invalid body, 404 for
        a foreign/unknown key and 401 when unauthenticated.
        """
        user_id = self._get_user_id(request)
        if user_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not pk:
            return Response(
                build_error_response(code="NOT_FOUND", message="Key ID is required."),
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            key_uuid = UUID(pk)
        except (ValueError, AttributeError):
            return Response(
                build_error_response(code="NOT_FOUND", message="Invalid key ID."),
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = ApiKeyUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                build_error_response(
                    code="VALIDATION_ERROR",
                    details=[
                        {"field": field, "errors": errors}
                        for field, errors in serializer.errors.items()
                    ],
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            self._authn.set_api_key_capture_enabled(
                api_key_id=key_uuid,
                user_id=UUID(user_id),
                enabled=serializer.validated_data["capture_enabled"],
            )
        except AuthenticationFailed:
            # Missing key or wrong owner: same 404 as the read/revoke paths.
            return Response(
                build_error_response(code="NOT_FOUND", message="Key not found."),
                status=status.HTTP_404_NOT_FOUND,
            )

        match = next(
            (
                k
                for k in self._authn.list_api_keys(user_id=UUID(user_id))
                if k.get("id") == str(key_uuid)
            ),
            None,
        )
        return Response(match, status=status.HTTP_200_OK)

    # -- destroy (DELETE /api/v1/api-keys/<pk>/) ---------------------------

    @extend_schema(
        responses={204: OpenApiResponse(description="Key revoked.")},
    )
    def destroy(self, request: Request, pk: str | None = None, **kwargs: Any) -> Response:
        """Revoke an API key by its UUID.

        The key is immediately invalidated — subsequent requests using this key
        will receive 401 ``api_key_revoked``.

        Returns 204 with no body on success.
        Returns 404 if the key does not exist or does not belong to the user.
        """
        user_id = self._get_user_id(request)
        if user_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not pk:
            return Response(
                build_error_response(code="NOT_FOUND", message="Key ID is required."),
                status=status.HTTP_404_NOT_FOUND,
            )

        from uuid import UUID
        try:
            key_uuid = UUID(pk)
        except (ValueError, AttributeError):
            return Response(
                build_error_response(code="NOT_FOUND", message="Invalid key ID."),
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            self._authn.revoke_api_key(api_key_id=key_uuid, user_id=UUID(user_id))
        except AuthenticationFailed:
            # The service signals "missing key or wrong owner" with this typed
            # error; it is answered as 404 so key existence is not disclosed.
            # Any other exception is a real failure and must surface.
            return Response(
                build_error_response(code="NOT_FOUND", message="Key not found."),
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)

    # -- purge-revoked (POST /api/v1/api-keys/purge-revoked/) --------------

    @extend_schema(
        summary="Delete the caller's already-revoked API keys",
        request=None,
        responses={200: ApiKeyPurgeResponseSerializer},
        description=(
            "Hard-deletes only the caller's own keys whose ``revoked_at`` is set. "
            "Active (working) keys are never touched — revoke first — and another "
            "user's keys are invisible here. Revoking stays the audited soft step; "
            "purging clears the dead rows the list would otherwise keep forever. "
            "One audit entry per removed key records what was deleted."
        ),
    )
    @action(detail=False, methods=["post"], url_path="purge-revoked")
    def purge_revoked(self, request: Request, **kwargs: Any) -> Response:
        """Remove the caller's revoked key rows and report how many.

        Returns 200 ``{"deleted": N}`` (0 when there was nothing to purge —
        the call is idempotent). Only keys owned by the caller with
        ``revoked_at`` set are deleted; every active key survives. Request
        body is ignored.
        """
        user_id = self._get_user_id(request)
        if user_id is None:
            return Response(
                build_error_response(code="authentication_required", message="Not authenticated"),
                status=status.HTTP_401_UNAUTHORIZED,
            )

        removed = self._authn.purge_revoked_api_keys(user_id=UUID(user_id))
        self._write_purge_audit(user_id=user_id, removed=removed)
        return Response({"deleted": len(removed)}, status=status.HTTP_200_OK)

    @staticmethod
    def _write_purge_audit(*, user_id: str, removed: list[dict[str, object]]) -> None:
        """Record one audit entry per purged key — the append-only evidence.

        Mirrors the operator command ``revoke_api_key`` (same event, same
        non-secret metadata): the row is gone after the purge, so the audit
        trail is the only place that still names what was deleted.
        """
        if not removed:
            return

        # Deferred imports: audit is only needed on the purge path, and keeping
        # it out of module import time avoids a cycle via rest_api imports.
        from audit.events import AuditableOperationOccurred
        from audit.models import AuditEntry
        from audit.writer import get_writer

        writer = get_writer()
        for row in removed:
            writer.write(
                AuditableOperationOccurred(
                    actor=user_id,
                    actor_type=AuditEntry.ACTOR_TYPE_USER,
                    op=AuditEntry.OP_DELETE,
                    entity_type="ApiKey",
                    entity_id=UUID(str(row["id"])),
                    version=None,
                    change_reason="purge revoked API key",
                    details={
                        "origin": "rest",
                        "action": "purge_revoked_api_keys",
                        "owner_user_id": user_id,
                        "name": row["name"],
                        "scope": row["scope"],
                        "principal_type": row["principal_type"],
                        "revoked_at": row["revoked_at"],
                    },
                    ctx={"source": "rest"},
                )
            )
