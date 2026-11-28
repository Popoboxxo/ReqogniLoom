"""S5.8 — the policy is a ceiling for the manual analysis trigger.

Spec 2026-11-28 §4.6 ("Policy als Obergrenze") / plan S5.8:

* a call parameter can only make the effective run **more** restrictive — it can
  never raise ``max_depth``/``max_nodes`` above the policy and never enable
  ``include_semantic``/``include_llm`` where the policy forbids them;
* every narrowed parameter is reported in ``policy.clamped``;
* the enforcement happens in the Layer-2 service (not in a transport), so REST
  and MCP cannot drift — this suite drives the service directly and inspects the
  *persisted run*, which is what the graph walk actually obeyed;
* a wrongly typed parameter is a ``ValidationError`` (400), not a silent
  coercion.

The unit-level clamping contract of :func:`clamp_parameters` itself is covered
by ``test_change_impact_policy.py``; here the question is whether the service
*uses* it end to end.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest

from application.base import ValidationError
from application.change_impact_analyze_service import ChangeImpactAnalyzeService
from application.models import ChangeImpactRun, ChangeRequest, ChangeRequestAffectedItem
from auth_tenancy.models import (
    PREFERENCE_SCOPE_WORKSPACE,
    PreferenceValue,
)
from persistence.models import Tenant, TraceLink, Workspace
from persistence.tests.factories import (
    editor_ctx,
    make_requirement,
    make_workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def tenant() -> Tenant:
    tenant = Tenant.objects.create(
        name=f"ceiling-{uuid.uuid4().hex[:8]}",
        slug=f"ceiling-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        yield tenant
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    return make_workspace(tenant, name="Ceiling WS")


def _set_policy(
    tenant: Tenant, workspace: Workspace, key: str, value: Any
) -> None:
    PreferenceValue.objects.create(
        tenant_id=tenant.id,
        scope=PREFERENCE_SCOPE_WORKSPACE,
        key=key,
        value=value,
        workspace=workspace,
    )


@pytest.fixture
def graph(tenant: Tenant, workspace: Workspace):
    """A 3-node ``derives-from`` chain rooted at the change set.

    ``r1`` is one hop from the root, ``r2`` two hops — so a depth ceiling is
    observable in the persisted findings, not just in the response.
    """
    root = make_requirement(workspace, title="root")
    first = make_requirement(workspace, title="hop 1")
    second = make_requirement(workspace, title="hop 2")
    TraceLink.objects.create(
        tenant=tenant, source=first.artifact, target=root.artifact,
        link_type="derives-from",
    )
    TraceLink.objects.create(
        tenant=tenant, source=second.artifact, target=first.artifact,
        link_type="derives-from",
    )
    cr = ChangeRequest.objects.create(
        tenant=tenant, workspace_id=workspace.id, title="Ceiling CR",
        change_reason="ceiling test",
    )
    ChangeRequestAffectedItem.objects.create(
        tenant=tenant, change_request=cr, item_id=str(root.artifact_id)
    )
    return cr, root, first, second


@pytest.fixture
def service() -> ChangeImpactAnalyzeService:
    return ChangeImpactAnalyzeService()


def _analyze(service, cr, ctx, **kwargs):
    return service.analyze(cr.id, ctx, **kwargs)


def _finding_ids(response: dict[str, Any]) -> set[str]:
    return {finding["artifact_id"] for finding in response["findings"]}


# ---------------------------------------------------------------------------
# Numeric caps
# ---------------------------------------------------------------------------


class TestNumericCaps:
    def test_depth_request_above_the_policy_is_clamped_to_it(
        self, tenant, workspace, graph, service
    ):
        cr, _root, first, second = graph
        _set_policy(tenant, workspace, "change_impact.max_depth", "1")
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(
            service, cr, ctx, max_depth=6, max_nodes=200
        )

        assert response["policy"]["clamped"] == ["max_depth"]
        assert response["policy"]["effective"]["change_impact.max_depth"] == 1
        # The walk obeyed the ceiling: hop 2 was never visited.
        assert _finding_ids(response) == {str(first.artifact_id)}
        assert str(second.artifact_id) not in _finding_ids(response)

    def test_nodes_request_above_the_policy_is_clamped(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        _set_policy(tenant, workspace, "change_impact.max_nodes", "100")
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, max_nodes=500)

        assert response["policy"]["clamped"] == ["max_nodes"]
        assert response["policy"]["effective"]["change_impact.max_nodes"] == 100

    def test_more_restrictive_request_is_honoured_without_a_clamp(
        self, tenant, workspace, graph, service
    ):
        cr, _root, first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, max_depth=1)

        assert response["policy"]["clamped"] == []
        assert _finding_ids(response) == {str(first.artifact_id)}

    def test_a_hard_cap_bounds_even_a_permissive_policy(
        self, tenant, workspace, graph, service
    ):
        """A legacy policy row above the hard cap cannot widen the walk."""
        cr, _root, _first, _second = graph
        # 6 is the largest documented choice; the hard cap is the same value,
        # so request 99 must still land on it.
        _set_policy(tenant, workspace, "change_impact.max_depth", "6")
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, max_depth=99)

        assert response["policy"]["clamped"] == ["max_depth"]
        assert response["policy"]["effective"]["change_impact.max_depth"] == 6


# ---------------------------------------------------------------------------
# Feature flags
# ---------------------------------------------------------------------------


class TestFeatureFlags:
    def test_request_cannot_enable_semantic_edges_forbidden_by_policy(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, include_semantic=True)

        assert response["policy"]["clamped"] == ["include_semantic"]
        run = ChangeImpactRun.objects.get(id=response["run"]["id"])
        assert run.include_semantic is False

    def test_request_cannot_enable_llm_annotation_forbidden_by_policy(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, include_llm=True)

        assert response["policy"]["clamped"] == ["include_llm"]
        run = ChangeImpactRun.objects.get(id=response["run"]["id"])
        assert run.llm_used is False

    def test_policy_allows_but_request_declines_without_a_clamp(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        _set_policy(tenant, workspace, "change_impact.semantic_edges", True)
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx, include_semantic=False)

        assert response["policy"]["clamped"] == []
        run = ChangeImpactRun.objects.get(id=response["run"]["id"])
        assert run.include_semantic is False

    def test_policy_flag_applies_when_the_call_is_silent(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        _set_policy(tenant, workspace, "change_impact.semantic_edges", True)
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(service, cr, ctx)

        assert response["policy"]["clamped"] == []
        run = ChangeImpactRun.objects.get(id=response["run"]["id"])
        assert run.include_semantic is True


# ---------------------------------------------------------------------------
# Clamping list completeness + invalid types
# ---------------------------------------------------------------------------


class TestClampingList:
    def test_every_narrowed_parameter_is_reported_sorted(
        self, tenant, workspace, graph, service
    ):
        cr, _root, _first, _second = graph
        _set_policy(tenant, workspace, "change_impact.max_depth", "1")
        _set_policy(tenant, workspace, "change_impact.max_nodes", "100")
        ctx = editor_ctx(tenant, workspace)

        response = _analyze(
            service,
            cr,
            ctx,
            max_depth=6,
            max_nodes=500,
            include_semantic=True,
            include_llm=True,
        )

        assert response["policy"]["clamped"] == [
            "include_llm",
            "include_semantic",
            "max_depth",
            "max_nodes",
        ]
        codes = [w["code"] for w in response["warnings"]]
        # A depth cap legitimately truncates the walk (spec §4.3), so
        # ``graph_truncated`` may accompany the clamped report.
        assert "policy_clamped" in codes
        assert set(codes) <= {"policy_clamped", "graph_truncated"}

    @pytest.mark.parametrize("bad", ["4", 4.0, True, [4]])
    def test_non_integer_depth_is_a_validation_error(
        self, tenant, workspace, graph, service, bad
    ):
        cr, _root, _first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        with pytest.raises(ValidationError):
            _analyze(service, cr, ctx, max_depth=bad)

        assert not ChangeImpactRun.objects.filter(change_request=cr).exists()

    @pytest.mark.parametrize("bad", ["true", 1, 0])
    def test_non_boolean_flag_is_a_validation_error(
        self, tenant, workspace, graph, service, bad
    ):
        cr, _root, _first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        with pytest.raises(ValidationError):
            _analyze(service, cr, ctx, include_semantic=bad)

        assert not ChangeImpactRun.objects.filter(change_request=cr).exists()

    @pytest.mark.parametrize("bad", ["1", 1.5, True])
    def test_non_integer_expected_version_is_a_validation_error(
        self, tenant, workspace, graph, service, bad
    ):
        cr, _root, _first, _second = graph
        ctx = editor_ctx(tenant, workspace)

        with pytest.raises(ValidationError):
            _analyze(service, cr, ctx, expected_change_set_version=bad)
