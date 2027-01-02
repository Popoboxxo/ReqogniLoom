"""Best-effort auto-capture of domain decisions into memory (#2742/#2743).

Never raises: memory is an aid, not a write gate. Captures are idempotent per
deterministic source_event_id so replays do not duplicate facts. Since #2734,
event-driven callers may pass the outbox ``event_id`` as ``source_event_id``
(verbatim UUID, or hashed deterministically for a non-UUID string); omitting
it keeps the original content-hash key for existing callers.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

logger = logging.getLogger(__name__)

def _uid(ctx: Any) -> UUID | None:
    uid = getattr(ctx, "user_id", None)
    try:
        return UUID(str(uid)) if uid else None
    except Exception:  # noqa: BLE001
        return None


def _event_id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"reqogniloom:memory-capture:{key}")


def _already_captured(ctx: Any, event_id: UUID, *, scope: str, workspace_id: Any, artifact_id: Any) -> bool:
    try:
        from memory.models import MemoryEntry

        qs = MemoryEntry.objects.filter(
            tenant_id=getattr(ctx, "tenant_id", None),
            source_event_id=event_id,
            superseded_by__isnull=True,
        )
        if scope == "artifact":
            qs = qs.filter(artifact_id=artifact_id)
        else:
            qs = qs.filter(workspace_id=workspace_id)
        return qs.exists()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "memory_capture_already_captured_failed scope=%s workspace_id=%s artifact_id=%s error=%s",
            scope,
            workspace_id,
            artifact_id,
            type(exc).__name__,
            exc_info=True,
        )
        return False


def _normalize_source_event_id(source_event_id: UUID | str | None) -> UUID | None:
    """Coerce a caller-supplied event id into the UUID stored on the entry.

    A real ``UUID`` (or UUID-shaped string) is used verbatim; any other
    non-empty value is hashed deterministically so even a non-UUID producer
    correlation id stays replay-idempotent without raising.
    """
    if source_event_id is None:
        return None
    if isinstance(source_event_id, UUID):
        return source_event_id
    try:
        return UUID(str(source_event_id))
    except (TypeError, ValueError, AttributeError):
        return _event_id(str(source_event_id))


def capture_decision(
    ctx: Any,
    *,
    workspace_id: Any,
    artifact_id: Any,
    artifact_type: str,
    action: str,
    title: str = "",
    rationale: str = "",
    status: str = "",
    alternatives: str = "",
    extra: str = "",
    source_event_id: UUID | str | None = None,
) -> None:
    if not workspace_id:
        return
    actor = _uid(ctx) or "anon"
    if source_event_id is not None:
        # Event-driven capture path (#2734): the outbox ``event_id`` is the
        # idempotency key. Distinct events with identical content still get
        # distinct entries; a replay of the same event never duplicates.
        event_id = _normalize_source_event_id(source_event_id)
    else:
        key = f"{artifact_type}:{artifact_id}:{action}:{status}:{actor}:{rationale}:{alternatives}"
        event_id = _event_id(key)
    content = (
        f"{artifact_type} {action}: {title}. status={status}. rationale={rationale}. "
        f"alternatives={alternatives}. linked_ids={artifact_id or 'n/a'}. actor={actor}. {extra}"
    ).strip()
    scopes = (("artifact", 0.9), ("workspace", 0.8)) if artifact_id else (("workspace", 0.8),)
    for scope, conf in scopes:
        if _already_captured(ctx, event_id, scope=scope, workspace_id=workspace_id, artifact_id=artifact_id):
            continue
        try:
            from application.memory_entry_service import MemoryEntryService
            MemoryEntryService().write(
                ctx,
                content=content[:2000],
                scope=scope,
                workspace_id=workspace_id,
                artifact_id=artifact_id if scope == "artifact" else None,
                confidence=conf,
                source_event_id=event_id,
                change_reason=f"auto-capture {action}",
                artifact_workspace_id=workspace_id if scope == "artifact" else None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "memory_capture_write_failed action=%s scope=%s workspace_id=%s artifact_id=%s error=%s",
                action,
                scope,
                workspace_id,
                artifact_id,
                type(exc).__name__,
                exc_info=True,
            )
            continue
