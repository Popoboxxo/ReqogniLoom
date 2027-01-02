"""Composed evidence answer: memory + artifact search + context graph (#2745).

#2737 adds deterministic evidence confidence:
- confidence is in [0, 1], 0.0 when there is no evidence at all.
- no_evidence keeps the #2745 meaning: no memory entries, no artifact hits,
  no link paths.
- no_reliable_evidence is true when there is no evidence OR confidence is below
  EVIDENCE_CONFIDENCE_THRESHOLD (weak evidence only).
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

# Confidence threshold for #2737: below this, evidence exists but is too weak to
# be presented as reliable. 0.45 keeps a single unscored memory hit (presence
# baseline 0.35) below the line while accepting a solid artifact match (>=0.45).
EVIDENCE_CONFIDENCE_THRESHOLD = 0.45


def _as_dict(node: Any) -> dict[str, Any]:
    if hasattr(node, "__dict__"):
        return dict(node.__dict__)
    return {}


def compose_evidence_answer(
    ctx: Any,
    *,
    query: str,
    workspace_id: Any,
    artifact_id: Any = None,
    reasoning_level: str | None = None,
) -> dict[str, Any]:
    """Compose memory answer, semantic hits, and context-graph evidence."""
    from application.context_service import get_context
    from application.memory_entry_service import MemoryEntryService
    from application.search_service import SearchService

    service = MemoryEntryService()
    answer = service.ask(
        ctx,
        query=query,
        workspace_id=workspace_id,
        artifact_id=artifact_id,
        reasoning_level=reasoning_level,
    )
    memory_hits = service.search(
        ctx,
        query=str(query or ""),
        scopes=["workspace", "artifact"] if artifact_id else ["workspace"],
        workspace_id=workspace_id,
        artifact_id=artifact_id,
        top_k=5,
        source="facts",
    )
    artifact_hits: list[dict[str, Any]] = []
    context_items: list[dict[str, Any]] = []
    link_paths: list[dict[str, Any]] = []
    degraded_reasons: list[str] = []
    try:
        sr = SearchService().search(
            query=str(query or ""),
            ctx=ctx,
            workspace_id=workspace_id,
            page=1,
            limit=5,
            mode="hybrid",
            include_outdated=False,
        )
        artifact_hits = [
            {
                "id": h.id,
                "artifact_type": h.artifact_type,
                "title": h.title,
                "relevance_score": h.relevance_score,
                "status": h.status,
            }
            for h in sr.results
        ]
        if sr.degraded and sr.degraded_reason:
            degraded_reasons.append(f"search:{sr.degraded_reason}")
    except Exception as exc:  # noqa: BLE001
        degraded_reasons.append(f"search:{exc.__class__.__name__}")

    for hit in artifact_hits[:3]:
        try:
            ctx_res = get_context(UUID(str(hit["id"])), ctx, depth=2, max_nodes=25)
            ctx_dict = {
                "artifact_id": hit["id"],
                "upstream": [_as_dict(n) for n in ctx_res.upstream],
                "downstream": [_as_dict(n) for n in ctx_res.downstream],
                "semantic": [_as_dict(n) for n in ctx_res.semantic],
                "open_risks": ctx_res.open_risks,
                "open_issues": ctx_res.open_issues,
                "stale": ctx_res.stale,
                "generated_at": ctx_res.generated_at,
                "truncated": ctx_res.truncated,
            }
            context_items.append(ctx_dict)
            for node in ctx_res.upstream:
                link_paths.append(
                    {
                        "source_id": str(node.artifact_id),
                        "target_id": hit["id"],
                        "link_type": node.link_type,
                        "path": [str(node.artifact_id), hit["id"]],
                        "direction": "upstream",
                        "title": node.title,
                    }
                )
            for node in ctx_res.downstream:
                link_paths.append(
                    {
                        "source_id": hit["id"],
                        "target_id": str(node.artifact_id),
                        "link_type": node.link_type,
                        "path": [hit["id"], str(node.artifact_id)],
                        "direction": "downstream",
                        "title": node.title,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            degraded_reasons.append(f"context:{exc.__class__.__name__}")

    memory_items = memory_hits.get("items", []) if isinstance(memory_hits, dict) else []
    confidence = _compute_evidence_confidence(
        memory_items=memory_items, artifact_hits=artifact_hits
    )
    no_evidence = not memory_items and not artifact_hits and not link_paths
    return {
        "answer": answer.text,
        "generated_at": answer.generated_at.isoformat(),
        "backend": answer.backend,
        "degraded": answer.degraded or bool(degraded_reasons),
        "detail": answer.detail or (";".join(degraded_reasons) if degraded_reasons else ""),
        "memory_entries": memory_items,
        "artifact_ids": [h["id"] for h in artifact_hits],
        "artifact_hits": artifact_hits,
        "link_paths": link_paths,
        "context": context_items,
        "no_evidence": no_evidence,
        "confidence": confidence,
        "no_reliable_evidence": no_evidence or confidence < EVIDENCE_CONFIDENCE_THRESHOLD,
    }


def _clamp01(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return max(0.0, min(1.0, number))


def _compute_evidence_confidence(
    *, memory_items: list[dict[str, Any]], artifact_hits: list[dict[str, Any]]
) -> float:
    """Deterministic confidence in [0, 1] from top memory/artifact evidence.

    Formula (#2737):
    - 0.0 when there is no evidence at all.
    - top_artifact = max(relevance_score) over artifact_hits, clamped to [0, 1].
    - top_memory = max(explicit score/confidence/similarity) over memory hits,
      clamped to [0, 1]. When memory hits exist but expose no numeric score, use
      a conservative presence baseline of 0.35 (evidence exists, strength unknown).
    - confidence = round(min(1.0, max(top_artifact, top_memory)), 3)

    Only returned evidence is considered (not LLM answer text).
    """
    if not memory_items and not artifact_hits:
        return 0.0

    top_artifact = max(
        (_clamp01(hit.get("relevance_score")) for hit in artifact_hits),
        default=0.0,
    )

    memory_scores: list[float] = []
    for item in memory_items:
        if not isinstance(item, dict):
            continue
        for key in ("score", "confidence", "similarity", "relevance_score"):
            if key in item and item[key] is not None:
                memory_scores.append(_clamp01(item[key]))
                break
    top_memory = max(memory_scores, default=0.35 if memory_items else 0.0)

    return round(min(1.0, max(top_artifact, top_memory)), 3)
