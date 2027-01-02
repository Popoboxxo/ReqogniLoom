"""
Similar-artifact / duplicate-detection service (issue #2740).

Uses vector similarity to suggest existing artifacts that look similar to a
given text or an existing artifact. Read-only: no writes, no side effects.

The service is intentionally generic (``find_similar_artifacts``) and works for
any artifact type that has an active vector index. On a pgvector-only
deployment this is the embedding-column types (Requirement, TraceLink, Icd); on
a Qdrant-backed deployment it covers every type the artifact indexer indexes.

Degrades gracefully: missing embedding provider / unavailable backend / no
index -> empty result with explicit ``degraded`` / ``degraded_reason``. No
fabricated hits.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from application.artifact_indexer import SOURCES
from application.base import ServiceBase, ValidationError
from application.search_service import (
    _clamp_unit_interval,
    _cosine_similarity,
    _embedding_timeout_seconds,
    _normalize_cosine_similarity,
    DEGRADED_EMBEDDING_FAILED,
    DEGRADED_EMBEDDING_TIMEOUT,
)
from application.vector_port import (
    COLLECTION_ICD,
    COLLECTION_REQUIREMENT,
    COLLECTION_TRACE_LINK,
    PgVectorBackendUnavailableError,
    QdrantBackendUnavailableError,
    get_fallback_vector_port,
    mark_request_degraded,
    serves_from_fallback,
)
from auth_tenancy.context import AuthContext
from llm_adapter.embedding_service import generate_embedding

logger = logging.getLogger(__name__)

# Types with a pgvector embedding column (the only ones the pgvector port can
# query). Keep in sync with search_service._EMBEDDABLE_TYPES / vector_port.
_PGVECTOR_TYPES: frozenset[str] = frozenset(
    {COLLECTION_REQUIREMENT, COLLECTION_TRACE_LINK, COLLECTION_ICD}
)

# All artifact types the indexer knows how to represent in Qdrant.
_INDEXED_TYPES: tuple[str, ...] = tuple(SOURCES.keys())

_DEFAULT_LIMIT = 10
_MAX_LIMIT = 50
_DEFAULT_MIN_SCORE = 0.35
_DEFAULT_DUPLICATE_THRESHOLD = 0.85

# Per-type workspace field for pgvector query_similar (mirrors search_service).
_WORKSPACE_FIELDS: dict[str, str | None] = {
    "Requirement": "artifact__workspace_id",
    "TraceLink": "source__workspace_id",
    "Icd": "workspace_id",
}


@dataclass(frozen=True)
class SimilarArtifactHit:
    id: str
    artifact_type: str
    title: str
    description: str
    workspace_id: str
    relevance_score: float
    similarity_raw: float | None = None
    uid: str | None = None
    artifact_id: str | None = None
    is_possible_duplicate: bool = False
    explain: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SimilarArtifactResult:
    results: list[SimilarArtifactHit]
    total_count: int
    min_score_applied: float
    duplicate_threshold: float
    vector_backend: str
    degraded: bool
    degraded_reason: str
    no_reliable_match: bool
    related_memory: list[dict[str, Any]] = field(default_factory=list)


def _normalize_type(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _resolve_types(artifact_type: str | None) -> list[str]:
    """Return the entity types to query, validated."""
    if artifact_type is None:
        # Generic default: only types that are meaningful "artifacts" for
        # authoring duplicate detection. Exclude TraceLink by default (it is a
        # relation, not an authored artifact) but keep it allowed when asked.
        return [t for t in _INDEXED_TYPES if t != "TraceLink"]
    if artifact_type not in SOURCES:
        raise ValidationError(
            f"Unknown artifact_type {artifact_type!r}. "
            f"Allowed: {sorted(SOURCES.keys())}"
        )
    return [artifact_type]


def _coerce_uuid(value: Any, *, field: str) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} must be a valid UUID") from exc


def _safe_embedding(text: str) -> tuple[list[float] | None, str]:
    """Return (embedding, degraded_reason). Never raises."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None, "empty_query"
    timeout = _embedding_timeout_seconds()
    if timeout <= 0:
        try:
            vec = generate_embedding(cleaned)
        except Exception:
            logger.warning("similar_artifacts: embedding failed", exc_info=True)
            return None, DEGRADED_EMBEDDING_FAILED
        return (vec if vec else None), ("" if vec else DEGRADED_EMBEDDING_FAILED)
    # Reuse the same bounded wait as search by importing its helper indirectly
    # (kept local to avoid importing private futures in too many places).
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

    ex = ThreadPoolExecutor(max_workers=1)
    future = ex.submit(generate_embedding, cleaned)
    try:
        vec = future.result(timeout=timeout)
    except FutureTimeoutError:
        future.cancel()
        logger.warning("similar_artifacts: embedding timed out after %.1fs", timeout)
        return None, DEGRADED_EMBEDDING_TIMEOUT
    except Exception:
        logger.warning("similar_artifacts: embedding failed", exc_info=True)
        return None, DEGRADED_EMBEDDING_FAILED
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return (vec if vec else None), ("" if vec else DEGRADED_EMBEDDING_FAILED)

class SimilarArtifactService(ServiceBase):
    """Find similar/duplicate artifacts by vector similarity."""

    def find_similar(
        self,
        *,
        ctx: AuthContext,
        workspace_id: UUID | str,
        artifact_type: str | None = None,
        query_text: str | None = None,
        title: str | None = None,
        description: str | None = None,
        artifact_id: UUID | str | None = None,
        exclude_artifact_id: UUID | str | None = None,
        min_score: float | None = None,
        duplicate_threshold: float | None = None,
        limit: int = _DEFAULT_LIMIT,
        include_memory: bool = True,
    ) -> SimilarArtifactResult:
        self._set_tenant_context(ctx)
        workspace_uuid = _coerce_uuid(workspace_id, field="workspace_id")
        if workspace_uuid is None:
            raise ValidationError("workspace_id is required")

        artifact_uuid = _coerce_uuid(artifact_id, field="artifact_id")
        exclude_uuid = _coerce_uuid(exclude_artifact_id, field="exclude_artifact_id")
        if exclude_uuid is None and artifact_uuid is not None:
            exclude_uuid = artifact_uuid

        requested_type = _normalize_type(artifact_type)
        types = _resolve_types(requested_type)

        limit = max(1, min(int(limit or _DEFAULT_LIMIT), _MAX_LIMIT))
        min_score_val = _DEFAULT_MIN_SCORE if min_score is None else float(min_score)
        if not 0.0 <= min_score_val <= 1.0:
            raise ValidationError("min_score must be in [0, 1]")
        dup_threshold = (
            _DEFAULT_DUPLICATE_THRESHOLD
            if duplicate_threshold is None
            else float(duplicate_threshold)
        )
        if not 0.0 <= dup_threshold <= 1.0:
            raise ValidationError("duplicate_threshold must be in [0, 1]")

        text = self._resolve_query_text(
            ctx=ctx,
            workspace_id=workspace_uuid,
            artifact_id=artifact_uuid,
            query_text=query_text,
            title=title,
            description=description,
        )

        if not text.strip():
            return SimilarArtifactResult(
                results=[],
                total_count=0,
                min_score_applied=min_score_val,
                duplicate_threshold=dup_threshold,
                vector_backend="none",
                degraded=True,
                degraded_reason="empty_query",
                no_reliable_match=True,
            )

        embedding, embed_reason = _safe_embedding(text)
        if not embedding:
            return SimilarArtifactResult(
                results=[],
                total_count=0,
                min_score_applied=min_score_val,
                duplicate_threshold=dup_threshold,
                vector_backend="none",
                degraded=True,
                degraded_reason=embed_reason or DEGRADED_EMBEDDING_FAILED,
                no_reliable_match=True,
            )

        port = get_fallback_vector_port()
        all_hits: list[SimilarArtifactHit] = []
        degraded = bool(getattr(port, "degraded", False))
        degraded_reason = str(getattr(port, "degraded_reason", "") or "")

        # For cross-type on Qdrant we can use query_entities; but we also want
        # to work on per-type. Use per-type query_similar for determinism.
        for entity_type in types:
            hits = self._query_type(
                port=port,
                entity_type=entity_type,
                query_vector=embedding,
                query_text=text,
                tenant_id=ctx.tenant_id,
                workspace_id=workspace_uuid,
                exclude_id=exclude_uuid,
                ctx=ctx,
                limit=limit,
            )
            # If the port reported a fallback/outage during this call, capture it.
            if getattr(port, "degraded", False):
                degraded = True
                degraded_reason = str(getattr(port, "degraded_reason", "") or degraded_reason)
            all_hits.extend(hits)

        # Sort by score desc, stable by type/id.
        all_hits.sort(key=lambda h: (-h.relevance_score, h.artifact_type, h.id))

        # Apply threshold.
        filtered = [h for h in all_hits if h.relevance_score >= min_score_val]
        # Mark duplicates.
        marked: list[SimilarArtifactHit] = []
        for h in filtered[:limit]:
            marked.append(
                SimilarArtifactHit(
                    **{**h.__dict__, "is_possible_duplicate": h.relevance_score >= dup_threshold}
                )
            )

        no_reliable = len(marked) == 0
        # If pgvector backend and requested types include non-pgvector types,
        # signal partial capability.
        backend = str(getattr(port, "vector_backend", "pgvector"))
        if backend == "pgvector":
            unsupported = [t for t in types if t not in _PGVECTOR_TYPES]
            supported = [t for t in types if t in _PGVECTOR_TYPES]
            if unsupported and not supported and not degraded:
                degraded = True
                degraded_reason = "pgvector_type_not_supported"
            elif unsupported and supported and not degraded:
                # Partial: some requested types cannot be compared on pgvector.
                degraded = True
                degraded_reason = "partial_type_support"

        related_memory: list[dict[str, Any]] = []
        if include_memory and marked:
            related_memory = self._lookup_memory_hints(
                ctx=ctx,
                workspace_id=workspace_uuid,
                query_text=text,
                hits=marked,
            )

        return SimilarArtifactResult(
            results=marked,
            total_count=len(marked),
            min_score_applied=min_score_val,
            duplicate_threshold=dup_threshold,
            vector_backend=backend,
            degraded=degraded,
            degraded_reason=degraded_reason,
            no_reliable_match=no_reliable,
            related_memory=related_memory,
        )

    def _resolve_query_text(
        self,
        *,
        ctx: AuthContext,
        workspace_id: UUID,
        artifact_id: UUID | None,
        query_text: str | None,
        title: str | None,
        description: str | None,
    ) -> str:
        parts: list[str] = []
        if title:
            parts.append(str(title).strip())
        if description:
            parts.append(str(description).strip())
        if query_text:
            parts.append(str(query_text).strip())
        if parts:
            return "\n".join(p for p in parts if p).strip()
        if artifact_id is None:
            return ""
        # Best-effort: load artifact text from known indexed models.
        return self._load_artifact_text(ctx=ctx, workspace_id=workspace_id, artifact_id=artifact_id)

    def _load_artifact_text(self, *, ctx: AuthContext, workspace_id: UUID, artifact_id: UUID) -> str:
        from application.artifact_indexer import SOURCES, tenant_scope

        with tenant_scope(ctx.tenant_id):
            # Try common models by looking up the artifact row.
            try:
                from persistence.models import Artifact

                artifact = Artifact.objects.filter(
                    id=artifact_id, tenant_id=ctx.tenant_id, workspace_id=workspace_id
                ).first()
            except Exception:
                artifact = None
            if artifact is None:
                return ""
            artifact_type = getattr(artifact, "artifact_type", None)
            spec = SOURCES.get(str(artifact_type)) if artifact_type else None
            if spec is None:
                return str(getattr(artifact, "title", "") or "")
            try:
                row = spec.model()._default_manager.filter(
                    artifact_id=artifact_id, tenant_id=ctx.tenant_id
                ).first()
                if row is None and str(artifact_type) == "TraceLink":
                    row = spec.model()._default_manager.filter(
                        id=artifact_id, tenant_id=ctx.tenant_id
                    ).first()
            except Exception:
                return ""
            if row is None:
                return ""
            return spec.render(row)

    def _query_type(
        self,
        *,
        port: Any,
        entity_type: str,
        query_vector: list[float],
        query_text: str,
        tenant_id: Any,
        workspace_id: UUID,
        exclude_id: UUID | None,
        ctx: AuthContext,
        limit: int,
    ) -> list[SimilarArtifactHit]:
        # pgvector only supports 3 collections.
        backend = str(getattr(port, "vector_backend", "pgvector"))
        if backend == "pgvector" and entity_type not in _PGVECTOR_TYPES:
            return []

        workspace_field = _WORKSPACE_FIELDS.get(entity_type)
        try:
            raw_hits = port.query_similar(
                collection=entity_type,
                query_vector=query_vector,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                workspace_field=workspace_field,
                exclude_id=exclude_id,
                limit=limit,
                iterative_scan=False,
                query_text=query_text,
                ctx=ctx,
                include_outdated=False,
            )
        except (QdrantBackendUnavailableError, PgVectorBackendUnavailableError) as exc:
            logger.warning("similar_artifacts: vector query unavailable for %s: %s", entity_type, exc)
            mark_request_degraded(port, "qdrant_unavailable")
            return []
        except Exception:
            logger.warning("similar_artifacts: query failed for %s", entity_type, exc_info=True)
            return []

        if not raw_hits:
            return []

        # For fallback-served pgvector results, enforce permission/read gate.
        if serves_from_fallback(port):
            from application.vector_port import hydrate_vector_hits

            raw_hits = hydrate_vector_hits(
                collection=entity_type,
                hits=raw_hits,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                ctx=ctx,
                include_outdated=False,
            )

        # Hydrate display fields.
        from application.vector_port import _hydrate_rows, _row_text

        rows = _hydrate_rows(
            entity_type,
            [h.id for h in raw_hits],
            tenant_id,
            workspace_id,
            ctx,
            include_outdated=False,
        )
        # If the port was plain pgvector (not qdrant adapter and not fallback wrapper),
        # _hydrate_rows gives us permission filtering too - use it as source of truth.
        # This also ensures we never expose unreadable rows.
        hits: list[SimilarArtifactHit] = []
        for hit in raw_hits:
            row = rows.get(hit.id)
            if row is None:
                # May have been filtered by permission/outdated check.
                continue
            title, description = _row_text(row)
            # uid/artifact_id best-effort
            uid = getattr(row, "uid", None)
            artifact_id = getattr(row, "artifact_id", None)
            raw_similarity = _cosine_similarity(float(hit.distance))
            score = _clamp_unit_interval(raw_similarity)
            hits.append(
                SimilarArtifactHit(
                    id=str(hit.id),
                    artifact_type=entity_type,
                    title=title or "",
                    description=(description or "")[:500],
                    workspace_id=str(getattr(row, "workspace_id", workspace_id) or workspace_id),
                    relevance_score=score,
                    similarity_raw=raw_similarity,
                    uid=str(uid) if uid else None,
                    artifact_id=str(artifact_id) if artifact_id else None,
                    explain={
                        "semantic": {
                            "score": score,
                            "cosine_similarity_raw": raw_similarity,
                            "distance": float(hit.distance),
                        }
                    },
                )
            )
        return hits

    def _lookup_memory_hints(
        self,
        *,
        ctx: AuthContext,
        workspace_id: UUID,
        query_text: str,
        hits: list[SimilarArtifactHit],
    ) -> list[dict[str, Any]]:
        """Best-effort: consult memory for prior duplicate/merge decisions."""
        try:
            from application.memory_entry_service import MemoryEntryService

            svc = MemoryEntryService()
            # Query memory with a small, relevant query.
            titles = " ".join(h.title for h in hits[:3] if h.title)
            q = f"duplicate decision {titles}".strip()[:200]
            if not q:
                return []
            result = svc.query(
                ctx=ctx,
                workspace_id=workspace_id,
                query=q,
                scope="workspace",
                top_k=3,
                min_score=0.0,
            )
            items = []
            for entry in (getattr(result, "results", None) or [])[:3]:
                content = getattr(entry, "content", None) or getattr(entry, "text", None)
                if not content and isinstance(entry, dict):
                    content = entry.get("content") or entry.get("text")
                if not content:
                    continue
                items.append(
                    {
                        "id": str(getattr(entry, "id", "") or entry.get("id", "")),
                        "content": str(content)[:300],
                        "scope": str(getattr(entry, "scope", "") or entry.get("scope", "workspace")),
                    }
                )
            return items
        except Exception:
            logger.debug("similar_artifacts: memory hint lookup failed", exc_info=True)
            return []
