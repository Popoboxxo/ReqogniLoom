"""User/actor values in the filter language + capability value suggestions.

Reproduced defect (hand-typed filter language, issue #2224 follow-up): a
``user``/``actor`` field (``owner``, ``reporter``, ``deciders``, ``assignee``)
only accepted a raw UUID, so ``owner == "alice"`` answered 400 *"expected a
UUID reference, got a string"* — a name is the only thing a human types.
``GET /api/v1/filters/capabilities/`` also advertised no values at all, so an
editor had nothing to complete from.

Pinned here:

* without a resolver the compiler keeps its UUID-only behaviour (the module
  stays callable without a database context) — this is the reproduction,
* with the resolver a display name, a username, an e-mail and ``me`` all
  resolve, and an unknown name is a positioned ``FILTER_UNKNOWN_VALUE``
  (never a silently dropped constraint),
* the resolvable set is the **workspace** actor set, so a filter cannot probe
  for names outside it, and
* the capability document carries bounded value suggestions for states, enums,
  booleans and actors.
"""
from __future__ import annotations

import pytest

from application.base import ValidationError
from application.filter_ast import (
    FILTER_AMBIGUOUS_VALUE,
    FILTER_UNKNOWN_VALUE,
    FilterError,
)
from application.filter_dialect import CelDialect, build_capabilities
from application.filter_service import FilterService
from application.filter_values import (
    MAX_VALUE_SUGGESTIONS,
    ME_TOKEN,
    ActorValueResolver,
    AmbiguousActorValueError,
    UnknownActorValueError,
    value_suggestions,
)
from application.table_filter_dsl import compile_filter_node, compile_filters
from application.table_query_service import BUILTIN_ATTRIBUTES
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ITEM_PERMISSION_NONE, ItemPermission
from persistence.models import (
    Actor,
    Artifact,
    Requirement,
    Tenant,
    User,
    Workspace,
)
from persistence.tenancy import TenantContext

pytestmark = pytest.mark.django_db


@pytest.fixture
def env(db):
    """One workspace with two attributed requirements and one foreign actor."""
    tenant = Tenant.objects.create(name="actor-filter", slug="actor-filter")
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(tenant=tenant, name="actor-ws")
        other_workspace = Workspace.objects.create(tenant=tenant, name="other-ws")
        alice_user = User.objects.create(
            tenant=tenant, username="alice", email="alice@example.com"
        )
        alice = Actor.objects.create(
            tenant=tenant,
            kind="user",
            user=alice_user,
            display_name="Alice Anderson",
            email="alice@example.com",
        )
        bob = Actor.objects.create(
            tenant=tenant,
            kind="external",
            display_name="Bob External",
            email="bob@partner.example",
        )
        # Same tenant, but only referenced from another workspace: must stay
        # unresolvable here (no cross-workspace probing).
        carol = Actor.objects.create(
            tenant=tenant, kind="external", display_name="Carol Elsewhere"
        )

        def make(uid: str, *, owner=None, reporter=None, workspace=workspace):
            artifact = Artifact.objects.create(
                tenant=tenant,
                workspace=workspace,
                artifact_type="Requirement",
                owner=owner,
                reporter=reporter,
            )
            return Requirement.objects.create(
                tenant=tenant, artifact=artifact, uid=uid, title=uid
            )

        data = {
            "tenant": tenant,
            "workspace": workspace,
            "alice_user": alice_user,
            "alice": alice,
            "bob": bob,
            "carol": carol,
            "make": make,
            "by_alice": make("R-ALICE", owner=alice, reporter=bob),
            "by_bob": make("R-BOB", owner=bob),
            "elsewhere": make("R-ELSE", owner=carol, workspace=other_workspace),
            "attributes": [dict(a) for a in BUILTIN_ATTRIBUTES["Requirement"]],
        }
        yield data
    finally:
        TenantContext.clear_tenant()


def _resolver(env):
    return ActorValueResolver.for_context(_ctx(env), env["workspace"].id)


def _compile(env, expression: str, *, resolver=None):
    caps = build_capabilities("Requirement", env["attributes"])
    node = CelDialect().parse(expression, caps)
    return compile_filter_node(
        "Requirement",
        env["attributes"],
        node,
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
        actor_resolver=resolver,
    )


def _uids(env, expression: str, *, resolver=None):
    q = _compile(env, expression, resolver=resolver)
    return sorted(
        Requirement.objects.filter(artifact__workspace_id=env["workspace"].id)
        .filter(q)
        .values_list("uid", flat=True)
    )


# ---------------------------------------------------------------------------
# Reproduction: no resolver == UUID only
# ---------------------------------------------------------------------------


def test_without_a_resolver_a_name_is_still_refused(env):
    """The historical behaviour: only a UUID reaches the ORM."""
    with pytest.raises(FilterError) as excinfo:
        _compile(env, 'owner == "Alice Anderson"')
    assert "UUID reference" in excinfo.value.issues[0].message


def test_without_a_resolver_a_uuid_still_works(env):
    assert _uids(env, f'owner == "{env["alice"].id}"') == ["R-ALICE"]


# ---------------------------------------------------------------------------
# With the resolver: names, e-mails, usernames and 'me'
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    ["Alice Anderson", "alice anderson", "alice", "ALICE", "alice@example.com"],
)
def test_owner_resolves_display_name_username_and_email(env, token):
    assert _uids(env, f'owner == "{token}"', resolver=_resolver(env)) == ["R-ALICE"]


def test_me_resolves_to_the_calling_users_actor(env):
    assert _uids(env, 'owner == "me"', resolver=_resolver(env)) == ["R-ALICE"]


def test_me_without_an_actor_row_matches_nothing(env):
    """A caller nothing is attributed to gets an empty result, not an error."""
    orphan = User.objects.create(
        tenant=env["tenant"], username="orphan", email="orphan@example.com"
    )
    resolver = ActorValueResolver(
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
        user_id=orphan.id,
    )
    assert _uids(env, 'owner == "me"', resolver=resolver) == []


def test_in_list_and_negation_resolve_every_entry(env):
    resolver = _resolver(env)
    assert _uids(
        env, 'owner in ["Alice Anderson", "Bob External"]', resolver=resolver
    ) == ["R-ALICE", "R-BOB"]
    assert _uids(env, 'owner != "Alice Anderson"', resolver=resolver) == ["R-BOB"]


def test_uuid_remains_accepted_with_a_resolver(env):
    assert _uids(
        env, f'reporter == "{env["bob"].id}"', resolver=_resolver(env)
    ) == ["R-ALICE"]


def test_unknown_name_is_a_positioned_unknown_value_issue(env):
    with pytest.raises(FilterError) as excinfo:
        _compile(env, 'owner == "nobody@example.com"', resolver=_resolver(env))
    issue = excinfo.value.issues[0]
    assert issue.code == FILTER_UNKNOWN_VALUE
    assert "no user matches" in issue.message
    assert issue.position >= 0


def test_an_actor_outside_the_workspace_stays_unresolvable(env):
    """No cross-workspace probing: Carol is attributed elsewhere only."""
    with pytest.raises(FilterError) as excinfo:
        _compile(env, 'owner == "Carol Elsewhere"', resolver=_resolver(env))
    assert excinfo.value.issues[0].code == FILTER_UNKNOWN_VALUE


def test_resolver_rejects_a_non_string_token(env):
    """A number is a type problem, not an unknown name."""
    with pytest.raises(ValidationError) as excinfo:
        _resolver(env).resolve("owner", 42)
    assert not isinstance(excinfo.value, UnknownActorValueError)
    assert "owner" in str(excinfo.value)


# ---------------------------------------------------------------------------
# JSON filter document path (table column filters)
# ---------------------------------------------------------------------------


def test_json_filter_document_accepts_a_name_too(env):
    q = compile_filters(
        "Requirement",
        env["attributes"],
        {"owner": {"op": "==", "value": "Alice Anderson"}},
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
        actor_resolver=_resolver(env),
    )
    assert sorted(
        Requirement.objects.filter(q).values_list("uid", flat=True)
    ) == ["R-ALICE"]


# ---------------------------------------------------------------------------
# Capability value suggestions
# ---------------------------------------------------------------------------


def test_value_suggestions_cover_actors_booleans_and_nothing_for_free_text(env):
    suggestions = value_suggestions(
        "Requirement",
        env["attributes"],
        workspace_id=env["workspace"].id,
        resolver=_resolver(env),
    )
    owner_values = [entry["value"] for entry in suggestions["owner"]]
    assert owner_values[0] == ME_TOKEN
    assert "Alice Anderson" in owner_values
    assert "Bob External" in owner_values
    assert "Carol Elsewhere" not in owner_values
    assert "title" not in suggestions
    assert len(suggestions["owner"]) <= MAX_VALUE_SUGGESTIONS + 1


def test_capability_fields_always_carry_a_values_key(env):
    document = build_capabilities("Requirement", env["attributes"]).to_dict()
    assert all("values" in field for field in document["fields"])


# ---------------------------------------------------------------------------
# End-to-end through the Layer-2 facade (the path the REST route takes)
# ---------------------------------------------------------------------------


def _ctx(env) -> AuthContext:
    return AuthContext(
        user_id=env["alice_user"].id,
        tenant_id=env["tenant"].id,
        active_roles=("admin",),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def test_capabilities_payload_advertises_the_workspace_actor_set(env):
    payload = FilterService().capabilities(
        _ctx(env), env["workspace"].id, "Requirement"
    )
    owner = next(field for field in payload["fields"] if field["name"] == "owner")
    values = [entry["value"] for entry in owner["values"]]
    assert values[0] == ME_TOKEN
    assert "Alice Anderson" in values
    assert "Carol Elsewhere" not in values
    title = next(field for field in payload["fields"] if field["name"] == "title")
    assert title["values"] == []


def test_compile_expression_q_resolves_a_name_through_the_facade(env):
    q = FilterService().compile_expression_q(
        _ctx(env), env["workspace"].id, "Requirement", 'owner == "Alice Anderson"'
    )
    assert sorted(
        Requirement.objects.filter(artifact__workspace_id=env["workspace"].id)
        .filter(q)
        .values_list("uid", flat=True)
    ) == ["R-ALICE"]


def test_compile_expression_q_rejects_an_unknown_name_through_the_facade(env):
    with pytest.raises(FilterError) as excinfo:
        FilterService().compile_expression_q(
            _ctx(env), env["workspace"].id, "Requirement", 'owner == "mallory"'
        )
    assert excinfo.value.issues[0].code == FILTER_UNKNOWN_VALUE


# ---------------------------------------------------------------------------
# Security-review follow-ups
# ---------------------------------------------------------------------------


def test_item_permission_none_hides_the_attribution_too(env):
    """An unreadable row must not leak its owner through the filter (MEDIUM).

    Alice is in the set *only* through the artifact she owns (she holds no
    workspace role), so an explicit ``none`` rule on that artifact has to drop
    her from both the suggestions and the resolvable set.
    """
    reader = User.objects.create(
        tenant=env["tenant"], username="reader", email="reader@example.com"
    )
    ItemPermission.objects.create(
        tenant=env["tenant"],
        user=reader,
        workspace=env["workspace"],
        artifact=env["by_alice"].artifact,
        permission_level=ITEM_PERMISSION_NONE,
    )
    resolver = ActorValueResolver(
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
        user_id=reader.id,
    )
    labels = [choice.label for choice in resolver.choices]
    assert "Alice Anderson" not in labels
    # Bob owns R-BOB, which is still readable.
    assert "Bob External" in labels
    with pytest.raises(UnknownActorValueError):
        resolver.resolve("owner", "Alice Anderson")
    with pytest.raises(UnknownActorValueError):
        resolver.resolve("owner", "alice@example.com")
    assert resolver.resolve("owner", "Bob External") == env["bob"].id


def test_a_workspace_wide_none_rule_empties_the_attribution_half(env):
    """The workspace-wide deny branch of the rule is honoured as well."""
    reader = User.objects.create(
        tenant=env["tenant"], username="blind", email="blind@example.com"
    )
    ItemPermission.objects.create(
        tenant=env["tenant"],
        user=reader,
        workspace=env["workspace"],
        artifact=None,
        permission_level=ITEM_PERMISSION_NONE,
    )
    resolver = ActorValueResolver(
        tenant_id=env["tenant"].id,
        workspace_id=env["workspace"].id,
        user_id=reader.id,
    )
    assert resolver.choices == ()


def test_an_actor_past_the_suggestion_cap_still_resolves(env):
    """The cap bounds the advertised page, not the resolvable set (LOW)."""
    actors = [
        Actor(
            tenant=env["tenant"],
            kind="external",
            display_name=f"Zzz Filler {index:04d}",
            email=f"filler{index:04d}@example.test",
        )
        for index in range(MAX_VALUE_SUGGESTIONS + 20)
    ]
    Actor.objects.bulk_create(actors)
    for actor in actors:
        env["make"](f"R-F{actor.display_name[-4:]}", owner=actor)
    resolver = _resolver(env)
    assert len(resolver.choices) == MAX_VALUE_SUGGESTIONS
    last = actors[-1]
    # Sorted by display_name, so the highest filler is past the page.
    assert last.display_name not in {choice.label for choice in resolver.choices}
    assert resolver.resolve("owner", last.display_name) == last.id
    assert resolver.resolve("owner", last.email) == last.id


def test_suggestions_publish_every_alias_the_resolver_accepts(env):
    """No accepted-but-hidden alias: e-mail/username are advertised (LOW)."""
    entry = next(
        item
        for item in _resolver(env).suggestions()
        if item["label"] == "Alice Anderson"
    )
    assert "alice" in entry["aliases"]
    assert "alice@example.com" in entry["aliases"]


def test_an_ambiguous_name_is_refused_instead_of_silently_picking_one(env):
    """Two actors share a display name -> FILTER_AMBIGUOUS_VALUE (LOW)."""
    twin = Actor.objects.create(
        tenant=env["tenant"],
        kind="external",
        display_name="Alice Anderson",
        email="alice.anderson@partner.example",
    )
    env["make"]("R-TWIN", owner=twin)
    resolver = _resolver(env)
    with pytest.raises(AmbiguousActorValueError) as excinfo:
        resolver.resolve("owner", "Alice Anderson")
    assert excinfo.value.filter_code == FILTER_AMBIGUOUS_VALUE
    # The unambiguous e-mail still resolves each of them.
    assert resolver.resolve("owner", "alice@example.com") == env["alice"].id
    assert resolver.resolve("owner", twin.email) == twin.id


def test_ambiguity_surfaces_as_a_positioned_filter_issue(env):
    twin = Actor.objects.create(
        tenant=env["tenant"], kind="external", display_name="Alice Anderson"
    )
    env["make"]("R-TWIN2", owner=twin)
    with pytest.raises(FilterError) as excinfo:
        _compile(env, 'owner == "Alice Anderson"', resolver=_resolver(env))
    assert excinfo.value.issues[0].code == FILTER_AMBIGUOUS_VALUE


def test_repeated_names_in_one_expression_are_looked_up_once(
    env, django_assert_num_queries
):
    """The per-token memo keeps an `in [...]` list from re-querying (LOW #5)."""
    resolver = _resolver(env)
    resolver.resolve("owner", "Alice Anderson")
    with django_assert_num_queries(0):
        resolver.resolve("owner", "alice anderson")
        resolver.resolve("reporter", "ALICE ANDERSON")
