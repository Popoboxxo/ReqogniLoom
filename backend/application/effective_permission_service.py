"""
COMP-AS-022 EffectivePermissionService — effective permission resolution.

leaf_id : COMP-AS-022
req_id  : REQ-L1-039 (ItemPermissionStore), REQ-L2-MC-009 (direct
          ApplicationService access), ADR-01 (Single Entry Point)

ADR-01: the combination of the two authorization layers lives here, in
Layer 2 — not in a transport layer. Any adapter (MCP, a future REST
endpoint, Celery) that answers "what may this caller actually do on this
artifact?" calls this service instead of re-implementing the merge
(issue #722, Finding 2).

Two layers are combined:

1. Base RBAC (:class:`~auth_tenancy.services.AuthorizationService`) — the
   Admin/Editor/Viewer/Approver matrix enforced by ``RbacPermission`` and
   the MCP write gates.
2. Item-level override (:class:`~auth_tenancy.services.ItemPermissionService`)
   — an OPT-IN, admin-granted per-artifact/per-workspace rule.

The item layer "cannot broaden what RBAC already permits — it can only
further restrict at the item level" (see ``auth_tenancy.services.
item_permission``), therefore:

* No explicit item rule for the caller -> the item layer is silent and the
  base RBAC decision governs alone (fix #716).
* An explicit item rule exists (artifact- or workspace-scoped, including an
  explicit ``"none"`` deny) -> the effective level is the more restrictive of
  the two, never more permissive than RBAC. This keeps the anti-escalation
  property: an explicit deny, or a rule below the caller's RBAC level, still
  restricts; a rule ABOVE the caller's RBAC level cannot escalate it.

"Has an explicit rule?" is answered by the structured
:attr:`~auth_tenancy.services.PermissionDecision.has_explicit_rule` flag,
never by matching the human-readable ``reason`` text (issue #722, Finding 1).

Read-only: no audit entry, no write gate — the RBAC matrix itself is the
gate. The caller must have armed the tenant context before calling
:meth:`EffectivePermissionService.resolve_effective_permission` (the
item-level lookup runs on the tenant-isolated default manager).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from application.base import ValidationError
from auth_tenancy.services.authorization import (
    AuthorizationService,
    Operation,
    required_scope_tier,
    scope_allows,
    scope_denial_reason,
    scope_tier,
)
from auth_tenancy.services.item_permission import (
    ItemPermissionService,
    PermissionDecision,
)

# ---------------------------------------------------------------------------
# Level ordering
# ---------------------------------------------------------------------------

# Queryable levels, least permissive first. The rank is the single comparison
# key for both operations performed here: "which layer is more restrictive?"
# and "does the effective level satisfy the queried level?".
QUERYABLE_LEVELS: tuple[str, ...] = ("read", "write")

_LEVEL_RANK = {"deny": 0, "read": 1, "write": 2}


def more_restrictive_level(level_a: str, level_b: str) -> str:
    """Return whichever of two permission levels ranks lower (more restrictive)."""
    return level_a if _LEVEL_RANK[level_a] <= _LEVEL_RANK[level_b] else level_b


def level_satisfies_level(actual: str, required: str) -> bool:
    """Return whether *actual* is at least as strong as *required*."""
    return _LEVEL_RANK[actual] >= _LEVEL_RANK[required]


# ---------------------------------------------------------------------------
# EffectivePermission — return value of ``resolve_effective_permission``.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EffectivePermission:
    """Effective permission for one (caller, workspace, artifact) triple.

    Attributes:
        level: One of ``"read"`` / ``"write"`` / ``"deny"`` or ``"none"``
            (normalised to ``"deny"``), after combining RBAC and the item
            level.
        reason: Human-readable explanation of the layer that decided.
        is_allowed: ``True`` iff :attr:`level` is at least as strong as the
            queried level. ``write >= read >= deny``.
        queried_level: The normalised level the caller asked about.
        governance_allowed: Whether the credential's API-key scope permits the
            ADMIN tier (#1998/#2032). An AUTHOR key may still author content,
            so ``is_allowed`` for ``write`` stays ``True`` for it, but every
            governance operation is refused by the very same scope gate the
            MCP registry enforces. Defaults to ``True`` for callers that do
            not pass a key scope (bearer sessions and pre-#2032 callers).
    """

    level: str
    reason: str
    is_allowed: bool
    queried_level: str
    governance_allowed: bool = True

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"EffectivePermission({self.level!r}, allowed={self.is_allowed}, "
            f"queried={self.queried_level!r})"
        )


# ---------------------------------------------------------------------------
# EffectivePermissionService — public API.
# ---------------------------------------------------------------------------


class EffectivePermissionService:
    """Effective-permission resolver (COMP-AS-022, ADR-01).

    Stateless and thread-safe; both collaborators are injectable for tests.
    """

    def __init__(
        self,
        *,
        item_permission_service: ItemPermissionService | None = None,
        authz_service: AuthorizationService | None = None,
    ) -> None:
        self._item_permissions = item_permission_service or ItemPermissionService()
        self._authz = authz_service or AuthorizationService()

    def resolve_effective_permission(
        self,
        *,
        active_roles: Sequence[str],
        user_id: UUID,
        workspace_id: UUID,
        artifact_id: UUID | None = None,
        level: str,
        scope: str | None = None,
    ) -> EffectivePermission:
        """Return the effective permission and whether it satisfies *level*.

        Args:
            active_roles: The caller's active role names (``AuthContext``).
            user_id: Subject user of the item-level lookup.
            workspace_id: Workspace the question is scoped to.
            artifact_id: Optional artifact; ``None`` means a workspace-wide
                question (the item layer then falls back to the
                workspace-wide rule only).
            level: The queried level — ``"read"`` or ``"write"``.
            scope: The credential's API-key scope (``AuthContext.scope``).
                Passing it makes the answer reflect the real key gate: a
                read-only key cannot write, and an AUTHOR key cannot govern.
                ``None`` keeps the pre-#2032 RBAC+item-only answer.

        Returns:
            An :class:`EffectivePermission`.

        Raises:
            ValidationError: ``level`` is neither ``"read"`` nor ``"write"``.
            NotFoundError: Propagated from the item-layer lookup (unknown
                workspace/artifact).
        """
        queried_level = level.strip().lower() if isinstance(level, str) else ""
        if queried_level not in QUERYABLE_LEVELS:
            raise ValidationError(
                f"Invalid permission level: {level!r}. "
                f"Expected one of {list(QUERYABLE_LEVELS)}."
            )

        rbac_level, rbac_reason = self._resolve_rbac_level(active_roles)
        if rbac_level == "deny":
            effective_level, effective_reason = self._apply_scope_gate(
                rbac_level, rbac_reason, scope=scope, queried_level=queried_level
            )
            return EffectivePermission(
                level=effective_level,
                reason=effective_reason,
                is_allowed=level_satisfies_level(effective_level, queried_level),
                queried_level=queried_level,
                governance_allowed=scope_allows(scope, Operation.WORKSPACE_CONFIG),
            )

        item_decision: PermissionDecision = self._item_permissions.check_permission(
            user_id=user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
        )

        effective_level, effective_reason = self._merge_effective(
            rbac_level, rbac_reason, item_decision
        )
        effective_level, effective_reason = self._apply_scope_gate(
            effective_level, effective_reason, scope=scope, queried_level=queried_level
        )

        return EffectivePermission(
            level=effective_level,
            reason=effective_reason,
            is_allowed=level_satisfies_level(effective_level, queried_level),
            queried_level=queried_level,
            governance_allowed=scope_allows(scope, Operation.WORKSPACE_CONFIG),
        )

    def resolve_effective_permissions_batch(
        self,
        *,
        active_roles: Sequence[str],
        user_id: UUID,
        workspace_id: UUID,
        artifact_ids: Sequence[UUID | None],
        level: str,
        scope: str | None = None,
    ) -> dict[UUID | None, EffectivePermission]:
        """Resolve the effective permission for many artifacts in one workspace.

        PERF-006: the RBAC level is computed once from ``active_roles`` and all
        item-level decisions are fetched with a single batched query via
        :meth:`ItemPermissionService.check_permissions_batch`. The merge applied
        to each id is the exact same :meth:`_merge_effective` the single-item
        :meth:`resolve_effective_permission` uses, so the two paths cannot
        diverge.

        Args:
            active_roles: The caller's (already workspace-resolved) roles.
            user_id: Subject user of the item-level lookup.
            workspace_id: Workspace the question is scoped to.
            artifact_ids: Artifact ids to resolve. ``None`` (workspace-wide
                question) is supported and resolved via the single-item path.
            level: Queried level — ``"read"`` or ``"write"``.
            scope: Credential API-key scope; applied through the exact same
                :meth:`_apply_scope_gate` as the single-item path.

        Returns:
            Mapping keyed by the same ids passed in (``None`` included when
            present).

        Raises:
            ValidationError: ``level`` is neither ``"read"`` nor ``"write"``.
        """
        queried_level = level.strip().lower() if isinstance(level, str) else ""
        if queried_level not in QUERYABLE_LEVELS:
            raise ValidationError(
                f"Invalid permission level: {level!r}. "
                f"Expected one of {list(QUERYABLE_LEVELS)}."
            )

        rbac_level, rbac_reason = self._resolve_rbac_level(active_roles)
        if rbac_level == "deny":
            effective_level, effective_reason = self._apply_scope_gate(
                rbac_level, rbac_reason, scope=scope, queried_level=queried_level
            )
            denied_permission = EffectivePermission(
                level=effective_level,
                reason=effective_reason,
                is_allowed=level_satisfies_level(effective_level, queried_level),
                queried_level=queried_level,
                governance_allowed=scope_allows(scope, Operation.WORKSPACE_CONFIG),
            )
            return {artifact_id: denied_permission for artifact_id in artifact_ids}

        concrete_ids = [
            artifact_id for artifact_id in artifact_ids if artifact_id is not None
        ]
        decisions = self._item_permissions.check_permissions_batch(
            user_id=user_id,
            workspace_id=workspace_id,
            artifact_ids=concrete_ids,
        )

        result: dict[UUID | None, EffectivePermission] = {}
        for artifact_id in artifact_ids:
            if artifact_id is None:
                item_decision: PermissionDecision = (
                    self._item_permissions.check_permission(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        artifact_id=None,
                    )
                )
            else:
                item_decision = decisions.get(artifact_id)
                if item_decision is None:
                    item_decision = self._item_permissions.check_permission(
                        user_id=user_id,
                        workspace_id=workspace_id,
                        artifact_id=artifact_id,
                    )
            effective_level, effective_reason = self._merge_effective(
                rbac_level, rbac_reason, item_decision
            )
            effective_level, effective_reason = self._apply_scope_gate(
                effective_level, effective_reason, scope=scope, queried_level=queried_level
            )
            result[artifact_id] = EffectivePermission(
                level=effective_level,
                reason=effective_reason,
                is_allowed=level_satisfies_level(effective_level, queried_level),
                queried_level=queried_level,
                governance_allowed=scope_allows(scope, Operation.WORKSPACE_CONFIG),
            )
        return result

    # -- Helpers ----------------------------------------------------------

    @staticmethod
    def _apply_scope_gate(
        level: str,
        reason: str,
        *,
        scope: str | None,
        queried_level: str,
    ) -> tuple[str, str]:
        """Narrow the reported level with the credential's API-key scope.

        Uses the same :func:`scope_denial_reason` the REST and MCP enforcement
        points use, so ``permissions.check`` can no longer answer "write" for a
        key whose scope denies it (#1998/#2032). An AUTHOR key does pass the
        ordinary WRITE operation: its governance limitation is reported through
        :attr:`EffectivePermission.governance_allowed` and, for ``write``
        queries, appended to the reason. A read-only (or unknown) scope is
        clamped below the queried level instead.
        """
        operation = Operation.READ if queried_level == "read" else Operation.WRITE
        denial = scope_denial_reason(scope, operation)
        if denial is not None:
            tier = scope_tier(scope)
            # An unrecognised scope is below every tier and permits nothing —
            # not even reads. A recognised read-only tier can still read.
            if tier is not None and tier < required_scope_tier(Operation.READ):
                ceiling = "deny"
            else:
                ceiling = "read" if queried_level == "write" else "deny"
            return more_restrictive_level(level, ceiling), f"{reason} {denial}"

        governance_denial = scope_denial_reason(scope, Operation.WORKSPACE_CONFIG)
        if queried_level == "write" and governance_denial is not None:
            return level, f"{reason} {governance_denial}"
        return level, reason

    @staticmethod
    def _merge_effective(
        rbac_level: str,
        rbac_reason: str,
        item_decision: PermissionDecision,
    ) -> tuple[str, str]:
        """Combine the RBAC level with one item-level decision.

        Shared verbatim by the single-item and batch resolvers (PERF-006) so the
        merge cannot drift. Structured discriminator (issue #722): the item
        level only takes part when an actual rule row was evaluated; it may
        restrict, never broaden, so the merge picks the more restrictive level.
        """
        if item_decision.has_explicit_rule:
            effective_level = more_restrictive_level(rbac_level, item_decision.level)
            if effective_level == item_decision.level:
                effective_reason = item_decision.reason
            else:
                effective_reason = rbac_reason
        else:
            effective_level, effective_reason = rbac_level, rbac_reason
        return effective_level, effective_reason

    def _resolve_rbac_level(self, active_roles: Sequence[str]) -> tuple[str, str]:
        """Collapse the RBAC matrix into the caller's strongest granted level.

        Returns the level (``"deny"`` / ``"read"`` / ``"write"``) plus the
        matrix' own decision reason for that level.
        """
        write_decision = self._authz.decide_access(active_roles, Operation.WRITE)
        if write_decision.allow:
            return "write", write_decision.decision_reason

        read_decision = self._authz.decide_access(active_roles, Operation.READ)
        if read_decision.allow:
            return "read", read_decision.decision_reason

        return "deny", read_decision.decision_reason


__all__ = [
    "QUERYABLE_LEVELS",
    "EffectivePermission",
    "EffectivePermissionService",
    "level_satisfies_level",
    "more_restrictive_level",
]
