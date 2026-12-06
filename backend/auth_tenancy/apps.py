"""App configuration for ARCH-L1-011 AuthAndTenancy."""
from django.apps import AppConfig


class AuthTenancyConfig(AppConfig):
    """ARCH-L1-011 AuthAndTenancy — Token-based Auth and Tenant-Context Propagation.

    Responsibilities:
    - Bearer Token / API Key authentication (REQ-L1-010).
    - Four RBAC roles: Admin, Editor, Viewer, Approver (Approver active in Extended only).
    - Extracts active tenant from token and propagates to request context.
    - Injects tenant_id into PersistenceLayer.CustomManager query scope (ADR-03).

    See: docs/se/L1/Gesamtsystem/L2/AuthAndTenancySystem/L2_AuthAndTenancySystem_Architecture.md
    REQ-L1: REQ-L1-010 (RBAC), REQ-L1-015 (Tenant extraction)
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "auth_tenancy"
    verbose_name = "ARCH-L1-011 AuthAndTenancy"

    def ready(self) -> None:
        """Install the admin brute-force lockout (issue #1135) and the Q1 keys.

        Connects the ``user_login_failed`` / ``user_logged_in`` receivers and
        sets ``admin.site.login_form`` to the lockout-aware subclass. Import is
        local so no model is touched before the app registry is ready. The
        receivers themselves are scoped to the admin login path, so REST
        authentication and throttling are unaffected — see
        ``auth_tenancy.admin_login``.
        """
        from auth_tenancy.admin_login import install

        install()
        _register_q1_preference_keys()


def _register_q1_preference_keys() -> None:
    """Register the Q1 core preference keys (Plan C, T-C2-2).

    The registry is code, not a DB catalogue, so the owning app registers its
    keys here: ``ui.*`` belongs to auth_tenancy (the settings/preferences
    surface), while Plan A's ``memory.*`` keys are registered by
    ``memory/apps.py`` — this function deliberately knows nothing about them.

    Idempotent by necessity: ``ready()`` may be re-entered by test tooling that
    re-runs app initialisation, while the registry (correctly) treats a duplicate
    key as a programming error. An already-registered key is therefore left
    alone instead of being re-registered.
    """
    from application.preference_registry import (
        PreferenceKey,
        get_preference_key,
        register_preference_key,
    )
    from auth_tenancy.models import (
        PREFERENCE_SCOPE_GLOBAL,
        PREFERENCE_SCOPE_USER,
        PREFERENCE_SCOPE_WORKSPACE,
    )
    from persistence.errors import ValidationError

    all_levels = frozenset(
        {
            PREFERENCE_SCOPE_GLOBAL,
            PREFERENCE_SCOPE_WORKSPACE,
            PREFERENCE_SCOPE_USER,
        }
    )
    specs = (
        # Readable IDs in the UI (Plan C T-C2-6): a display switch that applies
        # to every list/editor, so it is settable on all three levels.
        PreferenceKey(
            key="ui.ids.show_readable",
            value_type="bool",
            default=True,
            levels=all_levels,
            mode="override",
            ui_editor="checkbox",
            owner="C2",
        ),
        # Trace-spine footer visibility (trace-spine-footer plan, slice 1a): a
        # personal layout switch with no workspace/global default, so only the
        # user level is allowed — a workspace admin must not hide it for others.
        # Registered before the facade reads it; an unregistered key would make
        # ``resolve_for`` raise ValidationError and turn GET into a 500. Both this
        # and the inspector key below have a dedicated ``UserProfileSettings``
        # editor (slice 1b), so the generic settings editor skips them
        # (``ui_editor=None``).
        PreferenceKey(
            key="ui.trace_footer.enabled",
            value_type="bool",
            default=True,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            owner="TraceSpine",
        ),
        # Artifact inspector visibility (same plan): deliberately independent
        # of the footer toggle, and for the same reason user level only.
        PreferenceKey(
            key="ui.inspector.enabled",
            value_type="bool",
            default=True,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            owner="TraceSpine",
        ),
        # Markdown formatting toolbar (Plan C T-C2-8): "auto" = show once the
        # field has three or more lines.
        PreferenceKey(
            key="ui.markdown.toolbar",
            value_type="enum",
            default="auto",
            levels=all_levels,
            mode="override",
            choices=("auto", "on", "off"),
            ui_editor="select",
            owner="C2",
        ),
        # Collapsed sidebar groups (Plan C T-C4-4): personal layout, no
        # workspace/global default, so only the user level is allowed.
        PreferenceKey(
            key="ui.sidebar.collapsed_groups",
            value_type="str_list",
            default=[],
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            choices=("overview", "requirements", "architecture", "test", "admin"),
            owner="C4",
        ),
        # Recently used workspaces for the sidebar switcher (issue #2102): the
        # "Zuletzt verwendet" group. Personal, so only the user level is
        # allowed — a workspace admin must not curate someone else's recents.
        # Ids are free-form UUIDs, hence no ``choices``; the frontend drops ids
        # that no longer resolve and caps the list itself.
        PreferenceKey(
            key="ui.workspace.recent_ids",
            value_type="str_list",
            default=[],
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="UI",
        ),
        # Saved connection-view documents (ordering plan, item 3): a personal
        # collection of JSON-encoded view documents, so only the user level is
        # allowed. Items are free-form JSON strings, hence no ``choices``.
        PreferenceKey(
            key="ui.connection_view.saved_views",
            value_type="str_list",
            default=[],
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="P3",
        ),
        # Edge overlay of the connection view's trees mode (navigation plan
        # V.0, spec D7): a per-person reading aid, so only the user level is
        # allowed — a workspace admin must not switch it off for others.
        PreferenceKey(
            key="ui.connection_view.show_edges",
            value_type="bool",
            default=True,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor="checkbox",
            owner="P3",
        ),
        # Expanded state of the connection view's extra-filter popover
        # (navigation plan V.0, spec D8): convenience, not a data statement,
        # hence user level only and no generic settings editor.
        PreferenceKey(
            key="ui.connection_view.filters_expanded",
            value_type="bool",
            default=False,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="P3",
        ),
        # Once-only acknowledgement of the trees default (navigation plan S0.1
        # condition 2 / V.5, spec D4-O5). Personal UI state, not a data
        # statement: the notice is shown once per person, so only the user level
        # is allowed and there is deliberately no generic settings editor.
        PreferenceKey(
            key="ui.connection_view.trees_notice_seen",
            value_type="bool",
            default=False,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="P3",
        ),
        # Install-PWA dismissal (mobile plan M3, REQ-213). A personal UI
        # preference, not a data statement: only the user level is allowed and
        # there is deliberately no generic settings editor for it.
        PreferenceKey(
            key="ui.pwa.install_dismissed",
            value_type="bool",
            default=False,
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="M3",
        ),
        # Allocation-graph card configuration (ordering plan, item 3): the
        # workspace default applies to every member, the user level overrides
        # it, and the global level supplies the tenant-wide default. Items are
        # JSON-encoded card configs, so no ``choices``.
        PreferenceKey(
            key="ui.allocation_graph.card_fields",
            value_type="str_list",
            default=[],
            levels=frozenset(
                {
                    PREFERENCE_SCOPE_GLOBAL,
                    PREFERENCE_SCOPE_WORKSPACE,
                    PREFERENCE_SCOPE_USER,
                }
            ),
            mode="override",
            ui_editor=None,
            owner="P5",
        ),
        # ADR-032 / listen-mode decision D4: the workspace half of the
        # "listening" switch. Default OFF, workspace level only — a global
        # default must not be able to switch capture on for workspaces nobody
        # enabled, and a user-level value would let a single person capture into
        # a workspace that has not consented. Consumed by
        # ``application.capture_service.CaptureService``; the client half lives
        # in the relay.
        PreferenceKey(
            key="capture.enabled",
            value_type="bool",
            default=False,
            levels=frozenset({PREFERENCE_SCOPE_WORKSPACE}),
            mode="override",
            ui_editor="checkbox",
            owner="ADR-032",
        ),
        # #2223: per-user list displays. "12 of 48" and the lifecycle control are
        # opt-out — both default to visible, and hiding them must never create an
        # invisible filter (the active-filter chips stay visible regardless).
        # All three levels are allowed so a workspace/tenant can carry a house
        # default; the user level overrides it.
        PreferenceKey(
            key="ui.list.show_result_counts",
            value_type="bool",
            default=True,
            levels=all_levels,
            mode="override",
            ui_editor="checkbox",
            owner="2223",
        ),
        PreferenceKey(
            key="ui.list.show_lifecycle_control",
            value_type="bool",
            default=True,
            levels=all_levels,
            mode="override",
            ui_editor="checkbox",
            owner="2223",
        ),
        # REQ-219 (#2214): the last view mode per user × workspace × artifact
        # type. One user-level key carries every page: each entry is the string
        # "<itemType>@<workspaceId>=<modeId>". Personal layout state, so the
        # user level is the only allowed one — a workspace admin must not pin
        # someone else's view. No generic settings editor (the switch on the
        # artifact page is the editor).
        PreferenceKey(
            key="ui.view_mode.by_item_type",
            value_type="str_list",
            default=[],
            levels=frozenset({PREFERENCE_SCOPE_USER}),
            mode="override",
            ui_editor=None,
            owner="REQ-219",
        ),
    )
    for spec in specs:
        try:
            get_preference_key(spec.key)
        except ValidationError:
            register_preference_key(spec)
