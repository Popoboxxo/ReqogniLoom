"""Coverage target and traffic-light derivation (#2331).

The coverage report used to publish a bare ratio: ``0.0 %`` was
indistinguishable from "done" because nothing said what the number was measured
against. This module owns the single derivation used by the REST coverage
report and the MCP ``traceability.coverage`` payload, so the two surfaces
cannot disagree.

Contract:

* ``target_ratio`` is a **0…1 ratio** (the issue's field name). The report's
  ``percentage`` stays 0…100 for backward compatibility.
* ``status_light`` is ``ok`` | ``warn`` | ``critical``:

  - ``ok``       — ``percentage`` reaches the target (or there is nothing to
    cover: an empty workspace is vacuously complete, never a gap).
  - ``warn``     — at least half the target is reached.
  - ``critical`` — below half the target, including 0 %.

The target comes from the workspace's threshold configuration when set
(``WorkspaceThresholdConfig.traceability_coverage_min``, a 0…100 percentage);
otherwise from :data:`django.conf.settings.COVERAGE_TARGET_RATIO`.
"""
from __future__ import annotations

from typing import Final, Literal

from django.conf import settings

#: Traffic-light vocabulary (the issue's ``status_light`` values).
CoverageStatusLight = Literal["ok", "warn", "critical"]

STATUS_OK: Final[CoverageStatusLight] = "ok"
STATUS_WARN: Final[CoverageStatusLight] = "warn"
STATUS_CRITICAL: Final[CoverageStatusLight] = "critical"

STATUS_LIGHT_CHOICES: Final[tuple[CoverageStatusLight, ...]] = (
    STATUS_OK,
    STATUS_WARN,
    STATUS_CRITICAL,
)

#: Fallback when ``settings.COVERAGE_TARGET_RATIO`` is not configured.
DEFAULT_TARGET_RATIO = 0.8


def _clamp_ratio(value: float) -> float:
    """Clamp *value* to the valid 0…1 ratio range (never trust config input)."""
    return max(0.0, min(1.0, float(value)))


def resolve_target_ratio(configured: float | None = None) -> float:
    """Return the effective coverage target as a 0…1 ratio.

    Args:
        configured: Workspace-level target (already a 0…1 ratio), or ``None``
            to use the deployment default.

    Returns:
        The clamped target ratio. Out-of-range input is clamped rather than
        rejected: a threshold of e.g. ``150 %`` must not make every status
        permanently critical by accident.
    """
    if configured is not None:
        return _clamp_ratio(configured)
    return _clamp_ratio(
        getattr(settings, "COVERAGE_TARGET_RATIO", DEFAULT_TARGET_RATIO)
    )


def derive_status_light(
    percentage: float,
    target_ratio: float,
    total: int,
) -> CoverageStatusLight:
    """Derive the traffic light for one coverage summary.

    Args:
        percentage: Covered share in percent (0…100), as the report publishes
            it.
        target_ratio: The 0…1 target the percentage is measured against.
        total: Number of requirements in the denominator. ``0`` means there is
            nothing to cover and answers ``ok``.

    Returns:
        One of :data:`STATUS_LIGHT_CHOICES`.
    """
    if total <= 0:
        return STATUS_OK
    target = _clamp_ratio(target_ratio)
    ratio = _clamp_ratio(float(percentage) / 100.0)
    if ratio >= target:
        return STATUS_OK
    if ratio >= target / 2:
        return STATUS_WARN
    return STATUS_CRITICAL


__all__ = [
    "STATUS_OK",
    "STATUS_WARN",
    "STATUS_CRITICAL",
    "STATUS_LIGHT_CHOICES",
    "CoverageStatusLight",
    "DEFAULT_TARGET_RATIO",
    "resolve_target_ratio",
    "derive_status_light",
]
