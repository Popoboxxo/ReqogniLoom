"""Ordering-plan preference keys (Q1 registry, plan item 3).

The frontend already writes two ordering-related preferences that the backend
registry used to reject as unknown:

* ``ui.connection_view.saved_views`` — user-scoped JSON-encoded view documents.
* ``ui.allocation_graph.card_fields`` — global/workspace/user card configuration.
* ``ui.connection_view.show_edges`` / ``ui.connection_view.filters_expanded`` —
  user-scoped booleans for the connection view (navigation plan V.0).
* ``ui.connection_view.trees_notice_seen`` — the one-time trees-default
  acknowledgement (navigation plan S0.1 condition 2 / V.5, spec D4-O5).

These tests pin the registry contract and the level gate: a key is only
writable on a level its ``PreferenceKey.levels`` declares, and a ``str_list``
key rejects anything that is not a list of strings. The resolver must also hand
out independent copies of the list default, so one caller mutating a resolved
value cannot corrupt the process-wide catalogue.
"""
from __future__ import annotations

import pytest

from application.preference_registry import (
    get_preference_key,
    validate_preference_value,
)
from application.preference_service import PreferenceService
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.errors import ValidationError

SAVED_VIEWS_KEY = "ui.connection_view.saved_views"
CARD_FIELDS_KEY = "ui.allocation_graph.card_fields"
SHOW_EDGES_KEY = "ui.connection_view.show_edges"
FILTERS_EXPANDED_KEY = "ui.connection_view.filters_expanded"
TREES_NOTICE_KEY = "ui.connection_view.trees_notice_seen"

pytestmark = pytest.mark.django_db


def _make_ctx(tenant, user, *roles: str) -> AuthContext:
    """Build a minimal ``AuthContext`` for the Q1 preference service."""
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=tuple(roles),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


@pytest.fixture
def service() -> PreferenceService:
    return PreferenceService()


@pytest.fixture
def admin_ctx(tenant_a, user_a) -> AuthContext:
    """Admin context: workspace and global preference writes require it."""
    return _make_ctx(tenant_a, user_a, "admin")


class TestRegistration:
    def test_both_keys_are_registered(self) -> None:
        saved_views = get_preference_key(SAVED_VIEWS_KEY)
        assert (
            saved_views.value_type,
            saved_views.default,
            saved_views.mode,
            saved_views.ui_editor,
            saved_views.owner,
        ) == ("str_list", [], "override", None, "P3")
        assert saved_views.levels == {"user"}
        assert saved_views.choices is None

        card_fields = get_preference_key(CARD_FIELDS_KEY)
        assert (
            card_fields.value_type,
            card_fields.default,
            card_fields.mode,
            card_fields.ui_editor,
            card_fields.owner,
        ) == ("str_list", [], "override", None, "P5")
        assert card_fields.levels == {"global", "workspace", "user"}
        assert card_fields.choices is None

    def test_defaults_are_empty_lists_and_not_shared(self) -> None:
        saved_views = get_preference_key(SAVED_VIEWS_KEY)
        card_fields = get_preference_key(CARD_FIELDS_KEY)

        assert saved_views.default == []
        assert card_fields.default == []
        assert saved_views.default is not card_fields.default

    def test_resolved_defaults_are_independent_copies(
        self, service, admin_ctx
    ) -> None:
        """A resolved default must not alias the mutable registry default."""
        result = service.effective(
            admin_ctx, keys=[SAVED_VIEWS_KEY, CARD_FIELDS_KEY]
        )
        saved_value = result["values"][SAVED_VIEWS_KEY]["value"]
        card_value = result["values"][CARD_FIELDS_KEY]["value"]

        assert saved_value == [] and card_value == []
        assert saved_value is not card_value
        assert saved_value is not get_preference_key(SAVED_VIEWS_KEY).default
        assert card_value is not get_preference_key(CARD_FIELDS_KEY).default

        saved_value.append("mutated")
        assert get_preference_key(SAVED_VIEWS_KEY).default == []

    @pytest.mark.parametrize("key", [SAVED_VIEWS_KEY, CARD_FIELDS_KEY])
    def test_non_list_value_is_rejected(self, key: str) -> None:
        spec = get_preference_key(key)
        with pytest.raises(ValidationError, match="must be a list of strings"):
            validate_preference_value(spec, "x")


class TestSavedViewsLevels:
    def test_user_level_accepts_a_list_of_strings(
        self, service, admin_ctx
    ) -> None:
        documents = ['{"name": "default"}', '{"name": "compact"}']

        payload = service.set_level(
            admin_ctx, scope="user", values={SAVED_VIEWS_KEY: documents}
        )
        assert payload["values"] == {SAVED_VIEWS_KEY: documents}

        effective = service.effective(
            admin_ctx, keys=[SAVED_VIEWS_KEY]
        )["values"][SAVED_VIEWS_KEY]
        assert effective == {"value": documents, "source": "user"}

    def test_workspace_level_write_is_rejected(
        self, service, admin_ctx, workspace_a
    ) -> None:
        with pytest.raises(
            ValidationError, match="cannot be set at level 'workspace'"
        ):
            service.set_level(
                admin_ctx,
                scope="workspace",
                values={SAVED_VIEWS_KEY: ["x"]},
                workspace_id=workspace_a.id,
            )


class TestCardFieldsLevels:
    def test_global_level_accepts_a_list_of_strings(
        self, service, admin_ctx
    ) -> None:
        config = ['{"field": "title", "visible": true}']

        payload = service.set_level(
            admin_ctx, scope="global", values={CARD_FIELDS_KEY: config}
        )
        assert payload["values"] == {CARD_FIELDS_KEY: config}

    def test_workspace_level_accepts_a_list_of_strings(
        self, service, admin_ctx, workspace_a
    ) -> None:
        config = ['{"field": "owner", "visible": false}']

        payload = service.set_level(
            admin_ctx,
            scope="workspace",
            values={CARD_FIELDS_KEY: config},
            workspace_id=workspace_a.id,
        )
        assert payload["values"] == {CARD_FIELDS_KEY: config}

    def test_user_level_accepts_a_list_of_strings(
        self, service, admin_ctx
    ) -> None:
        config = ['{"field": "status", "visible": true}']

        payload = service.set_level(
            admin_ctx, scope="user", values={CARD_FIELDS_KEY: config}
        )
        assert payload["values"] == {CARD_FIELDS_KEY: config}

    def test_override_rank_is_user_over_workspace_over_global(
        self, service, admin_ctx, workspace_a
    ) -> None:
        """The spec rank System < Workspace < User (global = System default)."""
        service.set_level(
            admin_ctx, scope="global", values={CARD_FIELDS_KEY: ["global"]}
        )
        service.set_level(
            admin_ctx,
            scope="workspace",
            values={CARD_FIELDS_KEY: ["workspace"]},
            workspace_id=workspace_a.id,
        )
        service.set_level(
            admin_ctx, scope="user", values={CARD_FIELDS_KEY: ["user"]}
        )

        def _effective() -> dict:
            return service.effective(
                admin_ctx, workspace_id=workspace_a.id, keys=[CARD_FIELDS_KEY]
            )["values"][CARD_FIELDS_KEY]

        assert _effective() == {"value": ["user"], "source": "user"}

        service.set_level(admin_ctx, scope="user", values={CARD_FIELDS_KEY: None})
        assert _effective() == {"value": ["workspace"], "source": "workspace"}

        service.set_level(
            admin_ctx,
            scope="workspace",
            values={CARD_FIELDS_KEY: None},
            workspace_id=workspace_a.id,
        )
        assert _effective() == {"value": ["global"], "source": "global"}


class TestConnectionViewDisplayRegistration:
    """Navigation plan V.0 — the connection view's two display switches.

    Plus the one-time trees-default acknowledgement (S0.1 condition 2 / V.5,
    spec D4-O5), which is the third user-scoped boolean of the same surface.
    """

    def test_all_keys_are_registered_as_user_scoped_booleans(self) -> None:
        show_edges = get_preference_key(SHOW_EDGES_KEY)
        assert (
            show_edges.value_type,
            show_edges.default,
            show_edges.mode,
            show_edges.ui_editor,
            show_edges.owner,
        ) == ("bool", True, "override", "checkbox", "P3")
        assert show_edges.levels == {"user"}
        assert show_edges.choices is None

        filters_expanded = get_preference_key(FILTERS_EXPANDED_KEY)
        assert (
            filters_expanded.value_type,
            filters_expanded.default,
            filters_expanded.mode,
            filters_expanded.ui_editor,
            filters_expanded.owner,
        ) == ("bool", False, "override", None, "P3")
        assert filters_expanded.levels == {"user"}
        assert filters_expanded.choices is None

        trees_notice = get_preference_key(TREES_NOTICE_KEY)
        assert (
            trees_notice.value_type,
            trees_notice.default,
            trees_notice.mode,
            trees_notice.ui_editor,
            trees_notice.owner,
        ) == ("bool", False, "override", None, "P3")
        assert trees_notice.levels == {"user"}
        assert trees_notice.choices is None

    @pytest.mark.parametrize(
        ("key", "expected_default"),
        [
            (SHOW_EDGES_KEY, True),
            (FILTERS_EXPANDED_KEY, False),
            (TREES_NOTICE_KEY, False),
        ],
    )
    def test_unset_key_resolves_to_its_registry_default(
        self, service, admin_ctx, key: str, expected_default: bool
    ) -> None:
        resolved = service.effective(admin_ctx, keys=[key])["values"][key]

        assert resolved == {"value": expected_default, "source": "default"}

    @pytest.mark.parametrize(
        "key", [SHOW_EDGES_KEY, FILTERS_EXPANDED_KEY, TREES_NOTICE_KEY]
    )
    def test_non_boolean_value_is_rejected(self, key: str) -> None:
        spec = get_preference_key(key)
        with pytest.raises(ValidationError, match="must be a boolean"):
            validate_preference_value(spec, "true")


class TestConnectionViewDisplayLevels:
    """User-only level gate (spec D7/D8, S0.1/V.5): no workspace/global default."""

    @pytest.mark.parametrize(
        "key", [SHOW_EDGES_KEY, FILTERS_EXPANDED_KEY, TREES_NOTICE_KEY]
    )
    @pytest.mark.parametrize("value", [True, False])
    def test_user_level_accepts_a_boolean(
        self, service, admin_ctx, key: str, value: bool
    ) -> None:
        payload = service.set_level(admin_ctx, scope="user", values={key: value})
        assert payload["values"] == {key: value}

        effective = service.effective(admin_ctx, keys=[key])["values"][key]
        assert effective == {"value": value, "source": "user"}

    @pytest.mark.parametrize(
        "key", [SHOW_EDGES_KEY, FILTERS_EXPANDED_KEY, TREES_NOTICE_KEY]
    )
    def test_workspace_level_write_is_rejected(
        self, service, admin_ctx, workspace_a, key: str
    ) -> None:
        with pytest.raises(
            ValidationError, match="cannot be set at level 'workspace'"
        ):
            service.set_level(
                admin_ctx,
                scope="workspace",
                values={key: True},
                workspace_id=workspace_a.id,
            )

    @pytest.mark.parametrize(
        "key", [SHOW_EDGES_KEY, FILTERS_EXPANDED_KEY, TREES_NOTICE_KEY]
    )
    def test_global_level_write_is_rejected(
        self, service, admin_ctx, key: str
    ) -> None:
        with pytest.raises(ValidationError, match="cannot be set at level 'global'"):
            service.set_level(admin_ctx, scope="global", values={key: True})


def test_pwa_install_dismissed_is_registered_as_user_scoped_bool() -> None:
    """Mobile plan M3 / REQ-213: install-prompt dismissal is personal UI state."""
    from application.preference_registry import get_preference_key
    from auth_tenancy.models import PREFERENCE_SCOPE_USER

    key = get_preference_key("ui.pwa.install_dismissed")
    assert key.value_type == "bool"
    assert key.default is False
    assert key.levels == frozenset({PREFERENCE_SCOPE_USER})
    assert key.ui_editor is None
