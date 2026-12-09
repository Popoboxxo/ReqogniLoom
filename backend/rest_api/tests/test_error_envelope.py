"""Tests for the unified REST error envelope (REQ-071).

Verifies that DRF exceptions are normalised to
``{"error": {"code", "message", "details"}}`` regardless of the raised
exception type, matching the explicit ``build_error_response`` format.

GitHub #1081: the ``code`` is the *named* registry code, not the HTTP status
number. It used to be ``"404"``/``"400"``, a value no other layer emits, so a
client branching on ``body.error.code`` had to match a numeric string.
"""
from __future__ import annotations

import pytest
from rest_framework.exceptions import APIException, NotFound, ValidationError

from rest_api.error_envelope import _STATUS_TO_CODE, reqogniloom_exception_handler
from rest_api.serializers_common import get_error_message


def _context() -> dict:
    return {"view": None, "request": None}


def test_not_found_wrapped_in_error_envelope() -> None:
    response = reqogniloom_exception_handler(NotFound(), _context())
    assert response is not None
    assert response.status_code == 404
    assert set(response.data) == {"error"}
    error = response.data["error"]
    assert set(error) == {"code", "message", "details"}
    assert error["code"] == "NOT_FOUND"
    assert isinstance(error["message"], str) and error["message"]


def test_validation_error_message_and_details() -> None:
    response = reqogniloom_exception_handler(
        ValidationError({"title": ["This field is required."]}), _context()
    )
    assert response is not None
    assert response.status_code == 400
    error = response.data["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"] == {"title": ["This field is required."]}


def test_already_normalised_response_is_passed_through() -> None:
    # An error already shaped like the envelope must not be double-wrapped.
    exc = ValidationError({"error": {"code": "X", "message": "already", "details": []}})
    response = reqogniloom_exception_handler(exc, _context())
    assert response is not None
    assert response.data == {"error": {"code": "X", "message": "already", "details": []}}


def test_non_drf_exception_returns_none() -> None:
    # Unhandled (non-DRF) exceptions fall through to Django's 500 handler.
    assert reqogniloom_exception_handler(RuntimeError("boom"), _context()) is None


# ---------------------------------------------------------------------------
# Issue #2343: the 504 family joins the registry, and transient statuses
# always tell the client when to retry.
# ---------------------------------------------------------------------------


def test_504_maps_to_the_gateway_timeout_registry_code() -> None:
    class _Timeout(APIException):
        status_code = 504
        default_detail = "upstream timed out"

    response = reqogniloom_exception_handler(_Timeout(), _context())

    assert response is not None
    assert response.status_code == 504
    assert response.data["error"]["code"] == "GATEWAY_TIMEOUT"
    assert response["Retry-After"] == "5"


@pytest.mark.parametrize("code", sorted(set(_STATUS_TO_CODE.values())))
def test_every_mapped_code_has_de_and_en_messages(code: str) -> None:
    # The CI rule from serializers_common: every registry key is bilingual.
    for language in ("de", "en"):
        message = get_error_message(code, language)
        assert message != code, f"{code} has no {language} message"
        assert message.strip()
