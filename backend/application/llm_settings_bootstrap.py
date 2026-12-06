"""Issue #276 — the guarded, first-run ``LlmSettings`` seed.

A fresh deployment needs a usable LLM configuration row: the admin page has
something concrete to edit and the effective provider is explicit rather than
"whatever the empty environment resolves to". The original mechanism (a data
step inside migration 0026) was the defect: it created the row unconditionally
*and* ``llm_adapter.providers._apply_db_settings`` lets a stored row override
``LLM_PROVIDER`` — so every deployment was pinned to ``mock`` and the ``.env``
configuration was ignored without a single warning.

The seed therefore moved out of the migrations and became conditional. It runs
from the ``post_migrate`` self-init (``application.self_init``, one process per
deploy) and creates a row **only** when both hold:

1. the tenant has no ``LlmSettings`` row at all, and
2. no LLM-related environment variable is set (``LLM_PROVIDER``,
   ``LLM_API_KEY``, ``LLM_MODEL_NAME``/``LLM_MODEL``,
   ``LLM_API_BASE_URL``/``LLM_BASE_URL``).

An existing row is never touched — not even when the environment disagrees with
it. That disagreement is *reported* instead (:func:`report_env_override`, wired
into the same self-init), because a silent override was the whole complaint.

The seeded row carries ``is_operator_configured=False``: it only fills gaps the
environment leaves, so setting ``LLM_PROVIDER`` and restarting still takes effect
without a database change. The first save through the REST API flips the flag
(``SettingsService.update_llm_settings``), after which the row is authoritative
in the historical sense.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from llm_adapter.config_precedence import (
    describe_mismatches,
    env_override_mismatches,
    env_values,
    has_operator_env_config,
)

logger = logging.getLogger("reqogniloom")


@contextmanager
def _tenant_scope(tenant_id: UUID | str) -> Iterator[None]:
    """Activate *tenant_id* for tenant-scoped managers, then restore.

    ``post_migrate`` runs without a request, so no tenant context is active.
    ``LlmSettings`` is a ``TenantScopedModel`` *and* the table is FORCE ROW LEVEL
    SECURITY: without the context both the ORM filter and the RLS policy would
    match nothing, and the seed would appear to work while writing no row.
    """
    from persistence.tenancy import TenantContext

    had_tenant = TenantContext.is_set()
    previous = TenantContext.get_tenant() if had_tenant else None
    TenantContext.set_tenant(tenant_id)
    try:
        yield
    finally:
        if previous is None:
            TenantContext.clear_tenant()
        else:
            TenantContext.set_tenant(previous)


def seed_default_llm_settings(tenant_id: UUID | str) -> bool:
    """Create the tenant's default ``LlmSettings`` row if nothing is configured.

    Idempotent and create-only. Never overwrites, never updates.

    Args:
        tenant_id: Tenant that was just provisioned by the self-init.

    Returns:
        ``True`` when a row was created, ``False`` when the seed was skipped
        (operator environment present, or a row already exists).
    """
    if has_operator_env_config():
        logger.info(
            "LLM settings seed skipped for tenant %s: operator environment "
            "configuration present (%s); the environment stays authoritative "
            "for a fresh install (#276).",
            tenant_id,
            ", ".join(
                sorted(entry["env_var"] for entry in env_values().values())
            ),
        )
        return False

    from persistence.models import LlmSettings

    with _tenant_scope(tenant_id):
        if LlmSettings.objects.filter(tenant_id=tenant_id).exists():
            # Never overwrite an existing row — an admin (or an earlier seed)
            # already owns this configuration.
            return False
        LlmSettings.objects.create(
            tenant_id=tenant_id,
            provider="mock",
            is_operator_configured=False,
        )

    logger.info(
        "Seeded the default LLM settings row (provider=mock, "
        "is_operator_configured=False) for tenant %s: no LLM_* environment "
        "configuration was present (#276).",
        tenant_id,
    )
    return True


def report_env_override(tenant_id: UUID | str) -> list[dict[str, str]]:
    """Report (and log) fields where the stored row overrides the environment.

    Runs once per deploy from the self-init, which is where an operator reads
    the logs before the backend starts serving traffic. The in-process
    equivalent (once per process, on first resolution) lives in
    ``llm_adapter.providers._apply_db_settings``; the REST settings response and
    the admin health check expose the same data. All three share
    :func:`llm_adapter.config_precedence.env_override_mismatches`, so the
    message cannot drift from what the adapter actually does.

    Args:
        tenant_id: Tenant whose stored configuration is compared.

    Returns:
        The mismatch list (see :func:`env_override_mismatches`); empty when the
        environment sets nothing, the tenant has no row, the row is the
        non-authoritative seed, or both layers agree.
    """
    from llm_adapter.providers import resolve_env_provider_config
    from persistence.models import LlmSettings

    with _tenant_scope(tenant_id):
        row = LlmSettings.objects.filter(tenant_id=tenant_id).first()

    if row is None:
        return []

    mismatches = env_override_mismatches(resolve_env_provider_config(), row)
    if mismatches:
        logger.warning(
            "LLM settings for tenant %s: the stored database row overrides the "
            "environment configuration (%s). The database wins — update it via "
            "PUT/PATCH /api/v1/llm-settings/, or delete the row so the "
            "environment applies again. Both values are shown above; see "
            "issue #276.",
            tenant_id,
            describe_mismatches(mismatches),
        )
    else:
        logger.info(
            "LLM settings for tenant %s: stored row agrees with the environment "
            "(source=database).",
            tenant_id,
        )
    return mismatches


__all__ = ["report_env_override", "seed_default_llm_settings"]
