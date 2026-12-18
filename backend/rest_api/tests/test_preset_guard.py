"""
Tests for COMP-RA-004 PresetGuard.

leaf_id : COMP-RA-004
req_id  : REQ-L2-RA-008
          REQ-L3-RA004-001, REQ-L3-RA004-002, REQ-L3-RA004-003

Covers:
  - PresetDecision returned for enabled/disabled features.
  - FieldFilter produced after positive PresetDecision.
  - Two distinct presets produce non-overlapping FieldFilters.
  - No hard-coded feature flag lists (routing through is_feature_enabled).
  - PresetError raised when PresetConfigEngine is unavailable.
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from django.http import Http404

from rest_api.preset_guard import (
    FieldFilter,
    PresetDecision,
    PresetError,
    PresetGateMixin,
    PresetGuard,
    PresetUnavailable,
)


class TestPresetDecision:
    """Unit tests for the PresetDecision data structure."""

    def test_visible_true(self) -> None:
        d = PresetDecision(visible=True, reason="enabled")
        assert d.visible is True

    def test_visible_false(self) -> None:
        d = PresetDecision(visible=False, reason="disabled")
        assert d.visible is False

    def test_frozen(self) -> None:
        d = PresetDecision(visible=True)
        with pytest.raises((AttributeError, TypeError)):
            d.visible = False  # type: ignore[misc]


class TestFieldFilter:
    """Unit tests for the FieldFilter data structure."""

    def test_allow_all_has_empty_permitted(self) -> None:
        ff = FieldFilter.allow_all()
        assert ff.permitted_fields == frozenset()
        assert ff.required_fields == frozenset()

    def test_custom_filter(self) -> None:
        ff = FieldFilter(
            permitted_fields=frozenset({"id", "title"}),
            required_fields=frozenset({"title"}),
        )
        assert "id" in ff.permitted_fields
        assert "title" in ff.required_fields


class TestPresetGuardCheckEndpoint:
    """REQ-L3-RA004-001: Endpoint visibility check via is_feature_enabled."""

    def test_enabled_endpoint_returns_visible_true(self) -> None:
        with patch("rest_api.preset_guard.is_feature_enabled", return_value=True):
            guard = PresetGuard()
            decision = guard.check_endpoint("baseline_endpoints", uuid.uuid4())
        assert decision.visible is True

    def test_disabled_endpoint_returns_visible_false(self) -> None:
        with patch("rest_api.preset_guard.is_feature_enabled", return_value=False):
            guard = PresetGuard()
            decision = guard.check_endpoint("baseline_endpoints", uuid.uuid4())
        assert decision.visible is False

    def test_unavailable_preset_engine_raises_preset_error(self) -> None:
        with patch("rest_api.preset_guard.is_feature_enabled", side_effect=RuntimeError("down")):
            guard = PresetGuard()
            with pytest.raises(PresetError):
                guard.check_endpoint("baseline_endpoints", uuid.uuid4())

    def test_check_endpoint_calls_is_feature_enabled(self) -> None:
        """REQ-L3-RA004-003: All routing goes through is_feature_enabled."""
        ws_id = uuid.uuid4()
        with patch("rest_api.preset_guard.is_feature_enabled", return_value=True) as mock_fn:
            guard = PresetGuard()
            guard.check_endpoint("some_feature", ws_id)
        mock_fn.assert_called_once_with("some_feature", ws_id)


class TestPresetGuardGetFieldFilter:
    """REQ-L3-RA004-002: FieldFilter generated after positive PresetDecision."""

    def _make_preset_rules(self, tier: str) -> MagicMock:
        rules = MagicMock()
        rules.preset = tier
        return rules

    def test_extended_preset_includes_change_reason_required(self) -> None:
        """REQ-L3-RA004-002 AC: Extended-preset FieldFilter.required_fields includes change_reason."""
        with patch("rest_api.preset_guard.get_preset", return_value=self._make_preset_rules("extended")):
            guard = PresetGuard()
            ff = guard.get_field_filter(uuid.uuid4())
        assert "change_reason" in ff.required_fields

    def test_minimal_preset_excludes_extended_only_fields(self) -> None:
        """REQ-L3-RA004-002 AC: Minimal-preset FieldFilter.permitted_fields excludes Extended-only."""
        with patch("rest_api.preset_guard.get_preset", return_value=self._make_preset_rules("minimal")):
            guard = PresetGuard()
            ff = guard.get_field_filter(uuid.uuid4())
        # change_reason not in permitted_fields for minimal
        assert "change_reason" not in ff.permitted_fields

    def test_two_presets_produce_distinct_field_filters(self) -> None:
        """REQ-L3-RA004-002 AC: Two distinct presets produce non-overlapping FieldFilters."""
        extended_rules = self._make_preset_rules("extended")
        minimal_rules = self._make_preset_rules("minimal")
        guard = PresetGuard()

        with patch("rest_api.preset_guard.get_preset", return_value=extended_rules):
            ff_extended = guard.get_field_filter(uuid.uuid4())

        with patch("rest_api.preset_guard.get_preset", return_value=minimal_rules):
            ff_minimal = guard.get_field_filter(uuid.uuid4())

        # Extended has required_fields; minimal does not
        assert ff_extended.required_fields != ff_minimal.required_fields

    def test_unavailable_preset_engine_raises_preset_error(self) -> None:
        with patch("rest_api.preset_guard.get_preset", side_effect=RuntimeError("down")):
            guard = PresetGuard()
            with pytest.raises(PresetError):
                guard.get_field_filter(uuid.uuid4())


class _GatedView(PresetGateMixin):
    """Minimal mixin consumer: no viewset machinery needed for the gate."""

    preset_endpoint_key = "baselines"


def _gate_request(*, workspace_id: uuid.UUID | None = None):
    """A plain request with an auth context that only knows the tenant."""
    from auth_tenancy.context import AuthContext, AuthMethod
    from rest_framework.test import APIRequestFactory

    path = "/api/v1/baselines/"
    if workspace_id is not None:
        path = f"{path}?workspace_id={workspace_id}"
    request = APIRequestFactory().get(path)
    request.auth_context = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    return request


class TestPresetGateMixin:
    """H-60/H-61: outage -> 503, unresolvable workspace -> 404, fail closed."""

    def test_engine_outage_answers_503_not_404(self) -> None:
        view = _GatedView()
        view.request = _gate_request(workspace_id=uuid.uuid4())

        with patch(
            "rest_api.preset_guard.is_feature_enabled",
            side_effect=RuntimeError("down"),
        ):
            with pytest.raises(PresetUnavailable) as excinfo:
                view._guard_preset()

        assert excinfo.value.status_code == 503

    def test_unknown_workspace_answers_404_not_503(self) -> None:
        """An unknown workspace id is a 404, never a claimed engine outage.

        ``presets.gate`` resolves the workspace through an unscoped lookup, so
        an unknown id surfaces as ``Workspace.DoesNotExist``. That is "not
        found here", not "the engine is down" (H-60's boundary).
        """
        from persistence.models import Workspace

        view = _GatedView()
        view.request = _gate_request(workspace_id=uuid.uuid4())

        with patch(
            "rest_api.preset_guard.is_feature_enabled",
            side_effect=Workspace.DoesNotExist(
                "Workspace matching query does not exist."
            ),
        ):
            with pytest.raises(Http404):
                view._guard_preset()

    def test_foreign_workspace_answers_404_not_503(self) -> None:
        """A cross-tenant workspace is the same opaque 404, never a 503.

        The SA-15 tenant guard raises ``CrossTenantWorkspaceError``; mapping it
        to 503 would both leak that the id exists somewhere and misreport it as
        an outage.
        """
        from presets.exceptions import CrossTenantWorkspaceError

        view = _GatedView()
        view.request = _gate_request(workspace_id=uuid.uuid4())

        with patch(
            "rest_api.preset_guard.is_feature_enabled",
            side_effect=CrossTenantWorkspaceError(
                "Workspace does not belong to the active tenant."
            ),
        ):
            with pytest.raises(Http404):
                view._guard_preset()

    def test_missing_workspace_fails_closed_and_never_uses_the_tenant(self) -> None:
        """No workspace in the request -> deny; the tenant id is not a workspace."""
        view = _GatedView()
        view.request = _gate_request()

        with patch("rest_api.preset_guard.is_feature_enabled") as mock_fn:
            with pytest.raises(Http404):
                view._guard_preset()

        mock_fn.assert_not_called()

    def test_disabled_feature_still_answers_404(self) -> None:
        view = _GatedView()
        view.request = _gate_request(workspace_id=uuid.uuid4())

        with patch("rest_api.preset_guard.is_feature_enabled", return_value=False):
            with pytest.raises(Http404):
                view._guard_preset()
