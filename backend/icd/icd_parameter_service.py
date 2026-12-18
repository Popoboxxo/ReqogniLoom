"""
IcdManagement — IcdParameterService (structured interface parameters).

leaf_id: COMP-ICD-001
req_id:  REQ-L2-ICD-002
arch_id: ARCH-L1-014

CRUD for :class:`icd.models.IcdParameter` — structured interface parameters
that extend the free-text pre/post/invariant JSON lists on
:class:`icd.models.Icd` with typed values (unit, data_type, direction, min/max
bounds, tolerance).

Datenmodell-Konsolidierung Task 28c-2: parameters hang off the ICD, not off a
contract revision. They were never really per-revision — the rows have always
been mutable in place and ``update_icd`` never carried them forward — so the
flattening removed a distinction the system did not maintain. Historical
parameter sets are preserved by value in each ``ArtifactVersion`` payload's
``parameters_snapshot`` key (see :attr:`icd.models.Icd.parameters_snapshot`).

Mirrors the tenant-scoping convention used by :mod:`icd.icd_manager` (explicit
``tenant_id`` argument + ``unscoped`` manager, rather than relying solely on
thread-local ``TenantContext``).

External interfaces served:
  IF-L1-037 (ApplicationService CRUD) — REST layer (rest_api/icd_views.py)
IF-L1-040 (PersistenceLayer via Django ORM save/query)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.db.models import QuerySet

from application.event_bus import publish_entity_event
from application.models import DomainEventOutbox
from icd.icd_manager import _record_artifact_revision
from icd.models import Icd, IcdParameter
from persistence.tenancy import TenantContext


@dataclass
class IcdParameterCreateDTO:
    """Input payload for creating a new IcdParameter (REQ-L2-ICD-002)."""

    icd_id: uuid.UUID
    name: str
    unit: str = ""
    data_type: str = "other"
    direction: str = "input"
    description: str = ""
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    nominal_value: str = ""
    tolerance: str = ""
    ordering: int = 0


@dataclass
class IcdParameterUpdateDTO:
    """Input payload for updating an IcdParameter (``None`` = keep current value)."""

    name: str | None = None
    unit: str | None = None
    data_type: str | None = None
    direction: str | None = None
    description: str | None = None
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    nominal_value: str | None = None
    tolerance: str | None = None
    ordering: int | None = None


class IcdParameterNotFoundError(LookupError):
    """Raised when a requested IcdParameter does not exist (tenant-scoped)."""


# ---------------------------------------------------------------------------
# COMP-ICD-001: IcdParameterService
# ---------------------------------------------------------------------------


class IcdParameterService:
    """CRUD for an ICD's structured contract parameters (REQ-L2-ICD-002).

    leaf_id: COMP-ICD-001
    req_id:  REQ-L2-ICD-002
    """

    def _record_parameter_change(
        self, icd: Icd, *, parameter_id: uuid.UUID, action: str
    ) -> None:
        """Snapshot the ICD and publish the index event after a parameter write.

        #2518 (H-07): parameters are current-state-only child rows, so an
        ``ArtifactVersion`` payload's ``parameters_snapshot`` is their only
        recoverable history. Without a revision on every parameter mutation a
        parameter added (or deleted) after the last contract update would never
        appear in any snapshot, and the search index would keep serving the old
        parameter set because no ``IcdUpdated`` event was emitted.

        Must run in the caller's transaction, after the parameter row was
        written, while holding the ICD row lock.
        """
        # ``_record_artifact_revision`` writes through ``ArtifactVersion.objects``
        # (the tenant-scoped manager), while this service deliberately passes the
        # tenant explicitly instead of relying on the thread-local context. Arm
        # the context for the write and restore whatever was active before.
        previous_tenant = (
            TenantContext.get_tenant() if TenantContext.is_set() else None
        )
        TenantContext.set_tenant(icd.tenant_id)
        try:
            revision = _record_artifact_revision(icd)
            icd.save(update_fields=["current_revision", "modified_at"])
            publish_entity_event(
                DomainEventOutbox.EventType.ICD_UPDATED,
                entity_id=icd.id,
                workspace_id=icd.workspace_id,
                payload={
                    "name": icd.name,
                    "version": revision,
                    "is_breaking": False,
                    "parameter_id": str(parameter_id),
                    "parameter_action": action,
                },
            )
        finally:
            if previous_tenant is None:
                TenantContext.clear_tenant()
            else:
                TenantContext.set_tenant(previous_tenant)

    def create_parameter(
        self,
        icd_id: uuid.UUID,
        name: str,
        tenant_id: uuid.UUID,
        unit: str = "",
        data_type: str = "other",
        direction: str = "input",
        description: str = "",
        min_value: Decimal | None = None,
        max_value: Decimal | None = None,
        nominal_value: str = "",
        tolerance: str = "",
        ordering: int = 0,
    ) -> IcdParameter:
        """Create a structured parameter on an ICD.

        Args:
            icd_id: UUID of the target Icd.
            name: Parameter name (required).
            tenant_id: Active tenant primary key (isolation boundary).
            unit: Physical/logical unit (e.g. "V", "m/s"), optional.
            data_type: One of IcdParameterDataType choices.
            direction: One of IcdParameterDirection choices.
            description: Optional free-text description.
            min_value: Optional numeric lower bound.
            max_value: Optional numeric upper bound.
            nominal_value: Optional symbolic/default value (enum/string types).
            tolerance: Optional free-text tolerance (e.g. "±5%").
            ordering: Display order within the ICD's parameter list.

        Returns:
            Persisted IcdParameter instance.

        Raises:
            ValueError: When ``name`` is blank.
            Icd.DoesNotExist: When the Icd is not found for the given tenant.

        req_id: REQ-L2-ICD-002
        """
        if not name or not name.strip():
            raise ValueError("IcdParameter name is required")

        with transaction.atomic():
            icd = (
                Icd.unscoped.select_for_update()
                .filter(id=icd_id, tenant_id=tenant_id)
                .first()
            )
            if icd is None:
                raise Icd.DoesNotExist(f"Icd {icd_id} not found")

            parameter = IcdParameter(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                icd=icd,
                name=name.strip(),
                unit=unit,
                data_type=data_type,
                direction=direction,
                description=description,
                min_value=min_value,
                max_value=max_value,
                nominal_value=nominal_value,
                tolerance=tolerance,
                ordering=ordering,
            )
            parameter.save()
            self._record_parameter_change(
                icd, parameter_id=parameter.id, action="created"
            )
        return parameter

    def update_parameter(
        self,
        parameter_id: uuid.UUID,
        tenant_id: uuid.UUID,
        name: str | None = None,
        unit: str | None = None,
        data_type: str | None = None,
        direction: str | None = None,
        description: str | None = None,
        min_value: Decimal | None = None,
        max_value: Decimal | None = None,
        nominal_value: str | None = None,
        tolerance: str | None = None,
        ordering: int | None = None,
    ) -> IcdParameter:
        """Update an existing IcdParameter in place (fields default to unchanged).

        Args:
            parameter_id: UUID of the IcdParameter to update.
            tenant_id: Active tenant primary key (isolation boundary).
            name: New name (optional).
            unit: New unit (optional).
            data_type: New data type (optional).
            direction: New direction (optional).
            description: New description (optional).
            min_value: New lower bound (optional).
            max_value: New upper bound (optional).
            nominal_value: New nominal value (optional).
            tolerance: New tolerance text (optional).
            ordering: New display order (optional).

        Returns:
            Updated IcdParameter instance.

        Raises:
            ValueError: When ``name`` is provided but blank.
            IcdParameterNotFoundError: When no matching parameter exists for
                the given tenant.

        req_id: REQ-L2-ICD-002
        """
        with transaction.atomic():
            parameter = IcdParameter.unscoped.filter(
                id=parameter_id, tenant_id=tenant_id
            ).first()
            if parameter is None:
                raise IcdParameterNotFoundError(
                    f"IcdParameter {parameter_id} not found"
                )
            # Serialise parameter writes of one ICD on its header row: the
            # revision number is allocated under this lock (#2518 H-07).
            icd = (
                Icd.unscoped.select_for_update()
                .filter(id=parameter.icd_id, tenant_id=tenant_id)
                .first()
            )
            if icd is None:  # pragma: no cover - FK guarantees the row exists
                raise IcdParameterNotFoundError(
                    f"IcdParameter {parameter_id} not found"
                )

            if name is not None:
                if not name.strip():
                    raise ValueError("IcdParameter name is required")
                parameter.name = name.strip()
            if unit is not None:
                parameter.unit = unit
            if data_type is not None:
                parameter.data_type = data_type
            if direction is not None:
                parameter.direction = direction
            if description is not None:
                parameter.description = description
            if min_value is not None:
                parameter.min_value = min_value
            if max_value is not None:
                parameter.max_value = max_value
            if nominal_value is not None:
                parameter.nominal_value = nominal_value
            if tolerance is not None:
                parameter.tolerance = tolerance
            if ordering is not None:
                parameter.ordering = ordering

            parameter.save()
            self._record_parameter_change(
                icd, parameter_id=parameter.id, action="updated"
            )
        return parameter

    def delete_parameter(self, parameter_id: uuid.UUID, tenant_id: uuid.UUID) -> None:
        """Delete an IcdParameter (hard delete — no TraceLink/audit fan-out).

        Args:
            parameter_id: UUID of the IcdParameter to delete.
            tenant_id: Active tenant primary key (isolation boundary).

        Raises:
            IcdParameterNotFoundError: When no matching parameter exists for
                the given tenant.

        req_id: REQ-L2-ICD-002
        """
        with transaction.atomic():
            parameter = IcdParameter.unscoped.filter(
                id=parameter_id, tenant_id=tenant_id
            ).first()
            if parameter is None:
                raise IcdParameterNotFoundError(
                    f"IcdParameter {parameter_id} not found"
                )
            # Same lock discipline as create/update (#2518 H-07).
            icd = (
                Icd.unscoped.select_for_update()
                .filter(id=parameter.icd_id, tenant_id=tenant_id)
                .first()
            )
            if icd is None:  # pragma: no cover - FK guarantees the row exists
                raise IcdParameterNotFoundError(
                    f"IcdParameter {parameter_id} not found"
                )
            parameter.delete()
            self._record_parameter_change(
                icd, parameter_id=parameter_id, action="deleted"
            )

    def list_parameters(
        self, icd_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> QuerySet[IcdParameter]:
        """Return all IcdParameters of an ICD's current contract (tenant-scoped).

        Args:
            icd_id: UUID of the target Icd.
            tenant_id: Active tenant primary key (isolation boundary).

        Returns:
            QuerySet of IcdParameter, ordered by ``ordering`` then ``name``
            (mirrors ``IcdParameter.Meta.ordering``).

        req_id: REQ-L2-ICD-002
        """
        return IcdParameter.unscoped.filter(
            icd_id=icd_id, tenant_id=tenant_id
        ).order_by("ordering", "name")


# Module-level singleton — mirrors icd_manager.get_manager()
_service = IcdParameterService()


def get_parameter_service() -> IcdParameterService:
    """Return the module-level IcdParameterService singleton.

    leaf_id: COMP-ICD-001
    """
    return _service


__all__ = [
    "IcdParameterCreateDTO",
    "IcdParameterNotFoundError",
    "IcdParameterService",
    "IcdParameterUpdateDTO",
    "get_parameter_service",
]
