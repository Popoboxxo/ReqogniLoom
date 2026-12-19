"""Dual-write helper: keep ``Allocation`` and the ``allocated-to`` edge in sync.

ADR-028: the edge stays the graph truth (coverage, baselines, audit, MCP read
it), the object carries status/release/primary. Every writer of an
``allocated-to`` edge goes through one of the two helpers here, so the
invariant "active allocation <-> edge" holds for the service paths.

``revoked`` rows are the archive: revoking removes the edge and keeps the row
for the audit trail.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from persistence.models import Allocation


def sync_allocation_for_edge(
    *,
    requirement_artifact_id: UUID,
    element_artifact_id: UUID,
    tenant_id: UUID | None = None,
    is_primary: bool | None = None,
) -> "Allocation | None":
    """Create (or return) the active allocation behind a new edge.

    Returns ``None`` when the requirement artifact has no workspace row yet —
    a defensive branch for half-created artifacts during imports; the edge then
    exists without a status and the consistency check reports it. Also returns
    ``None`` when no tenant can be resolved (no ``tenant_id`` argument and no
    thread-local context): the read is never performed unscoped (H-126).
    """
    from persistence.models import Allocation, AllocationStatus, Artifact
    from persistence.tenancy import TenantContext

    # H-126: never read the Artifact table unscoped. An explicit tenant_id
    # wins; otherwise the thread-local context (armed by the request) is the
    # tenant. With neither, there is nothing to scope the read with -- an
    # unscoped lookup by id could return another tenant's artifact and seed a
    # cross-tenant Allocation. Fail closed: the edge still exists and the
    # consistency check reports the missing allocation.
    effective_tenant_id = tenant_id
    if effective_tenant_id is None and TenantContext.is_set():
        effective_tenant_id = TenantContext.get_tenant()
    if effective_tenant_id is None:
        return None

    # ``unscoped`` on purpose: the caller may run without a thread-local tenant
    # (unit tests, import bootstrap) while the link row already carries the
    # tenant. Filtering by the effective tenant keeps the read tenant-safe.
    requirement_artifact = (
        Artifact.unscoped.filter(
            id=requirement_artifact_id, tenant_id=effective_tenant_id
        )
        .only("id", "tenant_id", "workspace_id")
        .first()
    )
    if requirement_artifact is None:
        return None

    active = [AllocationStatus.DRAFT, AllocationStatus.RELEASED]
    existing = Allocation.objects.filter(
        requirement_artifact_id=requirement_artifact_id,
        element_artifact_id=element_artifact_id,
        status__in=active,
    ).first()
    if existing is not None:
        return existing

    if is_primary is None:
        # D9: the first active allocation of a requirement leads; further ones
        # are secondary until the user marks one explicitly.
        is_primary = not Allocation.objects.filter(
            requirement_artifact_id=requirement_artifact_id,
            status__in=active,
        ).exists()

    from django.db import IntegrityError, transaction

    try:
        with transaction.atomic():
            return Allocation.objects.create(
                tenant_id=requirement_artifact.tenant_id,
                workspace_id=requirement_artifact.workspace_id,
                requirement_artifact_id=requirement_artifact_id,
                element_artifact_id=element_artifact_id,
                status=AllocationStatus.DRAFT,
                is_primary=is_primary,
            )
    except IntegrityError:
        # A concurrent writer won the unique constraint: return its row.
        return Allocation.objects.filter(
            requirement_artifact_id=requirement_artifact_id,
            element_artifact_id=element_artifact_id,
            status__in=active,
        ).first()


def revoke_allocation_for_edge(
    *,
    requirement_artifact_id: UUID,
    element_artifact_id: UUID,
    reason: str,
) -> int:
    """Archive the active allocation behind a removed edge. Returns row count."""
    from django.utils import timezone

    from persistence.models import Allocation, AllocationStatus

    return Allocation.objects.filter(
        requirement_artifact_id=requirement_artifact_id,
        element_artifact_id=element_artifact_id,
        status__in=[AllocationStatus.DRAFT, AllocationStatus.RELEASED],
    ).update(
        status=AllocationStatus.REVOKED,
        revoked_at=timezone.now(),
        revocation_reason=reason,
        is_primary=False,
    )


def revoke_allocations_for_requirement(
    *, requirement_artifact_id: UUID, reason: str
) -> int:
    """Archive every active allocation of one requirement (replace/deallocate)."""
    from django.utils import timezone

    from persistence.models import Allocation, AllocationStatus

    return Allocation.objects.filter(
        requirement_artifact_id=requirement_artifact_id,
        status__in=[AllocationStatus.DRAFT, AllocationStatus.RELEASED],
    ).update(
        status=AllocationStatus.REVOKED,
        revoked_at=timezone.now(),
        revocation_reason=reason,
        is_primary=False,
    )
