"""Issue #2334: a group that can create can also clean up.

Why this module exists
----------------------
A client that creates an artifact over MCP must be able to remove it again.
The REST surface could already delete (``DELETE /api/v1/requirements/{id}/``
...), while 13 MCP groups published ``{prefix}.create`` without any
``{prefix}.delete``: test data and failed attempts were left behind, and the
only MCP cleanup path was a lifecycle ``outdate`` that keeps the row.

The ratchet below is the general form: for every prefix that publishes a
``*.create`` tool it demands a ``*.delete`` (or ``*.purge``) twin, unless the
prefix documents why it publishes no separate delete tool. The exemption list
is explicit: each entry names the real cleanup path, and a prefix that gains a
delete must be removed from it (the stale check below enforces it). AUD-043
retired the duplicate ``delete`` spelling for adr/goal/issue/risk/glossary/
change_request in favour of ``outdate``, so those prefixes are exempted with
that reason.
"""
from __future__ import annotations

from mcp_server.management.commands.export_tool_manifest import build_manifest

_CREATE_SUFFIX = ".create"
_DELETE_SUFFIXES = (".delete", ".purge")

#: Prefixes that publish a create tool but no separate delete/purge tool.
#: Each value names the real cleanup path; a prefix whose manifest gains a
#: delete must be removed from here (the stale check below enforces it).
NO_DELETE_EXEMPT: dict[str, str] = {
    "adr": (
        "AUD-043 retired the duplicate adr.delete; adr.outdate is the soft-delete "
        "(the same REST DELETE /api/v1/adrs/{id}/)"
    ),
    "attribute_catalog": (
        "REST has no DELETE on /attribute-catalog/{id}/ (GET/PUT/PATCH only); "
        "attribute_catalog.deprecate is the lifecycle operation"
    ),
    "baseline": (
        "DELETE /api/v1/baselines/{id}/ is deliberately refused (baselines are "
        "content-immutable); only the admin-only audited .../purge/ route "
        "removes one, and no MCP purge tool is published yet"
    ),
    "change_request": (
        "AUD-043 retired the duplicate change_request.delete; change_request."
        "outdate is the soft-delete"
    ),
    "glossary": (
        "AUD-043 retired the duplicate glossary.delete; glossary.outdate is the "
        "soft-delete (the same REST DELETE /api/v1/glossary/{id}/)"
    ),
    "goal": (
        "AUD-043 retired the duplicate goal.delete; goal.outdate is the only "
        "soft-archive tool (REST DELETE /api/v1/goals/{id}/ answers 405, "
        "POST .../outdate/ is the archive)"
    ),
    "group": (
        "REST GroupViewSet has no destroy and application.group_service has "
        "no delete; only the membership actions exist"
    ),
    "issue": (
        "AUD-043 retired the duplicate issue.delete; issue.outdate is the "
        "soft-delete (the same REST DELETE /api/v1/issues/{id}/)"
    ),
    "risk": (
        "AUD-043 retired the duplicate risk.delete; risk.outdate is the "
        "soft-delete (the same REST DELETE /api/v1/risks/{id}/)"
    ),
    "test_plan": (
        "AUD-043 retired the duplicate test_plan.delete; test_plan.outdate is "
        "the soft-delete (the same REST DELETE /api/v1/test-plans/{id}/)"
    ),
    "user": (
        "REST has no DELETE /api/v1/users/{id}/; user.deactivate is the "
        "lifecycle operation (tenant-admin only)"
    ),
}


def _prefixes_by_suffix(names: list[str], suffixes: tuple[str, ...]) -> set[str]:
    return {
        name.split(".", 1)[0]
        for name in names
        if any(name.endswith(suffix) for suffix in suffixes)
    }


def test_every_create_group_has_a_delete_or_a_documented_exemption() -> None:
    """create without delete is the #2334 gap; an exemption must be explicit."""
    names = [tool["name"] for tool in build_manifest()["tools"]]
    create_prefixes = _prefixes_by_suffix(names, (_CREATE_SUFFIX,))
    delete_prefixes = _prefixes_by_suffix(names, _DELETE_SUFFIXES)

    missing = sorted(create_prefixes - delete_prefixes - set(NO_DELETE_EXEMPT))
    assert not missing, (
        f"{missing} publish a create tool but no delete/purge tool. Add the "
        "REST-DELETE twin (or a purge where the backing service only offers "
        "one), or document the prefix in NO_DELETE_EXEMPT with the cleanup "
        "path REST itself offers."
    )

    stale = sorted(set(NO_DELETE_EXEMPT) - (create_prefixes - delete_prefixes))
    assert not stale, (
        f"{stale} are exempted from the delete-tool requirement but now have "
        "one (or no longer create at all) -- remove the stale exemption."
    )


#: The #2334 delete tools that are soft-delete aliases of an outdate tool.
#: ``link_type.delete`` is deliberately absent: it removes a tenant-wide
#: template and takes no change reason.
_SOFT_DELETE_ALIASES = frozenset({
    "architecture.delete",
    "diagram.delete",
    "document.delete",
    "icd.delete",
    "needs.delete",
    "requirement.delete",
    "test.delete",
    "work_item.delete",
})


def test_soft_delete_aliases_keep_the_reason_contract() -> None:
    """An alias must be callable exactly like the outdate tool it mirrors."""
    tools = {tool["name"]: tool for tool in build_manifest()["tools"]}
    for name in sorted(_SOFT_DELETE_ALIASES):
        properties = tools[name]["inputSchema"].get("properties") or {}
        assert "change_reason" in properties, name
        assert "reason" in properties, name
        assert properties["reason"].get("deprecated") is True, name
        assert "id" in (tools[name]["inputSchema"].get("required") or []), name


def test_every_delete_tool_is_classified_as_a_write() -> None:
    """A delete mutates: it must never be advertised as a read.

    ``ToolRegistry._is_write_tool`` is fail-closed, so this pins that the new
    tools did not accidentally land in ``_READ_ONLY_TOOL_NAMES`` (which would
    let a read-scoped key delete).
    """
    from mcp_server.tool_registry import ToolRegistry

    registry = ToolRegistry()
    delete_tools = [
        tool["name"]
        for tool in build_manifest()["tools"]
        if tool["name"].endswith(_DELETE_SUFFIXES)
    ]
    assert delete_tools
    not_write = sorted(name for name in delete_tools if not registry._is_write_tool(name))
    assert not not_write, f"delete tools classified as reads: {not_write}"
