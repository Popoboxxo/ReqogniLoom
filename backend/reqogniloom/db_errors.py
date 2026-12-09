"""Map PostgreSQL capacity/timeout failures to JSON API errors (#1166, #2343).

Why this module exists
----------------------
When PostgreSQL runs out of non-superuser backend slots it answers a new
connection with::

    FATAL:  remaining connection slots are reserved for roles with the
            SUPERUSER attribute

(the superuser variant is ``FATAL: sorry, too many clients already``). Django
surfaces that as :class:`django.db.utils.OperationalError`, which is *not* a
DRF exception, so the request used to fall through to Django's core handler and
return an HTML 500 — a body no API client can parse and a status that wrongly
claims a server bug instead of temporary overload.

The predicate here is deliberately narrow: only an ``OperationalError`` whose
message matches one of the known capacity signatures is a *saturation* error.
Every other ``OperationalError`` (bad password, missing database, DNS failure,
…) keeps its existing handling — we must never swallow a genuine configuration
fault behind a "try again" 503.

Issue #2343 adds the sibling case: a PostgreSQL ``statement_timeout`` arrives
as an ``OperationalError`` wrapping a ``psycopg.errors.QueryCanceled``
(SQLSTATE ``57014``) and used to fall through to an HTML 500 as well. It is a
*timeout*, not an overload, so it maps to 504 GATEWAY_TIMEOUT instead of the
saturation 503.

The module has no DRF/Django-app imports beyond the exception type, so both the
DRF exception handler (``rest_api.error_envelope``), the request middleware
(``reqogniloom.middleware``) and the readiness probe (``reqogniloom.health``)
can share one definition.
"""
from __future__ import annotations

import re

from django.db.utils import OperationalError

#: Stable machine-readable code carried in the error envelope.
DB_UNAVAILABLE_CODE = "DB_UNAVAILABLE"

#: Operator/client-facing message. Deliberately static: it never embeds the raw
#: psycopg text (which can carry host/user/DSN fragments — CWE-209). The real
#: cause is logged by the caller.
DB_UNAVAILABLE_MESSAGE = (
    "The database is temporarily unable to accept new connections. "
    "This is usually transient server overload; retry the request shortly."
)

#: Narrow capacity-exhaustion signatures. PostgreSQL emits the first two; the
#: third covers a pooler (e.g. PgBouncer) refusing an upstream connection.
_SATURATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"remaining connection slots are reserved", re.IGNORECASE),
    re.compile(r"too many clients already", re.IGNORECASE),
    re.compile(r"too many connections", re.IGNORECASE),
)


def is_db_saturation_error(exc: BaseException) -> bool:
    """Return True only for a connection-capacity ``OperationalError``.

    Args:
        exc: The exception raised while serving a request.

    Returns:
        ``True`` when *exc* is a :class:`django.db.utils.OperationalError` whose
        message matches a known "no free slots / too many connections"
        signature; ``False`` for every other exception, including unrelated
        ``OperationalError``s.
    """
    if not isinstance(exc, OperationalError):
        return False
    message = str(exc)
    return any(pattern.search(message) for pattern in _SATURATION_PATTERNS)


#: SQLSTATE PostgreSQL raises for a cancelled query (``query_canceled``) — the
#: code a ``statement_timeout`` abort carries. psycopg exposes it on the
#: exception as ``sqlstate``.
_STATEMENT_TIMEOUT_SQLSTATE = "57014"

#: Text fallback for wrapped exceptions whose psycopg cause lost its
#: ``sqlstate`` attribute. PostgreSQL words the abort as "canceling statement
#: due to statement timeout"; psycopg names the exception class
#: ``QueryCanceled``. The phrase is matched in full on purpose: a bare
#: "statement timeout" mention (e.g. a bad parameter value) is a configuration
#: fault and must never be swallowed as a transient 504.
_STATEMENT_TIMEOUT_PATTERN: re.Pattern[str] = re.compile(
    r"canceling statement due to statement timeout|QueryCanceled",
    re.IGNORECASE,
)


def is_db_statement_timeout(exc: BaseException) -> bool:
    """Return True for an ``OperationalError`` caused by ``statement_timeout``.

    A statement timeout is an *upstream took too long* condition (504), not an
    overload (503): the connection was healthy, the query simply exceeded its
    budget. The check is narrow on purpose — only an ``OperationalError`` whose
    cause carries SQLSTATE ``57014`` (``query_canceled``), or whose text pins
    the same condition, qualifies. A genuine configuration fault is never
    swallowed behind a "try again" 504.

    Args:
        exc: The exception raised while serving a request.

    Returns:
        ``True`` when *exc* is a :class:`django.db.utils.OperationalError` for a
        cancelled/timed-out statement; ``False`` otherwise.
    """
    if not isinstance(exc, OperationalError):
        return False
    cause = exc.__cause__
    if getattr(cause, "sqlstate", None) == _STATEMENT_TIMEOUT_SQLSTATE:
        return True
    # Fallback when the cause is missing or is not a psycopg error: match the
    # message text and the psycopg class name instead of the SQLSTATE.
    cause_name = type(cause).__name__ if cause is not None else ""
    return bool(_STATEMENT_TIMEOUT_PATTERN.search(f"{exc} {cause_name}"))


def db_unavailable_payload() -> dict:
    """Return the base ``{"error": {code, message, details}}`` envelope body.

    This is the three-field core shared with
    ``rest_api.serializers.build_error_response`` (REQ-L2-RA-009): a client
    sees the same ``code``/``message``/``details`` shape it already handles for
    every other API error. The fourth field, ``request_id`` (ADR-014 §1), is
    deliberately *not* set here — it is injected by the caller
    (``rest_api.error_envelope.reqogniloom_exception_handler`` or
    ``reqogniloom.middleware.DatabaseUnavailableMiddleware.process_exception``)
    only when a request context is active. Keeping this module request-agnostic
    lets the readiness probe reuse it outside any HTTP request.
    """
    return {
        "error": {
            "code": DB_UNAVAILABLE_CODE,
            "message": DB_UNAVAILABLE_MESSAGE,
            "details": [],
        }
    }


__all__ = [
    "DB_UNAVAILABLE_CODE",
    "DB_UNAVAILABLE_MESSAGE",
    "db_unavailable_payload",
    "is_db_saturation_error",
    "is_db_statement_timeout",
]
