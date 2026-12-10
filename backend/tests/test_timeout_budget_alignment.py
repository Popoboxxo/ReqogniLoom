"""Issue #2333 -- cross-layer AI timeout budget invariants (T1-T11).

The budget has one number per layer (docs/AI-TIMEOUT-BUDGET.md):

======  ==================================================  ======
T1      provider HTTP floor (``LLM_TIMEOUT``)                  30 s
T2      per-request LLM budget (``LLM_SYNC_TIMEOUT``)          60 s
T3      workspace-wide LLM budget (``LLM_LONG_RUNNING_TIMEOUT``) 180 s
T4      artifact-summary cap (``SUMMARY_SYNC_TIMEOUT_SECONDS``) 20 s
T5      Gunicorn ``--timeout`` (worker heartbeat, not a cap)   30 s
T6      Gunicorn ``--graceful-timeout``                         30 s
T7      nginx ``proxy_read_timeout``                           300 s
T8      browser default request budget                         30 s
T9      browser AI request budget                              290 s
T10     external MCP client                                external
T11     Honcho ask timeout                                    120 s
======  ==================================================  ======

This module is the single place where the values are read back from their
real sources (Django settings, ``deploy/docker-compose.yml``,
``backend/Dockerfile``, ``frontend/nginx.conf``, ``frontend/src/api/client.ts``,
``llm_adapter/providers.py``, ``memory/honcho_backend.py``) and checked against
each other -- a well-meant local raise of one number that breaks the ordering
fails here instead of in production as a 504.

Frontend files are not part of the backend test container's bind mounts, so
the tests that read them skip there (with a reason) and run on a full
checkout; the browser-side half of the same invariants is pinned by
``frontend/src/api/client.test.ts``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve()
#: ``.../backend`` on a checkout, ``/app`` in the backend test container.
_BACKEND_ROOT = _HERE.parents[1]
#: Repository root on a checkout; ``/`` in the container (no frontend mount).
_REPO_ROOT = _BACKEND_ROOT.parent

_GUNICORN_HEARTBEAT_SECONDS = 30


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_or_skip(relative: str) -> str:
    """Read a repo-relative file, skipping when the layout does not mount it."""
    path = _REPO_ROOT / relative
    if not path.is_file():
        pytest.skip(f"{relative} is not available in this checkout/layout")
    return _read(path)


# ---------------------------------------------------------------------------
# Value extraction -- one parser per source of truth
# ---------------------------------------------------------------------------


def _t1_provider_floor() -> int:
    source = _read(_BACKEND_ROOT / "llm_adapter" / "providers.py")
    match = re.search(r'_env_int\(\s*"LLM_TIMEOUT"\s*,\s*(\d+)\s*\)', source)
    assert match, "LLM_TIMEOUT default not found in providers.py"
    return int(match.group(1))


def _t2() -> int:
    from django.conf import settings

    return int(settings.LLM_SYNC_TIMEOUT_SECONDS)


def _t3() -> int:
    from django.conf import settings

    return int(settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS)


def _t4() -> int:
    from django.conf import settings

    return int(settings.SUMMARY_SYNC_TIMEOUT_SECONDS)


def _t5_t6_and_stop_grace() -> tuple[int, int, int]:
    backend = _backend_service_block()
    timeout = re.search(r"--timeout\s+(\d+)", backend)
    graceful = re.search(r"--graceful-timeout\s+(\d+)", backend)
    stop_grace = re.search(r"stop_grace_period:\s*(\d+)s", backend)
    assert timeout and graceful and stop_grace, "gunicorn/stop_grace settings not found"
    return int(timeout.group(1)), int(graceful.group(1)), int(stop_grace.group(1))


def _t7_nginx_read_timeout() -> int:
    nginx = _read_or_skip("frontend/nginx.conf")
    values = [int(v) for v in re.findall(r"proxy_read_timeout\s+(\d+)s;", nginx)]
    assert values, "no proxy_read_timeout in nginx.conf"
    # The tightest proxy block is the effective ceiling.
    return min(values)


def _t8_t9_browser_budgets() -> tuple[int, int]:
    client = _read_or_skip("frontend/src/api/client.ts")

    def _ms(name: str) -> int:
        match = re.search(rf"const {name} = ([\d_]+);", client)
        assert match, f"{name} not found in client.ts"
        return int(match.group(1).replace("_", ""))

    return _ms("REQUEST_TIMEOUT_MS"), _ms("LONG_RUNNING_REQUEST_TIMEOUT_MS")


def _browser_register_entries() -> list[tuple[int, str]]:
    """The (timeoutMs, serverBudget) pairs declared in AI_TIMEOUT_REGISTER.

    Each entry is parsed from its own ``pattern:``-delimited chunk, so a
    reordering of the entries (or of the keys inside one) cannot make one
    entry's budget be read from its neighbour. ``timeoutMs`` is either a
    numeric literal or one of the two exported budget constants, resolved to
    the same values the browser actually uses.
    """
    client = _read_or_skip("frontend/src/api/client.ts")
    default_ms, ai_ms = _t8_t9_browser_budgets()
    constants = {
        "REQUEST_TIMEOUT_MS": default_ms,
        "LONG_RUNNING_REQUEST_TIMEOUT_MS": ai_ms,
    }
    start = client.index("AI_TIMEOUT_REGISTER")
    end = client.index("];", start)
    register = client[start:end]

    entries: list[tuple[int, str]] = []
    for chunk in register.split("pattern:")[1:]:
        timeout = re.search(r"timeoutMs:\s*([A-Za-z0-9_]+)", chunk)
        budget = re.search(r'serverBudget:\s*"([^"]+)"', chunk)
        assert timeout and budget, f"incomplete register entry: {chunk[:120]}"
        raw = timeout.group(1)
        timeout_ms = (
            int(raw.replace("_", "")) if raw.replace("_", "").isdigit() else constants[raw]
        )
        entries.append((timeout_ms, budget.group(1)))
    assert entries, "AI_TIMEOUT_REGISTER parsed empty"
    return entries


def _t11_honcho_ask_timeout() -> float:
    """The *effective* Honcho ask timeout (env override included).

    Reading the module default would let an ambient ``MEMORY_ASK_TIMEOUT``
    push T11 past T2 (or past the proxy/browser ceilings) without this test
    noticing -- the invariant is about the value the SDK client is built with,
    which is exactly what ``_ask_timeout_s()`` returns.
    """
    from memory.honcho_backend import _ask_timeout_s

    return float(_ask_timeout_s())


def _backend_service_block() -> str:
    """Return only the ``backend:`` service block of the compose file.

    Scoping matters: ``--timeout``/``--graceful-timeout``/``stop_grace_period``
    also appear on other services (healthchecks, celery, ...), so a bare
    ``re.search`` over the whole file would silently retarget the assertion
    whenever the service order changes.
    """
    compose = _read(_REPO_ROOT / "deploy" / "docker-compose.yml")
    match = re.search(
        r"^  backend:\n(?P<body>.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)",
        compose,
        re.MULTILINE | re.DOTALL,
    )
    assert match, "backend service block not found in deploy/docker-compose.yml"
    return match.group("body")


# ---------------------------------------------------------------------------
# Backend-only invariants (always runnable, also inside the test container)
# ---------------------------------------------------------------------------


class TestBackendBudgets:
    def test_t1_provider_floor_le_t2(self):
        assert _t1_provider_floor() <= _t2()

    def test_t4_le_t2_lt_t3(self):
        assert _t4() <= _t2()
        assert _t2() < _t3()

    def test_t2_le_t11(self):
        assert _t2() <= _t11_honcho_ask_timeout()

    def test_summary_budget_is_unchanged(self):
        assert _t4() == 20

    def test_celery_limits_sit_above_t3(self):
        from django.conf import settings

        soft = int(settings.CELERY_TASK_SOFT_TIME_LIMIT)
        hard = int(settings.CELERY_TASK_TIME_LIMIT)
        assert _t3() < soft < hard
        # Derived from T3, not from an unrelated magic number: 20 s/40 s of
        # headroom so the worker is never killed while the LLM call can still
        # legitimately answer.
        assert soft == _t3() + 20
        assert hard == _t3() + 40

    def test_honcho_ask_timeout_default_is_120(self):
        assert _t11_honcho_ask_timeout() == 120.0


class TestGunicornFlags:
    def test_gunicorn_timeout_stays_30(self):
        """T5 is a heartbeat, not a request cap -- it must not be raised."""
        timeout, _, _ = _t5_t6_and_stop_grace()
        assert timeout == _GUNICORN_HEARTBEAT_SECONDS

    def test_t5_is_independent_of_the_llm_budgets(self):
        """No ordering invariant ties T5 to T2/T3/T11: it may be BELOW them."""
        timeout, _, _ = _t5_t6_and_stop_grace()
        assert timeout < _t2()
        assert timeout < _t3()
        assert timeout < _t11_honcho_ask_timeout()

    def test_t6_le_stop_grace_period(self):
        _, graceful, stop_grace = _t5_t6_and_stop_grace()
        assert graceful <= stop_grace

    def test_compose_declares_the_llm_sync_budget(self):
        compose = _read(_REPO_ROOT / "deploy" / "docker-compose.yml")
        assert "LLM_SYNC_TIMEOUT: ${LLM_SYNC_TIMEOUT:-60}" in compose

    def test_dockerfile_comment_no_longer_claims_a_request_cap(self):
        dockerfile = _read(_BACKEND_ROOT / "Dockerfile")
        assert "--timeout 30" in dockerfile or '"--timeout", "30"' in dockerfile
        # The old comment called --timeout a "hard limit on a single request".
        assert "hard limit on a single request" not in dockerfile
        assert "heartbeat" in dockerfile


# ---------------------------------------------------------------------------
# Cross-layer invariants -- need the frontend sources
# ---------------------------------------------------------------------------


class TestCrossLayerOrdering:
    def test_t3_lt_min_t7_t9(self):
        assert _t3() < min(_t7_nginx_read_timeout(), _t8_t9_browser_budgets()[1])

    def test_t11_le_min_t7_t9(self):
        assert _t11_honcho_ask_timeout() <= min(
            _t7_nginx_read_timeout(), _t8_t9_browser_budgets()[1]
        )

    def test_t9_exceeds_every_server_budget(self):
        _, ai_budget = _t8_t9_browser_budgets()
        assert ai_budget > max(_t2(), _t3(), _t4(), _t11_honcho_ask_timeout())

    def test_t8_stays_the_plain_request_budget(self):
        default_budget, ai_budget = _t8_t9_browser_budgets()
        assert default_budget == 30_000
        assert default_budget < ai_budget

    def test_nginx_allows_the_longest_server_budget(self):
        assert _t7_nginx_read_timeout() > max(_t3(), _t11_honcho_ask_timeout())

    def test_every_register_row_outlives_its_server_budget(self):
        """The register's ``serverBudget`` tag is a real constraint, not a label.

        Each browser budget must exceed the server budget the row names, so
        the browser never aborts a request the backend is still answering.
        ``none`` rows (no LLM on the server) are exempt.
        """
        server_ms = {
            "T2": _t2() * 1000,
            "T3": _t3() * 1000,
            "T4": _t4() * 1000,
            "T11": _t11_honcho_ask_timeout() * 1000,
        }
        for timeout_ms, budget in _browser_register_entries():
            if budget == "none":
                continue
            assert budget in server_ms, f"unknown serverBudget tag: {budget}"
            assert timeout_ms > server_ms[budget], (
                f"browser budget {timeout_ms}ms does not outlive its server "
                f"budget {budget}={server_ms[budget]:.0f}ms"
            )
