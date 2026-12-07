"""Issue #276 — one source of truth for the LLM configuration precedence.

Two independent defects made ``.env``/docker-compose LLM configuration silently
ineffective (issue #276, re-reported 2026-12-04). This module is the single place
that names the rules so the adapter, the REST surface, the bootstrap seed and the
health checks cannot drift apart again:

**Naming.** ``deploy/docker-compose.yml`` and ``.env.example`` pass
``LLM_MODEL`` / ``LLM_BASE_URL`` to the backend, while the adapter historically
read only ``LLM_MODEL_NAME`` / ``LLM_API_BASE_URL``. Both spellings are therefore
accepted, and the historical long name wins when both are set — that keeps every
deployment which already uses it working. A *present but blank* value (which is
exactly what ``.env.example`` ships) never shadows the alias.

**Precedence.** A stored :class:`~persistence.models.LlmSettings` row overrides
the environment — but only when a human saved it. Rows created by the bootstrap
seed are marked ``is_operator_configured=False`` and only fill gaps the
environment leaves, so a fresh install that configures ``LLM_PROVIDER`` is not
pinned to the seeded ``mock`` row.

**Visibility.** :func:`env_override_mismatches` names every field where a stored
row replaces a *different* value the operator asked for, so the adapter can log
it, the REST settings endpoint can return it and the admin health check can show
it. Nothing here ever returns a secret: the ``api_key`` comparison is reported as
``"set"``/``"unset"`` only.

Resolution order per field (highest wins):

======================================  =================================
field                                   sources, highest first
======================================  =================================
``provider``                            operator row → ``LLM_PROVIDER``
                                        → seeded row (``mock``)
``model_name``                          operator row → ``LLM_MODEL_NAME``
                                        → ``LLM_MODEL`` → seeded row
``base_url``                            operator row → ``LLM_API_BASE_URL``
                                        → ``LLM_BASE_URL`` → seeded row
``api_key``                             operator row → ``LLM_API_KEY``
======================================  =================================

A seeded row's own values are the credential-free defaults (``provider="mock"``,
empty model/base URL/key), so in practice only its provider is a fallback.
"""
from __future__ import annotations

import os
from typing import Any

#: Environment variables that configure the LLM adapter, per field, in
#: precedence order. The historical long spellings come first (backward
#: compatible) and the compose spellings are their aliases (issue #276).
ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "provider": ("LLM_PROVIDER",),
    "api_key": ("LLM_API_KEY",),
    "model_name": ("LLM_MODEL_NAME", "LLM_MODEL"),
    "base_url": ("LLM_API_BASE_URL", "LLM_BASE_URL"),
}

#: ``LlmSettings`` row values come from an explicit admin save.
CONFIG_SOURCE_DATABASE = "database"
#: No row exists; the environment (and the model/provider defaults) apply.
CONFIG_SOURCE_ENVIRONMENT = "environment"
#: The row was created by the bootstrap seed and only fills env gaps.
CONFIG_SOURCE_SEED_DEFAULT = "seed_default"

#: Fields whose *value* must never be echoed back (only its presence).
SECRET_FIELDS = frozenset({"api_key"})

#: ``ProviderConfig`` attribute -> (report name, ``LlmSettings`` attribute).
_FIELD_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("provider", "provider_name", "provider"),
    ("model_name", "model_name", "model_name"),
    ("base_url", "api_base_url", "base_url"),
    ("api_key", "api_key", "api_key"),
)


def _clean(value: Any) -> str:
    """Return *value* as a stripped string (``None`` becomes ``""``)."""
    if value is None:
        return ""
    return str(value).strip()


def env_values() -> dict[str, dict[str, str]]:
    """Return the operator's LLM environment configuration.

    Only *non-blank* variables count — ``.env.example`` ships ``LLM_MODEL=``
    and ``LLM_BASE_URL=`` present but empty, and an empty value must be
    indistinguishable from "not set" here.

    Returns:
        ``{field: {"env_var": <name that supplied the value>, "value": <value>}}``
        for every field the deployment sets. Empty when nothing is set.
    """
    configured: dict[str, dict[str, str]] = {}
    for field, names in ENV_ALIASES.items():
        for name in names:
            value = _clean(os.environ.get(name))
            if value:
                configured[field] = {"env_var": name, "value": value}
                break
    return configured


def operator_env_values() -> dict[str, dict[str, str]]:
    """Return the environment configuration that expresses operator *intent*.

    Same as :func:`env_values`, with one deliberate exception: a bare
    ``LLM_PROVIDER=mock`` and nothing else. ``deploy/docker-compose.yml``
    injects ``LLM_PROVIDER: ${LLM_PROVIDER:-mock}``, so inside every container
    that variable is present even when the operator configured nothing — it is
    the shipped default, not a decision, and it resolves to exactly the provider
    the bootstrap seed writes. Treating it as configuration would make the seed
    dead code in the only shipped deployment form (and would make every install
    report "``LLM_PROVIDER='mock'`` overridden" as soon as an admin saves a real
    provider).

    Returns:
        The configured fields, or ``{}`` for the shipped default.
    """
    values = env_values()
    if set(values) == {"provider"}:
        if values["provider"]["value"].lower() == "mock":
            return {}
    return values


def has_operator_env_config() -> bool:
    """Return whether the environment expresses operator LLM configuration.

    See :func:`operator_env_values` — the bare ``LLM_PROVIDER=mock`` default
    does not count. This is the gate for the bootstrap seed: only a genuinely
    unconfigured deployment gets the seeded row.
    """
    return bool(operator_env_values())


def is_operator_configured(row: Any) -> bool:
    """Return whether *row* is an explicit admin configuration.

    ``None`` (no row) is *not* a configuration. A row created before the flag
    existed, or by any path other than the bootstrap seed, counts as
    configuration: the model default is ``True`` and only the seed opts out, so
    an unknown/missing attribute must fail towards "authoritative" — the pre-fix
    behaviour — rather than silently demoting a real row.
    """
    return row is not None and bool(
        getattr(row, "is_operator_configured", True)
    )


def config_source(obj: Any) -> str:
    """Return which layer currently supplies the LLM configuration.

    Args:
        obj: A persisted :class:`~persistence.models.LlmSettings` row, an
            unsaved instance synthesised from the environment, or ``None``.

    Returns:
        One of :data:`CONFIG_SOURCE_DATABASE`, :data:`CONFIG_SOURCE_SEED_DEFAULT`
        or :data:`CONFIG_SOURCE_ENVIRONMENT`. A caller that synthesises an
        environment view of a *seeded* row tags it with
        ``config_source_label`` so the distinction survives the synthesis.
    """
    label = getattr(obj, "config_source_label", None)
    if label in (
        CONFIG_SOURCE_DATABASE,
        CONFIG_SOURCE_ENVIRONMENT,
        CONFIG_SOURCE_SEED_DEFAULT,
    ):
        return str(label)
    if obj is None or getattr(obj, "pk", None) is None:
        return CONFIG_SOURCE_ENVIRONMENT
    if is_operator_configured(obj):
        return CONFIG_SOURCE_DATABASE
    return CONFIG_SOURCE_SEED_DEFAULT


def _normalise(field: str, value: Any) -> str:
    """Normalise a value for comparison (case, trailing slashes)."""
    cleaned = _clean(value)
    if field == "provider":
        return cleaned.lower()
    if field == "base_url":
        return cleaned.rstrip("/")
    return cleaned


def env_override_mismatches(
    env_cfg: Any, row: Any
) -> list[dict[str, str]]:
    """Return every field where a stored row overrides a different env value.

    This is the *signal* half of issue #276: the stored row is allowed to win,
    but the operator must be able to see that their ``.env`` is not in effect,
    with both values. Before this, ``LLM_MODEL`` in ``.env`` was silently
    ignored and the only symptom was a provider-side HTTP 400.

    Args:
        env_cfg: A :class:`~llm_adapter.providers.ProviderConfig` built from the
            environment only (no DB overlay).
        row: The persisted ``LlmSettings`` row that takes precedence.

    Returns:
        One entry per overridden field, each
        ``{"field", "env_var", "env_value", "database_value"}``. Secrets are
        reported as ``"set"``/``"unset"`` only. Empty when the row is not an
        operator configuration, when the environment sets nothing, or when both
        layers agree.
    """
    if not is_operator_configured(row):
        return []

    configured = operator_env_values()
    mismatches: list[dict[str, str]] = []
    for field, cfg_attr, row_attr in _FIELD_PAIRS:
        env_entry = configured.get(field)
        if env_entry is None:
            continue
        env_value = env_entry["value"]
        db_value = _clean(getattr(row, row_attr, ""))
        if not db_value:
            # An empty stored value does not override anything: the adapter
            # keeps the env value (see ``_apply_db_settings``).
            continue
        if _normalise(field, env_value) == _normalise(field, db_value):
            continue

        if field in SECRET_FIELDS:
            env_report = db_report = "set"
        else:
            env_report, db_report = env_value, db_value
        mismatches.append(
            {
                "field": field,
                "env_var": env_entry["env_var"],
                "env_value": env_report,
                "database_value": db_report,
            }
        )
    return mismatches


def describe_mismatch(mismatch: dict[str, str]) -> str:
    """Render one :func:`env_override_mismatches` entry for a log line."""
    return (
        f"{mismatch['field']}: {mismatch['env_var']}="
        f"{mismatch['env_value']!r} is overridden by the stored value "
        f"{mismatch['database_value']!r}"
    )


def describe_mismatches(mismatches: list[dict[str, str]]) -> str:
    """Render a mismatch list as one semicolon-separated sentence."""
    return "; ".join(describe_mismatch(entry) for entry in mismatches)


__all__ = [
    "CONFIG_SOURCE_DATABASE",
    "CONFIG_SOURCE_ENVIRONMENT",
    "CONFIG_SOURCE_SEED_DEFAULT",
    "ENV_ALIASES",
    "SECRET_FIELDS",
    "config_source",
    "describe_mismatch",
    "describe_mismatches",
    "env_override_mismatches",
    "env_values",
    "has_operator_env_config",
    "is_operator_configured",
    "operator_env_values",
]
