"""
ARCH-L1-006 BaselineService — COMP-BL-003 BaselineStore.

leaf_id: COMP-BL-003
req_id:  REQ-L2-BL-002, REQ-L2-BL-005, REQ-L2-BL-006, REQ-L2-BL-007

Responsibilities:
  - Append-Only persistence of BaselineSnapshot + BaselineDeltaIndexEntry
  - Immutability enforcement at application layer (DB triggers are the second guard)
  - Atomic snapshot creation (all entries or nothing)
  - Retrieval and Listing with workspace-level tenant isolation
  - Versions-Lookup for VersionReconstructor (IF-BL-INT-004)

Internal Interfaces:
  IF-BL-INT-001: persist_delta_index(delta_index, metadata) -> baseline_id
  IF-BL-INT-002: load_delta_index(baseline_id) -> list[tuple[entity_id, version, type]]
  IF-BL-INT-004: lookup_item_version(baseline_id, item_id) -> version

Architecture:
  docs/se/L1/Gesamtsystem/L2/BaselineServiceSystem/Components/
  COMP-BL-003_BaselineStore/L3_COMP-BL-003_BaselineStore_Architecture.md
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from baseline.exceptions import (
    BaselineImmutableError,
    BaselineNotFoundError,
    DuplicateBaselineNameError,
    ItemNotInBaselineError,
)
from baseline.models import BaselineDeltaIndexEntry, BaselineSnapshot
from baseline.types import (
    BaselineDetail,
    BaselineMetadata,
    BaselineSummary,
    DeltaIndexTuple,
)


class BaselineStore:
    """COMP-BL-003: Append-Only Baseline persistence and retrieval.

    All write operations are guarded against UPDATE/DELETE at the application
    layer.  DB-level triggers (migration 0001_initial) provide the second layer
    of immutability enforcement (ADR-L3-BL003-01).

    Thread-safety: stateless; safe to share across requests.
    """

    # ------------------------------------------------------------------
    # IF-BL-INT-001: persist_delta_index
    # ------------------------------------------------------------------

    def persist_delta_index(
        self,
        delta_index: list[DeltaIndexTuple],
        metadata: BaselineMetadata,
        tenant_id: uuid.UUID,
        states: dict[str, dict] | None = None,
    ) -> uuid.UUID:
        """Persist a complete Baseline atomically.

        Creates BaselineSnapshot + all BaselineDeltaIndexEntry rows inside a
        single transaction.  Either all rows are committed or nothing is written
        (REQ-L2-BL-007, ADR-L3-BL003-02).

        Args:
            delta_index: Ordered list of (item_id, version, entity_type) tuples.
            metadata: Baseline header fields (name, scope, workspace_id, …).
            tenant_id: Active tenant primary key for row-level isolation.
            states: Optional ``{item_id: state_dict}`` full-state snapshots
                captured at creation time (REQ-L2-BL-012). Missing keys persist
                a null state (legacy-compatible).

        Returns:
            The UUID of the newly created BaselineSnapshot.

        Raises:
            DuplicateBaselineNameError: If name already exists in workspace.
        """
        from django.db import transaction

        states = states or {}

        created_at = metadata.created_at or datetime.now(tz=UTC)

        with transaction.atomic():
            # Check for duplicate name before INSERT to produce a clean error
            # message.  The UNIQUE constraint will catch concurrent races.
            if BaselineSnapshot.unscoped.filter(
                workspace_id=metadata.workspace_id,
                name=metadata.name,
                tenant_id=tenant_id,
            ).exists():
                raise DuplicateBaselineNameError()

            snapshot = BaselineSnapshot(
                workspace_id=metadata.workspace_id,
                scope=metadata.scope,
                name=metadata.name,
                description=metadata.description or "",
                created_by_ref=metadata.created_by,
                tenant_id=tenant_id,
                # BaselineSnapshot.created_at accepts an explicit value (H-190,
                # #2518) so callers can set a deterministic ts (useful for tests
                # and idempotent replays); omitting it defaults to "now".
                created_at=created_at,
            )
            snapshot.save()

            # Bulk-insert all delta entries in one SQL statement (performance)
            entries = [
                BaselineDeltaIndexEntry(
                    baseline=snapshot,
                    item_id=t.item_id,
                    version=t.version,
                    entity_type=t.entity_type,
                    state=states.get(t.item_id),
                )
                for t in delta_index
            ]
            BaselineDeltaIndexEntry.objects.bulk_create(entries)

        return snapshot.id

    # ------------------------------------------------------------------
    # IF-BL-INT-002: load_delta_index
    # ------------------------------------------------------------------

    def load_delta_index(
        self, baseline_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> list[tuple[str, int, str]]:
        """Load all delta entries for a baseline as (item_id, version, type) tuples.

        Used by DiffEngine (IF-BL-INT-002).

        Args:
            baseline_id: UUID of the target BaselineSnapshot.
            tenant_id: Active tenant UUID (row-level isolation — a baseline
                belonging to a different tenant is treated as not found,
                security fix: this lookup previously used the ``.unscoped``
                manager with no tenant filter at all).

        Returns:
            List of (item_id, version, entity_type) tuples.

        Raises:
            BaselineNotFoundError: If baseline_id does not exist for this tenant.
        """
        if not BaselineSnapshot.unscoped.filter(
            id=baseline_id, tenant_id=tenant_id
        ).exists():
            raise BaselineNotFoundError()

        # BaselineDeltaIndexEntry is a plain (non-tenant-scoped) model — the
        # snapshot existence check above, now tenant-filtered, is what makes
        # this safe: a foreign-tenant baseline_id never reaches this query.
        entries = BaselineDeltaIndexEntry.objects.filter(
            baseline_id=baseline_id
        ).values_list("item_id", "version", "entity_type")
        return list(entries)

    def load_states(
        self,
        baseline_id: uuid.UUID,
        tenant_id: uuid.UUID,
        item_ids: list[str] | None = None,
    ) -> dict[str, dict | None]:
        """Return ``{item_id: state}`` for a baseline (REQ-L2-BL-012).

        Used by DiffEngine to build field-level diffs. When ``item_ids`` is
        given, only those entries are loaded (single batched query); otherwise
        all entries of the baseline are returned. Legacy entries yield a
        ``None`` state.

        Args:
            baseline_id: UUID of the target baseline.
            tenant_id: Active tenant UUID (row-level isolation, see
                ``load_delta_index``'s docstring — this method previously did
                not even check baseline existence, let alone tenant, before
                querying entries).
            item_ids: Optional subset of item ids to restrict the query.

        Returns:
            Mapping from item_id to its stored state dict (or ``None``).
        """
        if not BaselineSnapshot.unscoped.filter(
            id=baseline_id, tenant_id=tenant_id
        ).exists():
            raise BaselineNotFoundError()

        qs = BaselineDeltaIndexEntry.objects.filter(baseline_id=baseline_id)
        if item_ids is not None:
            if not item_ids:
                return {}
            qs = qs.filter(item_id__in=item_ids)
        return {row[0]: row[1] for row in qs.values_list("item_id", "state")}

    # ------------------------------------------------------------------
    # IF-BL-INT-004: lookup_item_version (called by VersionReconstructor)
    # ------------------------------------------------------------------

    def lookup_item_version(
        self, baseline_id: uuid.UUID, item_id: str, tenant_id: uuid.UUID
    ) -> int:
        """Return the version number of item_id as recorded in the baseline.

        IF-BL-INT-004 (VersionReconstructor → BaselineStore).

        Args:
            baseline_id: UUID of the baseline to query.
            item_id: String identifier of the item.
            tenant_id: Active tenant UUID (row-level isolation, see
                ``load_delta_index``'s docstring). Also gates
                VersionReconstructor's own subsequent ``.unscoped`` entity
                lookups, which trust that item_id only reaches them after
                being proven to belong to the caller's own tenant's baseline.

        Returns:
            Recorded version integer.

        Raises:
            BaselineNotFoundError: If baseline_id does not exist for this tenant.
            ItemNotInBaselineError: If item_id is not part of this baseline.
        """
        if not BaselineSnapshot.unscoped.filter(
            id=baseline_id, tenant_id=tenant_id
        ).exists():
            raise BaselineNotFoundError()

        try:
            entry = BaselineDeltaIndexEntry.objects.get(
                baseline_id=baseline_id, item_id=item_id
            )
            return entry.version
        except BaselineDeltaIndexEntry.DoesNotExist:
            raise ItemNotInBaselineError()

    # ------------------------------------------------------------------
    # IF-BL-EXT-IN-001: get / list
    # ------------------------------------------------------------------

    def get(self, baseline_id: uuid.UUID, tenant_id: uuid.UUID) -> BaselineDetail:
        """Return the full Baseline record including all delta entries.

        REQ-L2-BL-006: get(baseline_id) → full snapshot.

        Args:
            baseline_id: UUID of the target baseline.
            tenant_id: Active tenant UUID (row-level isolation, see
                ``load_delta_index``'s docstring — security fix: this
                previously used ``.unscoped.get(id=baseline_id)`` with no
                tenant filter, so any authenticated user of any tenant could
                read another tenant's baseline metadata and full delta index/
                captured field state just by supplying its UUID).

        Returns:
            BaselineDetail with all DeltaIndexTuple entries populated.

        Raises:
            BaselineNotFoundError: If baseline_id does not exist for this tenant.
        """
        try:
            snapshot = BaselineSnapshot.unscoped.get(id=baseline_id, tenant_id=tenant_id)
        except BaselineSnapshot.DoesNotExist:
            raise BaselineNotFoundError()

        raw_entries = BaselineDeltaIndexEntry.objects.filter(
            baseline_id=baseline_id
        ).values_list("item_id", "version", "entity_type", "state")

        entries = [
            DeltaIndexTuple(
                item_id=r[0], version=r[1], entity_type=r[2], state=r[3]
            )
            for r in raw_entries
        ]

        return BaselineDetail(
            baseline_id=snapshot.id,
            workspace_id=snapshot.workspace_id,
            scope=snapshot.scope,
            name=snapshot.name,
            description=snapshot.description,
            created_at=snapshot.created_at,
            created_by=snapshot.created_by_ref,
            entries=entries,
            tags=self._tags_for([snapshot.id], tenant_id).get(snapshot.id, []),
        )

    def list(
        self,
        workspace_id: uuid.UUID,
        scope: str | None = None,
        tenant_id: uuid.UUID | None = None,
        tag: str | None = None,
    ) -> list[BaselineSummary]:
        """Return Baseline summaries for a workspace, sorted by created_at DESC.

        REQ-L2-BL-006: list(workspace_id) → all baselines sorted DESC.
        ADR-L3-BL003-03: No delta entries in listing (lazy loading).

        Args:
            workspace_id: Workspace to filter by.
            scope: Optional scope filter ("document" | "project" | "global").
            tenant_id: Optional tenant filter (uses unscoped manager).
            tag: Optional case-insensitive tag filter (F4.2). The join runs
                through the ``tags`` relation, i.e. through ``baseline`` — not
                through the denormalised ``workspace_id`` on the tag row alone.

        Returns:
            List of BaselineSummary ordered by created_at descending.
        """
        qs = BaselineSnapshot.unscoped.filter(workspace_id=workspace_id)
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        if scope is not None:
            qs = qs.filter(scope=scope)
        if tag is not None:
            # F4.2: case-insensitive, joined via the FK relation. ``distinct``
            # keeps a baseline listed once even if it carried the label in two
            # spellings (not possible today thanks to the CI unique
            # constraint, but the join must not depend on that).
            qs = qs.filter(tags__label__iexact=tag).distinct()
        # #1390/F2: newest first; ``created_at`` is not unique, so the primary
        # key is the tie-breaker that keeps this paginated listing stable.
        qs = qs.order_by("-created_at", "-id")

        snapshots = list(qs)
        tags_by_baseline = self._tags_for(
            [snapshot.id for snapshot in snapshots], tenant_id
        )

        return [
            BaselineSummary(
                baseline_id=s.id,
                workspace_id=s.workspace_id,
                scope=s.scope,
                name=s.name,
                description=s.description,
                created_at=s.created_at,
                created_by=s.created_by_ref,
                tags=tags_by_baseline.get(s.id, []),
            )
            for s in snapshots
        ]

    @staticmethod
    def _tags_for(
        baseline_ids: list[uuid.UUID], tenant_id: uuid.UUID | None
    ) -> dict[uuid.UUID, list[str]]:
        """Return ``{baseline_id: sorted labels}`` for *baseline_ids* (F4.2).

        One batched query — the list route must not turn into an N+1. Sorted
        case-insensitively so the REST/MCP payload is deterministic.
        """
        if not baseline_ids:
            return {}
        from baseline.models import BaselineTag

        qs = BaselineTag.unscoped.filter(baseline_id__in=baseline_ids)
        if tenant_id is not None:
            qs = qs.filter(tenant_id=tenant_id)
        grouped: dict[uuid.UUID, list[str]] = {}
        for baseline_id, label in qs.values_list("baseline_id", "label"):
            grouped.setdefault(baseline_id, []).append(label)
        return {
            baseline_id: sorted(labels, key=str.casefold)
            for baseline_id, labels in grouped.items()
        }

    # ------------------------------------------------------------------
    # Immutability guard — application layer
    # ------------------------------------------------------------------

    def update(self, *args, **kwargs) -> None:
        """Reject all update attempts.

        REQ-L2-BL-002: Baselines are immutable after creation.
        """
        raise BaselineImmutableError()

    def delete(self, *args, **kwargs) -> None:
        """Reject all delete attempts.

        REQ-L2-BL-002: Baselines are immutable after creation.
        """
        raise BaselineImmutableError()


# Module-level singleton — lazily initialized (BaselineStore is stateless)
_store: BaselineStore | None = None


def get_store() -> BaselineStore:
    """Return the module-level BaselineStore singleton (lazy init)."""
    global _store
    if _store is None:
        _store = BaselineStore()
    return _store


__all__ = [
    "BaselineStore",
    "get_store",
]
