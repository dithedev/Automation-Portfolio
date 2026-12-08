"""Verify storage-independent point mapping and bounded Qdrant repository writes."""

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from qdrant_client import models

from app.constants import BM25_MODEL_NAME, DENSE_VECTOR_NAME, SPARSE_VECTOR_NAME
from app.indexing.errors import IndexConflictError, IndexValidationError
from app.indexing.models import DenseEmbedding, IndexPoint
from app.indexing.points import build_index_point
from app.ingestion.models import (
    ChunkDraft,
    ChunkKind,
    SourceAuthority,
    SourceSpan,
    StructureType,
)
from app.repositories.qdrant import QdrantIndexRepository


class FakeQdrantClient:
    """Capture repository calls without starting a storage service."""

    def __init__(self) -> None:
        """Initialize deterministic responses and captured arguments."""
        self.collections: set[str] = set()
        self.created: (
            tuple[
                str,
                dict[str, models.VectorParams],
                dict[str, models.SparseVectorParams],
            ]
            | None
        ) = None
        self.indexes: list[tuple[str, str, models.PayloadSchemaType]] = []
        self.batches: list[tuple[str, list[models.PointStruct]]] = []
        self.aliases: dict[str, str] = {}
        self.alias_updates: list[list[models.AliasOperations]] = []
        self.points: dict[str, dict[str, models.PointStruct]] = {}
        self.dimensions = 3
        self.payload_fields = {
            "generation_id",
            "document_id",
            "section_id",
            "heading_path",
            "language",
            "authority",
            "topics",
            "structure_type",
            "content_hash",
            "effective_from",
            "effective_to",
        }

    async def collection_exists(self, collection_name: str) -> bool:
        """Return whether the named collection was created in this fake."""
        return collection_name in self.collections

    async def create_collection(
        self,
        collection_name: str,
        vectors_config: dict[str, models.VectorParams],
        *,
        sparse_vectors_config: dict[str, models.SparseVectorParams],
    ) -> bool:
        """Capture collection schema creation for the exact name."""
        self.collections.add(collection_name)
        self.created = (
            collection_name,
            vectors_config,
            sparse_vectors_config,
        )
        self.points[collection_name] = {}
        self.dimensions = vectors_config[DENSE_VECTOR_NAME].size
        return True

    async def delete_collection(self, collection_name: str) -> bool:
        """Remove one collection from the in-memory map."""
        self.collections.discard(collection_name)
        self.points.pop(collection_name, None)
        return True

    async def create_payload_index(
        self,
        collection_name: str,
        field_name: str,
        field_schema: models.PayloadSchemaType,
        *,
        wait: bool,
    ) -> models.UpdateResult:
        """Capture every requested filter index for the named collection."""
        assert wait
        self.indexes.append((collection_name, field_name, field_schema))
        return models.UpdateResult(status=models.UpdateStatus.COMPLETED)

    async def upsert(
        self,
        collection_name: str,
        points: Sequence[models.PointStruct],
        *,
        wait: bool,
    ) -> models.UpdateResult:
        """Capture one bounded point batch for the named collection."""
        assert wait
        stored = self.points.setdefault(collection_name, {})
        batch = list(points)
        self.batches.append((collection_name, batch))
        for point in batch:
            stored[str(point.id)] = point
        return models.UpdateResult(status=models.UpdateStatus.COMPLETED)

    async def retrieve(
        self,
        collection_name: str,
        ids: Sequence[Any],
        with_payload: Any = True,
        with_vectors: Any = False,
    ) -> list[Any]:
        """Return stored payloads for sample verification."""
        del with_payload, with_vectors
        stored = self.points.get(collection_name, {})
        records: list[Any] = []
        for point_id in ids:
            point = stored.get(str(point_id))
            if point is None:
                continue
            records.append(
                models.Record(
                    id=point.id,
                    payload=point.payload,
                    vector=None,
                )
            )
        return records

    async def get_collection(self, collection_name: str) -> models.CollectionInfo:
        """Return a schema matching the fake create configuration."""
        if collection_name not in self.collections:
            raise AssertionError(collection_name)
        return cast(
            models.CollectionInfo,
            SimpleNamespace(
                config=SimpleNamespace(
                    params=SimpleNamespace(
                        vectors={
                            DENSE_VECTOR_NAME: SimpleNamespace(
                                size=self.dimensions,
                                distance=models.Distance.COSINE,
                            )
                        },
                        sparse_vectors={
                            SPARSE_VECTOR_NAME: SimpleNamespace(
                                modifier=models.Modifier.IDF,
                            )
                        },
                    )
                ),
                payload_schema={field: object() for field in self.payload_fields},
            ),
        )

    async def count(
        self,
        collection_name: str,
        *,
        count_filter: models.Filter | None = None,
        exact: bool,
    ) -> models.CountResult:
        """Count stored points, optionally filtered by generation_id."""
        del exact
        stored = self.points.get(collection_name, {})
        if count_filter is None:
            return models.CountResult(count=len(stored))
        generation_id = None
        for condition in count_filter.must or []:
            if isinstance(condition, models.FieldCondition) and condition.key == "generation_id":
                generation_id = str(condition.match.value)  # type: ignore[union-attr]
        matched = 0
        for point in stored.values():
            payload = point.payload or {}
            if str(payload.get("generation_id")) == generation_id:
                matched += 1
        return models.CountResult(count=matched)

    async def get_aliases(self) -> models.CollectionsAliasesResponse:
        """Return aliases from the deterministic in-memory mapping."""
        return models.CollectionsAliasesResponse(
            aliases=[
                models.AliasDescription(
                    alias_name=name,
                    collection_name=collection,
                )
                for name, collection in self.aliases.items()
            ]
        )

    async def update_collection_aliases(
        self,
        change_aliases_operations: Sequence[models.AliasOperations],
    ) -> bool:
        """Capture and apply one atomic alias change set."""
        operations = list(change_aliases_operations)
        self.alias_updates.append(operations)

        for operation in operations:
            if isinstance(operation, models.DeleteAliasOperation):
                self.aliases.pop(operation.delete_alias.alias_name, None)
            elif isinstance(operation, models.CreateAliasOperation):
                alias = operation.create_alias
                self.aliases[alias.alias_name] = alias.collection_name

        return True

    async def query_points(self, collection_name: str, **kwargs: Any) -> Any:
        """Unused by write-focused unit tests."""
        raise AssertionError((collection_name, kwargs))


def _chunk(*, kind: ChunkKind = ChunkKind.CHILD) -> ChunkDraft:
    """Create one complete deterministic chunk for point-mapping tests."""
    embedding_text = "Webhook failure FD-4297 requires retry backoff."
    source_text = "FD-4297 requires retry backoff."

    return ChunkDraft(
        id=uuid4(),
        generation_id=uuid4(),
        document_id="webhook-errors",
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="retry",
        heading_path=("Webhook errors", "Retry"),
        kind=kind,
        parent_id=uuid4() if kind is ChunkKind.CHILD else None,
        source_span=SourceSpan(
            start_line=2,
            end_line=2,
            start_offset=10,
            end_offset=43,
        ),
        source_text=source_text,
        embedding_text=embedding_text,
        content_hash=hashlib.sha256(source_text.encode()).hexdigest(),
        embedding_hash=hashlib.sha256(embedding_text.encode()).hexdigest(),
        token_count=8,
        language="en",
        authority=SourceAuthority.CANONICAL,
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        effective_to=None,
        topics=("webhooks", "errors"),
        structure_type=StructureType.PARAGRAPH,
        is_exception=True,
    )


def _point(chunk: ChunkDraft | None = None) -> IndexPoint:
    """Map a child with a small validated vector."""
    selected = chunk or _chunk()
    return build_index_point(
        selected,
        DenseEmbedding(
            input_hash=selected.embedding_hash,
            vector=(1.0, 0.0, 0.0),
        ),
    )


def test_builds_filterable_payload_without_canonical_source_duplication() -> None:
    """Map child identity and metadata while retaining source text only for BM25."""
    chunk = _chunk()
    point = _point(chunk)

    assert point.id == chunk.id == point.payload.chunk_id
    assert point.sparse_text == chunk.embedding_text
    assert point.payload.parent_chunk_id == chunk.parent_id
    assert point.payload.heading_path == chunk.heading_path
    assert point.payload.start_offset == chunk.source_span.start_offset
    assert point.payload.topics == chunk.topics
    assert "source_text" not in type(point.payload).model_fields


def test_rejects_parent_chunks_and_embedding_hash_mismatch() -> None:
    """Prevent non-retrieval points and vectors generated for different text."""
    parent = _chunk(kind=ChunkKind.PARENT)

    with pytest.raises(IndexValidationError):
        _point(parent)

    child = _chunk()
    with pytest.raises(IndexValidationError):
        build_index_point(
            child,
            DenseEmbedding(input_hash="0" * 64, vector=(1.0, 0.0, 0.0)),
        )


@pytest.mark.asyncio
async def test_creates_named_schema_and_upserts_bounded_bm25_batches() -> None:
    """Configure dense plus IDF sparse vectors and never exceed the batch bound."""
    client = FakeQdrantClient()
    repository = QdrantIndexRepository(client, upsert_batch_size=2)
    points = [_point(), _point(), _point()]

    await repository.create_generation_collection("kb_generation", dimensions=3)
    await repository.upsert_points("kb_generation", points, dimensions=3)

    assert client.created is not None
    name, vectors, sparse_vectors = client.created
    assert name == "kb_generation"
    assert vectors[DENSE_VECTOR_NAME].size == 3
    assert vectors[DENSE_VECTOR_NAME].distance is models.Distance.COSINE
    assert sparse_vectors[SPARSE_VECTOR_NAME].modifier is models.Modifier.IDF
    assert {field for _collection, field, _schema in client.indexes} >= {
        "generation_id",
        "heading_path",
        "language",
        "content_hash",
    }
    assert [len(batch) for _name, batch in client.batches] == [2, 1]
    first_vectors = client.batches[0][1][0].vector
    assert isinstance(first_vectors, dict)
    sparse = first_vectors[SPARSE_VECTOR_NAME]
    assert isinstance(sparse, models.Document)
    assert sparse.model == BM25_MODEL_NAME


@pytest.mark.asyncio
async def test_rejects_wrong_dimensions_before_any_upsert() -> None:
    """Fail locally before malformed dense vectors reach Qdrant."""
    client = FakeQdrantClient()
    repository = QdrantIndexRepository(client)

    with pytest.raises(IndexValidationError):
        await repository.upsert_points("kb_generation", [_point()], dimensions=4)

    assert not client.batches


@pytest.mark.asyncio
async def test_collection_exists_respects_collection_name() -> None:
    """Reject creating a second collection under a colliding name."""
    client = FakeQdrantClient()
    repository = QdrantIndexRepository(client)
    await repository.create_generation_collection("kb_one", dimensions=3)

    with pytest.raises(IndexConflictError):
        await repository.create_generation_collection("kb_one", dimensions=3)

    await repository.create_generation_collection("kb_two", dimensions=3)
    assert client.collections == {"kb_one", "kb_two"}


@pytest.mark.asyncio
async def test_verify_rejects_count_foreign_generation_and_hash_mismatch() -> None:
    """Fail closed when counts, generation scope, or sample hashes disagree."""
    client = FakeQdrantClient()
    repository = QdrantIndexRepository(client)
    generation_id = uuid4()
    point = _point()
    point = point.model_copy(
        update={
            "payload": point.payload.model_copy(update={"generation_id": generation_id}),
        }
    )

    await repository.create_generation_collection("kb_verify", dimensions=3)
    await repository.upsert_points("kb_verify", [point], dimensions=3)

    with pytest.raises(IndexValidationError):
        await repository.verify_generation_collection(
            "kb_verify",
            dimensions=3,
            generation_id=generation_id,
            expected_points=2,
        )

    foreign = uuid4()
    with pytest.raises(IndexValidationError):
        await repository.verify_generation_collection(
            "kb_verify",
            dimensions=3,
            generation_id=foreign,
            expected_points=1,
        )

    bad_sample = point.model_copy(
        update={
            "payload": point.payload.model_copy(update={"content_hash": "b" * 64}),
        }
    )
    with pytest.raises(IndexValidationError):
        await repository.verify_generation_collection(
            "kb_verify",
            dimensions=3,
            generation_id=generation_id,
            expected_points=1,
            sample_points=[bad_sample],
        )

    report = await repository.verify_generation_collection(
        "kb_verify",
        dimensions=3,
        generation_id=generation_id,
        expected_points=1,
        sample_points=[point],
    )
    assert report.points_count == 1


@pytest.mark.asyncio
async def test_switches_alias_atomically_and_skips_an_identical_target() -> None:
    """Delete and create in one request, then avoid a redundant second update."""
    client = FakeQdrantClient()
    client.collections.add("kb_new")
    client.aliases["kb_active"] = "kb_old"
    repository = QdrantIndexRepository(client)

    previous = await repository.switch_alias("kb_active", "kb_new")
    unchanged = await repository.switch_alias("kb_active", "kb_new")

    assert previous == "kb_old"
    assert unchanged == "kb_new"
    assert client.aliases == {"kb_active": "kb_new"}
    assert len(client.alias_updates) == 1


@pytest.mark.asyncio
async def test_rejects_alias_target_that_does_not_exist() -> None:
    """Never create a public alias that points at a missing collection."""
    client = FakeQdrantClient()
    repository = QdrantIndexRepository(client)

    with pytest.raises(IndexValidationError):
        await repository.switch_alias("kb_active", "missing")

    assert not client.alias_updates
