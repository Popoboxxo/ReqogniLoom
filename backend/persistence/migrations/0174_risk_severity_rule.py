"""Seed the tenant-wide ``risk_severity`` rule and reconcile existing values.

SPEC-reaction-rules 7.4 / AC-19 / section 13 decisions 3-5, plus the A-04
reconciliation of ``docs/audit/2026-12-22-attribut-konfiguration.md``:

1. **Seed (idempotent).** Every tenant gets exactly one active tenant-wide
   (``workspace IS NULL``) rule for ``Risk.severity``. ``get_or_create`` by
   ``(tenant, workspace, key)`` never touches an admin-edited rule. New tenants
   are seeded by ``application.self_init`` instead.
2. **A-04 reconcile.** An existing non-empty severity that deviates from the
   rule's matrix -- or that cannot be evaluated because probability/impact are
   unknown -- is kept and additionally recorded in
   ``Artifact.manual_overrides``. From then on the rule leaves it alone. Values
   that equal the matrix stay unmarked, i.e. computed. An empty severity stays
   empty ("nicht bewertet", A-05); nothing is filled in. The reconcile walks
   the risks with ``.iterator()`` and looks their artifacts up in ``IN`` blocks
   of at most ``_ARTIFACT_CHUNK_SIZE`` ids, so neither the row set nor one
   unbounded ``IN`` list has to fit in memory for a large tenant.

The matrix is frozen here on purpose (a migration must not follow live code).
``application/tests/test_risk_severity_rule.py`` asserts it equals
``Risk.score_to_severity`` for every pair and equals the shipped rule helper.

RLS: ``pl_reaction_rule`` and ``pl_artifact`` are FORCE ROW LEVEL SECURITY keyed
on ``app.current_tenant``, so this iterates the tenants (``pl_tenant`` has no
RLS) and arms the GUC per tenant, exactly like ``0100_workspace_goals_enabled``.
"""

from __future__ import annotations

from django.db import migrations

RULE_KEY = "risk_severity"

#: probability -> impact -> severity, equal to Risk.score_to_severity(score).
SEVERITY_MATRIX = {
    "low": {"low": "low", "medium": "low", "high": "low"},
    "medium": {"low": "low", "medium": "medium", "high": "medium"},
    "high": {"low": "low", "medium": "medium", "high": "high"},
}

RULE_FIELDS = {
    "name": "Risiko-Schweregrad",
    "item_type": "Risk",
    "active": True,
    "order": 100,
    "trigger": {"kind": "attributes_changed", "fields": ["probability", "impact"]},
    "condition": "",
    "actions": [
        {
            "type": "set_value",
            "attribute": "severity",
            "expression": 'matrix("risk_severity", probability, impact)',
            "overridable": True,
        }
    ],
    "matrices": {RULE_KEY: SEVERITY_MATRIX},
}


def _arm(schema_editor, tenant_id) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SET app.current_tenant = %s", [str(tenant_id)])


def _disarm(schema_editor) -> None:
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("RESET app.current_tenant")


def _expected(probability, impact):
    """The matrix value for a pair, or ``None`` when it cannot be evaluated."""
    try:
        return SEVERITY_MATRIX[probability][impact]
    except (KeyError, TypeError):
        return None


def _seed_rule(ReactionRule, tenant_id, alias) -> None:
    ReactionRule.objects.using(alias).get_or_create(
        tenant_id=tenant_id,
        workspace_id=None,
        key=RULE_KEY,
        defaults=RULE_FIELDS,
    )


#: Artifacts per ``id__in`` lookup. PostgreSQL's bind-parameter ceiling is
#: 65535; 1000 keeps every statement far below it and bounds the memory of the
#: per-tenant reconcile, which must not scale with the workspace size.
_ARTIFACT_CHUNK_SIZE = 1000


def _chunked(values: list):
    """Yield *values* in blocks of at most ``_ARTIFACT_CHUNK_SIZE``."""
    for start in range(0, len(values), _ARTIFACT_CHUNK_SIZE):
        yield values[start : start + _ARTIFACT_CHUNK_SIZE]


def _reconcile_overrides(Artifact, Risk, alias) -> int:
    """Mark deviating severities manual; return how many artifacts changed."""
    changed: dict[object, set[str]] = {}
    # ``.iterator()`` streams the rows: the reconcile only needs one risk at a
    # time and must not materialise every row of a large tenant.
    rows = (
        Risk.objects.using(alias)
        .values("id", "artifact_id", "probability", "impact", "severity")
        .iterator()
    )
    for row in rows:
        severity = row["severity"]
        if not severity or row["artifact_id"] is None:
            continue
        if severity == _expected(row["probability"], row["impact"]):
            continue
        changed.setdefault(row["artifact_id"], set()).add("severity")
    if not changed:
        return 0
    touched = 0
    # One ``IN`` list per block: the statement stays small no matter how many
    # risks a tenant has.
    for ids in _chunked(list(changed)):
        artifacts = (
            Artifact.objects.using(alias)
            .filter(id__in=ids)
            .only("id", "manual_overrides")
        )
        for artifact in artifacts:
            names = set(artifact.manual_overrides or [])
            merged = names | changed[artifact.id]
            if merged == names:
                continue
            artifact.manual_overrides = sorted(merged)
            artifact.save(using=alias, update_fields=["manual_overrides"])
            touched += 1
    return touched


def seed(apps, schema_editor) -> None:
    Tenant = apps.get_model("persistence", "Tenant")
    ReactionRule = apps.get_model("persistence", "ReactionRule")
    Artifact = apps.get_model("persistence", "Artifact")
    Risk = apps.get_model("persistence", "Risk")
    alias = schema_editor.connection.alias
    try:
        for tenant_id in Tenant.objects.using(alias).values_list("id", flat=True):
            _arm(schema_editor, tenant_id)
            _seed_rule(ReactionRule, tenant_id, alias)
            _reconcile_overrides(Artifact, Risk, alias)
    finally:
        _disarm(schema_editor)


def unseed(apps, schema_editor) -> None:
    """Remove the seeded rule if it is still the shipped one; overrides stay.

    ``manual_overrides`` is a documented one-way door: the migration cannot tell
    which entries it added, and removing a legitimate manual marker later would
    silently re-enable overwriting a user's classification.
    """
    Tenant = apps.get_model("persistence", "Tenant")
    ReactionRule = apps.get_model("persistence", "ReactionRule")
    alias = schema_editor.connection.alias
    try:
        for tenant_id in Tenant.objects.using(alias).values_list("id", flat=True):
            _arm(schema_editor, tenant_id)
            ReactionRule.objects.using(alias).filter(
                tenant_id=tenant_id,
                workspace_id=None,
                key=RULE_KEY,
                name=RULE_FIELDS["name"],
                actions=RULE_FIELDS["actions"],
                matrices=RULE_FIELDS["matrices"],
            ).delete()
    finally:
        _disarm(schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ("persistence", "0173_risk_severity_nullable"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
