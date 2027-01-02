"""#2747 — Impact analysis enriched with memory and semantic neighbors.

Focused tests for the additive ``enrichment`` section of the impact-context
DTO: semantic neighbors from the workspace context graph, related memory
entries and related decisions. All sections are read-only, permission-filtered
and degrade to an explicit status/note + warning instead of failing the read.
"""
from __future__ import annotations

import uuid

import pytest
from django.utils import timezone

from application.change_request_impact_context_service import (
    MAX_RELATED_MEMORY,
    ChangeRequestImpactContextService,
)
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ItemPermission, ROLE_VIEWER, UserRole
from context_graph.models import ContextEdge, WorkspaceContextSettings
from memory.models import MemoryEntry, WorkspaceMemorySettings
from persistence.models import (
    Adr,
    Artifact,
    ChangeRequest,
    ChangeRequestAffectedItem,
    Requirement,
    Tenant,
    TraceLink,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_tenant():
    yield
    TenantContext.clear_tenant()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(
        name="enrich-tenant", slug=f"enrich-{uuid.uuid4().hex[:8]}"
    )


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(
            tenant=tenant, name="Enrich WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def user(tenant: Tenant) -> User:
    return User.objects.create(
        username=f"enrich-{uuid.uuid4().hex[:8]}",
        email=f"enrich-{uuid.uuid4().hex[:8]}@t.test",
        tenant=tenant,
    )


@pytest.fixture
def ctx(user: User, tenant: Tenant, workspace: Workspace) -> AuthContext:
    TenantContext.set_tenant(tenant.id)
    try:
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_VIEWER
        )
    finally:
        TenantContext.clear_tenant()
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_VIEWER,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
        scope="write",
    )


def _requirement(
    tenant: Tenant, workspace: Workspace, title: str, uid: str
) -> Requirement:
    TenantContext.set_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace=workspace,
            title=title,
            uid=uid,
        )
    finally:
        TenantContext.clear_tenant()


def _adr(
    tenant: Tenant, workspace: Workspace, title: str, uid: str
) -> Adr:
    TenantContext.set_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Adr"
        )
        return Adr.objects.create(
            tenant=tenant,
            artifact=artifact,
            workspace_id=workspace.id,
            title=title,
            description="decision",
            uid=uid,
        )
    finally:
        TenantContext.clear_tenant()


def _cr(tenant: Tenant, workspace: Workspace, title: str) -> ChangeRequest:
    TenantContext.set_tenant(tenant.id)
    try:
        return ChangeRequest.objects.create(
            tenant=tenant, workspace_id=workspace.id, title=title
        )
    finally:
        TenantContext.clear_tenant()


def _attach(
    tenant: Tenant, cr: ChangeRequest, requirement: Requirement
) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        ChangeRequestAffectedItem.objects.create(
            tenant=tenant,
            change_request=cr,
            item_id=str(requirement.artifact_id),
            change_action="modify",
        )
    finally:
        TenantContext.clear_tenant()


def _enable_context_graph(
    tenant: Tenant, workspace: Workspace, *, enabled: bool = True
) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        WorkspaceContextSettings.objects.create(
            tenant=tenant,
            workspace=workspace,
            enabled=enabled,
            enabled_generators=["glossary"],
        )
    finally:
        TenantContext.clear_tenant()


def _edge(
    tenant: Tenant, source: Artifact, target: Artifact
) -> None:
    TenantContext.set_tenant(tenant.id)
    try:
        ContextEdge.objects.create(
            tenant=tenant,
            source=source,
            target=target,
            edge_kind="shares-term",
            origin="derived-glossary",
            confidence=0.75,
            evidence={"term_name": "impact"},
            generator="glossary-v1",
        )
    finally:
        TenantContext.clear_tenant()


def _build(
    ctx: AuthContext, cr: ChangeRequest
) -> dict:
    TenantContext.set_tenant(ctx.tenant_id)
    try:
        return ChangeRequestImpactContextService().build(cr.id, ctx)
    finally:
        TenantContext.clear_tenant()


def _codes(payload: dict) -> set[str]:
    return {warning["code"] for warning in payload["warnings"]}


# ---------------------------------------------------------------------------
# Semantic neighbors
# ---------------------------------------------------------------------------


def test_semantic_neighbors_included_and_permission_filtered(
    tenant, workspace, user, ctx
):
    cr = _cr(tenant, workspace, "Change login flow")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-100")
    visible = _requirement(tenant, workspace, "Visible neighbor", "REQ-L1-101")
    hidden = _requirement(tenant, workspace, "Hidden neighbor", "REQ-L1-102")
    _attach(tenant, cr, root)

    TenantContext.set_tenant(tenant.id)
    try:
        foreign_ws = Workspace.objects.create(
            tenant=tenant, name="Other WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()
    foreign = _requirement(
        tenant, foreign_ws, "Foreign neighbor", "REQ-L1-103"
    )

    TenantContext.set_tenant(tenant.id)
    try:
        ItemPermission.objects.create(
            tenant=tenant,
            workspace=workspace,
            user=user,
            artifact_id=hidden.artifact_id,
            permission_level="none",
        )
        root_artifact = Artifact.objects.get(id=root.artifact_id)
        visible_artifact = Artifact.objects.get(id=visible.artifact_id)
        hidden_artifact = Artifact.objects.get(id=hidden.artifact_id)
        foreign_artifact = Artifact.objects.get(id=foreign.artifact_id)
    finally:
        TenantContext.clear_tenant()

    _enable_context_graph(tenant, workspace)
    _edge(tenant, root_artifact, visible_artifact)
    _edge(tenant, root_artifact, hidden_artifact)
    _edge(tenant, root_artifact, foreign_artifact)

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]

    assert enrichment["status"] == "ok"
    assert enrichment["degraded"] is False
    assert enrichment["semantic_neighbors_status"] == "ok"
    neighbors = enrichment["semantic_neighbors"]
    assert [n["artifact_id"] for n in neighbors] == [str(visible.artifact_id)]
    entry = neighbors[0]
    assert entry["title"] == "Visible neighbor"
    assert entry["artifact_type"] == "Requirement"
    assert entry["uid"] == "REQ-L1-101"
    assert entry["score"] == pytest.approx(0.75)
    assert entry["edge_kind"] == "shares-term"
    assert entry["source"] == "derived-glossary"
    assert entry["related_to_artifact_id"] == str(root.artifact_id)
    assert "semantic_neighbors_unavailable" not in _codes(payload)


def test_semantic_neighbors_disabled_context_graph_is_explicit(
    tenant, workspace, ctx
):
    cr = _cr(tenant, workspace, "Change without context graph")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-110")
    _attach(tenant, cr, root)

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]

    assert enrichment["semantic_neighbors"] == []
    assert enrichment["semantic_neighbors_status"] == "disabled"
    assert enrichment["semantic_neighbors_degraded"] is True
    assert "disabled" in enrichment["semantic_neighbors_note"].lower()
    assert enrichment["status"] == "degraded"
    assert enrichment["degraded"] is True
    assert "semantic_neighbors_unavailable" in _codes(payload)


def test_semantic_neighbors_failure_degrades_gracefully(
    tenant, workspace, ctx, monkeypatch
):
    cr = _cr(tenant, workspace, "Change failing graph")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-120")
    _attach(tenant, cr, root)
    _enable_context_graph(tenant, workspace)

    def _boom(root_ids, ctx):  # noqa: ANN001
        raise RuntimeError("context graph unavailable")

    monkeypatch.setattr(
        ChangeRequestImpactContextService,
        "_semantic_neighbor_rows",
        staticmethod(_boom),
    )

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]

    assert payload["contract_version"] == 1
    assert enrichment["semantic_neighbors"] == []
    assert enrichment["semantic_neighbors_status"] == "degraded"
    assert enrichment["semantic_neighbors_degraded"] is True
    assert "semantic_neighbors_unavailable" in _codes(payload)


# ---------------------------------------------------------------------------
# Related memory
# ---------------------------------------------------------------------------


def _memory(
    tenant: Tenant,
    workspace: Workspace,
    *,
    content: str,
    scope: str = "workspace",
    artifact: Artifact | None = None,
    confidence: float = 0.9,
    superseded_by: MemoryEntry | None = None,
) -> MemoryEntry:
    TenantContext.set_tenant(tenant.id)
    try:
        return MemoryEntry.objects.create(
            tenant=tenant,
            scope=scope,
            workspace=workspace if scope == "workspace" else None,
            artifact=artifact if scope == "artifact" else None,
            content=content,
            confidence=confidence,
            superseded_by=superseded_by,
        )
    finally:
        TenantContext.clear_tenant()


def test_related_memory_included_and_filtered(tenant, workspace, ctx):
    cr = _cr(tenant, workspace, "Login flow decision")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-130")
    _attach(tenant, cr, root)
    _enable_context_graph(tenant, workspace)

    TenantContext.set_tenant(tenant.id)
    try:
        root_artifact = Artifact.objects.get(id=root.artifact_id)
    finally:
        TenantContext.clear_tenant()

    matching = _memory(
        tenant,
        workspace,
        content="We decided the login flow uses OAuth device codes.",
        confidence=0.8,
    )
    artifact_scoped = _memory(
        tenant,
        workspace,
        content="Unrelated wording for the artifact.",
        scope="artifact",
        artifact=root_artifact,
        confidence=0.6,
    )
    _memory(
        tenant,
        workspace,
        content="Completely unrelated billing fact.",
        confidence=0.95,
    )
    superseded = _memory(
        tenant,
        workspace,
        content="Old login flow decision.",
        confidence=0.99,
    )
    replacement = _memory(
        tenant,
        workspace,
        content="Replacement login flow decision.",
        confidence=0.99,
    )
    TenantContext.set_tenant(tenant.id)
    try:
        MemoryEntry.objects.filter(id=superseded.id).update(
            superseded_by=replacement
        )
    finally:
        TenantContext.clear_tenant()

    TenantContext.set_tenant(tenant.id)
    try:
        foreign_ws = Workspace.objects.create(
            tenant=tenant, name="Memory WS", preset={"name": "standard"}
        )
    finally:
        TenantContext.clear_tenant()
    _memory(
        tenant,
        foreign_ws,
        content="Foreign login flow decision.",
        confidence=1.0,
    )

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]

    assert enrichment["related_memory_status"] == "ok"
    assert enrichment["related_memory_degraded"] is False
    entries = enrichment["related_memory"]
    ids = {entry["entry_id"] for entry in entries}
    assert str(matching.id) in ids
    assert str(artifact_scoped.id) in ids
    assert str(replacement.id) in ids
    assert str(superseded.id) not in ids
    assert all(
        "Foreign" not in entry["content"]
        and "completely unrelated" not in entry["content"].lower()
        and "unrelated wording" not in entry["content"].lower()
        for entry in entries
        if entry["entry_id"] != str(artifact_scoped.id)
    )
    # Artifact-scoped entries rank ahead of workspace-scoped matches.
    assert entries[0]["entry_id"] == str(artifact_scoped.id)
    assert entries[0]["scope"] == "artifact"
    assert entries[0]["artifact_id"] == str(root.artifact_id)
    assert entries[0]["confidence"] == pytest.approx(0.6)
    assert entries[0]["created_at"] is not None
    assert "source_event_id" in entries[0]
    assert len(entries) <= MAX_RELATED_MEMORY


def test_related_memory_disabled_and_failure_degrades(
    tenant, workspace, ctx, monkeypatch
):
    cr = _cr(tenant, workspace, "Change with disabled memory")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-140")
    _attach(tenant, cr, root)
    _enable_context_graph(tenant, workspace)

    TenantContext.set_tenant(tenant.id)
    try:
        WorkspaceMemorySettings.objects.create(
            tenant=tenant, workspace=workspace, enabled=False
        )
    finally:
        TenantContext.clear_tenant()

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]
    assert enrichment["related_memory"] == []
    assert enrichment["related_memory_status"] == "disabled"
    assert enrichment["related_memory_degraded"] is True
    assert "related_memory_unavailable" in _codes(payload)

    # Re-enable and force the lookup to fail.
    TenantContext.set_tenant(tenant.id)
    try:
        WorkspaceMemorySettings.objects.filter(workspace_id=workspace.id).update(
            enabled=True
        )
    finally:
        TenantContext.clear_tenant()

    def _boom(cr_arg, ctx_arg, root_ids):  # noqa: ANN001
        raise RuntimeError("memory backend unavailable")

    monkeypatch.setattr(
        ChangeRequestImpactContextService,
        "_related_memory_rows",
        staticmethod(_boom),
    )

    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]
    assert enrichment["related_memory"] == []
    assert enrichment["related_memory_status"] == "degraded"
    assert enrichment["related_memory_degraded"] is True
    assert "related_memory_unavailable" in _codes(payload)


# ---------------------------------------------------------------------------
# Related decisions + empty result
# ---------------------------------------------------------------------------


def test_related_decisions_include_trace_and_semantic_adrs(
    tenant, workspace, ctx
):
    cr = _cr(tenant, workspace, "Change architecture")
    root = _requirement(tenant, workspace, "Root", "REQ-L1-150")
    _attach(tenant, cr, root)
    traced_adr = _adr(tenant, workspace, "Use OAuth", "ADR-001")
    semantic_adr = _adr(tenant, workspace, "Use JWT", "ADR-002")
    _enable_context_graph(tenant, workspace)

    TenantContext.set_tenant(tenant.id)
    try:
        root_artifact = Artifact.objects.get(id=root.artifact_id)
        traced_adr_artifact = Artifact.objects.get(id=traced_adr.artifact_id)
        semantic_adr_artifact = Artifact.objects.get(id=semantic_adr.artifact_id)
        TraceLink.objects.create(
            tenant=tenant,
            source=root_artifact,
            target=traced_adr_artifact,
            link_type="relates-to",
        )
    finally:
        TenantContext.clear_tenant()
    _edge(tenant, root_artifact, semantic_adr_artifact)

    payload = _build(ctx, cr)
    decisions = payload["enrichment"]["related_decisions"]

    by_id = {d["artifact_id"]: d for d in decisions}
    assert str(traced_adr.artifact_id) in by_id
    assert str(semantic_adr.artifact_id) in by_id
    assert by_id[str(traced_adr.artifact_id)]["source"] == "trace_link"
    assert by_id[str(traced_adr.artifact_id)]["title"] == "Use OAuth"
    assert by_id[str(traced_adr.artifact_id)]["uid"] == "ADR-001"
    assert by_id[str(semantic_adr.artifact_id)]["source"] == "semantic_neighbor"
    assert by_id[str(semantic_adr.artifact_id)]["link_type"] == "shares-term"


def test_empty_change_without_findings_returns_safe_enrichment(
    tenant, workspace, ctx
):
    cr = _cr(tenant, workspace, "Empty change")
    payload = _build(ctx, cr)
    enrichment = payload["enrichment"]

    assert payload["findings"] == []
    assert enrichment["semantic_neighbors"] == []
    assert enrichment["related_memory"] == []
    assert enrichment["related_decisions"] == []
    assert set(enrichment) == {
        "status",
        "degraded",
        "note",
        "semantic_neighbors_status",
        "semantic_neighbors_degraded",
        "semantic_neighbors_note",
        "semantic_neighbors",
        "related_memory_status",
        "related_memory_degraded",
        "related_memory_note",
        "related_memory",
        "related_decisions_status",
        "related_decisions_degraded",
        "related_decisions_note",
        "related_decisions",
    }
    # Context graph is off -> semantic neighbors explicitly unavailable.
    assert enrichment["semantic_neighbors_status"] == "disabled"
    # Memory is on by default -> clean empty answer, no warning.
    assert enrichment["related_memory_status"] == "ok"
    assert "related_memory_unavailable" not in _codes(payload)
    assert timezone.is_aware(timezone.now())
