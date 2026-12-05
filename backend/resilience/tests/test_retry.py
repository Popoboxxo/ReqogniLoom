"""Tests for the bounded retry helper (issue #2231).

The index backfill lost 574 entities to httpx-level ``ResponseHandlingException``
because nothing retried a transient transport failure. These tests pin the
contract of the helper that fixes it: transient classes are retried with a
bounded, jittered exponential schedule; permanent ones (4xx, ImportError,
``NonRetryableError``) fail on the first attempt; the final failure is re-raised
unchanged so callers can report the real error class.
"""
from __future__ import annotations

import pytest

from resilience.policies import NonRetryableError
from resilience.retry import DEFAULT_RETRY_POLICY, is_transient, retry_call


class _StatusError(Exception):
    """Stand-in for an SDK error that exposes an HTTP status."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _factory(exc: BaseException, failures: int, result: str = "ok"):
    """Return a callable that raises *exc* *failures* times, then succeeds."""
    calls: list[int] = []

    def operation() -> str:
        calls.append(1)
        if len(calls) <= failures:
            raise exc
        return result

    operation.calls = calls  # type: ignore[attr-defined]
    return operation


def test_transient_failure_is_retried_until_success() -> None:
    sleeps: list[float] = []
    operation = _factory(ConnectionError("connection reset"), failures=2)

    result = retry_call(operation, max_retries=3, sleep=sleeps.append)

    assert result == "ok"
    assert len(operation.calls) == 3
    assert len(sleeps) == 2


def test_backoff_grows_and_stays_inside_the_jitter_band() -> None:
    """delay(attempt) is ``base/2 .. base`` (equal jitter) and grows per attempt."""
    sleeps: list[float] = []
    operation = _factory(TimeoutError("timed out"), failures=2)

    retry_call(operation, max_retries=3, sleep=sleeps.append)

    first, second = DEFAULT_RETRY_POLICY.backoff_delay(1), DEFAULT_RETRY_POLICY.backoff_delay(2)
    assert first / 2 <= sleeps[0] <= first
    assert second / 2 <= sleeps[1] <= second
    assert sleeps[0] < sleeps[1]


def test_budget_is_exhausted_then_the_real_exception_is_raised() -> None:
    operation = _factory(ConnectionError("still down"), failures=10)

    with pytest.raises(ConnectionError, match="still down"):
        retry_call(operation, max_retries=2, sleep=lambda _: None)

    assert len(operation.calls) == 3  # 1 attempt + 2 retries


def test_zero_retries_disables_retrying() -> None:
    operation = _factory(ConnectionError("down"), failures=1)

    with pytest.raises(ConnectionError):
        retry_call(operation, max_retries=0, sleep=lambda _: None)

    assert len(operation.calls) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_client_error_status_is_permanent(status: int) -> None:
    operation = _factory(_StatusError(status), failures=1)

    with pytest.raises(_StatusError):
        retry_call(operation, max_retries=3, sleep=lambda _: None)

    assert len(operation.calls) == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_rate_limit_and_server_errors_are_retried(status: int) -> None:
    operation = _factory(_StatusError(status), failures=1)

    assert retry_call(operation, max_retries=1, sleep=lambda _: None) == "ok"
    assert len(operation.calls) == 2


def test_non_retryable_error_from_the_shared_taxonomy_is_not_retried() -> None:
    operation = _factory(NonRetryableError("bad request"), failures=1)

    with pytest.raises(NonRetryableError):
        retry_call(operation, max_retries=3, sleep=lambda _: None)

    assert len(operation.calls) == 1


def test_import_error_is_permanent() -> None:
    operation = _factory(ImportError("qdrant-client not installed"), failures=1)

    with pytest.raises(ImportError):
        retry_call(operation, max_retries=3, sleep=lambda _: None)

    assert len(operation.calls) == 1


def test_unknown_exception_is_treated_as_transient() -> None:
    """Fail-safe: an unrecognised error is retried (bounded) rather than lost."""
    operation = _factory(RuntimeError("mystery"), failures=1)

    assert retry_call(operation, max_retries=1, sleep=lambda _: None) == "ok"
    assert len(operation.calls) == 2


def test_qdrant_response_handling_exception_name_is_transient() -> None:
    """The class behind issue #2231's failures is classified by name.

    ``qdrant_client`` is an optional dependency, so the real type is not
    imported here -- the classifier deliberately matches on the class name
    (across the MRO) for exactly this reason.
    """
    exception_type = type("ResponseHandlingException", (Exception,), {})

    assert is_transient(exception_type("connection reset")) is True


def test_success_on_first_attempt_never_sleeps() -> None:
    sleeps: list[float] = []

    assert retry_call(lambda: "ok", max_retries=3, sleep=sleeps.append) == "ok"
    assert sleeps == []
