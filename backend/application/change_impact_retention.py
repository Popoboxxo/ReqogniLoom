"""Retention/GC of change-impact runs (spec §4.2.3/§5.2, plan S7.9).

Rationale
---------
Every structured analysis persists a :class:`ChangeImpactRun` with its findings
and effect chains. Left alone the tables grow without bound (spec §5.2:
"letzte 20 Läufe pro CR bzw. TTL"). This module is the single place that
deletes them.

The purge rule
--------------
A run is deleted only when **both** bounds allow it — the keep-last bound and
the TTL bound — and only when nothing protects it::

    delete  <=>  rank_from_newest >= keep_last        (beyond the newest N of its CR)
              AND created_at < now - ttl_days         (older than the TTL)
              AND NOT protected(run)

The two bounds are deliberately conjunctive ("safest rule"): an old run that is
still among the newest N stays, and a run beyond the newest N but younger than
the TTL stays too. A non-positive ``keep_last``/``ttl_days`` disables *that*
bound; because both must hold, a disabled bound therefore deletes nothing —
the conservative reading of "0 = off".

"Newest" is ordered by ``(created_at DESC, id DESC)``, the same deterministic
order the spec uses for the "last run" read (spec §4.2.3).

``protected(run)`` is true when **any** of:

* ``pinned = true`` (a human deliberately protected the run),
* a :class:`ChangeRequest` carries it in ``summary_run_id`` — the extended-rigor
  gate compares against it,
* a :class:`ChangeRequest` carries it in ``truncation_waiver_run_id`` — the
  waiver evidence must stay auditable,
* a :class:`ChangeImpactFinding` or :class:`ChangeImpactChain` points at it via
  ``inherited_from_run_id`` (disposition provenance),
* one of its findings is decided (``disposition != "open"`` or
  ``decided_by IS NOT NULL``),
* one of its chains carries an override or a decision
  (``disposition IS NOT NULL`` or ``decided_by IS NOT NULL``).

Deletion goes through the ORM, so findings and chains are cascaded by Django's
collector (and the DB's ``ON DELETE CASCADE``). A run that is deleted also
drops out of the idempotency unique, which is intended: a historical run is not
a current verdict.

Tenant scope
------------
Retention is a beat task with no tenant of its own, so the purge iterates every
tenant and arms both isolation layers (:func:`armed_tenant`) before the first
query of that tenant (ADR-03). Nothing ever leaks across tenants.

leaf_id : COMP-AS-021
req_id  : REQ-216
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from application.change_impact_async import armed_tenant
from application.models import (
    ChangeImpactChain,
    ChangeImpactFinding,
    ChangeImpactRun,
    ChangeRequest,
)

logger = logging.getLogger(__name__)

#: Runs kept per change request regardless of age (spec §5.2).
DEFAULT_KEEP_LAST = 20

#: Runs older than this many days are deletable once beyond ``keep_last``.
DEFAULT_TTL_DAYS = 180


def retention_enabled() -> bool:
    """Return whether the retention job is switched on (default: on)."""
    return bool(getattr(settings, "CHANGE_IMPACT_RETENTION_ENABLED", True))


def _setting_int(name: str, fallback: int) -> int:
    """Read an integer setting, falling back on garbage values.

    Beat tasks must never fail on a malformed setting; a bad value degrades to
    the documented default (``timezone``/``int`` conversion can raise here).
    """
    try:
        return int(getattr(settings, name, fallback))
    except (TypeError, ValueError):
        return fallback


def keep_last_setting() -> int:
    """Return ``CHANGE_IMPACT_RETENTION_KEEP_LAST`` (``<= 0`` = bound off)."""
    return _setting_int("CHANGE_IMPACT_RETENTION_KEEP_LAST", DEFAULT_KEEP_LAST)


def ttl_days_setting() -> int:
    """Return ``CHANGE_IMPACT_RETENTION_TTL_DAYS`` (``<= 0`` = bound off)."""
    return _setting_int("CHANGE_IMPACT_RETENTION_TTL_DAYS", DEFAULT_TTL_DAYS)


def empty_summary(*, enabled: bool) -> dict[str, Any]:
    """Return the zeroed summary dict (also the "off" and "no-op" answer)."""
    return {
        "enabled": enabled,
        "tenants": 0,
        "scanned_runs": 0,
        "candidates": 0,
        "runs": 0,
        "findings": 0,
        "chains": 0,
        "kept_recent": 0,
        "kept_fresh": 0,
        "kept_protected": 0,
    }


def _protected_run_ids() -> set[UUID]:
    """Return every run id the current tenant's data says must survive.

    Six narrow queries instead of a per-run check: the protected set is small
    (pins, gate/waiver references, carried-over dispositions) and computing it
    once per tenant keeps the purge linear in the number of runs.
    """
    protected: set[UUID] = set(
        ChangeImpactRun.objects.filter(pinned=True).values_list("id", flat=True)
    )
    protected.update(
        ChangeRequest.objects.filter(summary_run_id__isnull=False).values_list(
            "summary_run_id", flat=True
        )
    )
    protected.update(
        ChangeRequest.objects.filter(
            truncation_waiver_run_id__isnull=False
        ).values_list("truncation_waiver_run_id", flat=True)
    )
    protected.update(
        ChangeImpactFinding.objects.filter(
            inherited_from_run_id__isnull=False
        ).values_list("inherited_from_run_id", flat=True)
    )
    protected.update(
        ChangeImpactChain.objects.filter(
            inherited_from_run_id__isnull=False
        ).values_list("inherited_from_run_id", flat=True)
    )
    protected.update(
        ChangeImpactFinding.objects.filter(
            ~Q(disposition=ChangeImpactFinding.Disposition.OPEN)
            | Q(decided_by__isnull=False)
        ).values_list("run_id", flat=True)
    )
    protected.update(
        ChangeImpactChain.objects.filter(
            Q(disposition__isnull=False) | Q(decided_by__isnull=False)
        ).values_list("finding__run_id", flat=True)
    )
    return protected


def _delete_runs(run_ids: Iterable[UUID]) -> dict[str, int]:
    """Delete the given runs and return the cascaded child counts.

    Child rows are counted *before* the delete because the ORM collector does
    not report per-model counts in a shape this module can rely on.
    """
    ids = list(run_ids)
    if not ids:
        return {"runs": 0, "findings": 0, "chains": 0}
    finding_ids = list(
        ChangeImpactFinding.objects.filter(run_id__in=ids).values_list(
            "id", flat=True
        )
    )
    chains = ChangeImpactChain.objects.filter(finding_id__in=finding_ids).count()
    with transaction.atomic():
        ChangeImpactRun.objects.filter(id__in=ids).delete()
    return {"runs": len(ids), "findings": len(finding_ids), "chains": chains}


def _purge_tenant(*, cutoff: datetime, keep_last: int, summary: dict[str, Any]) -> None:
    """Apply the purge rule to the currently armed tenant, mutating ``summary``."""
    protected = _protected_run_ids()
    change_request_ids = (
        ChangeImpactRun.objects.order_by()
        .values_list("change_request_id", flat=True)
        .distinct()
    )
    for change_request_id in change_request_ids.iterator():
        rows = list(
            ChangeImpactRun.objects.filter(change_request_id=change_request_id)
            .order_by("-created_at", "-id")
            .values_list("id", "created_at")
        )
        summary["scanned_runs"] += len(rows)
        doomed: list[UUID] = []
        for index, (run_id, created_at) in enumerate(rows):
            if index < keep_last:
                summary["kept_recent"] += 1
                continue
            # TTL bound: created_at == cutoff is *not* older than the TTL.
            if created_at >= cutoff:
                summary["kept_fresh"] += 1
                continue
            if run_id in protected:
                summary["kept_protected"] += 1
                continue
            doomed.append(run_id)
        if not doomed:
            continue
        summary["candidates"] += len(doomed)
        deleted = _delete_runs(doomed)
        summary["runs"] += deleted["runs"]
        summary["findings"] += deleted["findings"]
        summary["chains"] += deleted["chains"]


def purge_runs(
    *,
    now: datetime | None = None,
    keep_last: int | None = None,
    ttl_days: int | None = None,
) -> dict[str, Any]:
    """Delete old, unprotected change-impact runs (spec §4.2.3, plan S7.9).

    Args:
        now: Reference instant for the TTL bound; defaults to ``timezone.now()``.
        keep_last: Runs kept per change request regardless of age. Defaults to
            ``CHANGE_IMPACT_RETENTION_KEEP_LAST`` (20). ``<= 0`` disables the
            bound, which (both bounds being required) deletes nothing.
        ttl_days: A run must be older than this to be deletable. Defaults to
            ``CHANGE_IMPACT_RETENTION_TTL_DAYS`` (180). ``<= 0`` disables the
            bound, which deletes nothing.

    Returns:
        Summary dict with ``enabled`` and the counters ``tenants``,
        ``scanned_runs``, ``candidates``, ``runs``, ``findings``, ``chains``,
        ``kept_recent``, ``kept_fresh`` and ``kept_protected``.

    The call is idempotent: a second run over unchanged data deletes nothing and
    returns all-zero counters. It is a no-op when
    ``CHANGE_IMPACT_RETENTION_ENABLED`` is off.
    """
    if not retention_enabled():
        logger.info("change-impact retention is disabled; nothing purged")
        return empty_summary(enabled=False)

    keep = keep_last_setting() if keep_last is None else int(keep_last)
    ttl = ttl_days_setting() if ttl_days is None else int(ttl_days)
    if keep <= 0 or ttl <= 0:
        logger.info(
            "change-impact retention: bound disabled (keep_last=%s, ttl_days=%s); "
            "nothing purged",
            keep,
            ttl,
        )
        return empty_summary(enabled=True)

    from persistence.models import Tenant

    moment = now or timezone.now()
    cutoff = moment - timedelta(days=ttl)
    summary = empty_summary(enabled=True)

    for tenant_id in Tenant.objects.order_by().values_list("id", flat=True).iterator():
        summary["tenants"] += 1
        before = summary["runs"]
        with armed_tenant(tenant_id):
            _purge_tenant(cutoff=cutoff, keep_last=keep, summary=summary)
        if summary["runs"] > before:
            logger.info(
                "change-impact retention: %d run(s) deleted (tenant=%s)",
                summary["runs"] - before,
                tenant_id,
            )
    return summary


__all__ = [
    "DEFAULT_KEEP_LAST",
    "DEFAULT_TTL_DAYS",
    "empty_summary",
    "keep_last_setting",
    "purge_runs",
    "retention_enabled",
    "ttl_days_setting",
]
