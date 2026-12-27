"""
COMP-AS-016 DomainEventBus — Transactional Outbox + Subscriber Dispatch.

leaf_id : COMP-AS-016
req_id  : REQ-L2-AS-029, REQ-L2-AS-019, REQ-L2-AS-017

Publishes typed Domain-Events via the Transactional Outbox pattern:
  1. Caller invokes DomainEventBus.publish(event) inside an atomic block.
  2. publish() INSERTs the row into DomainEventOutbox *in that same
     transaction* — the mutation and its event commit or roll back together.
  3. An async worker (poll_and_dispatch) claims outbox rows, dispatches them to
     registered subscribers, and marks them published.

Two properties are load-bearing here and were both broken before SA-02/SA-04:

  * **The outbox INSERT must be in the caller's transaction, not in an
    ``on_commit`` hook** (SA-02). ``on_commit`` runs *after* COMMIT, so a
    process crash, a lost DB connection or an OOM kill in that window
    committed the mutation and silently dropped the event forever. The old
    code additionally swallowed insert failures, which turned a DB error into
    permanent, unlogged-at-the-caller event loss. That is the exact failure
    the Transactional Outbox pattern exists to prevent, so the insert now
    happens inline and is allowed to fail the caller's transaction.

  * **Subscriber dispatch must NOT run inside the claim transaction**
    (SA-04). Subscribers do external I/O — WebhookDispatcher performs up to 5
    HTTP POSTs with 10s timeouts plus 15s of back-off sleeps, i.e. ~65s per
    subscription — and holding a ``SELECT FOR UPDATE`` row lock plus an idle
    Postgres transaction for that long stalls the 5s poll cycle and every peer
    worker behind it. Dispatch therefore happens between two short
    transactions: claim, dispatch, write back.

Both properties only hold when the *caller* has a transaction open. A
producer that publishes without one (a service method missing its
``@atomic_transaction`` wrapper) autocommits its outbox row: the event
survives, but it is bound to no mutation. That condition is counted as
``outbox_unbound_publish_count`` (see :mod:`application.event_bus_metrics`)
and reported once per process plus a periodic summary — issue #1438 turned
the previous per-occurrence warning into a 1879-line log flood during
``manage.py seed_toothbrush``.

Interface contracts implemented:
  IF-AS-INT-009..017  — incoming event publications from domain services
  IF-AS-INT-013,014   — outgoing async subscriber dispatch

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-016_DomainEventBus/
      L3_COMP-AS-016_DomainEventBus_Architecture.md
"""
from __future__ import annotations

import atexit
import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from application import event_bus_metrics
from application.models import DomainEventDLQ, DomainEventOutbox
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.tenancy import TenantContext

logger = logging.getLogger(__name__)


class UnresolvedTenantError(RuntimeError):
    """A tenant could not be resolved for an ``as_*`` write under enforcement.

    Raised by :meth:`DomainEventBus.publish` when ``RLS_AS_ENFORCED`` is on and
    neither the armed request tenant nor the ``workspace_id -> pl_workspace``
    relation yields a tenant. Failing here (rather than inserting a NULL-tenant
    row) is deliberate: under the armed policy a NULL-tenant row is invisible to
    the poller, i.e. the event would be silently dropped (#1183 / A4).
    """


class TenantMismatchError(UnresolvedTenantError):
    """An armed request tenant disagrees with the event workspace's tenant (#1183, F2).

    Subclasses :class:`UnresolvedTenantError` so existing fail-closed handlers
    catch it too, while callers that care can distinguish a *misattribution*
    from a *lookup miss*. Raised by :meth:`DomainEventBus.publish` only while
    ``RLS_AS_ENFORCED`` is on: the workspace relation is the authoritative
    tenant source, so a session armed to a different tenant must not stamp the
    row with that (wrong) tenant.
    """


def _workspace_tenant_id(workspace_id: Any) -> UUID | None:
    """Return ``workspace_id -> pl_workspace.tenant_id`` or ``None``.

    Best-effort: a failure here (the relation is RLS-hidden, there is no DB in
    a unit test, or the workspace does not exist) yields ``None`` and lets the
    caller decide. Under enforcement a hidden workspace is a *signal* — the
    armed tenant does not own it — so the caller fails closed rather than
    guessing.
    """
    try:
        from persistence.models import Workspace

        return (
            Workspace.unscoped.filter(id=workspace_id)
            .values_list("tenant_id", flat=True)
            .first()
        )
    except Exception:  # noqa: BLE001 — best-effort; callers fail closed on ON.
        logger.debug(
            "DomainEventBus: tenant lookup for workspace %s failed",
            workspace_id,
            exc_info=True,
        )
        return None


def _resolve_emission_tenant_id(workspace_id: Any) -> UUID | None:
    """Resolve the tenant to stamp on a new outbox row (#1183 / A4 + F2).

    The **workspace relation is authoritative**: ``pl_workspace.tenant_id`` is
    the tenant the event actually belongs to. The armed request tenant is only
    an optimisation when the two agree; it is never trusted blindly.

    Order of authority:

    1. DEFAULT OFF (``RLS_AS_ENFORCED`` unset) — unchanged pre-#1183 behaviour:
       the armed request tenant wins, without a DB round-trip; otherwise fall
       back to ``workspace_id -> pl_workspace.tenant_id``.
    2. ENFORCEMENT ON — resolve the workspace tenant. If an armed session tenant
       disagrees with it, :class:`TenantMismatchError` is raised (fail closed):
       stamping the armed tenant would attribute the event to the wrong tenant,
       and stamping the workspace tenant would fail the policy's ``WITH CHECK``
       against ``app.current_tenant``. If the workspace tenant cannot be
       resolved at all, ``None`` is returned and :meth:`DomainEventBus.publish`
       raises :class:`UnresolvedTenantError` (covers a foreign/hidden workspace
       and a genuinely missing one).

    Returns ``None`` only when no tenant can be attributed.
    """
    armed = TenantContext.get_tenant() if TenantContext.is_set() else None

    # DEFAULT OFF: byte-for-byte the pre-#1183 behaviour, no DB round-trip when
    # a request tenant is already armed.
    if armed is not None and not _enforcement_enabled():
        return armed

    workspace_tenant = _workspace_tenant_id(workspace_id)

    if workspace_tenant is None:
        # Nothing authoritative to attribute the event to. Under enforcement
        # this includes a workspace hidden by RLS because the armed tenant does
        # not own it — never stamp the armed tenant in that case.
        if _enforcement_enabled():
            return None
        return armed

    if _enforcement_enabled() and armed is not None and armed != workspace_tenant:
        raise TenantMismatchError(
            f"DomainEventBus: armed request tenant {armed} does not own event "
            f"workspace {workspace_id} (tenant {workspace_tenant}); refusing to "
            "stamp a cross-tenant attribution while RLS_AS_ENFORCED is on."
        )

    return workspace_tenant


# ---------------------------------------------------------------------------
# Domain-Event dataclass (typed carrier)
# ---------------------------------------------------------------------------


@dataclass
class DomainEvent:
    """Typed domain event carrier (REQ-L3-DEB-003).

    All fields required for outbox persistence and subscriber routing.
    """

    event_type: str                     # One of DomainEventOutbox.EventType values
    entity_id: UUID                     # Primary entity affected
    workspace_id: UUID                  # Tenant/workspace isolation
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: UUID = field(default_factory=uuid4)
    #: Tenant anchor stamped on the outbox row (A4/#1183). Producers leave it
    #: unset; ``_process_one`` fills it from the row it claimed, so a subscriber
    #: gets the dispatch context's tenant instead of having to re-derive it
    #: (which would mean an unscoped read of the outbox). Deliberately NOT part
    #: of :meth:`to_dict`: the stored payload and the webhook body keep their
    #: shape, and tenant identity is not handed to external consumers.
    tenant_id: UUID | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialise for outbox payload field."""
        return {
            **self.payload,
            "event_id": str(self.event_id),
            "event_type": self.event_type,
            "entity_id": str(self.entity_id),
            "workspace_id": str(self.workspace_id),
        }


# ---------------------------------------------------------------------------
# Subscriber registry
# ---------------------------------------------------------------------------


class SubscriberRegistry:
    """Thread-safe registry mapping event_type → [callable].

    REQ-L3-DEB-005: dynamic registration, event-type-based filtering,
    multiple subscribers per type.
    """

    def __init__(self) -> None:
        self._registry: dict[str, list[Callable[[DomainEvent], None]]] = {}
        self._lock = threading.Lock()

    def register(self, event_type: str, subscriber: Callable[[DomainEvent], None]) -> None:
        """Register *subscriber* for *event_type*."""
        with self._lock:
            self._registry.setdefault(event_type, [])
            if subscriber not in self._registry[event_type]:
                self._registry[event_type].append(subscriber)

    def unregister(self, event_type: str, subscriber: Callable[[DomainEvent], None]) -> None:
        """Remove *subscriber* from *event_type* list (no-op if not registered)."""
        with self._lock:
            if event_type in self._registry:
                try:
                    self._registry[event_type].remove(subscriber)
                except ValueError:
                    pass

    def get_subscribers(self, event_type: str) -> list[Callable[[DomainEvent], None]]:
        """Return a snapshot list of subscribers for *event_type*."""
        with self._lock:
            return list(self._registry.get(event_type, []))

    def all_subscribers(self) -> dict[str, list[Callable[[DomainEvent], None]]]:
        """Return a copy of the full registry (for monitoring)."""
        with self._lock:
            return {k: list(v) for k, v in self._registry.items()}


# ---------------------------------------------------------------------------
# Unbound-publish accounting and dispatch nudging (issue #1438)
# ---------------------------------------------------------------------------

#: The warning the bus emitted for every publish outside a transaction. Kept
#: verbatim so existing log greps keep working; the throttle below only
#: decides HOW OFTEN it is emitted, never what it says.
UNBOUND_PUBLISH_WARNING = (
    "DomainEventBus: publish() called outside a transaction "
    "(event %s type=%s) — the outbox row is not atomically bound "
    "to any mutation"
)

#: Appended to the first warning of a process: the reader has to know that
#: the flood that used to follow is now counted instead of logged.
UNBOUND_PUBLISH_WARNING_SUFFIX = (
    " — further occurrences are counted, not logged "
    "(see the outbox_unbound_publish_count metric)"
)

#: Cache key of the short-lived flag that rate-limits the on-commit dispatch
#: nudge. ``cache.add`` returns True only when the key did not exist yet, so
#: at most one Celery message is enqueued per interval — a bulk producer (the
#: ``seed_toothbrush`` run creates ~1900 links) cannot flood the broker.
OUTBOX_DISPATCH_NUDGE_KEY = "outbox:dispatch:nudge"

#: Default suppression window of the dispatch nudge, in seconds. Mirrors the
#: beat interval of ``application.dispatch_outbox_events`` (5 s), so the nudge
#: can never enqueue more messages than the beat task would have run anyway.
DEFAULT_DISPATCH_NUDGE_INTERVAL_SECONDS = 5

#: Default number of unbound publishes between two compact summary lines.
DEFAULT_UNBOUND_WARN_SUMMARY_INTERVAL = 1000

#: Guards the "exit summary already registered" flag.
_exit_summary_lock = threading.Lock()
_exit_summary_registered = False


def _unbound_summary_interval() -> int:
    """Return how many unbound publishes pass between two summary lines.

    ``0`` disables the periodic summary entirely (only the first warning and
    the process-exit summary remain).
    """
    try:
        return max(
            0,
            int(
                getattr(
                    settings,
                    "OUTBOX_UNBOUND_WARN_SUMMARY_INTERVAL",
                    DEFAULT_UNBOUND_WARN_SUMMARY_INTERVAL,
                )
            ),
        )
    except Exception:  # noqa: BLE001 - a config problem must not break a publish
        logger.debug(
            "DomainEventBus: unreadable OUTBOX_UNBOUND_WARN_SUMMARY_INTERVAL",
            exc_info=True,
        )
        return DEFAULT_UNBOUND_WARN_SUMMARY_INTERVAL


def _format_type_breakdown(counts: dict[str, int]) -> str:
    """Render ``{event_type: count}`` as ``Type=12, Other=3`` (busiest first)."""
    if not counts:
        return "none"
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ", ".join(f"{name}={count}" for name, count in ordered)


def _window_phrase(window_seconds: int) -> str:
    """Render the decay window of the counter for a human-readable log line.

    The count is bounded by the window, so "so far" alone would be wrong: it
    would imply the number can only grow. With the decay disabled (window 0)
    the count really is monotonic, and the phrase says so.
    """
    if window_seconds <= 0:
        return "so far (no decay window configured)"
    return f"in the last {window_seconds} s"


def _report_unbound_publish(event: DomainEvent) -> None:
    """Count — and, throttled, log — a publish that ran outside a transaction.

    Issue #1438: the bus used to emit one WARNING per occurrence. The
    ``seed_toothbrush`` run created 1879 links and therefore produced 1879
    identical warning lines, which buried every other message in the log.
    Now:

    * the FIRST unbound publish of a process is reported in full (the original
      wording, plus a pointer to the counter),
    * every Nth publish (N = ``OUTBOX_UNBOUND_WARN_SUMMARY_INTERVAL``) logs a
      compact summary with the running count and the per-type breakdown,
    * everything in between is a DEBUG line, i.e. invisible at the default
      log level.

    The count is bounded by the counter's decay window
    (``OUTBOX_UNBOUND_COUNTER_TTL``), so every summary carries the window
    length next to the number: a reader must be able to tell how long a
    non-zero count stays relevant.

    The "first occurrence" decision is process-local (see
    ``application.event_bus_metrics``): the shared cache counter must not
    decide whether THIS process has already spoken.
    """
    total = event_bus_metrics.increment_unbound_publish(event.event_type)
    window = event_bus_metrics.counter_window_seconds()

    if event_bus_metrics.mark_unbound_publish_reported():
        _register_exit_summary()
        logger.warning(
            UNBOUND_PUBLISH_WARNING + UNBOUND_PUBLISH_WARNING_SUFFIX,
            event.event_id,
            event.event_type,
        )
        return

    interval = _unbound_summary_interval()
    if interval > 0 and total and total % interval == 0:
        logger.warning(
            "DomainEventBus: publish() outside transaction: %d events %s "
            "(types: %s) — outbox_unbound_publish_count=%d "
            "outbox_unbound_publish_window_seconds=%d",
            total,
            _window_phrase(window),
            _format_type_breakdown(
                event_bus_metrics.unbound_publish_counts_by_type()
            ),
            total,
            window,
        )
        return

    logger.debug(
        "DomainEventBus: publish() called outside a transaction "
        "(event %s type=%s) — counted, not logged "
        "(outbox_unbound_publish_count=%d "
        "outbox_unbound_publish_window_seconds=%d)",
        event.event_id,
        event.event_type,
        total,
        window,
    )


def _register_exit_summary() -> None:
    """Register the process-exit summary hook (once per process)."""
    global _exit_summary_registered
    with _exit_summary_lock:
        if _exit_summary_registered:
            return
        _exit_summary_registered = True
    try:
        atexit.register(_log_unbound_publish_exit_summary)
    except Exception:  # noqa: BLE001 - a missing summary must not break a publish
        logger.debug(
            "DomainEventBus: could not register the exit summary hook",
            exc_info=True,
        )


def _log_unbound_publish_exit_summary() -> None:
    """Log one summary line for the unbound publishes seen in this process.

    Never raises: this runs during interpreter shutdown, where the logging
    machinery itself may already be torn down.
    """
    try:
        if not getattr(settings, "OUTBOX_UNBOUND_SUMMARY_ON_EXIT", True):
            return
        run_count = event_bus_metrics.unbound_publish_run_count()
        if not run_count:
            return
        window = event_bus_metrics.counter_window_seconds()
        logger.warning(
            "DomainEventBus: publish() outside transaction: %d events %s "
            "(types: %s) — outbox_unbound_publish_count=%d "
            "outbox_unbound_publish_window_seconds=%d",
            run_count,
            _window_phrase(window),
            _format_type_breakdown(
                event_bus_metrics.unbound_publish_run_counts_by_type()
            ),
            event_bus_metrics.unbound_publish_count(),
            window,
        )
    except Exception:  # noqa: BLE001 - shutdown must never raise
        # Logging can fail during interpreter shutdown, so there is nothing
        # left to report here.
        return


def _dispatch_nudge_interval_seconds() -> int:
    """Return the suppression window of the dispatch nudge, in seconds.

    Derived from the beat schedule of ``application.dispatch_outbox_events``
    so the nudge can never enqueue more messages than the beat task would
    have run in the same window.
    """
    try:
        entry = (getattr(settings, "CELERY_BEAT_SCHEDULE", {}) or {}).get(
            "dispatch-outbox-events"
        ) or {}
        schedule = entry.get("schedule")
        total_seconds = getattr(schedule, "total_seconds", None)
        if callable(total_seconds):
            return max(1, int(total_seconds()))
    except Exception:  # noqa: BLE001 - a config problem must not break a commit
        logger.debug(
            "DomainEventBus: unreadable outbox beat schedule", exc_info=True
        )
    return DEFAULT_DISPATCH_NUDGE_INTERVAL_SECONDS


def _claim_dispatch_nudge() -> bool:
    """Return True when this caller may enqueue a dispatch nudge.

    Uses the cache as a short-lived flag: ``cache.add`` returns True only
    when the key did not exist yet, so at most one Celery message is enqueued
    per interval. Fails OPEN (a cache outage still triggers the nudge): the
    nudge is a pure latency optimisation, the beat task drains the outbox
    anyway, and in the realistic outage (Redis down) the Celery broker is down
    as well — so the trigger is harmless and the commit is never blocked.
    """
    try:
        return bool(
            cache.add(
                OUTBOX_DISPATCH_NUDGE_KEY,
                1,
                timeout=_dispatch_nudge_interval_seconds(),
            )
        )
    except Exception:  # noqa: BLE001 - fail open, see docstring
        logger.debug(
            "DomainEventBus: dispatch-nudge rate limiter unavailable",
            exc_info=True,
        )
        return True


def _nudge_outbox_dispatch() -> None:
    """Ask the worker to drain the outbox right after the commit.

    Never raises: a nudge failure must not break the caller's commit.
    """
    try:
        if not _claim_dispatch_nudge():
            return
        from application.tasks import dispatch_outbox_events

        dispatch_outbox_events.delay()
    except Exception:  # noqa: BLE001 - a nudge failure must never break a commit
        logger.warning(
            "DomainEventBus: on-commit outbox dispatch nudge failed — the beat "
            "task drains the outbox within its interval anyway",
            exc_info=True,
        )


def _schedule_dispatch_nudge() -> None:
    """Register the on-commit dispatch nudge (setting-gated, default OFF).

    The outbox INSERT stays inline in the mutation's transaction (SA-02) and
    the subscriber dispatch already happens strictly AFTER commit and outside
    any transaction (SA-04: the poller claims in one transaction and dispatches
    outside it). The hook is therefore a pure LATENCY optimisation — the ≤5 s
    beat interval becomes ~0 s — and NOT an atomicity mechanism.

    It is off by default because enabling it costs one Celery message per
    mutating transaction, and with ``CELERY_TASK_ALWAYS_EAGER=True`` (the test
    settings) the poller would run inline inside the commit hook.
    """
    if not getattr(settings, "OUTBOX_DISPATCH_ON_COMMIT", False):
        return
    try:
        if not transaction.get_connection().in_atomic_block:
            return
        # Registered AFTER the outbox INSERT (never instead of it).
        transaction.on_commit(_nudge_outbox_dispatch)
    except Exception:  # noqa: BLE001 - a nudge failure must never break a commit
        logger.debug(
            "DomainEventBus: could not register the on-commit dispatch nudge",
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# DomainEventBus Singleton
# ---------------------------------------------------------------------------


class DomainEventBus:
    """Central event-bus engine (Singleton pattern, thread-safe).

    COMP-AS-016. Producers call publish(); the outbox INSERT runs inline in
    the caller's own transaction (SA-02) so that a TX rollback prevents the
    event just as it prevents the mutation — a ``transaction.on_commit`` hook
    could not offer that guarantee (see module docstring above).

    The OutboxPoller worker polls DomainEventOutbox and dispatches to subscribers.
    This class also exposes a dispatch_to_subscribers() method for use by the
    worker.

    ADR-L3-DEB-01 (Transactional Outbox). ADR-L3-DEB-02 (post_commit hook) is
    superseded by SA-02 — see the docstring note in that architecture doc.
    """

    _instance: DomainEventBus | None = None
    _lock = threading.Lock()

    def __new__(cls) -> DomainEventBus:
        with cls._lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                inst._registry = SubscriberRegistry()  # type: ignore[attr-defined]
                cls._instance = inst
        return cls._instance  # type: ignore[return-value]

    def publish(self, event: DomainEvent) -> None:
        """Persist *event* to the outbox inside the caller's transaction.

        Must be called inside an active ``transaction.atomic()`` block. The
        INSERT into ``DomainEventOutbox`` runs there and then, so the event row
        and the mutation that produced it share one fate: both commit, or
        neither does.

        SA-02 — this used to defer the INSERT to a ``transaction.on_commit``
        hook. That is *not* the transactional-outbox pattern: ``on_commit``
        callbacks fire after COMMIT has already returned, so anything that kills
        the process in that window (crash, OOM, SIGKILL during a deploy, a
        dropped DB connection) leaves a committed mutation with no event and no
        trace of one. Writing the row inline closes that window entirely; the
        rollback guarantee is unchanged, because a rolled-back transaction takes
        the outbox row with it.

        Raises:
            Exception: whatever the INSERT raises. Deliberately **not**
                swallowed. Inside an atomic block a failed statement has already
                poisoned the transaction — continuing would only surface later
                as ``TransactionManagementError`` — and, more importantly, an
                outbox row that cannot be written means the guarantee this
                method exists to provide cannot be met, so the caller's mutation
                must not commit either. (The previous implementation logged and
                swallowed, converting a DB error into silent event loss.)

        REQ-L3-DEB-002, REQ-L2-AS-029: atomic binding to the mutating
        transaction.
        """
        if not transaction.get_connection().in_atomic_block:
            # Not fatal — the INSERT below simply autocommits, which is the same
            # thing the old on_commit path did outside an atomic block (Django
            # runs the callback immediately there). It does mean this particular
            # event is not atomically bound to anything, so it is worth seeing.
            #
            # Issue #1438: the observation used to be one WARNING per
            # occurrence, which a bulk producer (the seed creates ~1900 links)
            # turned into a log flood. The condition is now counted
            # (outbox_unbound_publish_count, bounded by the counter's decay
            # window) and only reported once per process plus a periodic
            # summary.
            _report_unbound_publish(event)

        # DomainEventOutbox is imported at module level to allow test mocking.
        #
        # #1183 / A4: stamp the tenant anchor at emission time. The staged
        # ``as_*`` policy's WITH CHECK compares ``tenant_id`` against the armed
        # ``app.current_tenant`` once ``RLS_AS_ENFORCED=on``; a row left NULL
        # would be invisible to the poller and the event silently dropped. Only
        # fail closed while enforcement is on — with the flag off (the ship
        # default) an unresolvable tenant keeps the pre-#1183 behaviour (NULL,
        # visible under the permissive policy).
        tenant_id = _resolve_emission_tenant_id(event.workspace_id)
        if tenant_id is None and getattr(settings, "RLS_AS_ENFORCED", False):
            raise UnresolvedTenantError(
                "DomainEventBus: cannot resolve a tenant for workspace "
                f"{event.workspace_id} while RLS_AS_ENFORCED is on; refusing "
                "to insert an outbox row that would be invisible under "
                f"enforcement (event {event.event_id})."
            )
        DomainEventOutbox.objects.create(
            event_id=event.event_id,
            event_type=event.event_type,
            workspace_id=event.workspace_id,
            entity_id=event.entity_id,
            payload=event.to_dict(),
            tenant_id=tenant_id,
        )

        # Registered only AFTER the inline INSERT above: the hook is a
        # latency optimisation for the worker, never a replacement for the
        # transactional outbox write (SA-02). Default OFF — see
        # _schedule_dispatch_nudge.
        _schedule_dispatch_nudge()

    def register_subscriber(
        self, event_type: str, subscriber: Callable[[DomainEvent], None]
    ) -> None:
        """Register a subscriber for a given event type (REQ-L3-DEB-005)."""
        self._registry.register(event_type, subscriber)

    def unregister_subscriber(
        self, event_type: str, subscriber: Callable[[DomainEvent], None]
    ) -> None:
        """Deregister a subscriber (REQ-L3-DEB-005)."""
        self._registry.unregister(event_type, subscriber)

    def get_subscriber_registry(self) -> dict[str, list[Callable[[DomainEvent], None]]]:
        """Expose registry snapshot for monitoring (REQ-L3-DEB-010)."""
        return self._registry.all_subscribers()

    def dispatch_to_subscribers(
        self, event: DomainEvent, timeout_seconds: int = 30
    ) -> list[str]:
        """Dispatch *event* to all registered subscribers.

        Called by the OutboxPoller worker after fetching an unpublished event.
        Subscriber failures are logged but do not block other subscribers
        (REQ-L3-DEB-008: graceful degradation) — every subscriber is always
        given a chance to run, even after an earlier one fails.

        Args:
            event: The domain event to dispatch.
            timeout_seconds: Maximum time per subscriber (default 30s).

        Returns:
            Error messages for subscribers that raised, one per failure.
            Empty list means every subscriber succeeded — the caller (
            poll_and_dispatch) uses this to decide whether the event may be
            marked published or must be retried/DLQ'd instead of silently
            losing it (see REQ-L3-DEB-008 vs. at-least-once REQ_072).
        """
        subscribers = self._registry.get_subscribers(event.event_type)
        errors: list[str] = []
        for subscriber in subscribers:
            try:
                start = time.monotonic()
                failure: list[BaseException] = []

                def _run(subscriber=subscriber, failure=failure) -> None:
                    try:
                        subscriber(event)
                    except BaseException as exc:  # noqa: BLE001 - re-raised below
                        failure.append(exc)

                worker = threading.Thread(
                    target=_run,
                    name=f"event-subscriber-{event.event_type}",
                    daemon=True,
                )
                worker.start()
                worker.join(timeout_seconds)
                if worker.is_alive():
                    elapsed = time.monotonic() - start
                    logger.warning(
                        "DomainEventBus: subscriber %s exceeded timeout %.1fs for event %s",
                        subscriber,
                        elapsed,
                        event.event_type,
                    )
                    errors.append(
                        f"{subscriber!r}: timed out after {elapsed:.1f}s"
                    )
                    continue
                if failure:
                    raise failure[0]
            except Exception as exc:
                logger.exception(
                    "DomainEventBus: subscriber %s failed for event %s id=%s",
                    subscriber,
                    event.event_type,
                    event.event_id,
                )
                errors.append(f"{subscriber!r}: {exc}")
        return errors


# ---------------------------------------------------------------------------
# Module-level singleton accessor
# ---------------------------------------------------------------------------

_bus_instance: DomainEventBus | None = None


def get_event_bus() -> DomainEventBus:
    """Return the process-singleton DomainEventBus instance."""
    global _bus_instance
    if _bus_instance is None:
        _bus_instance = DomainEventBus()
    return _bus_instance


def publish_entity_event(
    event_type: str,
    *,
    entity_id: UUID,
    workspace_id: UUID | None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Publish a plain entity event from a write path outside ``ServiceBase``.

    ``ServiceBase._emit_event``/``_make_event`` cover the domain services, but
    the Ext-layer write paths (``diagram``, ``icd``) inherit no service base.
    They still need the same transactional-outbox guarantee, so call this inside
    the mutation's ``transaction.atomic()`` block: the event and the write then
    share one fate (SA-02).

    A ``workspace_id`` of ``None`` (legacy rows without a workspace anchor) is a
    no-op rather than an orphan outbox row: there would be no tenant to index
    the artifact under, and the projector would have to drop it again (O-2).
    """
    if workspace_id is None:
        return
    get_event_bus().publish(
        DomainEvent(
            event_type=str(event_type),
            entity_id=entity_id,
            workspace_id=workspace_id,
            payload=payload or {},
        )
    )


# ---------------------------------------------------------------------------
# Consumer-side idempotency (ADR-014 §4, DATA-09 / finding N3)
# ---------------------------------------------------------------------------

#: How long a subscriber's ``event_id`` dedup marker is retained.
#:
#: The outbox is at-least-once: a worker that dies between claiming a row and
#: writing its outcome leaves ``claimed_at`` set, and the row is redelivered
#: once that claim ages past ``CLAIM_TIMEOUT_SECONDS`` (300 s). The window must
#: therefore comfortably exceed the reclaim delay (and the Celery hard limit it
#: is derived from) so a redelivery always finds the marker. 24 h mirrors the
#: ``Idempotency-Key`` replay window chosen in ADR-014 §3. A genuinely *new*
#: event always carries a fresh ``event_id`` and is never suppressed.
SUBSCRIBER_DEDUP_TTL_SECONDS: int = 24 * 60 * 60

_SUBSCRIBER_DEDUP_KEY_TEMPLATE = "outbox:dedup:{subscriber}:{event_id}"


def _subscriber_dedup_key(subscriber: str, event_id: Any) -> str:
    """Return the dedup-window key for one ``(subscriber, event_id)`` pair."""
    return _SUBSCRIBER_DEDUP_KEY_TEMPLATE.format(
        subscriber=subscriber, event_id=event_id
    )


def subscriber_already_processed(subscriber: str, event_id: Any) -> bool:
    """Return True if *subscriber* already recorded an effect for *event_id*.

    ADR-014 §4 places the idempotency requirement on the consumer: the bus is
    at-least-once, so a subscriber that would write again on redelivery checks
    this marker first. Fails **open** — if the dedup store is unreachable the
    delivery proceeds. At-least-once may then duplicate one effect, but
    silently dropping an event's effect would be strictly worse.
    """
    try:
        return cache.get(_subscriber_dedup_key(subscriber, event_id)) is not None
    except Exception:  # a dedup-store outage must not abort dispatch
        logger.warning(
            "DomainEventBus: dedup lookup failed for subscriber=%s event=%s — "
            "proceeding (at-least-once)",
            subscriber,
            event_id,
            exc_info=True,
        )
        return False


def mark_subscriber_processed(subscriber: str, event_id: Any) -> bool:
    """Claim the dedup marker for ``(subscriber, event_id)``.

    Returns True when this call created the marker (first delivery), False when
    it already existed or the store was unreachable. Callers invoke this
    **after** their effect succeeds — mirroring ``WebhookDispatcher``'s
    success-log receipt — so a crash before the effect leaves no marker and the
    redelivery still runs.
    """
    try:
        return bool(
            cache.add(
                _subscriber_dedup_key(subscriber, event_id),
                timezone.now().isoformat(),
                SUBSCRIBER_DEDUP_TTL_SECONDS,
            )
        )
    except Exception:  # see subscriber_already_processed
        logger.warning(
            "DomainEventBus: dedup claim failed for subscriber=%s event=%s — "
            "effect already applied, a duplicate is possible on redelivery",
            subscriber,
            event_id,
            exc_info=True,
        )
        return False


# ---------------------------------------------------------------------------
# OutboxPoller (worker entry point — called by Celery or Django-Q task)
# ---------------------------------------------------------------------------

#: Publish-failure budget: how many attempts whose dispatch actually produced
#: an error (:func:`_finalize_failure`) an event may accumulate before it is
#: dead-lettered. Unchanged by issue #2588 — this budget means "this event keeps
#: failing to publish", which is the poison-message signal the DLQ is for.
MAX_RETRIES: int = 5

#: Lost-worker budget (issue #2588): how many *consecutive* expired claim leases
#: (see :func:`_claim_event`) an event may accumulate before the reclaim path
#: gives up on it.
#:
#: A reclaim is not a publish failure: it says the worker died between
#: committing its claim and writing an outcome back (Celery hard-limit kill,
#: OOM, SIGKILL during a deploy), so nobody ever observed the event failing.
#: Charging that to :data:`MAX_RETRIES` meant five such deaths — roughly 25
#: minutes of restarts, since a lease only expires every
#: :data:`CLAIM_TIMEOUT_SECONDS` — moved a perfectly deliverable event into the
#: DLQ with a message that reads like a poison message (issue #2588: 272 such
#: rows). The two conditions therefore have separate budgets.
#:
#: Why this does not resurrect the poison-message livelock F5 closed (the
#: reason the reclaim used to be counted at all): the budget is still *finite
#: and durable*. The increment is committed together with the claim
#: (:func:`_claim_event`) so it survives the very crash that caused it, which
#: is what an in-memory counter or a "just retry" could not do. A row that
#: kills its worker on every single dispatch raises the streak once per
#: :data:`CLAIM_TIMEOUT_SECONDS` and reaches this limit after
#: ``MAX_RECLAIMS * CLAIM_TIMEOUT_SECONDS`` ≈ 100 minutes, then lands in the
#: DLQ without another dispatch. The guard is only *looser* for rows whose
#: attempts sometimes succeed: :func:`_finalize_failure` resets the streak, so
#: an event that is reclaimed after a successful attempt starts again at zero.
#: 20 is chosen to absorb a restart storm (a rolling deploy that interrupts the
#: in-flight row tens of times) while still bounding a genuine worker-killer to
#: about 100 minutes rather than never.
MAX_RECLAIMS: int = 20

POLL_BATCH_SIZE: int = 100

#: How long a ``claimed_at`` stamp is honoured before a peer worker may take the
#: row over (SA-04).
#:
#: Upper bound comes from Celery, not from the dispatch cost: this poller runs as
#: ``application.dispatch_outbox_events``, so ``CELERY_TASK_TIME_LIMIT`` (220s =
#: LLM_LONG_RUNNING_TIMEOUT (180s) + 40, settings.py) hard-kills the worker
#: before any claim can legitimately live longer than that. A claim older than
#: 220s therefore belongs to a dead worker by definition. 300s keeps a safety
#: margin over that limit while still returning a stranded row to the poll set
#: within five minutes.
#:
#: Lower bound comes from the dispatch cost: WebhookDispatcher needs up to ~65s
#: per subscription (5 attempts x 10s HTTP timeout + 15s cumulative back-off), so
#: this must stay well above that or two workers would dispatch the same event
#: concurrently. Raising the Celery hard limit means raising this too.
CLAIM_TIMEOUT_SECONDS: int = 300


def _reclaim_cutoff() -> datetime:
    """Timestamp before which a ``claimed_at`` stamp counts as abandoned."""
    return timezone.now() - timedelta(seconds=CLAIM_TIMEOUT_SECONDS)


def _claim_event(pk: Any) -> DomainEventOutbox | None:
    """Claim one outbox row and commit the claim before returning.

    The transaction here covers *only* the claim, so the ``SELECT FOR UPDATE``
    row lock is released the moment this function returns (SA-04). Peer workers
    are then kept off the row by ``claimed_at``, not by a held lock — which is
    what makes it safe to do slow, network-bound subscriber dispatch afterwards.

    Returns:
        The claimed record, or None if a peer worker got there first.
    """
    with transaction.atomic():
        record = (
            DomainEventOutbox.objects
            .select_for_update(skip_locked=True)
            .filter(pk=pk, published=False)
            .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=_reclaim_cutoff()))
            .first()
        )
        if record is None:
            # Already published, deleted, freshly claimed, or row-locked by a
            # concurrent worker — all "someone else has it", all skip.
            return None

        # Issue #2588: a non-null claimed_at here means this row survived its
        # reclaim-cutoff filter above, i.e. this is a *reclaim* of an
        # abandoned claim, not a first attempt. The previous worker committed
        # its claim and then died before reaching _finalize_failure (OOM, a
        # Celery hard-limit kill, SIGKILL during a deploy), so no outcome was
        # ever written — but the row must still be bounded, otherwise a
        # dispatch that reliably kills the worker would be redelivered every
        # CLAIM_TIMEOUT_SECONDS forever.
        #
        # The bound is a *separate* budget (reclaim_count), committed now so it
        # survives the very crash that caused it, and it counts a *streak*:
        # _finalize_failure resets it after any attempt that produced an
        # outcome. Counting it as a publish failure instead (the pre-#2588
        # behaviour) let five worker deaths — a deploy, not a broken event —
        # DLQ a healthy event; see MAX_RECLAIMS for why this stays finite.
        is_reclaim = record.claimed_at is not None
        record.claimed_at = timezone.now()
        if is_reclaim:
            record.reclaim_count += 1
            record.save(update_fields=["claimed_at", "reclaim_count"])
            logger.warning(
                "DomainEventBus: reclaimed outbox event %s (type=%s) — its "
                "claim lease expired after %d s without a written outcome, so "
                "the previous worker died mid-dispatch. Lost-worker streak "
                "%d/%d; publish retries %d/%d",
                record.event_id,
                record.event_type,
                CLAIM_TIMEOUT_SECONDS,
                record.reclaim_count,
                MAX_RECLAIMS,
                record.retry_count,
                MAX_RETRIES,
            )
            # Cache-backed counter, surfaced by /health/ready as
            # outbox_reclaims: a single lost worker is a log line, a series of
            # them is an operator signal (restart storm, hard-limit kills).
            event_bus_metrics.record_reclaim(record.event_type)
        else:
            record.save(update_fields=["claimed_at"])
        return record


def _finalize_success(pk: Any) -> bool:
    """Mark a dispatched event published and release its claim.

    A single conditional UPDATE rather than a re-SELECT: ``published=False`` in
    the filter makes it a no-op if a peer worker already finished this row.

    Returns:
        True if this call is the one that marked the row published.
    """
    return (
        DomainEventOutbox.objects
        .filter(pk=pk, published=False)
        .update(published=True, published_at=timezone.now(), claimed_at=None)
    ) == 1


def _move_to_dlq(record: DomainEventOutbox, error_message: str) -> None:
    """Move an exhausted event to the dead-letter queue (REQ-021).

    SA-05 — the move used to happen inside the claim transaction, so a failure
    here (DLQ insert error, constraint violation, connection blip) rolled back
    the ``retry_count`` increment along with it. The row then went back into the
    poll set with an unchanged retry_count and re-entered the exact same path on
    every cycle: a permanently stuck ``published=False`` row that never reached
    the DLQ and never stopped being retried.

    The increment is now already committed by the caller, and the move runs in
    its own transaction whose failure is logged and contained. Worst case the
    row stays in the outbox with retry_count above the limit and the move is
    re-attempted next cycle — progress, not a livelock.
    """
    try:
        with transaction.atomic():
            locked = (
                DomainEventOutbox.objects
                .select_for_update()
                .filter(pk=record.pk)
                .first()
            )
            if locked is None or locked.published:
                return
            # get_or_create keyed on the unique event_id: if a previous attempt
            # inserted the DLQ row but failed before deleting the outbox row,
            # the retry must not trip the unique constraint.
            DomainEventDLQ.objects.get_or_create(
                event_id=locked.event_id,
                defaults={
                    "event_type": locked.event_type,
                    "workspace_id": locked.workspace_id,
                    # #1183 / A4: carry the outbox row's tenant onto the DLQ row.
                    # The caller runs inside an armed per-row tenant context, so
                    # the policy's WITH CHECK accepts only this value.
                    "tenant_id": locked.tenant_id,
                    "entity_id": locked.entity_id,
                    "payload": locked.payload,
                    "error_message": error_message,
                    "retry_count": locked.retry_count,
                },
            )
            DomainEventOutbox.objects.filter(pk=locked.pk, published=False).delete()
    except Exception:
        logger.exception(
            "DomainEventBus: DLQ move failed for event %s — the outbox row is "
            "left in place with retry_count=%d and will be retried next cycle",
            record.event_id,
            record.retry_count,
        )
        return

    logger.error(
        "DomainEventBus: event %s moved to DLQ after %d retries",
        record.event_id,
        record.retry_count,
    )


def _finalize_failure(pk: Any, error_message: str) -> None:
    """Record a failed dispatch: bump retry_count, release the claim, maybe DLQ.

    ``reclaim_count`` is reset here (issue #2588): this attempt *did* produce an
    outcome — the worker survived the dispatch and a subscriber reported an
    error — so the lost-worker streak is over. Only consecutive claims that
    expire without any written outcome accumulate toward :data:`MAX_RECLAIMS`.
    """
    with transaction.atomic():
        record = (
            DomainEventOutbox.objects
            .select_for_update()
            .filter(pk=pk, published=False)
            .first()
        )
        if record is None:
            return  # DLQ'd or deleted by a peer worker in the meantime.
        record.retry_count += 1
        record.claimed_at = None
        record.reclaim_count = 0
        record.save(update_fields=["retry_count", "claimed_at", "reclaim_count"])

    if record.retry_count < MAX_RETRIES:
        logger.warning(
            "DomainEventBus: event %s retry %d/%d — %s",
            record.event_id,
            record.retry_count,
            MAX_RETRIES,
            error_message,
        )
        return

    # Deliberately outside the transaction above: see _move_to_dlq (SA-05).
    _move_to_dlq(record, error_message)


def _enforcement_enabled() -> bool:
    """Return whether the staged ``as_*`` RLS enforcement flag is on.

    Read at call time (not import time) so ``override_settings`` and the
    operational env flag both take effect without a code change.
    """
    return bool(getattr(settings, "RLS_AS_ENFORCED", False))


def _list_candidate_pks(batch_size: int) -> list[Any]:
    """Candidate PKs via the ORM — the DEFAULT-OFF path (behaviour unchanged).

    Under the permissive policy (``RLS_AS_ENFORCED`` unset) the app role sees
    every tenant's rows, so the plain ORM query the poller has always used is
    correct. Rows under an active claim are excluded here as well, so a slow
    dispatch does not keep re-appearing at the head of every batch.
    """
    return list(
        DomainEventOutbox.objects
        .filter(published=False)
        .filter(Q(claimed_at__isnull=True) | Q(claimed_at__lt=_reclaim_cutoff()))
        .order_by("created_at")
        .values_list("pk", flat=True)[:batch_size]
    )


def _list_candidates_enforced(batch_size: int) -> list[tuple]:
    """Candidate ``(pk, tenant_id)`` pairs via the ``SECURITY DEFINER`` helper.

    ENFORCEMENT-ON path (#1183 / A4). With ``app.rls_as_enforced=on`` the app
    role cannot read ``as_domain_event_outbox`` without a tenant context, and
    the poller cannot know which tenant to arm before it has read the rows. The
    owner-privileged ``public.as_outbox_candidates`` resolves exactly that
    chicken-and-egg (residual R-8: dedicated non-superuser DEFINER, read-only
    body).

    The helper excludes NULL-``tenant_id`` orphans (F3), so they can never
    consume a batch slot at the head of the ``ORDER BY created_at`` window and
    starve legitimate events behind them; ``_worker_backlog`` still counts them.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, tenant_id FROM public.as_outbox_candidates(%s, %s)",
            [batch_size, _reclaim_cutoff()],
        )
        return [(row[0], row[1]) for row in cursor.fetchall()]


@contextlib.contextmanager
def _armed_tenant(tenant_id: UUID) -> Iterator[None]:
    """Arm ``app.current_tenant`` for the enclosed per-row work (A4).

    Genuinely nesting-safe (F1): the previously armed tenant — both the
    thread-local ``TenantContext`` and the ``app.current_tenant`` GUC — is saved
    and restored on exit, so an outer context is never silently replaced by an
    inner one. If no tenant was armed before, the context armed here is cleared
    on exit (mirroring ``memory.backends._tenant_context``).
    """
    previous = TenantContext.get_tenant() if TenantContext.is_set() else None
    set_request_tenant(tenant_id)
    try:
        yield
    finally:
        if previous is not None:
            set_request_tenant(previous)
        elif TenantContext.is_set():
            clear_request_tenant()


def _worker_backlog() -> tuple:
    """Return ``(outbox_pending, dlq_total, orphan_pending)`` for monitoring.

    Under enforcement a plain app-role ``count()`` would see only the currently
    armed tenant (or nothing), so the tenant-agnostic aggregate comes from the
    ``SECURITY DEFINER`` helper. With the flag off the ORM counts are unchanged,
    except that ``orphan_pending`` is also computed from the ORM.

    ``orphan_pending`` counts the unpublished NULL-tenant rows that
    ``as_outbox_candidates`` excludes (F3): they are skipped fail-closed and can
    never be claimed, so they are surfaced here instead of silently disappearing
    from the backlog.
    """
    if _enforcement_enabled():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT outbox_pending, dlq_total, orphan_pending "
                "FROM public.as_worker_backlog()"
            )
            row = cursor.fetchone()
        return int(row[0]), int(row[1]), int(row[2])
    return (
        DomainEventOutbox.objects.filter(published=False).count(),
        DomainEventDLQ.objects.count(),
        DomainEventOutbox.objects.filter(
            published=False, tenant_id__isnull=True
        ).count(),
    )


def _process_one(pk: Any, bus: DomainEventBus) -> int:
    """Claim, dispatch and write back a single outbox row.

    Extracted verbatim from the poll loop so the DEFAULT-OFF and the
    ENFORCEMENT-ON path share exactly one implementation of the
    claim/dispatch/write-back sequence (SA-04). The only difference between the
    paths is the surrounding tenant context. Returns 1 if the row was marked
    published, else 0.
    """
    record = _claim_event(pk)
    if record is None:
        return 0

    if record.retry_count >= MAX_RETRIES or record.reclaim_count >= MAX_RECLAIMS:
        # Two distinct reasons to stop dispatching this row, kept distinct in
        # the DLQ message because they mean different things to an operator
        # (issue #2588: the old code reported every one of them as a reclaim,
        # so 272 rows read like poison messages when most were worker deaths).
        if record.retry_count >= MAX_RETRIES:
            reason = (
                "max retries exceeded: %d publish attempt(s) reported an error"
                % record.retry_count
            )
        else:
            reason = (
                "max retries exceeded after repeated stale-claim reclaim: the "
                "claim lease expired on %d consecutive dispatch attempts "
                "(publish retry_count=%d/%d), i.e. the worker died between "
                "claiming this event and writing its outcome — no dispatch of "
                "this event was ever observed to fail"
                % (record.reclaim_count, record.retry_count, MAX_RETRIES)
            )
        _move_to_dlq(record, reason)
        return 0

    domain_event = DomainEvent(
        event_id=record.event_id,
        event_type=record.event_type,
        entity_id=record.entity_id,
        workspace_id=record.workspace_id,
        payload=record.payload,
        # The claimed row's anchor IS the dispatch context's tenant: handing it
        # over lets a subscriber scope its own outbox read by tenant_id instead
        # of re-deriving (and, with RLS_AS_ENFORCED off, reading unscoped).
        tenant_id=record.tenant_id,
    )

    # --- phase 2: dispatch, outside any transaction ---------------------
    try:
        # dispatch_to_subscribers is contractually non-raising (graceful
        # degradation per subscriber) — it reports failures via its return
        # value instead, so a failing subscriber still triggers retry/DLQ
        # rather than being marked published regardless. This try/except is
        # a backstop for the paths that sit *outside* that per-subscriber
        # guard, i.e. the registry snapshot and the join below: without it
        # one broken subscriber list would abort the whole poll cycle and
        # strand every remaining row with claimed_at set.
        errors = bus.dispatch_to_subscribers(domain_event)
        error_message = "; ".join(errors)
    except Exception as exc:
        logger.exception(
            "DomainEventBus: dispatch raised for event %s type=%s",
            record.event_id,
            record.event_type,
        )
        error_message = str(exc) or exc.__class__.__name__

    # --- phase 3: write the outcome back --------------------------------
    if error_message:
        _finalize_failure(pk, error_message)
        return 0
    if _finalize_success(pk):
        return 1
    return 0


#: Process-local observation of the last poll cycle, as
#: ``(processed, backlog, dlq_count)``; ``None`` until the first cycle (#1389).
_last_poll_observation: tuple[int, int, int] | None = None

#: Guards :data:`_last_poll_observation`.
_poll_observation_lock = threading.Lock()


def _reset_poll_observation_state() -> None:
    """Forget the last poll observation (test helper, #1389).

    The next :func:`poll_and_dispatch` call then behaves like the first cycle
    of a process and reports its observation at INFO level again.
    """
    global _last_poll_observation
    with _poll_observation_lock:
        _last_poll_observation = None


def _log_poll_observation(processed: int, backlog: int, dlq_count: int) -> None:
    """Report one poll cycle's observation — at INFO only when it changed (#1389).

    REQ-069 wants the outbox backlog and the DLQ size observable. Emitting all
    three facts unconditionally on every cycle does not deliver that: at the 5 s
    beat interval it is 17,280 cycles/day, i.e. 51,840 lines/day of identical
    INFO text, and the signal (a *growing* backlog) drowns in it. The poller is
    idle most of the time, and an idle cycle has nothing new to say.

    So the three facts are compared against the previous cycle of THIS process
    and reported only when the tuple changes — the first cycle (no previous
    observation), any backlog/DLQ/dispatch movement, and a return to idle after
    activity. A changed cycle emits the THREE ORIGINAL INFO lines verbatim
    (``DomainEventBus: dispatched …``, ``… outbox backlog is …``, ``…
    dead-letter queue holds …``) so every existing prefixed grep keeps matching.
    An unchanged cycle emits one DEBUG line, so ``--log-level=DEBUG`` still
    shows every cycle.

    "Silent when unchanged" is a change-only *log*, not a visibility gap: the
    poller also writes the cache-backed queue gauges on every cycle
    (``event_bus_metrics.record_queue_depths``) and ``/health/ready`` publishes
    them as ``outbox_pending`` / ``outbox_dlq``, so a stable non-drained backlog
    stays observable without a single extra INFO line.

    Process-local on purpose: the counters in
    :mod:`application.event_bus_metrics` are cache-backed and shared between
    processes, and "did this cycle differ from the previous one?" is a question
    only the process that ran both cycles can answer.

    Beat does NOT guarantee a single worker: it enqueues one message per tick,
    so overlapping runs are possible and safe — the claim path
    (``SELECT … FOR UPDATE SKIP LOCKED`` + ``claimed_at``) already serialises
    them per row. A change is therefore reported once per process that observes
    it, which may be more than once per change across a multi-worker fleet.
    This function's INFO output is also not the only line a cycle can add:
    :func:`application.tasks.dispatch_outbox_events` logs its own INFO line when
    ``processed`` is non-zero, so "one line per change" holds per function, not
    per request.
    """
    global _last_poll_observation

    observation = (processed, backlog, dlq_count)
    with _poll_observation_lock:
        changed = observation != _last_poll_observation
        _last_poll_observation = observation

    if not changed:
        logger.debug(
            "DomainEventBus: poll cycle unchanged — dispatched %d event(s) "
            "this cycle; outbox backlog is %d pending event(s); dead-letter "
            "queue holds %d event(s)",
            processed,
            backlog,
            dlq_count,
        )
        return

    # The three original lines, verbatim: existing greps on the individual
    # prefixes kept working across the change-only fix.
    logger.info("DomainEventBus: dispatched %d event(s) this cycle", processed)
    logger.info("DomainEventBus: outbox backlog is %d pending event(s)", backlog)
    logger.info("DomainEventBus: dead-letter queue holds %d event(s)", dlq_count)


def poll_and_dispatch(batch_size: int = POLL_BATCH_SIZE) -> int:
    """Fetch unpublished events from the outbox and dispatch them.

    Runs each event through three phases so that no lock is held across external
    I/O (SA-04):

      1. **Claim** — one short transaction takes the row under
         ``SELECT FOR UPDATE (skip_locked=True)``, stamps ``claimed_at`` and
         commits. Concurrent Celery workers cannot dispatch the same event twice
         (REQ-020, S-01, ADR-L3-DEB-03): they either skip the locked row or see
         a fresh ``claimed_at``.
      2. **Dispatch** — subscribers run with no transaction open and no row lock
         held. Subscribers own their own transaction and error semantics; the
         bus deliberately does not wrap them, because wrapping would put an idle
         Postgres transaction back around WebhookDispatcher's HTTP calls.
      3. **Write back** — a second short transaction records the outcome
         (published, or retry/DLQ).

    A worker that dies between phases leaves ``claimed_at`` set; the row becomes
    reclaimable after ``CLAIM_TIMEOUT_SECONDS`` and is redelivered. Delivery is
    therefore still at-least-once and subscribers must still be idempotent
    (REQ-072).

    A reclaim is charged to its own budget (``reclaim_count``, issue #2588), not
    to the publish-failure budget: the event has not been observed to fail, only
    the worker that was carrying it died. A row whose claim expires
    ``MAX_RECLAIMS`` times *in a row* is still dead-lettered — the streak is
    committed with each claim, so a dispatch that reliably kills its worker
    cannot loop forever — but a restart storm or a deploy no longer buries an
    otherwise deliverable event after five interruptions. Each reclaim is logged
    at WARNING and counted (``outbox_reclaims`` on ``/health/ready``).

    Tenant arming (#1183 / A4): while ``RLS_AS_ENFORCED`` is off (the ship
    default) this method is byte-for-byte the previous behaviour — plain ORM
    candidate listing and no tenant context. With the flag on, candidates come
    from ``public.as_outbox_candidates`` and each row is processed inside an
    ``app.current_tenant`` context armed from that row's ``tenant_id``. Rows
    with a NULL ``tenant_id`` (unresolvable workspace anchor, O-2) are excluded
    from the candidate list by the helper (F3) so a head-of-line block of them
    cannot starve legitimate events; they stay visible via the orphan counter in
    ``_worker_backlog``. The in-loop NULL guard below is kept as a defensive
    backstop should a candidate ever arrive without a tenant.

    Monitoring (REQ-069, issue #1389): each cycle reads the backlog, the DLQ
    size and the orphan count. The orphan count is a WARNING (it needs operator
    attention). Throughput/backlog/DLQ are reported at INFO only when they
    differ from the previous cycle of this process; an unchanged cycle — the
    idle steady state — is DEBUG only, so the 5 s schedule does not flood the
    log with identical lines. Because that makes a *stable* backlog silent, the
    same numbers are written to the cache-backed queue gauges every cycle
    (``event_bus_metrics.record_queue_depths``) and exposed by ``/health/ready``
    as ``outbox_pending`` / ``outbox_dlq`` — the always-visible outlet that
    needs no log line.

    Returns:
        Number of events processed in this poll cycle.
    """
    bus = get_event_bus()
    processed = 0

    if _enforcement_enabled():
        for pk, tenant_id in _list_candidates_enforced(batch_size):
            if tenant_id is None:
                # Fail closed: an orphan row cannot be processed without
                # guessing a tenant, and arming the wrong tenant would violate
                # the policy. Leave it for operator attention (O-2: never
                # delete). Defensive backstop — as_outbox_candidates already
                # excludes NULL-tenant rows (F3).
                logger.warning(
                    "DomainEventBus: skipping outbox event %s — tenant_id is "
                    "NULL (unresolvable workspace); fail-closed under "
                    "RLS_AS_ENFORCED",
                    pk,
                )
                continue
            with _armed_tenant(UUID(str(tenant_id))):
                processed += _process_one(pk, bus)
    else:
        for pk in _list_candidate_pks(batch_size):
            processed += _process_one(pk, bus)

    # Outbox monitoring (REQ-069): surface dispatch throughput and backlog so a
    # growing outbox or DLQ is observable without querying the DB manually.
    # Change-only (issue #1389): an idle cycle repeats the previous observation
    # verbatim and is therefore logged at DEBUG, not INFO — see
    # _log_poll_observation for why the unconditional three-line report flooded
    # the log at the 5 s beat interval.
    backlog, dlq_count, orphan_count = _worker_backlog()
    # Always-visible outlet (issue #1389): the gauge is refreshed every cycle,
    # before the change comparison, so it is live even when the change-only log
    # is silent. Fail-open — a cache outage only costs the gauge.
    event_bus_metrics.record_queue_depths(backlog, dlq_count)
    if orphan_count:
        logger.warning(
            "DomainEventBus: %d orphaned outbox event(s) have no tenant_id and "
            "are excluded from the candidate list (fail-closed); backfill or "
            "inspect them (O-2: never deleted)",
            orphan_count,
        )
    _log_poll_observation(processed, backlog, dlq_count)

    return processed


__all__ = [
    "DEFAULT_DISPATCH_NUDGE_INTERVAL_SECONDS",
    "DEFAULT_UNBOUND_WARN_SUMMARY_INTERVAL",
    "MAX_RECLAIMS",
    "MAX_RETRIES",
    "OUTBOX_DISPATCH_NUDGE_KEY",
    "SUBSCRIBER_DEDUP_TTL_SECONDS",
    "UNBOUND_PUBLISH_WARNING",
    "UNBOUND_PUBLISH_WARNING_SUFFIX",
    "DomainEvent",
    "DomainEventBus",
    "SubscriberRegistry",
    "TenantMismatchError",
    "UnresolvedTenantError",
    "get_event_bus",
    "mark_subscriber_processed",
    "poll_and_dispatch",
    "publish_entity_event",
    "subscriber_already_processed",
]
