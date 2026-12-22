"""Value resolution and value suggestions for the filter language (issue #2224).

Two jobs, one module, because both answer the same question — *which concrete
values may stand on the right-hand side of a constraint?* — and they must never
drift apart:

* :class:`ActorValueResolver` turns the **text** a user types for a ``user``/
  ``actor`` field (``owner``, ``reporter``, ``deciders``, ``assignee``) into the
  ``Actor`` id the ORM needs. Before this module those fields only accepted a
  raw UUID, so ``owner == "alice"`` answered 400 *"expected a UUID reference,
  got a string"* — unusable in a hand-typed filter language.
* :func:`value_suggestions` builds the value lists ``GET
  /api/v1/filters/capabilities/`` advertises, so the editor's completion offers
  exactly the values the resolver accepts.

Scope and the enumeration question
----------------------------------
Both the resolver and the suggestions read the same **readable workspace actor
set** (:meth:`ActorValueResolver.actor_queryset`):

* every ``Actor`` attributed as ``owner``/``reporter`` on an artifact of this
  workspace **that the caller may read** — the attribution is already printed in
  the very list being filtered. "May read" is
  :meth:`application.table_query_service.TableQueryService.item_read_rule_q`
  applied to the ``Artifact`` queryset, i.e. byte-for-byte the rule that hides
  the row itself, so an ``ItemPermission = none`` cannot be bypassed by asking
  the filter who owns the hidden rows; plus
* the ``Actor`` rows of the workspace's active members (``UserRole`` without
  ``suspended_at``) — the identical population
  ``GET /api/v1/workspaces/{id}/members/`` already serves to any active member.

That is a deliberate, closed set, not a tenant-wide user directory: a filter
expression can therefore never be used to probe whether a username exists
somewhere else in the tenant, and the suggestion list cannot show anyone the
caller could not already see in the list or the member picker. Every read here
is tenant-scoped on top (``TenantScopedModel`` default manager plus an explicit
``tenant_id``), so cross-tenant rows are unreachable by construction.

**The advertised set and the resolvable set are the same set.** The suggestion
list is capped at :data:`MAX_VALUE_SUGGESTIONS` because a capability document is
not a directory page, but the cap is a *rendering* limit only: resolution runs
as a targeted, equally-scoped lookup, so actor 201 still resolves and the cap
can never become "advertised vs. secretly accepted". Every alias the resolver
accepts — display name, username and e-mail — is published on the suggestion
entry for the same reason: an alias that resolves but is never shown is an
existence oracle.

Matching is **exact and case-insensitive** on display name, e-mail or username
— never a prefix or substring — so a near-miss cannot be used to walk the set.
A token that matches more than one actor is refused with
:data:`~application.filter_ast.FILTER_AMBIGUOUS_VALUE` instead of silently
resolving to one of them. The symbolic token ``me`` resolves to the calling
user's own actor.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any
from uuid import UUID

from application.base import ValidationError
from application.filter_ast import FILTER_AMBIGUOUS_VALUE, FILTER_UNKNOWN_VALUE

__all__ = [
    "ACTOR_VALUE_TYPES",
    "MAX_VALUE_SUGGESTIONS",
    "ME_TOKEN",
    "ActorChoice",
    "ActorValueResolver",
    "AmbiguousActorValueError",
    "UnknownActorValueError",
    "value_suggestions",
]


class AmbiguousActorValueError(ValidationError):
    """An actor value that names more than one row in the readable set.

    Two actors may legitimately share a display name (an internal user and an
    external placeholder; the partial unique index only constrains externals per
    tenant). Resolving to the first of them would answer 200 with somebody
    else's rows, so the constraint is refused and the caller is told to use the
    e-mail address or the id.
    """

    filter_code = FILTER_AMBIGUOUS_VALUE


class UnknownActorValueError(ValidationError):
    """An actor value that names nobody in the workspace actor set.

    A :class:`application.base.ValidationError` subclass so the JSON filter
    document path (:func:`application.table_filter_dsl.compile_filters`) keeps
    its 400 behaviour unchanged, plus a ``filter_code`` the AST path reads to
    answer ``FILTER_UNKNOWN_VALUE`` instead of the generic type mismatch —
    "this name is not in this workspace" is a value problem, not a type problem,
    and the editor branches on the code.
    """

    filter_code = FILTER_UNKNOWN_VALUE


#: Attribute types whose value is an actor reference.
ACTOR_VALUE_TYPES: frozenset[str] = frozenset({"user", "actor"})

#: Symbolic value for "the calling user" — the one token that is not a name.
ME_TOKEN = "me"

#: Upper bound for one advertised value list — a *rendering* limit, not the
#: resolvable set. A workspace with thousands of members must not turn the
#: capability document into an unbounded payload, so the editor gets this many
#: entries to filter client-side; :meth:`ActorValueResolver.resolve` queries the
#: full (equally permission-scoped) set, so entry 201 resolves just as well.
MAX_VALUE_SUGGESTIONS: int = 200

#: Id used when a symbolic token is valid but has no row behind it (``me`` for a
#: caller who has never been attributed anything). Filtering on it yields no
#: rows, which is the truthful answer — "nothing is attributed to you" — instead
#: of an error about an account that does exist.
_NO_MATCH_ID = UUID(int=0)


@dataclass(frozen=True)
class ActorChoice:
    """One selectable actor: its id, its label and every name that resolves it."""

    id: str
    label: str
    aliases: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the wire form of one value suggestion.

        ``aliases`` is published, not just ``label``: the resolver accepts the
        username and the e-mail too, and an accepted-but-unadvertised alias is
        an existence oracle (a caller could probe addresses the list never
        shows). Publishing them keeps "what is offered" and "what is accepted"
        the same set.
        """
        return {
            "value": self.label,
            "label": self.label,
            "id": self.id,
            "aliases": list(self.aliases),
        }


def _clean(value: Any) -> str:
    return str(value or "").strip()


class ActorValueResolver:
    """Resolve typed actor values against one workspace's readable actor set.

    One instance per compiled filter: the advertised page
    (:attr:`choices`) and every resolved token are memoised, so a filter with
    several actor constraints — or an ``in [...]`` list repeating a name — does
    not re-query per occurrence.
    """

    def __init__(
        self, *, tenant_id: UUID, workspace_id: UUID, user_id: UUID | None = None
    ) -> None:
        self._tenant_id = tenant_id
        self._workspace_id = workspace_id
        self._user_id = user_id
        self._lookup_cache: dict[str, list[UUID]] = {}

    @classmethod
    def for_context(cls, ctx: Any, workspace_id: UUID) -> "ActorValueResolver":
        """Build a resolver for *ctx* in *workspace_id*.

        The one constructor every call site should use: unpacking the context
        by hand four times is four chances to forget ``user_id`` — and a missing
        ``user_id`` silently widens the readable actor set (``item_read_rule_q``
        finds no rules for ``None``) instead of failing loudly.
        """
        return cls(
            tenant_id=ctx.tenant_id,
            workspace_id=workspace_id,
            user_id=getattr(ctx, "user_id", None),
        )

    # -- data ------------------------------------------------------------
    def actor_queryset(self):
        """Return the readable workspace actor set as a lazy queryset.

        Three bounded sub-selects, no row is pulled into Python and no
        ``DISTINCT`` result is materialised here: the attribution half is an
        ``IN (SELECT owner_id ...)`` over the artifacts the caller may read, and
        membership is an ``IN (SELECT user_id ...)`` over the workspace's active
        roles. Callers add their own ordering/slice.
        """
        from django.db.models import Q

        from application.table_query_service import TableQueryService
        from auth_tenancy.models import UserRole
        from persistence.models import Actor, Artifact

        # The same rule that hides the row hides its attribution: an
        # ItemPermission=none caller must not learn who owns what they cannot
        # read (keyed on ``id`` because this queryset *is* the artifact).
        readable_artifacts = Artifact.objects.filter(
            tenant_id=self._tenant_id, workspace_id=self._workspace_id
        ).filter(
            TableQueryService.item_read_rule_q(
                self._user_id, self._workspace_id, artifact_field="id"
            )
        )
        member_user_ids = UserRole.objects.filter(
            workspace_id=self._workspace_id, suspended_at__isnull=True
        ).values("user_id")
        return (
            Actor.objects.filter(tenant_id=self._tenant_id)
            .filter(
                Q(id__in=readable_artifacts.values("owner_id"))
                | Q(id__in=readable_artifacts.values("reporter_id"))
                | Q(user_id__in=member_user_ids)
            )
            .select_related("user")
        )

    @cached_property
    def choices(self) -> tuple[ActorChoice, ...]:
        """Return the advertised page of the readable actor set, by label.

        Capped at :data:`MAX_VALUE_SUGGESTIONS`. :meth:`resolve` does **not**
        read this page (see :meth:`_lookup`), so the cap never narrows what a
        filter may name.
        """
        rows = self.actor_queryset().order_by("display_name", "id")[
            :MAX_VALUE_SUGGESTIONS
        ]
        return tuple(_to_choice(row) for row in rows)

    @cached_property
    def _own_actor_id(self) -> str | None:
        """Return the calling user's actor id, or ``None`` when they have none."""
        if self._user_id is None:
            return None
        from persistence.models import Actor

        row = (
            Actor.objects.filter(tenant_id=self._tenant_id, user_id=self._user_id)
            .values_list("id", flat=True)
            .first()
        )
        return str(row) if row is not None else None

    # -- resolution ------------------------------------------------------
    def resolve(self, field: str, value: Any) -> UUID:
        """Return the ``Actor`` id *value* names.

        Accepts, in this order: the actor value object the attribute API writes
        (``{"id": ...}``), a UUID (string or :class:`uuid.UUID`), the symbolic
        token ``me``, and finally an exact (case-insensitive) display name,
        e-mail or username from the readable workspace actor set.

        Raises:
            UnknownActorValueError: the text matches nobody in the readable
                actor set. Never a silent ignore — a dropped actor constraint
                would answer 200 with rows the caller did not ask for.
            AmbiguousActorValueError: the text matches more than one actor;
                picking one would answer with somebody else's rows.
            ValidationError: the value is not a string at all (a type problem).
        """
        if isinstance(value, Mapping):
            value = value.get("id")
        if isinstance(value, UUID):
            return value
        if not isinstance(value, str):
            raise ValidationError(
                f"Field '{field}': expected a user name, an e-mail, "
                f"'{ME_TOKEN}' or an id"
            )
        token = value.strip()
        try:
            return UUID(token)
        except ValueError:
            pass
        if token.casefold() == ME_TOKEN:
            own = self._own_actor_id
            return UUID(own) if own else _NO_MATCH_ID
        matches = self._lookup(token)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousActorValueError(
                f"Field '{field}': '{token}' matches {len(matches)} people in "
                "this workspace. Use the e-mail address or the id instead."
            )
        raise UnknownActorValueError(
            f"Field '{field}': no user matches '{token}' in this workspace. "
            f"Use the display name, the e-mail address, '{ME_TOKEN}' or an id."
        )

    def _lookup(self, token: str) -> list[UUID]:
        """Return the ids *token* names exactly, at most three (ambiguity probe).

        A targeted query against :meth:`actor_queryset` rather than a scan of the
        cached :attr:`choices` page: the page is capped for rendering, and an
        actor past the cap must still resolve. Results are memoised per token,
        so an ``in [...]`` list repeating a name costs one query, not one per
        occurrence.
        """
        from django.db.models import Q

        key = token.casefold()
        cached = self._lookup_cache.get(key)
        if cached is not None:
            return cached
        ids = list(
            self.actor_queryset()
            .filter(
                Q(display_name__iexact=token)
                | Q(email__iexact=token)
                | Q(user__username__iexact=token)
                | Q(user__email__iexact=token)
            )
            .order_by()
            .values_list("id", flat=True)
            .distinct()[:3]
        )
        self._lookup_cache[key] = ids
        return ids

    # -- suggestions -----------------------------------------------------
    def suggestions(self) -> list[dict[str, Any]]:
        """Return the advertised value list for an actor field.

        ``me`` first (the one token that is not a name), then the readable actor
        set with every alias the resolver accepts.
        """
        values: list[dict[str, Any]] = [
            {
                "value": ME_TOKEN,
                "label": ME_TOKEN,
                "id": self._own_actor_id or "",
                "aliases": [],
            }
        ]
        values.extend(choice.to_dict() for choice in self.choices)
        return values


def _to_choice(actor: Any) -> ActorChoice:
    """Build one :class:`ActorChoice` from an ``Actor`` row."""
    display = _clean(actor.display_name)
    email = _clean(actor.email)
    username = _clean(getattr(actor.user, "username", "")) if actor.user_id else ""
    user_email = _clean(getattr(actor.user, "email", "")) if actor.user_id else ""
    label = display or username or email or str(actor.id)
    aliases = tuple(
        dict.fromkeys(
            alias for alias in (display, username, email, user_email) if alias
        )
    )
    return ActorChoice(id=str(actor.id), label=label, aliases=aliases)


# ---------------------------------------------------------------------------
# Capability value suggestions
# ---------------------------------------------------------------------------


def _enum_values(attribute: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for option in attribute.get("options") or ():
        if not isinstance(option, Mapping):
            continue
        value = _clean(option.get("value"))
        if not value:
            continue
        out.append({"value": value, "label": _clean(option.get("label")) or value})
        if len(out) >= MAX_VALUE_SUGGESTIONS:
            break
    return out


def _workflow_values(workspace_id: UUID, item_type: str) -> list[dict[str, Any]]:
    """Return the workspace's workflow states for *item_type* (never raises)."""
    try:
        from workflow import services as workflow_services

        definition = workflow_services.get_definition(workspace_id, item_type)
        states: Sequence[str] = definition.states
    except Exception:  # noqa: BLE001 — an unconfigured workspace has no states
        return []
    return [
        {"value": state, "label": state}
        for state in list(states)[:MAX_VALUE_SUGGESTIONS]
    ]


def value_suggestions(
    item_type: str,
    attributes: Iterable[Mapping[str, Any]],
    *,
    workspace_id: UUID,
    resolver: ActorValueResolver,
) -> dict[str, list[dict[str, Any]]]:
    """Return ``{field_name: [{value, label}, ...]}`` for one item type.

    Only fields with a **closed or discoverable** value set get a list:
    workflow states, enum options, boolean literals and the workspace actor
    set. A free-text field gets none — suggesting arbitrary existing titles
    would be a different feature (and a different query per keystroke).

    The lists are advisory: the parser still validates the type and the
    compiler still resolves the value, so a stale suggestion can never widen
    what a filter may reach.

    *resolver* is the **same** object the caller compiles filters with, so the
    advertised actor set and the resolvable one cannot drift and the actor
    query is paid once per request.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for attribute in attributes:
        name = _clean(attribute.get("name"))
        if not name:
            continue
        value_type = _clean(attribute.get("type"))
        if attribute.get("editable") == "workflow":
            values = _workflow_values(workspace_id, item_type)
        elif value_type in ("enum", "multi-enum"):
            values = _enum_values(attribute)
        elif value_type == "boolean":
            values = [{"value": "true", "label": "true"}, {"value": "false", "label": "false"}]
        elif value_type in ACTOR_VALUE_TYPES:
            values = resolver.suggestions()
        else:
            values = []
        if values:
            out[name] = values
    return out
