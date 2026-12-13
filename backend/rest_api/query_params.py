"""Shared validation helpers for REST query/body parameters (issue #460).

Every workspace-scoped list endpoint used to hand-roll the same two lines::

    workspace_id_str = request.query_params.get("workspace_id")
    if not workspace_id_str:
        return Response(build_error_response(..., "workspace_id is required"), 400)

and then either passed the raw string straight into the service layer or
called ``UUID(workspace_id_str)`` inside a ``try`` whose ``except`` clauses did
not list ``ValueError``. Both variants misbehaved for a syntactically invalid
``workspace_id`` (issue #460, finding 2):

* the ORM raised ``django.core.exceptions.ValidationError`` deep inside
  ``QuerySet.filter()`` and the generic ``except Exception`` mapped it onto
  **HTTP 500** (e.g. ``/api/v1/needs/?workspace_id=kaputt``);
* where ``ValueError`` *was* caught, the client got the raw
  ``"badly formed hexadecimal UUID string"`` text, which never names the
  offending parameter.

``parse_workspace_id`` centralises the check and — the point of the fix —
distinguishes *missing* from *malformed*, so a caller that sent a typo'd UUID
is no longer told the parameter is absent.

The helpers return ``(value, error_response)`` instead of raising. Most call
sites sit inside a broad ``try/except Exception`` block that would otherwise
swallow a raised exception and turn a 400 back into a 500 — an explicit early
return cannot be caught by accident.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from rest_framework import status
from rest_framework.response import Response

from rest_api.serializers import build_error_response

__all__ = [
    "INCLUDE_OUTDATED_ALIASES",
    "INVALID_UUID_TEMPLATE",
    "MISSING_TEMPLATE",
    "PAGINATION_QUERY_PARAMS",
    "parse_bool_param",
    "parse_change_reason",
    "parse_include_deleted",
    "parse_include_outdated",
    "parse_int_param",
    "parse_page",
    "parse_page_size",
    "parse_uuid_param",
    "parse_workspace_id",
    "reject_pagination_params",
    "reject_unknown_query_params",
    "require_non_empty_param",
    "validate_include_flag",
]

#: Accepted spellings for a true/false query parameter.
_BOOL_TRUE = frozenset({"true", "1", "yes", "on"})
_BOOL_FALSE = frozenset({"false", "0", "no", "off", ""})

#: Emitted when a required parameter is absent or empty.
MISSING_TEMPLATE = "{name} is required"
#: Emitted when a required parameter is present but not a well-formed UUID.
INVALID_UUID_TEMPLATE = "{name} must be a valid UUID"


def _validation_error(message: str, lang: str) -> Response:
    """Build a 400 response in the standard error envelope (REQ-L2-RA-009)."""
    return Response(
        build_error_response("VALIDATION_ERROR", lang, message=message),
        status=status.HTTP_400_BAD_REQUEST,
    )


def parse_uuid_param(
    raw: Any,
    lang: str = "en",
    *,
    name: str = "workspace_id",
) -> tuple[UUID | None, Response | None]:
    """Validate a required UUID request parameter.

    Args:
        raw: The value as received from ``query_params``/``request.data``/URL
            kwargs. ``None`` and ``""`` both count as "not supplied".
        lang: Two-letter language code for the error envelope.
        name: Parameter name, used verbatim in the error message.

    Returns:
        ``(uuid, None)`` when *raw* is a well-formed UUID, otherwise
        ``(None, response)`` where ``response`` is a ready-to-return HTTP 400
        carrying the standard error envelope. Exactly one element is ever
        non-``None``.

    The malformed-value branch deliberately does **not** echo *raw* back: it is
    fully caller-controlled and reflecting it into the response body is the
    same reflection hazard already avoided by
    ``BaseEntityViewSet._reject_malformed_uuid_path_kwargs`` (issue #271).
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, _validation_error(MISSING_TEMPLATE.format(name=name), lang)
    if isinstance(raw, UUID):
        return raw, None
    try:
        return UUID(str(raw)), None
    except (ValueError, AttributeError, TypeError):
        return None, _validation_error(INVALID_UUID_TEMPLATE.format(name=name), lang)


def parse_workspace_id(
    raw: Any, lang: str = "en"
) -> tuple[UUID | None, Response | None]:
    """Validate the ubiquitous ``workspace_id`` parameter.

    Thin alias for :func:`parse_uuid_param` — the parameter appears on ~20
    endpoints and naming it once keeps the message wording identical
    everywhere.
    """
    return parse_uuid_param(raw, lang, name="workspace_id")


#: Wire names that select "include soft-deleted (outdated) rows", canonical
#: first. ``include_outdated`` is the canonical spelling because that is what
#: the state actually is (the workflow engine's ``outdated`` state); the MCP
#: surface has always used it. ``include_deleted`` is the historical REST
#: spelling and stays a deprecated alias: supported through 1.11.0 (inclusive);
#: removal no earlier than 1.12.0 (see docs/api/REST-CONVENTIONS.md §10).
INCLUDE_OUTDATED_ALIASES: tuple[str, ...] = ("include_outdated", "include_deleted")


def parse_include_outdated(query_params: Any) -> bool:
    """Read the include-outdated flag of a list endpoint (P2.1 / m-8).

    DELETE is a soft-delete for every workflow-backed entity, so each list
    endpoint needs the same opt-in to surface the records it hides by default.
    The canonical wire name is ``?include_outdated=`` — it names the state the
    workflow engine actually sets. ``?include_deleted=`` is the historical
    spelling and remains a deprecated alias: supported through 1.11.0
    (inclusive); removal no earlier than 1.12.0 (see
    ``docs/api/REST-CONVENTIONS.md`` §10).

    When both keys are present the canonical one wins, so a client mid-migration
    can send both without the alias silently overriding the intent. An
    unparseable value on *either* key is a ``400 VALIDATION_ERROR`` — but only
    where the endpoint validates the flag: ``reject_unknown_query_params`` does
    it as part of its allow-list check, and :func:`validate_include_flag` does
    it on its own for the endpoints that deliberately accept unrelated query
    parameters (the document and work-item lists). This helper itself keeps its
    historical "anything else is false" fallback so a direct unit-test call
    cannot raise.

    Accepts ``true``/``1``/``yes``/``on`` in any casing.

    Args:
        query_params: ``request.query_params`` (any ``.get``-capable mapping).

    Returns:
        ``True`` when soft-deleted records should be included.
    """
    raw = query_params.get("include_outdated")
    if raw is None:
        raw = query_params.get("include_deleted", "")
    return str(raw).strip().lower() in _BOOL_TRUE


#: Deprecated alias of :func:`parse_include_outdated` (P2.1 / m-8).
#:
#: Kept so the ~10 existing call sites and imports keep working unchanged; every
#: new call site should use :func:`parse_include_outdated`.
parse_include_deleted = parse_include_outdated


def parse_bool_param(
    query_params: Any,
    name: str,
    *,
    default: bool | None = False,
) -> bool | None:
    """Parse a strict boolean query parameter.

    Raises:
        ValueError: The parameter is present but not a recognised boolean.
            The message names the parameter and never echoes its value.
    """
    raw = query_params.get(name)
    if raw is None:
        return default
    value = str(raw).strip().lower()
    if value in _BOOL_TRUE:
        return True
    if value in _BOOL_FALSE:
        return False
    raise ValueError(f"'{name}' must be a boolean (true/false).")


def parse_int_param(
    query_params: Any,
    name: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    """Parse an optional integer query parameter with bounds.

    Raises:
        ValueError: Not an integer, or outside ``[minimum, maximum]``.
    """
    raw = query_params.get(name)
    if raw is None:
        return None
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be an integer.") from None
    if minimum is not None and value < minimum:
        raise ValueError(f"'{name}' must be >= {minimum}.")
    if maximum is not None and value > maximum:
        raise ValueError(f"'{name}' must be <= {maximum}.")
    return value


def validate_include_flag(
    request_or_params: Any, lang: str = "en"
) -> Response | None:
    """Validate both include-outdated spellings, rejecting nothing else.

    ``reject_unknown_query_params`` already validates the two spellings, but
    only an endpoint that rejects *unknown* parameters can call it. The
    document and work-item lists deliberately stay lenient about unrelated
    parameters (clients attach their own telemetry/diagnostic keys), yet an
    unparseable ``?include_outdated=maybe`` / ``?include_deleted=maybe`` must
    not silently collapse into "false" — a caller that asked for outdated rows
    and typo'd the value would otherwise receive the opposite answer with a
    ``200``.

    Args:
        request_or_params: A DRF request (its ``query_params`` is read) or any
            ``.get``/``__contains__``-capable mapping of query parameters.
        lang: Two-letter language code for the error envelope.

    Returns:
        ``None`` when both spellings are absent or parseable, otherwise a
        ready-to-return HTTP 400 in the standard error envelope. The message
        names the parameter and never echoes its value.
    """
    params = getattr(request_or_params, "query_params", request_or_params)
    for name in INCLUDE_OUTDATED_ALIASES:
        if name in params:
            try:
                parse_bool_param(params, name)
            except ValueError as exc:
                return _validation_error(str(exc), lang)
    return None


def reject_unknown_query_params(
    request: Any,
    allowed: Any,
    lang: str = "en",
    *,
    hint: str | None = None,
) -> Response | None:
    """Reject query parameters the endpoint does not declare (C3 / #1668).

    Unknown parameters used to be accepted with 200 and no effect (the same
    class as #1509), so a typo such as ``?alocated=false`` silently returned
    the unfiltered list. The allow-list is derived from the endpoint's own
    ``@list_schema`` declaration, so it cannot drift from the OpenAPI contract.

    Returns ``None`` when the request is valid, otherwise a ready-to-return
    HTTP 400. Parameter *names* may be echoed (they are bounded by the request
    line); values are never echoed.

    ``hint`` is appended to the message when at least one parameter was
    rejected. It exists for endpoints where an unsupported parameter is a
    *wrong-route* signal (e.g. ``?entry_id=`` on a collection-purge endpoint,
    issue #1879): the caller must be told which route does what they meant,
    and that wording belongs to the endpoint, not to this shared helper.
    """
    allowed_set = frozenset(allowed)
    unknown = sorted(
        key for key in request.query_params.keys() if key not in allowed_set
    )
    if unknown:
        message = (
            "Unknown query parameter(s): "
            f"{', '.join(unknown)}. Allowed: {', '.join(sorted(allowed_set))}."
        )
        if hint:
            message = f"{message} {hint}"
        return _validation_error(message, lang)
    # P2.1: both spellings are validated, so a bad value on the deprecated alias
    # answers 400 exactly like a bad value on the canonical key.
    return validate_include_flag(request, lang)


def parse_page(raw: Any, *, parameter: str = "page") -> int:
    """Parse one explicit page number, shared by every paginated endpoint.

    ``page`` and ``page_size`` belong to the same paginator, so they must reject
    the same way. They did not: an unusable ``page_size`` answered a
    ``400 VALIDATION_ERROR`` naming the field, while an unusable ``page`` fell
    through to DRF's own ``NotFound`` — a **404** ``{"detail": "Invalid page."}``
    with no ``details`` entry. A client (or monitoring that distinguishes 4xx
    classes) therefore read ``?page=0``/``?page=abc``/``?page=-1`` as "resource
    not found" although the request was malformed.

    The boundary against a *legitimately* out-of-range page (``?page=999`` on a
    one-page result) is deliberate: such a request is well formed and simply
    asks for more than exists, so it keeps answering 404/empty. Only a value
    that cannot be a page number at all — non-integer, or below 1 — is a 400.
    That distinction lives here, in the one parser, and not in the individual
    endpoints.

    Args:
        raw: The value as received from ``query_params``.
        parameter: Parameter name, used in the error message.

    Returns:
        The 1-based page number to apply.

    Raises:
        ValueError: The value is not an integer or is below 1. Neither is
            silently replaced by the default (which would hide the mistake).
    """
    shown = str(raw) if _is_int_literal(raw) else repr(raw)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"{parameter} must be an integer of at least 1 (got {shown})."
        ) from None
    if value < 1:
        raise ValueError(
            f"{parameter} must be an integer of at least 1 (got {value})."
        )
    return value


def parse_page_size(
    raw: Any,
    *,
    parameter: str = "page_size",
    maximum: int | None = None,
) -> int:
    """Parse one explicit page-size value, shared by every paginated endpoint.

    Issue #2361: the same ``page_size`` meant different things per endpoint
    (``0`` returned the whole list on some, was clamped to ``1`` on others and
    rejected on ``/requirements/``). This is the one parser the DRF
    ``StandardPagination``, the memory list views, the SE-Auditor window and the
    allocation view all use, so the semantics cannot drift again.

    Args:
        raw: The value as received from ``query_params``.
        parameter: Parameter name, used in the error message (``limit`` is an
            alias on the audit endpoints).
        maximum: Optional ceiling. A larger value is *clamped* (issue #571: an
            over-large request is valid, only its slice is bounded); callers
            echo the applied size back so the clamp is observable.

    Returns:
        The value to apply, at most *maximum*.

    Raises:
        ValueError: The value is not an integer or is below 1. Both are
            unusable as a page size, so neither is silently replaced by a
            default or clamped to 1.
    """
    value = parse_page(raw, parameter=parameter)
    return value if maximum is None else min(value, maximum)


def _is_int_literal(raw: Any) -> bool:
    """Whether *raw* prints unambiguously without quotes (``0`` vs ``'abc'``)."""
    try:
        int(raw)
    except (TypeError, ValueError):
        return False
    return True


#: Query parameters that only a paginated endpoint can honour.
PAGINATION_QUERY_PARAMS: tuple[str, ...] = ("page", "page_size")


def reject_pagination_params(request: Any, lang: str = "en") -> Response | None:
    """Reject ``page``/``page_size`` on an endpoint that is not paginated (#2361).

    A non-paginated endpoint that simply ignores them answers ``200`` with the
    full collection for ``page_size=0`` — indistinguishable, to a client, from
    "no rows" or "all rows". The repo's REST convention for unsupported query
    parameters is a 400 (``reject_unknown_query_params``), so these two are
    rejected explicitly rather than silently ignored, and the callers declare
    no pagination parameters in OpenAPI.

    Returns ``None`` when neither parameter is present, otherwise a
    ready-to-return HTTP 400 in the standard error envelope.
    """
    present = sorted(name for name in PAGINATION_QUERY_PARAMS if name in request.query_params)
    if not present:
        return None
    return Response(
        build_error_response(
            "VALIDATION_ERROR",
            lang,
            details=[
                {
                    "field": name,
                    "errors": [
                        "is not supported: this endpoint is not paginated and returns everything."
                    ],
                }
                for name in present
            ],
        ),
        status=status.HTTP_400_BAD_REQUEST,
    )


def parse_change_reason(request: Any) -> str:
    """Resolve the ``change_reason`` of a soft-delete request (G1.5 / #1407).

    The request body stays authoritative; the query string is only a fallback
    for clients that cannot attach a body to ``DELETE`` (browsers, ``fetch``
    based clients, proxies that drop DELETE bodies). Both carriers satisfy the
    same preset gate — without the fallback the gate was simply unreachable for
    those clients, so an Extended-preset workspace answered 400 for a request
    that did carry a reason.

    Returns ``""`` (never ``None``) so the services' ``if not change_reason``
    gate keeps behaving exactly as it did with the body-only read. A non-string
    body value (number, boolean, list) is not a reason and falls through to the
    query string, keeping the ``-> str`` contract.

    A reason taken from the query string is visible in access logs, so clients
    must not put anything sensitive there.

    Accepts a plain Django request as well as a DRF one: the query string is
    read from ``query_params`` when present, else from ``GET``.
    """
    data = getattr(request, "data", None)
    body_reason = data.get("change_reason", "") if isinstance(data, dict) else ""
    if isinstance(body_reason, str) and body_reason:
        return body_reason
    # A raw Django request (e.g. a view called directly in a test) has no DRF
    # ``query_params``; its ``GET`` carries the same query string.
    params = getattr(request, "query_params", None)
    if params is None:
        params = getattr(request, "GET", {})
    return params.get("change_reason") or ""


def require_non_empty_param(
    raw: Any, lang: str = "en", *, name: str
) -> tuple[str | None, Response | None]:
    """Validate a required free-text parameter (issue #460, finding 3).

    Returns ``(stripped_value, None)`` or ``(None, response)`` with an HTTP 400
    in the standard error envelope. Used where an absent parameter previously
    produced a misleading empty-but-successful 200 response.
    """
    value = "" if raw is None else str(raw).strip()
    if not value:
        return None, _validation_error(MISSING_TEMPLATE.format(name=name), lang)
    return value, None
