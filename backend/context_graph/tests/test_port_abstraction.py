"""Issue #2729 — ContextGraphPort abstraction, default Postgres adapter and
injection of an alternate in-memory port.

Coverage:

- the resolver returns the Postgres adapter by default and an injected
  override wins for queries/settings/rebuild;
- an in-memory alternate port can serve ``context_service.get_related`` /
  ``get_context``, settings writes and the admin rebuild facade;
- the default Postgres adapter preserves the settings read/write contract,
  the deterministic soft-edge query/ordering and the missing-settings
  rebuild error (no implicit row creation on the task/admin path);
- one end-to-end default-adapter path: glossary projection -> get_related.

The fake is a *complete* :class:`ContextGraphPort` implementation, so the
ABC contract is exercised rather than a partial mock.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from unittest.mock import patch

import pytest

from context_graph.port import (
    ContextGraphPort,
    ContextSettingsRecord,
    RebuildOutcome,
    SettingsSaveOutcome,
    SoftEdgeRecord,
    get_context_graph_port,
    override_context_graph_port,
    reset_context_graph_port,
)
from context_graph.postgres_adapter import PostgresContextGraphAdapter
from context_graph.tests.conftest import (
    seed_context_settings,
    seed_glossary_term,
    seed_requirement,
    seed_workspace,
)

pytestmark = pytest.mark.django_db(transaction=True)


def _clear() -> None:
    from persistence.tenancy import TenantContext

    TenantContext.clear_tenant()


def _admin_ctx(ctx, tenant):
    from auth_tenancy.context import AuthContext

    return AuthContext(
        user_id=ctx.user_id,
        tenant_id=tenant.id,
        active_roles=("admin",),
        auth_method=ctx.auth_method,
    )


class InMemoryContextGraphPort(ContextGraphPort):
    """Minimal complete alternate backend used to prove port injection."""

    def __init__(
        self,
        *,
        tenant_id=None,
        settings: dict | None = None,
        edges: list[SoftEdgeRecord] | None = None,
        rebuild_outcome: RebuildOutcome | None = None,
    ) -> None:
        self._settings: dict = dict(settings or {})
        self.edges: list[SoftEdgeRecord] = list(edges or [])
        self.tenant_id = tenant_id
        self.rebuild_outcome = rebuild_outcome
        self.rebuild_calls: list = []
        self.saved: list[ContextSettingsRecord] = []
        self.ensured: list = []
        self.success_marks: list = []
        self.error_marks: list = []
        self.projections: list = []

    def list_soft_edges(
        self,
        artifact_id,
        tenant_id,
        *,
        edge_kinds: Sequence[str] | None = None,
        min_confidence: float = 0.0,
        limit: int = 50,
    ) -> list[SoftEdgeRecord]:
        result = []
        for edge in self.edges:
            if artifact_id not in (edge.source_id, edge.target_id):
                continue
            if edge_kinds and edge.edge_kind not in set(edge_kinds):
                continue
            if min_confidence and edge.confidence < min_confidence:
                continue
            result.append(edge)
        # Deterministic enough for the fake's own assertions; the real
        # "-confidence, id" ordering is asserted against the Postgres adapter.
        result.sort(key=lambda e: (-e.confidence, str(e.source_id)))
        return result[:limit]

    def apply_generator_projection(
        self, *, artifact_id, origin, candidates, tenant_id
    ) -> None:
        self.projections.append((artifact_id, origin, list(candidates), tenant_id))

    def get_settings(self, workspace_id):
        return self._settings.get(workspace_id)

    def load_projection_snapshot(self, workspace_id):
        record = self._settings.get(workspace_id)
        if record is None:
            return None
        return {
            "pk": record.pk,
            "enabled": record.enabled,
            "enabled_generators": list(record.enabled_generators),
        }

    def save_settings(
        self, *, workspace_id, tenant_id, enabled, enabled_generators
    ) -> SettingsSaveOutcome:
        previous = self._settings.get(workspace_id)
        record = ContextSettingsRecord(
            pk=previous.pk if previous else uuid.uuid4(),
            workspace_id=workspace_id,
            tenant_id=tenant_id,
            enabled=enabled,
            enabled_generators=list(enabled_generators),
        )
        self._settings[workspace_id] = record
        self.saved.append(record)
        return SettingsSaveOutcome(
            record=record,
            created=previous is None,
            previous_enabled=bool(previous.enabled) if previous else False,
        )

    def ensure_settings_for_rebuild(self, *, workspace_id, tenant_id):
        record = self._settings.get(workspace_id)
        if record is None:
            record = ContextSettingsRecord(
                pk=uuid.uuid4(),
                workspace_id=workspace_id,
                tenant_id=tenant_id,
                enabled=True,
                enabled_generators=["glossary"],
            )
            self._settings[workspace_id] = record
        self.ensured.append(workspace_id)
        return record

    def mark_projection_success(self, settings_pk, event_id) -> None:
        self.success_marks.append((settings_pk, event_id))

    def mark_projection_error(self, settings_pk, message) -> None:
        self.error_marks.append((settings_pk, message))

    def resolve_workspace_tenant_id(self, workspace_id):
        return self.tenant_id

    def rebuild_workspace(self, workspace_id) -> RebuildOutcome:
        self.rebuild_calls.append(workspace_id)
        if self.rebuild_outcome is not None:
            return self.rebuild_outcome
        return RebuildOutcome(workspace_id=workspace_id)


class TestResolverAndInjection:
    def test_default_port_is_postgres_adapter_and_cached(self):
        reset_context_graph_port()
        try:
            port = get_context_graph_port()
            assert isinstance(port, PostgresContextGraphAdapter)
            assert get_context_graph_port() is port
        finally:
            reset_context_graph_port()

    def test_override_context_manager_injects_and_restores(self):
        reset_context_graph_port()
        fake = InMemoryContextGraphPort()
        try:
            with override_context_graph_port(fake) as active:
                assert active is fake
                assert get_context_graph_port() is fake
            assert not isinstance(get_context_graph_port(), InMemoryContextGraphPort)
        finally:
            reset_context_graph_port()


class TestQueryPathWithInjectedPort:
    def test_get_related_serves_fake_edges_with_real_enrichment(self):
        from application.context_service import get_related

        tenant, workspace, ctx = seed_workspace("cg-port-related")
        try:
            req_a = seed_requirement(tenant, workspace, title="Alpha", uid="REQ-PA")
            req_b = seed_requirement(tenant, workspace, title="Beta shared", uid="REQ-PB")
            edge = SoftEdgeRecord(
                source_id=req_a.artifact_id,
                target_id=req_b.artifact_id,
                edge_kind="shares-term",
                origin="derived-glossary",
                confidence=1.0,
                evidence={"terms": [{"term_name": "Shared"}]},
            )
            fake = InMemoryContextGraphPort(tenant_id=tenant.id, edges=[edge])
            with override_context_graph_port(fake):
                result = get_related(req_a.artifact_id, ctx)

            assert result.scope == "workspace"
            assert result.truncated is False
            assert len(result.related) == 1
            hit = result.related[0]
            assert hit.artifact_id == str(req_b.artifact_id)
            # Enrichment still runs against the real artifact table.
            assert hit.title == "Beta shared"
            assert hit.edge_kind == "shares-term"
            assert hit.origin == "derived-glossary"
        finally:
            _clear()

    def test_get_context_uses_fake_edges_and_settings_for_staleness(self):
        from application.context_service import get_context

        tenant, workspace, ctx = seed_workspace("cg-port-context")
        try:
            req_a = seed_requirement(tenant, workspace, title="Alpha", uid="REQ-PCA")
            req_b = seed_requirement(tenant, workspace, title="Beta", uid="REQ-PCB")
            edge = SoftEdgeRecord(
                source_id=req_a.artifact_id,
                target_id=req_b.artifact_id,
                edge_kind="related",
                origin="derived-embedding",
                confidence=0.7,
            )
            settings_record = ContextSettingsRecord(
                pk=uuid.uuid4(),
                workspace_id=workspace.id,
                enabled=True,
                enabled_generators=["glossary"],
                last_event_id=uuid.uuid4(),
            )
            fake = InMemoryContextGraphPort(
                tenant_id=tenant.id,
                settings={workspace.id: settings_record},
                edges=[edge],
            )
            with override_context_graph_port(fake):
                result = get_context(req_a.artifact_id, ctx)

            assert result.stale is False
            assert any(
                s.artifact_id == str(req_b.artifact_id) for s in result.semantic
            )
        finally:
            _clear()

    def test_disabled_fake_settings_report_stale(self):
        from application.context_service import get_context

        tenant, workspace, ctx = seed_workspace("cg-port-stale")
        try:
            req = seed_requirement(tenant, workspace, title="Solo", uid="REQ-PCS")
            settings_record = ContextSettingsRecord(
                pk=uuid.uuid4(),
                workspace_id=workspace.id,
                enabled=False,
                enabled_generators=[],
            )
            fake = InMemoryContextGraphPort(
                tenant_id=tenant.id, settings={workspace.id: settings_record}
            )
            with override_context_graph_port(fake):
                result = get_context(req.artifact_id, ctx)
            assert result.stale is True
            assert result.semantic == []
        finally:
            _clear()


class TestSettingsAndRebuildWithInjectedPort:
    def test_update_settings_persists_via_fake_and_enqueues_rebuild(self):
        from application.context_service import update_settings

        tenant, workspace, ctx = seed_workspace("cg-port-update")
        admin = _admin_ctx(ctx, tenant)
        fake = InMemoryContextGraphPort(tenant_id=tenant.id)
        try:
            with (
                override_context_graph_port(fake),
                patch(
                    "context_graph.tasks.rebuild_workspace_graph_task.delay"
                ) as mock_delay,
            ):
                dto = update_settings(
                    workspace.id,
                    admin,
                    enabled=True,
                    enabled_generators=["glossary"],
                )
                mock_delay.assert_called_once_with(str(workspace.id))

            assert dto.enabled is True
            assert dto.enabled_generators == ["glossary"]
            assert workspace.id in fake._settings
            assert fake._settings[workspace.id].enabled is True

            # Re-saving enabled=True is not a False -> True transition.
            with (
                override_context_graph_port(fake),
                patch(
                    "context_graph.tasks.rebuild_workspace_graph_task.delay"
                ) as mock_delay_2,
            ):
                update_settings(
                    workspace.id,
                    admin,
                    enabled=True,
                    enabled_generators=["glossary"],
                )
                mock_delay_2.assert_not_called()
        finally:
            _clear()

    def test_unknown_generator_rejected_before_port_write(self):
        from application.base import ValidationError
        from application.context_service import update_settings

        tenant, workspace, ctx = seed_workspace("cg-port-badgen")
        admin = _admin_ctx(ctx, tenant)
        fake = InMemoryContextGraphPort(tenant_id=tenant.id)
        try:
            with override_context_graph_port(fake), pytest.raises(ValidationError):
                update_settings(
                    workspace.id,
                    admin,
                    enabled=True,
                    enabled_generators=["not-registered"],
                )
            assert fake._settings == {}
            assert fake.saved == []
        finally:
            _clear()

    def test_manual_rebuild_ensures_settings_via_fake_and_enqueues(self):
        from application.context_service import trigger_manual_rebuild

        tenant, workspace, ctx = seed_workspace("cg-port-rebuild")
        admin = _admin_ctx(ctx, tenant)
        fake = InMemoryContextGraphPort(tenant_id=tenant.id)
        try:
            with (
                override_context_graph_port(fake),
                patch(
                    "context_graph.tasks.rebuild_workspace_graph_task.delay"
                ) as mock_delay,
            ):
                trigger_manual_rebuild(workspace.id, admin)
                mock_delay.assert_called_once_with(str(workspace.id))
            assert fake.ensured == [workspace.id]
            assert fake._settings[workspace.id].enabled is True
            assert fake._settings[workspace.id].enabled_generators == ["glossary"]
        finally:
            _clear()

    def test_admin_ops_rebuild_delegates_to_injected_port(self):
        from context_graph.admin_ops import RebuildResult, rebuild_workspace_graph

        tenant, workspace, _ctx = seed_workspace("cg-port-adminops")
        outcome = RebuildOutcome(
            workspace_id=workspace.id,
            node_count=3,
            edge_count=2,
            artifacts_processed=3,
        )
        fake = InMemoryContextGraphPort(
            tenant_id=tenant.id, rebuild_outcome=outcome
        )
        try:
            with override_context_graph_port(fake):
                result = rebuild_workspace_graph(workspace.id)
            assert fake.rebuild_calls == [workspace.id]
            assert isinstance(result, RebuildResult)
            assert result.node_count == 3
            assert result.edge_count == 2
        finally:
            _clear()


class TestPostgresAdapterSettings:
    def test_missing_settings_returns_none_without_creating(self):
        from context_graph.models import WorkspaceContextSettings

        _tenant, workspace, _ctx = seed_workspace("cg-adapter-getempty")
        adapter = PostgresContextGraphAdapter()
        try:
            assert adapter.get_settings(workspace.id) is None
            assert adapter.load_projection_snapshot(workspace.id) is None
            assert not WorkspaceContextSettings.objects.filter(
                workspace_id=workspace.id
            ).exists()
        finally:
            _clear()

    def test_save_settings_create_update_and_snapshot_roundtrip(self):
        from context_graph.models import WorkspaceContextSettings

        tenant, workspace, _ctx = seed_workspace("cg-adapter-save")
        adapter = PostgresContextGraphAdapter()
        try:
            created = adapter.save_settings(
                workspace_id=workspace.id,
                tenant_id=tenant.id,
                enabled=False,
                enabled_generators=[],
            )
            assert created.created is True
            assert created.previous_enabled is False
            record = created.record
            assert record.enabled is False
            assert record.provider == "embedded"

            snapshot = adapter.load_projection_snapshot(workspace.id)
            assert snapshot is not None
            assert set(snapshot.keys()) == {"pk", "enabled", "enabled_generators"}
            assert snapshot["enabled"] is False
            assert snapshot["enabled_generators"] == []

            updated = adapter.save_settings(
                workspace_id=workspace.id,
                tenant_id=tenant.id,
                enabled=True,
                enabled_generators=["glossary"],
            )
            assert updated.created is False
            assert updated.previous_enabled is False
            assert updated.record.enabled is True
            assert updated.record.enabled_generators == ["glossary"]

            row = WorkspaceContextSettings.objects.get(workspace_id=workspace.id)
            assert row.enabled is True
        finally:
            _clear()

    def test_ensure_settings_creates_defaults_only_when_missing(self):
        tenant, workspace, _ctx = seed_workspace("cg-adapter-ensure")
        adapter = PostgresContextGraphAdapter()
        try:
            ensured = adapter.ensure_settings_for_rebuild(
                workspace_id=workspace.id, tenant_id=tenant.id
            )
            assert ensured.enabled is True
            assert ensured.enabled_generators == ["glossary"]

            again = adapter.ensure_settings_for_rebuild(
                workspace_id=workspace.id, tenant_id=tenant.id
            )
            assert again.pk == ensured.pk
        finally:
            _clear()

    def test_watermark_and_error_marks_update_row(self):
        tenant, workspace, _ctx = seed_workspace("cg-adapter-marks")
        row = seed_context_settings(tenant, workspace)
        adapter = PostgresContextGraphAdapter()
        event_id = uuid.uuid4()
        try:
            adapter.mark_projection_success(row.pk, event_id)
            row.refresh_from_db()
            assert row.last_event_id == event_id
            assert row.last_error == ""
            assert row.last_projected_at is not None

            adapter.mark_projection_error(row.pk, "boom")
            row.refresh_from_db()
            assert row.last_error == "boom"
        finally:
            _clear()


class TestPostgresAdapterEdgeQuery:
    def test_list_soft_edges_order_filters_and_limit(self):
        from context_graph.models import ContextEdge
        from persistence.models import Artifact

        tenant, workspace, _ctx = seed_workspace("cg-adapter-edges")
        adapter = PostgresContextGraphAdapter()
        try:
            art1 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            art2 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            art3 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            ContextEdge.objects.create(
                tenant=tenant,
                source=art1,
                target=art2,
                edge_kind="shares-term",
                origin="derived-glossary",
                confidence=1.0,
                generator="glossary-v1",
            )
            ContextEdge.objects.create(
                tenant=tenant,
                source=art3,
                target=art1,
                edge_kind="related",
                origin="derived-embedding",
                confidence=0.4,
                generator="vector-v1",
            )

            all_edges = adapter.list_soft_edges(art1.id, tenant.id)
            assert len(all_edges) == 2
            # Higher confidence first (APP-004 ordering).
            assert all_edges[0].edge_kind == "shares-term"
            assert all_edges[0].source_id == art1.id

            only_high = adapter.list_soft_edges(
                art1.id, tenant.id, min_confidence=0.5
            )
            assert len(only_high) == 1
            assert only_high[0].edge_kind == "shares-term"

            only_related = adapter.list_soft_edges(
                art1.id, tenant.id, edge_kinds=["related"]
            )
            assert len(only_related) == 1
            # The lower-confidence row stores art3 as source and art1 as
            # target; the record must report that orientation unchanged.
            assert only_related[0].source_id == art3.id
            assert only_related[0].target_id == art1.id

            limited = adapter.list_soft_edges(art1.id, tenant.id, limit=1)
            assert len(limited) == 1
        finally:
            _clear()


class TestPostgresAdapterRebuild:
    def test_rebuild_without_settings_row_is_error_and_creates_nothing(self):
        from context_graph.models import WorkspaceContextSettings

        _tenant, workspace, _ctx = seed_workspace("cg-adapter-rebuild-empty")
        _clear()  # mimic the worker: no ambient tenant before rebuild arms it
        adapter = PostgresContextGraphAdapter()

        result = adapter.rebuild_workspace(workspace.id)

        assert result.error != ""
        assert "No WorkspaceContextSettings" in result.error
        assert not WorkspaceContextSettings.unscoped.filter(
            workspace_id=workspace.id
        ).exists()

    def test_rebuild_unknown_workspace_returns_not_found(self):
        adapter = PostgresContextGraphAdapter()
        result = adapter.rebuild_workspace(uuid.uuid4())
        assert "not found" in result.error

    def test_default_adapter_happy_path_serves_related(self):
        """End-to-end default path after the port extraction: real glossary
        projector run -> Postgres adapter edge storage -> service read."""
        from application.context_service import get_related
        from application.event_bus import DomainEvent
        from context_graph.projector import ContextGraphProjector

        tenant, workspace, ctx = seed_workspace("cg-adapter-e2e")
        seed_context_settings(tenant, workspace, enabled_generators=["glossary"])
        seed_glossary_term(tenant, workspace, term="Autopilot")
        req_a = seed_requirement(
            tenant, workspace, title="Autopilot engage", uid="REQ-E2E-A"
        )
        req_b = seed_requirement(
            tenant, workspace, title="Autopilot disengage", uid="REQ-E2E-B"
        )
        event = DomainEvent(
            event_type="RequirementCreated",
            entity_id=req_a.id,
            workspace_id=workspace.id,
            payload={"artifact_id": str(req_a.artifact_id)},
        )
        try:
            ContextGraphProjector().handle_event(event)
            from persistence.tenancy import TenantContext

            TenantContext.set_tenant(tenant.id)
            result = get_related(req_a.artifact_id, ctx)
            assert len(result.related) == 1
            assert result.related[0].artifact_id == str(req_b.artifact_id)
        finally:
            _clear()


class TestPostgresAdapterProjection:
    def test_apply_generator_projection_upserts_and_cleans_stale_same_origin_only(self):
        from context_graph.models import ContextEdge
        from context_graph.types import ContextEdgeCandidate
        from persistence.models import Artifact

        tenant, workspace, _ctx = seed_workspace("cg-adapter-proj")
        adapter = PostgresContextGraphAdapter()
        try:
            a1 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            a2 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )
            a3 = Artifact.objects.create(
                tenant=tenant, workspace=workspace, artifact_type="Requirement"
            )

            # Foreign-origin row touching a1 must survive stale cleanup.
            foreign = ContextEdge.objects.create(
                tenant=tenant,
                source=a1,
                target=a3,
                edge_kind="manual",
                origin="other-origin",
                confidence=0.9,
                generator="other-v1",
            )

            # Initial projection for a1 from glossary origin: a1-a2.
            adapter.apply_generator_projection(
                artifact_id=a1.id,
                origin="derived-glossary",
                candidates=[
                    ContextEdgeCandidate(
                        source_id=a1.id,
                        target_id=a2.id,
                        edge_kind="shares-term",
                        origin="derived-glossary",
                        confidence=1.0,
                        generator="glossary-v1",
                        evidence={"terms": [{"term_name": "X"}]},
                    )
                ],
                tenant_id=tenant.id,
            )
            rows = list(ContextEdge.objects.filter(source_id=a1.id, target_id=a2.id))
            assert len(rows) == 1
            assert rows[0].evidence["terms"][0]["term_name"] == "X"

            # Reproject with no candidates for same origin+artifact => stale removed.
            adapter.apply_generator_projection(
                artifact_id=a1.id,
                origin="derived-glossary",
                candidates=[],
                tenant_id=tenant.id,
            )
            assert not ContextEdge.objects.filter(
                source_id=a1.id, target_id=a2.id, origin="derived-glossary"
            ).exists()
            # Foreign origin untouched.
            assert ContextEdge.objects.filter(id=foreign.id).exists()

            # Upsert updates evidence/confidence.
            adapter.apply_generator_projection(
                artifact_id=a1.id,
                origin="derived-glossary",
                candidates=[
                    ContextEdgeCandidate(
                        source_id=a1.id,
                        target_id=a2.id,
                        edge_kind="shares-term",
                        origin="derived-glossary",
                        confidence=0.5,
                        generator="glossary-v2",
                        evidence={"v": 2},
                    )
                ],
                tenant_id=tenant.id,
            )
            row = ContextEdge.objects.get(
                source_id=a1.id, target_id=a2.id, origin="derived-glossary"
            )
            assert row.confidence == 0.5
            assert row.generator == "glossary-v2"
            assert row.evidence == {"v": 2}
        finally:
            _clear()
