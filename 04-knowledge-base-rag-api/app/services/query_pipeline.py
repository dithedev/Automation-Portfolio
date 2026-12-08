"""Combine query analysis with multi-part hybrid retrieval."""

from app.config import Settings
from app.indexing.embeddings import DenseEmbeddingService
from app.ingestion.tokenization import TiktokenTokenizer
from app.providers.llm import LlmProvider
from app.providers.openai_llm import OpenAILlmProvider
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import PackedEvidence, RetrievalTrace, SearchMode
from app.retrieval.query_cache import QueryEmbeddingLRU
from app.services.retrieval import RetrievalService
from app.understanding.schemas import SourceMode
from app.understanding.service import QueryAnalysisService


def _llm_provider(settings: Settings) -> LlmProvider:
    """Build the OpenAI Responses adapter (API key is required in Settings)."""
    return OpenAILlmProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.openai_timeout_seconds,
    )


async def analyze_and_retrieve(
    question: str,
    *,
    corpus_name: str,
    settings: Settings,
    database: Database,
    index: QdrantIndexRepository,
    embeddings: DenseEmbeddingService,
    mode: SearchMode = SearchMode.HYBRID,
    expand: bool = True,
    is_follow_up: bool = False,
) -> RetrievalTrace:
    """Analyze the question, then retrieve every knowledge part with attribution."""
    llm = _llm_provider(settings)
    try:
        analyzer = QueryAnalysisService(
            llm,
            model=settings.active_openai_model,
            max_output_tokens=settings.analysis_max_output_tokens,
        )
        analysis, _budget = await analyzer.analyze(
            question,
            is_follow_up=is_follow_up,
        )
        retrieval = RetrievalService(
            lambda: UnitOfWork(database.sessions),
            index,
            embeddings,
            TiktokenTokenizer(),
            active_alias=settings.qdrant_active_alias,
            dense_prefetch=settings.retrieval_dense_prefetch,
            sparse_prefetch=settings.retrieval_sparse_prefetch,
            fused_limit=settings.retrieval_fused_limit,
            exact_dense=settings.retrieval_exact_dense,
            expand_neighbors=settings.retrieval_expand_neighbors,
            include_parent=settings.retrieval_include_parent,
            evidence_token_budget=settings.evidence_token_budget,
            query_cache=QueryEmbeddingLRU(
                max_size=settings.query_embedding_lru_size,
                ttl_seconds=settings.query_embedding_ttl_seconds,
            ),
            embedding_model=settings.embedding_model,
            embedding_dimensions=settings.embedding_dimensions,
        )

        if (
            analysis.source_mode is SourceMode.INTERACTION
            or analysis.topic_action == "clarify"
            or not analysis.parts
        ):
            from uuid import UUID

            empty_generation = UUID(int=0)
            return RetrievalTrace(
                question=question,
                dense_query=None,
                sparse_query=None,
                mode=mode,
                generation_id=empty_generation,
                collection_name="",
                packed=PackedEvidence(
                    generation_id=empty_generation,
                    collection_name="",
                    mode=mode,
                    items=(),
                    token_count=0,
                    discarded=("analysis_skip_retrieval",),
                ),
            )

        return await retrieval.retrieve_parts(
            question,
            analysis.parts,
            corpus_name=corpus_name,
            mode=mode,
            expand=expand,
        )
    finally:
        await llm.close()
