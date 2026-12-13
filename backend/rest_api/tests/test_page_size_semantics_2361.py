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
# ``page``: the same semantics as ``page_size`` (system audit, LOW)
#
# Before this, one paginator reported its two parameters differently:
# ``?page_size=0`` answered 400 VALIDATION_ERROR naming the field, while
# ``?page=0``/``?page=abc``/``?page=-1`` fell through to DRF and answered
# ``404 {"detail": "Invalid page."}`` — a different class, a different body
# shape, no ``details``. A client (and monitoring that distinguishes 4xx
# classes) read a malformed request as "resource not found".
#
# The boundary is pinned here too: a *well-formed* page beyond the last one
# (``?page=999`` on a one-page result) is not malformed and keeps its 404.
# ---------------------------------------------------------------------------


def _create_requirement(client, workspace, title: str) -> dict:
    resp = client.post(
        "/api/v1/requirements/",
        {
            "workspace_id": str(workspace.id),
            "title": title,
            "description": "the system shall ...",
        },
        format="json",
    )
    assert resp.status_code == 201, resp.content
    return resp.json()


@pytest.mark.django_db
class TestPageParameterSemantics:
    """``page`` answers the same 400 as ``page_size`` for unusable values."""

    @pytest.mark.parametrize("raw", ["0", "abc", "-1", ""])
    def test_requirements_rejects_an_unusable_page(
        self, authed_client, workspace, raw
    ):
        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "page"

    def test_page_and_page_size_fail_identically(self, authed_client, workspace):
        """The two parameters of one paginator answer the same envelope."""
        page_error = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page=0"
        ).json()
        page_size_error = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page_size=0"
        ).json()

        assert set(page_error["error"]) == set(page_size_error["error"])
        assert page_error["error"]["code"] == page_size_error["error"]["code"]
        assert page_error["error"]["details"][0]["field"] == "page"
        assert page_size_error["error"]["details"][0]["field"] == "page_size"

    def test_page_size_keeps_priority_when_both_are_unusable(
        self, authed_client, workspace
    ):
        """Unchanged ordering: the page size is validated first."""
        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}"
            "&page=0&page_size=0"
        )

        assert response.status_code == 400, response.content
        assert response.json()["error"]["details"][0]["field"] == "page_size"

    def test_a_valid_second_page_still_pages(self, authed_client, workspace):
        """Page/offset arithmetic is untouched — page 2 is the other row."""
        _create_requirement(authed_client, workspace, "Page A")
        _create_requirement(authed_client, workspace, "Page B")
        base = f"/api/v1/requirements/?workspace_id={workspace.id}&page_size=1"

        first_page = authed_client.get(f"{base}&page=1")
        second_page = authed_client.get(f"{base}&page=2")

        assert first_page.status_code == 200, first_page.content
        assert second_page.status_code == 200, second_page.content
        assert first_page.json()["count"] == 2
        assert first_page.json()["page_size"] == 1
        second_body = second_page.json()
        assert second_body["page_size"] == 1
        # DRF drops ``page=1`` from the link (page 1 is the bare URL), so the
        # presence of a previous link is the assertion, not its spelling.
        assert second_body["previous"], second_body
        assert second_body["results"], second_body
        assert (
            second_body["results"][0]["id"]
            != first_page.json()["results"][0]["id"]
        )

    def test_page_last_sentinel_still_resolves(self, authed_client, workspace):
        """DRF's ``?page=last`` is not a malformed value."""
        _create_requirement(authed_client, workspace, "Only one")

        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page=last"
        )

        assert response.status_code == 200, response.content

    def test_an_out_of_range_page_stays_404(self, authed_client, workspace):
        """Boundary: well-formed but beyond the last page -> 404, not 400."""
        _create_requirement(authed_client, workspace, "Only one")

        response = authed_client.get(
            f"/api/v1/requirements/?workspace_id={workspace.id}&page=999"
        )

        assert response.status_code == 404, response.content
        assert response.json()["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------
# Endpoints with their own paging honour the same rule
#
# These do not go through ``StandardPagination``; they parse ``page``
# themselves and had to be aligned explicitly so no class of endpoint is left
# behind (they answered a details-less 400 with a raw service message, or
# silently clamped ``page < 1`` to page 1).
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestOwnPagingHonoursTheSameRule:
    @pytest.mark.parametrize("raw", ["0", "abc", "-1"])
    def test_requirement_history_rejects_an_unusable_page(
        self, authed_client, workspace, raw
    ):
        created = _create_requirement(authed_client, workspace, "History page")

        response = authed_client.get(
            f"/api/v1/requirements/{created['id']}/history/?page={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "page"

    def test_requirement_history_pages_and_clamps_unchanged(
        self, authed_client, workspace
    ):
        created = _create_requirement(authed_client, workspace, "History page")

        first = authed_client.get(
            f"/api/v1/requirements/{created['id']}/history/?page=1&page_size=1"
        )
        assert first.status_code == 200, first.content
        # A page beyond the (in-memory) window is an empty page, not a 404:
        # this endpoint streams audit entries, it does not address a resource.
        beyond = authed_client.get(
            f"/api/v1/requirements/{created['id']}/history/?page=999"
        )
        assert beyond.status_code == 200, beyond.content
        assert beyond.json()["results"] == []

    @pytest.mark.parametrize("raw", ["0", "abc", "-1"])
    def test_search_rejects_an_unusable_page(self, authed_client, workspace, raw):
        response = authed_client.get(
            f"/api/v1/search/?q=anything&workspace_id={workspace.id}&page={raw}"
        )

        assert response.status_code == 400, response.content
        body = response.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["error"]["details"][0]["field"] == "page"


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
