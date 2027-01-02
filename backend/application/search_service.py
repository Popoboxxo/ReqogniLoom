"""
COMP-AS-010 SearchService — PostgreSQL Full-Text Search.

leaf_id : COMP-AS-010
req_id  : REQ-L1-020, REQ-L3-SEARCH-001 through REQ-L3-SEARCH-009

Search over every artifact type listed in ``SEARCHABLE_ARTIFACT_TYPES``
(Requirement, ArchitectureElement, TestCase, StakeholderNeed, Adr, Risk,
Issue, ChangeRequest, Goal, GlossaryTerm, Icd, Document, WorkItem, TraceLink).
Two passes run per type and are merged (issue #345):

  1. full-text: PostgreSQL tsvector / tsquery, relevance-ranked via ts_rank
  2. lexical:   case-insensitive substring match on title, uid and IDs

Pass 2 exists because a tsquery stems/lexemizes its input, so literal
identifiers ("QA-AI", "00436a35") were previously unfindable. Lexical hits
always rank above full-text hits. Both passes enforce workspace and tenant
isolation. Supports type filtering, pagination, and safe query parsing.

Task 9 (REQ-L2-VS-004) adds a third, cosine-similarity pass over the
``embedding`` column of the entity types that have one (Requirement, TraceLink,
Icd — see ``_EMBEDDABLE_TYPES``/``_TABLE_SPECS``). When that pass contributes
a hit for a given entity type, all three passes are combined via Reciprocal
Rank Fusion (``_rrf_fuse``) instead of the plain max-score merge
(``_merge_hits``) — see ``SearchService._search_entity_type``'s docstring for
the fusion rule.

T-A3-2 (A-L21) pins an *exact* identifier hit (exact title, exact uid/ID) above
that fused list with ``relevance_score == 1.0``, so typing a readable ID ranks
that artifact first whenever RRF fusion is the algorithm in play. The pin is
carried by the internal ``SearchHit.pinned`` marker and resolved by the global
sort key — the score alone cannot express it, because RRF's own normalization
lets an unpinned hit's internal fusion score reach 1.0 as well. T-A3-3 checks
every TraceLink/Icd hit for item-level READ and masks a TraceLink target across
workspace boundaries (``_apply_row_visibility``); since issue #2518 (H-246) the
item-level rule layer is applied to every other type too, so no type bypasses
it.

Every ``SearchHit.relevance_score`` is normalized to the closed interval
``[0.0, 1.0]`` at the point of score creation (issue #827) and, since issue
#2260, it is an **absolute similarity**, not a rank position. The three native
scales that feed it — cosine similarity, ``ts_rank`` and the lexical CASE
tiers — are each mapped by a monotone transform (see
:func:`_normalize_cosine_similarity`, :func:`_normalize_fulltext_score` and
:func:`_normalize_lexical_score`), so the values are bounded and comparable
without changing any ranking. Reciprocal Rank Fusion (RRF) is still what orders
a hybrid result across the incomparable native scales, but its fused score is
kept internal (:attr:`SearchHit.fusion_score`) and is never exposed as the
relevance: users can therefore set ``min_score`` against a real similarity,
and a hit that merely sits in the nearest-neighbour tail of a nonsense query no
longer reads as a plausible match. ``SearchHit.similarity_raw`` publishes the
unclamped cosine similarity so a client can calibrate its own threshold.

Interface contracts implemented:
  IF-AS-EXT-IN-001  — inbound: search(query, ...) → SearchResult
  IF-AS-EXT-OUT-007 — outbound: raw SQL via Django connection (tsvector queries)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/Components/
    COMP-AS-010_SearchService/

Note on tsvector columns:
  The persistence migration creates GIN indexes on
  to_tsvector('german', title || ' ' || description) for Requirement,
  ArchitectureElement, and TestCase. These are expression indexes — we reference
  the same expression in the WHERE clause rather than a stored column.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from dataclasses import replace as dataclass_replace
from typing import Any
from uuid import UUID

from django.db.models import F
from django.db import transaction

from auth_tenancy.context import AuthContext

# Backward-compat alias used by tests that patch 'application.search_service.TenantContext'
TenantContext = AuthContext

from application.base import ServiceBase, ValidationError
from application.vector_port import (
    DEGRADED_CROSS_TYPE_QUERY_FAILED,
    TypedVectorHit,
    VectorHit,
    get_fallback_vector_port,
    hydrate_vector_hits,
    mark_request_degraded,
    serves_from_fallback,
)
from llm_adapter.embedding_service import generate_embedding
from persistence.custom_fields import coerce_custom_fields
from persistence.models import Requirement, TraceLink

logger = logging.getLogger(__name__)

# ---------- Constants ----------

_DEFAULT_PAGE = 1
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100

# #345 Finding 2: a lexical hit always outranks a full-text hit. ts_rank()
# with default weights stays well below 1.0 in practice (the QA report saw
# 0.06 for a semantic match), so the lexical tiers below deliberately span a
# scale wider than ts_rank's practical range: "the title literally contains
# what you typed" is a strictly stronger signal than any tsvector score. The
# raw tiers are normalized to [0, 1] before they leave this module (issue
# #827, see :func:`_normalize_lexical_score`); dividing by the scale maximum
# preserves their strict relative ordering.
_SCORE_TITLE_EXACT = 3.0
_SCORE_ID_EXACT = 2.9
_SCORE_TITLE_PREFIX = 2.5
_SCORE_TITLE_SUBSTRING = 2.0
_SCORE_ID_SUBSTRING = 1.5

#: Maximum raw lexical tier — the divisor that maps the lexical scale onto
#: [0, 1] (issue #827). Derived from the tier constants so it can never drift
#: out of sync with them.
_SCORE_MAX = max(
    _SCORE_TITLE_EXACT,
    _SCORE_ID_EXACT,
    _SCORE_TITLE_PREFIX,
    _SCORE_TITLE_SUBSTRING,
    _SCORE_ID_SUBSTRING,
)

# A single character would substring-match nearly every row; below this the
# lexical pass is skipped and only the full-text pass runs.
_MIN_LEXICAL_QUERY_LEN = 2

# The lexical pass has no supporting index (ILIKE '%x%' cannot use the FTS
# GIN index), so a very generic needle could otherwise stream a whole table
# into memory. Capping per type bounds the cost; the full-text pass is capped
# too (see :data:`_MAX_FULLTEXT_ROWS_PER_TYPE`).
_MAX_LEXICAL_ROWS_PER_TYPE = 200

# BE-02: upper bound on the rows one full-text pass may return for a single
# (entity_type, workspace). The pass used to be uncapped for every type that
# is not ``permission_scoped``, so a generic term that matches most of the
# corpus made PostgreSQL transfer (and Django materialise) every hit even
# though the caller renders at most one page (limit <= 100). The ``ORDER BY``
# runs before the ``LIMIT``, so the best-ranked rows survive; ordering and the
# row shape are unchanged. Deliberate residual: on a corpus larger than this
# cap the *tail* of a very broad result set is neither returned nor counted —
# a full fix needs a server-side count/keyset contract, not a bigger LIMIT.
# The two ``permission_scoped`` types keep the tighter lexical cap (200),
# because each of their rows costs a visibility query afterwards.
_MAX_FULLTEXT_ROWS_PER_TYPE = 1000

# ---------- Semantic pass (Task 9, REQ-L2-VS-004) ----------
#
# Entity types that carry an ``embedding`` VectorField. Since T-A3-3 all three
# are also fulltext/lexical searchable and therefore part of the public
# `type_filter` enum: TraceLink and Icd got their own _TableSpec entries (see
# _TABLE_SPECS). A TraceLink has no title of its own, so its synthetic
# "<link_type>: <source uid> → <target uid>" title is composed after the SQL
# passes in _apply_row_visibility, which also owns that type's endpoint
# permission masking.
#
# Task 28c-2: "IcdVersion" became "Icd" — the embedding moved onto the ICD
# header when the version table was retired, along with its HNSW index
# (icd_version_embedding_hnsw -> icd_embedding_hnsw).
_EMBEDDABLE_TYPES: frozenset[str] = frozenset({"Requirement", "TraceLink", "Icd"})

# Standard RRF constant (see e.g. Cormack et al. 2009) — large enough that a
# rank-1 hit in one list and a rank-1 hit in another contribute comparable
# amounts, so no single pass dominates purely by being first.
_RRF_K = 60

# Cap on rows considered per entity type for the semantic pass (mirrors the
# lexical pass's _MAX_LEXICAL_ROWS_PER_TYPE cap for the same reason: no
# supporting index bounds an unbounded scan/sort otherwise — the HNSW index
# does bound the *cost* here, but we still only need the top few dozen).
_SEMANTIC_TOP_K = 50

# #1965: the fixed 50 candidates were fetched even for a 5-result page. The
# semantic leg only needs enough candidates to populate the requested page
# after RRF fusion, so the per-type pool is bounded by the page window with a
# 2x over-fetch margin (fusion can reorder a rank-30 semantic hit into page 1
# when the other legs are sparse). The floor keeps tiny pages useful and the
# _SEMANTIC_TOP_K ceiling means large pages keep the historical pool size, so
# the worst case is byte-identical to before #1965.
_SEMANTIC_MIN_TOP_K = 20
_SEMANTIC_OVERFETCH_FACTOR = 2

# #1965: a slow embedding provider must not hold a web worker for the whole
# inference. The request thread waits at most this long for the query vector,
# then serves fulltext+lexical (hybrid) or an empty vector leg (vector) and
# reports the degradation instead of blocking. Env-configurable per 12-factor;
# tests monkeypatch _embedding_timeout_seconds directly.
_SEARCH_EMBEDDING_TIMEOUT_ENV = "SEARCH_EMBEDDING_TIMEOUT_SECONDS"
_SEARCH_EMBEDDING_TIMEOUT_DEFAULT = 8.0

#: Local degraded_reason tokens for a query vector that could not be produced
#: in time / at all. The request is still served (keyword-only), so the loss of
#: the semantic leg must be *loud*, not silent. A provider that is simply not
#: configured still returns ``None`` without a token, preserving the
#: pre-#1965 wire contract for that steady state.
DEGRADED_EMBEDDING_TIMEOUT = "embedding_timeout"
DEGRADED_EMBEDDING_FAILED = "embedding_failed"

# ---------- Default semantic relevance floor (issue #2260) ----------
#
# Before #2260 ``relevance_score`` carried the fused *rank* position (RRF)
# rather than a similarity, so ``min_score`` was only a position filter: a
# nonsense query still returned a full page of nearest-neighbour hits, while a
# meaningful floor (0.5–0.7) dropped everything. The floor below is applied to
# the *raw cosine similarity* of hits that only the semantic leg produced, so
# a nonsense query that lands on an embedding cluster comes back as an honest
# empty list instead of dozens of weak matches.
#
# Scope is deliberately semantic-only: a hit that literally contains the query
# (lexical/full-text legs) is a real match and must not disappear behind a
# similarity threshold it was never scored against. An *explicit* ``min_score``
# from the caller still filters every hit by its ``relevance_score``.
#
# 12-factor: an operator can move the floor without a code change. An
# unparseable or out-of-range value falls back to the built-in default, so a
# typo can never disable the filter silently.
_DEFAULT_MIN_SCORE_ENV = "SEARCH_DEFAULT_MIN_SCORE"
_DEFAULT_MIN_SCORE = 0.35


def _default_min_score() -> float:
    """Return the effective default semantic relevance floor in ``[0, 1]``.

    Reads :data:`_DEFAULT_MIN_SCORE_ENV` and falls back to
    :data:`_DEFAULT_MIN_SCORE` for an unset, unparsable or out-of-range value.
    Read per call (not cached) so a test or a reload picks up a changed env
    value without a process restart — the same contract as
    :func:`_embedding_timeout_seconds`.
    """
    raw = os.environ.get(_DEFAULT_MIN_SCORE_ENV)
    if raw is None:
        return _DEFAULT_MIN_SCORE
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MIN_SCORE
    return value if 0.0 <= value <= 1.0 else _DEFAULT_MIN_SCORE


def _passes_relevance_floor(
    hit: SearchHit, floor: float, *, explicit: bool
) -> bool:
    """Whether *hit* clears the relevance *floor* (issue #2260).

    ``explicit`` distinguishes the caller's ``min_score`` from the server's
    default semantic floor:

    * explicit floor — every hit is measured by its absolute
      ``relevance_score``, lexical/full-text ones included;
    * default floor — only hits the semantic leg actually scored
      (``similarity_raw is not None``) are measured, because a hit that
      literally contains the query has no cosine similarity to be judged by.
      Hiding it would turn a weak-embedding deployment into a broken keyword
      search.
    """
    if not explicit and hit.similarity_raw is None:
        return True
    return hit.relevance_score >= floor


#: T-A3-2 (A-L21): normalized lexical score at/above which a hit counts as an
#: *exact* identifier match and is pinned above the fused list. The exact-title
#: tier normalizes to 1.0 and the exact-uid/ID tiers to 2.9/3.0 ≈ 0.967, while
#: the next tier down (title prefix) sits at 2.5/3.0 ≈ 0.833 — 0.9 is the
#: natural cut between "the query IS the identifier" and "it merely starts
#: like it".
_PIN_MIN_NORMALIZED_LEXICAL_SCORE = 0.9

#: ORM path the semantic pass filters a type's rows by when a workspace is
#: supplied. Requirement joins through ``pl_artifact`` (NOT the denormalized
#: ``Requirement.workspace`` field -- see the port call in _run_semantic_query);
#: TraceLink has no workspace of its own and resolves through ``source``; Icd
#: carries ``workspace_id`` directly. ``None`` for a type with no such field.
_SEMANTIC_WORKSPACE_FIELDS: dict[str, str | None] = {
    "Requirement": "artifact__workspace_id",
    "TraceLink": "source__workspace_id",
    "Icd": "workspace_id",
}


@dataclass(frozen=True)
class _TableSpec:
    """Physical mapping of a searchable artifact type.

    ``title_col``/``description_col``/``workspace_col`` are trusted SQL
    fragments defined in this module only — never built from user input.

    ``permission_scoped`` marks the two T-A3-3 types whose hits go through a
    specialised item-level READ filter after the SQL passes
    (:func:`_filter_tracelink_hits` / :func:`_filter_icd_hits`, dispatched by
    :func:`_apply_row_visibility`) because they resolve their backing Artifacts
    differently from a plain entity row. Since issue #2518 (H-246) every other
    type is item-level gated too (:func:`_filter_artifact_hits`), so this flag
    no longer means "the only types that are checked". The soft-delete drop is
    NOT part of that per-type step: :func:`_filter_outdated_hits` is the single
    lifecycle filter for every type (P6 / D13).
    """

    table: str
    title_col: str = "e.title"
    description_col: str = "COALESCE(e.description, '')"
    #: Extra column folded into the *full-text* expression only (#1374 /
    #: ADR-026 §11: Document's markdown ``body`` must be searchable without
    #: turning the hit's displayed ``description`` into description+body).
    extra_fulltext_col: str | None = None
    join_sql: str = ""
    workspace_col: str = "e.workspace_id"
    uid_col: str | None = "e.uid"
    artifact_id_col: str | None = None
    permission_scoped: bool = False


_ARTIFACT_JOIN = "JOIN pl_artifact a ON a.id = e.artifact_id"
#: LEFT JOIN variant for the ``as_*`` tables: their backing Artifact FK is
#: nullable (added later, additive migration), so an inner join would silently
#: drop pre-existing rows. Used only to surface ``custom_fields``.
_ARTIFACT_LEFT_JOIN = "LEFT JOIN pl_artifact a ON a.id = e.artifact_id"

# Every artifact type ``artifact.search`` can return (#345 Finding 2b: the
# type_filter enum used to allow only the first three, so Needs/Goals/ADRs
# were unfilterable even though they are searchable).
#
# Deliberately excluded:
#   MainGoal — has no title, only a single aggregated ``content`` blob per
#   workspace; it is a derived summary, not an addressable artifact.
_TABLE_SPECS: dict[str, _TableSpec] = {
    "Requirement": _TableSpec(
        table="pl_requirement",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
    ),
    "ArchitectureElement": _TableSpec(
        table="pl_architecture_element",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
    ),
    "TestCase": _TableSpec(
        table="pl_testcase",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
    ),
    "StakeholderNeed": _TableSpec(
        table="pl_stakeholder_need",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
    ),
    # as_* tables carry workspace_id on the row itself and their backing
    # Artifact FK is nullable (added later, additive migration), so this uses a
    # LEFT JOIN (never the inner ``_ARTIFACT_JOIN``, which would silently drop
    # pre-existing rows) — purely to surface the artifact's custom_fields.
    "Adr": _TableSpec(
        table="as_adr", artifact_id_col="e.artifact_id", join_sql=_ARTIFACT_LEFT_JOIN
    ),
    "Risk": _TableSpec(
        table="as_risk", artifact_id_col="e.artifact_id", join_sql=_ARTIFACT_LEFT_JOIN
    ),
    "Issue": _TableSpec(
        table="as_issue", artifact_id_col="e.artifact_id", join_sql=_ARTIFACT_LEFT_JOIN
    ),
    # ChangeRequest/GlossaryTerm also carry a nullable backing Artifact FK
    # (added by the data-model consolidation), so they use the same LEFT JOIN
    # as the other ``as_*`` tables to surface its ``custom_fields`` (#934 WS1
    # follow-up) — the LEFT JOIN cannot drop pre-existing rows with a NULL FK.
    "ChangeRequest": _TableSpec(
        table="as_change_request",
        uid_col=None,
        artifact_id_col="e.artifact_id",
        join_sql=_ARTIFACT_LEFT_JOIN,
    ),
    "Goal": _TableSpec(
        table="as_goal",
        uid_col=None,
        artifact_id_col="e.artifact_id",
        join_sql=_ARTIFACT_LEFT_JOIN,
    ),
    "GlossaryTerm": _TableSpec(
        table="pl_glossary_term",
        title_col="e.term",
        description_col="COALESCE(e.definition, '')",
        uid_col=None,
        artifact_id_col="e.artifact_id",
        join_sql=_ARTIFACT_LEFT_JOIN,
    ),
    # T-A3-3: the ICD header row. ``name`` is the interface name and the
    # current contract's ``semantic_description`` its description. The backing
    # Artifact FK is nullable (SET_NULL). The LEFT JOIN here discards nothing —
    # it exists only to surface the artifact's ``custom_fields``. The
    # soft-delete drop is NOT done in :func:`_filter_icd_hits` (which only
    # enforces the item-level READ check) but in the shared
    # :func:`_filter_outdated_hits` step (P6 / D13). A row whose
    # ``artifact_id`` is NULL — SET_NULL after the shadow artifact was removed —
    # is still dropped fail-closed in :func:`_filter_icd_hits` (review finding
    # F9; the earlier comment here wrongly implied the join performed the drop).
    "Icd": _TableSpec(
        table="icd_icd",
        title_col="e.name",
        description_col="COALESCE(e.semantic_description, '')",
        workspace_col="e.workspace_id",
        uid_col=None,
        artifact_id_col="e.artifact_id",
        join_sql=_ARTIFACT_LEFT_JOIN,
        permission_scoped=True,
    ),
    # Plan F F2-T7 (ADR-026 §11): a Document's markdown ``body`` is part of
    # the searchable text. It is folded in through ``extra_fulltext_col`` so
    # the hit's displayed ``description`` stays the summary rather than
    # "description + entire document". The backing Artifact FK is non-null,
    # so the inner join is correct here (unlike the ``as_*`` tables).
    "Document": _TableSpec(
        table="pl_document",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
        extra_fulltext_col="e.body",
    ),
    # Plan F F3-T8: a work item's markdown ``body`` is part of its searchable
    # text, folded in through ``extra_fulltext_col`` so the hit preview stays
    # the resume hint rather than "hint + entire section". ``pl_work_item`` has
    # no ``description`` column, so ``description_col`` points at
    # ``next_action`` — the field the resume contract shows next to the title.
    "WorkItem": _TableSpec(
        table="pl_work_item",
        description_col="COALESCE(e.next_action, '')",
        join_sql=_ARTIFACT_JOIN,
        workspace_col="a.workspace_id",
        artifact_id_col="e.artifact_id",
        extra_fulltext_col="e.body",
    ),
    # T-A3-3: a TraceLink has neither a title nor a uid of its own. The
    # fulltext/lexical SQL matches the link type (plus the raw endpoint ids, so
    # the usual "paste an ID fragment" behaviour holds); the human-readable
    # synthetic "<link_type>: <source local uid> → <target local uid>" title is
    # composed afterwards in :func:`_apply_row_visibility` — ``pl_artifact``
    # carries no ``uid`` column, the local uid lives on the endpoint's entity
    # table. Workspace scoping is the *source* side (TraceLinkViewSet's fence).
    # ``artifact_id_col`` stays None: there is no single backing artifact, so
    # ``_custom_fields_select`` yields NULL.
    #
    # KNOWN LIMITATION (review finding F6, documented rather than changed): the
    # *searched* title below embeds the endpoint **IDs**, while the *displayed*
    # title built in _apply_row_visibility embeds the endpoint **local uids**.
    # A link is therefore findable by an endpoint-ID fragment but NOT by an
    # endpoint uid ("REQ-L1-007" does not find the links pointing at it).
    # Resolving the uids in SQL would mean joining the endpoint's entity table
    # once per endpoint kind — out of scope here, recorded as a limitation.
    "TraceLink": _TableSpec(
        table="pl_tracelink",
        title_col=(
            "e.link_type || ': ' || e.source_id::text || ' → ' || e.target_id::text"
        ),
        description_col="COALESCE(e.rationale, '')",
        join_sql=(
            "JOIN pl_artifact s ON s.id = e.source_id "
            "JOIN pl_artifact t ON t.id = e.target_id"
        ),
        workspace_col="s.workspace_id",
        uid_col=None,
        permission_scoped=True,
    ),
}

_VALID_TYPES = set(_TABLE_SPECS)

#: Public, stable view of the searchable artifact types — the single source
#: of truth for the ``type_filter`` enum published by MCP ``artifact.search``.
SEARCHABLE_ARTIFACT_TYPES: frozenset[str] = frozenset(_TABLE_SPECS)

# ---------- DTOs ----------


@dataclass
class SearchHit:
    """Single search result item.

    Attributes:
        relevance_score: **Absolute** relevance in the closed interval
            ``[0.0, 1.0]`` (issue #2260). It is a real similarity of the hit to
            the query, never a rank position: for a semantic hit it is the
            clamped cosine similarity (``1 - distance``), for a lexical hit the
            normalized CASE tier (in ``[0.5, 1.0]``), for a full-text hit the
            clamped ``ts_rank``, and for the T-A3-2 pin exactly ``1.0``. Where
            several legs matched the same artifact the strongest one wins
            (max), i.e. the score answers "how close is this hit", not "where
            did it place". RRF still decides the *order* of the hybrid result
            (see :attr:`fusion_score`) but is never exposed as the score.
        similarity_raw: The **raw** cosine similarity of the semantic leg, in
            ``[-1.0, 1.0]`` (negative when the vectors point apart), before the
            clamp to ``relevance_score``. ``None`` when the hit was not scored
            by the semantic leg (lexical/full-text-only hit, pin). This is the
            field a client uses to calibrate its own threshold; it is
            backend-dependent only in the documented way (a Qdrant *hybrid*
            query returns a fused score, see ``application.vector_port``).
    """

    id: str
    artifact_type: str  # "Requirement" | "ArchitectureElement" | "TestCase"
    title: str
    description: str
    relevance_score: float
    workspace_id: str
    #: REQ-L2-AS-037 / Epic #934 WS1: extended attributes of the backing
    #: Artifact, so ``artifact.search`` result rows carry them too (spec
    #: section 9). Every searchable type now joins ``pl_artifact`` (LEFT JOIN
    #: for the ``as_*`` tables whose FK is nullable) and surfaces the artifact's
    #: ``custom_fields``; the empty default only covers rows with no backing
    #: artifact (e.g. a pre-migration row) or a non-object/absent value.
    custom_fields: dict[str, Any] = dataclass_field(default_factory=dict)
    #: Internal sort marker for the T-A3-2 pin — **not** part of the wire
    #: format. Both serialization surfaces whitelist their fields explicitly
    #: (``rest_api.views``' search view and ``mcp_server.tools.cross_cutting``'
    #: ``artifact.search``), so this never reaches a caller.
    #:
    #: It exists because the score alone cannot express "pinned":
    #: ``_rrf_fuse`` normalizes by the theoretical maximum
    #: (``len(rank_lists) / (_RRF_K + 1)``), so an *unpinned* hit at rank 0 in
    #: every list reaches a ``fusion_score`` of exactly 1.0 too — the same
    #: ordering key a pin carries. Ranking the pin above that tie needs a
    #: signal outside the score (review finding F1).
    pinned: bool = False
    #: P6 / D13: the entity's projected workflow status — ``"outdated"`` when
    #: the backing artifact is soft-deleted. Resolved through
    #: :func:`workflow.state_reader.current_states`, the single status
    #: projection of the system (never a second status axis), for the returned
    #: page only. Empty for types without a workflow state, except ``TraceLink``
    #: which reports ``"outdated"`` when an enforced endpoint is outdated.
    status: str = ""
    #: P6 / D13: ``True`` when the hit is soft-deleted (``status ==
    #: "outdated"``). Outdated hits are excluded by default and only reach the
    #: caller with ``include_outdated=True``.
    outdated: bool = False
    #: Issue #2260: the raw cosine similarity behind :attr:`relevance_score`
    #: (``[-1, 1]``, unclamped), or ``None`` when the hit was not scored by the
    #: semantic leg. Part of the wire format (both serialization surfaces
    #: publish it) so callers can calibrate their own threshold.
    similarity_raw: float | None = None
    #: Issue #2260: the Reciprocal Rank Fusion score of the hybrid result,
    #: normalized to ``[0, 1]``. **Internal ordering only** — it is what keeps
    #: the three passes comparable across their native scales, but it is a rank
    #: quantity, not a similarity, so it is never written to
    #: :attr:`relevance_score` nor serialized. ``None`` when the type was not
    #: fused (no semantic contribution), in which case the native
    #: :attr:`relevance_score` is the ordering key.
    fusion_score: float | None = None
    #: #2739: additive score explainability. Contains per-pass components
    #: (semantic/fulltext/lexical scores, raw cosine, RRF/fusion, pin/match
    #: kind). ``None`` means no explain was computed (legacy/internal).
    explain: dict[str, Any] | None = None
    #: #2741: internal metadata used for filtering/facets (not serialized).
    meta: dict[str, Any] = dataclass_field(default_factory=dict)


@dataclass
class SearchResult:
    """Paginated search result set.

    Attributes:
        results: List of SearchHit.
        total_count: Number of matching records **after** every filter
            (lifecycle/outdated and the relevance floor) has been applied —
            issue #2260: it is not the pre-filter candidate count, so a query
            whose hits all fall below the floor reports ``0`` with an empty
            ``results`` list.
        page: Current page (1-based).
        limit: Page size used.
        query: The parsed tsquery string for debugging.
    """

    results: list[SearchHit]
    total_count: int
    page: int
    limit: int
    query: str = ""
    #: T-A2-7: how THIS request was served. ``degraded`` is True when a Qdrant
    #: outage forced the pgvector fallback (``degraded_reason="qdrant_unavailable"``)
    #: or when the cross-type semantic leg failed and the request therefore
    #: served *partial* semantic results (``degraded_reason="cross_type_query_failed"``).
    #: ``vector_backend`` names the backend that actually served the query -- on
    #: the fallback it flips to ``"pgvector"``, on a cross-type-only failure it
    #: keeps naming the Qdrant backend, because no fallback happened. A default
    #: (non-Qdrant) deployment reports ``False``/``"pgvector"``/``""`` and is
    #: byte-identical to the pre-T-A2-7 output.
    degraded: bool = False
    vector_backend: str = "pgvector"
    degraded_reason: str = ""
    #: Issue #2103: the pass that actually served this request, as opposed to
    #: the ``mode`` the caller asked for. ``"keyword"`` here means no semantic
    #: leg could contribute at all -- no query vector was produced, and both
    #: :func:`_run_semantic_query` and :func:`_port_entity_hits` need one -- so
    #: the result is the full-text + lexical merge only. Equal to the requested
    #: ``mode`` in every other case; a *partial* semantic loss keeps the
    #: requested mode and is reported through ``degraded``/``degraded_reason``
    #: instead, because the semantic leg did contribute.
    mode_used: str = "hybrid"
    #: #2727: explicit signal when the relevance floor (explicit or configured)
    #: left no reliable hit; clients can distinguish "nothing matched" from
    #: "below reliability threshold".
    no_reliable_match: bool = False
    min_score_applied: float | None = None
    score_scale: str = "cosine_similarity"
    partial_index: bool = False
    #: #2741: additive facet counts for the filtered eligible result set.
    #: Keys: artifact_type, status, owner_id, created (time buckets), link_presence.
    facets: dict[str, Any] = dataclass_field(default_factory=dict)
    #: #2741: echo of filters applied by the server (additive).
    applied_filters: dict[str, Any] = dataclass_field(default_factory=dict)


# ---------- Query parser ----------


class QueryParser:
    """Translate user input to a safe PostgreSQL tsquery expression.

    REQ-L3-SEARCH-002: operators, prefix search, phrase matching.
    SQL-injection safe via parameterized execution.

    The returned string is a *complete* tsquery expression, not just the
    user's words: adjacent operands are joined with an explicit ``&`` and
    every lexeme is reduced to its word runs, so it can be handed to
    PostgreSQL's ``to_tsquery`` verbatim. That is the point of the class
    (issue #2518 H-244): the expression used to be passed to
    ``plainto_tsquery``, which discards all operator syntax and re-parses
    the input as plain text, so the documented operators/prefix/phrase
    support never reached the database.

    Examples:
        "req"         → "req"          (simple token)
        "req ui"      → "req & ui"     (implicit AND)
        "req*"        → "req:*"        (prefix)
        "req AND ui"  → "req & ui"
        "req OR ui"   → "req | ui"
        "NOT ui"      → "!ui"
        '"req ui"'    → "req <-> ui"   (phrase)
    """

    #: One pass over the raw input: a quoted phrase, a logical operator or a
    #: bare word. Operators are recognised only in upper case, as before.
    _TOKEN_RE = re.compile(r'"([^"]*)"|(\bAND\b|\bOR\b|\bNOT\b)|([^\s"]+)')
    #: Word runs inside a token. Everything else is a separator, mirroring
    #: how the tsvector parser splits text into lexemes.
    _WORD_RE = re.compile(r"\w+", re.UNICODE)

    @classmethod
    def parse(cls, raw: str) -> str:
        """Return a validated tsquery expression from *raw* user input.

        Raises:
            ValidationError: Query is blank or contains only special chars.
        """
        if not raw or not raw.strip():
            raise ValidationError("Search query must not be empty.")

        parts: list[str] = []
        # True while the next operand may follow without an explicit operator
        # (start of the query, or right after ``&``/``|``/``!``).
        expect_operand = True
        for phrase, operator, word in cls._TOKEN_RE.findall(raw):
            if operator:
                if operator == "NOT":
                    if not expect_operand:
                        parts.append("&")
                    parts.append("!")
                    expect_operand = True
                elif expect_operand:
                    # Leading/dangling binary operator: no left operand yet.
                    continue
                else:
                    parts.append("&" if operator == "AND" else "|")
                    expect_operand = True
                continue

            if phrase:
                lexemes = cls._WORD_RE.findall(phrase)
                expression = " <-> ".join(lexemes)
            else:
                expression = cls._word_expression(word)
            if not expression:
                continue
            if not expect_operand:
                parts.append("&")
            parts.append(expression)
            expect_operand = False

        # A trailing operator has no right operand; keep the operand prefix
        # rather than handing to_tsquery an expression it would reject.
        while parts and parts[-1] in {"&", "|", "!"}:
            parts.pop()
        if not parts:
            raise ValidationError("Search query parsed to empty tsquery.")
        return " ".join(parts)

    @classmethod
    def _word_expression(cls, word: str) -> str:
        """AND-join the word runs of *word*; a trailing ``*`` makes the last
        run a prefix match (``"req*"`` → ``"req:*"``)."""
        lexemes = cls._WORD_RE.findall(word)
        if not lexemes:
            return ""
        if word.endswith("*"):
            lexemes[-1] += ":*"
        return " & ".join(lexemes)


# ---------- SQL passes ----------


def _escape_like(value: str) -> str:
    """Neutralize LIKE wildcards so the query is matched literally.

    PostgreSQL's default LIKE escape character is the backslash; the escaped
    value is bound as a parameter, so no string-literal quoting applies.
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------- Relevance normalization (issue #827) ----------
#
# ``SearchHit.relevance_score`` is defined on the closed interval [0, 1].
# Each pass produces its raw score in a different, native scale; the helpers
# below map those scales at the point of score creation (not in a view). All
# of them are monotone, so a higher raw score never yields a lower normalized
# score and no ranking order changes.


def _clamp_unit_interval(value: float) -> float:
    """Clamp *value* to the closed unit interval ``[0.0, 1.0]``.

    Clamping is monotone non-decreasing, so it can only collapse values that
    were already outside the interval — it never swaps two in-range scores.
    """
    return max(0.0, min(1.0, value))


def _cosine_similarity(distance: float) -> float:
    """Return the raw cosine similarity for a pgvector cosine *distance*.

    ``1 - distance`` lies in ``[-1, 1]``: identical directions give 1,
    orthogonal vectors 0, opposite directions -1. Kept separate from
    :func:`_normalize_cosine_similarity` because the *raw* (possibly negative)
    value is the one a client needs to calibrate a threshold; only the
    relevance score is clamped (issue #2260).
    """
    return 1.0 - distance


def _normalize_cosine_similarity(distance: float) -> float:
    """Map a pgvector cosine *distance* in ``[0, 2]`` onto ``[0, 1]``.

    ``1 - distance`` is the cosine similarity, which lies in ``[-1, 1]``:
    identical directions give 1, orthogonal vectors 0, opposite directions
    -1. Relevance is defined as non-negative, so negative similarities are
    clamped to 0. The map is monotone non-increasing in *distance*, so a pass
    ordered by ascending distance keeps its ranking.
    """
    return _clamp_unit_interval(_cosine_similarity(distance))


def _normalize_fulltext_score(raw_score: float) -> float:
    """Map a raw ``ts_rank`` score onto ``[0, 1]`` by clamping.

    ``ts_rank`` is a small, unbounded-above float; in practice it stays well
    below 1.0 (the QA report measured 0.27 and 0.06). Clamping is monotone
    non-decreasing, so the full-text pass's ``ORDER BY relevance_score DESC``
    ordering is preserved.
    """
    return _clamp_unit_interval(raw_score)


def _normalize_lexical_score(raw_score: float) -> float:
    """Map a raw lexical CASE tier onto ``[0, 1]``.

    The tiers span ``[_SCORE_ID_SUBSTRING=1.5, _SCORE_TITLE_EXACT=3.0]``;
    dividing by :data:`_SCORE_MAX` (the tier maximum) yields ``[0.5, 1.0]``
    while preserving the strict tier order. Division by a positive constant
    is strictly monotone, so no two lexical hits swap places.
    """
    return _clamp_unit_interval(raw_score / _SCORE_MAX)


def _merge_explain(*explains: dict[str, Any] | None) -> dict[str, Any] | None:
    """Merge per-pass explain dicts (additive, per-component keys)."""
    merged: dict[str, Any] = {}
    for explain in explains:
        if not explain:
            continue
        for key, value in explain.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **value}
            else:
                merged[key] = value
    return merged or None


def _merge_hits(*hit_lists: list[SearchHit]) -> list[SearchHit]:
    """Dedup ``hit_lists`` by ``hit.id``, keeping the highest relevance score.

    Shared by :meth:`SearchService._search_entity_type`'s two-pass
    (full-text + lexical) merge and :meth:`SearchService._search_multi_workspace`'s
    per-workspace merge -- same "keyed by id, keep max score" pattern either way.

    On a score *tie* the pinned duplicate wins (review finding F1): a
    multi-workspace merge must not be able to trade a pin away for an
    equivalent unpinned hit, which would re-open the A-L21 ordering gap the pin
    exists to close.
    """
    merged: dict[str, SearchHit] = {}
    for hits in hit_lists:
        for hit in hits:
            existing = merged.get(hit.id)
            if existing is None:
                merged[hit.id] = hit
                continue
            combined_explain = _merge_explain(existing.explain, hit.explain)
            if (
                hit.relevance_score > existing.relevance_score
                or (hit.relevance_score == existing.relevance_score and hit.pinned)
            ):
                merged[hit.id] = dataclass_replace(hit, explain=combined_explain)
            else:
                merged[hit.id] = dataclass_replace(existing, explain=combined_explain)
    return list(merged.values())


def _rrf_fuse(*rank_lists: list[SearchHit]) -> list[SearchHit]:
    """Reciprocal Rank Fusion of N independently-ranked hit lists (Task 9).

    ``score(hit) = sum over each rank_list containing hit of
    1 / (_RRF_K + rank_in_that_list + 1)`` — a hit near the top of several
    lists outranks one appearing only in a single list, without needing the
    lists' raw scores to be on comparable scales (ts_rank, the lexical CASE
    tiers, and cosine similarity are NOT comparable numbers, which is exactly
    why RRF -- rank-based, not score-based -- is used to combine them).

    Deliberately scoped: this is used by :meth:`SearchService._search_entity_type`
    ONLY when a semantic rank list is non-empty for that entity type (see call
    site). When only fulltext+lexical are present, :func:`_merge_hits` (keep
    max score per id) is used instead, unchanged from pre-Task-9 behaviour --
    replacing it universally would flatten the lexical tiers' normalized
    scores (>= 0.5, deliberately dominant, see module header) down into RRF's
    tiny range (at most ``len(rank_lists) / (_RRF_K + 1)`` -- roughly 0.049
    for the three lists used here), which would make an exact-title lexical
    match in a semantic-eligible type rank BELOW an unrelated full-text match
    in a type with no embedding column -- a real cross-type regression this
    task's brief explicitly warns against introducing.

    Returns hits sorted by fused score descending. The fused RRF value is
    normalized to ``[0, 1]`` by dividing by its theoretical maximum (the score
    a hit that ranks first in *every* ``rank_list`` would receive) and stored
    in :attr:`SearchHit.fusion_score` — **internal ordering only** (issue
    #2260). The exposed ``relevance_score`` is NOT replaced by that rank
    quantity: each id keeps the strongest *absolute* relevance among its
    contributions (max), and its raw cosine similarity when a semantic leg
    contributed one (:attr:`SearchHit.similarity_raw`). A client can therefore
    read a real similarity and calibrate ``min_score`` against it, while the
    fusion still supplies the cross-pass ordering that no single scale could.

    ``relevance_score`` stays the max over the contributing passes because that
    is the pre-#2260 merge rule of :func:`_merge_hits` ("best evidence wins");
    only the rank-derived overwrite is gone, so ordering between hits is
    unchanged while the value becomes an absolute quantity.
    """
    scores: dict[str, float] = {}
    best_by_id: dict[str, SearchHit] = {}
    raw_similarity: dict[str, float] = {}
    explains: dict[str, list[dict[str, Any] | None]] = {}
    rrf_parts: dict[str, list[dict[str, Any]]] = {}
    for rank_list in rank_lists:
        for rank, hit in enumerate(rank_list):
            contribution = 1.0 / (_RRF_K + rank + 1)
            scores[hit.id] = scores.get(hit.id, 0.0) + contribution
            current = best_by_id.get(hit.id)
            if current is None or _is_stronger_hit(hit, current):
                best_by_id[hit.id] = hit
            if hit.similarity_raw is not None:
                previous = raw_similarity.get(hit.id)
                if previous is None or hit.similarity_raw > previous:
                    raw_similarity[hit.id] = hit.similarity_raw
            explains.setdefault(hit.id, []).append(hit.explain)
            rrf_parts.setdefault(hit.id, []).append(
                {"rank": rank, "contribution": contribution}
            )
    max_score = len(rank_lists) / (_RRF_K + 1.0)
    ordered_ids = sorted(scores, key=lambda hit_id: -scores[hit_id])
    result: list[SearchHit] = []
    for hit_id in ordered_ids:
        fused_score = (
            _clamp_unit_interval(scores[hit_id] / max_score) if max_score > 0.0 else 0.0
        )
        explain = _merge_explain(*(explains.get(hit_id) or [])) or {}
        explain["rrf"] = {
            "score": fused_score,
            "raw_score": scores[hit_id],
            "max_possible": max_score,
            "k": _RRF_K,
            "contributions": rrf_parts.get(hit_id, []),
        }
        result.append(
            dataclass_replace(
                best_by_id[hit_id],
                similarity_raw=raw_similarity.get(hit_id),
                fusion_score=fused_score,
                explain=explain,
            )
        )
    return result


def _is_stronger_hit(candidate: SearchHit, current: SearchHit) -> bool:
    """Whether *candidate* is the better representative of the same artifact.

    Used by :func:`_rrf_fuse` to pick which pass's ``SearchHit`` instance
    carries the identity fields (title/description/custom fields) into the
    fused list. Precedence: higher absolute ``relevance_score`` wins; on a tie
    a pin wins (review finding F1), then a hit with a raw semantic similarity
    (so ``similarity_raw`` stays available for calibration), then the first
    seen.
    """
    if candidate.relevance_score != current.relevance_score:
        return candidate.relevance_score > current.relevance_score
    if candidate.pinned != current.pinned:
        return candidate.pinned
    return candidate.similarity_raw is not None and current.similarity_raw is None


def _embedding_field_dimensions(entity_type: str) -> int | None:
    """Return the declared ``VectorField(dimensions=...)`` for *entity_type*'s
    ``embedding`` column, or ``None`` if it has none / is unknown.

    Mirrors ``RequirementService._generate_and_store_embedding``'s identical
    ``Model._meta.get_field("embedding").dimensions`` lookup on the write
    side (Task 12) -- kept local to each call site rather than a shared
    helper module, since both are small, single-line lookups against
    already-imported models and a third module would be overkill for this.
    """
    if entity_type == "Requirement":
        return Requirement._meta.get_field("embedding").dimensions
    if entity_type == "TraceLink":
        return TraceLink._meta.get_field("embedding").dimensions
    if entity_type == "Icd":
        from icd.models import Icd  # local import, see _dispatch below

        return Icd._meta.get_field("embedding").dimensions
    return None


def _semantic_hit(
    *,
    entity_type: str,
    hit_id: Any,
    distance: float,
    title: str,
    description: str,
    workspace_id: Any,
) -> SearchHit:
    """Build one semantic ``SearchHit`` from a port hit (issue #2260).

    ``relevance_score`` is the cosine similarity clamped to ``[0, 1]`` while
    ``similarity_raw`` keeps the unclamped value, so a client can tell a
    weakly negative match (clamped to 0) apart from an orthogonal one and
    calibrate its own threshold. The two values are derived from the same
    ``distance`` and are therefore consistent by construction.
    """
    raw_similarity = _cosine_similarity(float(distance))
    score = _clamp_unit_interval(raw_similarity)
    return SearchHit(
        id=str(hit_id),
        artifact_type=entity_type,
        title=title,
        description=description,
        relevance_score=score,
        workspace_id=str(workspace_id) if workspace_id else "",
        similarity_raw=raw_similarity,
        explain={
            "semantic": {
                "score": score,
                "cosine_similarity_raw": raw_similarity,
                "distance": float(distance),
            }
        },
    )


def _semantic_search_hits(entity_type: str, hits: list[VectorHit]) -> list[SearchHit]:
    """Hydrate port hits (id + distance) into SearchHit DTOs for *entity_type*.

    The port returns only the nearest ids and their cosine distances, so the
    rows are re-fetched by id and reordered to the port's closest-first order.
    Each type resolves the same fields its pre-port branch did: Requirement's
    ``title``/``description`` and its workspace through ``pl_artifact``;
    TraceLink's synthetic ``<type>: <source> -> <target>`` title and workspace
    through ``source``; Icd's name/description and own ``workspace_id``.
    """
    if not hits:
        return []
    ids = [hit.id for hit in hits]

    if entity_type == "Requirement":
        rows = {
            row.id: row
            for row in Requirement.objects.filter(id__in=ids).annotate(
                ws_id=F("artifact__workspace_id")
            )
        }
        return [
            _semantic_hit(
                entity_type=entity_type,
                hit_id=hit.id,
                distance=hit.distance,
                title=rows[hit.id].title or "",
                description=rows[hit.id].description or "",
                workspace_id=rows[hit.id].ws_id,
            )
            for hit in hits
            if hit.id in rows
        ]

    if entity_type == "TraceLink":
        rows = {
            row.id: row
            for row in TraceLink.objects.filter(id__in=ids).annotate(
                ws_id=F("source__workspace_id")
            )
        }
        return [
            _semantic_hit(
                entity_type=entity_type,
                hit_id=hit.id,
                distance=hit.distance,
                title=(
                    f"{rows[hit.id].link_type}: "
                    f"{rows[hit.id].source_id} -> {rows[hit.id].target_id}"
                ),
                description="",
                workspace_id=rows[hit.id].ws_id,
            )
            for hit in hits
            if hit.id in rows
        ]

    if entity_type == "Icd":
        # Local import: icd is an Ext-layer app (see _embedding_field_dimensions).
        from icd.models import Icd

        rows = {row.id: row for row in Icd.unscoped.filter(id__in=ids)}
        return [
            _semantic_hit(
                entity_type=entity_type,
                hit_id=hit.id,
                distance=hit.distance,
                title=(
                    (rows[hit.id].name or rows[hit.id].semantic_description or "ICD")[:200]
                ),
                description=rows[hit.id].semantic_description or "",
                workspace_id=rows[hit.id].workspace_id,
            )
            for hit in hits
            if hit.id in rows
        ]

    return []


def _run_semantic_query(
    entity_type: str,
    query_embedding: list[float] | None,
    tenant_id: Any,
    workspace_id: UUID | None,
    *,
    port: Any = None,
    query_text: str = "",
    ctx: Any = None,
    semantic_limit: int | None = None,
    include_outdated: bool = False,
) -> list[SearchHit]:
    """Cosine-similarity pass over ``entity_type``'s ``embedding`` column.

    REQ-L2-VS-004 (Task 9). Only Requirement/TraceLink/Icd carry an
    ``embedding`` VectorField today -- everything else (and a missing/empty
    ``query_embedding``, e.g. no embedding provider configured) returns [].

    Uses the :class:`application.vector_port.VectorPort` (pgvector adapter by
    default, mirroring ``memory.backends.PgvectorMemoryBackend.query()``), NOT
    the raw-SQL ``_TableSpec`` machinery the fulltext/lexical passes use above:
    the cosine-distance operator needs the ORM's vector-aware query compiler,
    and ``_TableSpec`` only ever described plain string/id columns.

    Degrades to [] on ANY error and NEVER raises -- REQ-L3-SEARCH-009's
    "degrade gracefully" precedent (same philosophy as
    ``memory/context_builder.py``). This matters concretely, not just
    theoretically: pgvector raises a DB-level error the moment a
    dimension-mismatched query vector is compared against a non-NULL embedding
    row. Since #794 the shipped default no longer produces that mismatch (all
    embedding columns are sized from
    ``persistence.embedding_dimensions.EMBEDDING_VECTOR_DIMENSIONS``, which
    tracks the default provider), but an operator can still reintroduce it by
    switching ``EMBEDDING_PROVIDER`` to a different native width without
    resizing the columns. Semantic search must never take fulltext/lexical
    results down with it when that happens.

    The pgvector adapter runs the query inside its own ``transaction.atomic()``
    savepoint (the port owns it now): a dimension-mismatch error is a real
    Postgres-level error (``DataError``/``InternalError``, not a Python-level
    one), and an uncaught DB error inside an ambient transaction leaves that
    *transaction* aborted -- every subsequent query on the same connection
    would then raise "current transaction is aborted" until a rollback happens,
    silently breaking whichever entity types are searched *after* this one in
    :meth:`SearchService.search`'s loop (e.g. under pytest-django, which wraps
    each test in one transaction, or any production caller that wraps
    ``search()`` in its own ``atomic()`` block). The savepoint means only this
    one query's failure is rolled back, not the whole surrounding transaction.
    """
    if entity_type not in _EMBEDDABLE_TYPES or not query_embedding:
        return []

    # Final whole-branch review Finding 5: without this guard, EVERY search
    # request touching a non-NULL embedding row under a dimension-mismatched
    # configuration hits the DB-level DataError caught below and logs a full
    # traceback via logger.exception. Short-circuit BEFORE issuing the query,
    # exactly mirroring the write-side guard (RequirementService.
    # _generate_and_store_embedding): compare the vector length against the
    # column's declared dimension and skip cleanly instead of paying for a
    # doomed DB round-trip.
    field_dimensions = _embedding_field_dimensions(entity_type)
    if field_dimensions is not None and len(query_embedding) != field_dimensions:
        # #794: WARNING (deduplicated per process), not DEBUG. Until #794 this
        # branch was the *shipped default* path -- it swallowed 100% of
        # semantic passes and its DEBUG line was the only trace of an
        # `artifact.search` that could never return a semantic hit. It is now
        # strictly a misconfiguration signal, so it must be visible.
        from llm_adapter.embedding_service import warn_dimension_mismatch

        warn_dimension_mismatch(
            f"SearchService[{entity_type}]", len(query_embedding), field_dimensions
        )
        return []

    def _dispatch() -> list[SearchHit]:
        """Query the vector port for this type and hydrate the matching rows.

        The ANN query is delegated to the active
        :class:`~application.vector_port.VectorPort` (pgvector by default) and
        the returned ids are re-fetched to build the DTOs. ``iterative_scan``
        reproduces the pgvector hardening this path applied before the port
        split (issue #977); the port now owns the ``atomic()`` savepoint that
        used to wrap the query here.

        ``port`` is the request's single port instance so the T-A2-7 degraded
        flag is aggregated over every type; ``query_text``/``ctx`` feed the
        Qdrant hybrid leg and the QR-S07 READ check of hydrated hits.
        """
        request_port = port or get_fallback_vector_port()
        hits = request_port.query_similar(
            collection=entity_type,
            query_vector=query_embedding,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            workspace_field=_SEMANTIC_WORKSPACE_FIELDS.get(entity_type),
            # #1965: bound the per-type ANN pool by the requested page window
            # (2x over-fetch, capped at the historical 50). Direct callers
            # that omit semantic_limit keep the old fixed pool.
            limit=semantic_limit if semantic_limit is not None else _SEMANTIC_TOP_K,
            iterative_scan=True,
            # T-A2-6: the Qdrant adapter fuses this text as its BM25 leg; the
            # pgvector adapter ignores it (results stay byte-identical).
            query_text=query_text,
            # QR-S07: the READ gate for hydrated Qdrant hits needs the caller.
            ctx=ctx,
            include_outdated=include_outdated,
        )
        # QR-S07 on the FALLBACK path. A FallbackVectorPort that had to serve
        # this call from pgvector returns raw ORM rows: the pgvector adapter
        # ignores ``ctx`` entirely, so neither item-level READ nor the
        # ``OUTDATED`` exclusion applied -- the caller would see hits the Qdrant
        # path would have dropped, and any client able to make the server-side
        # BM25 inference fail could pick that weaker set on demand. Route those
        # hits through the same hydration gate the Qdrant adapter uses.
        #
        # Only when the port actually served from the fallback: the default
        # deployment is a bare PgVectorVectorPort (serves_from_fallback() is
        # False), so it takes no gate and stays byte-identical. A healthy Qdrant
        # wrapper flagged ``degraded`` by an unrelated cross-type failure is not
        # a fallback either -- its hits are already hydrated, and re-hydrating
        # them would cost an extra ORM lookup plus permission resolution per
        # embeddable type per workspace.
        if serves_from_fallback(request_port):
            hits = hydrate_vector_hits(
                collection=entity_type,
                hits=hits,
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                ctx=ctx,
                include_outdated=include_outdated,
            )
        return _semantic_search_hits(entity_type, hits)

    try:
        return _dispatch()
    except Exception:
        logger.exception(
            "SearchService: semantic pgvector query error entity_type=%s "
            "(commonly an embedding-provider/column dimension mismatch)",
            entity_type,
        )
        # REQ-L3-SEARCH-009: degrade gracefully -- a broken/mismatched
        # semantic pass must never take the fulltext/lexical results down.
        return []


def _custom_fields_select(spec: _TableSpec) -> str:
    """SQL expression for a hit's Artifact.custom_fields (or ``NULL``).

    Valid whenever the pass joins ``pl_artifact`` (``artifact_id_col`` set),
    which is now every searchable type: the ``pl_*`` entity tables
    (Requirement, ArchitectureElement, TestCase, StakeholderNeed) use an inner
    join and the ``as_*``/glossary tables use a LEFT JOIN onto their nullable
    FK, so a row without a backing Artifact yields ``NULL`` and falls back to
    ``{}`` in :func:`_rows_to_hits`.
    """
    return "a.custom_fields" if spec.artifact_id_col else "NULL"


_LEXICAL_MATCH_BY_RAW = {
    _SCORE_TITLE_EXACT: "title_exact",
    _SCORE_ID_EXACT: "id_exact",
    _SCORE_TITLE_PREFIX: "title_prefix",
    _SCORE_TITLE_SUBSTRING: "title_substring",
    _SCORE_ID_SUBSTRING: "id_substring",
}


def _rows_to_hits(
    rows: Any,
    entity_type: str,
    normalizer: Callable[[float], float],
    *,
    pass_name: str = "fulltext",
) -> list[SearchHit]:
    """Map ``(id, workspace_id, title, description, score[, custom_fields])``
    rows to hits.

    ``normalizer`` maps this pass's raw SQL score onto the DTO's [0, 1]
    relevance scale (issue #827). It must be monotone, since the rows arrive
    in the pass's own ``ORDER BY ... DESC`` order and normalization must not
    reorder them.
    """
    hits: list[SearchHit] = []
    for row in rows:
        if len(row) == 6:
            eid, ws_id, title, description, score, custom_fields = row
        else:
            eid, ws_id, title, description, score = row
            custom_fields = None
        raw_score = float(score)
        normalized = normalizer(raw_score)
        explain: dict[str, Any]
        if pass_name == "lexical":
            # Raw lexical tier is preserved; nearest known tier for label.
            match_kind = _LEXICAL_MATCH_BY_RAW.get(raw_score)
            if match_kind is None:
                # tolerate float formatting / unknown
                match_kind = min(
                    _LEXICAL_MATCH_BY_RAW,
                    key=lambda k: abs(k - raw_score),
                )
                match_kind = _LEXICAL_MATCH_BY_RAW[match_kind]
            explain = {
                "lexical": {
                    "score": normalized,
                    "raw_score": raw_score,
                    "match": match_kind,
                }
            }
        else:
            explain = {
                "fulltext": {
                    "score": normalized,
                    "ts_rank_raw": raw_score,
                }
            }
        hits.append(
            SearchHit(
                id=str(eid),
                artifact_type=entity_type,
                title=title or "",
                description=description or "",
                relevance_score=normalized,
                workspace_id=str(ws_id) if ws_id is not None else "",
                custom_fields=coerce_custom_fields(custom_fields),
                explain=explain,
            )
        )
    return hits


# ---------- T-A3-3: per-hit visibility for permission-scoped types ----------


def _as_uuid(value: Any) -> UUID | None:
    """Coerce *value* to a UUID, or ``None`` for an unparsable/empty one."""
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _local_uids_by_artifact(artifact_ids: set[UUID]) -> dict[UUID, str]:
    """Map ``pl_artifact.id`` -> local readable uid for the uid-carrying types.

    ``pl_artifact`` itself has no ``uid`` column — T-A3-3 verified this against
    the model and the live schema. The local identifier lives on the endpoint's
    entity table, so a synthetic TraceLink title resolves it here. Mirrors the
    uid-carrying models of ``application.reference_resolver_service`` (TestRun
    excluded: it is not a TraceLink endpoint of interest), one bounded ``IN``
    query per model instead of that service's full reference machinery.
    """
    from persistence.models import (
        Adr,
        ArchitectureElement,
        Issue,
        Requirement,
        Risk,
        StakeholderNeed,
        TestCase,
    )

    resolved: dict[UUID, str] = {}
    if not artifact_ids:
        # A TraceLink hit list can arrive here with no endpoints of interest
        # (and every caller filters by an id set that is empty when there are
        # no links). Seven ``IN ()`` queries would be pure overhead — review
        # finding F8. (The uid-carrying model list itself is kept local rather
        # than shared with ``application.reference_resolver_service``: importing
        # that service here would pull its whole reference machinery into the
        # search path, so the duplication stays.)
        return resolved
    for model in (
        Requirement,
        ArchitectureElement,
        TestCase,
        StakeholderNeed,
        Adr,
        Risk,
        Issue,
    ):
        resolved.update(
            model.objects.filter(artifact_id__in=artifact_ids)
            .exclude(uid__isnull=True)
            .exclude(uid="")
            .values_list("artifact_id", "uid")
        )
    return resolved


def _may_read_artifact(
    ctx: AuthContext | None,
    workspace_id: Any,
    artifact_id: Any,
    roles_cache: dict[str, tuple[str, ...]],
    decision_cache: dict[tuple[str, str | None], bool],
) -> bool:
    """Fail-closed READ check for one (workspace, artifact) pair (T-A3-3).

    Combines the three fences the REST TraceLink detail route already uses for
    cross-workspace metadata (QR-S20): the API key's workspace fence, the
    caller's roles *in that workspace* (RBAC), and the item-level rule layer
    (:class:`EffectivePermissionService`). Roles are resolved per workspace
    rather than taken from ``ctx.active_roles`` because ``active_roles`` is the
    caller's roles in the *current* workspace — using it for a foreign target
    workspace would let a role in one workspace authorize metadata of another.
    """
    from application.effective_permission_service import EffectivePermissionService
    from auth_tenancy.resource_scope import workspace_fence_denial
    from auth_tenancy.services.authorization import AuthorizationService

    if ctx is None:
        return False
    ws_uuid = _as_uuid(workspace_id)
    if ws_uuid is None:
        return False
    artifact_uuid = _as_uuid(artifact_id) if artifact_id is not None else None
    cache_key = (str(ws_uuid), str(artifact_uuid) if artifact_uuid else None)
    if cache_key in decision_cache:
        return decision_cache[cache_key]

    allowed = False
    try:
        fence = getattr(ctx, "api_key_workspace_ids", ())
        if workspace_fence_denial(fence, ws_uuid) is not None:
            decision_cache[cache_key] = False
            return False

        ws_key = str(ws_uuid)
        if ws_key not in roles_cache:
            roles_cache[ws_key] = AuthorizationService().active_roles_for(
                user_id=ctx.user_id, workspace_id=ws_uuid
            )
        decision = EffectivePermissionService().resolve_effective_permission(
            active_roles=roles_cache[ws_key],
            user_id=ctx.user_id,
            workspace_id=ws_uuid,
            artifact_id=artifact_uuid,
            level="read",
        )
        allowed = decision.is_allowed
    except Exception:  # noqa: BLE001 — hide the hit rather than leak it
        logger.debug(
            "SearchService: visibility lookup failed workspace=%s artifact=%s",
            workspace_id,
            artifact_id,
            exc_info=True,
        )
        allowed = False

    decision_cache[cache_key] = allowed
    return allowed


def _prepopulate_decision_cache(
    pairs: list[tuple[Any, Any]],
    ctx: AuthContext | None,
    roles_cache: dict[str, tuple[str, ...]],
    decision_cache: dict[tuple[str, str | None], bool],
) -> None:
    """Precompute READ decisions for many (workspace, artifact) pairs in bulk.

    PERF-006. Without this, every hit pays its own item-permission lookup (up
    to two queries) through :func:`_may_read_artifact`. Here all pairs are
    resolved with ONE item-level query per workspace via
    :meth:`EffectivePermissionService.resolve_effective_permissions_batch`, so
    the query count tracks the number of distinct workspaces, not hits.

    Workspaces outside the API key's fence are denied directly, exactly as the
    per-hit check would, and roles are resolved once per workspace into the
    shared ``roles_cache``. Any failure is swallowed: the signature-unchanged
    :func:`_may_read_artifact` fallback then decides every still-uncached pair
    fail-closed, so a batching problem can never widen visibility.
    """
    if ctx is None or not pairs:
        return

    from application.effective_permission_service import EffectivePermissionService
    from auth_tenancy.resource_scope import workspace_fence_denial
    from auth_tenancy.services.authorization import AuthorizationService

    try:
        fence = getattr(ctx, "api_key_workspace_ids", ())
        by_workspace: dict[UUID, list[UUID]] = {}
        for workspace_id, artifact_id in pairs:
            ws_uuid = _as_uuid(workspace_id)
            artifact_uuid = _as_uuid(artifact_id) if artifact_id is not None else None
            if ws_uuid is None or artifact_uuid is None:
                continue  # let the per-hit fallback resolve unparseable ids
            if workspace_fence_denial(fence, ws_uuid) is not None:
                decision_cache[(str(ws_uuid), str(artifact_uuid))] = False
                continue
            by_workspace.setdefault(ws_uuid, []).append(artifact_uuid)

        for ws_uuid, artifact_ids in by_workspace.items():
            ws_key = str(ws_uuid)
            if ws_key not in roles_cache:
                roles_cache[ws_key] = AuthorizationService().active_roles_for(
                    user_id=ctx.user_id, workspace_id=ws_uuid
                )
            effective = EffectivePermissionService().resolve_effective_permissions_batch(
                active_roles=roles_cache[ws_key],
                user_id=ctx.user_id,
                workspace_id=ws_uuid,
                artifact_ids=artifact_ids,
                level="read",
            )
            for artifact_id, decision in effective.items():
                decision_cache[(ws_key, str(artifact_id))] = decision.is_allowed
    except Exception:  # noqa: BLE001 — fall back to the fail-closed per-hit path
        logger.debug(
            "SearchService: batched visibility lookup failed; "
            "falling back to per-hit checks",
            exc_info=True,
        )


def _filter_icd_hits(hits: list[SearchHit], ctx: AuthContext | None) -> list[SearchHit]:
    """Drop ICD hits the caller may not READ.

    Also drops a row with no backing Artifact at all (review finding S2): the
    FK is ``SET_NULL``, so removing the shadow Artifact leaves a row that has
    nothing the item-permission check could be evaluated against. Such a row
    used to bypass the check and stay searchable forever; with no provable READ
    it is fail-closed like every other unprovable case.

    The lifecycle filter is **not** applied here: Icd is workflow-tracked, so
    the single shared filter :func:`_filter_outdated_hits` sets ``outdated`` and
    (by default) drops outdated rows — one filter decision for every type
    (P6 / D13).
    """
    from icd.models import Icd

    by_id = {
        row.id: row
        for row in Icd.objects.filter(id__in=[_as_uuid(hit.id) for hit in hits])
    }

    roles_cache: dict[str, tuple[str, ...]] = {}
    decision_cache: dict[tuple[str, str | None], bool] = {}
    # PERF-006: resolve every candidate artifact in one batched lookup before
    # the loop, so the permission query count does not scale with hit count.
    _prepopulate_decision_cache(
        [
            (row.workspace_id, row.artifact_id)
            for row in by_id.values()
            if row.artifact_id is not None
        ],
        ctx,
        roles_cache,
        decision_cache,
    )
    kept: list[SearchHit] = []
    for hit in hits:
        row = by_id.get(_as_uuid(hit.id))
        if row is None:  # deleted between the SQL pass and this lookup
            continue
        if row.artifact_id is None:
            continue
        if _may_read_artifact(
            ctx, row.workspace_id, row.artifact_id, roles_cache, decision_cache
        ):
            kept.append(hit)
    return kept


def _filter_tracelink_hits(
    hits: list[SearchHit], ctx: AuthContext | None
) -> list[SearchHit]:
    """Drop unreadable TraceLink hits, compose their title and annotate lifecycle.

    A link is kept only when its **source** artifact is readable (that is the
    link's own workspace). The **target** uid is shown only when the target
    workspace is readable too; otherwise the synthetic title carries ``'—'``, so
    cross-workspace metadata never leaks (QR-S20, T-A3-3).

    Lifecycle is annotated, not filtered, here. The shared filter
    (:func:`_filter_outdated_hits`) owns the only drop decision; this
    path is the one place that knows whether the target endpoint is readable, so
    it is the one place that can compute the hit's ``outdated`` flag:

    * the source's lifecycle is always folded in (it is the link's own
      workspace and always enforceable);
    * the target's only when the caller may actually read the target (review
      finding S1). Enforcing the target's unconditionally made a readable link
      vanish because of a state the caller cannot see anyway — and made that
      vanishing a 1-bit oracle over another workspace's lifecycle.

    An unreadable **source** still drops the hit: that is a permission
    decision, not a lifecycle one.
    """
    from persistence.models import Artifact, LifecycleStatus, TraceLink

    links = {
        row.id: row
        for row in TraceLink.objects.filter(
            id__in=[_as_uuid(hit.id) for hit in hits]
        ).select_related("source", "target")
    }
    endpoint_ids = {
        endpoint_id
        for link in links.values()
        for endpoint_id in (link.source_id, link.target_id)
    }
    statuses = dict(
        Artifact.objects.filter(id__in=endpoint_ids).values_list(
            "id", "lifecycle_status"
        )
    )
    uids = _local_uids_by_artifact(endpoint_ids)

    roles_cache: dict[str, tuple[str, ...]] = {}
    decision_cache: dict[tuple[str, str | None], bool] = {}
    # PERF-006: one batched lookup for every source/target endpoint. Endpoints
    # with a dangling FK are skipped here and left to the fail-closed per-hit
    # fallback (the original loop never touched outdated endpoints either).
    pairs: list[tuple[Any, Any]] = []
    for link in links.values():
        try:
            pairs.append((link.source.workspace_id, link.source_id))
            pairs.append((link.target.workspace_id, link.target_id))
        except Exception:  # noqa: BLE001 — dangling endpoint, let fallback deny
            continue
    _prepopulate_decision_cache(pairs, ctx, roles_cache, decision_cache)
    kept: list[SearchHit] = []
    for hit in hits:
        link = links.get(_as_uuid(hit.id))
        if link is None:  # deleted between the SQL pass and this lookup
            continue

        source = link.source
        target = link.target
        if not _may_read_artifact(
            ctx, source.workspace_id, source.id, roles_cache, decision_cache
        ):
            continue
        show_target = _may_read_artifact(
            ctx, target.workspace_id, target.id, roles_cache, decision_cache
        )

        source_outdated = statuses.get(link.source_id) == LifecycleStatus.OUTDATED
        target_outdated = show_target and (
            statuses.get(link.target_id) == LifecycleStatus.OUTDATED
        )
        outdated = source_outdated or target_outdated

        source_label = uids.get(source.id) or str(source.id)
        target_label = (uids.get(target.id) or str(target.id)) if show_target else "—"
        # The synthetic title is composed even when the shared filter will drop
        # the hit afterwards — the hit stays a truthful SearchHit either way.
        kept.append(
            dataclass_replace(
                hit,
                title=f"{link.link_type}: {source_label} → {target_label}",
                outdated=outdated,
                status=("outdated" if outdated else ""),
            )
        )
    return kept


def _apply_row_visibility(
    entity_type: str,
    hits: list[SearchHit],
    ctx: AuthContext | None,
    tenant_id: Any = None,
) -> list[SearchHit]:
    """Apply the per-hit item-level READ rules to a type's hits.

    Every type is gated (issue #2518 H-246): before, only the two
    ``_TableSpec.permission_scoped`` types were, so a user denied an artifact
    through an item-level rule still saw it in a full-text/lexical hit of any
    other type. ``TraceLink`` and ``Icd`` keep their specialised paths (they
    resolve their backing artifacts differently); every remaining type is
    handled by :func:`_filter_artifact_hits`.

    ``ctx`` is forwarded from :meth:`SearchService.search`; when it is
    missing there is no caller identity to prove a READ with, so every hit is
    dropped (fail closed).
    """
    if not hits:
        return hits
    spec = _TABLE_SPECS.get(entity_type)
    if spec is None:
        return hits
    if entity_type == "TraceLink":
        return _filter_tracelink_hits(hits, ctx)
    if entity_type == "Icd":
        return _filter_icd_hits(hits, ctx)
    if ctx is None:
        logger.warning(
            "SearchService: no caller context for entity_type=%s; "
            "dropping %d hit(s) (fail-closed)",
            entity_type,
            len(hits),
        )
        return []
    return _filter_artifact_hits(entity_type, spec, hits, ctx, tenant_id)


def _backing_artifact_ids(
    spec: _TableSpec, hit_ids: list[str], tenant_id: Any
) -> dict[str, UUID | None]:
    """Map hit entity id -> backing Artifact id for one type, in ONE query.

    Mirrors :meth:`traceability.vcrm_report_generator.VCRMReportGenerator.
    _fetch_requirement_artifact_ids`: the ids are deduplicated, bound to
    ``ANY(%s)`` as real ``UUID`` objects (PostgreSQL cannot compare a
    ``uuid`` column against a ``text[]``) and the tenant filter is explicit in
    addition to RLS. Rows whose nullable Artifact FK is ``NULL`` map to
    ``None`` (the caller decides what that means); a type without an artifact
    column maps to ``{}``.
    """
    from django.db import connection

    if spec.artifact_id_col is None or not hit_ids:
        return {}
    unique_ids = list(dict.fromkeys(str(hit_id) for hit_id in hit_ids))
    parsed = [u for u in (_as_uuid(i) for i in unique_ids) if u is not None]
    if not parsed:
        return {}
    sql = (
        f"SELECT e.id, {spec.artifact_id_col} FROM {spec.table} e "
        f"{spec.join_sql} WHERE e.id = ANY(%s) AND e.tenant_id = %s"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, [parsed, str(tenant_id)])
        return {str(row[0]): row[1] for row in cursor.fetchall()}


def _filter_artifact_hits(
    entity_type: str,
    spec: _TableSpec,
    hits: list[SearchHit],
    ctx: AuthContext,
    tenant_id: Any,
) -> list[SearchHit]:
    """Drop hits the item-level rule layer explicitly denies (H-246).

    ``_apply_row_visibility`` used to run the item-level rules only for Icd and
    TraceLink. This applies them to every other type too: one lookup resolves
    the backing Artifact of all hits (:func:`_backing_artifact_ids`), then
    :class:`~auth_tenancy.services.item_permission.ItemPermissionService`
    decides per artifact -- batched per workspace (PERF-006), exactly like the
    Icd path. Only an **explicit** rule that does not grant READ hides a hit
    (``has_explicit_rule and not is_allowed``): the closed-world default of the
    item layer is "no opinion", and the workspace RBAC that already scoped the
    hits stays the other layer's job (issue #2518 H-245 covers the tenant-wide
    default). A ``none`` rule -- artifact-scoped or workspace-wide -- always
    hides.

    Two edge cases are deliberate:

    * a hit with **no row** behind it is kept -- nothing exists that a
      permission rule could protect (production hits always come from a row,
      see the passes above);
    * a row whose Artifact FK is ``NULL`` is checked against the workspace-wide
      rule only (``artifact_id=None``), because there is no item to scope it
      to.

    A failing lookup or an unresolvable decision drops the affected hits: no
    provable READ means no hit.
    """
    try:
        artifact_by_id = _backing_artifact_ids(
            spec, [hit.id for hit in hits], tenant_id
        )
    except Exception:  # noqa: BLE001 — fail closed, see docstring
        logger.exception(
            "SearchService: backing-artifact lookup failed entity_type=%s; "
            "dropping %d hit(s) (fail-closed)",
            entity_type,
            len(hits),
        )
        return []

    from auth_tenancy.services.item_permission import ItemPermissionService

    item_permissions = ItemPermissionService()
    decisions: dict[tuple[str, str | None], Any] = {}
    try:
        by_workspace: dict[UUID, list[UUID]] = {}
        for hit in hits:
            if hit.id not in artifact_by_id:
                continue
            ws_uuid = _as_uuid(hit.workspace_id)
            if ws_uuid is None:
                continue
            artifact_uuid = _as_uuid(artifact_by_id[hit.id])
            if artifact_uuid is None:
                # NULL Artifact FK: only the workspace-wide rule can apply.
                key = (str(ws_uuid), None)
                if key not in decisions:
                    decisions[key] = item_permissions.check_permission(
                        user_id=ctx.user_id,
                        workspace_id=ws_uuid,
                        artifact_id=None,
                    )
            else:
                by_workspace.setdefault(ws_uuid, []).append(artifact_uuid)
        for ws_uuid, artifact_ids in by_workspace.items():
            for artifact_id, decision in (
                item_permissions.check_permissions_batch(
                    user_id=ctx.user_id,
                    workspace_id=ws_uuid,
                    artifact_ids=artifact_ids,
                ).items()
            ):
                decisions[(str(ws_uuid), str(artifact_id))] = decision
    except Exception:  # noqa: BLE001 — fail closed, see docstring
        logger.exception(
            "SearchService: item-level visibility lookup failed entity_type=%s; "
            "dropping %d hit(s) (fail-closed)",
            entity_type,
            len(hits),
        )
        return []

    kept: list[SearchHit] = []
    for hit in hits:
        if hit.id not in artifact_by_id:
            kept.append(hit)
            continue
        ws_uuid = _as_uuid(hit.workspace_id)
        if ws_uuid is None:
            continue  # fail closed: no workspace to prove READ against
        artifact_uuid = _as_uuid(artifact_by_id[hit.id])
        decision = decisions.get(
            (str(ws_uuid), str(artifact_uuid) if artifact_uuid else None)
        )
        if decision is None:
            continue  # fail closed: nothing was resolved for this hit
        if decision.has_explicit_rule and not decision.is_allowed:
            continue
        kept.append(hit)
    return kept


#: Chunk size for the ``id__in`` lookups below. PostgreSQL's bind-parameter
#: ceiling is 65535; 1000 keeps every statement far below it and bounds the
#: statement size for a result set assembled from several search legs (F2).
_LIFECYCLE_CHUNK_SIZE = 1000


def _chunked(values: list[str]) -> list[list[str]]:
    """Split an id list into chunks below the bind-parameter ceiling (F2)."""
    return [
        values[start : start + _LIFECYCLE_CHUNK_SIZE]
        for start in range(0, len(values), _LIFECYCLE_CHUNK_SIZE)
    ]


def _filter_outdated_hits(
    hits: list[SearchHit],
    *,
    include_outdated: bool,
    tenant_id: Any,
) -> list[SearchHit]:
    """Set each hit's ``outdated`` flag and drop outdated hits by default.

    P6 / D13: the **single** lifecycle filter of ``artifact.search`` — applied
    once, after all search legs are merged and *before* ranking,
    ``total_count`` and pagination. Type-specific paths never drop outdated
    rows themselves; only this step decides. ``outdated`` is the filter axis;
    ``status`` is only the display projection (see
    :func:`_annotate_hit_status`), so a display-field failure cannot change
    which rows are visible.

    The flag is resolved from :func:`workflow.state_reader.outdated_ids`
    (entity ids — exactly what hits carry), intersected with the hit ids in
    chunks of :data:`_LIFECYCLE_CHUNK_SIZE`, so no ``__in`` grows unbounded
    (F2). ``TraceLink`` is skipped: :func:`_filter_tracelink_hits` already
    computed its flag, because only that path knows whether the target
    endpoint is readable.

    **Fail closed (F1).** If the outdated lookup for a type raises, every hit
    of that type is dropped and a WARNING is logged — the previous behaviour
    left them annotated as visible, which leaked possibly-outdated rows (and
    inverted Icd's earlier fail-closed drop).

    Known limitation (F4, narrowed 2026-11-27): the per-type semantic leg
    (``query_similar``) and the degraded pgvector-fallback hydration now carry
    ``include_outdated`` into :func:`application.vector_port.hydrate_vector_hits`,
    so an outdated hit of an **embeddable** type is restored when
    ``include_outdated=True``. The cross-type leg (``query_entities``) still
    drops outdated rows unconditionally; a non-embeddable type whose ONLY match
    is that semantic leg therefore stays absent. Keyword/lexical hits are
    restored everywhere. On pgvector all three legs feed this filter.
    """
    if not hits:
        return hits

    from workflow import state_reader

    ids_by_type: dict[str, list[str]] = {}
    for hit in hits:
        if hit.artifact_type == "TraceLink":
            continue
        ids_by_type.setdefault(hit.artifact_type, []).append(hit.id)

    outdated_by_type: dict[str, set[str]] = {}
    failed_types: set[str] = set()
    for entity_type, item_ids in ids_by_type.items():
        try:
            outdated_ids: set[str] = set()
            for chunk in _chunked(item_ids):
                outdated_ids.update(
                    str(item_id)
                    for item_id in state_reader.outdated_ids(
                        entity_type, tenant_id=tenant_id
                    ).filter(id__in=chunk)
                )
            outdated_by_type[entity_type] = outdated_ids
        except Exception:  # noqa: BLE001 — fail closed, see docstring
            failed_types.add(entity_type)
            logger.warning(
                "SearchService: outdated lookup failed entity_type=%s; "
                "dropping %d hit(s) (fail-closed)",
                entity_type,
                sum(1 for hit in hits if hit.artifact_type == entity_type),
                exc_info=True,
            )

    filtered: list[SearchHit] = []
    for hit in hits:
        if hit.artifact_type in failed_types:
            continue
        if hit.artifact_type == "TraceLink":
            outdated = hit.outdated
        else:
            outdated = hit.id in outdated_by_type.get(hit.artifact_type, set())
        if outdated and not include_outdated:
            continue
        filtered.append(dataclass_replace(hit, outdated=outdated))
    return filtered


def _annotate_hit_status(
    page_hits: list[SearchHit],
    *,
    tenant_id: Any,
) -> list[SearchHit]:
    """Set the display-only workflow ``status`` of the final page hits.

    Runs *after* pagination (at most ``limit`` ≤ 100 hits), so the status
    projection never scales with the corpus (F2) and cannot influence which
    rows are visible (that decision was made by
    :func:`_filter_outdated_hits`, F1). Resolution reuses
    :func:`workflow.state_reader.current_states` — the repository's single
    status projection — with :func:`state_reader.initial_state` as the fallback
    for items without a ``WorkflowItemState`` row; ids are batched in chunks of
    :data:`_LIFECYCLE_CHUNK_SIZE`.

    An existing non-empty ``status`` is preserved (``TraceLink``'s
    ``"outdated"``), and types without a workflow state keep ``""``.

    Failure policy (F1): a failing status lookup logs a WARNING and leaves that
    type's hits with ``status=""`` — the hits stay, because filtering already
    happened.
    """
    if not page_hits:
        return page_hits

    from workflow import state_reader
    from workflow.item_types import KNOWN_WORKFLOW_ITEM_TYPES

    ids_by_type: dict[str, list[str]] = {}
    for hit in page_hits:
        if hit.status or hit.artifact_type == "TraceLink":
            continue
        if hit.artifact_type not in KNOWN_WORKFLOW_ITEM_TYPES:
            continue
        ids_by_type.setdefault(hit.artifact_type, []).append(hit.id)

    statuses_by_type: dict[str, dict[str, str]] = {}
    for entity_type, item_ids in ids_by_type.items():
        try:
            fallback = state_reader.initial_state(entity_type)
            resolved: dict[str, str] = {}
            for chunk in _chunked(item_ids):
                states = state_reader.current_states(
                    entity_type, chunk, tenant_id=tenant_id
                )
                resolved.update(
                    {str(item_id): str(state) for item_id, state in states.items()}
                )
            statuses_by_type[entity_type] = {
                str(item_id): resolved.get(str(item_id), fallback)
                for item_id in item_ids
            }
        except Exception:  # noqa: BLE001 — display field only, see docstring
            logger.warning(
                "SearchService: status lookup failed entity_type=%s; "
                "leaving status empty",
                entity_type,
                exc_info=True,
            )

    annotated: list[SearchHit] = []
    for hit in page_hits:
        statuses = statuses_by_type.get(hit.artifact_type)
        status = hit.status or (
            statuses.get(hit.id, "") if statuses is not None else ""
        )
        # Keep ``outdated == (status == "outdated")`` even when the status
        # lookup degraded: an outdated hit must not report an empty status.
        # Visibility is unaffected — filtering already ran.
        if not status and hit.outdated:
            status = "outdated"
        annotated.append(dataclass_replace(hit, status=status))
    return annotated


def _parse_iso_datetime(value: Any) -> Any:
    """Parse ISO datetime string to aware datetime; returns None on failure."""
    if value is None or value == "":
        return None
    if hasattr(value, "tzinfo"):
        return value
    from django.utils.dateparse import parse_datetime

    if isinstance(value, str):
        parsed = parse_datetime(value.strip())
        if parsed is None:
            # allow date-only
            from django.utils.dateparse import parse_date

            d = parse_date(value.strip())
            if d is None:
                raise ValidationError(f"Invalid datetime filter value: {value!r}")
            from datetime import datetime, time, timezone as dt_timezone

            parsed = datetime.combine(d, time.min, tzinfo=dt_timezone.utc)
        if parsed.tzinfo is None:
            from django.utils import timezone as dj_tz

            parsed = dj_tz.make_aware(parsed)
        return parsed
    raise ValidationError(f"Invalid datetime filter value: {value!r}")


def _normalize_filter_values(value: Any, *, name: str) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        items = [v.strip() for v in value.split(",") if v.strip()]
        return items or None
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
        return items or None
    raise ValidationError(f"{name} must be a string or list of strings.")


def _search_meta_query(
    spec: _TableSpec, ids: list[str], *, tenant_id: Any = None
) -> tuple[str, list[Any]]:
    """Build metadata query for candidate hits of one type.

    Includes a tenant filter when *tenant_id* is provided (all searchable
    entity tables are tenant-scoped). The filter is parameterized.
    """
    # artifact join gives owner/reporter when available; fallback to NULL.
    join = spec.join_sql
    owner_col = "a.owner_id" if spec.artifact_id_col else "NULL::uuid"
    reporter_col = "a.reporter_id" if spec.artifact_id_col else "NULL::uuid"
    artifact_col = spec.artifact_id_col or "NULL::uuid"
    # modified_at may not exist on every table; use created_at fallback via COALESCE in SQL where safe.
    # Some tables have modified_at (AuditableModel) others updated_at; easiest use created_at and also try modified_at.
    mod_col = "e.modified_at"
    where = ["e.id = ANY(%s)"]
    params: list[Any] = [ids]
    if tenant_id is not None:
        # All _TABLE_SPECS tables are TenantScopedModel tables carrying tenant_id.
        where.append("e.tenant_id = %s")
        params.append(str(tenant_id))
    sql = f"""
        SELECT e.id, e.created_at, {mod_col} AS modified_at,
               {owner_col} AS owner_id, {reporter_col} AS reporter_id,
               {artifact_col} AS artifact_id
        FROM {spec.table} e
        {join}
        WHERE {" AND ".join(where)}
    """
    return sql, params


def _enrich_hit_metadata(hits: list[SearchHit], *, tenant_id: Any) -> None:
    """Populate hit.meta for filtering/facets (best-effort, fail-safe).

    Each raw-SQL probe runs inside its own savepoint so a failed probe rolls
    back only that probe, never the outer request transaction (#2739 F3).
    """
    from django.db import connection

    if not hits:
        return
    ids_by_type: dict[str, list[str]] = {}
    for hit in hits:
        ids_by_type.setdefault(hit.artifact_type, []).append(hit.id)
    # Collect all artifact ids for link presence check.
    artifact_ids: set[str] = set()
    for entity_type, item_ids in ids_by_type.items():
        spec = _TABLE_SPECS.get(entity_type)
        if spec is None:
            continue
        unique = list(dict.fromkeys(str(i) for i in item_ids))
        parsed = [u for u in (_as_uuid(i) for i in unique) if u is not None]
        if not parsed:
            continue
        sql, params = _search_meta_query(spec, parsed, tenant_id=tenant_id)
        rows = None
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(sql, params)
                    rows = cursor.fetchall()
        except Exception:
            # modified_at may be missing for some tables; retry with created_at.
            try:
                join = spec.join_sql
                owner_col = "a.owner_id" if spec.artifact_id_col else "NULL::uuid"
                reporter_col = "a.reporter_id" if spec.artifact_id_col else "NULL::uuid"
                artifact_col = spec.artifact_id_col or "NULL::uuid"
                where = ["e.id = ANY(%s)"]
                params2: list[Any] = [parsed]
                if tenant_id is not None:
                    where.append("e.tenant_id = %s")
                    params2.append(str(tenant_id))
                sql2 = f"""
                    SELECT e.id, e.created_at, e.created_at AS modified_at,
                           {owner_col} AS owner_id, {reporter_col} AS reporter_id,
                           {artifact_col} AS artifact_id
                    FROM {spec.table} e
                    {join}
                    WHERE {" AND ".join(where)}
                """
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(sql2, params2)
                        rows = cursor.fetchall()
            except Exception:
                logger.debug("SearchService: metadata lookup failed for %s", entity_type, exc_info=True)
                continue
        by_id = {str(r[0]): r for r in (rows or [])}
        for hit in hits:
            if hit.artifact_type != entity_type:
                continue
            row = by_id.get(str(hit.id))
            if not row:
                continue
            created_at, modified_at, owner_id, reporter_id, artifact_id = row[1:6]
            meta = hit.meta
            meta["created_at"] = created_at.isoformat() if hasattr(created_at, "isoformat") else (str(created_at) if created_at else None)
            meta["modified_at"] = modified_at.isoformat() if hasattr(modified_at, "isoformat") else (str(modified_at) if modified_at else meta.get("created_at"))
            meta["owner_id"] = str(owner_id) if owner_id else None
            meta["reporter_id"] = str(reporter_id) if reporter_id else None
            meta["artifact_id"] = str(artifact_id) if artifact_id else None
            if artifact_id:
                artifact_ids.add(str(artifact_id))
            # for TraceLink, the entity itself is a link; count as has_links=True.
            if entity_type == "TraceLink":
                meta["has_links"] = True

    # Link presence for non-TraceLink hits: one query against pl_tracelink.
    if artifact_ids:
        linked: set[str] | None
        try:
            from django.db import connection

            parsed = [u for u in (_as_uuid(i) for i in artifact_ids) if u is not None]
            if parsed:
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            SELECT DISTINCT endpoint_id FROM (
                                SELECT source_id AS endpoint_id FROM pl_tracelink
                                WHERE tenant_id = %s AND source_id = ANY(%s)
                                UNION
                                SELECT target_id AS endpoint_id FROM pl_tracelink
                                WHERE tenant_id = %s AND target_id = ANY(%s)
                            ) q
                            """,
                            [str(tenant_id), parsed, str(tenant_id), parsed],
                        )
                        linked = {str(r[0]) for r in cursor.fetchall()}
            else:
                linked = set()
        except Exception:
            logger.debug("SearchService: link-presence lookup failed", exc_info=True)
            linked = None
    else:
        linked = set()

    for hit in hits:
        if hit.artifact_type == "TraceLink":
            hit.meta.setdefault("has_links", True)
            continue
        if linked is None:
            # unknown -> don't claim false
            hit.meta.setdefault("has_links", None)
        else:
            aid = hit.meta.get("artifact_id")
            hit.meta["has_links"] = bool(aid and aid in linked)


def _apply_search_filters(
    hits: list[SearchHit],
    *,
    status_filter: list[str] | None = None,
    owner_id: str | None = None,
    created_after: Any = None,
    created_before: Any = None,
    modified_after: Any = None,
    modified_before: Any = None,
    has_links: bool | None = None,
) -> list[SearchHit]:
    """Apply additive hard filters (#2741)."""
    if not any([status_filter, owner_id, created_after, created_before, modified_after, modified_before, has_links is not None]):
        return hits
    status_set = {s.strip().lower() for s in (status_filter or []) if s and s.strip()} or None
    owner_norm = str(owner_id).strip() if owner_id else None
    created_after_dt = _parse_iso_datetime(created_after)
    created_before_dt = _parse_iso_datetime(created_before)
    modified_after_dt = _parse_iso_datetime(modified_after)
    modified_before_dt = _parse_iso_datetime(modified_before)

    out: list[SearchHit] = []
    for hit in hits:
        if status_set is not None:
            hit_status = (hit.status or "").strip().lower()
            if hit_status not in status_set:
                continue
        if owner_norm is not None:
            owner_ids = {v for v in [hit.meta.get("owner_id"), hit.meta.get("reporter_id")] if v}
            if owner_norm not in owner_ids:
                continue
        if created_after_dt or created_before_dt:
            created = _parse_iso_datetime(hit.meta.get("created_at")) if hit.meta.get("created_at") else None
            if created_after_dt and (created is None or created < created_after_dt):
                continue
            if created_before_dt and (created is None or created > created_before_dt):
                continue
        if modified_after_dt or modified_before_dt:
            modified = _parse_iso_datetime(hit.meta.get("modified_at")) if hit.meta.get("modified_at") else None
            if modified_after_dt and (modified is None or modified < modified_after_dt):
                continue
            if modified_before_dt and (modified is None or modified > modified_before_dt):
                continue
        if has_links is not None:
            val = hit.meta.get("has_links")
            # only explicit bool matches; unknown (None/missing) never matches
            if not isinstance(val, bool) or val is not bool(has_links):
                continue
        out.append(hit)
    return out


def _compute_facets(hits: list[SearchHit]) -> dict[str, Any]:
    """Facet counts for the filtered eligible set (#2741)."""
    by_type: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_owner: dict[str, int] = {}
    by_link_presence = {"with_links": 0, "without_links": 0, "unknown": 0}
    by_modified_month: dict[str, int] = {}

    for hit in hits:
        by_type[hit.artifact_type] = by_type.get(hit.artifact_type, 0) + 1
        status = (hit.status or "unknown").strip() or "unknown"
        by_status[status] = by_status.get(status, 0) + 1
        owner = hit.meta.get("owner_id") or "unassigned"
        by_owner[str(owner)] = by_owner.get(str(owner), 0) + 1
        has_links = hit.meta.get("has_links")
        if has_links is True:
            by_link_presence["with_links"] += 1
        elif has_links is False:
            by_link_presence["without_links"] += 1
        else:
            by_link_presence["unknown"] += 1
        modified = hit.meta.get("modified_at") or hit.meta.get("created_at")
        if isinstance(modified, str) and len(modified) >= 7:
            bucket = modified[:7]  # YYYY-MM
            by_modified_month[bucket] = by_modified_month.get(bucket, 0) + 1

    def _sorted_items(d: dict[str, int]) -> list[dict[str, Any]]:
        return [
            {"value": k, "count": v}
            for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    return {
        "artifact_type": _sorted_items(by_type),
        "status": _sorted_items(by_status),
        "owner_id": _sorted_items(by_owner),
        "has_links": by_link_presence,
        "modified_month": _sorted_items(by_modified_month),
        "total": len(hits),
    }


def _finalize_hits(
    hits: list[SearchHit],
    *,
    page: int,
    limit: int,
    min_score: float,
    explicit_floor: bool,
    include_outdated: bool,
    tenant_id: Any,
    status_filter: list[str] | None = None,
    owner_id: str | None = None,
    created_after: Any = None,
    created_before: Any = None,
    modified_after: Any = None,
    modified_before: Any = None,
    has_links: bool | None = None,
) -> tuple[list[SearchHit], int, dict[str, Any]]:
    """Filter, rank, floor, paginate and annotate merged search hits.

    Order (#2739/#2741): lifecycle filter -> metadata enrichment/status
    annotation for candidates -> hard filters -> sort -> relevance floor ->
    facets (on post-floor eligible set) -> total_count/pagination.
    Facets therefore match the filtered+reliable result scope.
    """
    hits = _filter_outdated_hits(
        hits, include_outdated=include_outdated, tenant_id=tenant_id
    )

    # Enrich metadata and status for all remaining candidates (bounded by
    # per-type SQL caps) so status/owner/time/link filters and facets are
    # consistent. Status was previously page-only; this is a small extra cost
    # but keeps filter/facet semantics correct.
    _enrich_hit_metadata(hits, tenant_id=tenant_id)
    hits = _annotate_hit_status(hits, tenant_id=tenant_id)
    hits = _apply_search_filters(
        hits,
        status_filter=status_filter,
        owner_id=owner_id,
        created_after=created_after,
        created_before=created_before,
        modified_after=modified_after,
        modified_before=modified_before,
        has_links=has_links,
    )

    def _ordering_key(hit: SearchHit) -> float:
        if hit.fusion_score is not None:
            return hit.fusion_score
        return hit.relevance_score

    hits.sort(key=lambda h: (-_ordering_key(h), not h.pinned, h.title, h.id))

    if min_score > 0.0:
        hits = [
            hit
            for hit in hits
            if _passes_relevance_floor(hit, min_score, explicit=explicit_floor)
        ]

    facets = _compute_facets(hits)
    total_count = len(hits)

    offset = (page - 1) * limit
    page_hits = hits[offset : offset + limit]
    return page_hits, total_count, facets


def _run_fulltext_query(
    entity_type: str,
    spec: _TableSpec,
    tsquery_str: str,
    tenant_id: Any,
    workspace_id: UUID | None,
) -> list[SearchHit]:
    """tsvector/ts_rank pass for one entity type (REQ-L3-SEARCH-001/003)."""
    from django.db import connection

    tsv = (
        f"to_tsvector('german', COALESCE({spec.title_col}, '') || ' ' "
        f"|| {spec.description_col}"
    )
    if spec.extra_fulltext_col:
        tsv += f" || ' ' || COALESCE({spec.extra_fulltext_col}, '')"
    tsv += ")"

    where_parts = ["e.tenant_id = %s", f"{tsv} @@ to_tsquery('german', %s)"]
    params: list[Any] = [str(tenant_id), tsquery_str]
    if workspace_id is not None:
        where_parts.append(f"{spec.workspace_col} = %s")
        params.append(str(workspace_id))

    # Review finding F3: this pass used to be uncapped, and for the two
    # ``permission_scoped`` types every returned row costs its own visibility
    # query afterwards (see :func:`_apply_row_visibility`) — a generic term such
    # as "references" therefore drove an unbounded number of queries against
    # ``pl_tracelink``. Bound exactly those two to the row cap the lexical pass
    # already applies; the ``ORDER BY`` stays first, so the cap drops the
    # worst-ranked rows rather than an arbitrary slice.
    #
    # BE-02: the remaining types used to be uncapped on the argument that any
    # LIMIT would change their result set. They are now capped too, at the
    # deliberately generous :data:`_MAX_FULLTEXT_ROWS_PER_TYPE`: the previous
    # behaviour transferred and materialised every match of a generic term
    # regardless of the requested page size. ``ORDER BY`` runs before the
    # ``LIMIT``, so the ranking (and therefore every realistic page) is
    # unchanged; the documented residual is that a very broad match set larger
    # than the cap is truncated at its worst-ranked tail.
    #
    # ``e.id`` makes the ORDER BY total: ``ts_rank`` and ``created_at`` both
    # tie easily, and on a capped pass a tie at the LIMIT boundary would
    # otherwise decide arbitrarily which of two equal rows survives. It is
    # applied for every type, not just the capped ones — between rows that were
    # previously tied it is a pure tiebreak, so it changes no ranking, only
    # removes the non-determinism.
    limit_clause = (
        f"\n        LIMIT {_MAX_LEXICAL_ROWS_PER_TYPE}"
        if spec.permission_scoped
        else f"\n        LIMIT {_MAX_FULLTEXT_ROWS_PER_TYPE}"
    )

    sql = f"""
        SELECT
            e.id,
            {spec.workspace_col},
            COALESCE({spec.title_col}, '') AS title,
            {spec.description_col} AS description,
            ts_rank({tsv}, to_tsquery('german', %s)) AS relevance_score,
            {_custom_fields_select(spec)} AS custom_fields
        FROM {spec.table} e
        {spec.join_sql}
        WHERE {' AND '.join(where_parts)}
        ORDER BY relevance_score DESC, e.created_at DESC, e.id{limit_clause}
    """
    # The ts_rank parameter in the SELECT list is bound before the WHERE ones.
    final_params = [tsquery_str] + params

    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, final_params)
            return _rows_to_hits(
                cursor.fetchall(),
                entity_type,
                _normalize_fulltext_score,
                pass_name="fulltext",
            )
    except Exception:
        logger.exception(
            "SearchService: full-text SQL error entity_type=%s", entity_type
        )
        # REQ-L3-SEARCH-009: degrade gracefully.
        return []


def _run_lexical_query(
    entity_type: str,
    spec: _TableSpec,
    raw_query: str,
    tenant_id: Any,
    workspace_id: UUID | None,
) -> list[SearchHit]:
    """Case-insensitive substring pass over title, uid and IDs (#345).

    The full-text pass alone cannot find ``"QA-AI"`` or a raw ID fragment
    such as ``"00436a35"``: the tsquery parser stems and lexemizes the input, so an
    identifier that is not a German word (or only a *part* of a token) never
    matches. This pass answers "does what I typed literally occur in the
    name/ID of the artifact", which is what users expect from a search box.
    """
    from django.db import connection

    needle = (raw_query or "").strip().lower()
    if len(needle) < _MIN_LEXICAL_QUERY_LEN:
        return []

    escaped = _escape_like(needle)
    contains = f"%{escaped}%"
    starts_with = f"{escaped}%"

    title_lower = f"lower(COALESCE({spec.title_col}, ''))"
    uid_lower = (
        f"lower(COALESCE({spec.uid_col}, ''))" if spec.uid_col else None
    )

    # --- relevance CASE (bound first: it sits in the SELECT list) ---
    case_parts: list[str] = [f"WHEN {title_lower} = %s THEN {_SCORE_TITLE_EXACT}"]
    case_params: list[Any] = [needle]
    if uid_lower:
        case_parts.append(f"WHEN {uid_lower} = %s THEN {_SCORE_ID_EXACT}")
        case_params.append(needle)
    case_parts.append(f"WHEN e.id::text = %s THEN {_SCORE_ID_EXACT}")
    case_params.append(needle)
    if spec.artifact_id_col:
        case_parts.append(f"WHEN {spec.artifact_id_col}::text = %s THEN {_SCORE_ID_EXACT}")
        case_params.append(needle)
    case_parts.append(f"WHEN {title_lower} LIKE %s THEN {_SCORE_TITLE_PREFIX}")
    case_params.append(starts_with)
    case_parts.append(f"WHEN {title_lower} LIKE %s THEN {_SCORE_TITLE_SUBSTRING}")
    case_params.append(contains)
    score_sql = "CASE " + " ".join(case_parts) + f" ELSE {_SCORE_ID_SUBSTRING} END"

    # --- match predicate ---
    match_parts: list[str] = [f"{title_lower} LIKE %s"]
    match_params: list[Any] = [contains]
    if uid_lower:
        match_parts.append(f"{uid_lower} LIKE %s")
        match_params.append(contains)
    match_parts.append("e.id::text LIKE %s")
    match_params.append(contains)
    if spec.artifact_id_col:
        match_parts.append(f"{spec.artifact_id_col}::text LIKE %s")
        match_params.append(contains)

    where_parts = ["e.tenant_id = %s", "(" + " OR ".join(match_parts) + ")"]
    params: list[Any] = [str(tenant_id), *match_params]
    if workspace_id is not None:
        where_parts.append(f"{spec.workspace_col} = %s")
        params.append(str(workspace_id))

    sql = f"""
        SELECT
            e.id,
            {spec.workspace_col},
            COALESCE({spec.title_col}, '') AS title,
            {spec.description_col} AS description,
            {score_sql} AS relevance_score,
            {_custom_fields_select(spec)} AS custom_fields
        FROM {spec.table} e
        {spec.join_sql}
        WHERE {' AND '.join(where_parts)}
        ORDER BY relevance_score DESC, e.created_at DESC
        LIMIT {_MAX_LEXICAL_ROWS_PER_TYPE}
    """
    final_params = case_params + params

    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, final_params)
            return _rows_to_hits(
                cursor.fetchall(),
                entity_type,
                _normalize_lexical_score,
                pass_name="lexical",
            )
    except Exception:
        logger.exception(
            "SearchService: lexical SQL error entity_type=%s", entity_type
        )
        # REQ-L3-SEARCH-009: degrade gracefully — a broken lexical pass must
        # never take the full-text results down with it.
        return []


# ---------- #1965 performance helpers ----------


def _embedding_timeout_seconds() -> float:
    """Return the hard deadline for query-embedding generation, in seconds.

    Any unparseable / non-positive value falls back to the safe default, so a
    mistyped env var can neither disable the timeout (hang) nor make every
    search degrade (0s deadline).
    """
    raw = os.environ.get(_SEARCH_EMBEDDING_TIMEOUT_ENV)
    if raw is None:
        return _SEARCH_EMBEDDING_TIMEOUT_DEFAULT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _SEARCH_EMBEDDING_TIMEOUT_DEFAULT
    return value if value > 0 else _SEARCH_EMBEDDING_TIMEOUT_DEFAULT


def _semantic_candidate_limit(page: int, limit: int) -> int:
    """Per-type semantic candidate pool for a ``page``/``limit`` window.

    Bounded by the requested window (with _SEMANTIC_OVERFETCH_FACTOR margin)
    and capped at the historical _SEMANTIC_TOP_K, so a small page no longer
    fetches 50 rows per embeddable type while a large page is unchanged.
    ``limit`` is already validated to [1, _MAX_LIMIT] by ``search()``.
    """
    return min(
        _SEMANTIC_TOP_K,
        max(page * limit * _SEMANTIC_OVERFETCH_FACTOR, _SEMANTIC_MIN_TOP_K),
    )


def _generate_query_embedding(
    query: str, tenant_id: Any | None = None
) -> tuple[list[float] | None, str | None]:
    """Generate the query vector without blocking the request thread past the
    #1965 deadline.

    Mirrors the established REQ-084 sync-timeout seam in
    ``llm_adapter.router``: the (synchronous, provider-owned) embed call runs
    in a one-shot worker thread, the request thread waits at most
    :func:`_embedding_timeout_seconds`, and the abandoned worker is never
    joined (``shutdown(wait=False, cancel_futures=True)``). On expiry the
    future is cancelled and ``None`` is returned, which makes the caller serve
    the keyword legs only -- no exception escapes into the search path.

    The active tenant is re-armed in the worker (both the thread-local
    ``TenantContext`` and the connection's ``app.current_tenant`` RLS GUC)
    because ``generate_embedding`` resolves its configuration through the
    best-effort SystemMemorySettings lookup.
    """
    timeout = _embedding_timeout_seconds()

    def _call() -> list[float] | None:
        if tenant_id is not None:
            from persistence.middleware import (
                clear_request_tenant,
                set_request_tenant,
            )

            set_request_tenant(tenant_id)
        try:
            return generate_embedding(query)
        finally:
            if tenant_id is not None:
                clear_request_tenant()

    started = time.perf_counter()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="search-embed")
    try:
        future = pool.submit(_call)
        try:
            return future.result(timeout=timeout), None
        except FutureTimeoutError:
            future.cancel()
            logger.warning(
                "artifact.search: query embedding timed out after %.3fs "
                "(query_len=%d); degrading to keyword-only result legs.",
                timeout,
                len(query),
            )
            return None, DEGRADED_EMBEDDING_TIMEOUT
        except Exception:  # embedding must never fail a search
            logger.exception(
                "artifact.search: query embedding failed; degrading to keyword-only."
            )
            return None, DEGRADED_EMBEDDING_FAILED
        finally:
            logger.debug(
                "artifact.search timing: embedding_ms=%.1f timeout_s=%.3f",
                (time.perf_counter() - started) * 1000.0,
                timeout,
            )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


# ---------- Service ----------


class SearchService(ServiceBase):
    """Full-text search across domain entity types.

    COMP-AS-010. REQ-L3-SEARCH-001..009.

    Usage::

        svc = SearchService()
        result = svc.search(
            query="authentication",
            ctx=auth_ctx,
            workspace_id=ws_uuid,
            type_filter=["Requirement"],
            page=1,
            limit=20,
        )
        for hit in result.results:
            print(hit.title, hit.relevance_score)
    """

    def search(
        self,
        query: str,
        ctx: AuthContext,
        workspace_id: UUID | str | None = None,
        type_filter: list[str] | None = None,
        page: int = _DEFAULT_PAGE,
        limit: int = _DEFAULT_LIMIT,
        scope: str = "workspace",
        min_score: float | None = None,
        mode: str = "hybrid",
        include_outdated: bool = False,
        *,
        status_filter: list[str] | None = None,
        owner_id: str | UUID | None = None,
        created_after: Any = None,
        created_before: Any = None,
        modified_after: Any = None,
        modified_before: Any = None,
        has_links: bool | None = None,
    ) -> SearchResult:
        """Execute the search and return ranked, paginated results.

        Combines the full-text and the lexical pass per entity type (#345):
        an artifact whose title, uid or ID literally contains *query* is
        always returned. In ``hybrid`` mode an artifact whose title or uid/ID
        is an *exact* match is pinned above the fused ranking with
        ``relevance_score == 1.0`` (T-A3-2) — so the readable identifier a
        user typed comes first even when a semantically closer neighbour would
        otherwise win the RRF tiebreaker.

        Pinning is **conditional, not absolute** (review finding F4): it is part
        of the RRF path, so it applies only when the semantic pass contributes
        at least one hit for that entity type. Without a semantic hit — the type
        has no embedding column, no embedding provider is configured, or
        ``mode`` is ``"keyword"``/``"vector"`` — no pin is applied and no score
        of 1.0 is forced. That is not a gap: on that path the pre-Task-9
        max-score merge (:func:`_merge_hits`) already ranks a lexical hit
        (normalized >= 0.5) above any full-text hit.

        REQ-L3-SEARCH-002 (query parsing), REQ-L3-SEARCH-003 (ranking),
        REQ-L3-SEARCH-004 (type filter), REQ-L3-SEARCH-005 (tenant/workspace),
        REQ-L3-SEARCH-006 (pagination), REQ-L3-SEARCH-007 (annotation).

        Args:
            query: User-supplied search string.
            ctx: AuthContext (tenant + workspace isolation).
            workspace_id: Optional workspace UUID filter. Ignored when
                ``scope="tenant"``. When omitted, the search is narrowed to
                every workspace ``ctx.user_id`` holds an active role in (the
                same RBAC source as ``scope="tenant"``), never the whole
                tenant (issue #2518 H-245).
            type_filter: Optional list of entity types to search.
            page: Page number (1-based, default 1).
            limit: Page size (default 20, max 100).
            scope: ``"workspace"`` (default: filters to ``workspace_id`` when
                one is given; without one it behaves like ``"tenant"`` and
                searches every workspace ``ctx.user_id`` has an active role
                in) or ``"tenant"`` (searches every accessible workspace via
                ``AuthorizationService.accessible_workspace_ids()`` -- an
                explicit ``workspace_id`` is ignored in this mode, since
                ``scope="tenant"`` means "all my workspaces", not one).
            mode: ``"hybrid"`` (default, unchanged behaviour), ``"keyword"``
                (full-text + lexical only, no embedding call) or ``"vector"``
                (semantic only; types without an embedding column return
                nothing). Any other value raises :class:`ValidationError`
                (A-L11: no silent ignore).
            min_score: Optional relevance floor in ``[0, 1]`` (issues #1170,
                #2260). ``None`` (default) applies :func:`_default_min_score`
                — the configurable semantic floor
                (``SEARCH_DEFAULT_MIN_SCORE``, built-in default ``0.35``) — so
                a nonsense query that merely lands on an embedding cluster
                yields an honest empty list instead of dozens of weak hits. An
                explicit ``0.0`` disables filtering; a value ``> 0`` drops every
                hit whose ``relevance_score`` is below it. Filtering happens
                *after* the global ranking and *before* ``total_count`` and
                pagination, so ``total_count`` counts the surviving hits and the
                page window is taken from that set.
                **Scope of the default floor**: it is a *semantic* floor — a hit
                whose relevance comes only from the lexical/full-text legs (it
                literally contains the query) is not hidden by it. An explicit
                ``min_score`` applies to every hit.
                ``relevance_score`` is an absolute similarity (issue #2260), so
                a floor is now meaningful on both backends. On a Qdrant
                **hybrid** query the semantic leg's raw score is still an RRF
                fused quantity (see ``vector_port.VectorHit``); the default
                floor still empties a nonsense query there, but the exact
                number is backend-dependent.
            include_outdated: P6 / D13: ``False`` (default) excludes every hit
                whose entity/backing artifact is soft-deleted
                (``Artifact.lifecycle_status == "outdated"``); ``True`` includes
                them. ``outdated`` (bool) is the filter axis and is set on every
                hit; ``status`` is display-only: the projected workflow status,
                resolved for the returned page, ``"outdated"`` for a kept
                outdated hit. Filtering happens after all ranking pieces are
                merged and *before* ``total_count``/pagination, so counts
                reflect the visible set; a failing outdated lookup drops that
                type's hits (fail-closed, WARNING) instead of leaking them.
                **Deliberate behaviour change** (Plan D13): before P6 outdated
                hits were returned by default for most types.
                **Known limitation (F4)**: on Qdrant and on the degraded
                pgvector fallback, the semantic leg discards outdated rows
                unconditionally
                (:func:`application.vector_port.hydrate_vector_hits`), so
                ``include_outdated=True`` restores an outdated hit there only
                when a keyword leg also matched it. On pgvector all legs feed
                this filter and every outdated hit is restored.

        Returns:
            SearchResult with ranked hits and pagination metadata, plus the
            T-A2-7 serving metadata (``vector_backend``/``degraded``/
            ``degraded_reason``) that reports a pgvector fallback
            (``qdrant_unavailable``) or a partial cross-type semantic leg
            (``cross_type_query_failed``).

        Raises:
            ValidationError: Empty query, invalid type, or invalid page params.
        """
        self._set_tenant_context(ctx)

        # Validate pagination (REQ-L3-SEARCH-006)
        if page < 1:
            raise ValidationError("page must be >= 1.")
        if limit < 1 or limit > _MAX_LIMIT:
            raise ValidationError(f"limit must be between 1 and {_MAX_LIMIT}.")

        # Validate the optional relevance floor (issues #1170, #2260). Coerce
        # first so a non-numeric value from a direct caller degrades to a
        # validation error instead of a TypeError surfacing as INTERNAL_ERROR.
        # ``None`` means "use the configured default semantic floor"; an
        # explicit ``0.0`` disables filtering. ``explicit_floor`` decides
        # whether the floor also applies to hits that only the literal
        # lexical/full-text legs produced (see the filtering block below).
        explicit_floor = min_score is not None
        try:
            resolved_min_score = (
                _default_min_score() if min_score is None else float(min_score)
            )
        except (TypeError, ValueError):
            raise ValidationError("min_score must be a number in [0, 1].") from None
        if resolved_min_score < 0.0 or resolved_min_score > 1.0:
            raise ValidationError("min_score must be in [0, 1].")

        # T-A3-1 (A-L11): an unknown mode is a caller error, never a silent
        # fallback to hybrid.
        if mode not in {"hybrid", "keyword", "vector"}:
            raise ValidationError(
                "mode must be one of 'hybrid', 'keyword', 'vector'."
            )

        # Validate type filter (REQ-L3-SEARCH-004)
        effective_types: list[str]
        if type_filter:
            invalid = set(type_filter) - _VALID_TYPES
            if invalid:
                raise ValidationError(
                    f"Invalid type_filter values: {sorted(invalid)}. "
                    f"Allowed: {sorted(_VALID_TYPES)}"
                )
            effective_types = list(type_filter)
        else:
            effective_types = sorted(_VALID_TYPES)

        # Parse query (REQ-L3-SEARCH-002)
        try:
            tsquery_str = QueryParser.parse(query)
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(f"Failed to parse search query: {exc}") from exc

        tenant_id = ctx.tenant_id
        hits: list[SearchHit] = []

        # Task 9 (REQ-L2-VS-004): computed once here, not per entity type --
        # generate_embedding() never raises (its own contract: returns None on
        # any provider error, e.g. no SDK installed or a dimension mismatch it
        # can detect itself), so this is safe even when no embedding provider
        # is configured. Still, gate it on effective_types actually containing
        # an embeddable type: generate_embedding() is not free in general (a
        # real network round-trip for the openai provider, model inference for
        # sentence-transformers) -- a caller with e.g. type_filter=["TestCase"]
        # (no embedding column at all) must not pay that cost just because
        # Requirement/TraceLink/Icd exist elsewhere in the codebase.
        # T-A2-7: ONE port per request, so the degraded flag aggregates over
        # every entity type instead of being reset per type.
        port = get_fallback_vector_port()

        query_embedding: list[float] | None = None
        # ``keyword`` makes no embedding call at all (T-A3-1); ``hybrid`` and
        # ``vector`` share the single computed vector.
        #
        # T-A2-6: in Qdrant mode the vector is also needed for the types WITHOUT
        # an embedding column (``query_entities``), so the gate widens there --
        # and ONLY there: a pgvector deployment keeps its exact behaviour (no
        # embedding call when the filter holds no embeddable type).
        needs_entity_semantics = port.supports_entity_queries and bool(effective_types)
        search_started = time.perf_counter()
        semantic_limit = _semantic_candidate_limit(page, limit)
        if mode != "keyword" and (
            (_EMBEDDABLE_TYPES & set(effective_types)) or needs_entity_semantics
        ):
            query_embedding, embedding_degradation = _generate_query_embedding(
                query, tenant_id=tenant_id
            )
            if embedding_degradation is not None:
                # Timeout / provider error: the vector leg is gone. Hybrid
                # already falls back to the plain fulltext+lexical merge when
                # no semantic hit exists; make that degradation visible on
                # the wire (T-A2-7). A provider that is merely not configured
                # still returns None with NO token, preserving the old wire
                # contract for that steady state.
                mark_request_degraded(port, embedding_degradation)

        if scope == "tenant" or workspace_id is None:
            # scope="tenant" means "every workspace I'm allowed to see", so an
            # explicit workspace_id (if one was also passed) is ignored.
            #
            # Issue #2518 H-245: a missing workspace_id used to fall through
            # to the tenant-wide SQL with NO workspace RBAC at all, so the
            # default call could surface artifacts of workspaces the caller
            # has no standing in. It now takes the same RBAC-narrowed path:
            # "no workspace named" means "all my workspaces", never "the
            # whole tenant".
            from auth_tenancy.services.authorization import AuthorizationService

            accessible_ids = AuthorizationService().accessible_workspace_ids(
                user_id=ctx.user_id, tenant_id=tenant_id
            )
            hits = self._search_multi_workspace(
                entity_types=effective_types,
                tsquery_str=tsquery_str,
                tenant_id=tenant_id,
                workspace_ids=accessible_ids,
                raw_query=query,
                query_embedding=query_embedding,
                mode=mode,
                ctx=ctx,
                port=port,
                semantic_limit=semantic_limit,
                include_outdated=include_outdated,
            )
        else:
            ws_uuid: UUID | None = (
                UUID(str(workspace_id)) if workspace_id is not None else None
            )
            port_hits = self._port_entity_hits(
                port,
                tenant_id=tenant_id,
                workspace_id=ws_uuid,
                query_embedding=query_embedding,
                query_text=query,
                entity_types=effective_types,
                ctx=ctx,
                mode=mode,
                semantic_limit=semantic_limit,
            )

            # Execute per-type queries and merge
            for entity_type in effective_types:
                try:
                    type_hits = self._search_entity_type(
                        entity_type=entity_type,
                        tsquery_str=tsquery_str,
                        tenant_id=tenant_id,
                        workspace_id=ws_uuid,
                        raw_query=query,
                        query_embedding=query_embedding,
                        mode=mode,
                        ctx=ctx,
                        port=port,
                        port_semantic_hits=port_hits.get(entity_type),
                        semantic_limit=semantic_limit,
                        include_outdated=include_outdated,
                    )
                    hits.extend(type_hits)
                except Exception:
                    logger.exception(
                        "SearchService: error searching entity_type=%s query=%r",
                        entity_type,
                        tsquery_str,
                    )
                    # REQ-L3-SEARCH-009: degrade gracefully (empty results for failed type)

        page_hits, total_count, facets = _finalize_hits(
            hits,
            page=page,
            limit=limit,
            min_score=resolved_min_score,
            explicit_floor=explicit_floor,
            include_outdated=include_outdated,
            tenant_id=tenant_id,
            status_filter=status_filter,
            owner_id=str(owner_id) if owner_id is not None else None,
            created_after=created_after,
            created_before=created_before,
            modified_after=modified_after,
            modified_before=modified_before,
            has_links=has_links,
        )

        # #1965 timing instrumentation: one structured line per request so a
        # regression to the 23-30s path is diagnosable without a profiler.
        logger.debug(
            "artifact.search timing: mode=%s types=%d total_ms=%.1f "
            "page=%d limit=%d semantic_limit=%d hits=%d",
            mode,
            len(effective_types),
            (time.perf_counter() - search_started) * 1000.0,
            page,
            limit,
            semantic_limit,
            total_count,
        )
        # Issue #2103: report the pass that actually served the request. With
        # ``hybrid`` requested but no query vector available, NO semantic leg
        # can contribute -- ``_run_semantic_query`` needs the vector and
        # ``_port_entity_hits`` gates on it too -- so the result is the keyword
        # merge and saying "hybrid" would misrepresent it. A partial loss
        # (``cross_type_query_failed``) keeps ``hybrid``: the other legs did
        # contribute and ``degraded``/``degraded_reason`` already report it.
        if mode == "hybrid" and query_embedding is None:
            mode_used = "keyword"
        else:
            mode_used = mode
        from memory.relevance import relevance_metadata

        relevance = relevance_metadata(
            min_score=resolved_min_score,
            total_count=total_count,
            partial_index=bool(port.degraded),
        )
        applied_filters = {
            "status": status_filter or [],
            "owner_id": str(owner_id) if owner_id is not None else None,
            "created_after": created_after,
            "created_before": created_before,
            "modified_after": modified_after,
            "modified_before": modified_before,
            "has_links": has_links,
        }
        return SearchResult(
            results=page_hits,
            total_count=total_count,
            page=page,
            limit=limit,
            query=tsquery_str,
            degraded=port.degraded,
            vector_backend=port.vector_backend,
            degraded_reason=port.degraded_reason,
            mode_used=mode_used,
            no_reliable_match=relevance["no_reliable_match"],
            min_score_applied=relevance["min_score_applied"],
            score_scale=relevance["score_scale"],
            partial_index=relevance["partial_index"],
            facets=facets,
            applied_filters=applied_filters,
        )

    # ---------- Per-type search ----------

    @staticmethod
    def _search_entity_type(
        entity_type: str,
        tsquery_str: str,
        tenant_id: Any,
        workspace_id: UUID | None,
        raw_query: str = "",
        query_embedding: list[float] | None = None,
        mode: str = "hybrid",
        ctx: AuthContext | None = None,
        port: Any = None,
        port_semantic_hits: list[SearchHit] | None = None,
        semantic_limit: int | None = None,
        include_outdated: bool = False,
    ) -> list[SearchHit]:
        """Return hits for one entity type from all applicable search passes.

        Runs the tsvector full-text pass (REQ-L3-SEARCH-001/003), the lexical
        title/uid/id pass (#345 Finding 2), and -- for entity types with an
        ``embedding`` column (Task 9, REQ-L2-VS-004) -- a cosine-similarity
        semantic pass, then combines them.

        Fusion (Task 9): when the semantic pass contributes at least one hit,
        all three passes are combined via Reciprocal Rank Fusion
        (:func:`_rrf_fuse`). Otherwise (no embedding column for this type, no
        embedding provider configured, or a dimension mismatch -- see
        :func:`_run_semantic_query`) this falls back to the pre-Task-9
        max-score merge (:func:`_merge_hits`), unchanged: normalized lexical
        scores lie in [0.5, 1.0] (see :func:`_normalize_lexical_score`) while
        full-text ts_rank scores are far below that in practice, so an exact
        or substring title match always wins over a weak full-text match. See
        :func:`_rrf_fuse`'s docstring for why the two are not unconditionally
        unified into one algorithm.

        Pinning (T-A3-2, A-L21): under RRF an *exact* identifier match (the
        exact-title / exact-uid / exact-ID lexical tiers, i.e. a normalized
        lexical score >= :data:`_PIN_MIN_NORMALIZED_LEXICAL_SCORE`) used to be
        flattened to the same 1/61 contribution as any single-list semantic
        hit, after which the alphabetical title tiebreaker could push it to
        rank 2. Those hits are lifted out of all three RRF lists and placed in
        front with ``relevance_score == 1.0``; they appear exactly once. They
        also carry :attr:`SearchHit.pinned`, because 1.0 is *not* unique to a
        pin — an unpinned hit at rank 0 in all three lists reaches it too (see
        :attr:`SearchHit.pinned` and ``search()``'s sort key).

        ``ctx`` feeds the per-hit item-level READ visibility every type goes
        through (:func:`_apply_row_visibility`, issue #2518 H-246).

        IF-AS-EXT-OUT-007: raw SQL via django.db.connection backs the
        fulltext/lexical passes. Only the three tables that carry the
        ``to_tsvector('german', title || ' ' || description)`` expression index
        (Requirement, ArchitectureElement, TestCase) are actually
        index-accelerated by it. TraceLink and Icd deliberately scan
        unindexed — T-A3-4 measures that cost; their full-text pass is bounded
        by :data:`_MAX_LEXICAL_ROWS_PER_TYPE` for the same reason (findings F3
        and F5), and every other type is bounded by
        :data:`_MAX_FULLTEXT_ROWS_PER_TYPE` (BE-02). The semantic pass uses the
        Django ORM (see :func:`_run_semantic_query`).

        SQL-injection safety: every user-supplied value (tsquery string,
        lexical pattern, tenant/workspace UUID) is parameterized via %s; only
        module-owned identifiers from ``_TABLE_SPECS`` are interpolated.
        """
        spec = _TABLE_SPECS.get(entity_type)
        if spec is None:
            return []

        if mode != "keyword":
            semantic_hits = _run_semantic_query(
                entity_type,
                query_embedding,
                tenant_id,
                workspace_id,
                port=port,
                query_text=raw_query,
                ctx=ctx,
                semantic_limit=semantic_limit,
                include_outdated=include_outdated,
            )
            # T-A2-6: types WITHOUT an embedding column get their semantic hits
            # from the port's cross-type query (Qdrant only; empty otherwise).
            if port_semantic_hits:
                semantic_hits = semantic_hits + list(port_semantic_hits)
        else:
            semantic_hits = []

        if mode == "vector":
            # Semantic only: a type without an embedding column (or a query
            # with no vector) simply contributes nothing.
            return _apply_row_visibility(
                entity_type,
                semantic_hits,
                ctx,
                tenant_id,
            )

        fulltext_hits = _run_fulltext_query(entity_type, spec, tsquery_str, tenant_id, workspace_id)
        lexical_hits = _run_lexical_query(entity_type, spec, raw_query, tenant_id, workspace_id)
        if mode == "keyword":
            return _apply_row_visibility(
                entity_type,
                _merge_hits(fulltext_hits, lexical_hits),
                ctx,
                tenant_id,
            )

        fused: list[SearchHit]
        if semantic_hits:
            pinned = [
                hit
                for hit in lexical_hits
                if hit.relevance_score >= _PIN_MIN_NORMALIZED_LEXICAL_SCORE
            ]
            if pinned:
                pinned_ids = {hit.id for hit in pinned}
                fused = [
                    dataclass_replace(
                        hit,
                        relevance_score=1.0,
                        pinned=True,
                        explain=_merge_explain(
                            hit.explain,
                            {"pin": {"pinned": True, "reason": "exact_identifier"}},
                        ),
                    )
                    for hit in pinned
                ] + _rrf_fuse(
                    [hit for hit in lexical_hits if hit.id not in pinned_ids],
                    [hit for hit in fulltext_hits if hit.id not in pinned_ids],
                    [hit for hit in semantic_hits if hit.id not in pinned_ids],
                )
            else:
                fused = _rrf_fuse(lexical_hits, fulltext_hits, semantic_hits)
        else:
            fused = _merge_hits(fulltext_hits, lexical_hits)
        return _apply_row_visibility(entity_type, fused, ctx, tenant_id)

    @staticmethod
    def _port_entity_hits(
        port: Any,
        *,
        tenant_id: Any,
        workspace_id: UUID | None,
        query_embedding: list[float] | None,
        query_text: str,
        entity_types: list[str],
        ctx: AuthContext | None,
        mode: str = "hybrid",
        semantic_limit: int | None = None,
    ) -> dict[str, list[SearchHit]]:
        """Cross-type semantic hits for the types WITHOUT an embedding column.

        T-A2-6 (counter-check to A-L19): StakeholderNeed, Adr, Risk, ... have no
        ``embedding`` column, so the pgvector pass can never reach them. In
        Qdrant mode the artifact index does, and ``query_entities`` returns them
        already hydrated (QR-S07: ORM row, workspace filter, READ check) with
        the title/description read from the row.

        ``{}`` on a pgvector deployment (``supports_entity_queries`` False) and
        when no workspace scope exists -- which keeps the default path
        byte-identical. A failure degrades to ``{}`` (REQ-L3-SEARCH-009) and is
        reported: the request served *partial* semantic results, which must not
        look complete, so the port is flagged with
        ``degraded_reason="cross_type_query_failed"`` (distinct from the
        ``qdrant_unavailable`` outage token -- no fallback happened here and
        ``vector_backend`` still names the backend that served the other legs).
        """
        if (
            mode == "keyword"
            or workspace_id is None
            or not getattr(port, "supports_entity_queries", False)
            or query_embedding is None
        ):
            return {}
        requested = [t for t in entity_types if t not in _EMBEDDABLE_TYPES]
        if not requested:
            return {}
        # Follow-ups / status:
        #   * DONE (BE-02): ``_search_multi_workspace`` now makes ONE
        #     ``query_entities`` call per workspace (all entity types at once)
        #     instead of one per type x workspace, so ``scope="tenant"`` costs
        #     ``len(workspaces)`` cross-type queries. The per-table full-text/
        #     lexical SQL passes stay per (type, workspace); collapsing those
        #     would need a UNION over seven normalised row shapes.
        #   * Hydration is already single-pass in this method: ``query_entities``
        #     resolves the ORM row under ``_hydrate_rows`` (ids + workspace fence
        #     + item-level READ + ``OUTDATED``) and returns ``TypedVectorHit``
        #     values that already carry title/description/workspace, so the loop
        #     below builds the ``SearchHit`` DTOs straight from them -- there is
        #     no second re-fetch here. (An earlier version of this note claimed
        #     cross-type results were re-fetched via ``_semantic_search_hits``;
        #     they are not.) The id-and-distance re-fetch in
        #     ``_semantic_search_hits`` belongs to the SINGLE-type embeddable
        #     path (Requirement/TraceLink/Icd): ``query_similar`` returns only
        #     ids + cosine distances, so those rows must be reloaded to build
        #     the DTO -- a necessary, separate step, not duplicate work here.
        #   * Item-level visibility of the lexical/full-text legs: fixed in
        #     issue #2518 (H-246). _apply_row_visibility used to gate only
        #     Icd/TraceLink, so a user denied an artifact through an item-level
        #     rule still saw it in a lexical/full-text hit of any other type.
        #     Every type is now gated (one backing-artifact lookup per type,
        #     then the batched permission resolution).
        try:
            typed_hits: list[TypedVectorHit] = port.query_entities(
                tenant_id=tenant_id,
                workspace_id=workspace_id,
                query_vector=query_embedding,
                query_text=query_text,
                entity_types=requested,
                # #1965: same bounded pool as the single-type leg; ``None``
                # keeps direct callers on the historical fixed 50.
                limit=semantic_limit if semantic_limit is not None else _SEMANTIC_TOP_K,
                ctx=ctx,
            )
        except Exception:
            logger.exception("SearchService: cross-type semantic query error")
            # Partial semantic results must be reported as such (T-A2-7): the
            # hits of the other legs are still served, so this is a degradation,
            # not an error response -- and silence here made a Qdrant-side
            # failure indistinguishable from "this backend has no cross-type
            # index" on the wire.
            mark_request_degraded(port, DEGRADED_CROSS_TYPE_QUERY_FAILED)
            return {}

        grouped: dict[str, list[SearchHit]] = {}
        for hit in typed_hits:
            grouped.setdefault(hit.entity_type, []).append(
                _semantic_hit(
                    entity_type=hit.entity_type,
                    hit_id=hit.id,
                    distance=hit.distance,
                    title=hit.title,
                    description=hit.description,
                    workspace_id=hit.workspace_id,
                )
            )
        return grouped

    @classmethod
    def _search_multi_workspace(
        cls,
        entity_types: list[str],
        tsquery_str: str,
        tenant_id: Any,
        workspace_ids: list[UUID],
        raw_query: str,
        query_embedding: list[float] | None = None,
        mode: str = "hybrid",
        ctx: AuthContext | None = None,
        port: Any = None,
        semantic_limit: int | None = None,
        include_outdated: bool = False,
    ) -> list[SearchHit]:
        """Search every type in ``entity_types`` across all ``workspace_ids``.

        Used for ``scope="tenant"``: runs the same per-type fusion
        :meth:`_search_entity_type` already runs for a single workspace
        (fulltext + lexical, plus the Task 9 semantic pass where applicable --
        ``query_embedding`` is the same one computed once in
        :meth:`search` and threaded through unchanged per workspace, since it
        depends only on the query text, not the workspace), once per
        accessible workspace, then merges the per-workspace results with the
        same id-keyed/max-score dedup rule (:func:`_merge_hits`) -- a proper
        cross-workspace merge, not just the existing two-pass merge repeated
        in isolation per workspace.

        An empty ``workspace_ids`` (caller has no accessible workspace) yields
        no hits for any type, by construction.

        BE-02: the loop is per *workspace*, not per (type, workspace). The
        port's cross-type query already accepts a list of ``entity_types``, so
        one call per workspace replaces the previous ``len(types) *
        len(workspaces)`` fan-out; only the full-text/lexical SQL passes remain
        per (type, workspace), because each targets its own table (a single
        UNION would have to normalise seven different row shapes — a follow-up,
        not a query-level fix). The per-type cross-workspace merge and the
        emitted ordering are unchanged: hits are still accumulated per type in
        ``workspace_ids`` order and merged with :func:`_merge_hits` at the end.
        """
        hits: list[SearchHit] = []
        per_type_hits: dict[str, list[list[SearchHit]]] = {
            entity_type: [] for entity_type in entity_types
        }
        for ws_id in workspace_ids:
            # One cross-type semantic call for every requested type; the port
            # degrades internally to ``{}`` (and marks the request), so a
            # failure here cannot take the keyword legs down.
            try:
                port_hits = cls._port_entity_hits(
                    port,
                    tenant_id=tenant_id,
                    workspace_id=ws_id,
                    query_embedding=query_embedding,
                    query_text=raw_query,
                    entity_types=list(entity_types),
                    ctx=ctx,
                    mode=mode,
                    semantic_limit=semantic_limit,
                )
            except Exception:
                # Keep the historical granularity: one workspace's semantic
                # leg failing must not discard the keyword hits of the others.
                logger.exception(
                    "SearchService: cross-type semantic error workspace_id=%s",
                    ws_id,
                )
                port_hits = {}
            for entity_type in entity_types:
                try:
                    per_type_hits[entity_type].append(
                        cls._search_entity_type(
                            entity_type=entity_type,
                            tsquery_str=tsquery_str,
                            tenant_id=tenant_id,
                            workspace_id=ws_id,
                            raw_query=raw_query,
                            query_embedding=query_embedding,
                            mode=mode,
                            ctx=ctx,
                            port=port,
                            port_semantic_hits=port_hits.get(entity_type),
                            semantic_limit=semantic_limit,
                            include_outdated=include_outdated,
                        )
                    )
                except Exception:
                    # A failure querying ONE accessible workspace must not
                    # discard already-gathered hits from the OTHER accessible
                    # workspaces for this same entity type -- REQ-L3-SEARCH-009
                    # degrade-gracefully applies per workspace here, not per
                    # entity type (unlike the single-workspace path in
                    # search(), where "per type" and "per query" coincide).
                    logger.exception(
                        "SearchService: error searching entity_type=%s "
                        "workspace_id=%s query=%r (tenant scope)",
                        entity_type,
                        ws_id,
                        tsquery_str,
                    )
        for entity_type in entity_types:
            hits.extend(_merge_hits(*per_type_hits[entity_type]))
        return hits


__all__ = [
    "SEARCHABLE_ARTIFACT_TYPES",
    "QueryParser",
    "SearchHit",
    "SearchResult",
    "SearchService",
]
