"""Runtime resolution of the effective REST/MCP throttle ceilings (GitHub #944).

The ceilings themselves (``settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]``)
are environment-aware but read once at process start. This module adds the
runtime layer on top and is the **single** place that answers "what rate applies
to this scope right now?". Both ``rest_api.throttling`` and
``mcp_server.throttling`` resolve through it, so there is exactly one
precedence rule rather than two that can drift apart.

Precedence (first hit wins):

1. **tenant override** — :class:`~admin_ops.models.RateLimitOverride`, stored
   per ``(tenant, scope)``. Only reachable when the request already carries a
   tenant (i.e. after REST authentication).
2. **global override** — :class:`~admin_ops.models.SystemRateLimitOverride`,
   the deployment-wide default. This is the layer the MCP transport relies on:
   MCP throttling runs *before* authentication on purpose, so no tenant exists
   at that point.
3. **settings / env** — the value passed in as ``default``.
4. **disabled** — nothing configured for the scope.

A stored empty string is an explicit "unlimited" and therefore *wins* over the
settings value; an absent row falls through. See ``admin_ops.models`` for why
the two are kept distinct.

Failure policy — **fail-safe towards the last known good rate**:

* Every cache and DB access is wrapped. A failure is logged and treated as
  "no override", so resolution degrades to the settings value instead of
  raising into the request path. A throttle that can 500 the API when Redis
  hiccups would be a worse outage than the one it guards against.
* Short TTL (``_CACHE_TTL_SECONDS``) bounds staleness after an out-of-band DB
  write; the write path additionally invalidates eagerly.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from django.core.cache import cache

logger = logging.getLogger(__name__)

__all__ = [
    "CHANGE_IMPACT_ANALYZE_SCOPE",
    "CHANGE_IMPACT_FORCE_RATE",
    "AnalyzeBudgetExceeded",
    "RATE_LIMIT_SCOPES",
    "consume_change_impact_analyze_budget",
    "effective_rates",
    "invalidate",
    "resolve_rate",
]

#: Every throttle scope the runtime layer can override. Kept in sync with
#: ``settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`` by
#: ``admin_ops.tests.test_rate_limit_override`` — a scope added there but
#: missing here would be silently un-configurable, and vice versa.
RATE_LIMIT_SCOPES: tuple[str, ...] = (
    "user",
    "anon",
    "login",
    "login_ip",
    "refresh",
    "mcp_key",
    "mcp_ip",
    # Plan B B5-T3 (#378): the LLM-backed quality assessment; must stay in
    # sync with ``settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`` (see
    # ``test_rate_limit_override``).
    "quality_assess",
    # Issue #1792 (S1): the LLM-backed on-demand artifact summary; must stay in
    # sync with ``settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]`` (see
    # ``test_rate_limit_override``).
    "artifact_summary",
    # Plan A T-A4-7: the unauthenticated Honcho webhook receiver, so an operator
    # can tune its ceiling without a redeploy. Only the GLOBAL override can ever
    # apply here: the route declares ``authentication_classes = []``, so
    # ``rest_api.throttling._tenant_id`` always yields ``None`` and
    # ``resolve_rate`` skips the per-tenant layer -- a tenant-scoped row for this
    # scope is stored but inert.
    "memory_webhook",
    # Spec 2026-11-28 §5.2 / plan S7.8: the manual change-impact analysis
    # trigger. Unlike every other scope this one is consumed with a
    # **workspace** dimension (see ``consume_change_impact_analyze_budget``),
    # not a caller dimension; the value is the per-workspace budget over the
    # window in the rate string (see ``CHANGE_IMPACT_ANALYZE_RATE``).
    "change_impact_analyze",
)

#: Short enough that an out-of-band DB change is picked up quickly, long enough
#: that the throttles do not issue a query per request.
_CACHE_TTL_SECONDS = 30

_TENANT_CACHE_KEY = "ratelimit:overrides:tenant:{tenant_id}"
_GLOBAL_CACHE_KEY = "ratelimit:overrides:global"


def _cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception:  # noqa: BLE001 - see module docstring: never raise here
        logger.warning(
            "rate_limits: cache read failed for %s; treating as no override", key,
            exc_info=True,
        )
        return None


def _cache_set(key: str, value: Any) -> None:
    try:
        cache.set(key, value, _CACHE_TTL_SECONDS)
    except Exception:  # noqa: BLE001 - a failed cache write must not fail the request
        logger.warning(
            "rate_limits: cache write failed for %s", key, exc_info=True,
        )


def _cache_delete(key: str) -> None:
    try:
        cache.delete(key)
    except Exception:  # noqa: BLE001
        logger.warning(
            "rate_limits: cache invalidation failed for %s", key, exc_info=True,
        )


def _tenant_overrides(tenant_id: UUID | None) -> Mapping[str, str]:
    """Raw ``{scope: rate}`` overrides for *tenant_id*, or ``{}``.

    Read through the ``unscoped`` manager with an explicit ``tenant_id``
    filter: the caller may hold the tenant from its auth context while the
    thread-local tenant context is not set on this code path, and a
    manager-level filter is the deterministic half of the isolation. PostgreSQL
    RLS (migration ``0007``) remains the second layer whenever a tenant context
    *is* active, which is the normal request path.
    """
    if tenant_id is None:
        return {}

    key = _TENANT_CACHE_KEY.format(tenant_id=tenant_id)
    cached = _cache_get(key)
    if cached is not None:
        return cached

    try:
        from admin_ops.models import RateLimitOverride

        data = {
            row.scope: row.rate
            for row in RateLimitOverride.unscoped.filter(tenant_id=tenant_id)
        }
    except Exception:  # noqa: BLE001 - DB outage must not break the request path
        logger.warning(
            "rate_limits: tenant override lookup failed for tenant %s", tenant_id,
            exc_info=True,
        )
        return {}

    _cache_set(key, data)
    return data


def _global_overrides() -> Mapping[str, str]:
    """Raw ``{scope: rate}`` deployment-wide overrides, or ``{}``."""
    cached = _cache_get(_GLOBAL_CACHE_KEY)
    if cached is not None:
        return cached

    try:
        from admin_ops.models import SystemRateLimitOverride

        row = SystemRateLimitOverride.objects.first()
        scopes = getattr(row, "scopes", None)
        data = dict(scopes) if isinstance(scopes, dict) else {}
    except Exception:  # noqa: BLE001 - DB outage must not break the request path
        logger.warning(
            "rate_limits: global override lookup failed", exc_info=True,
        )
        return {}

    _cache_set(_GLOBAL_CACHE_KEY, data)
    return data


def resolve_rate(
    scope: str,
    *,
    tenant_id: UUID | None = None,
    default: str | None = None,
) -> str | None:
    """Effective rate for *scope*: tenant override > global override > default.

    Args:
        scope: Throttle scope name (``"user"``, ``"mcp_key"``, ...).
        tenant_id: Tenant of the request, when one is known. ``None`` is
            legitimate — anonymous REST requests and every MCP request reach
            this without a tenant and simply start at layer 2.
        default: The settings/env rate, already resolved by the caller.

    Returns:
        A DRF ``"<count>/<period>"`` string, or ``None`` for "unlimited"
        (either an explicit empty override or an empty/absent settings value).
    """
    if tenant_id is not None:
        override = _tenant_overrides(tenant_id).get(scope)
        if override is not None:
            # Stored "" is an explicit disable -> None (DRF: unlimited).
            return override or None

    override = _global_overrides().get(scope)
    if override is not None:
        return override or None

    return default or None


def effective_rates(
    *,
    tenant_id: UUID | None = None,
    defaults: Mapping[str, str | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read-only view of every scope's effective value and its origin.

    Backs the admin API: an operator needs to see not only the number that
    applies but *why* it applies, otherwise "I changed it and nothing happened"
    is undiagnosable from the outside.

    Returns a ``{scope: {...}}`` map; never raises (the underlying lookups are
    already fail-safe) so the read endpoint cannot 500 because of a cache blip.
    """
    defaults = defaults or {}
    tenant_ov = _tenant_overrides(tenant_id)
    global_ov = _global_overrides()

    result: dict[str, dict[str, Any]] = {}
    for scope in RATE_LIMIT_SCOPES:
        settings_value = defaults.get(scope) or None
        if scope in tenant_ov:
            source = "tenant"
            effective = tenant_ov[scope] or None
        elif scope in global_ov:
            source = "global"
            effective = global_ov[scope] or None
        else:
            source = "settings"
            effective = settings_value

        result[scope] = {
            "effective": effective,
            "source": source,
            "settings_value": settings_value,
            "tenant_override": tenant_ov.get(scope),
            "global_override": global_ov.get(scope),
            "disabled": effective is None,
        }
    return result


def invalidate(tenant_id: UUID | None = None) -> None:
    """Drop the cached overrides for *tenant_id*, or the global layer if ``None``.

    Called by :class:`~admin_ops.services.rate_limit_service.RateLimitService`
    after every write so an operator sees the new limit on the next request
    rather than after the TTL.
    """
    if tenant_id is None:
        _cache_delete(_GLOBAL_CACHE_KEY)
    else:
        _cache_delete(_TENANT_CACHE_KEY.format(tenant_id=tenant_id))


# ---------------------------------------------------------------------------
# Counting: the change-impact analysis budget (spec 2026-11-28 §5.2, plan S7.8)
# ---------------------------------------------------------------------------
#
# Everything above resolves a *rate*; nothing counted. The DRF/MCP throttles
# count per caller, which is the wrong dimension for the change-impact analysis:
# one graph walk is a workspace-wide cost (it traverses the workspace graph and
# may spend the tenant's LLM budget), so the budget has to be shared by every
# caller of that workspace rather than multiplied by the number of editors.
#
# ``admin_ops`` is the one place every transport already asks "what rate
# applies", so the counter lives here too instead of in a third mechanism that
# could drift from the configured ceiling. REST and MCP both call
# ``consume_change_impact_analyze_budget`` from the same Layer-2 service, so the
# enforcement is shared by construction (AC-13/AC-25).

#: Throttle scope of the manual change-impact analysis trigger.
CHANGE_IMPACT_ANALYZE_SCOPE: Final = "change_impact_analyze"

#: A forced run may happen at most once per change request per hour (spec §4.6).
#: Deliberately a code constant, not a scope: this is a safety limit of the
#: feature ("re-run on purpose"), not an organisational tuning knob.
CHANGE_IMPACT_FORCE_RATE: Final = "1/hour"

#: Shipped fallback when the scope is not configured (empty value included).
#: The window is *daily* by intent; an operator that stores another period
#: changes the window — documented in ``settings.CHANGE_IMPACT_ANALYZE_RATE``.
CHANGE_IMPACT_ANALYZE_DEFAULT_RATE: Final = "200/day"


class AnalyzeBudgetExceeded(Exception):
    """A workspace or forced-run budget of the analysis trigger is spent.

    Raised instead of returning a bool so the caller cannot silently ignore a
    refusal: the Layer-2 service maps it to
    :class:`application.base.ChangeImpactRateLimitedError` (429
    ``CHANGE_IMPACT_RATE_LIMITED``).

    Attributes:
        dimension: ``"workspace"`` or ``"force"`` — which budget ran out.
        scope: Throttle scope that supplied the limit.
        limit: Number of runs the window allows.
        window_seconds: Length of the window.
        retry_after: Seconds until the oldest counted run leaves the window.
    """

    def __init__(
        self,
        *,
        dimension: str,
        scope: str,
        limit: int,
        window_seconds: int,
        retry_after: float,
    ) -> None:
        self.dimension = dimension
        self.scope = scope
        self.limit = limit
        self.window_seconds = window_seconds
        self.retry_after = retry_after
        super().__init__(
            f"The change-impact analysis budget for this {dimension} is "
            f"exhausted ({limit} per {window_seconds}s). Retry in "
            f"{int(retry_after)}s."
        )


def _parse_rate(rate: str) -> tuple[int, int] | None:
    """Parse ``"<count>/<period>"`` into ``(count, seconds)`` or ``None``.

    Reuses DRF's parser (imported lazily: this module is imported by the MCP
    transport before Django settings are fully ready in some test paths) so a
    rate string means the same thing here as in a throttle.
    """
    from rest_framework.throttling import SimpleRateThrottle

    try:
        num_requests, duration = SimpleRateThrottle.parse_rate(None, rate)
    except (ValueError, TypeError):
        logger.warning(
            "rate_limits: unparseable rate %r for scope %r; budget not enforced",
            rate,
            CHANGE_IMPACT_ANALYZE_SCOPE,
        )
        return None
    if not num_requests or not duration:
        return None
    return int(num_requests), int(duration)


def _consume_window(
    key: str, *, limit: int, duration: int, dimension: str, scope: str
) -> None:
    """Count one run in a cache-backed sliding window, or raise.

    The window is the same shape ``SimpleRateThrottle`` uses (a list of
    timestamps of the runs still inside the period), but the key is ours: the
    dimension is the workspace, not the caller.

    Fail-open on a cache error, exactly like the throttles in
    ``rest_api.throttling`` (see its module docstring): a Redis blip must not
    turn a feature request into a 500, and the DML quotas, RBAC and item
    permissions are enforced independently.
    """
    now = time.time()
    try:
        history = [
            stamp for stamp in cache.get(key, []) if stamp > now - duration
        ]
    except Exception:  # noqa: BLE001 - documented fail-open policy
        logger.warning(
            "rate_limits: budget read failed for %s; allowing the run", key,
            exc_info=True,
        )
        return

    if len(history) >= limit:
        oldest = min(history)
        raise AnalyzeBudgetExceeded(
            dimension=dimension,
            scope=scope,
            limit=limit,
            window_seconds=duration,
            retry_after=max(1.0, duration - (now - oldest)),
        )

    history.append(now)
    try:
        cache.set(key, history, duration)
    except Exception:  # noqa: BLE001 - a failed write must not fail the request
        logger.warning(
            "rate_limits: budget write failed for %s; allowing the run", key,
            exc_info=True,
        )


def consume_change_impact_analyze_budget(
    *,
    tenant_id: UUID,
    workspace_id: UUID,
    force_cr_id: UUID | None = None,
) -> None:
    """Count one manual analysis run against the workspace and forced-run budgets.

    Args:
        tenant_id: Tenant of the change request (part of every cache key).
        workspace_id: Workspace whose shared budget is charged.
        force_cr_id: Change request id when the caller asked for ``force``. A
            forced run additionally charges its own 1/hour bucket; ``None``
            leaves that bucket untouched.

    Raises:
        AnalyzeBudgetExceeded: The workspace budget or the forced-run budget is
            spent.
    """
    from django.conf import settings as django_settings

    configured = (
        django_settings.REST_FRAMEWORK.get("DEFAULT_THROTTLE_RATES", {}).get(
            CHANGE_IMPACT_ANALYZE_SCOPE
        )
        or CHANGE_IMPACT_ANALYZE_DEFAULT_RATE
    )
    rate = (
        resolve_rate(
            CHANGE_IMPACT_ANALYZE_SCOPE, tenant_id=tenant_id, default=configured
        )
        or CHANGE_IMPACT_ANALYZE_DEFAULT_RATE
    )
    parsed = _parse_rate(rate)
    if parsed is not None:
        limit, duration = parsed
        _consume_window(
            f"throttle:{CHANGE_IMPACT_ANALYZE_SCOPE}:workspace:{tenant_id}:{workspace_id}",
            limit=limit,
            duration=duration,
            dimension="workspace",
            scope=CHANGE_IMPACT_ANALYZE_SCOPE,
        )

    if force_cr_id is None:
        return
    forced = _parse_rate(CHANGE_IMPACT_FORCE_RATE)
    if forced is None:  # pragma: no cover - the constant is a valid rate
        return
    limit, duration = forced
    _consume_window(
        f"throttle:{CHANGE_IMPACT_ANALYZE_SCOPE}:force:{tenant_id}:{force_cr_id}",
        limit=limit,
        duration=duration,
        dimension="force",
        scope=CHANGE_IMPACT_ANALYZE_SCOPE,
    )

