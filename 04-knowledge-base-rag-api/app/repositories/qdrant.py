"""Own Qdrant collection schema, point writes, and pre-publication verification."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from qdrant_client import AsyncQdrantClient, models

from app.constants import BM25_MODEL_NAME, DENSE_VECTOR_NAME, SPARSE_VECTOR_NAME
from app.indexing.errors import IndexConflictError, IndexUnavailable, IndexValidationError
from app.indexing.models import IndexPoint, IndexVerification
from app.retrieval.lifecycle import utc_now
from app.retrieval.models import RankedHit, ScoreType
from app.texts.indexing import (
    INDEX_ALIAS_TARGET_MISSING,
    INDEX_ALIAS_UPDATE_FAILED,
    INDEX_COLLECTION_EXISTS,
    INDEX_COLLECTION_SCHEMA_INVALID,
    INDEX_GENERATION_PAYLOAD_INVALID,
    INDEX_POINT_COUNT_INVALID,
    INDEX_POINT_HASH_INVALID,
    INDEX_POINT_SAMPLE_INVALID,
    INDEX_TRANSPORT_UNAVAILABLE,
    INDEX_UPSERT_BATCH_SIZE_INVALID,
    INDEX_VECTOR_DIMENSIONS_INVALID,
)
from app.texts.retrieval import RETRIEVAL_QUERY_EMPTY, RETRIEVAL_SEARCH_FAILED

_SPARSE_TERM = re.compile(r"[A-Za-z0-9]")


def _sparse_query_has_terms(text: str) -> bool:
    """Return True when BM25 text retains at least one alphanumeric token.

    Stopword-only or punctuation-only queries are a typed empty sparse case:
    skip the branch with zero hits instead of calling the server.
    """
    return bool(_SPARSE_TERM.search(text))


def _is_index_transport_error(error: BaseException) -> bool:
    """Return whether an SDK/OS failure indicates index unavailability."""
    if isinstance(error, (ConnectionError, TimeoutError, OSError)):
        return True
    name = type(error).__name__.lower()
    if any(
        token in name
        for token in ("connect", "timeout", "transport", "unavailable", "responsehandling")
    ):
        return True
    message = str(error).lower()
    return any(
        token in message
        for token in (
            "connection refused",
            "connect error",
            "timed out",
            "timeout",
            "temporarily unavailable",
            "server disconnected",
            "name or service not known",
            "nodename nor servname",
            "failed to establish a new connection",
        )
    )


def _reraise_index_error(error: BaseException) -> None:
    """Map transport failures to IndexUnavailable; leave others to the caller."""
    if _is_index_transport_error(error):
        raise IndexUnavailable(INDEX_TRANSPORT_UNAVAILABLE) from error


_PAYLOAD_INDEXES: tuple[tuple[str, models.PayloadSchemaType], ...] = (
    ("generation_id", models.PayloadSchemaType.UUID),
    ("document_id", models.PayloadSchemaType.KEYWORD),
    ("section_id", models.PayloadSchemaType.UUID),
    ("heading_path", models.PayloadSchemaType.KEYWORD),
    ("language", models.PayloadSchemaType.KEYWORD),
    ("authority", models.PayloadSchemaType.KEYWORD),
    ("topics", models.PayloadSchemaType.KEYWORD),
    ("structure_type", models.PayloadSchemaType.KEYWORD),
    ("content_hash", models.PayloadSchemaType.KEYWORD),
    ("effective_from", models.PayloadSchemaType.DATETIME),
    ("effective_to", models.PayloadSchemaType.DATETIME),
)


class QdrantClient(Protocol):
    """Describe only SDK operations required by the index repository."""

    async def collection_exists(self, collection_name: str) -> bool:
        """Return whether the collection name is already occupied."""
        ...

    async def create_collection(
        self,
        collection_name: str,
        vectors_config: dict[str, models.VectorParams],
        *,
        sparse_vectors_config: dict[str, models.SparseVectorParams],
    ) -> bool:
        """Create the immutable dense and sparse vector schema."""
        ...

    async def delete_collection(self, collection_name: str) -> bool:
        """Remove one immutable generation collection after retention prune."""
        ...

    async def create_payload_index(
        self,
        collection_name: str,
        field_name: str,
        field_schema: models.PayloadSchemaType,
        *,
        wait: bool,
    ) -> models.UpdateResult:
        """Create one filter index and wait for it to become durable."""
        ...

    async def upsert(
        self,
        collection_name: str,
        points: Sequence[models.PointStruct],
        *,
        wait: bool,
    ) -> models.UpdateResult:
        """Write one bounded point batch and wait for acknowledgement."""
        ...

    async def retrieve(
        self,
        collection_name: str,
        ids: Sequence[Any],
        with_payload: Any = True,
        with_vectors: Any = False,
    ) -> list[Any]:
        """Read selected points for identity and hash verification."""
        ...

    async def get_collection(
        self,
        collection_name: str,
    ) -> models.CollectionInfo:
        """Return effective collection configuration."""
        ...

    async def count(
        self,
        collection_name: str,
        *,
        count_filter: models.Filter | None = None,
        exact: bool,
    ) -> models.CountResult:
        """Count all or generation-filtered points exactly."""
        ...

    async def get_aliases(self) -> models.CollectionsAliasesResponse:
        """Return all collection aliases visible to this Qdrant service."""
        ...

    async def update_collection_aliases(
        self,
        change_aliases_operations: Sequence[models.AliasOperations],
    ) -> bool:
        """Apply one atomic alias change set."""
        ...

    async def query_points(
        self,
        collection_name: str,
        *,
        query: Any = None,
        using: str | None = None,
        prefetch: Any = None,
        query_filter: Any = None,
        limit: int = 10,
        with_payload: Any = True,
        with_vectors: Any = False,
        search_params: Any = None,
        **kwargs: Any,
    ) -> Any:
        """Execute dense, sparse, or fused hybrid search against one collection."""
        ...


def create_qdrant_client(
    url: str,
    timeout_seconds: int,
    *,
    api_key: str | None = None,
) -> AsyncQdrantClient:
    """Create one reusable asynchronous HTTP client without opening a request."""
    return AsyncQdrantClient(
        url=url,
        api_key=api_key,
        timeout=timeout_seconds,
        prefer_grpc=False,
    )


class QdrantIndexRepository:
    """Manage immutable generation collections through the Qdrant SDK boundary."""

    def __init__(
        self,
        client: QdrantClient,
        *,
        upsert_batch_size: int = 128,
    ) -> None:
        """Retain the client and enforce bounded point writes."""
        if upsert_batch_size < 1 or upsert_batch_size > 1024:
            raise ValueError(INDEX_UPSERT_BATCH_SIZE_INVALID)

        self._client = client
        self._upsert_batch_size = upsert_batch_size

    async def create_generation_collection(
        self,
        collection_name: str,
        dimensions: int,
    ) -> None:
        """Create named dense/BM25 vectors and filter indexes without overwriting data."""
        if dimensions < 1:
            raise IndexValidationError(INDEX_COLLECTION_SCHEMA_INVALID)

        if await self._client.collection_exists(collection_name):
            raise IndexConflictError(INDEX_COLLECTION_EXISTS)

        created = await self._client.create_collection(
            collection_name,
            {
                DENSE_VECTOR_NAME: models.VectorParams(
                    size=dimensions,
                    distance=models.Distance.COSINE,
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: models.SparseVectorParams(
                    modifier=models.Modifier.IDF,
                )
            },
        )
        if not created:
            raise IndexConflictError(INDEX_COLLECTION_EXISTS)

        for field_name, field_schema in _PAYLOAD_INDEXES:
            await self._client.create_payload_index(
                collection_name,
                field_name,
                field_schema,
                wait=True,
            )

    async def generation_collection_exists(self, collection_name: str) -> bool:
        """Expose existence checks without leaking the Qdrant client to services."""
        return await self._client.collection_exists(collection_name)

    async def delete_generation_collection(self, collection_name: str) -> None:
        """Delete one generation collection after prune eligibility checks."""
        if await self.generation_collection_exists(collection_name):
            await self._client.delete_collection(collection_name)

    async def upsert_points(
        self,
        collection_name: str,
        points: Sequence[IndexPoint],
        *,
        dimensions: int,
    ) -> None:
        """Write validated points in bounded batches using server-side BM25 inference."""
        if any(len(point.dense_vector) != dimensions for point in points):
            raise IndexValidationError(INDEX_VECTOR_DIMENSIONS_INVALID)

        for start in range(0, len(points), self._upsert_batch_size):
            batch = points[start : start + self._upsert_batch_size]
            await self._client.upsert(
                collection_name,
                [self._stored_point(point) for point in batch],
                wait=True,
            )

    async def get_alias_target(
        self,
        alias_name: str,
    ) -> str | None:
        """Return the collection currently addressed by an alias, if one exists."""
        try:
            response = await self._client.get_aliases()
        except Exception as error:
            _reraise_index_error(error)
            raise

        return next(
            (alias.collection_name for alias in response.aliases if alias.alias_name == alias_name),
            None,
        )

    async def switch_alias(
        self,
        alias_name: str,
        collection_name: str,
    ) -> str | None:
        """Atomically move an alias to an existing immutable generation collection."""
        if not await self._client.collection_exists(collection_name):
            raise IndexValidationError(INDEX_ALIAS_TARGET_MISSING)

        previous = await self.get_alias_target(alias_name)
        if previous == collection_name:
            return previous

        operations: list[models.AliasOperations] = []

        if previous is not None:
            operations.append(
                models.DeleteAliasOperation(
                    delete_alias=models.DeleteAlias(
                        alias_name=alias_name,
                    )
                )
            )

        operations.append(
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(
                    collection_name=collection_name,
                    alias_name=alias_name,
                )
            )
        )

        if not await self._client.update_collection_aliases(operations):
            raise IndexConflictError(INDEX_ALIAS_UPDATE_FAILED)

        return previous

    async def remove_alias(
        self,
        alias_name: str,
    ) -> str | None:
        """Remove an alias atomically while retaining its immutable collection."""
        previous = await self.get_alias_target(alias_name)
        if previous is None:
            return None

        updated = await self._client.update_collection_aliases(
            [
                models.DeleteAliasOperation(
                    delete_alias=models.DeleteAlias(
                        alias_name=alias_name,
                    )
                )
            ]
        )
        if not updated:
            raise IndexConflictError(INDEX_ALIAS_UPDATE_FAILED)

        return previous

    async def verify_generation_collection(
        self,
        collection_name: str,
        *,
        dimensions: int,
        generation_id: UUID,
        expected_points: int,
        sample_points: Sequence[IndexPoint] = (),
    ) -> IndexVerification:
        """Require schema, counts, generation filter, and optional sample identities."""
        info = await self._client.get_collection(collection_name)
        vectors = info.config.params.vectors
        sparse_vectors = info.config.params.sparse_vectors

        dense = vectors.get(DENSE_VECTOR_NAME) if isinstance(vectors, dict) else None
        sparse = sparse_vectors.get(SPARSE_VECTOR_NAME) if sparse_vectors else None

        if (
            dense is None
            or dense.size != dimensions
            or dense.distance is not models.Distance.COSINE
            or sparse is None
            or sparse.modifier is not models.Modifier.IDF
            or not all(field in info.payload_schema for field, _schema in _PAYLOAD_INDEXES)
        ):
            raise IndexValidationError(INDEX_COLLECTION_SCHEMA_INVALID)

        total = await self._client.count(
            collection_name,
            exact=True,
        )
        if total.count != expected_points:
            raise IndexValidationError(INDEX_POINT_COUNT_INVALID)

        matching = await self._client.count(
            collection_name,
            count_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="generation_id",
                        match=models.MatchValue(
                            value=str(generation_id),
                        ),
                    )
                ]
            ),
            exact=True,
        )
        if matching.count != total.count:
            raise IndexValidationError(INDEX_GENERATION_PAYLOAD_INVALID)

        if sample_points:
            await self._verify_sample_points(collection_name, sample_points, generation_id)

        return IndexVerification(
            collection_name=collection_name,
            dimensions=dimensions,
            points_count=total.count,
            generation_id=generation_id,
        )

    async def _verify_sample_points(
        self,
        collection_name: str,
        sample_points: Sequence[IndexPoint],
        generation_id: UUID,
    ) -> None:
        """Confirm retrieved IDs, generation scope, and content hashes match."""
        records = await self._client.retrieve(
            collection_name,
            [point.id for point in sample_points],
            with_payload=True,
            with_vectors=False,
        )
        by_id = {str(record.id): record for record in records}
        for point in sample_points:
            record = by_id.get(str(point.id))
            if record is None or record.payload is None:
                raise IndexValidationError(INDEX_POINT_SAMPLE_INVALID)

            payload: dict[str, Any] = dict(record.payload)
            if str(payload.get("generation_id")) != str(generation_id):
                raise IndexValidationError(INDEX_GENERATION_PAYLOAD_INVALID)
            if str(payload.get("chunk_id")) != str(point.id):
                raise IndexValidationError(INDEX_POINT_SAMPLE_INVALID)
            if payload.get("content_hash") != point.payload.content_hash:
                raise IndexValidationError(INDEX_POINT_HASH_INVALID)

    async def search_dense(
        self,
        collection_name: str,
        *,
        vector: Sequence[float],
        generation_id: UUID,
        limit: int,
        exact: bool = True,
        as_of: datetime | None = None,
    ) -> tuple[RankedHit, ...]:
        """Rank generation-scoped points by dense similarity."""
        if limit < 1:
            return ()
        try:
            response = await self._client.query_points(
                collection_name,
                query=list(vector),
                using=DENSE_VECTOR_NAME,
                query_filter=self._search_filter(generation_id, as_of=as_of),
                limit=limit,
                with_payload=True,
                with_vectors=False,
                search_params=models.SearchParams(exact=exact),
            )
        except Exception as error:
            _reraise_index_error(error)
            raise IndexValidationError(RETRIEVAL_SEARCH_FAILED) from error
        return tuple(self._ranked_hit(point, ScoreType.DENSE) for point in response.points)

    async def search_sparse(
        self,
        collection_name: str,
        *,
        text: str,
        generation_id: UUID,
        limit: int,
        as_of: datetime | None = None,
    ) -> tuple[RankedHit, ...]:
        """Rank generation-scoped points by server-side BM25 inference."""
        if limit < 1:
            return ()
        if not text.strip():
            raise IndexValidationError(RETRIEVAL_QUERY_EMPTY)
        if not _sparse_query_has_terms(text):
            return ()
        try:
            response = await self._client.query_points(
                collection_name,
                query=models.Document(text=text, model=BM25_MODEL_NAME),
                using=SPARSE_VECTOR_NAME,
                query_filter=self._search_filter(generation_id, as_of=as_of),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as error:
            _reraise_index_error(error)
            raise IndexValidationError(RETRIEVAL_SEARCH_FAILED) from error
        return tuple(self._ranked_hit(point, ScoreType.SPARSE) for point in response.points)

    async def search_hybrid(
        self,
        collection_name: str,
        *,
        vector: Sequence[float],
        sparse_text: str,
        generation_id: UUID,
        dense_prefetch: int,
        sparse_prefetch: int,
        fused_limit: int,
        exact: bool = True,
        as_of: datetime | None = None,
    ) -> tuple[RankedHit, ...]:
        """Fuse dense and BM25 prefetches with RRF under a generation filter."""
        if fused_limit < 1:
            return ()
        sparse_query = sparse_text.strip()
        generation_filter = self._search_filter(generation_id, as_of=as_of)
        prefetch: list[models.Prefetch] = [
            models.Prefetch(
                query=list(vector),
                using=DENSE_VECTOR_NAME,
                filter=generation_filter,
                params=models.SearchParams(exact=exact),
                limit=max(1, dense_prefetch),
            )
        ]
        if sparse_query and _sparse_query_has_terms(sparse_query):
            prefetch.append(
                models.Prefetch(
                    query=models.Document(text=sparse_query, model=BM25_MODEL_NAME),
                    using=SPARSE_VECTOR_NAME,
                    filter=generation_filter,
                    limit=max(1, sparse_prefetch),
                )
            )
        try:
            if len(prefetch) == 1:
                response = await self._client.query_points(
                    collection_name,
                    query=list(vector),
                    using=DENSE_VECTOR_NAME,
                    query_filter=generation_filter,
                    limit=fused_limit,
                    with_payload=True,
                    with_vectors=False,
                    search_params=models.SearchParams(exact=exact),
                )
                score_type = ScoreType.DENSE
            else:
                response = await self._client.query_points(
                    collection_name,
                    prefetch=prefetch,
                    query=models.RrfQuery(rrf=models.Rrf()),
                    query_filter=generation_filter,
                    limit=fused_limit,
                    with_payload=True,
                    with_vectors=False,
                )
                score_type = ScoreType.RRF
        except Exception as error:
            _reraise_index_error(error)
            raise IndexValidationError(RETRIEVAL_SEARCH_FAILED) from error
        return tuple(self._ranked_hit(point, score_type) for point in response.points)

    def _search_filter(
        self,
        generation_id: UUID,
        *,
        as_of: datetime | None = None,
    ) -> models.Filter:
        """Require active-generation points whose effective window covers as_of."""
        instant = as_of or utc_now()
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        as_of_value = instant.isoformat().replace("+00:00", "Z")
        open_ended_or_not_expired = models.Filter(
            min_should=models.MinShould(
                conditions=[
                    models.IsNullCondition(
                        is_null=models.PayloadField(key="effective_to"),
                    ),
                    models.FieldCondition(
                        key="effective_to",
                        range=models.DatetimeRange(gt=as_of_value),
                    ),
                ],
                min_count=1,
            )
        )
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="generation_id",
                    match=models.MatchValue(value=str(generation_id)),
                ),
                models.FieldCondition(
                    key="effective_from",
                    range=models.DatetimeRange(lte=as_of_value),
                ),
                open_ended_or_not_expired,
            ],
        )

    def _ranked_hit(self, point: Any, score_type: ScoreType) -> RankedHit:
        """Map one Qdrant scored point into a storage-independent hit DTO."""
        payload = dict(point.payload or {})
        chunk_id = UUID(str(payload.get("chunk_id", point.id)))
        heading = payload.get("heading_path") or ()
        if isinstance(heading, list):
            heading_path = tuple(str(item) for item in heading)
        elif isinstance(heading, tuple):
            heading_path = tuple(str(item) for item in heading)
        else:
            heading_path = ()
        effective_from = payload.get("effective_from")
        effective_to = payload.get("effective_to")
        return RankedHit(
            chunk_id=chunk_id,
            score=float(point.score or 0.0),
            score_type=score_type,
            generation_id=UUID(str(payload["generation_id"])),
            document_id=str(payload["document_id"]),
            document_version=str(payload["document_version"]),
            section_id=UUID(str(payload["section_id"])),
            section_anchor=str(payload["section_anchor"]),
            heading_path=heading_path,
            parent_chunk_id=(
                UUID(str(payload["parent_chunk_id"]))
                if payload.get("parent_chunk_id") is not None
                else None
            ),
            previous_chunk_id=(
                UUID(str(payload["previous_chunk_id"]))
                if payload.get("previous_chunk_id") is not None
                else None
            ),
            next_chunk_id=(
                UUID(str(payload["next_chunk_id"]))
                if payload.get("next_chunk_id") is not None
                else None
            ),
            authority=str(payload["authority"]),
            content_hash=str(payload["content_hash"]),
            start_offset=int(payload["start_offset"]),
            end_offset=int(payload["end_offset"]),
            is_exception=bool(payload.get("is_exception", False)),
            effective_from=(
                datetime.fromisoformat(str(effective_from).replace("Z", "+00:00"))
                if effective_from is not None
                else None
            ),
            effective_to=(
                datetime.fromisoformat(str(effective_to).replace("Z", "+00:00"))
                if effective_to is not None
                else None
            ),
        )

    def _stored_point(
        self,
        point: IndexPoint,
    ) -> models.PointStruct:
        """Convert the storage-independent DTO into one named-vector point."""
        return models.PointStruct(
            id=point.id,
            vector={
                DENSE_VECTOR_NAME: list(point.dense_vector),
                SPARSE_VECTOR_NAME: models.Document(
                    text=point.sparse_text,
                    model=BM25_MODEL_NAME,
                ),
            },
            payload=point.payload.model_dump(mode="json"),
        )
