"""Per-workspace requirement tier ladder: value object + read/seed path (P2, V4/V5/B5).

This module is the *lower* half of the tier ladder. It owns the
:class:`TierLadder` value object, the default positions and the tenant-scoped
read (seed-on-first-read) path. It deliberately depends only on
``persistence`` so that :mod:`application.tier_compute` can resolve a ladder
without importing :mod:`application.tier_ladder_service`, which owns the
write/permission surface and calls back into ``tier_compute`` from
``_reindex_levels``. Keeping the read path here breaks that
``tier_compute <-> tier_ladder_service`` import cycle without touching any
call site: ``application.tier_ladder_service`` re-exports these names, so its
public import surface is unchanged.

The ladder is the ordered list of named positions a Requirement's tier can take.
``tier_key`` is the stable machine key written to ``Requirement.tier_key``;
``name`` is the editable ``{de, en}`` label, so renaming never touches data.
The integer alias ``Requirement.level`` is ``position + 1``.

The default ladder is the four positions ``erste``, ``dazwischen``,
``vorletzte`` (from the end = 1) and ``letzte`` (from the end = 0). It is seeded
lazily for a workspace that has none, so workspaces created after the migration
get the same ladder as the migrated ones.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from django.db import transaction

from persistence.errors import NotFoundError
from persistence.models import Workspace, WorkspaceTier, WorkspaceTierRule
from persistence.tenancy import TenantContext

#: ``(tier_key, name, rule, from_end)`` — the four default positions.
DEFAULT_TIERS: tuple[tuple[str, dict[str, str], str, int | None], ...] = (
    ("erste", {"de": "Erste", "en": "First"}, WorkspaceTierRule.FIRST, None),
    (
        "dazwischen",
        {"de": "Dazwischen", "en": "Middle"},
        WorkspaceTierRule.MIDDLE,
        None,
    ),
    (
        "vorletzte",
        {"de": "Vorletzte", "en": "Second to last"},
        WorkspaceTierRule.FROM_END,
        1,
    ),
    (
        "letzte",
        {"de": "Letzte", "en": "Last"},
        WorkspaceTierRule.FROM_END,
        0,
    ),
)


@dataclass(frozen=True)
class TierLadder:
    """Resolved ladder: ordered entries with a fast key -> position map."""

    entries: tuple[WorkspaceTier, ...]
    position_by_key: dict[str, int]

    def key_at(self, position: int) -> str | None:
        if 0 <= position < len(self.entries):
            return self.entries[position].tier_key
        return None

    def position_of(self, tier_key: str | None) -> int | None:
        if tier_key is None:
            return None
        return self.position_by_key.get(tier_key)

    def first_key(self) -> str | None:
        for entry in self.entries:
            if entry.rule == WorkspaceTierRule.FIRST:
                return entry.tier_key
        return None

    def middle_key(self) -> str | None:
        for entry in self.entries:
            if entry.rule == WorkspaceTierRule.MIDDLE:
                return entry.tier_key
        return None

    def from_end_key(self, height: int) -> str | None:
        for entry in self.entries:
            if entry.rule == WorkspaceTierRule.FROM_END and entry.from_end == height:
                return entry.tier_key
        return None

    def name_map(self) -> dict[str, str]:
        """Return ``{tier_key: display_name}`` for the whole ladder (P2).

        One dict per ladder read, so a caller can resolve a page of
        requirements without a query per row. The fallback chain is
        ``name['en']`` → ``name['de']`` → the ``tier_key`` itself — exactly
        the rule ``AllocationViewService`` applies, so both read surfaces show
        the same label for the same tier.
        """
        return {
            entry.tier_key: (entry.name or {}).get("en")
            or (entry.name or {}).get("de")
            or entry.tier_key
            for entry in self.entries
        }


def require_workspace(workspace_id: UUID) -> Workspace:
    """Return the workspace or raise the shared layer-0 ``NotFoundError``."""
    workspace = Workspace.unscoped.filter(id=workspace_id).first()
    if workspace is None:
        raise NotFoundError(f"Workspace {workspace_id} not found")
    return workspace


def ensure_default_tiers(workspace_id: UUID) -> None:
    """Seed the default ladder for a workspace that has no tier rows yet."""
    if WorkspaceTier.objects.filter(workspace_id=workspace_id).exists():
        return
    workspace = require_workspace(workspace_id)
    with transaction.atomic():
        for position, (tier_key, name, rule, from_end) in enumerate(DEFAULT_TIERS):
            WorkspaceTier.objects.get_or_create(
                workspace_id=workspace_id,
                tier_key=tier_key,
                defaults={
                    "tenant": workspace.tenant,
                    "name": name,
                    "position": position,
                    "rule": rule,
                    "from_end": from_end,
                },
            )


def resolve_ladder(workspace_id: UUID) -> TierLadder:
    """Return the workspace ladder, seeding the default if it is empty.

    Tenant-scoped read: the workspace's tenant is installed for the seed and
    the query, then the previous context is restored, so a caller that is
    already inside a tenant scope is left untouched.
    """
    try:
        previous_tenant = TenantContext.get_tenant()
    except Exception:  # noqa: BLE001 - no active tenant is the normal case
        previous_tenant = None
    workspace = require_workspace(workspace_id)
    TenantContext.set_tenant(workspace.tenant_id)
    try:
        ensure_default_tiers(workspace_id)
        entries = tuple(
            WorkspaceTier.objects.filter(workspace_id=workspace_id).order_by(
                "position", "id"
            )
        )
    finally:
        if previous_tenant is None:
            TenantContext.clear_tenant()
        else:
            TenantContext.set_tenant(previous_tenant)
    return TierLadder(
        entries=entries,
        position_by_key={entry.tier_key: entry.position for entry in entries},
    )
