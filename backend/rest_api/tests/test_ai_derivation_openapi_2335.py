"""Issue #2335: the AI-derivation OpenAPI contract must match the runtime.

drf-spectacular falls back to the ViewSet's entity serializer for actions that
declare no request schema. That made ``POST /requirements/{id}/derive/``
advertise the full ``RequirementRequest`` (incl. a mandatory ``workspace_id``)
although the handler reads only ``title``/``architecture_element_id``/
``description``, and it made ``decompose-next-level/`` advertise a body the
handler never reads at all.

These tests pin the generated document to what the handlers actually consume:

* the ``derive`` body declares exactly the three read fields (and no
  ``workspace_id``);
* ``decompose-next-level``, ``suggest-architecture`` and ``derive-testcase``
  document no request body;
* the stakeholder-need preview actions document only the optional ``n``;
* ``main-goals/generate`` documents only ``workspace_id``;
* the documented response codes include the ones the runtime really produces
  (400 for the architecture-allocation precondition, 503 for an unavailable
  LLM provider, ...).
"""
from __future__ import annotations

import json

import pytest
from drf_spectacular.generators import SchemaGenerator

_REQUIREMENT_DERIVE = "/api/v1/requirements/{id}/derive/"
_REQUIREMENT_DECOMPOSE = "/api/v1/requirements/{id}/decompose-next-level/"
_NEED_DERIVE_ACTIONS = (
    "/api/v1/needs/{id}/derive/",
    "/api/v1/needs/{id}/derive-requirements/",
)
_MAIN_GOAL_GENERATE = "/api/v1/main-goals/generate/"


@pytest.fixture(scope="module")
def schema() -> dict:
    """The live drf-spectacular document, generated once for this module."""
    return SchemaGenerator().get_schema(request=None, public=True)


def _operation(schema: dict, path: str, method: str) -> dict:
    assert path in schema["paths"], f"{path} is not published"
    return schema["paths"][path][method]


def _resolve(schema: dict, node: dict) -> dict:
    """Follow a ``$ref`` into the component it names (one hop is enough)."""
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        assert ref.startswith("#/components/schemas/"), ref
        node = schema["components"]["schemas"][ref.rsplit("/", 1)[-1]]
    return node


def _request_schema(schema: dict, path: str, method: str) -> dict:
    """The single request schema of an operation, independent of content type."""
    content = _operation(schema, path, method).get("requestBody", {}).get("content", {})
    assert content, f"{method.upper()} {path} documents no request body"
    rendered = {
        json.dumps(_resolve(schema, entry.get("schema") or {}), sort_keys=True)
        for entry in content.values()
    }
    assert len(rendered) == 1, (
        f"{method.upper()} {path} documents different schemas per content type"
    )
    return json.loads(rendered.pop())


# ---------------------------------------------------------------------------
# requirement derive/
# ---------------------------------------------------------------------------


def test_requirement_derive_documents_only_the_fields_the_view_reads(schema: dict) -> None:
    request = _request_schema(schema, _REQUIREMENT_DERIVE, "post")

    assert set(request["properties"]) == {
        "title",
        "architecture_element_id",
        "description",
    }
    assert set(request.get("required", [])) == {"title", "architecture_element_id"}
    # The full RequirementRequest the operation used to advertise.
    assert "workspace_id" not in request["properties"]


def test_requirement_derive_documents_the_real_response_codes(schema: dict) -> None:
    responses = _operation(schema, _REQUIREMENT_DERIVE, "post")["responses"]

    # 201 is what the view answers; 409 is an AllocationConflictError from the
    # allocation inside the same transaction.
    assert {"201", "400", "404", "409"} <= set(responses)


# ---------------------------------------------------------------------------
# requirement decompose-next-level/ (and the other body-less AI previews)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        _REQUIREMENT_DECOMPOSE,
        "/api/v1/requirements/{id}/suggest-architecture/",
        "/api/v1/requirements/{id}/derive-testcase/",
    ],
)
def test_bodyless_ai_previews_document_no_request_body(schema: dict, path: str) -> None:
    """These handlers read nothing off request.data -- the {id} is the input."""
    assert "requestBody" not in _operation(schema, path, "post")


def test_decompose_next_level_documents_the_allocation_precondition(schema: dict) -> None:
    responses = _operation(schema, _REQUIREMENT_DECOMPOSE, "post")["responses"]

    assert "400" in responses
    assert "architecture element" in responses["400"]["description"].lower()
    # An unavailable provider is a real answer of the LLM-backed flow.
    assert "503" in responses


# ---------------------------------------------------------------------------
# stakeholder need derive/ + derive-requirements/
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", _NEED_DERIVE_ACTIONS)
def test_need_derive_actions_document_only_n(schema: dict, path: str) -> None:
    request = _request_schema(schema, path, "post")

    assert set(request["properties"]) == {"n"}
    assert "required" not in request or not request["required"]
    # The full StakeholderNeedRequest the operations used to advertise.
    assert "workspace_id" not in request["properties"]


# ---------------------------------------------------------------------------
# main-goals generate/
# ---------------------------------------------------------------------------


def test_main_goal_generate_documents_only_workspace_id(schema: dict) -> None:
    request = _request_schema(schema, _MAIN_GOAL_GENERATE, "post")

    assert set(request["properties"]) == {"workspace_id"}
    assert request.get("required") == ["workspace_id"]
    # `content` belongs to the manual create, not to the aggregation.
    assert "content" not in request["properties"]
