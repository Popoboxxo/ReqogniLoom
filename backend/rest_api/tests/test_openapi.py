"""
Tests for COMP-RA-005 OpenApiGenerator.

leaf_id : COMP-RA-005
req_id  : REQ-L2-RA-002
          REQ-L3-RA005-001, REQ-L3-RA005-002

Covers:
  - ErrorResponseSerializer is a valid DRF Serializer.
  - COMMON_ERROR_RESPONSES has expected HTTP codes.
  - openapi.py exports the correct public symbols.
  - Settings have BearerAuth security scheme configured.
"""
from __future__ import annotations

import pytest


class TestErrorResponseSerializer:
    """ErrorResponseSerializer matches REQ-L2-RA-009 format."""

    def test_error_response_serializer_fields(self) -> None:
        from rest_api.openapi import ErrorResponseSerializer

        ser = ErrorResponseSerializer(
            {"error": {"code": "NOT_FOUND", "message": "Not found.", "details": []}}
        )
        data = ser.data
        assert "error" in data

    def test_error_body_serializer_fields(self) -> None:
        from rest_api.openapi import ErrorBodySerializer

        ser = ErrorBodySerializer(
            {"code": "VALIDATION_ERROR", "message": "Fail.", "details": []}
        )
        data = ser.data
        assert "code" in data
        assert "message" in data


class TestCommonErrorResponses:
    """COMMON_ERROR_RESPONSES covers expected HTTP status codes."""

    def test_400_present(self) -> None:
        from rest_api.openapi import COMMON_ERROR_RESPONSES
        assert 400 in COMMON_ERROR_RESPONSES

    def test_401_present(self) -> None:
        from rest_api.openapi import COMMON_ERROR_RESPONSES
        assert 401 in COMMON_ERROR_RESPONSES

    def test_403_present(self) -> None:
        from rest_api.openapi import COMMON_ERROR_RESPONSES
        assert 403 in COMMON_ERROR_RESPONSES

    def test_404_present(self) -> None:
        from rest_api.openapi import COMMON_ERROR_RESPONSES
        assert 404 in COMMON_ERROR_RESPONSES

    def test_500_present(self) -> None:
        from rest_api.openapi import COMMON_ERROR_RESPONSES
        assert 500 in COMMON_ERROR_RESPONSES

    def test_405_and_415_are_universally_declared(self) -> None:
        """API-006: 405/415 are the only extra statuses safe to declare globally.

        They are injected into every operation with the canonical envelope.
        Statuses such as 409/412/429/503 are deliberately NOT here: each is
        declared per-operation (see CONDITIONAL_REQUEST_OPERATIONS / #1397),
        and adding one globally would lie about hundreds of routes.
        """
        from rest_api.openapi import COMMON_ERROR_RESPONSES

        assert {405, 415}.issubset(set(COMMON_ERROR_RESPONSES))
        for status_code in (405, 415):
            response = COMMON_ERROR_RESPONSES[status_code]
            assert response.response is not None


class TestSettingsBearerAuthScheme:
    """REQ-L3-RA005-001: SPECTACULAR_SETTINGS has BearerAuth security scheme."""

    def test_bearer_auth_in_append_components(self) -> None:
        from django.conf import settings

        spectacular = getattr(settings, "SPECTACULAR_SETTINGS", {})
        append = spectacular.get("APPEND_COMPONENTS", {})
        schemes = append.get("securitySchemes", {})
        assert "BearerAuth" in schemes, "BearerAuth security scheme missing from SPECTACULAR_SETTINGS"

    def test_bearer_auth_scheme_type(self) -> None:
        from django.conf import settings

        spectacular = getattr(settings, "SPECTACULAR_SETTINGS", {})
        scheme = spectacular["APPEND_COMPONENTS"]["securitySchemes"]["BearerAuth"]
        assert scheme["type"] == "http"
        assert scheme["scheme"] == "bearer"


class TestPublicExports:
    """openapi.py exports the correct public symbols."""

    def test_all_exports(self) -> None:
        from rest_api.openapi import __all__

        required = {
            "ErrorResponseSerializer",
            "ErrorBodySerializer",
            "ErrorDetailSerializer",
            "COMMON_ERROR_RESPONSES",
        }
        assert required.issubset(set(__all__))


# ---------------------------------------------------------------------------
# #447 — query parameters must be declared, not just parsed
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def openapi_schema() -> dict:
    """The generated OpenAPI 3.0 document (same output as GET /api/schema/)."""
    from drf_spectacular.generators import SchemaGenerator

    return SchemaGenerator().get_schema(request=None, public=True)


def _query_params(schema: dict, path: str) -> dict:
    """Return ``{name: parameter}`` for the GET operation's query parameters."""
    assert path in schema["paths"], (
        f"{path} missing from the OpenAPI schema; available: "
        f"{sorted(p for p in schema['paths'] if 'bundle' in p or 'search' in p)}"
    )
    operation = schema["paths"][path]["get"]
    return {
        p["name"]: p for p in operation.get("parameters", []) if p["in"] == "query"
    }


class TestDocumentedQueryParameters:
    """#447: drf-spectacular cannot see ``request.query_params.get(...)``.

    Both endpoints below read their inputs straight off ``query_params``, so
    without an explicit ``@extend_schema(parameters=[...])`` the generated
    document advertised no query parameters at all. requirement-bundle
    documented only its path ``id`` while accepting six, and /search/
    documented none while *requiring* two -- a generated client could only
    produce requests the server rejects with 400. That also left the correct
    bundle path undiscoverable from the spec alone (#446).
    """

    BUNDLE_PATH = "/api/v1/architecture/{id}/requirement-bundle/"
    SEARCH_PATH = "/api/v1/search/"

    def test_requirement_bundle_documents_every_accepted_query_param(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, self.BUNDLE_PATH)
        assert set(params) == {
            "depth",
            "filter_mode",
            "fields",
            "output_format",
            "mode",
            "async",
        }

    def test_requirement_bundle_enums_match_the_validated_values(
        self, openapi_schema: dict
    ) -> None:
        # The view answers 400 for anything outside these sets, so the schema
        # has to name them or a client cannot avoid the rejection.
        params = _query_params(openapi_schema, self.BUNDLE_PATH)
        assert set(params["mode"]["schema"]["enum"]) == {"raw", "compressed"}
        assert set(params["output_format"]["schema"]["enum"]) == {
            "json",
            "markdown",
            "csv",
        }

    def test_search_documents_its_two_mandatory_params(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, self.SEARCH_PATH)
        assert params["q"]["required"] is True
        assert params["workspace_id"]["required"] is True
        assert {"type", "page", "limit"}.issubset(set(params))

    def test_search_documents_include_outdated_as_optional(
        self, openapi_schema: dict
    ) -> None:
        """P6 / D13: the opt-in that restores outdated hits must be discoverable."""
        params = _query_params(openapi_schema, self.SEARCH_PATH)
        param = params["include_outdated"]
        # Optional: OpenAPI omits ``required`` entirely for an optional param.
        assert param.get("required", False) is False
        assert "outdated" in param.get("description", "").lower()

    def test_search_declares_the_deprecated_include_deleted_alias(
        self, openapi_schema: dict
    ) -> None:
        """F3: the alias is accepted by the shared parser, so it is documented."""
        params = _query_params(openapi_schema, self.SEARCH_PATH)
        alias = params["include_deleted"]
        assert alias.get("deprecated") is True
        assert alias.get("required", False) is False


# ---------------------------------------------------------------------------
# #1362(a) — the review queue's mandatory workspace_id must be discoverable
# ---------------------------------------------------------------------------


class TestReviewQueueQueryParameters:
    """#1362(a): ``GET /api/v1/reviews/pending/`` *requires* ``workspace_id``
    (400 "workspace_id is required" without it) while the OpenAPI document
    declared no query parameter at all — an agent could only learn the
    parameter by trying. Same contract gap class as #447.
    """

    FLAT_PATH = "/api/v1/reviews/pending/"
    ROOT_PATH = "/api/v1/reviews/"
    NESTED_PATH = "/api/v1/workspaces/{workspace_id}/reviews/pending/"

    def test_flat_route_documents_the_required_workspace_id(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, self.FLAT_PATH)
        assert params["workspace_id"]["required"] is True
        assert {"item_type", "state"}.issubset(set(params))

    def test_collection_root_documents_the_required_workspace_id(
        self, openapi_schema: dict
    ) -> None:
        """``/api/v1/reviews/`` is the same view under its natural URL — it
        must document the same parameters."""
        params = _query_params(openapi_schema, self.ROOT_PATH)
        assert params["workspace_id"]["required"] is True

    def test_path_scoped_route_documents_the_optional_filters(
        self, openapi_schema: dict
    ) -> None:
        """The nested route takes the workspace from its path segment and
        declares the two optional filters."""
        params = _query_params(openapi_schema, self.NESTED_PATH)
        assert {"item_type", "state"}.issubset(set(params))
        assert "workspace_id" not in params
        assert "workspace_id" in {
            p["name"]
            for p in openapi_schema["paths"][self.NESTED_PATH]["get"].get(
                "parameters", []
            )
            if p["in"] == "path"
        }


# ---------------------------------------------------------------------------
# #696 — the login body token is deprecated and must say so
# ---------------------------------------------------------------------------


class TestLoginBodyTokenDeprecation:
    """#696 (review C-3): clients must be able to discover the deprecation.

    The `token` field of the login response body stays for API/CI tooling, but
    an undocumented deprecation is invisible to generated clients — they would
    keep wiring it into JavaScript and re-open the XSS vector REQ-052 closed.
    """

    LOGIN_PATH = "/api/v1/auth/login/"

    def test_login_documents_deprecation_and_the_opt_out_flag(
        self, openapi_schema: dict
    ) -> None:
        post = openapi_schema["paths"][self.LOGIN_PATH]["post"]
        description = post.get("description", "")

        assert "DEPRECATED" in description
        assert "AUTH_LOGIN_INCLUDE_BODY_TOKEN" in description

    def test_login_documents_the_cookie_as_the_supported_path(
        self, openapi_schema: dict
    ) -> None:
        post = openapi_schema["paths"][self.LOGIN_PATH]["post"]
        description = post.get("description", "")

        assert "reqogniloom_access" in description
        # The 401 contract (REQ-L3-AT001-004) stays documented.
        assert "401" in post.get("responses", {})


# ---------------------------------------------------------------------------
# #1383 — the SE-Auditor report's pagination + count contract is discoverable
# ---------------------------------------------------------------------------


AUDIT_PATH = "/api/v1/workspaces/{workspace_id}/audit/"

#: Every query parameter the audit view actually parses (#1383). Before this,
#: the generated document advertised none of them (#447 class of gap).
AUDIT_QUERY_PARAMETERS = {
    "page_size",
    "limit",
    "offset",
    "include_suppressed",
    "scope",
    "scope_artifact_id",
    "rule_id",
    "severity",
    "artifact_type",
    "tier",
}

#: Response-body fields #1382/#1383 make part of the public contract.
AUDIT_REPORT_FIELDS = {
    "tier",
    "scope",
    "scope_artifact_id",
    "counts",
    "page_counts",
    "truncated",
    "total_findings_available",
    "total_blockers_available",
    "total_effective_blockers",
    "total_warnings_available",
    "total_suppressed_available",
    "total_suppressed_blockers_available",
    "suppressed_filtered",
    "offset",
    "next_offset",
    "findings",
}

AUDIT_COUNT_FIELDS = {
    "total",
    "blockers",
    "warnings",
    "suppressed",
    "suppressed_blockers",
}


def _resolve(schema: dict, node: dict) -> dict:
    """Resolve a ``$ref`` (also wrapped in ``allOf``) against the components."""
    while "allOf" in node:
        node = node["allOf"][0]
    ref = node.get("$ref")
    if not ref:
        return node
    return schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]


class TestAuditReportContract:
    """#1383: the audit endpoint must document what it parses and returns."""

    def test_documents_every_accepted_query_parameter(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, AUDIT_PATH)
        assert AUDIT_QUERY_PARAMETERS.issubset(set(params))

    def test_page_size_and_limit_document_the_cap_without_a_schema_maximum(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, AUDIT_PATH)
        for name in ("page_size", "limit"):
            assert params[name]["schema"]["minimum"] == 1
            # FR-08/#1382: the parser accepts values above 500 and the service
            # caps the window — advertising `maximum: 500` contradicted that.
            assert "maximum" not in params[name]["schema"]
            assert "capped at 500" in params[name]["description"]
        assert params["offset"]["schema"]["minimum"] == 0
        assert set(params["scope"]["schema"]["enum"]) == {
            "document",
            "project",
            "global",
        }
        assert params["include_suppressed"]["schema"]["default"] is True

    def test_pagination_parameters_document_repeat_rejection(
        self, openapi_schema: dict
    ) -> None:
        """FR-10: repeats are a 400 — the description must say so."""
        params = _query_params(openapi_schema, AUDIT_PATH)
        for name in ("page_size", "limit", "offset"):
            assert "at most once" in params[name]["description"]

    def test_include_suppressed_documents_the_accepted_literals(
        self, openapi_schema: dict
    ) -> None:
        """FR-11/#1382: only `true`/`false`, case-insensitive and trimmed.

        The parser accepts `TRUE` and ` False ` (see
        ``_parse_include_suppressed``), so the document must not claim the
        lowercase literals are the only spellings. Repeats are a 400 like the
        pagination parameters.
        """
        params = _query_params(openapi_schema, AUDIT_PATH)
        description = params["include_suppressed"]["description"].lower()
        assert "`true`" in description and "`false`" in description
        assert "case-insensitive" in description
        assert "whitespace" in description
        assert "at most once" in description

    def test_counts_and_page_counts_have_distinguishable_schemas(
        self, openapi_schema: dict
    ) -> None:
        """FR-03: ground truth vs window must not be the same schema."""
        operation = openapi_schema["paths"][AUDIT_PATH]["get"]
        response_schema = operation["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        report = _resolve(openapi_schema, response_schema)
        properties = report["properties"]

        counts_node = properties["counts"]
        page_node = properties["page_counts"]
        counts = _resolve(openapi_schema, counts_node)
        page_counts = _resolve(openapi_schema, page_node)

        assert counts is not page_counts
        assert set(counts["properties"]) == AUDIT_COUNT_FIELDS
        assert set(page_counts["properties"]) == AUDIT_COUNT_FIELDS

        # The indistinguishable part was `blockers`: waiver-aware in counts,
        # raw in page_counts. Each block must say which one it is.
        counts_blockers = counts["properties"]["blockers"]["description"].lower()
        page_blockers = page_counts["properties"]["blockers"]["description"].lower()
        assert counts_blockers != page_blockers
        assert "waiver" in counts_blockers
        assert "raw" in page_blockers

        # Both blocks document their identity.
        assert "suppressed_blockers" in report["properties"]["counts"]["description"]
        assert "blockers + warnings" in report["properties"]["page_counts"][
            "description"
        ]

    def test_response_documents_counts_page_counts_and_next_offset(
        self, openapi_schema: dict
    ) -> None:
        operation = openapi_schema["paths"][AUDIT_PATH]["get"]
        response_schema = operation["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        report = _resolve(openapi_schema, response_schema)
        properties = report["properties"]

        assert AUDIT_REPORT_FIELDS.issubset(set(properties))

        counts = _resolve(openapi_schema, properties["counts"])
        page_counts = _resolve(openapi_schema, properties["page_counts"])
        assert set(counts["properties"]) == AUDIT_COUNT_FIELDS
        assert set(page_counts["properties"]) == AUDIT_COUNT_FIELDS

        assert properties["next_offset"]["type"] == "integer"
        assert properties["next_offset"]["nullable"] is True
        assert properties["findings"]["type"] == "array"
        finding_item = _resolve(openapi_schema, properties["findings"]["items"])
        assert finding_item["type"] == "object"

    def test_declares_the_400_validation_response(self, openapi_schema: dict) -> None:
        operation = openapi_schema["paths"][AUDIT_PATH]["get"]
        assert "400" in operation["responses"]


# ---------------------------------------------------------------------------
# #1613 — filter values are documented enums, not free text
# ---------------------------------------------------------------------------


METRICS_PATH = "/api/v1/metrics/"


class TestFilterEnumParameters:
    """#1613: ``audit?tier=`` and ``metrics?timeframe=`` reject unknown values.

    The parser and the generated document must agree: if the endpoint answers
    400 for a value, the parameter description has to say which values it
    accepts instead.
    """

    def test_audit_tier_is_documented_as_an_enum(self, openapi_schema: dict) -> None:
        params = _query_params(openapi_schema, AUDIT_PATH)
        # drf-spectacular sorts enum values; the accepted set is what matters.
        assert set(params["tier"]["schema"]["enum"]) == {
            "minimal",
            "standard",
            "extended",
        }

    def test_metrics_timeframe_is_documented_as_an_enum(
        self, openapi_schema: dict
    ) -> None:
        params = _query_params(openapi_schema, METRICS_PATH)
        # drf-spectacular sorts enum values; the accepted set is what matters.
        assert set(params["timeframe"]["schema"]["enum"]) == {
            "P7D",
            "P30D",
            "P90D",
        }


# ---------------------------------------------------------------------------
# R7.1 — the document reading view's Markdown export is discoverable
# ---------------------------------------------------------------------------


DOCUMENT_VIEW_PATH = "/api/v1/documents/{id}/view/"


class TestDocumentViewMarkdownExport:
    """``?format=markdown`` (plan R7.1) is the same operation, two media types.

    A client can only use the export if the document names the parameter and
    both representations; the route inventory must stay untouched (no new
    operation — the gate for that is ``test_schema_completeness_1388``).
    """

    def test_documents_the_format_parameter(self, openapi_schema: dict) -> None:
        params = _query_params(openapi_schema, DOCUMENT_VIEW_PATH)

        assert set(params["format"]["schema"]["enum"]) == {"json", "markdown"}

    def test_publishes_both_representations(self, openapi_schema: dict) -> None:
        operation = openapi_schema["paths"][DOCUMENT_VIEW_PATH]["get"]
        content = operation["responses"]["200"]["content"]

        assert {"application/json", "text/markdown"} <= set(content)
        assert "ETag" in operation["responses"]["200"]["headers"]


# ---------------------------------------------------------------------------
# #1883 — the allocation-coverage route's 200 body is a report, not an element
# ---------------------------------------------------------------------------


ALLOCATION_COVERAGE_PATH = "/api/v1/architecture/{id}/allocation-coverage/"


class TestAllocationCoverageContract:
    """GH-1883: the route published an ``ArchitectureElement`` while serving
    ``{allocated_count, not_allocatable_count, coverage_percent,
    unallocated_requirements}``. A generated client typed the response as the
    wrong object and could not discover the percentage field's unit.
    """

    def test_declares_the_coverage_report_schema(self, openapi_schema: dict) -> None:
        operation = openapi_schema["paths"][ALLOCATION_COVERAGE_PATH]["get"]
        response_schema = operation["responses"]["200"]["content"][
            "application/json"
        ]["schema"]

        # drf-spectacular strips the ``Serializer`` suffix from component names.
        assert response_schema.get("$ref", "").endswith(
            "/ArchitectureAllocationCoverage"
        )
        # The lie this issue is about: it must no longer point at the entity.
        assert not response_schema.get("$ref", "").endswith(
            "/ArchitectureElement"
        )

    def test_declares_the_four_report_fields(self, openapi_schema: dict) -> None:
        operation = openapi_schema["paths"][ALLOCATION_COVERAGE_PATH]["get"]
        response_schema = operation["responses"]["200"]["content"][
            "application/json"
        ]["schema"]
        report = _resolve(openapi_schema, response_schema)

        assert set(report["properties"]) == {
            "allocated_count",
            "not_allocatable_count",
            "coverage_percent",
            "unallocated_requirements",
        }
        assert "coverage_ratio" not in report["properties"]
        coverage = report["properties"]["coverage_percent"]
        assert "0…100" in coverage["description"]

        row = _resolve(
            openapi_schema,
            report["properties"]["unallocated_requirements"]["items"],
        )
        assert set(row["properties"]) == {"id", "uid", "title"}


# ---------------------------------------------------------------------------
# API-006 — the common-error docstring must not claim DRF emits the envelope
# ---------------------------------------------------------------------------


def test_common_error_docstring_corrected(openapi_schema: dict) -> None:
    """API-006: 405/415 are declared on every operation; 409/412/429/503 are not.

    The old check merely scanned a docstring for corrected wording. The real
    contract is structural: the postprocessing hook must put 405/415 on every
    operation (uniform canonical body), while operation-specific statuses
    (409/412/429/503 — see CONDITIONAL_REQUEST_OPERATIONS / #1397) must never
    be injected globally. The exact 412 allowlist is verified separately by
    ``test_412_declared_only_on_conditional_operations``.
    """
    operations = [
        operation
        for path_item in openapi_schema.get("paths", {}).values()
        for method, operation in path_item.items()
        if method in _HTTP_METHODS
        and isinstance(operation, dict)
        and "responses" in operation
    ]
    assert operations, "generated schema exposes no operations"

    # 405/415 are safe to declare on every operation (uniform error body).
    for status in ("405", "415"):
        missing = sum(1 for op in operations if status not in op["responses"])
        assert missing == 0, f"{status} missing on {missing} operations"

    # 409/412/429/503 carry operation-specific meaning: never global. Each may
    # appear on a subset (412 on the conditional-request allowlist), but not on
    # every operation — a global injection would advertise impossible failures.
    total = len(operations)
    for status in ("409", "412", "429", "503"):
        declaring = sum(1 for op in operations if status in op["responses"])
        assert declaring < total, (
            f"{status} globally injected: declared on all {total} operations"
        )


# ---------------------------------------------------------------------------
# R2A-001 — ErrorBody.details accepts both the array and object shapes
# ---------------------------------------------------------------------------


def test_error_body_details_is_one_of(openapi_schema: dict) -> None:
    """``details`` is a oneOf: field-detail array (legacy) or generic object.

    The array branch keeps every existing client valid; the object branch lets
    producers that emit a structured detail object stay within the contract.
    """
    body = openapi_schema["components"]["schemas"]["ErrorBody"]
    details = body["properties"]["details"]
    assert "oneOf" in details, details
    branches = details["oneOf"]
    assert len(branches) == 2, branches

    array_branch = next(b for b in branches if b.get("type") == "array")
    object_branch = next(b for b in branches if b.get("type") == "object")
    assert array_branch["items"]["$ref"].endswith("/ErrorDetail")
    assert object_branch["additionalProperties"] is True
    # The referenced component must still be published, not a dangling ref.
    assert "ErrorDetail" in openapi_schema["components"]["schemas"]


# ---------------------------------------------------------------------------
# API-006 / #1397 — a global 412 would break the conditional-request gate
# ---------------------------------------------------------------------------

_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def test_412_declared_only_on_conditional_operations(openapi_schema: dict) -> None:
    """412 must appear on exactly the allowlisted operations, nowhere else.

    This is the guard against 'simulating' API-006 by adding 412 (or 409/429)
    to COMMON_ERROR_RESPONSES: the postprocessing hook injects those into every
    operation, which would put a 412 on hundreds of routes and break the #1397
    gate. Only 400/401/403/404/405/415/500 may be global.
    """
    from rest_api.conditional_requests import (
        CONDITIONAL_POST_ENTITY_OPERATIONS,
        CONDITIONAL_REQUEST_OPERATIONS,
    )

    # Plan S5.6: the entity-guarded POST actions (impact-findings adopt,
    # waive-truncated-impact, both router spellings) honour If-Match against
    # the entity ETag and answer 412, so they are part of the 412 contract
    # exactly like the conditional PATCH operations.
    expected_412 = (
        set(CONDITIONAL_REQUEST_OPERATIONS) | set(CONDITIONAL_POST_ENTITY_OPERATIONS)
    )

    declared_412: set[tuple[str, str]] = set()
    for path, path_item in openapi_schema.get("paths", {}).items():
        for method, operation in path_item.items():
            if method not in _HTTP_METHODS or not isinstance(operation, dict):
                continue
            if "412" in operation.get("responses", {}):
                declared_412.add((path, method))

    assert declared_412 == expected_412, (
        f"412 drift: unexpected={declared_412 - expected_412} "
        f"missing={expected_412 - declared_412}"
    )


# ---------------------------------------------------------------------------
# H-134 / #2518 — the served-document cache is bounded
# ---------------------------------------------------------------------------


class TestServedDocumentCacheIsBounded:
    """H-134: ``?version=`` is client-controlled, so the cache must not grow.

    ``CachedOpenApiJsonView`` keys its process-wide cache on the requested
    ``?version=`` value; without a bound any caller could make the process
    retain one rendered document per invented version.
    """

    def test_many_versions_keep_the_cache_at_its_limit(self, monkeypatch) -> None:
        from rest_framework.test import APIRequestFactory

        from rest_api import openapi

        saved = dict(openapi._CACHE)
        openapi._CACHE.clear()
        try:

            def fake_render(self, request) -> "openapi._CachedDocument":
                return openapi._CachedDocument(
                    content=b"{}",
                    content_type="application/json",
                    content_disposition="",
                    etag='"etag"',
                )

            monkeypatch.setattr(
                openapi.CachedOpenApiJsonView, "_render_document", fake_render
            )
            view = openapi.CachedOpenApiJsonView()
            factory = APIRequestFactory()
            limit = openapi.OPENAPI_CACHE_MAX_ENTRIES

            for index in range(limit * 3):
                response = view._get_schema_response(
                    factory.get("/openapi.json", {"version": f"v{index}"})
                )
                assert response.status_code == 200

            assert len(openapi._CACHE) == limit

            # LRU: the newest version is a hit, the oldest was evicted.
            calls: list[str] = []

            def counting_render(self, request) -> "openapi._CachedDocument":
                calls.append(request.GET["version"])
                return fake_render(self, request)

            monkeypatch.setattr(
                openapi.CachedOpenApiJsonView, "_render_document", counting_render
            )
            newest = f"v{limit * 3 - 1}"
            view._get_schema_response(factory.get("/openapi.json", {"version": newest}))
            assert calls == []
            view._get_schema_response(factory.get("/openapi.json", {"version": "v0"}))
            assert calls == ["v0"]
        finally:
            openapi._CACHE.clear()
            openapi._CACHE.update(saved)


# ---------------------------------------------------------------------------
# R2A-002 — the published schema version is the live application version
# ---------------------------------------------------------------------------


def test_schema_info_version_matches_app_version(openapi_schema: dict) -> None:
    """schema.info.version == get_app_version() == GET /api/v1/version/.

    The static SPECTACULAR_SETTINGS fallback must be overwritten by the
    postprocessing hook with the single source of truth in reqogniloom.version,
    so clients never see two different versions.
    """
    from rest_framework.test import APIClient

    from reqogniloom.version import get_app_version

    expected = get_app_version()
    assert openapi_schema["info"]["version"] == expected

    response = APIClient().get("/api/v1/version/")
    assert response.status_code == 200
    assert response.json()["app_version"] == expected
