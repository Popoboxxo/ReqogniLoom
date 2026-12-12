"""Add the Requirement planning attributes to existing definitions (issue #2330).

The PMBOK planning side of a requirement (Termin, Aufwand, Meilenstein, Budget,
Sprint) is seeded by ``bootstrap_attribute_definitions`` from
``attribute_definitions.stage_matrix`` for every *fresh* tenant. The command's
contract is "existing rows are left alone", so a tenant whose Requirement
definition rows predate the planning attributes would keep a form that neither
shows nor accepts them (the definition-driven RequirementArtifactForm renders
exactly the attributes a definition declares, and ``field_validation`` rejects
extended values the definition does not name).

This migration merges the five attributes into every existing ``Requirement``
definition row that is missing them, in both the global template and its
materialized workspace copies (the form load path resolves the workspace row),
and appends the new ``planning`` section to a stored section list so the group
is not left as a dangling attribute section. It touches no other attribute and
no customized value: a name that already exists (an admin's own field with that
name) is kept verbatim.

Reversal is a no-op: removing the attributes again would strip the editors of
values a user may already have stored in ``Artifact.custom_fields``.
"""
from __future__ import annotations

from typing import Any

from django.db import migrations

ITEM_TYPE = "Requirement"
#: The attributes this migration introduces (scoped by name so a customized
#: definition keeps every other decision it made).
NEW_ATTRIBUTE_NAMES = ("due_date", "effort_hours", "milestone_id", "budget_eur", "sprint")
#: The matrix group the new attributes belong to.
NEW_SECTION = "planning"


def _merge_attributes(definition_json: Any, wanted: list[dict[str, Any]]) -> bool:
    """Append each wanted attribute that is not yet present. True on change.

    Tolerates a hand-edited/older row (non-dict entries, a broken payload) by
    returning ``False`` instead of taking the whole migration down.
    """
    if not isinstance(definition_json, dict):
        return False
    attributes = definition_json.get("attributes")
    if not isinstance(attributes, list):
        return False
    existing = {
        attribute.get("name")
        for attribute in attributes
        if isinstance(attribute, dict)
    }
    changed = False
    for entry in wanted:
        if entry["name"] not in existing:
            attributes.append(entry)
            changed = True
    return changed


def _ensure_section(definition_json: Any) -> bool:
    """Append the ``planning`` section when the row already has a section list.

    A row without a ``sections`` key needs nothing: consumers materialize the
    list from the attributes' first appearance. A row with one keeps its
    admin-configured order/visibility/layout, so only a missing entry is added.
    """
    if not isinstance(definition_json, dict):
        return False
    sections = definition_json.get("sections")
    if not isinstance(sections, list):
        return False
    if any(
        isinstance(section, dict) and section.get("name") == NEW_SECTION
        for section in sections
    ):
        return False
    sections.append(
        {"name": NEW_SECTION, "order": len(sections), "visible": True, "layout": "full"}
    )
    return True


def forwards(apps, schema_editor) -> None:
    # Imported lazily: the matrix is the single source of truth for the entries,
    # but a migration must not fail to import when the app registry is only
    # partially built.
    from attribute_definitions.stage_matrix import build_stage_attributes

    Tenant = apps.get_model("persistence", "Tenant")
    Global = apps.get_model("attribute_definitions", "GlobalAttributeDefinition")
    Workspace = apps.get_model("attribute_definitions", "WorkspaceAttributeDefinition")
    touched_workspaces: list[Any] = []

    for tenant_id in Tenant.objects.values_list("id", flat=True):
        # Arm the app-layer TenantManager (see 0008's docstring for why).
        from persistence.tenancy import TenantContext

        TenantContext.set_tenant(tenant_id)
        try:
            for model in (Global, Workspace):
                rows = model.objects.filter(tenant_id=tenant_id, item_type=ITEM_TYPE)
                for row in rows:
                    try:
                        staged = build_stage_attributes(ITEM_TYPE, row.preset)
                    except KeyError:
                        # An unknown/stale preset key is not this migration's
                        # row to repair.
                        continue
                    wanted = [
                        attribute
                        for attribute in staged
                        if attribute["name"] in NEW_ATTRIBUTE_NAMES
                    ]
                    if not wanted:
                        continue
                    changed = _merge_attributes(row.definition_json, wanted)
                    changed = _ensure_section(row.definition_json) or changed
                    if changed:
                        row.save(update_fields=["definition_json"])
                        if model is Workspace:
                            touched_workspaces.append(row.workspace_id)
        finally:
            TenantContext.clear_tenant()

    # The resolved definition is cached per workspace; best effort, same caveat
    # as 0008/0009 (already-running workers still need the post-migrate restart).
    try:
        from application.cache_invalidation import invalidate_workspace_caches
    except Exception:  # noqa: BLE001 — import guard  # pragma: no cover - reduced installs
        return
    for workspace_id in touched_workspaces:
        invalidate_workspace_caches(workspace_id)


def backwards(apps, schema_editor) -> None:
    """No-op: removing the attributes would strip editors of stored values."""


class Migration(migrations.Migration):

    dependencies = [
        ("attribute_definitions", "0013_architecture_element_interview_elicits_parent"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
