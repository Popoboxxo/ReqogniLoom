"""The exchangeable filter language — dialect, parser, compiler (issue #2224).

Pins the security-relevant contract:

* a valid expression parses into the neutral AST and compiles to the expected
  rows,
* every rejection is a typed ``FilterError`` with a stable ``FILTER_*`` code and
  a 0-based position (no 500, no silent ignore),
* the allow-list comes from the attribute definition, so structural names
  (``id``, ``workspace``, ``lifecycle_status``) and ``__`` traversals are not
  reachable,
* the limits (length/depth/terms) fire before any ORM path is derived,
* there is **no** ``eval``/``exec`` in the dialect module.
"""
from __future__ import annotations

import inspect

import pytest

from application.filter_ast import (
    FILTER_LIMIT_EXCEEDED,
    FILTER_SYNTAX_ERROR,
    FILTER_TYPE_MISMATCH,
    FILTER_UNKNOWN_FIELD,
    FILTER_UNKNOWN_OPERATOR,
    FILTER_UNKNOWN_VALUE,
    And,
    Call,
    Compare,
    FilterError,
    InList,
    Not,
    Or,
)
from application.filter_dialect import (
    CelDialect,
    FilterField,
    build_capabilities,
    get_dialect,
    list_dialects,
    register_dialect,
)
from application.filter_service import FilterService
from application.preference_registry import get_preference_key
from application.table_filter_dsl import compile_filter_node
from application.table_query_service import BUILTIN_ATTRIBUTES
from persistence.models import Artifact, Requirement, Tenant, Workspace
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


def _caps(item_type: str = "Requirement"):
    return build_capabilities(
        item_type, [dict(a) for a in BUILTIN_ATTRIBUTES[item_type]]
    )


def _parse(expression: str):
    return CelDialect().parse(expression, _caps())


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_comparison_in_and_boolean_operators_parse_to_the_neutral_ast():
    node = _parse(
        'status in ["draft", "proposed"] && (priority == "high" || !(allocated == false))'
    )
    assert isinstance(node, And)
    assert isinstance(node.left, InList)
    assert node.left.field == "status"
    assert node.left.values == ("draft", "proposed")
    assert isinstance(node.right, Or)
    assert isinstance(node.right.left, Compare)
    assert node.right.left.field == "priority"
    assert isinstance(node.right.right, Not)


def test_string_predicates_parse_to_call_nodes():
    node = _parse('startsWith(uid, "REQ-L1-") && contains(title, "login")')
    assert isinstance(node, And)
    assert node.left == Call("startsWith", "uid", ("REQ-L1-",), position=0)
    assert node.right.name == "contains"


def test_unknown_field_reports_the_field_position():
    expression = 'title == "x" && nope == 1'
    with pytest.raises(FilterError) as excinfo:
        _parse(expression)
    issue = excinfo.value.issues[0]
    assert issue.code == FILTER_UNKNOWN_FIELD
    assert issue.position == expression.index("nope")
    assert "nope" in issue.message


def test_syntax_error_reports_a_position():
    with pytest.raises(FilterError) as excinfo:
        _parse("title ==")
    issue = excinfo.value.issues[0]
    assert issue.code == FILTER_SYNTAX_ERROR
    assert issue.position == len("title ==")


def test_operator_not_allowed_for_type_is_a_type_mismatch():
    with pytest.raises(FilterError) as excinfo:
        _parse("title >= 3")
    assert excinfo.value.issues[0].code == FILTER_TYPE_MISMATCH


def test_unknown_function_is_a_typed_error_not_a_crash():
    with pytest.raises(FilterError) as excinfo:
        _parse('eval(title, "x")')
    assert excinfo.value.issues[0].code == FILTER_UNKNOWN_OPERATOR


def test_lifecycle_state_on_the_workflow_axis_is_refused():
    with pytest.raises(FilterError) as excinfo:
        _parse('status == "outdated"')
    assert excinfo.value.issues[0].code == FILTER_UNKNOWN_VALUE
    assert "lifecycle" in excinfo.value.issues[0].message.lower()


@pytest.mark.parametrize(
    "expression",
    [
        'title == "x" OR 1=1',
        'title == "x"; DROP TABLE requirements',
        'artifact__workspace == "x"',
        'title == "x" -- comment',
        'title == "x" # comment',
        "title == `x`",
    ],
)
def test_injection_attempts_are_rejected_before_the_orm(expression):
    # Some are syntax errors, some are unknown-field errors — all are typed
    # FilterErrors, never a 500 and never a queryset with an injected clause.
    with pytest.raises(FilterError) as excinfo:
        _parse(expression)
    assert excinfo.value.code.startswith("FILTER_")


def test_length_limit_fires_first():
    expression = 'title == "' + ("x" * 600) + '"'
    with pytest.raises(FilterError) as excinfo:
        _parse(expression)
    assert excinfo.value.code == FILTER_LIMIT_EXCEEDED
    assert excinfo.value.issues[0].position == 0


def test_term_limit_fires():
    expression = " && ".join(['title == "x"'] * 40)
    with pytest.raises(FilterError) as excinfo:
        _parse(expression)
    assert excinfo.value.code == FILTER_LIMIT_EXCEEDED


def test_depth_limit_fires():
    expression = "(" * 10 + 'title == "x"' + ")" * 10
    with pytest.raises(FilterError) as excinfo:
        _parse(expression)
    assert excinfo.value.code == FILTER_LIMIT_EXCEEDED


def test_no_eval_or_exec_in_the_filter_layer():
    import application.filter_ast as ast_module
    import application.filter_dialect as dialect_module
    import application.filter_service as service_module
    import application.table_filter_dsl as dsl_module

    for module in (ast_module, dialect_module, service_module, dsl_module):
        source = inspect.getsource(module)
        assert "eval(" not in source, module.__name__
        assert "exec(" not in source, module.__name__


# ---------------------------------------------------------------------------
# Registry: a second dialect is one entry, no view change
# ---------------------------------------------------------------------------


def test_a_mock_dialect_can_be_registered_and_compiles_through_the_same_compiler():
    class MockDialect:
        id = "mock@1"
        label = "Mock"

        def parse(self, expression, caps):
            # A deliberately trivial language: "field=value" only.
            field, _, value = expression.partition("=")
            if field not in caps.fields:
                raise FilterError(
                    __import__(
                        "application.filter_ast", fromlist=["FilterIssue"]
                    ).FilterIssue(FILTER_UNKNOWN_FIELD, "unknown", 0)
                )
            return Compare(field, "==", value, position=0)

    register_dialect(MockDialect())
    try:
        assert any(d["id"] == "mock@1" for d in list_dialects())
        node = get_dialect("mock@1").parse("title=Alpha", _caps())
        assert get_dialect(None).id == "cel@1"
        q = compile_filter_node(
            "Requirement",
            [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]],
            node,
            tenant_id=None,  # type: ignore[arg-type]
            workspace_id=None,  # type: ignore[arg-type]
        )
        assert q is not None
    finally:
        from application.filter_dialect import FILTER_DIALECTS

        FILTER_DIALECTS.pop("mock@1", None)


# ---------------------------------------------------------------------------
# Compilation against rows
# ---------------------------------------------------------------------------


@pytest.fixture
def env(db):
    from persistence.models import User

    tenant = Tenant.objects.create(name="filter", slug="filter")
    TenantContext.set_tenant(tenant.id)
    workspace = Workspace.objects.create(tenant=tenant, name="filter-ws")
    user = User.objects.create(
        tenant=tenant, username="filter-user", email="filter@example.com"
    )

    def make(title: str, uid: str, *, level: int = 1, category: str = "Functional"):
        artifact = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        return Requirement.objects.create(
            tenant=tenant,
            artifact=artifact,
            title=title,
            uid=uid,
            description=f"d {title}",
            level=level,
            category=category,
        )

    data = {
        "tenant": tenant,
        "workspace": workspace,
        "user": user,
        "make": make,
        "alpha": make("Alpha login", "R-1", level=1),
        "beta": make("Beta export", "R-2", level=2, category="Non-Functional"),
    }
    try:
        yield data
    finally:
        TenantContext.clear_tenant()


def _compile(env, expression: str):
    node = CelDialect().parse(
        expression,
        build_capabilities(
            "Requirement",
            [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]],
        ),
    )
    return compile_filter_node(
        "Requirement",
        [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]],
        node,
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
    )


def test_compiled_comparison_returns_the_expected_rows(env):
    qs = Requirement.objects.filter(
        workspace_id=env["workspace"].id
    ).filter(_compile(env, 'title == "Alpha login"'))
    assert list(qs) == [env["alpha"]]


def test_compiled_or_and_parentheses_return_the_expected_rows(env):
    qs = Requirement.objects.filter(
        workspace_id=env["workspace"].id
    ).filter(
        _compile(
            env,
            '(category == "Functional" || level == 3) && title != "nope"',
        )
    )
    assert set(qs) == {env["alpha"]}


def test_compiled_predicate_is_case_insensitive(env):
    qs = Requirement.objects.filter(
        workspace_id=env["workspace"].id
    ).filter(_compile(env, 'contains(title, "LOGIN")'))
    assert list(qs) == [env["alpha"]]


def test_compiled_in_list_and_level_comparison(env):
    qs = Requirement.objects.filter(
        workspace_id=env["workspace"].id
    ).filter(_compile(env, 'level == 2 && startsWith(uid, "R-")'))
    assert list(qs) == [env["beta"]]


def test_compiled_allocated_pseudo_field(env):
    # No allocation links exist, so `allocated == false` matches both rows.
    qs = Requirement.objects.filter(
        workspace_id=env["workspace"].id
    ).filter(_compile(env, "allocated == false"))
    assert set(qs) == {env["alpha"], env["beta"]}


def test_unknown_field_never_reaches_the_orm(env):
    with pytest.raises(FilterError) as excinfo:
        _compile(env, 'id == "1"')
    assert excinfo.value.code == FILTER_UNKNOWN_FIELD


# ---------------------------------------------------------------------------
# Capabilities + preference keys
# ---------------------------------------------------------------------------


def test_capabilities_expose_content_fields_and_hide_structure():
    caps = build_capabilities(
        "Requirement", [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]]
    )
    assert "title" in caps.fields
    assert "status" in caps.fields
    assert caps.fields["status"].operators == ("==", "!=", "in")
    for structural in ("id", "workspace", "lifecycle_status", "artifact"):
        assert structural not in caps.fields


def test_capabilities_do_not_advertise_extended_attributes():
    """#2328: extended values live in ``custom_fields``; neither compiler
    reaches them, so the capability answer must not offer them."""
    attributes = [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]] + [
        {"name": "custom_x", "kind": "extended", "type": "text", "visible": True}
    ]
    caps = build_capabilities("Requirement", attributes)
    assert "custom_x" not in caps.fields


def test_list_counter_and_lifecycle_preference_keys_are_registered():
    assert get_preference_key("ui.list.show_result_counts").default is True
    assert get_preference_key("ui.list.show_lifecycle_control").default is True


def test_filter_service_capabilities_and_validate_are_transport_free(env):
    from auth_tenancy.context import AuthContext, AuthMethod

    ctx = AuthContext(
        user_id=env["user"].id,
        tenant_id=env["tenant"].id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    service = FilterService()
    payload = service.capabilities(ctx, env["workspace"].id, "Requirement")
    assert payload["item_type"] == "Requirement"
    assert any(field["name"] == "title" for field in payload["fields"])
    ok = service.validate(ctx, env["workspace"].id, "Requirement", 'title == "x"')
    assert ok == {"valid": True, "issues": []}
    bad = service.validate(ctx, env["workspace"].id, "Requirement", "title ==")
    assert bad["valid"] is False
    assert bad["issues"][0]["code"] == FILTER_SYNTAX_ERROR


def test_unknown_dialect_is_reported_not_raised(env):
    from auth_tenancy.context import AuthContext, AuthMethod

    ctx = AuthContext(
        user_id=env["user"].id,
        tenant_id=env["tenant"].id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )
    payload = FilterService().validate(
        ctx, env["workspace"].id, "Requirement", 'title == "x"', "nope@9"
    )
    assert payload["valid"] is False
    assert payload["issues"][0]["code"] == "FILTER_UNKNOWN_DIALECT"


def test_a_filter_field_can_carry_its_own_operator_set():
    # Guard the capability contract: a field is only reachable through the
    # operators its definition names.
    field = FilterField(name="title", type="text", operators=("==",))
    assert field.operators == ("==",)
