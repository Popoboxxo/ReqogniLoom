"""#2331 — coverage target resolution and traffic-light derivation.

Pure unit tests (no database): the derivation is the contract the REST
coverage report and the MCP ``traceability.coverage`` payload share, so it is
pinned here instead of being asserted twice through two transports.
"""
from __future__ import annotations

import pytest
from django.test import override_settings

from traceability.coverage_status import (
    DEFAULT_TARGET_RATIO,
    STATUS_CRITICAL,
    STATUS_OK,
    STATUS_WARN,
    derive_status_light,
    resolve_target_ratio,
)


class TestResolveTargetRatio:
    def test_falls_back_to_the_settings_constant(self) -> None:
        assert resolve_target_ratio() == 0.8

    @override_settings(COVERAGE_TARGET_RATIO=0.5)
    def test_reads_the_settings_constant(self) -> None:
        assert resolve_target_ratio() == 0.5

    @override_settings(COVERAGE_TARGET_RATIO=0.5)
    def test_a_configured_workspace_target_wins(self) -> None:
        assert resolve_target_ratio(0.9) == 0.9

    def test_clamps_out_of_range_input(self) -> None:
        # A percent value passed by mistake (80) must not make every status
        # permanently critical, and a negative target must not make them all ok.
        assert resolve_target_ratio(80) == 1.0
        assert resolve_target_ratio(-0.2) == 0.0

    @override_settings(COVERAGE_TARGET_RATIO=2.0)
    def test_clamps_a_misconfigured_settings_value(self) -> None:
        assert resolve_target_ratio() == 1.0

    def test_default_constant_is_the_documented_value(self) -> None:
        assert DEFAULT_TARGET_RATIO == 0.8


class TestDeriveStatusLight:
    def test_empty_workspace_is_ok_not_critical(self) -> None:
        """Nothing to cover is not a gap: 0/0 must not read as a failure."""
        assert derive_status_light(0.0, 0.8, 0) == STATUS_OK

    def test_target_met_is_ok(self) -> None:
        assert derive_status_light(100.0, 0.8, 4) == STATUS_OK
        assert derive_status_light(80.0, 0.8, 4) == STATUS_OK

    def test_half_the_target_is_warn(self) -> None:
        assert derive_status_light(79.9, 0.8, 4) == STATUS_WARN
        assert derive_status_light(40.0, 0.8, 4) == STATUS_WARN

    def test_below_half_the_target_is_critical(self) -> None:
        assert derive_status_light(39.9, 0.8, 4) == STATUS_CRITICAL
        # The issue's core case: 0.0 % with requirements must be unmistakably red.
        assert derive_status_light(0.0, 0.8, 53) == STATUS_CRITICAL

    def test_zero_target_is_always_ok(self) -> None:
        assert derive_status_light(0.0, 0.0, 3) == STATUS_OK

    @pytest.mark.parametrize("percentage", [-10.0, 0.0, 50.0, 100.0, 250.0])
    def test_percentage_is_clamped_to_the_ratio_range(self, percentage: float) -> None:
        """A malformed percentage can never produce an out-of-vocabulary status."""
        assert derive_status_light(percentage, 0.8, 3) in (
            STATUS_OK,
            STATUS_WARN,
            STATUS_CRITICAL,
        )
