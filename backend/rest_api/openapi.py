"""
COMP-RA-005 OpenApiGenerator — drf-spectacular OpenAPI-3.0 schema + Swagger UI.

leaf_id : COMP-RA-005
req_id  : REQ-L2-RA-002 (OpenAPI spec + Swagger-UI)
          REQ-L3-RA005-001, REQ-L3-RA005-002, REQ-L3-RA005-003

Architecture:
  docs/se/L1/Gesamtsystem/L2/RestApiAdapterSystem/Components/
    COMP-RA-005_OpenApiGenerator/L3_COMP-RA-005_OpenApiGenerator_Architecture.md

Interfaces:
  IF-RA-EXT-OUT-002  -> /api/v1/schema/          (OpenAPI-3.0 JSON)
  IF-RA-EXT-OUT-003  -> /api/v1/schema/swagger-ui/ (Swagger UI HTML)
  IF-RA-INT-005      -> COMP-RA-001 (EndpointRegistry — implicit via DRF router)
  IF-RA-INT-006      -> COMP-RA-002 (SerializerSchemas — implicit via DRF introspection)

Design:
  - drf-spectacular handles OpenAPI generation from registered ViewSets.
  - Schema endpoint is accessible without authentication (REQ-L3-RA005-001 AC).
  - Swagger-UI is accessible without authentication (REQ-L3-RA005-002 AC).
  - Security scheme (Bearer Token) is defined in SPECTACULAR_SETTINGS.
  - This module wires custom drf-spectacular hooks for standardized error schemas.
  - 405 and 415 are declared explicitly in :data:`COMMON_ERROR_RESPONSES`:
    DRF may raise both, but it does not emit the canonical error envelope on
    its own — ``reqogniloom_exception_handler`` does (API-006). Statuses with
    operation-specific meaning (409/412/429/503) are never declared globally;
    they stay per-operation (see ``rest_api.conditional_requests`` / #1397).
  - :func:`enforce_common_error_responses` also publishes the live application
    version (``reqogniloom.version.get_app_version``) as ``info.version``,
    overriding the hard-coded fallback in settings (R2A-002).

INT-06 (systemaudit 2026-09, findings 075/077/090):
  - ``ErrorBodySerializer`` documents ``request_id`` (ADR-014 §1, REQ-071).
  - :func:`enforce_common_error_responses` is a drf-spectacular
    *postprocessing hook* (registered via ``SPECTACULAR_SETTINGS``) that injects
    :data:`COMMON_ERROR_RESPONSES` into every operation. Before this hook,
    ``COMMON_ERROR_RESPONSES`` was a *dead declaration*: 432 of 439 operations
    declared no error case at all, so a generated client could not build error
    handling from the contract (finding 075).
  - ``cookieAuth`` (auto-generated from ``SessionAuthentication``) was declared
    by zero operations — a dead auth path (finding 090). The hook drops any
    declared-but-unreferenced security scheme so the contract does not
    advertise an auth route that does not exist.
"""
from __future__ import annotations

import gzip
import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from django.http import HttpResponse
from django.utils.cache import get_conditional_response
from django.utils.http import quote_etag
from django.utils.translation import get_language
from drf_spectacular.extensions import OpenApiSerializerExtension
from drf_spectacular.plumbing import build_basic_type
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from drf_spectacular.views import SpectacularJSONAPIView
from rest_framework import serializers
from rest_framework.request import Request

from reqogniloom.version import get_app_version

# ---------------------------------------------------------------------------
# Standardized error response schema (REQ-L2-RA-009)
# ---------------------------------------------------------------------------


class ErrorDetailSerializer(serializers.Serializer):
    """Schema for field-level error detail."""

    field = serializers.CharField()
    errors = serializers.ListField(child=serializers.CharField())


class ErrorBodySerializer(serializers.Serializer):
    """Schema for the inner error object.

    ADR-014 §1 / REQ-071: every error carries a machine-readable ``code``, a
    localized ``message``, an optional ``details`` list and a ``request_id``
    that mirrors the ``X-Request-ID`` response header (the correlation id
    already emitted by ``reqogniloom.middleware.RequestIdMiddleware``).
    """

    code = serializers.CharField(help_text="Machine-readable error code.")
    message = serializers.CharField(help_text="Human-readable localized message.")
    details = ErrorDetailSerializer(many=True, required=False)
    request_id = serializers.CharField(
        required=False,
        allow_null=True,
        help_text=(
            "Correlation id, mirrored from the X-Request-ID response header "
            "(ADR-014 §1)."
        ),
    )


class ErrorBodyDetailsOneOfExtension(OpenApiSerializerExtension):
    """Publish ``details`` as ``oneOf`` (array of field details | object).

    The canonical builder emits an array of ``{field, errors}`` entries
    (ADR-014 §1), while some producers emit a single structured object. Both
    are legitimate response bodies, so the contract must accept either. The
    array branch is kept unchanged — dropping it would be a breaking change for
    every existing client. The ``ErrorDetail`` serializer stays referenced by
    the field, so its component remains in the document for the ``$ref``.
    """

    target_class = ErrorBodySerializer

    def map_serializer(self, auto_schema: Any, direction: Any) -> dict[str, Any]:
        schema = super().map_serializer(auto_schema, direction)
        properties = schema.get("properties", {})
        array_details = properties.get("details")
        if array_details is not None:
            properties["details"] = {
                "oneOf": [
                    array_details,
                    {
                        "type": "object",
                        "additionalProperties": True,
                        "description": "Structured detail object (object variant).",
                    },
                ],
                "description": (
                    "Field-level details: an array of {field, errors} entries "
                    "(canonical) or a structured object."
                ),
            }
        return schema


class ErrorResponseSerializer(serializers.Serializer):
    """Standard error response shape (REQ-L2-RA-009).

    Format: {"error": {"code": "...", "message": "...", "details": [...],
    "request_id": "..."}}
    """

    error = ErrorBodySerializer()


# ---------------------------------------------------------------------------
# Common OpenAPI responses for use in extend_schema decorators
# ---------------------------------------------------------------------------

#: HTTP statuses with a well-known, uniform error body across the API. The
#: postprocessing hook below injects these into every operation so the
#: published contract is complete (finding 075). ``401`` is included even
#: though a handful of public endpoints (login/refresh/banners) genuinely
#: answer anonymously: DRF still answers a present-but-invalid credential on
#: those routes with 401, and the response *body* shape is identical.
#:
#: ``405`` (Method Not Allowed) and ``415`` (Unsupported Media Type) are
#: declared explicitly here (API-006). DRF can raise both, but it does not
#: emit the canonical error envelope on its own — ``reqogniloom_exception_handler``
#: normalises the body via ``_STATUS_TO_CODE``. A generated client therefore
#: only learns the shape from a declaration like this one. The remaining
#: statuses with operation-specific meaning (409 CONFLICT, 412
#: PRECONDITION_FAILED, 429 RATE_LIMITED, 503 SERVICE_UNAVAILABLE) are NOT
#: global: each is declared only on the operations that can actually return
#: it, so the contract never advertises a failure a route cannot produce
#: (see ``rest_api.conditional_requests`` / #1397).
COMMON_ERROR_RESPONSES = {
    400: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Validation error.",
        examples=[
            OpenApiExample(
                "ValidationError",
                value={
                    "error": {
                        "code": "VALIDATION_ERROR",
                        "message": "Validation failed.",
                        "details": [],
                        "request_id": "3f1c…",
                    }
                },
            )
        ],
    ),
    401: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Authentication required.",
    ),
    403: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="RBAC permission denied.",
    ),
    404: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Resource not found.",
    ),
    405: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Method not allowed.",
    ),
    415: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Unsupported media type.",
    ),
    500: OpenApiResponse(
        response=ErrorResponseSerializer,
        description="Internal server error.",
    ),
}


# ---------------------------------------------------------------------------
# drf-spectacular POSTPROCESSING_HOOK — wire the common error responses and
# drop dead security schemes (findings 075 / 090).
# ---------------------------------------------------------------------------


def enforce_common_error_responses(
    result: dict[str, Any], generator: Any, request: Any, public: bool
) -> dict[str, Any]:
    """Inject the common error responses into every operation (finding 075).

    ``COMMON_ERROR_RESPONSES`` was declared but never referenced, so almost no
    operation carried an error case in the generated document. Rather than
    annotating hundreds of views individually (and re-annotating every new
    one), this postprocessing hook adds the missing responses to every
    operation that does not already declare them. An operation that already
    declares a status keeps its own, more specific response — the hook is
    purely additive.

    It also drops a declared-but-unreferenced ``cookieAuth`` security scheme
    (finding 090): the scheme is auto-generated from ``SessionAuthentication``
    but referenced by no operation, so the contract would otherwise advertise
    an auth route that does not exist.

    R2A-002: the same hook overwrites ``info.version`` with the live application
    version so the document and ``GET /api/v1/version/`` can never disagree.
    The hard-coded value in ``SPECTACULAR_SETTINGS`` is only a fallback that
    this line replaces on every generated document.
    """
    # Imported lazily: reqogniloom.version imports drf-spectacular/DRF at module
    # load, and this hook is itself wired from settings via an import string.
    from reqogniloom.version import get_app_version

    result.setdefault("info", {})["version"] = get_app_version()

    for path_item in result.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict) or "responses" not in operation:
                continue
            responses = operation["responses"]
            for status_code, response in COMMON_ERROR_RESPONSES.items():
                key = str(status_code)
                # Do not overwrite a view's own, more specific declaration.
                responses.setdefault(key, _serialize_response(response))

    _drop_dead_security_schemes(result)
    return result


def _serialize_response(response: OpenApiResponse) -> dict[str, Any]:
    """Render an :class:`OpenApiResponse` to its OpenAPI response-object form.

    The shared :data:`COMMON_ERROR_RESPONSES` entries are ``OpenApiResponse``
    objects (the type ``extend_schema`` accepts per-operation). At
    postprocessing time the document is past the per-operation resolution, so
    the serializer is mapped to its component ``$ref`` here — the same
    serializer→schema conversion the generator performs for a decorated view.
    """
    from drf_spectacular.openapi import AutoSchema

    schema = AutoSchema()
    try:
        component = schema._map_serializer(
            response.response,  # type: ignore[arg-type]
            direction="response",
            bypass_extensions=False,
        )
    except Exception:  # noqa: BLE001 — defensive  # pragma: no cover - defensive fallback
        # The error body component name is stable and public (it is exported
        # in __all__ and referenced by auth_views), so a fallback ref keeps the
        # document valid even if a future drf-spectacular changes the private
        # mapping API.
        component = {"$ref": "#/components/schemas/ErrorResponse"}
    return {
        "description": response.description or "",
        "content": {"application/json": {"schema": component}},
    }


def _drop_dead_security_schemes(result: dict[str, Any]) -> None:
    """Remove ``securitySchemes`` no operation references (finding 090)."""
    schemes = (
        result.get("components", {}).get("securitySchemes", {})
    )
    if not schemes:
        return

    referenced: set[str] = set()
    # Global scheme (SPECTACULAR_SETTINGS["SECURITY"]) counts as referenced.
    for requirement in result.get("security", []) or []:
        if isinstance(requirement, dict):
            referenced.update(requirement.keys())
    for path_item in result.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            for requirement in operation.get("security", []) or []:
                if isinstance(requirement, dict):
                    referenced.update(requirement.keys())

    for name in list(schemes):
        if name not in referenced:
            del schemes[name]


# ---------------------------------------------------------------------------
# drf-spectacular security scheme registration
# REQ-L3-RA005-001: securitySchemes defines Bearer token authentication.
# Registered via SPECTACULAR_SETTINGS in settings.py.
# ---------------------------------------------------------------------------
# The BearerToken security scheme is defined in settings.py under:
#   SPECTACULAR_SETTINGS["SECURITY"] and "SECURITY_DEFINITIONS"
# This module documents the pattern; actual wiring is in settings.py.


# ---------------------------------------------------------------------------
# Served-document cache (#2358) — render once per process, then serve bytes.
# ---------------------------------------------------------------------------
#
# ``SpectacularJSONAPIView`` regenerates and re-renders the whole document on
# every request: drf-spectacular walks every path/view and the
# ``enforce_common_error_responses`` hook above then walks every operation
# again (466 paths / 560 schemas -> ~4.4 MB, ~3 s), and the response carried no
# validator at all, so every client re-downloaded it. The document is a pure
# function of the running code, so it only has to be produced once per process:
#
# * The cache key is (``get_app_version()``, active language, ``?version=``).
#   A deploy restarts the process (invalidation), while a language switch or an
#   explicit API version must not serve a document rendered for another one.
#   There is deliberately no TTL.
# * The response carries an ``ETag`` (SHA-256 of the exact bytes), so a client
#   that already has the document gets a ``304`` instead of 4.4 MB, and
#   ``Cache-Control: private, max-age=300``.
# * gzip is applied HERE, for this one response, and never as a global
#   middleware: the MCP transport streams SSE (``StreamingHttpResponse``), and
#   compressing a stream globally would buffer or break it. The compressed
#   bytes are cached next to the identity ones, so only the first gzip request
#   pays for compression.

#: Five minutes: long enough to spare clients the download, short enough that
#: a redeploy is picked up without a hard refresh.
OPENAPI_CACHE_CONTROL = "private, max-age=300"


@dataclass
class _CachedDocument:
    """One rendered document plus its derived representation."""

    content: bytes
    content_type: str
    content_disposition: str
    etag: str
    gzipped: bytes | None = None


#: Upper bound on cached documents (H-134 / #2518). The key includes the
#: client-controlled ``?version=`` value, so an unbounded dict lets any caller
#: grow process memory by requesting ever-new versions. Eviction is LRU: the
#: common case (one version, one language) always stays cached.
OPENAPI_CACHE_MAX_ENTRIES = 8

#: ``(app version, language, ?version=)`` -> rendered document. Process-wide on
#: purpose: the document only changes when the code does. Ordered so the least
#: recently used entry is evicted first once :data:`OPENAPI_CACHE_MAX_ENTRIES`
#: is reached.
_CACHE: OrderedDict[tuple[str, str, str | None], _CachedDocument] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _accepts_gzip(header: str) -> bool:
    """Whether an ``Accept-Encoding`` header offers gzip with a non-zero q.

    A plain substring check would also compress for ``gzip;q=0``, which is an
    explicit refusal (RFC 9110 §12.5.3).
    """
    for part in header.split(","):
        coding, *params = part.split(";")
        if coding.strip().lower() != "gzip":
            continue
        quality = 1.0
        for param in params:
            name, _, value = param.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if quality > 0:
            return True
    return False


def _conditional_response(
    request: Request, document: _CachedDocument
) -> HttpResponse:
    """Build the representation for *request* and evaluate its preconditions.

    ``get_conditional_response`` implements the RFC 9110 §13.2.2 precedence:
    ``If-None-Match`` matching our ETag answers ``304`` for GET/HEAD (instead
    of shipping the body), a non-matching ``If-Match`` answers ``412``.
    """
    accepts_gzip = _accepts_gzip(request.META.get("HTTP_ACCEPT_ENCODING", ""))
    content = document.content
    etag = document.etag
    if accepts_gzip:
        if document.gzipped is None:
            # Level 9 plus a fixed mtime: best ratio, byte-identical per run.
            document.gzipped = gzip.compress(content, compresslevel=9, mtime=0)
        content = document.gzipped
        # Compression changes the bytes, so the shared validator is only a
        # weak one now (RFC 9110 §8.8.3) -- the same weakening
        # django.middleware.gzip.GZipMiddleware applies.
        etag = f"W/{etag}"

    response = HttpResponse(content, content_type=document.content_type)
    response["ETag"] = etag
    response["Cache-Control"] = OPENAPI_CACHE_CONTROL
    response["Vary"] = "Accept-Encoding"
    if document.content_disposition:
        response["Content-Disposition"] = document.content_disposition
    if accepts_gzip:
        response["Content-Encoding"] = "gzip"

    return get_conditional_response(request, etag=etag, response=response)


class CachedOpenApiJsonView(SpectacularJSONAPIView):
    """``/openapi.json`` rendered at most once per process (#2358).

    Same document as ``/api/schema/`` in JSON, but answered from memory after
    the first request, with ``ETag``/``304`` support and gzip on request. The
    two public aliases (``/openapi.json`` and ``/api/openapi.json``) share the
    same process-wide cache.
    """

    def _get_schema_response(self, request: Request) -> HttpResponse:
        """Answer from the cache, filling it through the parent's generator."""
        key = (
            get_app_version(),
            get_language() or "",
            request.GET.get("version"),
        )
        with _CACHE_LOCK:
            document = _CACHE.get(key)
            if document is None:
                document = self._render_document(request)
                _CACHE[key] = document
                # H-134: ``?version=`` is caller-controlled, so the cache must
                # stay bounded; drop the least recently used documents first.
                while len(_CACHE) > OPENAPI_CACHE_MAX_ENTRIES:
                    _CACHE.popitem(last=False)
            else:
                _CACHE.move_to_end(key)
        return _conditional_response(request, document)

    def _render_document(self, request: Request) -> _CachedDocument:
        """Generate and render the document once.

        The caller's lock only avoids duplicate work on a cold cache; the fill
        itself is idempotent, so a racing second render would be harmless.
        """
        response = super()._get_schema_response(request)
        renderer, media_type = self.perform_content_negotiation(request, force=True)
        rendered = renderer.render(
            response.data,
            media_type,
            {"request": request, "response": response, "view": self},
        )
        content = rendered.encode("utf-8") if isinstance(rendered, str) else rendered
        return _CachedDocument(
            content=content,
            content_type=media_type,
            content_disposition=response.get("Content-Disposition", ""),
            etag=quote_etag(hashlib.sha256(content).hexdigest()),
        )

    @extend_schema(exclude=True)
    def head(self, request: Request, *args: Any, **kwargs: Any) -> HttpResponse:
        """HEAD is GET without the body (RFC 9110 §9.3.2).

        DRF maps no ``HEAD`` onto ``get`` for class-based views, so declare it
        explicitly; the WSGI server drops the body. Excluded from the schema
        like the inherited ``get``.
        """
        return self.get(request, *args, **kwargs)


__all__ = [
    "COMMON_ERROR_RESPONSES",
    "CachedOpenApiJsonView",
    "ErrorBodySerializer",
    "ErrorDetailSerializer",
    "ErrorResponseSerializer",
    "enforce_common_error_responses",
]
