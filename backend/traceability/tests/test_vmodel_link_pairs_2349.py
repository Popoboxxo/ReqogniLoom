"""Issue #2349 — the V-model chain is linkable in its forward direction.

Reproduced against a synthetic Lastenheft: of 36 planned edges, 0 could be
created, because ``derives-from`` only allowed the reverse
``Requirement -> StakeholderNeed`` and ``satisfies`` only an
``ArchitectureElement:function`` target.

The fix is a pair-list change in ``link_types.builtin``, so these tests go
through the real workspace catalog (provisioned built-ins) and
``POST /api/v1/trace-links/`` — the exact path the issue measured:

* positive: ``StakeholderNeed -> Requirement`` (derives-from),
  ``Requirement -> ArchitectureElement:{subsystem,component,function}``
  (satisfies), and the pre-existing reverse ``Requirement -> StakeholderNeed``
  that existing data and the AI derivation tools rely on;
* negative: an unrelated pair is still refused and the refusal still names
  the allowed pairs.

KA-G-10: every test uses a real ``Workspace`` row (and real entity rows where
the endpoint type or sub-type tag must be derived).
"""
from __future__ import annotations

import uuid

import pytest
from rest_framework.test import APIClient

from auth_tenancy.models import ROLE_ADMIN, UserRole
from link_types.workspace_store import provision_workspace_link_types
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    ArchitectureElement,
    Artifact,
    Requirement,
    StakeholderNeed,
    Tenant,
    User,
    Workspace,
)

_PASSWORD = "hunter2pass"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _rest_scenario() -> tuple[Tenant, User, Workspace]:
    """Tenant + admin user + one extended workspace with a seeded catalog."""
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"T-{suffix}", slug=f"vm-{suffix}", is_active=True
    )
    user = User.objects.create(
        username=f"vm-{suffix}", email=f"vm-{suffix}@t.test", tenant=tenant
    )
    user.set_password(_PASSWORD)
    user.save(update_fields=["password"])

    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="V-Model WS", preset={"name": "extended"}
        )
        # Link validation is always-on: an unprovisioned workspace has an empty
        # link-type catalog and rejects every trace link.
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=tenant.id
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        clear_request_tenant()
    return tenant, user, workspace


def _client(user: User) -> APIClient:
    client = APIClient()
    login = client.post(
        "/api/v1/auth/login/",
        {"username": user.username, "password": _PASSWORD},
        format="json",
    )
    assert login.status_code == 200, login.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['token']}")
    return client


def _requirement_artifact(
    tenant: Tenant, workspace: Workspace, title: str = "Req"
) -> Artifact:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        Requirement.objects.create(
            tenant=tenant, workspace=workspace, artifact=artifact, title=title
        )
        return artifact
    finally:
        clear_request_tenant()


def _need_artifact(tenant: Tenant, workspace: Workspace, title: str = "Need") -> Artifact:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="StakeholderNeed"
        )
        StakeholderNeed.objects.create(
            tenant=tenant, workspace=workspace, artifact=artifact, title=title
        )
        return artifact
    finally:
        clear_request_tenant()


def _element_artifact(
    tenant: Tenant, workspace: Workspace, *, element_type: str, title: str
) -> Artifact:
    set_request_tenant(tenant.id)
    try:
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="ArchitectureElement"
        )
        ArchitectureElement.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact=artifact,
            title=title,
            element_type=element_type,
        )
        return artifact
    finally:
        clear_request_tenant()


def _post_link(client: APIClient, source: Artifact, target: Artifact, link_type: str):
    return client.post(
        "/api/v1/trace-links/",
        {
            "source_id": str(source.id),
            "target_id": str(target.id),
            "link_type": link_type,
        },
        format="json",
    )


# ---------------------------------------------------------------------------
# The V-model chain
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_need_derives_from_requirement() -> None:
    """The forward derivation Bedarf -> Anforderung the issue measured as 400."""
    tenant, user, workspace = _rest_scenario()
    need = _need_artifact(tenant, workspace)
    requirement = _requirement_artifact(tenant, workspace)

    response = _post_link(_client(user), need, requirement, "derives-from")

    assert response.status_code == 201, response.content
    assert response.json()["link_type"] == "derives-from"


@pytest.mark.django_db
def test_requirement_derives_from_need_stays_allowed() -> None:
    """The reverse edge stays: existing data and the AI derivation tools use it."""
    tenant, user, workspace = _rest_scenario()
    requirement = _requirement_artifact(tenant, workspace)
    need = _need_artifact(tenant, workspace)

    response = _post_link(_client(user), requirement, need, "derives-from")

    assert response.status_code == 201, response.content


@pytest.mark.django_db
@pytest.mark.parametrize("element_type", ["subsystem", "component", "function"])
def test_requirement_satisfies_every_element_type(element_type: str) -> None:
    """Anforderung -> Architektur for every type a requirement can be fulfilled by."""
    tenant, user, workspace = _rest_scenario()
    requirement = _requirement_artifact(tenant, workspace)
    element = _element_artifact(
        tenant, workspace, element_type=element_type, title=element_type.title()
    )

    response = _post_link(_client(user), requirement, element, "satisfies")

    assert response.status_code == 201, response.content
    assert response.json()["link_type"] == "satisfies"


# ---------------------------------------------------------------------------
# The matrix stays a matrix: widening is not "allow everything"
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_unrelated_pair_is_still_refused() -> None:
    tenant, user, workspace = _rest_scenario()
    element = _element_artifact(
        tenant, workspace, element_type="subsystem", title="System"
    )
    requirement = _requirement_artifact(tenant, workspace)

    response = _post_link(_client(user), element, requirement, "derives-from")

    assert response.status_code == 400, response.content
    body = response.content.decode()
    # The endpoint may be reported tagged (``ArchitectureElement:subsystem``)
    # when the catalog uses sub-types at all, so only the stable halves are
    # asserted.
    assert "is not valid from ArchitectureElement" in body
    assert "to Requirement" in body
    # The message still names the allowed pairs (audit finding R3).
    assert "StakeholderNeed->Requirement" in body
