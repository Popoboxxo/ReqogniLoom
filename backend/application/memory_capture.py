"""Best-effort auto-capture of domain decisions into memory (#2742/#2743).

Never raises: memory is an aid, not a write gate.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from application.memory_entry_service import MemoryEntryService


def _uid(ctx: Any) -> UUID | None:
    uid = getattr(ctx, "user_id", None)
    try:
        return UUID(str(uid)) if uid else None
    except Exception:  # noqa: BLE001
        return None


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
    extra: str = "",
) -> None:
    if not workspace_id or not artifact_id:
        return
    content = (
        f"{artifact_type} {action}: {title}. status={status}. rationale={rationale}. {extra}".strip()
    )
    source_event_id = f"decision:{artifact_type}:{artifact_id}:{action}:{status}:{_uid(ctx) or 'anon'}"
    try:
        MemoryEntryService().write(
            ctx,
            content=content[:2000],
            scope="artifact",
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            confidence=0.9,
            source_event_id=source_event_id,
            change_reason=f"auto-capture {action}",
        )
    except Exception:  # noqa: BLE001
        return
    try:
        MemoryEntryService().write(
            ctx,
            content=content[:2000],
            scope="workspace",
            workspace_id=workspace_id,
            confidence=0.8,
            source_event_id=source_event_id,
            change_reason=f"auto-capture {action}",
        )
    except Exception:  # noqa: BLE001
        return
