"""Issue #2333 -- every real provider call carries an explicit timeout.

This module is the regression gate of the AI timeout budget
(docs/AI-TIMEOUT-BUDGET.md):

1. the resolution defaults and invariants of :mod:`llm_adapter.timeouts`
   (T2 = 60 s, T3 = 180 s, near-budget ratio 0.8);
2. the router hands its resolved budget to the provider method as
   ``timeout=`` (it used to only enforce it on its own side of the thread);
3. the audit logger persists ``duration_ms``/``timeout_s`` without inventing
   values;
4. a static AST gate: a ``.complete(...)`` call in *production* code without a
   ``timeout`` keyword fails the suite. Without it the next new AI flow would
   silently inherit the provider's 30 s config default again -- exactly the
   class of bug #2333 fixed. Test doubles are out of scope (the gate only
   scans production modules), and the few deliberate exceptions are named in
   :data:`_TIMEOUT_GATE_ALLOWLIST` with a reason.
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from llm_adapter.timeouts import (
    DEFAULT_LONG_RUNNING_TIMEOUT_SECONDS,
    DEFAULT_SYNC_TIMEOUT_SECONDS,
    NEAR_TIMEOUT_RATIO,
    SINGLE_ARTIFACT_PURPOSES,
    WORKSPACE_WIDE_PURPOSES,
    is_near_timeout,
    resolve_timeout_seconds,
    warn_if_near_timeout,
)

#: Repository ``backend/`` root: this file lives in ``llm_adapter/tests/``.
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. Defaults and invariants
# ---------------------------------------------------------------------------


class TestTimeoutDefaults:
    def test_constants_are_the_approved_budget(self):
        assert DEFAULT_SYNC_TIMEOUT_SECONDS == 60.0
        assert DEFAULT_LONG_RUNNING_TIMEOUT_SECONDS == 180.0
        assert NEAR_TIMEOUT_RATIO == 0.8

    def test_settings_defaults_match_the_constants(self):
        from django.conf import settings as dj_settings

        # settings_test pins the same value, so this is the T2 budget.
        assert dj_settings.LLM_SYNC_TIMEOUT_SECONDS == 60
        assert dj_settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS == 180

    @pytest.mark.parametrize(
        "purpose", [None, "", "need_to_sysreq", "test_derive_from_requirement"]
    )
    def test_single_artifact_purposes_get_60s(self, purpose, settings):
        settings.LLM_SYNC_TIMEOUT_SECONDS = 60
        settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS = 180

        assert resolve_timeout_seconds(purpose) == 60.0

    def test_quality_assess_is_registered_as_single_artifact(self, settings):
        settings.LLM_SYNC_TIMEOUT_SECONDS = 60
        assert "quality_assess" in SINGLE_ARTIFACT_PURPOSES
        assert resolve_timeout_seconds("quality_assess") == 60.0

    @pytest.mark.parametrize("purpose", sorted(WORKSPACE_WIDE_PURPOSES))
    def test_workspace_wide_purposes_get_180s(self, purpose, settings):
        settings.LLM_SYNC_TIMEOUT_SECONDS = 60
        settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS = 180

        assert resolve_timeout_seconds(purpose) == 180.0

    def test_sync_budget_is_a_third_of_the_long_running_budget(self, settings):
        settings.LLM_SYNC_TIMEOUT_SECONDS = 60
        settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS = 180
        assert resolve_timeout_seconds(None) * 3 == resolve_timeout_seconds(
            "audit_ai_review"
        )


class TestNearTimeoutDetection:
    def test_fires_at_80_percent_of_the_budget(self):
        # 0.8 * 60 s = 48 s.
        assert is_near_timeout(48_000, 60) is True
        assert is_near_timeout(50_000, 60) is True
        assert is_near_timeout(47_999, 60) is False
        assert is_near_timeout(10_000, 60) is False

    def test_never_fires_without_a_bounded_budget_or_duration(self):
        assert is_near_timeout(None, 60) is False
        assert is_near_timeout(10_000, None) is False
        # A non-positive budget is "unbounded", not "instantly exceeded".
        assert is_near_timeout(10_000, 0) is False
        assert is_near_timeout(10_000, -5) is False

    def test_warning_names_purpose_provider_model_duration_and_timeout(self, caplog):
        logger = logging.getLogger("test.provider_call_timeout_gate")

        with caplog.at_level(logging.WARNING, logger=logger.name):
            fired = warn_if_near_timeout(
                logger,
                purpose="need_to_sysreq",
                provider="anthropic",
                model="claude-test",
                duration_ms=50_000,
                timeout_s=60,
            )

        assert fired is True
        message = caplog.records[-1].message
        for fragment in ("need_to_sysreq", "anthropic", "claude-test", "50000", "60"):
            assert fragment in message

    def test_no_warning_for_a_fast_call(self, caplog):
        logger = logging.getLogger("test.provider_call_timeout_gate")

        with caplog.at_level(logging.WARNING, logger=logger.name):
            fired = warn_if_near_timeout(
                logger,
                purpose="need_to_sysreq",
                provider="anthropic",
                model="claude-test",
                duration_ms=10_000,
                timeout_s=60,
            )

        assert fired is False
        assert caplog.records == []


# ---------------------------------------------------------------------------
# 2. The router passes its resolved budget through to the provider
# ---------------------------------------------------------------------------


class _RecordingProvider:
    """Provider double recording the per-call timeout it was handed."""

    PROVIDER_NAME = "recording"
    model_name = "recording-model"

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def validate_artifact(self, artifact_id: str, *, timeout: float | None = None):
        from llm_adapter.interface import LlmResult

        self.timeouts.append(timeout)
        return LlmResult(
            score=0.5, suggestions=[], provider="recording", model="m", token_usage=1
        )


def _recording_router():
    from unittest.mock import MagicMock

    from llm_adapter.audit_logger import LlmAuditLogger
    from llm_adapter.router import CapabilityRouter

    return CapabilityRouter(
        enabled_capabilities={"validate_artifact"},
        # No tenant context in these pure seam tests: a real logger would only
        # emit its (covered elsewhere) "audit write failed" warning.
        audit_logger=MagicMock(spec=LlmAuditLogger),
    )


class TestRouterPassesTheTimeoutToTheProvider:
    def test_router_hands_the_resolved_budget_to_the_provider_method(
        self, settings, monkeypatch
    ):
        from llm_adapter import router as router_module

        settings.LLM_SYNC_TIMEOUT_SECONDS = 42
        provider = _RecordingProvider()
        monkeypatch.setattr(router_module, "get_provider", lambda *a, **k: provider)

        _recording_router().execute_capability(
            "validate_artifact", artifact_id="a1"
        )

        # The transport must run under the SAME budget the router waits for,
        # not its own smaller config default.
        assert provider.timeouts == [42.0]

    def test_an_explicit_caller_timeout_wins(self, settings, monkeypatch):
        from llm_adapter import router as router_module

        settings.LLM_SYNC_TIMEOUT_SECONDS = 42
        provider = _RecordingProvider()
        monkeypatch.setattr(router_module, "get_provider", lambda *a, **k: provider)

        _recording_router().execute_capability(
            "validate_artifact", artifact_id="a1", timeout=7
        )

        assert provider.timeouts == [7]


# ---------------------------------------------------------------------------
# 3. Audit latency details
# ---------------------------------------------------------------------------


class TestAuditLatencyDetails:
    @staticmethod
    def _details(**kwargs) -> dict:
        from unittest.mock import patch

        from llm_adapter.audit_logger import LlmAuditLogger

        with patch("audit.services.log_write") as log_write:
            LlmAuditLogger().log_llm_call(
                provider="mock",
                capability="need_to_sysreq",
                artifact_id="a1",
                token_usage=None,
                success=True,
                error=None,
                **kwargs,
            )
        assert log_write.call_count == 1
        return log_write.call_args.kwargs["details"]

    def test_duration_and_timeout_are_persisted(self):
        details = self._details(duration_ms=50_000, timeout_s=60)

        assert details["duration_ms"] == 50_000
        assert details["timeout_s"] == 60

    def test_an_explicit_none_timeout_is_stored_as_null(self):
        """A backend without a bounded ask timeout is a fact, not a gap."""
        details = self._details(duration_ms=1_234, timeout_s=None)

        assert details["duration_ms"] == 1_234
        assert "timeout_s" in details
        assert details["timeout_s"] is None

    def test_legacy_callers_keep_their_details_payload(self):
        details = self._details()

        assert "duration_ms" not in details
        assert "timeout_s" not in details

    def test_a_lone_timeout_is_still_recorded(self):
        details = self._details(timeout_s=30)

        assert details["timeout_s"] == 30
        assert "duration_ms" not in details


# ---------------------------------------------------------------------------
# 4. AST gate: production .complete() calls must pass a timeout
# ---------------------------------------------------------------------------

#: Named exceptions, keyed by (repo-relative path, enclosing function,
#: receiver expression). Each needs a reason; "it is inconvenient" is not one.
_TIMEOUT_GATE_ALLOWLIST: dict[tuple[str, str, str], str] = {
    (
        "application/bundle_compression_service.py",
        "_call_provider",
        "provider",
    ): (
        "placeholder-provider branch: _is_placeholder_provider(provider_name) "
        "returned True, so the call is served by the deterministic mock and "
        "does no network I/O (the real call below passes timeout=)"
    ),
}


def _production_sources(root: Path):
    """Yield (repo-relative posix path, source) for production modules only."""
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        parts = rel.parts
        if "tests" in parts or "__pycache__" in parts or "migrations" in parts:
            continue
        if rel.name.startswith("test_") or rel.name == "conftest.py":
            continue
        yield rel.as_posix(), path.read_text(encoding="utf-8")


def _enclosing_functions(tree: ast.AST) -> list[tuple[int, int, str]]:
    ranges: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = node.end_lineno or node.lineno
            ranges.append((node.lineno, end, node.name))
    return ranges


def _enclosing_name(
    ranges: list[tuple[int, int, str]], lineno: int
) -> str:
    candidates = [r for r in ranges if r[0] <= lineno <= r[1]]
    if not candidates:
        return "<module>"
    # Innermost range wins.
    return min(candidates, key=lambda r: r[1] - r[0])[2]


def _has_real_timeout(call: ast.Call) -> bool:
    for keyword in call.keywords:
        if keyword.arg != "timeout":
            continue
        # An explicit ``timeout=None`` is not a budget -- it is the provider
        # default spelled out.
        if isinstance(keyword.value, ast.Constant) and keyword.value.value is None:
            return False
        return True
    return False


def complete_call_violations(
    source: str, relpath: str
) -> list[tuple[int, str, str]]:
    """Return (lineno, function, receiver) for unguarded ``.complete()`` calls."""
    tree = ast.parse(source, filename=relpath)
    ranges = _enclosing_functions(tree)
    violations: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "complete":
            continue
        if _has_real_timeout(node):
            continue
        receiver = ast.unparse(func.value)
        function = _enclosing_name(ranges, node.lineno)
        # The mock provider never performs network I/O: its call is the
        # deliberate graceful-degradation path (ADR-02), not a budget hole.
        if receiver.startswith("MockLlmProvider("):
            continue
        if (relpath, function, receiver) in _TIMEOUT_GATE_ALLOWLIST:
            continue
        violations.append((node.lineno, function, receiver))
    return violations


class TestProviderCompleteTimeoutGate:
    def test_flags_a_call_without_timeout(self):
        source = "def f(provider):\n    return provider.complete('p')\n"

        assert complete_call_violations(source, "x.py") == [(2, "f", "provider")]

    def test_flags_an_explicit_none_timeout(self):
        source = "def f(provider):\n    return provider.complete('p', timeout=None)\n"

        assert complete_call_violations(source, "x.py") == [(2, "f", "provider")]

    def test_accepts_a_real_timeout(self):
        source = "def f(provider, t):\n    return provider.complete('p', timeout=t)\n"

        assert complete_call_violations(source, "x.py") == []

    def test_mock_provider_calls_are_allowed(self):
        source = "def f():\n    return MockLlmProvider().complete('p')\n"

        assert complete_call_violations(source, "x.py") == []

    def test_allowlisted_placeholder_branch_is_allowed(self):
        source = (
            "def _call_provider(provider):\n"
            "    if placeholder:\n"
            "        return provider.complete('p')\n"
        )

        assert (
            complete_call_violations(
                source, "application/bundle_compression_service.py"
            )
            == []
        )

    def test_every_production_complete_call_is_guarded_or_allowlisted(self):
        """The real gate over the whole backend tree."""
        violations: list[str] = []
        scanned = 0
        for relpath, source in _production_sources(_BACKEND_ROOT):
            for lineno, function, receiver in complete_call_violations(
                source, relpath
            ):
                violations.append(
                    f"{relpath}:{lineno} {function}() -> {receiver}.complete()"
                )
            scanned += source.count(".complete(")

        assert violations == [], (
            "provider.complete() without a timeout (pass timeout=... or add the "
            "call to _TIMEOUT_GATE_ALLOWLIST with a reason):\n"
            + "\n".join(violations)
        )
        # Guard against a gate that passes because it scanned nothing.
        assert scanned >= 10
