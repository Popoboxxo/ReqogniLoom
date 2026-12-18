"""
ARCH-L1-006 BaselineService — COMP-BL-001 DeltaIndexBuilder.

leaf_id: COMP-BL-001
req_id:  REQ-L2-BL-001, REQ-L2-BL-004, REQ-L2-BL-005, REQ-L2-BL-007
         REQ-L3-BL001-001, REQ-L3-BL001-002, REQ-L3-BL001-003, REQ-L3-BL001-004

Responsibilities:
  - Scope resolution: document | project | global (REQ-L2-BL-001)
  - PresetConfigEngine consultation before any DB work (ADR-L3-BL001-02)
  - Metadata validation: name not-empty, unique per workspace (REQ-L2-BL-005)
  - Delta-Index assembly from Artifact/Requirement versions (no payload)
  - Delegation to BaselineStore via IF-BL-INT-001

Architecture:
  docs/se/L1/Gesamtsystem/L2/BaselineServiceSystem/Components/
  COMP-BL-001_DeltaIndexBuilder/L3_COMP-BL-001_DeltaIndexBuilder_Architecture.md
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from baseline.exceptions import (
    DuplicateBaselineNameError,
    EmptyBaselineNameError,
    ScopeNotAllowedError,
)
from baseline.models import BaselineSnapshot
from baseline.types import BaselineMetadata, DeltaIndexTuple

logger = logging.getLogger(__name__)

# Valid scope values
VALID_SCOPES = frozenset({"document", "project", "global"})


class ScopeResolver:
    """Helper: resolves a scope specification to a list of DeltaIndexTuples.

    REQ-L3-BL001-001: only item_id + version, no payload (ADR-L3-BL001-01).

    Scope semantics (REQ-L2-BL-001):
      document — a single Artifact + all its descendants (recursive), their
                 requirements and all TraceLinks whose source is in scope.
      project  — all Artifacts in a Workspace.
      global   — all Artifacts across all Workspaces of the Tenant.
    """

    def resolve(
        self,
        scope: str,
        workspace_id: uuid.UUID,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID | None = None,
    ) -> list[DeltaIndexTuple]:
        """Return (item_id, version, entity_type) tuples for the given scope.

        Uses raw SQL to avoid payload-loading and to support recursive CTEs
        for the document scope (ADR-L3-BL001-01, REQ-L3-BL001-004).

        Args:
            scope: "document" | "project" | "global"
            workspace_id: Target workspace UUID.
            tenant_id: Active tenant UUID.
            document_id: Required for scope="document"; root artifact UUID.

        Returns:
            List of DeltaIndexTuple, one per artifact in scope.
        """
        if scope == "project":
            return self._resolve_project(workspace_id, tenant_id)
        elif scope == "global":
            return self._resolve_global(tenant_id)
        elif scope == "document":
            if document_id is None:
                raise ValueError("document_id is required for scope='document'")
            return self._resolve_document(document_id, workspace_id, tenant_id)
        else:
            raise ValueError(f"Unknown scope: {scope!r}")

    # ------------------------------------------------------------------
    # Internal resolvers
    # ------------------------------------------------------------------

    def _resolve_project(
        self, workspace_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> list[DeltaIndexTuple]:
        """All Artifacts in a workspace, with their current version."""
        from django.db import connection

        # M3 (Codeberg #353 final review): a Diagram's shadow Artifact
        # (artifact_type='Diagram') is an internal implementation detail of
        # the TraceabilityEngine link (diagram.traceability_connector
        # ._resolve_artifact_id), not a real domain artifact — it must not
        # appear as a synthetic, mostly-empty item in a project baseline.
        sql = """
            SELECT a.id::text, a.version
            FROM pl_artifact a
            WHERE a.workspace_id = %s
              AND a.tenant_id = %s
              AND a.artifact_type != 'Diagram'
            ORDER BY a.id
        """
        with connection.cursor() as cur:
            cur.execute(sql, [str(workspace_id), str(tenant_id)])
            rows = cur.fetchall()

        items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="item")
            for row in rows
        ]

        # REQ-L1-044 Semantic Glossary - include in project scope
        glossary_sql = """
            SELECT g.id::text, g.version
            FROM pl_glossary_term g
            WHERE g.workspace_id = %s
              AND g.tenant_id = %s
            ORDER BY g.id
        """
        with connection.cursor() as cur:
            cur.execute(glossary_sql, [str(workspace_id), str(tenant_id)])
            glossary_rows = cur.fetchall()

        glossary_items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="glossary_term")
            for row in glossary_rows
        ]
        items.extend(glossary_items)

        # REQ-155: TestRun/TestRunResult — include verification evidence in project scope
        test_run_sql = """
            SELECT tr.id::text, tr.version
            FROM pl_test_run tr
            WHERE tr.workspace_id = %s
              AND tr.tenant_id = %s
            ORDER BY tr.id
        """
        with connection.cursor() as cur:
            cur.execute(test_run_sql, [str(workspace_id), str(tenant_id)])
            test_run_rows = cur.fetchall()

        test_run_items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="test_run")
            for row in test_run_rows
        ]
        items.extend(test_run_items)

        if test_run_items:
            run_ids = [t.item_id for t in test_run_items]
            placeholders = ",".join(["%s"] * len(run_ids))
            test_result_sql = f"""
                SELECT trr.id::text, trr.version
                FROM pl_test_run_result trr
                WHERE trr.test_run_id::text IN ({placeholders})
                  AND trr.tenant_id = %s
                ORDER BY trr.id
            """
            params = run_ids + [str(tenant_id)]
            with connection.cursor() as cur:
                cur.execute(test_result_sql, params)
                test_result_rows = cur.fetchall()

            test_result_items = [
                DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="test_run_result")
                for row in test_result_rows
            ]
            items.extend(test_result_items)

        return items

    def _resolve_global(self, tenant_id: uuid.UUID) -> list[DeltaIndexTuple]:
        """All Artifacts across all workspaces of the tenant."""
        from django.db import connection

        # M3 (Codeberg #353 final review): same Diagram-shadow-Artifact
        # exclusion as _resolve_project above, applied to global scope.
        sql = """
            SELECT a.id::text, a.version
            FROM pl_artifact a
            WHERE a.tenant_id = %s
              AND a.artifact_type != 'Diagram'
            ORDER BY a.id
        """
        with connection.cursor() as cur:
            cur.execute(sql, [str(tenant_id)])
            rows = cur.fetchall()
        items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="item")
            for row in rows
        ]

        glossary_sql = """
            SELECT g.id::text, g.version
            FROM pl_glossary_term g
            WHERE g.tenant_id = %s
            ORDER BY g.id
        """
        with connection.cursor() as cur:
            cur.execute(glossary_sql, [str(tenant_id)])
            glossary_rows = cur.fetchall()

        glossary_items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="glossary_term")
            for row in glossary_rows
        ]
        items.extend(glossary_items)

        # REQ-155: TestRun/TestRunResult — include verification evidence in global scope
        test_run_sql = """
            SELECT tr.id::text, tr.version
            FROM pl_test_run tr
            WHERE tr.tenant_id = %s
            ORDER BY tr.id
        """
        with connection.cursor() as cur:
            cur.execute(test_run_sql, [str(tenant_id)])
            test_run_rows = cur.fetchall()

        test_run_items = [
            DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="test_run")
            for row in test_run_rows
        ]
        items.extend(test_run_items)

        if test_run_items:
            run_ids = [t.item_id for t in test_run_items]
            placeholders = ",".join(["%s"] * len(run_ids))
            test_result_sql = f"""
                SELECT trr.id::text, trr.version
                FROM pl_test_run_result trr
                WHERE trr.test_run_id::text IN ({placeholders})
                  AND trr.tenant_id = %s
                ORDER BY trr.id
            """
            params = run_ids + [str(tenant_id)]
            with connection.cursor() as cur:
                cur.execute(test_result_sql, params)
                test_result_rows = cur.fetchall()

            test_result_items = [
                DeltaIndexTuple(item_id=str(row[0]), version=int(row[1]), entity_type="test_run_result")
                for row in test_result_rows
            ]
            items.extend(test_result_items)

        return items

    def _resolve_document(
        self,
        document_id: uuid.UUID,
        workspace_id: uuid.UUID,
        tenant_id: uuid.UUID,
    ) -> list[DeltaIndexTuple]:
        """Artifact + all descendants (recursive CTE) + TraceLinks in scope.

        REQ-L2-BL-001: document scope includes A + all children + TraceLinks.

        Descendant resolution walks two edge sources (issue #42):
          - ``pl_artifact.parent_id`` — populated for artifact types that
            still use the legacy parent pointer.
          - ``derives-from`` / ``refines`` TraceLinks (source=child ->
            target=parent) — the hierarchy mechanism used by
            RequirementService/StakeholderNeedService/AdrService/... (see
            persistence/models.py Artifact.parent docstring). Without this
            branch, document-scope baselines for those artifact types only
            ever captured the root artifact.
        """
        from django.db import connection

        # Recursive CTE: collect the root artifact and all descendants,
        # expanding via parent_id AND via derives-from TraceLinks
        # (source is the child, target is the parent it derives from).
        # `refines` is deliberately not expanded: it is a live built-in, but
        # whether it is a hierarchy edge is an open decision (ADR candidate vi,
        # see traceability/audit/hierarchy.py).
        # Postgres allows at most one self-reference to the recursive table
        # per recursive CTE, so the two edge sources (parent_id, TraceLinks)
        # are first unioned into a plain (non-recursive) 'edges' CTE; the
        # recursive 'descendants' term then joins that single relation once.
        sql = """
            WITH RECURSIVE edges AS (
                SELECT a.id AS child_id, a.parent_id AS parent_id
                FROM pl_artifact a
                WHERE a.parent_id IS NOT NULL
                  AND a.tenant_id = %s
                UNION ALL
                SELECT tl.source_id AS child_id, tl.target_id AS parent_id
                FROM pl_tracelink tl
                WHERE tl.tenant_id = %s
                  AND tl.link_type = 'derives-from'
            ),
            descendants AS (
                SELECT a.id, a.version
                FROM pl_artifact a
                WHERE a.id = %s
                  AND a.workspace_id = %s
                  AND a.tenant_id = %s
                UNION
                SELECT a.id, a.version
                FROM pl_artifact a
                INNER JOIN edges e ON a.id = e.child_id
                INNER JOIN descendants d ON e.parent_id = d.id
                WHERE a.workspace_id = %s
                  AND a.tenant_id = %s
            )
            SELECT id::text, version FROM descendants
            ORDER BY id
        """
        with connection.cursor() as cur:
            cur.execute(
                sql,
                [
                    str(tenant_id),
                    str(tenant_id),
                    str(document_id),
                    str(workspace_id),
                    str(tenant_id),
                    # The recursive term must re-apply the workspace/tenant
                    # boundary: `edges` spans the whole tenant (H-39), so
                    # without it a link from another workspace of the same
                    # tenant pulls foreign artifacts into the document scope.
                    str(workspace_id),
                    str(tenant_id),
                ],
            )
            rows = cur.fetchall()

        items = [
            DeltaIndexTuple(
                item_id=str(row[0]), version=int(row[1]), entity_type="item"
            )
            for row in rows
        ]

        # Add TraceLinks whose source is within the document scope
        if items:
            item_ids = [t.item_id for t in items]
            placeholders = ",".join(["%s"] * len(item_ids))
            tl_sql = f"""
                SELECT tl.id::text, tl.version
                FROM pl_tracelink tl
                WHERE tl.source_id::text IN ({placeholders})
                  AND tl.tenant_id = %s
                ORDER BY tl.id
            """
            params = item_ids + [str(tenant_id)]
            with connection.cursor() as cur:
                cur.execute(tl_sql, params)
                tl_rows = cur.fetchall()

            trace_items = [
                DeltaIndexTuple(
                    item_id=str(row[0]),
                    version=int(row[1]),
                    entity_type="trace_link",
                )
                for row in tl_rows
            ]
            items.extend(trace_items)

        return items


class DeltaIndexBuilder:
    """COMP-BL-001: Orchestrates Baseline creation from scope to persistence.

    Implements IF-BL-EXT-IN-001 (build) with:
      1. Preset gate check (ADR-L3-BL001-02)
      2. Metadata validation (REQ-L2-BL-005)
      3. Scope resolution (REQ-L2-BL-001, REQ-L3-BL001-001)
      4. Delegation to BaselineStore (IF-BL-INT-001)
    """

    def __init__(
        self,
        store=None,
        scope_resolver: ScopeResolver | None = None,
    ) -> None:
        if store is None:
            from baseline.store import get_store
            store = get_store()
        self._store = store
        self._resolver = scope_resolver or ScopeResolver()

    def build(
        self,
        scope: str,
        workspace_id: uuid.UUID,
        name: str,
        tenant_id: uuid.UUID,
        description: str | None = None,
        created_by: str = "",
        document_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        """Build and persist a new Baseline.

        IF-BL-EXT-IN-001 (inbound from ApplicationService).

        Args:
            scope: "document" | "project" | "global"
            workspace_id: Target workspace UUID.
            name: Human-readable name, unique per workspace.
            tenant_id: Active tenant UUID.
            description: Optional description.
            created_by: Agent/user identifier string.
            document_id: Root artifact UUID; required for scope="document".

        Returns:
            UUID of the newly created BaselineSnapshot.

        Raises:
            ScopeNotAllowedError: If the workspace preset blocks the scope.
            EmptyBaselineNameError: If name is blank.
            DuplicateBaselineNameError: If name already exists in workspace.
        """
        # Step 1: Preset gate — fail fast before any DB work (ADR-L3-BL001-02)
        self._check_preset_gate(scope, str(workspace_id))

        # Step 2: Metadata validation (REQ-L3-BL001-003)
        self._validate_metadata(name, workspace_id, tenant_id)

        # Step 3: Scope resolution — returns (item_id, version) tuples, NO payload
        delta_index = self._resolver.resolve(
            scope=scope,
            workspace_id=workspace_id,
            tenant_id=tenant_id,
            document_id=document_id,
        )

        # Step 3b: Full-state capture (REQ-L2-BL-012) — batched, no N+1.
        # Failure here must not abort baseline creation: the delta index (the
        # authoritative record) is always persisted; state is an additive
        # enrichment. On error we fall back to null state (legacy behaviour).
        states = self._capture_states(delta_index, tenant_id)

        # Step 4: Persist atomically via BaselineStore (IF-BL-INT-001)
        metadata = BaselineMetadata(
            workspace_id=workspace_id,
            scope=scope,
            name=name,
            description=description,
            created_by=created_by,
            created_at=datetime.now(tz=UTC),
        )
        return self._store.persist_delta_index(
            delta_index=delta_index,
            metadata=metadata,
            tenant_id=tenant_id,
            states=states,
        )

    @staticmethod
    def _capture_states(delta_index, tenant_id):
        """Best-effort full-state capture (REQ-L2-BL-012).

        Returns an empty mapping on any failure so baseline creation stays
        robust — a missing state degrades to the legacy null-state behaviour.
        """
        try:
            from baseline.state_capture import capture_states

            return capture_states(delta_index, tenant_id)
        except Exception:  # pragma: no cover - defensive
            logger.warning(
                "Baseline state capture failed; persisting null state.",
                exc_info=True,
            )
            return {}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _check_preset_gate(self, scope: str, workspace_id: str) -> None:
        """Consult PresetConfigEngine to verify scope availability.

        REQ-L2-BL-004, REQ-L3-BL001-002, ADR-L3-BL001-02.

        Raises:
            ScopeNotAllowedError: If the workspace preset blocks the scope.
        """
        try:
            from presets.services import is_scope_allowed
            allowed = is_scope_allowed(workspace_id, scope)
            if not allowed:
                try:
                    from presets.services import get_preset
                    preset = get_preset(workspace_id).preset
                except Exception:  # noqa: BLE001 — only refines the error detail
                    preset = ""
                raise ScopeNotAllowedError(scope=scope, preset=preset)
        except ScopeNotAllowedError:
            raise
        except Exception:
            # Fail CLOSED (H-38): an unavailable preset engine must never
            # widen the allowed scopes. Previously any error (including a
            # workspace outside the active tenant) silently allowed the
            # scope, bypassing REQ-L2-BL-004. The original exception is
            # re-raised so the real cause stays diagnosable.
            logger.error(
                "Preset gate unavailable for scope %r (workspace %s); "
                "denying scope (fail closed).",
                scope,
                workspace_id,
                exc_info=True,
            )
            raise

    def _validate_metadata(
        self, name: str, workspace_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> None:
        """Validate name constraints before persisting.

        REQ-L2-BL-005, REQ-L3-BL001-003.

        Raises:
            EmptyBaselineNameError: If name is empty/whitespace.
            DuplicateBaselineNameError: If name exists in workspace.
        """
        if not name or not name.strip():
            raise EmptyBaselineNameError()

        # Duplicate check — BaselineStore will also enforce via DB constraint,
        # but checking here provides a cleaner error message.
        # BaselineSnapshot is imported at module level to allow test mocking.
        if BaselineSnapshot.unscoped.filter(
            workspace_id=workspace_id,
            name=name,
            tenant_id=tenant_id,
        ).exists():
            raise DuplicateBaselineNameError()


# Module-level singleton — lazily initialized
_builder: DeltaIndexBuilder | None = None


def get_builder() -> DeltaIndexBuilder:
    """Return the module-level DeltaIndexBuilder singleton (lazy init)."""
    global _builder
    if _builder is None:
        _builder = DeltaIndexBuilder()
    return _builder


__all__ = [
    "VALID_SCOPES",
    "DeltaIndexBuilder",
    "ScopeResolver",
    "get_builder",
]
