"""H-126: ``sync_allocation_for_edge`` never reads Artifact unscoped.

The helper runs without a guaranteed thread-local tenant (unit tests, import
bootstrap), so its Artifact lookup used to be tenant-filtered only when the
caller passed ``tenant_id``. A lookup by id alone could return another
tenant's artifact and seed a cross-tenant Allocation. These tests pin the
fail-closed scoping: explicit tenant > thread-local tenant > no read at all.
"""

from __future__ import annotations

import pytest

from application.allocation_sync import sync_allocation_for_edge
from persistence.models import Allocation, Artifact, Tenant, Workspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_tenant_context():
    TenantContext.clear_tenant()
    yield
    TenantContext.clear_tenant()


@pytest.fixture
def tenant() -> Tenant:
    return Tenant.objects.create(name="Alloc Sync Tenant", slug="alloc-sync")


@pytest.fixture
def other_tenant() -> Tenant:
    return Tenant.objects.create(name="Other Alloc Tenant", slug="alloc-sync-other")


@pytest.fixture
def workspace(tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(tenant.id)
    try:
        return Workspace.objects.create(tenant=tenant, name="Alloc-Sync-WS")
    finally:
        TenantContext.clear_tenant()


@pytest.fixture
def other_workspace(other_tenant: Tenant) -> Workspace:
    TenantContext.set_tenant(other_tenant.id)
    try:
        return Workspace.objects.create(tenant=other_tenant, name="Other-Alloc-WS")
    finally:
        TenantContext.clear_tenant()


def _artifact(tenant: Tenant, workspace: Workspace, artifact_type: str) -> Artifact:
    TenantContext.set_tenant(tenant.id)
    try:
        return Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type=artifact_type
        )
    finally:
        TenantContext.clear_tenant()


def test_explicit_tenant_scopes_the_artifact_read(tenant, workspace):
    requirement = _artifact(tenant, workspace, "Requirement")
    element = _artifact(tenant, workspace, "ArchitectureElement")

    TenantContext.set_tenant(tenant.id)
    allocation = sync_allocation_for_edge(
        requirement_artifact_id=requirement.id,
        element_artifact_id=element.id,
        tenant_id=tenant.id,
    )

    assert allocation is not None
    assert allocation.requirement_artifact_id == requirement.id


def test_thread_local_tenant_scopes_without_an_explicit_tenant(tenant, workspace):
    requirement = _artifact(tenant, workspace, "Requirement")
    element = _artifact(tenant, workspace, "ArchitectureElement")

    TenantContext.set_tenant(tenant.id)
    allocation = sync_allocation_for_edge(
        requirement_artifact_id=requirement.id,
        element_artifact_id=element.id,
    )

    assert allocation is not None
    assert allocation.requirement_artifact_id == requirement.id


def test_cross_tenant_artifact_is_never_read(
    tenant, workspace, other_workspace
):
    foreign = _artifact(other_workspace.tenant, other_workspace, "Requirement")
    element = _artifact(tenant, workspace, "ArchitectureElement")

    TenantContext.set_tenant(tenant.id)
    allocation = sync_allocation_for_edge(
        requirement_artifact_id=foreign.id,
        element_artifact_id=element.id,
        tenant_id=tenant.id,
    )

    assert allocation is None
    assert not Allocation.objects.filter(
        requirement_artifact_id=foreign.id
    ).exists()


def test_thread_local_tenant_never_reads_another_tenants_artifact(
    tenant, workspace, other_workspace
):
    """The sharper variant: no explicit ``tenant_id``, only the thread-local.

    Without tenant scoping on the Artifact read, this returned the other
    tenant's artifact and created an Allocation stamped with *its* tenant
    while the request ran under this one.
    """
    foreign = _artifact(other_workspace.tenant, other_workspace, "Requirement")
    element = _artifact(tenant, workspace, "ArchitectureElement")

    TenantContext.set_tenant(tenant.id)
    allocation = sync_allocation_for_edge(
        requirement_artifact_id=foreign.id,
        element_artifact_id=element.id,
    )

    assert allocation is None
    assert not Allocation.objects.filter(
        requirement_artifact_id=foreign.id
    ).exists()


def test_no_resolvable_tenant_fails_closed_without_reading(tenant, workspace):
    requirement = _artifact(tenant, workspace, "Requirement")
    element = _artifact(tenant, workspace, "ArchitectureElement")

    # No explicit tenant and no thread-local context: no read, no allocation.
    assert (
        sync_allocation_for_edge(
            requirement_artifact_id=requirement.id,
            element_artifact_id=element.id,
        )
        is None
    )

    TenantContext.set_tenant(tenant.id)
    try:
        assert not Allocation.objects.filter(
            requirement_artifact_id=requirement.id
        ).exists()
    finally:
        TenantContext.clear_tenant()
