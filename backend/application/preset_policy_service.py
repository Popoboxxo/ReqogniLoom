"""
COMP-AS-012 PresetPolicyService — Preset-rule enforcement.

leaf_id : COMP-AS-012
req_id  : REQ-L2-AS-020 (Preset Policy Enforcement)

Single source of truth for Configurable-Rigor decisions within the
ApplicationServiceSystem. All writing services consult this component
before executing preset-guarded operations.

Delegates to:
  IF-AS-EXT-OUT-004  presets.services (get_preset, is_scope_allowed,
                     is_feature_enabled)

Internal interfaces served:
  IF-AS-INT-006  BaselineFacade → is_scope_allowed(workspace_id, scope)
  IF-AS-INT-007  WorkflowFacade → validate_transition_roles(ctx, target_state, workspace_id)
  IF-AS-INT-008  RequirementService + others → is_change_reason_required(workspace_id)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-012_PresetPolicyService/
      L3_COMP-AS-012_PresetPolicyService_Architecture.md

ADR-L3-PPL-01: Central policy authority — no other component evaluates presets.
ADR-L3-PPL-02: 5-minute in-memory cache to reduce PresetConfigEngine calls.
"""
from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from auth_tenancy.context import AuthContext
from presets.exceptions import (
    CrossTenantWorkspaceError,
    PresetPolicyUnavailable,
    UnknownFeatureKeyError,
)

logger = logging.getLogger(__name__)

# Cache TTL seconds (ADR-L3-PPL-02)
_CACHE_TTL: int = 300


class _CacheEntry:
    """Single cache entry with expiry."""

    def __init__(self, value: Any, ttl: int = _CACHE_TTL) -> None:
        self.value = value
        self.expires_at = time.monotonic() + ttl

    def is_valid(self) -> bool:
        return time.monotonic() < self.expires_at


class PresetPolicyService:
    """Configurable-Rigor policy engine with 5-minute preset cache.

    COMP-AS-012 (IF-AS-INT-006, IF-AS-INT-007, IF-AS-INT-008,
    IF-AS-EXT-OUT-004).

    Usage::

        policy = PresetPolicyService()
        if policy.is_change_reason_required(workspace_id):
            if not change_reason:
                raise ValidationError("change_reason required")
    """

    def __init__(self) -> None:
        self._cache: dict[str, _CacheEntry] = {}

    # ---------- Cache helpers ----------

    def _get_preset(self, workspace_id: str):
        """Return PresetRules for *workspace_id* — cached for TTL seconds.

        Raises:
            presets.exceptions.CrossTenantWorkspaceError: If a tenant context is
                active and does not own *workspace_id* (SA-15). The check runs
                before the cache read because ``self._cache`` is keyed by
                workspace alone: a warm entry would otherwise hand a
                cross-tenant caller another tenant's preset without ever
                reaching the guarded gate.
        """
        from presets.services import assert_workspace_in_tenant, get_preset

        key = str(workspace_id)
        assert_workspace_in_tenant(key)
        entry = self._cache.get(key)
        if entry and entry.is_valid():
            return entry.value
        preset = get_preset(str(workspace_id))
        self._cache[key] = _CacheEntry(preset)
        return preset

    def invalidate_cache(self, workspace_id: str) -> None:
        """Invalidate cache for *workspace_id* (e.g. after preset switch)."""
        self._cache.pop(str(workspace_id), None)

    # ---------- Public API (IF-AS-INT-008) ----------

    def is_change_reason_required(self, workspace_id: str) -> bool:
        """Return True if change_reason is mandatory for this workspace.

        IF-AS-INT-008. REQ-L3-PPL-002.
        Extended/Enhanced presets require a change_reason on every update.

        APP-003 fail-closed: a legitimate cross-tenant access attempt
        (:class:`CrossTenantWorkspaceError`) is re-raised unchanged so the
        tenant guard (SA-15) is not diluted. Any other lookup failure is
        logged at WARNING with the workspace id and answered ``True`` — the
        guarded write degrades to the stricter tier instead of silently
        skipping the change-reason check. All seven call sites are unchanged.
        """
        try:
            preset = self._get_preset(workspace_id)
            return preset.change_reason == "mandatory"
        except CrossTenantWorkspaceError:
            raise
        except Exception:  # fail closed (APP-003); BLE001 allowed — logged + value returned
            logger.warning(
                "PresetPolicyService: failed to check change_reason for ws=%s "
                "— requiring change_reason (fail-closed)",
                workspace_id,
                exc_info=True,
            )
            return True

    def is_feature_enabled(self, workspace_id: str, feature_key: str) -> bool:
        """Return True if *feature_key* is enabled by the workspace's preset.

        IF-AS-INT-008 (generic variant). ADR-L3-PPL-01 keeps preset evaluation
        in this component only — callers must not read ``presets.registry``
        directly.

        Fail-closed: an unresolvable workspace (unknown id, no preset config)
        yields ``False``, i.e. the guarded feature degrades to a no-op instead
        of raising. That is the desired behaviour for rigor-tier gating, where
        a lower tier simply does not have the feature.

        Args:
            workspace_id: Workspace UUID (string or UUID).
            feature_key: One of ``presets.registry.FEATURE_KEYS``.

        Returns:
            True if the workspace's active tier enables the feature.
        """
        try:
            preset = self._get_preset(str(workspace_id))
            return bool(preset.features.get(feature_key, False))
        except Exception:  # noqa: BLE001 — feature treated as disabled; logged at debug
            logger.debug(
                "PresetPolicyService: is_feature_enabled failed ws=%s key=%s "
                "— treating feature as disabled",
                workspace_id,
                feature_key,
            )
            return False

    def is_feature_enabled_strict(
        self, workspace_id: str, feature_key: str
    ) -> bool:
        """Return *feature_key*'s value, failing closed instead of open.

        Spec §4.5 / D5 + plan slice S5.1. Same lookup path as
        :meth:`is_feature_enabled` (including the 5-minute cache), but *no*
        exception is swallowed: an unknown feature key, a missing/unreadable
        workspace or preset raises :class:`PresetPolicyUnavailable` instead of
        answering ``False``. The fail-open sibling above stays untouched —
        rigor-tier gating wants "no tier, no feature", a gate that must block
        a write wants "no answer ⇒ block".

        ``CrossTenantWorkspaceError`` propagates unchanged: it is already a
        fail-closed tenant guard (SA-15), not a lookup miss.

        Args:
            workspace_id: Workspace UUID (string or UUID).
            feature_key: One of ``presets.registry.FEATURE_KEYS``.

        Returns:
            True if the workspace's active tier enables the feature.

        Raises:
            PresetPolicyUnavailable: If the key or the policy lookup cannot be
                resolved.
            CrossTenantWorkspaceError: If the workspace belongs to another
                tenant (SA-15).
        """
        from presets.registry import FEATURE_KEYS

        ws_key = str(workspace_id)
        if feature_key not in FEATURE_KEYS:
            raise PresetPolicyUnavailable(
                workspace_id=ws_key,
                feature_key=str(feature_key),
                reason="unknown feature key",
            ) from UnknownFeatureKeyError(
                f"Unknown feature key '{feature_key}'. "
                f"Valid keys: {sorted(FEATURE_KEYS)}"
            )
        try:
            preset = self._get_preset(ws_key)
            return bool(preset.features[feature_key])
        except CrossTenantWorkspaceError:
            raise
        except Exception as exc:  # noqa: BLE001 — re-raised as a domain error
            raise PresetPolicyUnavailable(
                workspace_id=ws_key,
                feature_key=feature_key,
                reason=f"lookup failed: {type(exc).__name__}",
            ) from exc

    # ---------- Public API (IF-AS-INT-006) ----------

    def is_scope_allowed(self, workspace_id: str, scope: str) -> bool:
        """Return True if *scope* is permitted for baseline creation.

        IF-AS-INT-006. REQ-L3-PPL-001.
        Delegates to presets.services.is_scope_allowed (IF-AS-EXT-OUT-004).
        """
        try:
            from presets.services import is_scope_allowed

            return is_scope_allowed(str(workspace_id), scope)
        except Exception:
            logger.exception(
                "PresetPolicyService: is_scope_allowed failed ws=%s scope=%s",
                workspace_id,
                scope,
            )
            return False

    # ---------- Public API (IF-AS-INT-007) ----------

    def validate_transition_roles(
        self, ctx: AuthContext, target_state: str, workspace_id: str
    ) -> tuple[bool, str | None]:
        """Check that *ctx* has a role permitted for *target_state* transition.

        IF-AS-INT-007. REQ-L3-PPL-003.
        Role requirements are workspace-preset-specific; the detailed check is
        delegated to the WorkflowEngine (transition validator). Here we provide
        the preset-level gate: if the workspace requires approval_workflows,
        only approver/manager roles may transition to 'approved'.

        Args:
            ctx: Resolved AuthContext (used for active_roles only — presets are
                workspace-scoped, NOT tenant-scoped; see REQ-L3-PPL-003 fix
                for GitHub issue #215).
            target_state: Requested new state name.
            workspace_id: Workspace UUID whose preset governs this transition.
                A tenant_id must never be passed here — a tenant can own many
                workspaces, each with its own preset.

        Returns:
            (True, None) if allowed.
            (False, error_message) if denied or if the policy lookup failed
            (fail-closed): a role gate that cannot read its policy must not
            wave the transition through.
        """
        try:
            preset = self._get_preset(str(workspace_id))
            if target_state.lower() in ("approved", "accepted"):
                is_approver = any(
                    r.lower() in ("approver", "manager", "admin")
                    for r in ctx.active_roles
                )
                if preset.features.get("approval_workflows") and not is_approver:
                    return (
                        False,
                        f"Role 'approver' required to transition to '{target_state}'",
                    )
            return (True, None)
        except CrossTenantWorkspaceError:
            raise
        except Exception:
            logger.exception(
                "PresetPolicyService: validate_transition_roles failed"
            )
            # #2518 H-94: fail closed. The WorkflowEngine's own role check is
            # authoritative, but this preset gate must never answer "allowed"
            # just because its policy lookup broke.
            return (
                False,
                "Role check unavailable; transition denied",
            )

    # ---------- Public API (downgrade) ----------

    def check_downgrade_compatibility(
        self, workspace_id: str, target_preset: str
    ) -> tuple[bool, list[str]]:
        """Check if a preset downgrade is safe.

        REQ-L3-PPL-004, REQ-L2-AS-020.
        Delegates to presets.services.validate_downgrade.

        Returns:
            (True, []) if downgrade is clean.
            (False, [warning_strings]) if blocked.
        """
        try:
            from presets.services import validate_downgrade

            warnings = validate_downgrade(str(workspace_id), target_preset)
            return (len(warnings) == 0, warnings)
        except Exception as exc:
            logger.exception(
                "PresetPolicyService: downgrade check failed ws=%s target=%s",
                workspace_id,
                target_preset,
            )
            return (False, [str(exc)])

    # ---------- Generic policy query ----------

    def get_policy(self, workspace_id: str, policy_key: str) -> Any:
        """Return the value of a named policy for *workspace_id*.

        REQ-L3-PPL-007. Supported keys:
          scope_allowed, change_reason_required, baseline_scopes,
          workflow_configurability, features.
        """
        _SUPPORTED = {
            "scope_allowed",
            "change_reason_required",
            "baseline_scopes",
            "workflow_configurability",
            "features",
        }
        if policy_key not in _SUPPORTED:
            raise ValueError(
                f"Unknown policy key '{policy_key}'. "
                f"Supported: {sorted(_SUPPORTED)}"
            )
        preset = self._get_preset(workspace_id)
        mapping = {
            "change_reason_required": preset.change_reason == "mandatory",
            "baseline_scopes": list(preset.baseline_scopes),
            "workflow_configurability": preset.workflow_configurability,
            "features": preset.features,
        }
        return mapping.get(policy_key)


# Module-level singleton (lazily created per process)
_policy_service: PresetPolicyService | None = None


def get_preset_policy_service() -> PresetPolicyService:
    """Return the process-singleton PresetPolicyService."""
    global _policy_service
    if _policy_service is None:
        _policy_service = PresetPolicyService()
    return _policy_service


__all__ = [
    "PresetPolicyService",
    "get_preset_policy_service",
]
