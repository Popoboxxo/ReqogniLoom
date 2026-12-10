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
:func:`_tenant_context` below reuses ``persistence.middleware.
set_request_tenant``/``clear_request_tenant`` (which arm both isolation
layers) and the same "don't clear a context we did not open" nesting guard,
instead of the plan's bare ``TenantContext.set_tenant``.
"""
from __future__ import annotations

import contextlib
import logging
import math
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Literal, Union
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from pgvector.django import CosineDistance

from llm_adapter.embedding_service import (
    embedding_model_filter,
    generate_embedding,
    generate_embedding_with_model,
    note_foreign_embedding_models,
)
from memory.models import MemoryEntry
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.tenancy import TenantContext

logger = logging.getLogger(__name__)


#: Q1 preference key (global + workspace levels) holding the memory search
#: relevance floor as a decimal string in ``[0, 1]`` (#2261). Registered in
#: ``memory.apps``; a value of ``0`` disables the floor.
SEARCH_MIN_SCORE_KEY = "memory.search.min_score"

#: Sane default floor applied when the caller passes no ``min_score`` (#2261).
#: Cosine similarity of unrelated sentence embeddings clusters around zero, so
#: a floor above it turns "the nearest ten rows, whatever they are" into an
#: honest empty list. Configurable through :data:`SEARCH_MIN_SCORE_KEY`.
DEFAULT_SEARCH_MIN_SCORE = 0.25


#: Identifier of a persisted memory entry, as issued by the *active* backend.
#:
#: Every backend's :meth:`MemoryBackend.write` issues ReqogniLoom's own UUID
#: primary key (``MemoryEntry.id``). ``MemoryEntryId`` still admits ``str``
#: because a raw external id (e.g. a 21-character Honcho nanoid carried in
#: ``MemoryEntry.backend_ref``) is a legitimate input to
#: :meth:`MemoryBackend.delete_entry`/``forget``: those resolve it defensively
#: by ``backend_ref`` when it is not parseable as a UUID. Consumers must treat
#: it as an opaque token: stringify it for transport (``mcp_server.tools.
#: memory`` already does) and never feed it to a Django ``.filter(id=...)``
#: without first confirming it is UUID-shaped (see :func:`resolve_memory_entry_
#: owner` and ``memory.honcho_backend._maybe_uuid``).
MemoryEntryId = Union[UUID, str]

#: The three supported scopes. Kept as a module constant so both backends and
#: ``_scope_filter`` validate against one vocabulary instead of three
#: hand-maintained copies.
VALID_MEMORY_SCOPES = ("user", "workspace", "artifact")

#: Sources :meth:`MemoryBackend.query` can read (Plan A T-A4-3). ``facts`` is
#: the historical behaviour (the engine's stored/derived *conclusions*) and
#: must stay byte-identical to it; ``derived`` reads the backend's
#: message-level (raw messages) recall; ``all`` merges both. A backend whose
#: :attr:`MemoryCapabilities.search_derived` is ``False`` returns an empty list
#: for ``derived``/``all`` and the service answers
#: ``degraded=True, detail="unsupported"`` -- never a silent fall-back to
#: ``facts``, because a caller that asked for ``derived`` must not receive a
#: different answer under the same name.
VALID_QUERY_SOURCES = ("facts", "derived", "all")

#: The ``source`` field type of :meth:`MemoryBackend.query`.
MemoryQuerySource = Literal["facts", "derived", "all"]

#: Reasoning levels :meth:`MemoryBackend.ask` accepts, mirroring the exact
#: vocabulary of ``honcho-ai==2.5.1``'s ``peer.chat(reasoning_level=...)`` (a
#: ``Literal["minimal", "low", "medium", "high", "max"]``). Kept here so the
#: service and the MCP schema validate against one list rather than each
#: re-declaring it; ``None`` (the default) means "let the backend decide",
#: which for Honcho is the SDK's own ``"low"`` default.
VALID_REASONING_LEVELS = ("minimal", "low", "medium", "high", "max")

#: Derivation states reported by :attr:`MemoryDigest.derivation_status` and by
#: the health envelope's ``derivation_status`` key (AP-B5.1, #1155). The
#: vocabulary exists so the answers "derivation happened", "nothing derived
#: (yet)", "derivation demonstrably failed", "this backend cannot derive" and
#: "cannot determine" stay machine-distinguishable -- F9's "down is not empty"
#: discipline applied to the *Deriver* rather than the store, because a
#: healthy backend that never derives is exactly the beta.18 Honcho symptom
#: (#1155) that "degraded=False" alone cannot express:
#:
#: * ``ok`` -- the deriver produced output for the probed scope;
#: * ``none`` -- probed cleanly, no derived output yet (explicit writes may
#:   exist; none of them is derived);
#: * ``failed`` -- a demonstrable failure signal (on Honcho: queue work units
#:   vanished without completing, the #1052 class);
#: * ``unsupported`` -- the backend has no deriver at all (pgvector);
#: * ``unknown`` -- the probe could not determine: engine unreachable, or a
#:   scope-less surface (the health envelope) that cannot name a scope.
VALID_DERIVATION_STATUSES = ("ok", "none", "failed", "unsupported", "unknown")

#: Statuses :meth:`MemoryBackend.consolidate` can report (Plan A T-A4-2). The
#: vocabulary keeps three different answers machine-distinguishable -- the same
#: F9 discipline :data:`VALID_DERIVATION_STATUSES` applies to derivation:
#:
#: * ``scheduled`` -- the backend accepted the consolidation pass (on Honcho:
#:   the dream request was taken by the server; the work itself runs
#:   asynchronously in the engine's Deriver);
#: * ``unsupported`` -- this backend has no consolidation surface at all, so
#:   nothing was attempted (``pgvector``/``qdrant``);
#: * ``failed`` -- the pass could not be requested (unreachable engine, a
#:   transport/SDK error, or a scope the backend cannot address).
VALID_CONSOLIDATION_STATUSES = ("scheduled", "unsupported", "failed")

#: The ``status`` field type of :class:`ConsolidationResult`.
ConsolidationStatus = Literal["scheduled", "unsupported", "failed"]

#: The two summary kinds :meth:`MemoryBackend.session_summaries` can return
#: (Plan A T-A4-5). The engine keeps one short and one long summary per
#: session, each either present or absent; these names are the ``kind`` field
#: of the REST/MCP response, so the port and both adapters cannot drift.
VALID_SESSION_SUMMARY_KINDS = ("short", "long")

#: The ``kind`` field type of :class:`SessionSummary`.
SessionSummaryKind = Literal["short", "long"]

#: Upper bound on how many live facts a digest renders (RFC #1002 F6).
#: A digest is prompt-sized context, not an export: an unbounded rendering would
#: turn one cheap read into a token bomb for whoever injects it. 20 is the same
#: order of magnitude as ``MemoryBackend.list_recent``'s default window, so a
#: digest roughly corresponds to "the newest page of memory".
_DIGEST_MAX_FACTS = 20

#: First line of every digest text. Stable on purpose (see the module docstring):
#: it carries no timestamp, no host name and no cache id, so the text of a
#: digest changes if and only if the underlying memory changed.
_DIGEST_HEADER = "# memory digest"

#: Body line used when a scope is healthy but remembers nothing. Without it the
#: empty digest would be an empty string -- exactly what a *failed* digest
#: returns -- and a caller could not tell "answered, nothing there" from "the
#: engine never answered" without inspecting ``MemoryDigest.degraded`` (F9).
_DIGEST_EMPTY_SENTINEL = "(no facts remembered)"


#: A canonical UUID anywhere in a digest body (#2261). Honcho's deriver renders
#: peer ids of the form ``<tenant-uuid>_<workspace-uuid>`` straight into its
#: prose; a digest is prompt-ready context for humans and agents, so a raw UUID
#: is noise (and leaks internal identifiers the caller never asked for).
_UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

#: The peer-id shape the engine writes: two UUIDs joined by ``_``. Matched first
#: so the pair can be replaced by ONE readable label instead of leaving a
#: dangling separator.
_PEER_ID_PATTERN = re.compile(
    r"(?P<first>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"_"
    r"(?P<second>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

#: Reverse relation on ``Artifact`` -> candidate readable fields, checked in
#: order. A missing reverse object raises ``RelatedObjectDoesNotExist`` (an
#: ``AttributeError`` subclass), which ``getattr(..., None)`` swallows.
_ARTIFACT_LABEL_RELATIONS: tuple[str, ...] = (
    "requirement",
    "stakeholder_need",
    "architecture_element",
    "test_case",
    "adr",
    "risk",
    "issue",
    "document",
    "work_item",
    "goal",
)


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


@dataclass
class MemoryEntryRef:
    """Backend-agnostic view of a persisted memory entry.

    ``entry_id`` is ALWAYS ReqogniLoom's own UUID for a locally-canonical row;
    a raw external id only appears here when a similarity query found an
    external object with no local mirror (then ``distance`` is ``None`` and
    ``backend_ref`` is unset).

    ``distance`` is the backend's similarity metric to whatever query produced
    this ref (e.g. cosine distance for :meth:`MemoryBackend.query`; lower =
    more similar), or ``None`` when the ref was not produced by a similarity
    query (``write``/``upsert``/``list_recent``/``list_entries``/``delete``) or
    the backend could not compute one. Every extra field is optional and
    defaulted so existing callers/tests that construct a ``MemoryEntryRef``
    positionally keep working.
    """

    entry_id: MemoryEntryId
    content: str
    confidence: float = 1.0
    distance: float | None = None
    scope: str | None = None
    backend_ref: str | None = None
    contributor_user_id: UUID | None = None
    created_at: datetime | None = None
    superseded_by: str | None = None
    #: Relevance of this ref to the query that produced it, normalised to
    #: ``[0, 1]`` (higher = closer), or ``None`` when not produced by a
    #: similarity query / the backend could not compute one (#2261). Distinct
    #: from ``distance`` on purpose: Honcho refuses to publish a distance for a
    #: foreign conclusion (memory.tasks' supersede branch keys off it), yet the
    #: search surface still needs a real relevance signal to apply a floor.
    score: float | None = None


def _score_from_distance(distance: float | None) -> float | None:
    """Map cosine distance (lower = closer) to a ``[0, 1]`` relevance score.

    ``1 - distance`` is cosine similarity; values outside the cosine range are
    clamped so a numerical outlier can never produce a score a caller would
    read as "more than perfect". ``None`` stays ``None`` (unknown ≠ zero).
    """
    if distance is None:
        return None
    try:
        return max(0.0, min(1.0, 1.0 - float(distance)))
    except (TypeError, ValueError):
        return None


@dataclass
class MemoryHealth:
    """Structured health result for a memory backend (RFC #1002).

    ``degraded`` is ``True`` whenever the backend is answering but cannot do
    its full job (e.g. the embedding endpoint is unconfigured) -- callers that
    only care about ``ok`` can ignore it, callers that render a dashboard can
    distinguish "down" from "up but degraded".
    """

    ok: bool
    backend: str
    detail: str
    degraded: bool = False


class MemoryBackendUnavailableError(RuntimeError):
    """The active memory backend could not reach its engine (issue #1823).

    Raised when a WRITE cannot be persisted because the external engine (e.g.
    Honcho) is unreachable, answers 5xx, or times out. Before this type the
    raw SDK/transport exception (`honcho.http.exceptions.ServerError`,
    `httpx.ConnectError`, ...) escaped the service and both transports answered
    a generic **500** -- indistinguishable from a defect, and impossible for a
    client to retry intelligently.

    Mirrors the marker-exception pattern of :mod:`application.base`: a plain
    type carrying a stable ``error_code`` plus the bounded ``detail`` the
    transport should publish. Mapping:

    * REST (``memory.memory_rest._memory_error_response``): **503** with
      ``SERVICE_UNAVAILABLE`` and a body that carries the same
      ``backend``/``ok``/``detail``/``degraded`` envelope the read path uses;
    * MCP (``mcp_server.tools.base.map_tool_exception``): the tool-execution
      error ``SERVICE_UNAVAILABLE`` with the same message.

    ``detail`` is built by the backend from the failing exception (type name +
    a bounded message) so it never carries memory content -- see
    ``memory.honcho_backend._engine_unavailable_detail``.
    """

    #: Stable transport code, shared by REST and MCP (see the docstring).
    error_code = "SERVICE_UNAVAILABLE"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class WebhookRejected(Exception):
    """A provider webhook delivery was refused.

    The generic receiver (``memory.memory_rest.MemoryProviderWebhookView``)
    turns this into the HTTP answer; a backend's ``verify_webhook`` raises it
    after checking the provider's signature/enablement. Keeping the decision in
    the adapter lets each provider own its credential while the transport, body
    size guard, throttle and cache invalidation stay shared.

    Args:
        status: HTTP status the receiver must answer (e.g. 401, 503).
        code: Stable error code for the JSON envelope.
        message: Constant, non-disclosing message.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class MemoryDigest:
    """Prompt-ready digest of one scope's memory (RFC #1002 F6, Phase 3).

    A digest answers "what does this scope remember right now?" in one bounded
    string, so a consumer can load context without paging ``list_entries``
    (which needs N round trips, a token budget per page and a merge step on the
    caller's side -- and which on Honcho bypasses the engine's own peer
    representation, the artefact this class exists to expose).

    ``text`` is the digest body. Both shipped backends render it
    deterministically: identical state produces byte-identical ``text``, so a
    digest can be cached, diffed or asserted on. It deliberately carries no
    timestamp -- ``generated_at`` holds that separately, and a clock inside the
    text would make every digest differ from every other one.

    ``generated_at`` is when the digest was produced; ``backend`` names the
    engine that produced it (``pgvector``/``honcho``/...), so a caller can tell
    which one answered even though the response envelope's ``backend`` key comes
    from the (cached) health probe.

    ``degraded`` is the one field a caller MUST inspect before trusting
    ``text`` -- it follows :class:`MemoryHealth`'s rule. ``False`` means the
    backend answered and ``text`` is a faithful picture of that scope,
    *including* the empty case: "this scope remembers nothing" is a valid answer
    and F9 requires it to stay distinguishable from an outage. ``True`` means
    the backend could not do its job (unreachable engine, unreadable table,
    unknown scope); ``text`` is then empty or a best-effort rendering from a
    local fallback. :meth:`MemoryBackend.digest` never raises -- a failing
    backend always degrades into this flag instead.

    ``derivation_status`` + ``derived_count`` (AP-B5.1, #1155) answer a
    question ``degraded`` deliberately does NOT cover: whether the engine has
    *derived* anything for this scope. A backend can be perfectly healthy
    (``degraded=False``) while its deriver never ran -- that is the exact
    #1155 beta.18 state, and it must not masquerade as "healthy memory".
    ``derivation_status`` is one of :data:`VALID_DERIVATION_STATUSES`;
    ``derived_count`` is the number of derived conclusions when the backend
    can bound it EXACTLY within its probe budget, else ``None`` -- a floor is
    not a total and is never reported as one (F9: no invented counts). The
    defaults (``unknown``/``None``) keep a backend that has not implemented
    the probe honest instead of letting it claim ``ok``.
    """

    text: str
    generated_at: datetime
    backend: str
    degraded: bool = False
    derivation_status: str = "unknown"
    derived_count: int | None = None


@dataclass
class MemoryAnswer:
    """Natural-language answer to a question against one scope's memory.

    Where :class:`MemoryDigest` answers "what does this scope remember right
    now?" by rendering facts, an answer answers a *caller's actual question*
    ("what did the team decide about auth?") using a backend's generative
    dialectic surface. On Honcho that is ``peer.chat()``: the engine reasons
    over the peer representation (and, when a session is given, the
    observations recorded in it) instead of returning a raw fact dump.

    The field contract is deliberately identical to :class:`MemoryDigest` so a
    caller that already handles a digest handles an answer without a second
    code path:

    * ``text`` is the answer body. Unlike a digest it is ENGINE-GENERATED, so
      it is not guaranteed to be byte-deterministic for identical state -- only
      a dialectic backend can produce it at all.
    * ``generated_at`` is when the answer was produced; ``backend`` names the
      engine that produced it (``pgvector``/``honcho``/...).
    * ``degraded`` is the field a caller MUST inspect before trusting ``text``
      -- it follows :class:`MemoryHealth`'s rule. ``False`` means the backend
      answered; ``True`` means it could not (no dialectic surface on this
      backend, unreachable engine, unknown scope) and ``text`` is empty or a
      best-effort rendering. :meth:`MemoryBackend.ask` never raises -- a
      failing backend always degrades into this flag instead, exactly like
      :meth:`MemoryBackend.digest`.
    * ``detail`` is an optional, non-user-data diagnosis. On a degraded answer
      it follows the ``engine_error:<ExceptionClassName>`` /
      ``unknown_scope:<ExceptionClassName>`` convention, so "the engine is down"
      is distinguishable from "you asked for a scope that does not exist"
      without the caller having to parse logs; the exception class name stays a
      substring of ``detail``, so a consumer that matched the old bare class
      name keeps matching. On a successful but empty answer a dialectic backend
      may set the positive hint ``no_relevant_memory`` (F9: ``degraded`` stays
      ``False`` -- "nothing relevant known" is an answer, not an outage).
      Otherwise empty; never carries memory content.
    """

    text: str
    generated_at: datetime
    backend: str
    degraded: bool = False
    detail: str = ""


@dataclass(frozen=True)
class ConsolidationResult:
    """Outcome of one :meth:`MemoryBackend.consolidate` request (T-A4-2).

    ``consolidate`` asks a backend to run one *consolidation pass* -- on Honcho
    that is the engine's own "dream", the periodic re-derivation of a peer's
    representation. Like the rest of the backend port it is a capability, not a
    guarantee: ``status`` is one of :data:`VALID_CONSOLIDATION_STATUSES`, so a
    caller can tell "the engine took the request" (``scheduled``) apart from
    "this store has no such surface, nothing was attempted" (``unsupported``)
    and from "the request failed" (``failed``).

    ``scheduled`` deliberately says nothing about the result: the dream itself
    runs asynchronously inside the engine, so its effect is only observable
    through :meth:`MemoryBackend.digest` later on (the 7-day quality
    measurement of T-A4-2 is a deployment-bound observation, not something
    this call can assert).

    ``detail`` is a non-user-data diagnosis (the peer id, or a
    ``"<prefix>:<ExceptionClassName>"`` token following :class:`MemoryAnswer`'s
    convention). It never carries memory content.
    """

    status: ConsolidationStatus
    detail: str = ""


@dataclass(frozen=True)
class SessionSummary:
    """One engine-generated summary of a single session (Plan A T-A4-5).

    A backend with a session surface (Honcho) may keep a short and a long
    summary per session; the engine produces them asynchronously, so
    "not there yet" is a clean empty answer rather than a failure.

    ``created_at`` is the engine's own timestamp, normalised to a
    ``datetime`` when readable and ``None`` otherwise -- the REST/MCP
    contract orders by it, and a summary without a readable timestamp sorts
    last instead of being dropped.
    """

    kind: SessionSummaryKind
    text: str
    created_at: datetime | None = None


@dataclass(frozen=True)
class MemoryCapabilities:
    """What a backend can really do (Plan A T-A0b-1, #1316).

    Declared per backend as a class-level constant so callers can answer
    capability questions without invoking (or probing) the backend. The
    defaults describe the safest useful backend: retrieval without a
    generative surface. ``max_query_chars`` / ``max_ask_query_chars`` are the
    backend's own request bounds; the services read them instead of carrying
    literals (T-A0b-2).
    """

    dialectic: bool = False
    search: bool = True
    search_derived: bool = False
    consolidation: bool = False
    scopes: tuple[str, ...] = VALID_MEMORY_SCOPES
    summaries: bool = False
    webhooks: bool = False
    #: True when rows are mirrored to an external store (Honcho, Qdrant) rather
    #: than living only in this database (pgvector). The reconcile command uses
    #: it for severity and to decide whether an external scan is meaningful.
    external_store: bool = False
    max_query_chars: int = 2000
    max_ask_query_chars: int = 10000


@dataclass(frozen=True)
class BackendSettingField:
    """One backend setting the admin surface may persist (T-A0b-3).

    ``type`` is the renderer/validator contract (``str``, ``int``, ``float``,
    ``bool``, ``choice``, ``secret``). ``secret`` fields are NEVER read from or
    written to ``backend_options``; they travel in the encrypted blob and are
    only reported as ``secrets_set``.
    """

    name: str
    type: str
    env_var: str | None = None
    default: Any = None
    choices: tuple[str, ...] = ()
    min_value: float | None = None
    max_length: int | None = None
    label_key: str = ""


def _coerce_setting(field: BackendSettingField, raw: str) -> Any:
    """Coerce an environment string to the field's declared type."""
    if field.type == "int":
        return int(raw)
    if field.type == "float":
        return float(raw)
    if field.type == "bool":
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    return raw


class MemoryBackend(ABC):
    """Provider-agnostic read/write facade for consolidated memory facts."""

    #: Declared capability contract. Every concrete backend overrides this.
    capabilities: ClassVar[MemoryCapabilities] = MemoryCapabilities()

    #: Registry key this backend's settings live under in
    #: ``SystemMemorySettings.backend_options`` (``""`` = no settings).
    settings_key: ClassVar[str] = ""

    #: Declared settings schema rendered by the admin surface.
    settings_schema: ClassVar[tuple[BackendSettingField, ...]] = ()

    @classmethod
    def effective_settings(cls) -> dict[str, Any]:
        """Resolve ``DB override > env > default`` for the non-secret fields.

        Secrets are deliberately excluded: their values are never returned by
        any read surface. Use :meth:`secret_names` to report ``secrets_set``.
        """
        override: dict[str, Any] = {}
        try:
            from memory.models import SystemMemorySettings

            row = SystemMemorySettings.objects.first()
            if row is not None:
                override = (row.backend_options or {}).get(cls.settings_key, {}) or {}
        except Exception:  # noqa: BLE001 - settings must never break a read
            override = {}

        values: dict[str, Any] = {}
        for setting in cls.settings_schema:
            if setting.type == "secret":
                continue
            if setting.name in override and override[setting.name] is not None:
                values[setting.name] = override[setting.name]
                continue
            raw = os.environ.get(setting.env_var) if setting.env_var else None
            values[setting.name] = (
                _coerce_setting(setting, raw) if raw not in (None, "") else setting.default
            )
        return values

    @classmethod
    def secret_names(cls) -> tuple[str, ...]:
        """Names of the declared ``secret`` fields (never their values)."""
        return tuple(
            setting.name for setting in cls.settings_schema if setting.type == "secret"
        )

    @property
    def ask_available(self) -> bool:
        """Whether :meth:`ask` can answer for real.

        Back-compat accessor for the former class attribute: it now derives
        from :attr:`capabilities` so the declaration and the advertised flag
        can never disagree.
        """
        return self.capabilities.dialectic

    #: Scope-less derivation status advertised on the health envelope
    #: (``memory.health.envelope()``, AP-B5.1 #1155). This is deliberately NOT
    #: the per-scope truth -- the health surface has no scope to probe -- only
    #: the capability answer: a backend with no deriver at all (``pgvector``)
    #: overrides this to ``unsupported``; a backend that CAN derive but whose
    #: per-scope status travels on the digest (:class:`MemoryDigest.
    #: derivation_status`) keeps the ``unknown`` default, which the envelope
    #: reads as "derivation possible here, not probed on this surface". Must
    #: be one of :data:`VALID_DERIVATION_STATUSES`; anything else is
    #: normalised to ``unknown`` by the health probe.
    derivation_status: str = "unknown"

    # -- optional provider extension points (default no-op) ----------------
    #
    # A provider that needs inbound events or external tenant lifecycle can
    # override these without touching the core: the registry, the settings
    # schema, the capability flags and the conformance suite already treat a
    # backend as a plugin. They are intentionally non-abstract so an existing
    # adapter stays valid.

    def webhook_route(self) -> str | None:
        """Path segment for inbound provider events, or None (no webhook).

        A backend that returns a value declares an endpoint under
        ``/api/v1/memory/webhooks/<segment>/``; :meth:`verify_webhook` owns
        the authentication and payload parsing for it.
        """
        return None

    def verify_webhook(self, request: Any) -> list[dict[str, Any]] | None:
        """Authenticate and decode one inbound webhook request.

        Returns the recognised events (opaque dicts) or None when the backend
        does not consume webhooks. Implementations must raise on an invalid
        signature/payload; the caller maps that to 400/401. Default: none.
        """
        return None

    def provision_tenant(self, tenant_id: UUID) -> None:
        """Create any external tenant state on first use. Default: no-op."""

    def teardown_tenant(self, tenant_id: UUID) -> None:
        """Remove external tenant state on tenant deletion. Default: no-op."""

    def reconcile_external(
        self,
        tenant_ids: list[UUID],
        workspace_id: UUID | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return ``(orphans, scan_findings)`` from the external store.

        A backend that mirrors rows elsewhere overrides this; the reconcile
        command calls it for every backend instead of branching on its name.
        The default (no external store) reports nothing.
        """
        return [], []

    # -- canonical-store API (RFC #1002) ---------------------------------

    @abstractmethod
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
        """Persist ``content`` as a new memory entry for ``scope``/``scope_id``.

        Returns a ref whose ``entry_id`` is ReqogniLoom's own UUID primary key,
        never the external backend's id (that travels in ``backend_ref``).
        """
        ...

    @abstractmethod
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
        """Return ``(page, total)`` of live entries, newest first.

        ``total`` is the count of ALL live entries matching ``q`` (not just the
        returned page); ``q`` is a case-insensitive substring filter on
        ``content``. Live = not superseded by a newer entry.
        """
        ...

    @abstractmethod
    def count(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        """Return the number of live entries for ``scope``/``scope_id``."""
        ...

    @abstractmethod
    def delete_entry(self, tenant_id: UUID, entry_id: MemoryEntryId) -> bool:
        """Delete one entry, returning whether a local row was removed.

        ``entry_id`` may be our UUID or, defensively, a raw external id (looked
        up via ``backend_ref``).
        """
        ...

    @abstractmethod
    def delete_scope(self, tenant_id: UUID, scope: str, scope_id: UUID) -> int:
        """Delete every entry for ``scope``/``scope_id``; return rows removed."""
        ...

    @abstractmethod
    def health(self) -> MemoryHealth:
        """Return a structured health result; never raises."""
        ...

    @abstractmethod
    def digest(self, tenant_id: UUID, scope: str, scope_id: UUID) -> MemoryDigest:
        """Return a bounded, prompt-ready digest of ``scope``'s live memory.

        Consumers call this instead of assembling a summary from
        ``list_entries``: it is one call, bounded by the backend's own fact cap
        (:data:`_DIGEST_MAX_FACTS`), and -- on Honcho -- it surfaces the engine's
        *derived* artefact (peer representation / peer card) rather than a raw
        fact dump.

        Contract, identical for every backend:

        * never raises. Any failure (unreachable engine, unreadable table,
          unknown scope) returns a :class:`MemoryDigest` with ``degraded=True``
          and an empty or best-effort ``text``;
        * an EMPTY but healthy scope is NOT degraded (F9): it returns
          ``degraded=False``, because "nothing is remembered" must stay
          distinguishable from "the backend is down";
        * ``text`` is deterministic for identical state (see
          :class:`MemoryDigest`);
        * ``derivation_status`` is filled from the backend's real derivation
          signal (AP-B5.1, #1155): ``unsupported`` where no deriver exists,
          the probed state where one does, ``unknown`` where the probe could
          not determine -- never a optimistic default (see
          :class:`MemoryDigest`).
        """
        ...

    @abstractmethod
    def ask(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        query: str,
        *,
        reasoning_level: str | None = None,
    ) -> MemoryAnswer:
        """Answer ``query`` from ``scope``'s memory in natural language.

        The read-side counterpart of :meth:`query` that uses a backend's
        *generative* surface instead of returning matching entries: on Honcho,
        ``peer.chat(query, session=<scope session>, reasoning_level=...)``
        reasons over the peer representation (scoped to the scope's session)
        rather than echoing facts. A backend without a dialectic engine degrades
        (see below).

        ``reasoning_level`` (``None`` = backend default) selects how much
        reasoning the engine spends; it must be one of
        :data:`VALID_REASONING_LEVELS` when given.

        Contract, identical for every backend:

        * never raises. Any failure -- unreachable engine, unknown scope, a
          backend with no dialectic surface -- returns a :class:`MemoryAnswer`
          with ``degraded=True`` and an empty or best-effort ``text``;
        * a backend that cannot answer at all (e.g. pgvector, which has no LLM)
          returns ``degraded=True`` rather than pretending an empty answer is a
          real one -- "cannot ask here" must stay distinguishable from "asked,
          nothing known" (F9).
        """
        ...

    def ask_timeout_seconds(self) -> float | None:
        """Return the request timeout :meth:`ask` runs under, or None.

        Issue #2333: the latency audit of an ask records this value as
        ``timeout_s``. ``None`` means the backend declares no bounded ask
        timeout -- and it is recorded as null, never replaced by a made-up
        number (120 for Honcho, 60 for the LLM sync budget, ...). A backend
        that talks to an external generative engine overrides this with the
        real timeout it configured on that client.
        """
        return None

    # -- optional capabilities (concrete defaults degrade honestly) ------

    def consolidate(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> ConsolidationResult:
        """Request one consolidation ("dream") pass for ``scope``/``scope_id``.

        Optional, capability-gated surface (Plan A T-A4-2): on an engine that
        derives its own representations (Honcho) this schedules the periodic
        dream for the scope's peer; on a plain store it is a no-op.

        Contract, identical for every backend:

        * never raises -- a backend that fails reports ``failed`` (see
          :class:`ConsolidationResult`);
        * this default implementation answers ``unsupported`` and does NOT
          touch the engine, which is what every backend whose
          ``capabilities.consolidation`` is ``False`` (``pgvector``,
          ``qdrant``) gets without an override: "this store cannot consolidate"
          must stay distinguishable from "consolidation failed", and an
          unsupported call must cost nothing;
        * a backend that CAN consolidate answers ``scheduled`` once the engine
          accepted the request -- the work itself is asynchronous on the engine
          side.

        The arguments are accepted but unused here on purpose, so the
        signature stays identical on the backends that can act on them.
        """
        return ConsolidationResult(
            status="unsupported",
            detail=f"{type(self).__name__} has no consolidation surface",
        )

    def session_ref_for_scope(
        self, tenant_id: UUID, scope: str, scope_id: UUID
    ) -> str | None:
        """Return this backend's stable session reference for a scope.

        Optional companion of :meth:`session_summaries` (Plan A T-A4-5): a
        backend that models memory as sessions can answer "which session
        belongs to ``(scope, scope_id)``"; a plain store cannot, and answers
        ``None``. The service uses the answer to decide whether a caller-named
        session belongs to the workspace's peer or to the caller's own user
        peer BEFORE reading anything (QR-S04, see
        :meth:`MemoryEntryService.session_summaries`).

        The reference must be tenant-namespaced by construction, like every
        other id this port derives (see the module docstring) -- the service
        never treats it as a secret, only as an identity to compare against.
        """
        return None

    def session_summaries(
        self, tenant_id: UUID, session_ref: str
    ) -> list[SessionSummary]:
        """Return the engine's summaries of ONE session (Plan A T-A4-5).

        Optional, capability-gated surface: a backend whose
        :attr:`MemoryCapabilities.summaries` is ``False`` (``pgvector``,
        ``qdrant``) returns an empty list and never touches the engine --
        "this store has no summaries" stays distinguishable from "the session
        has no summaries yet" through the capability flag the service reads.

        Isolation is the caller's obligation (QR-S04): this method must only
        ever address ``session_ref`` itself, never a workspace-wide read, and
        the service has already established that the reference belongs to an
        authorised scope. Engine/transport errors propagate exactly like
        :meth:`query`'s, so the service can report
        ``degraded=True, detail="engine_error:<Class>"`` instead of pretending
        the session is empty (F9).
        """
        return []

    # -- legacy facade (delegates to the canonical-store API) ------------

    @abstractmethod
    def upsert(
        self,
        tenant_id: UUID,
        scope: str,
        scope_id: UUID,
        content: str,
        source_event_id: UUID | None = None,
    ) -> MemoryEntryRef:
        """Persist ``content`` as a new memory entry for ``scope``/``scope_id``."""
        ...

    @abstractmethod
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
        """Return the ``top_k`` entries most semantically similar to ``query_text``.

        ``source`` (Plan A T-A4-3) selects WHAT is searched, and every backend
        must honour it literally:

        * ``facts`` (default, historical behaviour) -- the stored/derived
          *conclusions* of the scope. Must stay byte-identical to the
          pre-T-A4-3 result for the same state;
        * ``derived`` -- the backend's own message-level (raw messages) recall
          for the SAME scope. On Honcho that is ``peer.search`` (messages
          authored by the scope's peer), not Honcho's derived conclusions:
          "derived" names the *other* recall surface of the backend, never a
          fabricated conclusion list;
        * ``all`` -- the union of both, de-duplicated by ``entry_id``.

        A backend that cannot serve a non-``facts`` source
        (:attr:`MemoryCapabilities.search_derived` is ``False``) MUST return an
        empty list for ``derived``/``all`` -- it must never silently answer with
        ``facts`` under a different name. The service maps that empty answer to
        ``degraded=True, detail="unsupported"`` (see
        ``MemoryEntryService.search``).

        A ``derived`` search is peer-scoped: it may only read the peer that
        corresponds to THIS ``(scope, scope_id)`` pair, and must post-filter its
        results by that peer id (QR-S04) so a misbehaving engine can never leak
        a sibling peer's content into the caller's answer.
        """
        ...

    def query_source_supported(self, source: str) -> bool:
        """Whether this backend can answer ``source`` (Plan A T-A4-3).

        ``facts`` is always supported (it is the historical contract); every
        other source requires :attr:`MemoryCapabilities.search_derived`. Kept
        on the backend so the service and the backends cannot drift apart on
        which store really has a second recall surface.
        """
        if source == "facts":
            return True
        return bool(self.capabilities.search_derived)

    @abstractmethod
    def list_recent(
        self, tenant_id: UUID, scope: str, scope_id: UUID, limit: int = 20
    ) -> list[MemoryEntryRef]:
        """Return the ``limit`` most recently created entries, newest first."""
        ...

    @abstractmethod
    def forget(self, tenant_id: UUID, entry_id: MemoryEntryId) -> None:
        """Permanently delete the entry identified by ``entry_id``.

        ``entry_id`` must be an id this same backend issued (see
        :data:`MemoryEntryId`) — ids are not portable between backends.
        """
        ...

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Return ``(is_healthy, detail_message)`` for this backend.

        A quick, bounded connectivity check — never raises; callers (the
        System Health dashboard) treat any exception as equivalent to
        ``(False, str(exc))``.
        """
        ...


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


def _maybe_uuid(value: object) -> UUID | None:
    """Return *value* as a ``UUID``, or ``None`` when it is not UUID-shaped.

    Guards every ``.filter(id=...)`` built from a caller-supplied entry id:
    ``MemoryEntryId`` may legitimately be an external (non-UUID) id, which a
    raw ``UUIDField`` lookup would reject with ``ValidationError``.
    """
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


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


def resolve_memory_entry_owner(entry_id: MemoryEntryId) -> MemoryEntry | None:
    """Resolve *entry_id* to its owning :class:`MemoryEntry` row.

    Returns the row, or ``None`` when it is not UUID-shaped or no row matches.
    The table is RLS-gated, so this MUST be called with an active tenant
    context (see :func:`_tenant_context`) around it -- kept in this module
    (rather than the caller, e.g. an MCP tool) so ``mcp_server/tools/*.py``
    never needs a direct ``.objects`` access (ADR-01, issue #124 ratchet).
    """
    uid = _maybe_uuid(entry_id)
    if uid is None:
        return None
    return MemoryEntry.objects.filter(id=uid).first()


@contextlib.contextmanager
def _tenant_context(tenant_id: UUID) -> Iterator[None]:
    """Activate ``tenant_id`` for both isolation layers (see module docstring).

    Mirrors the nesting guard in ``llm_adapter.tasks.run_capability`` (#522):
    always (re-)arm the RLS session variable via ``set_request_tenant`` so it
    matches ``tenant_id`` regardless of any pre-existing context, but only
    tear it down on exit if this call is the one that first activated it --
    clearing a context we did not open would disarm the *caller's* isolation
    (e.g. a request or a test's ``active_tenant()``) for whatever runs after
    this call returns.
    """
    tenant_was_set = TenantContext.is_set()
    set_request_tenant(tenant_id)
    try:
        yield
    finally:
        if not tenant_was_set and TenantContext.is_set():
            clear_request_tenant()


def _ref_from_entry(
    entry: MemoryEntry,
    *,
    distance: float | None = None,
    score: float | None = None,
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
    )


@register_memory_backend("pgvector")
class PgvectorMemoryBackend(MemoryBackend):
    """Default backend: pgvector-backed cosine-similarity search over the
    unified ``mem_memory_entry`` table, using the active
    :mod:`llm_adapter.embedding_service` provider (``EMBEDDING_PROVIDER`` env
    var) to embed content/queries.
    """

    #: No generative/dialectic engine: :meth:`ask` degrades by design (see it).
    capabilities = MemoryCapabilities(dialectic=False)

    #: No deriver of any kind: every stored fact is exactly what was written
    #: (AP-B5.1, #1155). This is a capability statement, so :meth:`digest`
    #: always answers ``unsupported`` -- even when the table itself is
    #: unreachable, because ``degraded`` already carries the outage.
    derivation_status = "unsupported"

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

    def delete_entry(self, tenant_id: UUID, entry_id: MemoryEntryId) -> bool:
        uid = _maybe_uuid(entry_id)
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
    "MEMORY_BACKEND_REGISTRY",
    "SEARCH_MIN_SCORE_KEY",
    "VALID_CONSOLIDATION_STATUSES",
    "VALID_DERIVATION_STATUSES",
    "VALID_MEMORY_SCOPES",
    "VALID_REASONING_LEVELS",
    "VALID_SESSION_SUMMARY_KINDS",
    "ConsolidationResult",
    "ConsolidationStatus",
    "MemoryAnswer",
    "MemoryBackend",
    "MemoryBackendUnavailableError",
    "MemoryDigest",
    "MemoryEntryId",
    "MemoryEntryRef",
    "MemoryHealth",
    "PgvectorMemoryBackend",
    "SessionSummary",
    "get_memory_backend",
    "register_memory_backend",
    "resolve_memory_entry_owner",
    "sanitize_digest_text",
]
