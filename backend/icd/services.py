"""
IcdManagement — Public Service Facade (ARCH-L1-014).

leaf_id: COMP-ICD-001
req_id:  REQ-L1-028, REQ-L2-ICD-001 through REQ-L2-ICD-006
arch_id: ARCH-L1-014

This module is the ONLY public import surface for downstream consumers
(ApplicationService, BaselineService). All IcdManagement operations are
accessed through these functions.

Public import paths:
    from icd.services import (
        create_icd,
        update_icd,
        validate_compatibility,
        get_icd_history,
        get_icd_versions,
    )
    from icd.services import IcdCreateDTO, IcdUpdateDTO, IcdResult, ValidationResult

Interfaces:
  IF-L1-037 (ApplicationService): create_icd, update_icd,
                                   validate_compatibility, get_icd_history
  IF-L1-038 (BaselineService):    get_icd_versions(workspace_id)

Datenmodell-Konsolidierung Task 28c-2 retired ``IcdVersion``: the history
readers return :class:`icd.models.IcdRevision` (a by-value read model over
``persistence.ArtifactVersion``) instead of ORM rows.
"""
from __future__ import annotations

import uuid
from typing import Any

from application.event_bus import publish_entity_event
from application.models import DomainEventOutbox
from auth_tenancy.context import AuthContext
from icd.contract_validator import ValidationResult
from icd.icd_manager import (
    IcdConflictError,
    IcdCreateDTO,
    IcdPgVectorUnavailableError,
    IcdResult,
    IcdUpdateDTO,
    SimilarIcdDTO,
    get_manager,
)
from icd.icd_parameter_service import (
    IcdParameterCreateDTO,
    IcdParameterNotFoundError,
    IcdParameterUpdateDTO,
    get_parameter_service,
)
from icd.models import Icd, IcdParameter, IcdRevision
from application.reaction_rules.writes import (
    before_delete,
)

# ---------------------------------------------------------------------------
# IF-L1-037: ApplicationService CRUD
# ---------------------------------------------------------------------------


def get_icd(icd_id: uuid.UUID, tenant_id: uuid.UUID) -> Icd:
    """Return a single tenant-scoped ICD by id (REQ-066).

    Encapsulates the tenant-scoped ORM lookup so REST views stay ORM-free.

    Args:
        icd_id:    UUID of the target Icd.
        tenant_id: Active tenant primary key (isolation boundary).

    Returns:
        The matching :class:`Icd` instance.

    Raises:
        Icd.DoesNotExist: When no ICD with the given id exists for the tenant.

    req_id: REQ-066, REQ-L2-ICD-001
    leaf_id: COMP-ICD-001
    """
    return Icd.objects.select_related("artifact").get(id=icd_id, tenant_id=tenant_id)


def list_icds(
    workspace_id: uuid.UUID,
    tenant_id: uuid.UUID,
    *,
    include_deleted: bool = False,
) -> list[Icd]:
    """Return all ICDs for a workspace, tenant-scoped (ADR-01 facade).

    Encapsulates the tenant-scoped ORM lookup so REST views stay ORM-free
    (SA-19 — REST layer must not query models directly).

    Args:
        workspace_id: UUID of the owning workspace.
        tenant_id:    Active tenant primary key (isolation boundary).
        include_deleted: Include soft-deleted ICDs (default False, #1381).

    Returns:
        List of Icd ORM objects, newest first.

    req_id: REQ-066, REQ-L2-ICD-001
    leaf_id: COMP-ICD-001
    """
    qs = Icd.objects.select_related("artifact").filter(
        workspace_id=workspace_id, tenant_id=tenant_id
    )
    if not include_deleted:
        from workflow.services import outdated_item_ids

        qs = qs.exclude(id__in=outdated_item_ids("Icd", tenant_id=tenant_id))
    return list(qs.order_by("-created_at"))


def delete_icd(
    icd_id: uuid.UUID,
    tenant_id: uuid.UUID,
    *,
    ctx: AuthContext,
    change_reason: str = "",
) -> None:
    """Soft-delete a tenant-scoped ICD (REQ-066, #1381).

    Datenmodell-Konsolidierung Phase 4 (Decision D-3): the ICD is no longer
    hard-deleted. It routes through ``workflow.services.outdate()`` like every
    other artifact type, so the row, its parameters and its contract history
    stay available and ``reactivate_icd`` can restore it. The ``ICD_DELETED``
    index event still fires — for the artifact indexer a soft-delete is a
    delete.

    Args:
        icd_id:    UUID of the Icd to delete.
        tenant_id: Active tenant primary key (isolation boundary).
        ctx:       AuthContext (the actor recorded by ``outdate``).
        change_reason: Optional audit reason.

    Raises:
        Icd.DoesNotExist: When no ICD with the given id exists for the tenant.

    req_id: REQ-066, REQ-L2-ICD-001
    leaf_id: COMP-ICD-001
    """
    from django.db import transaction

    with transaction.atomic():
        icd = Icd.objects.get(id=icd_id, tenant_id=tenant_id)
        workspace_id = icd.workspace_id
        from workflow.definition_store import WorkflowDefinitionError
        from workflow.services import outdate

        before_delete(ctx, icd.artifact_id)
        try:
            outdate(
                item_id=icd.id,
                item_type="Icd",
                workspace_id=workspace_id,
                ctx=ctx,
                reason=change_reason,
            )
        except WorkflowDefinitionError:
            # A workspace provisioned before the Icd workflow existed has no
            # definition for ``outdate``'s lazy state init. The D-3 flag on the
            # backing Artifact is the only state the read projection needs, so
            # write it directly instead of failing the delete.
            if icd.artifact_id is not None:
                icd.artifact.lifecycle_status = "outdated"
                icd.artifact.save(
                    update_fields=["lifecycle_status", "modified_at"]
                )
        # Plan A, T-A2-4: index hook. Soft-delete is still a delete for the
        # indexer, so the event must carry the workspace the row lives in.
        publish_entity_event(
            DomainEventOutbox.EventType.ICD_DELETED,
            entity_id=icd.id,
            workspace_id=workspace_id,
        )


def reactivate_icd(
    icd_id: uuid.UUID,
    tenant_id: uuid.UUID,
    *,
    ctx: AuthContext,
) -> Icd:
    """Restore a soft-deleted ICD (REQ-066, #1381).

    Raises:
        Icd.DoesNotExist: When no ICD with the given id exists for the tenant.
    """
    from workflow.services import reactivate

    icd = Icd.objects.get(id=icd_id, tenant_id=tenant_id)
    reactivate(
        item_id=icd.id,
        item_type="Icd",
        workspace_id=icd.workspace_id,
        ctx=ctx,
    )
    return icd


def create_icd(payload: IcdCreateDTO) -> IcdResult:
    """Create a new ICD at revision 1 with a 'decomposes' TraceLink.

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        payload: IcdCreateDTO containing all required fields.

    Returns:
        IcdResult with the persisted Icd and its revision-1 IcdRevision.

    Raises:
        ValueError: Syntax validation failure on the payload.

    req_id: REQ-L2-ICD-001, REQ-L2-ICD-002, REQ-L2-ICD-004
    leaf_id: COMP-ICD-001
    """
    return get_manager().create_icd(payload)


def update_icd(
    icd_id: uuid.UUID, payload: IcdUpdateDTO, tenant_id: uuid.UUID
) -> IcdResult:
    """Overwrite the ICD contract with breaking-change detection.

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    The returned IcdResult.validation_result indicates whether the update
    introduced breaking changes (is_breaking=True). Breaking changes are also
    logged to the AuditLog asynchronously (IF-L1-041).

    Args:
        icd_id:  UUID of the Icd to update.
        payload: IcdUpdateDTO with fields to change (None = keep current).
        tenant_id: Active tenant UUID (row-level isolation).

    Returns:
        IcdResult with the new IcdRevision and validation_result populated.

    Raises:
        Icd.DoesNotExist: When no ICD with the given id is found for this tenant.
        ValueError: Syntax validation failure on the merged payload.

    req_id: REQ-L2-ICD-001, REQ-L2-ICD-003, REQ-L2-ICD-006
    leaf_id: COMP-ICD-001
    """
    return get_manager().update_icd(icd_id=icd_id, payload=payload, tenant_id=tenant_id)


def validate_compatibility(
    icd_id: uuid.UUID,
    new_payload: dict[str, Any],
    tenant_id: uuid.UUID,
) -> ValidationResult:
    """Dry-run compatibility check for a proposed ICD update.

    IF-L1-037. Does NOT persist any data.

    Args:
        icd_id:      UUID of the target Icd.
        new_payload: Dict with proposed contract fields.
        tenant_id: Active tenant UUID (row-level isolation).

    Returns:
        ValidationResult with is_breaking and breaking_changes populated.

    req_id: REQ-L2-ICD-003
    leaf_id: COMP-ICD-001
    """
    return get_manager().validate_compatibility(
        icd_id=icd_id, new_payload=new_payload, tenant_id=tenant_id
    )


def get_icd_history(icd_id: uuid.UUID, tenant_id: uuid.UUID) -> list[IcdRevision]:
    """Return all contract revisions of the given ICD, oldest-first.

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        icd_id: UUID of the target Icd.
        tenant_id: Active tenant UUID (row-level isolation).

    Returns:
        List of IcdRevision objects ordered by version_number ascending.

    req_id: REQ-L2-ICD-001
    leaf_id: COMP-ICD-001
    """
    return get_manager().get_icd_history(icd_id=icd_id, tenant_id=tenant_id)


# ---------------------------------------------------------------------------
# IF-L1-038: BaselineService snapshot
# ---------------------------------------------------------------------------


def get_icd_versions(workspace_id: uuid.UUID) -> list[IcdRevision]:
    """Return the current contract revision of each ICD in a workspace.

    IF-L1-038 (BaselineService → IcdManagementSystem).

    Used by BaselineService to capture a point-in-time snapshot of all
    interface contracts in a workspace.

    Args:
        workspace_id: UUID of the workspace to snapshot.

    Returns:
        List of IcdRevision objects (one per ICD with recorded content).

    req_id: REQ-L2-ICD-005
    leaf_id: COMP-ICD-001
    """
    return get_manager().get_icd_versions(workspace_id=workspace_id)


# ---------------------------------------------------------------------------
# REQ-L2-VS-004: semantic similarity search
# ---------------------------------------------------------------------------


def find_similar_icds(
    icd_id: uuid.UUID,
    tenant_id: uuid.UUID,
    limit: int = 10,
    workspace_id: uuid.UUID | None = None,
    ctx: AuthContext | None = None,
) -> list[SimilarIcdDTO]:
    """Return the ICDs most semantically similar to *icd_id*.

    IF-L1-037. Cosine-distance nearest-neighbour search over the Icd
    embedding column, tenant-scoped and excluding the query ICD.

    Args:
        icd_id: Query ICD (must have a non-null embedding).
        tenant_id: Tenant scope.
        limit: Max results (clamped to 1..50, default 10).
        workspace_id: Workspace of the query ICD (T-A2-8). With it the optional
            Qdrant backend addresses the per-workspace alias; without it the
            call degrades to pgvector with
            ``degraded_reason="no_workspace_scope"`` instead of raising.
        ctx: Caller identity for the QR-S07 READ gate (T-A2-8).

    Raises:
        Icd.DoesNotExist: The query ICD does not exist.
        ValueError: The query ICD has no embedding.
        IcdPgVectorUnavailableError: pgvector package/extension unavailable.

    req_id: REQ-L2-VS-004
    leaf_id: COMP-ICD-001
    """
    return get_manager().find_similar_icds(
        icd_id=icd_id,
        tenant_id=tenant_id,
        limit=limit,
        workspace_id=workspace_id,
        ctx=ctx,
    )


# ---------------------------------------------------------------------------
# REQ-L2-ICD-002: structured Icd contract parameters (COMP-ICD-001)
# ---------------------------------------------------------------------------


def create_icd_parameter(
    payload: IcdParameterCreateDTO, tenant_id: uuid.UUID
) -> IcdParameter:
    """Create a structured parameter on an ICD.

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        payload: IcdParameterCreateDTO with all fields for the new parameter.
        tenant_id: Active tenant primary key (isolation boundary).

    Returns:
        Persisted IcdParameter instance.

    Raises:
        ValueError: When the parameter name is blank.
        Icd.DoesNotExist: When the target Icd is not found.

    req_id: REQ-L2-ICD-002
    leaf_id: COMP-ICD-001
    """
    return get_parameter_service().create_parameter(
        icd_id=payload.icd_id,
        name=payload.name,
        tenant_id=tenant_id,
        unit=payload.unit,
        data_type=payload.data_type,
        direction=payload.direction,
        description=payload.description,
        min_value=payload.min_value,
        max_value=payload.max_value,
        nominal_value=payload.nominal_value,
        tolerance=payload.tolerance,
        ordering=payload.ordering,
    )


def update_icd_parameter(
    parameter_id: uuid.UUID,
    payload: IcdParameterUpdateDTO,
    tenant_id: uuid.UUID,
) -> IcdParameter:
    """Update an existing IcdParameter in place (``None`` fields keep current value).

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        parameter_id: UUID of the IcdParameter to update.
        payload: IcdParameterUpdateDTO with fields to change.
        tenant_id: Active tenant primary key (isolation boundary).

    Returns:
        Updated IcdParameter instance.

    Raises:
        ValueError: When ``name`` is provided but blank.
        IcdParameterNotFoundError: When no matching parameter exists.

    req_id: REQ-L2-ICD-002
    leaf_id: COMP-ICD-001
    """
    return get_parameter_service().update_parameter(
        parameter_id=parameter_id,
        tenant_id=tenant_id,
        name=payload.name,
        unit=payload.unit,
        data_type=payload.data_type,
        direction=payload.direction,
        description=payload.description,
        min_value=payload.min_value,
        max_value=payload.max_value,
        nominal_value=payload.nominal_value,
        tolerance=payload.tolerance,
        ordering=payload.ordering,
    )


def delete_icd_parameter(parameter_id: uuid.UUID, tenant_id: uuid.UUID) -> None:
    """Delete an IcdParameter.

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        parameter_id: UUID of the IcdParameter to delete.
        tenant_id: Active tenant primary key (isolation boundary).

    Raises:
        IcdParameterNotFoundError: When no matching parameter exists.

    req_id: REQ-L2-ICD-002
    leaf_id: COMP-ICD-001
    """
    get_parameter_service().delete_parameter(
        parameter_id=parameter_id, tenant_id=tenant_id
    )


def list_icd_parameters(icd_id: uuid.UUID, tenant_id: uuid.UUID):
    """Return all IcdParameters of an ICD's current contract (tenant-scoped).

    IF-L1-037 (ApplicationService → IcdManagementSystem).

    Args:
        icd_id: UUID of the target Icd.
        tenant_id: Active tenant primary key (isolation boundary).

    Returns:
        QuerySet of IcdParameter ordered by ``ordering`` then ``name``.

    req_id: REQ-L2-ICD-002
    leaf_id: COMP-ICD-001
    """
    return get_parameter_service().list_parameters(
        icd_id=icd_id, tenant_id=tenant_id
    )


# ---------------------------------------------------------------------------
# Re-exports for downstream consumers
# ---------------------------------------------------------------------------

__all__ = [
    # Service functions
    "create_icd",
    "get_icd",
    "delete_icd",
    "reactivate_icd",
    "update_icd",
    "validate_compatibility",
    "get_icd_history",
    "get_icd_versions",
    "find_similar_icds",
    # REQ-L2-ICD-002: IcdParameter CRUD
    "create_icd_parameter",
    "update_icd_parameter",
    "delete_icd_parameter",
    "list_icd_parameters",
    # DTOs re-exported for caller convenience
    "IcdCreateDTO",
    "IcdUpdateDTO",
    "IcdResult",
    "SimilarIcdDTO",
    "IcdPgVectorUnavailableError",
    "IcdConflictError",
    "ValidationResult",
    "IcdParameterCreateDTO",
    "IcdParameterUpdateDTO",
    "IcdParameterNotFoundError",
    # Read model / ORM type re-exported for type hints
    "IcdRevision",
    "IcdParameter",
]
