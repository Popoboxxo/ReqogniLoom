"""Generic artifact indexer for the versioned Qdrant artifact collection (T-A2-3).

``application.artifact_vector_store`` provisions one ``..._artifacts_v2``
collection per workspace; this module decides which entity becomes which point.
Seventeen sources are indexed: Requirement, StakeholderNeed,
ArchitectureElement, TestCase, Adr, Risk, Issue, ChangeRequest, Goal, MainGoal,
GlossaryTerm, Diagram, Interview (``InterviewSession``), Icd, Document, WorkItem
and TraceLink. Sixteen sit behind a ``persistence.Artifact`` row; ``TraceLink``
has its own table and no backing artifact, so its workspace is the workspace of
its *source* artifact.

Point: ``id`` = entity UUID; ``vector`` = ``{"dense": v, "bm25": Document(text,
model="qdrant/bm25")}``; payload = ``tenant_id, workspace_id, entity_type,
entity_id, artifact_id|None, content_sha256, embedding_model,
point_kind="artifact"``.

The stored payload is read before every upsert; an unchanged ``content_sha256``
*and* ``embedding_model`` is a skip. Requirement, TraceLink and Icd also carry a
stored pgvector column with provenance (PR-A3), reused when it matches the
current model -- no embedding call for those three while their vector is valid.
That reuse assumes the service write path re-embeds whenever the indexed text
changes; a row whose text was edited without touching its ``embedding`` is
indexed with a stale vector until ``manage.py backfill_embeddings --force`` has
run. An unresolved workspace fails closed (``failed``), never guessed. Failures
count in ``IndexerMetrics.failed`` (per reason in ``IndexerMetrics.failures``)
with at most ONE ``logger.error`` per indexer instance; no entity text and no
vector is logged. Reads run inside ``TenantContext``, restored in ``finally``
(Index §f.8); the command also arms the DB-level RLS variable.

A transient failure (provider hiccup, Qdrant ``ResponseHandlingException``) is
retried up to ``max_retries`` times with exponential backoff and jitter before it
counts as a failure (issue #2231); only the final failure is counted, and it is
recorded with its entity id and failure class in
:attr:`IndexerMetrics.failed_entities` so an operator can see *which* rows a run
lost, not just how many. A provider that answers with no vector at all becomes
the distinct ``embedding_unavailable`` class after the retries are spent.

M2 proposal TraceLinks (``proposed_by``/``proposed_at`` set) are indexed exactly
like confirmed ones: the point records what the corpus contains, and the
proposal's confirmation state belongs to the suggestion inbox, not to search.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist

from application.artifact_vector_store import (  # re-exported for compatibility
    DENSE_VECTOR_NAME,
    SPARSE_VECTOR_NAME,
    QdrantWriteStore,
)
from application.vector_write_store import (
    VectorRecord,
    VectorWriteStore,
    build_write_store,
)
from persistence.models import Artifact
from persistence.qdrant_config import QdrantConfig
from persistence.tenancy import TenantContext
from resilience.policies import TransientError
from resilience.retry import retry_call

logger = logging.getLogger(__name__)

#: ``point_kind`` of every point this module writes (readers filter on it).
POINT_KIND_ARTIFACT = "artifact"

IndexOutcome = Literal["upserted", "skipped", "deleted", "failed"]

#: Default retries per entity on top of the first attempt (issue #2231).
#: Four attempts in total, spaced 0.5s/1s/2s (+/- half jitter) -- enough to
#: ride out a provider hiccup without stretching a 2k-entity backfill.
DEFAULT_INDEX_RETRIES = 3


class EmbeddingUnavailable(TransientError):
    """The embedding provider answered, but with no usable vector.

    ``generate_embedding`` never raises (its write-path contract), so a
    transient provider failure surfaces as ``None``. Raising this transient
    error instead of failing immediately keeps such a row on the same
    retry/backoff path as an exception, while the failure reason stays the
    distinct ``embedding_unavailable`` class (issue #2231).
    """


@dataclass(frozen=True)
class SourceSpec:
    """One indexed entity type: its table, its text, and its workspace."""

    app_label: str
    model_name: str
    workspace: Callable[[Any], UUID | None]
    text_fields: tuple[str, ...] = ()
    text: Callable[[Any], str] | None = None
    select_related: tuple[str, ...] = ()

    def model(self) -> Any:
        return apps.get_model(self.app_label, self.model_name)

    def render(self, row: Any) -> str:
        return self.text(row) if self.text is not None else _fields_text(row, self.text_fields)


@dataclass
class IndexerMetrics:
    """Per-run counters; ``would_embed`` predicts a dry run's embedding cost.

    ``failures`` aggregates ``failed`` by reason, so an operator can tell *why*
    a run failed without a log line per entity: ``{"entity_not_found": 1,
    "embedding_unavailable": 12}``. ``failed_entities`` keeps the entity behind
    each failed counter -- the counter alone told an operator 577 rows were
    lost but not *which* ones (issue #2231).
    """

    upserted: int = 0
    skipped: int = 0
    deleted: int = 0
    failed: int = 0
    embed_calls: int = 0
    would_embed: int = 0
    failures: dict[str, int] = field(default_factory=dict)
    #: One ``{"entity_type", "entity_id", "reason"}`` entry per failed entity,
    #: in processing order. Not de-duplicated by entity: a row that fails twice
    #: in one run (two entity types cannot collide, two runs are two metrics
    #: instances) is one entry per attempt, matching ``failed``.
    failed_entities: list[dict[str, str]] = field(default_factory=list)


def _join(*parts: Any) -> str:
    return "\n".join(str(part).strip() for part in parts if part).strip()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if value else ""


def _fields_text(row: Any, names: tuple[str, ...]) -> str:
    """Join named attributes; lists/dicts render as sorted JSON."""
    values = (getattr(row, name, None) for name in names)
    return _join(*(_json(value) if isinstance(value, (list, dict)) else value for value in values))


def _workspace_of(row: Any) -> UUID | None:
    """The row's mirrored workspace column, else its backing artifact's.

    The artifact is read through the *tenant-scoped* manager on purpose: a stale
    ``artifact_id`` whose row belongs to another tenant must resolve to ``None``
    (``workspace_unresolved``, fail closed) instead of handing a foreign
    workspace id to a ``(tenant, workspace)`` collection.
    """
    workspace_id = getattr(row, "workspace_id", None)
    if workspace_id is None and getattr(row, "artifact_id", None) is not None:
        workspace_id = (Artifact.objects.filter(pk=row.artifact_id)
                        .values_list("workspace_id", flat=True).first())
    return workspace_id


#: ``Artifact.artifact_type`` -> reverse OneToOne accessor of the specialised row.
#: Explicit on purpose: deriving the accessor by string transform (with a special
#: case for ``Interview``) silently fell back to the raw Artifact UUID as soon as
#: one name diverged. An unknown type still degrades to that UUID, but every type
#: this module indexes must appear here.
_ARTIFACT_ACCESSORS: dict[str, str] = {
    "Requirement": "requirement",
    "StakeholderNeed": "stakeholder_need",
    "ArchitectureElement": "architecture_element",
    "TestCase": "test_case",
    "Adr": "adr",
    "Risk": "risk",
    "Issue": "issue",
    "ChangeRequest": "change_request",
    "Goal": "goal",
    "MainGoal": "main_goal",
    "GlossaryTerm": "glossary_term",
    "Diagram": "diagram",
    "Interview": "interview_session",
    "Icd": "icd",
    "Document": "document",
    "WorkItem": "work_item",
    # Issue #2329: the test strategy artifact.
    "TestPlan": "test_plan",
}


def _artifact_label(artifact: Any) -> str:
    """Readable TraceLink endpoint id: the specialised uid, else the Artifact id."""
    accessor = _ARTIFACT_ACCESSORS.get(getattr(artifact, "artifact_type", "") or "")
    try:
        related = getattr(artifact, accessor) if accessor else None
    except (AttributeError, ObjectDoesNotExist):
        related = None
    uid = getattr(related, "uid", None) if related is not None else None
    return str(uid or getattr(artifact, "id", ""))


def _tracelink_text(row: Any) -> str:
    endpoints = f"{_artifact_label(row.source)} → {_artifact_label(row.target)}"
    return _join(f"{row.link_type}: {endpoints}", row.rationale)


SOURCES: dict[str, SourceSpec] = {
    "Requirement": SourceSpec("persistence", "Requirement", _workspace_of,
        ("title", "description", "acceptance_criteria", "acceptance_criteria_items")),
    "StakeholderNeed": SourceSpec("persistence", "StakeholderNeed", _workspace_of,
        ("title", "description", "category", "moscow_priority")),
    "ArchitectureElement": SourceSpec("persistence", "ArchitectureElement", _workspace_of,
        ("title", "description", "element_type", "asil_level", "make_or_buy")),
    "TestCase": SourceSpec("persistence", "TestCase", _workspace_of,
        ("title", "description", "steps")),
    "Adr": SourceSpec("persistence", "Adr", _workspace_of,
        ("title", "description", "context", "decision", "consequences")),
    "Risk": SourceSpec("persistence", "Risk", _workspace_of,
        ("title", "description", "mitigation_strategy")),
    "Issue": SourceSpec("persistence", "Issue", _workspace_of, ("title", "description", "tags")),
    "ChangeRequest": SourceSpec("persistence", "ChangeRequest", _workspace_of,
        ("title", "description", "impact_assessment", "change_reason")),
    "Goal": SourceSpec("persistence", "Goal", _workspace_of, ("title", "description")),
    "MainGoal": SourceSpec("persistence", "MainGoal", _workspace_of, ("content",)),
    "GlossaryTerm": SourceSpec("persistence", "GlossaryTerm", _workspace_of,
        ("term", "definition", "synonyms", "abbreviation")),
    "Diagram": SourceSpec("diagram", "Diagram", _workspace_of,
        ("name", "description", "diagram_type")),
    "Interview": SourceSpec("persistence", "InterviewSession", _workspace_of,
        ("artifact_type", "session_kind", "collected_fields", "transcript_summary")),
    "Icd": SourceSpec("icd", "Icd", _workspace_of, ("name", "semantic_description")),
    # Plan F F2-T7: the Document artifact. ``body`` is the markdown content and
    # is the reason this type is indexed at all; ``kind``/``doc_date`` keep the
    # point searchable by classification and date. ``frozen_at`` is release
    # bookkeeping, not content, so it is deliberately not part of the text.
    "Document": SourceSpec("persistence", "Document", _workspace_of,
        ("title", "description", "body", "kind", "doc_date")),
    # Plan F F3-T8: the WorkItem artifact. ``body`` is the markdown of the
    # section; title/next_action/exit_criteria keep the state-bearing text
    # searchable and ``kind`` keeps the point filterable by work-item kind.
    # ``progress`` is deliberately not rendered into the text: it is a numeric
    # state column, not prose, and would make every heartbeat re-embed the
    # point for no recall gain.
    "WorkItem": SourceSpec("persistence", "WorkItem", _workspace_of,
        ("title", "body", "next_action", "exit_criteria", "blocked_reason", "kind")),
    # Issue #2329: the TestPlan strategy artifact. The two JSON strategy lists
    # render through ``_json`` in the text builder, so test levels and
    # environments stay searchable by value.
    "TestPlan": SourceSpec("persistence", "TestPlan", _workspace_of,
        ("title", "description", "test_levels", "entry_criteria",
         "exit_criteria", "risk_class", "environments")),
    # ``select_related`` fetches the two endpoint Artifacts only: the reverse
    # OneToOne rows that carry the readable uid (``_artifact_label``) are not
    # covered and cost two extra queries per TraceLink. Proposal links
    # (``proposed_by``/``proposed_at``) are indexed like confirmed ones -- see
    # the module docstring.
    "TraceLink": SourceSpec("persistence", "TraceLink",
        lambda row: _workspace_of(getattr(row, "source", None)),
        text=_tracelink_text, select_related=("source", "target")),
}


@contextmanager
def tenant_scope(tenant_id: UUID | str) -> Iterator[None]:
    """Arm ``TenantContext`` for *tenant_id*; restore the previous state in ``finally``."""
    was_set = TenantContext.is_set()
    previous = TenantContext.get_tenant() if was_set else None
    TenantContext.set_tenant(tenant_id)
    try:
        yield
    finally:
        if was_set and previous is not None:
            TenantContext.set_tenant(previous)
        else:
            TenantContext.clear_tenant()


class ArtifactIndexer:
    """Turns entities into records, skips unchanged ones and counts failures.

    The write surface is a :class:`~application.vector_write_store.VectorWriteStore`,
    so this module never imports Qdrant: ``store`` is the seam a new backend
    implements. ``client`` is kept as a convenience/test overload -- passing it
    wraps it in a :class:`QdrantWriteStore` -- and ``config``/``models_module``
    are test/seam overrides for that store. ``embed_text`` is the embedding
    callable (defaults to the LLM adapter's ``generate_embedding``, resolved per
    call so the command's rate limiter can wrap it), ``dry_run`` predicts
    without any external write, ``metrics`` collects the counters, and
    ``max_retries`` bounds how often one entity is retried on a transient
    failure (issue #2231 -- a provider hiccup must not lose the row).
    """

    def __init__(self, client: Any = None, *, store: VectorWriteStore | None = None,
                 models_module: Any = None, config: QdrantConfig | None = None,
                 embed_text: Callable[[str], list[float] | None] | None = None,
                 dry_run: bool = False, metrics: IndexerMetrics | None = None,
                 max_retries: int = DEFAULT_INDEX_RETRIES) -> None:
        if store is None:
            store = (
                QdrantWriteStore(client, config=config, models_module=models_module)
                if client is not None
                else build_write_store()
            )
        self._store = store
        self._embed_text = embed_text
        self._dry_run = dry_run
        self._max_retries = max(0, int(max_retries))
        self.metrics = metrics if metrics is not None else IndexerMetrics()
        #: One ``logger.error`` per instance: a bulk run reports the first reason
        #: once, the per-reason counters carry the rest. Per instance (not module
        #: global) so neither a second command invocation nor a long-lived worker
        #: inherits another run's silence.
        self._failure_logged = False

    def index_entity(
        self, tenant_id: UUID | str, entity_type: str, entity_id: Any
    ) -> IndexOutcome:
        """Index one entity into its workspace collection.

        The whole attempt -- read, embed, signature check, upsert -- runs under
        :func:`resilience.retry.retry_call`, so a transient embedding or Qdrant
        failure is retried with backoff instead of being counted as data loss.
        Domain outcomes (``entity_not_found``, ``workspace_unresolved``,
        ``empty_text``) are returns, not exceptions, and are therefore never
        retried. Only the final failure is counted, and it carries the entity id
        in :attr:`IndexerMetrics.failed_entities`.
        """
        spec = SOURCES.get(entity_type)
        if spec is None:
            return self._fail("unknown_entity_type", entity_type=entity_type,
                              entity_id=entity_id)
        tenant_id, entity_id = UUID(str(tenant_id)), UUID(str(entity_id))
        try:
            return retry_call(
                lambda: self._index_entity_once(spec, tenant_id, entity_type, entity_id),
                max_retries=self._max_retries,
            )
        except EmbeddingUnavailable:
            # Distinct failure class (issue #2231): "the provider returned no
            # vector" is an operator-facing signal, not an opaque exception name.
            return self._fail("embedding_unavailable", entity_type=entity_type,
                              entity_id=entity_id)
        except Exception as exc:  # noqa: BLE001 - one counter, one log per instance
            return self._fail(type(exc).__name__, entity_type=entity_type,
                              entity_id=entity_id)

    def _index_entity_once(
        self, spec: SourceSpec, tenant_id: UUID, entity_type: str, entity_id: UUID
    ) -> IndexOutcome:
        """One indexing attempt for :meth:`index_entity` (raises on I/O failure)."""
        with tenant_scope(tenant_id):
            queryset = spec.model().objects.all()
            if spec.select_related:
                queryset = queryset.select_related(*spec.select_related)
            row = queryset.filter(pk=entity_id).first()
            if row is None:
                return self._fail("entity_not_found", entity_type=entity_type,
                                  entity_id=entity_id)
            workspace_id = spec.workspace(row)
            if workspace_id is None:
                return self._fail("workspace_unresolved", entity_type=entity_type,
                                  entity_id=entity_id)

            text = spec.render(row)
            if not text:
                # An all-blank row would reach Qdrant as ``Document(text="")``
                # and come back as an opaque ``UnexpectedResponse``.
                return self._fail("empty_text", entity_type=entity_type,
                                  entity_id=entity_id)
            content_sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
            model_id = self._current_model_id()
            handle = self._store.ensure_workspace(
                tenant_id, workspace_id, dry_run=self._dry_run
            )
            signature = self._store.read_signature(handle, entity_id)
            if (
                signature
                and signature.get("content_sha256") == content_sha256
                and signature.get("embedding_model") == model_id
            ):
                self.metrics.skipped += 1
                return "skipped"

            dense = self._dense_for(row, text, model_id)
            if dense is None and not self._dry_run:
                # Transient by construction (the provider call failed and was
                # swallowed by the embedding facade); retried, then reported as
                # its own class.
                raise EmbeddingUnavailable(
                    f"no embedding vector for {entity_type} {entity_id}"
                )
            if self._dry_run:
                self.metrics.upserted += 1
                return "upserted"

            artifact_id = getattr(row, "artifact_id", None)
            self._store.upsert(
                handle,
                VectorRecord(
                    entity_id=entity_id,
                    dense=dense,
                    text=text,
                    payload={
                        "tenant_id": str(tenant_id),
                        "workspace_id": str(workspace_id),
                        "entity_type": entity_type,
                        "entity_id": str(entity_id),
                        "artifact_id": str(artifact_id) if artifact_id else None,
                        "content_sha256": content_sha256,
                        "embedding_model": model_id,
                        "point_kind": POINT_KIND_ARTIFACT,
                    },
                ),
            )
            self.metrics.upserted += 1
            return "upserted"

    def delete_entity(self, tenant_id: UUID | str, entity_type: str, entity_id: Any,
                      *, workspace_id: UUID | str | None = None) -> IndexOutcome:
        """Remove one entity's point.

        ``workspace_id`` is required when the row is already gone (the projector's
        delete path); otherwise it comes from the row. Without either the call
        fails closed instead of scanning every workspace collection.
        """
        spec = SOURCES.get(entity_type)
        if spec is None:
            return self._fail("unknown_entity_type", entity_type=entity_type,
                              entity_id=entity_id)
        tenant_id, entity_id = UUID(str(tenant_id)), UUID(str(entity_id))
        try:
            return retry_call(
                lambda: self._delete_entity_once(spec, tenant_id, entity_type,
                                                 entity_id, workspace_id),
                max_retries=self._max_retries,
            )
        except Exception as exc:  # noqa: BLE001 - see _fail
            return self._fail(type(exc).__name__, entity_type=entity_type,
                              entity_id=entity_id)

    def _delete_entity_once(self, spec: SourceSpec, tenant_id: UUID, entity_type: str,
                            entity_id: UUID, workspace_id: UUID | str | None) -> IndexOutcome:
        """One delete attempt for :meth:`delete_entity` (raises on I/O failure)."""
        with tenant_scope(tenant_id):
            if workspace_id is None:
                row = spec.model().objects.filter(pk=entity_id).first()
                workspace_id = spec.workspace(row) if row is not None else None
            if workspace_id is None:
                return self._fail("workspace_unresolved", entity_type=entity_type,
                                  entity_id=entity_id)
            handle = self._store.ensure_workspace(
                tenant_id, workspace_id, dry_run=self._dry_run
            )
            if not self._dry_run:
                self._store.delete(handle, entity_id)
            self.metrics.deleted += 1
            return "deleted"

    # -- internals ----------------------------------------------------------

    def _dense_for(self, row: Any, text: str, model_id: str) -> list[float] | None:
        """Reuse the stored pgvector column when it matches, else embed.

        A matching ``embedding_model`` is the only freshness signal available
        here, so this trusts the service write path to re-embed when the indexed
        text changes; ``manage.py backfill_embeddings --force`` closes the gap for
        rows that changed text without re-embedding.
        """
        vector = getattr(row, "embedding", None)
        if vector is not None and getattr(row, "embedding_model", None) == model_id:
            return [float(component) for component in vector]
        if self._dry_run:
            self.metrics.would_embed += 1
            return None
        self.metrics.embed_calls += 1
        if self._embed_text is not None:
            return self._embed_text(text)
        from llm_adapter.embedding_service import generate_embedding  # lazy: no cycle

        return generate_embedding(text)

    @staticmethod
    def _current_model_id() -> str:
        from llm_adapter.embedding_service import current_embedding_model_id

        return current_embedding_model_id()

    def _fail(self, reason: str, *, entity_type: str | None = None,
              entity_id: Any = None) -> IndexOutcome:
        self.metrics.failed += 1
        self.metrics.failures[reason] = self.metrics.failures.get(reason, 0) + 1
        if entity_type is not None and entity_id is not None:
            self.metrics.failed_entities.append({
                "entity_type": entity_type,
                "entity_id": str(entity_id),
                "reason": reason,
            })
        if not self._failure_logged:
            self._failure_logged = True
            logger.error("artifact vector indexing failed (%s); further failures are "
                         "counted per reason in IndexerMetrics.failures, not logged "
                         "per entity.", reason)
        return "failed"


def recreate_artifact_collection(
    client: Any, tenant_id: UUID | str, workspace_id: UUID | str, *,
    config: QdrantConfig | None = None, models_module: Any = None,
) -> str:
    """DESTRUCTIVELY rebuild one workspace's artifact collection and alias.

    Drops ``..._artifacts_v2`` and its ``..._artifacts_live`` alias, then
    provisions an empty collection. Only ``--recreate`` reaches this. The
    mechanics live on :class:`~application.artifact_vector_store.QdrantWriteStore`;
    this wrapper keeps the historical API used by the command and its tests.
    """
    store = QdrantWriteStore(client, config=config, models_module=models_module)
    return store.recreate_workspace(tenant_id, workspace_id)


__all__ = ["DEFAULT_INDEX_RETRIES", "DENSE_VECTOR_NAME", "EmbeddingUnavailable",
           "IndexOutcome", "IndexerMetrics", "POINT_KIND_ARTIFACT", "SOURCES",
           "SPARSE_VECTOR_NAME", "ArtifactIndexer", "SourceSpec",
           "recreate_artifact_collection", "tenant_scope"]
