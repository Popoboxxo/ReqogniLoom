"""#2352 at the HTTP boundary: an ordinary ICD ``interface_type`` is not a 500.

The issue reported ``POST /api/v1/icds/`` answering HTTP 500 for
``"KNX-Bus (TP), Schaltausgänge 230 V"`` while ``"KNX"`` answered 201. The
comma was a red herring: the value is free text and the old ``varchar(32)``
column raised an unhandled ``DataError`` for anything longer. These tests pin
the caller-visible contract of the real HTTP stack (auth, view, service, DB):

* the reported value is accepted (201) and round-trips byte for byte;
* an oversized value is a 400 VALIDATION_ERROR naming ``interface_type`` -
  never a 500 - on both create and update.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.django_db

#: The exact value from the issue report.
REPORTED_INTERFACE_TYPE = "KNX-Bus (TP), Schaltausgänge 230 V"
#: One character past ContractValidator.INTERFACE_TYPE_MAX_LENGTH.
OVERSIZED_INTERFACE_TYPE = "A" * 129


def _architecture_element(
    client, workspace_id, title: str, parent_id: str | None = None
) -> str:
    """Create an ArchitectureElement through the API and return its id."""
    payload: dict = {
        "workspace_id": str(workspace_id),
        "title": title,
        "element_type": "block",
    }
    if parent_id is not None:
        payload["parent_id"] = parent_id
    response = client.post("/api/v1/architecture/", payload, format="json")
    assert response.status_code == 201, response.content
    return response.json()["id"]


@pytest.fixture
def icd_endpoints(authed_client, workspace) -> dict:
    """Two architecture elements (root + child) an ICD can connect."""
    root = _architecture_element(authed_client, workspace.id, "2352 source")
    child = _architecture_element(authed_client, workspace.id, "2352 target", root)
    return {
        "workspace_id": str(workspace.id),
        "source_element_id": root,
        "target_element_id": child,
    }


def _create_icd(client, endpoints: dict, interface_type: str):
    return client.post(
        "/api/v1/icds/",
        {
            "workspace_id": endpoints["workspace_id"],
            "name": "ICD 2352",
            "source_element_id": endpoints["source_element_id"],
            "target_element_id": endpoints["target_element_id"],
            "interface_type": interface_type,
        },
        format="json",
    )


def test_reported_comma_value_is_created_and_round_trips(authed_client, icd_endpoints) -> None:
    """The reported 500 -> 201, and the stored value is not truncated."""
    created = _create_icd(authed_client, icd_endpoints, REPORTED_INTERFACE_TYPE)

    assert created.status_code == 201, created.content
    detail = authed_client.get(f"/api/v1/icds/{created.json()['id']}/")
    assert detail.status_code == 200, detail.content
    assert detail.json()["interface_type"] == REPORTED_INTERFACE_TYPE


def test_oversized_interface_type_is_400_with_field_reference(
    authed_client, icd_endpoints
) -> None:
    """A real input error is a client error naming the field, not a 500."""
    response = _create_icd(authed_client, icd_endpoints, OVERSIZED_INTERFACE_TYPE)

    assert response.status_code == 400, response.content
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "interface_type" in body["error"]["message"]


def test_update_with_reported_comma_value_round_trips(authed_client, icd_endpoints) -> None:
    created = _create_icd(authed_client, icd_endpoints, "KNX")
    assert created.status_code == 201, created.content

    updated = authed_client.patch(
        f"/api/v1/icds/{created.json()['id']}/",
        {"interface_type": REPORTED_INTERFACE_TYPE},
        format="json",
    )

    assert updated.status_code == 200, updated.content
    detail = authed_client.get(f"/api/v1/icds/{created.json()['id']}/")
    assert detail.json()["interface_type"] == REPORTED_INTERFACE_TYPE


def test_update_with_oversized_interface_type_is_400(authed_client, icd_endpoints) -> None:
    created = _create_icd(authed_client, icd_endpoints, "KNX")
    assert created.status_code == 201, created.content

    response = authed_client.patch(
        f"/api/v1/icds/{created.json()['id']}/",
        {"interface_type": OVERSIZED_INTERFACE_TYPE},
        format="json",
    )

    assert response.status_code == 400, response.content
    assert "interface_type" in response.json()["error"]["message"]
