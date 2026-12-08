"""Verify required search and publication behavior against a real Qdrant server."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient, models

from app.config import get_settings
from app.constants import BM25_MODEL_NAME, DENSE_VECTOR_NAME, SPARSE_VECTOR_NAME

pytestmark = pytest.mark.compatibility


def _new_resource_name(prefix: str) -> str:
    """Return a unique lowercase name for an isolated compatibility resource."""
    return f"{prefix}_{uuid4().hex}"


def _create_client() -> QdrantClient:
    """Create a client using the validated local compatibility configuration."""
    settings = get_settings()

    return QdrantClient(
        url=str(settings.qdrant_url),
        timeout=settings.qdrant_timeout_seconds,
        prefer_grpc=False,
    )


def _create_hybrid_collection(client: QdrantClient, collection_name: str) -> None:
    """Create the named dense and BM25 vector schema required by retrieval."""
    client.create_collection(
        collection_name=collection_name,
        vectors_config={
            DENSE_VECTOR_NAME: models.VectorParams(
                size=3,
                distance=models.Distance.COSINE,
            )
        },
        sparse_vectors_config={
            SPARSE_VECTOR_NAME: models.SparseVectorParams(
                modifier=models.Modifier.IDF,
            )
        },
    )


def _create_dense_collection(client: QdrantClient, collection_name: str) -> None:
    """Create a minimal dense collection used to verify alias routing."""
    client.create_collection(
        collection_name=collection_name,
        vectors_config={
            DENSE_VECTOR_NAME: models.VectorParams(
                size=3,
                distance=models.Distance.COSINE,
            )
        },
    )


def _delete_collection_if_present(
    client: QdrantClient,
    collection_name: str,
) -> None:
    """Delete a compatibility collection when creation reached the server."""
    if client.collection_exists(collection_name):
        client.delete_collection(collection_name=collection_name)


@contextmanager
def _temporary_collections(
    client: QdrantClient,
    *collection_names: str,
) -> Iterator[None]:
    """Remove temporary collections after success or failure."""
    try:
        yield
    finally:
        for collection_name in collection_names:
            _delete_collection_if_present(client, collection_name)


def test_server_supports_bm25_and_rrf_hybrid_search() -> None:
    """Return candidates contributed independently by dense and BM25 retrieval."""
    client = _create_client()
    collection_name = _new_resource_name("compat_hybrid")

    with _temporary_collections(client, collection_name):
        _create_hybrid_collection(client, collection_name)

        client.upsert(
            collection_name=collection_name,
            wait=True,
            points=[
                models.PointStruct(
                    id=1,
                    vector={
                        DENSE_VECTOR_NAME: [1.0, 0.0, 0.0],
                        SPARSE_VECTOR_NAME: models.Document(
                            text=(
                                "Webhook delivery failed with the exact error identifier FD-4297."
                            ),
                            model=BM25_MODEL_NAME,
                        ),
                    },
                    payload={"document": "webhook-errors"},
                ),
                models.PointStruct(
                    id=2,
                    vector={
                        DENSE_VECTOR_NAME: [0.0, 1.0, 0.0],
                        SPARSE_VECTOR_NAME: models.Document(
                            text="Annual subscription renewal and account credit rules.",
                            model=BM25_MODEL_NAME,
                        ),
                    },
                    payload={"document": "billing-policy"},
                ),
                models.PointStruct(
                    id=3,
                    vector={
                        DENSE_VECTOR_NAME: [0.0, 0.0, 1.0],
                        SPARSE_VECTOR_NAME: models.Document(
                            text="Workspace member roles and permissions.",
                            model=BM25_MODEL_NAME,
                        ),
                    },
                    payload={"document": "roles"},
                ),
            ],
        )

        response = client.query_points(
            collection_name=collection_name,
            prefetch=[
                models.Prefetch(
                    query=models.Document(
                        text="FD-4297",
                        model=BM25_MODEL_NAME,
                    ),
                    using=SPARSE_VECTOR_NAME,
                    limit=1,
                ),
                models.Prefetch(
                    query=[0.0, 1.0, 0.0],
                    using=DENSE_VECTOR_NAME,
                    params=models.SearchParams(exact=True),
                    limit=1,
                ),
            ],
            query=models.RrfQuery(rrf=models.Rrf()),
            limit=2,
            with_payload=True,
        )

        result_ids = {point.id for point in response.points}

        assert result_ids == {1, 2}


def test_alias_switch_routes_reads_to_new_collection() -> None:
    """Route an existing alias to the new collection after one alias update."""
    client = _create_client()
    old_collection = _new_resource_name("compat_generation_old")
    new_collection = _new_resource_name("compat_generation_new")
    alias_name = _new_resource_name("compat_active")

    with _temporary_collections(client, old_collection, new_collection):
        _create_dense_collection(client, old_collection)
        _create_dense_collection(client, new_collection)

        client.upsert(
            collection_name=old_collection,
            wait=True,
            points=[
                models.PointStruct(
                    id=1,
                    vector={DENSE_VECTOR_NAME: [1.0, 0.0, 0.0]},
                    payload={"generation": "old"},
                )
            ],
        )
        client.upsert(
            collection_name=new_collection,
            wait=True,
            points=[
                models.PointStruct(
                    id=1,
                    vector={DENSE_VECTOR_NAME: [1.0, 0.0, 0.0]},
                    payload={"generation": "new"},
                )
            ],
        )

        client.update_collection_aliases(
            change_aliases_operations=[
                models.CreateAliasOperation(
                    create_alias=models.CreateAlias(
                        collection_name=old_collection,
                        alias_name=alias_name,
                    )
                )
            ]
        )

        old_records = client.retrieve(
            collection_name=alias_name,
            ids=[1],
            with_payload=True,
        )

        assert len(old_records) == 1
        assert old_records[0].payload is not None
        assert old_records[0].payload["generation"] == "old"

        client.update_collection_aliases(
            change_aliases_operations=[
                models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias_name)),
                models.CreateAliasOperation(
                    create_alias=models.CreateAlias(
                        collection_name=new_collection,
                        alias_name=alias_name,
                    )
                ),
            ]
        )

        new_records = client.retrieve(
            collection_name=alias_name,
            ids=[1],
            with_payload=True,
        )

        assert len(new_records) == 1
        assert new_records[0].payload is not None
        assert new_records[0].payload["generation"] == "new"
