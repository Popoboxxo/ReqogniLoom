"""
Tests for COMP-AS-005 TraceLinkService.

leaf_id : COMP-AS-005
req_id  : REQ-L2-AS-010 (TraceLink Orchestration)

Note (#625): ``create_trace_link`` resolves its endpoints through
``_resolve_artifact`` (returns the id *and* the already-loaded Artifact row)
rather than ``_resolve_artifact_id``, so the endpoint checks can reuse the row
instead of re-SELECTing it. Stubs below therefore patch ``_resolve_artifact``
and return ``(id, None)``; read paths still patch ``_resolve_artifact_id``.

Coverage:
  - create_trace_link: all 8 valid types accepted, invalid type raises ValidationError,
    SourceNotFoundError → NotFoundError, TargetNotFoundError → NotFoundError,
    cross-workspace message → ValidationError, audit entry produced
  - cascade_delete_trace_links: delegates to traceability.services, returns count
  - query_trace_links: delegates with direction and optional link_type filter
  - VALID_LINK_TYPES constant contains the 8 expected types
  - Tenant isolation: _set_tenant_context called
"""
from __future__ import annotations

import logging
import uuid
from unittest.mock import MagicMock, patch

import pytest

from application.base import AllocationConflictError, NotFoundError, ValidationError
from application.trace_link_service import (
    MANUAL_LINK_TYPES,
    VALID_LINK_TYPES,
    AgentSelfConfirmError,
    TraceLinkService,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_ctx(*, roles=("editor",), tenant_id=None, user_id=None):
    ctx = MagicMock()
    ctx.active_roles = roles
    ctx.tenant_id = tenant_id or uuid.uuid4()
    ctx.user_id = user_id or uuid.uuid4()
    ctx.has_role = lambda role: role in roles
    return ctx


SOURCE_ID = uuid.uuid4()
TARGET_ID = uuid.uuid4()


# ---------------------------------------------------------------------------
# VALID_LINK_TYPES
# ---------------------------------------------------------------------------


class TestValidLinkTypes:
    """REQ-L2-AS-010: the standard link types."""

    EXPECTED_TYPES = {
        "derives-from",
        "decomposes",  # UMSETZUNGSPLAN_SYSENG_2.0.md §1.4 — hardcoded decompose() output
        "refines",  # #950 — Requirement -> Requirement (weaker than derives-from)
        "allocated-to",  # REQ-L1-042 — absorbed the retired implements
        "verifies",
        "validates",  # #878 — TestCase -> StakeholderNeed
        "decides",  # REQ-L2-TE-020 (ADR -> ArchitectureElement)
        "mitigates",
        "satisfies",  # #950 — Requirement -> Goal, coverage-relevant validation edge
        "realizes",  # #950 — Requirement -> Goal (realization claim)
        "references",  # absorbed the retired documents/traces/uses-term
        "diagram-ref",  # Codeberg #353 Task 3 — reconciler-owned only, see traceability/types.py
    }

    def test_all_types_present(self):
        """VALID_LINK_TYPES contains the built-in link types.

        Membership, not equality: the catalog grows with the plan series.
        """
        assert self.EXPECTED_TYPES <= VALID_LINK_TYPES

    def test_types_is_frozenset(self):
        """VALID_LINK_TYPES is a frozenset (immutable)."""
        assert isinstance(VALID_LINK_TYPES, frozenset)


# ---------------------------------------------------------------------------
# create_trace_link
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCreateTraceLink:
    """REQ-L2-AS-010."""

    # Unrecognised link_type and the 'diagram-ref' manual-CRUD rejection are
    # no longer decided here: both are catalog verdicts now, raised after
    # endpoint resolution because they depend on the endpoints' workspace.
    # Their coverage moved to test_trace_link_catalog_validation.py
    # (test_a_retired_link_type_is_rejected /
    # test_diagram_ref_is_still_rejected_on_the_manual_path), which uses real
    # Artifact rows and a provisioned catalog instead of bare UUIDs.

    @pytest.mark.parametrize("link_type", sorted(MANUAL_LINK_TYPES))
    def test_all_valid_link_types_accepted(self, link_type):
        """Every manually-createable link type reaches the TraceabilityEngine.

        The catalog gate is stubbed out here on purpose: it needs real
        Artifact rows and these stubs hand it bare UUIDs. Its own coverage is
        test_trace_link_catalog_validation.py.
        """
        svc = TraceLinkService()
        ctx = _make_ctx()
        mock_result = MagicMock()
        mock_result.id = uuid.uuid4()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch(
                "application.trace_link_service.TraceLinkService._audit"
            ),
            # REQ-L1-044: allocated-to runs the I4 invariant hook (ORM-backed);
            # neutralized here, covered by TestAllocationInvariantHook below.
            patch.object(svc, "_check_allocation_invariant"),
            patch(
                "traceability.services.create_trace_link",
                return_value=mock_result,
            ) as mock_te_create,
        ):
            result = svc.create_trace_link(
                source_id=SOURCE_ID,
                target_id=TARGET_ID,
                link_type=link_type,
                ctx=ctx,
            )

        mock_te_create.assert_called_once_with(
            source_id=SOURCE_ID,
            target_id=TARGET_ID,
            link_type=link_type,
            created_by_id=ctx.user_id,
            # Q1.6: forwarded on every call, empty when the caller omits it.
            rationale="",
        )
        assert result is mock_result

    def test_source_not_found_remapped_to_not_found_error(self):
        """SourceNotFoundError from TraceabilityEngine → NotFoundError."""
        from traceability.services import SourceNotFoundError

        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch(
                "traceability.services.create_trace_link",
                side_effect=SourceNotFoundError("not found"),
            ),
        ):
            with pytest.raises(NotFoundError, match="Source entity"):
                svc.create_trace_link(
                    source_id=SOURCE_ID,
                    target_id=TARGET_ID,
                    link_type="verifies",
                    ctx=ctx,
                )

    def test_target_not_found_remapped_to_not_found_error(self):
        """TargetNotFoundError from TraceabilityEngine → NotFoundError."""
        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
        ):
            from traceability.services import TargetNotFoundError

            with patch(
                "traceability.services.create_trace_link",
                side_effect=TargetNotFoundError("not found"),
            ):
                with pytest.raises(NotFoundError, match="Target entity"):
                    svc.create_trace_link(
                        source_id=SOURCE_ID,
                        target_id=TARGET_ID,
                        link_type="verifies",
                        ctx=ctx,
                    )

    def test_cross_workspace_error_remapped_to_validation_error(self):
        """Exception with 'cross' in message → ValidationError."""
        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch(
                "traceability.services.create_trace_link",
                side_effect=Exception("cross-workspace link not permitted"),
            ),
        ):
            with pytest.raises(ValidationError, match="Cross-workspace"):
                svc.create_trace_link(
                    source_id=SOURCE_ID,
                    target_id=TARGET_ID,
                    link_type="verifies",
                    ctx=ctx,
                )

    def test_audit_called_on_create(self):
        """_audit is called with operation='create', entity_type='TraceLink'."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        mock_result = MagicMock()
        mock_result.id = uuid.uuid4()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch(
                "traceability.services.create_trace_link", return_value=mock_result
            ),
            patch.object(svc, "_audit") as mock_audit,
        ):
            svc.create_trace_link(
                source_id=SOURCE_ID,
                target_id=TARGET_ID,
                # Not 'allocated-to': that branch additionally calls
                # _check_allocation_invariant (REQ-L1-044 I4), which does a
                # real DB query this pure-mock unit test does not set up.
                link_type="derives-from",
                ctx=ctx,
            )

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["operation"] == "create"
        assert kw["entity_type"] == "TraceLink"

    def test_tenant_context_set_on_create(self):
        """_set_tenant_context is called before validation."""
        svc = TraceLinkService()
        ctx = _make_ctx(tenant_id=uuid.uuid4())

        with (
            patch(
                "application.trace_link_service.ServiceBase._set_tenant_context"
            ) as mock_stc,
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
        ):
            with pytest.raises(ValidationError):
                svc.create_trace_link(
                    source_id=SOURCE_ID,
                    target_id=TARGET_ID,
                    link_type="bad",
                    ctx=ctx,
                )

        mock_stc.assert_called_once_with(ctx)


# ---------------------------------------------------------------------------
# embedding write (after-commit dispatch) — dimension-mismatch guard (Task 12)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEmbeddingDimensionGuard:
    """Regression guard for the Task 12 fix: a vector whose width differs from
    ``TraceLink.embedding``'s column width must be skipped, not handed to a
    bare ``.update()`` that Postgres rejects with a ``DataError`` -- mirrors
    ``RequirementService``'s guard (see
    ``test_requirement_service.py::TestEmbeddingDimensionGuard`` and the
    Task 12 report).

    Real DB, real ``create_trace_link`` call, real column -- this file's other
    tests mock the DB (``_make_ctx``/``_resolve_artifact`` stubs), but that
    would hide the exact write-path this guard protects.

    #794: widths are derived from the column now. They used to be literals
    that encoded the broken default (384-dim provider vs ``vector(1536)``
    column), so this class asserted the default configuration wrote nothing.

    #1401: the write moved off the request path — ``create_trace_link`` now
    dispatches ``embed_rows_task`` after the commit, and the guard lives in the
    shared sink ``application.embedding_backfill.embed_rows``. These tests run
    the registered dispatch, so they stay end-to-end (same provider, same
    column, same skip-or-write decision).
    """

    def _create_link(self, monkeypatch, dimensions: int, captured):
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        # Patched at the source module because the embedding writer imports
        # these lazily, inside the method body.
        #
        # #2152 added the BATCH seam: the after-commit write is ``embed_rows``
        # → ``generate_embeddings``. Both are patched so the test cannot pass
        # while the two entry points disagree on the width.
        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embeddings",
            lambda texts: [[0.1] * dimensions for _ in texts],
        )
        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embedding",
            lambda text: [0.1] * dimensions,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            source = make_requirement(ws, title="Source requirement")
            target = make_requirement(ws, title="Target requirement")
            ctx = editor_ctx(tenant, ws)
            # #1401: the write path enqueues ``embed_rows_task`` after the
            # commit; the patch executes that dispatch, so the guard under test
            # still runs end-to-end (same provider, same column).
            with captured(execute=True):
                link = TraceLinkService().create_trace_link(
                    source_id=source.id,
                    target_id=target.id,
                    # Requirement -> Requirement, a pair the built-in catalog
                    # allows; the retired traces type no longer exists.
                    link_type="derives-from",
                    ctx=ctx,
                )
            link.refresh_from_db()
        return link

    def test_dimension_mismatch_is_skipped_not_written(
        self, monkeypatch, django_capture_on_commit_callbacks
    ):
        from persistence.models import TraceLink

        column_dimensions = TraceLink._meta.get_field("embedding").dimensions
        link = self._create_link(
            monkeypatch, column_dimensions + 8, django_capture_on_commit_callbacks
        )

        # (1) No exception propagated. (2) Mismatched vector never written.
        assert link.embedding is None
        # (3) The rest of the save completed: the TraceLink itself IS
        #     persisted (refresh_from_db() would raise otherwise), with its
        #     real data intact.
        assert link.link_type == "derives-from"

    def test_matching_dimension_is_written(
        self, monkeypatch, django_capture_on_commit_callbacks
    ):
        """#794: a provider-shaped vector must actually land in the column."""
        from persistence.models import TraceLink

        column_dimensions = TraceLink._meta.get_field("embedding").dimensions
        link = self._create_link(
            monkeypatch, column_dimensions, django_capture_on_commit_callbacks
        )

        assert link.embedding is not None
        assert len(link.embedding) == column_dimensions


# ---------------------------------------------------------------------------
# cascade_delete_trace_links
# ---------------------------------------------------------------------------


class TestCascadeDeleteTraceLinks:
    """ADR-L3-AS005-02: runs in caller TX; IF-AS-INT-001/004/005."""

    def test_returns_zero_when_no_links(self):
        """cascade_delete_trace_links returns 0 when no links found."""
        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch(
                "traceability.services.query",
                return_value=[],
            ),
            patch("traceability.types.Direction", create=True),
        ):
            count = svc.cascade_delete_trace_links(SOURCE_ID, ctx)

        assert count == 0

    def test_deletes_all_upstream_and_downstream_links(self):
        """cascade_delete_trace_links calls batch_delete with collected link IDs."""
        svc = TraceLinkService()
        ctx = _make_ctx()

        link_id_1 = uuid.uuid4()
        link_id_2 = uuid.uuid4()

        upstream_item = MagicMock()
        upstream_item.link_id = link_id_1

        downstream_item = MagicMock()
        downstream_item.link_id = link_id_2

        def mock_query(artifact_id, direction, transitive):
            if direction == "upstream":
                return [upstream_item]
            return [downstream_item]

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch("traceability.services.query", side_effect=mock_query),
            patch(
                "traceability.services.batch_delete_trace_links", return_value=2
            ) as mock_batch,
            patch("traceability.types.Direction", create=True),
        ):
            count = svc.cascade_delete_trace_links(SOURCE_ID, ctx)

        mock_batch.assert_called_once()
        call_args = mock_batch.call_args[0][0]
        assert link_id_1 in call_args
        assert link_id_2 in call_args
        assert count == 2

    def test_query_failure_is_not_reported_as_zero_deleted(self):
        """H-249: a failing graph query aborts instead of looking empty.

        ``query`` returns an empty list for an entity without links; it never
        raises for that. Swallowing every exception therefore turned a real
        failure (timeout, DB error) into a successful "0 deleted" run that left
        the links behind.
        """
        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch(
                "traceability.services.query",
                side_effect=RuntimeError("graph query timed out"),
            ),
            patch("traceability.services.batch_delete_trace_links") as mock_batch,
            patch("traceability.types.Direction", create=True),
            pytest.raises(RuntimeError, match="graph query timed out"),
        ):
            svc.cascade_delete_trace_links(SOURCE_ID, ctx)

        mock_batch.assert_not_called()


@pytest.mark.django_db
class TestDeleteTraceLink:
    """Codeberg #336: DELETE /api/v1/trace-links/{id}/ must actually delete
    the TraceLink identified by its own id (not treat it as an entity id)."""

    def test_deletes_link_via_manager(self):
        """delete_trace_link delegates to TraceLinkManager.delete(link_id)."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        link_id = uuid.uuid4()

        mock_manager = MagicMock()
        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch(
                "persistence.models.InlineAnchor"
            ) as mock_anchor_model,
            patch(
                "traceability.trace_link_manager.TraceLinkManager",
                return_value=mock_manager,
            ),
        ):
            mock_anchor_model.objects.filter.return_value.count.return_value = 0
            svc.delete_trace_link(link_id, ctx)

        mock_manager.delete.assert_called_once_with(link_id)

    def test_missing_link_raises_not_found_error(self):
        """TraceLink.DoesNotExist from the manager is remapped to NotFoundError."""
        from persistence.models import TraceLink

        svc = TraceLinkService()
        ctx = _make_ctx()
        link_id = uuid.uuid4()

        mock_manager = MagicMock()
        mock_manager.delete.side_effect = TraceLink.DoesNotExist()
        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch(
                "persistence.models.InlineAnchor"
            ) as mock_anchor_model,
            patch(
                "traceability.trace_link_manager.TraceLinkManager",
                return_value=mock_manager,
            ),
        ):
            mock_anchor_model.objects.filter.return_value.count.return_value = 0
            with pytest.raises(NotFoundError):
                svc.delete_trace_link(link_id, ctx)

    def test_tenant_context_set_before_delete(self):
        """_set_tenant_context runs before the manager delete call."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        link_id = uuid.uuid4()

        mock_manager = MagicMock()
        with (
            patch(
                "application.trace_link_service.ServiceBase._set_tenant_context"
            ) as mock_set_ctx,
            patch(
                "persistence.models.InlineAnchor"
            ) as mock_anchor_model,
            patch(
                "traceability.trace_link_manager.TraceLinkManager",
                return_value=mock_manager,
            ),
        ):
            mock_anchor_model.objects.filter.return_value.count.return_value = 0
            svc.delete_trace_link(link_id, ctx)

        mock_set_ctx.assert_called_once_with(ctx)

    def test_failed_snapshot_fails_closed_for_an_agent(self, caplog):
        """H-247: a failed endpoint snapshot must not silently skip Rule 0.

        The guard exists to stop an agent from erasing a proposal. When the
        snapshot lookup fails the proposal state is unknown, so the guard has
        to refuse (fail closed) instead of treating the link as confirmed, and
        the underlying failure must stay visible in the log.
        """
        svc = TraceLinkService()
        ctx = _make_ctx()
        ctx.actor_type = "agent"
        link_id = uuid.uuid4()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch(
                "persistence.models.TraceLink.objects.filter",
                side_effect=RuntimeError("snapshot unavailable"),
            ),
            caplog.at_level(logging.ERROR, logger="application.trace_link_service"),
            pytest.raises(
                AgentSelfConfirmError, match="proposal state could not be verified"
            ),
        ):
            svc.delete_trace_link(link_id, ctx)

        assert "snapshot unavailable" in caplog.text


# ---------------------------------------------------------------------------
# discard_proposed_link (M2 proposal lifecycle)
# ---------------------------------------------------------------------------


class TestDiscardProposedLink:
    """H-248: the discard is a normal delete and uses the normal delete path."""

    @pytest.mark.django_db
    def test_discard_routes_through_the_manager(self):
        """The delete goes through TraceLinkManager, not link.delete().

        The manager is where the graph advisory lock and the ADR-005 level
        recompute live; deleting the row directly bypassed both.
        """
        svc = TraceLinkService()
        ctx = _make_ctx()
        link_id = uuid.uuid4()
        link = MagicMock()
        link.id = link_id
        link.is_proposal = True
        mock_manager = MagicMock()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch("application.trace_link_service.TraceLinkService._audit"),
            patch("persistence.models.TraceLink.objects.filter") as mock_filter,
            patch(
                "traceability.trace_link_manager.TraceLinkManager",
                return_value=mock_manager,
            ),
        ):
            mock_filter.return_value.first.return_value = link
            svc.discard_proposed_link(link_id, ctx)

        mock_manager.delete.assert_called_once_with(link_id)
        link.delete.assert_not_called()


# ---------------------------------------------------------------------------
# query_trace_links
# ---------------------------------------------------------------------------


class TestQueryTraceLinks:
    """REQ-L2-AS-010."""

    def test_query_delegates_to_traceability_engine(self):
        """query_trace_links resolves entity_id and calls traceability.services.query."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        mock_results = [MagicMock(), MagicMock()]
        resolved_id = uuid.uuid4()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(
                svc, "_resolve_artifact_id", return_value=resolved_id
            ) as mock_resolve,
            patch(
                "traceability.services.query", return_value=mock_results
            ) as mock_query,
        ):
            result = svc.query_trace_links(
                entity_id=SOURCE_ID, direction="downstream", ctx=ctx
            )

        mock_resolve.assert_called_once_with(SOURCE_ID)
        mock_query.assert_called_once_with(
            artifact_id=resolved_id, direction="downstream"
        )
        assert result == mock_results

    def test_query_filters_by_link_type(self):
        """query_trace_links filters results by link_type when provided."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        resolved_id = uuid.uuid4()

        item_verifies = MagicMock()
        item_verifies.link_type = "verifies"
        item_decomposes = MagicMock()
        item_decomposes.link_type = "decomposes"

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(
                svc, "_resolve_artifact_id", return_value=resolved_id
            ) as mock_resolve,
            patch(
                "traceability.services.query",
                return_value=[item_verifies, item_decomposes],
            ) as mock_query,
        ):
            result = svc.query_trace_links(
                entity_id=SOURCE_ID,
                direction="downstream",
                link_type="verifies",
                ctx=ctx,
            )

        mock_resolve.assert_called_once_with(SOURCE_ID)
        mock_query.assert_called_once_with(
            artifact_id=resolved_id, direction="downstream"
        )
        assert result == [item_verifies]

    def test_query_without_ctx_skips_tenant_context(self):
        """query_trace_links can be called with ctx=None (no tenant propagation)."""
        svc = TraceLinkService()
        mock_results: list = []
        resolved_id = uuid.uuid4()

        with (
            patch.object(
                svc, "_resolve_artifact_id", return_value=resolved_id
            ) as mock_resolve,
            patch(
                "traceability.services.query", return_value=mock_results
            ) as mock_query,
        ):
            result = svc.query_trace_links(
                entity_id=SOURCE_ID, direction="upstream", ctx=None
            )

        mock_resolve.assert_called_once_with(SOURCE_ID)
        mock_query.assert_called_once_with(
            artifact_id=resolved_id, direction="upstream"
        )
        assert result == []


# ---------------------------------------------------------------------------
# _resolve_artifact_id (B-TR-002)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestResolveArtifactId:
    """B-TR-002: Requirement/ArchitectureElement IDs resolve to Artifact IDs."""

    def test_artifact_id_returned_unchanged(self):
        """An existing Artifact ID is returned as-is."""
        svc = TraceLinkService()
        artifact_id = uuid.uuid4()
        mock_artifact = MagicMock()

        with patch(
            "persistence.models.Artifact.objects.filter",
            return_value=MagicMock(first=MagicMock(return_value=mock_artifact)),
        ) as artifact_filter:
            result = svc._resolve_artifact_id(artifact_id)

        artifact_filter.assert_called_once_with(id=artifact_id)
        assert result == artifact_id

    def test_requirement_id_resolves_to_artifact_id(self):
        """A Requirement ID resolves to its backing Artifact ID."""
        svc = TraceLinkService()
        requirement_id = uuid.uuid4()
        artifact_id = uuid.uuid4()
        mock_req = MagicMock()
        mock_req.artifact_id = artifact_id

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_req)),
            ) as req_filter,
        ):
            result = svc._resolve_artifact_id(requirement_id)

        req_filter.assert_called_once_with(id=requirement_id)
        assert result == artifact_id

    def test_architecture_element_id_resolves_to_artifact_id(self):
        """An ArchitectureElement ID resolves to its backing Artifact ID."""
        svc = TraceLinkService()
        arch_id = uuid.uuid4()
        artifact_id = uuid.uuid4()
        mock_arch = MagicMock()
        mock_arch.artifact_id = artifact_id

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_arch)),
            ) as arch_filter,
        ):
            result = svc._resolve_artifact_id(arch_id)

        arch_filter.assert_called_once_with(id=arch_id)
        assert result == artifact_id

    def test_adr_id_resolves_to_artifact_id(self):
        """REQ-L2-TE-020: An ADR ID resolves to its backing Artifact ID."""
        svc = TraceLinkService()
        adr_id = uuid.uuid4()
        artifact_id = uuid.uuid4()
        mock_adr = MagicMock()
        mock_adr.artifact_id = artifact_id

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Adr.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_adr)),
            ) as adr_filter,
        ):
            result = svc._resolve_artifact_id(adr_id)

        adr_filter.assert_called_once_with(id=adr_id)
        assert result == artifact_id

    def test_goal_id_resolves_to_artifact_id(self):
        """fix #237: A Goal ID resolves to its backing Artifact ID.

        Previously Goal was missing from ``_resolve_artifact_id``'s
        resolution chain, so any Goal<->Requirement TraceLink raised
        NotFoundError("Entity ... not found") even though every Goal has
        its own dedicated Artifact row (GoalService.create_version).
        """
        svc = TraceLinkService()
        goal_id = uuid.uuid4()
        artifact_id = uuid.uuid4()
        mock_goal = MagicMock()
        mock_goal.artifact_id = artifact_id

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Adr.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Goal.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_goal)),
            ) as goal_filter,
        ):
            result = svc._resolve_artifact_id(goal_id)

        goal_filter.assert_called_once_with(id=goal_id)
        assert result == artifact_id

    def test_main_goal_id_resolves_to_artifact_id(self):
        """fix #237: A MainGoal ID resolves to its backing Artifact ID."""
        svc = TraceLinkService()
        main_goal_id = uuid.uuid4()
        artifact_id = uuid.uuid4()
        mock_main_goal = MagicMock()
        mock_main_goal.artifact_id = artifact_id

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Adr.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Goal.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.MainGoal.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_main_goal)),
            ) as main_goal_filter,
        ):
            result = svc._resolve_artifact_id(main_goal_id)

        main_goal_filter.assert_called_once_with(id=main_goal_id)
        assert result == artifact_id

    def test_unknown_id_raises_not_found_error(self):
        """An ID matching none of the tables raises NotFoundError."""
        svc = TraceLinkService()
        unknown_id = uuid.uuid4()

        with (
            patch(
                "persistence.models.Artifact.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Adr.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Goal.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.MainGoal.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            # fix #264: TestCase/StakeholderNeed joined the resolution chain.
            patch(
                "persistence.models.TestCase.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "persistence.models.StakeholderNeed.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            # fix #407: Risk/Issue joined the resolution chain.
            patch(
                "application.models.Risk.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            patch(
                "application.models.Issue.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
            # #1075: the chain now ends in the registry-driven fallback, which
            # probes the remaining subtypes through ``.exclude().values_list()``
            # — a shape the ``first=`` stubs above do not neutralise (a chained
            # call on a MagicMock yields another MagicMock, i.e. a *hit*). Stub
            # the fallback itself: this test is about the ten hand-maintained
            # probes finding nothing, and the fallback has its own coverage
            # (persistence/tests/test_artifact_backing_resolution_1075.py plus
            # rest_api/tests/test_icd_tracelink_endpoint_1075.py).
            patch(
                "persistence.artifact_backing.resolve_backing_artifact_id",
                return_value=None,
            ),
        ):
            with pytest.raises(NotFoundError, match="Entity"):
                svc._resolve_artifact_id(unknown_id)

    def test_create_trace_link_resolves_source_and_target(self):
        """create_trace_link passes resolved Artifact IDs to the engine."""
        svc = TraceLinkService()
        ctx = _make_ctx()
        source_artifact_id = uuid.uuid4()
        target_artifact_id = uuid.uuid4()
        mock_result = MagicMock()
        mock_result.id = uuid.uuid4()

        # #625: create_trace_link resolves through _resolve_artifact, which
        # returns (artifact_id, artifact_row_or_None).
        def _resolve_side_effect(entity_id):
            if entity_id == SOURCE_ID:
                return source_artifact_id, None
            if entity_id == TARGET_ID:
                return target_artifact_id, None
            return entity_id, None

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(
                svc, "_resolve_artifact", side_effect=_resolve_side_effect
            ) as mock_resolve,
            patch.object(svc, "_check_link_pair"),
            patch(
                "application.trace_link_service.TraceLinkService._audit"
            ),
            patch(
                "traceability.services.create_trace_link",
                return_value=mock_result,
            ) as mock_te_create,
        ):
            svc.create_trace_link(
                source_id=SOURCE_ID,
                target_id=TARGET_ID,
                link_type="verifies",
                ctx=ctx,
            )

        assert mock_resolve.call_count == 2
        mock_te_create.assert_called_once_with(
            source_id=source_artifact_id,
            target_id=target_artifact_id,
            link_type="verifies",
            created_by_id=ctx.user_id,
            rationale="",
        )


# ---------------------------------------------------------------------------
# Allocation invariant I4 hook (REQ-L1-044)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAllocationInvariantHook:
    """REQ-L1-044: create_trace_link routes allocated-to through I4."""

    def _create(self, svc, ctx, link_type):
        mock_result = MagicMock()
        mock_result.id = uuid.uuid4()
        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch("application.trace_link_service.TraceLinkService._audit"),
            patch.object(svc, "_check_allocation_invariant") as mock_check,
            patch(
                "traceability.services.create_trace_link",
                return_value=mock_result,
            ),
        ):
            svc.create_trace_link(
                source_id=SOURCE_ID,
                target_id=TARGET_ID,
                link_type=link_type,
                ctx=ctx,
            )
        return mock_check

    def test_allocated_to_link_runs_invariant_check(self):
        svc = TraceLinkService()
        mock_check = self._create(svc, _make_ctx(), "allocated-to")
        mock_check.assert_called_once_with(SOURCE_ID, TARGET_ID)

    def test_other_link_types_skip_invariant_check(self):
        svc = TraceLinkService()
        mock_check = self._create(svc, _make_ctx(), "verifies")
        mock_check.assert_not_called()

    def test_check_delegates_to_validator_for_element_pairs(self):
        """Both endpoints are ArchitectureElements → validate_allocation runs."""
        svc = TraceLinkService()
        source_el = MagicMock()
        target_el = MagicMock()
        qs = MagicMock()
        qs.select_related.return_value.filter.return_value.first.return_value = (
            source_el
        )
        qs.filter.return_value.first.return_value = target_el

        with (
            patch(
                "persistence.models.ArchitectureElement.objects",
                qs,
            ),
            patch(
                "application.validators.ArchitectureElementInvariantValidator"
                ".for_workspace"
            ) as mock_for_ws,
        ):
            svc._check_allocation_invariant(SOURCE_ID, TARGET_ID)

        mock_for_ws.assert_called_once_with(source_el.artifact.workspace_id)
        mock_for_ws.return_value.validate_allocation.assert_called_once_with(
            source_element=source_el, target_element=target_el
        )

    def test_check_skips_when_endpoint_is_not_an_element(self):
        """Requirement → ArchitectureElement allocations are unaffected."""
        svc = TraceLinkService()
        qs = MagicMock()
        qs.select_related.return_value.filter.return_value.first.return_value = None
        qs.filter.return_value.first.return_value = MagicMock()

        with (
            patch("persistence.models.ArchitectureElement.objects", qs),
            patch(
                "application.validators.ArchitectureElementInvariantValidator"
                ".for_workspace"
            ) as mock_for_ws,
        ):
            svc._check_allocation_invariant(SOURCE_ID, TARGET_ID)

        mock_for_ws.assert_not_called()

    def test_allocation_conflict_check_reads_tenant_from_ctx_not_thread_local(
        self,
    ):
        """Regression (#1670 P2): the N:1 pre-check must not need a request scope.

        ``_validate_new_trace_link`` used ``TraceLink.objects``, whose manager
        resolves the tenant from the thread-local ``TenantContext``. Any call
        that reached it without a request-scoped context — a Celery task, or
        this suite's ``_set_tenant_context`` patch — died with
        ``TenantContextNotSetError`` before the check could run, even though
        the caller's ``AuthContext`` already named the tenant. It now reads
        through ``TraceLink.unscoped`` narrowed by ``ctx.tenant_id``; this
        test runs with the thread-local context explicitly cleared and asserts
        both the tenant-scoped lookup and the conflict verdict.
        """
        from persistence.models import TraceLink
        from persistence.tenancy import TenantContext

        svc = TraceLinkService()
        ctx = _make_ctx()
        TenantContext.clear_tenant()
        assert not TenantContext.is_set()

        conflicting = MagicMock()
        conflicting.filter.return_value.exists.return_value = True
        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(svc, "_resolve_artifact", side_effect=lambda x: (x, None)),
            patch.object(svc, "_check_link_pair"),
            patch.object(svc, "_check_allocation_invariant"),
            patch.object(TraceLink, "unscoped", conflicting),
            patch.object(TraceLink, "objects") as scoped_manager,
        ):
            with pytest.raises(AllocationConflictError):
                svc.create_trace_link(
                    source_id=SOURCE_ID,
                    target_id=TARGET_ID,
                    link_type="allocated-to",
                    ctx=ctx,
                )

        conflicting.filter.assert_called_once_with(
            tenant_id=ctx.tenant_id,
            source_id=SOURCE_ID,
            link_type="allocated-to",
        )
        scoped_manager.filter.assert_not_called()


# ---------------------------------------------------------------------------
# propagate_suspect_status (SN-30)
# ---------------------------------------------------------------------------


class TestPropagateSuspectStatus:
    """SN-30 edge case; the rule dispatch itself lives in
    ``test_suspect_propagation.py`` (rewritten in Task 14: the engine is now
    one-hop and dispatches on each link type's ``suspect_rule``, so the old
    transitive-hull tests no longer described the contract).
    """

    def test_missing_source_is_a_no_op(self):
        """A source that resolves to nothing flags nothing and returns 0."""
        svc = TraceLinkService()
        ctx = _make_ctx()

        with (
            patch("application.trace_link_service.ServiceBase._set_tenant_context"),
            patch.object(
                svc, "_resolve_artifact_id", side_effect=NotFoundError("x")
            ),
        ):
            assert svc.propagate_suspect_status(SOURCE_ID, ctx) == 0


class TestFlagSuspectArtifactsRace:
    """H-250: report only the ids this call actually transitioned."""

    def test_a_row_flagged_by_another_transaction_is_not_reported(self):
        """The locked re-read, not the caller's candidate set, is the truth.

        ``theirs`` was flagged by a competing transaction between the first
        look and the UPDATE. ORing the input set into ``newly_flagged_ids``
        claimed it anyway, which stamped the wrong link and sent a false
        notification.
        """
        svc = TraceLinkService()
        ours, theirs = uuid.uuid4(), uuid.uuid4()

        model = MagicMock()
        locked_queryset = model.objects.select_for_update.return_value
        locked_queryset.filter.return_value.values_list.return_value = [ours]
        model.objects.filter.return_value.update.return_value = 1

        flagged, newly_flagged = svc._flag_suspect_artifacts({ours, theirs}, (model,))

        model.objects.select_for_update.assert_called_once()
        assert flagged == 1
        assert newly_flagged == {ours}


@pytest.fixture
def suspect_env(db):
    """Requirement --verifies--> TestCase in a provisioned workspace."""
    from auth_tenancy.context import AuthContext, AuthMethod
    from link_types.workspace_store import provision_workspace_link_types
    from persistence.models import (
        Artifact,
        Requirement,
        Tenant,
        TestCase,
        TraceLink,
        Workspace,
    )
    from persistence.tenancy import TenantContext

    tenant = Tenant.objects.create(name="suspect-atomic")
    TenantContext.set_tenant(tenant.id)
    workspace = Workspace.objects.create(tenant=tenant, name="ws")
    provision_workspace_link_types(workspace_id=workspace.id, tenant_id=tenant.id)

    source_artifact = Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="Requirement"
    )
    source = Requirement.objects.create(
        tenant=tenant,
        workspace=workspace,
        artifact=source_artifact,
        title="source",
        suspect=False,
    )
    target_artifact = Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="TestCase"
    )
    target = TestCase.objects.create(
        tenant=tenant, artifact=target_artifact, title="target", suspect=False
    )
    TraceLink.objects.create(
        tenant=tenant,
        source_id=target.artifact_id,
        target_id=source.artifact_id,
        link_type="verifies",
    )
    ctx = AuthContext(
        user_id=uuid.uuid4(),
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )
    try:
        yield {"source": source, "target": target, "ctx": ctx}
    finally:
        TenantContext.clear_tenant()


@pytest.mark.django_db
class TestPropagateSuspectStatusAtomicity:
    """H-251: flags, stamps and notifications share one transaction."""

    def test_a_stamp_failure_rolls_the_flags_back(self, suspect_env):
        """A failure after the flag write must not leave a half-propagated state."""
        svc = TraceLinkService()
        source, target, ctx = (
            suspect_env["source"],
            suspect_env["target"],
            suspect_env["ctx"],
        )

        with (
            patch.object(
                svc,
                "_stamp_suspect_provenance",
                side_effect=RuntimeError("stamp failed"),
            ),
            pytest.raises(RuntimeError, match="stamp failed"),
        ):
            svc.propagate_suspect_status(source.artifact_id, ctx)

        target.refresh_from_db()
        assert target.suspect is False


# ---------------------------------------------------------------------------
# T-A2-8 / PR-A21b — workspace scope + QR-S07 identity for similarity search
# ---------------------------------------------------------------------------


def _a21b_link(tenant, workspace, *, embedding):
    """A TraceLink whose two endpoints live in *workspace*."""
    from persistence.models import Artifact, TraceLink

    source = Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="requirement"
    )
    target = Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="requirement"
    )
    return TraceLink.objects.create(
        source=source,
        target=target,
        link_type="references",
        embedding=embedding,
    )


def _a21b_qdrant_port(client):
    from application.vector_port import QdrantVectorPort
    from memory.tests.qdrant_fakes import FakeQdrantModels
    from persistence.qdrant_config import resolve_qdrant_config

    return QdrantVectorPort(
        client=client,
        models_module=FakeQdrantModels,
        config=resolve_qdrant_config(
            base_url="http://qdrant.test", collection_prefix="reqlo"
        ),
    )


def _a21b_seed_link(client, tenant_id, workspace_id, link, *, dense):
    """Index *link* as a TraceLink point in the workspace alias."""
    from memory.tests.qdrant_fakes import FakeQdrantModels
    from persistence.qdrant_config import build_collection_alias

    client.upsert(
        collection_name=build_collection_alias(
            "reqlo", tenant_id, workspace_id=workspace_id, scope="workspace"
        ),
        points=[
            FakeQdrantModels.PointStruct(
                id=str(link.id),
                vector={
                    "dense": dense,
                    "bm25": FakeQdrantModels.Document(
                        text="trace link", model="qdrant/bm25"
                    ),
                },
                payload={
                    "entity_id": str(link.id),
                    "entity_type": "TraceLink",
                    "tenant_id": str(tenant_id),
                    "workspace_id": str(workspace_id),
                },
            )
        ],
    )


@pytest.mark.django_db(transaction=True)
class TestFindSimilarTraceLinksWorkspaceScope:
    """T-A2-8: the two legacy similarity sites now carry a workspace scope.

    Under Qdrant a scope is what makes a query addressable at all
    (``..._artifacts_live``); without one the call must degrade to pgvector
    instead of failing the request with a 503. Every Qdrant hit keeps going
    through the QR-S07 hydration gate, i.e. the caller identity is threaded
    through rather than the gate being re-opened.
    """

    def test_find_similar_trace_links_with_workspace_uses_qdrant(self, monkeypatch):
        from memory.tests.qdrant_fakes import FakeQdrantClient
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
        from persistence.qdrant_config import build_collection_alias
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_workspace,
        )

        dim = EMBEDDING_VECTOR_DIMENSIONS
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            query = _a21b_link(tenant, ws, embedding=[1.0] * dim)
            neighbour = _a21b_link(tenant, ws, embedding=[1.0] * dim)

            client = FakeQdrantClient()
            _a21b_seed_link(client, tenant.id, ws.id, neighbour, dense=[1.0] * dim)
            monkeypatch.setattr(
                "application.vector_port.get_vector_port",
                lambda: _a21b_qdrant_port(client),
            )

            results = TraceLinkService().find_similar_trace_links(
                query.id,
                editor_ctx(tenant, ws),
                limit=5,
                workspace_id=ws.id,
            )
            requests = [
                kwargs for method, kwargs in client.calls if method == "query_points"
            ]
            alias = build_collection_alias(
                "reqlo", tenant.id, workspace_id=ws.id, scope="workspace"
            )

        assert [row.id for row in results] == [neighbour.id]
        assert requests, "the Qdrant adapter must serve a scoped query"
        assert requests[0]["collection_name"] == alias

    def test_without_workspace_falls_back_not_raises(self, monkeypatch):
        """No scope -> pgvector with ``degraded_reason="no_workspace_scope"``."""
        from application.vector_port import get_similarity_vector_port
        from memory.tests.qdrant_fakes import FakeQdrantClient
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_workspace,
        )

        dim = EMBEDDING_VECTOR_DIMENSIONS
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            query = _a21b_link(tenant, ws, embedding=[1.0] * dim)
            neighbour = _a21b_link(tenant, ws, embedding=[1.0] * dim)

            client = FakeQdrantClient()
            _a21b_seed_link(client, tenant.id, ws.id, neighbour, dense=[1.0] * dim)
            monkeypatch.setattr(
                "application.vector_port.get_vector_port",
                lambda: _a21b_qdrant_port(client),
            )

            results = TraceLinkService().find_similar_trace_links(
                query.id, editor_ctx(tenant, ws), limit=5, workspace_id=None
            )
            fallback = get_similarity_vector_port(None)

        # The neighbour is served by pgvector: no exception, no 503.
        assert [row.id for row in results] == [neighbour.id]
        # ... and Qdrant was never asked for a scope it does not have.
        assert not [
            kwargs for method, kwargs in client.calls if method == "query_points"
        ]
        assert fallback.vector_backend == "pgvector"
        assert fallback.degraded is True
        assert fallback.degraded_reason == "no_workspace_scope"

    def test_find_similar_trace_links_hides_item_permission_none_hit(
        self, monkeypatch
    ):
        """QR-S07: the caller identity reaches the port's READ gate.

        Deleting the ``ctx=`` pass-through empties this result (fail-closed),
        so the surviving neighbour is what proves the identity is wired.
        """
        from auth_tenancy.models import ItemPermission
        from memory.tests.qdrant_fakes import FakeQdrantClient
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
        from persistence.tests.factories import (
            active_tenant,
            ctx_for_user,
            make_user,
            make_workspace,
        )

        dim = EMBEDDING_VECTOR_DIMENSIONS
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))

            query = _a21b_link(tenant, ws, embedding=[1.0] * dim)
            visible = _a21b_link(tenant, ws, embedding=[1.0] * dim)
            denied = _a21b_link(tenant, ws, embedding=[1.0] * dim)
            ItemPermission.objects.create(
                tenant=tenant,
                user=user,
                workspace=ws,
                artifact_id=denied.source_id,
                permission_level="none",
            )

            client = FakeQdrantClient()
            _a21b_seed_link(client, tenant.id, ws.id, visible, dense=[1.0] * dim)
            _a21b_seed_link(client, tenant.id, ws.id, denied, dense=[1.0] * dim)
            monkeypatch.setattr(
                "application.vector_port.get_vector_port",
                lambda: _a21b_qdrant_port(client),
            )

            results = TraceLinkService().find_similar_trace_links(
                query.id, ctx, limit=5, workspace_id=ws.id
            )

        assert [row.id for row in results] == [visible.id]


# ---------------------------------------------------------------------------
# P2.6 — allocation create/change/remove recomputes the derived tier
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAllocationRecomputesTier:
    """A P2.6 allocation is a tier input, not just a stored edge.

    Every write that creates, replaces or removes an ``allocated-to`` link must
    re-derive ``Requirement.tier_key``/``level``/``level_source`` through the
    canonical writer (``recompute_requirement_levels``). Before this, only
    ``deallocate`` recomputed; ``allocate`` and the generic create/delete paths
    left a requirement's tier stale.
    """

    def _env(self):
        from persistence.tests.factories import (
            active_tenant,
            ctx_for_user,
            make_user,
            make_workspace,
        )

        return active_tenant, ctx_for_user, make_user, make_workspace

    def test_allocate_create_change_and_deallocate_recompute(self):
        from application.architecture_service import ArchitectureService
        from application.requirement_service import RequirementService
        from persistence.models import Requirement, RequirementLevelSource

        active_tenant, ctx_for_user, make_user, make_workspace = self._env()
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=workspace, roles=("editor",))

            root = ArchitectureService().create_architecture_element(
                workspace_id=workspace.id, title="Root", ctx=ctx
            )
            leaf = ArchitectureService().create_architecture_element(
                workspace_id=workspace.id,
                title="Leaf",
                parent_id=root.id,
                ctx=ctx,
            )
            req = RequirementService().create_requirement(
                workspace_id=workspace.id, title="Allocated", ctx=ctx
            )
            svc = TraceLinkService()

            # Create: allocated to the root -> first rung.
            svc.allocate(
                requirement_id=req.id,
                architecture_element_id=root.id,
                ctx=ctx,
            )
            row = Requirement.unscoped.get(id=req.id)
            assert row.tier_key == "erste"
            assert row.level_source == RequirementLevelSource.DERIVED_ALLOCATION
            assert row.allocation_intent == "allocated"

            # Change: replaced by an allocation to the leaf -> last rung.
            svc.allocate(
                requirement_id=req.id,
                architecture_element_id=leaf.id,
                ctx=ctx,
            )
            row = Requirement.unscoped.get(id=req.id)
            assert row.tier_key == "letzte"
            assert row.level == 4
            assert row.level_source == RequirementLevelSource.DERIVED_ALLOCATION

            # Remove: back to the type fallback (root requirement, no edge).
            svc.deallocate(requirement_id=req.id, ctx=ctx)
            row = Requirement.unscoped.get(id=req.id)
            assert row.tier_key == "erste"
            assert row.level == 1
            assert row.level_source == RequirementLevelSource.DERIVED_TYPE
            assert row.allocation_intent == "unassigned"

    def test_generic_create_and_delete_recompute(self):
        from application.architecture_service import ArchitectureService
        from application.requirement_service import RequirementService
        from persistence.models import Requirement, RequirementLevelSource

        active_tenant, ctx_for_user, make_user, make_workspace = self._env()
        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=workspace, roles=("editor",))

            root = ArchitectureService().create_architecture_element(
                workspace_id=workspace.id, title="Root", ctx=ctx
            )
            leaf = ArchitectureService().create_architecture_element(
                workspace_id=workspace.id,
                title="Leaf",
                parent_id=root.id,
                ctx=ctx,
            )
            req = RequirementService().create_requirement(
                workspace_id=workspace.id, title="Generic", ctx=ctx
            )
            svc = TraceLinkService()

            # Generic create path (not allocate()) must also recompute.
            link = svc.create_trace_link(
                source_id=req.id,
                target_id=leaf.id,
                link_type="allocated-to",
                ctx=ctx,
            )
            row = Requirement.unscoped.get(id=req.id)
            assert row.tier_key == "letzte"
            assert row.level_source == RequirementLevelSource.DERIVED_ALLOCATION

            # Generic delete path must recompute back to the fallback.
            svc.delete_trace_link(link.id, ctx)
            row = Requirement.unscoped.get(id=req.id)
            assert row.tier_key == "erste"
            assert row.level_source == RequirementLevelSource.DERIVED_TYPE
