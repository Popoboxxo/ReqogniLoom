"""First-start self-initialisation of a fresh deployment (REQ-188).

Replaces the two former, easy-to-forget bootstrap mechanisms — the dedicated
``bootstrap`` docker-compose service (``manage.py bootstrap_admin``, admin only)
and the manual ``provision_workflow_definitions`` command (workflows only) — with
a single self-provisioning step that runs automatically at first start and
establishes BOTH the admin account AND the base workspace's default workflow /
permission definitions.

Trigger (see ``application.apps.ApplicationConfig.ready``): a ``post_migrate``
receiver, connected with the ``application`` app config as ``sender`` so it fires
exactly once per ``migrate`` invocation. In docker-compose only the one-shot
``migrate`` service runs migrations, so this executes in a single process, once
per deploy — no cross-worker race with the ``backend``/``celery`` containers,
which never migrate. All work is idempotent (get-or-create throughout), so a
re-run on an already-initialised database is a safe no-op.

Configuration mirrors the former ``bootstrap`` service (env vars):

* ``SYSTEM_ADMIN_USERNAME`` — optional, defaults to ``admin``.
* ``SYSTEM_ADMIN_EMAIL``    — optional, defaults to ``admin@demo.local``.
* ``SYSTEM_ADMIN_PASSWORD`` — required *only when the admin must be created*.

Missing-password handling differs deliberately from the old ``bootstrap_admin``
command: that command ran in its own container where a non-zero exit was the
intended failure signal, so it raised ``CommandError``. Here the code runs inside
``post_migrate``; raising would abort the whole ``migrate`` step (a far larger
blast radius). Instead, a fresh database with no ``SYSTEM_ADMIN_PASSWORD`` is
logged loudly and skipped, leaving migrations intact. The create-only password
guarantee is unchanged: an existing admin's password is never rewritten.

A *trivial* password is the one exception (P1.1, review finding M-1): creating a
login-capable superuser with ``admin`` is worse than an aborted ``migrate``,
because the deployment then looks healthy while the most privileged account in
it is guessable. That case raises ``ImproperlyConfigured`` before any row is
written. The gate only looks at a password this run would actually write, so a
leftover trivial value in the environment of an already-bootstrapped deployment
stays a no-op (and is reported as ``reqogniloom.W012`` by the startup checks).
"""
from __future__ import annotations

import logging
import os

from django.core.exceptions import ImproperlyConfigured

from application.attribute_bootstrap import (
    bootstrap_attribute_definitions_for_tenant,
)
from application.llm_settings_bootstrap import (
    report_env_override,
    seed_default_llm_settings,
)
from application.workspace_provisioning import (
    provision_workspace_defaults_scoped,
)
from auth_tenancy.provisioning import (
    DEFAULT_ADMIN_EMAIL,
    DEFAULT_ADMIN_USERNAME,
    ProvisioningError,
    provision_admin,
)
from auth_tenancy.services.bootstrap_password import (
    bootstrap_password_rejection_reason,
)
from persistence.models import User
from presets.models import WorkspacePresetConfig

logger = logging.getLogger("reqogniloom")

# Fallback tier for the base workspace's Requirement workflow if — for any
# reason — the WorkspacePresetConfig cannot be read. provision_admin creates the
# base workspace as "extended", so this matches the expected default.
_DEFAULT_WORKSPACE_TIER = "extended"


def run_self_init() -> None:
    """Provision admin + base-workspace defaults on a fresh database (REQ-188).

    Idempotent. Safe to call on every ``migrate``; only a genuinely fresh
    database (no admin user) performs creating work, and even then repeated runs
    converge to the same state.
    """
    username = os.environ.get("SYSTEM_ADMIN_USERNAME", DEFAULT_ADMIN_USERNAME)
    email = os.environ.get("SYSTEM_ADMIN_EMAIL", DEFAULT_ADMIN_EMAIL)
    # No default: an unset password is only tolerated once the admin exists.
    password = os.environ.get("SYSTEM_ADMIN_PASSWORD")

    admin_exists = User.objects.filter(username=username).exists()
    if not admin_exists and not password:
        # Fresh database but no password to create the admin with. Do NOT raise:
        # this runs inside post_migrate and must not abort the migrate step.
        logger.error(
            "Self-init skipped: SYSTEM_ADMIN_PASSWORD is not set and no admin "
            "user '%s' exists yet. Set SYSTEM_ADMIN_PASSWORD and restart to "
            "provision the admin account and base workspace (REQ-188).",
            username,
        )
        return

    if password and not admin_exists:
        # A trivial password is the one case that must NOT be a silent skip: the
        # account being created is the deployment's most privileged one. Raising
        # here aborts `migrate` (loudly, in the one-shot migrate service) before
        # a guessable superuser exists. Only a password this run would actually
        # write is inspected — see the module docstring.
        reason = bootstrap_password_rejection_reason(password)
        if reason is not None:
            raise ImproperlyConfigured(
                f"SYSTEM_ADMIN_PASSWORD {reason}. Self-init refuses to provision "
                "the admin account with a trivial password (REQ-188, plan P1.1). "
                "Set a strong value in the environment and re-run `migrate`; "
                "`bash scripts/setup.sh` generates one."
            )

    try:
        result = provision_admin(
            username=username,
            email=email,
            password=password,
            reset_password=False,
        )
    except ProvisioningError as exc:  # defensive: race between check + write
        logger.error("Self-init admin provisioning failed: %s", exc)
        return

    requirement_preset = _resolve_workspace_tier(result.workspace.id)

    # Seed the base workspace's default workflows + permission defaults so a
    # fresh instance is workflow-complete without any manual command. This is the
    # gap the old bootstrap service left open: provision_admin creates the
    # workspace but never seeded its workflows.
    provision_workspace_defaults_scoped(
        workspace_id=result.workspace.id,
        tenant_id=result.tenant.id,
        requirement_preset=requirement_preset,
    )

    _bootstrap_attribute_definitions(result.tenant.id)

    _bootstrap_reaction_rules(result.tenant.id)

    _bootstrap_llm_settings(result.tenant.id)

    if result.user_created:
        logger.info(
            "Self-init: provisioned admin '%s', base workspace and default "
            "workflow/permission definitions (REQ-188).",
            username,
        )
    else:
        logger.info(
            "Self-init: admin '%s' already present; ensured base workspace "
            "workflow/permission definitions (REQ-188).",
            username,
        )


def _bootstrap_attribute_definitions(tenant_id) -> None:
    """Seed the tenant's GlobalAttributeDefinition rows (idempotent).

    ``attribute_definitions.migrations.0003_migrate_legacy_field_config`` seeds
    every tenant that exists *while migrations run*. On a fresh database there
    are none yet — the tenant is created moments later by ``provision_admin``
    above, in this same ``post_migrate`` pass — so without this call the tenant
    ends up with zero global definitions and every artifact form renders
    "No global attribute definition for '<type>/<preset>'" instead of its
    fields. Existing databases are unaffected: the command only creates rows
    that are missing.

    Delegates to the shared :mod:`.attribute_bootstrap` helper so ``seed_demo``
    bootstraps exactly the same rows. Failures are logged, never raised: this
    runs inside ``post_migrate``, where an exception would abort the whole
    ``migrate`` step.
    """
    try:
        bootstrap_attribute_definitions_for_tenant(tenant_id)
    except Exception as exc:  # noqa: BLE001 — must not abort migrate
        logger.error(
            "Self-init: attribute-definition bootstrap failed for tenant %s: %s. "
            "Run 'manage.py bootstrap_attribute_definitions' manually.",
            tenant_id,
            exc,
        )


def _bootstrap_reaction_rules(tenant_id) -> None:
    """Seed the shipped tenant-wide ``risk_severity`` rule (SPEC-reaction-rules 7.4).

    Idempotent and never overwriting an admin-edited rule. The data migration
    ``persistence.0174`` seeds the tenants that exist while migrations run; this
    covers a tenant created later (``provision_admin`` above runs in the same
    ``post_migrate`` pass on a fresh database).

    Failures are logged, never raised: this runs inside ``post_migrate``, where
    an exception would abort the whole ``migrate`` step.
    """
    try:
        from application.reaction_rules.severity import seed_risk_severity_rule

        seed_risk_severity_rule(tenant_id)
    except Exception as exc:  # noqa: BLE001 — must not abort migrate
        logger.error(
            "Self-init: reaction-rule bootstrap failed for tenant %s: %s. "
            "The severity rule can be re-seeded by re-running the data "
            "migration.",
            tenant_id,
            exc,
        )


def _bootstrap_llm_settings(tenant_id) -> None:
    """Seed and audit the tenant's LLM configuration (issue #276).

    Two steps, both best-effort (this runs inside ``post_migrate``, where an
    exception would abort the whole ``migrate`` step):

    1. Create the default ``LlmSettings`` row — only when the tenant has none
       *and* no LLM_* environment variable is set. This is what keeps a fresh
       install usable without recreating the 0026 defect (a machine-written row
       silently overriding ``.env``).
    2. Log, at WARNING, every field in which an existing row overrides a
       different value from the environment. The one-shot ``migrate`` container
       is the deploy-time place where that must be visible; the REST settings
       response and the admin health check carry the same data for later.

    Failures are logged, never raised: the deployment must not lose its schema
    because an optional LLM convenience step failed.
    """
    try:
        seed_default_llm_settings(tenant_id)
        report_env_override(tenant_id)
    except Exception as exc:  # noqa: BLE001 — must not abort migrate
        logger.error(
            "Self-init: LLM settings bootstrap failed for tenant %s: %s. "
            "LLM configuration still resolves from the environment and from "
            "any stored row; only the default-row seed / override report was "
            "skipped (#276).",
            tenant_id,
            exc,
        )


def _resolve_workspace_tier(workspace_id) -> str:
    """Return the active preset tier of the base workspace for its Requirement
    workflow, falling back to ``extended`` if the config row is missing."""
    config = WorkspacePresetConfig.unscoped.filter(
        workspace_id=workspace_id
    ).first()
    if config and config.active_tier:
        return config.active_tier
    return _DEFAULT_WORKSPACE_TIER


__all__ = ["run_self_init"]
