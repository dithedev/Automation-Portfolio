"""Resolve the active generation and return packed hybrid retrieval evidence."""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from app.constants import (
    EVIDENCE_TOKEN_BUDGET,
    RETRIEVAL_CANONICAL_SCORE_BOOST,
    RETRIEVAL_DENSE_PREFETCH,
    RETRIEVAL_FUSED_LIMIT,
    RETRIEVAL_SPARSE_PREFETCH,
)
from app.domain.models import Document, GenerationScope
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import IndexGenerationMismatch, IndexValidationError
from app.ingestion.tokenization import Tokenizer
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.lifecycle import document_active_at, filter_hits_by_lifecycle, utc_now
from app.retrieval.models import (
    HydratedChunk,
    PackedEvidence,
    PartRetrievalTrace,
    RankedHit,
    RetrievalTrace,
    SearchMode,
)
from app.retrieval.multipart import (
    attribute_hits,
    collect_dense_texts,
    knowledge_lookup_parts,
    part_queries,
)
from app.retrieval.packing import (
    dedupe_hits,
    expansion_ids,
    fair_select_hits,
    hydrate_hits,
    pack_evidence,
    truncate_hits_by_score,
)
from app.retrieval.query_cache import QueryEmbeddingLRU
from app.texts.indexing import INDEX_GENERATION_MISMATCH
from app.texts.retrieval import (
    RETRIEVAL_ACTIVE_MISSING,
    RETRIEVAL_HYDRATION_MISMATCH,
    RETRIEVAL_MODE_INVALID,
    RETRIEVAL_QUERY_EMPTY,
)
from app.understanding.schemas import QueryPart


def _normalize_extra_sparse_queries(
    extras: Sequence[str | tuple[str, str]],
) -> tuple[tuple[str, str], ...]:
    """Normalize recovery extras to ``(part_id, query)`` pairs (max 2)."""
    normalized: list[tuple[str, str]] = []
    for item in extras:
        if isinstance(item, tuple):
            part_id, query = item
            text = str(query).strip()
            target = str(part_id).strip() or "recovery"
        else:
            text = str(item).strip()
            target = "recovery"
        if not text:
            continue
        normalized.append((target, text))
        if len(normalized) >= 2:
            break
    return tuple(normalized)


class RetrievalService:
    """Search the published index and hydrate canonical evidence from PostgreSQL."""

    def __init__(
        self,
        work_factory: Callable[[], UnitOfWork],
        index: QdrantIndexRepository,
        embeddings: DenseEmbeddingService,
        tokenizer: Tokenizer,
        *,
        active_alias: str,
        dense_prefetch: int = RETRIEVAL_DENSE_PREFETCH,
        sparse_prefetch: int = RETRIEVAL_SPARSE_PREFETCH,
        fused_limit: int = RETRIEVAL_FUSED_LIMIT,
        exact_dense: bool = True,
        expand_neighbors: int = 1,
        include_parent: bool = True,
        evidence_token_budget: int = EVIDENCE_TOKEN_BUDGET,
        query_cache: QueryEmbeddingLRU | None = None,
        embedding_model: str,
        embedding_dimensions: int,
    ) -> None:
        """Wire storage, index, embeddings, and retrieval knobs for search."""
        self._work_factory = work_factory
        self._index = index
        self._embeddings = embeddings
        self._tokenizer = tokenizer
        self._active_alias = active_alias
        self._dense_prefetch = dense_prefetch
        self._sparse_prefetch = sparse_prefetch
        self._fused_limit = fused_limit
        self._exact_dense = exact_dense
        self._expand_neighbors = expand_neighbors
        self._include_parent = include_parent
        self._evidence_token_budget = evidence_token_budget
        self._query_cache = query_cache
        self._embedding_model = embedding_model
        self._embedding_dimensions = embedding_dimensions

    async def retrieve(
        self,
        question: str,
        *,
        corpus_name: str,
        mode: SearchMode = SearchMode.HYBRID,
        dense_query: str | None = None,
        sparse_query: str | None = None,
        expand: bool = True,
        as_of: datetime | None = None,
    ) -> RetrievalTrace:
        """Run one retrieval against the active published generation."""
        question_text = question.strip()
        if not question_text:
            raise IndexValidationError(RETRIEVAL_QUERY_EMPTY)

        dense_text = (dense_query or question_text).strip()
        sparse_text = (sparse_query or question_text).strip()
        as_of_instant = as_of or utc_now()

        generation_id, collection_name, corpus_id = await self._resolve_active(corpus_name)
        scope = GenerationScope(corpus_id=corpus_id, generation_id=generation_id)

        provider = getattr(self._embeddings, "_provider", None)
        calls_before = int(getattr(provider, "calls", 0) or 0)

        dense_hits: tuple[RankedHit, ...] = ()
        sparse_hits: tuple[RankedHit, ...] = ()
        fused_hits: tuple[RankedHit, ...] = ()

        if mode is SearchMode.DENSE:
            vector = await self._embed(dense_text)
            dense_hits = await self._index.search_dense(
                collection_name,
                vector=vector,
                generation_id=generation_id,
                limit=self._fused_limit,
                exact=self._exact_dense,
                as_of=as_of_instant,
            )
            fused_hits = dense_hits
        elif mode is SearchMode.SPARSE:
            sparse_hits = await self._index.search_sparse(
                collection_name,
                text=sparse_text,
                generation_id=generation_id,
                limit=self._fused_limit,
                as_of=as_of_instant,
            )
            fused_hits = sparse_hits
        elif mode is SearchMode.HYBRID:
            # Pack uses fused hybrid hits only; skip redundant standalone
            # sparse/dense round-trips that previously ran before fusion.
            vector = await self._embed(dense_text)
            fused_hits = await self._index.search_hybrid(
                collection_name,
                vector=vector,
                sparse_text=sparse_text,
                generation_id=generation_id,
                dense_prefetch=self._dense_prefetch,
                sparse_prefetch=self._sparse_prefetch,
                fused_limit=self._fused_limit,
                exact=self._exact_dense,
                as_of=as_of_instant,
            )
        else:
            raise IndexValidationError(RETRIEVAL_MODE_INVALID)

        unique = filter_hits_by_lifecycle(
            truncate_hits_by_score(
                dedupe_hits(fused_hits),
                limit=self._fused_limit,
                canonical_boost=RETRIEVAL_CANONICAL_SCORE_BOOST,
            ),
            as_of_instant,
        )
        packed = await self._hydrate_and_pack(
            scope,
            unique,
            generation_id=generation_id,
            collection_name=collection_name,
            mode=mode,
            expand=expand,
            as_of=as_of_instant,
        )

        calls_after = int(getattr(provider, "calls", 0) or 0)
        return RetrievalTrace(
            question=question_text,
            dense_query=dense_text if mode is not SearchMode.SPARSE else None,
            sparse_query=sparse_text if mode is not SearchMode.DENSE else None,
            mode=mode,
            generation_id=generation_id,
            collection_name=collection_name,
            dense_hits=dense_hits,
            sparse_hits=sparse_hits,
            fused_hits=unique,
            packed=packed,
            provider_embedding_calls=max(0, calls_after - calls_before),
        )

    async def retrieve_parts(
        self,
        question: str,
        parts: Sequence[QueryPart],
        *,
        corpus_name: str,
        mode: SearchMode = SearchMode.HYBRID,
        expand: bool = True,
        extra_sparse_queries: Sequence[str | tuple[str, str]] = (),
        prior_hits: Sequence[RankedHit] = (),
        extras_only: bool = False,
        as_of: datetime | None = None,
    ) -> RetrievalTrace:
        """Run hybrid retrieval for every knowledge part with candidate attribution.

        ``extra_sparse_queries`` accepts plain query strings (attributed as
        ``recovery``) or ``(part_id, query)`` pairs so recovery hits reserve
        fair-select slots for the targeted analysis part.

        When ``extras_only`` is true, skip per-part search and merge
        ``prior_hits`` with recovery extras so a recovery pass cannot wipe a
        previously covering documented_lookup candidate set.
        """
        question_text = question.strip()
        if not question_text:
            raise IndexValidationError(RETRIEVAL_QUERY_EMPTY)
        if not parts:
            raise IndexValidationError(RETRIEVAL_QUERY_EMPTY)

        as_of_instant = as_of or utc_now()
        generation_id, collection_name, corpus_id = await self._resolve_active(corpus_name)
        scope = GenerationScope(corpus_id=corpus_id, generation_id=generation_id)

        provider = getattr(self._embeddings, "_provider", None)
        calls_before = int(getattr(provider, "calls", 0) or 0)

        recovery_targets = _normalize_extra_sparse_queries(extra_sparse_queries)
        # Typed ownership: only documented_lookup parts run KB hybrid search.
        lookup_parts = knowledge_lookup_parts(parts)
        dense_texts: list[str] = []
        if not extras_only:
            dense_texts.extend(collect_dense_texts(parts))
        for _part_id, text in recovery_targets:
            if text and text not in dense_texts:
                dense_texts.append(text)
        vectors = await self._embed_many(tuple(dense_texts)) if dense_texts else ()
        vector_by_text = dict(zip(dense_texts, vectors, strict=True))

        part_traces: list[PartRetrievalTrace] = []
        merged: list[RankedHit] = []
        # Fair-select coverage slots belong to lookup parts only.
        analysis_part_ids = tuple(part.part_id for part in lookup_parts) or tuple(
            part.part_id for part in parts
        )
        if extras_only:
            merged.extend(prior_hits)
        else:
            for part in lookup_parts:
                original, english = part_queries(part)
                dense_text = original or english
                sparse_text = english
                hits = await self._search_one(
                    collection_name,
                    generation_id=generation_id,
                    mode=mode,
                    dense_text=dense_text,
                    sparse_text=sparse_text,
                    vector_by_text=vector_by_text,
                    as_of=as_of_instant,
                )
                # One hybrid search per part: branch count must not multiply part weight.
                attributed = attribute_hits(
                    hits,
                    part_id=part.part_id,
                    query_branch_id=f"{part.part_id}:hybrid",
                )
                part_traces.append(
                    PartRetrievalTrace(
                        part_id=part.part_id,
                        dense_query=dense_text,
                        sparse_query=sparse_text,
                        hits=attributed,
                    )
                )
                merged.extend(attributed)

        for part_id, sparse_text in recovery_targets[:2]:
            hits = await self._search_one(
                collection_name,
                generation_id=generation_id,
                mode=mode,
                dense_text=sparse_text,
                sparse_text=sparse_text,
                vector_by_text=vector_by_text,
                as_of=as_of_instant,
            )
            attributed = attribute_hits(
                hits,
                part_id=part_id,
                query_branch_id=f"{part_id}:recovery",
            )
            merged.extend(attributed)

        unique = filter_hits_by_lifecycle(
            fair_select_hits(
                tuple(merged),
                part_ids=analysis_part_ids,
                fused_limit=self._fused_limit,
            ),
            as_of_instant,
        )
        packed = await self._hydrate_and_pack(
            scope,
            unique,
            generation_id=generation_id,
            collection_name=collection_name,
            mode=mode,
            expand=expand,
            as_of=as_of_instant,
        )
        calls_after = int(getattr(provider, "calls", 0) or 0)
        return RetrievalTrace(
            question=question_text,
            dense_query=None,
            sparse_query=None,
            mode=mode,
            generation_id=generation_id,
            collection_name=collection_name,
            fused_hits=unique,
            part_traces=tuple(part_traces),
            packed=packed,
            provider_embedding_calls=max(0, calls_after - calls_before),
            recovery_queries=tuple(query for _part_id, query in recovery_targets),
        )

    async def _search_one(
        self,
        collection_name: str,
        *,
        generation_id: UUID,
        mode: SearchMode,
        dense_text: str,
        sparse_text: str,
        vector_by_text: dict[str, tuple[float, ...]],
        as_of: datetime,
    ) -> tuple[RankedHit, ...]:
        """Execute one part search using precomputed dense vectors when present."""
        if mode is SearchMode.SPARSE:
            return await self._index.search_sparse(
                collection_name,
                text=sparse_text,
                generation_id=generation_id,
                limit=self._fused_limit,
                as_of=as_of,
            )
        vector = vector_by_text.get(dense_text)
        if vector is None:
            vector = await self._embed(dense_text)
        if mode is SearchMode.DENSE:
            return await self._index.search_dense(
                collection_name,
                vector=vector,
                generation_id=generation_id,
                limit=self._fused_limit,
                exact=self._exact_dense,
                as_of=as_of,
            )
        if mode is SearchMode.HYBRID:
            return await self._index.search_hybrid(
                collection_name,
                vector=vector,
                sparse_text=sparse_text,
                generation_id=generation_id,
                dense_prefetch=self._dense_prefetch,
                sparse_prefetch=self._sparse_prefetch,
                fused_limit=self._fused_limit,
                exact=self._exact_dense,
                as_of=as_of,
            )
        raise IndexValidationError(RETRIEVAL_MODE_INVALID)

    async def _embed_many(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Embed many query texts with LRU hits before a single provider batch."""
        if not texts:
            return ()
        missing: list[str] = []
        cached: dict[str, tuple[float, ...]] = {}
        for text in texts:
            if self._query_cache is not None:
                hit = self._query_cache.get(
                    text,
                    model=self._embedding_model,
                    dimensions=self._embedding_dimensions,
                )
                if hit is not None:
                    cached[text] = hit
                    continue
            missing.append(text)
        if missing:
            embedded = await self._embeddings.embed(missing)
            for text, item in zip(missing, embedded, strict=True):
                cached[text] = item.vector
                if self._query_cache is not None:
                    self._query_cache.put(
                        text,
                        item.vector,
                        model=self._embedding_model,
                        dimensions=self._embedding_dimensions,
                    )
        return tuple(cached[text] for text in texts)

    async def _resolve_active(self, corpus_name: str) -> tuple[UUID, str, UUID]:
        """Require agreeing PostgreSQL pointer and Qdrant alias before search."""
        async with self._work_factory() as work:
            corpus = await work.corpora.get_by_name(corpus_name)
            if corpus is None or corpus.active_generation_id is None:
                raise IndexValidationError(RETRIEVAL_ACTIVE_MISSING)
            active = await work.generations.get_active(corpus.id)
            if active is None:
                raise IndexValidationError(RETRIEVAL_ACTIVE_MISSING)
            alias_target = await self._index.get_alias_target(self._active_alias)
            if alias_target != active.collection_name:
                raise IndexGenerationMismatch(INDEX_GENERATION_MISMATCH)
            return active.id, active.collection_name, corpus.id

    async def _embed(self, text: str) -> tuple[float, ...]:
        """Embed one query text using the process LRU before the provider."""
        if self._query_cache is not None:
            cached = self._query_cache.get(
                text,
                model=self._embedding_model,
                dimensions=self._embedding_dimensions,
            )
            if cached is not None:
                return cached
        embedded = await self._embeddings.embed([text])
        vector = embedded[0].vector
        if self._query_cache is not None:
            self._query_cache.put(
                text,
                vector,
                model=self._embedding_model,
                dimensions=self._embedding_dimensions,
            )
        return vector

    async def _hydrate_and_pack(
        self,
        scope: GenerationScope,
        hits: Sequence[RankedHit],
        *,
        generation_id: UUID,
        collection_name: str,
        mode: SearchMode,
        expand: bool,
        as_of: datetime,
    ) -> PackedEvidence:
        """Load canonical chunks, verify hashes, expand neighbors, and pack."""
        include_parent = expand and self._include_parent
        neighbor_limit = self._expand_neighbors if expand else 0
        ids = expansion_ids(
            hits,
            include_parent=include_parent,
            neighbor_limit=neighbor_limit,
        )
        async with self._work_factory() as work:
            loaded = await work.chunks.get_many(scope, ids)
            document_ids = tuple(
                {
                    chunk.document_row_id
                    for chunk in loaded.values()
                    if chunk.document_row_id is not None
                }
            )
            documents = await work.documents.get_many(scope, document_ids)

        for hit in hits:
            chunk = loaded.get(hit.chunk_id)
            if chunk is None:
                raise IndexValidationError(RETRIEVAL_HYDRATION_MISMATCH)
            if chunk.generation_id != generation_id or chunk.content_hash != hit.content_hash:
                raise IndexValidationError(RETRIEVAL_HYDRATION_MISMATCH)

        hydrated = hydrate_hits(
            hits,
            loaded,
            include_parent=include_parent,
            neighbor_limit=neighbor_limit,
        )
        active_hydrated = self._filter_hydrated_by_document(
            hydrated,
            documents,
            as_of=as_of,
        )
        packed_items, discarded, token_count = pack_evidence(
            active_hydrated,
            token_budget=self._evidence_token_budget,
            tokenizer=self._tokenizer,
        )
        return PackedEvidence(
            generation_id=generation_id,
            collection_name=collection_name,
            mode=mode,
            items=packed_items,
            token_count=token_count,
            discarded=discarded,
        )

    @staticmethod
    def _filter_hydrated_by_document(
        hydrated: Sequence[HydratedChunk],
        documents: dict[UUID, Document],
        *,
        as_of: datetime,
    ) -> tuple[HydratedChunk, ...]:
        """Drop hydrated chunks whose retained document is inactive at as_of."""
        kept: list[HydratedChunk] = []
        for item in hydrated:
            document = documents.get(item.document_row_id)
            if document is None:
                continue
            if document_active_at(
                status=document.status,
                effective_from=document.effective_from,
                effective_to=document.effective_to,
                as_of=as_of,
            ):
                kept.append(item)
        return tuple(kept)
