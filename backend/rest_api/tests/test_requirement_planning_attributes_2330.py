"""Issue #2330: the Requirement planning attributes are defined and writable.

Pins the end-to-end half of the attribute-definition decision (the matrix half
lives in ``attribute_definitions/tests/test_stage_matrix.py``): after the real
bootstrap, the normal Requirement create/update contract accepts the five
planning attributes in ``custom_fields``, persists them and reads them back,
and the declared types are enforced (a ``number`` field rejects a non-number,
a ``min`` rule rejects a negative budget).
"""
from __future__ import annotations

import uuid

import pytest
from django.core.management import call_command

pytestmark = pytest.mark.django_db


@pytest.fixture
def bootstrapped(tenant_fixture):
    """Seed the global defaults exactly as a production tenant gets them."""
    call_command("bootstrap_attribute_definitions", tenant=str(tenant_fixture.id))


def _planning_values() -> dict:
    return {
        "due_date": "2026-12-31",
        "effort_hours": 12.5,
        "milestone_id": str(uuid.uuid4()),
        "budget_eur": 1500,
        "sprint": "Sprint 42",
    }


def _create(client, workspace, **extra):
    body = {"workspace_id": str(workspace.id), "title": "Planned requirement"}
    body.update(extra)
    return client.post("/api/v1/requirements/", body, format="json")


def test_planning_attributes_round_trip(
    admin_client, workspace_fixture, bootstrapped
) -> None:
    values = _planning_values()
    created = _create(admin_client, workspace_fixture, custom_fields=values)
    assert created.status_code == 201, created.content
    requirement = created.json()
    assert requirement["custom_fields"] == values

    fresh = admin_client.get(f"/api/v1/requirements/{requirement['id']}/")
    assert fresh.status_code == 200, fresh.content
    assert fresh.json()["custom_fields"] == values

    updated = {**values, "budget_eur": 2000, "sprint": "Sprint 43"}
    patched = admin_client.patch(
        f"/api/v1/requirements/{requirement['id']}/",
        {"custom_fields": updated},
        format="json",
    )
    assert patched.status_code == 200, patched.content
    assert patched.json()["custom_fields"] == updated

    fresh = admin_client.get(f"/api/v1/requirements/{requirement['id']}/")
    assert fresh.json()["custom_fields"] == updated

    # The table read resolves the same definition: the planning attributes are
    # columns of its row projection (filtering them is a separate capability,
    # pinned as closed in application/tests/test_table_query_service.py).
    table = admin_client.get(
        "/api/v1/artifacts/table/",
        {"workspace_id": str(workspace_fixture.id), "item_type": "Requirement"},
    )
    assert table.status_code == 200, table.content
    row = next(
        entry for entry in table.json()["results"] if entry["id"] == requirement["id"]
    )
    assert {name: row["values"][name] for name in updated} == updated


def test_planning_number_attribute_enforces_its_type(
    admin_client, workspace_fixture, bootstrapped
) -> None:
    response = _create(
        admin_client, workspace_fixture, custom_fields={"effort_hours": "twelve"}
    )
    assert response.status_code == 400, response.content
    assert "effort_hours" in response.json()["error"]["message"]


def test_planning_budget_rejects_a_negative_value(
    admin_client, workspace_fixture, bootstrapped
) -> None:
    response = _create(
        admin_client, workspace_fixture, custom_fields={"budget_eur": -1}
    )
    assert response.status_code == 400, response.content
    assert "budget_eur" in response.json()["error"]["message"]
