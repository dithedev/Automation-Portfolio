"""Build storage-independent search points from validated child chunks."""

from app.indexing.errors import IndexValidationError
from app.indexing.models import DenseEmbedding, IndexPayload, IndexPoint
from app.ingestion.models import ChunkDraft, ChunkKind
from app.texts.indexing import INDEX_CHILD_REQUIRED, INDEX_EMBEDDING_HASH_MISMATCH


def build_index_point(chunk: ChunkDraft, embedding: DenseEmbedding) -> IndexPoint:
    """Pair one retrieval child with the vector generated from its embedding text."""
    if chunk.kind is not ChunkKind.CHILD or chunk.parent_id is None:
        raise IndexValidationError(INDEX_CHILD_REQUIRED)
    if chunk.embedding_hash != embedding.input_hash:
        raise IndexValidationError(INDEX_EMBEDDING_HASH_MISMATCH)

    return IndexPoint(
        id=chunk.id,
        dense_vector=embedding.vector,
        sparse_text=chunk.embedding_text,
        payload=IndexPayload(
            generation_id=chunk.generation_id,
            document_id=chunk.document_id,
            document_version=chunk.document_version,
            section_id=chunk.section_id,
            section_anchor=chunk.section_anchor,
            heading_path=chunk.heading_path,
            chunk_id=chunk.id,
            parent_chunk_id=chunk.parent_id,
            previous_chunk_id=chunk.previous_chunk_id,
            next_chunk_id=chunk.next_chunk_id,
            language=chunk.language,
            authority=chunk.authority.value,
            effective_from=chunk.effective_from,
            effective_to=chunk.effective_to,
            topics=chunk.topics,
            structure_type=chunk.structure_type.value,
            content_hash=chunk.content_hash,
            start_offset=chunk.source_span.start_offset,
            end_offset=chunk.source_span.end_offset,
            is_exception=chunk.is_exception,
        ),
    )
