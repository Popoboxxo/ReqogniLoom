"""The item-level read rule as a dependency-free ``Q`` builder.

The rule itself used to live on
:class:`~application.table_query_service.TableQueryService` as a static method.
It has no service state and no service dependency — it reads
``auth_tenancy.models.ItemPermission`` and returns a ``Q`` — but owning it put
``table_query_service`` on the import path of every module that needs the rule.
:mod:`application.filter_values` needs exactly that (the readable actor set must
be hidden by the same rule that hides the row), while
``table_query_service`` imports ``filter_values`` for
:class:`~application.filter_values.ActorValueResolver`: the two modules formed a
module-level import cycle (``tests/test_architecture_contracts.py``,
R2S-009).

This module is the neutral third party both sides depend on, the same shape as
``application.service_registry`` for the facade cycle.
``TableQueryService.item_read_rule_q`` stays as an alias of
:func:`item_read_rule_q`, so every existing caller and
``mock.patch`` target keeps working.
"""
from __future__ import annotations

from uuid import UUID

from django.db.models import Q

__all__ = ["item_read_rule_q"]


def item_read_rule_q(
    user_id: UUID | None,
    workspace_id: UUID,
    *,
    artifact_field: str = "artifact_id",
) -> Q:
    """Return the ``Q`` hiding rows an explicit ``none`` rule denies.

    Precedence of
    :meth:`~auth_tenancy.services.item_permission.ItemPermissionService.check_permission`:
    an artifact-scoped rule overrides the workspace-wide rule, only an explicit
    rule has an opinion, ``read``/``write`` never hide. Applied inside the
    queryset so ``count`` does not leak a hidden row's existence.

    ``artifact_field`` names the column that points at the artifact, so the same
    rule can be applied to an entity queryset (``artifact_id``, the default)
    **and** to an ``Artifact`` queryset (``id``). That second form is what
    :class:`application.filter_values.ActorValueResolver` uses, so the actor set
    it derives from attributions can never include an artifact this very rule
    hides.

    Takes the bare ``user_id`` rather than the whole context: the only thing the
    rule needs is the subject, and the actor resolver has no
    :class:`~auth_tenancy.context.AuthContext` to hand.
    """
    from auth_tenancy.models import ITEM_PERMISSION_NONE, ItemPermission

    rules = ItemPermission.objects.filter(user_id=user_id, workspace_id=workspace_id)
    workspace_none = rules.filter(
        artifact__isnull=True, permission_level=ITEM_PERMISSION_NONE
    ).exists()
    denied = rules.filter(
        artifact__isnull=False, permission_level=ITEM_PERMISSION_NONE
    ).values("artifact_id")
    if workspace_none:
        kept = (
            rules.filter(artifact__isnull=False)
            .exclude(permission_level=ITEM_PERMISSION_NONE)
            .values("artifact_id")
        )
        return Q(**{f"{artifact_field}__in": kept})
    return ~Q(**{f"{artifact_field}__in": denied})
