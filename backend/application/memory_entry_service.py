"""MemoryEntryService — the single façade for memory reads/writes (RFC #1002 PR B).

REST (``memory.memory_rest``) and MCP (``mcp_server.tools.memory``) both go
through this service, mirroring ADR-01's Single-Entry-Point pattern: neither
adapter touches the ``MemoryEntry`` model or a ``MemoryBackend`` directly.

Persistence always goes through the active :class:`~memory.backends.MemoryBackend`
(pgvector or honcho), resolved via ``get_memory_backend()``; the service only
reads the canonical ``mem_memory_entry`` rows to assemble the rich
:data:`MemoryEntryView` (owner ids/provenance a backend ref does not carry).

Every response carries ``backend`` + ``degraded`` (F9): ``degraded`` is derived
from the cached backend health in :mod:`memory.health`, so "the backend is
down" is distinguishable from "nothing is remembered" — a read that returns no
rows still answers ``degraded=True`` while the backend is unhealthy.

``digest()`` (RFC #1002 F6 / Phase 3) is implemented here as the single read
that answers "what does this scope remember right now?" — it delegates to the
active backend's own digest, so the rich engine-side artefact (e.g. Honcho's
peer representation) is what the caller receives instead of a fact dump the
service would have to summarise itself. It is a read and therefore subject to
exactly the same authorisation check as :meth:`list`/:meth:`search`.

``ask()`` (natural-language access) is the generative sibling of the digest: it
delegates to the active backend's ``ask`` (on Honcho, the engine's dialectic
surface) so a caller can ask a question in prose instead of rendering facts.
It resolves scope and authorisation exactly like ``digest`` and degrades on a
backend without a dialectic engine.
"""
from __future__ import annotations

import builtins
import logging
import time
from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

from django.db import transaction

from memory.backends import (
    DEFAULT_SEARCH_MIN_SCORE,
    SEARCH_MIN_SCORE_KEY,
    VALID_QUERY_SOURCES,
    VALID_REASONING_LEVELS,
    MemoryAnswer,
    MemoryDigest,
    MemoryEntryId,
    MemoryEntryRef,
    SessionSummary,
    _tenant_context,
    active_memory_backend_name,
    active_memory_capabilities,
    get_memory_backend,
)
from memory.health import envelope, is_degraded
from memory.models import MemoryEntry
from memory.policy import (
    MemoryPermissionDenied,
    MemoryPolicy,
)
from memory.ratelimit import check_write_rate_limit
from persistence.errors import NotFoundError, ValidationError
from persistence.identifiers import parse_uuid_or_none

from .base import ServiceBase

logger = logging.getLogger(__name__)

#: Upper bound on ``page_size`` so a caller cannot turn a listing into a full
#: table dump. Mirrors ``memory_rest.SystemMemoryEntriesListView.MAX_PAGE_SIZE``.
MAX_PAGE_SIZE = 200

#: Default page size when the caller does not supply one.
DEFAULT_PAGE_SIZE = 25

#: Bounded scan used when filtering by ``contributor_user_id`` (an
#: admin-only filter that no ``MemoryBackend.list_entries`` supports). The scan
#: is capped so a pathological contributor query cannot load the whole table;
#: ``total`` is the number of matches *within* this window. Documented
#: trade-off — this is an admin debugging surface, not a paging contract.
CONTRIBUTOR_SCAN_LIMIT = 500

#: Scopes a caller may name. Kept next to the service so a typo fails with a
#: clear ValidationError before any backend call.
VALID_SCOPES = ("user", "workspace", "artifact")

#: Upper bound on :meth:`MemoryEntryService.ask`'s ``query``. Honcho rejects a
#: query longer than 10000 characters with HTTP 422; without this check that
#: rejection collapses into the same ``degraded=True`` as an outage, which is
#: indistinguishable to the caller. Validated here so an over-long question is
#: a clear ``ValidationError`` instead.
MAX_ASK_QUERY_CHARS = 10000


def _parse_clamped_int(
    raw: Any,
    *,
    source: str,
    minimum: int,
    maximum: int | None = None,
) -> int:
    """Parse *raw* as an int and clamp it to ``[minimum, maximum]`` (#1514)."""
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            f"{source} must be an integer, got {raw!r}"
        ) from exc
    value = max(minimum, value)
    return value if maximum is None else min(value, maximum)


def _parse_score(raw: Any, *, source: str) -> float:
    """Validate one relevance floor as a float in ``[0, 1]`` (#2261)."""
    if isinstance(raw, bool):
        # ``float(True) == 1.0`` would silently turn a boolean into a floor.
        raise ValidationError(f"{source} must be a number in [0, 1], got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            f"{source} must be a number in [0, 1], got {raw!r}"
        ) from exc
    if not 0.0 <= value <= 1.0:
        raise ValidationError(f"{source} must be in [0, 1], got {value}")
    return value


def resolve_search_min_score(
    ctx: Any, *, workspace_id: Any = None, min_score: Any = None
) -> float:
    """Resolve the memory search relevance floor (#2261).

    An explicit ``min_score`` from the caller wins (and is validated). Without
    one, the Q1 preference ``memory.search.min_score`` is resolved at the
    workspace level and then the tenant-global level; when neither is set (or
    the key is unavailable for any reason) the sane default
    :data:`DEFAULT_SEARCH_MIN_SCORE` applies. ``0`` disables the floor and
    restores the historical "top-k whatever" behaviour.
    """
    if min_score is not None:
        return _parse_score(min_score, source="min_score")
    resolved_workspace = parse_uuid_or_none(workspace_id) or getattr(ctx, "workspace_id", None)
    try:
        from application.preference_service import resolve_for

        value, _source = resolve_for(
            tenant_id=ctx.tenant_id,
            workspace_id=resolved_workspace,
            user_id=None,
            key=SEARCH_MIN_SCORE_KEY,
        )
        return _parse_score(value, source=SEARCH_MIN_SCORE_KEY)
    except Exception:  # noqa: BLE001 - a read must never fail on config
        logger.debug(
            "memory search: could not resolve %s; using default %.3f",
            SEARCH_MIN_SCORE_KEY,
            DEFAULT_SEARCH_MIN_SCORE,
            exc_info=True,
        )
        return DEFAULT_SEARCH_MIN_SCORE


def _session_summary_rows(summaries: Sequence[SessionSummary]) -> list[dict[str, Any]]:
    """Render summaries as the response's rows, sorted by the T-A4-5 contract.

    Order is ``created_at`` ascending, then ``kind`` ascending, identical for
    both transports because both consume this one rendering. A summary without
    a readable timestamp sorts LAST (it is still returned); the ``kind``
    tie-break makes same-timestamp answers deterministic instead of
    engine-order-dependent. ``created_at`` is serialised to ISO-8601 or
    ``None``.
    """

    def _key(summary: SessionSummary) -> tuple[bool, float, str]:
        created = summary.created_at
        return (
            created is None,
            created.timestamp() if created is not None else 0.0,
            summary.kind,
        )

    return [
        {
            "kind": summary.kind,
            "text": summary.text,
            "created_at": summary.created_at.isoformat()
            if summary.created_at is not None
            else None,
        }
        for summary in sorted(summaries, key=_key)
    ]


class MemoryEntryService(ServiceBase):
    """Single façade for consolidated memory entries over ``MemoryBackend``."""

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write(
        self,
        ctx: Any,
        *,
        content: str,
        scope: str,
        workspace_id: Any = None,
        artifact_id: Any = None,
        confidence: float = 1.0,
        source_event_id: Any = None,
        change_reason: str | None = None,
        artifact_workspace_id: Any = None,
    ) -> dict[str, Any]:
        """Create one memory entry for ``scope`` and return its view.

        ``scope="user"`` writes for ``ctx.user_id`` (any authenticated caller);
        ``scope="workspace"`` requires Editor+ in ``workspace_id``;
        ``scope="artifact"`` requires Editor+ in the artifact's workspace. The
        write ratelimit (:mod:`memory.ratelimit`) is enforced *before* the
        backend call.
        """
        content = (content or "").strip()
        if not content:
            raise ValidationError("content must not be empty")
        self._validate_scope(scope)
        self._validate_scope_target(scope, workspace_id, artifact_id)

        with _tenant_context(ctx.tenant_id), transaction.atomic():
            MemoryPolicy.assert_can_write(
                ctx,
                scope=scope,
                workspace_id=workspace_id,
                artifact_id=artifact_id,
                artifact_workspace_id=artifact_workspace_id,
            )
            check_write_rate_limit(ctx)
            backend = get_memory_backend()
            scope_id = self._scope_id(ctx, scope, workspace_id, artifact_id)
            ref = backend.write(
                ctx.tenant_id,
                scope,
                scope_id,
                content,
                contributor_user_id=ctx.user_id,
                source_event_id=parse_uuid_or_none(source_event_id),
                confidence=confidence,
            )
            entry = self._fetch_entry(ref.entry_id)
            view = self._view(ref=ref, row=entry, scope=scope, scope_id=scope_id)
            self._audit(
                ctx,
                operation="create",
                entity_type="MemoryEntry",
                entity_id=self._entry_uuid(ref.entry_id),
                change_reason=change_reason,
            )
        return view

    def list(
        self,
        ctx: Any,
        *,
        workspace_id: Any = None,
        scope: str | None = None,
        artifact_id: Any = None,
        contributor_user_id: Any = None,
        q: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> dict[str, Any]:
        """Return one page of live entries for a single scope.

        ``scope`` defaults to ``artifact`` when ``artifact_id`` is given, else
        ``workspace`` when ``workspace_id`` is given, else ``user``. Results
        carry the ``backend``/``degraded`` envelope.
        """
        scope = self._default_scope(scope, workspace_id, artifact_id)
        self._validate_scope(scope)
        self._validate_scope_target(scope, workspace_id, artifact_id)
        if contributor_user_id is not None:
            # "Only surfaced to admins": a caller may inspect their own
            # contribution, anyone else only with System-Admin standing.
            if parse_uuid_or_none(contributor_user_id) != ctx.user_id and not MemoryPolicy.can_purge(ctx):
                raise MemoryPermissionDenied(
                    "Permission denied: only System-Admins may filter by contributor"
                )

        page = _parse_clamped_int(page, source="page", minimum=1)
        page_size = _parse_clamped_int(
            page_size, source="page_size", minimum=1, maximum=MAX_PAGE_SIZE
        )
        offset = (page - 1) * page_size

        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(ctx, scope, workspace_id, artifact_id)
            backend = get_memory_backend()
            scope_id = self._scope_id(ctx, scope, workspace_id, artifact_id)
            if contributor_user_id is not None:
                items, total = self._contributor_page(
                    backend,
                    ctx,
                    scope,
                    scope_id,
                    contributor_user_id,
                    q,
                    offset,
                    page_size,
                )
            else:
                refs, total = backend.list_entries(
                    ctx.tenant_id,
                    scope,
                    scope_id,
                    limit=page_size,
                    offset=offset,
                    q=q,
                )
                items = self._views_for_refs(refs, scope=scope, scope_id=scope_id)
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            **envelope(),
        }

    def aggregate(
        self,
        ctx: Any,
        *,
        workspace_id: Any = None,
        scope: str | None = None,
        artifact_id: Any = None,
    ) -> dict[str, Any]:
        """Return ``{"entry_count", "last_updated_at"}`` for one scope.

        The read goes through the ACTIVE memory backend (the newest page's
        ``total`` plus its first ref's ``created_at``, all backends page
        newest-first) instead of counting the relational mirror directly, so
        the aggregate follows whichever backend is configured -- the same
        source of truth as :meth:`delete_scope` and :meth:`list`.

        Deliberately NARROWER than a raw row count: superseded entries
        (``superseded_by`` set) are history, not live memory, so they are
        excluded from both ``entry_count`` and ``last_updated_at``. When every
        entry of the scope has been superseded the answer is
        ``entry_count=0, last_updated_at=None``.
        """
        scope = self._default_scope(scope, workspace_id, artifact_id)
        self._validate_scope(scope)
        self._validate_scope_target(scope, workspace_id, artifact_id)
        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(ctx, scope, workspace_id, artifact_id)
            backend = get_memory_backend()
            scope_id = self._scope_id(ctx, scope, workspace_id, artifact_id)
            refs, total = backend.list_entries(
                ctx.tenant_id, scope, scope_id, limit=1
            )
        return {
            "entry_count": total,
            "last_updated_at": refs[0].created_at if refs else None,
        }

    def search(
        self,
        ctx: Any,
        *,
        query: str,
        scopes: Any = None,
        workspace_id: Any = None,
        artifact_id: Any = None,
        top_k: int = 5,
        source: str = "facts",
        min_score: Any = None,
    ) -> dict[str, Any]:
        """Semantic search across one or more scopes, merged by relevance.

        ``scopes`` defaults to ``artifact`` when ``artifact_id`` is given, else
        ``workspace`` when ``workspace_id`` is given, else ``user``. Every
        requested scope must be readable by the caller (fail-closed).

        ``source`` (Plan A T-A4-3) selects WHAT is searched and is passed
        through to :meth:`MemoryBackend.query`:

        * ``facts`` (default) -- unchanged behaviour, the engine's
          stored/derived conclusion search;
        * ``derived`` -- the backend's message-level (raw messages) recall for
          the same, already-authorised scopes (on Honcho: ``peer.search``, i.e.
          messages authored by that scope's own peer -- NOT Honcho's derived
          conclusions; see :meth:`HonchoMemoryBackend.query`);
        * ``all`` -- both, de-duplicated.

        ``min_score`` (#2261) is a relevance floor in ``[0, 1]``. Every hit now
        carries a real ``score``; hits below the floor are dropped instead of
        being padded back up to ``top_k``, so a query for a term that no longer
        exists honestly answers ``items: []``. When omitted, the floor comes
        from the Q1 preference ``memory.search.min_score`` (workspace, then
        tenant-global) with :data:`DEFAULT_SEARCH_MIN_SCORE` as default; ``0``
        disables filtering. A hit whose backend could not compute a score is
        dropped when a floor is active and reported as ``degraded`` with
        ``detail="search_scores_unavailable"`` if that leaves nothing.

        On a backend whose ``capabilities.search_derived`` is ``False``
        (``pgvector``, ``qdrant``) both ``derived`` and ``all`` answer an empty
        ``items`` list with ``degraded=True, detail="unsupported"`` -- the
        contract's "cannot serve this source" answer, never a silent fall-back
        to ``facts``. Authorization is still evaluated first, so an unauthorised
        caller gets its normal 403 instead of a capability message.

        A per-scope backend failure does not abort the search: the failing
        scope is skipped and the top-level response surfaces it as
        ``ok=False, degraded=True`` with a ``detail`` of the form
        ``search_backend_error:<ExceptionClassName>`` (the raw message is logged,
        never returned). This is how "the backend is down" stays
        distinguishable from "nothing is remembered" (F9).
        """
        query = (query or "").strip()
        if not query:
            raise ValidationError("query must not be empty")
        if source is None:
            source = "facts"
        if not isinstance(source, str):
            # A non-string (e.g. ``{"source": 123}`` over MCP) must be a
            # validation error, not an ``AttributeError`` from ``.strip()`` --
            # which would surface as a 500 / INTERNAL_ERROR instead of 400.
            raise ValidationError(
                f"unknown search source {source!r}; expected one of "
                f"{', '.join(VALID_QUERY_SOURCES)}"
            )
        source = source.strip().lower() or "facts"
        if source not in VALID_QUERY_SOURCES:
            raise ValidationError(
                f"unknown search source {source!r}; expected one of "
                f"{', '.join(VALID_QUERY_SOURCES)}"
            )
        scope_list = self._normalize_scopes(scopes, workspace_id, artifact_id)
        top_k = _parse_clamped_int(
            top_k, source="top_k", minimum=1, maximum=MAX_PAGE_SIZE
        )
        score_floor = resolve_search_min_score(
            ctx, workspace_id=workspace_id, min_score=min_score
        )

        merged: list[tuple[float | None, str, MemoryEntryRef, str, UUID]] = []
        seen: set = set()
        backend_error: str | None = None
        unscored_dropped = False

        with _tenant_context(ctx.tenant_id):
            for scope in scope_list:
                self._assert_can_read_scope(ctx, scope, workspace_id, artifact_id)
            backend = get_memory_backend()
            if not backend.query_source_supported(source):
                # T-A4-3 contract: an unsupported source is an empty answer
                # plus an explicit degradation reason. ``ok=False`` keeps the
                # envelope invariant ``degraded == (not ok) or health.degraded``
                # intact -- this call could not answer what was asked.
                from memory.relevance import relevance_metadata

                response = {
                    "items": [],
                    "query": query,
                    "scopes": scope_list,
                    "min_score": score_floor,
                    **relevance_metadata(
                        min_score=score_floor,
                        total_count=0,
                        partial_index=True,
                    ),
                    **envelope(),
                }
                response["ok"] = False
                response["degraded"] = True
                response["detail"] = "unsupported"
                return response
            for scope in scope_list:
                scope_id = self._scope_id(ctx, scope, workspace_id, artifact_id)
                try:
                    refs = backend.query(
                        ctx.tenant_id, scope, scope_id, query, top_k=top_k, source=source
                    )
                except Exception as exc:  # noqa: BLE001 - F9: report, never swallow
                    # Label the cause like the engine surfaces do
                    # (``engine_error:<Class>``) so a backend outage is
                    # distinguishable from "nothing remembered". Only the
                    # exception *class* travels in the response -- the raw
                    # message can leak backend/query internals and would make
                    # the detail unstable across occurrences of one class; the
                    # full message goes to the log instead.
                    backend_error = f"search_backend_error:{type(exc).__name__}"
                    logger.warning("memory search scope=%s failed: %r", scope, exc)
                    continue
                for ref in refs:
                    key = str(ref.entry_id)
                    if key in seen:
                        continue
                    # #2261: a floor can only judge hits that carry a score.
                    # When it is active, an unscored hit is dropped (it cannot
                    # be proven relevant); that outcome is reported below
                    # instead of masquerading as a clean empty answer.
                    if score_floor > 0 and ref.score is None:
                        unscored_dropped = True
                        continue
                    if score_floor > 0 and (ref.score or 0.0) < score_floor:
                        continue
                    seen.add(key)
                    merged.append((ref.score, key, ref, scope, scope_id))

            # Highest relevance first; hits without a score sort last.
            merged.sort(
                key=lambda row: (
                    row[0] is None,
                    -(row[0] if row[0] is not None else 0.0),
                )
            )
            refs_sorted = [row[2] for row in merged[:top_k]]
            items = self._views_for_refs(refs_sorted, scope=None, scope_id=None)

        degraded = is_degraded() or backend_error is not None
        for item in items:
            item["degraded"] = degraded
            if backend_error is not None:
                item["detail"] = backend_error
        from memory.relevance import relevance_metadata

        degraded_for_response = is_degraded() or backend_error is not None
        reliability = relevance_metadata(
            min_score=score_floor,
            total_count=len(items),
            partial_index=degraded_for_response,
        )
        response = {
            "items": items,
            "query": query,
            "scopes": scope_list,
            "min_score": score_floor,
            **reliability,
            **envelope(),
        }
        if backend_error is not None:
            # A failing scope must surface at the TOP level too: when every
            # scope errors ``items`` is empty, so the per-item stamp above
            # never runs and the envelope's cached health probe would report a
            # healthy backend -- making an outage look like an empty result.
            # ``ok=False`` keeps the envelope invariant
            # ``degraded == (not ok) or health.degraded`` intact: this call
            # could not reach the backend, so it is not a successful answer.
            response["ok"] = False
            response["degraded"] = True
            response["detail"] = backend_error
        elif unscored_dropped and not items and score_floor > 0:
            # No backend error, but hits existed that we could not score: that
            # is "cannot judge", not "nothing remembered" (F9).
            response["ok"] = False
            response["degraded"] = True
            response["detail"] = "search_scores_unavailable"
        return response

    def get(self, ctx: Any, *, entry_id: MemoryEntryId) -> dict[str, Any]:
        """Return one entry's full view (provenance included)."""
        with _tenant_context(ctx.tenant_id):
            entry = self._resolve_entry(entry_id)
            if entry is None:
                raise NotFoundError(f"Memory entry {entry_id} not found")
            MemoryPolicy.assert_can_read(ctx, entry)
            ref = None
            view = self._view(ref=ref, row=entry, scope=entry.scope, scope_id=None)
        return view

    def forget(
        self, ctx: Any, *, entry_id: MemoryEntryId, change_reason: str | None = None
    ) -> None:
        """Delete one entry (local row + external backend object)."""
        with _tenant_context(ctx.tenant_id):
            entry = self._resolve_entry(entry_id)
            if entry is None:
                raise NotFoundError(f"Memory entry {entry_id} not found")
            MemoryPolicy.assert_can_delete(ctx, entry)
            get_memory_backend().delete_entry(ctx.tenant_id, entry_id)
            self._audit(
                ctx,
                operation="delete",
                entity_type="MemoryEntry",
                entity_id=entry.id,
                change_reason=change_reason,
            )

    def update(
        self,
        ctx: Any,
        *,
        entry_id: MemoryEntryId,
        content: str,
        confidence: float | None = None,
        change_reason: str | None = None,
    ) -> dict[str, Any]:
        """Replace one entry's content, preserving history (PATCH semantics).

        An edit must not mutate a remembered fact in place: the old row stays
        (audit/history) and the corrected content becomes a NEW entry in the
        SAME scope, with the old row's ``superseded_by`` pointing at it -- the
        exact forward-supersede convention :meth:`promote` and the
        consolidation contradiction path already use. The caller therefore gets
        a *new* ``entry_id`` back.

        Authorisation is :meth:`MemoryPolicy.can_update` (owner for
        ``scope="user"``, Editor+ in the owning workspace for
        ``workspace``/``artifact``) and the ``memory.write`` rate limiter is
        charged, because the write re-embeds the content and spends the same
        budget as a create.
        """
        content = (content or "").strip()
        if not content:
            raise ValidationError("content must not be empty")

        with _tenant_context(ctx.tenant_id):
            entry = self._resolve_entry(entry_id)
            if entry is None:
                raise NotFoundError(f"Memory entry {entry_id} not found")
            MemoryPolicy.assert_can_update(ctx, entry)
            check_write_rate_limit(ctx)
            scope = entry.scope
            self._validate_scope(scope)
            scope_id = self._entry_scope_id(entry)
            backend = get_memory_backend()
            ref = backend.write(
                ctx.tenant_id,
                scope,
                scope_id,
                content,
                contributor_user_id=ctx.user_id,
                source_event_id=entry.source_event_id,
                language=entry.language,
                confidence=(
                    confidence if confidence is not None else entry.confidence
                ),
                entity_type=entry.entity_type,
            )
            new_entry = self._resolve_entry(ref.entry_id)
            new_uuid = (
                new_entry.id
                if new_entry is not None
                else parse_uuid_or_none(ref.entry_id)
            )
            if new_uuid is not None:
                MemoryEntry.objects.filter(id=entry.id).update(superseded_by_id=new_uuid)
            view = self._view(ref=ref, row=new_entry, scope=scope, scope_id=scope_id)
            self._audit(
                ctx,
                operation="update",
                entity_type="MemoryEntry",
                entity_id=entry.id,
                change_reason=(
                    f"{change_reason + ' ' if change_reason else ''}"
                    f"content_replaced superseded_by={view['entry_id']}"
                ),
            )
        return view

    def delete_scope(
        self,
        ctx: Any,
        *,
        scope: str,
        workspace_id: Any = None,
        artifact_id: Any = None,
        change_reason: str | None = None,
    ) -> int:
        """Delete every entry of one scope; return the number of rows removed."""
        self._validate_scope(scope)
        self._validate_scope_target(scope, workspace_id, artifact_id)
        with _tenant_context(ctx.tenant_id):
            self._assert_can_delete_scope(ctx, scope, workspace_id, artifact_id)
            scope_id = self._scope_id(ctx, scope, workspace_id, artifact_id)
            removed = get_memory_backend().delete_scope(ctx.tenant_id, scope, scope_id)
            self._audit(
                ctx,
                operation="delete",
                entity_type="MemoryEntry",
                entity_id=scope_id,
                change_reason=(
                    f"{change_reason + ' ' if change_reason else ''}"
                    f"scope={scope} deleted={removed}"
                ),
            )
            return removed

    def promote(
        self,
        ctx: Any,
        *,
        entry_id: MemoryEntryId,
        target_scope: str = "workspace",
        workspace_id: Any = None,
        change_reason: str | None = None,
    ) -> dict[str, Any]:
        """Promote a ``user``-scoped entry into ``workspace`` scope.

        Writes a new workspace-scoped entry carrying the same content and
        provenance, then marks the original ``superseded_by`` the new entry. The
        target workspace is ``workspace_id`` or, failing that, the active
        request workspace (``ctx.workspace_id``); Editor+ is required.
        """
        if target_scope != "workspace":
            raise ValidationError(
                f"Unsupported promote target_scope: {target_scope!r} (only 'workspace')"
            )
        if workspace_id is None:
            target_workspace_id = getattr(ctx, "workspace_id", None)
        else:
            target_workspace_id = parse_uuid_or_none(workspace_id)
            if target_workspace_id is None:
                raise ValidationError(f"Invalid workspace_id: {workspace_id!r}")
        if target_workspace_id is None:
            raise ValidationError("workspace_id is required to promote into workspace scope")

        with _tenant_context(ctx.tenant_id):
            entry = self._resolve_entry(entry_id)
            if entry is None:
                raise NotFoundError(f"Memory entry {entry_id} not found")
            if entry.scope != MemoryEntry.SCOPE_USER or entry.user_id != ctx.user_id:
                raise MemoryPermissionDenied(
                    "Only the owner may promote their own user-scoped memory"
                )
            MemoryPolicy.assert_can_write(
                ctx, scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=target_workspace_id
            )
            check_write_rate_limit(ctx)
            backend = get_memory_backend()
            ref = backend.write(
                ctx.tenant_id,
                MemoryEntry.SCOPE_WORKSPACE,
                target_workspace_id,
                entry.content,
                contributor_user_id=entry.contributor_user_id or ctx.user_id,
                source_event_id=entry.source_event_id,
                language=entry.language,
                confidence=entry.confidence,
                entity_type=entry.entity_type,
            )
            new_entry = self._resolve_entry(ref.entry_id)
            new_uuid = (
                new_entry.id
                if new_entry is not None
                else parse_uuid_or_none(ref.entry_id)
            )
            if new_uuid is not None:
                # Same-tenant update through the tenant-scoped manager: the
                # active instance cannot be used because it belongs to the
                # user-scoped row, and ``update()`` also avoids a full save of
                # every provenance column.
                MemoryEntry.objects.filter(id=entry.id).update(superseded_by_id=new_uuid)
            view = self._view(
                ref=ref,
                row=new_entry,
                scope=MemoryEntry.SCOPE_WORKSPACE,
                scope_id=target_workspace_id,
            )
            self._audit(
                ctx,
                operation="update",
                entity_type="MemoryEntry",
                entity_id=entry.id,
                change_reason=(
                    f"{change_reason + ' ' if change_reason else ''}"
                    f"promoted_to=workspace superseded_by={view['entry_id']}"
                ),
            )
        return view

    def health(self) -> dict[str, Any]:
        """Return the structured backend health envelope."""
        return envelope()

    def digest(
        self,
        ctx: Any,
        *,
        workspace_id: Any,
        artifact_id: Any = None,
    ) -> MemoryDigest:
        """Return the active backend's digest for one scope (RFC #1002 F6).

        Scope resolution mirrors :meth:`list`: ``artifact_id`` given ⇒
        ``scope="artifact"`` with that artifact as the scope id, otherwise
        ``scope="workspace"`` with ``workspace_id``. The artifact's owning
        workspace is resolved by the policy, so a caller cannot aim a digest at
        an artifact of a workspace they have no role in.

        Authorisation is the read matrix from :class:`MemoryPolicy` (any active
        role in the workspace / in the artifact's workspace) — a digest exposes
        the same facts ``list`` would, so it must not be reachable with fewer
        rights. The scope check runs *before* the backend call, so a denied
        caller never triggers an external request.

        The returned :class:`~memory.backends.MemoryDigest` carries its own
        ``degraded`` flag: a reachable-but-failing backend degrades inside the
        backend rather than raising, and ``service.health()``/:func:`envelope`
        keep describing the *backend* status, which is a different question.
        """
        scope, scope_id, resolved_workspace_id, resolved_artifact_id = (
            self._resolve_read_scope(workspace_id, artifact_id)
        )

        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(
                ctx,
                scope,
                workspace_id=resolved_workspace_id,
                artifact_id=resolved_artifact_id,
            )
            return get_memory_backend().digest(ctx.tenant_id, scope, scope_id)

    def ask(
        self,
        ctx: Any,
        *,
        query: str,
        workspace_id: Any,
        artifact_id: Any = None,
        reasoning_level: str | None = None,
    ) -> MemoryAnswer:
        """Answer a natural-language ``query`` from one scope's memory.

        The generative counterpart of :meth:`search`: instead of returning
        similar entries it delegates to the active backend's
        :meth:`~memory.backends.MemoryBackend.ask`, so on Honcho the engine's
        dialectic surface answers the question directly. On a backend without a
        dialectic engine (pgvector) the backend degrades
        (``degraded=True``).

        Scope resolution and authorisation are identical to :meth:`digest` --
        ``artifact_id`` given ⇒ the artifact scope (its owning workspace
        resolved by the policy), else the workspace scope. An answer exposes
        the same facts ``list``/``search`` would, so it is gated by the same
        read matrix, and the scope check runs *before* the backend call so a
        denied caller never triggers an external request.

        ``query`` must not be blank and must be at most
        :data:`MAX_ASK_QUERY_CHARS` characters (Honcho's own request bound),
        and ``reasoning_level`` (when given) must be one of
        :data:`~memory.backends.VALID_REASONING_LEVELS`; both are rejected with
        a :class:`~persistence.errors.ValidationError` before any backend call.
        The returned :class:`~memory.backends.MemoryAnswer` carries its own
        ``degraded`` flag (never raises). Issue #2333 records the measured
        latency and the backend's ask timeout on the audit trail (see
        :meth:`_record_ask_latency`); the answer payload itself is unchanged.
        """
        query = (query or "").strip()
        if not query:
            raise ValidationError("query must not be empty")
        # T-A0b-2: the bound belongs to the backend, not to this service.
        # MAX_ASK_QUERY_CHARS stays as a deprecated module constant because
        # tests/importers use it, but the runtime check reads the declaration.
        ask_limit = active_memory_capabilities().max_ask_query_chars
        if len(query) > ask_limit:
            raise ValidationError(
                f"query must be at most {ask_limit} characters for backend "
                f"{active_memory_backend_name()}"
            )
        if reasoning_level is not None and reasoning_level not in VALID_REASONING_LEVELS:
            raise ValidationError(
                f"Unknown reasoning_level: {reasoning_level!r} "
                f"(expected one of {VALID_REASONING_LEVELS})"
            )

        scope, scope_id, resolved_workspace_id, resolved_artifact_id = (
            self._resolve_read_scope(workspace_id, artifact_id)
        )

        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(
                ctx,
                scope,
                workspace_id=resolved_workspace_id,
                artifact_id=resolved_artifact_id,
            )
            # Issue #2333: measure the ask and record its latency on the audit
            # trail. The timeout comes from the BACKEND -- None stays null
            # (pgvector/Qdrant have no bounded ask), never a made-up default.
            backend = get_memory_backend()
            timeout_s = backend.ask_timeout_seconds()
            started_at = time.monotonic()
            answer = backend.ask(
                ctx.tenant_id,
                scope,
                scope_id,
                query,
                reasoning_level=reasoning_level,
            )
            self._record_ask_latency(
                answer,
                artifact_id=resolved_artifact_id or resolved_workspace_id,
                duration_ms=int((time.monotonic() - started_at) * 1000),
                timeout_s=timeout_s,
            )
            return answer

    @staticmethod
    def _record_ask_latency(
        answer: MemoryAnswer,
        *,
        artifact_id: UUID | None,
        duration_ms: int,
        timeout_s: float | None,
    ) -> None:
        """Audit an ask's measured latency and warn when it is near budget.

        Issue #2333: purely observational -- it never mutates *answer* nor
        raises (``LlmAuditLogger`` swallows its own write failures), so the
        five-key MCP/REST payload of ``memory.ask`` is unchanged.
        """
        from llm_adapter.audit_logger import LlmAuditLogger
        from llm_adapter.timeouts import warn_if_near_timeout

        warn_if_near_timeout(
            logger,
            purpose="memory_ask",
            provider=answer.backend,
            model="",
            duration_ms=duration_ms,
            timeout_s=timeout_s,
        )
        LlmAuditLogger().log_llm_call(
            provider=answer.backend,
            capability="memory_ask",
            artifact_id=str(artifact_id) if artifact_id is not None else None,
            token_usage=None,
            success=not answer.degraded,
            error=(answer.detail or "degraded") if answer.degraded else None,
            duration_ms=duration_ms,
            timeout_s=timeout_s,
        )

    def session_summaries(
        self, ctx: Any, *, workspace_id: Any, session_id: str
    ) -> dict[str, Any]:
        """Return the active backend's summaries of ONE session (T-A4-5).

        The single read behind both adapters, so REST and MCP cannot drift on
        the body, the ordering or the isolation decision. Response shape:
        ``{summaries: [{kind, text, created_at}], backend, degraded, detail}``,
        ordered by ``created_at`` and then ``kind`` (the contract in Plan A
        T-A4-5); a summary without a readable timestamp sorts last.

        Isolation (QR-S04) is enforced HERE, before any backend read and
        BEFORE the capability branch: ``session_id`` must be the stable session
        of THIS workspace's peer or of the caller's own user peer, both resolved
        by the backend (:meth:`MemoryBackend.session_ref_for_scope`). Anything
        else -- an unknown id, another workspace's session, another user's
        session -- answers :class:`~persistence.errors.NotFoundError` (404),
        never a distinguishable "exists but forbidden" answer, so the route
        cannot be used to enumerate sessions. A caller with no role in the
        workspace is refused with the normal ``MemoryPolicy`` 403 first.

        That ordering also settles what "unknown" means for a backend with no
        session surface (``pgvector``, ``qdrant``): its
        ``session_ref_for_scope`` answers ``None``, so no caller-named session
        can ever match and EVERY request is a 404. Correct rather than
        unfortunate -- a store that cannot name a session cannot confirm that
        the caller's exists either, and "unbekannt -> 404" (QR-S04) is the whole
        contract. Consequently ``degraded=True, detail="unsupported"`` is only
        reachable for a backend that CAN name the caller's session but declares
        :attr:`MemoryCapabilities.summaries` as ``False``; no such backend ships
        today, so the branch is kept -- it is what a future session-capable
        store with an unfinished summaries surface must hit instead of a
        lie -- and covered by a test double.

        An engine failure is an empty, explicitly degraded answer
        (``detail="engine_error:<Class>"``), never an exception and never a
        fabricated emptiness (F9). ``session_id`` is type-checked here as well
        as at the MCP boundary, so a non-string cannot reach ``.strip()`` (and
        an ``AttributeError`` before the permission check) from any caller.
        """
        workspace_uuid = parse_uuid_or_none(workspace_id)
        if workspace_uuid is None:
            raise ValidationError("workspace_id must be a UUID")
        if not isinstance(session_id, str):
            raise ValidationError("session_id must be a string")
        session_ref = session_id.strip()

        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(
                ctx,
                MemoryEntry.SCOPE_WORKSPACE,
                workspace_id=workspace_uuid,
                artifact_id=None,
            )
            backend = get_memory_backend()
            backend_name = active_memory_backend_name()

            allowed = {
                backend.session_ref_for_scope(
                    ctx.tenant_id, MemoryEntry.SCOPE_WORKSPACE, workspace_uuid
                ),
                backend.session_ref_for_scope(
                    ctx.tenant_id, MemoryEntry.SCOPE_USER, ctx.user_id
                ),
            }
            if session_ref not in allowed:
                raise NotFoundError("Session not found")

            if not backend.capabilities.summaries:
                return {
                    "summaries": [],
                    "backend": backend_name,
                    "degraded": True,
                    "detail": "unsupported",
                }

            try:
                summaries = backend.session_summaries(ctx.tenant_id, session_ref)
            except Exception as exc:  # noqa: BLE001 - F9: report, never raise
                logger.warning(
                    "memory session summaries failed for workspace=%s "
                    "(error type %s); reporting degraded",
                    workspace_uuid,
                    type(exc).__name__,
                )
                return {
                    "summaries": [],
                    "backend": backend_name,
                    "degraded": True,
                    "detail": f"engine_error:{type(exc).__name__}",
                }

            return {
                "summaries": _session_summary_rows(summaries),
                "backend": backend_name,
                "degraded": False,
                "detail": "",
            }

    def workspace_scope_summaries(self, ctx: Any, *, workspace_id: Any) -> dict[str, Any]:
        """Return the active backend's summaries for this workspace's session.

        Used by UI surfaces (review pane) that know a workspace but not the
        backend's internal session id. Same F9 envelope as session_summaries.
        """
        workspace_uuid = parse_uuid_or_none(workspace_id)
        if workspace_uuid is None:
            raise ValidationError("workspace_id must be a UUID")
        with _tenant_context(ctx.tenant_id):
            self._assert_can_read_scope(
                ctx, MemoryEntry.SCOPE_WORKSPACE, workspace_id=workspace_uuid, artifact_id=None
            )
            backend = get_memory_backend()
            backend_name = active_memory_backend_name()
            ref = backend.session_ref_for_scope(
                ctx.tenant_id, MemoryEntry.SCOPE_WORKSPACE, workspace_uuid
            )
            if not ref or not backend.capabilities.summaries:
                return {
                    "summaries": [],
                    "backend": backend_name,
                    "degraded": False,
                    "detail": "unsupported",
                }
            try:
                summaries = backend.session_summaries(ctx.tenant_id, ref)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "memory workspace summaries failed for workspace=%s (%s)",
                    workspace_uuid,
                    type(exc).__name__,
                )
                return {
                    "summaries": [],
                    "backend": backend_name,
                    "degraded": True,
                    "detail": f"engine_error:{type(exc).__name__}",
                }
            return {
                "summaries": _session_summary_rows(summaries),
                "backend": backend_name,
                "degraded": False,
                "detail": "",
            }

    # ------------------------------------------------------------------
    # Internals — scope + permission plumbing
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_scope(scope: str) -> None:
        if scope not in VALID_SCOPES:
            raise ValidationError(
                f"Unknown memory scope: {scope!r} (expected one of {VALID_SCOPES})"
            )

    @staticmethod
    def _validate_scope_target(scope: str, workspace_id: Any, artifact_id: Any) -> None:
        """Enforce the owner-argument contract for *scope*."""
        if scope == MemoryEntry.SCOPE_USER:
            if workspace_id is not None or artifact_id is not None:
                raise ValidationError(
                    "scope='user' must not carry workspace_id or artifact_id"
                )
        elif scope == MemoryEntry.SCOPE_WORKSPACE:
            if workspace_id is None:
                raise ValidationError("workspace_id is required for scope='workspace'")
        elif scope == MemoryEntry.SCOPE_ARTIFACT:
            if artifact_id is None:
                raise ValidationError("artifact_id is required for scope='artifact'")

    @staticmethod
    def _default_scope(
        scope: str | None, workspace_id: Any, artifact_id: Any
    ) -> str:
        """Resolve the default read scope when the caller names none.

        Scope matrix (issue #1248) -- the WRITE scope and the READ default come
        from different places, so this is the single place the read side is
        pinned:

        ===============================  ==============================
        write source                     stored scope
        ===============================  ==============================
        ``memory.write`` (REST/MCP)      caller-supplied ``scope``
        ``memory.extract`` (interview)   LLM-tagged scope; a missing/unknown
                                         scope defaults to ``workspace``
                                         (``memory.tasks._DEFAULT_FACT_SCOPE``)
        ===============================  ==============================

        ===============================  ==============================
        read source                      default scope
        ===============================  ==============================
        ``list``/``search`` + artifact   ``artifact``
        ``list``/``search`` + workspace  ``workspace``
        ``list``/``search`` + neither    ``user``
        workspace panel (``memory_rest``) ``workspace`` (URL carries the id)
        ``/memory/me/`` (self-service)   ``user`` (explicitly passed)
        ===============================  ==============================

        The invariant ``interview.chat`` relies on: a fact extracted from a chat
        turn is filed under the interaction's workspace (or the caller's user
        scope), so reading that same workspace (``memory.list``/``memory.query``
        with the same ``workspace_id``) finds it.
        """
        if scope:
            return scope
        if artifact_id is not None:
            return MemoryEntry.SCOPE_ARTIFACT
        if workspace_id is not None:
            return MemoryEntry.SCOPE_WORKSPACE
        return MemoryEntry.SCOPE_USER

    @staticmethod
    def _normalize_scopes(
        scopes: Any, workspace_id: Any, artifact_id: Any
    ) -> builtins.list[str]:
        if scopes is None:
            return [MemoryEntryService._default_scope(None, workspace_id, artifact_id)]
        if isinstance(scopes, str):
            scopes = [scopes]
        normalized = []
        for scope in scopes:
            if scope not in VALID_SCOPES:
                raise ValidationError(
                    f"Unknown memory scope: {scope!r} (expected one of {VALID_SCOPES})"
                )
            if scope not in normalized:
                normalized.append(scope)
        if not normalized:
            raise ValidationError("scopes must not be empty")
        return normalized

    @staticmethod
    def _scope_id(
        ctx: Any, scope: str, workspace_id: Any, artifact_id: Any
    ) -> UUID:
        """Resolve the backend ``scope_id`` for *scope*."""
        if scope == MemoryEntry.SCOPE_USER:
            return ctx.user_id
        if scope == MemoryEntry.SCOPE_WORKSPACE:
            resolved = parse_uuid_or_none(workspace_id)
        else:
            resolved = parse_uuid_or_none(artifact_id)
        if resolved is None:
            raise ValidationError(f"Invalid id for scope={scope!r}")
        return resolved

    @staticmethod
    def _entry_scope_id(entry: MemoryEntry) -> UUID:
        """Return the backend ``scope_id`` an existing *entry* lives under.

        The inverse of :meth:`_scope_id`: it reads the owner off the row instead
        of resolving it from caller-supplied arguments, so an update rewrites
        the entry in exactly the slice it was stored in.
        """
        if entry.scope == MemoryEntry.SCOPE_USER:
            scope_id = entry.user_id
        elif entry.scope == MemoryEntry.SCOPE_WORKSPACE:
            scope_id = entry.workspace_id
        elif entry.scope == MemoryEntry.SCOPE_ARTIFACT:
            scope_id = entry.artifact_id
        else:
            raise ValidationError(f"Unknown memory scope: {entry.scope!r}")
        if scope_id is None:
            raise ValidationError(
                f"Memory entry has no owner id for scope={entry.scope!r}"
            )
        return scope_id

    @staticmethod
    def _resolve_read_scope(
        workspace_id: Any, artifact_id: Any
    ) -> tuple[str, UUID, UUID | None, UUID | None]:
        """Resolve the ``(scope, scope_id, workspace_id, artifact_id)`` for a read.

        ``artifact_id`` given ⇒ the ``artifact`` scope, with that artifact as the
        scope id and its owning workspace resolved later by the policy;
        otherwise the ``workspace`` scope with ``workspace_id``. A non-UUID id
        for the selected scope is a :class:`~persistence.errors.ValidationError`.

        Shared by :meth:`digest` and :meth:`ask` so the two reads cannot drift in
        how they map arguments onto a scope.
        """
        if artifact_id is not None:
            scope = MemoryEntry.SCOPE_ARTIFACT
            scope_id = parse_uuid_or_none(artifact_id)
            resolved_workspace_id = None
            resolved_artifact_id = scope_id
        else:
            scope = MemoryEntry.SCOPE_WORKSPACE
            scope_id = parse_uuid_or_none(workspace_id)
            resolved_workspace_id = scope_id
            resolved_artifact_id = None
        if scope_id is None:
            raise ValidationError(f"Invalid id for scope={scope!r}")
        return scope, scope_id, resolved_workspace_id, resolved_artifact_id

    @staticmethod
    def _assert_can_read_scope(
        ctx: Any, scope: str, workspace_id: Any, artifact_id: Any
    ) -> None:
        if not MemoryPolicy.can_read_scope(
            ctx,
            scope=scope,
            user_id=ctx.user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
        ):
            raise MemoryPermissionDenied(
                f"Permission denied: cannot read {scope!r}-scoped memory"
            )

    @staticmethod
    def _assert_can_delete_scope(
        ctx: Any, scope: str, workspace_id: Any, artifact_id: Any
    ) -> None:
        if not MemoryPolicy.can_delete_scope(
            ctx,
            scope=scope,
            user_id=ctx.user_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
        ):
            raise MemoryPermissionDenied(
                f"Permission denied: cannot delete {scope!r}-scoped memory"
            )

    # ------------------------------------------------------------------
    # Internals — persistence + view assembly
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_entry(entry_id: MemoryEntryId) -> MemoryEntry | None:
        """Resolve *entry_id* to its row, tolerating an external backend id.

        A UUID is looked up by primary key; anything else (e.g. a honcho nanoid)
        — and, defensively, a UUID that matched no row — is looked up via
        ``backend_ref``. Requires an active tenant context (RLS-gated table).
        """
        uid = parse_uuid_or_none(entry_id)
        if uid is not None:
            row = MemoryEntry.objects.filter(id=uid).first()
            if row is not None:
                return row
        return MemoryEntry.objects.filter(backend_ref=str(entry_id)).first()

    @staticmethod
    def _fetch_entry(entry_id: MemoryEntryId) -> MemoryEntry | None:
        uid = parse_uuid_or_none(entry_id)
        if uid is None:
            return None
        return MemoryEntry.objects.filter(id=uid).first()

    @staticmethod
    def _entry_uuid(entry_id: MemoryEntryId) -> UUID:
        """Return a UUID suitable for the audit log.

        A backend that returns a non-UUID id (not possible for the local mirror,
        but the backend contract admits an external id) cannot be represented as
        an audit ``entity_id`` — fall back to a deterministic UUID derived from the
        backend id so the audit write (which is mandatory) still succeeds rather than
        aborting the write.
        """
        uid = parse_uuid_or_none(entry_id)
        if uid is not None:
            return uid
        from uuid import NAMESPACE_URL, uuid5

        return uuid5(NAMESPACE_URL, f"memory-entry:{entry_id}")

    def _views_for_refs(
        self,
        refs: Sequence[MemoryEntryRef],
        *,
        scope: str | None,
        scope_id: UUID | None,
    ) -> builtins.list[dict[str, Any]]:
        """Bulk-assemble views for a page of backend refs (one extra query)."""
        rows = self._load_rows(refs)
        env = envelope()
        return [
            self._view(
                ref=ref,
                row=rows.get(str(ref.entry_id)),
                scope=scope,
                scope_id=scope_id,
                env=env,
            )
            for ref in refs
        ]

    @staticmethod
    def _load_rows(refs: Iterable[MemoryEntryRef]) -> dict[str, MemoryEntry]:
        ids = [uid for uid in (parse_uuid_or_none(ref.entry_id) for ref in refs) if uid is not None]
        if not ids:
            return {}
        return {str(entry.id): entry for entry in MemoryEntry.objects.filter(id__in=ids)}

    def _contributor_page(
        self,
        backend: Any,
        ctx: Any,
        scope: str,
        scope_id: UUID,
        contributor_user_id: Any,
        q: str | None,
        offset: int,
        page_size: int,
    ) -> tuple[builtins.list[dict[str, Any]], int]:
        """Admin-only contributor filter over a bounded backend scan."""
        contributor = parse_uuid_or_none(contributor_user_id)
        refs, _ = backend.list_entries(
            ctx.tenant_id, scope, scope_id, limit=CONTRIBUTOR_SCAN_LIMIT, offset=0, q=q
        )
        matching = [ref for ref in refs if ref.contributor_user_id == contributor]
        total = len(matching)
        page_refs = matching[offset : offset + page_size]
        return self._views_for_refs(page_refs, scope=scope, scope_id=scope_id), total

    def _view(
        self,
        *,
        ref: MemoryEntryRef | None,
        row: MemoryEntry | None,
        scope: str | None,
        scope_id: UUID | None,
        env: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build a :data:`MemoryEntryView` from a row, falling back to a ref.

        The canonical row is preferred: it carries owner ids and the full
        provenance. A ref without a local mirror (an external honcho conclusion
        from ``query``) still yields a view, with the fields the backend could
        not provide left null and the requested ``scope``/``scope_id`` used as
        owner hint.
        """
        backend_env = env if env is not None else envelope()
        score = ref.score if ref is not None else None
        distance = ref.distance if ref is not None else None
        if row is not None:
            return {
                "entry_id": str(row.id),
                "content": row.content,
                "scope": row.scope,
                "workspace_id": str(row.workspace_id) if row.workspace_id else None,
                "user_id": str(row.user_id) if row.user_id else None,
                "artifact_id": str(row.artifact_id) if row.artifact_id else None,
                "entity_type": row.entity_type or "",
                "contributor_user_id": (
                    str(row.contributor_user_id) if row.contributor_user_id else None
                ),
                "source_event_id": (
                    str(row.source_event_id) if row.source_event_id else None
                ),
                "source_session_id": (
                    str(row.source_session_id) if row.source_session_id else None
                ),
                "confidence": row.confidence,
                "language": row.language or "",
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "superseded_by": (
                    str(row.superseded_by_id) if row.superseded_by_id else None
                ),
                # #2261: relevance of this hit to the query that produced it.
                # Additive and null on non-search reads (list/get), where no
                # query exists.
                "score": score,
                "distance": distance,
                "memory_level": ref.level if ref is not None else None,
                **backend_env,
            }
        if ref is None:
            # ``get`` always resolves a row; this branch is only reachable with
            # a ref-less call, which no caller makes. Defensive empty view.
            return {"entry_id": None, "content": "", "scope": scope, **backend_env}
        owner_scope = ref.scope or scope
        return {
            "entry_id": str(ref.entry_id),
            "content": ref.content,
            "scope": owner_scope,
            "workspace_id": (
                str(scope_id) if owner_scope == MemoryEntry.SCOPE_WORKSPACE else None
            ),
            "user_id": str(scope_id) if owner_scope == MemoryEntry.SCOPE_USER else None,
            "artifact_id": (
                str(scope_id) if owner_scope == MemoryEntry.SCOPE_ARTIFACT else None
            ),
            "entity_type": "",
            "contributor_user_id": (
                str(ref.contributor_user_id) if ref.contributor_user_id else None
            ),
            "source_event_id": None,
            "source_session_id": None,
            "confidence": ref.confidence,
            "language": "",
            "created_at": ref.created_at.isoformat() if ref.created_at else None,
            "superseded_by": ref.superseded_by,
            "backend_ref": ref.backend_ref,
            "score": score,
            "distance": distance,
            "memory_level": ref.level,
            **backend_env,
        }


__all__ = [
    "CONTRIBUTOR_SCAN_LIMIT",
    "DEFAULT_PAGE_SIZE",
    "MAX_ASK_QUERY_CHARS",
    "MAX_PAGE_SIZE",
    "VALID_SCOPES",
    "MemoryEntryService",
    "resolve_search_min_score",
]
