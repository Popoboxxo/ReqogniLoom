"""Tests for #2343 (Slice A) — a statement timeout maps to a JSON 504.

A PostgreSQL ``statement_timeout`` arrives as a
:class:`django.db.utils.OperationalError` wrapping a
``psycopg.errors.QueryCanceled`` (SQLSTATE ``57014``), so neither the DRF
exception handler nor the plain-Django middleware recognised it and the
request fell through to an HTML 500. These tests pin the three surfaces that
share :mod:`reqogniloom.db_errors`:

* the narrow predicate (:func:`is_db_statement_timeout`),
* the DRF exception handler (``rest_api.error_envelope``) including the
  localised DE/EN registry message and ``Retry-After``,
* the :class:`reqogniloom.middleware.DatabaseUnavailableMiddleware` backstop
  for plain-Django ``/api/`` views.

The saturation case from #1166 is re-pinned here so the two database failure
modes provably stay distinct (503 DB_UNAVAILABLE + ``Retry-After: 1`` vs.
504 GATEWAY_TIMEOUT + ``Retry-After: 5``).
"""
from __future__ import annotations

import json

import pytest
from django.db.utils import OperationalError
from django.test import RequestFactory
from rest_framework.exceptions import APIException

from reqogniloom.db_errors import is_db_statement_timeout
from reqogniloom.middleware import DatabaseUnavailableMiddleware
from rest_api.error_envelope import reqogniloom_exception_handler
from rest_api.serializers_common import get_error_message

_TIMEOUT_TEXT = "canceling statement due to statement timeout"
_SATURATION = (
    "FATAL:  remaining connection slots are reserved for roles with the "
    "SUPERUSER attribute"
)
_UNRELATED = 'FATAL:  password authentication failed for user "reqogniloom_app"'


class _QueryCanceled(Exception):
    """Stand-in for ``psycopg.errors.QueryCanceled`` (SQLSTATE 57014)."""

    sqlstate = "57014"


def _wrapped(
    message: str = _TIMEOUT_TEXT, cause: BaseException | None = None
) -> OperationalError:
    """Build the ``OperationalError`` Django wraps around a psycopg error."""
    exc = OperationalError(message)
    exc.__cause__ = cause
    return exc


def _context(language: str | None = None) -> dict:
    request = None
    if language is not None:
        request = RequestFactory().get(
            "/api/v1/requirements/", HTTP_ACCEPT_LANGUAGE=language
        )
    return {"view": None, "request": request}


def _middleware() -> DatabaseUnavailableMiddleware:
    return DatabaseUnavailableMiddleware(lambda request: None)


# ---------------------------------------------------------------------------
# Predicate
# ---------------------------------------------------------------------------


def test_sqlstate_57014_marks_a_statement_timeout() -> None:
    exc = _wrapped("query canceled", _QueryCanceled())
    assert is_db_statement_timeout(exc) is True


def test_message_text_is_the_fallback_without_a_cause() -> None:
    assert is_db_statement_timeout(_wrapped()) is True


def test_query_canceled_class_name_is_the_fallback_without_a_sqlstate() -> None:
    cause = type("QueryCanceled", (Exception,), {})()
    assert is_db_statement_timeout(_wrapped("connection lost", cause)) is True


@pytest.mark.parametrize(
    "exc",
    [
        OperationalError(_UNRELATED),
        OperationalError(_SATURATION),
        RuntimeError("statement timeout"),
        # A bare mention is not the abort phrase: a bad parameter value is a
        # configuration fault, never a transient 504.
        OperationalError("invalid value for parameter statement timeout"),
    ],
)
def test_unrelated_exceptions_are_not_statement_timeouts(
    exc: BaseException,
) -> None:
    assert is_db_statement_timeout(exc) is False


# ---------------------------------------------------------------------------
# DRF exception handler
# ---------------------------------------------------------------------------


def test_handler_maps_timeout_to_504_envelope() -> None:
    response = reqogniloom_exception_handler(
        _wrapped(cause=_QueryCanceled()), _context()
    )

    assert response is not None
    assert response.status_code == 504
    assert set(response.data) == {"error"}
    error = response.data["error"]
    assert error["code"] == "GATEWAY_TIMEOUT"
    assert error["details"] == []
    # build_error_response always emits request_id (null outside a request).
    assert "request_id" in error
    assert response["Retry-After"] == "5"


@pytest.mark.parametrize("language", ["de", "en"])
def test_handler_504_message_is_localised(language: str) -> None:
    response = reqogniloom_exception_handler(_wrapped(), _context(language))

    assert response is not None
    assert response.data["error"]["message"] == get_error_message(
        "GATEWAY_TIMEOUT", language
    )


def test_handler_keeps_saturation_as_503_with_retry_after_1() -> None:
    response = reqogniloom_exception_handler(
        OperationalError(_SATURATION), _context()
    )

    assert response is not None
    assert response.status_code == 503
    assert response.data["error"]["code"] == "DB_UNAVAILABLE"
    # The explicit value wins over the generic 503/504 default.
    assert response["Retry-After"] == "1"


def test_handler_gives_a_drf_503_the_default_retry_after() -> None:
    class _Unavailable(APIException):
        status_code = 503
        default_detail = "temporarily unavailable"

    response = reqogniloom_exception_handler(_Unavailable(), _context())

    assert response is not None
    assert response.status_code == 503
    assert response.data["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert response["Retry-After"] == "5"


# ---------------------------------------------------------------------------
# Middleware backstop (plain-Django /api/ path, no DRF dispatch)
# ---------------------------------------------------------------------------


def test_middleware_maps_timeout_to_json_504() -> None:
    request = RequestFactory().get(
        "/api/v1/some/plain/django/view/", HTTP_ACCEPT_LANGUAGE="de"
    )
    response = _middleware().process_exception(
        request, _wrapped(cause=_QueryCanceled())
    )

    assert response is not None
    assert response.status_code == 504
    assert response["Content-Type"].startswith("application/json")
    # JsonResponse (unlike a Django test-client response) exposes no .json().
    body = json.loads(response.content)
    assert body["error"]["code"] == "GATEWAY_TIMEOUT"
    assert body["error"]["details"] == []
    assert body["error"]["message"] == get_error_message("GATEWAY_TIMEOUT", "de")
    # Three-field convention outside a request: no id to mirror, so the field
    # is omitted rather than emitted as null.
    assert "request_id" not in body["error"]
    assert response["Retry-After"] == "5"


@pytest.mark.django_db
def test_plain_django_api_path_mirrors_the_request_id(monkeypatch) -> None:
    """The 504 body carries the same id as the X-Request-ID header (#2343)."""
    from django.test import Client

    from reqogniloom.version import VersionView

    def _raise(self, request, *args, **kwargs):
        raise _wrapped()

    monkeypatch.setattr(VersionView, "get", _raise)

    response = Client().get("/api/v1/version/")

    assert response.status_code == 504
    body = response.json()
    assert body["error"]["code"] == "GATEWAY_TIMEOUT"
    assert body["error"]["request_id"] == response["X-Request-ID"]


def test_middleware_keeps_saturation_as_503_with_retry_after_1() -> None:
    request = RequestFactory().get("/api/v1/version/")
    response = _middleware().process_exception(
        request, OperationalError(_SATURATION)
    )

    assert response is not None
    assert response.status_code == 503
    assert json.loads(response.content)["error"]["code"] == "DB_UNAVAILABLE"
    assert response["Retry-After"] == "1"


def test_middleware_leaves_non_api_path_to_django() -> None:
    request = RequestFactory().get("/health/ready")
    assert _middleware().process_exception(request, _wrapped()) is None


def test_middleware_does_not_swallow_unrelated_error_on_api_path() -> None:
    request = RequestFactory().get("/api/v1/version/")
    assert (
        _middleware().process_exception(request, OperationalError(_UNRELATED))
        is None
    )
