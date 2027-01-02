"""MemoryProjector — subscribes to interview events, enqueues consolidation.

Registered on ``application.event_bus``'s ``DomainEventBus`` (Transactional
Outbox) at process startup via ``MemoryConfig.ready()``, mirroring
``context_graph.projector.register_projector_on_event_bus`` (the first
projector wired on this bus). Unlike ``ContextGraphProjector`` (which
registers for every declared ``EventType`` and no-ops on irrelevant ones)
this projector only subscribes to the event types it actually cares
about (the two interview events plus, since issue #1300, the generic
``InteractionCompleted``) -- both approaches are correct given
``SubscriberRegistry.register`` is keyed by event type; this one is simply
narrower since there is nothing to do for any other event.

The handler itself does no heavy DB work and holds no tenant context open
beyond a lightweight settings lookup -- the actual consolidation work (LLM
call + memory upsert, Task 5's heavier logic) is enqueued onto the
``memory.consolidate_interaction`` Celery task, which runs in a worker
process and manages its own tenant-context activation (see
``memory/tasks.py`` and ``memory/backends.py``'s ``_tenant_context``).

Contract correction (final whole-branch review, Finding 2): earlier versions
of this projector read ``payload.get("tenant_id")``, ``payload.get("user_id")``
and ``payload.get("message")`` -- keys NO real producer
(``application.interview_service``'s ``INTERVIEW_CHAT_TURN``/
``INTERVIEW_FORMALIZED`` emissions) ever sets, so every real event silently
took the "missing tenant/user" skip branch and no memory was ever
consolidated from a real interaction. Fixed to mirror
``ContextGraphProjector``'s exact pattern:

* ``user_id`` is read from the payload -- ``DomainEvent``/``ServiceBase.
  _make_event`` carry no actor identity today (verified: neither
  ``application/base.py::_make_event`` nor ``application/event_bus.py::
  DomainEvent`` has a user/actor field), so both ``INTERVIEW_CHAT_TURN``
  emission sites in ``interview_service.py`` now stamp
  ``"user_id": str(ctx.user_id)`` onto the payload explicitly.
* the interaction text is built from the ``user_message``/``reply`` keys the
  producer actually emits (chat-turn payload shape), not a ``"message"`` key
  nothing ever sets. ``INTERVIEW_FORMALIZED`` payloads carry neither key, so
  the resulting empty interaction text hits ``consolidate_interaction``'s own
  no-op guard -- no facts are (or should be) extracted from a formalize
  event, which carries no conversational text.

Tenant resolution correction (final whole-branch review ROUND 2, Finding A):
the version fixing Finding 2 above resolved ``tenant_id`` from
``event.workspace_id`` via ``Workspace.unscoped.filter(...)``, mirroring
``ContextGraphProjector._resolve_tenant_id`` -- but that mirror carries over
a bug that happens to be invisible in ``ContextGraphProjector``'s own tests
too: ``unscoped`` is a Django-ORM-manager-level escape hatch ONLY. It does
**not** bypass PostgreSQL Row-Level Security, and ``pl_workspace`` has
``ENABLE + FORCE ROW LEVEL SECURITY`` (persistence/migrations/
0003_rls_policies.py). The real Celery worker connects as the least-privilege,
NOSUPERUSER ``reqogniloom_app`` role (persistence/db_roles.py, REQ-L2-PL-010)
-- RLS applies to it regardless of ``unscoped`` -- and ``poll_and_dispatch``
(application/event_bus.py) never arms ``app.current_tenant`` before dispatch
(chicken-and-egg: arming it is exactly what resolving the tenant was for).
So the ``Workspace`` SELECT was silently hidden by RLS (0 rows) for every
real event, ``_resolve_tenant_id`` always returned ``None``, and
``handle_event`` always took the "workspace gone" skip branch -- the SAME
end symptom as Finding 2 (no memory ever consolidated from a real
interaction), just via a subtler, still-RLS-shaped cause. Every test in this
module's and ``memory/tests/test_consolidation_e2e.py``'s suites ran inside
``persistence.tests.factories.active_tenant()``, which arms
``app.current_tenant`` BEFORE the test body runs, so this never showed up
there; the least-privilege ``reqogniloom_app`` role also never applied to
the (superuser) test DB connection to begin with -- see
``memory/tests/test_projector_rls_tenant_resolution.py`` for the
regression test that reproduces both conditions together.

Fix: mirror ``llm_adapter.tasks.run_capability``'s established solution to
the exact same chicken-and-egg problem (a Celery task that needs a tenant_id
before any tenant context exists to query anything with) -- resolve
``tenant_id`` at EVENT-EMISSION time, when real request-scoped tenant
context (``ctx.tenant_id``) genuinely is available, and stamp it onto the
payload directly, exactly like ``user_id`` above. Both ``INTERVIEW_CHAT_TURN``
emission sites in ``interview_service.py`` now set
``"tenant_id": str(ctx.tenant_id)``. This sidesteps the RLS problem
entirely: no ``Workspace`` lookup is needed in the projector at all.
``INTERVIEW_FORMALIZED`` events never reach this point (empty interaction
text always short-circuits first), so they never need a ``tenant_id``.

Finding 4 (workspace memory on/off toggle): also mirrors
``ContextGraphProjector``'s settings check, but -- also part of round-2
Finding A -- the ``WorkspaceMemorySettings`` lookup is now wrapped in
``memory.backends._tenant_context(tenant_id)`` using the payload-resolved
``tenant_id`` from above, instead of an ``unscoped`` query with no context
armed. Without this, a disabled-workspace row would be RLS-hidden in the
real deployment and silently misread as "no settings row -> enabled=True"
-- the right-looking default for the wrong (RLS-blocked), DSGVO-relevant
reason. The toggle is enforced BEFORE Celery dispatch, so a disabled
workspace's interactions never reach the LLM extraction call or write any
``MemoryEntry`` row. A user-scoped entry is
tenant-wide, not workspace-scoped, but this toggle is intentionally
interpreted as "was this interaction, which happened in this workspace,
allowed to be consolidated" -- so a disabled workspace suppresses BOTH
scopes for events sourced from it, not just the workspace-scoped one.

RFC #1002 PR C: the single-mode chat-turn payload additionally carries
``artifact_id``/``entity_type`` (the session's backing Artifact id + the
artifact type the protocol captures). Both are forwarded to the consolidation
task; only a UUID-shaped artifact id is dispatched -- any other value is
treated as absent, because an artifact-scoped write needs a real owner FK.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from application.event_bus import (
    DomainEvent,
    get_event_bus,
    mark_subscriber_processed,
    subscriber_already_processed,
)
from application.models import DomainEventOutbox
from memory.backends import _tenant_context
from memory.metrics import increment_consolidation
from memory.tasks import consolidate_interaction_task

logger = logging.getLogger(__name__)

#: Event types whose conversational text feeds the async consolidation task
#: (LLM fact extraction) -- existing interview/interaction path, unchanged.
_CONSOLIDATION_EVENT_TYPES = {
    DomainEventOutbox.EventType.INTERVIEW_CHAT_TURN,
    DomainEventOutbox.EventType.INTERVIEW_FORMALIZED,
    # Issue #1300: the generic "a generating step was completed and confirmed"
    # event any generative service may emit (payload: ``user_id``,
    # ``tenant_id``, ``interaction_text``). Widening the loop beyond interviews
    # without a second projector.
    DomainEventOutbox.EventType.INTERACTION_COMPLETED,
}

#: Issue #2734: important domain events captured synchronously as compact
#: scoped ``MemoryEntry`` facts (no LLM/Celery required). Deliberately an
#: explicit allow-list of existing ``EventType`` values -- create/update,
#: status transitions, trace-link links, baselines and review/decision-ish
#: artifacts. Deletes are excluded except ``TraceLinkDeleted``.
_CAPTURE_EVENT_TYPES = {
    DomainEventOutbox.EventType.REQUIREMENT_CREATED,
    DomainEventOutbox.EventType.REQUIREMENT_UPDATED,
    DomainEventOutbox.EventType.ARCHITECTURE_ELEMENT_CREATED,
    DomainEventOutbox.EventType.ARCHITECTURE_ELEMENT_UPDATED,
    DomainEventOutbox.EventType.TEST_CASE_CREATED,
    DomainEventOutbox.EventType.TEST_CASE_UPDATED,
    DomainEventOutbox.EventType.TEST_PLAN_CREATED,
    DomainEventOutbox.EventType.TEST_PLAN_UPDATED,
    DomainEventOutbox.EventType.BASELINE_CREATED,
    DomainEventOutbox.EventType.WORKFLOW_TRANSITIONED,
    DomainEventOutbox.EventType.ADR_CREATED,
    DomainEventOutbox.EventType.ADR_UPDATED,
    DomainEventOutbox.EventType.RISK_CREATED,
    DomainEventOutbox.EventType.RISK_UPDATED,
    DomainEventOutbox.EventType.ISSUE_CREATED,
    DomainEventOutbox.EventType.ISSUE_UPDATED,
    DomainEventOutbox.EventType.CHANGE_REQUEST_CREATED,
    DomainEventOutbox.EventType.CHANGE_REQUEST_UPDATED,
    DomainEventOutbox.EventType.TRACE_LINK_CREATED,
    DomainEventOutbox.EventType.TRACE_LINK_UPDATED,
    DomainEventOutbox.EventType.TRACE_LINK_DELETED,
    DomainEventOutbox.EventType.STAKEHOLDER_NEED_CREATED,
    DomainEventOutbox.EventType.STAKEHOLDER_NEED_UPDATED,
}

#: Every event type this projector subscribes to (registration loops this).
_RELEVANT_EVENT_TYPES = _CONSOLIDATION_EVENT_TYPES | _CAPTURE_EVENT_TYPES


def _parse_uuid(value: Any) -> UUID | None:
    """Best-effort UUID parse; returns ``None`` for anything malformed."""
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except Exception:  # noqa: BLE001 - malformed payload must never raise
        return None


def _first_str(payload: dict, *keys: str) -> str:
    """Return the first scalar value for *keys* as a stripped string."""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                return text
    return ""

#: Namespace for this subscriber's ``event_id`` dedup window (ADR-014 §4,
#: DATA-09 / finding N3). The outbox is at-least-once, so a reclaimed delivery
#: can invoke :meth:`MemoryProjector.handle_event` twice for the same event;
#: the marker turns the second delivery into a no-op.
_SUBSCRIBER_DEDUP_NAMESPACE = "memory-projector"


class MemoryProjector:
    """Consolidates interview activity and captures important domain events."""

    def handle_event(self, event: DomainEvent) -> None:
        if event.event_type not in _RELEVANT_EVENT_TYPES:
            return

        # ADR-014 §4 / DATA-09: the outbox is at-least-once, so a worker crash
        # after this event was dispatched but before the outbox row was marked
        # published redelivers it (same event_id). Enqueuing the consolidation
        # task twice would run the LLM extraction twice and could write
        # duplicate facts, so a delivery whose marker already exists is a
        # no-op. The marker is written *after* the enqueue succeeds (below): a
        # crash before the enqueue leaves no marker, so the redelivery still
        # runs.
        if subscriber_already_processed(_SUBSCRIBER_DEDUP_NAMESPACE, event.event_id):
            logger.info(
                "MemoryProjector: skipping already-processed event %s (outbox dedup)",
                event.event_id,
            )
            return

        raw_payload = event.payload
        if not isinstance(raw_payload, dict):
            logger.warning(
                "MemoryProjector: ignoring malformed payload (type=%s) on event %s",
                type(raw_payload).__name__,
                event.event_id,
            )
            raw_payload = {}
        payload = raw_payload or {}

        # Issue #2734: synchronous, cheap auto-capture of important domain
        # events into scoped MemoryEntry rows. No LLM/Celery involved.
        if event.event_type in _CAPTURE_EVENT_TYPES:
            if self._capture_domain_event(event, payload):
                mark_subscriber_processed(_SUBSCRIBER_DEDUP_NAMESPACE, event.event_id)
            return

        # Cheapest check first, pure payload parsing, no DB: an
        # INTERVIEW_FORMALIZED event (or any other malformed chat-turn
        # payload) carrying no conversational text is a silent, expected
        # no-op here -- not a producer bug worth a warning, and not worth a
        # workspace-settings/tenant DB round-trip.
        interaction_text = self._build_interaction_text(payload)
        if not interaction_text:
            return

        # tenant_id is stamped onto the payload at emission time (see module
        # docstring, round-2 Finding A) -- NOT resolved here via a
        # Workspace DB query, which would be RLS-blocked with no tenant
        # context armed yet in the real Celery worker.
        tenant_id = payload.get("tenant_id")
        if not tenant_id:
            # Producer forgot to stamp tenant_id onto the event payload --
            # nothing safe to resolve/consolidate without it (the settings
            # lookup below and the Celery task both need it). Logged, not
            # raised: one malformed event must not block dispatch of others.
            logger.warning(
                "MemoryProjector: skipping event %s (type=%s) -- missing "
                "tenant_id in payload",
                event.event_id,
                event.event_type,
            )
            return

        user_id = payload.get("user_id")
        if not user_id:
            # Producer forgot to stamp user_id onto the event payload --
            # nothing safe to consolidate without it (both memory scopes are
            # keyed by user or workspace). Logged, not raised: one malformed
            # event must not block dispatch of others. Only reached once we
            # already know there IS text to consolidate, so this only fires
            # for a genuine chat-turn producer regression, never for the
            # expected-empty-text INTERVIEW_FORMALIZED case above.
            logger.warning(
                "MemoryProjector: skipping event %s (type=%s) -- missing "
                "user_id in payload",
                event.event_id,
                event.event_type,
            )
            return

        # Arm both isolation layers with the payload-resolved tenant_id
        # (nesting-safe -- see _tenant_context's docstring) around the
        # settings lookup, so it is subject to RLS the same way it would be
        # in the real deployment, instead of running unscoped/context-free.
        with _tenant_context(UUID(str(tenant_id))):
            if not self._is_workspace_memory_enabled(event.workspace_id):
                return  # not an error -- event for a disabled workspace is "handled"

        consolidate_interaction_task.delay(
            tenant_id=str(tenant_id),
            workspace_id=str(event.workspace_id),
            user_id=str(user_id),
            interaction_text=interaction_text,
            artifact_id=self._resolve_artifact_id(payload),
            entity_type=self._resolve_entity_type(payload),
        )
        # Issue #1300: observable signal per trigger source, so "is the learning
        # loop running, and from what?" is answerable without a log grep.
        # Counted here (not in the async task) so it tracks *dispatched*
        # consolidations even when no worker is consuming the queue. Best-effort:
        # the counter must never break the pipeline (see memory/metrics.py).
        increment_consolidation(event.event_type)
        # Record the receipt only after the enqueue succeeded (ADR-014 §4:
        # exactly one effect per event_id, while a crash before this line
        # still allows the redelivery to run).
        mark_subscriber_processed(_SUBSCRIBER_DEDUP_NAMESPACE, event.event_id)

    # ------------------------------------------------------------------
    # Issue #2734: event-driven domain capture into MemoryEntry.
    #
    # Runs synchronously in subscriber dispatch, no LLM/Celery. Idempotency
    # is keyed on the outbox ``event.event_id`` (passed as
    # ``source_event_id`` to ``capture_decision``), so a redelivery of the
    # same event never duplicates a fact while two distinct events with
    # identical content still each get their entry.
    #
    # Tenant resolution: the outbox row anchor (``event.tenant_id``, stamped
    # by ``DomainEventBus.publish``) is authoritative; ``payload["tenant_id"]``
    # is accepted as a fallback for producers that stamp it themselves. With
    # no resolvable tenant the event is skipped (debug log) -- never guessed,
    # never raised. The workspace memory on/off toggle is checked inside the
    # armed tenant context (RLS-correct, mirrors the consolidation path).
    #
    # Actor/artifact resolution is best-effort inside that armed context:
    # payload ``user_id``/``artifact_id`` win; otherwise the first active
    # editor+ workspace role supplies the contributor (needed by the memory
    # write policy) and the domain entity id is mapped to its backing
    # ``Artifact`` via ``persistence.artifact_backing``. If no actor resolves
    # the event is skipped; if no artifact id resolves the capture still
    # writes a workspace-scoped entry. Any failure is logged and swallowed.
    #
    # Limits: emails/interview payloads still go through the async path;
    # created/updated events only (deletes except TraceLinkDeleted are not
    # captured), and actor attribution for real emitters without a payload
    # ``user_id`` falls back to the first active editor+ member.
    # ------------------------------------------------------------------

    def _capture_domain_event(self, event: DomainEvent, payload: dict) -> bool:
        """Capture one domain event as compact memory entries; never raises."""
        try:
            tenant_id = _parse_uuid(
                getattr(event, "tenant_id", None) or payload.get("tenant_id")
            )
            workspace_id = _parse_uuid(
                getattr(event, "workspace_id", None) or payload.get("workspace_id")
            )
            if tenant_id is None or workspace_id is None:
                logger.debug(
                    "MemoryProjector: skipping capture for event %s (type=%s) -- "
                    "no resolvable tenant_id/workspace_id",
                    event.event_id,
                    event.event_type,
                )
                return False

            with _tenant_context(tenant_id):
                if not self._is_workspace_memory_enabled(workspace_id):
                    return False  # disabled workspace is "handled" (no-op)

                user_id = _parse_uuid(payload.get("user_id")) or self._resolve_capture_actor(
                    workspace_id
                )
                if user_id is None:
                    logger.debug(
                        "MemoryProjector: skipping capture for event %s (type=%s) -- "
                        "no resolvable actor user_id",
                        event.event_id,
                        event.event_type,
                    )
                    return False

                artifact_id = self._resolve_capture_artifact_id(event, payload)
                artifact_type, action, title, rationale, status = self._describe_capture_event(
                    event, payload
                )
                extra = self._build_capture_extra(event, payload)
                ctx = SimpleNamespace(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    actor_type="user",
                    agent_label=None,
                )
                from memory.capture import capture_decision

                capture_decision(
                    ctx,
                    workspace_id=workspace_id,
                    artifact_id=artifact_id,
                    artifact_type=artifact_type,
                    action=action,
                    title=title,
                    rationale=rationale,
                    status=status,
                    extra=extra,
                    source_event_id=event.event_id,
                )
            return True
        except Exception:  # noqa: BLE001 - memory capture is best-effort
            logger.warning(
                "MemoryProjector: capture failed for event %s (type=%s)",
                getattr(event, "event_id", None),
                getattr(event, "event_type", None),
                exc_info=True,
            )
            return False

    @staticmethod
    def _resolve_capture_actor(workspace_id: UUID) -> UUID | None:
        """Best-effort contributor: first active editor+ member of *workspace*.

        Must run inside an armed tenant context. Returns ``None`` on any
        failure (the caller skips the capture).
        """
        try:
            from auth_tenancy.models import UserRole
            from memory.policy import WRITE_ROLES

            return (
                UserRole.objects.filter(
                    workspace_id=workspace_id,
                    role__in=WRITE_ROLES,
                    suspended_at__isnull=True,
                )
                .order_by("id")
                .values_list("user_id", flat=True)
                .first()
            )
        except Exception:  # noqa: BLE001 - best-effort resolution
            return None

    @staticmethod
    def _artifact_exists(artifact_id: UUID) -> bool:
        """Whether *artifact_id* is a real ``pl_artifact`` row right now.

        Best-effort (no DB in unit tests -> False). Capture only attaches an
        artifact-scoped memory entry to an id that actually exists; a producer
        payload may carry a business-entity id under ``artifact_id`` or a
        since-deleted row, and an invalid FK would otherwise surface later at
        commit/teardown as a deferred constraint violation.
        """
        try:
            from persistence.models import Artifact

            return Artifact.objects.filter(id=artifact_id).exists()
        except Exception:  # noqa: BLE001 - best-effort resolution
            return False

    @staticmethod
    def _resolve_capture_artifact_id(event: DomainEvent, payload: dict) -> UUID | None:
        """Resolve the backing Artifact UUID for *event*, best-effort.

        Payload ids win (``artifact_id`` then trace-link endpoints); otherwise
        the domain entity id is mapped to its backing ``Artifact`` row inside
        the armed tenant context. Every candidate is validated against
        ``pl_artifact`` (or resolved through the entity-backing registry first),
        so capture never writes a dangling ``memory_entry.artifact_id``.
        Returns ``None`` when unknown -- the capture then writes a
        workspace-scoped entry only.
        """
        candidates: list[UUID] = []
        for key in ("artifact_id", "source_artifact_id", "target_artifact_id"):
            resolved = _parse_uuid(payload.get(key))
            if resolved is not None:
                candidates.append(resolved)
        entity_id = _parse_uuid(getattr(event, "entity_id", None))
        if entity_id is not None:
            candidates.append(entity_id)
        for candidate in candidates:
            if MemoryProjector._artifact_exists(candidate):
                return candidate
        for candidate in candidates:
            try:
                from persistence.artifact_backing import resolve_backing_artifact_id

                backing = resolve_backing_artifact_id(candidate)
            except Exception:  # noqa: BLE001 - best-effort resolution
                continue
            if backing is not None and MemoryProjector._artifact_exists(backing):
                return backing
        return None

    @staticmethod
    def _describe_capture_event(
        event: DomainEvent, payload: dict
    ) -> tuple[str, str, str, str, str]:
        """Return ``(artifact_type, action, title, rationale, status)``.

        Derived from the ``<EntityType><Created|Updated|Deleted>`` event name
        (``RequirementCreated`` -> ``Requirement``/``created``);
        ``WorkflowTransitioned`` uses ``payload["item_type"]`` as artifact
        type and ``transitioned`` as action.
        """
        event_type = str(event.event_type)
        artifact_type = str(
            payload.get("item_type") or payload.get("artifact_type") or ""
        ).strip()
        action = ""
        if event_type == str(DomainEventOutbox.EventType.WORKFLOW_TRANSITIONED):
            action = "transitioned"
        else:
            for suffix in ("Created", "Updated", "Deleted"):
                if event_type.endswith(suffix):
                    artifact_type = artifact_type or event_type[: -len(suffix)]
                    action = suffix.lower()
                    break
            if not action:
                action = "changed"
        artifact_type = artifact_type or event_type or "DomainEvent"
        title = _first_str(payload, "title", "term", "name")
        rationale = _first_str(payload, "change_reason", "rationale", "description")
        status = _first_str(payload, "new_state", "status", "state")
        return artifact_type, action, title, rationale, status

    @staticmethod
    def _build_capture_extra(event: DomainEvent, payload: dict) -> str:
        """Compact structured evidence string stored alongside the fact."""
        parts = [f"event_type={event.event_type}", f"entity_id={event.entity_id}"]
        for key in (
            "previous_state",
            "version",
            "severity",
            "change_reason",
            "source_artifact_id",
            "target_artifact_id",
            "lineage_id",
        ):
            value = payload.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                text = str(value).strip()
                if text:
                    parts.append(f"{key}={text[:120]}")
        return "; ".join(parts)[:400]

    # ------------------------------------------------------------------
    # Artifact context (RFC #1002 PR C): the emitting chat turn stamps the
    # backing Artifact's id + artifact type onto the payload. Only a
    # UUID-shaped artifact id is dispatched; anything else is treated as
    # absent (an artifact-scoped write needs a real owner FK).
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_artifact_id(payload: dict) -> str | None:
        """Return the payload's ``artifact_id`` as a UUID string, or ``None``."""
        raw_artifact_id = payload.get("artifact_id")
        if not raw_artifact_id:
            return None
        try:
            return str(UUID(str(raw_artifact_id)))
        except (TypeError, ValueError, AttributeError):
            logger.warning(
                "MemoryProjector: ignoring non-UUID artifact_id %r in payload",
                raw_artifact_id,
            )
            return None

    @staticmethod
    def _resolve_entity_type(payload: dict) -> str:
        """Return the payload's ``entity_type`` (artifact type), or ``""``."""
        return str(payload.get("entity_type") or "")

    # ------------------------------------------------------------------
    # Interaction-text extraction
    # ------------------------------------------------------------------

    @staticmethod
    def _build_interaction_text(payload: dict) -> str:
        """Build the text fed to ``memory.extract`` from an event payload.

        Two producer shapes are supported:

        * ``INTERVIEW_CHAT_TURN`` payloads (see both emission sites in
          ``interview_service.py``) carry ``user_message``/``reply`` -- never a
          ``"message"`` key. Both are combined so the extraction prompt sees
          the full exchange (a fact stated by the user AND confirmed/restated
          by the assistant is stronger evidence than the user's utterance
          alone). ``INTERVIEW_FORMALIZED`` payloads carry neither key, so this
          correctly degrades to "".
        * ``INTERACTION_COMPLETED`` payloads (issue #1300) carry an explicit
          pre-rendered ``interaction_text`` describing the confirmed step; it
          wins when present, so a producer does not have to fake a
          user/assistant exchange.
        """
        explicit = str(payload.get("interaction_text") or "").strip()
        if explicit:
            return explicit
        user_message = str(payload.get("user_message") or "").strip()
        reply = str(payload.get("reply") or "").strip()
        if user_message and reply:
            return f"User: {user_message}\nAssistant: {reply}"
        return user_message or reply

    # ------------------------------------------------------------------
    # Settings lookup (Finding 4 -- mirrors ContextGraphProjector's
    # WorkspaceContextSettings check, but memory's "missing row" convention
    # is enabled=True, not enabled=False -- see WorkspaceMemorySettings'
    # docstring and memory_rest.WorkspaceMemorySettingsView.get).
    #
    # Round-2 Finding A: this MUST be called with `tenant_id` already armed
    # via `memory.backends._tenant_context` (see handle_event above) -- the
    # tenant-scoped `.objects` manager below raises TenantContextNotSetError
    # otherwise, and even a plain `.unscoped` query would be silently
    # RLS-hidden (0 rows -> misread as "no settings row -> enabled=True",
    # the right-looking default for the wrong, RLS-blocked reason) against
    # the real, least-privilege, FORCE-RLS `reqogniloom_app` connection.
    # ------------------------------------------------------------------

    @staticmethod
    def _is_workspace_memory_enabled(workspace_id: UUID) -> bool:
        from memory.models import WorkspaceMemorySettings

        row = (
            WorkspaceMemorySettings.objects.filter(workspace_id=workspace_id)
            .values_list("enabled", flat=True)
            .first()
        )
        return True if row is None else row


def register_projector_on_event_bus() -> None:
    """Register :class:`MemoryProjector` for the interview event types."""
    bus = get_event_bus()
    projector = MemoryProjector()
    for event_type in _RELEVANT_EVENT_TYPES:
        bus.register_subscriber(event_type, projector.handle_event)
    logger.info(
        "MemoryProjector registered on DomainEventBus for %d event type(s).",
        len(_RELEVANT_EVENT_TYPES),
    )


__all__ = ["MemoryProjector", "register_projector_on_event_bus"]
