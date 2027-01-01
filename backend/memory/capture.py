"""Best-effort auto-capture of domain decisions into memory (#2742/#2743).

Never raises: memory is an aid, not a write gate. Captures are idempotent per
deterministic source_event_id so replays do not duplicate facts.
"""
from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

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
    except Exception:  # noqa: BLE001
        return False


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
) -> None:
    if not workspace_id or not artifact_id:
        return
    actor = _uid(ctx) or "anon"
    key = f"{artifact_type}:{artifact_id}:{action}:{status}:{actor}:{rationale}:{alternatives}"
    event_id = _event_id(key)
    content = (
        f"{artifact_type} {action}: {title}. status={status}. rationale={rationale}. "
        f"alternatives={alternatives}. linked_ids={artifact_id}. actor={actor}. {extra}"
    ).strip()
    for scope, conf in (("artifact", 0.9), ("workspace", 0.8)):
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
            )
        except Exception:  # noqa: BLE001
            continue
