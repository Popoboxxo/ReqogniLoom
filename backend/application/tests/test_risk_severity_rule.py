"""The shipped ``risk_severity`` reaction rule (SPEC-reaction-rules 7.4, AC-19).

Pins the four promises of the rule:

* its matrix equals ``Risk.score_to_severity`` for every pair (also the frozen
  copy in the data migration);
* it is seeded tenant-wide, once, and never overwrites an admin-edited rule;
* a deviating value is kept and marked manual -- at introduction time (A-04) and
  for a client value (the deliberate #1707 contract break), while a
  matrix-conforming value counts as computed;
* an empty probability/impact yields an empty severity ("nicht bewertet"), never
  an invented ``low``.
"""
from __future__ import annotations

import importlib
import uuid
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from django.db import connection
from django.db.migrations.state import ProjectState

from application.reaction_rules.engine import reset_override
from application.reaction_rules.severity import (
    RISK_SEVERITY_RULE_KEY,
    risk_severity_matrix,
    risk_severity_rule_fields,
    seed_risk_severity_rule,
)
from application.risk_service import RiskService
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN, UserRole
from persistence.models import Artifact, ReactionRule, Risk, Tenant, User, Workspace
from persistence.tenancy import TenantContext

_MIGRATION = importlib.import_module(
    "persistence.migrations.0174_risk_severity_rule"
)


def _migration_apps():
    """The historical model registry a migration sees (plain managers).

    The live registry's ``objects`` is the tenant-filtering manager, while a
    migration runs against historical models with plain managers -- using the
    live one would make the test pass through a query path the real migration
    never takes.
    """
    return ProjectState.from_apps(django_apps).apps


@pytest.fixture
def env(db):
    """Tenant, workspace, admin context and the seeded severity rule."""
    suffix = uuid.uuid4().hex[:8]
    tenant = Tenant.objects.create(
        name=f"Severity {suffix}", slug=f"severity-{suffix}", is_active=True
    )
    TenantContext.set_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="severity ws", preset={"name": "standard"}
        )
        user = User.objects.create(
            username=f"sev-{suffix}", email=f"sev-{suffix}@t.test", tenant=tenant
        )
        UserRole.objects.create(
            tenant=tenant, user=user, workspace=workspace, role=ROLE_ADMIN
        )
    finally:
        TenantContext.clear_tenant()
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_ADMIN,),
        auth_method=AuthMethod.BEARER_TOKEN,
        workspace_id=workspace.id,
    )
    seed_risk_severity_rule(tenant.id)
    yield SimpleNamespace(tenant=tenant, workspace=workspace, user=user, ctx=ctx)
    TenantContext.clear_tenant()


def _artifact(env, *, manual=(), custom_fields=None) -> Artifact:
    return Artifact.unscoped.create(
        tenant=env.tenant,
        workspace=env.workspace,
        artifact_type="Risk",
        manual_overrides=list(manual),
        custom_fields=custom_fields or {},
    )


def _risk(
    env, *, probability="high", impact="high", severity="high", manual=()
) -> Risk:
    """A Risk written directly (no service, so no rule runs)."""
    return Risk.unscoped.create(
        tenant=env.tenant,
        workspace_id=env.workspace.id,
        artifact=_artifact(env, manual=manual),
        title="Risk",
        probability=probability,
        impact=impact,
        severity=severity,
        risk_score=9,
    )


def _service(env) -> RiskService:
    return RiskService()


def _create(env, **kwargs) -> Risk:
    values = {"probability": "high", "impact": "high", **kwargs}
    return _service(env).create_risk(
        workspace_id=env.workspace.id,
        title="Severity risk",
        ctx=env.ctx,
        **values,
    )


def _manual(risk: Risk) -> list[str]:
    risk.artifact.refresh_from_db()
    return list(risk.artifact.manual_overrides or [])


# ---------------------------------------------------------------------------
# Matrix equality (AC-19)
# ---------------------------------------------------------------------------


def test_matrix_equals_score_to_severity_for_every_pair() -> None:
    matrix = risk_severity_matrix()
    assert set(matrix) == set(Risk.Probability.values)
    for probability in Risk.Probability.values:
        for impact in Risk.Impact.values:
            score = Risk._PROB_NUMERIC[probability] * Risk._IMPACT_NUMERIC[impact]
            assert matrix[probability][impact] == Risk.score_to_severity(score), (
                probability,
                impact,
            )


def test_frozen_migration_rule_matches_the_shipped_rule() -> None:
    """A migration must not follow live code -- so pin that it does not drift."""
    fields = risk_severity_rule_fields()
    assert _MIGRATION.SEVERITY_MATRIX == risk_severity_matrix()
    assert _MIGRATION.RULE_FIELDS["matrices"] == fields["matrices"]
    assert _MIGRATION.RULE_FIELDS["actions"] == fields["actions"]
    assert _MIGRATION.RULE_FIELDS["trigger"] == fields["trigger"]
    assert _MIGRATION.RULE_KEY == RISK_SEVERITY_RULE_KEY


def test_the_action_is_overridable_and_targets_severity() -> None:
    action = risk_severity_rule_fields()["actions"][0]
    assert action["type"] == "set_value"
    assert action["attribute"] == "severity"
    assert action["overridable"] is True


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


def test_seed_is_tenant_wide_idempotent_and_creates_exactly_one_rule(env) -> None:
    rule, created = seed_risk_severity_rule(env.tenant.id)

    assert created is False, "the fixture already seeded it"
    assert rule.workspace_id is None, "tenant-wide, not a workspace rule"
    assert rule.active is True
    assert rule.key == RISK_SEVERITY_RULE_KEY
    assert (
        ReactionRule.unscoped.filter(
            tenant_id=env.tenant.id, key=RISK_SEVERITY_RULE_KEY
        ).count()
        == 1
    )


def test_seed_never_overwrites_an_admin_edited_rule(env) -> None:
    rule = ReactionRule.unscoped.get(
        tenant_id=env.tenant.id, key=RISK_SEVERITY_RULE_KEY
    )
    rule.name = "Admin edition"
    rule.matrices = {"admin": {"a": {"b": "high"}}}
    rule.save()

    seed_risk_severity_rule(env.tenant.id)
    rule.refresh_from_db()

    assert rule.name == "Admin edition"
    assert rule.matrices == {"admin": {"a": {"b": "high"}}}


# ---------------------------------------------------------------------------
# A-04: existing values at introduction time
# ---------------------------------------------------------------------------


def test_data_migration_keeps_existing_values_and_marks_only_deviations(env) -> None:
    ReactionRule.unscoped.filter(
        tenant_id=env.tenant.id, key=RISK_SEVERITY_RULE_KEY
    ).delete()
    divergent = _risk(env, probability="high", impact="high", severity="low")
    conforming = _risk(env, probability="high", impact="high", severity="high")
    unassessed = _risk(env, probability="high", impact="high", severity=None)
    unknown_pair = _risk(env, probability="", impact="low", severity="medium", manual=["other"])

    _MIGRATION.seed(_migration_apps(), SimpleNamespace(connection=connection))

    for risk, expected in (
        (divergent, ["severity"]),
        (conforming, []),
        (unassessed, []),
        (unknown_pair, ["other", "severity"]),
    ):
        artifact = Artifact.unscoped.get(id=risk.artifact_id)
        assert artifact.manual_overrides == expected, risk.id
    # Values are never rewritten, only classified.
    assert Risk.unscoped.get(id=divergent.id).severity == "low"
    assert Risk.unscoped.get(id=unassessed.id).severity is None
    # The migration seeds the tenant-wide rule again.
    assert ReactionRule.unscoped.filter(
        tenant_id=env.tenant.id,
        workspace_id=None,
        key=RISK_SEVERITY_RULE_KEY,
    ).exists()


def test_data_migration_is_idempotent(env) -> None:
    _risk(env, probability="high", impact="high", severity="low")

    _MIGRATION.seed(_migration_apps(), SimpleNamespace(connection=connection))
    _MIGRATION.seed(_migration_apps(), SimpleNamespace(connection=connection))

    assert (
        ReactionRule.unscoped.filter(
            tenant_id=env.tenant.id, key=RISK_SEVERITY_RULE_KEY
        ).count()
        == 1
    )
    artifact = Artifact.unscoped.get(
        id=Risk.unscoped.get(severity="low").artifact_id
    )
    assert artifact.manual_overrides == ["severity"]


def test_data_migration_reconciles_every_chunk(env, monkeypatch) -> None:
    """More changed artifacts than fit in one ``IN`` block are all marked."""
    monkeypatch.setattr(_MIGRATION, "_ARTIFACT_CHUNK_SIZE", 2)
    risks = [
        _risk(env, probability="high", impact="high", severity="low")
        for _ in range(5)
    ]

    _MIGRATION.seed(_migration_apps(), SimpleNamespace(connection=connection))

    for risk in risks:
        assert Artifact.unscoped.get(id=risk.artifact_id).manual_overrides == [
            "severity"
        ]


# ---------------------------------------------------------------------------
# The rule on the write path
# ---------------------------------------------------------------------------


def test_an_omitted_severity_is_computed(env) -> None:
    risk = _create(env)

    assert risk.severity == "high"
    assert _manual(risk) == []


def test_a_conforming_client_value_is_computed_not_manual(env) -> None:
    risk = _create(env, severity="high")

    assert risk.severity == "high"
    assert _manual(risk) == []


def test_a_divergent_client_value_is_kept_and_marked_manual(env) -> None:
    """The deliberate #1707 contract break (SPEC 13, decision 4)."""
    risk = _create(env, severity="low")

    assert risk.severity == "low"
    assert _manual(risk) == ["severity"]


def test_a_computed_value_follows_a_probability_change(env) -> None:
    risk = _create(env)
    assert risk.severity == "high"

    updated = _service(env).update_risk(
        risk.id, env.ctx, probability="low", impact="low"
    )

    assert updated.severity == "low"


def test_a_manual_value_survives_a_probability_change(env) -> None:
    risk = _create(env, severity="medium")

    updated = _service(env).update_risk(risk.id, env.ctx, impact="low")

    assert updated.severity == "medium", "the rule must not overwrite an override"
    assert _manual(updated) == ["severity"]


def test_reset_override_returns_to_the_computed_value(env) -> None:
    risk = _create(env, severity="low")

    outcome = reset_override(env.ctx, risk, "severity")

    assert outcome.changes == {"severity": "high"}
    assert outcome.manual_overrides == []


# ---------------------------------------------------------------------------
# "Nicht bewertet": empty severity (A-05)
# ---------------------------------------------------------------------------


def test_severity_is_nullable_and_keeps_its_index() -> None:
    field = Risk._meta.get_field("severity")
    assert field.null is True
    assert field.blank is True
    assert field.has_default() is False, "no implicit 'low' for new rows"
    index_names = {index.name for index in Risk._meta.indexes}
    assert "idx_risk_ws_severity" in index_names


def test_an_unassessable_pair_yields_an_empty_severity(env) -> None:
    """No matrix cell for an empty probability -> severity is cleared, not "low"."""
    risk = _risk(
        env, probability="", impact="low", severity="medium", manual=["severity"]
    )

    outcome = reset_override(env.ctx, risk, "severity")

    assert outcome.changes == {"severity": None}
    assert outcome.manual_overrides == [], "the override is cleared with it"


def test_query_by_severity_reaches_unassessed_risks(env) -> None:
    risk = _risk(env, severity=None)

    rows = _service(env).query_risks_by_severity(
        env.workspace.id, None, env.ctx
    )

    assert [row.id for row in rows] == [risk.id]
