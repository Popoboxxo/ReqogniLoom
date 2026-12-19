"""RES-01 residual (AUD-2026-09-030 / N3) — bounded Redis cache DNS.

The prior RES-01 commit added ``socket_connect_timeout``/``socket_timeout`` to
``CACHES["default"]["OPTIONS"]``, but those bound the TCP handshake, not the
``socket.getaddrinfo`` call redis-py makes first. When Redis is stopped in the
Compose stack its service name stops resolving and every cache op blocked in the
resolver (~3.85 s each, ~6 ops) — the rate-limit fail-open branch never received
the exception it waits for (REVIEW_LIVE_CRITICALS.md, AUD-030/N3).

These tests pin the fix from ``reqogniloom.bounded_dns``:

* a blocking ``getaddrinfo`` is abandoned after the configured budget and raises
  (so the documented fail-open path runs);
* that failure opens a short cooldown, so a request's *remaining* cache ops fail
  fast instead of each paying the budget again;
* the production ``CACHES`` actually installs the bounded pool;
* end to end, ``check_mcp_ip_rate_limit`` (the MCP acceptance path) returns its
  fail-open result well inside the 8 s budget while DNS is hanging. The budget
  decision is proven with a deterministic wait double instead of a wall clock
  (#2322), and a negative control shows the same hang does *not* produce the
  fail-open result when the scope is fail-closed.

The first two are pure unit tests (no DB). The last two use a real
``django.core.cache.backends.redis.RedisCache`` pointed at an unresolvable host
with ``getaddrinfo`` stubbed to hang, so they exercise Django -> redis-py -> our
connection class without needing a live Redis.
"""
from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

import pytest
import redis
from django.test import RequestFactory, override_settings

from reqogniloom import bounded_dns

#: Test-side budget/cooldown, deliberately below the shipped 1.5s/2.0s defaults
#: so a regression fails fast instead of adding 8s to every run.
_TEST_BUDGET = 0.3


@pytest.fixture(autouse=True)
def _reset_resolver_state():
    bounded_dns.reset_resolver_state()
    yield
    bounded_dns.reset_resolver_state()


def _blocking_getaddrinfo(
    sleep_seconds: float,
    calls: list | None = None,
    block_host: str | None = None,
) -> Callable[..., list]:
    """``socket.getaddrinfo`` replacement that blocks before resolving.

    ``block_host`` restricts the stall to one hostname, so a test can verify
    that the cooldown is keyed per target without also stalling an unrelated
    (e.g. ``localhost``) lookup.
    """
    real = socket.getaddrinfo

    def _fake(host, port, *args, **kwargs):
        if block_host is not None and host != block_host:
            return real(host, port, *args, **kwargs)
        if calls is not None:
            calls.append((host, port))
        time.sleep(sleep_seconds)
        return real(host, port, *args, **kwargs)

    return _fake


# ---------------------------------------------------------------------------
# Resolver unit contract
# ---------------------------------------------------------------------------


def test_blocking_getaddrinfo_is_abandoned_within_budget(monkeypatch):
    """A DNS resolution that would hang is cut off at the budget, not awaited."""
    monkeypatch.setattr(socket, "getaddrinfo", _blocking_getaddrinfo(2.0))

    start = time.monotonic()
    with pytest.raises(OSError):
        bounded_dns.resolve_host_bounded(
            "cache-dns-budget.invalid", 6379, timeout=_TEST_BUDGET, cooldown=1.0
        )
    elapsed = time.monotonic() - start

    # Raising is what redis-py turns into ConnectionError and the throttle
    # catches. The load-bearing part: it happens at the budget, not after the
    # 2.0s the (stubbed) resolver wanted.
    assert elapsed < 1.0, f"resolution blocked for {elapsed:.2f}s despite budget"


def test_failure_opens_fail_fast_cooldown(monkeypatch):
    """After one failed lookup, retries raise immediately — no second wait.

    This is what bounds the *total* time of a request, which touches several
    cache keys: without the cooldown each would pay the budget again.
    """
    calls: list = []
    monkeypatch.setattr(socket, "getaddrinfo", _blocking_getaddrinfo(2.0, calls))

    with pytest.raises(OSError):
        bounded_dns.resolve_host_bounded(
            "cache-dns-cooldown.invalid", 6379, timeout=_TEST_BUDGET, cooldown=5.0
        )
    assert calls, "the first attempt must have reached getaddrinfo"
    calls_after_first = len(calls)

    start = time.monotonic()
    with pytest.raises(OSError):
        bounded_dns.resolve_host_bounded(
            "cache-dns-cooldown.invalid", 6379, timeout=_TEST_BUDGET, cooldown=5.0
        )
    elapsed = time.monotonic() - start

    assert elapsed < 0.1, f"cooldown retry took {elapsed:.2f}s"
    assert len(calls) == calls_after_first, "no new resolver attempt during cooldown"


def test_cooldown_is_per_host(monkeypatch):
    """A down host must not poison an unrelated Redis target."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        _blocking_getaddrinfo(2.0, block_host="cache-dns-a.invalid"),
    )

    with pytest.raises(OSError):
        bounded_dns.resolve_host_bounded(
            "cache-dns-a.invalid", 6379, timeout=_TEST_BUDGET, cooldown=5.0
        )

    # Different host: real resolution (localhost) must not be short-circuited.
    infos = bounded_dns.resolve_host_bounded(
        "localhost", 6379, timeout=1.0, cooldown=5.0
    )
    assert infos


# ---------------------------------------------------------------------------
# Settings contract — the production cache must install the bounded pool
# ---------------------------------------------------------------------------


def test_production_cache_installs_bounded_dns_pool():
    import reqogniloom.settings as base_settings

    options = base_settings.CACHES["default"]["OPTIONS"]
    assert options.get("pool_class") == (
        "reqogniloom.bounded_dns.BoundedRedisConnectionPool"
    )


def test_dns_budget_settings_are_conservative():
    import reqogniloom.settings as base_settings

    assert 0 < base_settings.CACHE_DNS_TIMEOUT <= 5
    assert 0 < base_settings.CACHE_UNHEALTHY_COOLDOWN <= 10
    # TOTAL budget must leave room inside the 8s MCP acceptance.
    assert (
        base_settings.CACHE_DNS_TIMEOUT + base_settings.CACHE_UNHEALTHY_COOLDOWN
    ) < 8


# ---------------------------------------------------------------------------
# rediss:// — TLS deployments must get the bounded DNS path, SNI intact
# ---------------------------------------------------------------------------


def test_from_url_installs_bounded_connection_for_redis_and_rediss():
    """Both TCP schemes must resolve through the bounded resolver.

    The prior fix only wired ``redis://``; a ``rediss://`` deployment silently
    kept redis-py's unbounded ``SSLConnection`` (AUD-030 residual).
    """
    plain = bounded_dns.BoundedRedisConnectionPool.from_url(
        "redis://cache-scheme.invalid:6379/1"
    )
    tls = bounded_dns.BoundedRedisConnectionPool.from_url(
        "rediss://cache-scheme.invalid:6379/1"
    )

    assert plain.connection_class is bounded_dns.BoundedDnsConnection
    assert tls.connection_class is bounded_dns.BoundedSslDnsConnection


def test_from_url_leaves_unix_socket_untouched():
    """``unix://`` involves no DNS, so it must not be replaced."""
    pool = bounded_dns.BoundedRedisConnectionPool.from_url("unix:///tmp/redis.sock")
    assert pool.connection_class is not bounded_dns.BoundedDnsConnection
    assert pool.connection_class is not bounded_dns.BoundedSslDnsConnection


def test_ssl_connect_pins_address_for_tcp_but_keeps_sni_hostname(monkeypatch):
    """The numeric address is pinned for the raw connect only.

    During the TLS handshake ``self.host`` must be the original hostname so
    redis-py's ``server_hostname`` (SNI / certificate verification) is correct.
    """
    from redis.connection import Connection

    pinned_hosts: list = []
    wrapped_hosts: list = []
    dummy_sock = object()

    def fake_tcp_connect(self):
        pinned_hosts.append(self.host)
        return dummy_sock

    def fake_wrap(self, sock):
        wrapped_hosts.append(self.host)
        return sock

    monkeypatch.setattr(
        bounded_dns,
        "resolve_host_bounded",
        lambda host, port, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))
        ],
    )
    monkeypatch.setattr(Connection, "_connect", fake_tcp_connect)
    monkeypatch.setattr(redis.SSLConnection, "_wrap_socket_with_ssl", fake_wrap)

    conn = bounded_dns.BoundedSslDnsConnection(host="cache-tls.invalid", port=6379)
    result = conn._connect()

    assert result is dummy_sock
    assert pinned_hosts == ["127.0.0.1"], "raw TCP connect must use the pinned address"
    assert wrapped_hosts == ["cache-tls.invalid"], "TLS wrap must see the hostname (SNI)"
    assert conn.host == "cache-tls.invalid", "hostname must be restored after connect"


# ---------------------------------------------------------------------------
# Read-stall breaker — a frozen-but-listening server must fail fast
# ---------------------------------------------------------------------------


def test_read_timeout_opens_fail_fast_cooldown(monkeypatch):
    """A read timeout on a command must trip the same cooldown as DNS failures.

    A frozen Redis that still accepts TCP connects never fails in ``_connect``;
    without a read-failure breaker every following cache op pays
    ``socket_timeout`` again (AUD-030 residual #2).
    """
    conn = bounded_dns.BoundedDnsConnection(host="cache-read-stall.invalid", port=6379)
    monkeypatch.setattr(socket, "getaddrinfo", _blocking_getaddrinfo(2.0))

    def raise_timeout(*args, **kwargs):
        raise TimeoutError("simulated frozen server")

    monkeypatch.setattr(conn._parser, "read_response", raise_timeout)

    with pytest.raises(redis.exceptions.TimeoutError):
        conn.read_response(disconnect_on_error=False)

    # The read failure must have opened the cooldown: the next resolution for
    # the same target fails immediately instead of paying the DNS budget again.
    start = time.monotonic()
    with pytest.raises(OSError):
        bounded_dns.resolve_host_bounded(
            "cache-read-stall.invalid", 6379, timeout=_TEST_BUDGET, cooldown=5.0
        )
    elapsed = time.monotonic() - start
    assert elapsed < 0.1, "read stall did not trip the fail-fast cooldown"


def _stalling_getaddrinfo(
    release: "threading.Event", calls: list | None = None
) -> Callable[..., list]:
    """``socket.getaddrinfo`` replacement that blocks until *release* is set.

    Unlike :func:`_blocking_getaddrinfo` this does not occupy a daemon thread
    for a fixed wall-clock duration: the test releases the worker as soon as the
    assertion it cares about has run, so an abandoned resolver thread cannot
    linger into the next test.
    """
    real = socket.getaddrinfo

    def _fake(host, port, *args, **kwargs):
        if calls is not None:
            calls.append((host, port))
        release.wait(5.0)
        return real(host, port, *args, **kwargs)

    return _fake


class _BudgetExpiryDouble:
    """Deterministic stand-in for the ``threading.Event`` that bounds a lookup.

    ``wait`` reports "budget exhausted" immediately instead of waiting, and
    records every timeout it was asked to honour. That makes two things provable
    without a wall clock (#2322):

    * the configured budget was actually applied to the wait, and
    * the timeout branch — not some unrelated crash — is what let the throttle
      fail open.
    """

    def __init__(self) -> None:
        self.waits: list[float | None] = []

    @staticmethod
    def set() -> None:
        """Interface parity with ``threading.Event``; the worker never unblocks."""

    @staticmethod
    def is_set() -> bool:
        return False

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        return False


# ---------------------------------------------------------------------------
# End to end — the MCP throttle fails open inside the budget
# ---------------------------------------------------------------------------


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": "redis://cache-dns-throttle.invalid:6379/1",
            "OPTIONS": {
                "socket_connect_timeout": 0.5,
                "socket_timeout": 0.5,
                "pool_class": "reqogniloom.bounded_dns.BoundedRedisConnectionPool",
            },
        }
    },
    CACHE_DNS_TIMEOUT=_TEST_BUDGET,
    CACHE_UNHEALTHY_COOLDOWN=3.0,
)
@pytest.mark.django_db
def test_mcp_throttle_fails_open_within_budget_on_dns_hang(monkeypatch):
    """With DNS hanging, the MCP IP throttle answers (fail-open) inside budget.

    ``None`` is the throttle's "allowed, not limited" result — the documented
    fail-open contract on a cache outage. Before the fix this path paid the raw
    resolver stall once per cache op (multi-second), which is exactly the AUD-030
    hang; the cooldown + budget now cap it.

    The budget is driven through a deterministic double rather than a wall clock
    (#2322): the previous ``elapsed < 1.5`` assertion measured the scheduler, not
    the code, and flaked at 1.65 s under parallel load. The double proves the
    *decision* — the bound was asked to wait exactly ``CACHE_DNS_TIMEOUT`` and
    reported expiry — and the real-time ceiling below is only a generous sanity
    check.
    """
    from mcp_server.throttling import check_mcp_ip_rate_limit

    budget = _BudgetExpiryDouble()
    release = threading.Event()
    calls: list = []
    monkeypatch.setattr(bounded_dns, "_new_bound_event", lambda: budget)
    monkeypatch.setattr(socket, "getaddrinfo", _stalling_getaddrinfo(release, calls))
    request = RequestFactory().post("/mcp/", REMOTE_ADDR="10.10.0.1")

    start = time.monotonic()
    try:
        result = check_mcp_ip_rate_limit(request)
    finally:
        release.set()  # let the abandoned resolver thread exit
    elapsed = time.monotonic() - start

    assert result is None, "cache outage must fail open (allow the request)"
    assert calls, "the bounded lookup was never attempted — the cache was not hit"
    assert budget.waits, "no bounded wait was performed — the timeout path is untested"
    mismatched_waits = [
        wait for wait in budget.waits if wait != pytest.approx(_TEST_BUDGET)
    ]
    assert not mismatched_waits, (
        f"bounded lookup ignored CACHE_DNS_TIMEOUT={_TEST_BUDGET}: {budget.waits}"
    )
    assert elapsed < 5.0, (
        f"MCP throttle took {elapsed:.2f}s with Redis DNS hanging "
        f"(budget {_TEST_BUDGET}s); must fail open well inside 8s"
    )


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": "redis://cache-dns-negative.invalid:6379/1",
            "OPTIONS": {
                "socket_connect_timeout": 0.5,
                "socket_timeout": 0.5,
                "pool_class": "reqogniloom.bounded_dns.BoundedRedisConnectionPool",
            },
        }
    },
    CACHE_DNS_TIMEOUT=_TEST_BUDGET,
    CACHE_UNHEALTHY_COOLDOWN=3.0,
)
@pytest.mark.django_db
def test_negative_control_throttle_that_does_not_fail_open_refuses(monkeypatch):
    """Negative control for the fail-open proof above (#2322).

    The identical DNS hang is driven, but the scope is moved into
    :data:`rest_api.throttling.FAIL_CLOSED_SCOPES` — the authentication-scope
    policy. A throttle that does **not** fail open must return a retry-after
    instead of ``None``, so this is the assertion the positive test would fail
    on if its ``result is None`` were vacuous (for example if the cache call had
    silently succeeded instead of raising).
    """
    from mcp_server.throttling import check_mcp_ip_rate_limit
    from rest_api import throttling as rest_throttling

    budget = _BudgetExpiryDouble()
    release = threading.Event()
    monkeypatch.setattr(bounded_dns, "_new_bound_event", lambda: budget)
    monkeypatch.setattr(socket, "getaddrinfo", _stalling_getaddrinfo(release))
    monkeypatch.setattr(rest_throttling, "FAIL_CLOSED_SCOPES", frozenset({"mcp_ip"}))
    request = RequestFactory().post("/mcp/", REMOTE_ADDR="10.10.0.3")

    try:
        result = check_mcp_ip_rate_limit(request)
    finally:
        release.set()

    assert budget.waits, "the negative control must reach the bounded wait too"
    assert result is not None, (
        "a throttle that does not fail open must return a retry-after, not None"
    )
    assert result >= 1.0


@pytest.mark.django_db
@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": "rediss://cache-tls-throttle.invalid:6379/1",
            "OPTIONS": {
                "socket_connect_timeout": 0.5,
                "socket_timeout": 0.5,
                "pool_class": "reqogniloom.bounded_dns.BoundedRedisConnectionPool",
            },
        }
    },
    CACHE_DNS_TIMEOUT=_TEST_BUDGET,
    CACHE_UNHEALTHY_COOLDOWN=3.0,
)
def test_mcp_throttle_fails_open_within_budget_on_rediss_dns_hang(monkeypatch):
    """A TLS (``rediss://``) cache outage must fail open inside the budget too.

    Before the fix ``rediss://`` kept redis-py's default ``SSLConnection``, so
    this path paid the raw resolver stall per cache op — the same AUD-030 hang,
    just on the TLS deployment.

    Like the plain-``redis://`` case above, the budget decision is proven with a
    deterministic wait double instead of a wall clock (#2322).
    """
    from mcp_server.throttling import check_mcp_ip_rate_limit

    budget = _BudgetExpiryDouble()
    release = threading.Event()
    calls: list = []
    monkeypatch.setattr(bounded_dns, "_new_bound_event", lambda: budget)
    monkeypatch.setattr(socket, "getaddrinfo", _stalling_getaddrinfo(release, calls))
    request = RequestFactory().post("/mcp/", REMOTE_ADDR="10.10.0.2")

    start = time.monotonic()
    try:
        result = check_mcp_ip_rate_limit(request)
    finally:
        release.set()
    elapsed = time.monotonic() - start

    assert result is None, "cache outage must fail open (allow the request)"
    assert calls, "the bounded lookup was never attempted — the cache was not hit"
    assert budget.waits, "no bounded wait was performed — the timeout path is untested"
    mismatched_waits = [
        wait for wait in budget.waits if wait != pytest.approx(_TEST_BUDGET)
    ]
    assert not mismatched_waits, (
        f"bounded lookup ignored CACHE_DNS_TIMEOUT={_TEST_BUDGET}: {budget.waits}"
    )
    assert elapsed < 5.0, (
        f"MCP throttle took {elapsed:.2f}s with rediss DNS hanging "
        f"(budget {_TEST_BUDGET}s); must fail open well inside 8s"
    )


# ---------------------------------------------------------------------------
# Address family (#2518 H-111) — socket_type is not blindly a DNS family
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("socket_type", "expected_family"),
    [
        # redis-py's default: AF_UNSPEC, i.e. resolve IPv4 and IPv6.
        pytest.param(0, socket.AF_UNSPEC, id="default"),
        # redis-py overloads socket_type as the family, so force-IPv4 stays.
        pytest.param(socket.AF_INET, socket.AF_INET, id="force-ipv4"),
        # The audit case: SOCK_STREAM is 1 == AF_UNIX on Linux, so forwarding
        # it as the family made getaddrinfo fail for every cache lookup.
        pytest.param(socket.SOCK_STREAM, socket.AF_UNSPEC, id="sock-stream"),
    ],
)
@pytest.mark.parametrize(
    "connection_class",
    [
        pytest.param(bounded_dns.BoundedDnsConnection, id="redis"),
        pytest.param(bounded_dns.BoundedSslDnsConnection, id="rediss"),
    ],
)
def test_connect_resolves_with_an_address_family_not_socket_type(
    monkeypatch, connection_class, socket_type, expected_family
):
    """The bounded lookup must never receive a ``SOCK_*`` value as *family*.

    ``Connection.socket_type`` is named like a socket type but redis-py uses it
    as the getaddrinfo address family (0 by default). Only real TCP families
    are forwarded; anything else falls back to ``AF_UNSPEC`` instead of
    breaking resolution.
    """
    captured: dict = {}

    def fake_resolve(host, port, **kwargs):
        captured.update(kwargs, host=host, port=port)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(bounded_dns, "resolve_host_bounded", fake_resolve)
    monkeypatch.setattr(redis.Connection, "_connect", lambda self: object())
    monkeypatch.setattr(
        redis.SSLConnection, "_wrap_socket_with_ssl", lambda self, sock: sock
    )

    conn = connection_class(
        host="cache-family.invalid", port=6379, socket_type=socket_type
    )
    conn._connect()

    assert captured["family"] == expected_family
    assert captured["socktype"] == socket.SOCK_STREAM
