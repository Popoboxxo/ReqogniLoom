"""The one shipped reaction rule: ``Risk.severity`` from probability x impact.

SPEC-reaction-rules 7.4 / AC-19 / section 13 decisions 3-5. The rule replaces the
former ``score_to_severity`` derivation and the ``editable="automation"`` write
lock of ``Risk.severity``:

* its matrix is built from :meth:`Risk.score_to_severity`, so it is equal to the
  reference mapping for every probability x impact pair by construction;
* ``set_value`` is ``overridable``: a client value that deviates from the matrix
  is kept and recorded as a manual override (the deliberate #1707 contract
  break), a matrix-conforming value is treated as computed;
* it is the only example rule that ships (E-2).

Seeding is idempotent and never overwrites an admin-edited rule
(``get_or_create`` by ``(tenant, workspace=None, key)``). Two callers seed it: the
data migration for tenants that already exist and :func:`application.self_init.
run_self_init` for a tenant created later.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from application.models import Risk
from persistence.middleware import tenant_scoped
from persistence.models import ReactionRule

#: Stable rule key; also the matrix name inside ``ReactionRule.matrices``.
RISK_SEVERITY_RULE_KEY = "risk_severity"


def risk_severity_matrix() -> dict[str, dict[str, str]]:
    """``probability -> impact -> severity``, equal to ``score_to_severity``.

    Built from the model's own numeric lookup tables and reference mapping, so
    the rule cannot drift from ``Risk.score_to_severity`` (AC-19).
    """
    return {
        probability: {
            impact: Risk.score_to_severity(
                Risk._PROB_NUMERIC[probability] * Risk._IMPACT_NUMERIC[impact]
            )
            for impact in Risk._IMPACT_NUMERIC
        }
        for probability in Risk._PROB_NUMERIC
    }


def risk_severity_rule_fields() -> dict[str, Any]:
    """The seeded rule's column values (no ``tenant``/``workspace``)."""
    return {
        "key": RISK_SEVERITY_RULE_KEY,
        "name": "Risiko-Schweregrad",
        "item_type": "Risk",
        "active": True,
        "order": 100,
        "trigger": {
            "kind": "attributes_changed",
            "fields": ["probability", "impact"],
        },
        "condition": "",
        "actions": [
            {
                "type": "set_value",
                "attribute": "severity",
                "expression": (
                    f'matrix("{RISK_SEVERITY_RULE_KEY}", probability, impact)'
                ),
                # E-5: a manual classification survives later changes.
                "overridable": True,
            }
        ],
        "matrices": {RISK_SEVERITY_RULE_KEY: risk_severity_matrix()},
    }


def seed_risk_severity_rule(tenant_id: UUID | str) -> tuple[ReactionRule, bool]:
    """Ensure the tenant-wide severity rule exists; return ``(rule, created)``.

    Idempotent: an existing rule with the same key (also an admin-edited one) is
    returned untouched. Arms and restores both isolation layers for *tenant_id*,
    so it works from ``post_migrate`` and from a management command alike.
    """
    with tenant_scoped(tenant_id):
        return ReactionRule.objects.get_or_create(
            tenant_id=tenant_id,
            workspace=None,
            key=RISK_SEVERITY_RULE_KEY,
            defaults=risk_severity_rule_fields(),
        )


__all__ = [
    "RISK_SEVERITY_RULE_KEY",
    "risk_severity_matrix",
    "risk_severity_rule_fields",
    "seed_risk_severity_rule",
]
