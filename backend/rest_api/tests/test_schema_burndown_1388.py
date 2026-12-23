"""#1388 ratchet: the untyped fallback stays at zero.

The burndown typed every REST view, so ``UNTYPED_VIEW_ALLOWLIST`` is empty and
``untyped_views_used()`` records nothing. That is the *end state*, not a
snapshot: ENT-E1 = A ("burn down to zero, no permanent allowlist") holds, so a
view that starts using the permissive fallback again is a regression and must
fail the build rather than land in a list.

This module is the permanent ratchet for that state. It is deliberately
independent of the main gate
(``rest_api.tests.test_schema_completeness_1388``): it does not import that
module's helpers or constants, so it keeps guarding even if the gate is
restructured. Both files traverse the generated document themselves.

No absolute document counts appear here on purpose — the invariant is "zero
fallbacks", not a frozen inventory size.

The second invariant is just as absolute: every operation that answers a 2xx
with a body must publish the shape it returns. There is no pin and no exemption
set for that either — a single operation that drops its `content` schema fails
the build.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from drf_spectacular.drainage import reset_generator_stats
from drf_spectacular.generators import SchemaGenerator

from mcp_server.tests.entity_surface_matrix import (
    REST_WRITE_ONLY_BY_DESIGN,
    TOOL_REST_TWINS,
    WRITE_METHODS,
)
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS
from rest_api.schema import (
    UNTYPED_VIEW_ALLOWLIST,
    untyped_operation_count,
    untyped_views_used,
)

_NON_OPERATION_KEYS = {"parameters", "summary", "description", "servers", "$ref"}

#: Operations that *always* answer a 4xx by design, so they carry no success
#: response to describe. Local copy (not imported from the gate test):
#: ``Baseline`` is immutable, ``PATCH`` is documented as 405 and never 2xx.
_ALWAYS_4XX_OPERATIONS = {
    ("/api/v1/baselines/{id}/", "patch"),
}

#: Success statuses that answer without a body by definition.
_BODYLESS_STATUSES = {"204", "205"}


@pytest.fixture(scope="module")
def generated() -> dict:
    """Generate the document once and capture what the generator recorded."""
    reset_generator_stats()
    schema = SchemaGenerator().get_schema(request=None, public=True)
    # Lower bound for every assertion below. They all *walk* the document, so a
    # generator that emitted an empty one (``{"paths": {}}``) would satisfy
    # "zero untyped / zero fallback" without ever looking at an operation —
    # a vacuous pass, which is exactly the failure mode a ratchet must not
    # have. The bound is "not empty", deliberately not an operation count: the
    # inventory size is not what this module pins (see the module docstring).
    assert schema.get("paths"), (
        "the generator produced a document without any paths; every ratchet "
        "assertion below would pass without inspecting a single operation"
    )
    assert next(_operations(schema), None) is not None, (
        "the generated document declares no operations; the ratchet has "
        "nothing to check"
    )
    return {
        "schema": schema,
        "used": untyped_views_used(),
        "operation_count": untyped_operation_count(),
    }


def _operations(schema: dict):
    """Yield ``(path, method, operation)`` for every real operation."""
    for path, path_item in schema["paths"].items():
        for method, operation in path_item.items():
            if method in _NON_OPERATION_KEYS or not isinstance(operation, dict):
                continue
            yield path, method, operation


def _iter_reachable_schemas(node: object, document: dict, seen: set[int] | None = None):
    """Yield every schema dict reachable from *node*, following one ``$ref`` hop.

    A fallback nested inside a paginated envelope or a component is only
    reachable through ``#/components/schemas/``, so an inline-only walk would
    miss it.
    """
    seen = set() if seen is None else seen
    stack: list[object] = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if id(current) in seen:
                continue
            seen.add(id(current))
            yield current
            ref = current.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
                component = (
                    (document.get("components") or {})
                    .get("schemas", {})
                    .get(ref.rsplit("/", 1)[-1])
                )
                if component is not None:
                    stack.append(component)
            stack.extend(
                value for value in current.values() if isinstance(value, (dict, list))
            )
        elif isinstance(current, list):
            stack.extend(
                value for value in current if isinstance(value, (dict, list))
            )


def _is_fallback(node: dict) -> bool:
    """Whether *node* is the permissive fallback (marker or its description)."""
    if node.get("x-reqlo-untyped") is True:
        return True
    return "Permissive fallback" in (node.get("description") or "")


def test_allowlist_is_empty() -> None:
    """A permanent allowlist is not the target state (ENT-E1 = A).

    An entry is admissible only with a documented justification for that
    specific view; while ENT-E1 = A holds, any entry counts as a regression.
    """
    assert UNTYPED_VIEW_ALLOWLIST == {}, (
        "UNTYPED_VIEW_ALLOWLIST must stay empty: every view is typed, and an "
        "entry is only admissible with a documented reason for that view. "
        f"Offending entries: {sorted(UNTYPED_VIEW_ALLOWLIST)}"
    )


def test_no_view_uses_the_fallback(generated: dict) -> None:
    """No view may reach the permissive fallback during a real generation."""
    assert generated["used"] == frozenset(), (
        "these views fell back to the permissive schema and need a serializer:\n"
        + "\n".join(sorted(generated["used"]))
    )
    assert generated["operation_count"] == 0, (
        f"{generated['operation_count']} operations used the permissive "
        "fallback; the burndown requires zero"
    )


def test_no_operation_carries_the_fallback_marker(generated: dict) -> None:
    """The published document contains no fallback schema at all.

    Walks the whole document (paths and components) so a fallback hidden in a
    paginated envelope or a shared component is caught as well.
    """
    document = generated["schema"]
    offenders = [
        (node.get("description") or "")[:120]
        for node in _iter_reachable_schemas(document, document)
        if _is_fallback(node)
    ]
    assert offenders == [], (
        "the document still carries permissive fallback schemas "
        "(x-reqlo-untyped / 'Permissive fallback'):\n" + "\n".join(offenders)
    )


def test_every_operation_with_a_body_response_declares_content(
    generated: dict,
) -> None:
    """A 2xx that is not 204/205 must publish the shape it returns.

    This is the contract the burndown was about: a status code alone leaves a
    generated client unable to tell a body from no body. Operations whose only
    success status is bodyless (``204``/``205``) are exempt, as is the
    documented always-4xx route, which has no success response to describe.
    Nothing else is: there is no exemption set, so any operation that stops
    declaring its body fails the build (ENT-E1 = A).
    """
    document = generated["schema"]
    missing: set[tuple[str, str]] = set()
    for path, method, operation in _operations(document):
        if (path, method) in _ALWAYS_4XX_OPERATIONS:
            continue
        responses = operation.get("responses") or {}
        success = [code for code in responses if str(code).startswith("2")]
        if not success:
            continue
        if all(code in _BODYLESS_STATUSES for code in success):
            continue
        if not any((responses[code] or {}).get("content") for code in success):
            missing.add((path, method))
    assert missing == set(), (
        "these operations answer a 2xx with a body but publish no content "
        "schema:\n" + "\n".join(f"{m.upper()} {p}" for p, m in sorted(missing))
    )


# ---------------------------------------------------------------------------
# Reaction-rule warning envelope (SPEC-reaction-rules 6.4, AC-18)
# ---------------------------------------------------------------------------

#: Deprecated REST alias prefixes that map onto the canonical collections.
_PATH_ALIASES = {
    "testcases": "test-cases",
    "changerequests": "change-requests",
    "tracelinks": "trace-links",
    "maingoals": "main-goals",
}


def _artifact_collections() -> tuple[str, ...]:
    """Canonical REST collections of the 16 artifact types, from the router.

    ``rest_api.urls.router`` is the single source of the registered collection
    paths; the alias spellings (:data:`_PATH_ALIASES`) are dropped so every
    artifact type is checked under its canonical route. A renamed or removed
    collection therefore fails here instead of living on as a stale literal.
    """
    from rest_api.urls import router

    viewsets = {f"{item_type}ViewSet" for item_type in ARTIFACT_TYPE_MODELS}
    return tuple(
        sorted(
            prefix
            for prefix, viewset, _basename in router.registry
            if viewset.__name__ in viewsets
            and _PATH_ALIASES.get(prefix, prefix) == prefix
        )
    )


#: Canonical REST collections of the 16 artifact types.
_ARTIFACT_COLLECTIONS = _artifact_collections()

#: Collections whose PATCH updates in place (Goal answers 405 by design and
#: MainGoal publishes no PATCH at all).
_UPDATE_COLLECTIONS = tuple(
    c for c in _ARTIFACT_COLLECTIONS if c not in ("goals", "main-goals")
)


def _success_response_schema(document: dict, operation: dict) -> dict | None:
    responses = operation.get("responses") or {}
    codes = sorted(
        code for code in responses if str(code).startswith("2")
    )
    if not codes:
        return None
    response = responses[codes[0]] or {}
    content = response.get("content") or {}
    media = content.get("application/json") or {}
    return media.get("schema")


def _resolve_schema(document: dict, node: dict | None) -> dict:
    """Follow ``$ref``/``allOf`` one level at a time."""
    while isinstance(node, dict):
        if "allOf" in node:
            node = node["allOf"][0]
            continue
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            node = (document.get("components") or {}).get("schemas", {}).get(
                ref.rsplit("/", 1)[-1], {}
            )
            continue
        return node
    return {}


def _declares_warnings(document: dict, schema: dict | None) -> bool:
    resolved = _resolve_schema(document, schema)
    return "warnings" in (resolved.get("properties") or {})


def _assert_warnings_on_schema(document: dict, schema: dict, label: str) -> None:
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert "warnings" in properties, (
        f"{label}: write response does not document the additive ``warnings`` key"
    )
    warning_field = properties["warnings"]
    assert warning_field.get("type") == "array", label
    items = _resolve_schema(document, warning_field.get("items"))
    assert {"code", "detail", "rule"}.issubset(
        set((items.get("properties") or {}).keys())
    ), f"{label}: warnings items must be RuleWarning{{code, detail, rule}}"


def _assert_warnings_property(document: dict, operation: dict, label: str) -> None:
    schema = _success_response_schema(document, operation)
    assert schema is not None, f"{label}: no success response schema"
    _assert_warnings_on_schema(document, schema, label)


def test_reaction_rule_warnings_are_documented_only_on_write_actions(
    generated: dict,
) -> None:
    """Every artifact create/update/transition/reactivate documents warnings.

    The entity serializers stay untouched: the GET list/detail and the entity
    fields of the write responses do not publish ``warnings``.
    """
    document = generated["schema"]
    paths = document["paths"]

    for collection in _ARTIFACT_COLLECTIONS:
        create = paths[f"/api/v1/{collection}/"]["post"]
        _assert_warnings_property(document, create, f"POST /api/v1/{collection}/")

        transition = paths[f"/api/v1/{collection}/{{id}}/transitions/"]["post"]
        _assert_warnings_property(
            document, transition, f"POST /api/v1/{collection}/{{id}}/transitions/"
        )

        reactivate_path = f"/api/v1/{collection}/{{id}}/reactivate/"
        if reactivate_path in paths and "post" in paths[reactivate_path]:
            _assert_warnings_property(
                document, paths[reactivate_path]["post"], f"POST {reactivate_path}"
            )

        for method in ("get",):
            for path in (
                f"/api/v1/{collection}/",
                f"/api/v1/{collection}/{{id}}/",
            ):
                operation = paths.get(path, {}).get(method)
                if operation is None:
                    continue
                schema = _success_response_schema(document, operation)
                assert not _declares_warnings(document, schema), (
                    f"GET {path} must not publish the write-only ``warnings`` key"
                )

    for collection in _UPDATE_COLLECTIONS:
        update = paths[f"/api/v1/{collection}/{{id}}/"]["patch"]
        _assert_warnings_property(
            document, update, f"PATCH /api/v1/{collection}/{{id}}/"
        )

    schemas = (document.get("components") or {}).get("schemas", {})
    rule_warning = schemas.get("RuleWarning") or schemas.get("RuleWarningSerializer")
    assert rule_warning is not None, "RuleWarning schema component is missing"
    assert {"code", "detail", "rule"}.issubset(
        set((rule_warning.get("properties") or {}).keys())
    )


# ---------------------------------------------------------------------------
# Derived rule write surface (replaces the old hand-written special list)
# ---------------------------------------------------------------------------

_BACKEND = Path(__file__).resolve().parents[2]
_OPEN_BASELINE = _BACKEND / "mcp_server/tests/rest_write_surface_baseline.json"

#: Write methods the REST warning middleware can enrich (DELETE has no body).
_ENRICHED_WRITE_METHODS = tuple(m for m in WRITE_METHODS if m != "DELETE")

#: Rule item type collections (+ the generic Artifact backing model): derived
#: write routes under these prefixes persist rule-bearing artifacts.
_WRITE_COLLECTIONS = frozenset(_ARTIFACT_COLLECTIONS) | {"artifacts"}

#: MCP write tools that persist rule item types outside their collection path.
#: Their REST routes are derived from ``TOOL_REST_TWINS`` (same inventory as
#: the write-surface parity ratchet), never hand-written as paths.
_CROSS_CUTTING_RULE_TOOLS = frozenset(
    {
        "architecture.decompose_commit",
        "interview.formalize",
        "suggestion.accept",
    }
)


def _rest_write_operations() -> frozenset[tuple[str, str]]:
    """The REST write surface from the same parity sources as the contract test.

    Same three buckets as ``test_rest_write_surface_parity``: MCP twins from
    ``TOOL_REST_TWINS``, explicit ``REST_WRITE_ONLY_BY_DESIGN`` entries and the
    (currently empty) OPEN baseline. A new published write route regresses the
    parity ratchet first, then lands here.
    """
    open_entries = json.loads(_OPEN_BASELINE.read_text(encoding="utf-8"))[
        "violations"
    ]
    twins = {
        pair
        for pairs in TOOL_REST_TWINS.values()
        for pair in pairs
        if pair[0] in _ENRICHED_WRITE_METHODS
    }
    rest_only = {
        (entry.method, entry.path)
        for entry in REST_WRITE_ONLY_BY_DESIGN
        if entry.method in _ENRICHED_WRITE_METHODS
    }
    open_bucket = {
        (entry.split()[0], entry.split()[1])
        for entry in open_entries
        if entry.split()[0] in _ENRICHED_WRITE_METHODS
    }
    return frozenset(twins | rest_only | open_bucket)


_REST_WRITE_OPERATIONS = _rest_write_operations()


def _canonical_path(path: str) -> str:
    parts = [part for part in path.split("/") if part]
    if len(parts) > 2 and parts[2] in _PATH_ALIASES:
        parts[2] = _PATH_ALIASES[parts[2]]
    canonical = "/" + "/".join(parts)
    return canonical + "/" if path.endswith("/") else canonical


def _cross_cutting_routes() -> frozenset[tuple[str, str]]:
    routes: set[tuple[str, str]] = set()
    for tool in _CROSS_CUTTING_RULE_TOOLS:
        for method, path in TOOL_REST_TWINS[tool]:
            if method in _ENRICHED_WRITE_METHODS:
                routes.add((method, path))
    return frozenset(routes)


def _rule_write_route_candidates() -> list[tuple[str, str]]:
    """All REST write routes on the rule item collections (+ cross-cutting)."""
    candidates = set(_cross_cutting_routes())
    for method, path in _REST_WRITE_OPERATIONS:
        parts = [part for part in path.split("/") if part]
        if len(parts) < 3 or parts[0] != "api" or parts[1] != "v1":
            continue
        collection = _PATH_ALIASES.get(parts[2], parts[2])
        if collection in _WRITE_COLLECTIONS:
            candidates.add((method, path))
    return sorted(candidates)


#: Responses of candidate write routes that deliberately carry NO reaction-rule
#: warnings. Negative classification (fully commented), not a positive
#: allow-list: every other 2xx response on the derived surface must document
#: ``warnings``. Keys use canonical collection paths; alias routes share them.
_NON_RULE_WRITE_RESPONSES: dict[tuple[str, str, str], str] = {
    # --- Ephemeral previews: POST, but persist nothing (#1358) ------------
    ("POST", "/api/v1/adrs/derive-from-decision/", "200"): "ephemeral preview",
    ("POST", "/api/v1/architecture/{id}/derive-risks/", "200"): "ephemeral preview",
    ("POST", "/api/v1/glossary/derive/", "200"): "ephemeral preview",
    ("POST", "/api/v1/needs/{id}/derive/", "200"): "ephemeral preview",
    ("POST", "/api/v1/needs/{id}/derive-requirements/", "200"): "ephemeral preview",
    ("POST", "/api/v1/requirements/{id}/decompose-next-level/", "200"): (
        "ephemeral preview"
    ),
    ("POST", "/api/v1/requirements/{id}/derive-testcase/", "200"): (
        "ephemeral preview"
    ),
    ("POST", "/api/v1/requirements/{id}/suggest-architecture/", "200"): (
        "ephemeral preview"
    ),
    # --- Non-rule bookkeeping writes (not rule item attributes) ------------
    (
        "PATCH",
        "/api/v1/change-requests/{id}/impact-chains/{chain_id}/",
        "200",
    ): "change-impact disposition bookkeeping",
    (
        "PATCH",
        "/api/v1/change-requests/{id}/impact-findings/{finding_id}/",
        "200",
    ): "change-impact disposition bookkeeping",
    (
        "POST",
        "/api/v1/change-requests/{id}/impact-findings/{finding_id}/adopt/",
        "200",
    ): "change-impact disposition bookkeeping",
    (
        "POST",
        "/api/v1/change-requests/{id}/impact-findings/{finding_id}/adopt/",
        "201",
    ): "change-impact disposition bookkeeping",
    (
        "POST",
        "/api/v1/change-requests/{id}/waive-truncated-impact/",
        "200",
    ): "change-impact disposition bookkeeping",
    (
        "POST",
        "/api/v1/change-requests/{id}/analyze-impact/",
        "200",
    ): "change-impact analysis run (own typed warnings field, not RuleWarning)",
    (
        "POST",
        "/api/v1/architecture/{element_id}/release/",
        "202",
    ): "async-queued release (rules run in the worker, not this response)",
    (
        "POST",
        "/api/v1/trace-links/{id}/confirm/",
        "200",
    ): "trace-link proposal confirmation (no rule item write)",
    # Goal rows are immutable: PATCH is documented 405 by design (lineage).
    ("PATCH", "/api/v1/goals/{id}/", "200"): "PATCH answers 405 by design",
    ("PATCH", "/api/v1/icds/{id}/parameters/{parameter_id}/", "200"): (
        "ICD parameter bookkeeping"
    ),
    ("POST", "/api/v1/icds/{id}/parameters/", "201"): "ICD parameter bookkeeping",
    ("POST", "/api/v1/artifacts/{artifact_id}/comments/", "201"): "comment write",
    ("POST", "/api/v1/artifacts/{artifact_id}/memory/", "201"): "memory write",
    ("POST", "/api/v1/artifacts/{id}/move/", "200"): (
        "tree position only (no rule attribute)"
    ),
    ("POST", "/api/v1/documents/projection-status/", "200"): "read-only status POST",
    ("POST", "/api/v1/documents/{id}/confirm-projection/", "200"): (
        "projection bookkeeping"
    ),
    ("POST", "/api/v1/glossary/references/insert/", "200"): "trace-link bookkeeping",
    ("POST", "/api/v1/glossary/references/resolve/", "200"): "read-only status POST",
    ("POST", "/api/v1/glossary/references/upgrade-to-head/", "200"): (
        "read-only status POST"
    ),
}


def _response_schema_for(document: dict, operation: dict, code: str) -> dict | None:
    response = (operation.get("responses") or {}).get(code) or {}
    return (response.get("content") or {}).get("application/json", {}).get("schema")


def _body_success_codes(operation: dict) -> list[str]:
    responses = operation.get("responses") or {}
    return sorted(
        str(code)
        for code in responses
        if str(code).startswith("2") and str(code) not in _BODYLESS_STATUSES
    )


def test_every_rule_running_write_route_documents_warnings(generated: dict) -> None:
    """Every derived rule-running write response documents ``warnings``.

    The route set is derived from the write-surface parity inventory
    (``TOOL_REST_TWINS`` + ``REST_WRITE_ONLY_BY_DESIGN`` + OPEN baseline) on
    all rule item collections plus the cross-cutting artifact writers, so a new
    rule-running write route without documented ``warnings`` fails here without
    anyone having to extend a hand-written route list.
    """
    document = generated["schema"]
    paths = document["paths"]
    missing: list[str] = []
    checked = 0
    excluded_seen: set[tuple[str, str, str]] = set()
    candidates = _rule_write_route_candidates()
    assert candidates, "write-surface derivation found no write routes"

    for method, path in candidates:
        operation = paths.get(path, {}).get(method.lower())
        assert operation is not None, f"{method} {path} missing from OpenAPI"
        for code in _body_success_codes(operation):
            key = (method, _canonical_path(path), code)
            if key in _NON_RULE_WRITE_RESPONSES:
                excluded_seen.add(key)
                continue
            checked += 1
            schema = _response_schema_for(document, operation, code)
            if schema is None:
                missing.append(f"{method} {path} {code}: no response schema")
                continue
            resolved = _resolve_schema(document, schema)
            if "warnings" not in (resolved.get("properties") or {}):
                missing.append(f"{method} {path} {code}: missing warnings")
                continue
            try:
                _assert_warnings_on_schema(
                    document, schema, f"{method} {path} {code}"
                )
            except AssertionError as exc:
                missing.append(str(exc))

    assert checked > 0, (
        "the derived rule write surface checked no responses; the classification "
        "would pass vacuously"
    )
    assert excluded_seen == set(_NON_RULE_WRITE_RESPONSES), (
        "stale entries in _NON_RULE_WRITE_RESPONSES (not on the derived write "
        "surface): " + repr(sorted(set(_NON_RULE_WRITE_RESPONSES) - excluded_seen))
    )
    assert missing == [], (
        "rule-running write responses must document the additive ``warnings`` "
        "list (SPEC-reaction-rules 6.4):\n" + "\n".join(missing)
    )


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/needs/{id}/derive-requirements/accept/",
        "/api/v1/requirements/{id}/decompose-next-level/accept/",
    ],
)
def test_accepted_derivation_write_response_shape(generated: dict, path: str) -> None:
    """The accept routes return the persisted receipt + warnings (201)."""
    document = generated["schema"]
    operation = document["paths"][path]["post"]
    assert "201" in operation["responses"]
    schema = _response_schema_for(document, operation, "201")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert {"created", "count", "proposal", "warnings"}.issubset(properties), sorted(
        properties
    )
    _assert_warnings_on_schema(document, schema, f"POST {path} 201")


def test_requirement_derive_and_risk_derive_write_response_shape(
    generated: dict,
) -> None:
    """The deterministic derive and AI risk write receipts document warnings."""
    document = generated["schema"]
    paths = document["paths"]

    requirement_derive = paths["/api/v1/requirements/{id}/derive/"]["post"]
    schema = _response_schema_for(document, requirement_derive, "201")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert {"requirement", "trace_link_ids", "warnings"}.issubset(properties), sorted(
        properties
    )
    _assert_warnings_on_schema(
        document, schema, "POST /api/v1/requirements/{id}/derive/ 201"
    )

    risk_derive = paths["/api/v1/architecture/{id}/derive-risks/"]["post"]
    schema = _response_schema_for(document, risk_derive, "201")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert {"written", "is_mock_fallback", "failed", "warnings"}.issubset(
        properties
    ), sorted(properties)
    _assert_warnings_on_schema(
        document, schema, "POST /api/v1/architecture/{id}/derive-risks/ 201"
    )
    preview_schema = _response_schema_for(document, risk_derive, "200")
    assert not _declares_warnings(document, preview_schema), (
        "the ephemeral risk preview 200 must not publish ``warnings``"
    )


def test_review_and_acceptance_criterion_write_responses_document_warnings(
    generated: dict,
) -> None:
    """Review and criterion PATCH return their real write payload + warnings."""
    document = generated["schema"]
    paths = document["paths"]

    for path in (
        "/api/v1/test-cases/{id}/review/",
        "/api/v1/testcases/{id}/review/",
    ):
        operation = paths[path]["post"]
        schema = _response_schema_for(document, operation, "200")
        resolved = _resolve_schema(document, schema)
        properties = resolved.get("properties") or {}
        assert {"id", "title", "warnings"}.issubset(properties), sorted(properties)
        _assert_warnings_on_schema(document, schema, f"POST {path} 200")

    criterion_path = "/api/v1/requirements/{id}/acceptance-criteria/{index}/"
    operation = paths[criterion_path]["patch"]
    schema = _response_schema_for(document, operation, "200")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert {"index", "criterion", "total", "warnings"}.issubset(properties), sorted(
        properties
    )
    criterion = _resolve_schema(document, properties["criterion"])
    assert {"text", "fulfilled", "evidence_ref"}.issubset(
        criterion.get("properties") or {}
    ), sorted(criterion.get("properties") or {})
    _assert_warnings_on_schema(
        document, schema, f"PATCH {criterion_path} 200"
    )


@pytest.mark.parametrize(
    "method,path,expected_fields",
    [
        (
            "post",
            "/api/v1/diagrams/{id}/canvas-strokes/",
            {
                "diagram_id",
                "strokes",
                "width",
                "height",
                "svg",
                "version_number",
                "canvas_json",
                "warnings",
            },
        ),
        (
            "put",
            "/api/v1/diagrams/{id}/canvas-strokes/",
            {
                "diagram_id",
                "strokes",
                "width",
                "height",
                "svg",
                "version_number",
                "canvas_json",
                "warnings",
            },
        ),
        (
            "put",
            "/api/v1/diagrams/{id}/mermaid-source/",
            {
                "diagram_id",
                "source",
                "diagram_type",
                "is_valid",
                "error_message",
                "warnings",
            },
        ),
    ],
)
def test_canvas_and_mermaid_write_responses_document_warnings(
    generated: dict, method: str, path: str, expected_fields: set[str]
) -> None:
    """Canvas/Mermaid writes document their fields + warnings; GETs stay clean."""
    document = generated["schema"]
    paths = document["paths"]
    operation = paths[path][method]
    schema = _response_schema_for(document, operation, "200")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert expected_fields.issubset(properties), sorted(properties)
    _assert_warnings_on_schema(document, schema, f"{method.upper()} {path} 200")

    read_schema = _success_response_schema(document, paths[path]["get"])
    assert not _declares_warnings(document, read_schema), (
        f"GET {path} must not publish the write-only ``warnings`` key"
    )


def test_icd_reactivate_documents_icd_detail_and_warnings(generated: dict) -> None:
    """IcdViewSet.reactivate returns the flat ICD detail, not a transition envelope."""
    document = generated["schema"]
    operation = document["paths"]["/api/v1/icds/{id}/reactivate/"]["post"]
    schema = _response_schema_for(document, operation, "200")
    resolved = _resolve_schema(document, schema)
    properties = resolved.get("properties") or {}
    assert {
        "id",
        "name",
        "workspace_id",
        "source_element_id",
        "target_element_id",
        "version",
        "direction",
        "status",
        "warnings",
    }.issubset(set(properties)), sorted(properties)
    assert "previous_state" not in properties
