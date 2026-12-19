"""
COMP-AT-005 ItemPermissionStore — Item-level RBAC service (REQ-L1-039).

Provides per-user, per-workspace, per-artifact permission rules as a
defense-in-depth layer on top of the coarse RBAC matrix implemented by
COMP-AT-002 ``AuthorizationService``. ItemPermission cannot broaden what
RBAC already permits — it can only further restrict at the item level.

This module wires together:

* :class:`~auth_tenancy.models.ItemPermission` — the persistent rule row.
* :class:`PermissionCache` — a 60-second thread-local TTL cache for
  ``check_permission`` results, invalidated on every ``grant``/``revoke``.
  Since SA-28 that invalidation is cross-worker: it bumps a shared generation
  counter, so a revoke cannot leave a stale *allow* alive on another thread or
  process for the remainder of the TTL.
* :class:`application.base.ServiceBase` — for the admin RBAC gate
  (``_assert_permission``) and the AuditLog write shortcut (``_audit``).

Architecture: docs/se/L1/Gesamtsystem/L2/AuthAndTenancySystem/
  Components/COMP-AT-005_ItemPermissionStore/
  L3_COMP-AT-005_ItemPermissionStore_Architecture.md
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db import transaction
from django.db.models import Q

from application.base import ServiceBase
from auth_tenancy.context import AuthContext
from auth_tenancy.models import (
    ITEM_PERMISSION_LEVEL_CHOICES,
    ITEM_PERMISSION_NONE,
    ITEM_PERMISSION_READ,
    ITEM_PERMISSION_WRITE,
    ItemPermission,
)

from .permission_cache import (
    DEFAULT_TTL_SECONDS,
    PermissionCache,
    current_generation,
)

# -----------------------------------------------------------------------------
# PermissionDecision — return value of ``check_permission``.
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class PermissionDecision:
    """Outcome of a single ``ItemPermissionService.check_permission`` call.

    Attributes:
        level: One of ``"read"`` / ``"write"`` / ``"deny"``.
            ``"deny"`` is returned for both ``level="none"`` rules and the
            no-rule default (closed-world semantics).
        reason: Human-readable explanation of the evaluation path that
            produced this decision. Useful for audit + debugging — and for
            human consumption ONLY. Authorization decisions must never
            branch on this text; use :attr:`has_explicit_rule` instead
            (issue #722, Finding 1).
        has_explicit_rule: Structured discriminator for "a real
            :class:`ItemPermission` row was evaluated" (``True``) versus
            "no rule applies, this is the closed-world default"
            (``False``). Callers that combine this layer with another one
            (e.g. the base RBAC matrix) branch on this flag, so rewording
            ``reason`` cannot silently change who is allowed to do what.

            Defaults to ``True`` — that is: a decision constructed without
            the flag counts as rule-backed, which can only ever further
            *restrict* the combined answer, never broaden it (fail-closed,
            item level restricts only). The genuine closed-world default
            (:data:`_DENY_DEFAULT`) sets it to ``False`` explicitly.
    """

    level: str
    reason: str
    has_explicit_rule: bool = True

    @property
    def is_allowed(self) -> bool:
        """Return whether the decision grants read or write access."""
        return self.level in (ITEM_PERMISSION_READ, ITEM_PERMISSION_WRITE)

    def __str__(self) -> str:  # pragma: no cover - debug helper
        return f"PermissionDecision({self.level!r}, {self.reason!r})"


# Sentinel returned when no rule applies (closed-world default). Exported
# (not underscore-prefixed) so callers that need to distinguish "no explicit
# item-level rule exists" from "an explicit rule denies" can do so — but the
# discriminator for that is the structured
# ``PermissionDecision.has_explicit_rule`` flag (issue #722, Finding 1), never
# this string: it stays human-readable and is free to change. Kept exported
# for the explanation text and for backwards-compatible callers.
NO_RULE_REASON = "no rule applies (default deny)"
_DENY_DEFAULT = PermissionDecision(
    level="deny", reason=NO_RULE_REASON, has_explicit_rule=False
)


# -----------------------------------------------------------------------------
# ItemPermissionService — public API.
# -----------------------------------------------------------------------------


class ItemPermissionService:
    """Item-level RBAC rule CRUD + cached check (COMP-AT-005, REQ-L1-039).

    Stateless: the only state is the per-thread cache and the database. Multiple
    service instances are safe to construct per request.
    """

    def __init__(
        self,
        *,
        cache: PermissionCache | None = None,
    ) -> None:
        self._cache = cache or PermissionCache(ttl_seconds=DEFAULT_TTL_SECONDS)

    # -- Write: grant / revoke (admin-gated, audited, cache-wiped) --------

    def grant_permission(
        self,
        ctx: AuthContext,
        *,
        user_id: UUID,
        workspace_id: UUID,
        artifact_id: UUID | None,
        level: str,
        granted_by_user_id: UUID,
    ) -> ItemPermission:
        """Create or update a permission rule (admin-gated).

        Upsert semantics: if a row already exists for the (user, workspace,
        artifact) triple, the level is updated in place; otherwise a new row
        is created. Either way, an AuditLog entry is written (REQ-L2-AL-001)
        and the calling thread's cache is wiped.

        Args:
            ctx: Caller's auth context; must have the ``admin`` role.
            user_id: Subject user.
            workspace_id: Workspace scope.
            artifact_id: Target artifact id, or ``None`` for a workspace-wide
                default rule.
            level: One of ``"read"``, ``"write"``, ``"none"``.
            granted_by_user_id: Admin user id; stored in ``granted_by`` and
                used as the audit actor.

        Returns:
            The upserted :class:`ItemPermission`.

        Raises:
            PermissionDeniedError: Caller lacks the ``admin`` role.
            ValueError: ``level`` is not a recognised choice.
        """
        # 1. RBAC gate.
        ServiceBase._assert_permission(ctx, "admin")
        # 2. Tenant propagation (cheap; idempotent).
        ServiceBase._set_tenant_context(ctx)
        # 3. Validate the level.
        valid_levels = {choice for choice, _label in ITEM_PERMISSION_LEVEL_CHOICES}
        if level not in valid_levels:
            raise ValueError(
                f"Invalid permission level: {level!r}. "
                f"Expected one of {sorted(valid_levels)}."
            )

        with transaction.atomic():
            permission, created = ItemPermission.objects.update_or_create(
                tenant_id=ctx.tenant_id,
                user_id=user_id,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                defaults={
                    "permission_level": level,
                    "granted_by_id": granted_by_user_id,
                },
            )

            # 4. Audit (inside the same transaction so rollback removes both).
            ServiceBase._audit(
                ctx,
                operation=("create" if created else "update"),
                entity_type="ItemPermission",
                entity_id=permission.id,
                change_reason=f"permission_level={level}",
                details={
                    "operation_kind": "item_permission.grant",
                    "user_id": str(user_id),
                    "workspace_id": str(workspace_id),
                    "artifact_id": str(artifact_id) if artifact_id else None,
                    "permission_level": level,
                },
            )

        # 5. Cache wipe. Runs outside the transaction, and since SA-28 it also
        # bumps the shared generation counter, so *every* worker discards its
        # decisions — not just this thread.
        self._cache.invalidate_all()
        return permission

    def revoke_permission(
        self,
        ctx: AuthContext,
        *,
        user_id: UUID,
        workspace_id: UUID,
        artifact_id: UUID | None,
    ) -> bool:
        """Delete a permission rule (admin-gated).

        Args:
            ctx: Caller's auth context; must have the ``admin`` role.
            user_id: Subject user.
            workspace_id: Workspace scope.
            artifact_id: Target artifact id, or ``None`` for the workspace-wide
                default rule.

        Returns:
            ``True`` if a row was deleted, ``False`` if no matching row existed.

        Raises:
            PermissionDeniedError: Caller lacks the ``admin`` role.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)

        with transaction.atomic():
            # Fetch the row first to know its id for the audit entry, then
            # delete. We can't use ``.delete()`` returning a tuple inside a
            # transaction without an extra round trip, so we look it up.
            qs = ItemPermission.objects.filter(
                user_id=user_id,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
            )
            permission = qs.first()
            if permission is None:
                return False
            permission_id = permission.id
            qs.delete()

            ServiceBase._audit(
                ctx,
                operation="delete",
                entity_type="ItemPermission",
                entity_id=permission_id,
                change_reason="permission revoked",
                details={
                    "operation_kind": "item_permission.revoke",
                    "user_id": str(user_id),
                    "workspace_id": str(workspace_id),
                    "artifact_id": str(artifact_id) if artifact_id else None,
                },
            )

        self._cache.invalidate_all()
        return True

    # -- Read: list (admin-gated, no cache) -------------------------------

    def list_permissions(
        self,
        ctx: AuthContext,
        *,
        user_id: UUID,
        workspace_id: UUID,
    ) -> list[ItemPermission]:
        """List all permission rules for ``(user_id, workspace_id)``.

        Admin-gated. Returns both artifact-scoped and workspace-wide rules,
        ordered by ``artifact_id`` (NULL last) then ``permission_level``.

        Raises:
            PermissionDeniedError: Caller lacks the ``admin`` role.
        """
        ServiceBase._assert_permission(ctx, "admin")
        ServiceBase._set_tenant_context(ctx)
        return list(
            ItemPermission.objects.filter(
                user_id=user_id, workspace_id=workspace_id
            ).order_by("artifact_id", "permission_level")
        )

    # -- Read: check (cached, no audit) -----------------------------------

    def check_permission(
        self,
        *,
        user_id: UUID,
        workspace_id: UUID,
        artifact_id: UUID | None,
    ) -> PermissionDecision:
        """Return the effective permission level for the given triple.

        Cached for 60 seconds in the calling thread's :class:`PermissionCache`.
        The resolution algorithm is:

        1. Artifact-scoped rule (non-None ``artifact_id``) wins if present.
        2. Workspace-wide rule (``artifact_id is None``) is the fallback.
        3. No rule at all → ``level="deny"`` (closed-world default).

        ``level="none"`` rules are explicit-deny overrides and always produce
        ``level="deny"``.

        The returned :class:`PermissionDecision` carries
        ``has_explicit_rule=False`` in case 3 only — that flag, not the
        ``reason`` text, tells a caller combining this layer with the RBAC
        matrix whether the item level actually has an opinion (issue #722).

        This method is read-only and does not audit. The caller is expected
        to have already cleared RBAC via
        :class:`AuthorizationService.decide_access`; both layers must pass.

        Raises:
            TenantContextNotSetError: If no tenant context is active and the
                cache is empty (lazy — only on the first miss that hits the DB).
        """
        # H-12: stamp the decision with the generation observed BEFORE the
        # lookup/DB read. Reading it at write time instead would let a
        # concurrent grant/revoke bump be recorded onto an entry computed
        # from pre-bump data, keeping a stale allow alive for another full
        # generation.
        decision_generation = current_generation()

        # 1. Cache lookup.
        cached = self._cache.get(
            user_id=user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
        )
        if cached is not None:
            return cached

        # 2. Evaluate the rule set in tenant scope. The default manager is
        # tenant-isolated, so an active TenantContext is required.
        artifact_rule = ItemPermission.objects.filter(
            user_id=user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
        ).first()
        if artifact_rule is not None:
            decision = self._decision_for_rule(
                artifact_rule, scope="artifact-scoped"
            )
        else:
            workspace_rule = ItemPermission.objects.filter(
                user_id=user_id,
                workspace_id=workspace_id,
                artifact__isnull=True,
            ).first()
            if workspace_rule is not None:
                decision = self._decision_for_rule(
                    workspace_rule, scope="workspace-wide"
                )
            else:
                decision = _DENY_DEFAULT

        # 3. Cache for 60s (TTL configured at construction), under the
        #    generation captured before the decision was computed (H-12).
        self._cache.set(
            user_id=user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            decision=decision,
            generation=decision_generation,
        )
        return decision

    def check_permissions_batch(
        self,
        *,
        user_id: UUID,
        workspace_id: UUID,
        artifact_ids: Sequence[UUID],
    ) -> dict[UUID, PermissionDecision]:
        """Resolve many artifact ids in one tenant-scoped query (PERF-006).

        The returned mapping has one entry per *distinct* id in ``artifact_ids``,
        computed with exactly the same precedence and cache semantics as
        :meth:`check_permission` (artifact-scoped rule wins, then the
        workspace-wide rule, then the closed-world deny). Decisions are read
        from and written back to the per-key :class:`PermissionCache`, so this
        path is behaviourally identical to calling ``check_permission`` once
        per id — but it costs ONE query instead of two per uncached id.

        One ``SELECT`` fetches every requested artifact-scoped rule plus the
        single workspace-wide fallback rule; the rows are then grouped in
        memory and resolved through :meth:`_decision_for_rule` /
        :data:`_DENY_DEFAULT`. The default manager keeps the query tenant-scoped
        (an active ``TenantContext`` is required, same as ``check_permission``).

        Args:
            user_id: Subject user (identical for every id).
            workspace_id: Workspace scope (identical for every id).
            artifact_ids: Concrete artifact ids to resolve. Duplicates are
                collapsed; an empty sequence yields an empty mapping and no
                query.

        Returns:
            Mapping ``artifact_id -> PermissionDecision`` for every distinct
            input id.
        """
        unique_ids = list(dict.fromkeys(artifact_ids))
        if not unique_ids:
            return {}

        decisions: dict[UUID, PermissionDecision] = {}
        unresolved: list[UUID] = []
        # H-12: same rule as check_permission — the generation is captured
        # before any lookup/DB read and stamped onto every entry written.
        decision_generation = current_generation()

        # 1. Serve per-key cache hits; collect misses for the single query.
        for artifact_id in unique_ids:
            cached = self._cache.get(
                user_id=user_id,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
            )
            if cached is not None:
                decisions[artifact_id] = cached
            else:
                unresolved.append(artifact_id)

        if unresolved:
            # 2. ONE tenant-scoped query: all artifact-scoped rules for the
            #    misses plus the workspace-wide fallback rule.
            rules = ItemPermission.objects.filter(
                user_id=user_id,
                workspace_id=workspace_id,
            ).filter(Q(artifact_id__in=unresolved) | Q(artifact__isnull=True))

            artifact_rules: dict[UUID, ItemPermission] = {}
            workspace_rule: ItemPermission | None = None
            for rule in rules:
                if rule.artifact_id is None:
                    workspace_rule = rule
                else:
                    artifact_rules[rule.artifact_id] = rule

            # 3. Resolve in memory with check_permission's exact precedence,
            #    then warm the per-key cache for subsequent checks.
            for artifact_id in unresolved:
                artifact_rule = artifact_rules.get(artifact_id)
                if artifact_rule is not None:
                    decision = self._decision_for_rule(
                        artifact_rule, scope="artifact-scoped"
                    )
                elif workspace_rule is not None:
                    decision = self._decision_for_rule(
                        workspace_rule, scope="workspace-wide"
                    )
                else:
                    decision = _DENY_DEFAULT
                decisions[artifact_id] = decision
                self._cache.set(
                    user_id=user_id,
                    workspace_id=workspace_id,
                    artifact_id=artifact_id,
                    decision=decision,
                    generation=decision_generation,
                )

        return decisions

    # -- Helpers ----------------------------------------------------------

    @staticmethod
    def _decision_for_rule(rule: ItemPermission, *, scope: str) -> PermissionDecision:
        """Map an :class:`ItemPermission` row to a :class:`PermissionDecision`.

        Always sets ``has_explicit_rule=True`` — a row was evaluated, so the
        item level is authoritative (it may only restrict further). The
        ``scope`` prefix in ``reason`` is descriptive text only; callers must
        not parse it.
        """
        if rule.permission_level == ITEM_PERMISSION_NONE:
            return PermissionDecision(
                level="deny",
                reason=f"{scope} rule grants 'none' (explicit deny)",
                has_explicit_rule=True,
            )
        return PermissionDecision(
            level=rule.permission_level,
            reason=f"{scope} rule grants {rule.permission_level!r}",
            has_explicit_rule=True,
        )


# -----------------------------------------------------------------------------
# Module exports
# -----------------------------------------------------------------------------


__all__ = [
    "NO_RULE_REASON",
    "ItemPermissionService",
    "PermissionDecision",
]
