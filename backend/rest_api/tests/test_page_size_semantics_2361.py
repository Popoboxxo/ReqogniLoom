"""#2361 - one ``page_size`` semantics across the API.

The reported defect: ``page_size=0`` returned the full list on some endpoints,
negative values were clamped, rejected or ignored depending on the endpoint,
and two endpoints documented no query parameters at all while still accepting
them. The rules pinned here:

* a **paginated** endpoint rejects ``page_size < 1`` and non-integers with the
  canonical ``400 VALIDATION_ERROR`` naming ``page_size`` (``StandardPagination``
  already did this for ``/requirements/``; every other paginated read now shares
  the same parser), and an over-large value is *clamped* to the endpoint ceiling
  - which the response echoes, so the clamp is observable;
* a **non-paginated** endpoint declares no pagination parameters in OpenAPI and
  rejects ``page``/``page_size`` with a 400 instead of silently ignoring them
  (the repo's REST convention for unsupported query parameters), so
  ``page_size=0`` can never look like "all rows" or "no rows".
"""
from __future__ import annotations

import pytest
from drf_spectacular.generators import SchemaGenerator

# ---------------------------------------------------------------------------
# Paginated endpoints
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPaginatedEndpoints:
    @pytest.mark.parametrize("raw", ["0", "-1", "-100", "abc"])
    def test_requirements_rejects_an_unusable_page_size(
        self, authed_client, workspace, raw
    ):
        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page_size={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "page_size"

    def test_requirements_caps_a_huge_page_size(self, authed_client, workspace):
        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page_size=100000"
        )

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["page_size"] == body["max_page_size"] == 100

    def test_allocation_view_rejects_zero_and_negative(
        self, authed_client, workspace
    ):
        for raw in ("0", "-1"):
            response = authed_client.get(
                f"/api/v1/workspaces/{workspace.id}/allocation-view/"
                f"?page_size={raw}"
            )

            assert response.status_code == 400, response.content
            body = response.json()
            assert body["error"]["code"] == "VALIDATION_ERROR"
            assert body["error"]["details"][0]["field"] == "page_size"


# ---------------------------------------------------------------------------
# /allocations/: the flat allocation view shares the same semantics
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAllocationListPagination:
    @pytest.mark.parametrize("raw", ["0", "-1", "abc"])
    def test_rejects_an_unusable_page_size(self, authed_client, workspace, raw):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&page_size={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "page_size"

    def test_clamps_a_huge_page_size(self, authed_client, workspace):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&page_size=100000"
        )

        assert response.status_code == 200, response.content
        assert response.json()["meta"]["limit"] == 500

    @pytest.mark.parametrize("raw,expected", [("500", 500), ("501", 500)])
    def test_page_size_ceiling_starts_at_500(
        self, authed_client, workspace, raw, expected
    ):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&page_size={raw}"
        )

        assert response.status_code == 200, response.content
        assert response.json()["meta"]["limit"] == expected

    def test_defaults_are_200_and_0(self, authed_client, workspace):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}"
        )

        assert response.status_code == 200, response.content
        meta = response.json()["meta"]
        assert (meta["limit"], meta["offset"]) == (200, 0)

    def test_valid_offset_is_echoed(self, authed_client, workspace):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&offset=5"
        )

        assert response.status_code == 200, response.content
        assert response.json()["meta"]["offset"] == 5

    @pytest.mark.parametrize("query", ["page_size=", "offset="])
    def test_empty_values_are_rejected(self, authed_client, workspace, query):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&{query}"
        )

        assert response.status_code == 400, response.content
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    @pytest.mark.parametrize("raw", ["-1", "abc"])
    def test_rejects_an_unusable_offset(self, authed_client, workspace, raw):
        response = authed_client.get(
            f"/api/v1/allocations/?workspace_id={workspace.id}&offset={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "offset"


# ---------------------------------------------------------------------------
# Non-paginated endpoints: no phantom parameters, no silent ignore
# ---------------------------------------------------------------------------

_UNPAGINATED_PATHS = (
    "/api/v1/audit/rules/",
    "/api/v1/admin/theme-palettes/",
)


@pytest.mark.django_db
class TestUnpaginatedEndpoints:
    @pytest.mark.parametrize("path", _UNPAGINATED_PATHS)
    @pytest.mark.parametrize("query", ["page=1", "page_size=0", "page_size=-1"])
    def test_pagination_parameters_are_rejected(self, authed_client, path, query):
        response = authed_client.get(f"{path}?{query}")

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"

    @pytest.mark.parametrize("path", _UNPAGINATED_PATHS)
    def test_without_parameters_the_full_collection_is_returned(self, authed_client, path):
        response = authed_client.get(path)

        assert response.status_code == 200, response.content

    def test_global_rate_limits_rejects_page_size(self, authed_client):
        response = authed_client.get(
            "/api/v1/admin/rate-limits/global/?page_size=100000"
        )

        assert response.status_code == 400, response.content
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


# ---------------------------------------------------------------------------
# OpenAPI: declared parameters match what the endpoint does
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def schema() -> dict:
    return SchemaGenerator().get_schema(request=None, public=True)


@pytest.mark.parametrize(
    "path",
    [
        *_UNPAGINATED_PATHS,
        "/api/v1/admin/rate-limits/global/",
    ],
)
def test_unpaginated_operations_declare_no_pagination_parameters(
    schema: dict, path: str
) -> None:
    parameters = {
        parameter["name"]
        for parameter in schema["paths"][path]["get"].get("parameters", [])
        if parameter["in"] == "query"
    }

    assert "page" not in parameters
    assert "page_size" not in parameters


def test_paginated_requirements_operation_declares_page_size(schema: dict) -> None:
    parameters = {
        parameter["name"]: parameter
        for parameter in schema["paths"]["/api/v1/requirements/"]["get"].get(
            "parameters", []
        )
        if parameter["in"] == "query"
    }

    assert {"page", "page_size"} <= set(parameters)
    page_size = parameters["page_size"]["schema"]
    assert page_size.get("minimum") == 1
    assert page_size.get("maximum") == 100
