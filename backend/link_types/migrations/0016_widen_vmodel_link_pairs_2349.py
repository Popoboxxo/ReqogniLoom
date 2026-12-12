"""Widen ``derives-from`` and ``satisfies`` for the V-model chain (#2349).

``BUILTIN_LINK_TYPES`` is only read when a tenant or workspace is *provisioned*,
so a catalog edit leaves every pre-existing row on the old pair list. This
migration appends the two new edges, additively and duplicate-free:

* ``derives-from``: ``StakeholderNeed -> Requirement`` (the forward V-model
  derivation; the reverse ``Requirement -> StakeholderNeed`` stays),
* ``satisfies``: ``Requirement -> ArchitectureElement`` (untagged, so it matches
  every element type a requirement can be satisfied by; the earlier
  ``ArchitectureElement:function`` pair stays on the rows that have it).

Same two safety properties as ``0009``/``0012``:

* only ``is_customized=False`` workspace rows are touched - a workspace that
  tailored a link type made a deliberate decision a migration must not
  overwrite;
* ``app.current_tenant`` is armed per tenant. Both ``lt_*`` tables carry FORCE
  ROW LEVEL SECURITY, so an unarmed ``UPDATE`` under a non-``BYPASSRLS`` role
  matches nothing **and reports success**.

The wanted pairs are pinned here rather than read from ``BUILTIN_LINK_TYPES``:
the catalog change that adds them to ``allowed_pairs`` is a separate code
change, so reading the live dict would make this migration a silent no-op. The
merge helper is duplicated from ``0009`` (itself duplicated from ``0004``/
``0012``) for the same reason: a future squash of an earlier migration must not
be able to break a later one.

Reverse: ``RunPython.noop``, mirroring ``0009``. Removing a pair on reverse could
delete a deliberately added tenant customization and would leave existing links
on a no-longer-allowed pair, so the reverse is deliberately inert.
"""
from __future__ import annotations

import logging

from django.db import migrations

logger = logging.getLogger(__name__)

#: key -> the pairs this migration appends to that type's ``allowed_pairs``.
WANTED_PAIRS: dict[str, list[dict[str, str]]] = {
    "derives-from": [
        {"source_type": "StakeholderNeed", "target_type": "Requirement"},
    ],
    "satisfies": [
        {"source_type": "Requirement", "target_type": "ArchitectureElement"},
    ],
}


def _arm(schema_editor, tenant_id) -> None:
    """Point the RLS policies at *tenant_id* for the rest of this transaction."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET app.current_tenant = %s", [str(tenant_id)])


def _disarm(schema_editor) -> None:
    """Clear the tenant GUC again so no later statement inherits it."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("RESET app.current_tenant")


def _merge_missing_pairs(definition, wanted):
    """Return *definition* with every pair of *wanted* it does not have yet.

    Additive and duplicate-free, exactly like
    ``grandfathered.apply_grandfathered_pairs``: an existing pair is never
    dropped or reordered. Returns the input unchanged (same object) when nothing
    is missing, so the caller can skip the write.
    """
    pairs = list(definition.get("allowed_pairs") or [])
    seen = {(p.get("source_type"), p.get("target_type")) for p in pairs}
    missing = [
        dict(pair)
        for pair in wanted
        if (pair["source_type"], pair["target_type"]) not in seen
    ]
    if not missing:
        return definition
    merged = dict(definition)
    merged["allowed_pairs"] = pairs + missing
    return merged


def apply_pairs(apps, schema_editor):
    """Append the new pairs to global + non-customized workspace rows."""
    Tenant = apps.get_model("persistence", "Tenant")
    GlobalLinkTypeDefinition = apps.get_model("link_types", "GlobalLinkTypeDefinition")
    WorkspaceLinkTypeDefinition = apps.get_model(
        "link_types", "WorkspaceLinkTypeDefinition"
    )

    updated = 0
    try:
        for tenant_id in list(Tenant.objects.values_list("id", flat=True)):
            _arm(schema_editor, tenant_id)
            for key, wanted in WANTED_PAIRS.items():
                rows = list(
                    GlobalLinkTypeDefinition.unscoped.filter(
                        tenant_id=tenant_id, key=key
                    )
                ) + list(
                    WorkspaceLinkTypeDefinition.unscoped.filter(
                        tenant_id=tenant_id, key=key, is_customized=False
                    )
                )
                for row in rows:
                    current = row.definition_json or {}
                    merged = _merge_missing_pairs(current, wanted)
                    if merged is current:
                        continue
                    row.definition_json = merged
                    row.save(update_fields=["definition_json"])
                    updated += 1
    finally:
        _disarm(schema_editor)

    logger.info(
        "LinkTypeCatalog: V-model pairs backfilled into %d rows (%s).",
        updated,
        ", ".join(sorted(WANTED_PAIRS)),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("link_types", "0015_merge_work_item_pairs"),
    ]

    operations = [
        migrations.RunPython(apply_pairs, migrations.RunPython.noop),
    ]
