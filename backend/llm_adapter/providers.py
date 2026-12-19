"""
COMP-LA-002 ProviderRegistry — Provider implementations and plugin registry.

Leaf node: ARCH-L1-009 / LlmAdapterSystem / COMP-LA-002
REQ-IDs: REQ-L2-LA-001, REQ-L2-LA-005, REQ-L2-LA-007,
         REQ-L3-LA002-001, REQ-L3-LA002-002, REQ-L3-LA002-003

Architecture:
    docs/se/L1/Gesamtsystem/L2/LlmAdapterSystem/Components/
    COMP-LA-002_ProviderRegistry/L3_COMP-LA-002_ProviderRegistry_Architecture.md

Interface contract (IF-LA-INT-002):
    CapabilityRouter calls get_provider() -> LlmCapabilityInterface.

Provider isolation:
    Each provider class makes HTTP calls only when its methods are invoked.
    Provider SDK libraries (anthropic, openai, etc.) are imported lazily so that
    the module is importable without them installed. MockLlmProvider is always
    available and requires no external SDK.

Note on ResilienceOrchestrator (IF-L1-050, ADR-LA-04, REQ-082):
    Provider classes own their HTTP transport, but every outbound HTTP/SDK
    call is wrapped by ``llm_adapter.resilient_transport.resilient_call``:
    3 retries with exponential backoff (1s/2s/4s) on transient failures
    (connection errors, timeouts, 5xx, 429), no retry on permanent 4xx
    failures, and one circuit breaker per provider class. The interface
    contracts defined here are unchanged.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from llm_adapter.config_precedence import (
    describe_mismatches,
    env_override_mismatches,
    env_values,
    is_operator_configured,
)
from llm_adapter.errors import (
    LLM_CAPABILITY_DISABLED,
    LLM_NOT_CONFIGURED,
    LlmCapabilityDisabledError,
    LlmNotConfiguredError,
)
from llm_adapter.interface import (
    LlmCapabilityInterface,
    LlmConsistencyResult,
    LlmDecompositionResult,
    LlmResult,
)
from llm_adapter.json_output import (
    JsonOutputError,
    decode_json_value,
    extract_json_block,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Error codes (shared across modules)
#
# ``LLM_NOT_CONFIGURED`` / ``LLM_CAPABILITY_DISABLED`` and their typed
# exceptions live in ``llm_adapter.errors`` so ``application`` (layer 2) and
# ``mcp_server`` (layer 3) can import the ONE definition without importing this
# provider module (#2320). They are imported at the top of this module and
# re-exported through ``__all__`` below, so every existing
# ``from llm_adapter.providers import LlmNotConfiguredError`` keeps working.
# ---------------------------------------------------------------------------

LLM_PROVIDER_UNKNOWN = "LLM_PROVIDER_UNKNOWN"
LLM_PROVIDER_ERROR = "LLM_PROVIDER_ERROR"


# ---------------------------------------------------------------------------
# Provider configuration dataclass
# ---------------------------------------------------------------------------


@dataclass
class ProviderConfig:
    """Runtime configuration resolved from environment variables.

    Attributes:
        provider_name: Selected provider key (e.g. "anthropic").
        timeout: HTTP request timeout in seconds (REQ-L3-LA002-002). The
            30 s default is a FLOOR, not the request budget: a caller that
            resolves a larger budget (llm_adapter.timeouts, T2/T3 of
            docs/AI-TIMEOUT-BUDGET.md) passes it per call and it replaces
            this default for that call (see ``_effective_timeout``).
        api_key: Provider API key read from environment.
        api_base_url: Optional base URL override (Ollama, Azure).
        azure_deployment: Azure-specific deployment name.
        azure_api_version: Azure-specific API version string.
        mock_delay: Simulated latency for MockLlmProvider (seconds).
        mock_error_rate: Fraction [0.0–1.0] of calls that should raise an error.
        opencode_session: Session identifier sent as the ``x-opencode-session``
            header by the OpenCode Go provider (RFC #1002 F12); ``None``/empty
            means the header is omitted.
    """

    provider_name: str
    timeout: int = 30
    api_key: str = ""
    api_base_url: str | None = None
    model_name: str = ""
    azure_deployment: str | None = None
    azure_api_version: str | None = None
    mock_delay: float = 0.0
    mock_error_rate: float = 0.0
    opencode_session: str | None = None


def _env_int(name: str, default: int) -> int:
    """Read an integer environment variable without raising (INT-02).

    A malformed ``LLM_TIMEOUT`` (or any other numeric env var) used to raise
    ``ValueError`` from ``int(...)`` while resolving the provider config — so
    every LLM call failed with a raw parser error instead of starting with a
    controlled default. Missing/blank values and unparsable values both fall
    back to *default*; the latter is logged at WARNING so the misconfiguration
    stays observable.

    Args:
        name: Environment variable name.
        default: Value returned when unset, blank or unparsable.

    Returns:
        The parsed integer, or *default*.
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Invalid integer for %s=%r; using default %s", name, raw, default
        )
        return default


def _env_float(name: str, default: float) -> float:
    """Read a float environment variable without raising (INT-02).

    Mirrors :func:`_env_int`: ``MOCK_LLM_DELAY`` / ``MOCK_LLM_ERROR_RATE`` used
    to raise ``ValueError`` on a malformed value, turning a typo into an error
    on every provider resolution. Unparsable values fall back to *default*
    with a WARNING.

    Args:
        name: Environment variable name.
        default: Value returned when unset, blank or unparsable.

    Returns:
        The parsed float, or *default*.
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Invalid float for %s=%r; using default %s", name, raw, default
        )
        return default


def _read_env_config() -> ProviderConfig:
    """Read ProviderConfig purely from environment variables.

    Two spellings are accepted for the model and the base URL (issue #276):
    ``docker-compose.yml`` and ``.env.example`` pass ``LLM_MODEL`` /
    ``LLM_BASE_URL`` through to the backend, while this function historically
    read only ``LLM_MODEL_NAME`` / ``LLM_API_BASE_URL`` — so every model and
    base-URL value a deployment configured was silently dropped. The alias table
    now lives in :mod:`llm_adapter.config_precedence` and keeps the historical
    names first, so environments that already set them are unaffected.

    Blank values fall through to the alias (``.env.example`` ships these
    variables *present but empty*); :func:`~llm_adapter.config_precedence.
    env_values` implements that rule once, for this reader and every surface
    that explains it.

    Returns:
        Populated ProviderConfig instance.
    """
    # Single source of truth for the spellings and their precedence (issue
    # #276): ``llm_adapter.config_precedence.ENV_ALIASES`` is the same table the
    # bootstrap seed, the REST diagnostics and the health check read, so the
    # adapter cannot drift from the surfaces that explain it.
    values = env_values()
    return ProviderConfig(
        provider_name=values.get("provider", {}).get("value", ""),
        # 30 s is the floor of the request budget (T1 in
        # docs/AI-TIMEOUT-BUDGET.md): a per-call timeout resolved from
        # llm_adapter.timeouts is passed through by the caller and wins when
        # it is larger. Do not raise this as a way to grant long AI calls more
        # time -- that is LLM_SYNC_TIMEOUT / LLM_LONG_RUNNING_TIMEOUT.
        timeout=_env_int("LLM_TIMEOUT", 30),
        api_key=values.get("api_key", {}).get("value", ""),
        api_base_url=values.get("base_url", {}).get("value") or None,
        model_name=values.get("model_name", {}).get("value", ""),
        azure_deployment=os.environ.get("AZURE_OPENAI_DEPLOYMENT") or None,
        azure_api_version=os.environ.get("AZURE_OPENAI_API_VERSION") or None,
        mock_delay=_env_float("MOCK_LLM_DELAY", 0.0),
        mock_error_rate=_env_float("MOCK_LLM_ERROR_RATE", 0.0),
        opencode_session=os.environ.get("LLM_OPENCODE_SESSION") or None,
    )


def resolve_env_provider_config() -> ProviderConfig:
    """Return the environment-only provider configuration (no DB overlay).

    Public counterpart of :func:`_read_env_config` for callers that must show
    or compare what the *deployment* asked for: the REST settings serializer,
    the admin health check and the bootstrap warning (issue #276). It never
    reads a tenant-scoped row, so it is safe without a tenant context.

    Returns:
        The :class:`ProviderConfig` built from environment variables only.
    """
    return _read_env_config()


#: Deduplicates the #276 "stored row overrides the environment" warning.
#: ``_apply_db_settings`` runs on every LLM call, so the log line must fire
#: once per (tenant, overridden field/values) per process, not per request.
_ENV_OVERRIDE_WARNED: set[tuple[str, ...]] = set()
_ENV_OVERRIDE_WARNED_LOCK = threading.Lock()
_ENV_OVERRIDE_WARNED_MAX = 256


def _warn_once_env_overridden(
    tenant_id: Any, mismatches: list[dict[str, str]]
) -> None:
    """Log a #276 override warning once per process for the same mismatch set.

    The stored row is allowed to win — that part is a documented feature. What
    must not happen again is that it wins *silently*: the 2026-12-04 recurrence
    was a model that only surfaced as a provider-side ``HTTP 400``.

    Args:
        tenant_id: The active tenant (for the log line and the dedup key).
        mismatches: Output of
            :func:`~llm_adapter.config_precedence.env_override_mismatches`.
    """
    if not mismatches:
        return
    signature = (str(tenant_id),) + tuple(
        sorted(
            f"{entry['field']}={entry['env_value']}->{entry['database_value']}"
            for entry in mismatches
        )
    )
    with _ENV_OVERRIDE_WARNED_LOCK:
        if signature in _ENV_OVERRIDE_WARNED:
            return
        if len(_ENV_OVERRIDE_WARNED) >= _ENV_OVERRIDE_WARNED_MAX:
            _ENV_OVERRIDE_WARNED.clear()
        _ENV_OVERRIDE_WARNED.add(signature)
    logger.warning(
        "LLM settings: the stored LlmSettings row for tenant %s overrides the "
        "environment configuration (%s). The database is authoritative by "
        "design; update it via PUT/PATCH /api/v1/llm-settings/ (or delete the "
        "row to follow .env again). See issue #276.",
        tenant_id,
        describe_mismatches(mismatches),
    )


def _apply_db_settings(cfg: ProviderConfig) -> ProviderConfig:
    """Overlay persisted LlmSettings (REQ-L2-LLM-001) onto an env-based config.

    Behaviour:
      - Without an active tenant context the lookup is skipped *quietly*
        (#1190): the tenant-scoped ``LlmSettings`` query cannot be issued
        without a tenant, and startup / Celery-bootstrap / management-command /
        plain unit-test paths legitimately run without one. Returning the
        untouched env config here is the normal fallback, not a failure, so no
        WARNING or traceback is emitted.
      - With an active tenant context, a row an operator saved
        (``is_operator_configured=True``, the model default) wins: its
        ``provider`` overrides the environment, and ``api_key`` / ``base_url``
        / ``model_name`` override the env value only when the stored value is
        non-empty.
      - A **bootstrap-seeded** row (``is_operator_configured=False``, created by
        :func:`application.llm_settings_bootstrap.seed_default_llm_settings`)
        is the other way round: it only fills what the environment leaves empty,
        so a fresh install can still be reconfigured from ``.env`` without
        deleting the row (issue #276, re-reported 2026-12-04).
      - Whenever a stored row overrides a *different* value the environment
        asks for, that is logged once per process at WARNING with both values —
        the silent override was the actual defect, and the same computation
        backs the REST/health surfaces (issue #276).
      - A missing row (no settings saved yet) is a normal state and returns the
        env config silently.
      - With an active tenant context, any *real* failure (DB unavailable, RLS
        rejection) is still non-fatal — the untouched env config is returned so
        a broken settings layer never takes LLM calls down — but is logged at
        WARNING (INT-02), because silently falling back to the environment made
        a real DB/RLS outage indistinguishable from "not configured".

    .. important:: The full ``provider`` precedence above is only sound because
       an *authoritative* row exists if and only if somebody deliberately
       configured it (issue #276). ``is_operator_configured`` makes that
       explicit: it defaults to ``True`` (every historical row, every REST/MCP
       write) and is set to ``False`` only by the bootstrap seed. A row created
       implicitly would otherwise pin the provider forever and make every later
       ``LLM_PROVIDER`` change a silent no-op — the deployment would keep
       returning mock placeholders with no error anywhere.
    """
    try:
        from persistence.tenancy import TenantContext

        # #1190: the LlmSettings lookup is tenant-scoped. Without an active
        # tenant context ``LlmSettings.objects.first()`` raises
        # TenantContextNotSetError before any SQL is issued. That used to be
        # swallowed and re-logged as an alarming WARNING + traceback on *every*
        # LLM call in startup/Celery/management/test paths, even though "no
        # tenant context" is a perfectly normal state there. Skip the lookup
        # quietly and let the environment configuration — already read into
        # ``cfg`` — stand; provider selection is never degraded by this branch.
        if not TenantContext.is_set():
            return cfg

        from persistence.models import LlmSettings

        row = LlmSettings.objects.first()
        if row is None:
            return cfg

        if not is_operator_configured(row):
            # Bootstrap seed: fill the gaps the environment left, never
            # override it. The seeded row carries the credential-free defaults
            # (provider="mock", empty key/base URL/model), so in practice this
            # only supplies the mock provider on a truly unconfigured install.
            cfg.provider_name = cfg.provider_name or row.provider
            if not cfg.api_key:
                cfg.api_key = row.api_key
            if not (cfg.api_base_url or "").strip() and row.base_url:
                cfg.api_base_url = row.base_url
            if not cfg.model_name:
                cfg.model_name = row.model_name
            return cfg

        # #276: the row wins, but an override of a *different* env value must be
        # visible. Logged once per (tenant, field, values) per process — the
        # plain `_apply_db_settings` is on the hot path of every LLM call.
        _warn_once_env_overridden(
            TenantContext.get_tenant(), env_override_mismatches(cfg, row)
        )

        cfg.provider_name = row.provider or cfg.provider_name
        if row.api_key:
            cfg.api_key = row.api_key
        if row.base_url:
            cfg.api_base_url = row.base_url
        if row.model_name:
            cfg.model_name = row.model_name
        return cfg
    except Exception:  # noqa: BLE001 — settings are best-effort; env is the fallback.
        # INT-02: a DB/RLS failure must stay observable. At DEBUG the adapter
        # silently served mock/env configuration for a broken settings layer.
        logger.warning(
            "LlmSettings lookup failed; falling back to environment configuration.",
            exc_info=True,
        )
        return cfg


def _validate_provider_config_url(cfg: ProviderConfig) -> None:
    """Run the SSRF guard over the resolved ``api_base_url`` (AI-003).

    Config can come from three places — the process environment, a persisted
    ``LlmSettings`` row, or an explicit ``ProviderConfig`` handed to
    :func:`get_provider`. Only the persisted path used to call
    :func:`~llm_adapter.url_guard.validate_outbound_url` (in the settings
    serializer). Env and explicit-config sources therefore flowed straight into
    the provider HTTP clients (``requests.post`` / the SDKs), so a hostile or
    mistyped ``LLM_BASE_URL=http://169.254.169.254`` turned the adapter into an
    SSRF proxy. Validating the *resolved* config here covers every source in
    one place, before any provider is instantiated or any request issued.

    A blank URL is a no-op (the guard treats it as "no override"). The break-
    glass ``LLM_ALLOW_PRIVATE_BASE_URL`` / ``LLM_BASE_URL_ALLOWED_HOSTS``
    switches remain honoured by the guard, so self-hosted Ollama still works.
    DNS rebinding stays a documented residual risk — see ``url_guard.py``.
    """
    url = (cfg.api_base_url or "").strip()
    if not url:
        return
    # Lazy import: url_guard touches django.conf.settings at call time only,
    # and providers.py stays importable in non-Django contexts.
    from llm_adapter.url_guard import validate_outbound_url  # noqa: PLC0415

    validate_outbound_url(url)


def _read_config() -> ProviderConfig:
    """Resolve the effective ProviderConfig (DB settings over env fallback).

    REQ-L2-LLM-001: when a LlmSettings row exists for the active tenant its
    values are used; otherwise the configuration is read from environment
    variables (the pre-existing behaviour).
    """
    cfg = _apply_db_settings(_read_env_config())
    # AI-003: validate the *resolved* URL (env + DB + overlay) in one place so
    # no source can bypass the SSRF guard before a request is issued.
    _validate_provider_config_url(cfg)
    return cfg


def resolve_provider_config() -> ProviderConfig:
    """Return the effective provider configuration for the active context.

    REQ-083: public accessor so out-of-request callers (Celery workers) can
    resolve the per-tenant LLM configuration explicitly after restoring the
    tenant context. With an active tenant context the persisted
    :class:`~persistence.models.LlmSettings` row wins; without one the
    environment (global ``LLM_PROVIDER`` etc.) is the fallback.

    Returns:
        The effective :class:`ProviderConfig` (tenant settings overlaid on
        environment defaults).
    """
    return _read_config()


# ---------------------------------------------------------------------------
# Prompt content embedding helpers (REQ-046 / AI-004)
# ---------------------------------------------------------------------------
# Security: untrusted artifact/requirement text is separated from trusted
# instructions on two independent axes (AI-004):
#   1. a *random per-call* delimiter fence that is verified absent from the
#      data (a static ``###`` fence could be closed by attacker text), and
#   2. a role split — instructions travel in a trusted ``system`` message,
#      untrusted data only in the ``user`` message — wherever the provider API
#      supports roles (all six HTTP providers; the mock has no transport).

#: Kept for backward compatibility /-neutralisation only. ``###`` was the old
#: *static* fence; text containing it is neutralised so legacy data cannot
#: impersonate a fence. New fences are random — see :func:`_new_delimiter`.
# S14-A1: never let an SDK fall back to OPENAI_BASE_URL /
# ANTHROPIC_BASE_URL from the deployment env — those URLs bypass the
# central outbound-URL validator.
_DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_USER_CONTENT_DELIMITER = "###"
_FENCE_PREFIX = "REQLO-UNTRUSTED-"

#: Maximum number of characters of artifact/requirement content embedded into a
#: single prompt (REQ-046). Descriptions can be arbitrarily long free text;
#: without a bound a single oversized artifact would blow up prompt size,
#: token cost, and — for some providers — the request itself. Content beyond
#: the limit is truncated and marked with an ellipsis so the model (and any
#: human reviewing the prompt) can tell the text was cut short.
MAX_PROMPT_CONTENT_CHARS = 4000

_TRUNCATION_MARKER = "... [truncated]"


def truncate_prompt_content(
    text: str, limit: int = MAX_PROMPT_CONTENT_CHARS
) -> str:
    """Truncate *text* to *limit* characters, appending an ellipsis marker.

    Applied to every piece of user-controlled content embedded into a prompt
    (artifact descriptions, requirement text, architecture element
    descriptions, and — since AI-004 — artifact titles) so a single oversized
    field cannot dominate the prompt. Text that already fits within *limit* is
    returned unchanged.

    Args:
        text: The candidate text to bound.
        limit: Maximum number of characters to keep (default
            :data:`MAX_PROMPT_CONTENT_CHARS`).

    Returns:
        *text* unchanged, or its first *limit* characters followed by the
        truncation marker.
    """
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + _TRUNCATION_MARKER


def _new_delimiter(*data_blocks: str) -> str:
    """Return a random fence token guaranteed absent from *data_blocks*.

    An attacker cannot predict or embed the fence, so they cannot close it and
    promote their data into the instruction channel. Regenerating until the
    token is absent (rather than escaping only known lookalikes) makes the
    guarantee hold for *any* data, including text that happens to contain an
    older fence value.
    """
    while True:
        candidate = f"{_FENCE_PREFIX}{secrets.token_hex(16)}"
        if all(candidate not in block for block in data_blocks if block):
            return candidate


def _escape_delimiter(text: str, delimiter: str) -> str:
    """Neutralise fence lookalikes inside untrusted *text* (AI-004).

    Fullwidth characters replace the ASCII ``#``/token characters so the text
    still reads the same to a human but can never be parsed as a fence. The
    legacy static ``###`` fence is always neutralised; the current random
    *delimiter* is too (defence in depth — :func:`_new_delimiter` already makes
    its occurrence impossible).
    """
    escaped = text.replace(_USER_CONTENT_DELIMITER, "＃＃＃")
    return escaped.replace(delimiter, delimiter.replace("#", "＃"))


def _delimit_user_content(content: str, delimiter: str | None = None) -> str:
    """Wrap user-controlled *content* in a random delimiter fence (AI-004).

    When no *delimiter* is supplied a fresh one is generated that cannot occur
    inside *content*, so callers can never accidentally build a closable fence.
    """
    fence = delimiter or _new_delimiter(content)
    return f"{fence}\n{content}\n{fence}"


def _format_artifact_context(
    title: str | None, content: str | None
) -> str:
    """Render an artifact's title/content as raw, bounded prompt data (REQ-046).

    Returns the labelled text (``"Title: ...\nContent:\n..."``) WITHOUT a
    delimiter fence: :func:`build_prompt` applies one random fence per call and
    performs the role split. Both title and content are truncated to
    :data:`MAX_PROMPT_CONTENT_CHARS` (AI-004 — the title previously escaped the
    size bound entirely). Returns ``""`` when neither field is supplied.
    """
    parts: list[str] = []
    if title:
        parts.append(f"Title: {truncate_prompt_content(title)}")
    if content:
        parts.append(f"Content:\n{truncate_prompt_content(content)}")
    return "\n".join(parts)


def _format_artifacts_list(artifacts: list[dict] | None) -> str:
    """Render artifact summaries as raw, bounded prompt data (REQ-046).

    Each entry is a ``{"id", "title", "content"}`` dict. Titles and content are
    truncated; the whole block is later fenced and role-split by
    :func:`build_prompt`. Returns ``""`` for an empty/None list.
    """
    if not artifacts:
        return ""
    lines: list[str] = []
    for entry in artifacts:
        if not isinstance(entry, dict):
            continue
        identifier = entry.get("id", "")
        title = truncate_prompt_content(entry.get("title", "") or "")
        content = truncate_prompt_content(entry.get("content", "") or "")
        lines.append(f"- [{identifier}] {title}: {content}")
    return "\n".join(lines)


class PromptPayload(str):
    """A prompt string carrying a trusted ``system`` instruction (AI-004).

    Subclasses :class:`str` so every existing ``_chat(prompt)`` transport and
    test double that treats *prompt* as a plain string keeps working unchanged:
    the string value is the full, backward-compatible prompt (instructions +
    data). Real providers detect the type and emit a role-split request using
    :attr:`system` (trusted) and :attr:`user` (delimited, escaped, truncated
    untrusted data) instead of putting everything in one ``user`` message.
    """

    def __new__(
        cls,
        full: str,
        *,
        system: str,
        user: str,
        delimiter: str,
    ) -> "PromptPayload":
        obj = super().__new__(cls, full)
        obj.system = system
        obj.user = user
        obj.delimiter = delimiter
        return obj


def build_prompt(instructions: str, *data_blocks: str) -> PromptPayload:
    """Build a role-split prompt from trusted instructions + untrusted blocks.

    Every data block is truncated (by its producer), escaped, and fenced with
    one shared random delimiter that is guaranteed absent from all blocks. The
    instructions stay in the trusted ``system`` channel; only the fenced data
    reaches the ``user`` channel.

    Args:
        instructions: Trusted task/schema description for the model.
        *data_blocks: Untrusted text (artifact id, title, content, …).

    Returns:
        A :class:`PromptPayload` whose string value is the full backward-
        compatible prompt and whose ``system``/``user`` attributes carry the
        role-split channels.
    """
    blocks = [block for block in data_blocks if block]
    delimiter = _new_delimiter(*blocks)
    fenced = [
        _delimit_user_content(_escape_delimiter(block, delimiter), delimiter)
        for block in blocks
    ]
    user = "\n\n".join(fenced)
    full = f"{instructions}\n\n{user}" if user else instructions
    return PromptPayload(full, system=instructions, user=user, delimiter=delimiter)


def _validate_prompt(
    artifact_id: str, title: str | None, content: str | None
) -> PromptPayload:
    """Role-split prompt for artifact validation (AI-004)."""
    return build_prompt(
        "Validate the following artifact. "
        "Return JSON: {score, suggestions}. "
        "Return score as a decimal between 0.0 and 1.0.",
        f"Artifact id: {artifact_id}",
        _format_artifact_context(title, content),
    )


def _decompose_prompt(
    requirement_id: str, title: str | None, content: str | None
) -> PromptPayload:
    """Role-split prompt for requirement decomposition (AI-004)."""
    return build_prompt(
        "Decompose the following requirement into sub-requirements. "
        "Return JSON: {score, suggestions, children: [{id, title, type}]}",
        f"Requirement id: {requirement_id}",
        _format_artifact_context(title, content),
    )


def _consistency_prompt(
    workspace_id: str, artifacts: list[dict] | None
) -> PromptPayload:
    """Role-split prompt for workspace consistency checks (AI-004)."""
    return build_prompt(
        "Check consistency across the artifacts in the workspace. "
        "Return JSON: {score, suggestions, issues: [{id, severity, description}]}",
        f"Workspace id: {workspace_id}",
        _format_artifacts_list(artifacts),
    )


def _derive_prompt(need_id: str) -> PromptPayload:
    """Role-split prompt for stakeholder-need derivation (AI-004)."""
    return build_prompt(
        "Derive System Requirements from the Stakeholder Need. "
        "Return JSON: {score, suggestions, "
        "children: [{title, description, type}]}",
        f"Stakeholder Need id: {need_id}",
    )


def _split_prompt(prompt: str | PromptPayload) -> tuple[str, str]:
    """Return ``(system, user)`` channels for *prompt*.

    A :class:`PromptPayload` yields its split channels; a plain string (legacy
    callers / direct ``_chat`` use) stays entirely in the ``user`` channel.
    """
    if isinstance(prompt, PromptPayload) and prompt.system:
        return prompt.system, prompt.user
    return "", str(prompt)


def _messages_for_prompt(prompt: str | PromptPayload) -> list[dict[str, str]]:
    """Build an OpenAI-compatible ``messages`` list with the role split."""
    system, user = _split_prompt(prompt)
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    return messages


def _user_content(prompt: str | PromptPayload) -> str:
    """Return only the untrusted ``user`` channel of *prompt*."""
    return _split_prompt(prompt)[1]


def _anthropic_system_kwargs(prompt: str | PromptPayload) -> dict[str, str]:
    """Return the top-level ``system=`` kwarg Anthropic's Messages API expects.

    Anthropic does not accept a ``system`` *role* inside ``messages``; the
    trusted instruction goes in this dedicated request field instead.
    """
    system = _split_prompt(prompt)[0]
    return {"system": system} if system else {}


def _ollama_system_field(prompt: str | PromptPayload) -> dict[str, str]:
    """Return Ollama's ``system`` JSON field when a system channel exists."""
    system = _split_prompt(prompt)[0]
    return {"system": system} if system else {}


# ---------------------------------------------------------------------------
# MockLlmProvider — always-available test/CI/graceful-degradation provider
# ---------------------------------------------------------------------------


class MockLlmProvider(LlmCapabilityInterface):
    """Deterministic mock provider for tests and environments without a real LLM.

    Configured by environment variables (REQ-L3-LA002-001):
        LLM_PROVIDER=mock
        MOCK_LLM_DELAY=<seconds>   — simulated latency (default 0)
        MOCK_LLM_ERROR_RATE=<0-1>  — fraction of calls that raise an error

    The mock always returns stable, predictable LlmResult objects so test
    assertions can rely on specific values without network access.

    Since Issue #196, a configured ``model_name`` (env var or DB-persisted
    ``LlmSettings`` row) overrides ``MODEL_NAME`` here too, for consistency
    with the other providers — the reported ``model`` on results may
    therefore no longer read ``"mock-model-v1"`` in deployments that set a
    model default alongside ``LLM_PROVIDER=mock`` (this is intentional: the
    same config knob behaves the same way regardless of provider).
    """

    PROVIDER_NAME = "mock"
    MODEL_NAME = "mock-model-v1"

    def __init__(self, config: ProviderConfig | None = None) -> None:
        self._config = config or _read_config()
        # Issue #196: a configured model_name must win over the class-level
        # MODEL_NAME default, mirroring _BaseHttpProvider's precedence
        # (issue #118) so the mock provider reports the same model it was
        # actually configured with instead of always the hardcoded default.
        self.model_name = self._config.model_name or self.MODEL_NAME

    def _simulate(self) -> None:
        """Apply configured delay and optional error simulation."""
        if self._config.mock_delay > 0:
            time.sleep(self._config.mock_delay)
        if self._config.mock_error_rate > 0:
            import random

            if random.random() < self._config.mock_error_rate:
                raise RuntimeError("MockLlmProvider: simulated error")

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        """Return a fixed validation result for the given artifact.

        The mock returns deterministic values and builds no real prompt, so the
        ``title`` / ``content`` injected by the application layer (REQ-046) and
        the per-call ``timeout`` (REQ-084) are accepted for interface parity
        but do not alter the output.
        """
        self._simulate()
        return LlmResult(
            score=0.85,
            suggestions=[f"Mock suggestion for artifact {artifact_id}"],
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=42,
        )

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Return a fixed decomposition result for the given requirement.

        ``title`` / ``content`` (REQ-046) and ``timeout`` (REQ-084) are
        accepted for interface parity but do not alter the deterministic mock
        output.
        """
        self._simulate()
        return LlmDecompositionResult(
            score=0.90,
            suggestions=[],
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=100,
            children=[
                {"id": f"{requirement_id}-child-1", "title": "Mock child 1", "type": "sub-requirement"},
                {"id": f"{requirement_id}-child-2", "title": "Mock child 2", "type": "sub-requirement"},
            ],
        )

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        """Return a fixed consistency result for the given workspace.

        ``artifacts`` (REQ-046) and ``timeout`` (REQ-084) are accepted for
        interface parity but do not alter the deterministic mock output.
        """
        self._simulate()
        return LlmConsistencyResult(
            score=0.95,
            suggestions=[],
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=200,
            issues=[],
        )

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Return a fixed set of derived requirements for the given need."""
        self._simulate()
        return LlmDecompositionResult(
            score=0.92,
            suggestions=[],
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=120,
            children=[
                {"id": f"{need_id}-derived-1", "title": "Mock Derived Requirement 1", "description": "System shall do X.", "type": "SyReq"},
                {"id": f"{need_id}-derived-2", "title": "Mock Derived Requirement 2", "description": "System shall do Y.", "type": "SyReq"},
            ],
        )

    # -----------------------------------------------------------------------
    # Deterministic mock payload builders (REQ-L2-AI-002)
    #
    # ``complete`` dispatches on ``purpose`` via ``_MOCK_PURPOSE_PAYLOADS``
    # below. Each builder is a pure function of the caller-provided context
    # dict, so a purpose's output shape can be read and tested in isolation
    # and the dispatch method itself carries no control flow. An unknown
    # purpose falls back to an empty JSON array — the behaviour the original
    # if-chain had for every unmatched purpose.
    # -----------------------------------------------------------------------

    @staticmethod
    def _mock_need_to_sysreq(ctx: dict) -> str:
        """Return N derived system requirement drafts (AiDerivationService).

        Context key renamed from ``n`` to ``max_requirements_per_need``
        when the count moved into the prompt-variable catalog (spec
        §4) — the caller now sends the resolved cap (``None`` when
        unset), but the mock still treats it as "how many to
        generate" for a deterministic, testable draft count.
        """
        raw_count = ctx.get("max_requirements_per_need")
        count = max(1, int(raw_count)) if raw_count is not None else 3
        return json.dumps(
            [
                {
                    "title": f"Derived system requirement {i + 1}",
                    "description": "The system shall satisfy the stakeholder need.",
                    "rationale": "Derived from the stakeholder need by the mock provider.",
                    # S1 (REQ-217): the mock exercises the structured
                    # acceptance-criteria contract so local runs and tests see
                    # the same draft shape a real provider must supply.
                    "acceptance_criteria": [
                        {
                            "text": (
                                f"Derived system requirement {i + 1} meets its "
                                "stated objective within the agreed acceptance run."
                            )
                        }
                    ],
                    "verification_method": "Test",
                }
                for i in range(count)
            ]
        )

    @staticmethod
    def _mock_sysreq_to_arch_assign(ctx: dict) -> str:
        """Return the first offered architecture element id (empty list if none).

        ``arch_element_ids`` is the list of candidate element id strings the
        caller resolved; the mock suggests only the first one.
        """
        arch_ids = list(ctx.get("arch_element_ids", []))
        # Suggest the first available element (empty list if none provided).
        return json.dumps(arch_ids[:1])

    @staticmethod
    def _mock_sysreq_decompose_next_level(ctx: dict) -> str:
        """Return two decomposed requirement drafts for one architecture level.

        The first draft attaches to the first offered architecture element,
        the second deliberately carries ``suggested_arch_element_id: None``
        so the "requirement without element" branch stays exercised.
        """
        arch_ids = list(ctx.get("arch_element_ids", []))
        first = arch_ids[0] if arch_ids else None
        return json.dumps(
            [
                {
                    "title": "Decomposed requirement 1",
                    "description": "The subsystem shall refine the parent requirement.",
                    "rationale": "Refinement produced by the mock provider.",
                    "suggested_arch_element_id": first,
                    # S1 (REQ-217): structured AC + method, see
                    # _mock_need_to_sysreq above.
                    "acceptance_criteria": [
                        {
                            "text": (
                                "Decomposed requirement 1 refines the parent "
                                "requirement verifiably at this level."
                            )
                        }
                    ],
                    "verification_method": "Test",
                },
                {
                    "title": "Decomposed requirement 2",
                    "description": "The subsystem shall cover a second concern.",
                    "rationale": "Refinement produced by the mock provider.",
                    "suggested_arch_element_id": None,
                    "acceptance_criteria": [
                        {
                            "text": (
                                "Decomposed requirement 2 covers its second "
                                "concern with a measurable outcome."
                            )
                        }
                    ],
                    "verification_method": "Test",
                },
            ]
        )

    @staticmethod
    def _mock_arch_tree_nodes(
        prefix: str,
        level: int,
        breadth: int,
        depth: int,
        title_base: str,
    ) -> list:
        """Recursively build one level of the decomposition tree (breadth/depth).

        Inner nodes are typed "subsystem", leaves "component" — element_type
        is a descriptive tag only (the authoritative role is derived from tree
        position, UMSETZUNGSPLAN_SYSENG_2.0.md §1.2).
        """
        nodes = []
        for i in range(breadth):
            label = f"{prefix}{i + 1}"
            has_children = level < depth
            nodes.append(
                {
                    "title": f"{title_base} · Element {label}",
                    "description": (
                        f"Decomposed element {label} of {title_base}."
                    ),
                    "element_type": (
                        "subsystem" if has_children else "component"
                    ),
                    "requirement": {
                        "title": f"Requirement for {title_base} · {label}",
                        "description": (
                            f"The element {label} shall fulfil its "
                            f"allocated part of {title_base}."
                        ),
                        "rationale": (
                            "Derived by the mock provider during "
                            "architecture decomposition."
                        ),
                    },
                    "children": (
                        MockLlmProvider._mock_arch_tree_nodes(
                            f"{label}.", level + 1, breadth, depth, title_base
                        )
                        if has_children
                        else []
                    ),
                }
            )
        return nodes

    @staticmethod
    def _mock_arch_decompose_tree(ctx: dict) -> str:
        """Return a deterministic, recursive decomposition tree.

        SysEng 2.0 N1 (architecture.decompose): each node bundles a child
        ArchitectureElement with a single derived Requirement so the N1
        service can emit the full internal link set (decomposes /
        derives-from / allocated-to). ``max_breadth`` children per level,
        nested ``max_depth`` levels deep.

        Context keys renamed from breadth/depth to max_breadth/max_depth
        when the prompt+caps moved into the prompt-variable catalog
        (spec §4) — the caller now sends the resolved *cap*, not a
        target count, but the mock still treats it as "how many to
        generate" for a deterministic, testable tree shape.
        """
        breadth = max(1, int(ctx.get("max_breadth", 2)))
        depth = max(1, int(ctx.get("max_depth", 1)))
        title_base = str(ctx.get("element_title") or "System")
        return json.dumps(
            MockLlmProvider._mock_arch_tree_nodes("", 1, breadth, depth, title_base)
        )

    @staticmethod
    def _mock_test_derive_from_requirement(ctx: dict) -> str:
        """Return a deterministic single TestCase draft (title, description, steps).

        SysEng 2.0 N5 (test.derive_from_requirement): unlike the array-shaped
        purposes, this returns a single JSON *object* —
        AiDerivationService._parse_json_object expects that shape.
        """
        req_title = str(ctx.get("req_title") or "Requirement")
        return json.dumps(
            {
                "title": f"Test: {req_title}",
                "description": (
                    f"Verifies that the system satisfies '{req_title}'."
                ),
                "steps": [
                    {
                        "step": "Set up preconditions for the requirement under test.",
                        "expected_result": "System is in the required initial state.",
                    },
                    {
                        "step": f"Exercise the behaviour described by '{req_title}'.",
                        "expected_result": "The system behaves as specified by the requirement.",
                    },
                ],
            }
        )

    @staticmethod
    def _mock_audit_ai_review(ctx: dict) -> str:
        """Return the handed-in findings grouped into refactoring packages.

        SysEng 2.0 N8 (audit.ai_review): deterministic grouping of the
        findings AiReviewService handed in via ``ctx["findings"]`` (each a
        dict with index/rule_id/severity/artifact_ids/scope/
        scope_artifact_id, see AiReviewService._finding_payload). The
        mock never invents an index — it only re-emits the 'index'
        values it was given, grouped by (rule_id, scope_artifact_id),
        so AiReviewService's referential-integrity resolution always
        finds a match (§4 Phase 4b acceptance criterion).
        """
        findings = ctx.get("findings")
        findings = findings if isinstance(findings, list) else []
        groups: dict[tuple, list[dict]] = {}
        order: list[tuple] = []
        for entry in findings:
            if not isinstance(entry, dict):
                continue
            key = (entry.get("rule_id"), entry.get("scope_artifact_id"))
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(entry)

        packages = []
        for key in order:
            rule_id, scope_artifact_id = key
            members = groups[key]
            scope_label = f" (scope: {scope_artifact_id})" if scope_artifact_id else ""
            packages.append(
                {
                    "title": f"Refactoring package: {rule_id}{scope_label}",
                    "rationale": (
                        f"Bundles {len(members)} finding(s) for rule "
                        f"'{rule_id}'{scope_label} into one strategic "
                        "correction instead of fixing each one in isolation."
                    ),
                    "finding_indices": [
                        m.get("index") for m in members if "index" in m
                    ],
                }
            )
        return json.dumps(packages)

    @staticmethod
    def _mock_traceability_suggest_links(ctx: dict) -> str:
        """Return the handed-in candidates per finding, order preserved.

        SysEng 2.0 N3 (traceability.suggest_links), first stage —
        deterministic findings-ranking, no vector search
        (UMSETZUNGSPLAN_SYSENG_2.0.md §3.2). TraceabilitySuggestService
        hands in ctx["findings"], each a dict with a 'finding_index'
        and a 'candidates' array that is ALREADY keyword-overlap-
        ranked highest-score-first (see
        TraceabilitySuggestService._build_candidates). The mock never
        invents a candidate_index or an artifact id — it only re-emits
        the 'candidate_index' values it was given, preserving their
        given order, so the service's referential-integrity
        resolution always finds a match (§4 Phase 4b acceptance
        criterion: "keine pgvector-Abhängigkeit im Code").
        """
        findings = ctx.get("findings")
        findings = findings if isinstance(findings, list) else []
        suggestions = []
        for entry in findings:
            if not isinstance(entry, dict):
                continue
            candidates = entry.get("candidates")
            candidates = candidates if isinstance(candidates, list) else []
            indices = [
                c.get("candidate_index")
                for c in candidates
                if isinstance(c, dict) and "candidate_index" in c
            ]
            top_title = (
                candidates[0].get("title")
                if candidates and isinstance(candidates[0], dict)
                else None
            )
            rationale = (
                f"Highest keyword overlap with '{top_title}'."
                if top_title
                else "No distinguishing keyword overlap found among the candidates."
            )
            suggestions.append(
                {
                    "finding_index": entry.get("finding_index"),
                    "ranked_candidate_indices": indices,
                    "rationale": rationale,
                }
            )
        return json.dumps(suggestions)

    @staticmethod
    def _mock_context_change_impact(ctx: dict) -> str:
        """Return every handed-in candidate marked as likely affected.

        REQ-L2-MC-004 (Phase 2, Task 6: context.change_impact) —
        deterministic ranking mock. Like ``traceability_suggest_links``
        above, it never invents an id: it only re-emits the 'id'
        values handed in via ``ctx["candidates"]`` (each already a
        real trace-linked entity resolved by the MCP tool), so the
        caller's referential-integrity merge always finds a match.
        """
        candidates = ctx.get("candidates")
        candidates = candidates if isinstance(candidates, list) else []
        return json.dumps(
            [
                {
                    "id": c.get("id"),
                    "likely_affected": True,
                    "rationale": (
                        "Directly linked to the changed entity via the "
                        "trace graph (mock provider — no semantic "
                        "assessment performed)."
                    ),
                }
                for c in candidates
                if isinstance(c, dict) and c.get("id")
            ]
        )

    @staticmethod
    def _mock_derive_risks_from_architecture(ctx: dict) -> str:
        """Return one risk draft for the given architecture element.

        Phase 3 (ai_derivation.derive_risks_from_architecture):
        mirrors the array-shaped purposes above (e.g.
        sysreq_decompose_next_level) — always emits valid enum values
        for probability/impact so the happy path never hits the
        service's defensive clamp, which is instead exercised by a
        capturing fake provider in tests.
        """
        ae_title = str(ctx.get("ae_title") or "Architecture element")
        return json.dumps(
            [
                {
                    "title": f"Delivery risk for {ae_title}",
                    "description": (
                        f"Risk that '{ae_title}' is not delivered on time "
                        "or does not meet its quality bar."
                    ),
                    "probability": "medium",
                    "impact": "medium",
                    "category": "technical",
                }
            ]
        )

    @staticmethod
    def _mock_derive_glossary_from_workspace(ctx: dict) -> str:
        """Return one glossary-term draft for the given workspace.

        Phase 3, Task 4 (ai_derivation.derive_glossary_from_workspace):
        never invents workspace content — it just confirms a term was
        requested for the given workspace, mirroring the shape the real
        prompt asks for.
        """
        workspace_id = str(ctx.get("workspace_id") or "workspace")
        return json.dumps(
            [
                {
                    "term": f"Term for {workspace_id}",
                    "definition": (
                        "Placeholder definition extracted from the "
                        "workspace's requirements and architecture "
                        "(mock provider — no semantic extraction "
                        "performed)."
                    ),
                    "synonyms": [],
                    "abbreviation": "",
                }
            ]
        )

    @staticmethod
    def _mock_goal_aggregate(ctx: dict) -> str:
        """Return the aggregated MainGoal prose (Goal/MainGoal feature, fix #229).

        Unlike every other purpose, ``goal_aggregate`` expects free-form prose
        (2-4 sentences), not a JSON array/object — the factory prompt template
        explicitly says "Respond with the MainGoal text only"
        (persistence.models.PROMPT_TEMPLATE_DEFAULTS). Falling through to the
        generic ``json.dumps([])`` fallback used to produce the literal string
        "[]" as MainGoal.content. The mock never parses the prompt
        (context/prompt are ignored per complete()'s docstring), so it echoes
        the goal titles the caller already resolved into
        ``ctx["goal_titles"]`` instead of inventing content.
        """
        goal_titles = ctx.get("goal_titles")
        goal_titles = [str(t) for t in goal_titles] if isinstance(goal_titles, list) else []
        if goal_titles:
            joined = "; ".join(goal_titles)
            return (
                f"This workspace's overarching goal is to achieve: {joined}. "
                "It unifies the individual goals listed above into one "
                "shared direction (mock provider — no semantic synthesis "
                "performed)."
            )
        return (
            "This workspace's overarching goal aggregates its current "
            "goals into one shared direction (mock provider placeholder "
            "— no goals were supplied)."
        )

    @staticmethod
    def _mock_derive_adr_from_decision(ctx: dict) -> str:
        """Return one ADR draft structuring the given free-text decision.

        Phase 3, Task 5 (ai_derivation.derive_adr_from_decision): like
        "test_derive_from_requirement" above this returns a single JSON
        *object* — AiDerivationService._parse_json_object expects that shape.
        """
        decision_description = str(
            ctx.get("decision_description") or "the decision"
        )
        return json.dumps(
            {
                "title": f"Decision: {decision_description[:60]}",
                "description": decision_description,
                "context": (
                    "Context extracted from the free-text decision "
                    "description (mock provider — no semantic "
                    "extraction performed)."
                ),
                "consequences": (
                    "Consequences not yet assessed (mock provider "
                    "placeholder)."
                ),
            }
        )

    @staticmethod
    def _mock_quality_assess(ctx: dict) -> str:
        """Return one deterministic quality verdict (Plan B/B5-T2, #378).

        ``QualityService.assess`` parses exactly this shape for every
        assessable entity type, so the mock returns the full contract instead
        of the generic ``[]`` fallback: a fixed score of 0.5 with no reasoning,
        no suggestions and no per-criterion scores. A test that needs a
        different verdict patches the provider -- the builder stays
        deliberately content-free (``ctx`` is ignored).
        """
        return json.dumps(
            {
                "score": 0.5,
                "reasoning": "mock",
                "suggestions": [],
                "criteria": {},
            }
        )

    #: ``purpose`` -> payload builder. Callers of ``complete`` declare one of
    #: these purposes (see ``llm_adapter.timeouts`` and the prompt-variable
    #: catalog); every other purpose falls back to ``json.dumps([])``.
    _MOCK_PURPOSE_PAYLOADS: ClassVar[dict[str, Callable[[dict], str]]] = {
        "need_to_sysreq": _mock_need_to_sysreq,
        "sysreq_to_arch_assign": _mock_sysreq_to_arch_assign,
        "sysreq_decompose_next_level": _mock_sysreq_decompose_next_level,
        "arch_decompose_tree": _mock_arch_decompose_tree,
        "test_derive_from_requirement": _mock_test_derive_from_requirement,
        "audit_ai_review": _mock_audit_ai_review,
        "traceability_suggest_links": _mock_traceability_suggest_links,
        "context_change_impact": _mock_context_change_impact,
        "derive_risks_from_architecture": _mock_derive_risks_from_architecture,
        "derive_glossary_from_workspace": _mock_derive_glossary_from_workspace,
        "goal_aggregate": _mock_goal_aggregate,
        "derive_adr_from_decision": _mock_derive_adr_from_decision,
        "quality_assess": _mock_quality_assess,
    }

    def complete(
        self,
        prompt: str,
        *,
        purpose: str = "",
        context: dict | None = None,
        timeout: float | None = None,
    ) -> str:
        """Return deterministic mock JSON matching the AI-derivation flows.

        REQ-L2-AI-002: The mock never performs network I/O. The returned string
        is always valid JSON whose shape matches the ``purpose`` the caller
        declares, so :class:`AiDerivationService` can be exercised end-to-end
        without a real provider.

        Args:
            prompt: The (already formatted) prompt text. Ignored by the mock.
            purpose: One of the keys of ``_MOCK_PURPOSE_PAYLOADS`` — the
                builders there document their recognised context keys.
            context: Optional structured hints. Recognised keys:
                ``max_requirements_per_need`` (int) and ``arch_element_ids``
                (list of id strings), plus the per-purpose keys documented on
                each builder.

        Returns:
            A JSON-encoded string appropriate for the declared purpose; an
            empty JSON array for an unknown purpose.
        """
        self._simulate()
        builder = self._MOCK_PURPOSE_PAYLOADS.get(purpose)
        if builder is None:
            return json.dumps([])
        return builder(context or {})


# ---------------------------------------------------------------------------
# Stub provider base — common HTTP plumbing for real providers
# ---------------------------------------------------------------------------


class _BaseHttpProvider(LlmCapabilityInterface):
    """Shared HTTP request helpers for real providers.

    Subclasses must set PROVIDER_NAME and MODEL_NAME and override the three
    abstract capability methods.
    """

    PROVIDER_NAME: str = ""
    MODEL_NAME: str = ""

    def __init__(self, config: ProviderConfig) -> None:
        self._config = config
        # Issue #118: a configured model_name (LLM_MODEL_NAME env or the
        # DB-persisted LlmSettings row, see _apply_db_settings) must win over
        # the class-level MODEL_NAME default - subclasses must call the real
        # API with self.model_name, never self.MODEL_NAME directly.
        self.model_name = config.model_name or self.MODEL_NAME

    def _request(self, payload: dict) -> dict:
        """Execute an HTTP request with timeout handling.

        This stub is intended to be overridden by concrete providers. Real
        providers call their SDK or use requests/httpx here.

        Raises:
            TimeoutError: When the request exceeds the configured timeout.
            RuntimeError: On non-success HTTP responses.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__}._request() not implemented. "
            "Install the provider SDK and override this method."
        )

    def _resilient(
        self,
        call: Callable[[], Any],
        timeout_seconds: float | None = None,
    ) -> Any:
        """Run an outbound HTTP/SDK call under the resilience policy (REQ-082).

        Applies retry with exponential backoff (1s/2s/4s) on transient
        failures, no retry on permanent 4xx failures, and the per-provider
        circuit breaker. Raises
        :class:`~llm_adapter.resilient_transport.LlmTransportError` on final
        failure so the CapabilityRouter maps it to LLM_PROVIDER_ERROR.

        Args:
            call: Zero-arg callable performing the actual outbound request.
            timeout_seconds: Optional per-call timeout override (REQ-084);
                the configured provider timeout is used when omitted.

        Returns:
            The transport call's result.
        """
        # Lazy import to avoid import-time coupling to the resilience app.
        from llm_adapter.resilient_transport import resilient_call  # noqa: PLC0415

        return resilient_call(
            call,
            provider_name=self.PROVIDER_NAME,
            timeout_seconds=(
                timeout_seconds
                if timeout_seconds is not None
                else self._config.timeout
            ),
        )

    def _effective_timeout(self, timeout: float | None) -> float:
        """Resolve the per-call timeout (REQ-084): override or config default."""
        return float(timeout) if timeout is not None else float(self._config.timeout)

    def _invoke_chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """Invoke the provider's ``_chat`` transport, forwarding ``timeout``.

        The ``timeout`` keyword is only forwarded when explicitly given so
        that simplified ``_chat(prompt)`` doubles (tests, custom providers)
        keep working unchanged.
        """
        chat = getattr(self, "_chat", None)
        if chat is None:
            raise NotImplementedError(
                f"{self.__class__.__name__} does not expose a _chat transport."
            )
        if timeout is None:
            return chat(prompt)
        return chat(prompt, timeout=timeout)

    def _extract_choice_text(self, response: Any) -> str:
        """Return the completion text of the first choice (issue #1243).

        The OpenAI-compatible SDKs (OpenAI, AzureOpenAI and the OpenCode Go
        gateway) type ``response.choices`` as a non-empty list, but a malformed
        or truncated payload — an empty/``None`` ``choices``, a ``None``
        choice, a choice without a ``message``, or a non-text payload — made
        the previous bare ``response.choices[0].message.content`` raise
        ``TypeError`` / ``IndexError`` / ``AttributeError`` *after* the
        resilience policy had already reported success. That surfaced as an
        unhandled 500 instead of the provider error the CapabilityRouter maps.

        A ``None``/empty ``content`` is intentionally *not* an error: a
        legitimately empty completion is a valid — if useless — answer that the
        downstream JSON parsers reject with a distinct "empty completion"
        message, so it is returned as ``""`` (preserving the old ``or ""``).
        Every structurally malformed response raises instead.

        Raises:
            LlmTransportError: The response carried no usable text choice.
        """
        # Lazy import to avoid import-time coupling to the resilience app.
        from llm_adapter.resilient_transport import LlmTransportError  # noqa: PLC0415

        choices = getattr(response, "choices", None)
        if not choices:
            raise LlmTransportError(
                f"LLM provider '{self.PROVIDER_NAME}' returned no completion "
                "choices (malformed or truncated response)."
            )
        message = getattr(choices[0], "message", None)
        if message is None:
            raise LlmTransportError(
                f"LLM provider '{self.PROVIDER_NAME}' returned a choice "
                "without a message (malformed or truncated response)."
            )
        content = getattr(message, "content", None)
        if content is None:
            return ""
        if not isinstance(content, str):
            raise LlmTransportError(
                f"LLM provider '{self.PROVIDER_NAME}' returned a non-text "
                "completion payload (malformed response)."
            )
        return content

    def _extract_anthropic_text(self, message: Any) -> str:
        """Return the concatenated text blocks of an Anthropic message (AI-006).

        Anthropic's ``message.content`` is a list of typed blocks. Four call
        sites used ``message.content[0].text``, which breaks in two ways:

        * a ``thinking`` or ``tool_use`` block first in the list has no
          ``.text`` attribute -> ``AttributeError`` *after* the resilience
          policy already reported success (an unclassified failure that can be
          mistaken for a provider outage and silently degrade to mock);
        * a legitimate thinking-then-text response has its answer in block 1.

        Mirroring :meth:`_extract_choice_text`: empty/missing content is a
        valid empty completion (``""``), a structurally invalid response with
        only non-text blocks raises :class:`LlmTransportError` so it is mapped
        to a provider error rather than retried/fallen back, and every text
        block is concatenated. Blocks without a string ``type`` (legacy test
        doubles such as ``MagicMock(text=...)``) are treated as text when they
        carry a string ``.text``.
        """
        from llm_adapter.resilient_transport import LlmTransportError  # noqa: PLC0415

        content = getattr(message, "content", None)
        if not content:
            return ""
        if isinstance(content, str):
            return content

        text_parts: list[str] = []
        has_non_text = False
        for block in content:
            block_type = getattr(block, "type", None)
            if isinstance(block_type, str):
                is_text = block_type == "text"
            else:
                # Legacy/duck-typed blocks (e.g. MagicMock): a string .text
                # identifies a text block.
                is_text = isinstance(getattr(block, "text", None), str)
            if is_text:
                text = getattr(block, "text", None)
                if isinstance(text, str) and text:
                    text_parts.append(text)
            else:
                has_non_text = True

        if text_parts:
            return "".join(text_parts)
        if has_non_text:
            raise LlmTransportError(
                f"LLM provider '{self.PROVIDER_NAME}' returned no text content "
                "block (only thinking/tool blocks) — malformed response."
            )
        return ""

    def complete(
        self,
        prompt: str,
        *,
        purpose: str = "",
        context: dict | None = None,
        timeout: float | None = None,
    ) -> str:
        """Return the raw completion text for a free-form prompt (REQ-L2-AI-002).

        Real providers derive the completion from ``self._chat`` (defined by the
        concrete OpenAI/Ollama/Azure subclasses). ``purpose`` and ``context`` are
        hints for deterministic mocks only and are ignored here. ``timeout``
        (REQ-084) is forwarded to the transport when given.

        Raises:
            NotImplementedError: If the concrete provider does not expose a
                ``_chat`` transport helper.
        """
        if getattr(self, "_chat", None) is None:
            raise NotImplementedError(
                f"{self.__class__.__name__} does not support free-form completion."
            )
        text, _token_usage = self._invoke_chat(prompt, timeout)
        return text


# ---------------------------------------------------------------------------
# Shared parsing helper for derive_requirements (REQ-041)
# ---------------------------------------------------------------------------


def _parse_derivation_response(text: str) -> dict:
    """Parse a derive_requirements completion into a data dict.

    Some models wrap the JSON payload in markdown fences; these are stripped
    before parsing. On malformed JSON the response is wrapped into a single
    generated requirement so callers always receive a usable structure. This
    mirrors the fallback behaviour of :class:`OpenAiProvider`.

    INT-03: ``decompose_requirement`` in all five HTTP providers used this
    helper's sibling parsers nowhere — it called a bare ``json.loads(text)`` and
    let ``json.JSONDecodeError`` (with its raw parser text) escape into the
    client-facing error envelope. The method now routes through this helper
    too. Non-dict JSON (e.g. a bare list) is treated as malformed rather than
    raising ``AttributeError`` on ``data.get``.

    Args:
        text: The raw completion text returned by the provider.

    Returns:
        A dict with (at least) a ``children`` key.
    """
    try:
        parsed = decode_json_value(text or "", mode="strict")
    except JsonOutputError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed

    logger.warning(
        "Provider returned invalid JSON for derive_requirements: %s", text
    )
    return {"children": [{"title": "Generated Req", "description": text}]}


def _parse_validation_response(text: str) -> dict:
    """Parse a validate_artifact completion into a data dict.

    Mirrors :func:`_parse_derivation_response`: some models wrap the JSON
    payload in markdown fences, which are stripped before parsing. On
    malformed JSON this degrades to a structured, zero-confidence result
    instead of letting ``json.JSONDecodeError`` propagate — every provider's
    ``validate_artifact`` used a bare ``json.loads(text)``, so a non-JSON
    completion (e.g. prose around the JSON, or an incomplete response) raised
    an uncaught exception whose raw parser message ("Expecting value: line 1
    column 1 (char 0)") ended up leaking straight into the client-facing
    error envelope (#576).

    Args:
        text: The raw completion text returned by the provider.

    Returns:
        A dict with (at least) ``score`` and ``suggestions`` keys. Non-object
        JSON (a bare list, string or ``null``) degrades exactly like malformed
        JSON (#2518 H-266) instead of being returned as a non-dict.
    """
    try:
        parsed = decode_json_value(text, mode="strict")
    except JsonOutputError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    logger.warning(
        "Provider returned invalid JSON for validate_artifact: %s", text
    )
    return {
        "score": 0.0,
        "suggestions": [
            "LLM provider returned a non-JSON response; validation "
            "could not be scored automatically."
        ],
    }


def _parse_consistency_response(text: str) -> dict:
    """Parse a check_consistency completion into a data dict.

    Mirrors :func:`_parse_validation_response` (#576): every provider's
    ``check_consistency`` used a bare ``json.loads(text)``, so a completion
    where the model wraps the JSON payload in prose (e.g. "Sure, here is the
    analysis: {...} Hope this helps!") raised an uncaught
    ``json.JSONDecodeError`` whose raw parser message leaked straight through
    the Celery task result to ``get_task_status()`` (systemaudit 2026-09-02,
    R5/R7). Markdown fences are stripped first; if that still doesn't parse,
    the substring between the first ``{`` and the last ``}`` is tried next.
    On persistent failure this degrades to a structured, zero-confidence
    result instead of letting the exception propagate.

    Args:
        text: The raw completion text returned by the provider.

    Returns:
        A dict with (at least) ``score``, ``suggestions`` and ``issues`` keys.
        Non-object JSON degrades exactly like malformed JSON (#2518 H-266).
    """
    try:
        parsed = decode_json_value(text, mode="strict_braces")
    except JsonOutputError:
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    logger.warning("Provider returned invalid JSON for check_consistency: %s", text)
    return {
        "score": 0.0,
        "suggestions": [
            "LLM provider returned a non-JSON response; consistency check "
            "could not be scored automatically."
        ],
        "issues": [],
    }


def _score_or_default(value: Any, default: float = 0.0) -> float:
    """Coerce a provider-supplied ``score`` to ``float``, falling back safely.

    ``data.get("score", default)`` only applies ``default`` when the key is
    *missing*. Models routinely emit valid JSON with an explicit
    ``"score": null`` (or another non-numeric value) in degraded responses,
    which made ``float(None)`` raise an uncaught ``TypeError`` (#1163). This
    normalises both cases to ``default`` while leaving numeric scores — and the
    caller-specific default (0.0 for consistency/validation, 1.0 for
    derivation) — intact.
    """
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    # AI-004: a model emitting an out-of-range score (e.g. 1.5 or -3) must not
    # survive into a 0..1 confidence field. Clamp rather than default so the
    # in-range magnitude information is preserved. NaN/Inf are non-finite and
    # collapse to the safe default.
    if score != score or score in (float("inf"), float("-inf")):
        return default
    return min(1.0, max(0.0, score))


def _suggestions_or_default(value: Any) -> list[str]:
    """Coerce a provider-supplied ``suggestions`` value to a list of strings.

    AI-004: a model can emit a plain string, ``null``, or a list containing
    non-strings; downstream code assumes ``list[str]``. Keep only the string
    entries so the interface contract holds regardless of model output.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _anthropic_token_usage(message: Any) -> int | None:
    """Return input+output tokens from an Anthropic message, ``None`` if absent.

    INT-03 (finding 059): the previous form
    ``message.usage.input_tokens + ... if hasattr(message, "usage") else None``
    treats ``usage=None`` as present — ``hasattr`` is ``True`` for an attribute
    whose value is ``None`` — and then raises ``AttributeError``. This reads
    defensively and returns ``None`` when usage or the counters are missing.
    """
    usage = getattr(message, "usage", None)
    if usage is None:
        return None
    input_tokens = getattr(usage, "input_tokens", None) or 0
    output_tokens = getattr(usage, "output_tokens", None) or 0
    total = input_tokens + output_tokens
    return total or None


# ---------------------------------------------------------------------------
# Anthropic provider
# ---------------------------------------------------------------------------


class AnthropicProvider(_BaseHttpProvider):
    """LLM provider backed by Anthropic Claude (REQ-L3-LA002-001).

    Requires: pip install anthropic
    Env vars: LLM_API_KEY=<your-anthropic-key>
    """

    PROVIDER_NAME = "anthropic"
    # INT-02 (findings 052/346): the previous default
    # ``claude-3-opus-20240229`` is a retired model id, so every Anthropic call
    # without an explicit LLM_MODEL/LlmSettings.model_name failed. This default
    # is a current model and remains overridable via env or DB settings.
    MODEL_NAME = "claude-sonnet-4-5"

    def _chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """Send a message to the Anthropic API and return (text, token_usage).

        Provides the free-form transport used by the inherited ``complete``
        method (REQ-048) so free-form flows such as derive_requirements
        (REQ-041) work without duplicating SDK plumbing. ``timeout`` (REQ-084)
        overrides the configured provider timeout for this call.
        """
        try:
            import anthropic  # noqa: PLC0415 (lazy import intentional)
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "anthropic SDK not installed. Run: pip install anthropic"
            ) from exc

        effective_timeout = self._effective_timeout(timeout)
        client = anthropic.Anthropic(
            api_key=self._config.api_key,
            base_url=self._config.api_base_url or _DEFAULT_ANTHROPIC_BASE_URL,
            # INT-03 (finding 055): the SDK's own retry loop would otherwise
            # multiply the PolicyEngine's retry budget (4 attempts x 3 SDK
            # retries = up to 12 HTTP requests per logical call). All retrying
            # is owned by resilient_call, so the SDK must not retry.
            max_retries=0,
        )
        message = self._resilient(
            lambda: client.messages.create(
                model=self.model_name,
                max_tokens=4096,
                timeout=effective_timeout,
                **_anthropic_system_kwargs(prompt),
                messages=[{"role": "user", "content": _user_content(prompt)}],
            ),
            timeout_seconds=effective_timeout,
        )
        text = self._extract_anthropic_text(message)
        token_usage = _anthropic_token_usage(message)
        return text, token_usage

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        """Call Anthropic API to validate an artifact (content embedded, REQ-046)."""
        try:
            import anthropic  # noqa: PLC0415 (lazy import intentional)

            effective_timeout = self._effective_timeout(timeout)
            client = anthropic.Anthropic(
                api_key=self._config.api_key,
                base_url=self._config.api_base_url or _DEFAULT_ANTHROPIC_BASE_URL,
                # INT-03 (finding 055): see AnthropicProvider._chat.
                max_retries=0,
            )
            prompt_payload = _validate_prompt(artifact_id, title, content)
            message = self._resilient(
                lambda: client.messages.create(
                    model=self.model_name,
                    max_tokens=1024,
                    timeout=effective_timeout,
                    **_anthropic_system_kwargs(prompt_payload),
                    messages=[
                        {
                            "role": "user",
                            "content": _user_content(prompt_payload),
                        }
                    ],
                ),
                timeout_seconds=effective_timeout,
            )
            import json

            raw = self._extract_anthropic_text(message)
            data = _parse_validation_response(raw)
            token_usage = _anthropic_token_usage(message)
            return LlmResult(
                score=_score_or_default(data.get("score"), 0.0),
                suggestions=_suggestions_or_default(data.get("suggestions")),
                provider=self.PROVIDER_NAME,
                model=self.model_name,
                token_usage=token_usage,
            )
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "anthropic SDK not installed. Run: pip install anthropic"
            ) from exc

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Call Anthropic API to decompose a requirement (content embedded, REQ-046)."""
        try:
            import anthropic  # noqa: PLC0415

            effective_timeout = self._effective_timeout(timeout)
            client = anthropic.Anthropic(
                api_key=self._config.api_key,
                base_url=self._config.api_base_url or _DEFAULT_ANTHROPIC_BASE_URL,
                # INT-03 (finding 055): see AnthropicProvider._chat.
                max_retries=0,
            )
            prompt_payload = _decompose_prompt(requirement_id, title, content)
            message = self._resilient(
                lambda: client.messages.create(
                    model=self.model_name,
                    max_tokens=4096,
                    timeout=effective_timeout,
                    **_anthropic_system_kwargs(prompt_payload),
                    messages=[
                        {
                            "role": "user",
                            "content": _user_content(prompt_payload),
                        }
                    ],
                ),
                timeout_seconds=effective_timeout,
            )
            raw = self._extract_anthropic_text(message)
            data = _parse_derivation_response(raw)
            token_usage = _anthropic_token_usage(message)
            return LlmDecompositionResult(
                score=_score_or_default(data.get("score"), 0.0),
                suggestions=_suggestions_or_default(data.get("suggestions")),
                provider=self.PROVIDER_NAME,
                model=self.model_name,
                token_usage=token_usage,
                children=data.get("children", []),
            )
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "anthropic SDK not installed. Run: pip install anthropic"
            ) from exc

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        """Call Anthropic API to check workspace consistency (content embedded, REQ-046)."""
        try:
            import anthropic  # noqa: PLC0415

            effective_timeout = self._effective_timeout(timeout)
            client = anthropic.Anthropic(
                api_key=self._config.api_key,
                base_url=self._config.api_base_url or _DEFAULT_ANTHROPIC_BASE_URL,
                # INT-03 (finding 055): see AnthropicProvider._chat.
                max_retries=0,
            )
            prompt_payload = _consistency_prompt(workspace_id, artifacts)
            message = self._resilient(
                lambda: client.messages.create(
                    model=self.model_name,
                    max_tokens=4096,
                    timeout=effective_timeout,
                    **_anthropic_system_kwargs(prompt_payload),
                    messages=[
                        {
                            "role": "user",
                            "content": _user_content(prompt_payload),
                        }
                    ],
                ),
                timeout_seconds=effective_timeout,
            )
            raw = self._extract_anthropic_text(message)
            data = _parse_consistency_response(raw)
            token_usage = _anthropic_token_usage(message)
            return LlmConsistencyResult(
                score=_score_or_default(data.get("score"), 0.0),
                suggestions=_suggestions_or_default(data.get("suggestions")),
                provider=self.PROVIDER_NAME,
                model=self.model_name,
                token_usage=token_usage,
                issues=data.get("issues", []),
            )
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "anthropic SDK not installed. Run: pip install anthropic"
            ) from exc

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Derive System Requirements from a Stakeholder Need (REQ-041, REQ-048).

        The provider works only with the identifier it is handed; fetching the
        StakeholderNeed and rendering configured prompt templates is the
        responsibility of the application layer (AiDerivationService), which
        keeps this Layer-3 provider free of direct persistence access. The
        full artifact content is injected by that layer in REQ-046.
        """
        text = self.complete(
            _derive_prompt(need_id),
            purpose="derive_requirements",
            timeout=timeout,
        )
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 1.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=None,
            children=data.get("children", []),
        )


# ---------------------------------------------------------------------------
# OpenAI provider
# ---------------------------------------------------------------------------


class OpenAiProvider(_BaseHttpProvider):
    """LLM provider backed by OpenAI (REQ-L3-LA002-001).

    Requires: pip install openai
    Env vars: LLM_API_KEY=<your-openai-key>
    """

    PROVIDER_NAME = "openai"
    # INT-02 (finding 053): ``gpt-4`` is an alias for a shut-down snapshot; use
    # a current, configurable default instead. Overridable via env / DB.
    MODEL_NAME = "gpt-4.1"

    def _chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """Send a chat completion request and return (text, token_usage)."""
        try:
            from openai import OpenAI  # noqa: PLC0415
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "openai SDK not installed. Run: pip install openai"
            ) from exc

        effective_timeout = self._effective_timeout(timeout)
        client = OpenAI(
            api_key=self._config.api_key,
            base_url=self._config.api_base_url or _DEFAULT_OPENAI_BASE_URL,
            timeout=effective_timeout,
            # INT-03 (finding 055): SDK retries must not multiply the
            # PolicyEngine budget — see AnthropicProvider._chat.
            max_retries=0,
        )
        response = self._resilient(
            lambda: client.chat.completions.create(
                model=self.model_name,
                messages=_messages_for_prompt(prompt),
            ),
            timeout_seconds=effective_timeout,
        )
        text = self._extract_choice_text(response)
        token_usage = (
            response.usage.total_tokens if response.usage else None
        )
        return text, token_usage

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        import json

        text, token_usage = self._invoke_chat(
            _validate_prompt(artifact_id, title, content), timeout
        )
        data = _parse_validation_response(text)
        return LlmResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
        )

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        text, token_usage = self._invoke_chat(
            _decompose_prompt(requirement_id, title, content), timeout
        )
        # INT-03 (finding 057): route through the resilient parser instead of
        # a bare json.loads() whose raw JSONDecodeError leaked to the client.
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            children=data.get("children", []),
        )

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        # The provider works only with the identifier it is handed; fetching the
        # StakeholderNeed and rendering configured prompt templates is the
        # responsibility of the application layer (AiDerivationService), which
        # keeps this Layer-3 provider free of direct persistence access (REQ-048).
        text, token_usage = self._invoke_chat(_derive_prompt(need_id), timeout)

        # Some models wrap JSON in markdown fences; strip them before parsing.
        # Reassigned deliberately: the fallback below reports the *cleaned*
        # text, exactly as before the parser was centralized (R2S-008).
        text = extract_json_block(text, mode="strict")
        try:
            data = decode_json_value(text, mode="strict")
        except JsonOutputError:
            logger.warning(
                "OpenAI provider returned invalid JSON for derive_requirements: %s",
                text,
            )
            data = {"children": [{"title": "Generated Req", "description": text}]}

        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 1.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            children=data.get("children", []),
        )

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        text, token_usage = self._invoke_chat(
            _consistency_prompt(workspace_id, artifacts), timeout
        )
        data = _parse_consistency_response(text)
        return LlmConsistencyResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            issues=data.get("issues", []),
        )


# ---------------------------------------------------------------------------
# Ollama provider (local)
# ---------------------------------------------------------------------------


class OllamaProvider(_BaseHttpProvider):
    """LLM provider backed by a local Ollama instance (REQ-L3-LA002-001).

    Env vars:
        LLM_API_BASE_URL=http://localhost:11434  (default)
        LLM_MODEL_NAME / LLM_MODEL=llama3  (overrides MODEL_NAME, optional)

    A DB-persisted ``LlmSettings.model_name`` row takes precedence over both
    of the above (see Issue #196) — env vars are only the fallback for
    unconfigured deployments.
    """

    PROVIDER_NAME = "ollama"
    MODEL_NAME = "llama3"
    DEFAULT_BASE_URL = "http://localhost:11434"

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        if not (config.api_base_url or "").strip():
            # INT-02 (providers.py:1504-1508): the adapter reads LLM_BASE_URL /
            # LLM_API_BASE_URL (see _read_env_config), so naming
            # ``OLLAMA_BASE_URL`` here sent operators to a variable nothing
            # reads. Name the variables that are actually honoured.
            # INT-02 (providers.py:1504-1508): the adapter reads LLM_BASE_URL /
            # LLM_API_BASE_URL (see _read_env_config), so naming
            # ``OLLAMA_BASE_URL`` here sent operators to a variable nothing
            # reads. Name the variables that are actually honoured.
            raise LlmNotConfiguredError(
                "Ollama base_url is not configured. "
                "Set LLM_BASE_URL (or LLM_API_BASE_URL) environment variable, "
                "or configure a base_url via LLM settings."
            )
        self._base_url = config.api_base_url
        # Issue #196: a configured model_name (LLM_MODEL_NAME env or the
        # DB-persisted LlmSettings row) must win over the class-level
        # MODEL_NAME default. self.model_name (set by _BaseHttpProvider from
        # config.model_name or MODEL_NAME) is the canonical source - do not
        # re-derive a parallel value from os.environ here, or a DB-configured
        # model_name that never reached the process environment is silently
        # ignored (issue #118's guarantee only holds if callers actually use
        # self.model_name).

    def _chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """POST to Ollama /api/generate endpoint."""
        import json as _json

        try:
            import requests  # noqa: PLC0415
        except ImportError as exc:
            raise RuntimeError(
                "requests library not installed. Run: pip install requests"
            ) from exc

        url = f"{self._base_url}/api/generate"
        effective_timeout = self._effective_timeout(timeout)

        def _post():
            # raise_for_status inside the resilient call so 5xx responses are
            # classified (and retried) by status code (REQ-082).
            response = requests.post(
                url,
                json={
                    "model": self.model_name,
                    "prompt": prompt,
                    "stream": False,
                    **_ollama_system_field(prompt),
                },
                timeout=effective_timeout,
            )
            response.raise_for_status()
            return response

        resp = self._resilient(_post, timeout_seconds=effective_timeout)
        data = resp.json()
        text = data.get("response", "")
        # INT-03 (finding 054): Ollama reports prompt tokens separately
        # (``prompt_eval_count``) from generated tokens (``eval_count``).
        # Reading only ``eval_count`` systematically dropped the input side of
        # every call from token accounting; sum both.
        prompt_tokens = data.get("prompt_eval_count") or 0
        eval_tokens = data.get("eval_count") or 0
        total = prompt_tokens + eval_tokens
        token_usage = total or None
        return text, token_usage

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        import json

        text, token_usage = self._invoke_chat(
            _validate_prompt(artifact_id, title, content), timeout
        )
        data = _parse_validation_response(text)
        return LlmResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
        )

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        text, token_usage = self._invoke_chat(
            _decompose_prompt(requirement_id, title, content), timeout
        )
        # INT-03 (finding 057): resilient parser instead of bare json.loads().
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            children=data.get("children", []),
        )

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        text, token_usage = self._invoke_chat(
            _consistency_prompt(workspace_id, artifacts), timeout
        )
        data = _parse_consistency_response(text)
        return LlmConsistencyResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            issues=data.get("issues", []),
        )

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Derive System Requirements from a Stakeholder Need (REQ-041, REQ-048).

        Fetching the StakeholderNeed and rendering configured prompt templates
        is the responsibility of the application layer (AiDerivationService);
        the full artifact content is injected by that layer in REQ-046.
        """
        text = self.complete(
            _derive_prompt(need_id),
            purpose="derive_requirements",
            timeout=timeout,
        )
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 1.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=None,
            children=data.get("children", []),
        )


# ---------------------------------------------------------------------------
# Azure OpenAI provider (REQ-L2-LA-007)
# ---------------------------------------------------------------------------


class AzureOpenAiProvider(_BaseHttpProvider):
    """LLM provider backed by Azure OpenAI (REQ-L2-LA-007, REQ-L3-LA002-001).

    Requires: pip install openai
    Env vars:
        LLM_API_KEY=<azure-api-key>
        LLM_API_BASE_URL=https://<resource>.openai.azure.com
        AZURE_OPENAI_DEPLOYMENT=<deployment-name>
        AZURE_OPENAI_API_VERSION=2024-02-01
    """

    PROVIDER_NAME = "azure"
    # INT-02 (finding 053): current configurable default, see OpenAiProvider.
    MODEL_NAME = "gpt-4.1"

    def _chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """Send a chat completion request via Azure OpenAI endpoint."""
        try:
            from openai import AzureOpenAI  # noqa: PLC0415
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "openai SDK not installed. Run: pip install openai"
            ) from exc

        effective_timeout = self._effective_timeout(timeout)
        client = AzureOpenAI(
            api_key=self._config.api_key,
            azure_endpoint=self._config.api_base_url or "",
            azure_deployment=self._config.azure_deployment or "",
            api_version=self._config.azure_api_version or "2024-02-01",
            timeout=effective_timeout,
            # INT-03 (finding 055): SDK retries must not multiply the
            # PolicyEngine budget — see AnthropicProvider._chat.
            max_retries=0,
        )
        response = self._resilient(
            lambda: client.chat.completions.create(
                model=self._config.azure_deployment or self.model_name,
                messages=_messages_for_prompt(prompt),
            ),
            timeout_seconds=effective_timeout,
        )
        text = self._extract_choice_text(response)
        token_usage = response.usage.total_tokens if response.usage else None
        return text, token_usage

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        import json

        text, token_usage = self._invoke_chat(
            _validate_prompt(artifact_id, title, content), timeout
        )
        data = _parse_validation_response(text)
        return LlmResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self._config.azure_deployment or self.model_name,
            token_usage=token_usage,
        )

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        text, token_usage = self._invoke_chat(
            _decompose_prompt(requirement_id, title, content), timeout
        )
        # INT-03 (finding 057): resilient parser instead of bare json.loads().
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self._config.azure_deployment or self.model_name,
            token_usage=token_usage,
            children=data.get("children", []),
        )

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        text, token_usage = self._invoke_chat(
            _consistency_prompt(workspace_id, artifacts), timeout
        )
        data = _parse_consistency_response(text)
        return LlmConsistencyResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self._config.azure_deployment or self.model_name,
            token_usage=token_usage,
            issues=data.get("issues", []),
        )

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Derive System Requirements from a Stakeholder Need (REQ-041, REQ-048).

        Fetching the StakeholderNeed and rendering configured prompt templates
        is the responsibility of the application layer (AiDerivationService);
        the full artifact content is injected by that layer in REQ-046.
        """
        text = self.complete(
            _derive_prompt(need_id),
            purpose="derive_requirements",
            timeout=timeout,
        )
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 1.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self._config.azure_deployment or self.model_name,
            token_usage=None,
            children=data.get("children", []),
        )


# ---------------------------------------------------------------------------
# OpenCode Go provider (ad-hoc addition, project-owner request)
# ---------------------------------------------------------------------------


class OpencodeGoProvider(_BaseHttpProvider):
    """LLM provider backed by OpenCode Go's OpenAI-compatible endpoint.

    OpenCode Go (https://opencode.ai) exposes an OpenAI-compatible chat
    completions API, so this provider reuses the ``openai`` SDK client with a
    custom ``base_url`` instead of adding a new HTTP dependency — the same
    "SDK client + custom endpoint" shape :class:`AzureOpenAiProvider` already
    uses for Azure OpenAI (REQ-L3-LA002-001).

    Env vars:
        LLM_API_KEY=<your-opencode-go-key>
        LLM_API_BASE_URL=https://opencode.ai/zen/go/v1  (default; override to
            point at a self-hosted or alternate OpenCode Go endpoint)
        LLM_MODEL_NAME / LLM_MODEL=<model-id>  (overrides MODEL_NAME,
            optional — see https://opencode.ai/docs/providers for available
            model ids)
        LLM_OPENCODE_SESSION=<session-id>  (**REQUIRED for this provider**,
            issue #1050; sent as the `x-opencode-session` header the Zen-Go
            endpoint demands). The endpoint rejects a request without it with
            ``400 MissingSessionID``, and the retry/resilience wrapper treats
            a 4xx as permanent, so *every* LLM call fails — with nothing in the
            UI, only a provider-side log line. The docstring used to call this
            variable "optional" while the endpoint treated it as mandatory, and
            that mismatch is the whole bug. Enforced by the
            ``llm_adapter.W003`` system check
            (:func:`llm_adapter.checks.check_opencode_session_required`), so
            ``manage.py check`` reports it before a request ever does.
            A whitespace-only value counts as unset.

    A DB-persisted ``LlmSettings.model_name`` row takes precedence over both
    of the above (see Issue #196) — env vars are only the fallback for
    unconfigured deployments.
    """

    PROVIDER_NAME = "opencode_go"
    MODEL_NAME = "claude-sonnet-4-5"
    DEFAULT_BASE_URL = "https://opencode.ai/zen/go/v1"

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)
        self._base_url = (config.api_base_url or self.DEFAULT_BASE_URL).strip()
        # Issue #196: see OllamaProvider.__init__ for why the configured
        # self.model_name (set by _BaseHttpProvider) must be used here
        # instead of re-deriving the model from os.environ.

    def _chat(
        self, prompt: str, timeout: float | None = None
    ) -> tuple[str, int | None]:
        """Send a chat completion request to the OpenCode Go endpoint."""
        try:
            from openai import OpenAI  # noqa: PLC0415
        except ImportError as exc:
            raise LlmNotConfiguredError(
                "openai SDK not installed (required for the opencode_go "
                "provider, which reuses the OpenAI-compatible client). "
                "Run: pip install openai"
            ) from exc

        effective_timeout = self._effective_timeout(timeout)
        # Security: the session id is treated like a credential - never log,
        # print or embed it in an error message.
        headers: dict[str, str] = {}
        session_id = (self._config.opencode_session or "").strip()
        if session_id:
            headers["x-opencode-session"] = session_id
        client = OpenAI(
            api_key=self._config.api_key,
            base_url=self._base_url,
            timeout=effective_timeout,
            default_headers=headers or None,
            # INT-03 (finding 055): SDK retries must not multiply the
            # PolicyEngine budget — see AnthropicProvider._chat.
            max_retries=0,
        )
        response = self._resilient(
            lambda: client.chat.completions.create(
                model=self.model_name,
                messages=_messages_for_prompt(prompt),
            ),
            timeout_seconds=effective_timeout,
        )
        text = self._extract_choice_text(response)
        token_usage = response.usage.total_tokens if response.usage else None
        return text, token_usage

    def validate_artifact(
        self,
        artifact_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmResult:
        import json

        text, token_usage = self._invoke_chat(
            _validate_prompt(artifact_id, title, content), timeout
        )
        data = _parse_validation_response(text)
        return LlmResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
        )

    def decompose_requirement(
        self,
        requirement_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        text, token_usage = self._invoke_chat(
            _decompose_prompt(requirement_id, title, content), timeout
        )
        # INT-03 (finding 057): resilient parser instead of bare json.loads().
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            children=data.get("children", []),
        )

    def check_consistency(
        self,
        workspace_id: str,
        *,
        artifacts: list[dict] | None = None,
        timeout: float | None = None,
    ) -> LlmConsistencyResult:
        text, token_usage = self._invoke_chat(
            _consistency_prompt(workspace_id, artifacts), timeout
        )
        data = _parse_consistency_response(text)
        return LlmConsistencyResult(
            score=_score_or_default(data.get("score"), 0.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=token_usage,
            issues=data.get("issues", []),
        )

    def derive_requirements(
        self,
        need_id: str,
        *,
        timeout: float | None = None,
    ) -> LlmDecompositionResult:
        """Derive System Requirements from a Stakeholder Need (REQ-041, REQ-048).

        Fetching the StakeholderNeed and rendering configured prompt templates
        is the responsibility of the application layer (AiDerivationService);
        the full artifact content is injected by that layer in REQ-046.
        """
        text = self.complete(
            _derive_prompt(need_id),
            purpose="derive_requirements",
            timeout=timeout,
        )
        data = _parse_derivation_response(text)
        return LlmDecompositionResult(
            score=_score_or_default(data.get("score"), 1.0),
            suggestions=_suggestions_or_default(data.get("suggestions")),
            provider=self.PROVIDER_NAME,
            model=self.model_name,
            token_usage=None,
            children=data.get("children", []),
        )


# ---------------------------------------------------------------------------
# Plugin registry — REQ-L3-LA002-003
# ---------------------------------------------------------------------------

# Dict-based registry: maps provider_name -> provider class.
# New providers can be registered without touching the CapabilityRouter.
_PROVIDER_REGISTRY: dict[str, type[LlmCapabilityInterface]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAiProvider,
    "ollama": OllamaProvider,
    "azure": AzureOpenAiProvider,
    "opencode_go": OpencodeGoProvider,
    "mock": MockLlmProvider,
}


def register_provider(
    name: str,
) -> Callable[[type[LlmCapabilityInterface]], type[LlmCapabilityInterface]]:
    """Class decorator to register a new provider (REQ-L3-LA002-003).

    Usage::

        @register_provider("custom")
        class CustomProvider(LlmCapabilityInterface):
            ...

    Args:
        name: Provider name that users set via LLM_PROVIDER env var.

    Returns:
        Decorator that registers the class and returns it unchanged.
    """

    def _decorator(cls: type[LlmCapabilityInterface]) -> type[LlmCapabilityInterface]:
        _PROVIDER_REGISTRY[name] = cls
        return cls

    return _decorator


def get_provider(config: ProviderConfig | None = None) -> LlmCapabilityInterface:
    """Instantiate and return the configured LLM provider (IF-LA-INT-002).

    Reads LLM_PROVIDER from the environment (or uses provided config).

    Args:
        config: Optional pre-built config; if None, reads env vars.

    Returns:
        An instance of the requested LlmCapabilityInterface implementation.

    Raises:
        LlmNotConfiguredError: If LLM_PROVIDER is not set.
        LlmProviderUnknownError: If LLM_PROVIDER names an unregistered provider.
    """
    if config is not None:
        # AI-003: an explicitly supplied config bypasses _read_config(), so it
        # must be validated here as well before any provider is instantiated.
        _validate_provider_config_url(config)
    cfg = config or _read_config()

    if not cfg.provider_name:
        raise LlmNotConfiguredError(
            "LLM_PROVIDER environment variable is not set. "
            "Set LLM_PROVIDER to one of: "
            + ", ".join(sorted(_PROVIDER_REGISTRY.keys()))
        )

    provider_cls = _PROVIDER_REGISTRY.get(cfg.provider_name)
    if provider_cls is None:
        raise LlmProviderUnknownError(
            f"Unknown LLM provider: {cfg.provider_name!r}. "
            "Registered providers: " + ", ".join(sorted(_PROVIDER_REGISTRY.keys()))
        )

    return provider_cls(cfg)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Domain exceptions
#
# LlmNotConfiguredError and LlmCapabilityDisabledError are defined once in
# ``llm_adapter.errors`` (#2320) and imported above; they stay listed in
# ``__all__`` so this module remains a working re-export surface.
# LlmProviderUnknownError is defined here because only this module raises it.
# ---------------------------------------------------------------------------


class LlmProviderUnknownError(Exception):
    """Raised when LLM_PROVIDER names an unknown provider (code: LLM_PROVIDER_UNKNOWN)."""

    code: str = LLM_PROVIDER_UNKNOWN


__all__ = [
    # Public API
    "get_provider",
    "register_provider",
    "resolve_env_provider_config",
    "resolve_provider_config",
    "ProviderConfig",
    # Prompt content helpers (REQ-046)
    "truncate_prompt_content",
    "MAX_PROMPT_CONTENT_CHARS",
    # Provider implementations
    "MockLlmProvider",
    "AnthropicProvider",
    "OpenAiProvider",
    "OllamaProvider",
    "AzureOpenAiProvider",
    # Error codes
    "LLM_NOT_CONFIGURED",
    "LLM_PROVIDER_UNKNOWN",
    "LLM_PROVIDER_ERROR",
    "LLM_CAPABILITY_DISABLED",
    # Exceptions
    "LlmNotConfiguredError",
    "LlmProviderUnknownError",
    "LlmCapabilityDisabledError",
]
