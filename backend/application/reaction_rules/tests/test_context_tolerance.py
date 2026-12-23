"""The reaction-rule seams tolerate the minimal doubles other suites hand in.

Two regressions are pinned here:

* a delete hook receives a mocked ``artifact_id`` (an entity double has no
  backing artifact) and must run no rules instead of querying with it,
* a system ctx that only carries ``user_id`` (the local ``_SystemCtx`` stubs
  of the traceability/workflow suites) must not crash the engine or the hooks
  just because it has no ``actor_type``/``tenant_id``.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from application.reaction_rules import engine, jobs
from persistence.tenancy import TenantContext


class _SystemCtx:
    """The minimal ``AuthContext`` stand-in local test stubs use."""

    user_id = "system:reaction-rules-tests"


def _entity() -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), artifact=None, version=None)


class TestDeleteHookWithoutBackingArtifact:
    """An item double has no backing artifact, so no rules may run."""

    @pytest.mark.parametrize("artifact_id", [MagicMock(), "[]", None, 42, object()])
    def test_a_non_uuid_artifact_id_runs_no_rules(self, artifact_id):
        ctx = SimpleNamespace(user_id=uuid4(), tenant_id=uuid4())
        with patch.object(jobs.Artifact, "objects") as objects:
            jobs.on_before_delete(ctx, artifact_id)
        objects.filter.assert_not_called()

    def test_a_real_uuid_still_queries_the_artifact(self):
        ctx = SimpleNamespace(user_id=uuid4(), tenant_id=uuid4())
        artifact_id = uuid4()
        with patch.object(jobs.Artifact, "objects") as objects:
            objects.filter.return_value.first.return_value = None
            jobs.on_before_delete(ctx, artifact_id)
        objects.filter.assert_called_once_with(id=artifact_id)

    def test_a_uuid_string_is_coerced_before_the_query(self):
        ctx = SimpleNamespace(user_id=uuid4(), tenant_id=uuid4())
        artifact_id = uuid4()
        with patch.object(jobs.Artifact, "objects") as objects:
            objects.filter.return_value.first.return_value = None
            jobs.on_before_delete(ctx, str(artifact_id))
        objects.filter.assert_called_once_with(id=artifact_id)


class TestMinimalSystemCtx:
    """A ctx with only ``user_id`` must not crash the rule bookkeeping."""

    def test_write_protocol_defaults_the_actor_type(self):
        with patch.object(engine, "get_writer") as get_writer:
            engine._write_protocol(
                _SystemCtx(), _entity(), "Requirement", "transition", [{"code": "X"}]
            )
        event = get_writer.return_value.write.call_args.args[0]
        assert event.actor == "system:reaction-rules-tests"
        assert event.actor_type == "user"

    def test_loop_protocol_defaults_the_actor_type(self):
        loop = jobs._LoopDetected(
            uuid4(), uuid4(), "Requirement", MagicMock(), workspace_id=None
        )
        with patch.object(jobs, "get_writer") as get_writer:
            jobs._write_loop_protocol(_SystemCtx(), loop)
        event = get_writer.return_value.write.call_args.args[0]
        assert event.actor_type == "user"

    def test_rules_enabled_reports_once_without_a_tenant(self, settings):
        settings.REACTION_RULES_ENABLED = False
        engine._reported_disabled.clear()
        try:
            with patch.object(engine, "get_writer") as get_writer:
                assert not engine.rules_enabled(
                    _SystemCtx(), _entity(), "Requirement", "transition"
                )
                assert not engine.rules_enabled(
                    _SystemCtx(), _entity(), "Requirement", "transition"
                )
            assert get_writer.return_value.write.call_count == 1
        finally:
            engine._reported_disabled.clear()

    def test_set_tenant_keeps_the_active_context(self):
        tenant_id = uuid4()
        TenantContext.set_tenant(tenant_id)
        jobs._set_tenant(_SystemCtx())
        assert TenantContext.get_tenant() == tenant_id


@pytest.mark.django_db
def test_outdate_with_a_minimal_system_ctx_does_not_raise():
    """The failing suites' shape: a real outdate driven by a ``_SystemCtx``."""
    from persistence.models import Artifact, Requirement, Tenant, Workspace
    from workflow.services import create_default_workflow, outdate

    tenant = Tenant.objects.create(name="Reaction rules", slug="rr-minimal-ctx")
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="rr-ws")
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        requirement = Requirement.objects.create(
            tenant=tenant, artifact=artifact, title="R"
        )
        create_default_workflow(
            workspace_id=workspace.id,
            preset="standard",
            item_type="Requirement",
            tenant_id=tenant.id,
        )
        # Must not raise AttributeError on tenant_id / actor_type.
        outdate(
            item_id=requirement.id,
            item_type="Requirement",
            workspace_id=workspace.id,
            ctx=_SystemCtx(),
            reason="test: minimal system ctx",
        )
    finally:
        TenantContext.clear_tenant()
