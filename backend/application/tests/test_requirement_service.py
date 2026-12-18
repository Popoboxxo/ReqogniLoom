"""
Tests for COMP-AS-002 RequirementService.

leaf_id : COMP-AS-002
req_id  : REQ-L2-AS-003 (Requirement CRUD), REQ-L2-AS-013 (LLM Orchestration),
          REQ-L2-AS-024 (Decomposition), REQ-L2-AS-019 (Audit per write)

Coverage:
  - create_requirement: success, viewer denied, tenant not found, workspace not found,
                        audit entry produced
  - update_requirement: success, change_reason policy enforcement, not found
  - delete_requirement: soft-delete (lifecycle_status='deleted', REQ-006), not found
  - get_requirement / list_requirements: basic delegation
  - decompose: manual children persisted; LLM path raises LlmNotConfiguredError;
               always creates LinkType.DECOMPOSES TraceLinks, regardless of
               Workspace.decomposition_link_type (UMSETZUNGSPLAN_SYSENG_2.0.md §1.4)
  - Tenant isolation: _set_tenant_context called on every write
"""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from application.base import (
    LlmNotConfiguredError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from application.requirement_service import (
    DecompositionResultDTO,
    RequirementDTO,
    RequirementService,
    detect_non_atomic_terms,
)
from traceability.types import LinkType

pytestmark = pytest.mark.django_db


class TestDetectNonAtomicTerms:
    """#45 (IEEE 29148 §5.2.4): 'and'/'or' conjunctions hint a bundled title."""

    def test_atomic_title_returns_empty_list(self):
        assert detect_non_atomic_terms("The system shall log in a user") == []

    def test_and_conjunction_is_detected(self):
        assert detect_non_atomic_terms(
            "System shall handle login and logout"
        ) == ["and"]

    def test_or_conjunction_is_detected(self):
        assert detect_non_atomic_terms(
            "System shall accept a username or an email"
        ) == ["or"]

    def test_both_conjunctions_are_deduplicated_and_sorted(self):
        assert detect_non_atomic_terms(
            "Handle login and logout and password reset or profile management"
        ) == ["and", "or"]

    def test_substring_matches_do_not_false_positive(self):
        # "and"/"or" inside other words must not trigger (word-boundary match).
        assert detect_non_atomic_terms("Support Android and Norway timezones") == ["and"]

    def test_empty_title_returns_empty_list(self):
        assert detect_non_atomic_terms("") == []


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


WS_ID = uuid.uuid4()
REQ_ID = uuid.uuid4()
TENANT_ID = uuid.uuid4()


def _make_requirement(**kwargs):
    """Return a MagicMock shaped like a Requirement ORM instance."""
    req = MagicMock()
    req.id = kwargs.get("id", REQ_ID)
    req.title = kwargs.get("title", "Sample Requirement")
    req.description = kwargs.get("description", "")
    req.category = kwargs.get("category", "Functional")
    req.status = kwargs.get("status", "draft")
    req.version = kwargs.get("version", 1)
    # P1-9 / ADR-005: must be a real value, not an auto-created MagicMock
    # attribute. ``level`` is a derived, nullable column; a bare MagicMock would
    # answer every comparison with a truthy mock instead of NULL, so the fake
    # has to model "not set" the way the real column does. ``decompose()`` no
    # longer reads it (ADR-005 derives the level from the hierarchy in
    # ``create_requirement``), but ``_dto_from_orm``-style helpers and the
    # serializer representation still surface it.
    req.level = kwargs.get("level", None)
    artifact = MagicMock()
    artifact.id = uuid.uuid4()
    artifact.workspace_id = kwargs.get("workspace_id", WS_ID)
    req.artifact = artifact
    req.artifact_id = artifact.id
    return req


# ---------------------------------------------------------------------------
# create_requirement
# ---------------------------------------------------------------------------


class TestCreateRequirement:
    """REQ-L2-AS-003, REQ-L2-AS-019."""

    def test_viewer_cannot_create(self):
        """PermissionDeniedError for viewer context."""
        svc = RequirementService()
        ctx = _make_ctx(roles=("viewer",))

        with patch("application.requirement_service.ServiceBase._set_tenant_context"):
            with pytest.raises(PermissionDeniedError):
                svc.create_requirement(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_tenant_not_found_raises(self):
        """NotFoundError when tenant does not exist."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Tenant",
                **{"objects.filter.return_value.first.return_value": None},
            ),
        ):
            with pytest.raises(NotFoundError, match="Tenant"):
                svc.create_requirement(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_workspace_not_found_raises(self):
        """NotFoundError when workspace does not exist."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Tenant",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.requirement_service.Workspace",
                **{"objects.filter.return_value.first.return_value": None},
            ),
        ):
            with pytest.raises(NotFoundError, match="Workspace"):
                svc.create_requirement(workspace_id=WS_ID, title="T", ctx=ctx)

    def test_create_success_returns_requirement(self):
        """create_requirement persists the Requirement and emits REQUIREMENT_CREATED."""
        from application.models import DomainEventOutbox
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            svc = RequirementService()

            with patch.object(svc, "_emit_event") as mock_emit:
                created = svc.create_requirement(
                    workspace_id=ws.id,
                    title="Persisted Requirement",
                    description="body",
                    ctx=ctx,
                )
                event = mock_emit.call_args.args[0]

                # "  persisted requirement  " normalises to the same title —
                # the create is non-blocking and carries a duplicate warning.
                duplicate = svc.create_requirement(
                    workspace_id=ws.id,
                    title="  persisted requirement  ",
                    ctx=ctx,
                )

            created.refresh_from_db()

            assert created.title == "Persisted Requirement"
            assert created.description == "body"
            assert created.workspace_id == ws.id
            assert created.artifact.workspace_id == ws.id
            assert created.artifact.artifact_type == "Requirement"
            assert created.level == 1

            assert event.event_type == DomainEventOutbox.EventType.REQUIREMENT_CREATED
            assert event.entity_id == created.id
            assert event.workspace_id == ws.id
            assert event.payload["title"] == "Persisted Requirement"
            assert event.payload["artifact_id"] == str(created.artifact_id)

            assert duplicate.id != created.id
            assert duplicate.duplicate_title_warning

    def test_audit_entry_on_create(self):
        """_audit is called with operation='create' on successful create."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()
        mock_artifact = MagicMock()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Tenant",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.requirement_service.Workspace",
                **{"objects.filter.return_value.first.return_value": MagicMock()},
            ),
            patch(
                "application.requirement_service.Artifact.objects.create",
                return_value=mock_artifact,
            ),
            patch(
                "application.requirement_service.Requirement.objects.create",
                return_value=mock_req,
            ),
            # Issue #1178: see ``test_create_success_returns_requirement`` above
            # — the duplicate-title lookup is stubbed because this unit test has
            # no tenant context active.
            patch.object(svc, "_duplicate_title_warning", return_value=None),
            patch.object(svc, "_audit") as mock_audit,
            patch.object(svc, "_emit_event"),
        ):
            svc.create_requirement(workspace_id=WS_ID, title="T", ctx=ctx)

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["operation"] == "create"
        assert kw["entity_type"] == "Requirement"

    def test_tenant_context_set_on_create(self):
        """_set_tenant_context is called with the AuthContext on create."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch(
                "application.requirement_service.ServiceBase._set_tenant_context"
            ) as mock_stc,
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Tenant",
                **{"objects.filter.return_value.first.return_value": None},
            ),
        ):
            with pytest.raises(NotFoundError):
                svc.create_requirement(workspace_id=WS_ID, title="T", ctx=ctx)

        mock_stc.assert_called_once_with(ctx)


# ---------------------------------------------------------------------------
# embedding write (after-commit dispatch) — dimension-mismatch guard (Task 12)
# ---------------------------------------------------------------------------


class TestEmbeddingDimensionGuard:
    """Regression guard for the Task 12 fix: a vector whose width differs from
    ``Requirement.embedding``'s column width must be skipped, not handed to a
    bare ``.update()`` inside the caller's ambient
    (``@atomic_transaction``-wrapped) transaction — Postgres rejects it with a
    ``DataError`` that poisons that transaction for every subsequent query in
    the same request/test (see ``application/tests/test_adr_service.py``'s
    original failure mode, documented in the Task 12 report).

    Real, integration-level tests (real DB, real ``create_requirement`` call,
    real column) rather than a mock of the embedding writer itself,
    specifically so they catch a regression to the crash/poisoning behaviour,
    not just a change in how the guard is implemented.

    #794: the mismatched width used to be spelled ``384`` here, because that
    was what the *shipped default* provider produced against a hardcoded
    ``vector(1536)`` column — i.e. this test asserted that the default
    configuration wrote no embeddings, and passed. The widths are now derived
    from the column, and ``test_matching_dimension_is_written`` pins the
    behaviour that actually matters.

    #1401: the write moved off the request path, so the guard now lives in the
    shared sink ``application.embedding_backfill.embed_rows`` (the task body).
    The tests run the registered ``transaction.on_commit`` dispatch instead of
    relying on an inline call, which keeps them end-to-end: same provider, same
    column, same skip-or-write decision, just after the commit.
    """

    def _patch_provider(self, monkeypatch, dimensions: int) -> None:
        # Patched at the source module (not ``application.requirement_service``)
        # because the write path imports these lazily, inside the method body —
        # there is no module-level name to intercept.
        #
        # #2152 added the BATCH seam: the after-commit write is
        # ``embed_rows`` → ``generate_embeddings``, so that is the seam that now
        # drives the real write. Both are patched so this test cannot pass by
        # accident while the two entry points disagree on the width.
        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embeddings",
            lambda texts: [[0.1] * dimensions for _ in texts],
        )
        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embedding",
            lambda text: [0.1] * dimensions,
        )

    def test_dimension_mismatch_is_skipped_not_written(
        self, monkeypatch, django_capture_on_commit_callbacks
    ):
        from persistence.models import Requirement
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

        column_dimensions = Requirement._meta.get_field("embedding").dimensions
        self._patch_provider(monkeypatch, column_dimensions + 8)

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            with django_capture_on_commit_callbacks(execute=True):
                requirement = RequirementService().create_requirement(
                    workspace_id=ws.id, title="Dimension guard test", ctx=ctx
                )
            requirement.refresh_from_db()

        # (1) No exception propagated (create_requirement returned normally,
        #     we reached refresh_from_db()).
        # (2) The mismatched vector was never written — embedding stays
        #     unset, not a resized/truncated/padded one.
        assert requirement.embedding is None
        # (3) The rest of the save completed: the Requirement itself IS
        #     persisted (refresh_from_db() above would raise
        #     Requirement.DoesNotExist otherwise), with its real data intact.
        assert requirement.title == "Dimension guard test"

    def test_matching_dimension_is_written(
        self, monkeypatch, django_capture_on_commit_callbacks
    ):
        """#794: the point of the whole issue — a provider-shaped vector must
        actually land in the column. This is what never happened under the
        shipped default before #794, and it is why ``artifact.search``'s
        semantic pass returned nothing on every default deployment."""
        from persistence.models import Requirement
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

        column_dimensions = Requirement._meta.get_field("embedding").dimensions
        self._patch_provider(monkeypatch, column_dimensions)

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            with django_capture_on_commit_callbacks(execute=True):
                requirement = RequirementService().create_requirement(
                    workspace_id=ws.id, title="Embedding write test", ctx=ctx
                )
            requirement.refresh_from_db()

        assert requirement.embedding is not None
        assert len(requirement.embedding) == column_dimensions


class TestEmbeddingFailureVisibility:
    """AUD-009: a failed best-effort embedding must be visible at WARNING.

    The failure is non-fatal by contract (``None`` is returned and the request
    continues), but a DEBUG-only log makes a dead semantic search invisible on
    every normal deployment.
    """

    def test_failure_logs_warning_and_returns_none(self, monkeypatch, caplog):
        import logging

        requirement = MagicMock(id=uuid.uuid4(), title="T", description="D")

        def _raise(_text):
            raise RuntimeError("provider down")

        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embedding_with_model", _raise
        )

        caplog.set_level(logging.WARNING)
        result = RequirementService._generate_and_store_embedding(requirement)

        assert result is None
        warning_messages = [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
        ]
        assert any(
            "embedding generation skipped" in message
            for message in warning_messages
        ), warning_messages


class TestEmbeddingModelProvenance:
    """T-A0-6: the model that produced a vector is persisted with it.

    ``Requirement.embedding_model`` carries ``"<provider>:<model_name>:<dims>"``
    (ADR-024 O3). Pinned here on the real create path — including the
    after-commit dispatch since #1401 — because a vector without its provenance
    is exactly the mixed-corpus blindness #1317 point 3 is about.
    """

    def test_create_persists_embedding_model(
        self, monkeypatch, django_capture_on_commit_callbacks
    ):
        from llm_adapter.embedding_service import current_embedding_model_id
        from persistence.models import Requirement
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

        column_dimensions = Requirement._meta.get_field("embedding").dimensions
        # Patched at the source module: the writer resolves the name lazily
        # inside the provider facade. The wrapper delegates to this function,
        # so the patch still drives the generated width.
        monkeypatch.setattr(
            "llm_adapter.embedding_service.generate_embedding",
            lambda text: [0.1] * column_dimensions,
        )
        expected_model = current_embedding_model_id()

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            # #1401: the vector is written by the after-commit task.
            with django_capture_on_commit_callbacks(execute=True):
                requirement = RequirementService().create_requirement(
                    workspace_id=ws.id, title="Embedding provenance test", ctx=ctx
                )
            requirement.refresh_from_db()

        assert requirement.embedding is not None
        assert requirement.embedding_model == expected_model
        # The documented wire format is provider:model:dims and must not drift.
        provider, model_name, dims = requirement.embedding_model.split(":")
        assert provider
        assert model_name
        assert dims == str(column_dimensions)


# ---------------------------------------------------------------------------
# update_requirement
# ---------------------------------------------------------------------------


class TestUpdateRequirement:
    """REQ-L2-AS-003, REQ-L2-AS-019 (audit), ADR-L3-AS002-02 (policy gate)."""

    def test_update_not_found_raises(self):
        """NotFoundError when requirement does not exist."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError, match="Requirement"):
                svc.update_requirement(requirement_id=REQ_ID, ctx=ctx)

    def test_change_reason_required_raises_validation_error(self):
        """ValidationError when preset requires change_reason and it is missing."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()

        mock_policy = MagicMock()
        mock_policy.is_change_reason_required.return_value = True
        svc._preset_policy = mock_policy

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_req)
                        )
                    )
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="change_reason"):
                svc.update_requirement(
                    requirement_id=REQ_ID, ctx=ctx, change_reason=None
                )

    def test_change_reason_not_required_allows_update(self):
        """Update succeeds on a real row when preset does not require change_reason."""
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Old Title", description="d")
            artifact_id = created.artifact_id
            workspace_id = created.workspace_id

            svc = RequirementService()
            mock_policy = MagicMock()
            mock_policy.is_change_reason_required.return_value = False
            svc._preset_policy = mock_policy

            with patch.object(svc, "_emit_event"):
                result = svc.update_requirement(
                    requirement_id=created.id, ctx=ctx, title="New Title"
                )

            result.refresh_from_db()

            assert result.title == "New Title"
            assert result.description == "d"
            assert result.workspace_id == workspace_id
            assert result.artifact_id == artifact_id

    def test_audit_entry_on_update(self):
        """_audit is invoked with operation='update' on each write."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()

        mock_policy = MagicMock()
        mock_policy.is_change_reason_required.return_value = False
        svc._preset_policy = mock_policy

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_req)
                        )
                    )
                ),
            ),
            patch("application.requirement_service.Requirement.objects.filter"),
            patch.object(svc, "_audit") as mock_audit,
            patch.object(svc, "_emit_event"),
        ):
            svc.update_requirement(requirement_id=REQ_ID, ctx=ctx, title="X")

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["operation"] == "update"
        assert kw["entity_type"] == "Requirement"


    def test_update_status_kwarg_no_longer_accepted(self):
        """Task 12: `status` is removed from update_requirement's signature
        entirely -- the WorkflowEngine is the sole owner of Requirement
        status (REQ-143), and the dropped column left the old low-level
        escape hatch with nothing to write to. Supersedes
        test_update_status_round_trip / test_update_status_none_leaves_status_unchanged
        (REQ-L3-RF003-002), which exercised that now-removed parameter."""
        svc = RequirementService()
        ctx = _make_ctx()

        with pytest.raises(TypeError):
            svc.update_requirement(requirement_id=REQ_ID, ctx=ctx, status="approved")

    def test_update_increments_version_atomically(self):
        """update_requirement atomically increments version via F() expression (REQ-L3-PL001-002).

        Prior to this fix the method called requirement.save() without any version
        increment, so version remained at 1 forever, breaking the baseline diff engine.
        """
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement(version=1)

        mock_policy = MagicMock()
        mock_policy.is_change_reason_required.return_value = False
        svc._preset_policy = mock_policy

        # Simulate the DB-level F("version") + 1 that refresh_from_db would return.
        mock_req.refresh_from_db = MagicMock(
            side_effect=lambda fields=None: setattr(mock_req, "version", mock_req.version + 1)
        )

        mock_filter_qs = MagicMock()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch("application.requirement_service.ServiceBase._assert_write_permission"),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_req)
                        )
                    )
                ),
            ),
            patch(
                "application.requirement_service.Requirement.objects.filter",
                return_value=mock_filter_qs,
            ),
            # REQ-L2-VS-004 added a best-effort embedding refresh that also runs
            # Requirement.objects.filter(...).update(...). Because this test uses
            # a single shared mock for objects.filter, that second update would
            # be counted here and break assert_called_once(). Neutralize the
            # embedding path so the assertion isolates the version increment.
            patch.object(svc, "_generate_and_store_embedding"),
            patch.object(svc, "_audit"),
            patch.object(svc, "_emit_event"),
        ):
            result = svc.update_requirement(
                requirement_id=REQ_ID, ctx=ctx, title="Updated"
            )

        # Atomic update must have been issued.
        mock_filter_qs.update.assert_called_once()
        # refresh_from_db must have been called to sync the new version.
        mock_req.refresh_from_db.assert_called_once_with(fields=["version"])
        # Version must reflect the incremented value.
        assert result.version == 2

    # ------------------------------------------------------------------
    # S1: the extracted `_apply_*` update stages keep the exact behaviour of
    # the inline blocks they replaced (values, error texts, trigger counts).
    # ------------------------------------------------------------------

    def test_update_rejects_unknown_allocation_intent(self):
        """`_apply_allocation_intent` keeps the inline block's exact error text."""
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Allocation intent")

            svc = RequirementService()
            svc._preset_policy = MagicMock(
                is_change_reason_required=MagicMock(return_value=False)
            )

            with patch.object(svc, "_emit_event"):
                with pytest.raises(ValidationError) as exc_info:
                    svc.update_requirement(
                        requirement_id=created.id,
                        ctx=ctx,
                        allocation_intent="bogus_intent",
                    )

        assert str(exc_info.value) == "Unknown allocation_intent: 'bogus_intent'"

    def test_update_rejects_not_allocatable_while_allocated(self):
        """`not_allocatable` is refused while an `allocated-to` edge exists.

        Same guard, same message as the inline block the stage replaced.
        """
        from persistence.models import TraceLink
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Still allocated")
            element = make_requirement(ws, title="Allocated target")
            TraceLink.unscoped.create(
                tenant=tenant,
                source_id=created.artifact_id,
                target_id=element.artifact_id,
                link_type="allocated-to",
            )

            svc = RequirementService()
            svc._preset_policy = MagicMock(
                is_change_reason_required=MagicMock(return_value=False)
            )

            with patch.object(svc, "_emit_event"):
                with pytest.raises(ValidationError) as exc_info:
                    svc.update_requirement(
                        requirement_id=created.id,
                        ctx=ctx,
                        allocation_intent="not_allocatable",
                    )

            # The refused PATCH must not have written the intent.
            from persistence.models import Requirement

            row = Requirement.unscoped.get(id=created.id)
            assert row.allocation_intent != "not_allocatable"

        assert str(exc_info.value) == (
            "Deallocate the requirement before marking it not_allocatable."
        )

    def test_update_sets_suspect_false_without_propagation(self):
        """An explicit `suspect=False` clears the flag and does not propagate.

        The SN-30 propagation trigger is title/description only, so a
        suspect-only change must leave `propagate_suspect_status` untouched.
        """
        from persistence.models import Requirement
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Suspect row", suspect=True)

            svc = RequirementService()
            svc._preset_policy = MagicMock(
                is_change_reason_required=MagicMock(return_value=False)
            )

            with (
                patch.object(svc, "_emit_event"),
                patch.object(
                    svc._trace_link_service, "propagate_suspect_status"
                ) as mock_propagate,
            ):
                svc.update_requirement(
                    requirement_id=created.id, ctx=ctx, suspect=False
                )

            mock_propagate.assert_not_called()
            assert Requirement.unscoped.get(id=created.id).suspect is False

    def test_update_title_propagates_suspect_status_once(self):
        """A title-only PATCH fires `propagate_suspect_status` exactly once."""
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Before")

            svc = RequirementService()
            svc._preset_policy = MagicMock(
                is_change_reason_required=MagicMock(return_value=False)
            )

            with (
                patch.object(svc, "_emit_event"),
                patch.object(
                    svc._trace_link_service, "propagate_suspect_status"
                ) as mock_propagate,
            ):
                svc.update_requirement(
                    requirement_id=created.id, ctx=ctx, title="After"
                )

            mock_propagate.assert_called_once_with(created.artifact_id, ctx)


# ---------------------------------------------------------------------------
# delete_requirement
# ---------------------------------------------------------------------------


class TestDeleteRequirement:
    """REQ-L2-AS-003."""

    def test_delete_not_found_raises(self):
        """NotFoundError when requirement does not exist."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError, match="Requirement"):
                svc.delete_requirement(requirement_id=REQ_ID, ctx=ctx)

    def test_delete_change_reason_required_raises_validation_error(self):
        """Issue #604: delete_requirement must honour the workspace's
        change_reason preset policy, same as StakeholderNeedService.delete()
        already does (test_stakeholder_need_service.py) -- it used to ignore
        the policy entirely and always soft-delete with a hardcoded reason,
        a silent gap in the audit-trail requirement that other entities'
        delete already enforce."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()

        mock_policy = MagicMock()
        mock_policy.is_change_reason_required.return_value = True
        svc._preset_policy = mock_policy

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=mock_req))
                    )
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="change_reason"):
                svc.delete_requirement(requirement_id=REQ_ID, ctx=ctx)

    def test_delete_cascades_trace_links_and_deletes(self):
        """delete_requirement soft-deletes via workflow.services.outdate() (REQ-006, Phase 0).

        Physical deletion is not performed: the requirement row and its
        TraceLinks remain for audit purposes; the soft-delete marker is now
        the workflow engine's "outdated" state instead of a direct field write.
        """
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()
        svc._preset_policy = MagicMock(is_change_reason_required=MagicMock(return_value=False))

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_req)
                        )
                    )
                ),
            ),
            patch.object(svc, "_audit"),
            patch.object(svc, "_emit_event"),
            patch("workflow.services.outdate") as mock_outdate,
        ):
            svc.delete_requirement(requirement_id=REQ_ID, ctx=ctx)

        mock_outdate.assert_called_once_with(
            item_id=mock_req.id,
            item_type="Requirement",
            workspace_id=mock_req.artifact.workspace_id,
            ctx=ctx,
            reason="deleted via requirement.delete",
        )

    def test_audit_entry_on_delete(self):
        """_audit is invoked with operation='delete'."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_req = _make_requirement()
        svc._preset_policy = MagicMock(is_change_reason_required=MagicMock(return_value=False))

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_req)
                        )
                    )
                ),
            ),
            patch.object(svc._trace_link_service, "cascade_delete_trace_links"),
            patch.object(svc, "_audit") as mock_audit,
            patch.object(svc, "_emit_event"),
            patch("workflow.services.outdate"),
        ):
            svc.delete_requirement(requirement_id=REQ_ID, ctx=ctx)

        mock_audit.assert_called_once()
        kw = mock_audit.call_args.kwargs
        assert kw["operation"] == "delete"


# ---------------------------------------------------------------------------
# get_requirement / list_requirements
# ---------------------------------------------------------------------------


class TestGetRequirement:
    def test_get_returns_requirement(self):
        """get_requirement returns the persisted ORM instance."""
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Get Me", description="body")

            result = RequirementService().get_requirement(created.id, ctx)

            assert result.id == created.id
            assert result.title == "Get Me"
            assert result.description == "body"
            assert result.workspace_id == ws.id
            assert result.artifact_id == created.artifact_id
            assert result.artifact.workspace_id == ws.id

    def test_get_not_found_raises(self):
        """NotFoundError when requirement absent."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError):
                svc.get_requirement(REQ_ID, ctx)

    def test_get_returns_outdated_requirement(self):
        """GH-443: a soft-deleted requirement is returned, not reported as 404.

        The soft-delete marker lives on Artifact.lifecycle_status — Requirement
        has no status column — so the detail read surfaces it via the artifact.
        """
        from persistence.models import Artifact
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_requirement,
            make_workspace,
        )

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            created = make_requirement(ws, title="Outdated Requirement", description="d")
            Artifact.objects.filter(pk=created.artifact_id).update(
                lifecycle_status="outdated"
            )

            result = RequirementService().get_requirement(created.id, ctx)

            assert result.title == "Outdated Requirement"
            assert result.artifact.lifecycle_status == "outdated"

    def test_list_requirements_returns_list(self):
        """list_requirements returns a list of ORM instances, excluding soft-deleted (REQ-006)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_reqs = [_make_requirement(), _make_requirement()]
        mock_filtered_qs = MagicMock()
        mock_filtered_qs.exclude.return_value = mock_filtered_qs
        # #1390: the list queryset is explicitly ordered before it reaches the
        # paginator, so the mocked chain has to keep returning itself.
        mock_filtered_qs.order_by.return_value = mock_reqs

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(return_value=mock_filtered_qs)
                ),
            ),
        ):
            result = svc.list_requirements(WS_ID, ctx)

        # Datenmodell-Konsolidierung Phase 1: the exclusion is now an
        # ``id__in=state_reader.item_ids_in_state(...)`` subquery rather than
        # a direct ``status="outdated"`` filter, so this only asserts that
        # ``.exclude()`` was called once, not its exact kwargs.
        mock_filtered_qs.exclude.assert_called_once()
        assert result == mock_reqs


# ---------------------------------------------------------------------------
# decompose — manual children path
# ---------------------------------------------------------------------------


class TestDecompose:
    """REQ-L2-AS-024, ADR-L3-AS002-01."""

    def test_decompose_manual_children_creates_child_requirements(self):
        """decompose with explicit children creates child Requirements."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()
        mock_child_req = _make_requirement(title="Child")
        mock_child_artifact = MagicMock()
        mock_child_req.artifact = mock_child_artifact
        mock_child_req.artifact_id = uuid.uuid4()

        # Patch the internal create_requirement call
        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req),
            patch.object(
                svc._trace_link_service,
                "create_trace_link",
                return_value=MagicMock(id=uuid.uuid4()),
            ) as mock_create_trace_link,
        ):
            result = svc.decompose(
                requirement_id=REQ_ID,
                ctx=ctx,
                children=[{"title": "Child", "description": "desc"}],
            )

        assert isinstance(result, DecompositionResultDTO)
        assert len(result.children) == 1
        assert result.children[0].title == "Child"
        # UMSETZUNGSPLAN_SYSENG_2.0.md §1.4: decompose() always creates
        # LinkType.DECOMPOSES links — Workspace is no longer consulted.
        # Issue #395: plus the reciprocal 'derives-from' back-link.
        link_types = [
            call.kwargs["link_type"] for call in mock_create_trace_link.call_args_list
        ]
        assert link_types == [
            LinkType.DECOMPOSES.value,
            LinkType.DERIVES_FROM.value,
        ]

    def test_decompose_propagates_a_failed_derives_from_back_link(self):
        """A failing back-link must abort, not commit half of the pair.

        Issue #395 (review finding F2): the 'decomposes' link is best-effort,
        but its reciprocal 'derives-from' is a correctness precondition — a
        swallowed failure would silently produce exactly the graph TRACE-P5
        reports as a BLOCKER. The exception has to escape so the surrounding
        TransactionContextManager rolls the decomposition back.
        """
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()
        mock_child_req = _make_requirement(title="Child")
        mock_child_req.artifact = MagicMock()
        mock_child_req.artifact_id = uuid.uuid4()

        def _fail_on_derives_from(**kwargs):
            if kwargs["link_type"] == LinkType.DERIVES_FROM.value:
                raise RuntimeError("traceability engine unavailable")
            return MagicMock(id=uuid.uuid4())

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req),
            patch.object(
                svc._trace_link_service,
                "create_trace_link",
                side_effect=_fail_on_derives_from,
            ),
            pytest.raises(RuntimeError, match="traceability engine unavailable"),
        ):
            svc.decompose(
                requirement_id=REQ_ID,
                ctx=ctx,
                children=[{"title": "Child", "description": "desc"}],
            )

    def test_decompose_propagates_a_failed_decomposes_link(self):
        """SDD Task 15 (spec 3.3): Artifact.parent and the 'decomposes' link
        are written together or not at all.

        Previously this half was best-effort (only warned) — a workspace
        could end up with the parent FK set and 'derives-from' present but
        no 'decomposes' link, invisible to the SE-Auditor. The failure must
        now propagate so the surrounding atomic transaction rolls back both
        writes; 'derives-from' must never even be attempted.
        """
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()
        mock_child_req = _make_requirement(title="Child")
        mock_child_req.artifact = MagicMock()
        mock_child_req.artifact_id = uuid.uuid4()

        def _fail_on_decomposes(**kwargs):
            if kwargs["link_type"] == LinkType.DECOMPOSES.value:
                raise RuntimeError("boom")
            return MagicMock(id=uuid.uuid4())

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req),
            patch.object(
                svc._trace_link_service,
                "create_trace_link",
                side_effect=_fail_on_decomposes,
            ) as mock_create_trace_link,
        ):
            with pytest.raises(RuntimeError, match="boom"):
                svc.decompose(
                    requirement_id=REQ_ID,
                    ctx=ctx,
                    children=[{"title": "Child", "description": "desc"}],
                )

        # 'derives-from' must never be attempted once 'decomposes' failed.
        link_types = [
            call.kwargs["link_type"] for call in mock_create_trace_link.call_args_list
        ]
        assert link_types == [LinkType.DECOMPOSES.value]

    def test_decompose_ignores_workspace_decomposition_link_type(self):
        """decompose creates LinkType.DECOMPOSES even if the workspace is configured
        with a different decomposition_link_type (hardcoded, no longer read)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()
        mock_child_req = _make_requirement(title="Child")
        mock_child_req.artifact = MagicMock()
        mock_child_req.artifact_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req),
            # A workspace configured with a different link type must NOT
            # influence the (now hardcoded) generation path.
            patch(
                "application.requirement_service.Workspace.objects.filter",
                return_value=MagicMock(
                    first=MagicMock(
                        return_value=MagicMock(decomposition_link_type="allocated-to")
                    )
                ),
            ),
            patch.object(
                svc._trace_link_service,
                "create_trace_link",
                return_value=MagicMock(id=uuid.uuid4()),
            ) as mock_create_trace_link,
        ):
            svc.decompose(
                requirement_id=REQ_ID,
                ctx=ctx,
                children=[{"title": "Child", "description": "desc"}],
            )

        assert (
            mock_create_trace_link.call_args_list[0].kwargs["link_type"]
            == LinkType.DECOMPOSES.value
        )

    def test_decompose_llm_not_configured_raises(self):
        """_decompose_via_llm raises LlmNotConfiguredError when LLM absent."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch(
                "application.requirement_service.RequirementService._decompose_via_llm",
                side_effect=LlmNotConfiguredError("not configured"),
            ),
        ):
            with pytest.raises(LlmNotConfiguredError):
                svc.decompose(requirement_id=REQ_ID, ctx=ctx, children=None)

    def test_decompose_parent_not_found_raises(self):
        """NotFoundError when parent requirement is missing."""
        svc = RequirementService()
        ctx = _make_ctx()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=None))
                    )
                ),
            ),
        ):
            with pytest.raises(NotFoundError):
                svc.decompose(
                    requirement_id=REQ_ID, ctx=ctx, children=[{"title": "X"}]
                )

    def test_decompose_with_target_architecture_elements(self):
        """decompose with target_architecture_elements allocates children (REQ-L1-043)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()
        mock_child_req = _make_requirement(title="Child")
        mock_child_artifact = MagicMock()
        mock_child_req.artifact = mock_child_artifact
        mock_child_req.artifact_id = uuid.uuid4()

        arch_el_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req),
            patch("application.requirement_service.Workspace.objects.filter"),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(
                    first=MagicMock(
                        return_value=MagicMock(
                            artifact=MagicMock(workspace_id=WS_ID)
                        )
                    )
                ),
            ),
            # Stubbed out because this test is about the allocation
            # (REQ-L1-043), not about the hierarchy links. It used to raise
            # Exception("no-op") as a shortcut, which only worked while
            # decompose() swallowed every TraceLink error; the reciprocal
            # 'derives-from' now propagates by design (issue #395 review F2),
            # so the stub has to be an actual no-op.
            patch.object(
                svc._trace_link_service,
                "create_trace_link",
                return_value=MagicMock(id=uuid.uuid4()),
            ),
            patch.object(
                svc._trace_link_service, "allocate", return_value=MagicMock(id=uuid.uuid4())
            ) as mock_allocate,
        ):
            result = svc.decompose(
                requirement_id=REQ_ID,
                ctx=ctx,
                children=[{"title": "Child", "description": "desc"}],
                target_architecture_elements=[arch_el_id],
            )

        assert isinstance(result, DecompositionResultDTO)
        assert len(result.children) == 1
        assert result.children[0].title == "Child"
        # Verify allocation was called
        mock_allocate.assert_called_once()
        call_kwargs = mock_allocate.call_args.kwargs
        assert call_kwargs["requirement_id"] == mock_child_req.id
        assert call_kwargs["architecture_element_id"] == arch_el_id

    def test_decompose_target_elements_count_mismatch_raises(self):
        """ValidationError when target_architecture_elements count != children count (REQ-L1-043)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()

        arch_el_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="must match number of children"):
                svc.decompose(
                    requirement_id=REQ_ID,
                    ctx=ctx,
                    children=[{"title": "Child1"}, {"title": "Child2"}],
                    target_architecture_elements=[arch_el_id],  # Only 1, but 2 children
                )

    def test_decompose_target_element_not_found_raises(self):
        """NotFoundError when target ArchitectureElement does not exist (REQ-L1-043)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()

        arch_el_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
            patch("application.requirement_service.Workspace.objects.filter"),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=None)),
            ),
        ):
            with pytest.raises(NotFoundError, match="ArchitectureElement"):
                svc.decompose(
                    requirement_id=REQ_ID,
                    ctx=ctx,
                    children=[{"title": "Child"}],
                    target_architecture_elements=[arch_el_id],
                )

    def test_decompose_empty_target_elements_raises(self):
        """ValidationError when target_architecture_elements is empty list (REQ-L1-043)."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(
                            first=MagicMock(return_value=mock_parent)
                        )
                    )
                ),
            ),
        ):
            with pytest.raises(ValidationError, match="cannot be empty"):
                svc.decompose(
                    requirement_id=REQ_ID,
                    ctx=ctx,
                    children=[{"title": "Child"}],
                    target_architecture_elements=[],  # Empty
                )


# ---------------------------------------------------------------------------
# derive_requirement — description inheritance (Issue #459, finding 2)
# ---------------------------------------------------------------------------


class TestDeriveRequirementDescriptionInheritance:
    """Issue #459 finding 2: derive_requirement must not create the child with
    an empty description — it should inherit the parent's description unless
    the caller explicitly supplies one (MCP ``requirement.derive`` / REST
    ``/requirements/{id}/derive/`` both delegate here)."""

    def test_derive_requirement_inherits_parent_description_when_omitted(self):
        """No description passed → child inherits the parent's description."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement(description="Parent description text")
        mock_child_req = _make_requirement(title="Child")
        mock_child_req.artifact = MagicMock()
        mock_child_req.artifact_id = uuid.uuid4()
        arch_el_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.filter",
                return_value=MagicMock(first=MagicMock(return_value=mock_parent)),
            ) as mock_plain_filter,
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=mock_parent))
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req) as mock_create,
            patch("application.requirement_service.Workspace.objects.filter"),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(
                    first=MagicMock(
                        return_value=MagicMock(artifact=MagicMock(workspace_id=WS_ID))
                    )
                ),
            ),
            patch.object(
                svc._trace_link_service, "create_trace_link", return_value=MagicMock(id=uuid.uuid4())
            ),
            patch.object(
                svc._trace_link_service, "allocate", return_value=MagicMock(id=uuid.uuid4())
            ),
        ):
            svc.derive_requirement(
                parent_requirement_id=REQ_ID,
                architecture_element_id=arch_el_id,
                title="Child",
                ctx=ctx,
            )

        mock_plain_filter.assert_called_once_with(id=REQ_ID)
        assert mock_create.call_args.kwargs["description"] == "Parent description text"

    def test_derive_requirement_keeps_explicit_description(self):
        """An explicitly passed description must not be overridden by the parent's."""
        svc = RequirementService()
        ctx = _make_ctx()
        mock_parent = _make_requirement(description="Parent description text")
        mock_child_req = _make_requirement(title="Child")
        mock_child_req.artifact = MagicMock()
        mock_child_req.artifact_id = uuid.uuid4()
        arch_el_id = uuid.uuid4()

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.ServiceBase._assert_write_permission"
            ),
            patch(
                "application.requirement_service.Requirement.objects.filter"
            ) as mock_plain_filter,
            patch(
                "application.requirement_service.Requirement.objects.select_related",
                return_value=MagicMock(
                    filter=MagicMock(
                        return_value=MagicMock(first=MagicMock(return_value=mock_parent))
                    )
                ),
            ),
            patch.object(svc, "create_requirement", return_value=mock_child_req) as mock_create,
            patch("application.requirement_service.Workspace.objects.filter"),
            patch(
                "persistence.models.ArchitectureElement.objects.filter",
                return_value=MagicMock(
                    first=MagicMock(
                        return_value=MagicMock(artifact=MagicMock(workspace_id=WS_ID))
                    )
                ),
            ),
            patch.object(
                svc._trace_link_service, "create_trace_link", return_value=MagicMock(id=uuid.uuid4())
            ),
            patch.object(
                svc._trace_link_service, "allocate", return_value=MagicMock(id=uuid.uuid4())
            ),
        ):
            svc.derive_requirement(
                parent_requirement_id=REQ_ID,
                architecture_element_id=arch_el_id,
                title="Child",
                ctx=ctx,
                description="Explicit child description",
            )

        # Explicit description present → the parent-description fallback lookup
        # must be skipped entirely.
        mock_plain_filter.assert_not_called()
        assert mock_create.call_args.kwargs["description"] == "Explicit child description"


# ---------------------------------------------------------------------------
# RequirementDTO
# ---------------------------------------------------------------------------


class TestValidateRequirement:
    """Issue #576: validate_artifact() returns a raw LlmResult dataclass on
    success (see its docstring), not a dict -- the service must serialise it
    into a structured JSON-able dict instead of falling back to str(result)
    (a stringified Python repr, unusable for API/MCP consumers)."""

    def test_validate_requirement_serialises_llm_result_to_dict(self):
        from llm_adapter.interface import LlmResult

        svc = RequirementService()
        ctx = _make_ctx()
        req_id = uuid.uuid4()
        llm_result = LlmResult(
            score=0.2,
            suggestions=["Add acceptance criteria"],
            provider="opencode_go",
            model="gpt-4",
            token_usage=42,
        )

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.filter"
            ) as mock_filter,
            patch(
                "llm_adapter.services.validate_artifact",
                return_value=llm_result,
            ),
        ):
            mock_filter.return_value.only.return_value.first.return_value = None
            result = svc.validate_requirement(req_id, ctx)

        assert result == {
            "score": 0.2,
            "suggestions": ["Add acceptance criteria"],
            "provider": "opencode_go",
            "model": "gpt-4",
            "token_usage": 42,
        }


class TestCheckConsistency:
    """REQ-089: check_consistency wiring + REQ-046 content forwarding."""

    def test_check_consistency_forwards_artifact_content(self):
        """Service collects each requirement's title/content and forwards them.

        Proves the capability is reachable (REQ-089) and that the provider
        receives real artifact text, not opaque IDs (REQ-046).
        """
        svc = RequirementService()
        ctx = _make_ctx()
        ws_id = uuid.uuid4()
        r1 = MagicMock(id=uuid.uuid4(), title="R1", description="body-1")
        r2 = MagicMock(id=uuid.uuid4(), title="R2", description="")

        rows = MagicMock()
        rows.exclude.return_value.only.return_value = [r1, r2]

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.filter",
                return_value=rows,
            ),
            patch(
                "llm_adapter.services.check_consistency",
                return_value={"task_id": "t-1"},
            ) as mock_cc,
        ):
            result = svc.check_consistency(ws_id, ctx)

        assert result == {"task_id": "t-1"}
        forwarded = mock_cc.call_args.kwargs["artifacts"]
        assert {"id": str(r1.id), "title": "R1", "content": "body-1"} in forwarded
        assert {"id": str(r2.id), "title": "R2", "content": ""} in forwarded


class TestGetConsistencyStatus:
    """GH-796: check_consistency's task_id must be retrievable via a status
    query, tenant-scoped the same way as BundleCompressionService."""

    def test_get_consistency_status_returns_task_status_for_owning_tenant(self):
        """A task_id dispatched by check_consistency is retrievable by the
        same tenant via get_consistency_status."""
        from django.core.cache import cache

        svc = RequirementService()
        ctx = _make_ctx()
        ws_id = uuid.uuid4()

        rows = MagicMock()
        rows.exclude.return_value.only.return_value = []

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.filter",
                return_value=rows,
            ),
            patch(
                "llm_adapter.services.check_consistency",
                return_value={"task_id": "gh796-task-1"},
            ),
        ):
            dispatch_result = svc.check_consistency(ws_id, ctx)

        assert dispatch_result == {"task_id": "gh796-task-1"}

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "llm_adapter.services.get_task_status",
                return_value={"task_id": "gh796-task-1", "status": "done", "result": {"foo": "bar"}},
            ) as mock_status,
        ):
            status = svc.get_consistency_status("gh796-task-1", ctx)

        mock_status.assert_called_once_with("gh796-task-1")
        assert status == {
            "task_id": "gh796-task-1",
            "status": "done",
            "result": {"foo": "bar"},
        }

        cache.clear()

    def test_get_consistency_status_reports_not_found_for_unknown_task_id(self):
        """A task_id never dispatched (or dispatched by another tenant) must
        report status=not_found instead of leaking cross-tenant task state."""
        svc = RequirementService()
        ctx = _make_ctx()

        with patch("application.requirement_service.ServiceBase._set_tenant_context"):
            status = svc.get_consistency_status("never-dispatched-task", ctx)

        assert status == {"task_id": "never-dispatched-task", "status": "not_found"}

    def test_get_consistency_status_reports_not_found_for_foreign_tenant(self):
        """A task_id dispatched by tenant A must not be pollable by tenant B."""
        from django.core.cache import cache

        svc = RequirementService()
        ctx_a = _make_ctx()
        ctx_b = _make_ctx()
        ws_id = uuid.uuid4()

        rows = MagicMock()
        rows.exclude.return_value.only.return_value = []

        with (
            patch("application.requirement_service.ServiceBase._set_tenant_context"),
            patch(
                "application.requirement_service.Requirement.objects.filter",
                return_value=rows,
            ),
            patch(
                "llm_adapter.services.check_consistency",
                return_value={"task_id": "gh796-task-cross-tenant"},
            ),
        ):
            svc.check_consistency(ws_id, ctx_a)

        with patch("application.requirement_service.ServiceBase._set_tenant_context"):
            status = svc.get_consistency_status("gh796-task-cross-tenant", ctx_b)

        assert status == {"task_id": "gh796-task-cross-tenant", "status": "not_found"}

        cache.clear()


class TestRequirementDTO:
    def test_from_orm_maps_fields(self):
        """RequirementDTO.from_orm maps all Requirement fields correctly."""
        mock_req = _make_requirement()
        mock_req.artifact.workspace_id = WS_ID

        dto = RequirementDTO.from_orm(mock_req)

        assert dto.id == mock_req.id
        assert dto.workspace_id == WS_ID
        assert dto.title == mock_req.title
        assert dto.description == mock_req.description
        assert dto.category == mock_req.category
        assert dto.status == mock_req.status
        assert dto.version == mock_req.version


# ---------------------------------------------------------------------------
# Regression: list_requirements() must exclude requirements soft-deleted via
# workflow.services.outdate() (Phase 0 fix — outdate() mirrors "outdated"
# into `status`, not `lifecycle_status`).
# ---------------------------------------------------------------------------


@pytest.fixture
def req_outdate_tenant():
    from persistence.models import Tenant

    return Tenant.objects.create(name="req-outdate-tenant", slug="req-outdate-tenant")


@pytest.fixture
def req_outdate_user(req_outdate_tenant):
    from persistence.models import User

    return User.objects.create(
        username="req-outdate-user",
        email="req-outdate@example.com",
        tenant=req_outdate_tenant,
    )


@pytest.fixture
def req_outdate_workspace(req_outdate_tenant):
    from persistence.models import Workspace
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(req_outdate_tenant.id)
    try:
        return Workspace.objects.create(
            tenant=req_outdate_tenant, name="req-outdate-workspace"
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def req_outdate_ctx(req_outdate_user):
    from auth_tenancy.context import AuthContext

    return AuthContext(
        user_id=req_outdate_user.id,
        tenant_id=req_outdate_user.tenant.id,
        active_roles=("editor",),
        auth_method="test",
        api_key_id=None,
        tenant_name="req-outdate-tenant",
    )


class TestListRequirementsExcludesOutdated:
    """Phase 0 regression: deleted (outdated) Requirements must not reappear
    in list_requirements()."""

    def test_deleted_requirement_excluded_from_default_list(
        self, req_outdate_ctx, req_outdate_workspace
    ):
        from persistence.tenancy import TenantContext
        from workflow.models import WorkflowItemState
        from workflow.services import create_default_workflow

        TenantContext.set_tenant(req_outdate_workspace.tenant_id)
        try:
            create_default_workflow(
                workspace_id=req_outdate_workspace.id,
                preset="standard",
                item_type="Requirement",
                tenant_id=req_outdate_workspace.tenant_id,
            )
        finally:
            TenantContext.clear_tenant()

        svc = RequirementService()
        kept = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Kept Requirement",
            ctx=req_outdate_ctx,
        )
        deleted = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Deleted Requirement",
            ctx=req_outdate_ctx,
        )

        svc.delete_requirement(deleted.id, req_outdate_ctx)

        # Phase 4 (D-3): soft-delete is the Artifact flag; the workflow state
        # is deliberately preserved.
        from persistence.models import Artifact

        assert (
            Artifact.objects.get(pk=deleted.artifact_id).lifecycle_status == "outdated"
        )
        item_state = WorkflowItemState.objects.get(
            item_id=deleted.id, item_type="Requirement"
        )
        assert item_state.current_state != "outdated"

        results = svc.list_requirements(req_outdate_workspace.id, req_outdate_ctx)
        ids = {r.id for r in results}
        assert kept.id in ids
        assert deleted.id not in ids

        results_incl = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, include_deleted=True
        )
        ids_incl = {r.id for r in results_incl}
        assert deleted.id in ids_incl


# ---------------------------------------------------------------------------
# Regression (Issue #267): GET /api/v1/requirements/?search=<term> silently
# ignored the ``search`` query parameter and returned every item in the
# workspace unfiltered — the RequirementViewSet.list() never read
# request.query_params["search"], and list_requirements() had no ``search``
# parameter at all. Fixed by threading ``search`` through to a
# title/description/uid icontains filter on the queryset.
# ---------------------------------------------------------------------------


class TestListRequirementsSearchFilter:
    """GET /api/v1/requirements/?workspace_id=...&search=<term> (Issue #267)."""

    def test_search_filters_by_title_case_insensitive(
        self, req_outdate_ctx, req_outdate_workspace
    ):
        svc = RequirementService()
        matching = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Payment Gateway Integration",
            ctx=req_outdate_ctx,
        )
        other = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Unrelated Requirement",
            ctx=req_outdate_ctx,
        )

        results = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, search="payment gateway"
        )
        ids = {r.id for r in results}

        assert ids == {matching.id}
        assert other.id not in ids

    def test_search_filters_by_description(
        self, req_outdate_ctx, req_outdate_workspace
    ):
        svc = RequirementService()
        matching = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Req A",
            description="Handles OAuth token refresh.",
            ctx=req_outdate_ctx,
        )
        other = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Req B",
            description="Nothing related.",
            ctx=req_outdate_ctx,
        )

        results = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, search="oauth"
        )
        ids = {r.id for r in results}

        assert ids == {matching.id}
        assert other.id not in ids

    def test_search_filters_by_uid(self, req_outdate_ctx, req_outdate_workspace):
        svc = RequirementService()
        matching = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Req A",
            ctx=req_outdate_ctx,
            uid="REQ-L1-SPECIAL-001",
        )
        other = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Req B",
            ctx=req_outdate_ctx,
            uid="REQ-L1-OTHER-002",
        )

        results = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, search="special"
        )
        ids = {r.id for r in results}

        assert ids == {matching.id}
        assert other.id not in ids

    def test_search_term_that_looks_like_sqli_is_treated_as_literal_text(
        self, req_outdate_ctx, req_outdate_workspace
    ):
        """A SQLi-shaped search term must be treated as plain text (no items
        match) rather than being evaluated as SQL or ignored entirely."""
        svc = RequirementService()
        svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Regular Requirement",
            ctx=req_outdate_ctx,
        )

        results = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, search="' OR 1=1--"
        )

        assert list(results) == []

    def test_no_search_param_returns_all(
        self, req_outdate_ctx, req_outdate_workspace
    ):
        svc = RequirementService()
        a = svc.create_requirement(
            workspace_id=req_outdate_workspace.id, title="Req A", ctx=req_outdate_ctx
        )
        b = svc.create_requirement(
            workspace_id=req_outdate_workspace.id, title="Req B", ctx=req_outdate_ctx
        )

        results = svc.list_requirements(req_outdate_workspace.id, req_outdate_ctx)
        ids = {r.id for r in results}

        assert {a.id, b.id} <= ids


# ---------------------------------------------------------------------------
# C3 / #1668 — allocated / level filters
# ---------------------------------------------------------------------------


class TestListRequirementsAllocationAndLevelFilter:
    """``?allocated=`` and ``?level=`` are real filters, not silent no-ops."""

    def test_level_filter(self, req_outdate_ctx, req_outdate_workspace):
        from persistence.models import Requirement

        svc = RequirementService()
        low = svc.create_requirement(
            workspace_id=req_outdate_workspace.id, title="Level 1", ctx=req_outdate_ctx
        )
        high = svc.create_requirement(
            workspace_id=req_outdate_workspace.id, title="Level 3", ctx=req_outdate_ctx
        )
        Requirement.objects.filter(id=low.id).update(level=1)
        Requirement.objects.filter(id=high.id).update(level=3)

        results = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, level=3
        )
        assert {r.id for r in results} == {high.id}

    def test_allocated_filter(self, req_outdate_ctx, req_outdate_workspace):
        from persistence.models import Artifact, TraceLink

        svc = RequirementService()
        allocated = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Allocated",
            ctx=req_outdate_ctx,
        )
        unallocated = svc.create_requirement(
            workspace_id=req_outdate_workspace.id,
            title="Unallocated",
            ctx=req_outdate_ctx,
        )
        target = Artifact.objects.create(
            tenant=req_outdate_workspace.tenant,
            workspace=req_outdate_workspace,
            artifact_type="ArchitectureElement",
        )
        TraceLink.unscoped.create(
            tenant=req_outdate_workspace.tenant,
            source_id=allocated.artifact_id,
            target_id=target.id,
            link_type="allocated-to",
        )

        only_allocated = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, allocated=True
        )
        assert {r.id for r in only_allocated} == {allocated.id}

        only_unallocated = svc.list_requirements(
            req_outdate_workspace.id, req_outdate_ctx, allocated=False
        )
        assert unallocated.id in {r.id for r in only_unallocated}
        assert allocated.id not in {r.id for r in only_unallocated}


class TestRequirementTypeEnum:
    """#2441: ``type`` is validated at the one entry point every transport shares."""

    def test_create_rejects_an_unknown_type_before_any_write(self):
        from persistence.models import Requirement
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)

            with pytest.raises(ValidationError, match="type must be one of"):
                RequirementService().create_requirement(
                    workspace_id=ws.id, title="T", type="functional", ctx=ctx
                )

            assert not Requirement.objects.filter(workspace=ws).exists()

    def test_create_accepts_every_enum_member(self):
        from persistence.models import RequirementType
        from persistence.tests.factories import active_tenant, editor_ctx, make_workspace
        from application.requirement_types import REQUIREMENT_TYPES

        assert tuple(choice.value for choice in RequirementType) == REQUIREMENT_TYPES

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = editor_ctx(tenant, ws)
            svc = RequirementService()
            for index, value in enumerate(REQUIREMENT_TYPES):
                created = svc.create_requirement(
                    workspace_id=ws.id, title=f"T{index}", type=value, ctx=ctx
                )
                assert created.type == value


class TestItemPermissionWriteGates:
    """#2518 H-242: every Requirement write path honours an item-level rule."""

    @staticmethod
    def _create_requirement(workspace, ctx):
        return RequirementService().create_requirement(
            workspace_id=workspace.id,
            title="Gated Requirement",
            ctx=ctx,
        )

    @staticmethod
    def _lock_down(tenant, workspace, user, artifact_id):
        from auth_tenancy.models import ITEM_PERMISSION_READ, ItemPermission
        from auth_tenancy.services.permission_cache import PermissionCache

        ItemPermission.unscoped.create(
            tenant=tenant,
            user=user,
            workspace=workspace,
            artifact_id=artifact_id,
            permission_level=ITEM_PERMISSION_READ,
        )
        # The decision cache is thread-local and shared between service
        # instances (60s TTL): an earlier gated call would otherwise keep
        # serving its pre-rule "no rule" answer to the call under test.
        PermissionCache.clear_thread()

    def test_set_manual_level_honours_item_write_permission(self):
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_user,
            make_workspace,
        )

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            user = make_user(tenant)
            ctx = editor_ctx(tenant, workspace, user=user)
            svc = RequirementService()
            requirement = self._create_requirement(workspace, ctx)
            self._lock_down(tenant, workspace, user, requirement.artifact_id)

            with pytest.raises(PermissionDeniedError):
                svc.set_manual_level(requirement.id, ctx, 2)

    def test_update_acceptance_criterion_honours_item_write_permission(self):
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_user,
            make_workspace,
        )

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            user = make_user(tenant)
            ctx = editor_ctx(tenant, workspace, user=user)
            svc = RequirementService()
            requirement = self._create_requirement(workspace, ctx)
            svc.set_acceptance_criteria(
                requirement.id,
                ctx,
                [{"text": "first", "fulfilled": False}],
            )
            self._lock_down(tenant, workspace, user, requirement.artifact_id)

            with pytest.raises(PermissionDeniedError):
                svc.update_acceptance_criterion(
                    requirement.id, ctx, 0, fulfilled=True
                )

    def test_set_acceptance_criteria_honours_item_write_permission(self):
        from persistence.tests.factories import (
            active_tenant,
            editor_ctx,
            make_user,
            make_workspace,
        )

        with active_tenant() as tenant:
            workspace = make_workspace(tenant)
            user = make_user(tenant)
            ctx = editor_ctx(tenant, workspace, user=user)
            svc = RequirementService()
            requirement = self._create_requirement(workspace, ctx)
            self._lock_down(tenant, workspace, user, requirement.artifact_id)

            with pytest.raises(PermissionDeniedError):
                svc.set_acceptance_criteria(
                    requirement.id,
                    ctx,
                    [{"text": "first", "fulfilled": False}],
                )
