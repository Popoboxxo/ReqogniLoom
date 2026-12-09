"""
Middleware for ReqogniLoom request handling.

SA-46: Request ID correlation middleware for structured logging and tracing.
M4: RequestIdFilter for injecting request_id into every log record.
"""
import contextvars
import logging
import uuid
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, JsonResponse

from reqogniloom.db_errors import (
    db_unavailable_payload,
    is_db_saturation_error,
    is_db_statement_timeout,
)

logger = logging.getLogger(__name__)

# Thread-local context variable for the current request ID.
# Available to logging formatters and other request-scoped code via
# get_request_id() or context["request_id"].get()
# N4: Type annotation must allow None (default=None); fixed from ContextVar[str] to ContextVar[str | None]
_request_id_context: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)


def get_request_id() -> str | None:
    """Return the current request ID from the context, or None if not set."""
    return _request_id_context.get()


class NulByteRejectionMiddleware:
    """Reject a NUL byte in query parameters with a JSON 400 (issue #2087).

    PostgreSQL rejects NUL bytes in text parameters; without this gate the
    value reaches the ORM, raises a database-level error and surfaces as an
    HTML 500. Rejecting it at the transport boundary keeps the documented JSON
    error envelope. Only query parameters are checked (the reported path); a
    NUL in a JSON body is still validated by the field services.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        for key, values in request.GET.lists():
            if any("\x00" in value for value in values):
                return JsonResponse(
                    {
                        "error": {
                            "code": "VALIDATION_ERROR",
                            "message": "Query parameters must not contain NUL bytes.",
                            "details": [
                                {
                                    "field": key,
                                    "message": "must not contain a NUL byte",
                                }
                            ],
                            "request_id": get_request_id(),
                        }
                    },
                    status=400,
                )
        return self.get_response(request)


class RequestIdFilter(logging.Filter):
    """
    M4: Logging filter that injects the current request ID into every log record.

    Allows structured logging formatters to include %(request_id)s in their
    output, connecting logs across the entire request lifecycle for distributed tracing.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Inject request_id into the LogRecord."""
        record.request_id = get_request_id() or "N/A"
        return True


class RequestIdMiddleware:
    """
    Injects a unique request ID (UUID) into every HTTP request for correlation.

    - Generates a UUID per request if not present in X-Request-ID header.
    - Stores it in the ContextVar so logging formatters can access it.
    - Adds it to the response X-Request-ID header for client round-tripping.

    Usage in logging formatters:
        from reqogniloom.middleware import get_request_id
        request_id = get_request_id() or "N/A"
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        # Check if the request already has an X-Request-ID (e.g., from a proxy).
        # M5: Validate it as a UUID; if invalid or missing, generate a new one.
        # This prevents client-supplied garbage from polluting logs/traces.
        client_request_id = request.META.get("HTTP_X_REQUEST_ID", "").strip()
        if client_request_id:
            try:
                uuid.UUID(client_request_id)  # Validate format
                request_id = client_request_id
            except (ValueError, TypeError):
                # Invalid UUID format — discard and generate a new one.
                request_id = str(uuid.uuid4())
        else:
            request_id = str(uuid.uuid4())

        # Store in context so logging and other code can access it.
        # N4: Use reset() in finally to prevent context pollution on thread reuse (WSGI).
        token = _request_id_context.set(request_id)

        # Attach to the request object for convenience.
        request.request_id = request_id

        try:
            # Get the response from the view.
            response = self.get_response(request)

            # Add the request ID to the response header for the client.
            response["X-Request-ID"] = request_id

            return response
        finally:
            # N4: Reset context to prevent stale request_id from leaking to the next request
            # on thread-reused WSGI workers.
            _request_id_context.reset(token)


class DatabaseUnavailableMiddleware:
    """Return a JSON 503/504 for /api/ requests blocked by the database (#1166, #2343).

    Narrow by design: the hook only reacts to a
    :class:`django.db.utils.OperationalError` that is either a
    connection-capacity failure (:func:`is_db_saturation_error` → 503
    DB_UNAVAILABLE) or a statement timeout (:func:`is_db_statement_timeout` →
    504 GATEWAY_TIMEOUT), and only for paths under ``/api/``, so Django's normal
    500/HTML handling is untouched for every other failure and every other
    route.

    DRF views are already covered by ``rest_api.error_envelope``; this is the
    backstop for the plain-Django views reachable under ``/api/`` (e.g.
    ``/api/v1/version/``) and for failures raised before/around DRF dispatch.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_exception(
        self, request: HttpRequest, exception: BaseException
    ) -> HttpResponse | None:
        if not getattr(request, "path", "").startswith("/api/"):
            return None
        if is_db_saturation_error(exception):
            return self._saturation_response(request, exception)
        if is_db_statement_timeout(exception):
            return self._timeout_response(request, exception)
        return None

    def _saturation_response(
        self, request: HttpRequest, exception: BaseException
    ) -> HttpResponse:
        # The raw psycopg text can carry host/user/DSN fragments (CWE-209); it
        # stays in the server log, never in the response body.
        logger.error(
            "Database connection slots exhausted for %s: %s",
            request.path,
            exception,
        )
        # REV-02 / R2A-001: the plain-Django /api/ error path must mirror the
        # X-Request-ID header set by RequestIdMiddleware in the body too, just
        # like the DRF exception handler does. get_request_id() reads the
        # ContextVar that RequestIdMiddleware armed for this request; outside a
        # request there is no id to mirror, so the three-field base payload is
        # returned unchanged.
        payload = db_unavailable_payload()
        request_id = get_request_id()
        if request_id is not None:
            payload["error"]["request_id"] = request_id
        response = JsonResponse(payload, status=503)
        response["Retry-After"] = "1"
        return response

    def _timeout_response(
        self, request: HttpRequest, exception: BaseException
    ) -> HttpResponse:
        # Same CWE-209 rule as above: the raw psycopg text stays in the log.
        logger.error(
            "Database statement timeout for %s: %s",
            request.path,
            exception,
        )
        # Reuse the one canonical envelope builder (the DRF path does the
        # same), so the two 504 producers cannot drift. The import is lazy so
        # this core middleware stays importable without the DRF app and only
        # pays on the error path.
        from rest_api.serializers_common import build_error_response, detect_lang

        payload = build_error_response(
            "GATEWAY_TIMEOUT", lang=detect_lang(request)
        )
        # Three-field convention outside a request: with no correlation id to
        # mirror, the field is omitted rather than emitted as null (the same
        # rule the saturation path below applies).
        if payload["error"].get("request_id") is None:
            payload["error"].pop("request_id", None)
        response = JsonResponse(payload, status=504)
        response["Retry-After"] = "5"
        return response
