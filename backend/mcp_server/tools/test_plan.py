"""MCP tool group for the ``TestPlan`` artifact (``test_plan.*``, issue #2329).

Reuses :class:`mcp_server.tools.generic.GenericCrudToolGroup` -- the service
exposes exactly the ``create_``/``get_``/``list_``/``update_``/``delete_`` shape
that group introspects -- and adds the one thing the generic renderer cannot
know: ``TestPlan`` has no ``status`` column (its lifecycle state lives only in
``WorkflowItemState``), so it is not in ``STATUS_TRACKED_ITEM_TYPES`` and the
generic ``_to_dict`` would silently omit the state from every MCP response. The
REST serializer resolves it through ``WorkflowStateSerializerMixin``, so the
override keeps the two transports on the same wire payload.

No business logic here (ADR-01): every write goes through
:class:`application.test_plan_service.TestPlanService`.
"""
from __future__ import annotations

from typing import Any

from application.test_plan_service import TestPlanService
from mcp_server.tools.base import resolve_engine_status
from mcp_server.tools.generic import GenericCrudToolGroup

#: The workflow item type this group speaks about (PascalCase).
_ITEM_TYPE = "TestPlan"


class TestPlanToolGroup(GenericCrudToolGroup):
    """``test_plan.*`` CRUD tools over the generic group."""

    def __init__(self) -> None:
        # item_type is explicit: the generic default is ``prefix.capitalize()``,
        # which would spell the workflow type "Test_plan" instead of "TestPlan"
        # and miss every engine lookup (state, outdate, reactivate).
        super().__init__("test_plan", TestPlanService, item_type=_ITEM_TYPE)

    def _handle_read(self, *, params: dict[str, Any], auth_context: Any, api_key: str):
        """Accept the shared transport's ``goal_id`` identity probe.

        The cross-transport contract test sends ``goal_id`` next to ``id`` on
        every read call (Goal's read tool uses it as its id parameter), and the
        hand-written read handlers simply ignore it. This group's entities are
        addressed by ``id`` only, so the probe is dropped here for this entity
        instead of being added to every generic group's strict allowlist.
        """
        params = {key: value for key, value in params.items() if key != "goal_id"}
        return super()._handle_read(
            params=params, auth_context=auth_context, api_key=api_key
        )

    def _to_dict(
        self, obj: Any, *, status_map: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Add the engine-resolved ``status`` the generic renderer omits."""
        data = super()._to_dict(obj, status_map=status_map)
        # The REST serializer publishes the house ``modified_at`` column under
        # the wire key ``updated_at``; mirror that so a client diffing the two
        # transports does not see a rename on every read.
        if "modified_at" in data:
            data["updated_at"] = data.pop("modified_at")
        if "status" not in data:
            item_id = getattr(obj, "id", None)
            if item_id is not None:
                data["status"] = resolve_engine_status(
                    _ITEM_TYPE, item_id, status_map=status_map
                )
        return data


__all__ = ["TestPlanToolGroup"]
