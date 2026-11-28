"""Backfill the change-impact markers on existing ChangeRequest definitions.

Spec §4.5 / AC-24: the change-impact gate, refresh and freeze edges are explicit
transition meta fields, never inferred from state names or roles. The stock
``ccb_approval`` provisioning now marks them, but every definition materialized
before that change (per-workspace ``WorkflowEngineDefinition`` rows AND the
tenant-wide ``GlobalWorkflowDefinition`` defaults) still lacks them.

Rules:

* only ``item_type="ChangeRequest"`` / ``preset="ccb_approval"`` definitions;
* gate + freeze on ``draft -> submitted``;
* refresh on ``under_review -> approved`` and ``approved -> implemented``;
* idempotent — an already-marked edge is left as-is, and a second run changes
  nothing;
* only definitions are touched, never ``WorkflowItemState`` rows.

The reverse clears exactly the three flags this migration set.
"""
from __future__ import annotations

from django.db import migrations

TARGET_ITEM_TYPE = "ChangeRequest"
TARGET_PRESET = "ccb_approval"

GATE_FREEZE_EDGE = ("draft", "submitted")
REFRESH_EDGES = (("under_review", "approved"), ("approved", "implemented"))

_FLAG_NAMES = ("change_impact_gate", "change_impact_refresh", "change_set_freeze")


def _apply_markers(workflow_json: dict, *, reverse: bool) -> tuple[dict, bool]:
    """Return ``(workflow_json, changed)`` with the markers set or cleared."""
    data = {**workflow_json}
    transitions = [dict(t) for t in (data.get("transitions") or [])]
    changed = False

    for t in transitions:
        edge = (t.get("from_state"), t.get("to_state"))
        want_gate_freeze = not reverse and edge == GATE_FREEZE_EDGE
        want_refresh = not reverse and edge in REFRESH_EDGES
        desired = {
            "change_impact_gate": want_gate_freeze,
            "change_impact_refresh": want_refresh,
            "change_set_freeze": want_gate_freeze,
        }
        for flag in _FLAG_NAMES:
            if t.get(flag, False) is not desired[flag]:
                t[flag] = desired[flag]
                changed = True

    if not changed:
        return workflow_json, False
    data["transitions"] = transitions
    return data, True


def forwards(apps, schema_editor):
    for model_name in ("GlobalWorkflowDefinition", "WorkflowEngineDefinition"):
        model = apps.get_model("workflow", model_name)
        queryset = model._base_manager.filter(
            item_type=TARGET_ITEM_TYPE,
            preset=TARGET_PRESET,
        )
        for row in queryset.iterator():
            workflow_json, changed = _apply_markers(
                row.workflow_json or {}, reverse=False
            )
            if not changed:
                continue
            row.workflow_json = workflow_json
            row.save(update_fields=["workflow_json"])


def backwards(apps, schema_editor):
    for model_name in ("GlobalWorkflowDefinition", "WorkflowEngineDefinition"):
        model = apps.get_model("workflow", model_name)
        queryset = model._base_manager.filter(
            item_type=TARGET_ITEM_TYPE,
            preset=TARGET_PRESET,
        )
        for row in queryset.iterator():
            workflow_json, changed = _apply_markers(
                row.workflow_json or {}, reverse=True
            )
            if not changed:
                continue
            row.workflow_json = workflow_json
            row.save(update_fields=["workflow_json"])


class Migration(migrations.Migration):
    dependencies = [
        ("workflow", "0027_issue_state_vocabulary_lowercase"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
