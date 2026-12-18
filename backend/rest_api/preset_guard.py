"""
COMP-RA-004 PresetGuard — Runtime preset-based endpoint/field visibility.

leaf_id : COMP-RA-004
req_id  : REQ-L2-RA-008 (Preset-Sichtbarkeit)
          REQ-L3-RA004-001, REQ-L3-RA004-002, REQ-L3-RA004-003

Architecture:
  docs/se/L1/Gesamtsystem/L2/RestApiAdapterSystem/Components/
    COMP-RA-004_PresetGuard/L3_COMP-RA-004_PresetGuard_Architecture.md

Interfaces:
  IF-RA-INT-002  COMP-RA-001 <-> COMP-RA-004  (PresetDecision)
  IF-RA-INT-004  COMP-RA-004 -> COMP-RA-002   (FieldFilter)
  IF-RA-EXT-OUT-006 -> PresetConfigEngine (is_feature_enabled)

Design:
  - All preset decisions are delegated to PresetConfigEngine via is_feature_enabled.
  - No hard-coded feature flag lists in this module (REQ-L3-RA004-003 AC).
  - FieldFilter is generated only after a positive PresetDecision (REQ-L3-RA004-002 AC).
  - Workspace unknown/foreign -> PresetWorkspaceUnresolvable -> HTTP 404.
  - PresetConfigEngine unavailable for a resolvable workspace -> PresetError -> HTTP 503.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from django.core.exceptions import ObjectDoesNotExist
from rest_framework import status
from rest_framework.exceptions import APIException

from presets.exceptions import CrossTenantWorkspaceError
from presets.services import get_preset, is_feature_enabled

# ---------------------------------------------------------------------------
# Data contracts (IF-RA-INT-002 and IF-RA-INT-004)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PresetDecision:
    """Result of an endpoint-visibility check (IF-RA-INT-002).

    Attributes:
        visible: True if the endpoint is visible in the active preset.
        reason: Human-readable explanation.
    """

    visible: bool
    reason: str = ""


@dataclass(frozen=True)
class FieldFilter:
    """Field-visibility directive for DataSerializer (IF-RA-INT-004).

    Attributes:
        permitted_fields: All fields allowed in serialized output/input.
            An empty frozenset means "all fields permitted" (no restriction).
        required_fields: Fields that MUST be present in write requests.
    """

    permitted_fields: frozenset[str] = field(default_factory=frozenset)
    required_fields: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def allow_all(cls) -> FieldFilter:
        """Return a FieldFilter that allows all fields with no extra requirements."""
        return cls(permitted_fields=frozenset(), required_fields=frozenset())


class PresetError(Exception):
    """Raised when the PresetConfigEngine is unavailable or returns an error.

    NOTE: this is a distinct class from ``presets.exceptions.PresetError`` —
    same name, different module, unrelated exception hierarchies (SYSTEMAUDIT
    -2026-08-27 AP-6 M-1). Do not conflate the two when writing ``except``
    clauses; a bare ``except PresetError`` here does NOT catch the domain
    exceptions raised by ``presets.gate`` / ``presets.services``.
    """


class PresetUnavailable(APIException):
    """HTTP 503 when the PresetConfigEngine cannot answer (H-60 / #2518).

    An engine outage is a server-side failure, not a missing route: answering
    ``404`` told the caller the endpoint does not exist and hid the outage from
    every client and monitor.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = "Preset configuration is unavailable."
    default_code = "SERVICE_UNAVAILABLE"


class PresetWorkspaceUnresolvable(PresetError):
    """The workspace named by the caller cannot be resolved or accessed.

    Raised when the preset engine reports that the workspace does not exist
    (``ObjectDoesNotExist``) or belongs to another tenant
    (``CrossTenantWorkspaceError``, SA-15). This is a *not found* condition,
    not an engine outage: callers must answer the same opaque ``404`` the rest
    of the API uses for unknown/foreign workspaces. Answering ``503`` here
    claimed a server failure that did not happen; answering a distinct body
    would turn the gate into a cross-tenant existence oracle.

    Subclasses :class:`PresetError` so existing ``except PresetError`` callers
    keep catching it, but gate callers must handle it *before* the generic
    branch (see ``PresetGateMixin._guard_preset``).
    """


# ---------------------------------------------------------------------------
# Preset feature-key registry
# Per REQ-L3-RA004-003: all routing goes through is_feature_enabled calls.
# Keys must be registered in PresetConfigEngine; none are hard-coded here.
# ---------------------------------------------------------------------------

# Extended-preset field additions (change_reason is mandatory in Extended)
_EXTENDED_REQUIRED_FIELDS: frozenset[str] = frozenset({"change_reason"})

# Fields that are Extended-only and excluded from Minimal preset
_EXTENDED_ONLY_FIELDS: frozenset[str] = frozenset(
    {"change_reason", "approval_comment", "approver_id"}
)

# Minimal permitted fields for requirements (base set)
_MINIMAL_PERMITTED_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "workspace_id",
        "title",
        "description",
        "category",
        "status",
        "version",
        "created_at",
        "updated_at",
    }
)


class PresetGuard:
    """COMP-RA-004: Runtime preset gate for endpoints and field-level filtering.

    REQ-L3-RA004-001: Endpoint visibility check via is_feature_enabled.
    REQ-L3-RA004-002: FieldFilter generated only after positive PresetDecision.
    REQ-L3-RA004-003: No hard-coded feature flag lists.
    """

    def check_endpoint(
        self, endpoint_key: str, workspace_id: UUID | str
    ) -> PresetDecision:
        """Check whether an endpoint is visible in the workspace's active preset.

        Args:
            endpoint_key: Feature key registered in PresetConfigEngine (e.g.
                "baseline_endpoints", "workflow_approval_endpoints").
            workspace_id: UUID of the active workspace (from AuthContext).

        Returns:
            PresetDecision with visible=True/False.

        Raises:
            PresetWorkspaceUnresolvable: The workspace does not exist or is not
                accessible from the active tenant (answer 404).
            PresetError: PresetConfigEngine unavailable for a resolvable
                workspace (answer 503).
        """
        try:
            enabled = is_feature_enabled(endpoint_key, workspace_id)
        except (CrossTenantWorkspaceError, ObjectDoesNotExist) as exc:
            # The engine answered "no such workspace here": unknown id
            # (ObjectDoesNotExist from the workspace lookup) or another
            # tenant's workspace (SA-15 guard). That is a 404 condition, not an
            # outage. The message carries no workspace id on purpose.
            raise PresetWorkspaceUnresolvable(
                "PresetConfigEngine cannot resolve the target workspace "
                f"({type(exc).__name__})."
            ) from exc
        except Exception as exc:
            raise PresetError(
                f"PresetConfigEngine unavailable for key={endpoint_key!r}: {exc}"
            ) from exc

        return PresetDecision(
            visible=bool(enabled),
            reason=(
                f"Feature '{endpoint_key}' is {'enabled' if enabled else 'disabled'} "
                f"for workspace {workspace_id}."
            ),
        )

    def get_field_filter(self, workspace_id: UUID | str) -> FieldFilter:
        """Return FieldFilter based on active preset for the workspace.

        Must only be called after a positive PresetDecision (REQ-L3-RA004-002 AC).
        Delegates all preset queries to PresetConfigEngine.

        Args:
            workspace_id: UUID of the active workspace.

        Returns:
            FieldFilter with permitted_fields and required_fields.

        Raises:
            PresetError: PresetConfigEngine unavailable.
        """
        try:
            preset_rules = get_preset(workspace_id)
        except CrossTenantWorkspaceError as exc:
            # SYSTEMAUDIT-2026-08-27 AP-6 M-1: do NOT fold workspace_id into
            # this message. CrossTenantWorkspaceError is deliberately raised
            # with no tenant identifiers (see its docstring) so it cannot be
            # used as a cross-tenant existence oracle; re-adding workspace_id
            # here would undo that guarantee one layer up.
            raise PresetError(f"PresetConfigEngine access denied: {exc}") from exc
        except Exception as exc:
            raise PresetError(
                f"PresetConfigEngine unavailable for workspace {workspace_id}: {exc}"
            ) from exc

        preset_tier = preset_rules.preset.lower()

        if preset_tier == "extended":
            # Extended preset: all fields permitted, change_reason required
            return FieldFilter(
                permitted_fields=frozenset(),  # empty = all permitted
                required_fields=_EXTENDED_REQUIRED_FIELDS,
            )
        else:
            # Minimal / standard: exclude Extended-only fields, no extra required
            return FieldFilter(
                permitted_fields=_MINIMAL_PERMITTED_FIELDS,
                required_fields=frozenset(),
            )


# ---------------------------------------------------------------------------
# DRF mixin for preset endpoint gating
# ---------------------------------------------------------------------------


class PresetGateMixin:
    """Mixin for DRF ViewSets: gates endpoint visibility by preset.

    Usage:
        class BaselineViewSet(PresetGateMixin, viewsets.ModelViewSet):
            preset_endpoint_key = "baseline_endpoints"

    REQ-L2-RA-008: Preset-based endpoint/field visibility enforced per request.
    """

    preset_endpoint_key: str = ""  # Override in subclass

    def _guard_preset(self, workspace_id_override: str | None = None) -> None:
        """Check the preset endpoint gate; raises Http404 or PresetUnavailable.

        The workspace is resolved server-side (override from the object, else
        the request's URL/body/query through the shared auth helper). When no
        workspace can be determined the request is denied (404) rather than
        let through. A workspace that cannot be resolved or accessed (unknown
        id, foreign tenant) is the same opaque 404 as an unknown route, and an
        engine outage for a *resolvable* workspace answers 503 instead of
        pretending the route does not exist.

        Args:
            workspace_id_override: Workspace id resolved by the caller (e.g.
                from the object being touched, or a nested-route
                ``workspace_pk`` URL kwarg, issue #49). Takes precedence over
                request resolution.
        """
        from django.http import Http404

        if not self.preset_endpoint_key:
            return  # No key configured — endpoint always visible

        guard = PresetGuard()
        workspace_id = workspace_id_override
        if workspace_id is None:
            # H-61: resolve the workspace exactly like the auth layer did
            # (URL -> body on unsafe methods -> query), via the one shared
            # helper. The caller's tenant id is NOT a workspace id and must
            # never be substituted for one.
            from auth_tenancy.workspace_scope import resolve_request_workspace_id

            workspace_id = resolve_request_workspace_id(self.request)
        if workspace_id is None:
            # H-61: fail closed. A gate that cannot name its workspace has
            # nothing to check, and allowing the request would skip the gate
            # entirely.
            raise Http404()

        try:
            decision = guard.check_endpoint(self.preset_endpoint_key, workspace_id)
        except PresetWorkspaceUnresolvable as exc:
            # H-60 boundary: an unresolvable workspace is not an engine
            # outage. Answer the shared opaque 404 (same envelope as an
            # unrouted path) so unknown, foreign and preset-hidden stay
            # indistinguishable and no caller is told the server failed.
            raise Http404() from exc
        except PresetError as exc:
            # H-60: the engine being unavailable is a 503, never a 404.
            raise PresetUnavailable() from exc

        if not decision.visible:
            raise Http404()


__all__ = [
    "FieldFilter",
    "PresetDecision",
    "PresetError",
    "PresetGateMixin",
    "PresetGuard",
    "PresetUnavailable",
    "PresetWorkspaceUnresolvable",
]
