"""Run the bounded corpus ingestion pipeline before search publication."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from uuid import UUID, uuid4

from app.constants import INGESTION_SAMPLE_VERIFY_LIMIT
from app.domain.enums import GenerationStatus
from app.domain.models import Chunk, Document, Generation, GenerationScope, Section
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.fingerprints import (
    FingerprintSource,
    GenerationFingerprintInput,
    PromptFingerprint,
    build_generation_fingerprints,
)
from app.indexing.models import IndexPoint
from app.indexing.points import build_index_point
from app.indexing.preflight import IngestionDecision, IngestionPreflight
from app.indexing.publication import PublicationCoordinator
from app.ingestion.chunking import chunk_document
from app.ingestion.errors import CorpusValidationError
from app.ingestion.markdown import parse_markdown
from app.ingestion.models import ChunkDraft, ChunkingConfig, ChunkKind
from app.ingestion.quality import analyze_corpus
from app.ingestion.tokenization import TiktokenTokenizer
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.services.corpus_sources import load_fingerprint_sources
from app.texts.indexing import INGESTION_CORPUS_MISSING, INGESTION_FATAL_QUALITY


class IngestionOutcome(StrEnum):
    """Summarize whether ingestion built, reused, or only validated a generation."""

    NO_OP = "no_op"
    BUILT = "built"
    REACTIVATED = "reactivated"
    DRY_RUN = "dry_run"


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """Expose the durable outcome of one ingest invocation for CLI and tests."""

    outcome: IngestionOutcome
    corpus_id: UUID
    generation_id: UUID | None
    collection_name: str | None
    fingerprint: str
    provider_calls: int
    embedding_inputs: int
    child_points: int


class IngestionService:
    """Coordinate fingerprints, persistence, embeddings, verification, and publication."""

    def __init__(
        self,
        work_factory: Callable[[], UnitOfWork],
        index: QdrantIndexRepository,
        embeddings: DenseEmbeddingService,
        *,
        active_alias: str,
        collection_prefix: str,
        embedding_model: str,
        embedding_dimensions: int,
        answer_model: str,
        chunking: ChunkingConfig | None = None,
        prompts: Sequence[PromptFingerprint] = (),
        sample_verify_limit: int = INGESTION_SAMPLE_VERIFY_LIMIT,
    ) -> None:
        """Wire storage, index, and embedding dependencies for ingestion runs."""
        self._work_factory = work_factory
        self._index = index
        self._embeddings = embeddings
        self._active_alias = active_alias
        self._collection_prefix = collection_prefix
        self._embedding_model = embedding_model
        self._embedding_dimensions = embedding_dimensions
        self._answer_model = answer_model
        self._chunking = chunking or ChunkingConfig()
        self._prompts = tuple(prompts)
        self._sample_verify_limit = sample_verify_limit
        self._preflight = IngestionPreflight(work_factory)
        self._publisher = PublicationCoordinator(
            work_factory,
            index,
            active_alias=active_alias,
        )
        self._tokenizer = TiktokenTokenizer()

    async def ingest(
        self,
        source_root: Path,
        *,
        corpus_name: str,
        dry_run: bool = False,
        create_corpus: bool = True,
    ) -> IngestionResult:
        """Execute ingestion or stop safely for no-op and dry-run requests."""
        sources = load_fingerprint_sources(source_root)
        inputs = GenerationFingerprintInput(
            sources=sources,
            chunking=self._chunking,
            embedding_model=self._embedding_model,
            embedding_dimensions=self._embedding_dimensions,
            answer_model=self._answer_model,
            prompts=self._prompts,
        )
        fingerprints = build_generation_fingerprints(inputs)
        corpus_id = await self._ensure_corpus(corpus_name, create=create_corpus)

        if dry_run:
            bundle = analyze_corpus(
                source_root,
                fixture_root=None,
                tokenizer=self._tokenizer,
                config=self._chunking,
            )
            if bundle.report.fatal_count:
                raise CorpusValidationError(INGESTION_FATAL_QUALITY)
            return IngestionResult(
                outcome=IngestionOutcome.DRY_RUN,
                corpus_id=corpus_id,
                generation_id=None,
                collection_name=None,
                fingerprint=fingerprints.generation,
                provider_calls=0,
                embedding_inputs=0,
                child_points=0,
            )

        preflight = await self._preflight.evaluate(corpus_id, inputs)
        if preflight.decision is IngestionDecision.NO_OP:
            return IngestionResult(
                outcome=IngestionOutcome.NO_OP,
                corpus_id=corpus_id,
                generation_id=preflight.active_generation_id,
                collection_name=None,
                fingerprint=fingerprints.generation,
                provider_calls=0,
                embedding_inputs=0,
                child_points=0,
            )
        if preflight.decision is IngestionDecision.REACTIVATE:
            if preflight.active_generation_id is None:
                raise CorpusValidationError(INGESTION_CORPUS_MISSING)
            scope = GenerationScope(
                corpus_id=corpus_id,
                generation_id=preflight.active_generation_id,
            )
            published = await self._publisher.reactivate(scope)
            return IngestionResult(
                outcome=IngestionOutcome.REACTIVATED,
                corpus_id=corpus_id,
                generation_id=published.id,
                collection_name=published.collection_name,
                fingerprint=fingerprints.generation,
                provider_calls=0,
                embedding_inputs=0,
                child_points=0,
            )

        provider = getattr(self._embeddings, "_provider", None)
        calls_before = int(getattr(provider, "calls", 0) or 0)

        generation, child_count = await self._build_generation(
            corpus_id=corpus_id,
            source_root=source_root,
            sources=sources,
            fingerprint=fingerprints.generation,
        )

        calls_after = int(getattr(provider, "calls", 0) or 0)
        return IngestionResult(
            outcome=IngestionOutcome.BUILT,
            corpus_id=corpus_id,
            generation_id=generation.id,
            collection_name=generation.collection_name,
            fingerprint=fingerprints.generation,
            provider_calls=max(0, calls_after - calls_before),
            embedding_inputs=child_count,
            child_points=child_count,
        )

    async def _ensure_corpus(self, name: str, *, create: bool) -> UUID:
        """Return an existing corpus id or create one when explicitly allowed."""
        async with self._work_factory() as work:
            existing = await work.corpora.get_by_name(name)
            if existing is not None:
                return existing.id
            if not create:
                raise CorpusValidationError(INGESTION_CORPUS_MISSING)
            created = await work.corpora.create(name)
            await work.commit()
            return created.id

    async def _build_generation(
        self,
        *,
        corpus_id: UUID,
        source_root: Path,
        sources: Sequence[FingerprintSource],
        fingerprint: str,
    ) -> tuple[Generation, int]:
        """Persist sources, index children, verify, and publish one generation."""
        generation_id = uuid4()
        collection_name = f"{self._collection_prefix}_{generation_id}"
        scope = GenerationScope(corpus_id=corpus_id, generation_id=generation_id)

        async with self._work_factory() as work:
            await work.generations.create(
                corpus_id,
                fingerprint,
                collection_name,
                generation_id=generation_id,
            )
            run = await work.ingestion_runs.start(corpus_id, generation_id)
            await work.commit()

        child_drafts: list[ChunkDraft] = []

        try:
            bundle = analyze_corpus(
                source_root,
                fixture_root=None,
                tokenizer=self._tokenizer,
                config=self._chunking,
            )
            if bundle.report.fatal_count:
                raise CorpusValidationError(INGESTION_FATAL_QUALITY)

            async with self._work_factory() as work:
                for source in sources:
                    parsed = parse_markdown(source.content)
                    now = datetime.now(UTC)
                    document = await work.documents.add(
                        Document(
                            corpus_id=corpus_id,
                            generation_id=scope.generation_id,
                            id=uuid4(),
                            document_id=parsed.front_matter.document_id,
                            version=parsed.front_matter.version,
                            title=parsed.front_matter.title,
                            status=parsed.front_matter.status.value,
                            authority=parsed.front_matter.authority.value,
                            effective_from=parsed.front_matter.effective_from,
                            effective_to=parsed.front_matter.effective_to,
                            raw_bytes=source.content,
                            canonical_text=parsed.canonical_text,
                            content_hash=parsed.content_hash,
                            created_at=now,
                        )
                    )

                    chunked = chunk_document(
                        parsed,
                        generation_id=scope.generation_id,
                        generation_fingerprint=fingerprint,
                        tokenizer=self._tokenizer,
                        config=self._chunking,
                    )

                    sections_written: set[UUID] = set()
                    for parent in chunked.parents:
                        if parent.section_id not in sections_written:
                            section_meta = next(
                                section
                                for section in parsed.sections
                                if section.anchor == parent.section_anchor
                            )
                            await work.documents.add_section(
                                Section(
                                    corpus_id=corpus_id,
                                    generation_id=scope.generation_id,
                                    id=parent.section_id,
                                    document_row_id=document.id,
                                    anchor=parent.section_anchor,
                                    ordinal=section_meta.ordinal,
                                    start_offset=parent.source_span.start_offset,
                                    end_offset=parent.source_span.end_offset,
                                )
                            )
                            sections_written.add(parent.section_id)

                        await work.chunks.add(
                            self._chunk_record(
                                parent,
                                document_row_id=document.id,
                                scope=scope,
                                created_at=now,
                            )
                        )

                    for child in chunked.children:
                        await work.chunks.add(
                            self._chunk_record(
                                child,
                                document_row_id=document.id,
                                scope=scope,
                                created_at=now,
                            )
                        )
                        child_drafts.append(child)

                await work.commit()

            embeddings = await self._embeddings.embed(
                [child.embedding_text for child in child_drafts]
            )
            points = [
                build_index_point(child, embedding)
                for child, embedding in zip(child_drafts, embeddings, strict=True)
            ]

            await self._index.create_generation_collection(
                collection_name,
                self._embedding_dimensions,
            )
            await self._index.upsert_points(
                collection_name,
                points,
                dimensions=self._embedding_dimensions,
            )
            await self._index.verify_generation_collection(
                collection_name,
                dimensions=self._embedding_dimensions,
                generation_id=scope.generation_id,
                expected_points=len(points),
                sample_points=self._sample_points(points),
            )

            async with self._work_factory() as work:
                await work.generations.mark_validated(scope)
                await work.ingestion_runs.finish(
                    corpus_id,
                    run.id,
                    {
                        "decision": IngestionOutcome.BUILT.value,
                        "child_points": len(points),
                        "embedding_inputs": len(child_drafts),
                        "collection_name": collection_name,
                        "provider_calls": int(
                            getattr(getattr(self._embeddings, "_provider", None), "calls", 0) or 0
                        ),
                    },
                )
                await work.commit()

            published = await self._publisher.publish(scope)
            return published, len(points)

        except Exception:
            async with self._work_factory() as work:
                current = await work.generations.get(scope)
                if current.status is GenerationStatus.BUILDING:
                    await work.generations.mark_failed(scope)
                try:
                    await work.ingestion_runs.finish(
                        corpus_id,
                        run.id,
                        {"decision": "failed"},
                        failed=True,
                    )
                except Exception:
                    pass
                await work.commit()
            if await self._index.generation_collection_exists(collection_name):
                await self._index.delete_generation_collection(collection_name)
            raise

    def _chunk_record(
        self,
        draft: ChunkDraft,
        *,
        document_row_id: UUID,
        scope: GenerationScope,
        created_at: datetime,
    ) -> Chunk:
        """Map an immutable chunk draft onto the persistence DTO."""
        return Chunk(
            corpus_id=scope.corpus_id,
            generation_id=scope.generation_id,
            id=draft.id,
            document_row_id=document_row_id,
            section_id=draft.section_id,
            parent_chunk_id=draft.parent_id if draft.kind is ChunkKind.CHILD else None,
            kind=draft.kind.value,
            start_offset=draft.source_span.start_offset,
            end_offset=draft.source_span.end_offset,
            text=draft.source_text,
            content_hash=draft.content_hash,
            token_count=draft.token_count,
            created_at=created_at,
        )

    def _sample_points(self, points: Sequence[IndexPoint]) -> tuple[IndexPoint, ...]:
        """Select a bounded deterministic sample covering the first and last points."""
        if not points:
            return ()
        if len(points) <= self._sample_verify_limit:
            return tuple(points)
        step = max(1, len(points) // self._sample_verify_limit)
        sampled = [points[index] for index in range(0, len(points), step)]
        if points[-1] not in sampled:
            sampled.append(points[-1])
        return tuple(sampled[: self._sample_verify_limit])
