"""Regression tests for #2352: free text in an ICD's ``interface_type``.

Reproduction from the issue (1.9.0-beta.11, ``POST /api/v1/icds/``)::

    interface_type                                    | result
    -------------------------------------------------- | ------
    "KNX"                                              | 201
    "KNX-Bus (TP), Schaltausgänge 230 V"                | 500
    "KNX" + invariants with comma/umlauts/degree sign   | 201

The comma was the reporter's guess. The real trigger is that
``interface_type`` is free text in practice (the frontend renders a plain text
input whose placeholder is "e.g. REST API, gRPC, Message Queue"), but it is
persisted into a ``varchar(32)`` column with no syntax check in front of it:

* a value longer than the column raised an unhandled ``DataError`` at INSERT
  time -> the view's generic boundary turned it into HTTP 500;
* a non-string value (a JSON list) was worse: Django coerced it with
  ``str()`` and persisted the Python ``repr`` silently.

The contract pinned here:

* a comma is ordinary text - nothing parses ``interface_type`` as a
  list/DSL;
* a value within the documented bound round-trips byte for byte;
* anything outside the contract (too long, wrong type) is a ``ValueError``
  from the service - which the REST layer maps to 400 VALIDATION_ERROR with
  the field named - never a 500, never a silent truncation or coercion.
"""
from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from unittest.mock import patch

import pytest

from persistence.models import Tenant, Workspace
from persistence.tenancy import TenantContext

#: The exact value from the issue report.
REPORTED_INTERFACE_TYPE = "KNX-Bus (TP), Schaltausgänge 230 V"


# ---------------------------------------------------------------------------
# Fixtures (same pattern as icd/tests/test_icd.py)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def active_tenant(tenant: Tenant) -> Iterator[None]:
    """Activate tenant context for the app-layer manager within the block."""
    TenantContext.set_tenant(tenant.id)
    try:
        yield
    finally:
        TenantContext.clear_tenant()


@pytest.fixture(autouse=True)
def _clear_tenant_context() -> Iterator[None]:
    """Prevent tenant context bleed between tests."""
    TenantContext.clear_tenant()
    yield
    TenantContext.clear_tenant()


@pytest.fixture(autouse=True)
def _mock_resolve_arch_artifact_id() -> Iterator[None]:
    """Keep the tests on the ICD write path: no real ArchitectureElement rows."""
    with patch("icd.icd_manager.IcdManager._resolve_arch_artifact_id", side_effect=lambda x: x):
        yield


@pytest.fixture
def tenant_a(db: None) -> Tenant:
    return Tenant.objects.create(name="Tenant A", slug="ta-icd-2352")


@pytest.fixture
def workspace_id(tenant_a: Tenant) -> uuid.UUID:
    """A real Workspace row - ``ensure_artifact`` inserts an FK to it."""
    return Workspace.unscoped.create(tenant=tenant_a, name="ws-icd-2352").id


def _create_dto(tenant: Tenant, workspace: uuid.UUID, **kwargs):
    from icd.icd_manager import IcdCreateDTO

    defaults = dict(
        tenant_id=tenant.id,
        workspace_id=workspace,
        name="Interface type ICD",
        source_element_id=uuid.uuid4(),
        target_element_id=uuid.uuid4(),
        direction="unidirectional",
        interface_type="REST",
        semantic_description="A test interface.",
        preconditions=[],
        postconditions=[],
        invariants=[],
    )
    defaults.update(kwargs)
    return IcdCreateDTO(**defaults)


def _create_icd(tenant: Tenant, workspace: uuid.UUID, **kwargs):
    from icd.services import create_icd

    with active_tenant(tenant):
        with patch("icd.traceability_connector.TraceabilityConnector.link_to_architecture"):
            return create_icd(_create_dto(tenant, workspace, **kwargs))


def _syntax_payload(**overrides) -> dict:
    payload = {
        "direction": "unidirectional",
        "interface_type": "REST",
        "semantic_description": "desc",
        "preconditions": [],
        "postconditions": [],
        "invariants": [],
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# ContractValidator - the syntax gate (COMP-ICD-002)
# ---------------------------------------------------------------------------


class TestInterfaceTypeSyntax:
    """#2352: interface_type is bounded free text, validated with field reference."""

    def test_comma_is_plain_text(self) -> None:
        from icd.contract_validator import ContractValidator

        result = ContractValidator().validate_syntax(
            _syntax_payload(interface_type=REPORTED_INTERFACE_TYPE)
        )

        assert result.is_valid_syntax is True
        assert result.syntax_errors == []

    def test_reported_value_fits_the_documented_bound(self) -> None:
        from icd.contract_validator import ContractValidator

        assert (
            len(REPORTED_INTERFACE_TYPE)
            <= ContractValidator.INTERFACE_TYPE_MAX_LENGTH
        )

    def test_oversized_value_is_a_syntax_error_naming_the_field(self) -> None:
        from icd.contract_validator import ContractValidator

        result = ContractValidator().validate_syntax(
            _syntax_payload(
                interface_type="A" * (ContractValidator.INTERFACE_TYPE_MAX_LENGTH + 1)
            )
        )

        assert result.is_valid_syntax is False
        assert any("interface_type" in error for error in result.syntax_errors)

    def test_value_at_the_bound_is_accepted(self) -> None:
        from icd.contract_validator import ContractValidator

        result = ContractValidator().validate_syntax(
            _syntax_payload(
                interface_type="A" * ContractValidator.INTERFACE_TYPE_MAX_LENGTH
            )
        )

        assert result.is_valid_syntax is True

    @pytest.mark.parametrize("value", [["KNX", "Bus"], None, 42])
    def test_non_string_value_is_a_syntax_error_naming_the_field(self, value) -> None:
        """A JSON list/null must not be coerced to a repr (or hit the DB as NULL)."""
        from icd.contract_validator import ContractValidator

        result = ContractValidator().validate_syntax(
            _syntax_payload(interface_type=value)
        )

        assert result.is_valid_syntax is False
        assert any("interface_type" in error for error in result.syntax_errors)

    def test_validator_bound_matches_the_column(self) -> None:
        """The syntax gate and the DB column must not drift apart."""
        from icd.contract_validator import ContractValidator
        from icd.models import Icd

        assert (
            Icd._meta.get_field("interface_type").max_length
            == ContractValidator.INTERFACE_TYPE_MAX_LENGTH
        )


# ---------------------------------------------------------------------------
# IcdManager - create/update paths (COMP-ICD-001)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIcdWriteInterfaceType:
    """#2352: the reported create/update payloads must not crash the service."""

    def test_create_persists_the_reported_comma_value(
        self, tenant_a: Tenant, workspace_id: uuid.UUID
    ) -> None:
        result = _create_icd(
            tenant_a, workspace_id, interface_type=REPORTED_INTERFACE_TYPE
        )

        assert result.icd.interface_type == REPORTED_INTERFACE_TYPE
        assert result.current_version.interface_type == REPORTED_INTERFACE_TYPE

    def test_create_oversized_value_is_a_validation_error(
        self, tenant_a: Tenant, workspace_id: uuid.UUID
    ) -> None:
        from icd.contract_validator import ContractValidator

        with pytest.raises(ValueError, match="interface_type"):
            _create_icd(
                tenant_a,
                workspace_id,
                interface_type="A" * (ContractValidator.INTERFACE_TYPE_MAX_LENGTH + 1),
            )

    def test_create_non_string_value_is_a_validation_error(
        self, tenant_a: Tenant, workspace_id: uuid.UUID
    ) -> None:
        with pytest.raises(ValueError, match="interface_type"):
            _create_icd(tenant_a, workspace_id, interface_type=["KNX", "Bus"])

    def test_update_persists_the_reported_comma_value(
        self, tenant_a: Tenant, workspace_id: uuid.UUID
    ) -> None:
        from icd.icd_manager import IcdUpdateDTO
        from icd.services import update_icd

        created = _create_icd(tenant_a, workspace_id)
        with active_tenant(tenant_a):
            updated = update_icd(
                icd_id=created.icd.id,
                payload=IcdUpdateDTO(interface_type=REPORTED_INTERFACE_TYPE),
                tenant_id=tenant_a.id,
            )

        assert updated.icd.interface_type == REPORTED_INTERFACE_TYPE

    def test_update_oversized_value_is_a_validation_error(
        self, tenant_a: Tenant, workspace_id: uuid.UUID
    ) -> None:
        from icd.contract_validator import ContractValidator
        from icd.icd_manager import IcdUpdateDTO
        from icd.services import update_icd

        created = _create_icd(tenant_a, workspace_id)
        with active_tenant(tenant_a):
            with pytest.raises(ValueError, match="interface_type"):
                update_icd(
                    icd_id=created.icd.id,
                    payload=IcdUpdateDTO(
                        interface_type="A"
                        * (ContractValidator.INTERFACE_TYPE_MAX_LENGTH + 1)
                    ),
                    tenant_id=tenant_a.id,
                )
