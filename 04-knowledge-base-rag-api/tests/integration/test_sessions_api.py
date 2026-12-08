"""Exercise session create, auth isolation, and HTTP session routes."""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from qdrant_client import AsyncQdrantClient

from app.api.concurrency import AskConcurrencyGate
from app.config import get_settings
from app.domain.errors import ScopeNotFound
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.main import create_app
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.services.conversations import ConversationService, hash_token, mint_session_token
from tests.support.stub_embeddings import StubEmbeddingProvider

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """Provide the configured Qdrant client."""
    settings = get_settings()
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
    )
    try:
        yield client
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_session_create_list_delete_and_isolation(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """Owned sessions authenticate; foreign tokens cannot read messages."""
    settings = get_settings()
    embeddings = DenseEmbeddingService(
        StubEmbeddingProvider(),
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=8,
        batch_size=8,
        max_input_tokens=8192,
        max_batch_tokens=100000,
    )
    index = QdrantIndexRepository(qdrant)
    service = ConversationService(
        settings=settings,
        database=database,
        index=index,
        embeddings=embeddings,
    )
    client_a = f"client-a-{uuid4().hex}"
    client_b = f"client-b-{uuid4().hex}"
    session, token = await service.create_session(client_a)
    assert session.revision == 0
    assert hash_token(token) != token

    owned, messages = await service.list_messages(client_a, session.id, token)
    assert owned.id == session.id
    assert messages == []

    with pytest.raises(ScopeNotFound):
        await service.list_messages(client_b, session.id, token)

    with pytest.raises(ScopeNotFound):
        await service.authenticate(client_a, mint_session_token())

    deleted = await service.delete_session(client_a, session.id, token)
    assert deleted is True
    await embeddings.close()


@pytest.mark.asyncio
async def test_http_session_create(
    database: Database,
    qdrant: AsyncQdrantClient,
) -> None:
    """HTTP session create/list/delete works with opaque token headers."""
    settings = get_settings()
    application = create_app(check_database=False)
    application.state.settings = settings
    application.state.database = database
    application.state.qdrant = qdrant
    application.state.index = QdrantIndexRepository(qdrant)
    application.state.embeddings = DenseEmbeddingService(
        StubEmbeddingProvider(),
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=8,
        batch_size=8,
        max_input_tokens=8192,
        max_batch_tokens=100000,
    )
    application.state.ask_gate = AskConcurrencyGate(
        max_active=4,
        queue_size=8,
        queue_timeout_seconds=5,
    )

    client_id = f"http-{uuid4().hex}"
    transport = ASGITransport(app=application)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/v1/sessions", headers={"X-Client-Id": client_id})
        assert created.status_code == 200
        body = created.json()
        listed = await client.get(
            f"/v1/sessions/{body['session_id']}/messages",
            headers={"X-Client-Id": client_id, "X-Session-Token": body["token"]},
        )
        assert listed.status_code == 200
        assert listed.json()["messages"] == []
        deleted = await client.delete(
            f"/v1/sessions/{body['session_id']}",
            headers={"X-Client-Id": client_id, "X-Session-Token": body["token"]},
        )
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True

    await application.state.embeddings.close()
