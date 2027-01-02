"""Provisioning of the versioned artifact-vector collection (T-A2-2, ADR-020).

ADR-020 gives ReqogniLoom one Qdrant collection per workspace. Historically that
collection (``..._artifacts``) carries TWO different things in one schema: the
artifact-scoped *memory* rows of ``memory.qdrant_backend`` and the *entity*
vectors the artifact port queries. Splitting them in place would break the
memory backend, so the artifact vectors move to their own, versioned collection:

* ``build_collection_name(..., artifacts=True)`` -> ``..._artifacts`` -- the
  UNCHANGED legacy memory collection (one unnamed vector). This module never
  touches it.
* ``build_collection_name(..., artifacts=True, version=2)`` -> ``..._artifacts_v2``
  -- the schema below.
* ``build_collection_alias(...)`` -> ``..._artifacts_live`` -- the stable name
  readers use from T-A2-6 on, so a later schema change bumps the version
  without touching a single reader.

Schema of the v2 collection:

* one NAMED dense vector ``dense`` (``EMBEDDING_VECTOR_DIMENSIONS``, COSINE, the
  configured HNSW ``m``/``ef_construct``, and -- unless ``QDRANT_QUANTIZATION``
  is ``none`` -- int8 scalar quantization, ``quantile=0.99``, ``always_ram``);
* one sparse vector ``bm25`` with ``Modifier.IDF``;
* KEYWORD payload indexes on ``tenant_id``, ``workspace_id``, ``entity_id``,
  ``entity_type`` and ``point_kind`` (UUIDs are indexed as their string form).

:func:`ensure_artifact_collection` is create-or-reuse and idempotent: an
existing v2 collection is never dropped or recreated (it may already hold
vectors), only missing payload indexes are added, and the alias is re-pointed at
v2 atomically. It is a provisioning seam, not the indexer -- which entity gets
which point lives in T-A2-3.

The collection name is still the isolation boundary (ADR-020 §2/§5): it is
derived here from tenant + workspace via :func:`build_collection_name` and never
accepted from a caller.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

from application.vector_backends import (
    register_index_inspector_factory,
    register_write_store_factory,
)
from application.vector_write_store import VectorRecord
from persistence.qdrant_config import (
    QDRANT_DISTANCE_ATTRS,
    QDRANT_QUANTIZATION_INT8,
    QdrantConfig,
    build_collection_alias,
    build_collection_name,
)

logger = logging.getLogger(__name__)

#: Schema version of the artifact collection. Bump it (and only it) when the
#: vector/payload shape changes; readers reach the collection via the alias.
ARTIFACT_COLLECTION_VERSION = 2

#: Name of the dense (embedding) vector inside the v2 artifact collection.
DENSE_VECTOR_NAME = "dense"

#: Name of the BM25 sparse vector inside the v2 artifact collection.
SPARSE_VECTOR_NAME = "bm25"

#: Payload fields indexed as KEYWORD. The three UUID-bearing fields
#: (``tenant_id``, ``workspace_id``, ``entity_id``) are stored as their string
#: form, which is exactly what the payload filters compare against (T-A2-2).
PAYLOAD_INDEX_FIELDS: tuple[str, ...] = (
    "tenant_id",
    "workspace_id",
    "entity_id",
    "entity_type",
    "point_kind",
)

#: Quantile of the int8 scalar quantizer -- Qdrant's recommended default for
#: cosine search (keeps the score tail exact).
QUANTIZATION_QUANTILE = 0.99


def resolve_artifact_qdrant_config() -> QdrantConfig:
    """Resolve the effective Qdrant config (DB override over env), lazily.

    Delegates to ``application.vector_port._effective_qdrant_config``: there is
    exactly ONE effective-config resolver (the frozen "which Qdrant does the
    backend talk to" seam, DB override over env, degrading to the env-only
    resolver when ``memory`` is not importable). Duplicating that resolution in
    a second module would let provisioning and querying drift apart on a
    security-relevant setting. Behaviour is identical -- the same fallback chain,
    in the same order -- and the import stays lazy so this module remains
    importable without the optional stack.
    """
    from application.vector_port import (  # lazy: single resolver, no fork
        _effective_qdrant_config,
    )

    return _effective_qdrant_config()


def _dense_quantization(models: Any, config: QdrantConfig) -> Any:
    """The int8 quantization config, or ``None`` when quantization is off."""
    if config.quantization != QDRANT_QUANTIZATION_INT8:
        return None
    return models.ScalarQuantization(
        scalar=models.ScalarQuantizationConfig(
            type=models.ScalarType.INT8,
            quantile=QUANTIZATION_QUANTILE,
            always_ram=True,
        )
    )


def _payload_index_fields(collection_info: Any) -> set[str]:
    """The payload fields that already have an index, per a ``CollectionInfo``."""
    schema = getattr(collection_info, "payload_schema", None) or {}
    return set(schema)


def _assert_existing_dimension(collection_info: Any, config: QdrantConfig) -> None:
    """Fail loud when an existing collection was built at another vector width.

    Applies to every path that ends up with an existing ``..._artifacts_v2``
    collection -- the reuse path and the tolerated create race alike. A
    collection created under a different ``EMBEDDING_VECTOR_DIMENSIONS`` would
    accept the upsert and then return meaningless scores, so a drift is a
    configuration error (ADR-020 §6), never a warning. Reuses the guard the
    memory backend already applies rather than re-implementing it:
    ``_collection_dimension`` already tolerates the named vector dict shape this
    v2 collection uses. Imported lazily for the same reason as
    :func:`resolve_artifact_qdrant_config`.
    """
    from memory.qdrant_backend import (  # lazy: shared dimension guard
        _collection_dimension,
        assert_collection_dimension,
    )

    assert_collection_dimension(_collection_dimension(collection_info), config.vector_dimensions)


def alias_target(client: Any, alias: str) -> str | None:
    """The collection *alias* currently points at, or ``None`` when unset.

    Public because :mod:`application.artifact_indexer` needs the same answer
    when it drops and rebuilds a collection; a second copy would let the two
    provisioning paths disagree about which collection an alias points at.
    """
    aliases = {
        entry.alias_name: entry.collection_name
        for entry in (getattr(client.get_aliases(), "aliases", None) or [])
    }
    return aliases.get(alias)


def _point_alias_at(client: Any, models: Any, alias: str, collection_name: str) -> None:
    """Point *alias* at *collection_name* idempotently and atomically.

    Qdrant rejects creating an alias that already exists, so moving a stale one
    is a delete+create in ONE ``update_collection_aliases`` call -- never a
    window in which readers see no alias. The target collection is never
    touched (no drop, no recreate).
    """
    current = alias_target(client, alias)
    if current == collection_name:
        return

    operations: list[Any] = []
    if current is not None:
        operations.append(
            models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias))
        )
    operations.append(
        models.CreateAliasOperation(
            create_alias=models.CreateAlias(
                collection_name=collection_name,
                alias_name=alias,
            )
        )
    )
    try:
        client.update_collection_aliases(change_aliases_operations=operations)
    except Exception:
        # Same start-up race as the collection create above: two workers can both
        # read "no alias" and both try to create it, and the loser gets Qdrant's
        # "alias already exists". Only an alias that now points at
        # *collection_name* makes the error benign -- anything else (including a
        # concurrent worker that pointed it somewhere else) is re-raised
        # unchanged, so a real alias misconfiguration stays loud.
        if alias_target(client, alias) != collection_name:
            raise
        logger.debug("qdrant artifact alias %s was pointed concurrently", alias)
    else:
        logger.info("pointed qdrant artifact alias %s at %s", alias, collection_name)


def ensure_artifact_collection(
    client: Any,
    tenant_id: UUID | str,
    workspace_id: UUID | str,
    *,
    config: QdrantConfig | None = None,
    models_module: Any = None,
) -> str:
    """Create (or reuse) the v2 artifact collection and point its alias at it.

    Idempotent: calling it twice leaves one collection, the same five payload
    indexes and one alias, and never destroys vectors already indexed.

    Args:
        client: A ``QdrantClient`` (or a duck-typed double in tests).
        tenant_id: Owning tenant UUID. Validated by
            :func:`build_collection_name` -- the isolation boundary.
        workspace_id: Owning workspace UUID (Strategy A: one collection per
            workspace).
        config: Effective Qdrant config; resolved from the DB override/env when
            omitted.
        models_module: ``qdrant_client.models`` override (test seam).

    Returns:
        The v2 collection name (``..._artifacts_v2``).

    Raises:
        ValueError: If the tenant/workspace id is missing or not UUID-shaped.
        ImproperlyConfigured: When the collection already exists at a vector
            width other than ``config.vector_dimensions`` (ADR-020 §6: a drift
            fails loud instead of degrading search scores).
        Exception: Any Qdrant error that did not leave a usable collection
            behind (e.g. an unreachable server) propagates unchanged.
    """
    config = config if config is not None else resolve_artifact_qdrant_config()
    models = models_module
    if models is None:
        from qdrant_client import models  # qdrant-client; lazy (optional dependency)

    collection_name = build_collection_name(
        config.collection_prefix,
        tenant_id,
        workspace_id=workspace_id,
        scope="workspace",
        artifacts=True,
        version=ARTIFACT_COLLECTION_VERSION,
    )
    alias = build_collection_alias(
        config.collection_prefix,
        tenant_id,
        workspace_id=workspace_id,
        scope="workspace",
    )

    if not client.collection_exists(collection_name):
        dense: dict[str, Any] = {
            "size": config.vector_dimensions,
            "distance": getattr(
                models.Distance, QDRANT_DISTANCE_ATTRS.get(config.distance, "COSINE")
            ),
            "hnsw_config": models.HnswConfigDiff(
                m=config.hnsw_m, ef_construct=config.hnsw_ef_construct
            ),
        }
        quantization = _dense_quantization(models, config)
        if quantization is not None:
            dense["quantization_config"] = quantization
        try:
            client.create_collection(
                collection_name=collection_name,
                vectors_config={DENSE_VECTOR_NAME: models.VectorParams(**dense)},
                sparse_vectors_config={
                    SPARSE_VECTOR_NAME: models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
        except Exception:
            # Provisioning also runs from every worker at start-up, so two of
            # them can race here. Only a collection that another caller just
            # created makes the error benign -- anything else (unreachable
            # server, permission error) is re-raised unchanged.
            if not client.collection_exists(collection_name):
                raise
            logger.debug("qdrant artifact collection %s was created concurrently", collection_name)
        else:
            logger.info("created qdrant artifact collection %s (alias=%s)", collection_name, alias)

    # One fetch, one guard, for BOTH paths. A reused collection is never dropped
    # or recreated (it may already hold vectors), but an existing collection
    # built at another width must fail loud now rather than surface much later as
    # meaningless scores or failed upserts. The tolerated create race is guarded
    # for the same reason: the collection that won it was provisioned by another
    # caller and may itself be at the wrong width, so skipping the check there
    # would leave exactly the path this guard exists for unchecked.
    info = client.get_collection(collection_name)
    _assert_existing_dimension(info, config)

    existing_fields = _payload_index_fields(info)
    for field_name in PAYLOAD_INDEX_FIELDS:
        if field_name in existing_fields:
            continue
        client.create_payload_index(
            collection_name=collection_name,
            field_name=field_name,
            field_schema=models.PayloadSchemaType.KEYWORD,
        )

    _point_alias_at(client, models, alias, collection_name)
    return collection_name

class QdrantWriteStore:
    """Qdrant implementation of the artifact write port.

    Lives here because it shares provisioning with :func:`ensure_artifact_collection`
    (collection names, the ``..._artifacts_live`` alias, payload indexes). The
    neutral ``VectorRecord`` comes from :mod:`application.vector_write_store`;
    this class maps it onto a Qdrant point with a named dense vector plus the
    server-side ``qdrant/bm25`` sparse vector.

    ``client`` and ``models_module`` are test/seam overrides. The client is
    built lazily from the effective config when omitted, so importing this
    module never requires the optional ``qdrant_client`` package.
    """

    name = "qdrant"
    available = True

    def __init__(
        self,
        client: Any = None,
        *,
        config: QdrantConfig | None = None,
        models_module: Any = None,
    ) -> None:
        self._client = client
        self._config = config
        self._models_module = models_module
        self._ensured: set[tuple[str, str]] = set()

    # -- lazy seams ---------------------------------------------------------
    def _models(self) -> Any:
        if self._models_module is None:
            from qdrant_client import models  # lazy: optional dependency

            self._models_module = models
        return self._models_module

    def _client_or_build(self) -> Any:
        if self._client is None:
            from qdrant_client import QdrantClient  # lazy: optional dependency

            config = self._config or resolve_artifact_qdrant_config()
            self._client = QdrantClient(
                url=config.base_url,
                api_key=config.api_key,
                timeout=config.timeout,
                prefer_grpc=config.prefer_grpc,
            )
        return self._client

    def _config_or_resolve(self) -> QdrantConfig:
        if self._config is None:
            self._config = resolve_artifact_qdrant_config()
        return self._config

    def _collection_name(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> str:
        config = self._config_or_resolve()
        return build_collection_name(
            config.collection_prefix,
            tenant_id,
            workspace_id=workspace_id,
            scope="workspace",
            artifacts=True,
            version=ARTIFACT_COLLECTION_VERSION,
        )

    # -- VectorWriteStore ---------------------------------------------------
    def ensure_workspace(
        self, tenant_id: UUID | str, workspace_id: UUID | str, *, dry_run: bool = False
    ) -> str:
        config = self._config_or_resolve()
        handle = self._collection_name(tenant_id, workspace_id)
        if dry_run:
            # Provisioning is a Qdrant write: a dry run addresses the name only.
            return handle
        key = (str(tenant_id), str(workspace_id))
        if key not in self._ensured:
            ensure_artifact_collection(
                self._client_or_build(),
                tenant_id,
                workspace_id,
                config=config,
                models_module=self._models(),
            )
            self._ensured.add(key)
        return handle

    def read_signature(self, handle: str, entity_id: UUID) -> dict[str, Any] | None:
        client = self._client_or_build()
        if not client.collection_exists(handle):
            return None
        records = client.retrieve(collection_name=handle, ids=[str(entity_id)])
        payload = getattr(records[0], "payload", None) if records else None
        return payload if isinstance(payload, dict) else None

    def upsert(self, handle: str, record: VectorRecord) -> None:
        models = self._models()
        self._client_or_build().upsert(
            collection_name=handle,
            points=[
                models.PointStruct(
                    id=str(record.entity_id),
                    vector={
                        DENSE_VECTOR_NAME: record.dense,
                        SPARSE_VECTOR_NAME: models.Document(
                            text=record.text, model="qdrant/bm25"
                        ),
                    },
                    payload=record.payload,
                )
            ],
            wait=True,
        )

    def delete(self, handle: str, entity_id: UUID) -> None:
        models = self._models()
        self._client_or_build().delete(
            collection_name=handle,
            points_selector=models.PointIdsList(points=[str(entity_id)]),
            wait=True,
        )

    def recreate_workspace(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> str:
        client = self._client_or_build()
        config = self._config_or_resolve()
        models = self._models()
        collection = self._collection_name(tenant_id, workspace_id)
        alias = build_collection_alias(
            config.collection_prefix,
            tenant_id,
            workspace_id=workspace_id,
            scope="workspace",
        )
        if client.collection_exists(collection):
            if alias_target(client, alias) == collection:
                client.update_collection_aliases(
                    change_aliases_operations=[
                        models.DeleteAliasOperation(
                            delete_alias=models.DeleteAlias(alias_name=alias)
                        )
                    ]
                )
            client.delete_collection(collection_name=collection)
        # A rebuilt collection is provisioned on the next ensure; drop the cache
        # entry so this instance does not believe the old one is still usable.
        self._ensured.discard((str(tenant_id), str(workspace_id)))
        return ensure_artifact_collection(
            client, tenant_id, workspace_id, config=config, models_module=models
        )


class QdrantIndexInspector:
    """Read-only Qdrant inspection behind the neutral completeness contract.

    Issue #2738: the completeness SLO and the reconcile planner need, per
    workspace collection, the exact point-id/payload set (to compute the
    missing/drifted gap), a cheap point count and the sparse-vector readiness
    the hybrid query depends on. This class is the ONLY place that knows the
    physical v2 collection name and the Qdrant scroll/count/get_collection
    calls -- the neutral :mod:`application.artifact_index_completeness` service
    speaks only primitive tuples.

    Like :class:`QdrantWriteStore`, ``client``/``config`` are test seams and
    ``qdrant_client`` is imported lazily, so importing this module stays safe
    without the optional package.
    """

    name = "qdrant"

    #: Scroll page size; one page is one Qdrant round trip.
    DEFAULT_SCROLL_BATCH = 512

    def __init__(
        self,
        client: Any = None,
        *,
        config: QdrantConfig | None = None,
    ) -> None:
        self._client = client
        self._config = config

    def _client_or_build(self) -> Any:
        if self._client is None:
            from qdrant_client import QdrantClient  # lazy: optional dependency

            config = self._config or resolve_artifact_qdrant_config()
            self._client = QdrantClient(
                url=config.base_url,
                api_key=config.api_key,
                timeout=config.timeout,
                prefer_grpc=config.prefer_grpc,
            )
        return self._client

    def _config_or_resolve(self) -> QdrantConfig:
        if self._config is None:
            self._config = resolve_artifact_qdrant_config()
        return self._config

    def collection_name(self, tenant_id: UUID | str, workspace_id: UUID | str) -> str:
        """Physical versioned artifact collection for one workspace."""
        config = self._config_or_resolve()
        return build_collection_name(
            config.collection_prefix,
            tenant_id,
            workspace_id=workspace_id,
            scope="workspace",
            artifacts=True,
            version=ARTIFACT_COLLECTION_VERSION,
        )

    def collection_exists(self, tenant_id: UUID | str, workspace_id: UUID | str) -> bool:
        """Whether the physical collection exists (never raises for a miss)."""
        name = self.collection_name(tenant_id, workspace_id)
        return bool(self._client_or_build().collection_exists(name))

    def points_count_metadata(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> int | None:
        """Approximate point count from collection metadata, or ``None``.

        ``points_count`` is Qdrant's eventually-consistent metadata counter;
        the exact gap computation uses :meth:`iter_points` instead.
        """
        name = self.collection_name(tenant_id, workspace_id)
        try:
            info = self._client_or_build().get_collection(collection_name=name)
        except Exception:  # noqa: BLE001 - inspection must stay best-effort
            return None
        value = getattr(info, "points_count", None)
        return int(value) if value is not None else None

    def count_points_exact(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> int:
        """Exact point count via the count API."""
        name = self.collection_name(tenant_id, workspace_id)
        response = self._client_or_build().count(collection_name=name, exact=True)
        return int(getattr(response, "count", 0) or 0)

    def sparse_ready(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> bool | None:
        """Whether the collection declares the ``bm25`` sparse vector.

        Returns ``None`` when the collection cannot be read (unknown), so the
        caller can distinguish "not configured" (``False``) from "probe
        failed" (``None``).
        """
        name = self.collection_name(tenant_id, workspace_id)
        try:
            info = self._client_or_build().get_collection(collection_name=name)
        except Exception:  # noqa: BLE001 - best-effort diagnostic
            return None
        params = getattr(getattr(info, "config", None), "params", None)
        sparse_vectors = getattr(params, "sparse_vectors", None) or {}
        return SPARSE_VECTOR_NAME in sparse_vectors

    def collection_overview(
        self, tenant_id: UUID | str, workspace_id: UUID | str
    ) -> dict[str, Any]:
        """One round trip: existence, approximate count and sparse readiness.

        Returns a plain dict so the neutral completeness service needs no
        Qdrant model types. ``exists=False`` short-circuits the metadata call.
        """
        name = self.collection_name(tenant_id, workspace_id)
        client = self._client_or_build()
        if not bool(client.collection_exists(name)):
            return {"exists": False, "points_count": None, "sparse_ready": None}
        try:
            info = client.get_collection(collection_name=name)
        except Exception:  # noqa: BLE001 - overview is best-effort
            return {"exists": True, "points_count": None, "sparse_ready": None}
        params = getattr(getattr(info, "config", None), "params", None)
        sparse_vectors = getattr(params, "sparse_vectors", None) or {}
        points = getattr(info, "points_count", None)
        return {
            "exists": True,
            "points_count": int(points) if points is not None else None,
            "sparse_ready": SPARSE_VECTOR_NAME in sparse_vectors,
        }

    def iter_points(
        self,
        tenant_id: UUID | str,
        workspace_id: UUID | str,
        *,
        batch_size: int = DEFAULT_SCROLL_BATCH,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield ``(point_id, payload)`` for every point in the collection.

        Pages through ``scroll`` with the client's ``next_page_offset``; a
        caller can stop early without losing server-side state (the scroll is
        stateless). A missing collection yields nothing rather than raising.
        """
        name = self.collection_name(tenant_id, workspace_id)
        client = self._client_or_build()
        if not bool(client.collection_exists(name)):
            return
        offset: Any = None
        while True:
            records, next_offset = client.scroll(
                collection_name=name,
                limit=max(1, int(batch_size)),
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for record in records or []:
                payload = getattr(record, "payload", None)
                yield str(getattr(record, "id", "")), (
                    payload if isinstance(payload, dict) else {}
                )
            if next_offset is None:
                break
            offset = next_offset


@register_write_store_factory("qdrant")
def _build_qdrant_write_store() -> QdrantWriteStore:
    """Factory the backend registry resolves for the ``qdrant`` plugin."""
    return QdrantWriteStore()


@register_index_inspector_factory("qdrant")
def _build_qdrant_index_inspector() -> QdrantIndexInspector:
    """Inspector factory the completeness service resolves for ``qdrant``."""
    return QdrantIndexInspector()
