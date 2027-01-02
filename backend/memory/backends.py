"""``MemoryBackend`` abstraction + default ``PgvectorMemoryBackend``.

Provider-agnostic read/write facade over the unified memory table
(``MemoryEntry``, RFC #1002 PR A), mirroring the registry pattern already used
by ``llm_adapter.providers`` (LLM providers) and
``llm_adapter.embedding_service`` (embedding providers): a
``Dict[str, Type[...]]`` registry populated via a ``@register_*`` decorator,
resolved at call time from an environment variable so tests can swap
implementations with ``monkeypatch.setenv``.

``scope``/``scope_id`` convention: ``scope="workspace"`` pairs with
``scope_id=workspace_id``; ``scope="user"`` with ``scope_id=user_id``;
``scope="artifact"`` with ``scope_id=artifact_id``. :func:`_scope_filter`
translates that pair into the single ORM filter dict every backend query builds
on.

Contract shape
--------------
Two generations of methods coexist on :class:`MemoryBackend`:

* the original facade -- :meth:`MemoryBackend.upsert`, :meth:`MemoryBackend.
  query`, :meth:`MemoryBackend.list_recent`, :meth:`MemoryBackend.forget`,
  :meth:`MemoryBackend.health_check`;
* the canonical-store API introduced by RFC #1002 -- :meth:`MemoryBackend.
  write`, :meth:`MemoryBackend.list_entries`, :meth:`MemoryBackend.count`,
  :meth:`MemoryBackend.delete_entry`, :meth:`MemoryBackend.delete_scope`,
  :meth:`MemoryBackend.health`, :meth:`MemoryBackend.digest`, and (REQ-192)
  the generative :meth:`MemoryBackend.ask`.

Both are abstract so every backend implements the full surface (the old ones
typically delegate to the new ones); that keeps every existing caller
(``memory.tasks``, ``memory.context_builder``, ``mcp_server.tools.memory``)
source-compatible.

Recalling the digest (F6 / Phase 3)
-----------------------------------
``digest()`` is the read-side counterpart of the write path: it answers "what
does this scope remember right now?" in one bounded, prompt-ready string
(:class:`MemoryDigest`) instead of making every consumer page through
``list_entries``/``list_recent`` and summarise the result itself. On Honcho the
same call is also the only way to surface the engine's *derived* artefact (the
peer representation / peer card built by Honcho's Deriver) rather than a raw
fact dump -- which is the entire point of F6.

The digest renderer is deliberately deterministic and shared by every backend
(:func:`_digest_text` / :func:`_render_digest_facts`) rather than re-invented
per provider: identical state must produce byte-identical text so callers can
cache/compare a digest, and so a test can pin it instead of pattern-matching a
prompt-shaped blob. Two constants carry the stable framing: :data:`_DIGEST_HEADER`
and :data:`_DIGEST_EMPTY_SENTINEL` -- the sentinel exists so a healthy-but-empty
scope is visibly *answered* rather than silently empty, which is what keeps F9's
"down is not the same as empty" guarantee readable by the agent consuming it.

Correction vs. the implementation-plan draft (same class of bug as Task 2's
``auth_tenancy.User`` FK mistake -- see ``memory/migrations/0001_initial.py``
module docstring): the draft activated the tenant with a bare
``TenantContext.set_tenant(tenant_id)`` call. That only satisfies the
Django-ORM side (``persistence.tenancy.TenantManager`` filters/auto-injects
``tenant_id`` in Python) -- it never issues ``SET app.current_tenant`` on the
connection, so Postgres RLS's ``WITH CHECK`` (INSERT) and ``USING`` (SELECT)
policies on ``mem_memory_entry`` would reject or silently hide every row
whenever this backend runs without an already-active request/test tenant
context -- e.g. a Celery consolidation task or an MCP tool invocation with no
surrounding request. This is the exact bug already fixed once in
``llm_adapter.tasks.run_capability`` (see its ``#444``/``#522`` comments);
:func:`_tenant_context` below reuses ``persistence.middleware.tenant_scoped``
(which arms both isolation layers and restores the caller's context on exit),
instead of the plan's bare ``TenantContext.set_tenant``.
"""
from __future__ import annotations

import contextlib
import logging
import math
import os
import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from pgvector.django import CosineDistance

from llm_adapter.embedding_service import (
    embedding_model_filter,
    generate_embedding,
    generate_embedding_with_model,
    note_foreign_embedding_models,
)
from memory.backend_contract import (
    _ARTIFACT_LABEL_RELATIONS,
    _DIGEST_EMPTY_SENTINEL,
    _DIGEST_HEADER,
    _DIGEST_MAX_FACTS,
    _PEER_ID_PATTERN,
    _UUID_PATTERN,
    DEFAULT_SEARCH_MIN_SCORE,
    DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD,
    DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD,
    SEARCH_MIN_SCORE_KEY,
    VALID_CONSOLIDATION_STATUSES,
    VALID_DERIVATION_STATUSES,
    VALID_MEMORY_SCOPES,
    VALID_QUEUE_SLO_STATUSES,
    VALID_QUERY_SOURCES,
    VALID_REASONING_LEVELS,
    VALID_SESSION_SUMMARY_KINDS,
    VALID_STATS_SOURCES,
    BackendSettingField,
    ConsolidationResult,
    ConsolidationStatus,
    MemoryAnswer,
    MemoryBackend,
    MemoryBackendUnavailableError,
    MemoryCapabilities,
    MemoryDerivationSLO,
    MemoryDigest,
    MemoryEntryId,
    MemoryEntryRef,
    MemoryHealth,
    MemoryQuerySource,
    MemoryScopeStats,
    SessionSummary,
    SessionSummaryKind,
    WebhookRejected,
    build_derivation_slo,
    default_slo_thresholds,
    evaluate_slo_breaches,
    unsupported_derivation_slo,
    _coerce_setting as _coerce_setting,
    _score_from_distance,
)
from memory.models import MemoryEntry
from persistence.identifiers import parse_uuid_or_none
from persistence.middleware import tenant_scoped

logger = logging.getLogger(__name__)


def _artifact_readable_label(artifact) -> str | None:
    """Return an artifact's ``uid`` or title, never its raw UUID."""
    for relation in _ARTIFACT_LABEL_RELATIONS:
        entity = getattr(artifact, relation, None)
        if entity is None:
            continue
        for field in ("uid", "title"):
            value = getattr(entity, field, None)
            if value:
                return str(value)
    return getattr(artifact, "artifact_type", None) or None


def _readable_label_for_uuid(uid: UUID) -> str | None:
    """Resolve one UUID to a human-readable identifier, or ``None`` (#2261).

    Checked in the order a digest reader expects: workspace name, username,
    artifact ``uid``/title, tenant name. Unresolvable ids are omitted rather
    than echoed (the point is to stop leaking raw UUIDs).
    """
    from persistence.models import Artifact, Tenant, User, Workspace

    workspace_name = (
        Workspace.objects.filter(id=uid).values_list("name", flat=True).first()
    )
    if workspace_name:
        return workspace_name
    username = User.objects.filter(id=uid).values_list("username", flat=True).first()
    if username:
        return username
    artifact = Artifact.objects.filter(id=uid).first()
    if artifact is not None:
        label = _artifact_readable_label(artifact)
        if label:
            return label
    tenant_name = Tenant.objects.filter(id=uid).values_list("name", flat=True).first()
    return tenant_name


def sanitize_digest_text(text: str, tenant_id: UUID | None = None) -> str:
    """Replace raw UUIDs in a digest body with readable identifiers (#2261).

    The digest is prompt-ready prose, and Honcho's representation routinely
    starts with ``<tenant-uuid>_<workspace-uuid> authored …``. Two passes:

    1. the peer-id pair is replaced by ONE label (the workspace/user the second
       UUID names, else the first, else ``"a memory scope"``), so no dangling
       ``_`` remains;
    2. any remaining UUID is replaced by its readable label, or removed when
       nothing resolves.

    DB lookups run inside the tenant context so a digest can never resolve an
    identifier of another tenant. Never raises: a lookup failure leaves the
    token removed, because returning the raw UUID would defeat the purpose.
    """
    if not text:
        return text

    resolved: dict[str, str] = {}

    def _label(raw: str) -> str:
        if raw in resolved:
            return resolved[raw]
        try:
            uid = UUID(raw)
        except (TypeError, ValueError):
            resolved[raw] = ""
            return ""
        try:
            label = _readable_label_for_uuid(uid) or ""
        except Exception:  # noqa: BLE001 - a digest must never raise
            logger.debug("digest sanitizer: lookup for %s failed", raw, exc_info=True)
            label = ""
        resolved[raw] = label
        return label

    with (
        _tenant_context(tenant_id)
        if tenant_id is not None
        else contextlib.nullcontext()
    ):

        def _peer_label(match: re.Match[str]) -> str:
            second = _label(match.group("second"))
            if second:
                return second
            first = _label(match.group("first"))
            return first or "a memory scope"

        cleaned = _PEER_ID_PATTERN.sub(_peer_label, text)
        cleaned = _UUID_PATTERN.sub(lambda match: _label(match.group(0)) or "", cleaned)

    # Removing a token can leave doubled spaces or a separator with an empty
    # side; collapse both so the prose stays readable. Only whitespace-adjacent
    # underscores are touched, so identifiers like ``snake_case`` survive.
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s_\s", " ", cleaned)
    cleaned = re.sub(r"^_\s*", "", cleaned)
    return cleaned.strip()


def _render_digest_facts(contents: Sequence[str]) -> str:
    """Render memory contents as the digest's deterministic bullet list.

    One ``- <content>`` line per fact, in the order the caller read them. The
    content is used verbatim (never truncated): a digest that silently cut a
    fact in half would report a memory that was never written.
    """
    return "\n".join(f"- {content}" for content in contents)


def _digest_text(
    backend: str,
    scope: str,
    *,
    facts: int | None,
    body: str,
    tenant_id: UUID | None = None,
) -> str:
    """Assemble the canonical digest text from a header and a body.

    ``facts`` is the number of rendered facts, or ``None`` when the body is not
    a fact list (Honcho's peer representation is free-form prose, so counting it
    would be a lie). Shared by both backends so the framing cannot drift between
    providers, and used with :data:`_DIGEST_MAX_FACTS` by every digest
    implementation.

    ``tenant_id`` (when given) scopes :func:`sanitize_digest_text`'s identifier
    lookups, so no backend can render a raw UUID (#2261). Keep passing it on
    every new call site; ``None`` only means "no tenant context to resolve
    against", where unresolvable ids are still omitted rather than echoed.
    """
    header = f"{_DIGEST_HEADER} | backend={backend} | scope={scope}"
    if facts is not None:
        header = f"{header} | facts={facts}"
    cleaned = sanitize_digest_text(body.strip(), tenant_id)
    return f"{header}\n{cleaned or _DIGEST_EMPTY_SENTINEL}"




MEMORY_BACKEND_REGISTRY: dict[str, type[MemoryBackend]] = {}


def register_memory_backend(name: str) -> Callable[[type[MemoryBackend]], type[MemoryBackend]]:
    """Class decorator registering a :class:`MemoryBackend` under ``name``."""

    def _decorator(cls: type[MemoryBackend]) -> type[MemoryBackend]:
        MEMORY_BACKEND_REGISTRY[name] = cls
        return cls

    return _decorator


def get_memory_backend() -> MemoryBackend:
    """Resolve the active MemoryBackend. SystemMemorySettings.memory_backend
    (Phase 3) wins if set; otherwise MEMORY_BACKEND env var (default pgvector).
    """
    name = _resolve_memory_backend_name()
    backend_cls = MEMORY_BACKEND_REGISTRY.get(name)
    if backend_cls is None:
        raise ValueError(f"unknown memory backend: {name!r}")
    return backend_cls()


def active_memory_backend_name() -> str:
    """Return the resolved backend name (DB override > env > ``pgvector``).

    T-A0b-2: the services need the name for the validation message without
    instantiating the backend (a Honcho instance resolves config in ``__init__``
    and a bad config must not turn a query-length check into a 500).
    """
    return _resolve_memory_backend_name()


def active_memory_capabilities() -> MemoryCapabilities:
    """Return the declared capabilities of the active backend, no instantiation."""
    name = _resolve_memory_backend_name()
    backend_cls = MEMORY_BACKEND_REGISTRY.get(name)
    if backend_cls is None:
        raise ValueError(f"unknown memory backend: {name!r}")
    return backend_cls.capabilities


def _resolve_memory_backend_name() -> str:
    try:
        from memory.models import SystemMemorySettings

        row = SystemMemorySettings.objects.first()
        if row is not None and row.memory_backend:
            return row.memory_backend.strip().lower()
    except Exception:  # noqa: BLE001, S110 - settings are best-effort; env is the fallback.
        pass
    return os.environ.get("MEMORY_BACKEND", "pgvector").strip().lower()


def _scope_filter(scope: str, scope_id: UUID) -> dict:
    """Return the ORM filter selecting ``scope``'s owner column.

    Single source of truth for the scope -> owner-column mapping that the
    unified ``MemoryEntry`` table replaced two separate tables with.
    """
    if scope == MemoryEntry.SCOPE_USER:
        return {"scope": scope, "user_id": scope_id}
    if scope == MemoryEntry.SCOPE_WORKSPACE:
        return {"scope": scope, "workspace_id": scope_id}
    if scope == MemoryEntry.SCOPE_ARTIFACT:
        return {"scope": scope, "artifact_id": scope_id}
    raise ValueError(f"unknown memory scope: {scope!r}")


def _safe_generate_embedding_with_model(
    text: str,
) -> tuple[list[float] | None, str | None]:
    """Best-effort local embedding plus its provenance id (T-A0-6).

    Shared by every backend that writes the canonical ``mem_memory_entry`` row
    (pgvector, Honcho, Qdrant): the row carries ``embedding_model`` alongside the
    vector, so a freshly written vector can never be mistaken for a legacy
    pre-T-A0-5 row (``NULL``, which both read modes keep visible). It used to be
    duplicated verbatim in the Honcho and Qdrant modules; one copy keeps the
    fail-open contract identical everywhere.

    Fail-open, same as the write path it feeds: the external engine's write must
    never fail because a LOCAL embedding provider is unavailable, so every error
    degrades to ``(None, None)``. ``None`` for the id whenever no vector was
    produced, so a model id is never stored alone.
    """
    try:
        vector, model_id = generate_embedding_with_model(text)
    except Exception:  # noqa: BLE001 - best-effort, see docstring
        return None, None
    if vector is None:
        return None, None
    return vector, model_id


def _cosine_distance(a: list | None, b: list | None) -> float | None:
    """Return cosine distance (``1 - cosine similarity``) between two vectors.

    ``None`` when either vector is missing/empty or their widths differ --
    callers (Honcho's in-process distance, the #F5 fix) treat that as "no
    distance available", never as zero.
    """
    if a is None or b is None:
        return None
    try:
        va = [float(x) for x in a]
        vb = [float(x) for x in b]
    except (TypeError, ValueError):
        return None
    if not va or len(va) != len(vb):
        return None
    dot = sum(x * y for x, y in zip(va, vb))
    norm_a = math.sqrt(sum(x * x for x in va))
    norm_b = math.sqrt(sum(y * y for y in vb))
    if norm_a == 0 or norm_b == 0:
        return None
    return 1.0 - (dot / (norm_a * norm_b))


@contextlib.contextmanager
def _tenant_context(tenant_id: UUID) -> Iterator[None]:
    """Activate ``tenant_id`` for both isolation layers (see module docstring).

    Delegates to :func:`persistence.middleware.tenant_scoped`, the canonical
    nesting-safe pairing (#522, AUD-017): always (re-)arm the RLS session
    variable so it matches ``tenant_id`` regardless of any pre-existing
    context, and on exit *restore the tenant the caller had* -- clearing a
    context we did not open would disarm the *caller's* isolation (e.g. a
    request or a test's ``active_tenant()``), while leaving our own tenant
    armed would leak it into whatever runs after this call returns.
    """
    with tenant_scoped(tenant_id):
        yield


def _ref_from_entry(
    entry: MemoryEntry,
    *,
    distance: float | None = None,
    score: float | None = None,
    level: str | None = None,
) -> MemoryEntryRef:
    """Build a :class:`MemoryEntryRef` from a canonical ``MemoryEntry`` row.

    ``score`` defaults to the distance-derived similarity; an explicit value is
    used when a backend computed relevance without a public distance (#2261).
    """
    return MemoryEntryRef(
        entry_id=entry.id,
        content=entry.content,
        confidence=entry.confidence,
        distance=distance,
        score=score if score is not None else _score_from_distance(distance),
        scope=entry.scope,
        backend_ref=entry.backend_ref,
        contributor_user_id=entry.contributor_user_id,
        created_at=entry.created_at,
        superseded_by=str(entry.superseded_by_id) if entry.superseded_by_id else None,
        level=level,
    )


def orm_scope_stats(
    tenant_id: UUID,
    scope: str,
    scope_id: UUID,
    *,
    source: str,
    degraded: bool = False,
    detail: str = "",
) -> MemoryScopeStats:
    """Compute :class:`MemoryScopeStats` from the local ``MemoryEntry`` table.

    Shared implementation for every backend that keeps a local canonical row
    or mirror (pgvector/qdrant/Honcho). ``source`` is the CALLER's honest
    provenance label: ``"store"`` when the table is the backend's own canonical
    store, ``"mirror"`` when it mirrors an external engine. Live rows only
    (``superseded_by__isnull=True``), matching :meth:`MemoryBackend.count`.
    """
    if source not in VALID_STATS_SOURCES:
        source = "unavailable"
    with _tenant_context(tenant_id):
        qs = MemoryEntry.objects.filter(
            **_scope_filter(scope, scope_id), superseded_by__isnull=True
        )
        count = qs.count()
        last_activity = qs.aggregate(last=Max("created_at"))["last"]
        contributor_ids = tuple(
            qs.exclude(contributor_user_id__isnull=True)
            .values_list("contributor_user_id", flat=True)
            .distinct()
        )
    return MemoryScopeStats(
        scope=scope,
        scope_id=scope_id,
        count=count,
        last_activity_at=last_activity,
        contributor_ids=contributor_ids,
        source=source,
        mirror_derived=source == "mirror",
        degraded=degraded,
        detail=detail,
    )


def orm_scope_owners(tenant_id: UUID, scope: str) -> list[UUID]:
    """List distinct owner ids with LIVE rows in *scope* (local table).

    Shared companion of :func:`orm_scope_stats` for
    :meth:`MemoryBackend.list_scope_owners`. The owner column is selected via
    the same ``_scope_filter`` vocabulary; returns an empty list for an
    unknown scope rather than raising, so an admin fan-out cannot 500 on one
    bad label.
    """
    owner_field = {
        MemoryEntry.SCOPE_USER: "user_id",
        MemoryEntry.SCOPE_WORKSPACE: "workspace_id",
        MemoryEntry.SCOPE_ARTIFACT: "artifact_id",
    }.get(scope)
    if owner_field is None:
        return []
    with _tenant_context(tenant_id):
        rows = (
            MemoryEntry.objects.filter(scope=scope, superseded_by__isnull=True)
            .exclude(**{owner_field: None})
            .values_list(owner_field, flat=True)
            .distinct()
        )
        return [value for value in rows if value is not None]


@register_memory_backend("pgvector")
class PgvectorMemoryBackend(MemoryBackend):
    """Default backend: pgvector-backed cosine-similarity search over the
    unified ``mem_memory_entry`` table, using the active
    :mod:`llm_adapter.embedding_service` provider (``EMBEDDING_PROVIDER`` env
    var) to embed content/queries.
    """

    #: No generative/dialectic engine: :meth:`ask` degrades by design (see it).
    #: ``admin_stats=True`` (#2728): the local table is this backend's
    #: canonical store, so the stats contract is answered from it directly.
    capabilities = MemoryCapabilities(dialectic=False, admin_stats=True)

    #: No deriver of any kind: every stored fact is exactly what was written
    #: (AP-B5.1, #1155). This is a capability statement, so :meth:`digest`
    #: always answers ``unsupported`` -- even when the table itself is
    #: unreachable, because ``degraded`` already carries the outage.
    derivation_status = "unsupported"

    #: The local ``MemoryEntry`` table IS the pgvector store (not a mirror of
    #: another engine), so admin reads are store-derived.
    admin_read_source = "store"

    # -- canonical-store API --------------------------------------------

    def write(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        content: str,
        *,
        contributor_user_id: UUID | None = None,
        source_event_id: UUID | None = None,
        source_session_id: UUID | None = None,
        language: str = "",
        confidence: float = 1.0,
        entity_type: str = "",
        backend_ref: str | None = None,
    ) -> MemoryEntryRef:
        # T-A0-6: one call yields the vector and the id of the model that
        # produced it; the provenance column is only set when a vector is
        # actually stored (a failed/empty generation leaves both empty).
        embedding, embedding_model = generate_embedding_with_model(content)
        with _tenant_context(tenant_id):
            entry = MemoryEntry.objects.create(
                tenant_id=tenant_id,
                content=content,
                embedding=embedding,
                embedding_model=embedding_model if embedding is not None else None,
                contributor_user_id=contributor_user_id,
                source_event_id=source_event_id,
                source_session_id=source_session_id,
                language=language,
                confidence=confidence,
                entity_type=entity_type,
                backend_ref=backend_ref,
                **_scope_filter(scope, scope_id),
            )
            return _ref_from_entry(entry)

    def list_entries(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        *,
        limit: int = 25,
        offset: int = 0,
        q: str | None = None,
    ) -> tuple[list[MemoryEntryRef], int]:
        with _tenant_context(tenant_id):
            qs = MemoryEntry.objects.filter(
                **_scope_filter(scope, scope_id), superseded_by__isnull=True
            )
            if q:
                qs = qs.filter(content__icontains=q)
            total = qs.count()
            if limit <= 0:
                # Bounds admin callers that only want the total (PR B): avoid a
                # SELECT ... LIMIT 0 that would still project the content column.
                return [], total
            rows = qs.order_by("-created_at")[max(0, offset) : max(0, offset) + max(0, limit)]
            return [_ref_from_entry(e) for e in rows], total

    def count(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        with _tenant_context(tenant_id):
            return MemoryEntry.objects.filter(
                **_scope_filter(scope, scope_id), superseded_by__isnull=True
            ).count()

    def scope_stats(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> MemoryScopeStats:
        """Stats from the canonical local table (source ``store``, #2728)."""
        return orm_scope_stats(tenant_id, scope, scope_id, source="store")

    def list_scope_owners(self, tenant_id: UUID, scope: str) -> list[UUID]:
        """Distinct owners of live rows in *scope* (#2728)."""
        return orm_scope_owners(tenant_id, scope)

    def delete_entry(self, tenant_id: UUID, entry_id: MemoryEntryId) -> bool:
        uid = parse_uuid_or_none(entry_id)
        with _tenant_context(tenant_id):
            if uid is not None:
                deleted, _ = MemoryEntry.objects.filter(id=uid).delete()
                if deleted:
                    return True
            # Defensive fallback: accept a UUID-shaped value that only matches
            # a stored ``backend_ref`` too, mirroring the honcho backend.
            deleted, _ = MemoryEntry.objects.filter(backend_ref=str(entry_id)).delete()
            return deleted > 0

    def delete_scope(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        with _tenant_context(tenant_id):
            deleted, _ = MemoryEntry.objects.filter(**_scope_filter(scope, scope_id)).delete()
            return deleted

    def health(self) -> MemoryHealth:
        from django.db import connection

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM mem_memory_entry LIMIT 1")
            return MemoryHealth(
                ok=True, backend="pgvector", detail="mem_memory_entry table reachable"
            )
        except Exception as exc:  # noqa: BLE001 - any failure is a "down" detail
            return MemoryHealth(ok=False, backend="pgvector", detail=str(exc), degraded=True)

    def digest(self, tenant_id: UUID, scope: str, scope_id: UUID) -> MemoryDigest:
        """Digest the newest live entries of ``scope`` in one deterministic text.

        The rendering is the module-wide one (header + ``- <content>`` per fact,
        see :func:`_digest_text`); the read is the same "live rows only" filter
        ``list_entries``/``count`` use, capped at :data:`_DIGEST_MAX_FACTS` and
        ordered ``-created_at`` with ``-id`` as tiebreaker. The tiebreaker is not
        cosmetic: ``auto_now_add`` timestamps within one transaction share a
        clock value, so ordering by time alone would leave the digest's fact
        *order* -- and therefore its bytes -- up to the database's arbitrary
        choice between equal keys. There is no embedding involved, so rows with a
        NULL embedding column digest fine.

        Never raises (see :meth:`MemoryBackend.digest`): an unknown scope, a
        broken connection or an RLS/tenant failure all degrade to
        ``degraded=True`` with an empty text. An empty but healthy scope is the
        sentinel body with ``degraded=False`` -- F9's "down is not empty".
        """
        generated_at = timezone.now()
        try:
            with _tenant_context(tenant_id):
                rows = (
                    MemoryEntry.objects.filter(
                        **_scope_filter(scope, scope_id), superseded_by__isnull=True
                    )
                    .order_by("-created_at", "-id")[:_DIGEST_MAX_FACTS]
                )
                contents = [row.content for row in rows]
        except Exception:  # noqa: BLE001 - a digest must never raise, see docstring
            return MemoryDigest(
                text="",
                generated_at=generated_at,
                backend="pgvector",
                degraded=True,
                derivation_status="unsupported",
            )
        return MemoryDigest(
            text=_digest_text(
                "pgvector",
                scope,
                facts=len(contents),
                body=_render_digest_facts(contents),
                tenant_id=tenant_id,
            ),
            generated_at=generated_at,
            backend="pgvector",
            degraded=False,
            derivation_status="unsupported",
        )

    def ask(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        query: str,
        *,
        reasoning_level: str | None = None,
    ) -> MemoryAnswer:
        """Always degrade: pgvector has no generative / dialectic surface.

        A store-and-similarity-search backend cannot answer a question in
        natural language, so the honest answer is ``degraded=True`` with an
        empty ``text`` rather than an empty-but-successful answer a caller
        could mistake for "the memory knows nothing". Callers that need an
        answer must select a dialectic backend (Honcho).

        Never raises (see :meth:`MemoryBackend.ask`); the arguments are
        accepted but unused on purpose, so the signature stays identical to the
        backends that can act on them. ``detail`` names the missing capability
        so a caller can tell "this backend cannot ask" apart from a transient
        engine outage.
        """
        return MemoryAnswer(
            text="",
            generated_at=timezone.now(),
            backend="pgvector",
            degraded=True,
            detail="no dialectic engine",
        )

    # -- legacy facade ---------------------------------------------------

    def upsert(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        content: str,
        source_event_id: UUID | None = None,
    ) -> MemoryEntryRef:
        return self.write(
            tenant_id, scope, scope_id, content, source_event_id=source_event_id
        )

    def query(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        query_text: str,
        top_k: int = 5,
        *,
        source: MemoryQuerySource = "facts",
    ) -> list[MemoryEntryRef]:
        # T-A4-3: pgvector has exactly one recall surface (the embedding
        # column). ``derived``/``all`` are therefore unsupported and answer an
        # empty list -- the service turns that into
        # ``degraded=True, detail="unsupported"``. Returning the facts anyway
        # would be a silent re-labelling of the answer, not a degradation.
        if not self.query_source_supported(source):
            return []
        query_embedding = generate_embedding(query_text)
        if query_embedding is None:
            return []
        with _tenant_context(tenant_id):
            qs = MemoryEntry.objects.filter(
                **_scope_filter(scope, scope_id),
                superseded_by__isnull=True,
                embedding__isnull=False,
            )
            # T-A0-6: strict mode drops rows written by a different model;
            # warn mode (default) leaves the result set untouched and samples
            # the drift once per process.
            model_filter = embedding_model_filter()
            if model_filter is None:
                note_foreign_embedding_models(
                    qs, site="PgvectorMemoryBackend.query"
                )
            else:
                qs = qs.filter(model_filter)
            qs = (
                qs.annotate(distance=CosineDistance("embedding", query_embedding))
                .order_by("distance", "id")[:top_k]
            )
            return [_ref_from_entry(e, distance=e.distance) for e in self._evaluate(qs)]

    @staticmethod
    def _evaluate(qs: Any) -> list[Any]:
        """Evaluate *qs* under a transaction-local iterative ANN scan.

        Same hardening :meth:`application.vector_port.PgVectorPort._evaluate`
        applies to every other semantic-search site (#977/#978), and the one
        this path was missing: the query walks the HNSW index
        ``mem_entry_embedding_hnsw``, which yields ``hnsw.ef_search`` candidates
        (pgvector default 40) *before* the scope / ``superseded_by`` /
        ``embedding IS NOT NULL`` WHERE is applied. On a table that holds rows
        from many scopes that post-filtering can discard every candidate and
        hand back fewer rows than ``top_k`` asked for -- or none at all, even
        though matching rows exist. The same default also caps the result set
        at ``ef_search``, so a ``top_k`` beyond it could never be filled.

        ``hnsw.iterative_scan = strict_order`` keeps the index producing
        candidates until the LIMIT is satisfied while preserving exact
        distance ordering. ``strict_order`` (not ``relaxed_order``) because
        nearest-neighbour callers cannot tolerate rows out of distance order.

        ``SET LOCAL`` is transaction-scoped, so the ``atomic()`` block is what
        keeps the setting out of unrelated queries; it is at the same time the
        savepoint that keeps a DB-level error (e.g. a dimension-mismatch
        ``DataError``) from poisoning the caller's ambient transaction --
        exactly the protection the other call sites used to have to wrap
        around their own queryset evaluation.

        Fail-open: ``enable_iterative_ann_scan()`` is itself a silent no-op on
        pgvector < 0.8, and on any failure the queryset is still evaluated
        normally, so this hardening can never turn into an outage. The import
        is deferred to call time to keep ``memory`` -> ``application`` off the
        import graph (the dependency points the other way already).
        """
        try:
            from application.pgvector_ann import enable_iterative_ann_scan

            with transaction.atomic():
                enable_iterative_ann_scan()
                return list(qs)
        except Exception:  # noqa: BLE001 - accuracy hardening, never break a search
            logger.debug(
                "Iterative ANN scan not applied; falling back to the default scan",
                exc_info=True,
            )
            return list(qs)

    def list_recent(
        self, tenant_id: UUID, scope: str, scope_id: UUID, limit: int = 20
    ) -> list[MemoryEntryRef]:
        with _tenant_context(tenant_id):
            qs = MemoryEntry.objects.filter(
                **_scope_filter(scope, scope_id), superseded_by__isnull=True
            ).order_by("-created_at")[:limit]
            return [_ref_from_entry(e) for e in qs]

    def forget(self, tenant_id: UUID, entry_id: MemoryEntryId) -> None:
        self.delete_entry(tenant_id, entry_id)

    def health_check(self) -> tuple[bool, str]:
        result = self.health()
        return result.ok, result.detail


__all__ = [
    "DEFAULT_SEARCH_MIN_SCORE",
    "DEFAULT_SLO_QUEUE_DEPTH_THRESHOLD",
    "DEFAULT_SLO_QUEUE_ERROR_RATE_THRESHOLD",
    "MEMORY_BACKEND_REGISTRY",
    "SEARCH_MIN_SCORE_KEY",
    "VALID_CONSOLIDATION_STATUSES",
    "VALID_DERIVATION_STATUSES",
    "VALID_MEMORY_SCOPES",
    "VALID_QUEUE_SLO_STATUSES",
    "VALID_QUERY_SOURCES",
    "VALID_REASONING_LEVELS",
    "VALID_SESSION_SUMMARY_KINDS",
    "VALID_STATS_SOURCES",
    "BackendSettingField",
    "ConsolidationResult",
    "ConsolidationStatus",
    "MemoryAnswer",
    "MemoryBackend",
    "MemoryBackendUnavailableError",
    "MemoryCapabilities",
    "MemoryDerivationSLO",
    "MemoryDigest",
    "MemoryEntryId",
    "MemoryEntryRef",
    "MemoryHealth",
    "MemoryQuerySource",
    "MemoryScopeStats",
    "PgvectorMemoryBackend",
    "SessionSummary",
    "SessionSummaryKind",
    "WebhookRejected",
    "active_memory_backend_name",
    "active_memory_capabilities",
    "build_derivation_slo",
    "default_slo_thresholds",
    "evaluate_slo_breaches",
    "get_memory_backend",
    "orm_scope_owners",
    "orm_scope_stats",
    "register_memory_backend",
    "sanitize_digest_text",
    "unsupported_derivation_slo",
]
