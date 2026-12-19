"""
COMP-TE-001 TraceLinkManager — CRUD, validation, cycle detection, batch tests.

Covers:
  REQ-L2-TE-001: TraceLink CRUD with 8 link types
  REQ-L2-TE-002: Eager cycle detection for single links
  REQ-L2-TE-003: Atomic batch operations with Tarjan cycle check
  REQ-L2-TE-009: Referential integrity (CASCADE)
  REQ-L2-TE-010: Audit metadata
  REQ-L2-TE-011: Tenant isolation
"""
from __future__ import annotations

import uuid

import pytest

from persistence.models import Requirement, TraceLink
from traceability.exceptions import (
    ContradictoryHierarchyLinkError,
    CrossTenantLinkError,
    CycleDetectedError,
    InvalidLinkTypeError,
    SourceNotFoundError,
    TargetNotFoundError,
)
from traceability.tests.conftest import (
    active_tenant,
    make_artifact,
    make_requirement,
    make_trace_link,
)
from traceability.trace_link_manager import TraceLinkManager

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager() -> TraceLinkManager:
    return TraceLinkManager()


# ---------------------------------------------------------------------------
# REQ-L2-TE-001: TraceLink CRUD with 8 link types
# ---------------------------------------------------------------------------

class TestTraceLinkCRUD:
    """REQ-L2-TE-001: Basic CRUD with validation."""

    def test_create_valid_link(self, manager, tenant_a, workspace_a):
        """Create TraceLink with valid type returns persisted link with UUID."""
        with active_tenant(tenant_a):
            src_art, _ = make_requirement(tenant_a, workspace_a, "Req-A")
            tgt_art = make_artifact(tenant_a, workspace_a, "architecture_element")

            link = manager.create(
                source_id=src_art.id,
                target_id=tgt_art.id,
                link_type="allocated-to",
            )

        assert link.id is not None
        assert isinstance(link.id, uuid.UUID)
        assert link.link_type == "allocated-to"
        assert link.source_id == src_art.id
        assert link.target_id == tgt_art.id

    def test_create_all_8_link_types(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: All 8 link types are accepted."""
        valid_types = [
            "derives-from", "decomposes", "allocated-to", "verifies",
            "decides", "mitigates", "references", "diagram-ref",
        ]
        with active_tenant(tenant_a):
            for lt in valid_types:
                src = make_artifact(tenant_a, workspace_a, "requirement")
                tgt = make_artifact(tenant_a, workspace_a, "requirement")
                link = manager.create(
                    source_id=src.id,
                    target_id=tgt.id,
                    link_type=lt,
                )
                assert link.link_type == lt

    def test_create_invalid_link_type(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: Invalid link type raises InvalidLinkTypeError."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")

            with pytest.raises(InvalidLinkTypeError):
                manager.create(
                    source_id=src.id,
                    target_id=tgt.id,
                    link_type="invalid-type",
                )

    def test_create_missing_source(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: Missing source raises SourceNotFoundError."""
        with active_tenant(tenant_a):
            tgt = make_artifact(tenant_a, workspace_a, "requirement")

            with pytest.raises(SourceNotFoundError):
                manager.create(
                    source_id=uuid.uuid4(),
                    target_id=tgt.id,
                    link_type="allocated-to",
                )

    def test_create_missing_target(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: Missing target raises TargetNotFoundError."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")

            with pytest.raises(TargetNotFoundError):
                manager.create(
                    source_id=src.id,
                    target_id=uuid.uuid4(),
                    link_type="allocated-to",
                )

    def test_read_link(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: get() returns the TraceLink by ID."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to")

            retrieved = manager.get(link.id)
        assert retrieved.id == link.id

    def test_update_link_type(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001 / REQ-L2-TE-010: update changes link_type."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to")
            updated = manager.update(link.id, link_type="decomposes")
        assert updated.link_type == "decomposes"

    def test_delete_link(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-001: delete removes the TraceLink."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to")
            link_id = link.id
            manager.delete(link_id)

            with pytest.raises(TraceLink.DoesNotExist):
                manager.get(link_id)


# ---------------------------------------------------------------------------
# REQ-L2-TE-011: Tenant isolation
# ---------------------------------------------------------------------------

class TestTenantIsolation:
    """REQ-L2-TE-011: Cross-tenant links are rejected; queries are tenant-scoped."""

    def test_cross_tenant_link_rejected(
        self, manager, tenant_a, workspace_a, tenant_b, workspace_b_tenant_b
    ):
        """REQ-L2-TE-011: Cross-tenant link raises CrossTenantLinkError."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
        with active_tenant(tenant_b):
            tgt = make_artifact(tenant_b, workspace_b_tenant_b, "requirement")

        with active_tenant(tenant_a):
            with pytest.raises(CrossTenantLinkError):
                manager.create(src.id, tgt.id, "allocated-to")

    def test_tenant_b_cannot_read_tenant_a_link(
        self, manager, tenant_a, workspace_a, tenant_b
    ):
        """REQ-L2-TE-011: Tenant-B cannot retrieve Tenant-A links."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to")
            link_id = link.id

        with active_tenant(tenant_b):
            with pytest.raises(TraceLink.DoesNotExist):
                manager.get(link_id)

    def test_get_trace_links_scoped_to_tenant(
        self, manager, tenant_a, workspace_a, tenant_b
    ):
        """REQ-L2-TE-011: get_trace_links only returns active-tenant links."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            manager.create(src.id, tgt.id, "allocated-to")

        # tenant_b has no workspace / links — get_trace_links must return empty
        from persistence.models import Workspace
        with active_tenant(tenant_b):
            Workspace.objects.create(tenant=tenant_b, name="ws-isolation")
            links = manager.get_trace_links()
        assert links == []


# ---------------------------------------------------------------------------
# REQ-L2-TE-002: Eager cycle detection
# ---------------------------------------------------------------------------

class TestCycleDetection:
    """REQ-L2-TE-002: Eager DFS cycle detection for single links."""

    def test_direct_cycle_rejected(self, manager, tenant_a, workspace_a):
        """A -> B -> A must be rejected."""
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")

            manager.create(art_a.id, art_b.id, "decomposes")

            with pytest.raises(CycleDetectedError):
                manager.create(art_b.id, art_a.id, "decomposes")

    def test_indirect_cycle_rejected(self, manager, tenant_a, workspace_a):
        """A -> B -> C -> A must be rejected at the last step."""
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")
            art_c = make_artifact(tenant_a, workspace_a, "requirement")

            manager.create(art_a.id, art_b.id, "derives-from")
            manager.create(art_b.id, art_c.id, "derives-from")

            with pytest.raises(CycleDetectedError) as excinfo:
                manager.create(art_c.id, art_a.id, "derives-from")
            # #2460: the rejection names the chain that closes the cycle
            # (Artifact ids, the ones the link columns carry).
            assert excinfo.value.cycle_path is not None
            assert str(art_c.id) in excinfo.value.cycle_path
            assert str(art_a.id) in excinfo.value.cycle_path
            assert "Cycle detected in derives-from chain" in str(excinfo.value)

    def test_fan_out_no_cycle(self, manager, tenant_a, workspace_a):
        """A -> B, A -> C is not a cycle and must succeed.

        Uses ``references`` rather than ``allocated-to``: since P2 a partial
        unique index makes ALLOCATED_TO N:1 on the source artifact, so the
        second edge from A is structurally impossible and the test would trip
        the index instead of reaching cycle detection. The property under
        test — fan-out is not a cycle — is link-type agnostic.
        """
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")
            art_c = make_artifact(tenant_a, workspace_a, "requirement")

            link1 = manager.create(art_a.id, art_b.id, "references")
            link2 = manager.create(art_a.id, art_c.id, "references")

        assert link1 is not None
        assert link2 is not None

    def test_previous_links_survive_rejected_cycle(
        self, manager, tenant_a, workspace_a
    ):
        """REQ-L2-TE-002: Existing links are unchanged after cycle rejection."""
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")

            link = manager.create(art_a.id, art_b.id, "decomposes")

            with pytest.raises(CycleDetectedError):
                manager.create(art_b.id, art_a.id, "decomposes")

            # Original link must still exist
            retrieved = manager.get(link.id)
        assert retrieved.id == link.id


# ---------------------------------------------------------------------------
# H-233: update() is a graph mutation, not a bare field write
# ---------------------------------------------------------------------------

class TestUpdateGraphValidation:
    """H-233: retyping a link runs the same graph checks as create()."""

    @staticmethod
    def _make_requirement(tenant, workspace, title):
        """Requirement whose Artifact carries the canonical ``Requirement`` tag.

        ``conftest.make_requirement`` stamps the lowercase ``requirement``
        type, which the level derivation's seed filter does not match, so the
        recompute would silently no-op.
        """
        artifact = make_artifact(tenant, workspace, "Requirement")
        req = Requirement.objects.create(
            tenant=tenant, artifact=artifact, title=title
        )
        return artifact, req

    def test_update_link_type_rejects_cycle(self, manager, tenant_a, workspace_a):
        """Retyping A -> B must not close B -> A in the new type's graph."""
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")
            manager.create(art_b.id, art_a.id, "references")
            link = manager.create(art_a.id, art_b.id, "allocated-to")

            with pytest.raises(CycleDetectedError) as excinfo:
                manager.update(link.id, link_type="references")

            assert excinfo.value.cycle_path is not None
            link.refresh_from_db()
            assert link.link_type == "allocated-to"

    def test_update_away_from_hierarchy_recomputes_level(
        self, manager, tenant_a, workspace_a
    ):
        """A decomposes edge retyped to references stops making the child L2."""
        with active_tenant(tenant_a):
            parent_art, _ = self._make_requirement(tenant_a, workspace_a, "Parent")
            child_art, child_req = self._make_requirement(tenant_a, workspace_a, "Child")
            link = manager.create(parent_art.id, child_art.id, "decomposes")

            child_req.refresh_from_db()
            assert child_req.level == 2

            manager.update(link.id, link_type="references")

            child_req.refresh_from_db()
            assert child_req.level == 1

    def test_update_into_hierarchy_recomputes_level(
        self, manager, tenant_a, workspace_a
    ):
        """A references edge retyped to decomposes derives the child's level."""
        with active_tenant(tenant_a):
            parent_art, _ = self._make_requirement(tenant_a, workspace_a, "Parent")
            child_art, child_req = self._make_requirement(tenant_a, workspace_a, "Child")
            link = manager.create(parent_art.id, child_art.id, "references")

            child_req.refresh_from_db()
            assert child_req.level is None  # non-hierarchy writes derive nothing

            manager.update(link.id, link_type="decomposes")

            child_req.refresh_from_db()
            assert child_req.level == 2

    def test_update_to_hierarchy_rejects_union_contradiction(
        self, manager, tenant_a, workspace_a
    ):
        """A derives-from edge B-parent-of-A plus a new A-parent-of-B is rejected."""
        with active_tenant(tenant_a):
            art_a, _ = self._make_requirement(tenant_a, workspace_a, "A")
            art_b, _ = self._make_requirement(tenant_a, workspace_a, "B")
            # derives-from A -> B normalises to (parent=B, child=A)
            manager.create(art_a.id, art_b.id, "derives-from")
            link = manager.create(art_a.id, art_b.id, "references")

            with pytest.raises(ContradictoryHierarchyLinkError):
                manager.update(link.id, link_type="decomposes")

    def test_retyping_between_hierarchy_spellings_is_not_self_contradictory(
        self, manager, tenant_a, workspace_a
    ):
        """The edge under update is excluded from the union check.

        The same pair re-spelled derives-from -> decomposes flips the hierarchy
        direction; counting the old spelling as still-present would reject it.
        """
        with active_tenant(tenant_a):
            art_a, _ = self._make_requirement(tenant_a, workspace_a, "A")
            art_b, _ = self._make_requirement(tenant_a, workspace_a, "B")
            link = manager.create(art_a.id, art_b.id, "derives-from")

            updated = manager.update(link.id, link_type="decomposes")

        assert updated.link_type == "decomposes"


# ---------------------------------------------------------------------------
# REQ-L2-TE-003: Atomic batch operations
# ---------------------------------------------------------------------------

class TestBatchOperations:
    """REQ-L2-TE-003: Atomic batch with Tarjan cycle check."""

    def test_batch_create_all_valid(self, manager, tenant_a, workspace_a):
        """Batch of valid links → all persisted atomically."""
        with active_tenant(tenant_a):
            arts = [make_artifact(tenant_a, workspace_a, "requirement") for _ in range(5)]
            items = [
                {"source_id": arts[i].id, "target_id": arts[i + 1].id, "link_type": "allocated-to"}
                for i in range(4)
            ]
            created = manager.batch_create(items)

        assert len(created) == 4
        with active_tenant(tenant_a):
            assert TraceLink.objects.count() == 4

    def test_batch_create_with_invalid_link_type_rolls_back(
        self, manager, tenant_a, workspace_a
    ):
        """Batch with invalid link_type → all rolled back."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            items = [
                {"source_id": src.id, "target_id": tgt.id, "link_type": "allocated-to"},
                {"source_id": tgt.id, "target_id": src.id, "link_type": "NOT-VALID"},
            ]
            with pytest.raises(InvalidLinkTypeError):
                manager.batch_create(items)

            assert TraceLink.objects.count() == 0

    def test_batch_create_cycle_triggers_full_rollback(
        self, manager, tenant_a, workspace_a
    ):
        """REQ-L2-TE-003: Batch that closes a cycle → full rollback with path."""
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")
            art_c = make_artifact(tenant_a, workspace_a, "requirement")

            items = [
                {"source_id": art_a.id, "target_id": art_b.id, "link_type": "decomposes"},
                {"source_id": art_b.id, "target_id": art_c.id, "link_type": "decomposes"},
                {"source_id": art_c.id, "target_id": art_a.id, "link_type": "decomposes"},
            ]
            with pytest.raises(CycleDetectedError) as exc_info:
                manager.batch_create(items)

            # cycle_path must be set for batch errors (REQ-L2-TE-003)
            assert exc_info.value.cycle_path is not None
            assert TraceLink.objects.count() == 0

    def test_batch_create_cycle_check_is_scoped_per_link_type(
        self, manager, tenant_a, workspace_a
    ):
        """H-234: `A decomposes B` + `B derives-from A` is one hierarchy fact.

        Merged into a single graph the two edges read as B -> A -> B; per link
        type they are two independent DAGs (and the normalised union is the
        single edge A-parent-of-B), exactly what create() already accepts.
        """
        with active_tenant(tenant_a):
            art_a = make_artifact(tenant_a, workspace_a, "requirement")
            art_b = make_artifact(tenant_a, workspace_a, "requirement")
            manager.create(art_a.id, art_b.id, "decomposes")

            created = manager.batch_create(
                [
                    {
                        "source_id": art_b.id,
                        "target_id": art_a.id,
                        "link_type": "derives-from",
                    }
                ]
            )

        assert len(created) == 1

    def test_batch_delete_atomic(self, manager, tenant_a, workspace_a):
        """Batch delete removes all listed links atomically."""
        with active_tenant(tenant_a):
            arts = [make_artifact(tenant_a, workspace_a, "requirement") for _ in range(3)]
            links = [
                make_trace_link(arts[i], arts[i + 1], tenant_a)
                for i in range(2)
            ]
            link_ids = [l.id for l in links]

            count = manager.batch_delete(link_ids)

        assert count == 2
        with active_tenant(tenant_a):
            assert TraceLink.objects.count() == 0

    def test_batch_delete_loads_links_in_one_query(
        self, manager, tenant_a, workspace_a
    ):
        """AUD-012: ONE SELECT of TraceLink for the whole batch.

        ``allocated-to`` is not a hierarchy link type, so no level
        recomputation hides extra reads in the count.
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with active_tenant(tenant_a):
            arts = [make_artifact(tenant_a, workspace_a, "requirement") for _ in range(4)]
            links = [
                make_trace_link(arts[i], arts[i + 1], tenant_a)
                for i in range(3)
            ]
            link_ids = [link.id for link in links]

            with CaptureQueriesContext(connection) as captured:
                count = manager.batch_delete(link_ids)

        assert count == 3
        trace_link_selects = [
            query["sql"]
            for query in captured.captured_queries
            if query["sql"].lstrip().upper().startswith("SELECT")
            and "pl_tracelink" in query["sql"]
        ]
        assert len(trace_link_selects) == 1, trace_link_selects

    def test_batch_delete_missing_id_raises_and_rolls_back(
        self, manager, tenant_a, workspace_a
    ):
        """A missing id still raises ``DoesNotExist`` and undoes the batch."""
        with active_tenant(tenant_a):
            arts = [make_artifact(tenant_a, workspace_a, "requirement") for _ in range(2)]
            link = make_trace_link(arts[0], arts[1], tenant_a)

            with pytest.raises(TraceLink.DoesNotExist):
                manager.batch_delete([link.id, uuid.uuid4()])

            assert TraceLink.objects.filter(id=link.id).exists()


# ---------------------------------------------------------------------------
# REQ-L2-TE-009: Referential integrity (CASCADE)
# ---------------------------------------------------------------------------

class TestReferentialIntegrity:
    """REQ-L2-TE-009: Deleting an artifact cascades to its TraceLinks."""

    def test_delete_source_artifact_cascades(
        self, manager, tenant_a, workspace_a
    ):
        """REQ-L2-TE-009: Deleting source artifact removes TraceLink."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            manager.create(src.id, tgt.id, "allocated-to")

            # Delete source artifact — CASCADE must remove the link
            src.delete()

            assert TraceLink.objects.count() == 0

    def test_delete_target_artifact_cascades(
        self, manager, tenant_a, workspace_a
    ):
        """REQ-L2-TE-009: Deleting target artifact removes TraceLink."""
        with active_tenant(tenant_a):
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            manager.create(src.id, tgt.id, "allocated-to")

            tgt.delete()

            assert TraceLink.objects.count() == 0


# ---------------------------------------------------------------------------
# REQ-L2-TE-010: Audit metadata
# ---------------------------------------------------------------------------

class TestAuditMetadata:
    """REQ-L2-TE-010: created_by, modified_by captured on write."""

    def test_created_by_captured(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-010: created_by is set when provided."""
        from persistence.models import User
        with active_tenant(tenant_a):
            user = User.objects.create(
                username="actor-te", email="actor@te.test", tenant=tenant_a
            )
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to", created_by_id=user.id)

        assert link.created_by_id == user.id
        assert link.created_at is not None

    def test_modified_by_updated_on_update(self, manager, tenant_a, workspace_a):
        """REQ-L2-TE-010: modified_by is updated; created fields are unchanged."""
        from persistence.models import User
        with active_tenant(tenant_a):
            user = User.objects.create(
                username="actor-te2", email="actor2@te.test", tenant=tenant_a
            )
            src = make_artifact(tenant_a, workspace_a, "requirement")
            tgt = make_artifact(tenant_a, workspace_a, "requirement")
            link = manager.create(src.id, tgt.id, "allocated-to", created_by_id=user.id)

            updated = manager.update(link.id, link_type="decomposes", modified_by_id=user.id)

        assert updated.modified_by_id == user.id
        assert updated.created_by_id == user.id  # unchanged
