"""#2349 - the TraceLink request schema documents the allowed pair matrix.

The matrix used to be discoverable only from a 400 message. It is now part of
the OpenAPI description of ``TraceLinkRequest.link_type``, generated from
``link_types.builtin`` (so it cannot drift from the seeded catalog).
"""
from __future__ import annotations

import pytest
from drf_spectacular.generators import SchemaGenerator


@pytest.fixture(scope="module")
def link_type_description() -> str:
    schema = SchemaGenerator().get_schema(request=None, public=True)
    component = schema["components"]["schemas"]["TraceLinkRequest"]
    return component["properties"]["link_type"]["description"]


def test_the_tracelink_request_documents_the_vmodel_pairs(
    link_type_description: str,
) -> None:
    assert "derives-from" in link_type_description
    assert "StakeholderNeed -> Requirement" in link_type_description
    assert "Requirement -> StakeholderNeed" in link_type_description
    assert "satisfies" in link_type_description
    assert "Requirement -> ArchitectureElement" in link_type_description


def test_the_tracelink_request_explains_wildcards_and_subtypes(
    link_type_description: str,
) -> None:
    assert "`*` matches any artifact type" in link_type_description
    assert "ArchitectureElement:function" in link_type_description
    # The per-workspace catalog is the authoritative matrix, not this default.
    assert "/link-type-definitions/" in link_type_description
