"""Generate dense vectors through the official asynchronous OpenAI client."""

from collections.abc import Sequence

from openai import AsyncOpenAI, OpenAIError

from app.constants import EVENT_PROVIDER_RETRY
from app.indexing.errors import EmbeddingProviderError
from app.indexing.models import ProviderEmbedding, ProviderEmbeddingBatch
from app.observability.logging import emit_event
from app.providers.deadline import get_deadline_clock
from app.providers.retry import DeadlineExceededError, run_with_retries
from app.texts.indexing import EMBEDDING_PROVIDER_FAILED


class OpenAIEmbeddingProvider:
    """Own one reusable bounded OpenAI client for embedding requests."""

    def __init__(
        self,
        *,
        api_key: str,
        timeout_seconds: int,
        max_retries: int = 0,
    ) -> None:
        """Create a client with SDK retries disabled; app owns retry policy."""
        del max_retries
        self._client = AsyncOpenAI(
            api_key=api_key,
            timeout=float(timeout_seconds),
            max_retries=0,
        )

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        dimensions: int,
    ) -> ProviderEmbeddingBatch:
        """Request float vectors and preserve provider response indices."""
        clock = get_deadline_clock()
        attempts = {"count": 0}

        async def _once() -> ProviderEmbeddingBatch:
            """Perform one embeddings.create call for the retry wrapper."""
            attempts["count"] += 1
            if attempts["count"] > 1:
                emit_event(EVENT_PROVIDER_RETRY, attempt=attempts["count"], stage="embeddings")
            response = await self._client.embeddings.create(
                input=list(texts),
                model=model,
                dimensions=dimensions,
                encoding_format="float",
            )
            return ProviderEmbeddingBatch(
                items=tuple(
                    ProviderEmbedding(
                        index=item.index,
                        vector=tuple(item.embedding),
                    )
                    for item in response.data
                ),
                prompt_tokens=response.usage.prompt_tokens,
            )

        try:
            return await run_with_retries(_once, clock=clock)
        except DeadlineExceededError as error:
            raise EmbeddingProviderError(EMBEDDING_PROVIDER_FAILED) from error
        except OpenAIError as error:
            raise EmbeddingProviderError(EMBEDDING_PROVIDER_FAILED) from error

    async def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.close()
