"""Bounded retry with exponential backoff and jitter (issue #2231).

Why not :class:`resilience.policy_engine.PolicyEngine`?
-------------------------------------------------------
``PolicyEngine`` is the right tool for an *optional* outbound call whose
failure may degrade gracefully: on exhaustion it reports to the circuit
breaker and returns a :class:`~resilience.policies.FallbackResponse` instead
of raising. A backfill must not degrade silently -- it has to know, per
entity, that the write did not happen so it can report the id and exit
non-zero. ``PolicyEngine`` also wraps every attempt in a worker thread for its
wall-clock timeout, which is wasted machinery for a management command that
already runs under the provider's own socket timeout.

So this module provides the small piece ``PolicyEngine`` does not: a
bounded retry loop that *re-raises* the final failure, reuses the shared
:class:`~resilience.policies.Policy` for the exponential schedule (so the
backoff curve stays in one place) and classifies failures with the same
transient/permanent split as :func:`llm_adapter.resilient_transport.
classify_exception` -- without importing Layer 1 from Layer 0.

Jitter is "equal jitter": half of the exponential delay is fixed, the other
half is uniform noise in ``[0, delay/2]``. That keeps the exponential growth
predictable while de-synchronising parallel workers whose retries would
otherwise land in the same instant and re-create the overload that caused the
failure.

Usage::

    from resilience.retry import retry_call

    result = retry_call(lambda: client.upsert(...), max_retries=3)
"""
from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import Any, TypeVar

from resilience.policies import NonRetryableError, Policy, TransientError

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Default schedule for a retryable I/O call (embedding provider, vector DB).
#: Attempts are ``max_retries + 1``; delays are 0.5s, 1s, 2s (+/- half jitter)
#: capped at 8s, i.e. a 3-retry budget spends at most ~3.5s of wall clock on
#: waiting -- negligible next to a single embedding round trip.
DEFAULT_RETRY_POLICY = Policy(
    timeout_seconds=30.0,
    max_retries=3,
    backoff_base_seconds=0.5,
    backoff_factor=2.0,
    backoff_max_seconds=8.0,
)

#: Sleep hook, module-level so tests can replace it with a no-op.
_sleep: Callable[[float], None] = time.sleep
#: Jitter source, module-level so tests can pin it.
_uniform: Callable[[float, float], float] = random.uniform

#: HTTP statuses worth retrying: rate limit, request timeout, too early and
#: every server error. Other 4xx are permanent (a malformed request will not
#: get better on the second attempt).
_RETRYABLE_STATUS = frozenset({408, 425, 429})

#: Exception class names that are transient by nature. Checked by name
#: (across the MRO) on purpose: the concrete types live in optional packages
#: (``qdrant_client``, ``httpx``, provider SDKs) that this layer must not
#: import, and their public spellings differ between versions.
_TRANSIENT_NAMES = frozenset({
    # qdrant_client: the response could not be read (connection reset, short
    # read) -- the exact class behind 574/577 failures in issue #2231.
    "ResponseHandlingException",
    # httpx / httpcore transport errors.
    "ConnectError",
    "ConnectTimeout",
    "ReadError",
    "ReadTimeout",
    "WriteError",
    "WriteTimeout",
    "PoolTimeout",
    "ProtocolError",
    "RemoteProtocolError",
    "TimeoutException",
    # Provider SDK connection/timeout wrappers (openai, anthropic).
    "APIConnectionError",
    "APITimeoutError",
})


def _status_code(exc: BaseException) -> int | None:
    """Best-effort HTTP status extraction from heterogeneous client exceptions.

    Mirrors ``llm_adapter.resilient_transport._extract_status_code``: SDK
    errors expose ``status_code``, ``requests.HTTPError`` exposes
    ``response.status_code``. Returns ``None`` when neither is present.
    """
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _has_class_name(exc: BaseException, names: frozenset[str]) -> bool:
    return any(klass.__name__ in names for klass in type(exc).__mro__)


def is_transient(exc: BaseException) -> bool:
    """Return whether *exc* is worth a second attempt.

    Decision order:

    1. The shared resilience taxonomy wins: :class:`TransientError` retries,
       :class:`NonRetryableError` does not.
    2. An HTTP status decides: 429/408/425 and any 5xx retry, every other
       4xx is permanent (a rejected request will be rejected again).
    3. A known transport class name retries (qdrant ``ResponseHandlingException``,
       httpx timeouts/connection errors).
    4. ``ImportError`` is permanent -- retrying a missing optional package is
       pointless.
    5. Anything else is treated as transient. Fail-safe, and bounded by the
       retry budget: losing an entity because an unrecognised error was
       assumed permanent is worse than spending a few seconds on retries.
    """
    if isinstance(exc, NonRetryableError):
        return False
    if isinstance(exc, TransientError):
        return True

    status = _status_code(exc)
    if status is not None:
        return status in _RETRYABLE_STATUS or status >= 500

    if _has_class_name(exc, _TRANSIENT_NAMES):
        return True
    if isinstance(exc, ImportError):
        return False
    return True


def retry_call(
    operation: Callable[[], T],
    *,
    max_retries: int = DEFAULT_RETRY_POLICY.max_retries,
    policy: Policy | None = None,
    retry_if: Callable[[BaseException], bool] = is_transient,
    sleep: Callable[[float], None] | None = None,
) -> T:
    """Run *operation*, retrying transient failures with exponential backoff.

    Args:
        operation: Zero-argument callable performing the I/O.
        max_retries: Retries *after* the first attempt; ``0`` means a single
            attempt (no behaviour change for callers that opt out).
        policy: Backoff schedule; defaults to :data:`DEFAULT_RETRY_POLICY`.
        retry_if: Classification predicate; defaults to :func:`is_transient`.
        sleep: Sleep hook (injectable so tests do not actually wait).

    Returns:
        The operation's return value on the first successful attempt.

    Raises:
        BaseException: The final failure when the budget is exhausted or the
            exception is classified as permanent. Never a synthetic wrapper --
            the caller sees the real error class (which is what the indexer
            reports as the failure reason).
    """
    attempts = max(1, int(max_retries) + 1)
    schedule = policy or DEFAULT_RETRY_POLICY
    sleep_fn = sleep if sleep is not None else _sleep

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt == attempts or not retry_if(exc):
                raise
            delay = schedule.backoff_delay(attempt)
            delay = delay / 2 + _uniform(0.0, delay / 2)
            # DEBUG on purpose: a provider outage retries thousands of times in a
            # backfill, and a WARNING per retry would bury the one line that
            # matters. The caller reports the final failures (and their entity
            # ids); this line is for diagnosing a single flaky call.
            logger.debug(
                "%s attempt %d/%d failed (%s); retrying in %.2fs",
                getattr(operation, "__qualname__", "operation"),
                attempt,
                attempts,
                type(exc).__name__,
                delay,
            )
            sleep_fn(delay)

    # ``range`` always returns above or raises; unreachable, but keeps the
    # type checker honest instead of an implicit ``None``.
    raise AssertionError("retry_call exhausted without result")


__all__ = ["DEFAULT_RETRY_POLICY", "is_transient", "retry_call"]
