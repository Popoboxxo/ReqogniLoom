"""Make the stored ``Risk.severity`` attribute writable (SPEC-reaction-rules 7.4).

Before 7.4 the severity was server-derived: its definition carried
``editable="automation"`` and the generic attribute gate
(``attribute_definitions.field_validation``) rejects any client-supplied value
for an ``automation`` attribute. 7.4 replaced that write lock with the shipped
``risk_severity`` reaction rule, which accepts a client value and decides
whether it is computed or a manual override -- but only for a definition that
actually says ``editable: true``. The bootstrap command deliberately leaves
existing rows alone, so a workspace that opted into the derived severity keeps
the old flag and a PATCH that merely resends the unchanged value still answers
400 (the #1707 contract break never reaches it).

This migration normalizes every stored ``Risk`` definition: an attribute named
``severity`` whose ``editable`` is ``"automation"`` becomes ``true``. It covers
the global templates and their materialized workspace copies, across all
tenants and presets, and touches nothing else -- a customised attribute keeps
every other decision (visibility, section, options, ``locked``), and a
deliberately frozen ``editable: false`` is not overridden.

Reversal is a no-op: restoring ``"automation"`` would reintroduce exactly the
rejected-echo 400 this migration removes, and the normalized value is also what
a fresh bootstrap produces.
"""
from __future__ import annotations

from typing import Any

from django.db import migrations

ITEM_TYPE = "Risk"
ATTRIBUTE_NAME = "severity"


def _make_writable(definition_json: Any) -> bool:
    """Flip ``severity`` from ``automation`` to writable. True on change.

    Tolerates a hand-edited/older row (non-dict entries, a broken payload) by
    returning ``False`` instead of taking the whole migration down.
    """
    if not isinstance(definition_json, dict):
        return False
    attributes = definition_json.get("attributes")
    if not isinstance(attributes, list):
        return False
    changed = False
    for attribute in attributes:
        if not isinstance(attribute, dict):
            continue
        if attribute.get("name") != ATTRIBUTE_NAME:
            continue
        if attribute.get("editable") == "automation":
            attribute["editable"] = True
            changed = True
    return changed


def _arm(schema_editor, tenant_id) -> None:
    """Arm both isolation layers for one tenant (FORCE RLS, see 0002)."""
    from persistence.tenancy import TenantContext

    TenantContext.set_tenant(tenant_id)
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET app.current_tenant = %s", [str(tenant_id)])


def _disarm(schema_editor) -> None:
    from persistence.tenancy import TenantContext

    TenantContext.clear_tenant()
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("RESET app.current_tenant")


def forwards(apps, schema_editor) -> None:
    Tenant = apps.get_model("persistence", "Tenant")
    Global = apps.get_model("attribute_definitions", "GlobalAttributeDefinition")
    Workspace = apps.get_model("attribute_definitions", "WorkspaceAttributeDefinition")
    touched_workspaces: list[Any] = []

    try:
        for tenant_id in Tenant.objects.using(schema_editor.connection.alias).values_list(
            "id", flat=True
        ):
            _arm(schema_editor, tenant_id)
            for model in (Global, Workspace):
                rows = model.objects.filter(tenant_id=tenant_id, item_type=ITEM_TYPE)
                for row in rows:
                    if not _make_writable(row.definition_json):
                        continue
                    row.save(update_fields=["definition_json"])
                    if model is Workspace:
                        touched_workspaces.append(row.workspace_id)
    finally:
        _disarm(schema_editor)

    # The resolved definition is cached per workspace; best effort, same caveat
    # as 0014 (already-running workers still need a restart after a deploy).
    try:
        from application.cache_invalidation import invalidate_workspace_caches
    except Exception:  # noqa: BLE001 — import guard  # pragma: no cover - reduced installs
        return
    for workspace_id in touched_workspaces:
        invalidate_workspace_caches(workspace_id)


def backwards(apps, schema_editor) -> None:
    """No-op: restoring ``automation`` would reintroduce the rejected echo."""


class Migration(migrations.Migration):

    dependencies = [
        ("attribute_definitions", "0014_requirement_planning_attributes"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
