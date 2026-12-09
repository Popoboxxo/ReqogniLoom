"""Per-purpose timeout resolution for synchronous LLM calls (issue #342).

Background
----------
``LLM_SYNC_TIMEOUT_SECONDS`` (REQ-084, default 60s) bounds how long a
*single-artifact* LLM call may occupy a request thread. Three tools, however,
prompt over the **whole workspace** and legitimately need far longer than
that:

- ``ai_derivation.derive_glossary_from_workspace``
- ``traceability.suggest_links``
- ``audit.ai_review``
- ``architecture.decompose`` (issue #1165)

Before this module those calls inherited the 25s cap (or the provider's 30s
config default), always timed out and surfaced as an ``INTERNAL_ERROR`` /
HTTP 500. Raising the global default instead would have masked genuinely hung
single-artifact calls, so the timeout is scoped **per purpose** here: the
short default stays authoritative for everything not listed in
:data:`WORKSPACE_WIDE_PURPOSES`.

This module is the single seam every caller must use; both the
``CapabilityRouter`` sync path and the free-form service ``_complete``
implementations resolve their timeout through :func:`resolve_timeout_seconds`.
It also owns :func:`is_near_timeout`, the one definition of "this call used up
at least 80% of its budget" that the services use for their near-budget
warning (issue #2333) instead of each re-deriving the ratio.
"""
from __future__ import annotations

import logging

# Fallbacks used when Django settings are not configured (isolated unit tests).
DEFAULT_SYNC_TIMEOUT_SECONDS = 60.0
DEFAULT_LONG_RUNNING_TIMEOUT_SECONDS = 180.0

#: Fraction of the resolved budget from which a completed call is reported as
#: near-budget (issue #2333). 0.8 leaves a fifth of the budget as the margin in
#: which an operator still sees the warning before the hard timeout hits.
NEAR_TIMEOUT_RATIO = 0.8

#: Purpose (capability) names whose prompt spans the whole workspace and which
#: therefore run under :func:`long_running_timeout_seconds` instead of the
#: tight per-artifact default. The values are the ``purpose`` strings the
#: services pass to ``provider.complete()`` — keep them in sync with
#: ``AiDerivationService.derive_glossary_from_workspace``,
#: ``TraceabilitySuggestService._complete``, ``AiReviewService._complete``,
#: ``ArchitectureDecomposeService._complete_tree`` (issue #1165) and
#: ``BundleCompressionService._call_provider`` (Requirement Bundle
#: Export, Plan 2 Task 1) — the latter's prompt embeds an entire rendered
#: requirement bundle (potentially many requirements' full field sets), the
#: same "spans more than one artifact" shape as the other three entries, not
#: the tight single-artifact case REQ-084's default is sized for.
WORKSPACE_WIDE_PURPOSES = frozenset(
    {
        "derive_glossary_from_workspace",
        "traceability_suggest_links",
        "audit_ai_review",
        "arch_decompose_tree",
        "bundle_compression",
    }
)

#: Purposes that were explicitly classified as single-artifact and therefore
#: belong to the SYNC bucket (:func:`sync_timeout_seconds`). Registration is
#: documentary -- resolution is already the default for everything outside
#: :data:`WORKSPACE_WIDE_PURPOSES` -- but a purpose whose budget was a
#: deliberate decision is named here, so moving it to the long-running bucket
#: has to remove it on purpose instead of being a silent drift.
#:
#: ``quality_assess`` (Plan B/B5-T2, #378) renders exactly ONE artifact
#: (requirement, ADR, test case or risk); the quality assessment is advisory
#: and must not hold a request thread for the workspace-wide budget.
SINGLE_ARTIFACT_PURPOSES = frozenset({"quality_assess"})


def _setting(name: str, fallback: float) -> float:
    """Read a numeric Django setting, falling back outside a Django context."""
    try:
        from django.conf import settings  # noqa: PLC0415

        return float(getattr(settings, name, fallback))
    except Exception:  # noqa: BLE001 — settings unavailable outside Django
        return fallback


def sync_timeout_seconds() -> float:
    """Return the per-artifact sync timeout (REQ-084).

    Read from ``settings.LLM_SYNC_TIMEOUT_SECONDS`` (env ``LLM_SYNC_TIMEOUT``,
    default 60s).
    """
    return _setting("LLM_SYNC_TIMEOUT_SECONDS", DEFAULT_SYNC_TIMEOUT_SECONDS)


def long_running_timeout_seconds() -> float:
    """Return the timeout granted to workspace-wide prompts (issue #342).

    Read from ``settings.LLM_LONG_RUNNING_TIMEOUT_SECONDS``
    (env ``LLM_LONG_RUNNING_TIMEOUT``, default 180s). Never returns less than
    :func:`sync_timeout_seconds`, so an operator who only raises the short
    timeout cannot accidentally make the long one stricter.
    """
    configured = _setting(
        "LLM_LONG_RUNNING_TIMEOUT_SECONDS", DEFAULT_LONG_RUNNING_TIMEOUT_SECONDS
    )
    return max(configured, sync_timeout_seconds())


def is_long_running(purpose: str | None) -> bool:
    """Return True when *purpose* prompts over the whole workspace."""
    return purpose is not None and purpose in WORKSPACE_WIDE_PURPOSES


def resolve_timeout_seconds(purpose: str | None = None) -> float:
    """Return the sync-call timeout that applies to *purpose*.

    Args:
        purpose: Capability / prompt purpose name, or None for the default.

    Returns:
        The long-running timeout for workspace-wide purposes, otherwise the
        per-artifact default (which is also what every purpose in
        :data:`SINGLE_ARTIFACT_PURPOSES` gets).
    """
    if is_long_running(purpose):
        return long_running_timeout_seconds()
    return sync_timeout_seconds()


def is_near_timeout(duration_ms: int | None, timeout_s: float | None) -> bool:
    """Return True when a call of *duration_ms* used up its budget (issue #2333).

    "Near" means at least :data:`NEAR_TIMEOUT_RATIO` (80%) of *timeout_s* was
    spent. The check is deliberately conservative about missing data: a call
    without a measured duration or without a bounded timeout (``None``, e.g. a
    memory backend that declares no ask timeout) is never reported as near.

    Args:
        duration_ms: Measured wall clock of the call in milliseconds, or None.
        timeout_s: Budget the call ran under in seconds, or None when unbounded.

    Returns:
        True when ``duration_ms >= NEAR_TIMEOUT_RATIO * timeout_s * 1000``.
    """
    if duration_ms is None or timeout_s is None or timeout_s <= 0:
        return False
    return float(duration_ms) >= NEAR_TIMEOUT_RATIO * float(timeout_s) * 1000.0


def warn_if_near_timeout(
    log: logging.Logger,
    *,
    purpose: str | None,
    provider: str,
    model: str,
    duration_ms: int,
    timeout_s: float | None,
) -> bool:
    """Emit the near-budget warning for a completed LLM call (issue #2333).

    The message names purpose, provider and model so an operator can tell
    WHICH call is about to hit its budget, plus the measured duration and the
    budget itself. No prompt or answer content is logged.

    Args:
        log: The calling module's logger (keeps the record attributed there).
        purpose: Capability / prompt purpose name.
        provider: Provider name that served the call.
        model: Model name, may be empty.
        duration_ms: Measured wall clock of the call in milliseconds.
        timeout_s: Budget the call ran under, or None when unbounded.

    Returns:
        True when the warning was emitted, False when the call was fast enough
        (or had no bounded budget to compare against).
    """
    if not is_near_timeout(duration_ms, timeout_s):
        return False
    log.warning(
        "LLM call used at least %d%% of its timeout budget: purpose=%s "
        "provider=%s model=%s duration=%dms timeout=%s",
        int(NEAR_TIMEOUT_RATIO * 100),
        purpose or "-",
        provider,
        model or "-",
        duration_ms,
        f"{timeout_s:g}s" if timeout_s is not None else "unbounded",
    )
    return True


__all__ = [
    "DEFAULT_LONG_RUNNING_TIMEOUT_SECONDS",
    "DEFAULT_SYNC_TIMEOUT_SECONDS",
    "NEAR_TIMEOUT_RATIO",
    "SINGLE_ARTIFACT_PURPOSES",
    "WORKSPACE_WIDE_PURPOSES",
    "is_long_running",
    "is_near_timeout",
    "long_running_timeout_seconds",
    "resolve_timeout_seconds",
    "sync_timeout_seconds",
    "warn_if_near_timeout",
]
